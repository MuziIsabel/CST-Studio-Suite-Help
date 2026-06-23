#!/usr/bin/env python3
"""locate_cst.py — find the local CST Studio Suite help root.

Strategy:
  1. Explicit --help-root argument (highest priority).
  2. data/config.json `cst_help_root`.
  3. Built-in default for CST 2023.
  4. Registry-based detection (Windows only; optional winreg import).
  5. Probe common parent dirs for any `CST Studio Suite *` folder.

Outputs the resolved path (and JSON form with --json). Exits non-zero if no
readable help root is found, so build_index.py fails fast with a clear message.

Usage:
  python locate_cst.py
  python locate_cst.py --help-root "D:\\CST 2023\\Online Help"
  python locate_cst.py --json
  python locate_cst.py --validate
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

# Allow running as a standalone script without installing the package.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import (  # noqa: E402
    DEFAULT_CST_HELP_ROOT,
    SKILL_ROOT,
    configure_text_output,
    help_root_from_config_or_arg,
    load_config,
)


def _looks_like_help_root(path: Path) -> bool:
    """Heuristic: a help root has `mergedProjects` or `Python` or `FEST3D`,
    plus at least one .htm/.html file somewhere inside."""
    if not path.exists() or not path.is_dir():
        return False
    expected = ("mergedProjects", "Python", "FEST3D", "SPARK3D", "IdEM")
    if not any((path / sub).exists() for sub in expected):
        return False
    # Confirm at least one topic file exists somewhere under it.
    for ext in ("*.htm", "*.html"):
        try:
            if next(path.rglob(ext), None) is not None:
                return True
        except (OSError, PermissionError):
            continue
    return False


def _registry_candidates() -> list[str]:
    """Read common Windows install locations from the registry (best-effort).

    Returns paths only; validity is checked by the caller. Silently returns
    an empty list on non-Windows or if winreg is unavailable.
    """
    candidates: list[str] = []
    if os.name != "nt":
        return candidates
    try:
        import winreg  # type: ignore[import-not-found]
    except ImportError:
        return candidates

    # CST installs under HKLM and HKCU with vendor-specific keys. The exact
    # key shape varies by version; we scan the obvious roots.
    roots_to_try = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Dassault Systemes\CST Studio Suite"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Dassault Systemes\CST Studio Suite"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\CST Developments"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\CST Developments"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Dassault Systemes\CST Studio Suite"),
    ]
    for hive, base in roots_to_try:
        try:
            with winreg.OpenKey(hive, base) as key:
                index = 0
                while True:
                    try:
                        sub = winreg.EnumKey(key, index)
                    except OSError:
                        break
                    index += 1
                    try:
                        with winreg.OpenKey(key, sub) as sk:
                            # Try common value names CST writes.
                            for val_name in ("InstallPath", "Path", "InstallDir", "EXEPath"):
                                try:
                                    value, _ = winreg.QueryValueEx(sk, val_name)
                                except OSError:
                                    continue
                                if isinstance(value, str):
                                    candidates.append(value)
                                    candidates.append(os.path.join(value, "Online Help"))
                                    candidates.append(os.path.join(value, "..", "..", "..", "Online Help"))
                    except OSError:
                        continue
        except OSError:
            continue
    return candidates


def _probe_common_parents() -> list[Path]:
    """Look for `CST Studio Suite *` under typical install roots."""
    parents = [
        r"C:\Program Files",
        r"C:\Program Files (x86)",
        r"D:\Program Files",
        r"D:\Program Files (x86)",
    ]
    hits: list[Path] = []
    for parent in parents:
        p = Path(parent)
        if not p.exists():
            continue
        try:
            for child in p.iterdir():
                name_lower = child.name.lower()
                if name_lower.startswith("cst studio suite") and child.is_dir():
                    help_dir = child / "Online Help"
                    if help_dir.is_dir():
                        hits.append(help_dir)
        except (OSError, PermissionError):
            continue
    return hits


def extract_version(help_root: Path) -> str:
    """Parse the CST version string from a help-root path.

    CST installs at `...\\CST Studio Suite <YEAR>\\Online Help`, so we walk up
    from `help_root` looking for a `CST Studio Suite *` ancestor and return the
    trailing token (e.g. "2023"). Returns the string "unknown" if no version
    token is found — the install still proceeds with a generic sqlite filename.
    """
    cur = help_root.resolve()
    for _ in range(6):  # Online Help -> CST Studio Suite <YEAR> is at most ~2 levels up
        name = cur.name
        if name.lower().startswith("cst studio suite"):
            token = name[len("cst studio suite"):].strip()
            if token:
                return token
        if cur.parent == cur:
            break
        cur = cur.parent
    return "unknown"


def locate(explicit: str | None) -> tuple[Path | None, list[str]]:
    """Return (resolved_path, notes). Path is None if nothing valid was found."""
    notes: list[str] = []
    tried: list[str] = []

    # 1+2+3: explicit > config > default
    primary = help_root_from_config_or_arg(explicit)
    tried.append(primary)
    p = Path(primary)
    if _looks_like_help_root(p):
        notes.append(f"Found via {'--help-root' if explicit else 'config/default'}: {p}")
        return p, notes

    # 4: registry
    for cand in _registry_candidates():
        if not cand or cand in tried:
            continue
        tried.append(cand)
        cp = Path(cand)
        if _looks_like_help_root(cp):
            notes.append(f"Found via registry: {cp}")
            return cp, notes

    # 5: probe common parents
    for cand in _probe_common_parents():
        if str(cand) in tried:
            continue
        tried.append(str(cand))
        if _looks_like_help_root(cand):
            notes.append(f"Found by probing Program Files: {cand}")
            return cand, notes

    notes.append("No valid CST help root found. Tried:")
    for t in tried:
        notes.append(f"  - {t}")
    return None, notes


def main() -> int:
    configure_text_output()
    parser = argparse.ArgumentParser(description="Locate the local CST Studio Suite help root.")
    parser.add_argument("--help-root", help="Explicit help root override.")
    parser.add_argument("--json", action="store_true", help="Emit JSON instead of plain text.")
    parser.add_argument("--validate", action="store_true",
                        help="Only validate the resolved path; do not print candidate notes.")
    args = parser.parse_args()

    resolved, notes = locate(args.help_root)

    if resolved is None:
        if args.json:
            print(json.dumps({"ok": False, "help_root": None, "notes": notes}, ensure_ascii=False, indent=2))
        else:
            for line in notes:
                print(line, file=sys.stderr)
            print("ERROR: CST help root not found.", file=sys.stderr)
            print(f"Hint: pass it explicitly, e.g. python \"{Path(__file__).name}\" "
                  f"--help-root \"C:\\Path\\To\\Online Help\"", file=sys.stderr)
        return 2

    cfg = load_config()
    payload = {
        "ok": True,
        "help_root": str(resolved),
        "version": cfg.get("cst_version", "2023"),
    }
    if args.json:
        enriched = {**payload, "notes": notes}
        print(json.dumps(enriched, ensure_ascii=False, indent=2))
    elif args.validate:
        print(f"OK: {resolved}")
    else:
        print(str(resolved))
        for n in notes:
            print(f"# {n}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
