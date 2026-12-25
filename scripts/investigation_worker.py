"""Lightweight polling worker for FilingSignal investigation_jobs."""

import argparse
import os
from pathlib import Path
import socket
import sys
import threading
import time
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from investigation_queue import (
    claim_next_investigation_job,
    heartbeat_investigation_job,
    resume_deferred_comment_assessments,
    run_claimed_job_with_dagster,
)


def _heartbeat_loop(
    dsn: str,
    *,
    job_id: int,
    worker_id: str,
    claim_token: str,
    lease_seconds: int,
    interval: float,
    stop_event: threading.Event,
) -> None:
    import psycopg

    while not stop_event.wait(interval):
        try:
            with psycopg.connect(dsn) as hb_conn:
                ok = heartbeat_investigation_job(
                    hb_conn,
                    job_id=job_id,
                    worker_id=worker_id,
                    claim_token=claim_token,
                    lease_seconds=lease_seconds,
                )
                if not ok:
                    return
        except Exception:
            return


def run_worker_once(
    conn_or_dsn: Any,
    *,
    worker_id: str,
    lease_seconds: int = 300,
    heartbeat_interval: float = 15.0,
    fsds_dir: str = "",
    record_json: str = "",
    mock_ai_response_json: str = "",
) -> dict[str, Any] | None:
    """Claim one job, maintain heartbeats (when DSN is a string), run Dagster, and record outcome."""
    is_dsn = isinstance(conn_or_dsn, str)
    if is_dsn:
        import psycopg
        conn = psycopg.connect(conn_or_dsn)
    else:
        conn = conn_or_dsn

    stop_event = threading.Event()
    hb_thread: threading.Thread | None = None
    try:
        claimed = claim_next_investigation_job(conn, worker_id=worker_id, lease_seconds=lease_seconds)
        if claimed is None:
            return None

        if is_dsn and heartbeat_interval > 0:
            hb_thread = threading.Thread(
                target=_heartbeat_loop,
                kwargs={
                    "dsn": conn_or_dsn,
                    "job_id": claimed["job_id"],
                    "worker_id": worker_id,
                    "claim_token": claimed["claim_token"],
                    "lease_seconds": lease_seconds,
                    "interval": heartbeat_interval,
                    "stop_event": stop_event,
                },
                daemon=True,
            )
            hb_thread.start()

        return run_claimed_job_with_dagster(
            conn,
            claimed,
            fsds_dir=fsds_dir,
            record_json=record_json,
            mock_ai_response_json=mock_ai_response_json,
        )
    finally:
        stop_event.set()
        if hb_thread is not None:
            hb_thread.join(timeout=2.0)
        if is_dsn:
            conn.close()


def poll_loop(
    dsn: str,
    *,
    worker_id: str = "worker-1",
    poll_interval: float = 2.0,
    lease_seconds: int = 300,
    max_jobs: int | None = None,
    max_comments: int = 10,
    fsds_dir: str = "",
) -> int:
    """Poll investigation_jobs continuously until max_jobs processed or KeyboardInterrupt."""
    processed = 0
    while max_jobs is None or processed < max_jobs:
        res = run_worker_once(
            dsn,
            worker_id=worker_id,
            lease_seconds=lease_seconds,
            fsds_dir=fsds_dir,
        )
        if res is not None:
            processed += 1
            print(f"[{worker_id}] processed job {res['job_id']} -> {res['job_status']}", flush=True)
            continue
        if max_jobs is not None:
            break
        time.sleep(poll_interval)
    if max_comments > 0:
        import psycopg
        with psycopg.connect(dsn) as conn:
            resumed = resume_deferred_comment_assessments(conn, max_comments=max_comments)
            if resumed:
                print(f"[{worker_id}] resumed {resumed} deferred visitor comment assessment(s)", flush=True)
    return processed


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="FilingSignal investigation polling worker")
    parser.add_argument("--dsn", default=os.environ.get("INVESTIGATION_DB_URL", ""))
    parser.add_argument("--worker-id", default=f"worker-{socket.gethostname()}-{os.getpid()}")
    parser.add_argument("--poll-interval", type=float, default=2.0)
    parser.add_argument("--lease-seconds", type=int, default=300)
    parser.add_argument("--max-jobs", type=int, default=None)
    parser.add_argument("--max-comments", type=int, default=10)
    parser.add_argument("--fsds-dir", default="")
    args = parser.parse_args()
    if not args.dsn:
        raise SystemExit("Provide --dsn or INVESTIGATION_DB_URL")
    poll_loop(
        args.dsn,
        worker_id=args.worker_id,
        poll_interval=args.poll_interval,
        lease_seconds=args.lease_seconds,
        max_jobs=args.max_jobs,
        max_comments=args.max_comments,
        fsds_dir=args.fsds_dir,
    )
