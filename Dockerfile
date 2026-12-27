# Tracepaper in a container, for one person on their own computer. Two images:
#
#   viewer  `tracepaper view`, with OCP for scenes, and render and inspect. Sees the project
#           folder mounted at /project and nothing else of the computer.
#   agent   the viewer's image with Claude Code, the Tracepaper skill and CadQuery: the AI and
#           the CAD scripts it runs see only /project and their own home folder, a volume.
#
# compose.yaml runs either. The Python packages are the ones in docker/constraints.txt.
ARG PYTHON=3.12

FROM docker.io/library/python:${PYTHON}-slim-bookworm AS viewer
# librsvg and a font for the PNGs of render and inspect, git for `tracepaper check`, ssh for a
# reMarkable, and the libraries OCP loads.
RUN apt-get update && apt-get install -y --no-install-recommends \
        librsvg2-bin fonts-dejavu-core git openssh-client libgl1 libx11-6 libxext6 libxrender1 \
    && rm -rf /var/lib/apt/lists/*
COPY docker/constraints.txt /opt/tracepaper/constraints.txt
COPY pyproject.toml README.md LICENSE /opt/tracepaper/src/
COPY tracepaper /opt/tracepaper/src/tracepaper
RUN pip install --no-cache-dir --no-compile -c /opt/tracepaper/constraints.txt "/opt/tracepaper/src[scenes]" \
    && rm -rf /opt/tracepaper/src
# Not root, and with compose.yaml the person's own user, so that sketches saved into the
# project are theirs.
RUN useradd --create-home --uid 1000 tracepaper
USER tracepaper
# All of the container's addresses: its port is published to the computer's 127.0.0.1 only.
ENV TRACEPAPER_HOST=0.0.0.0 PYTHONDONTWRITEBYTECODE=1
WORKDIR /project
EXPOSE 7310
CMD ["tracepaper", "view", "/project", "--no-browser"]

FROM docker.io/library/node:22-bookworm-slim AS node

FROM viewer AS agent
USER root
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm
# The version the image was last checked with; another with `--build-arg CLAUDE_CODE=<version>`.
ARG CLAUDE_CODE=2.1.358
RUN npm install --global --no-fund --no-audit "@anthropic-ai/claude-code@${CLAUDE_CODE}" && npm cache clean --force
# What the project's CAD scripts are written with.
RUN pip install --no-cache-dir --no-compile -c /opt/tracepaper/constraints.txt cadquery
COPY skills/tracepaper/SKILL.md SPEC.md SPEC-v0.md /opt/tracepaper/skill/
COPY docker/agent-entrypoint.sh /usr/local/bin/agent-entrypoint
USER tracepaper
ENTRYPOINT ["agent-entrypoint"]
CMD ["claude"]
