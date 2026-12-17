## What and why

<!-- What this changes and the reason. Link the issue if there is one. -->

## Checks

- [ ] `uv run ruff check .` and `uv run ruff format --check .`
- [ ] `uv run mypy`
- [ ] `uv run pytest -q` (and the CrewAI environment, if CrewAI code changed)
- [ ] Tests added or updated
- [ ] Docs and `CHANGELOG.md` updated where behaviour changed
- [ ] New adapters or benchmark entries follow `CONTRIBUTING.md` (lazy import, public
      hooks only, fixed twin where one exists)
