"""Shared helpers for the cst-help Skill scripts.

Centralizes config loading, default paths, DB connection, and schema constants
so locate_cst / build_index / search / show_topic / open_topic do not each
re-implement them. Per the Code Reuse guide: schema fields are read by
multiple consumers, so define them once here.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any

# --- Skill layout ---------------------------------------------------------

# scripts/_common.py -> scripts/ -> skill root
SKILL_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = SKILL_ROOT / "data"
CONFIG_PATH = DATA_DIR / "config.json"

# Default CST 2023 install path (Windows 64-bit puts 32-bit CST under
# "Program Files (x86)"). locate_cst.py overrides this if needed.
DEFAULT_CST_HELP_ROOT = r"C:\Program Files (x86)\CST Studio Suite 2023\Online Help"
DEFAULT_CST_VERSION = "2023"

# --- Schema constants (single source of truth) ----------------------------
# Every CLI reads/writes these table+column names. If you change one, update
# reference.md too.

TABLE_SOURCES = "sources"
TABLE_TOPICS = "topics"
TABLE_CHUNKS = "chunks"
TABLE_CHUNKS_FTS = "chunks_fts"

FTS_COLUMNS = [
    # Order matters: matches the chunks_fts CREATE VIRTUAL TABLE definition
    # in build_index.py. chunks_fts.rowid mirrors chunks.id; do not define a
    # separate chunk_id column or FTS shadow tables can become inconsistent.
    "topic_id",
    "title",
    "module",
    "toc_path",
    "heading_path",
    "text",
]


# --- Config ---------------------------------------------------------------

def configure_text_output() -> None:
    """Make CLI output robust on Windows consoles with legacy encodings.

    CST help pages can contain symbols that are not encodable by the active
    PowerShell code page. Use UTF-8 when possible and replace anything still
    unsupported so search/show commands never fail while printing results.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass


def load_config() -> dict[str, Any]:
    """Load data/config.json, falling back to built-in defaults."""
    defaults: dict[str, Any] = {
        "cst_help_root": DEFAULT_CST_HELP_ROOT,
        "cst_version": DEFAULT_CST_VERSION,
        "index_db": f"cst_help_{DEFAULT_CST_VERSION}.sqlite",
        "build": {
            "chunk_max_chars": 1500,
            "chunk_overlap_chars": 0,
            "summary_max_chars": 240,
            "snippet_max_chars": 240,
        },
        "search": {
            "default_top": 8,
            "boost_title_exact": 3.0,
            "boost_title_token": 1.5,
            "boost_heading_path": 1.0,
            "boost_module_inferred": 1.0,
            # Symbol rerank (C-lite). topic-level is the workhorse: face methods
            # GetFaceIdFromPoint (chunk 14142) and PickFaceFromId (chunk 14136)
            # share topic 2385 but live in different chunks — only the topic
            # boost co-locates them. These live in defaults (not user config) so
            # existing config.json files get them via shallow-merge; read with
            # search_cfg.get(key) so a stale config still works.
            "boost_symbol_topic": 6.0,
            "boost_symbol_chunk": 4.0,
            "boost_method_in_text": 5.0,
        },
    }
    if CONFIG_PATH.exists():
        try:
            with CONFIG_PATH.open("r", encoding="utf-8") as fh:
                user_cfg = json.load(fh)
            # shallow merge per section so partial configs still work
            for key, value in user_cfg.items():
                if isinstance(value, dict) and isinstance(defaults.get(key), dict):
                    defaults[key] = {**defaults[key], **value}
                else:
                    defaults[key] = value
        except (OSError, json.JSONDecodeError) as exc:
            # Config is best-effort; never crash a CLI over a malformed config.
            print(f"[cst-help] warning: could not read config.json ({exc}); using defaults")
    return defaults


def db_path(override: str | os.PathLike[str] | None = None) -> Path:
    """Absolute path to the generated SQLite index."""
    if override:
        candidate = Path(override)
        return candidate if candidate.is_absolute() else DATA_DIR / candidate
    cfg = load_config()
    return DATA_DIR / cfg.get("index_db", f"cst_help_{cfg.get('cst_version', DEFAULT_CST_VERSION)}.sqlite")


def connect_db(read_only: bool = False, db_override: str | os.PathLike[str] | None = None) -> sqlite3.Connection:
    """Open the index DB.

    read_only=True raises a clear error if the index does not exist yet,
    so search/show/open can guide the user to run build_index.py first.
    """
    path = db_path(db_override)
    if read_only and not path.exists():
        raise FileNotFoundError(
            f"CST help index not found at: {path}\n"
            f"Run: python \"{SKILL_ROOT / 'scripts' / 'build_index.py'}\" first."
        )
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    # Make FTS5 + bm25 available.
    try:
        conn.execute("SELECT 1 FROM sqlite_master LIMIT 1")
    except sqlite3.DatabaseError as exc:
        conn.close()
        raise RuntimeError(f"Could not open SQLite index at {path}: {exc}") from exc
    return conn


# --- Path helpers ---------------------------------------------------------

def help_root_from_config_or_arg(explicit: str | None) -> str:
    """Resolve the CST help root: explicit arg > config > default."""
    if explicit:
        return explicit
    cfg = load_config()
    return cfg.get("cst_help_root") or DEFAULT_CST_HELP_ROOT


def to_file_uri(abs_path: str) -> str:
    """Convert an absolute Windows path to a file:// URI for webbrowser."""
    p = Path(abs_path)
    # Path.as_uri() handles the leading slash and percent-encoding.
    return p.as_uri()


def print_paths_warning() -> None:
    """One-liner reminder that CST paths contain spaces and parentheses."""
    # Kept as a function so all scripts share the same wording.
    pass  # warnings are emitted inline at point of use; placeholder for future telemetry
