ARG SERVICE_IMAGE=cue-service:local
FROM ${SERVICE_IMAGE}
COPY stop_points.py /fixture/stop_points.py
ENTRYPOINT ["python","-B","/fixture/stop_points.py"]
