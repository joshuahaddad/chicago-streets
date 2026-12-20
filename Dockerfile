# One image for every ingest process; Compose picks the process by `command` (note 0004). The Dagster
# services use the same file built with GROUPS="--group orchestration", which adds Dagster and nothing else.
FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

COPY --from=ghcr.io/astral-sh/uv:0.12.21@sha256:a7aed3216253ee804de3e2d8afa5073baa1a177335345d43845cd4165e43b711 /uv /bin/uv
# Compile once at build, copy rather than link out of uv's cache, and use the image's own Python.
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never

WORKDIR /app
# The dependency groups to install on top of the package's own: none for the ingest image.
ARG GROUPS=""
# Dependencies first, in their own layer, so a code change doesn't reinstall them.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-default-groups ${GROUPS} --no-install-project
COPY README.md LICENSE ./
COPY src ./src
COPY migrations ./migrations
COPY deploy ./deploy
RUN uv sync --locked --no-default-groups ${GROUPS}

ENV PATH="/app/.venv/bin:$PATH"
# The GTFS archive volume mounts at /archive and Dagster's run logs at /dagster; a new named volume takes
# its directory's owner.
RUN useradd --system --no-create-home app && mkdir /archive /dagster && chown app /archive /dagster
USER app
