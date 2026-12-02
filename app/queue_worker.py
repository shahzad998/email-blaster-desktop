"""Background queue worker — desktop equivalent of workers/campaign-worker.php.

A daemon thread inside the app (the web app needs cron + a PHP CLI
worker; a desktop app has no cron, so the worker lives in-process).
Each loop:
  1. reclaims stale ``processing`` jobs older than the lock timeout
     (web: retry-worker.php / campaign-worker.php reclaim step)
  2. for each campaign in ``queued``/``running``: claim up to
     ``queue_batch_size`` pending jobs whose available_at has passed,
     send them through the SMTP pool, 250 ms apart
  3. a job that fails is retried with exponential backoff
     min(2**attempts, max_backoff_minutes); after ``max_attempts`` it
     is marked failed permanently (recipient -> failed)
  4. when a campaign has no pending/processing jobs left it becomes
     ``completed`` (or ``failed`` if every recipient failed)
"""
from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone

from .config import load_settings
from .personalization import render, variables_for_contact
from .services import attachment_file_path, refresh_campaign_counts
from .smtp_sender import SmtpPool


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


class QueueWorker(threading.Thread):
    def __init__(self, db_path: str, on_event=None, smtp_factory=None,
                 poll_seconds: float = 2.0):
        super().__init__(daemon=True, name="mailerpro-worker")
        self.db_path = db_path
        self.on_event = on_event  # callback(str) for UI refresh
        self.smtp_factory = smtp_factory or SmtpPool
        self.poll_seconds = poll_seconds
        self.stop_event = threading.Event()
        self._worker_id = f"desktop-{threading.get_ident() or 0}"

    def stop(self):
        self.stop_event.set()

    # -- one pass (also used directly by the smoke test) -------------------
    def run_once(self) -> dict:
        from .database import connect
        cfg = load_settings()
        conn = connect(self.db_path)
        try:
            reclaimed = self._reclaim_stale(conn, cfg)
            processed = sent = failed = 0
            campaigns = conn.execute(
                "SELECT id FROM campaigns WHERE status IN ('queued','running')"
                " ORDER BY id").fetchall()
            for (cid,) in campaigns:
                if self.stop_event.is_set():
                    break
                conn.execute(
                    "UPDATE campaigns SET status='running' WHERE id=? AND status='queued'",
                    (cid,))
                conn.commit()
                r = self._process_batch(conn, cid, cfg)
                processed += r["processed"]
                sent += r["sent"]
                failed += r["failed"]
                self._maybe_complete(conn, cid)
            return {"processed": processed, "sent": sent, "failed": failed,
                    "reclaimed": reclaimed}
        finally:
            conn.close()

    def run(self):
        while not self.stop_event.is_set():
            try:
                result = self.run_once()
                if self.on_event and (result["processed"] or result["reclaimed"]):
                    self.on_event("worker")
            except Exception:
                pass  # worker must never crash the GUI; errors are per-job
            self.stop_event.wait(self.poll_seconds)

    # -- internals ----------------------------------------------------------
    def _reclaim_stale(self, conn, cfg) -> int:
        timeout = int(cfg["queue_lock_timeout_seconds"])
        cutoff = (datetime.now(timezone.utc) - timedelta(seconds=timeout)).strftime("%Y-%m-%d %H:%M:%S")
        cur = conn.execute(
            "UPDATE email_jobs SET status='pending', locked_at=NULL, locked_by=NULL"
            " WHERE status='processing' AND locked_at IS NOT NULL AND locked_at<?",
            (cutoff,))
        conn.commit()
        return cur.rowcount

    def _process_batch(self, conn, campaign_id, cfg) -> dict:
        max_attempts = int(cfg["queue_max_attempts"])
        max_backoff = int(cfg["queue_max_backoff_minutes"])
        delay = int(cfg["queue_send_delay_ms"]) / 1000.0
        camp = conn.execute("SELECT * FROM campaigns WHERE id=?",
                            (campaign_id,)).fetchone()
        if camp is None:
            return {"processed": 0, "sent": 0, "failed": 0}
        camp = dict(camp)
        # Web QueueService: batch = campaign batch_size (1-200) * active
        # server count — NOT the global queue_batch_size. The global
        # batch_size is only the cron worker's own override default.
        pool = self.smtp_factory(conn, camp["user_id"], camp.get("smtp_server_id"))
        server_count = pool.active_server_count()
        if server_count == 0:
            return {"processed": 0, "sent": 0, "failed": 0,
                    "note": "No active SMTP server configured."}
        batch = max(1, min(int(camp.get("batch_size") or 1), 200)) * max(1, server_count)
        # Web EmailJobRepository claim: ONE atomic UPDATE that marks the
        # due jobs 'processing' (no SELECT-then-UPDATE race between two
        # workers), then SELECT the claimed rows.
        now = _now()
        conn.execute(
            "UPDATE email_jobs SET status='processing', locked_at=?,"
            " locked_by=? WHERE id IN (SELECT id FROM email_jobs"
            " WHERE campaign_id=? AND status='pending' AND available_at<=?"
            " ORDER BY id LIMIT ?)",
            (now, self._worker_id, campaign_id, now, batch))
        conn.commit()
        jobs = conn.execute(
            "SELECT * FROM email_jobs WHERE campaign_id=? AND status='processing'"
            " AND locked_by=? ORDER BY id", (campaign_id, self._worker_id)).fetchall()
        if not jobs:
            return {"processed": 0, "sent": 0, "failed": 0}
        attachments = []
        for att in conn.execute(
                "SELECT * FROM attachments WHERE campaign_id=?", (campaign_id,)):
            attachments.append((attachment_file_path(att), att["original_filename"],
                                att["mime_type"]))
        sent = failed = 0
        for job in jobs:
            if self.stop_event.is_set():
                break
            # Web QueueService re-reads the campaign before EVERY send: if
            # it was paused/cancelled since the batch was claimed, the
            # claimed jobs go back to the queue (paused) or are cancelled.
            current = conn.execute(
                "SELECT status FROM campaigns WHERE id=?", (campaign_id,)).fetchone()
            if current is None or current[0] not in ("queued", "running"):
                self._release_processing(conn, campaign_id,
                                         "pending" if current and current[0] == "paused"
                                         else "cancelled")
                break
            job = dict(job)
            recip = conn.execute(
                "SELECT * FROM campaign_recipients WHERE id=?",
                (job["campaign_recipient_id"],)).fetchone()
            if recip is None:
                conn.execute("UPDATE email_jobs SET status='failed' WHERE id=?",
                             (job["id"],))
                conn.commit()
                failed += 1
                continue
            recip = dict(recip)
            variables = variables_for_contact({
                "first_name": (recip["name_snapshot"] or "").split(" ")[0],
                "last_name": " ".join((recip["name_snapshot"] or "").split(" ")[1:]),
                "email": recip["email_snapshot"],
                "custom_data_snapshot": recip.get("custom_data_snapshot"),
            })
            subject = render(recip.get("subject_override") or camp["subject"], variables)
            html = render(recip.get("html_body_override") or camp["html_body"], variables)
            plain = render(recip.get("plain_text_body_override")
                           or camp.get("plain_text_body"), variables)
            # The job's assigned SMTP server (round-robin at start time) is
            # tried first for this send, like the web pool's preferred server.
            job_pool = self.smtp_factory(
                conn, camp["user_id"],
                job.get("smtp_server_id") or camp.get("smtp_server_id"))
            ok, server_id, error = job_pool.send_email(
                camp.get("sender_name") or "", camp.get("sender_email") or "",
                recip["email_snapshot"], subject, html, plain, attachments)
            attempts = int(job["attempts"]) + 1
            if ok:
                conn.execute(
                    "UPDATE email_jobs SET status='submitted', attempts=?,"
                    " completed_at=?, smtp_server_id=? WHERE id=?",
                    (attempts, _now(), server_id, job["id"]))
                # Web recipient status after success is 'submitted' (not
                # 'sent'); CampaignRepository::incrementSubmitted also bumps
                # both submitted_count and sent_count (see refresh counts).
                conn.execute(
                    "UPDATE campaign_recipients SET status='submitted', sent_at=?,"
                    " smtp_server_id=?, provider_message_id=? WHERE id=?",
                    (_now(), server_id, None, recip["id"]))
                sent += 1
            else:
                # Web QueueService permanent-failure rule: message-rejected
                # = the pool's lastUsedServerId is not null (the server
                # accepted the connection, so the message/recipient is at
                # fault) -> fail immediately, no retry. A server-level
                # failure (server_id None) retries until max attempts.
                message_rejected = server_id is not None
                if message_rejected or attempts >= max_attempts:
                    conn.execute(
                        "UPDATE email_jobs SET status='failed', attempts=?,"
                        " completed_at=?, last_error=? WHERE id=?",
                        (attempts, _now(), error[:2000], job["id"]))
                    conn.execute(
                        "UPDATE campaign_recipients SET status='failed',"
                        " error_message=? WHERE id=?", (error[:2000], recip["id"]))
                    failed += 1
                else:
                    backoff = min(2 ** attempts, max_backoff)
                    available = (datetime.now(timezone.utc)
                                 + timedelta(minutes=backoff)).strftime("%Y-%m-%d %H:%M:%S")
                    conn.execute(
                        "UPDATE email_jobs SET status='pending', attempts=?,"
                        " available_at=?, last_error=? WHERE id=?",
                        (attempts, available, error[:2000], job["id"]))
            conn.commit()
            refresh_campaign_counts(conn, campaign_id)
            if delay:
                time.sleep(delay)
        return {"processed": len(jobs), "sent": sent, "failed": failed}

    def _release_processing(self, conn, campaign_id, to_status):
        """QueueService releaseProcessingForWorker — jobs this worker
        claimed but did not send go back to 'pending' (paused) or are
        'cancelled' (cancelled campaign)."""
        conn.execute(
            "UPDATE email_jobs SET status=?, pacing_reserved=0, locked_by=NULL,"
            " locked_at=NULL WHERE campaign_id=? AND status='processing'"
            " AND locked_by=?", (to_status, campaign_id, self._worker_id))
        conn.commit()

    def _maybe_complete(self, conn, campaign_id):
        camp = conn.execute("SELECT * FROM campaigns WHERE id=?",
                            (campaign_id,)).fetchone()
        if camp is None or camp["status"] not in ("queued", "running"):
            return
        left = conn.execute(
            "SELECT COUNT(*) FROM email_jobs WHERE campaign_id=?"
            " AND status IN ('pending','processing')", (campaign_id,)).fetchone()[0]
        if left:
            return
        # Web CampaignRepository::markCompletedIfFinished always sets
        # 'completed' — even if every recipient failed (there is no worker
        # path that sets campaign status 'failed').
        conn.execute(
            "UPDATE campaigns SET status='completed', completed_at=? WHERE id=?",
            (_now(), campaign_id))
        conn.commit()
        refresh_campaign_counts(conn, campaign_id)


def _is_transient(error: str) -> bool:
    """Transient (retryable) vs permanent (message rejected) — mirrors
    QueueService: 4xx / connection problems retry, 5xx content/recipient
    rejections do not."""
    text = (error or "").lower()
    if any(m in text for m in ("timed out", "timeout", "connection", "refused",
                               "421", "451", "454")):
        return True
    import re
    m = re.search(r"\b(5\d\d)\b", text)
    return m is None
