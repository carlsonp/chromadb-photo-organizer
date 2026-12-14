# Agents.md

Guidance for AI coding agents working in this repository.

## Project Overview

chromadb-photo-organizer is a self-hosted photo similarity and organization tool. It uses
[ChromaDB](https://trychroma.com) as a vector database with CLIP embeddings (via
open-clip-torch) so users can search photos by descriptive text ("beach holiday", "sunset"),
find visually similar images, favorite/upvote images, and optionally auto-organize files
(renaming, video format conversion, first-frame extraction, BLIP captioning).

Everything runs as Docker Compose services:

- **flask** — the web UI and HTTP API (`flask/flaskapp/`), served by gunicorn behind Traefik
- **worker** — background job runner consuming an RQ queue (`flask/worker_jobs.py`)
- **chromadb** — vector database on hostname `chromadb`, port 8000 (data in `./chromadb-data`)
- **valkey** — Redis-compatible broker for RQ on hostname `valkey`, port 6379
- **traefik** — TLS reverse proxy on port 8448 with optional HTTP basic auth

Photos live in `./static/images/` (bind-mounted to `/static/images` inside the containers).
ChromaDB record IDs **are** the absolute file paths of the images (e.g.
`/static/images/2024/beach.jpg`); extracted first frames get a `.png` suffix and their
metadata `relative_path` points at the original animated/video file.

## Repository Structure

```shell
flask/
  flaskapp/__init__.py    # the entire Flask app: routes defined inside create_app()
  flaskapp/templates/     # Jinja2 templates (index, results, favorite, duplicates, tasks, embedding-map)
  utility.py              # shared helpers: get_imgs/get_videos globbing, ffmpeg conversion,
                          #   weighted_mean, cosine_sim, normalize
  worker_jobs.py          # RQ job functions: organize_files, convert_*, extract_images_videos,
                          #   generate_captions
  Dockerfile              # web image (Ubuntu + uv venv + offline HF models)
  Dockerfile_Worker       # worker image
  startup-dev.sh          # dev entrypoint: flask run --with-threads --debugger
  init-clip.py, init-blip.py  # bake HF models into the image at build time (runs offline after)
docker-compose.yml        # production
docker-compose-dev.yml    # development (bind-mounts flask/ read-only, FLASK_DEBUG=1)
traefik/                  # Traefik config + certs
static/images/            # user photos (gitignored content; empty.txt placeholder)
pyproject.toml, uv.lock   # single uv project shared by both images; Python >= 3.12 (.python-version: 3.14)
```

## Commands

```shell
# Python deps (single uv project at repo root)
uv sync

# Format / lint (black, isort, autoflake, end-of-file, trailing whitespace, yaml checks)
pre-commit run --all-files

# Local dev stack
docker compose -f docker-compose-dev.yml up -d --build

# Production stack
docker compose up -d --build
```

There is no test suite in the repository. For logic that can be exercised without the
service stack (ChromaDB, Redis, CLIP models are NOT importable locally), extract the pure
logic into a standalone script and run it with `python3` before committing; at minimum run
`python3 -m py_compile flask/flaskapp/__init__.py` after editing app code.

## Commit Conventions

- **Conventional Commits are enforced** by the `conventional-pre-commit` hook
  (commit-msg stage). Use prefixes like `fix:`, `feat:`, `refactor:`, `chore:`, `security:`.
- Keep each commit focused on one concern; describe behavior changes in the body.
- Formatting hooks (black/isort/autoflake) rewrite files in place — re-stage after running
  pre-commit. Note the existing `flask/` code is NOT currently black-formatted (long lines,
  non-black wrapping in `worker_jobs.py` imports), so running `pre-commit run --all-files`
  will produce large reformat diffs; avoid mixing pure reformatting with logic changes.

## CI

GitHub Actions on pushes to `master` (and PRs for CodeQL):

- **bandit** — Python security linter (`.github/workflows/bandit.yaml`)
- **CodeQL** — python + javascript (`.github/workflows/codeql.yaml`)
- **Trivy** — image/container scanning, publishes to ghcr.io (`.github/workflows/build_trivy.yaml`)

Because Bandit and CodeQL run in CI, avoid introducing `shell=True` subprocess calls,
f-string-built shell commands, or other Bandit-flagged patterns. If a finding is a false
positive, fix the code rather than suppressing unless there is a clear reason.

## Working Style

- This is a hobbyist self-hosted app; favor small, surgical changes over refactors.
- Don't commit changes to `./static/images/` contents, `./chromadb-data/`, certs in
  `traefik/`, or `.env`.
- The Dockerfile bakes HuggingFace models in at build time and runs with
  `HF_HUB_OFFLINE=1`/`TRANSFORMERS_OFFLINE=1` — don't add code that expects to download
  models at runtime.
