FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg curl tini ca-certificates \
    && rm -rf /var/lib/apt/lists/*

RUN groupadd --gid 10001 app \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin app

WORKDIR /srv/study

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY wsgi.py ./
COPY deploy/entrypoint.sh /usr/local/bin/coursedock-entrypoint
COPY deploy/backup.py ./deploy/backup.py

RUN chmod +x /usr/local/bin/coursedock-entrypoint \
    && mkdir -p data uploads media backups \
    && chown -R app:app /srv/study

USER app
EXPOSE 8000

ENTRYPOINT ["/usr/local/bin/coursedock-entrypoint"]
CMD ["web"]
