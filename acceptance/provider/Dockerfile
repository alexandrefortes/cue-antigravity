FROM cue-service:local
COPY fake_acp.py /fixture/fake_acp.py
RUN mkdir /session && useradd -m -u 10001 agent
USER agent
WORKDIR /session
ENTRYPOINT ["python","-B","-u","/fixture/fake_acp.py"]
