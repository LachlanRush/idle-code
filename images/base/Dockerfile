# idle-code base image: what every project container starts from (SPEC.md §11).
# Claude runs inside as `claude` (uid 1000, so files in the mounted project stay mine) with passwordless sudo, and
# installs whatever else it needs. A project's own .idle/Dockerfile builds on this and keeps those installs.
FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive LANG=C.UTF-8
RUN apt-get update && apt-get install -y --no-install-recommends \
      sudo ca-certificates curl wget git openssh-client gnupg build-essential pkg-config \
      python3 python3-venv python3-pip \
      jq ripgrep fd-find less procps psmisc unzip zip xz-utils file tree iproute2 dnsutils \
    && rm -rf /var/lib/apt/lists/*

# Node 22 LTS (vite and vitest need more than Ubuntu's Node 18).
RUN curl -fsSL https://deb.nodesource.com/setup_22.x | bash - && apt-get install -y --no-install-recommends nodejs \
    && rm -rf /var/lib/apt/lists/*

# Headless Chromium for checking pages (Playwright), with its system libraries; browsers in /opt/ms-playwright.
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright NODE_PATH=/usr/lib/node_modules
RUN npm install -g playwright@1 && playwright install --with-deps chromium && chmod -R a+rX /opt/ms-playwright \
    && rm -rf /var/lib/apt/lists/*

# uv (Python), system-wide.
RUN curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/usr/local/bin UV_NO_MODIFY_PATH=1 sh

# The `claude` user: replaces Ubuntu's default uid-1000 user.
RUN userdel -r ubuntu 2>/dev/null || true \
    && useradd -m -u 1000 -s /bin/bash claude \
    && echo "claude ALL=(ALL) NOPASSWD:ALL" > /etc/sudoers.d/claude && chmod 0440 /etc/sudoers.d/claude \
    && chown -R claude: /opt/ms-playwright

USER claude
WORKDIR /home/claude
# Claude Code (native installer, into ~/.local/bin).
RUN curl -fsSL https://claude.ai/install.sh | bash
ENV PATH=/home/claude/.local/bin:$PATH
WORKDIR /work
