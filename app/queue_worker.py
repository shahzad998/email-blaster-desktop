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

import random
import threading
import time
from datetime import datetime, timedelta, timezone

from .config import load_settings
from .personalization import render, variables_for_contact
from .services import (_active_server_ids, _reschedule_pending,
                       attachment_file_path, campaign_template_pool,
                       refresh_campaign_counts)
from .smtp_sender import SmtpPool


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def reserve_pacing(conn, campaign_id, server_id, interval_seconds,
                   batch_size, now=None):
    """Web CampaignSmtpPacingRepository::reserve — atomically allocate a
    per-(campaign, server) send slot: up to batch_size sends in the
    current slot, then the slot advances by interval_seconds. A stale
    (past) slot is discarded so an idle campaign resumes with one
    immediate send instead of catching up in a burst. Returns
    (send_now, available_at_str). Pure logic on the pacing table, so it
    is unit-testable with a fixed `now`."""
    interval = max(30, min(int(interval_seconds or 30), 86400))
    batch = max(1, min(int(batch_size or 1), 200))
    now_dt = now or datetime.now(timezone.utc)
    now_s = now_dt.strftime("%Y-%m-%d %H:%M:%S")
    # Exactly ONE pacing row per (campaign, server): the web table has no
    # key at all and its reserve SELECTs the latest slot, but the desktop
    # table's PK is (campaign, server, slot_at), so a stray row from an
    # earlier second would make a later UPDATE collide — drop extras.
    rows = conn.execute(
        "SELECT slot_at, reserved_count FROM campaign_smtp_pacing"
        " WHERE campaign_id=? AND smtp_server_id=? ORDER BY slot_at DESC",
        (campaign_id, server_id)).fetchall()
    if rows:
        if len(rows) > 1:
            conn.execute(
                "DELETE FROM campaign_smtp_pacing WHERE campaign_id=?"
                " AND smtp_server_id=? AND slot_at != ?",
                (campaign_id, server_id, rows[0][0]))
        slot_at_s, reserved = rows[0][0], int(rows[0][1])
    else:
        conn.execute(
            "INSERT INTO campaign_smtp_pacing"
            " (campaign_id, smtp_server_id, slot_at, reserved_count)"
            " VALUES (?,?,?,0)", (campaign_id, server_id, now_s))
        slot_at_s, reserved = now_s, 0
    slot_dt = datetime.strptime(slot_at_s, "%Y-%m-%d %H:%M:%S").replace(
        tzinfo=timezone.utc)
    if slot_dt < now_dt:
        slot_dt, reserved = now_dt, 0
    if slot_dt > now_dt:
        if reserved < batch:
            reserved += 1
            conn.execute(
                "UPDATE campaign_smtp_pacing SET slot_at=?, reserved_count=?"
                " WHERE campaign_id=? AND smtp_server_id=?",
                (slot_dt.strftime("%Y-%m-%d %H:%M:%S"), reserved,
                 campaign_id, server_id))
            conn.commit()
            return False, slot_dt.strftime("%Y-%m-%d %H:%M:%S")
        slot_dt = slot_dt + timedelta(seconds=interval)
        conn.execute(
            "UPDATE campaign_smtp_pacing SET slot_at=?, reserved_count=1"
            " WHERE campaign_id=? AND smtp_server_id=?",
            (slot_dt.strftime("%Y-%m-%d %H:%M:%S"), campaign_id, server_id))
        conn.commit()
        return False, slot_dt.strftime("%Y-%m-%d %H:%M:%S")
    if reserved < batch:
        conn.execute(
            "UPDATE campaign_smtp_pacing SET slot_at=?, reserved_count=?"
            " WHERE campaign_id=? AND smtp_server_id=?",
            (slot_dt.strftime("%Y-%m-%d %H:%M:%S"), reserved + 1,
             campaign_id, server_id))
        conn.commit()
        return True, now_s
    slot_dt = max(slot_dt, now_dt) + timedelta(seconds=interval)
    conn.execute(
        "UPDATE campaign_smtp_pacing SET slot_at=?, reserved_count=1"
        " WHERE campaign_id=? AND smtp_server_id=?",
        (slot_dt.strftime("%Y-%m-%d %H:%M:%S"), campaign_id, server_id))
    conn.commit()
    return False, slot_dt.strftime("%Y-%m-%d %H:%M:%S")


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
        # _worker_id must be THIS thread's ident (web: worker id per
        # process) — __init__ runs on the main thread, so reassign here.
        self._worker_id = f"desktop-{threading.get_ident()}"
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
        # Template rotation pool for this campaign (empty = campaign's
        # own body). Loaded once per pass; a pool change applies to the
        # next pass, and each mail picks its template at send time.
        templates = campaign_template_pool(conn, campaign_id)
        # Web QueueService: batch = campaign batch_size (1-200) * active
        # server count — NOT the global queue_batch_size. The global
        # batch_size is only the cron worker's own override default.
        pool = self.smtp_factory(conn, camp["user_id"], camp.get("smtp_server_id"))
        server_count = pool.active_server_count()
        if server_count == 0:
            return {"processed": 0, "sent": 0, "failed": 0,
                    "note": "No active SMTP server configured."}
        batch = max(1, min(int(camp.get("batch_size") or 1), 200)) * max(1, server_count)
        start_server_ids = _active_server_ids(conn, camp["user_id"],
                                              camp.get("smtp_server_id"))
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
                refresh_campaign_counts(conn, campaign_id)
                self._emit()
                failed += 1
                continue
            recip = dict(recip)
            # Web SmtpServerPool pacing: reserve a per-server slot before
            # each send. A job already holding a reserved slot
            # (pacing_reserved=1, now due) sends without re-reserving.
            # If the slot is full, the job is deferred to the slot time
            # (pending + pacing_reserved=1) — never counted sent/failed.
            if not int(job.get("pacing_reserved") or 0):
                pace_server = (job.get("smtp_server_id")
                               or camp.get("smtp_server_id")
                               or (start_server_ids[0] if start_server_ids else None))
                if pace_server:
                    send_now, slot_at = reserve_pacing(
                        conn, campaign_id, pace_server,
                        camp.get("send_interval_seconds"),
                        camp.get("batch_size"))
                    if not send_now:
                        conn.execute(
                            "UPDATE email_jobs SET status='pending',"
                            " pacing_reserved=1, available_at=?,"
                            " locked_by=NULL, locked_at=NULL WHERE id=?",
                            (slot_at, job["id"]))
                        conn.commit()
                        continue
            variables = variables_for_contact({
                "first_name": (recip["name_snapshot"] or "").split(" ")[0],
                "last_name": " ".join((recip["name_snapshot"] or "").split(" ")[1:]),
                "email": recip["email_snapshot"],
                "custom_data_snapshot": recip.get("custom_data_snapshot"),
            })
            # Template rotation: if the campaign has templates attached,
            # each mail randomly uses one of them instead of the campaign's
            # own body — like the SMTP pool rotates servers. A recipient's
            # own override still wins over the template, per field.
            tpl = random.choice(templates) if templates else None
            # Web uses ?? / explicit null checks for overrides: an empty
            # plain-text override suppresses the campaign body; desktop
            # used `or`, which re-applied it.
            subject = render(recip["subject_override"]
                             if recip.get("subject_override") is not None
                             else (tpl["subject"] if tpl else camp["subject"]), variables)
            html = render(recip["html_body_override"]
                          if recip.get("html_body_override") is not None
                          else (tpl["html_body"] if tpl else camp["html_body"]), variables)
            plain = render(recip["plain_text_body_override"]
                           if recip.get("plain_text_body_override") is not None
                           else (tpl["plain_text_body"] if tpl else camp.get("plain_text_body")), variables)
            # The job's assigned SMTP server (round-robin at start time) is
            # tried first for this send, like the web pool's preferred server.
            job_pool = self.smtp_factory(
                conn, camp["user_id"],
                job.get("smtp_server_id") or camp.get("smtp_server_id"))
            ok, server_id, error = job_pool.send_email(
                camp.get("sender_name") or "", camp.get("sender_email") or "",
                recip["email_snapshot"], subject, html, plain, attachments)
            if ok:
                # Web markSubmitted leaves attempts untouched (only the
                # failure path increments it) and stores the provider
                # Message-ID (PHPMailer getLastMessageID).
                conn.execute(
                    "UPDATE email_jobs SET status='submitted',"
                    " pacing_reserved=0, completed_at=?, smtp_server_id=?"
                    " WHERE id=?",
                    (_now(), server_id, job["id"]))
                # Web recipient status after success is 'submitted' (not
                # 'sent'); CampaignRepository::incrementSubmitted also bumps
                # both submitted_count and sent_count (see refresh counts).
                conn.execute(
                    "UPDATE campaign_recipients SET status='submitted', sent_at=?,"
                    " smtp_server_id=?, provider_message_id=? WHERE id=?",
                    (_now(), server_id,
                     getattr(job_pool, "last_message_id", None), recip["id"]))
                sent += 1
            else:
                attempts = int(job["attempts"]) + 1
                # Web QueueService permanent-failure rule: message-rejected
                # = the pool's lastUsedServerId is not null (the server
                # accepted the connection, so the message/recipient is at
                # fault) -> fail immediately, no retry. A server-level
                # failure (server_id None) retries until max attempts.
                message_rejected = server_id is not None
                if message_rejected or attempts >= max_attempts:
                    conn.execute(
                        "UPDATE email_jobs SET status='failed', attempts=?,"
                        " pacing_reserved=0, completed_at=?, last_error=?"
                        " WHERE id=?",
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
                        " pacing_reserved=0, available_at=?, last_error=?"
                        " WHERE id=?",
                        (attempts, available, error[:2000], job["id"]))
            conn.commit()
            refresh_campaign_counts(conn, campaign_id)
            # Realtime progress: tell the UI after EVERY mail, so the
            # bar moves the moment that mail is sent — not only when
            # the whole wave ends (see run()).
            self._emit()
            if delay:
                time.sleep(delay)
        # Web QueueService: if this batch quarantined a server, redistribute
        # the remaining pending jobs across the smaller pool.
        try:
            remaining = _active_server_ids(conn, camp["user_id"],
                                           camp.get("smtp_server_id"))
            if set(start_server_ids) - set(remaining):
                _reschedule_pending(conn, campaign_id, camp["user_id"],
                                    camp.get("send_interval_seconds"),
                                    camp.get("batch_size"), remaining)
        except Exception:
            pass
        return {"processed": len(jobs), "sent": sent, "failed": failed}

    def _emit(self):
        """Fire the UI event (if any). Guarded — the worker must never
        crash because a UI callback failed."""
        if self.on_event:
            try:
                self.on_event("worker")
            except Exception:
                pass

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
