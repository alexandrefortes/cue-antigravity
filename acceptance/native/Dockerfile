FROM cue-antigravity:local AS official
FROM cue-service:local
COPY --from=official /usr/local/bin/agy /usr/local/bin/agy
COPY --from=official /etc/cue-settings.json /etc/cue-settings.json
RUN useradd -m -u 10001 agent && mkdir /session && chown agent /session
COPY endpoint.py /fixture/endpoint.py
USER agent
WORKDIR /session
ENTRYPOINT ["python","-B","-u","/fixture/endpoint.py"]
