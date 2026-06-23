#!/usr/bin/env python3
"""open_topic.py — open an indexed CST help topic in the user's browser.

Resolves the original local path from a topic_id (or chunk_id) and launches
the default browser via webbrowser.open(). Always prints the resolved path
even if the launch fails, so the user can open it manually.

Usage:
  python open_topic.py --topic-id 944
  python open_topic.py --chunk-id 5668
  python open_topic.py --topic-id 944 --dry-run   # print path only, no launch
"""

from __future__ import annotations

import argparse
import sys
import webbrowser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import (  # noqa: E402
    TABLE_CHUNKS,
    TABLE_TOPICS,
    configure_text_output,
    connect_db,
    to_file_uri,
)


def resolve_path(conn, topic_id: int | None, chunk_id: int | None) -> str | None:
    if topic_id is not None:
        row = conn.execute(
            f"SELECT abs_path FROM {TABLE_TOPICS} WHERE id = ?", (topic_id,)
        ).fetchone()
    else:
        row = conn.execute(
            f"""
            SELECT t.abs_path AS abs_path
            FROM {TABLE_CHUNKS} AS c
            JOIN {TABLE_TOPICS} AS t ON t.id = c.topic_id
            WHERE c.id = ?
            """,
            (chunk_id,),
        ).fetchone()
    if row is None:
        return None
    return row["abs_path"]


def main() -> int:
    configure_text_output()
    parser = argparse.ArgumentParser(description="Open an indexed CST help topic in the browser.")
    g = parser.add_mutually_exclusive_group(required=True)
    g.add_argument("--topic-id", type=int)
    g.add_argument("--chunk-id", type=int)
    parser.add_argument("--dry-run", action="store_true",
                        help="Print the resolved path without launching a browser.")
    args = parser.parse_args()

    try:
        conn = connect_db(read_only=True)
    except FileNotFoundError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    abs_path = resolve_path(conn, args.topic_id, args.chunk_id)
    conn.close()
    if not abs_path:
        what = f"topic_id={args.topic_id}" if args.topic_id is not None else f"chunk_id={args.chunk_id}"
        print(f"ERROR: no path found for {what}.", file=sys.stderr)
        return 1

    if not Path(abs_path).exists():
        print(f"WARNING: indexed path no longer exists on disk: {abs_path}", file=sys.stderr)

    print(abs_path)
    if args.dry_run:
        return 0

    uri = to_file_uri(abs_path)
    try:
        opened = webbrowser.open(uri)
    except Exception as exc:
        print(f"WARNING: browser launch failed ({exc}). Path printed above.", file=sys.stderr)
        return 0
    if not opened:
        print("WARNING: webbrowser.open() reported failure. Path printed above.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
