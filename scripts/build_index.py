#!/usr/bin/env python3
"""build_index.py — build the SQLite FTS5 index from local CST help HTML.

Architecture (single shared parser, per the Code Reuse guide — do NOT fork
three parsers for RoboHelp / Sphinx / standalone):

  Discover files
    -> HtmlExtractor (HTMLParser) extracts title, toc_path, body blocks
    -> parse_topic() normalizes into a Topic
    -> chunk_topic() splits long topics by heading + length
    -> write atomically to SQLite + FTS5

The parser is source-agnostic; the only source-specific tweak is the RoboHelp
`addTocInfo("a\nb\nc")` extraction, which silently no-ops on Sphinx/standalone
pages where the call is absent.

Usage:
  python build_index.py
  python build_index.py --help-root "C:\\Path\\To\\Online Help"
  python build_index.py --limit 50          # debug: only first 50 files
  python build_index.py --module 3D         # only one RoboHelp module
"""

from __future__ import annotations

import argparse
import hashlib
import html as html_lib
import json
import os
import re
import sqlite3
import sys
import time
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Iterator

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import (  # noqa: E402
    DATA_DIR,
    TABLE_CHUNKS,
    TABLE_CHUNKS_FTS,
    TABLE_SOURCES,
    TABLE_TOPICS,
    configure_text_output,
    db_path,
    load_config,
)

# --- Tuning constants -----------------------------------------------------

# Subtrees whose contents we discard entirely. NOTE: <head> is intentionally
# NOT here — we need to capture <title>, which lives inside <head>. <title>
# itself is handled separately below.
SKIP_SUBTREE_TAGS = {"script", "style", "nav", "footer", "noscript"}
HEADING_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
# Block-level tags that should flush the current text buffer.
BLOCK_TAGS = {"p", "div", "li", "td", "th", "br", "tr"} | HEADING_TAGS
PRESERVE_WS_TAGS = {"pre"}

# RoboHelp inline TOC breadcrumb: addTocInfo("a\nb\nc")
_ADDTOCINFO_RE = re.compile(r'addTocInfo\s*\(\s*"((?:[^"\\]|\\.)*)"', re.DOTALL)
_ADDTOCINFO_RE_SINGLE = re.compile(r"addTocInfo\s*\(\s*'((?:[^'\\]|\\.)*)'", re.DOTALL)

# VBA API method extraction. Used to populate data/symbols.json (an anti-phantom
# recall set for search.py — see reference.md "Build artifact: symbols.json").
# Scoped to VBA_3D + VBA_DES: the Python module is tutorial prose with no
# cst.* dotted API symbols (validated: 0 across 153 chunks), so extracting it
# gains nothing in v1. Variant A of the validated regex: 1,361 unique symbols,
# 0 real false positives (the 47 heuristic suspects like GetMu/SetDeembedding
# are all genuine CST methods).
# Dual anchor: CST docs render some methods as `GetNumberOfPickedFaces int
# Returns ...` (doc-table form, no paren) — the `\s+<type>` arm catches those;
# the `\s*\(` arm catches the normal call form `GetFaceIdFromPoint(...)`.
SYMBOL_MODULES = ("VBA_3D", "VBA_DES")
SYMBOL_RE = re.compile(
    r"\b(Get|Pick|Set|Change|Create|Delete|Export|Import|Add|Remove|Reset|Rename|"
    r"Execute|Read|Write|Store|Retrieve|Update|Calculate|Compute|Assign|Apply|"
    r"Activate|Deactivate|Define|Query)[A-Z][A-Za-z0-9_]*"
    r"(?:\s*\(|\s+(?:int|string|double|bool|long|float|object|variant|void)\b)"
)


def extract_symbols(text: str) -> list[str]:
    """Return API method names found in one chunk's text, de-duplicated,
    order-preserving. Strips the trailing anchor (either `(` alone, ` (` with
    a leading space, or the matched type keyword) so the stored symbol is a
    bare identifier like `GetCurveLimit` / `GetNumberOfPickedFaces`.
    """
    out: list[str] = []
    seen: set[str] = set()
    for m in SYMBOL_RE.finditer(text):
        # The identifier is the leading run of [A-Za-z0-9_]; everything after
        # (spaces, '(', type keyword) is anchor and is dropped. This is robust
        # to both `Name(`, `Name (`, and `Name int` match shapes.
        sym = re.match(r"[A-Za-z0-9_]+", m.group(0)).group(0)
        if sym not in seen:
            seen.add(sym)
            out.append(sym)
    return out

