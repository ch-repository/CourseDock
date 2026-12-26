#!/bin/sh
set -eu

cd /srv/study

# Idempotent: creates tables if missing, and creates the single admin from ADMIN_USERNAME/ADMIN_PASSWORD
# only when no user exists yet. Worker also runs this so both services can start independently.
python -m app.cli init-db

case "${1:-web}" in
  web)
    shift || true
    exec gunicorn \
      --bind 0.0.0.0:8000 \
      --workers 1 \
      --threads 8 \
      --timeout 900 \
      --graceful-timeout 30 \
      --access-logfile - \
      --error-logfile - \
      wsgi:app "$@"
    ;;
  worker)
    shift || true
    exec python -m app.worker "$@"
    ;;
  *)
    exec "$@"
    ;;
esac
