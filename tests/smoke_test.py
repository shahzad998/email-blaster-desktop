"""Headless smoke tests — no GUI needed. Run:  python -m unittest discover -s tests -v

Covers: DB creation + all tables, first-user-becomes-admin + login
(wrong/correct password), contact CRUD + CSV import preview/commit,
template + personalisation render, SMTP server record + validation,
campaign + recipients + queue worker against a mocked smtplib.SMTP
(no real email is ever sent), pause/resume/cancel transitions.
"""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import auth, services as svc  # noqa: E402
from app.csv_import import analyze_csv, commit_rows  # noqa: E402
from app.database import connect, init_db, TABLES  # noqa: E402
from app.personalization import render  # noqa: E402
from app.queue_worker import QueueWorker  # noqa: E402
from app.smtp_sender import SmtpPool  # noqa: E402


class FakeSMTP:
    """Stand-in for smtplib.SMTP/SMTP_SSL — records sends, never connects."""
    sent = []

    def __init__(self, host, port, timeout=15):
        self.host, self.port = host, port

    def ehlo(self):
        return None

    def starttls(self):
        return None

    def login(self, user, password):
        return None

    def send_message(self, msg):
        FakeSMTP.sent.append(msg)

    def quit(self):
        return None


def make_user(conn, name="Admin", email="admin@example.com"):
    ok, msg, user = auth.register(conn, name, email, "password123")
    assert ok, msg
    return user