# Filename patterns that are RoboHelp runtime shells, not real topics.
_SKIP_FILENAMES = {
    "cshdat_robohelp.htm", "cshdat_webhelp.htm",
    "whnjs.htm", "whskin_banner.htm", "whskin_info.htm", "whskin_pickup.htm",
    "whskin_tbars.htm", "whskin_tw.htm", "whskin_home.htm",
    "whtdhtml.htm", "whgdata.htm",
}


# --- Data containers ------------------------------------------------------

@dataclass
class Block:
    """A logical block of text extracted from a page."""
    heading_path: tuple[str, ...]
    text: str
    preserve_newlines: bool = False


@dataclass
class Topic:
    source_id: int
    module: str
    title: str
    toc_path: str | None
    rel_path: str
    abs_path: str
    summary: str
    mtime: float
    digest: str
    blocks: list[Block] = field(default_factory=list)


# --- HTML extraction ------------------------------------------------------

class HtmlExtractor(HTMLParser):
    """Source-agnostic HTML extractor.

    Produces a flat list of `Block`s plus the <title>. Heading tags push onto
    a heading stack (with correct level trimming) so each block knows its
    section context. <script>/<style>/<nav>/etc. are skipped entirely.
    <pre> preserves internal newlines; everything else collapses whitespace.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks: list[Block] = []
        self.title: str = ""

        self._skip_depth: int = 0
        self._skip_tag: str | None = None

        self._in_title: bool = False
        self._title_buf: list[str] = []

        # Heading stack with parallel levels for correct trimming.
        self._heading_stack: list[str] = []
        self._heading_levels: list[int] = []
        self._pending_heading_tag: str | None = None
        self._pending_heading_buf: list[str] = []

        self._buf: list[str] = []
        self._buf_active: bool = False
        self._preserve_ws: bool = False

    # --- tag dispatch -----------------------------------------------------

    def handle_starttag(self, tag: str, attrs):  # type: ignore[override]
        tag = tag.lower()
        if self._skip_depth:
            return
        if tag in SKIP_SUBTREE_TAGS:
            self._skip_depth = 1
            self._skip_tag = tag
            return
        if tag == "title":
            self._in_title = True
            return
        if tag in HEADING_TAGS:
            self._flush_buffer()
            self._pending_heading_tag = tag
            self._pending_heading_buf = []
            return
        if tag in PRESERVE_WS_TAGS:
            self._flush_buffer()
            self._buf_active = True
            self._preserve_ws = True
            return
        if tag in BLOCK_TAGS:
            self._flush_buffer()
        # For inline text not inside a known block, we still buffer it
        # lazily via handle_data.

    def handle_startendtag(self, tag: str, attrs):  # type: ignore[override]
        tag = tag.lower()
        if tag == "br" and self._buf_active and self._preserve_ws:
            self._buf.append("\n")

    def handle_endtag(self, tag: str):  # type: ignore[override]
        tag = tag.lower()
        if self._skip_depth:
            if tag == self._skip_tag:
                self._skip_depth = 0
                self._skip_tag = None
            return
        if tag == "title" and self._in_title:
            self._in_title = False
            self.title = _clean_text("".join(self._title_buf))
            self._title_buf = []
            return
        if tag in HEADING_TAGS and self._pending_heading_tag == tag:
            heading_text = _clean_text("".join(self._pending_heading_buf))
            self._pending_heading_tag = None
            self._pending_heading_buf = []
            if heading_text:
                self._flush_buffer()
                self._push_heading(tag, heading_text)
                # Emit the heading as its own searchable block.
                self.blocks.append(Block(
                    heading_path=tuple(self._heading_stack),
                    text=heading_text,
                    preserve_newlines=False,
                ))
            return
        if tag in PRESERVE_WS_TAGS:
            self._flush_buffer()
            self._preserve_ws = False
            return
        if tag in BLOCK_TAGS:
            self._flush_buffer()

    def _push_heading(self, tag: str, text: str) -> None:
        level = int(tag[1])
        while self._heading_levels and self._heading_levels[-1] >= level:
            self._heading_levels.pop()
            self._heading_stack.pop()
        self._heading_levels.append(level)
        self._heading_stack.append(text)

    def handle_data(self, data: str):  # type: ignore[override]
        if self._skip_depth:
            return
        if self._in_title:
            self._title_buf.append(data)
            return
        if self._pending_heading_tag is not None:
            self._pending_heading_buf.append(data)
            return
        if not data:
            return
        if not self._buf_active:
            self._buf_active = True
        self._buf.append(data)

    def _flush_buffer(self) -> None:
        if not self._buf_active:
            return
        raw = "".join(self._buf)
        self._buf = []
        self._buf_active = False
        if self._preserve_ws:
            text = raw.replace("\r", "")
        else:
            text = _clean_text(raw)
        if not text:
            return
        self.blocks.append(Block(
            heading_path=tuple(self._heading_stack),
            text=text,
            preserve_newlines=self._preserve_ws,
        ))


def _clean_text(raw: str) -> str:
    """Decode entities, then collapse runs of whitespace to single spaces."""
    if not raw:
        return ""
    decoded = html_lib.unescape(raw)
    decoded = decoded.replace("\u00a0", " ")
    decoded = re.sub(r"\s+", " ", decoded)
    return decoded.strip()


# --- RoboHelp TOC extraction ----------------------------------------------

def extract_toc_path(raw_html: str) -> str | None:
    """Pull the TOC breadcrumb from a RoboHelp page's inline addTocInfo call.

    Returns a slash-joined path like '3D Simulation / Ports / Waveguide Port',
    or None if the page is not RoboHelp or has no breadcrumb.
    """
    match = _ADDTOCINFO_RE.search(raw_html) or _ADDTOCINFO_RE_SINGLE.search(raw_html)
    if not match:
        return None
    inner = match.group(1)
    inner = inner.replace('\\"', '"').replace("\\'", "'").replace("\\\\", "\\")
    parts = [p.strip() for p in inner.split("\\n")]
    parts = [p for p in parts if p]
    if not parts:
        return None
    return " / ".join(parts)


# --- Topic parsing --------------------------------------------------------

_NAV_WORDS = {"prev", "next", "previous", "contents", "index", "search",
              "home", "back", "print", "feedback", "copyright", "trademarks",
              "navigation"}
_NAV_RE = re.compile(r"^(https?://|www\.|mailto:)\b", re.IGNORECASE)


def _looks_like_nav(text: str) -> bool:
    t = text.strip().lower()
    if t in _NAV_WORDS:
        return True
    return bool(_NAV_RE.match(t))


def parse_topic(
    abs_path: Path,
    help_root: Path,
    source_id: int,
    module: str,
    build_cfg: dict,
) -> Topic | None:
    """Parse a single HTML file into a Topic, or None if it has no usable text."""
    if abs_path.name.lower() in _SKIP_FILENAMES:
        return None

    try:
        raw = abs_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None

    extractor = HtmlExtractor()
    try:
        extractor.feed(raw)
        extractor.close()
    except Exception:
        return None
    extractor._flush_buffer()

    title = extractor.title.strip()
    toc_path = extract_toc_path(raw)
    if not title and toc_path:
        title = toc_path.split(" / ")[-1].strip()
    if not title:
        for blk in extractor.blocks:
            if blk.text and not _looks_like_nav(blk.text):
                title = blk.text[:120]
                break
    if not title:
        title = abs_path.stem

    summary_max = int(build_cfg.get("summary_max_chars", 240))
    blocks = [b for b in extractor.blocks if len(b.text) >= 3]
    blocks = [b for b in blocks if not _looks_like_nav(b.text)]

    if not blocks:
        return None

    summary = blocks[0].text[:summary_max]
    try:
        rel_path = str(abs_path.relative_to(help_root)).replace("\\", "/")
    except ValueError:
        rel_path = abs_path.name
    digest = hashlib.sha1(raw.encode("utf-8", errors="replace")).hexdigest()

    try:
        mtime = abs_path.stat().st_mtime
    except OSError:
        mtime = 0.0

    return Topic(
        source_id=source_id,
        module=module,
        title=title,
        toc_path=toc_path,
        rel_path=rel_path,
        abs_path=str(abs_path),
        summary=summary,
        mtime=mtime,
        digest=digest,
        blocks=blocks,
    )


# --- Chunking -------------------------------------------------------------

def chunk_topic(topic: Topic, build_cfg: dict) -> list[tuple[str, str]]:
    """Split a Topic's blocks into (heading_path, text) chunks."""
    max_chars = int(build_cfg.get("chunk_max_chars", 1500))
    overlap = int(build_cfg.get("chunk_overlap_chars", 0))

    # 1. Group blocks by their heading_path signature.
    groups: list[tuple[str, list[Block]]] = []
    current_path: tuple[str, ...] | None = None
    current_label = ""
    current_blocks: list[Block] = []

    def flush() -> None:
        if current_blocks:
            groups.append((current_label, current_blocks[:]))

    for blk in topic.blocks:
        if blk.heading_path != current_path:
            flush()
            current_path = blk.heading_path
            current_blocks = []
            current_label = " > ".join(blk.heading_path) if blk.heading_path else ""
        current_blocks.append(blk)
    flush()

    # 2. Merge within group, then split by length.
    chunks: list[tuple[str, str]] = []
    for heading_label, blks in groups:
        merged_parts: list[str] = []
        for b in blks:
            if b.preserve_newlines:
                if merged_parts and not merged_parts[-1].endswith("\n"):
                    merged_parts.append("\n")
                merged_parts.append(b.text)
            else:
                if merged_parts:
                    merged_parts.append(" ")
                merged_parts.append(b.text)
        merged = "".join(merged_parts).strip()
        if not merged:
            continue
        chunks.extend(_split_by_length(merged, heading_label, max_chars, overlap))
    return chunks


