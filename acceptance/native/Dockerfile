ARG PROVIDER_IMAGE=cue-antigravity:0.5.0
ARG SERVICE_IMAGE=cue-service:0.5.0
FROM ${SERVICE_IMAGE} AS python
FROM ${PROVIDER_IMAGE}
COPY --from=python /usr/local/bin/python3.11 /usr/local/bin/python3.11
COPY --from=python /usr/local/lib/libpython3.11.so.1.0 /usr/local/lib/libpython3.11.so.1.0
COPY --from=python /usr/local/lib/python3.11 /usr/local/lib/python3.11
COPY endpoint.py /fixture/endpoint.py
ENV LD_LIBRARY_PATH=/usr/local/lib
ENTRYPOINT ["python3.11","-B","-u","/fixture/endpoint.py"]
