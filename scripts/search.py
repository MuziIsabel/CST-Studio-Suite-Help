#!/usr/bin/env python3
"""search.py — ranked search over the local CST help index.

Workflow:
  1. Normalize query.
  2. Expand common Chinese CST terms to English (TERM_MAP).
  3. Build an FTS5 query: OR of quoted phrases plus individual tokens.
  4. Rank by bm25 plus light boosts (title exact / title token /
     heading_path / inferred-module preference).
  5. Print top-N hits with id, topic_id, module, title, heading_path,
     snippet, local_path. JSON or human-readable.

CST FTS uses unicode61 tokenization, which is English-oriented. Chinese
queries MUST be expanded before FTS — never rely on FTS to tokenize CJK.

Usage:
  python search.py "waveguide port"
  python search.py "离散端口" --top 8
  python search.py "open boundary" --module 3D
  python search.py "python open project" --json
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import (  # noqa: E402
    TABLE_CHUNKS,
    TABLE_CHUNKS_FTS,
    TABLE_TOPICS,
    configure_text_output,
    connect_db,
    load_config,
)


# --- Bilingual CST term expansion -----------------------------------------
# Keys are Chinese (or short English aliases); values are English phrases
# that FTS can actually match. Append freely — this is the bilingual bridge.
TERM_MAP: dict[str, str] = {
    # Ports
    "波导端口": "waveguide port",
    "波导": "waveguide",
    "离散端口": "discrete port",
    "离散": "discrete port",
    "平面波": "plane wave",
    "端口": "port",
    # Boundaries
    "边界条件": "boundary conditions",
    "边界": "boundary",
    "开放边界": "open boundary",
    "电壁": "electric wall",
    "磁壁": "magnetic wall",
    "对称面": "symmetry plane",
    # Mesh
    "网格": "mesh",
    "网格自适应": "mesh adaptation",
    "自适应": "adaptation",
    "网格划分": "mesh",
    # Solvers
    "求解器": "solver",
    "时域求解器": "time domain solver",
    "频域求解器": "frequency domain solver",
    "本征模": "eigenmode",
    # Materials
    "材料": "material",
    "介质": "dielectric",
    "导电率": "conductivity",
    "磁导率": "permeability",
    "介电常数": "permittivity",
    # Monitors / fields
    "监视器": "monitor",
    "探针": "probe",
    "远场": "farfield",
    "近场": "nearfield",
    # Modeling
    "实体": "brick solid",
    "长方体": "brick",
    "圆柱": "cylinder",
    "球体": "sphere",
    "曲线": "curve",
    # Scripting
    "宏": "macro VBA",
    "脚本": "script macro",
    "VBA": "VBA",
    "Python": "Python",
    "API": "API",
    # Simulation
    "仿真": "simulation",
    "激励": "excitation",
    "频率范围": "frequency range",
    "S参数": "S-parameter S parameter",
    "散射参数": "S-parameter",
    "瞬态": "transient",
    # Post-processing
    "后处理": "post processing",
    "结果": "result",
    "导出": "export",
    "导入": "import",
    # Misc UI
    "导航树": "navigation tree",
    "历史": "history",
    "参数化": "parameterize",
    "变量": "variable",
}


# Module preference: if a query mentions these signals, boost that module.
MODULE_HINTS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bpython\b|cst\s*python", re.IGNORECASE), "Python"),
    (re.compile(r"\bvba\b|宏|macro", re.IGNORECASE), "VBA"),
    (re.compile(r"\bpcb\b", re.IGNORECASE), "PCB"),
    (re.compile(r"\b3d\b|三维", re.IGNORECASE), "3D"),
    (re.compile(r"\bfest3d\b", re.IGNORECASE), "FEST3D"),
    (re.compile(r"\bspark3d\b", re.IGNORECASE), "SPARK3D"),
    (re.compile(r"\bidem\b", re.IGNORECASE), "IdEM"),
]


def expand_query(query: str) -> str:
    """Replace Chinese CST terms with English equivalents, leaving English
    tokens untouched. Returns the expanded query string.
    """
    expanded = query
    # Sort longer keys first so '网格自适应' wins over '网格'.
    for cn in sorted(TERM_MAP, key=len, reverse=True):
        if cn in expanded:
            expanded = expanded.replace(cn, f" {TERM_MAP[cn]} ")
    return re.sub(r"\s+", " ", expanded).strip()


def infer_module(query: str) -> str | None:
    for pat, module in MODULE_HINTS:
        if pat.search(query):
            return module
    return None


# --- FTS query construction ----------------------------------------------

# FTS5 special chars that must be quoted. We split the expanded query into
# safe tokens and phrase them.
_FTS_QUOTE_RE = re.compile(r'[^\w\s\-]', re.UNICODE)


def build_fts_query(query: str) -> str:
    """Build an FTS5 MATCH expression.

    Strategy: phrase-match the whole expanded query, OR the individual tokens.
    This way both `waveguide port` (as a phrase) and `waveguide` / `port`
    individually contribute to the score.
    """
    expanded = expand_query(query)
    # Split on whitespace.
    tokens = [t for t in re.split(r"\s+", expanded) if t]
    if not tokens:
        return ""

    clauses: list[str] = []
    # Phrase of all tokens (only if multi-token; single token handled below).
    if len(tokens) > 1:
        phrase = " ".join(tokens)
        clauses.append(f'"{_fts_escape_phrase(phrase)}"')
    # Individual tokens, each as a prefix term for recall.
    seen = set()
    for t in tokens:
        tl = t.lower()
        if tl in seen or len(tl) < 2:
            # Keep short tokens like "3D" but skip 1-char noise.
            if tl in {"3d", "2d", "lf", "hf", "em"}:
                seen.add(tl)
            else:
                continue
        seen.add(tl)
        clauses.append(f'"{_fts_escape_phrase(tl)}"')
    return " OR ".join(clauses) if clauses else ""


def _fts_escape_phrase(phrase: str) -> str:
    """Escape embedded double quotes for use inside an FTS5 phrase literal."""
    return phrase.replace('"', '""')


# --- Ranking --------------------------------------------------------------

def search(
    query: str,
    top_n: int,
    module_filter: str | None,
    db_override: str | None = None,
) -> list[dict]:
    """Run the search. Returns a list of hit dicts, ranked."""
    cfg = load_config()
    search_cfg = cfg.get("search", {})
    conn = connect_db(read_only=True, db_override=db_override)

    fts_query = build_fts_query(query)
    if not fts_query:
        conn.close()
        return []

    inferred_module = infer_module(query)

    # FTS5 bm25 returns smaller (more negative) = better. We negate so larger
    # score = better, then add boosts as positive deltas.
    boost_title_exact = float(search_cfg.get("boost_title_exact", 3.0))
    boost_title_token = float(search_cfg.get("boost_title_token", 1.5))
    boost_heading = float(search_cfg.get("boost_heading_path", 1.0))
    boost_module = float(search_cfg.get("boost_module_inferred", 1.0))

    # Normalize query tokens for boosting checks. Keep both ordered tokens
    # for phrase matching and a set for quick membership checks.
    expanded_query = expand_query(query)
    q_token_list = [t.lower() for t in re.split(r"\s+", expanded_query) if len(t) >= 2]
    q_tokens = set(q_token_list)
    q_phrase = " ".join(q_token_list)

    sql = f"""
    SELECT
        fts.rowid           AS chunk_id,
        fts.topic_id        AS topic_id,
        fts.title           AS title,
        fts.module          AS module,
        fts.toc_path        AS toc_path,
        fts.heading_path    AS heading_path,
        fts.text            AS text,
        t.abs_path          AS abs_path,
        t.rel_path          AS rel_path,
        bm25({TABLE_CHUNKS_FTS}) AS bm25_raw
    FROM {TABLE_CHUNKS_FTS} AS fts
    JOIN {TABLE_TOPICS} AS t ON t.id = fts.topic_id
    WHERE {TABLE_CHUNKS_FTS} MATCH ?
    """
    params: list = [fts_query]

    if module_filter:
        # Case-insensitive: stored module names come from config.json with fixed
        # casing (Python, 3D, VBA_3D, ...), but user input is free-form, so
        # `--module python` must match the `Python` module.
        sql += f" AND LOWER(fts.module) = LOWER(?)"
        params.append(module_filter)

    sql += f" ORDER BY bm25({TABLE_CHUNKS_FTS}) LIMIT ?"
    params.append(max(top_n * 5, 50))  # over-fetch, then re-rank with boosts

    try:
        rows = conn.execute(sql, params).fetchall()
    except Exception as exc:
        conn.close()
        raise RuntimeError(f"FTS query failed ({exc!r}). Query was: {fts_query}") from exc

    scored: list[tuple[float, dict]] = []
    for r in rows:
        title_lc = (r["title"] or "").lower()
        heading_lc = (r["heading_path"] or "").lower()
        module = r["module"] or ""

        # bm25 returns negative values; convert to a positive base.
        # Typical bm25 ranges 0..6 in magnitude for decent matches.
        base = -(r["bm25_raw"] or 0.0)

        # Boost: title exact phrase match
        if q_phrase and q_phrase in title_lc:
            base += boost_title_exact
        # Boost: any query token in title
        elif any(tok in title_lc for tok in q_tokens):
            base += boost_title_token
        # Boost: query token in heading_path
        if any(tok in heading_lc for tok in q_tokens):
            base += boost_heading
        # Boost: inferred module match. Use a case-insensitive PREFIX test so a
        # hint of "VBA" matches the real namespaced modules VBA_3D / VBA_DES
        # (reference.md documents the intent as `vba/宏 → VBA_*`). The other
        # hints (Python, PCB, 3D, ...) already equal their stored module name,
        # so startswith is a no-op for them.
        if inferred_module and module.lower().startswith(inferred_module.lower()):
            base += boost_module

        snippet = _make_snippet(r["text"] or "", q_tokens, int(search_cfg.get("snippet_max_chars", 240)))
        hit = {
            "id": r["chunk_id"],
            "topic_id": r["topic_id"],
            "module": module,
            "title": r["title"] or "",
            "heading_path": r["heading_path"] or "",
            "snippet": snippet,
            "local_path": r["abs_path"] or "",
            "rel_path": r["rel_path"] or "",
            "toc_path": r["toc_path"] or "",
            "score": round(base, 3),
        }
        scored.append((base, hit))

    scored.sort(key=lambda x: x[0], reverse=True)
    conn.close()
    return [h for _s, h in scored[:top_n]]


def _make_snippet(text: str, q_tokens: set[str], max_chars: int) -> str:
    """Windowed excerpt centered on the first query-token hit."""
    if not text:
        return ""
    if not q_tokens:
        return text[:max_chars]
    lc = text.lower()
    earliest = len(text)
    for tok in q_tokens:
        idx = lc.find(tok)
        if 0 <= idx < earliest:
            earliest = idx
    if earliest == len(text):
        return text[:max_chars]
    half = max_chars // 2
    start = max(0, earliest - half)
    end = min(len(text), start + max_chars)
    snippet = text[start:end]
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(text) else ""
    # Collapse whitespace for compactness.
    snippet = re.sub(r"\s+", " ", snippet).strip()
    return f"{prefix}{snippet}{suffix}"


# --- Output ---------------------------------------------------------------

def print_human(hits: list[dict], query: str) -> None:
    if not hits:
        print(f"No hits for: {query!r}")
        return
    print(f"Top {len(hits)} hits for: {query!r}")
    print()
    for i, h in enumerate(hits, 1):
        print(f"#{i}  [chunk {h['id']} | topic {h['topic_id']} | {h['module']}]  score={h['score']}")
        if h["toc_path"]:
            print(f"     TOC   : {h['toc_path']}")
        if h["heading_path"]:
            print(f"     Heading: {h['heading_path']}")
        print(f"     Title : {h['title']}")
        print(f"     Snip  : {h['snippet']}")
        print(f"     Path  : {h['local_path']}")
        print()


def main() -> int:
    configure_text_output()
    parser = argparse.ArgumentParser(description="Search the local CST help index.")
    parser.add_argument("query", help="Search query (English or Chinese).")
    parser.add_argument("--top", type=int, default=None, help="Number of hits (default: config search.default_top, usually 8).")
    parser.add_argument("--module",
                        help="Restrict to one module, case-insensitive (e.g. 3D, python, VBA_3D).")
    parser.add_argument("--json", action="store_true", help="Emit JSON.")
    parser.add_argument("--db", help="Override index DB path.")
    args = parser.parse_args()

    cfg = load_config()
    top_n = args.top if args.top is not None else int(cfg.get("search", {}).get("default_top", 8))

    try:
        hits = search(args.query, top_n, args.module, args.db)
    except FileNotFoundError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 3

    if args.json:
        print(json.dumps({"query": args.query, "expanded": expand_query(args.query), "hits": hits},
                         ensure_ascii=False, indent=2))
    else:
        print_human(hits, args.query)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