def _split_by_length(
    text: str, heading_label: str, max_chars: int, overlap: int
) -> list[tuple[str, str]]:
    if len(text) <= max_chars:
        return [(heading_label, text)]
    out: list[tuple[str, str]] = []
    sentences = re.split(r"(?<=[\.\!\?])\s+|\n", text)
    buf = ""
    for s in sentences:
        if not s:
            continue
        if len(buf) + len(s) + 1 <= max_chars:
            buf = (buf + " " + s).strip()
        else:
            if buf:
                out.append((heading_label, buf))
                buf = s[-overlap:] + " " + s if overlap else s
            else:
                for i in range(0, len(s), max_chars):
                    out.append((heading_label, s[i:i + max_chars]))
                buf = ""
    if buf:
        out.append((heading_label, buf))
    return out


# --- File discovery -------------------------------------------------------

def _iter_html_files(
    help_root: Path, build_cfg: dict, only_module: str | None
) -> Iterator[tuple[Path, str, str, str]]:
    """Yield (abs_path, source_name, kind, module) for every page to index."""
    skip_dirs = set(build_cfg.get("skip_dirs", []))
    skip_exts = set(build_cfg.get("skip_extensions", []))

    def _is_skipped(path: Path) -> bool:
        for part in path.parts:
            if part in skip_dirs:
                return True
        return path.suffix.lower() in skip_exts

    rh_modules = list(build_cfg.get("include_robohelp_modules", []))
    if only_module and only_module.lower() != "python":
        rh_modules = [m for m in rh_modules if m.lower() == only_module.lower()]
    elif only_module and only_module.lower() == "python":
        rh_modules = ["Python"]
    mp_root = help_root / "mergedProjects"
    for module in rh_modules:
        mod_root = mp_root / module
        if not mod_root.is_dir():
            continue
        for p in _walk_html(mod_root, _is_skipped):
            yield p, f"robohelp_{module}", "robohelp", module

    if not only_module or only_module.lower() == "python":
        py_root = help_root / "Python"
        if py_root.is_dir():
            for p in _walk_html(py_root, _is_skipped):
                yield p, "sphinx_python", "sphinx", "Python"

    standalone = list(build_cfg.get("include_standalone_dirs", []))
    if only_module:
        standalone = [d for d in standalone if d.lower() == only_module.lower()]
    for sdir in standalone:
        sroot = help_root / sdir
        if not sroot.is_dir():
            continue
        for p in _walk_html(sroot, _is_skipped):
            yield p, f"standalone_{sdir}".lower(), "standalone", sdir


