# Contributing to godoo

Report bugs and requests in this repository's
[issues](https://github.com/godoo-dev/godoo-py/issues). Pull requests are not
accepted; only collaborators can open them. The rest of this guide covers
building and checking the source.

## Dev Setup

```bash
git clone https://github.com/godoo-dev/godoo-py.git
cd godoo-py
uv sync --frozen --all-packages --all-extras
uv run pytest packages/ tests/ --import-mode=importlib -m "not integration"  # verify setup
```

## Integration branch

`main` is the sole long-lived integration and release branch. Changes arrive
on it as commits published from the development hub this project is developed
from. A pull request opened here is closed automatically.
Keep dirty or active checkouts on their existing branches until their work is
preserved and their owners can move them safely.

## Candidate verification

The CI harmonization uses one candidate built from the selected source revision:

```bash
uv sync --frozen --all-packages --all-extras
./scripts/check.py offline --evidence /absolute/evidence/offline
./scripts/check.py package --artifacts /absolute/candidate --evidence /absolute/evidence/package
./scripts/check.py odoo18 --artifacts /absolute/candidate --evidence /absolute/evidence/odoo18
```

Package proof builds all four wheels, then imports and drives their public APIs
in a noneditable consumer outside the checkout. Odoo proof installs the same
hashed wheels, runs the root and package integration suites at the same time, each on its own
Odoo containers, observes server major 18 and checks cleanup. Docker is required; missing Docker, skips and empty selection fail.
The intentionally empty `godoo` distribution stays metadata-only.

Version preparation produces reviewable manifest/changelog changes before final
checks. Manual promotion accepts only a clean immutable SHA on `main`, runs the
full required proof and publishes the exact tested wheels only when `publish`
is explicitly selected. Ordinary validation and docs builds publish nothing.
Hosted branch rules and protected publishing environments require separate setup.

## Release-finish cleanup

After a release, assess completed temporary branches and disposable worktrees as
a deliberate finish step. Cleanup is not automatic and does not publish a release.
Fetch current refs, inspect `git worktree list --porcelain`, and establish each
checkout's clean status (including untracked files), completed delivery, ownership,
thread activity, process references and container mounts. Keep primary, pinned,
active or ambiguous checkouts, tags and required release evidence.

Compare each candidate with current `origin/main` using ancestry and
`git cherry -v origin/main <branch>`. Inspect patch-equivalent changes before
concluding that the full behavior is integrated. Preserve unique dirty or unmerged
work through normal commits or retained evidence, and verify that preservation.
Do not merge stale changes just to make cleanup possible.

When completion, integration and lack of use are established and cleanup is
authorized, remove a clean disposable checkout with `git worktree remove <path>`
without force. Delete its local branch with `git branch -d <branch>` only after
verifying its integration into main; review remote consumers and delete an
explicit remote branch with `git push origin --delete <branch>` only when they
have migrated. Retain main. Recheck worktree registrations and remote refs, and
record actual removals and unresolved work in the delivery issue. On managed
hosts, use the installed worktree-housekeeping procedure and guarded inventory.

## Running Tests

### Unit Tests (no Docker needed)

```bash
uv run pytest packages/ tests/ --import-mode=importlib -v -m "not integration"
```

### Integration Tests (requires Docker)

```bash
./scripts/check.py odoo18 --artifacts /absolute/candidate --evidence /absolute/proof/odoo18
```

Integration tests spin up real Odoo instances via testcontainers. First run pulls Docker images (~1-2 min), subsequent runs are faster with seed images.

The required command targets Odoo 18. Optional qualification of Odoo 19 requires
successful Odoo 18 proof for the same candidate:

```bash
./scripts/check.py odoo19 --artifacts /absolute/candidate --baseline18 /absolute/proof/odoo18 --evidence /absolute/proof/odoo19
```

## Linting & Type Checking

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy packages/godoo-client/src packages/godoo-testcontainers/src packages/godoo-introspection/src
```

`ruff check` enforces McCabe complexity (`C901`) at 10. Split a function that
exceeds it rather than suppressing the rule; an exception needs the
maintainer's approval and a reason at the suppression.

## Editor and agent setup

`pyright` is a development dependency for editor navigation only; mypy remains
the type check. The project's Claude Code settings enable the official
`pyright-lsp` plugin, which starts `pyright-langserver` from `PATH`, so start the
editor or agent with the workspace environment active (for example
`source .venv/bin/activate`). Agent working files go in the git-ignored
`.scratch/` directory.

Each tool pin lives in one place and is bumped by hand in its own PR:

- uv: `required-version` under `[tool.uv]` in `pyproject.toml`, which `setup-uv`
  reads in CI. A different local uv refuses to run in this workspace.
- Python: `.python-version`, read by `setup-python`, uv and the installed-wheel
  consumer in `scripts/check.py`.
  Choose a version that the pinned uv can download.
- Odoo and Postgres images: the major-version tags in `godoo-testcontainers`
  (`odoo:<major>`, `postgres:15-alpine`) and the seed-database build. These tags
  float within a major version, so a bump is a deliberate compatibility change.

Use checks relevant to the change. Documentation edits need link/import checks and
`git diff --check`; they do not require a Docker test campaign.

## Commit Conventions

We use conventional commits:

- `feat(client): add new service method`
- `fix(testcontainers): handle server restart`
- `docs: update getting started guide`
- `chore: bump dependencies`
- `ci: qualify Odoo 19 after Odoo 18`

## How Integration Tests Work

Tests use `OdooTestContainer` which:

1. Creates a Docker network
2. Starts PostgreSQL (with seed image if available, fresh otherwise)
3. Starts Odoo, waits for ORM readiness (probes `/web/session/authenticate` for a `uid`; the HTTP status alone does not show success)
   <!-- atlas: base/session-authenticate-replies -->
4. Installs requested modules (handles server restarts during install)
5. Returns an authenticated `OdooClient`

The container is session-scoped — one Odoo instance shared across all integration tests.

## Adding a New Service

1. Create `packages/godoo-client/src/godoo/client/services/{name}/`
2. Add four files following the pattern:
   - `types.py` — dataclasses for service types
   - `functions.py` — standalone async functions (take `client` as first arg)
   - `service.py` — service class delegating to functions
   - `__init__.py` — re-export public symbols
3. Add `@cached_property` accessor in `client.py` (lazy import inside the property)
4. Add re-export in `packages/godoo-client/src/godoo/client/__init__.py`
5. Add tests in `packages/godoo-client/tests/test_{name}.py`
6. Add docs page in `docs/services/{name}.md`

See [development](docs/development.md) for the namespace and transport boundaries.
