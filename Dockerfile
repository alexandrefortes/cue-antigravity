FROM docker:26-cli AS dockerclient
FROM python:3.11-bookworm AS service
COPY --from=dockerclient /usr/local/bin/docker /usr/local/bin/docker
WORKDIR /opt/cue
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY cue ./cue
COPY plugin ./plugin
COPY provider ./provider
RUN curl -fsSL https://raw.githubusercontent.com/moby/profiles/9ee3204f0d0cfa19ca2c6a7b0fcf5a2b353954ae/seccomp/default.json -o /tmp/default-seccomp.json \
    && echo '3320527d4568265ac97a077609b1bfd4cfd0d789eeb9239b7e094b1526675406  /tmp/default-seccomp.json' | sha256sum -c \
    && python provider/docker_seccomp.py </tmp/default-seccomp.json >provider/seccomp.json \
    && rm /tmp/default-seccomp.json
ENTRYPOINT ["python", "-m", "cue.service"]
FROM debian:bookworm-slim AS provider
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl git libstdc++6 poppler-utils procps ripgrep xz-utils \
    && rm -rf /var/lib/apt/lists/*
RUN curl -fsSL https://antigravity.google/cli/install.sh -o /tmp/install-agy && bash /tmp/install-agy && install -m755 /root/.local/bin/agy /usr/local/bin/agy && agy --version
RUN useradd -m -u 10001 agent && mkdir /session /project \
    && git config --system --add safe.directory /project \
    && git config --system --add core.hooksPath /dev/null
COPY provider/settings.json /etc/cue-settings.json
RUN mkdir -p /home/agent/.gemini/antigravity-cli && cp /etc/cue-settings.json /home/agent/.gemini/antigravity-cli/settings.json && chown -R agent:agent /home/agent
USER agent
WORKDIR /session
ENV GIT_OPTIONAL_LOCKS=0 GIT_TERMINAL_PROMPT=0 GIT_NO_LAZY_FETCH=1
ENTRYPOINT ["agy"]