def _walk_html(root: Path, is_skipped) -> Iterator[Path]:
    """Yield .htm/.html files under root, respecting the skip predicate."""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in {".git", "__pycache__"}]
        for fn in filenames:
            ext = os.path.splitext(fn)[1].lower()
            if ext not in (".htm", ".html"):
                continue
            full = Path(dirpath) / fn
            if is_skipped(full):
                continue
            yield full


# --- DB schema ------------------------------------------------------------

SCHEMA_SQL = f"""
CREATE TABLE {TABLE_SOURCES} (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  root_path TEXT NOT NULL,
  kind TEXT NOT NULL
);

CREATE TABLE {TABLE_TOPICS} (
  id INTEGER PRIMARY KEY,
  source_id INTEGER NOT NULL,
  module TEXT,
  title TEXT NOT NULL,
  toc_path TEXT,
  rel_path TEXT NOT NULL,
  abs_path TEXT NOT NULL,
  summary TEXT,
  mtime REAL,
  digest TEXT,
  FOREIGN KEY(source_id) REFERENCES {TABLE_SOURCES}(id)
);

CREATE TABLE {TABLE_CHUNKS} (
  id INTEGER PRIMARY KEY,
  topic_id INTEGER NOT NULL,
  chunk_index INTEGER NOT NULL,
  heading_path TEXT,
  text TEXT NOT NULL,
  FOREIGN KEY(topic_id) REFERENCES {TABLE_TOPICS}(id)
);

CREATE VIRTUAL TABLE {TABLE_CHUNKS_FTS} USING fts5(
  topic_id UNINDEXED,
  title,
  module,
  toc_path,
  heading_path,
  text,
  tokenize='unicode61 remove_diacritics 2'
);

CREATE INDEX idx_chunks_topic ON {TABLE_CHUNKS}(topic_id);
CREATE INDEX idx_topics_source ON {TABLE_TOPICS}(source_id);
"""


