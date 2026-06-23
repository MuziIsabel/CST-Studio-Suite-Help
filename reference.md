# CST Studio Suite Help — Reference

Technical reference for the `cst-studio-suite-help` Skill: source corpus layout,
parser rules, SQLite/FTS5 schema, query strategy, and ranking.

## Source Corpus

Default root (extensible in `locate_cst.py`):

```text
C:\Program Files (x86)\CST Studio Suite 2023\Online Help
```

Three document systems coexist under this root.

### 1. RoboHelp WebHelp (main corpus)

- Module root: `Online Help\mergedProjects\*`
- Modules observed in CST 2023:
  `3D`, `CHI`, `DES`, `EXP_CBL`, `EXP_DES`, `EXP_HF`, `EXP_LF`, `EXP_MP`,
  `EXP_PCB`, `EXP_PD`, `Filter_Designer_3D`, `PCB`, `Python`, `VBA_3D`, `VBA_DES`
- Topic files: `.htm`
- Per-page metadata embedded inline:
  - `addTocInfo("...\\...\\...")` — TOC breadcrumb path
  - `AddMasterBreadcrumbs(...)` — legacy breadcrumb markup (boilerplate)
- Module-level metadata under `whxdata\`:
  - `whtoc_xml.js` — table of contents
  - `whtdata0_xml.js`, `whidata0_xml.js` — TOC/index data
  - `topictable_0_xml.js` — topic id → relative URL map

### 2. Sphinx Python API docs

- Root: `Online Help\Python`
- Entry: `main.html`
- Useful extras: `genindex.html`, `py-modindex.html`, `searchindex.js`
- Topic body files: `source\*.html`

### 3. Independent HTML docs

- `Online Help\FEST3D` — flat `.html` topic files
- `Online Help\SPARK3D` — flat `.html` topic files (filenames may contain spaces)
- `Online Help\IdEM` — flat `.html` / `.htm` topic files

## Exclusion Rules

The indexer skips:

- Images and icon folders (`image\`, `icon_images\`, `*.png`, `*.gif`, `*.jpg`,
  `*.svg`, `*.ico`)
- CSS / JS runtime assets (`*.css`, `wh*.js`, `whmsg.js`, `whver.js`,
  `whutils.js`, `whproxy.js`, `whlang.js`, `whtopic.js`, `*.js`)
- RoboHelp runtime data folders: `whgdata`, `whdata`; `whxdata` metadata is
  useful for future enrichment, but v1 does not index it as prose
- Sphinx runtime assets: `_static`, `_sources`, `*.inv`, `searchindex.js`
- Binaries, archives, fonts (`*.pdf`, `*.zip`, `*.woff*`, `*.ttf`)
- Cache / navigation files with no readable prose

## Parser Strategy

Pure Python standard library:

- `html.parser.HTMLParser` for body extraction
- `re` + `html` for entity decoding and RoboHelp JS-wrapped string parsing
- `sqlite3` (built-in FTS5) for indexing

Extraction rules:

1. Capture `<title>` as the topic title; fall back to first `<h1>`.
2. Drop `<script>`, `<style>`, `<head>` boilerplate.
3. For RoboHelp pages: parse the inline `addTocInfo("a\nb\nc")` call to recover
   the TOC breadcrumb path; store as `toc_path` and use the last segment as a
   title fallback if `<title>` is empty.
4. Keep headings, paragraphs, list items, table cells, `<pre>` / `<code>`.
5. Normalize whitespace; collapse runs of `\s+` to a single space inside
   paragraphs; preserve newlines inside `<pre>`.
6. Split long pages into chunks:
   - Primary split: by top-level heading (`<h1>`, `<h2>`, `<h3>`).
   - Secondary split: any chunk over `CHUNK_MAX_CHARS` (default 1500) is split
     again on paragraph boundaries; trailing remainder forms its own chunk.
7. Each chunk stores its `heading_path` (concatenation of ancestor headings up
   to that chunk) to support precise citations.

## SQLite Schema

```sql
CREATE TABLE sources (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,           -- e.g. 'robohelp_3D', 'sphinx_python', 'fest3d'
  root_path TEXT NOT NULL,
  kind TEXT NOT NULL             -- 'robohelp' | 'sphinx' | 'standalone'
);

