FROM docker:26-cli AS dockerclient
FROM python:3.11-bookworm AS service
RUN apt-get update && apt-get install -y --no-install-recommends poppler-utils && rm -rf /var/lib/apt/lists/*
COPY --from=dockerclient /usr/local/bin/docker /usr/local/bin/docker
WORKDIR /opt/cue
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY cue ./cue
COPY plugin ./plugin
ENTRYPOINT ["python", "-m", "cue.service"]
FROM debian:bookworm-slim AS provider
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl xz-utils libstdc++6 && rm -rf /var/lib/apt/lists/*
RUN curl -fsSL https://antigravity.google/cli/install.sh -o /tmp/install-agy && bash /tmp/install-agy && install -m755 /root/.local/bin/agy /usr/local/bin/agy && agy --version
RUN useradd -m -u 10001 agent && mkdir /session && chown agent /session
COPY provider/settings.json /etc/cue-settings.json
RUN mkdir -p /home/agent/.gemini/antigravity-cli && cp /etc/cue-settings.json /home/agent/.gemini/antigravity-cli/settings.json && chown -R agent:agent /home/agent
USER agent
WORKDIR /session
ENTRYPOINT ["agy"]