def _create_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA_SQL)
    conn.commit()


# --- Build orchestration --------------------------------------------------

@dataclass
class BuildStats:
    sources: int = 0
    topics: int = 0
    chunks: int = 0
    skipped: int = 0
    elapsed_sec: float = 0.0


def build(
    help_root: Path,
    only_module: str | None,
    limit: int | None,
    verbose: bool,
    db_override: str | os.PathLike[str] | None = None,
) -> BuildStats:
    cfg = load_config()
    build_cfg = cfg.get("build", {})
    if not help_root.is_dir():
        raise SystemExit(f"Help root does not exist: {help_root}")

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    final_db = db_path(db_override)
    tmp_db = final_db.with_suffix(".sqlite.tmp")
    if tmp_db.exists():
        tmp_db.unlink()

    start = time.time()
    stats = BuildStats()

    conn = sqlite3.connect(str(tmp_db))
    # Keep WAL-level safety; do NOT set journal_mode=OFF — combined with
    # FTS5 shadow tables and os.replace it has produced corrupted indexes.
    conn.execute("PRAGMA synchronous=NORMAL")
    _create_schema(conn)

    # Discover source names first so we can resolve source ids up front.
    source_ids: dict[str, int] = {}
    source_meta: dict[str, tuple[str, str]] = {}  # name -> (root_path, kind)
    for _p, name, kind, _module in _iter_html_files(help_root, build_cfg, only_module):
        source_meta.setdefault(name, (str(help_root), kind))
    for name, (root_path, kind) in sorted(source_meta.items()):
        cur = conn.execute(
            f"INSERT INTO {TABLE_SOURCES} (name, root_path, kind) VALUES (?, ?, ?)",
            (name, root_path, kind),
        )
        source_ids[name] = cur.lastrowid
        stats.sources += 1
    conn.commit()

    FTS_BATCH = 500
    fts_rows: list[tuple] = []
    symbols_out: list[dict] = []  # API method names → data/symbols.json
    seen = 0

    def flush_fts() -> None:
        if not fts_rows:
            return
        # rowid is set explicitly so fts.rowid == chunks.id, letting search
        # JOIN chunks ON chunks.id = fts.rowid without an extra UNINDEXED col.
        conn.executemany(
            f"INSERT INTO {TABLE_CHUNKS_FTS} "
            f"(rowid, topic_id, title, module, toc_path, heading_path, text) "
            f"VALUES (?, ?, ?, ?, ?, ?, ?)",
            fts_rows,
        )
        fts_rows.clear()

    for abs_path, source_name, kind, module in _iter_html_files(help_root, build_cfg, only_module):
        seen += 1
        if limit is not None and seen > limit:
            break
        try:
            topic = parse_topic(abs_path, help_root, source_ids[source_name], module, build_cfg)
        except Exception as exc:
            if verbose:
                print(f"[skip] {abs_path}: {exc}", file=sys.stderr)
            stats.skipped += 1
            continue
        if topic is None:
            stats.skipped += 1
            continue

        cur = conn.execute(
            f"INSERT INTO {TABLE_TOPICS} "
            f"(source_id, module, title, toc_path, rel_path, abs_path, summary, mtime, digest) "
            f"VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                topic.source_id, topic.module, topic.title, topic.toc_path,
                topic.rel_path, topic.abs_path, topic.summary, topic.mtime, topic.digest,
            ),
        )
        topic_id = cur.lastrowid
        stats.topics += 1

        chunks = chunk_topic(topic, build_cfg)
        for idx, (heading_path, text) in enumerate(chunks):
            c2 = conn.execute(
                f"INSERT INTO {TABLE_CHUNKS} (topic_id, chunk_index, heading_path, text) "
                f"VALUES (?, ?, ?, ?)",
                (topic_id, idx, heading_path, text),
            )
            chunk_id = c2.lastrowid
            stats.chunks += 1
            fts_rows.append((
                chunk_id, topic_id, topic.title, topic.module,
                topic.toc_path or "", heading_path or "", text,
            ))  # rowid=chunk_id aligns fts with chunks.id
            # Extract API method names for symbols.json (only VBA modules —
            # see SYMBOL_MODULES). Cheap: runs once per qualifying chunk.
            if topic.module in SYMBOL_MODULES:
                for sym in extract_symbols(text):
                    symbols_out.append({
                        "symbol": sym,
                        "module": topic.module,
                        "topic_id": topic_id,
                        "chunk_id": chunk_id,
                        "title": topic.title,
                    })
            if len(fts_rows) >= FTS_BATCH:
                flush_fts()
        if verbose and seen % 200 == 0:
            print(f"[progress] files={seen} topics={stats.topics} chunks={stats.chunks}", file=sys.stderr)

    flush_fts()
    conn.commit()
    try:
        conn.execute(f"INSERT INTO {TABLE_CHUNKS_FTS}({TABLE_CHUNKS_FTS}) VALUES('optimize')")
    except sqlite3.OperationalError:
        pass
    conn.close()

    # Write data/symbols.json atomically with the DB swap, so both artifacts
    # land together (a failed build leaves neither). Only on a FULL build:
    # --limit/--module produce a partial symbol set that would silently break
    # anti-phantom recall, so skip emission then (mirrors the
    # --allow-partial-index guard in main()). Written BEFORE os.replace so the
    # JSON is on disk by the time the DB commits.
    if limit is None and only_module is None:
        sym_tmp = DATA_DIR / "symbols.json.tmp"
        with open(sym_tmp, "w", encoding="utf-8") as f:
            json.dump(
                sorted(symbols_out, key=lambda s: (s["symbol"], s["chunk_id"])),
                f,
                ensure_ascii=False,
            )
        os.replace(str(sym_tmp), str(DATA_DIR / "symbols.json"))

    stats.elapsed_sec = time.time() - start
    os.replace(str(tmp_db), str(final_db))
    return stats


