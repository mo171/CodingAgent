# The computer of a trial. One target per kind of project, built from evals/images only.
# Everything is pinned: the base by digest, the packages by hash. No apt, because it
# would give other versions next month. The full Python image already has git.
FROM node@sha256:57701ab7c5e907b8a28c043c4ae5dad66156fc2016bc05602f07d688cf2c0202 AS node

FROM ghcr.io/astral-sh/uv@sha256:b485bd65cc2cf1c9a93b3554012c9c3778cf7b1b5fd3d3096ce9e1226c97e1e6 AS uv

FROM python@sha256:13fd93ea124518ab0c504b2eabd13e11d22706a958c82c0091b0399f22c2f82f AS base
COPY --from=node /usr/local/bin/node /usr/local/bin/node
RUN useradd --create-home --uid 1000 dev \
 && install -d -o dev -g dev /work /work/project /work/scratch /work/data /judge \
 && install -d /opt/agent /opt/evals
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1
# The agent has an environment of its own, so nothing it does to the project's one
# can change the agent.
COPY harness.lock /opt/harness.lock
RUN python -m venv /opt/harness \
 && /opt/harness/bin/pip install -q --require-hashes -r /opt/harness.lock
# Counts tokens as on a computer with internet. Without it v1 would only estimate.
ENV TIKTOKEN_CACHE_DIR=/opt/tiktoken
RUN /opt/harness/bin/python -c "import tiktoken; tiktoken.get_encoding('cl100k_base')" \
 && chmod -R a+rX /opt/tiktoken
ENV PATH=/opt/project/bin:/usr/local/bin:/usr/bin:/bin TMPDIR=/work/scratch
WORKDIR /work

FROM base AS own
# The oldest Python that this project supports: a solution that needs a newer one is
# wrong, and the agent can find that out. uv knows the hash of each Python it brings.
COPY --from=uv /uv /usr/local/bin/uv
COPY own.lock /opt/own.lock
ENV UV_PYTHON_INSTALL_DIR=/opt/python
RUN uv python install -q 3.10.21 \
 && uv venv -q --seed --python 3.10.21 /opt/project \
 && /opt/project/bin/python -m pip install -q --require-hashes -r /opt/own.lock \
 && rm /usr/local/bin/uv
USER dev

FROM base AS mifos
COPY mifos.lock /opt/mifos.lock
RUN python -m venv /opt/project \
 && /opt/project/bin/pip install -q --require-hashes -r /opt/mifos.lock
USER dev

FROM base AS devograph
COPY devograph.lock /opt/devograph.lock
RUN python -m venv /opt/project \
 && /opt/project/bin/pip install -q --require-hashes --extra-index-url https://download.pytorch.org/whl/cpu \
    -r /opt/devograph.lock
USER dev
