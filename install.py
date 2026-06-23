#!/usr/bin/env python3
"""install.py — one-command setup for the CST Studio Suite Help Skill.

This is a thin orchestrator. Per the Code Reuse guide it must NOT re-implement
the locate / build / search logic; it imports and calls the existing public
functions from scripts/ and wires their outputs together. The CST help corpus is
never redistributed — every install builds the FTS5 index from the user's own
CST Studio Suite install.

Flow:
  preflight  ->  locate CST  ->  detect version  ->  write config.json
             ->  build index  ->  self-test search  ->  final guidance

Usage:
  python install.py
  python install.py --help-root "D:\\CST 2024\\Online Help"
  python install.py --skip-build --skip-selftest   # smoke-test imports only

Exit codes:
  0  success (with or without self-test hits)
  1  preflight failure (Python < 3.8 or scripts/ missing)
  2  CST help root not found
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

# install.py lives at the Skill root; the reusable modules live in scripts/.
# Add scripts/ to sys.path before importing them (same pattern every script
# uses for _common). This must happen before the imports below.
SKILL_ROOT = Path(__file__).resolve().parent
SCRIPTS_DIR = SKILL_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import build_index  # noqa: E402
import locate_cst  # noqa: E402
import search  # noqa: E402
from _common import (  # noqa: E402
    CONFIG_PATH,
    DATA_DIR,
    configure_text_output,
    load_config,
)

MIN_PY = (3, 8)
SELFTEST_QUERY = "waveguide port"
SELFTEST_TOP_N = 3


def _emit(msg: str) -> None:
    """Print to stdout, flushing so progress shows up live in Cursor."""
    print(msg, flush=True)


def _fail(msg: str, code: int) -> int:
    """Print an error to stderr and return the exit code."""
    print(f"ERROR: {msg}", file=sys.stderr, flush=True)
    return code


def preflight() -> int:
    """Validate Python version and that scripts/ exists next to install.py.

    Returns 0 on success, 1 on failure (with a message already printed).
    """
    if sys.version_info < MIN_PY:
        _fail(f"Python {MIN_PY[0]}.{MIN_PY[1]}+ required (have "
              f"{sys.version_info.major}.{sys.version_info.minor}).", 1)
        return 1
    if not SCRIPTS_DIR.is_dir():
        _fail(f"scripts/ directory not found at {SCRIPTS_DIR}. Did you clone "
              "the whole repo into ~/.cursor/skills/cst-studio-suite-help/?", 1)
        return 1
    return 0


def write_config_version(help_root: Path, version: str) -> None:
    """Persist detected version + index_db into data/config.json (idempotent).

    We merge on top of the committed template so the rest of the config (build
    chunk sizes, search boosts, module lists) is preserved. install.py is the
    only writer of the cst_version field, so there is no write race in the
    single-threaded install flow.
    """
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    cfg = load_config()
    cfg["cst_version"] = version
    cfg["index_db"] = f"cst_help_{version}.sqlite"
    # Keep the resolved help root too, so subsequent runs of build_index without
    # --help-root pick it up automatically.
    cfg["cst_help_root"] = str(help_root)
    with CONFIG_PATH.open("w", encoding="utf-8") as fh:
        json.dump(cfg, fh, ensure_ascii=False, indent=2)
        fh.write("\n")


def run_selftest() -> list[dict]:
    """Search the freshly built index and return hits (reuse search.search)."""
    return search.search(SELFTEST_QUERY, SELFTEST_TOP_N, None)


def main() -> int:
    # install.py prints em dashes and CJK example text; reconfigure stdout/stderr
    # to UTF-8 first so it never crashes on a legacy Windows code page. Every
    # other CLI does the same at the top of its main().
    configure_text_output()
    parser = argparse.ArgumentParser(
        description="Set up the CST Studio Suite Help Skill: locate CST, build "
                    "the index, and self-test.",
    )
    parser.add_argument("--help-root",
                        help="Explicit CST help root override "
                             '(e.g. "C:\\Path\\To\\Online Help").')
    parser.add_argument("--skip-build", action="store_true",
                        help="Skip the index build (for re-running self-test).")
    parser.add_argument("--skip-selftest", action="store_true",
                        help="Skip the self-test (for CI / faster runs).")
    parser.add_argument("--verbose", action="store_true",
                        help="Verbose build output.")
    args = parser.parse_args()

    _emit("CST Studio Suite Help — installer")
    _emit("=" * 48)

    # 1. Preflight
    rc = preflight()
    if rc:
        return rc
    _emit(f"[1/4] preflight OK (Python {sys.version.split()[0]})")

    # 2. Locate CST help root (reuse locate_cst.locate)
    help_root, notes = locate_cst.locate(args.help_root)
    if help_root is None:
        _emit("")
        _emit("Could not find the CST Studio Suite help root. Tried:")
        for n in notes:
            _emit(f"  - {n}")
        _emit("")
        _emit('Re-run with the path explicitly, for example:')
        _emit('  python install.py --help-root '
              '"C:\\Program Files (x86)\\CST Studio Suite 2023\\Online Help"')
        return 2
    _emit(f"[2/4] CST help root: {help_root}")
    for n in notes:
        _emit(f"      ({n})")

    # 3. Detect version + write config (NEW logic, reuses load_config)
    version = locate_cst.extract_version(Path(help_root))
    _emit(f"[3/4] CST version detected: {version}")
    write_config_version(Path(help_root), version)

    if args.skip_build:
        _emit("[4/4] skipped build (--skip-build)")
        _emit("")
        _emit("Done. Index NOT rebuilt.")
        return 0

    # 4. Build the index (reuse build_index.build)
    _emit("[4/4] building index (this may take a minute)...")
    stats = build_index.build(Path(help_root), None, None, bool(args.verbose))
    _emit(f"      built {stats.sources} sources / {stats.topics} topics / "
          f"{stats.chunks} chunks in {stats.elapsed_sec:.1f}s")

    if args.skip_selftest:
        _emit("      skipped self-test (--skip-selftest)")
        _emit("")
        _emit("Done. Index built.")
        return 0

    # 5. Self-test (reuse search.search)
    hits = run_selftest()
    if hits:
        top = hits[0]
        _emit("")
        _emit("Self-test OK — found hits for \"waveguide port\":")
        _emit(f'  {top.get("title", "(untitled)")}  [{top.get("module", "?")}]')
        _emit(f'  -> {top.get("local_path", "")}')
        _emit("")
        _emit("Install complete. Ask the Cursor agent a CST question, e.g.:")
        _emit('  "How do I set up a waveguide port in CST?"')
        _emit('  "波导端口怎么设置？"')
    else:
        _emit("")
        _emit("Index built, but the self-test returned no hits.")
        _emit("Try a manual search to verify, e.g.:")
        _emit(f'  python "{SKILL_ROOT / "scripts" / "search.py"}" "your query"')
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
