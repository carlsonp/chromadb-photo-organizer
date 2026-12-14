FROM ubuntu:26.04

# https://github.com/moby/buildkit/blob/master/frontend/dockerfile/docs/reference.md#run---mounttypecache
RUN rm -f /etc/apt/apt.conf.d/docker-clean; echo 'Binary::apt::APT::Keep-Downloaded-Packages "true";' > /etc/apt/apt.conf.d/keep-cache
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt,sharing=locked \
    apt update && \
    DEBIAN_FRONTEND="noninteractive" apt-get -y install tzdata && \
    apt install -y --no-install-recommends nano ca-certificates curl detox imagemagick ffmpeg fdupes && \
    apt -y upgrade && \
    apt autoremove -y

# install uv, the Python package and project manager
# https://docs.astral.sh/uv/guides/integration/docker/
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

# install the Python dependencies defined by the uv project at the root of the
# repository into a virtual environment
ENV UV_PROJECT_ENVIRONMENT=/opt/venv
# the uv cache mount and the virtual environment are on different file systems,
# so copy files instead of trying to hard link them
ENV UV_LINK_MODE=copy
# cache managed Python downloads across builds
ENV UV_PYTHON_CACHE_DIR=/root/.cache/uv/python
ENV PATH="/opt/venv/bin:$PATH"

# copy the uv project files first so that the dependency installation layer
# can be cached independently of the application code
COPY pyproject.toml uv.lock .python-version /

# https://docs.docker.com/build/guide/mounts/#add-a-cache-mount
RUN --mount=type=cache,target=/root/.cache/uv,sharing=locked uv sync --locked --no-dev

HEALTHCHECK --interval=10s --timeout=5s --start-period=15s \
   CMD curl --fail localhost:5000/health || exit 1

COPY flask/init-clip.py /
COPY flask/init-blip.py /

RUN export HF_HOME=/root/.cache/huggingface && \
    python3 /init-clip.py && \
    python3 /init-blip.py

# after we download any Huggingface models, run it completely offline
ENV HF_HUB_OFFLINE=1
ENV TRANSFORMERS_OFFLINE=1

# these settings are extremely conservative, we need to bump up memory and processing
# so we can handle larger image sizes during conversion
RUN rm -f /etc/ImageMagick-6/policy.xml

COPY flask/startup-dev.sh /
RUN chmod +x startup-dev.sh

COPY flask/*.py /

WORKDIR /

ENV FLASK_APP=flaskapp

COPY flask/flaskapp/ /flaskapp
