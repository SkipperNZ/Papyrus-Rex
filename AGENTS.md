# Papyrus Rex development guide

Papyrus Rex monitors research sources, judges relevance with an LLM and posts
summaries to Telegram. Codex changes should preserve these invariants.

## Commands

- dependencies: `uv sync`
- tests: `uv run pytest -q`
- lint: `uv run ruff check src tests`
- format check: `uv run ruff format --check src tests`
- dry run: `uv run prex run-once --dry-run`

## Conventions

- Python 3.12, Pydantic v2, async HTTP with explicit timeout and retry.
- Tests never call external networks; use fixtures and mocks.
- An error in one source or item must not abort unrelated work.
- SQLite access goes through `db.py` and `repo.py`; migrations are append-only.
- All LLM calls go through `llm.py` and validate strict JSON with Pydantic.
- Secrets and private project contexts never enter Git; production config is mounted.
- A new topic must not depend on whether another topic saw the item first.

## Definition of done

- full pytest suite passes;
- Ruff lint and formatting pass;
- deployment/config changes are documented;
- no credentials, private project context or SQLite exports are staged.
