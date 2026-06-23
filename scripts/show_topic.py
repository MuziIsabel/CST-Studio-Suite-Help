#!/usr/bin/env python3
"""show_topic.py — print a clean Markdown excerpt for a topic or chunk.

Reads the index built by build_index.py. Use the chunk_id returned by
search.py to read exactly one chunk, or topic_id to read the whole topic
(with optional context-chunks window).

Output is plain Markdown to the agent's terminal — keep it concise so the
Skill stays useful in AI context windows.

Usage:
  python show_topic.py --chunk-id 5668
  python show_topic.py --topic-id 944
  python show_topic.py --topic-id 944 --context-chunks 2
  python show_topic.py --chunk-id 5668 --json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import (  # noqa: E402
    TABLE_CHUNKS,
    TABLE_TOPICS,
    configure_text_output,
    connect_db,
)


def _load_chunk(conn, chunk_id: int):
    row = conn.execute(
        f"""
        SELECT c.id AS chunk_id, c.topic_id, c.chunk_index, c.heading_path,
               c.text, t.module, t.title, t.toc_path, t.abs_path, t.rel_path
        FROM {TABLE_CHUNKS} AS c
        JOIN {TABLE_TOPICS} AS t ON t.id = c.topic_id
        WHERE c.id = ?
        """,
        (chunk_id,),
    ).fetchone()
    return row


def _load_topic(conn, topic_id: int):
    topic = conn.execute(
        f"SELECT * FROM {TABLE_TOPICS} WHERE id = ?", (topic_id,)
    ).fetchone()
    if topic is None:
        return None, []
    chunks = conn.execute(
        f"""
        SELECT id, chunk_index, heading_path, text
        FROM {TABLE_CHUNKS}
        WHERE topic_id = ?
        ORDER BY chunk_index
        """,
        (topic_id,),
    ).fetchall()
    return topic, chunks


def render_chunk_markdown(chunk_row, context_chunks: list = None) -> str:
    """Render one chunk (plus optional context window) as Markdown."""
    lines: list[str] = []
    title = chunk_row["title"] or "(untitled)"
    module = chunk_row["module"] or ""
    toc = chunk_row["toc_path"] or ""
    heading = chunk_row["heading_path"] or ""
    abs_path = chunk_row["abs_path"] or ""

    lines.append(f"# {title}")
    if module:
        lines.append(f"*Module*: `{module}`")
    if toc:
        lines.append(f"*TOC*: {toc}")
    if heading:
        lines.append(f"*Section*: {heading}")
    lines.append(f"*Source*: `{abs_path}`")
    lines.append("")

    # The requested chunk first.
    lines.append(f"## chunk {chunk_row['chunk_id']}")
    lines.append(chunk_row["text"] or "")
    lines.append("")

    # Optional context chunks (neighbors of the same topic).
    if context_chunks:
        lines.append("## nearby chunks")
        for c in context_chunks:
            label = f"chunk {c['id']}"
            if c["heading_path"]:
                label += f" — {c['heading_path']}"
            lines.append(f"### {label}")
            lines.append(c["text"] or "")
            lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def render_topic_markdown(topic_row, chunks: list) -> str:
    """Render a full topic as Markdown."""
    lines: list[str] = []
    title = topic_row["title"] or "(untitled)"
    module = topic_row["module"] or ""
    toc = topic_row["toc_path"] or ""
    summary = topic_row["summary"] or ""
    abs_path = topic_row["abs_path"] or ""

    lines.append(f"# {title}")
    if module:
        lines.append(f"*Module*: `{module}`")
    if toc:
        lines.append(f"*TOC*: {toc}")
    lines.append(f"*Source*: `{abs_path}`")
    lines.append(f"*Chunks*: {len(chunks)}")
    lines.append("")

    if summary:
        lines.append(f"> {summary}")
        lines.append("")

    for c in chunks:
        label = f"chunk {c['id']}"
        if c["heading_path"]:
            label += f" — {c['heading_path']}"
        lines.append(f"## {label}")
        lines.append(c["text"] or "")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def main() -> int:
    configure_text_output()
    parser = argparse.ArgumentParser(description="Show a CST help topic or chunk as Markdown.")
    g = parser.add_mutually_exclusive_group(required=True)
    g.add_argument("--chunk-id", type=int, help="Show a single chunk by id.")
    g.add_argument("--topic-id", type=int, help="Show a full topic by id.")
    parser.add_argument("--context-chunks", type=int, default=0,
                        help="With --chunk-id only: also show N neighbor chunks from the same topic. "
                             "Ignored (with a warning) when used with --topic-id.")
    parser.add_argument("--max-chunks", type=int, default=0,
                        help="With --topic-id only: render only the first N chunks (0 = all).")
    parser.add_argument("--json", action="store_true", help="Emit JSON instead of Markdown.")
    args = parser.parse_args()

    try:
        conn = connect_db(read_only=True)
    except FileNotFoundError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    if args.chunk_id is not None:
        row = _load_chunk(conn, args.chunk_id)
        if row is None:
            print(f"No chunk with id {args.chunk_id}.", file=sys.stderr)
            return 1
        ctx = []
        if args.context_chunks > 0:
            # Fetch neighbors by chunk_index within the same topic.
            topic_id = row["topic_id"]
            cur_idx = row["chunk_index"]
            ctx = conn.execute(
                f"""
                SELECT id, chunk_index, heading_path, text
                FROM {TABLE_CHUNKS}
                WHERE topic_id = ? AND id != ?
                ORDER BY ABS(chunk_index - ?)
                LIMIT ?
                """,
                (topic_id, args.chunk_id, cur_idx, args.context_chunks),
            ).fetchall()
            # Re-sort by chunk_index for readability.
            ctx = sorted(ctx, key=lambda r: r["chunk_index"])
        if args.json:
            payload = {
                "kind": "chunk",
                "chunk_id": row["chunk_id"],
                "topic_id": row["topic_id"],
                "module": row["module"],
                "title": row["title"],
                "toc_path": row["toc_path"],
                "heading_path": row["heading_path"],
                "abs_path": row["abs_path"],
                "rel_path": row["rel_path"],
                "text": row["text"],
                "context_chunks": [dict(c) for c in ctx],
            }
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print(render_chunk_markdown(row, ctx))
        return 0

    # topic branch
    topic, chunks = _load_topic(conn, args.topic_id)
    if topic is None:
        print(f"No topic with id {args.topic_id}.", file=sys.stderr)
        return 1
    # --context-chunks is a --chunk-id modifier. With --topic-id it does not
    # mean "add N context chunks" (a topic already renders all its chunks);
    # warn and ignore so the old combined behavior can no longer silently
    # truncate a topic. Use --max-chunks to cap a topic.
    if args.context_chunks > 0:
        print(
            "warning: --context-chunks applies to --chunk-id and is ignored with "
            "--topic-id; use --max-chunks to limit a topic.",
            file=sys.stderr,
        )
    # --max-chunks caps the topic to its first N chunks (by chunk_index, which
    # _load_topic already sorts by). 0 (default) renders the whole topic.
    if args.max_chunks > 0:
        chunks = chunks[: args.max_chunks]
    if args.json:
        payload = {
            "kind": "topic",
            "topic_id": topic["id"],
            "module": topic["module"],
            "title": topic["title"],
            "toc_path": topic["toc_path"],
            "abs_path": topic["abs_path"],
            "rel_path": topic["rel_path"],
            "summary": topic["summary"],
            "chunks": [dict(c) for c in chunks],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(render_topic_markdown(topic, chunks))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