def main() -> int:
    configure_text_output()
    parser = argparse.ArgumentParser(description="Build the CST help SQLite FTS5 index.")
    parser.add_argument("--help-root", help="Override the CST help root (default: config / auto-detect).")
    parser.add_argument("--module", help="Only index one module (e.g. 3D, Python, FEST3D).")
    parser.add_argument("--limit", type=int, help="Debug: stop after N candidate files.")
    parser.add_argument("--db", help="Override output DB path. Relative paths are resolved under the Skill data dir.")
    parser.add_argument("--allow-partial-index", action="store_true",
                        help="Allow --limit to overwrite the configured production DB. By default --limit writes a debug DB.")
    parser.add_argument("--verbose", action="store_true", help="Print per-200-file progress.")
    args = parser.parse_args()

    help_root_str = args.help_root
    if not help_root_str:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import locate_cst  # noqa: E402
        resolved, notes = locate_cst.locate(None)
        if resolved is None:
            print("ERROR: could not locate CST help root.", file=sys.stderr)
            for n in notes:
                print(n, file=sys.stderr)
            return 2
        help_root_str = str(resolved)
        for n in notes:
            print(f"# {n}", file=sys.stderr)
    help_root = Path(help_root_str)
    print(f"Help root: {help_root}")

    db_override = args.db
    if args.limit is not None and not db_override and not args.allow_partial_index:
        db_override = f"{db_path().stem}.limit{args.limit}.sqlite"
        print(f"# --limit set: writing partial debug index to {db_path(db_override)}", file=sys.stderr)

    stats = build(help_root, args.module, args.limit, args.verbose, db_override)
    print()
    print("Build complete:")
    print(f"  sources : {stats.sources}")
    print(f"  topics  : {stats.topics}")
    print(f"  chunks  : {stats.chunks}")
    print(f"  skipped : {stats.skipped}")
    print(f"  elapsed : {stats.elapsed_sec:.1f}s")
    print(f"  db      : {db_path(db_override)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
