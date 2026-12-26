from __future__ import annotations

import logging
import signal
import threading
import time
from pathlib import Path

from .config import Config
from .db import connect_db, init_db_path, transaction
from .services import courses, jobs, media_processing, reminders, uploads
from .timeutil import now_iso, utcnow

log = logging.getLogger("coursedock.worker")


def run_pending_jobs(conn, config, limit: int | None = None) -> int:
    processed = 0
    while limit is None or processed < limit:
        job = jobs.claim_next_job(conn)
        if job is None:
            break
        if job["type"] == "process_episode":
            ok = media_processing.process_episode_job(conn, config, job)
            log.info("job=%s episode=%s type=%s result=%s", job["id"], job["episode_id"], job["type"], "ok" if ok else "failed")
        else:
            jobs.finish_job(conn, job["id"], f"未知任务类型：{job['type']}")
            log.warning("job=%s unknown type=%s", job["id"], job["type"])
        processed += 1
    return processed


def run_cleanup(conn, config) -> dict:
    removed_trash = courses.purge_trash(Path(config.MEDIA_DIR), int(config.TRASH_RETENTION_DAYS))
    removed_uploads = uploads.cleanup_orphan_upload_dirs(conn, config)
    return {"trash": removed_trash, "uploads": removed_uploads}


def run_once(conn, config, now=None) -> dict:
    processed = run_pending_jobs(conn, config)
    reminder_result = reminders.run_reminder_tick(conn, config, now=now)
    return {"jobs": processed, "reminder": reminder_result}


def _reminder_loop(config, stop_event: threading.Event) -> None:
    conn = connect_db(config.DATABASE_PATH)
    next_cleanup = 0.0
    try:
        while not stop_event.is_set():
            try:
                result = reminders.run_reminder_tick(conn, config)
                if result.get("action") not in ("before_time", "none", "disabled", "unconfigured"):
                    log.info("reminder tick: %s", result)
                if time.monotonic() >= next_cleanup:
                    cleaned = run_cleanup(conn, config)
                    if cleaned["trash"] or cleaned["uploads"]:
                        log.info("cleanup: %s", cleaned)
                    next_cleanup = time.monotonic() + 3600
            except Exception:
                log.exception("reminder loop error")
            stop_event.wait(5.0)
    finally:
        conn.close()


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    config = Config()
    config.ensure_directories()
    init_db_path(config.DATABASE_PATH)
    conn = connect_db(config.DATABASE_PATH)
    recovered = jobs.recover_stale_jobs(conn)
    if recovered:
        log.info("recovered %s interrupted job(s)", recovered)

    stop_event = threading.Event()

    def _stop(signum, _frame):
        log.info("received signal %s, shutting down", signum)
        stop_event.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _stop)
        except (ValueError, OSError):
            pass

    reminder_thread = threading.Thread(
        target=_reminder_loop, args=(config, stop_event), name="coursedock-reminders", daemon=True
    )
    reminder_thread.start()
    log.info("worker started (ffmpeg=%s, ffprobe=%s)", config.FFMPEG_BIN, config.FFPROBE_BIN)
    try:
        while not stop_event.is_set():
            try:
                processed = run_pending_jobs(conn, config, limit=1)
            except Exception:
                log.exception("job loop error")
                processed = 0
            if not processed:
                stop_event.wait(max(0.2, float(config.WORKER_POLL_SECONDS)))
    finally:
        stop_event.set()
        reminder_thread.join(timeout=5)
        conn.close()
        log.info("worker stopped")


if __name__ == "__main__":
    main()
