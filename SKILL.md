---
name: cst-help
description: Query and cite the user's local CST Studio Suite 2023 help documentation. Use for any CST Studio Suite question covering usage, simulation setup, solvers, ports (waveguide, discrete, plane wave), mesh and mesh adaptation, materials, boundary conditions, monitors, farfield, post-processing, VBA macros and scripting, or the CST Python API. Triggers on CST Studio Suite terms in English or Chinese (e.g. 波导端口, 离散端口, 边界条件, 网格, 求解器, 宏, VBA, Python API).
---

# CST Help Skill

Answer CST Studio Suite 2023 questions by searching the user's locally installed help
documentation, then cite the local source. The Skill keeps all CST vendor content on
the user's machine; it only stores scripts, config, and a locally generated SQLite FTS5
index. Never copy CST help text into this repository.

## Install Layout

```text
C:\Users\78539\.cursor\skills\cst-help\
├─ SKILL.md            (this file)
├─ reference.md        (help architecture + retrieval workflow details)
├─ scripts\
│  ├─ locate_cst.py    (find the CST help root)
│  ├─ build_index.py   (build SQLite FTS5 index)
│  ├─ search.py        (ranked search CLI)
│  ├─ show_topic.py    (clean Markdown excerpt CLI)
│  └─ open_topic.py    (open original page in browser)
└─ data\
   ├─ config.json
   └─ cst_help_2023.sqlite   (generated; gitignored)
```

## Workflow

Always quote every Windows path in commands — the CST install path contains
spaces and parentheses.

### 1. Ensure the local index exists

```powershell
python "C:\Users\78539\.cursor\skills\cst-help\scripts\locate_cst.py"
python "C:\Users\78539\.cursor\skills\cst-help\scripts\build_index.py"
```

If `locate_cst.py` already printed the default CST 2023 path, `build_index.py`
will pick it up automatically. Rebuild only when the help install changes or
after parser/schema updates.

### 2. Search before answering

```powershell
python "C:\Users\78539\.cursor\skills\cst-help\scripts\search.py" "waveguide port" --top 8
python "C:\Users\78539\.cursor\skills\cst-help\scripts\search.py" "离散端口" --top 8
```

`search.py` expands common Chinese CST terms to English before FTS, returns
ranked hits with `id`, `topic_id`, `module`, `title`, `heading_path`, `snippet`,
and `local_path`. Prefer `--json` for agent consumption.

### 3. Read the most relevant excerpt

```powershell
python "C:\Users\78539\.cursor\skills\cst-help\scripts\show_topic.py" --chunk-id 12
python "C:\Users\78539\.cursor\skills\cst-help\scripts\show_topic.py" --topic-id 5 --context-chunks 2
```

Read only what you need — do not dump whole topics.

### 4. Answer with citations

For every CST-specific claim, cite the local help source in this form:

> Source: `<topic title>` — `<local path>`

Keep excerpts short. Quote at most a sentence or two per claim. Do not paste
large blocks of CST vendor text into the answer or into any project file.

### 5. Optional: open the original page

```powershell
python "C:\Users\78539\.cursor\skills\cst-help\scripts\open_topic.py" --topic-id 5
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
