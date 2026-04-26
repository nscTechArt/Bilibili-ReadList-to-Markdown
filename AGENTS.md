# Repository Guidelines

## Project Structure & Module Organization

This repository contains a single Python CLI tool for exporting Bilibili readlists to Markdown.

- `bilibili_readlist_exporter.py`: main application module, including CLI parsing, Bilibili API access, requests/BeautifulSoup HTML fallback parsing, image downloading, and Markdown generation.
- `tests/`: optional unit tests. Create this directory when adding tests.
- `README.md`: user-facing install and usage documentation.
- `requirements.txt`: runtime dependencies.
- `output/` and `cookie.txt`: local generated data and credentials; both are ignored by Git.

## Build, Test, and Development Commands

Create a local environment and install dependencies:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Run the test suite when `tests/` exists:

```bash
.venv/bin/python -m unittest discover -s tests
```

Run the exporter locally:

```bash
.venv/bin/python bilibili_readlist_exporter.py "https://www.bilibili.com/read/readlist/rl971824" -o output/职场相关 --cookie-file cookie.txt
```

Use `--refresh-existing` when a change needs to re-fetch articles already present in `output/`.

## Coding Style & Naming Conventions

Use Python 3.9+ syntax and keep the current style: 4-space indentation, type hints on public helpers and methods, `snake_case` for functions and variables, `PascalCase` for classes and dataclasses, and constants in `UPPER_SNAKE_CASE`. Prefer `pathlib.Path` for filesystem work and raise `ExportError` for user-facing failures. Keep comments brief and reserve them for non-obvious parsing or retry behavior.

## Testing Guidelines

Tests use the standard library `unittest` framework. Add new tests under `tests/` with filenames matching `test_*.py`, and name test methods `test_<behavior>`. Prefer isolated tests using `TemporaryDirectory` and fake exporter/session objects so tests do not depend on Bilibili network access or local credentials.

## Commit & Pull Request Guidelines

Recent commits use short, descriptive Chinese summaries, often starting with the user-visible change, for example `添加增量导出功能...` or `更新 .gitignore 文件...`. Keep commit subjects concise and mention tests when behavior changes. Pull requests should include the export scenario affected, commands run, any linked issue, and screenshots or sample Markdown only when output formatting changes.

## Security & Configuration Tips

Do not commit cookies, exported article output, or generated image folders. Keep credentials in `cookie.txt` or environment-specific files already covered by `.gitignore`. When debugging API failures, redact Cookie headers and account identifiers from logs before sharing.