CREATE TABLE topics (
  id INTEGER PRIMARY KEY,
  source_id INTEGER NOT NULL,
  module TEXT,                   -- '3D', 'PCB', 'VBA_3D', 'Python', 'FEST3D', ...
  title TEXT NOT NULL,
  toc_path TEXT,                 -- breadcrumb from addTocInfo
  rel_path TEXT NOT NULL,        -- path relative to help root
  abs_path TEXT NOT NULL,        -- absolute path for open_topic
  summary TEXT,                  -- first paragraph (truncated)
  mtime REAL,
  digest TEXT,                   -- sha1(text) for incremental rebuild
  FOREIGN KEY(source_id) REFERENCES sources(id)
);

CREATE TABLE chunks (
  id INTEGER PRIMARY KEY,
  topic_id INTEGER NOT NULL,
  chunk_index INTEGER NOT NULL,
  heading_path TEXT,             -- '3D Simulation > Ports > Waveguide Port'
  text TEXT NOT NULL,
  FOREIGN KEY(topic_id) REFERENCES topics(id)
);

CREATE VIRTUAL TABLE chunks_fts USING fts5(
  topic_id UNINDEXED,
  title,
  module,
  toc_path,
  heading_path,
  text,
  tokenize='unicode61 remove_diacritics 2'
);
```

Notes:

- The FTS table is **populated explicitly** (standalone, not external-content),
  copying the matching fields at insert time. This avoids multi-table
  external-content awkwardness and keeps the FTS query simple.
- **`chunks_fts.rowid` is set explicitly equal to `chunks.id`** at insert time
  (the builder inserts the chunk row first, captures its rowid, then inserts
  the FTS row with that same rowid). Search joins via
  `chunks_fts.rowid = chunks.id`. Do NOT add a separate `chunk_id` UNINDEXED
  column — earlier builds did and the FTS shadow tables corrupted.
- `digest` enables future incremental rebuild without changing the parser
  contract (the schema is stable; only the build mode changes).

## Query Strategy

1. Normalize query (trim, collapse whitespace).
2. Expand bilingual CST terms (see `TERM_MAP` in `search.py`):
   - `波导端口` → `waveguide port`
   - `离散端口` → `discrete port`
   - `边界条件` → `boundary conditions`
   - `网格` → `mesh`
   - `求解器` → `solver`
   - `宏` → `macro VBA`
   - `边界` → `boundary`
   - `材料` → `material`
   - `监视器` → `monitor`
3. Build FTS5 query: OR of quoted phrases plus individual tokens.
4. Rank by `bm25(chunks_fts)` plus light boosts:
   - title exact match: +3.0
   - title token match: +1.5
   - heading_path match: +1.0
   - module preference when inferred from query
     (`python`→Python module, `vba`/`宏`→VBA_*, `pcb`→PCB, `3d`→3D): +1.0
5. Return top N hits, each with `id` (chunk id), `topic_id`, `module`, `title`,
   `heading_path`, `snippet` (first ~240 chars around best match), `local_path`.

## Ranking Caveats

- SQLite FTS `unicode61` tokenization is English-oriented. Chinese queries are
  expanded to English **before** FTS — never rely on FTS to tokenize Chinese
  characters directly.
- Snippets use FTS `highlight()`/`snippet()` where available; otherwise we fall
  back to a manual windowed excerpt.

## Reproducibility & Safety

- The generated `cst_help_<version>.sqlite` lives only in
  `~/.cursor/skills/cst-studio-suite-help/data/` (the user's own machine) and is
  never committed; each user builds it from their own CST install via
  `install.py`.
- The original CST install directory is read-only; the indexer never writes to
  it and never copies vendor files into the repo.
- A rebuild replaces the database atomically (write to temp file, then
  `os.replace`) so a failed build never leaves a half-populated index.

## Future Enhancements

- Embedding / hybrid semantic retrieval behind the same `chunks` table.
- OCR for screenshots with caption linking.
- Multi-version CST install selection.
- Incremental rebuild by `digest` (only re-parse changed files).
- Table → Markdown conversion for matrix-heavy topics.
