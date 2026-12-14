FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv
COPY monitor.py .
# /state is the named volume for monitor-state.json; a new volume inherits this ownership.
RUN useradd --uid 1000 --no-create-home monitor && mkdir -p /state && chown 1000:1000 /state
USER 1000:1000
CMD ["python", "/srv/monitor.py"]