class SmokeTest(unittest.TestCase):
    def setUp(self):
        FakeSMTP.sent = []
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "test.db")
        self.conn = connect(self.db)
        init_db(self.conn)
        self.user = make_user(self.conn)
        self.uid = self.user["id"]

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_tables_created(self):
        names = [r[0] for r in self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")]
        for t in TABLES:
            self.assertIn(t, names, f"missing table {t}")

    def test_first_user_is_admin_and_login(self):
        self.assertEqual(self.user["role"], "admin")
        ok, msg, _ = auth.authenticate(self.conn, "admin@example.com", "wrongpass")
        self.assertFalse(ok)
        ok, msg, user = auth.authenticate(self.conn, "admin@example.com", "password123")
        self.assertTrue(ok, msg)
        self.assertEqual(user["email"], "admin@example.com")
        # registration now closed (second account cannot self-register)
        ok, msg, _ = auth.register(self.conn, "Second", "second@example.com", "password123")
        self.assertFalse(ok)

    def test_contacts_and_csv_import(self):
        ok, msg, cid = svc.create_contact(self.conn, self.uid, "Ali@Example.com", "Ali", "Khan")
        self.assertTrue(ok, msg)
        # duplicate email rejected (409 equivalent)
        ok, _, _ = svc.create_contact(self.conn, self.uid, "ali@example.com", "Ali", "Khan")
        self.assertFalse(ok)
        csv_path = os.path.join(self.tmp.name, "contacts.csv")
        with open(csv_path, "w") as f:
            f.write("email,first_name,last_name\n"
                    "sara@example.com,Sara,Ahmed\n"
                    "bad-email,Bad,User\n"
                    "ali@example.com,Ali,Dup\n"
                    "sara@example.com,Sara,Dup\n")
        result = analyze_csv(csv_path, self.uid, self.conn)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["valid_count"], 1)
        self.assertEqual(result["invalid_count"], 1)
        self.assertEqual(result["duplicate_in_file_count"], 1)
        self.assertEqual(result["duplicate_in_db_count"], 1)
        res = commit_rows(self.conn, self.uid, result["valid_rows"])
        self.assertEqual(res["created"], 1)
        self.assertEqual(len(svc.list_contacts(self.conn, self.uid)), 2)

    def test_template_personalisation(self):
        ok, _, tid = svc.create_template(self.conn, self.uid, "Welcome",
                                         "Hi {{first_name}}", "<p>Hello {{first_name}} {{last_name}} ({{email}})</p>")
        self.assertTrue(ok)
        t = svc.list_templates(self.conn, self.uid)[0]
        self.assertEqual(render(t["subject"], {"first_name": "Ali"}), "Hi Ali")
        self.assertEqual(render(t["html_body"], {"first_name": "Ali", "last_name": "Khan",
                                                 "email": "ali@example.com"}),
                         "<p>Hello Ali Khan (ali@example.com)</p>")
        self.assertEqual(render("Hello {{missing}}!", {}), "Hello !")
        ok, _, _ = svc.duplicate_template(self.conn, self.uid, tid)
        self.assertTrue(ok)
        self.assertEqual(len(svc.list_templates(self.conn, self.uid)), 2)

    def test_smtp_server_validation_and_record(self):
        from app.smtp_sender import validate_server_input
        self.assertIsNotNone(validate_server_input({"label": "", "host": "smtp.example.com",
                                                    "port": 587, "encryption": "tls",
                                                    "username": "u", "from_email": "a@b.com"}))
        self.assertIsNone(validate_server_input({"label": "L", "host": "smtp.example.com",
                                                 "port": 587, "encryption": "tls",
                                                 "username": "u", "from_email": "a@b.com"}))
        ok, msg, sid = svc.create_smtp_server(self.conn, self.user,
                                              {"label": "Test", "host": "smtp.example.com",
                                               "port": "587", "encryption": "tls",
                                               "username": "user", "password": "secret",
                                               "from_email": "sender@example.com"})
        self.assertTrue(ok, msg)
        servers = svc.list_smtp_servers(self.conn, self.user)
        self.assertEqual(len(servers), 1)
        # password is not stored in plain text
        self.assertNotIn("secret", servers[0]["encrypted_password"])
        # test connection via fake SMTP
        pool = SmtpPool(self.conn, smtp_class=FakeSMTP)
        ok, msg = pool.test_connection(servers[0])
        self.assertTrue(ok, msg)

    def test_campaign_lifecycle_and_worker(self):
        # SMTP server + list with 2 contacts
        svc.create_smtp_server(self.conn, self.user,
                               {"label": "Test", "host": "smtp.example.com", "port": "587",
                                "encryption": "tls", "username": "user", "password": "secret",
                                "from_email": "sender@example.com"})
        ok, _, lid = svc.create_contact_list(self.conn, self.uid, "Launch list")
        self.assertTrue(ok)
        for email in ("a@example.com", "b@example.com"):
            ok, _, cid = svc.create_contact(self.conn, self.uid, email, "First", "Last")
            self.assertTrue(ok)
            svc.add_members(self.conn, self.uid, lid, [cid])
        ok, msg, camp_id = svc.create_campaign(self.conn, self.uid, {
            "name": "Launch", "subject": "Hi {{first_name}}",
            "sender_name": "MailerPro", "sender_email": "sender@example.com",
            "html_body": "<p>Hello {{first_name}}</p>", "contact_list_id": lid})
        self.assertTrue(ok, msg)
        # start requires draft; creates recipients + jobs
        ok, msg = svc.start_campaign(self.conn, self.uid, camp_id)
        self.assertTrue(ok, msg)
        self.assertEqual(len(svc.campaign_recipients(self.conn, self.uid, camp_id)), 2)
        # pause before worker runs -> worker must send nothing
        ok, msg = svc.pause_campaign(self.conn, self.uid, camp_id)
        self.assertTrue(ok, msg)
        worker = QueueWorker(self.db, smtp_factory=lambda c, u, p=None: SmtpPool(c, u, p, smtp_class=FakeSMTP))
        worker.run_once()
        self.assertEqual(len(FakeSMTP.sent), 0)
        # resume -> worker sends both via fake SMTP
        ok, msg = svc.resume_campaign(self.conn, self.uid, camp_id)
        self.assertTrue(ok, msg)
        worker.run_once()
        self.assertEqual(len(FakeSMTP.sent), 2)
        self.assertIn("Hi First", FakeSMTP.sent[0]["Subject"])
        camp = svc.get_campaign(self.conn, self.uid, camp_id)
        self.assertEqual(camp["status"], "completed")
        self.assertEqual(camp["sent_count"], 2)
        # restart an ended campaign back to draft
        ok, msg = svc.restart_campaign(self.conn, self.uid, camp_id)
        self.assertTrue(ok, msg)
        self.assertEqual(svc.get_campaign(self.conn, self.uid, camp_id)["status"], "draft")
        # start again, then cancel before worker runs
        ok, msg = svc.start_campaign(self.conn, self.uid, camp_id)
        self.assertTrue(ok, msg)
        ok, msg = svc.cancel_campaign(self.conn, self.uid, camp_id)
        self.assertTrue(ok, msg)
        self.assertEqual(svc.get_campaign(self.conn, self.uid, camp_id)["status"], "cancelled")
        worker.run_once()
        self.assertEqual(len(FakeSMTP.sent), 2)  # no new sends after cancel
        # retry on a cancelled campaign is rejected (web rule)
        ok, _ = svc.retry_failed(self.conn, self.uid, camp_id)
        self.assertFalse(ok)


if __name__ == "__main__":
    unittest.main()
