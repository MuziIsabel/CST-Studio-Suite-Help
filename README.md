# CST Studio Suite Help

**Search your local CST Studio Suite documentation from Cursor's AI agent — with citations.**

This is a [Cursor Agent Skill](https://docs.cursor.com/) that lets the AI answer
CST Studio Suite questions by searching the help docs already installed on your
machine, then citing the local source. It runs entirely offline: no CST content
is ever uploaded or redistributed.

> **Trademark notice:** *CST Studio Suite* is a product of Dassault Systèmes /
> SIMULIA. This is an independent, community Skill. It is not affiliated with,
endorsed by, or supported by Dassault Systèmes. "CST" and "CST Studio Suite"
are trademarks of their respective owners. The Skill never redistributes CST
content — every install builds its index from your own local help files.

---

## How it works

The Skill walks your local CST help install (RoboHelp WebHelp, Sphinx Python
API docs, and standalone FEST3D / SPARK3D / IdEM HTML), parses each topic with
the Python standard library, and builds a [SQLite FTS5](https://www.sqlite.org/fts5.html)
full-text index. When you ask a CST question in Cursor, the agent searches the
index, reads the most relevant excerpt, and answers with a citation to the local
page. See [`reference.md`](./reference.md) for the full architecture, schema,
and ranking details.

All CST vendor text stays on your machine. Only the generated `cst_help_<version>.sqlite`
index lives inside the Skill directory, and it is gitignored.

## Prerequisites

- **Windows** (the Skill is Windows-first; on macOS/Linux it still runs if you
  pass `--help-root` to point it at a mounted CST install).
- **CST Studio Suite** installed locally — the help docs ship with it under
  `C:\Program Files (x86)\CST Studio Suite <YEAR>\Online Help`. Tested against
  2023; later versions auto-detect.
- **Python 3.8+** on your `PATH` (`python --version`).
- **Cursor** with agent mode enabled.

## Install

Clone the repo into your Cursor skills directory, then run the one-command
installer:

```powershell
git clone https://github.com/MuziIsabel/CST-Studio-Suite-Help.git "$HOME\.cursor\skills\cst-studio-suite-help"
python "$HOME\.cursor\skills\cst-studio-suite-help\install.py"
```

`install.py` will:

1. Locate your CST Studio Suite help install automatically.
2. Detect the version and write it into `data/config.json`.
3. Build the SQLite FTS5 index.
4. Run a self-test (`waveguide port`) and print a sample hit.

If auto-detection fails, point it at the help root explicitly:

```powershell
python install.py --help-root "C:\Program Files (x86)\CST Studio Suite 2023\Online Help"
```

Restart Cursor after the install so it picks up the new Skill.

## Usage

In Cursor, just ask a CST question in agent mode. The Skill auto-triggers on CST
terms in English or Chinese:

- "How do I set up a waveguide port in CST?"
- "What's the difference between hexahedral and tetrahedral mesh?"
- "波导端口怎么设置？"
- "边界条件和网格自适应有什么关系？"

The agent will search the index, read the most relevant excerpt, and answer with
a citation like:

> Source: `Waveguide Port` — `C:\Program Files (x86)\...\3D\...\waveguide_port.htm`

You can also run the underlying CLIs directly (see `SKILL.md` for the full
workflow):

```powershell
python scripts/search.py "waveguide port" --top 8 --json
python scripts/show_topic.py --chunk-id 12
python scripts/open_topic.py --topic-id 5
```

## Rebuild / update

Re-run the installer whenever your CST help install changes or after a Skill
update — it rebuilds the index atomically (temp file + `os.replace`, so a failed
build never leaves a half-populated index):

```powershell
python install.py
```

To force a completely fresh build, delete the index first:

```powershell
del "$HOME\.cursor\skills\cst-studio-suite-help\data\cst_help_*.sqlite"
python install.py
```

## Troubleshooting

| Symptom | Fix |
|---|---|
| `CST help root not found` | Pass `--help-root "C:\...\Online Help"` explicitly. |
| Self-test returns no hits | The build succeeded but the index is empty — re-run `install.py`, or check `data/cst_help_<version>.sqlite` exists and is non-trivially sized. |
| `Python 3.8+ required` | Upgrade Python (`python --version`), or use a version manager like `pyenv`. |
| Skill doesn't trigger in Cursor | Restart Cursor after install so it re-scans the skills directory. |
| Search misses a Chinese term | The bilingual map lives in `scripts/search.py` (`TERM_MAP`); open an issue or PR to add a mapping. |

## License

[MIT](./LICENSE) — © 2026 MuziIsabel.

Contributions welcome. Please open an issue first to discuss non-trivial changes.
Keep all PRs free of any CST vendor content — only scripts, docs, and config
templates belong in this repo.
