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
import fnmatch
import json
import re
import sys
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import (  # noqa: E402
    DATA_DIR,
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
    # VBA API geometry IDs. These are redundant anchors once the combinatorial
    # intent×entity expansion in analyze_query() is online (P1a), but kept so
    # these high-frequency queries never regress to 0 hits even if that path
    # is bypassed. Length → GetCurveLimit, NOT GetCurveLength (CST's real name).
    "面id": "face id GetFaceIdFromPoint PickFaceFromId GetPickedFaceByIndex",
    "面 id": "face id GetFaceIdFromPoint PickFaceFromId",
    "边id": "edge id GetEdgeIdFromPoint PickEdgeFromId",
    "边 id": "edge id GetEdgeIdFromPoint PickEdgeFromId",
    "顶点id": "vertex id GetVertexIdFromPoint ChangeVertexId",
    "顶点 id": "vertex id GetVertexIdFromPoint",
    "曲线长度": "GetCurveLimit curve limit",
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


# --- Combinatorial Chinese intent expansion (C-lite) ----------------------
# Two small tables (intent verbs × geometry entities) generalize over the flat
# TERM_MAP: instead of hand-listing every Chinese phrase, we recognize the
# user's intent and the entity they mean, then generate glob patterns to match
# real CST method names from data/symbols.json. Only symbols that actually
# exist survive (anti-phantom).

@dataclass
class QueryAnalysis:
    intents: set[str] = field(default_factory=set)    # {"get","pick","set",...}
    entities: set[str] = field(default_factory=set)   # {"face","edge","curve",...}
    weak_hints: set[str] = field(default_factory=set)  # property words, rerank only
    module_hint: str | None = None
    has_chinese: bool = False
    is_api_like: bool = False


INTENT_PATTERNS: dict[str, list[str]] = {
    "get":    ["获取", "取得", "得到", "查询", "读取", "返回", "求", "拿到", "get", "return"],
    "pick":   ["拾取", "选中", "选择", "pick", "select"],
    "set":    ["设置", "修改", "改变", "指定", "set", "assign", "modify"],
    "create": ["创建", "新建", "生成", "建立", "create", "new"],
    "delete": ["删除", "移除", "delete", "remove"],
    "change": ["改变", "更换", "替换", "change"],
    "export": ["导出", "输出", "export"],
}

ENTITY_MAP: dict[str, list[str]] = {
    "face":     ["面", "表面", "face"],
    "edge":     ["边", "棱", "edge"],
    "vertex":   ["顶点", "vertex"],
    "point":    ["点", "point"],
    "curve":    ["曲线", "curve"],
    "solid":    ["实体", "solid", "shape"],
    "brick":    ["长方体", "brick"],
    "wire":     ["导线", "wire"],
    "port":     ["端口", "port"],
    "material": ["材料", "material"],
    "boundary": ["边界", "boundary"],
    "monitor":  ["监视器", "monitor"],
}

# Geometry entities (face/edge/vertex/point/curve/solid/brick) map almost
# exclusively to API method names, so their presence alone is a strong signal
# the user wants the API. Concept entities (port/material/boundary/monitor/wire)
# are ambiguous — "离散端口" / "waveguide port" are concept queries that FTS +
# TERM_MAP already handle, so we only fire the symbol path for them when the
# user also named an intent verb (e.g. "获取端口名"). This prevents a bare
# concept-entity query from injecting 24 Port* symbols and swamping the real
# Waveguide Port / Discrete Port hits.
GEOMETRY_ENTITIES = frozenset({"face", "edge", "vertex", "point", "curve", "solid", "brick"})
CONCEPT_ENTITIES = frozenset({"port", "material", "boundary", "monitor", "wire"})

# Property words are NOT used to generate method-name patterns — that would
# create phantoms (e.g. 长度 → Length → GetCurveLength, which doesn't exist;
# CST uses GetCurveLimit). They only feed weak_hints for future rerank use.
PROPERTY_HINTS: dict[str, list[str]] = {
    "id":         ["id", "编号", "序号", "标识"],
    "length":     ["长度", "limit", "length"],
    "area":       ["面积", "area"],
    "coordinate": ["坐标", "位置", "coordinate", "position"],
    "number":     ["数量", "个数", "number", "count"],
}

# Verb prefix → glob prefixes. "get" yields two shapes because picked-count
# methods live under GetPicked*/GetNumberOf*.
_PREFIX: dict[str, list[str]] = {
    "get":    ["Get", "Get*Picked*", "Get*NumberOf*"],
    "pick":   ["Pick"],
    "set":    ["Set"],
    "change": ["Change"],
    "create": ["Create"],
    "delete": ["Delete"],
    "export": ["Export"],
}


def analyze_query(query: str) -> QueryAnalysis:
    ql = query.lower()
    intents = {i for i, kws in INTENT_PATTERNS.items() if any(k.lower() in ql for k in kws)}
    entities = {e for e, kws in ENTITY_MAP.items() if any(k.lower() in ql for k in kws)}
    weak = {c for c, kws in PROPERTY_HINTS.items() if any(k.lower() in ql for k in kws)}
    return QueryAnalysis(
        intents=intents,
        entities=entities,
        weak_hints=weak,
        module_hint=infer_module(query),
        has_chinese=bool(re.search(r"[\u4e00-\u9fff]", query)),
        is_api_like=bool(re.search(r"\b(Get|Pick|Set|Change)[A-Z]\w+", query)),
    )


def build_symbol_patterns(analysis: QueryAnalysis) -> list[str]:
    """Generate glob patterns (PascalCase) from intent × entity. Wide recall —
    anti-phantom happens later in match_symbols() against real symbol names.
    """
    if not analysis.entities:
        return []
    prefixes: set[str] = set()
    for intent in analysis.intents & _PREFIX.keys():
        prefixes.update(_PREFIX[intent])
    # No intent recognized but entity present → default to getters (commonest).
    if not prefixes:
        prefixes = {"Get", "Get*Picked*", "Get*NumberOf*"}
    caps = [e.capitalize() for e in analysis.entities]
    return [f"{p}*{c}*" for p in prefixes for c in caps]


# --- symbols.json loader + glob matcher -----------------------------------

@lru_cache(maxsize=1)
def load_symbols() -> tuple[dict[str, list[int]], dict[str, list[int]], dict[str, str]]:
    """Load data/symbols.json into lookup maps.

    Returns (symbol -> [chunk_ids], symbol -> [topic_ids], symbol_lc -> symbol).
    A missing file returns empty dicts — search then degrades gracefully to
    pre-C-lite behavior (no symbol rerank, no crash). Run build_index.py to
    regenerate the sidecar.
    """
    path = DATA_DIR / "symbols.json"
    if not path.exists():
        return {}, {}, {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}, {}, {}
    sym_chunks: dict[str, list[int]] = {}
    sym_topics: dict[str, list[int]] = {}
    sym_lc: dict[str, str] = {}
    for entry in data:
        sym = entry["symbol"]
        sym_chunks.setdefault(sym, []).append(entry["chunk_id"])
        sym_topics.setdefault(sym, []).append(entry["topic_id"])
        sym_lc[sym.lower()] = sym
    return sym_chunks, sym_topics, sym_lc


def match_symbols(patterns: list[str]) -> list[str]:
    """Glob patterns against known symbol names (case-insensitive). Returns
    real symbol names only — anti-phantom by construction: a pattern that
    matches no real symbol (e.g. Get*Length*) yields nothing.
    """
    if not patterns:
        return []
    _chunks, _topics, sym_lc = load_symbols()
    if not sym_lc:
        return []
    hits: list[str] = []
    seen: set[str] = set()
    for p in patterns:
        p_lc = p.lower()
        for lc, sym in sym_lc.items():
            if lc not in seen and fnmatch.fnmatch(lc, p_lc):
                seen.add(lc)
                hits.append(sym)
    return sorted(hits)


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

    # C-lite: analyze the query and, if it is Chinese / API-like / mentions a
    # geometry entity, match glob patterns against the real CST method names
    # in data/symbols.json. Matched symbols do two jobs: (1) get OR-ed into the
    # FTS query so the right chunks are recalled at all, and (2) drive the
    # topic-level rerank below (the workhorse that flips PickFace face id).
    analysis = analyze_query(query)
    # Gate the symbol path. Geometry entities (face/edge/curve/...) map almost
    # exclusively to API method names, so their presence alone is an API signal.
    # Concept entities (port/material/boundary/monitor/wire) are ambiguous: a
    # bare "离散端口" / "waveguide port" is a concept query FTS + TERM_MAP
    # already handle, so we only fire for them when the user also named an
    # intent verb or an API-like identifier. This keeps Port* symbol injection
    # from swamping real Waveguide/Discrete Port concept hits.
    use_symbols = (
        analysis.is_api_like
        or analysis.intents
        or bool(analysis.entities & GEOMETRY_ENTITIES)
    )
    matched_symbols: list[str] = []
    if use_symbols:
        matched_symbols = match_symbols(build_symbol_patterns(analysis))
    if matched_symbols:
        sym_clauses = " OR ".join(f'"{_fts_escape_phrase(s)}"' for s in matched_symbols[:8])
        fts_query = f"({fts_query}) OR {sym_clauses}"

    # Resolve matched symbols → sets of chunk/topic ids for the rerank loop.
    sym_chunks_map, sym_topics_map, _ = load_symbols()
    boost_topic_ids: set[int] = set()
    boost_chunk_ids: set[int] = set()
    for s in matched_symbols:
        boost_topic_ids.update(sym_topics_map.get(s, []))
        boost_chunk_ids.update(sym_chunks_map.get(s, []))
    matched_symbols_lc = {s.lower() for s in matched_symbols}

    # FTS5 bm25 returns smaller (more negative) = better. We negate so larger
    # score = better, then add boosts as positive deltas.
    boost_title_exact = float(search_cfg.get("boost_title_exact", 3.0))
    boost_title_token = float(search_cfg.get("boost_title_token", 1.5))
    boost_heading = float(search_cfg.get("boost_heading_path", 1.0))
    boost_module = float(search_cfg.get("boost_module_inferred", 1.0))
    boost_sym_topic = float(search_cfg.get("boost_symbol_topic", 6.0))
    boost_sym_chunk = float(search_cfg.get("boost_symbol_chunk", 4.0))
    boost_method_in_text = float(search_cfg.get("boost_method_in_text", 5.0))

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

        # C-lite symbol rerank. Topic-level is the workhorse: the face methods
        # GetFaceIdFromPoint (chunk 14142) and PickFaceFromId (chunk 14136)
        # share topic 2385 ("Pick Object") but live in different chunks — only
        # the topic boost co-locates them. Chunk boost is a weaker second tier
        # for the case where a method's own topic wasn't matched. The
        # exact-method-name-in-text boost is an independent signal that stacks
        # on top of either. The short/title-only demotion kills 60-char nav
        # fragments that otherwise ride generic title-token matches to the top.
        text_lc = (r["text"] or "").lower()
        if r["topic_id"] in boost_topic_ids:
            base += boost_sym_topic
        elif r["chunk_id"] in boost_chunk_ids:
            base += boost_sym_chunk
        if matched_symbols_lc and any(s in text_lc for s in matched_symbols_lc):
            base += boost_method_in_text
        if len(text_lc.strip()) < 80:
            base -= 2.0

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
        analysis = analyze_query(args.query)
        matched = match_symbols(build_symbol_patterns(analysis))
        print(json.dumps({
            "query": args.query,
            "expanded": expand_query(args.query),
            "analysis": {
                "intents": sorted(analysis.intents),
                "entities": sorted(analysis.entities),
                "weak_hints": sorted(analysis.weak_hints),
                "module_hint": analysis.module_hint,
                "has_chinese": analysis.has_chinese,
                "is_api_like": analysis.is_api_like,
            },
            "matched_symbols": matched,
            "hits": hits,
        }, ensure_ascii=False, indent=2))
    else:
        print_human(hits, args.query)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
