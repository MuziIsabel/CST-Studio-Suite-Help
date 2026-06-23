---
name: cst-studio-suite-help
description: Query and cite the user's local CST Studio Suite help documentation. Use for any CST Studio Suite question covering usage, simulation setup, solvers, ports (waveguide, discrete, plane wave), mesh and mesh adaptation, materials, boundary conditions, monitors, farfield, post-processing, VBA macros and scripting, or the CST Python API. Triggers on CST Studio Suite terms in English or Chinese (e.g. 波导端口, 离散端口, 边界条件, 网格, 求解器, 宏, VBA, Python API).
---

# CST Studio Suite Help Skill

Answer CST Studio Suite questions by searching the user's locally installed help
documentation, then cite the local source. The Skill keeps all CST vendor content on
the user's machine; it only stores scripts, config, and a locally generated SQLite FTS5
index. Never copy CST help text into this repository.

Paths below use `~` to mean the user's home directory — on Windows this is
`C:\Users\<username>`. Run the commands in PowerShell (Cursor's default on
Windows) so `~` expands.

## Install Layout

```text
~/.cursor/skills/cst-studio-suite-help/
├─ SKILL.md            (this file)
├─ reference.md        (help architecture + retrieval workflow details)
├─ install.py          (one-command setup: locate CST + build index + self-test)
├─ scripts\
│  ├─ locate_cst.py    (find the CST help root)
│  ├─ build_index.py   (build SQLite FTS5 index)
│  ├─ search.py        (ranked search CLI)
│  ├─ show_topic.py    (clean Markdown excerpt CLI)
│  └─ open_topic.py    (open original page in browser)
└─ data\
   ├─ config.json
   └─ cst_help_<version>.sqlite   (generated; gitignored)
```

## Workflow

Always quote every Windows path that contains spaces — the CST install path lives
under `C:\Program Files (x86)\...` and contains spaces and parentheses. The
Skill's own script paths contain no spaces, so they need no quotes.

### 1. Ensure the local index exists

First-time setup (run once after cloning):

```powershell
python ~/.cursor/skills/cst-studio-suite-help/install.py
```

`install.py` locates the CST help root, builds the SQLite FTS5 index, and runs a
self-test. Re-run it whenever the help install changes or after parser/schema
updates. You may also call the steps individually:

```powershell
python ~/.cursor/skills/cst-studio-suite-help/scripts/locate_cst.py
python ~/.cursor/skills/cst-studio-suite-help/scripts/build_index.py
```

If `locate_cst.py` prints the default CST path, `build_index.py` will pick it up
automatically.

### 2. Search before answering

```powershell
python ~/.cursor/skills/cst-studio-suite-help/scripts/search.py "waveguide port" --top 8
python ~/.cursor/skills/cst-studio-suite-help/scripts/search.py "离散端口" --top 8
```

`search.py` expands common Chinese CST terms to English before FTS, returns
ranked hits with `id`, `topic_id`, `module`, `title`, `heading_path`, `snippet`,
and `local_path`. Prefer `--json` for agent consumption.

### 3. Read the most relevant excerpt

```powershell
python ~/.cursor/skills/cst-studio-suite-help/scripts/show_topic.py --chunk-id 12
python ~/.cursor/skills/cst-studio-suite-help/scripts/show_topic.py --topic-id 5 --context-chunks 2
```

Read only what you need — do not dump whole topics.

### 4. Answer with citations

For every CST-specific claim, cite the local help source in this form:

> Source: `<topic title>` — `<local path>`

Keep excerpts short. Quote at most a sentence or two per claim. Do not paste
large blocks of CST vendor text into the answer or into any project file.

### 5. Optional: open the original page

```powershell
python ~/.cursor/skills/cst-studio-suite-help/scripts/open_topic.py --topic-id 5
```

Useful when the user wants to see full context, screenshots, or interactive
examples that are not captured in the index.

## Behavior Rules

- **Search first** for any CST-specific detail before answering from memory.
- **Cite local path** for every CST-specific claim.
- **Short excerpts only** — keep the index useful for AI context.
- **Bilingual**: accept English or Chinese questions; the search step expands
  Chinese CST terms (`波导端口`→`waveguide port`, `离散端口`→`discrete port`,
  `边界条件`→`boundary conditions`, `网格`→`mesh`, `求解器`→`solver`,
  `宏`→`macro`/`VBA`).
- **Ask for clarification** only when top hits split across incompatible CST
  contexts (e.g. 3D vs PCB vs VBA meaning of the same term).
- **Never modify or copy** the original CST installation directory.

See `reference.md` for the help architecture, parser rules, and ranking details.
