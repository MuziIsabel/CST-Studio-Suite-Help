# CST Studio Suite Help

**Search your local CST Studio Suite documentation from your AI agent — with citations.**

This is an agent Skill (built on the open [SKILL.md](https://developers.openai.com/codex/skills)
format that Cursor, Codex CLI, Claude Code, and others all read) that lets the
AI answer CST Studio Suite questions by searching the help docs already installed
on your machine, then citing the local source. It runs entirely offline: no CST
content is ever uploaded or redistributed.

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
full-text index. When you ask a CST question in your AI assistant, the agent
searches the index, reads the most relevant excerpt, and answers with a
citation to the local page. See [`reference.md`](./reference.md) for the full
architecture, schema, and ranking details.

All CST vendor text stays on your machine. Only the generated `cst_help_<version>.sqlite`
index lives inside the Skill directory, and it is gitignored.

## Prerequisites

- **Windows** (the Skill is Windows-first; on macOS/Linux it still runs if you
  pass `--help-root` to point it at a mounted CST install).
- **CST Studio Suite** installed locally — the help docs ship with it under
  `C:\Program Files (x86)\CST Studio Suite <YEAR>\Online Help`. Tested against
  2023; later versions auto-detect.
- **Python 3.8+** on your `PATH` (`python --version`).
- **git** on your `PATH`.
- An AI coding assistant that discovers skills via the open `SKILL.md` format
  (Cursor, Codex CLI, Claude Code, and others).

## Install

Two ways to install. **Option A** is the easiest: copy the block to any AI
assistant and let it do the install. **Option B** is the same steps by hand.

### Option A — Install via any AI agent (recommended)

Copy everything in the block below and paste it to your AI assistant (Cursor,
Codex CLI, Claude Code, etc.). It will figure out where your tool reads skills
from, clone the repo there, run the installer, and report back.

```text
Install the "cst-studio-suite-help" agent Skill into the global skills
directory you can read and discover skills from. The Skill lets you answer
CST Studio Suite questions by searching the user's locally installed CST
help docs — fully offline, with citations to the local source pages.

You know where your tool reads skills from — its own configuration or
context tells you the directory. Use that directory; create it first if it
does not exist.

Steps:

1. Clone the repo into your global skills directory:
   git clone https://github.com/MuziIsabel/CST-Studio-Suite-Help.git <your-skills-dir>/cst-studio-suite-help

2. Run the installer from the cloned directory:
   python <your-skills-dir>/cst-studio-suite-help/install.py
   - On macOS/Linux, or if CST is not under C:\Program Files, also pass:
     --help-root "<path to your CST Online Help folder>"
   - Always quote any path that contains spaces.

3. Report the result back to me:
   - On success: confirm the Skill is installed, and tell me to restart this
     tool so it re-scans the skills directory.
   - On failure (CST not found, Python < 3.8, git/python missing): paste the
     installer's exact error message and stop — do not guess a fix.

Requirements: Windows recommended (CST help must be installed locally),
Python 3.8+ on PATH, git on PATH. The install is fully offline and never
uploads or redistributes CST vendor content — it only builds a local SQLite
FTS5 index from the user's own help files.
```

### Option B — Install manually

Clone the repo into your tool's global skills directory, then run the
one-command installer. `<your-skills-dir>` is wherever your tool reads skills
from (e.g. `~/.cursor/skills`, `~/.codex/skills`, `~/.claude/skills`):

```powershell
git clone https://github.com/MuziIsabel/CST-Studio-Suite-Help.git "<your-skills-dir>/cst-studio-suite-help"
python "<your-skills-dir>/cst-studio-suite-help/install.py"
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

Restart your tool after the install so it picks up the new Skill.

## Usage

In your AI assistant, just ask a CST question in agent mode. The Skill
auto-triggers on CST terms in English or Chinese:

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
del "<your-skills-dir>\cst-studio-suite-help\data\cst_help_*.sqlite"
python install.py
```

## Troubleshooting

| Symptom | Fix |
|---|---|
| `CST help root not found` | Pass `--help-root "C:\...\Online Help"` explicitly. |
| Self-test returns no hits | The build succeeded but the index is empty — re-run `install.py`, or check `data/cst_help_<version>.sqlite` exists and is non-trivially sized. |
| `Python 3.8+ required` | Upgrade Python (`python --version`), or use a version manager like `pyenv`. |
| Skill doesn't trigger in your tool | Restart the tool after install so it re-scans the skills directory. |
| Search misses a Chinese term | The bilingual map lives in `scripts/search.py` (`TERM_MAP`); open an issue or PR to add a mapping. |

## License

[MIT](./LICENSE) — © 2026 MuziIsabel.

Contributions welcome. Please open an issue first to discuss non-trivial changes.
Keep all PRs free of any CST vendor content — only scripts, docs, and config
templates belong in this repo.
