# Contributing and development

Reprise runs in production as a Docker container with a web interface. This page is for working on the code.
Read [AGENTS.md](AGENTS.md) first: it has the rules for every change. The interface and engine design are in
[DESIGN.md](DESIGN.md).

Report bugs and ideas as [issues](https://github.com/nphil/reprise/issues). Include the steps, what you expected, what
happened, your OS, GPU and Docker version, and the relevant log lines.

## Setup

You need Python 3.11 or newer, Node.js 24, FFmpeg, Git and, for image builds, Docker.

```bash
git clone https://github.com/nphil/reprise.git
cd reprise
python -m venv venv
source venv/bin/activate
pip install -e ".[dev]"
make web        # build the interface into web/dist
```

Run it:

```bash
CONFIG_DIR=./config gunicorn --reload --bind 127.0.0.1:8080 --worker-class gthread --workers 1 \
  "media_preview_generator.web.wsgi:app"
```

To work on the interface alone, without a server: `cd web && npm ci && npm run build && npm run mock`.

## Checks

```bash
pytest                              # unit tests, in parallel, with the 70% coverage floor
pytest --no-cov tests/test_utils.py # one file
pytest -m e2e -n 0 --no-cov         # browser tests (needs `make web` and `playwright install chromium`)
ruff check . && ruff format .
mypy                                # CI fails on any error
make web-check                      # interface types, then every screen, size and theme
pre-commit install                  # run ruff on every commit
```

Tests mock Plex and FFmpeg. Shared fixtures are in `tests/conftest.py`.

## Style

- Python: `ruff format`, type hints on signatures, Google-style docstrings, `loguru` for logging, 120 columns.
- Commits: [Conventional Commits](https://www.conventionalcommits.org/) (`feat:`, `fix:`, `docs:`, `test:`, `chore:`).

## Layout

| Folder | What is in it |
|---|---|
| `media_preview_generator/reprise/` | Reprise's own intro and credits engine, review and publishing |
| `media_preview_generator/web/` | Flask app and routes (`routes/api_*.py`, `routes/pages.py`) |
| `media_preview_generator/servers/` | Plex, Emby and Jellyfin clients |
| `media_preview_generator/markers/`, `loudness/`, `processing/`, `output/` | Skips, loudness and preview pipelines inherited from the original project |
| `media_preview_generator/jobs/`, `gpu/`, `config/` | Job dispatch, GPU detection, settings loading |
| `media_preview_generator/nodes/` | Helper machines ([docs/remote-nodes.md](docs/remote-nodes.md)) |
| `web/` | The interface (Svelte) |
| `jellyfin-plugin/`, `emby-plugin/`, `nodes/` | Server plugins and helper installers |

The web tier runs as **one Gunicorn worker**: job state, schedules and the frame cache live in that process. Flask-SocketIO
uses `threading` mode.

## Changing things

- New endpoint: add it to the matching `web/routes/api_*.py` with `@login_required` or `@api_token_required`, add a test,
  and document it in [docs/reprise-api.md](docs/reprise-api.md) (playback and review) or [docs/reference.md](docs/reference.md).
- New setting: add it to `Config` and `load_config()` in `config/__init__.py`, to `web/settings_manager.py` if the
  interface sets it, and to `mock_config` in `tests/conftest.py`.
- Docs change in the same commit as the behaviour. `tests/test_doc_links.py` checks every relative link.

## CI and releases

| Workflow | What it does |
|---|---|
| `ci.yml` | Lint, mypy, interface checks, unit and browser tests, image checks. Skipped for changes to only `docs/` or top-level Markdown |
| `image.yml` | On a push to `main`, builds and pushes `ghcr.io/nphil/reprise:sha-<commit>` (amd64) |
| `plugins-ci.yml` | Builds the Jellyfin and Emby plugins on pull requests that change them |
| `gpu-tests.yml` | GPU tests on a self-hosted runner labelled `gpu`; manual, or a pull request labelled `run-gpu` |

The repository secret `PLEX_CLAIM_TOKEN` is optional: it claims the Plex container of the real-server tests, which are
skipped without it. There is no versioned release yet. Release only after CI and the image build are green and the replay
gate in [AGENTS.md](AGENTS.md) has passed.
