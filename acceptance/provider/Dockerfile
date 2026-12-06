ARG SERVICE_IMAGE=cue-service:local
FROM ${SERVICE_IMAGE}
COPY fake_acp.py /fixture/fake_acp.py
RUN mkdir /session /project && useradd -m -u 10001 agent \
    && git config --system --add safe.directory /project
ENV GIT_OPTIONAL_LOCKS=0
USER agent
WORKDIR /session
ENTRYPOINT ["python","-B","-u","/fixture/fake_acp.py"]
