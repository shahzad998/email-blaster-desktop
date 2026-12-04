"""Headless smoke tests — no GUI needed. Run:  python -m unittest discover -s tests -v

Covers: DB creation + all tables, first-user-becomes-admin + login
(wrong/correct password), contact CRUD + CSV import preview/commit,
template + personalisation render, SMTP server record + validation,
campaign + recipients + queue worker against a mocked smtplib.SMTP
(no real email is ever sent), pause/resume/cancel transitions.
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import tkinter as tk
import types
import unittest
import zipfile
from datetime import datetime, timedelta, timezone
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import auth, licensing as lic_mod, services as svc  # noqa: E402
from app.csv_import import (analyze_csv, analyze_file, commit_rows,
                            custom_vars_text, parse_custom_vars_text)  # noqa: E402
from app.spreadsheet import read_rows, write_xlsx  # noqa: E402
from app.database import SCHEMA, connect, init_db, TABLES  # noqa: E402
from app.personalization import render, variables_for_contact  # noqa: E402
from app.queue_worker import QueueWorker, reserve_pacing  # noqa: E402
from app.smtp_sender import SmtpPool  # noqa: E402
from app.ui import pages_admin  # noqa: E402
from app.ui import pages_campaigns  # noqa: E402
from app.ui.theme import palette  # noqa: E402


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
        # password material is never in the list output (web toArray)
        self.assertNotIn("encrypted_password", servers[0])
        # …but it IS stored, obfuscated, in the row itself
        row = self.conn.execute("SELECT * FROM smtp_servers WHERE id=?",
                                (sid,)).fetchone()
        self.assertNotIn("secret", row["encrypted_password"])
        # test connection via fake SMTP (needs the full row, password incl.)
        pool = SmtpPool(self.conn, smtp_class=FakeSMTP)
        ok, msg = pool.test_connection(dict(row))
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
            "html_body": "<p>Hello {{first_name}}</p>", "contact_list_id": lid,
            # Web default batch is 1, so 2 recipients land in different
            # pacing waves; pass 25 so both are due in wave 0 here.
            "batch_size": 25})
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
        # restart an ended campaign: web restartAsDraft creates a NEW
        # "(Restart)" draft and the old run stays completed in history.
        ok, msg, new_id = svc.restart_campaign(self.conn, self.uid, camp_id)
        self.assertTrue(ok, msg)
        self.assertIsNotNone(new_id)
        self.assertNotEqual(new_id, camp_id)
        self.assertEqual(svc.get_campaign(self.conn, self.uid, camp_id)["status"], "completed")
        new_camp = svc.get_campaign(self.conn, self.uid, new_id)
        self.assertEqual(new_camp["status"], "draft")
        self.assertEqual(new_camp["name"], "Launch (Restart)")
        self.assertEqual(new_camp["subject"], "Hi {{first_name}}")
        self.assertEqual(new_camp["contact_list_id"], lid)
        # start the fresh draft again, then cancel before worker runs
        ok, msg = svc.start_campaign(self.conn, self.uid, new_id)
        self.assertTrue(ok, msg)
        ok, msg = svc.cancel_campaign(self.conn, self.uid, new_id)
        self.assertTrue(ok, msg)
        self.assertEqual(svc.get_campaign(self.conn, self.uid, new_id)["status"], "cancelled")
        worker.run_once()
        self.assertEqual(len(FakeSMTP.sent), 2)  # no new sends after cancel
        # retry on a cancelled campaign is rejected (web rule)
        ok, _ = svc.retry_failed(self.conn, self.uid, new_id)
        self.assertFalse(ok)


class ContactListFlowTest(unittest.TestCase):
    """Regression tests for the contact -> list flow (web contacts.js +
    ContactController::create + CsvImportService::commit) and the
    campaign/SMTP gaps fixed in the same pass."""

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

    def test_create_contact_with_list(self):
        ok, _, lid = svc.create_contact_list(self.conn, self.uid, "Launch")
        self.assertTrue(ok)
        ok, msg, cid = svc.create_contact(self.conn, self.uid, "ali@example.com",
                                          "Ali", "Khan", list_id=lid)
        self.assertTrue(ok, msg)
        _lst, members = svc.list_members(self.conn, self.uid, lid)
        self.assertEqual([m["email"] for m in members], ["ali@example.com"])
        self.assertEqual(svc.list_contact_lists(self.conn, self.uid)[0]["member_count"], 1)

    def test_existing_contact_added_to_list_not_an_error(self):
        ok, _, lid1 = svc.create_contact_list(self.conn, self.uid, "List One")
        ok, _, lid2 = svc.create_contact_list(self.conn, self.uid, "List Two")
        ok, _, cid = svc.create_contact(self.conn, self.uid, "ali@example.com", "Ali", "Khan")
        self.assertTrue(ok)
        # same email + a list -> added to that list (web already_exists)
        ok, msg, cid2 = svc.create_contact(self.conn, self.uid, "ali@example.com",
                                           "Ali", "Khan", list_id=lid1)
        self.assertTrue(ok, msg)
        self.assertEqual(cid2, cid)
        _lst, members = svc.list_members(self.conn, self.uid, lid1)
        self.assertEqual(len(members), 1)
        # same email + a second list -> also added there
        ok, _, _ = svc.create_contact(self.conn, self.uid, "ali@example.com",
                                      "Ali", "Khan", list_id=lid2)
        self.assertTrue(ok)
        # duplicate with NO list is still an error
        ok, _, _ = svc.create_contact(self.conn, self.uid, "ali@example.com")
        self.assertFalse(ok)

    def test_create_contact_with_new_list_name(self):
        ok, msg, cid = svc.create_contact(self.conn, self.uid, "ali@example.com",
                                          "Ali", "Khan", new_list_name="Fresh List")
        self.assertTrue(ok, msg)
        lists = svc.list_contact_lists(self.conn, self.uid)
        self.assertEqual([l["name"] for l in lists], ["Fresh List"])
        _lst, members = svc.list_members(self.conn, self.uid, lists[0]["id"])
        self.assertEqual(len(members), 1)
        # a list with that name already exists -> error, no contact created
        ok, _, _ = svc.create_contact(self.conn, self.uid, "bob@example.com",
                                      "Bob", "X", new_list_name="Fresh List")
        self.assertFalse(ok)
        self.assertEqual(len(svc.list_contacts(self.conn, self.uid)), 1)

    def test_suppressed_contact_created_unsubscribed(self):
        self.conn.execute("INSERT INTO unsubscribe_list (user_id, email, source)"
                          " VALUES (?,?, 'manual')", (self.uid, "gone@example.com"))
        self.conn.commit()
        ok, _, cid = svc.create_contact(self.conn, self.uid, "gone@example.com", "Gone", "X")
        self.assertTrue(ok)
        contact = svc.list_contacts(self.conn, self.uid)[0]
        self.assertEqual(contact["status"], "unsubscribed")

    def test_update_contact_email_is_not_editable(self):
        ok, _, cid = svc.create_contact(self.conn, self.uid, "ali@example.com", "Ali", "Khan")
        ok, msg = svc.update_contact(self.conn, self.uid, cid, email="new@example.com",
                                     first_name="Alicia", status="subscribed")
        self.assertTrue(ok, msg)
        contact = svc.list_contacts(self.conn, self.uid)[0]
        self.assertEqual(contact["email"], "ali@example.com")
        self.assertEqual(contact["first_name"], "Alicia")

    def test_csv_import_adds_existing_contacts_to_list(self):
        ok, _, lid = svc.create_contact_list(self.conn, self.uid, "Imported")
        ok, _, _ = svc.create_contact(self.conn, self.uid, "old@example.com", "Old", "X")
        csv_path = os.path.join(self.tmp.name, "c.csv")
        with open(csv_path, "w") as f:
            f.write("email,first_name,last_name\n"
                    "new@example.com,New,User\n"
                    "old@example.com,Old,Dup\n")
        result = analyze_csv(csv_path, self.uid, self.conn)
        self.assertTrue(result["ok"])
        self.assertEqual(result["duplicate_in_db_count"], 1)
        self.assertEqual(result["duplicate_in_db"][0]["contact_id"],
                         svc.list_contacts(self.conn, self.uid, search="old@")[0]["id"])
        existing_ids = [r["contact_id"] for r in result["duplicate_in_db"]]
        res = commit_rows(self.conn, self.uid, result["valid_rows"], lid,
                          existing_ids=existing_ids)
        self.assertEqual(res["created"], 1)
        self.assertEqual(res["added_existing_to_list"], 1)
        _lst, members = svc.list_members(self.conn, self.uid, lid)
        self.assertEqual(sorted(m["email"] for m in members),
                         ["new@example.com", "old@example.com"])
        # ignore_existing=True -> existing contact is NOT added
        ok, _, lid2 = svc.create_contact_list(self.conn, self.uid, "Second")
        res = commit_rows(self.conn, self.uid, [], lid2,
                          existing_ids=existing_ids, ignore_existing=True)
        self.assertEqual(res["added_existing_to_list"], 0)
        _lst, members = svc.list_members(self.conn, self.uid, lid2)
        self.assertEqual(members, [])

    def test_add_and_remove_member_and_list_filter(self):
        ok, _, lid = svc.create_contact_list(self.conn, self.uid, "VIP")
        ok, _, cid = svc.create_contact(self.conn, self.uid, "ali@example.com", "Ali", "Khan")
        ok, _, cid2 = svc.create_contact(self.conn, self.uid, "bob@example.com", "Bob", "X")
        ok, msg, n = svc.add_members(self.conn, self.uid, lid, [cid])
        self.assertTrue(ok, msg)
        self.assertEqual(n, 1)
        filtered = svc.list_contacts(self.conn, self.uid, list_id=lid)
        self.assertEqual([c["email"] for c in filtered], ["ali@example.com"])
        self.assertEqual(svc.count_contacts(self.conn, self.uid, list_id=lid), 1)
        self.assertTrue(svc.remove_member(self.conn, self.uid, lid, cid))
        self.assertEqual(svc.list_contacts(self.conn, self.uid, list_id=lid), [])

    def test_campaign_edit_paused_delete_ended_and_recipient_override(self):
        svc.create_smtp_server(self.conn, self.user,
                               {"label": "Test", "host": "smtp.example.com", "port": "587",
                                "encryption": "tls", "username": "user", "password": "secret",
                                "from_email": "sender@example.com"})
        ok, _, lid = svc.create_contact_list(self.conn, self.uid, "Launch")
        ok, _, cid = svc.create_contact(self.conn, self.uid, "a@example.com", "Ann", "A")
        svc.add_members(self.conn, self.uid, lid, [cid])
        ok, _, camp_id = svc.create_campaign(self.conn, self.uid, {
            "name": "Launch", "subject": "Hi {{first_name}}",
            "sender_name": "S", "sender_email": "sender@example.com",
            "html_body": "<p>Hello</p>", "contact_list_id": lid})
        self.assertTrue(ok)
        ok, _ = svc.start_campaign(self.conn, self.uid, camp_id)
        self.assertTrue(ok)
        ok, _ = svc.pause_campaign(self.conn, self.uid, camp_id)
        self.assertTrue(ok)
        # web: draft OR paused campaigns can be edited
        ok, msg = svc.update_campaign(self.conn, self.uid, camp_id, {
            "name": "Launch 2", "subject": "Hi {{first_name}}",
            "sender_name": "S", "sender_email": "sender@example.com",
            "html_body": "<p>Hello 2</p>", "contact_list_id": lid})
        self.assertTrue(ok, msg)
        # web: per-recipient override only while paused + pending
        recip = svc.campaign_recipients(self.conn, self.uid, camp_id)[0]
        ok, msg = svc.update_recipient_override(
            self.conn, self.uid, camp_id, recip["id"],
            subject_override="Personal hi", html_body_override="<p>Just for you</p>")
        self.assertTrue(ok, msg)
        recip = svc.campaign_recipients(self.conn, self.uid, camp_id)[0]
        self.assertEqual(recip["subject_override"], "Personal hi")
        # override must not be empty when set
        ok, _ = svc.update_recipient_override(
            self.conn, self.uid, camp_id, recip["id"], subject_override="  ")
        self.assertFalse(ok)
        # cancel, then delete an ended campaign (web allows it)
        ok, _ = svc.cancel_campaign(self.conn, self.uid, camp_id)
        self.assertTrue(ok)
        ok, msg = svc.delete_campaign(self.conn, self.uid, camp_id)
        self.assertTrue(ok, msg)
        # bulk delete skips active campaigns
        ok, _, camp2 = svc.create_campaign(self.conn, self.uid, {
            "name": "Draft", "subject": "S", "sender_name": "S",
            "sender_email": "sender@example.com", "html_body": "<p>x</p>",
            "contact_list_id": lid})
        deleted, skipped = svc.delete_many_campaigns(self.conn, self.uid, [camp2, 99999])
        self.assertEqual((deleted, skipped), (1, 1))

    def test_bulk_add_backups_to_pool(self):
        data = {"label": "B1", "host": "smtp.example.com", "port": "587",
                "encryption": "tls", "username": "u", "password": "secret",
                "from_email": "a@b.com"}
        ok, _, b1 = svc.submit_smtp_backup(self.conn, self.user, data)
        self.assertTrue(ok)
        ok, _, b2 = svc.submit_smtp_backup(self.conn, self.user,
                                           dict(data, label="B2"))
        self.assertTrue(ok)
        added, skipped, failures = svc.bulk_add_backups_to_pool(self.conn, self.user, [b1, b2])
        self.assertEqual((added, skipped), (2, 0))
        self.assertEqual(failures, [])
        added, skipped, failures = svc.bulk_add_backups_to_pool(self.conn, self.user, [b1])
        self.assertEqual((added, skipped), (0, 1))
        self.assertEqual(len(failures), 1)
        self.assertEqual(failures[0]["id"], b1)

    def test_export_csv_has_created_at_column(self):
        svc.create_contact(self.conn, self.uid, "ali@example.com", "Ali", "Khan")
        path = os.path.join(self.tmp.name, "out.csv")
        svc.export_contacts_csv(self.conn, self.uid, path)
        with open(path) as f:
            header = f.readline().strip()
        self.assertEqual(header, "email,first_name,last_name,status,created_at")


class FormDialogMultilineTest(unittest.TestCase):
    """Regression: FormDialog used to save every multiline field as empty.

    The __widget Text value was written to key[:-9] ("html_bod") instead of
    key[:-8] ("html_body"), so html_body was always "" and every template /
    campaign save failed with "HTML body is required" even though the user
    had typed it. Needs a display — run under xvfb-run; skipped otherwise.
    """

    def test_multiline_html_body_is_saved(self):
        try:
            import tkinter as tk
            from app.ui.helpers import FormDialog
        except Exception as exc:  # noqa: BLE001
            self.skipTest(f"tkinter unavailable: {exc}")
        try:
            root = tk.Tk()
        except Exception as exc:  # noqa: BLE001 - no display
            self.skipTest(f"no display: {exc}")
        root.withdraw()
        html = "<h1>Hi {{first_name}}</h1><p>Welcome!</p>"
        result = {}

        def fill_and_save():
            # dialog is the only Toplevel; fill its Text widgets, then Save
            for widget in list(root.winfo_children()):
                if not isinstance(widget, tk.Toplevel):
                    continue
                def walk(w):
                    try:
                        if isinstance(w, tk.Text):
                            w.delete("1.0", "end")
                            w.insert("1.0", html)
                        children = w.winfo_children()
                    except Exception:
                        return
                    for child in children:
                        walk(child)
                walk(widget)
                result["done"] = True
                # click Save, then stop — the dialog is destroyed by Save
                for frame in list(widget.winfo_children()):
                    try:
                        buttons = frame.winfo_children()
                    except Exception:
                        continue
                    for btn in buttons:
                        try:
                            if btn.cget("text") == "Save":
                                btn.invoke()
                                return
                        except Exception:
                            continue

        root.after(300, fill_and_save)
        dlg = FormDialog(root, "Template", [
            ("name", "Name", "text", None),
            ("html_body", "HTML body", "multiline", None),
            ("plain_text_body", "Plain-text body", "multiline", None)],
            {"name": "Welcome"})
        root.destroy()
        self.assertTrue(result.get("done"))
        self.assertIsNotNone(dlg.result, "dialog closed without saving")
        self.assertEqual(dlg.result.get("name"), "Welcome")
        self.assertEqual(dlg.result.get("html_body"), html)
        self.assertNotIn("html_bod", dlg.result)
        self.assertNotIn("plain_text_bod", dlg.result)


class CampaignStartTest(unittest.TestCase):
    """Web CampaignLifecycleService::start / start preview / restartAsDraft
    and SmtpServerPool scope + LRU ordering, as cloned in services.py."""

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

    def _list_with_contacts(self, name="Launch list", emails=("a@example.com", "b@example.com")):
        ok, _, lid = svc.create_contact_list(self.conn, self.uid, name)
        self.assertTrue(ok)
        for email in emails:
            ok, _, cid = svc.create_contact(self.conn, self.uid, email, "First", "Last")
            self.assertTrue(ok)
            svc.add_members(self.conn, self.uid, lid, [cid])
        return lid

    def _campaign(self, lid, batch_size=1, interval=30):
        ok, msg, cid = svc.create_campaign(self.conn, self.uid, {
            "name": "Launch", "subject": "Hi {{first_name}}",
            "sender_name": "MailerPro", "sender_email": "sender@example.com",
            "html_body": "<p>Hello {{first_name}}</p>", "contact_list_id": lid,
            "batch_size": batch_size, "send_interval_seconds": interval})
        self.assertTrue(ok, msg)
        return cid

    def _smtp(self, label="Test", who=None, active=True):
        who = self.user if who is None else who
        ok, msg, sid = svc.create_smtp_server(self.conn, who,
                                              {"label": label, "host": "smtp.example.com", "port": "587",
                                               "encryption": "tls", "username": "user", "password": "secret",
                                               "from_email": "sender@example.com"})
        self.assertTrue(ok, msg)
        if not active:
            self.conn.execute("UPDATE smtp_servers SET status='disabled' WHERE id=?", (sid,))
            self.conn.commit()
        return sid

    def test_start_blocked_without_smtp(self):
        lid = self._list_with_contacts()
        cid = self._campaign(lid)
        ok, msg = svc.start_campaign(self.conn, self.uid, cid)
        self.assertFalse(ok)
        self.assertIn("SMTP", msg)
        self.assertEqual(svc.get_campaign(self.conn, self.uid, cid)["status"], "draft")

    def test_start_blocked_without_list(self):
        self._smtp()
        ok, _, cid = svc.create_campaign(self.conn, self.uid, {
            "name": "NoList", "subject": "Hi",
            "sender_name": "MailerPro", "sender_email": "sender@example.com",
            "html_body": "<p>Hello</p>"})
        self.assertTrue(ok)
        ok, msg = svc.start_campaign(self.conn, self.uid, cid)
        self.assertFalse(ok)
        self.assertIn("list", msg.lower())

    def test_start_preview_shows_list_name_and_eligible_count(self):
        self._smtp()
        lid = self._list_with_contacts(emails=("a@example.com", "b@example.com", "c@example.com"))
        cid = self._campaign(lid)
        preview = svc.start_preview(self.conn, self.uid, cid)
        self.assertEqual(preview["list_name"], "Launch list")
        self.assertEqual(preview["member_count"], 3)
        self.assertEqual(preview["eligible_count"], 3)
        self.assertEqual(preview["smtp_server_count"], 1)
        # unsubscribe one member: eligible drops, total members stays 3
        row = self.conn.execute("SELECT id FROM contacts WHERE email='c@example.com'").fetchone()
        ok, msg = svc.update_contact(self.conn, self.uid, row["id"], status="unsubscribed")
        self.assertTrue(ok, msg)
        preview = svc.start_preview(self.conn, self.uid, cid)
        self.assertEqual(preview["member_count"], 3)
        self.assertEqual(preview["eligible_count"], 2)

    def test_start_preview_with_preferred_server_shows_its_label(self):
        # Regression: start_preview must not crash on a campaign with a
        # preferred server (the desktop smtp_servers table has no
        # is_active column — active servers use status='active').
        sid = self._smtp(label="Main SMTP")
        lid = self._list_with_contacts(emails=("a@example.com",))
        ok, msg, cid = svc.create_campaign(self.conn, self.uid, {
            "name": "Launch", "subject": "Hi", "sender_name": "MailerPro",
            "sender_email": "sender@example.com", "html_body": "<p>Hello</p>",
            "contact_list_id": lid, "smtp_server_id": sid,
            "batch_size": 1, "send_interval_seconds": 30})
        self.assertTrue(ok, msg)
        preview = svc.start_preview(self.conn, self.uid, cid)
        self.assertEqual(preview["smtp_label"], "Main SMTP")
        self.assertEqual(preview["smtp_server_count"], 1)

    def test_pacing_staggers_available_at(self):
        # 1 server x batch 1, interval 60: 3 recipients -> 3 waves, delays
        # 0s, 60s, 120s. Nothing is burst; the worker sends only wave 0.
        self._smtp()
        lid = self._list_with_contacts(emails=("a@example.com", "b@example.com", "c@example.com"))
        cid = self._campaign(lid, batch_size=1, interval=60)
        ok, msg = svc.start_campaign(self.conn, self.uid, cid)
        self.assertTrue(ok, msg)
        jobs = [dict(r) for r in self.conn.execute(
            "SELECT * FROM email_jobs WHERE campaign_id=? ORDER BY id", (cid,))]
        self.assertEqual(len(jobs), 3)
        # available_at is a "YYYY-MM-DD HH:MM:SS" timestamp: wave 0 due
        # now, wave 1 due ~60 s later, wave 2 ~120 s later.
        from datetime import datetime

        def _ts(v):
            return datetime.strptime(v, "%Y-%m-%d %H:%M:%S").timestamp()
        base = _ts(jobs[0]["available_at"])
        self.assertTrue(60 <= _ts(jobs[1]["available_at"]) - base < 120, jobs)
        self.assertTrue(120 <= _ts(jobs[2]["available_at"]) - base < 180, jobs)
        worker = QueueWorker(self.db, smtp_factory=lambda c, u, p=None: SmtpPool(c, u, p, smtp_class=FakeSMTP))
        worker.run_once()
        self.assertEqual(len(FakeSMTP.sent), 1)  # only the due wave
        camp = svc.get_campaign(self.conn, self.uid, cid)
        self.assertEqual(camp["status"], "running")

    def test_pool_own_only_and_lru(self):
        # A second user's server must not be used by the admin's pool.
        ok, msg, user2 = auth.create_user_by_admin(
            self.conn, self.uid, "Second", "second@example.com", "password123", "user")
        self.assertTrue(ok, msg)
        user2 = auth.get_user(self.conn, user2["id"])
        # A non-admin needs the SMTP permission to own servers (web
        # SmtpAccessMiddleware); grant it so user2 can have a pool.
        ok, msg = auth.set_smtp_permission(self.conn, self.uid, user2["id"], True)
        self.assertTrue(ok, msg)
        user2 = auth.get_user(self.conn, user2["id"])
        s_own = self._smtp("Own")
        s_other = self._smtp("Other", who=user2)
        pool = SmtpPool(self.conn, self.uid, smtp_class=FakeSMTP)
        self.assertEqual([s["id"] for s in pool.active_servers()], [s_own])
        # LRU: mark own server used, add a second own server -> the
        # never-used one comes first.
        self.conn.execute("UPDATE smtp_servers SET last_used_at=1 WHERE id=?", (s_own,))
        self.conn.commit()
        s_own2 = self._smtp("Own2")
        pool = SmtpPool(self.conn, self.uid, smtp_class=FakeSMTP)
        self.assertEqual([s["id"] for s in pool.active_servers()], [s_own2, s_own])

    def test_restart_creates_new_draft_keeps_old_run(self):
        self._smtp()
        lid = self._list_with_contacts()
        cid = self._campaign(lid, batch_size=25)
        ok, _ = svc.start_campaign(self.conn, self.uid, cid)
        self.assertTrue(ok)
        worker = QueueWorker(self.db, smtp_factory=lambda c, u, p=None: SmtpPool(c, u, p, smtp_class=FakeSMTP))
        worker.run_once()
        self.assertEqual(svc.get_campaign(self.conn, self.uid, cid)["status"], "completed")
        ok, msg, new_id = svc.restart_campaign(self.conn, self.uid, cid)
        self.assertTrue(ok, msg)
        self.assertIsNotNone(new_id)
        self.assertNotEqual(new_id, cid)
        self.assertEqual(svc.get_campaign(self.conn, self.uid, cid)["status"], "completed")
        self.assertEqual(len(svc.campaign_recipients(self.conn, self.uid, cid)), 2)
        new_camp = svc.get_campaign(self.conn, self.uid, new_id)
        self.assertEqual(new_camp["status"], "draft")
        self.assertEqual(new_camp["name"], "Launch (Restart)")
        self.assertEqual(new_camp["total_recipients"], 0)


class SessionTest(unittest.TestCase):
    """24-hour login session: a valid saved login skips the login form;
    expired, tampered or destroyed sessions (or a suspended user) do not."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "test.db")
        self.conn = connect(self.db)
        init_db(self.conn)
        self.user = make_user(self.conn)
        self.uid = self.user["id"]
        self.session_path = os.path.join(self.tmp.name, "session.json")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_create_then_load_returns_user(self):
        auth.create_session(self.conn, self.uid, self.session_path)
        loaded = auth.load_session(self.conn, self.session_path)
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded["id"], self.uid)
        self.assertNotIn("password_hash", loaded)

    def test_tampered_token_is_rejected(self):
        auth.create_session(self.conn, self.uid, self.session_path)
        import json
        with open(self.session_path, encoding="utf-8") as f:
            saved = json.load(f)
        saved["token"] = "0" * 64
        with open(self.session_path, "w", encoding="utf-8") as f:
            json.dump(saved, f)
        self.assertIsNone(auth.load_session(self.conn, self.session_path))

    def test_expired_session_is_rejected_and_cleared(self):
        auth.create_session(self.conn, self.uid, self.session_path)
        self.conn.execute("UPDATE user_sessions SET expires_at='2000-01-01 00:00:00'")
        self.conn.commit()
        self.assertIsNone(auth.load_session(self.conn, self.session_path))
        self.assertFalse(os.path.exists(self.session_path))

    def test_destroyed_session_is_rejected(self):
        auth.create_session(self.conn, self.uid, self.session_path)
        auth.destroy_session(self.conn, self.session_path)
        self.assertIsNone(auth.load_session(self.conn, self.session_path))

    def test_suspended_user_session_is_rejected(self):
        auth.create_session(self.conn, self.uid, self.session_path)
        auth.set_user_status(self.conn, self.uid, self.uid, "suspended")
        self.assertIsNone(auth.load_session(self.conn, self.session_path))


class AuthGuardsTest(unittest.TestCase):
    """Web auth guards: password_hash never leaves auth functions,
    logout is audited, set-smtp-permission guards."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "test.db")
        self.conn = connect(self.db)
        init_db(self.conn)
        self.user = make_user(self.conn)
        self.uid = self.user["id"]

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_user_dicts_have_no_password_hash(self):
        ok, _, user = auth.authenticate(self.conn, "admin@example.com", "password123")
        self.assertTrue(ok)
        self.assertNotIn("password_hash", user)
        self.assertNotIn("password_hash", auth.get_user(self.conn, self.uid))
        self.assertNotIn("password_hash", auth.list_users(self.conn)[0])

    def test_logout_is_audited(self):
        auth.logout(self.conn, self.uid)
        row = self.conn.execute(
            "SELECT * FROM audit_logs WHERE action='logout' AND user_id=?", (self.uid,)).fetchone()
        self.assertIsNotNone(row)

    def test_set_smtp_permission_guards(self):
        ok, msg, user2 = auth.create_user_by_admin(
            self.conn, self.uid, "Second", "second@example.com", "password123", "user")
        self.assertTrue(ok, msg)
        # target not found
        ok, msg = auth.set_smtp_permission(self.conn, self.uid, 9999, True)
        self.assertFalse(ok)
        # admin target
        ok, msg = auth.set_smtp_permission(self.conn, self.uid, self.uid, True)
        self.assertFalse(ok)
        # self-change (non-admin acting on self)
        ok, msg = auth.set_smtp_permission(self.conn, user2["id"], user2["id"], True)
        self.assertFalse(ok)
        # non-admin cannot change others either
        ok, msg = auth.set_smtp_permission(self.conn, user2["id"], self.uid, True)
        self.assertFalse(ok)
        # admin grants a normal user
        ok, msg = auth.set_smtp_permission(self.conn, self.uid, user2["id"], True)
        self.assertTrue(ok, msg)
        self.assertEqual(auth.get_user(self.conn, user2["id"])["can_manage_own_smtp"], 1)

    def test_registered_user_is_public_dict(self):
        # Registration is closed after the first account (web default), so
        # a second account comes via admin create — it must also be
        # returned without password_hash.
        ok, msg, user = auth.create_user_by_admin(
            self.conn, self.uid, "Third", "third@example.com", "password123", "user")
        self.assertTrue(ok, msg)
        self.assertNotIn("password_hash", user)


class FailingSMTP(FakeSMTP):
    """SMTP stand-in whose login always fails with a server-level error."""

    def login(self, user, password):
        raise ConnectionError("Connection refused")


class AuditRound2Test(unittest.TestCase):
    """Gaps from the second audit round (contacts/templates/SMTP/backup
    + campaigns/queue auditors): From/Reply-To, cancel pending-only,
    CSV var canonicalisation, template/list validation, backup
    permissions, SMTP import fidelity, test-connection side effects."""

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

    def _smtp(self, label="Test", who=None):
        who = self.user if who is None else who
        ok, msg, sid = svc.create_smtp_server(self.conn, who,
                                              {"label": label, "host": "smtp.example.com",
                                               "port": "587", "encryption": "tls",
                                               "username": "user", "password": "secret",
                                               "from_email": "sender@example.com"})
        self.assertTrue(ok, msg)
        return sid

    def _list_with_contacts(self, emails=("a@example.com", "b@example.com")):
        ok, _, lid = svc.create_contact_list(self.conn, self.uid, "Launch list")
        self.assertTrue(ok)
        for email in emails:
            ok, _, cid = svc.create_contact(self.conn, self.uid, email, "First", "Last")
            self.assertTrue(ok)
            svc.add_members(self.conn, self.uid, lid, [cid])
        return lid

    def test_from_is_server_identity_reply_to_is_campaign_sender(self):
        self._smtp()
        lid = self._list_with_contacts()
        ok, msg, cid = svc.create_campaign(self.conn, self.uid, {
            "name": "Launch", "subject": "Hi",
            "sender_name": "Brand News", "sender_email": "brand@example.com",
            "html_body": "<p>Hello</p>", "contact_list_id": lid, "batch_size": 25})
        self.assertTrue(ok, msg)
        ok, msg = svc.start_campaign(self.conn, self.uid, cid)
        self.assertTrue(ok, msg)
        worker = QueueWorker(self.db, smtp_factory=lambda c, u, p=None: SmtpPool(c, u, p, smtp_class=FakeSMTP))
        worker.run_once()
        self.assertEqual(len(FakeSMTP.sent), 2)
        # Web SmtpProvider: From = the SMTP server's identity, the
        # campaign sender is Reply-To (never From).
        self.assertIn("sender@example.com", FakeSMTP.sent[0]["From"])
        self.assertNotIn("brand@example.com", FakeSMTP.sent[0]["From"])
        self.assertIn("brand@example.com", FakeSMTP.sent[0]["Reply-To"])

    def test_cancel_cancels_pending_only(self):
        self._smtp()
        lid = self._list_with_contacts(emails=("a@example.com", "b@example.com", "c@example.com"))
        ok, _, cid = svc.create_campaign(self.conn, self.uid, {
            "name": "Launch", "subject": "Hi",
            "sender_name": "MailerPro", "sender_email": "sender@example.com",
            "html_body": "<p>Hello</p>", "contact_list_id": lid, "batch_size": 25})
        self.assertTrue(ok)
        ok, _ = svc.start_campaign(self.conn, self.uid, cid)
        self.assertTrue(ok)
        # Simulate one job already in flight.
        self.conn.execute("UPDATE email_jobs SET status='processing', locked_at='2026-12-02 00:00:00',"
                          " locked_by='other-worker' WHERE campaign_id=? AND id="
                          " (SELECT MIN(id) FROM email_jobs WHERE campaign_id=?)",
                          (cid, cid))
        self.conn.commit()
        ok, msg = svc.cancel_campaign(self.conn, self.uid, cid)
        self.assertTrue(ok, msg)
        states = [r[0] for r in self.conn.execute(
            "SELECT status FROM email_jobs WHERE campaign_id=? ORDER BY id", (cid,))]
        self.assertEqual(states, ["processing", "cancelled", "cancelled"])
        self.assertIn("in flight will still complete", msg)

    def test_csv_var_columns_canonicalised_to_variable_n(self):
        path = os.path.join(self.tmp.name, "in.csv")
        with open(path, "w", newline="") as f:
            f.write("email,first_name,var1,var_2,variable3\n"
                    "a@example.com,Ann,one,two,three\n")
        result = analyze_csv(path, self.uid, self.conn)
        self.assertTrue(result["ok"], result)
        custom = json.loads(result["valid_rows"][0]["custom_data"])
        self.assertEqual(custom, {"variable1": "one", "variable2": "two",
                                  "variable3": "three"})
        # …so {{variable1}} now renders for CSV-imported contacts.
        self.assertEqual(render("Hi {{variable1}}", variables_for_contact(
            {"first_name": "Ann", "last_name": "", "email": "a@example.com",
             "custom_data": result["valid_rows"][0]["custom_data"]})), "Hi one")

    def test_csv_blank_rows_are_skipped_not_invalid(self):
        path = os.path.join(self.tmp.name, "in.csv")
        with open(path, "w", newline="") as f:
            f.write("email,first_name\n\na@example.com,Ann\n\nb@example.com,Bob\n")
        result = analyze_csv(path, self.uid, self.conn)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["total_rows"], 2)
        self.assertEqual(result["invalid_count"], 0)
        self.assertEqual(result["valid_count"], 2)

    def test_csv_commit_sets_consent_and_audits(self):
        path = os.path.join(self.tmp.name, "in.csv")
        with open(path, "w", newline="") as f:
            f.write("email,first_name\na@example.com,Ann\n")
        result = analyze_csv(path, self.uid, self.conn)
        res = commit_rows(self.conn, self.uid, result["valid_rows"])
        self.assertEqual(res["created"], 1)
        row = self.conn.execute("SELECT * FROM contacts WHERE email='a@example.com'").fetchone()
        self.assertEqual(row["consent_source"], "csv_import")
        self.assertIsNotNone(row["consent_timestamp"])
        audit = self.conn.execute(
            "SELECT * FROM audit_logs WHERE action='contacts_csv_imported'").fetchone()
        self.assertIsNotNone(audit)

    def test_template_duplicate_names_loop_and_validation(self):
        ok, _, tid = svc.create_template(self.conn, self.uid, "Welcome", "Hi", "<p>x</p>")
        self.assertTrue(ok)
        ok, msg, tid2 = svc.duplicate_template(self.conn, self.uid, tid)
        self.assertTrue(ok, msg)
        self.assertEqual(svc.list_templates(self.conn, self.uid)[0]["name"], "Welcome (Copy)")
        ok, msg, tid3 = svc.duplicate_template(self.conn, self.uid, tid)
        self.assertTrue(ok, msg)
        names = {t["name"] for t in svc.list_templates(self.conn, self.uid)}
        self.assertIn("Welcome (Copy) 2", names)
        # duplicate name + missing html body are rejected (web 409 / required)
        ok, msg, _ = svc.create_template(self.conn, self.uid, "Welcome", "Hi", "<p>x</p>")
        self.assertFalse(ok)
        ok, msg, _ = svc.create_template(self.conn, self.uid, "NoBody", "Hi", "   ")
        self.assertFalse(ok)
        self.assertIn("HTML body", msg)

    def test_list_name_validation_and_duplicate(self):
        ok, msg, _ = svc.create_contact_list(self.conn, self.uid, "x" * 191)
        self.assertFalse(ok)
        ok, _, lid = svc.create_contact_list(self.conn, self.uid, "VIP")
        self.assertTrue(ok)
        ok, msg, _ = svc.create_contact_list(self.conn, self.uid, "VIP")
        self.assertFalse(ok)
        ok, msg = svc.update_contact_list(self.conn, self.uid, lid, "VIP")
        self.assertTrue(ok)  # same name on the same list is fine

    def test_create_contact_ignores_caller_status_and_sets_consent(self):
        ok, msg, cid = svc.create_contact(self.conn, self.uid, "a@example.com",
                                          "Ann", "A", status="bounced")
        self.assertTrue(ok, msg)
        row = self.conn.execute("SELECT * FROM contacts WHERE id=?", (cid,)).fetchone()
        self.assertEqual(row["status"], "subscribed")  # web: not a create field
        self.assertEqual(row["consent_source"], "manual_entry")
        self.assertIsNotNone(row["consent_timestamp"])

    def test_update_contact_no_changes_message(self):
        ok, _, cid = svc.create_contact(self.conn, self.uid, "a@example.com", "Ann", "A")
        self.assertTrue(ok)
        ok, msg = svc.update_contact(self.conn, self.uid, cid,
                                     first_name="Ann", last_name="A", status="subscribed")
        self.assertTrue(ok)
        self.assertEqual(msg, "No changes were made.")

    def test_delete_many_contacts_caps_at_500(self):
        ids = list(range(1, 502))
        self.assertEqual(svc.delete_many_contacts(self.conn, self.uid, ids), 0)
        ok, _, cid = svc.create_contact(self.conn, self.uid, "a@example.com", "Ann", "A")
        self.assertTrue(ok)
        self.assertEqual(svc.delete_many_contacts(self.conn, self.uid, [cid]), 1)

    def test_smtp_list_scope_and_password_stripping(self):
        self._smtp("Global")
        ok, msg, user2 = auth.create_user_by_admin(
            self.conn, self.uid, "Second", "second@example.com", "password123", "user")
        self.assertTrue(ok, msg)
        user2 = auth.get_user(self.conn, user2["id"])
        # No permission: sees nothing (web 403).
        self.assertEqual(svc.list_smtp_servers(self.conn, user2), [])
        auth.set_smtp_permission(self.conn, self.uid, user2["id"], True)
        user2 = auth.get_user(self.conn, user2["id"])
        # With permission: own pool ONLY — never the global pool (web rule).
        self._smtp("Own", who=user2)
        mine = svc.list_smtp_servers(self.conn, user2)
        self.assertEqual([s["label"] for s in mine], ["Own"])
        self.assertNotIn("encrypted_password", mine[0])

    def test_backup_add_to_pool_and_delete_are_admin_only(self):
        data = {"label": "B1", "host": "smtp.example.com", "port": "587",
                "encryption": "tls", "username": "u", "password": "secret",
                "from_email": "a@b.com"}
        ok, _, bid = svc.submit_smtp_backup(self.conn, self.user, data)
        self.assertTrue(ok)
        ok, msg, user2 = auth.create_user_by_admin(
            self.conn, self.uid, "Second", "second@example.com", "password123", "user")
        self.assertTrue(ok, msg)
        user2 = auth.get_user(self.conn, user2["id"])
        auth.set_smtp_permission(self.conn, self.uid, user2["id"], True)
        user2 = auth.get_user(self.conn, user2["id"])
        ok, msg = svc.add_backup_to_pool(self.conn, user2, bid)
        self.assertFalse(ok)
        self.assertFalse(svc.delete_smtp_backup(self.conn, user2, bid))
        # Admin: added to the GLOBAL pool (owner NULL), audited.
        ok, msg = svc.add_backup_to_pool(self.conn, self.user, bid)
        self.assertTrue(ok, msg)
        server = self.conn.execute(
            "SELECT * FROM smtp_servers WHERE label='B1'").fetchone()
        self.assertIsNone(server["owner_user_id"])
        audit = self.conn.execute(
            "SELECT * FROM audit_logs WHERE action='smtp_backup_added_to_pool'").fetchone()
        self.assertIsNotNone(audit)
        self.assertTrue(svc.delete_smtp_backup(self.conn, self.user, bid))

    def test_smtp_import_aliases_normalisation_and_fail_whole_file(self):
        path = os.path.join(self.tmp.name, "servers.csv")
        with open(path, "w", newline="") as f:
            f.write("server_name,smtp_host,smtp_port,user,pass,sender_email,encryption\n"
                    "Alias,smtp.example.com,587,u,secret,a@b.com,starttls\n")
        ok, msg, n = svc.import_smtp_csv(self.conn, self.user, path)
        self.assertTrue(ok, msg)
        self.assertEqual(n, 1)
        row = self.conn.execute("SELECT * FROM smtp_servers WHERE label='Alias'").fetchone()
        self.assertEqual(row["host"], "smtp.example.com")
        self.assertEqual(row["encryption"], "tls")  # starttls -> tls
        # One bad row fails the whole file: nothing is imported.
        bad = os.path.join(self.tmp.name, "bad.csv")
        with open(bad, "w", newline="") as f:
            f.write("label,host,port,username,password,from_email\n"
                    "Good,smtp.example.com,587,u,secret,a@b.com\n"
                    "Bad,,587,u,secret,a@b.com\n")
        ok, msg, n = svc.import_smtp_csv(self.conn, self.user, bad)
        self.assertFalse(ok)
        self.assertIn("Row 3", msg)
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM smtp_servers WHERE label='Good'").fetchone()[0], 0)

    def test_backup_import_mine_vs_admin_giver(self):
        path = os.path.join(self.tmp.name, "backups.csv")
        with open(path, "w", newline="") as f:
            f.write("label,host,port,username,password,from_email,giver_name,giver_email\n"
                    "Mine,smtp.example.com,587,u,secret,a@b.com,Giver,giver@example.com\n")
        # import-mine forces the actor as contributor, ignoring giver_*.
        ok, msg, n = svc.import_backup_csv(self.conn, self.user, path, as_contributor=True)
        self.assertTrue(ok, msg)
        row = self.conn.execute("SELECT * FROM smtp_server_backups WHERE label='Mine'").fetchone()
        self.assertEqual(row["contributor_user_id"], self.uid)
        self.assertEqual(row["contributor_email"], "admin@example.com")
        # Admin import attributes the row to the giver (unknown email -> NULL id).
        ok, msg, n = svc.import_backup_csv(self.conn, self.user, path, as_contributor=False)
        self.assertTrue(ok, msg)
        rows = self.conn.execute(
            "SELECT * FROM smtp_server_backups WHERE label='Mine' ORDER BY id").fetchall()
        self.assertIsNone(rows[1]["contributor_user_id"])
        self.assertEqual(rows[1]["contributor_email"], "giver@example.com")
        # Missing giver_email fails the admin import entirely.
        bad = os.path.join(self.tmp.name, "bad.csv")
        with open(bad, "w", newline="") as f:
            f.write("label,host,port,username,password,from_email\n"
                    "NoGiver,smtp.example.com,587,u,secret,a@b.com\n")
        ok, msg, n = svc.import_backup_csv(self.conn, self.user, bad, as_contributor=False)
        self.assertFalse(ok)
        self.assertIn("giver_email", msg)

    def test_connection_records_failure_and_quarantines(self):
        sid = self._smtp()
        row = dict(self.conn.execute("SELECT * FROM smtp_servers WHERE id=?", (sid,)).fetchone())
        pool = SmtpPool(self.conn, smtp_class=FailingSMTP)
        for _ in range(3):
            ok, msg = pool.test_connection(row)
            self.assertFalse(ok)
            row = dict(self.conn.execute("SELECT * FROM smtp_servers WHERE id=?", (sid,)).fetchone())
        self.assertEqual(row["consecutive_failures"], 3)
        self.assertEqual(row["status"], "quarantined")
        # Web only resets counters on a successful test while the server
        # is active — a quarantined server needs Reactivate first.
        ok, msg = svc.reactivate_smtp_server(self.conn, self.user, sid)
        self.assertTrue(ok, msg)
        pool_ok = SmtpPool(self.conn, smtp_class=FakeSMTP)
        ok, msg = pool_ok.test_connection(row)
        self.assertTrue(ok, msg)
        row = dict(self.conn.execute("SELECT * FROM smtp_servers WHERE id=?", (sid,)).fetchone())
        self.assertEqual(row["consecutive_failures"], 0)

    def test_delete_campaign_blocked_while_sending(self):
        self._smtp()
        lid = self._list_with_contacts()
        ok, _, cid = svc.create_campaign(self.conn, self.uid, {
            "name": "Launch", "subject": "Hi",
            "sender_name": "MailerPro", "sender_email": "sender@example.com",
            "html_body": "<p>Hello</p>", "contact_list_id": lid, "batch_size": 25})
        self.assertTrue(ok)
        svc.start_campaign(self.conn, self.uid, cid)
        # A paused campaign is deletable by status — but not while an
        # email is in flight (web: same status guard + processing check).
        self.conn.execute("UPDATE campaigns SET status='paused' WHERE id=?", (cid,))
        self.conn.execute("UPDATE email_jobs SET status='processing' WHERE campaign_id=?", (cid,))
        self.conn.commit()
        ok, msg = svc.delete_campaign(self.conn, self.uid, cid)
        self.assertFalse(ok)
        self.assertIn("currently sending", msg)

    def test_attachment_mime_sniffed_and_no_draft_gate(self):
        import os as _os
        pdf = _os.path.join(self.tmp.name, "real.pdf")
        with open(pdf, "wb") as f:
            f.write(b"%PDF-1.4 fake pdf content")
        ok, _, cid = svc.create_campaign(self.conn, self.uid, {
            "name": "Launch", "subject": "Hi",
            "sender_name": "MailerPro", "sender_email": "sender@example.com",
            "html_body": "<p>Hello</p>"})
        self.assertTrue(ok)
        ok, msg, aid = svc.add_attachment(self.conn, self.uid, cid, pdf)
        self.assertTrue(ok, msg)
        row = self.conn.execute("SELECT * FROM attachments WHERE id=?", (aid,)).fetchone()
        self.assertEqual(row["mime_type"], "application/pdf")
        # A renamed file is caught by content sniffing, not the extension.
        fake = _os.path.join(self.tmp.name, "fake.pdf")
        with open(fake, "wb") as f:
            f.write(b"just plain text, not a pdf")
        ok, msg, aid2 = svc.add_attachment(self.conn, self.uid, cid, fake)
        self.assertTrue(ok, msg)
        row = self.conn.execute("SELECT * FROM attachments WHERE id=?", (aid2,)).fetchone()
        self.assertEqual(row["mime_type"], "text/plain")
        # No draft-only gate: attachments can be added once started too.
        self.conn.execute("UPDATE campaigns SET status='paused' WHERE id=?", (cid,))
        self.conn.commit()
        ok, msg, _ = svc.add_attachment(self.conn, self.uid, cid, pdf)
        self.assertTrue(ok, msg)


class AnalyticsTest(unittest.TestCase):
    """Analytics page must open: analytics_summary joins
    campaign_recipients and campaigns, both of which have a status
    column — an unqualified `status` crashes the page on open."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "test.db")
        self.conn = connect(self.db)
        init_db(self.conn)
        self.user = make_user(self.conn)
        self.uid = self.user["id"]

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_analytics_summary_counts_by_recipient_status(self):
        ok, msg, cid = svc.create_campaign(self.conn, self.uid, {
            "name": "C", "subject": "Hi", "sender_name": "A",
            "html_body": "<p>x</p>"})
        self.assertTrue(ok, msg)
        for status in ("sent", "failed", "pending"):
            self.conn.execute(
                "INSERT INTO campaign_recipients"
                " (campaign_id, contact_id, email_snapshot, status)"
                " VALUES (?,?,?,?)", (cid, None, f"{status}@example.com", status))
        self.conn.commit()
        s = svc.analytics_summary(self.conn, self.uid)
        self.assertEqual(s["total"], 3)
        self.assertEqual(s["sent"], 1)
        self.assertEqual(s["failed"], 1)
        self.assertEqual(s["pending"], 1)
        self.assertEqual(len(s["per_campaign"]), 1)


class CampaignRound3Test(unittest.TestCase):
    """Round 3 — auto-pick SMTP pool, per-server pacing reservation,
    pause/resume/cancel/retry lifecycle, start blocks, test-send empty
    fallback, delivery_rate, stats shape, delete dedupe, recipient edit,
    pending-queue filter, list pagination (web audit fixes)."""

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

    def _list_with_contacts(self, name="Launch list", emails=("a@example.com", "b@example.com")):
        ok, _, lid = svc.create_contact_list(self.conn, self.uid, name)
        self.assertTrue(ok)
        for email in emails:
            ok, _, cid = svc.create_contact(self.conn, self.uid, email, "First", "Last")
            self.assertTrue(ok)
            svc.add_members(self.conn, self.uid, lid, [cid])
        return lid

    def _campaign(self, lid=None, batch_size=1, interval=30, **over):
        data = {"name": "Launch", "subject": "Hi {{first_name}}",
                "sender_name": "MailerPro", "sender_email": "sender@example.com",
                "html_body": "<p>Hello {{first_name}}</p>",
                "batch_size": batch_size, "send_interval_seconds": interval}
        if lid:
            data["contact_list_id"] = lid
        data.update(over)
        ok, msg, cid = svc.create_campaign(self.conn, self.uid, data)
        self.assertTrue(ok, msg)
        return cid

    def _smtp(self, label, from_email, active=True):
        ok, msg, sid = svc.create_smtp_server(self.conn, self.user,
                                              {"label": label, "host": "smtp.example.com", "port": "587",
                                               "encryption": "tls", "username": "user", "password": "secret",
                                               "from_email": from_email})
        self.assertTrue(ok, msg)
        if not active:
            self.conn.execute("UPDATE smtp_servers SET status='disabled' WHERE id=?", (sid,))
            self.conn.commit()
        return sid

    def _worker(self):
        return QueueWorker(self.db, smtp_factory=lambda c, u, p=None: SmtpPool(c, u, p, smtp_class=FakeSMTP))

    def _force_due(self, cid):
        self.conn.execute("UPDATE email_jobs SET available_at=CURRENT_TIMESTAMP"
                          " WHERE campaign_id=? AND status='pending'", (cid,))
        self.conn.commit()

    # == auto-pick ==========================================================
    def test_auto_pick_uses_both_active_servers(self):
        s1 = self._smtp("S1", "server1@example.com")
        s2 = self._smtp("S2", "server2@example.com")
        lid = self._list_with_contacts()
        cid = self._campaign(lid, batch_size=1, interval=30)
        camp = svc.get_campaign(self.conn, self.uid, cid)
        self.assertIsNone(camp["smtp_server_id"])  # no preferred server stored
        preview = svc.start_preview(self.conn, self.uid, cid)
        self.assertFalse(preview["smtp_label"])
        self.assertEqual(preview["smtp_server_count"], 2)
        ok, msg = svc.start_campaign(self.conn, self.uid, cid)
        self.assertTrue(ok, msg)
        self._worker().run_once()
        self.assertEqual(len(FakeSMTP.sent), 2)
        froms = {str(m["From"]) for m in FakeSMTP.sent}
        self.assertTrue(any("server1@example.com" in f for f in froms), froms)
        self.assertTrue(any("server2@example.com" in f for f in froms), froms)
        # both jobs recorded their sending server + a Message-ID
        rows = [dict(r) for r in self.conn.execute(
            "SELECT smtp_server_id, provider_message_id FROM campaign_recipients WHERE campaign_id=?", (cid,))]
        self.assertEqual({r["smtp_server_id"] for r in rows}, {s1, s2})
        self.assertTrue(all(r["provider_message_id"] for r in rows), rows)

    # == pacing reserve ======================================================
    def test_pacing_reserve_unit(self):
        from datetime import datetime, timezone
        now = datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc)
        ok, slot = reserve_pacing(self.conn, 1, 1, 60, 1, now=now)
        self.assertTrue(ok)
        self.assertEqual(slot, "2026-12-02 12:00:00")
        ok, slot = reserve_pacing(self.conn, 1, 1, 60, 1, now=now)
        self.assertFalse(ok)
        self.assertEqual(slot, "2026-12-02 12:01:00")
        # stale slot (past) resets instead of bursting
        self.conn.execute("UPDATE campaign_smtp_pacing SET slot_at='2026-12-02 11:00:00',"
                          " reserved_count=1 WHERE campaign_id=1 AND smtp_server_id=1")
        self.conn.commit()
        ok, slot = reserve_pacing(self.conn, 1, 1, 60, 1, now=now)
        self.assertTrue(ok)
        self.assertEqual(slot, "2026-12-02 12:00:00")

    # == lifecycle ============================================================
    def test_campaign_create_needs_no_sender_email(self):
        # The campaign form no longer asks for a sender email: the mail
        # always goes out from the SMTP server's own identity.
        lid = self._list_with_contacts(emails=("a@example.com",))
        ok, msg, cid = svc.create_campaign(self.conn, self.uid, {
            "name": "Launch", "subject": "Hi", "sender_name": "MailerPro",
            "html_body": "<p>Hello</p>", "contact_list_id": lid,
            "batch_size": 1, "send_interval_seconds": 30})
        self.assertTrue(ok, msg)
        camp = svc.get_campaign(self.conn, self.uid, cid)
        self.assertEqual(camp["sender_email"], "")
        self.assertEqual(camp["status"], "draft")

    def test_delete_smtp_server_reports_and_clears_references(self):
        # "Server delete ni hoty": the old delete returned a bare bool
        # that the UI ignored, so a refused delete looked exactly like
        # a successful one — the row just stayed there with no message.
        sid = self._smtp("S1", "server1@example.com")
        lid = self._list_with_contacts(emails=("a@example.com",))
        cid = self._campaign(lid, smtp_server_id=sid)
        self.assertEqual(svc.get_campaign(self.conn, self.uid, cid)["smtp_server_id"], sid)
        ok, msg = svc.delete_smtp_server(self.conn, self.user, sid)
        self.assertTrue(ok, msg)
        self.assertIn("deleted", msg)
        self.assertEqual(svc.list_smtp_servers(self.conn, self.user), [])
        # No dangling reference: the campaign no longer prefers a
        # server that does not exist, and starts on the pool instead.
        self.assertIsNone(svc.get_campaign(self.conn, self.uid, cid)["smtp_server_id"])

    def test_delete_smtp_server_refused_for_other_owner(self):
        sid = self._smtp("S1", "server1@example.com")
        ok, msg, user2 = auth.create_user_by_admin(
            self.conn, self.uid, "Second", "second@example.com", "password123", "user")
        self.assertTrue(ok, msg)
        user2 = auth.get_user(self.conn, user2["id"])
        ok, msg = svc.delete_smtp_server(self.conn, user2, sid)
        self.assertFalse(ok)
        self.assertIn("own", msg)
        self.assertEqual(len(svc.list_smtp_servers(self.conn, self.user)), 1)

    def test_pause_and_resume_on_draft_say_why(self):
        # The dead-tap bug: Pause was greyed out on a draft, so tapping
        # did nothing at all. Buttons now stay clickable and the service
        # must say exactly why the action is not possible yet.
        self._smtp("S1", "server1@example.com")
        lid = self._list_with_contacts(emails=("a@example.com",))
        cid = self._campaign(lid)
        # Creating a campaign must land it in draft — it only starts
        # when the user presses Start Campaign, never on its own.
        self.assertEqual(svc.get_campaign(self.conn, self.uid, cid)["status"], "draft")
        ok, msg = svc.pause_campaign(self.conn, self.uid, cid)
        self.assertFalse(ok)
        self.assertIn("DRAFT", msg)
        self.assertIn("Start", msg)
        ok, msg = svc.resume_campaign(self.conn, self.uid, cid)
        self.assertFalse(ok)
        self.assertIn("DRAFT", msg)

    def test_pause_then_resume_sends_rest(self):
        self._smtp("S1", "server1@example.com")
        lid = self._list_with_contacts(emails=("a@example.com", "b@example.com", "c@example.com"))
        cid = self._campaign(lid, batch_size=1, interval=60)
        self.assertTrue(svc.start_campaign(self.conn, self.uid, cid)[0])
        self._worker().run_once()
        self.assertEqual(len(FakeSMTP.sent), 1)  # wave 0 only
        ok, msg = svc.pause_campaign(self.conn, self.uid, cid)
        self.assertTrue(ok, msg)
        self.assertEqual(svc.get_campaign(self.conn, self.uid, cid)["status"], "paused")
        ok, msg = svc.resume_campaign(self.conn, self.uid, cid)
        self.assertTrue(ok, msg)
        self.assertEqual(svc.get_campaign(self.conn, self.uid, cid)["status"], "queued")
        # pacing defers the burst: force due-times and let the worker
        # drain the rest, one per pacing slot
        for _ in range(10):
            self._force_due(cid)
            self._worker().run_once()
            if svc.get_campaign(self.conn, self.uid, cid)["status"] == "completed":
                break
        self.assertEqual(len(FakeSMTP.sent), 3)
        self.assertEqual(svc.get_campaign(self.conn, self.uid, cid)["status"], "completed")

    def test_cancel_cancels_pending_only(self):
        self._smtp("S1", "server1@example.com")
        lid = self._list_with_contacts()
        cid = self._campaign(lid, batch_size=25)
        self.assertTrue(svc.start_campaign(self.conn, self.uid, cid)[0])
        ok, msg = svc.cancel_campaign(self.conn, self.uid, cid)
        self.assertTrue(ok, msg)
        self.assertEqual(svc.get_campaign(self.conn, self.uid, cid)["status"], "cancelled")
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM email_jobs WHERE campaign_id=? AND status='cancelled'",
            (cid,)).fetchone()[0], 2)
        self._worker().run_once()
        self.assertEqual(len(FakeSMTP.sent), 0)

    def test_retry_failed_requeues_and_sends(self):
        import smtplib

        class FlakySMTP(FakeSMTP):
            fail = {"b@example.com"}

            def send_message(self, msg):
                if msg["To"] in FlakySMTP.fail:
                    raise smtplib.SMTPRecipientsRefused(
                        {msg["To"]: (550, b"user unknown")})
                super().send_message(msg)

        self._smtp("S1", "server1@example.com")
        lid = self._list_with_contacts()
        cid = self._campaign(lid, batch_size=25)
        self.assertTrue(svc.start_campaign(self.conn, self.uid, cid)[0])
        worker = QueueWorker(self.db, smtp_factory=lambda c, u, p=None: SmtpPool(c, u, p, smtp_class=FlakySMTP))
        worker.run_once()
        self.assertEqual(len(FakeSMTP.sent), 1)  # a sent, b failed at once
        failed = self.conn.execute(
            "SELECT * FROM email_jobs WHERE campaign_id=? AND status='failed'", (cid,)).fetchone()
        self.assertIsNotNone(failed)
        ok, msg = svc.retry_failed(self.conn, self.uid, cid)
        self.assertTrue(ok, msg)
        self.assertEqual(msg, "1 failed send(s) queued for retry.")
        row = self.conn.execute("SELECT * FROM email_jobs WHERE id=?", (failed["id"],)).fetchone()
        self.assertEqual(row["status"], "pending")
        self.assertEqual(row["pacing_reserved"], 0)  # pacing slot cleared
        FlakySMTP.fail = set()
        self._force_due(cid)
        self._worker().run_once()
        self.assertEqual(len(FakeSMTP.sent), 2)
        self.assertEqual(svc.get_campaign(self.conn, self.uid, cid)["status"], "completed")

    # == start blocks ===========================================================
    def test_start_blocked_no_eligible(self):
        self._smtp("S1", "server1@example.com")
        lid = self._list_with_contacts()
        for row in self.conn.execute("SELECT id FROM contacts"):
            svc.update_contact(self.conn, self.uid, row["id"], status="unsubscribed")
        cid = self._campaign(lid)
        ok, msg = svc.start_campaign(self.conn, self.uid, cid)
        self.assertFalse(ok)
        self.assertIn("No eligible recipients", msg)
        self.assertEqual(svc.get_campaign(self.conn, self.uid, cid)["status"], "draft")

    # == test-send / stats =======================================================
    def test_test_send_empty_name_fallback(self):
        captured = {}

        class CapturingPool:
            def __init__(self, conn, user_id, preferred=None):
                pass

            def send_email(self, sender_name, sender_email, to, subject, html, plain, attachments=None):
                captured["subject"] = subject
                captured["html"] = html
                return (True, 1, None)

        cid = self._campaign()  # no list, no sample contact at all
        ok, msg = svc.test_send(self.conn, self.uid, cid, "nobody@example.com",
                                smtp_factory=CapturingPool)
        self.assertTrue(ok, msg)
        self.assertEqual(captured["subject"], "Hi ")
        self.assertNotIn("Test", captured["subject"])
        self.assertNotIn("Test", captured["html"])

    def test_delivery_rate_and_campaign_stats(self):
        self.assertIsNone(svc.dashboard_summary(self.conn, self.uid)["delivery_rate"])
        self._smtp("S1", "server1@example.com")
        lid = self._list_with_contacts()
        cid = self._campaign(lid, batch_size=25)
        self.assertTrue(svc.start_campaign(self.conn, self.uid, cid)[0])
        self._worker().run_once()
        stats = svc.campaign_stats(self.conn, self.uid, cid)
        self.assertEqual(stats["job_counts"].get("submitted"), 2)
        self.assertEqual(stats["sent_count"], 2)
        self.assertIsNotNone(stats["started_at"])
        self.conn.execute("UPDATE campaign_recipients SET status='delivered'"
                          " WHERE campaign_id=? AND email_snapshot='a@example.com'", (cid,))
        self.conn.commit()
        svc.refresh_campaign_counts(self.conn, cid)
        summary = svc.dashboard_summary(self.conn, self.uid)
        self.assertEqual(summary["delivery_rate"], 50.0)

    # == delete / edit / queue / pagination =======================================
    def test_delete_many_dedupes(self):
        c1 = self._campaign()
        c2 = self._campaign()
        # the duplicate id is tried once, not counted as skipped
        deleted, skipped = svc.delete_many_campaigns(self.conn, self.uid, [c1, c1, c2])
        self.assertEqual((deleted, skipped), (2, 0))
        # a genuinely missing id counts as skipped
        deleted, skipped = svc.delete_many_campaigns(self.conn, self.uid, [c1, 9999])
        self.assertEqual((deleted, skipped), (0, 2))

    def test_recipient_for_edit_prefill_and_processing_block(self):
        self._smtp("S1", "server1@example.com")
        lid = self._list_with_contacts()
        cid = self._campaign(lid, batch_size=25)
        self.assertTrue(svc.start_campaign(self.conn, self.uid, cid)[0])
        self.assertTrue(svc.pause_campaign(self.conn, self.uid, cid)[0])
        recip = svc.campaign_recipients(self.conn, self.uid, cid)[0]
        editable, err = svc.recipient_for_edit(self.conn, self.uid, cid, recip["id"])
        self.assertIsNone(err, err)
        self.assertEqual(editable["subject"], "Hi {{first_name}}")  # campaign content
        self.assertEqual(editable["html_body"], "<p>Hello {{first_name}}</p>")
        job = self.conn.execute(
            "SELECT id FROM email_jobs WHERE campaign_recipient_id=?", (recip["id"],)).fetchone()
        self.conn.execute("UPDATE email_jobs SET status='processing' WHERE id=?", (job["id"],))
        self.conn.commit()
        editable, err = svc.recipient_for_edit(self.conn, self.uid, cid, recip["id"])
        self.assertIsNone(editable)
        self.assertIn("currently in progress", err)
        ok, msg = svc.update_recipient_override(self.conn, self.uid, cid, recip["id"],
                                                subject_override="X")
        self.assertFalse(ok)
        self.assertIn("currently in progress", msg)

    def test_pending_queue_only_pending_and_email_search(self):
        self._smtp("S1", "server1@example.com")
        lid = self._list_with_contacts()
        cid = self._campaign(lid, batch_size=1, interval=60)
        self.assertTrue(svc.start_campaign(self.conn, self.uid, cid)[0])
        self._worker().run_once()  # wave 0: a sent, b still pending
        queue = svc.pending_queue(self.conn, self.uid, cid)
        self.assertEqual(queue["total"], 1)
        self.assertEqual(queue["items"][0]["email_snapshot"], "b@example.com")
        self.assertFalse(queue["items"][0]["has_subject_override"])
        self.assertEqual(svc.pending_queue(self.conn, self.uid, cid, search="First")["total"], 0)
        self.assertEqual(svc.pending_queue(self.conn, self.uid, cid, search="b@example")["total"], 1)

    def test_list_campaigns_pagination(self):
        ids = [self._campaign() for _ in range(3)]
        self.assertEqual(svc.list_campaigns_count(self.conn, self.uid), 3)
        self.assertEqual(len(svc.list_campaigns(self.conn, self.uid)), 3)
        self.assertEqual(len(svc.list_campaigns(self.conn, self.uid, page=1, per_page=2)), 2)
        page2 = svc.list_campaigns(self.conn, self.uid, page=2, per_page=2)
        self.assertEqual(len(page2), 1)
        self.assertEqual({c["id"] for c in svc.list_campaigns(self.conn, self.uid)},
                         set(ids))


@unittest.skipUnless(os.environ.get("DISPLAY"), "needs a display (run under xvfb-run)")
class CampaignProgressTest(unittest.TestCase):
    """Web progress panel parity: when a campaign starts, the workspace
    shows "Sending Progress" + status at the TOP, a full-width bar and
    Total / Submitted / Failed / Pending tiles, updating as the worker
    sends (polled every 4 s). A draft shows "Not started yet"."""

    def setUp(self):
        FakeSMTP.sent = []
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "test.db")
        self.conn = connect(self.db)
        init_db(self.conn)
        self.user = make_user(self.conn)
        self.uid = self.user["id"]
        self.root = tk.Tk()
        self.root.geometry("1240x800")
        fake_app = types.SimpleNamespace(conn=self.conn, user=self.user,
                                         pal=palette("light"),
                                         current="campaigns")
        self.page = pages_campaigns.CampaignsPage(self.root, fake_app)
        self.page.pack(fill="both", expand=True)
        self.root.update_idletasks()
        self.root.update()

    def tearDown(self):
        self.root.destroy()
        self.conn.close()
        self.tmp.cleanup()

    def _setup_campaign(self, emails=("a@example.com", "b@example.com", "c@example.com"),
                        batch_size=1, list_name="Launch list"):
        ok, msg, _sid = svc.create_smtp_server(self.conn, self.user, {
            "label": "S1", "host": "smtp.example.com", "port": 587,
            "encryption": "tls", "username": "u", "password": "p",
            "from_email": "sender@example.com", "from_name": "S"})
        self.assertTrue(ok, msg)
        ok, _, lid = svc.create_contact_list(self.conn, self.uid, list_name)
        self.assertTrue(ok)
        for email in emails:
            ok, _, cid = svc.create_contact(self.conn, self.uid, email, "First", "Last")
            self.assertTrue(ok)
            svc.add_members(self.conn, self.uid, lid, [cid])
        ok, msg, cid = svc.create_campaign(self.conn, self.uid, {
            "name": "Launch", "subject": "Hi", "sender_name": "Brand",
            "html_body": "<p>Hello</p>", "contact_list_id": lid,
            "batch_size": batch_size, "send_interval_seconds": 30})
        self.assertTrue(ok, msg)
        return cid

    def test_progress_shows_on_top_and_updates_as_mail_is_sent(self):
        cid = self._setup_campaign()
        self.page.selected_id = cid
        self.page.refresh()
        self.root.update_idletasks()
        # Draft: no progress yet, but the panel is visible with the hint.
        self.assertEqual(self.page.progress_status.cget("text"), "DRAFT")
        self.assertIn("Not started yet", self.page.progress_label.cget("text"))
        self.assertEqual(float(self.page.progress_bar.cget("value")), 0)
        self.assertTrue(self.page.progress_bar.winfo_ismapped())
        self.assertGreater(self.page.progress_bar.winfo_height(), 10)
        # Start: tiles fill in immediately, bar still 0 (nothing sent).
        ok, msg = svc.start_campaign(self.conn, self.uid, cid)
        self.assertTrue(ok, msg)
        self.page.refresh()
        self.root.update_idletasks()
        self.assertEqual(self.page.progress_status.cget("text"), "QUEUED")
        self.assertEqual(self.page.tile_values["total"].cget("text"), "3")
        self.assertEqual(self.page.tile_values["pending"].cget("text"), "3")
        # Worker sends the first wave (batch 1, 1 server): bar moves.
        worker = QueueWorker(self.db, smtp_factory=lambda c, u, p=None: SmtpPool(c, u, p, smtp_class=FakeSMTP))
        worker.run_once()
        self.assertEqual(len(FakeSMTP.sent), 1)
        self.page.refresh()
        self.root.update_idletasks()
        self.assertEqual(self.page.tile_values["submitted"].cget("text"), "1")
        self.assertEqual(self.page.tile_values["pending"].cget("text"), "2")
        self.assertGreater(float(self.page.progress_bar.cget("value")), 0)
        self.assertIn("33%", self.page.progress_label.cget("text"))

    def test_worker_emits_one_event_per_mail_sent(self):
        """Realtime progress: the worker must tell the UI after EVERY
        mail, not only when the whole wave ends — otherwise the bar
        jumps in chunks instead of moving as mails go out."""
        cid = self._setup_campaign(batch_size=3)
        ok, msg = svc.start_campaign(self.conn, self.uid, cid)
        self.assertTrue(ok, msg)
        # Batch 3 puts all 3 mails in the first wave, so one pass sends all 3.
        events = []
        worker = QueueWorker(self.db, on_event=lambda e: events.append(e),
                             smtp_factory=lambda c, u, p=None: SmtpPool(c, u, p, smtp_class=FakeSMTP))
        worker.run_once()
        self.assertEqual(len(FakeSMTP.sent), 3)
        self.assertEqual(len(events), 3)

    def test_running_strip_shows_live_stats_without_selecting(self):
        """The running campaign's stats show in the 'Now Sending' strip
        above the list — but nothing is auto-selected: selected_id stays
        None and the tree has no selection."""
        cid = self._setup_campaign()
        self.page.refresh()
        self.root.update_idletasks()
        self.assertFalse(self.page.running_strip.winfo_ismapped())
        self.assertIsNone(svc.running_campaign(self.conn, self.uid))
        ok, msg = svc.start_campaign(self.conn, self.uid, cid)
        self.assertTrue(ok, msg)
        self.assertEqual(svc.running_campaign(self.conn, self.uid)["id"], cid)
        worker = QueueWorker(self.db, smtp_factory=lambda c, u, p=None: SmtpPool(c, u, p, smtp_class=FakeSMTP))
        worker.run_once()
        self.page.refresh()
        self.root.update_idletasks()
        self.assertTrue(self.page.running_strip.winfo_ismapped())
        self.assertIsNone(self.page.selected_id)
        self.assertEqual(self.page.tree.selection(), ())
        self.assertIn("Launch", self.page.running_name.cget("text"))
        self.assertEqual(self.page.running_status.cget("text"), "RUNNING")
        self.assertIn("1 sent", self.page.running_stats.cget("text"))
        self.assertIn("2 pending", self.page.running_stats.cget("text"))
        self.assertIn("33%", self.page.running_stats.cget("text"))
        self.assertGreater(float(self.page.running_bar.cget("value")), 0)

    def test_running_strip_hides_when_nothing_is_sending(self):
        cid = self._setup_campaign()
        ok, msg = svc.start_campaign(self.conn, self.uid, cid)
        self.assertTrue(ok, msg)
        self.page.refresh()
        self.root.update_idletasks()
        self.assertTrue(self.page.running_strip.winfo_ismapped())
        self.conn.execute("UPDATE campaigns SET status='completed' WHERE id=?", (cid,))
        self.conn.commit()
        self.page.refresh()
        self.root.update_idletasks()
        self.assertFalse(self.page.running_strip.winfo_ismapped())

    def test_select_all_then_delete_selected_removes_them(self):
        """Select All picks every row on the page, and Delete selected
        removes them all in one go (confirm + result popup stubbed)."""
        self._setup_campaign(emails=("a@example.com",), list_name="List one")
        self._setup_campaign(emails=("d@example.com",), list_name="List two")
        self.page.refresh()
        self.root.update_idletasks()
        self.assertEqual(len(self.page.tree.get_children()), 2)
        self.page.select_all_campaigns()
        self.assertEqual(len(self.page.tree.selection()), 2)
        infos = []
        orig_info, orig_confirm = pages_campaigns.info, pages_campaigns.confirm
        pages_campaigns.info = lambda p, m, title="MailerPro": infos.append(m)
        pages_campaigns.confirm = lambda p, m, title="Confirm": True
        try:
            self.page.delete_selected()
        finally:
            pages_campaigns.info, pages_campaigns.confirm = orig_info, orig_confirm
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM campaigns").fetchone()[0], 0)
        # Only the "No campaigns yet" placeholder row remains.
        children = self.page.tree.get_children()
        self.assertEqual(len(children), 1)
        self.assertIn("No campaigns yet",
                      self.page.tree.item(children[0], "values")[1])
        self.assertTrue(any("Deleted 2" in m for m in infos))

    def test_select_all_delete_skips_running_campaign(self):
        """Bulk delete follows the web rule: a running campaign is
        skipped, the rest are deleted."""
        self._setup_campaign(emails=("a@example.com",), list_name="List one")
        running = self._setup_campaign(emails=("d@example.com",), list_name="List two")
        ok, msg = svc.start_campaign(self.conn, self.uid, running)
        self.assertTrue(ok, msg)
        self.page.refresh()
        self.root.update_idletasks()
        self.page.select_all_campaigns()
        infos = []
        orig_info, orig_confirm = pages_campaigns.info, pages_campaigns.confirm
        pages_campaigns.info = lambda p, m, title="MailerPro": infos.append(m)
        pages_campaigns.confirm = lambda p, m, title="Confirm": True
        try:
            self.page.delete_selected()
        finally:
            pages_campaigns.info, pages_campaigns.confirm = orig_info, orig_confirm
        left = self.conn.execute("SELECT id FROM campaigns").fetchall()
        self.assertEqual([r[0] for r in left], [running])
        self.assertTrue(any("Deleted 1" in m and "1" in m for m in infos))


@unittest.skipUnless(os.environ.get("DISPLAY"), "needs a display (run under xvfb-run)")
class WorkerEventRefreshTest(unittest.TestCase):
    """The App wires the worker event to a main-thread refresh, so a
    mail sent in the background thread shows in the workspace at once."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "test.db")
        self.conn = connect(self.db)
        init_db(self.conn)
        self.user = make_user(self.conn)
        from app.ui.app import App
        self.root = tk.Tk()
        self.root.geometry("1240x800")
        self.app = App(self.root, self.conn, self.user)
        # Stop the real worker at once: no queued campaigns exist yet,
        # so nothing real can be sent; the test drives sends itself.
        self.app.worker.stop()
        self.root.update_idletasks()
        self.root.update()

    def tearDown(self):
        try:
            self.app.worker.stop()
        except Exception:
            pass
        self.root.destroy()
        self.conn.close()
        self.tmp.cleanup()

    def test_worker_event_refreshes_the_workspace(self):
        ok, _, lid = svc.create_contact_list(self.conn, self.user["id"], "L")
        self.assertTrue(ok)
        ok, _, cid = svc.create_contact(self.conn, self.user["id"], "a@example.com", "A", "B")
        self.assertTrue(ok)
        svc.add_members(self.conn, self.user["id"], lid, [cid])
        ok, msg, camp_id = svc.create_campaign(self.conn, self.user["id"], {
            "name": "C", "subject": "Hi", "sender_name": "S",
            "html_body": "<p>x</p>", "contact_list_id": lid})
        self.assertTrue(ok, msg)
        self.app.show_page("campaigns")
        page = self.app.pages["campaigns"]
        page.selected_id = camp_id
        page.refresh()
        self.root.update_idletasks()
        # Simulate a mail finishing in the background (counts updated
        # in the DB), then fire the worker event like the real worker.
        self.conn.execute("UPDATE campaigns SET status='running', total_recipients=1,"
                          " submitted_count=1, sent_count=1 WHERE id=?", (camp_id,))
        self.conn.commit()
        self.app._on_worker_event("worker")
        self.root.update_idletasks()
        self.root.update()
        self.assertEqual(page.tile_values["total"].cget("text"), "1")
        self.assertEqual(page.tile_values["submitted"].cget("text"), "1")
        self.assertGreater(float(page.progress_bar.cget("value")), 0)


@unittest.skipUnless(os.environ.get("DISPLAY"), "needs a display (run under xvfb-run)")
class SidebarTest(unittest.TestCase):
    """Sidebar has no section headings and no focus border on the
    selected item — the menu is just the page list, in web order."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "test.db")
        self.conn = connect(self.db)
        init_db(self.conn)
        self.user = make_user(self.conn)
        from app.ui.app import App
        self.root = tk.Tk()
        self.root.geometry("1240x800")
        self.app = App(self.root, self.conn, self.user)
        self.app.worker.stop()
        self.root.update_idletasks()
        self.root.update()

    def tearDown(self):
        try:
            self.app.worker.stop()
        except Exception:
            pass
        self.root.destroy()
        self.conn.close()
        self.tmp.cleanup()

    def test_no_section_headings_in_sidebar(self):
        headings = {"OVERVIEW", "CAMPAIGNS", "AUDIENCE", "CONTENT",
                    "INSIGHTS", "ADMINISTRATION", "SYSTEM"}
        sidebar = self.app.buttons["dashboard"].master
        texts = [w.cget("text") for w in sidebar.winfo_children()
                 if isinstance(w, tk.Label)]
        self.assertFalse(headings & set(texts), f"headings still shown: {headings & set(texts)}")

    def test_all_pages_still_listed_in_web_order(self):
        self.assertEqual(list(self.app.buttons), [
            "dashboard", "campaigns", "contacts", "lists", "templates",
            "analytics", "smtp_backup", "smtp", "users", "settings"])

    def test_selected_item_takes_no_focus_and_shows_no_border(self):
        for btn in self.app.buttons.values():
            self.assertFalse(btn.cget("takefocus"))
        self.app.show_page("campaigns")
        self.root.update_idletasks()
        self.root.update()
        # Clicking a sidebar item must not give it keyboard focus —
        # focus is what draws the dashed border around the selection.
        focused = self.root.focus_get()
        self.assertNotIn(focused, list(self.app.buttons.values()))


@unittest.skipUnless(os.environ.get("DISPLAY"), "needs a display (run under xvfb-run)")
class PageLayoutTest(unittest.TestCase):
    """Layout regression: a tree packed with expand=True collapses
    every button bar / workspace packed after it to 1 px, so the
    Edit/Delete buttons and the whole campaign workspace were
    invisible (SMTP Servers screenshot, 2026-12-02). Every page must
    show all of its buttons and workspace frames at full height."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "test.db")
        self.conn = connect(self.db)
        init_db(self.conn)
        self.user = make_user(self.conn)
        svc.create_smtp_server(self.conn, self.user, {
            "label": "S1", "host": "smtp.gmail.com", "port": 587,
            "encryption": "tls", "username": "a@gmail.com",
            "password": "x", "from_email": "a@gmail.com",
            "from_name": "A"})
        from app.ui.app import App
        self.root = tk.Tk()
        self.root.geometry("1240x800")
        self.app = App(self.root, self.conn, self.user)
        self.root.update_idletasks()
        self.root.update()

    def tearDown(self):
        try:
            self.app.worker.stop()
        except Exception:
            pass
        self.root.destroy()
        self.conn.close()
        self.tmp.cleanup()

    def test_no_button_or_workspace_is_collapsed_on_any_page(self):
        def walk(w):
            yield w
            for ch in w.winfo_children():
                yield from walk(ch)

        for key in ("dashboard", "campaigns", "contacts", "lists",
                    "templates", "analytics", "smtp_backup", "smtp",
                    "users", "settings"):
            self.app.show_page(key)
            self.root.update_idletasks()
            self.root.update()
            collapsed = []
            for w in walk(self.app.pages[key]):
                # pack_forget()n widgets (e.g. Start Campaign, shown
                # only for a selected draft) are not mapped by design
                # and do not count as collapsed.
                if w.winfo_class() in ("TButton", "TLabelframe") \
                        and w.winfo_ismapped() and w.winfo_height() < 20:
                    try:
                        label = w.cget("text")
                    except Exception:
                        label = "?"
                    collapsed.append(f"{w.winfo_class()} '{label}'")
            self.assertEqual(collapsed, [], f"page {key} has collapsed widgets")


@unittest.skipUnless(os.environ.get("DISPLAY"), "needs a display (run under xvfb-run)")
class SmtpServersPageUiTest(unittest.TestCase):
    """Step 1 — SMTP delete/edit verified at UI level, not just service
    level: the real SmtpServersPage handlers are driven with stubbed
    dialogs, and the DB row must actually disappear / change."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "test.db")
        self.conn = connect(self.db)
        init_db(self.conn)
        self.user = make_user(self.conn)
        self.uid = self.user["id"]
        self.root = tk.Tk()
        self.root.withdraw()
        self.app = types.SimpleNamespace(conn=self.conn, user=self.user,
                                         pal=palette("light"))
        self.page = pages_admin.SmtpServersPage(self.root, self.app)
        self.page.pack()
        self.calls = {"info": [], "error": [], "warn": []}
        self._orig = {n: getattr(pages_admin, n)
                      for n in ("info", "error", "warn", "confirm")}
        pages_admin.info = lambda p, m, title="MailerPro": self.calls["info"].append(m)
        pages_admin.error = lambda p, m, title="MailerPro": self.calls["error"].append(m)
        pages_admin.warn = lambda p, m, title="MailerPro": self.calls["warn"].append(m)
        pages_admin.confirm = lambda p, m, title="Confirm": True

    def tearDown(self):
        for name, fn in self._orig.items():
            setattr(pages_admin, name, fn)
        self.root.destroy()
        self.conn.close()
        self.tmp.cleanup()

    def _create(self, label="S1"):
        ok, msg, sid = svc.create_smtp_server(self.conn, self.user, {
            "label": label, "host": "smtp.example.com", "port": "587",
            "encryption": "tls", "username": "u", "password": "secret",
            "from_email": "s@example.com"})
        self.assertTrue(ok, msg)
        return sid

    def _select_first_row(self):
        self.page.refresh()
        children = self.page.tree.get_children()
        self.assertTrue(children, "tree should have a row")
        self.page.tree.selection_set(children[0])

    def test_ui_delete_removes_row_and_reports(self):
        self._create()
        self._select_first_row()
        self.page.delete_server()
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM smtp_servers").fetchone()[0], 0)
        self.assertEqual(len(self.page.tree.get_children()), 0)
        self.assertTrue(any("deleted" in m.lower() for m in self.calls["info"]))

    def test_ui_delete_without_selection_warns(self):
        self._create()
        self.page.refresh()
        self.page.delete_server()
        self.assertTrue(self.calls["warn"])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM smtp_servers").fetchone()[0], 1)

    def test_ui_edit_updates_fields_and_keeps_blank_password(self):
        sid = self._create()
        orig_pw = self.conn.execute(
            "SELECT encrypted_password FROM smtp_servers WHERE id=?", (sid,)).fetchone()[0]
        self._select_first_row()
        orig_fields = pages_admin._smtp_fields
        pages_admin._smtp_fields = lambda parent, app_, initial=None, require_password=True: {
            "label": "S1-edited", "host": "mail.example.com", "port": "465",
            "encryption": "ssl", "username": "u2", "password": "",
            "from_email": "new@example.com", "from_name": "New",
            "provider": "(other / custom)"}
        try:
            self.page.edit_server()
        finally:
            pages_admin._smtp_fields = orig_fields
        row = self.conn.execute("SELECT * FROM smtp_servers WHERE id=?", (sid,)).fetchone()
        self.assertEqual(row["label"], "S1-edited")
        self.assertEqual(row["host"], "mail.example.com")
        self.assertEqual(row["port"], 465)
        self.assertEqual(row["encryption"], "ssl")
        self.assertEqual(row["encrypted_password"], orig_pw, "blank password must keep the old one")
        self.assertTrue(any("updated" in m.lower() for m in self.calls["info"]))

    def test_ui_edit_without_selection_warns(self):
        self._create()
        self.page.refresh()
        self.page.edit_server()
        self.assertTrue(self.calls["warn"])


class CrudRound4Test(unittest.TestCase):
    """Round 4 — CRUD everywhere: backup edit, user edit/delete,
    clear-override, remove-member reporting."""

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

    def _backup_data(self, label="B1"):
        return {"label": label, "host": "smtp.example.com", "port": "587",
                "encryption": "tls", "username": "u", "password": "secret",
                "from_email": "b@example.com"}

    def _submit_backup(self, user=None, label="B1"):
        ok, msg, bid = svc.submit_smtp_backup(self.conn, user or self.user,
                                              self._backup_data(label))
        self.assertTrue(ok, msg)
        return bid

    def _second_user(self):
        ok, msg, u = auth.create_user_by_admin(
            self.conn, self.uid, "Second", "second@example.com", "password123", "user")
        self.assertTrue(ok, msg)
        return auth.get_user(self.conn, u["id"])

    # == SMTP backup edit ===================================================
    def test_backup_edit_by_admin_updates_and_keeps_blank_password(self):
        bid = self._submit_backup()
        orig_pw = self.conn.execute(
            "SELECT encrypted_password FROM smtp_server_backups WHERE id=?", (bid,)).fetchone()[0]
        ok, msg = svc.update_smtp_backup(self.conn, self.user, bid, {
            "label": "B1-edited", "host": "mail.example.com", "port": "465",
            "encryption": "ssl", "username": "u2", "password": "",
            "from_email": "new@example.com", "from_name": "New"})
        self.assertTrue(ok, msg)
        row = self.conn.execute("SELECT * FROM smtp_server_backups WHERE id=?", (bid,)).fetchone()
        self.assertEqual((row["label"], row["host"], row["port"], row["encryption"]),
                         ("B1-edited", "mail.example.com", 465, "ssl"))
        self.assertEqual(row["encrypted_password"], orig_pw)
        self.assertEqual(row["contributor_user_id"], self.uid, "contributor must not change")

    def test_backup_edit_new_password_replaces(self):
        bid = self._submit_backup()
        orig_pw = self.conn.execute(
            "SELECT encrypted_password FROM smtp_server_backups WHERE id=?", (bid,)).fetchone()[0]
        ok, msg = svc.update_smtp_backup(self.conn, self.user, bid,
                                         dict(self._backup_data(), password="newsecret"))
        self.assertTrue(ok, msg)
        row = self.conn.execute(
            "SELECT encrypted_password FROM smtp_server_backups WHERE id=?", (bid,)).fetchone()[0]
        self.assertNotEqual(row, orig_pw)

    def test_backup_edit_permission_rules(self):
        user2 = self._second_user()
        bid = self._submit_backup(user=user2)
        # contributor edits their own backup
        ok, msg = svc.update_smtp_backup(self.conn, user2, bid,
                                         dict(self._backup_data(), label="Mine-edited"))
        self.assertTrue(ok, msg)
        # another non-admin cannot edit someone else's backup
        user3 = auth.get_user(self.conn, auth.create_user_by_admin(
            self.conn, self.uid, "Third", "third@example.com", "password123", "user")[2]["id"])
        ok, msg = svc.update_smtp_backup(self.conn, user3, bid,
                                         dict(self._backup_data(), label="Nope"))
        self.assertFalse(ok)
        # admin edits any backup
        ok, msg = svc.update_smtp_backup(self.conn, self.user, bid,
                                         dict(self._backup_data(), label="Admin-edited"))
        self.assertTrue(ok, msg)

    def test_backup_edit_added_backup_notes_pool_unchanged(self):
        bid = self._submit_backup()
        ok, msg = svc.add_backup_to_pool(self.conn, self.user, bid)
        self.assertTrue(ok, msg)
        ok, msg = svc.update_smtp_backup(self.conn, self.user, bid,
                                         dict(self._backup_data(), label="Renamed"))
        self.assertTrue(ok, msg)
        self.assertIn("pool", msg)
        pool = self.conn.execute("SELECT label FROM smtp_servers").fetchone()
        self.assertEqual(pool[0], "B1", "pool server keeps its own label")

    # == user edit / delete ===================================================
    def test_user_edit_updates_and_refuses_duplicate_email(self):
        user2 = self._second_user()
        ok, msg = auth.update_user_by_admin(self.conn, self.uid, user2["id"],
                                            "Second Renamed", "second2@example.com", "admin")
        self.assertTrue(ok, msg)
        row = auth.get_user(self.conn, user2["id"])
        self.assertEqual((row["name"], row["email"], row["role"]),
                         ("Second Renamed", "second2@example.com", "admin"))
        self.assertTrue(row["can_manage_own_smtp"], "promotion to admin grants SMTP access")
        ok, msg = auth.update_user_by_admin(self.conn, self.uid, user2["id"],
                                            "X", "admin@example.com", "user")
        self.assertFalse(ok, "duplicate email must be refused")

    def test_user_edit_demote_last_admin_refused(self):
        ok, msg = auth.update_user_by_admin(self.conn, self.uid, self.uid,
                                            "Admin", "admin@example.com", "user")
        self.assertFalse(ok)
        self.assertIn("last admin", msg)

    def test_user_delete_removes_user_servers_and_sessions(self):
        user2 = self._second_user()
        auth.set_smtp_permission(self.conn, self.uid, user2["id"], True)
        user2 = auth.get_user(self.conn, user2["id"])  # re-fetch: permission flag changed
        ok, msg, sid = svc.create_smtp_server(self.conn, user2, {
            "label": "U2", "host": "smtp.example.com", "port": "587",
            "encryption": "tls", "username": "u", "password": "secret",
            "from_email": "u2@example.com"})
        self.assertTrue(ok, msg)
        auth.create_session(self.conn, user2["id"], os.path.join(self.tmp.name, "s2.json"))
        ok, msg = auth.delete_user_by_admin(self.conn, self.uid, user2["id"])
        self.assertTrue(ok, msg)
        self.assertIsNone(auth.get_user(self.conn, user2["id"]))
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM smtp_servers WHERE owner_user_id=?", (user2["id"],)).fetchone()[0], 0)
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM user_sessions WHERE user_id=?", (user2["id"],)).fetchone()[0], 0)

    def test_user_delete_guards(self):
        user2 = self._second_user()
        ok, msg = auth.delete_user_by_admin(self.conn, self.uid, self.uid)
        self.assertFalse(ok, "cannot delete yourself")
        self.assertIn("own account", msg)
        ok, msg = auth.delete_user_by_admin(self.conn, user2["id"], self.uid)
        self.assertFalse(ok, "non-admin cannot delete users")
        # deleting an admin is fine while another admin remains
        ok, msg, _ = auth.create_user_by_admin(
            self.conn, self.uid, "Admin2", "admin2@example.com", "password123", "admin")
        self.assertTrue(ok, msg)
        admin2 = auth.get_user(self.conn, _["id"])
        ok, msg = auth.delete_user_by_admin(self.conn, admin2["id"], self.uid)
        self.assertTrue(ok, msg)  # with two admins, deleting one is fine
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM users WHERE role='admin'").fetchone()[0], 1)
        # the remaining admin is now the last admin: they cannot delete
        # themselves, which is what protects the last admin in practice
        # (the last-admin check in delete_user_by_admin is defence in depth)
        ok, msg = auth.delete_user_by_admin(self.conn, admin2["id"], admin2["id"])
        self.assertFalse(ok)
        self.assertIn("own account", msg)

    # == clear override / remove member ======================================
    def _paused_campaign_with_recipient(self):
        svc.create_smtp_server(self.conn, self.user, {
            "label": "T", "host": "smtp.example.com", "port": "587",
            "encryption": "tls", "username": "u", "password": "secret",
            "from_email": "sender@example.com"})
        ok, _, lid = svc.create_contact_list(self.conn, self.uid, "Launch")
        ok, _, cid = svc.create_contact(self.conn, self.uid, "a@example.com", "Ann", "A")
        svc.add_members(self.conn, self.uid, lid, [cid])
        ok, _, camp_id = svc.create_campaign(self.conn, self.uid, {
            "name": "Launch", "subject": "Hi {{first_name}}",
            "sender_name": "S", "html_body": "<p>Hello</p>", "contact_list_id": lid})
        self.assertTrue(ok)
        self.assertTrue(svc.start_campaign(self.conn, self.uid, camp_id)[0])
        self.assertTrue(svc.pause_campaign(self.conn, self.uid, camp_id)[0])
        recip = svc.campaign_recipients(self.conn, self.uid, camp_id)[0]
        return camp_id, recip

    def test_clear_override_falls_back_to_campaign_content(self):
        camp_id, recip = self._paused_campaign_with_recipient()
        ok, msg = svc.update_recipient_override(
            self.conn, self.uid, camp_id, recip["id"],
            subject_override="Personal hi", html_body_override="<p>Just for you</p>")
        self.assertTrue(ok, msg)
        recip = svc.campaign_recipients(self.conn, self.uid, camp_id)[0]
        self.assertEqual(recip["subject_override"], "Personal hi")
        # Clear = all None → override columns back to NULL
        ok, msg = svc.update_recipient_override(
            self.conn, self.uid, camp_id, recip["id"],
            subject_override=None, html_body_override=None, plain_text_body_override=None)
        self.assertTrue(ok, msg)
        recip = svc.campaign_recipients(self.conn, self.uid, camp_id)[0]
        self.assertIsNone(recip["subject_override"])
        self.assertIsNone(recip["html_body_override"])
        editable, err = svc.recipient_for_edit(self.conn, self.uid, camp_id, recip["id"])
        self.assertIsNotNone(editable)
        self.assertEqual(editable["subject"], "Hi {{first_name}}", "prefill falls back to campaign")

    def test_remove_member_reports(self):
        ok, _, lid = svc.create_contact_list(self.conn, self.uid, "L")
        ok, _, cid = svc.create_contact(self.conn, self.uid, "a@example.com", "Ann", "A")
        svc.add_members(self.conn, self.uid, lid, [cid])
        self.assertTrue(svc.remove_member(self.conn, self.uid, lid, cid))
        self.assertFalse(svc.remove_member(self.conn, self.uid, lid, cid))


@unittest.skipUnless(os.environ.get("DISPLAY"), "needs a display (run under xvfb-run)")
class ModernScrollbarTest(unittest.TestCase):
    """Scrollbars are modern everywhere: wide flat thumb, no arrow
    buttons or grip lines, light track — the thin clam default with
    arrows at both ends looked dated and was hard to grab."""

    def setUp(self):
        self.root = tk.Tk()
        self.root.geometry("800x600")
        from app.ui.helpers import make_tree, style_for
        from app.ui.theme import palette
        self.pal = palette("light")
        self.st = style_for(self.root, self.pal)
        self.make_tree = make_tree
        self.root.update_idletasks()

    def tearDown(self):
        self.root.destroy()

    def test_scrollbar_style_is_wide_flat_and_arrowless(self):
        self.assertEqual(str(self.st.lookup("TScrollbar", "width")), "18")
        self.assertEqual(str(self.st.lookup("TScrollbar", "arrowsize")), "18")
        self.assertEqual(str(self.st.lookup("TScrollbar", "gripcount")), "0")
        self.assertEqual(self.st.lookup("TScrollbar", "troughcolor"), self.pal["bg"])
        for orient in ("Vertical", "Horizontal"):
            layout = str(self.st.layout(f"{orient}.TScrollbar"))
            self.assertNotIn("arrow", layout.lower())

    def test_table_scrollbar_is_actually_16px_wide(self):
        from tkinter import ttk
        frame = tk.Frame(self.root)
        frame.pack(fill="both", expand=True)
        tree = self.make_tree(frame, [("id", "ID"), ("name", "Name")],
                              {"id": 50, "name": 300})
        for i in range(30):
            tree.insert("", "end", values=(i, f"Row {i}"))
        self.root.update_idletasks()
        self.root.update()
        bars = [w for w in frame.winfo_children()
                if isinstance(w, ttk.Scrollbar)]
        self.assertEqual(len(bars), 2)
        vertical = next(b for b in bars if str(b.cget("orient")) == "vertical")
        self.assertGreaterEqual(vertical.winfo_width(), 16)

    def test_scrollbars_hide_when_content_fits(self):
        """A table that fits on screen shows no scrollbar at all — the
        bar only appears the moment the content overflows."""
        from tkinter import ttk
        frame = tk.Frame(self.root)
        frame.pack(fill="both", expand=True)
        tree = self.make_tree(frame, [("id", "ID"), ("name", "Name")],
                              {"id": 50, "name": 300})
        tree.insert("", "end", values=(1, "Only row"))
        self.root.update_idletasks()
        self.root.update()
        bars = [w for w in frame.winfo_children()
                if isinstance(w, ttk.Scrollbar)]
        self.assertTrue(all(not b.winfo_ismapped() for b in bars))
        for i in range(30):
            tree.insert("", "end", values=(i, f"Row {i}"))
        self.root.update_idletasks()
        self.root.update()
        vertical = next(b for b in bars if str(b.cget("orient")) == "vertical")
        self.assertTrue(vertical.winfo_ismapped())


@unittest.skipUnless(os.environ.get("DISPLAY"), "needs a display (run under xvfb-run)")
class DashboardFitTest(unittest.TestCase):
    """The Dashboard fits one screen (1240x800 window) with no scroll:
    header, two card rows, chart + recent table and Quick Actions are
    all visible at once, and the recent table shows no scrollbar."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "test.db")
        self.conn = connect(self.db)
        init_db(self.conn)
        self.user = make_user(self.conn)
        self.uid = self.user["id"]
        from app.ui.app import App
        self.root = tk.Tk()
        self.root.geometry("1240x800")
        self.app = App(self.root, self.conn, self.user)
        self.app.worker.stop()
        self.root.update_idletasks()
        self.root.update()

    def tearDown(self):
        try:
            self.app.worker.stop()
        except Exception:
            pass
        self.root.destroy()
        self.conn.close()
        self.tmp.cleanup()

    def _bars(self, page):
        from tkinter import ttk
        return [w for w in page.tree.master.winfo_children()
                if isinstance(w, ttk.Scrollbar)]

    def test_dashboard_fits_one_screen(self):
        page = self.app.pages["dashboard"]
        self.assertLessEqual(page.winfo_reqheight(), self.root.winfo_height())

    def test_recent_table_has_no_scrollbar_when_it_fits(self):
        page = self.app.pages["dashboard"]
        page.refresh()
        self.root.update_idletasks()
        self.root.update()
        self.assertTrue(all(not b.winfo_ismapped() for b in self._bars(page)))

    def test_recent_table_still_fits_with_five_campaigns(self):
        for n in range(5):
            ok, msg, _ = svc.create_campaign(self.conn, self.uid, {
                "name": f"C{n}", "subject": "Hi", "sender_name": "Brand",
                "html_body": "<p>x</p>"})
            self.assertTrue(ok, msg)
        page = self.app.pages["dashboard"]
        page.refresh()
        self.root.update_idletasks()
        self.root.update()
        self.assertLessEqual(page.winfo_reqheight(), self.root.winfo_height())
        self.assertTrue(all(not b.winfo_ismapped() for b in self._bars(page)))


class NoUrduTextTest(unittest.TestCase):
    """The whole project is English-only: no Urdu script and no Roman
    Urdu anywhere in the app code or docs — not in notifications,
    popups, labels or comments."""

    URDU_SCRIPT = re.compile(r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF"
                             r"\uFB50-\uFDFF\uFE70-\uFEFF\u0900-\u097F]")
    ROMAN_URDU = ("dabao", "karna ho", "jab start", "chahiye", "pehle",
                  "dekho", "batao", "karke", "ho gaya", "nahi", "zaroor",
                  "samajh", "karo", "abhi")

    def test_no_urdu_anywhere_in_project(self):
        import pathlib
        root = pathlib.Path(__file__).resolve().parent.parent
        checked = 0
        for path in list(root.joinpath("app").rglob("*.py")) + [root / "main.py",
                                                               root / "README.md"]:
            for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                self.assertIsNone(
                    self.URDU_SCRIPT.search(line),
                    f"{path.relative_to(root)}:{i} has Urdu script: {line.strip()}")
                low = line.lower()
                for word in self.ROMAN_URDU:
                    self.assertNotIn(
                        word, low,
                        f"{path.relative_to(root)}:{i} has Roman Urdu '{word}': {line.strip()}")
            checked += 1
        self.assertGreater(checked, 10)


class NoDoubleDashTest(unittest.TestCase):
    """No double dash anywhere in the project: not in code, comments,
    docs or build files. The pattern is built from single dashes so
    this test itself contains no double dash."""

    def test_no_double_dash_anywhere_in_project(self):
        import pathlib
        root = pathlib.Path(__file__).resolve().parent.parent
        double_dash = "-" * 2
        paths = (list(root.joinpath("app").rglob("*.py"))
                 + [root / "main.py", root / "README.md",
                    root / "build-exe.bat", root / "EmailBlaster.spec",
                    root / "requirements.txt", root / ".gitignore"])
        for path in paths:
            for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                self.assertNotIn(
                    double_dash, line,
                    f"{path.relative_to(root)}:{i} has a double dash: {line.strip()}")


class UserApprovalTest(unittest.TestCase):
    """Self-registered accounts are pending until an admin approves them."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "test.db")
        self.conn = connect(self.db)
        init_db(self.conn)
        self.admin = make_user(self.conn)
        # Self-registration is closed by default after the first account;
        # open it so the approval flow is reachable.
        self._patch = mock.patch.object(
            auth, "load_settings", return_value={"allow_registration": True})
        self._patch.start()

    def tearDown(self):
        self._patch.stop()
        self.conn.close()
        self.tmp.cleanup()

    def _register_second(self):
        ok, msg, user = auth.register(self.conn, "Second", "second@example.com",
                                      "password123")
        self.assertTrue(ok, msg)
        return user

    def test_self_registered_user_is_pending_until_admin_approves(self):
        user = self._register_second()
        self.assertEqual(user["status"], "pending")
        ok, msg, _ = auth.authenticate(self.conn, "second@example.com", "password123")
        self.assertFalse(ok)
        self.assertIn("pending admin approval", msg)
        # A pending user cannot approve anyone (not an admin).
        ok, msg = auth.approve_user(self.conn, user["id"], user["id"])
        self.assertFalse(ok)
        self.assertIn("Only an admin", msg)
        # Admin approves; the account can sign in now.
        ok, msg = auth.approve_user(self.conn, self.admin["id"], user["id"])
        self.assertTrue(ok, msg)
        ok, msg, user = auth.authenticate(self.conn, "second@example.com", "password123")
        self.assertTrue(ok, msg)
        self.assertEqual(user["status"], "active")

    def test_approve_refuses_non_pending_accounts(self):
        ok, msg = auth.approve_user(self.conn, self.admin["id"], self.admin["id"])
        self.assertFalse(ok)
        self.assertIn("active", msg)
        ok, msg = auth.approve_user(self.conn, self.admin["id"], 9999)
        self.assertFalse(ok)
        self.assertIn("not found", msg)

    def test_admin_created_user_is_active_immediately(self):
        ok, msg, user = auth.create_user_by_admin(
            self.conn, self.admin["id"], "Direct", "direct@example.com", "password123")
        self.assertTrue(ok, msg)
        self.assertEqual(user["status"], "active")
        ok, _, _ = auth.authenticate(self.conn, "direct@example.com", "password123")
        self.assertTrue(ok)

    def test_pending_user_has_no_usable_session(self):
        user = self._register_second()
        session_path = os.path.join(self.tmp.name, ".session.json")
        auth.create_session(self.conn, user["id"], session_path)
        self.assertIsNone(auth.load_session(self.conn, session_path))

    def test_old_database_migrates_to_pending_status(self):
        # A DB built with the old users CHECK (no 'pending') must accept
        # a pending registration after init_db migrates it.
        old_db = os.path.join(self.tmp.name, "old.db")
        old = connect(old_db)
        old.executescript(SCHEMA.replace(
            "'active','inactive','suspended','pending'",
            "'active','inactive','suspended'"))
        old.commit()
        old.close()
        conn = connect(old_db)
        init_db(conn)
        sql = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='users'"
        ).fetchone()[0]
        self.assertIn("'pending'", sql)
        make_user(conn)
        ok, msg, user = auth.register(conn, "Second", "second@example.com",
                                      "password123")
        self.assertTrue(ok, msg)
        self.assertEqual(user["status"], "pending")
        conn.close()


@unittest.skipUnless(os.environ.get("DISPLAY"), "needs a display (run under xvfb-run)")
class UsersPageApproveTest(unittest.TestCase):
    """The Approve button on the Users page really activates a pending account."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "test.db")
        self.conn = connect(self.db)
        init_db(self.conn)
        self.admin = make_user(self.conn)
        self._patch = mock.patch.object(
            auth, "load_settings", return_value={"allow_registration": True})
        self._patch.start()
        ok, msg, self.pending = auth.register(
            self.conn, "Second", "second@example.com", "password123")
        assert ok, msg
        self.root = tk.Tk()
        self.root.withdraw()
        self.app = types.SimpleNamespace(conn=self.conn, user=self.admin,
                                         pal=palette("light"))
        self.page = pages_admin.UsersPage(self.root, self.app)
        self.page.pack()
        self.calls = {"info": [], "error": [], "warn": []}
        self._orig = {n: getattr(pages_admin, n)
                      for n in ("info", "error", "warn", "confirm")}
        pages_admin.info = lambda p, m, title="MailerPro": self.calls["info"].append(m)
        pages_admin.error = lambda p, m, title="MailerPro": self.calls["error"].append(m)
        pages_admin.warn = lambda p, m, title="MailerPro": self.calls["warn"].append(m)
        pages_admin.confirm = lambda p, m, title="Confirm": True

    def tearDown(self):
        for name, fn in self._orig.items():
            setattr(pages_admin, name, fn)
        self._patch.stop()
        self.root.destroy()
        self.conn.close()
        self.tmp.cleanup()

    def test_approve_button_activates_pending_user(self):
        self.page.refresh()
        self.root.update_idletasks()
        item = next(i for i in self.page.tree.get_children()
                    if self.page.tree.item(i)["values"][2] == "second@example.com")
        self.page.tree.selection_set(item)
        self.page.approve_user()
        self.assertEqual(
            self.conn.execute("SELECT status FROM users WHERE email=?",
                              ("second@example.com",)).fetchone()[0], "active")
        self.assertTrue(any("approved" in m for m in self.calls["info"]))
        # Approving again is refused with the reason, not a silent no-op.
        # (refresh() rebuilds the tree, so select the row again first.)
        item = next(i for i in self.page.tree.get_children()
                    if self.page.tree.item(i)["values"][2] == "second@example.com")
        self.page.tree.selection_set(item)
        self.page.approve_user()
        self.assertTrue(any("active" in m for m in self.calls["error"]))


class FrozenPathsTest(unittest.TestCase):
    """A PyInstaller onefile build unpacks to a temp dir that is deleted
    on exit, so the DB, settings and session must live next to the .exe
    instead — otherwise every launch would start with an empty DB."""

    def test_frozen_exe_uses_exe_folder_as_base_dir(self):
        import textwrap
        code = textwrap.dedent("""\
            import sys
            sys.frozen = True
            sys.executable = "/tmp/fakebin/EmailBlaster"
            from app import config
            print(config.BASE_DIR)
            print(config.DB_PATH)
            print(config.SETTINGS_PATH)
            """)
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        out = subprocess.run([sys.executable, "-c", code], cwd=root,
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        lines = out.stdout.strip().splitlines()
        self.assertEqual(lines[0], "/tmp/fakebin")
        self.assertEqual(lines[1], "/tmp/fakebin/email_blaster.db")
        self.assertEqual(lines[2], "/tmp/fakebin/settings.json")


    def test_nuitka_compiled_uses_launch_folder_as_base_dir(self):
        import textwrap
        code = textwrap.dedent("""\
            import os
            import sys
            sys.argv = ["/tmp/fakebin/EmailBlaster.exe"]
            from app import config
            config.__compiled__ = object()
            print(config._base_dir())
            print(os.path.join(config._base_dir(), "email_blaster.db"))
            """)
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        out = subprocess.run([sys.executable, "-c", code], cwd=root,
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        lines = out.stdout.strip().splitlines()
        self.assertEqual(lines[0], "/tmp/fakebin")
        self.assertEqual(lines[1], "/tmp/fakebin/email_blaster.db")


class TemplateRotationTest(unittest.TestCase):
    """A campaign with templates attached rotates randomly through them
    at send time, like the SMTP pool rotates servers."""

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

    def _template(self, name, subject, body):
        ok, msg, tid = svc.create_template(self.conn, self.uid, name, subject, body)
        self.assertTrue(ok, msg)
        return tid

    def _setup_campaign(self, emails, batch_size):
        ok, msg, _sid = svc.create_smtp_server(self.conn, self.user, {
            "label": "S1", "host": "smtp.example.com", "port": 587,
            "encryption": "tls", "username": "u", "password": "p",
            "from_email": "sender@example.com", "from_name": "S"})
        self.assertTrue(ok, msg)
        ok, _, lid = svc.create_contact_list(self.conn, self.uid, "Launch list")
        self.assertTrue(ok)
        for email in emails:
            ok, _, cid = svc.create_contact(self.conn, self.uid, email, "First", "Last")
            self.assertTrue(ok)
            svc.add_members(self.conn, self.uid, lid, [cid])
        ok, msg, cid = svc.create_campaign(self.conn, self.uid, {
            "name": "Launch", "subject": "Hi", "sender_name": "Brand",
            "html_body": "<p>Hello</p>", "contact_list_id": lid,
            "batch_size": batch_size, "send_interval_seconds": 30})
        self.assertTrue(ok, msg)
        return cid

    def _send(self, cid):
        ok, msg = svc.start_campaign(self.conn, self.uid, cid)
        self.assertTrue(ok, msg)
        worker = QueueWorker(self.db, smtp_factory=lambda c, u, p=None: SmtpPool(c, u, p, smtp_class=FakeSMTP))
        worker.run_once()

    def _subjects(self):
        return [m["Subject"] for m in FakeSMTP.sent]

    def _html_bodies(self):
        return [m.get_body(("html",)).get_content().strip() for m in FakeSMTP.sent]

    def test_templates_rotate_randomly(self):
        t1 = self._template("Offer A", "Offer A", "<p>A {{first_name}}</p>")
        t2 = self._template("Offer B", "Offer B", "<p>B {{first_name}}</p>")
        cid = self._setup_campaign(
            ("a@example.com", "b@example.com", "c@example.com", "d@example.com"),
            batch_size=4)
        ok, msg = svc.set_campaign_templates(self.conn, self.uid, cid, [t1, t2])
        self.assertTrue(ok, msg)
        pool = svc.list_campaign_templates(self.conn, self.uid, cid)
        self.assertEqual([t["id"] for t in pool], [t1, t2])
        picks = [pool[0], pool[1], pool[0], pool[1]]
        with mock.patch("app.queue_worker.random.choice", side_effect=picks):
            self._send(cid)
        self.assertEqual(len(FakeSMTP.sent), 4)
        self.assertEqual(self._subjects(),
                         ["Offer A", "Offer B", "Offer A", "Offer B"])
        # The template body is personalised per recipient, like the
        # campaign body would be.
        self.assertEqual(self._html_bodies(),
                         ["<p>A First</p>", "<p>B First</p>",
                          "<p>A First</p>", "<p>B First</p>"])

    def test_no_pool_uses_campaign_body(self):
        cid = self._setup_campaign(("a@example.com",), batch_size=1)
        self._send(cid)
        self.assertEqual(self._subjects(), ["Hi"])
        self.assertIn("Hello", self._html_bodies()[0])

    def test_recipient_override_wins_over_template(self):
        t1 = self._template("Offer A", "Offer A", "<p>A {{first_name}}</p>")
        cid = self._setup_campaign(("a@example.com", "b@example.com"), batch_size=2)
        ok, msg = svc.set_campaign_templates(self.conn, self.uid, cid, [t1])
        self.assertTrue(ok, msg)
        ok, msg = svc.start_campaign(self.conn, self.uid, cid)
        self.assertTrue(ok, msg)
        self.conn.execute(
            "UPDATE campaign_recipients SET html_body_override='<p>Custom</p>'"
            " WHERE campaign_id=? AND email_snapshot='a@example.com'", (cid,))
        self.conn.commit()
        worker = QueueWorker(self.db, smtp_factory=lambda c, u, p=None: SmtpPool(c, u, p, smtp_class=FakeSMTP))
        worker.run_once()
        self.assertEqual(self._subjects(), ["Offer A", "Offer A"])
        bodies = self._html_bodies()
        self.assertIn("Custom", bodies[0])
        self.assertIn("A First", bodies[1])

    def test_set_pool_validates(self):
        t1 = self._template("Offer A", "Offer A", "<p>A</p>")
        ok, _, other = auth.create_user_by_admin(
            self.conn, self.uid, "Other", "other@example.com", "password123")
        self.assertTrue(ok)
        ok, _, foreign = svc.create_template(self.conn, other["id"], "Foreign", "F", "<p>F</p>")
        self.assertTrue(ok)
        cid = self._setup_campaign(("a@example.com",), batch_size=1)
        ok, msg = svc.set_campaign_templates(self.conn, self.uid, cid, [foreign])
        self.assertFalse(ok)
        self.assertIn("not found", msg)
        ok, msg = svc.set_campaign_templates(self.conn, self.uid, cid, [t1, t1])
        self.assertTrue(ok, msg)
        self.assertEqual(len(svc.list_campaign_templates(self.conn, self.uid, cid)), 1)
        # A running campaign's pool is locked, like editing the campaign.
        self._send(cid)
        ok, msg = svc.set_campaign_templates(self.conn, self.uid, cid, [])
        self.assertFalse(ok)
        self.assertIn("draft or paused", msg)

    def test_delete_template_and_campaign_clean_the_pool(self):
        t1 = self._template("Offer A", "Offer A", "<p>A</p>")
        t2 = self._template("Offer B", "Offer B", "<p>B</p>")
        cid = self._setup_campaign(("a@example.com",), batch_size=1)
        svc.set_campaign_templates(self.conn, self.uid, cid, [t1, t2])
        self.assertTrue(svc.delete_template(self.conn, self.uid, t1))
        self.assertEqual([t["id"] for t in svc.list_campaign_templates(self.conn, self.uid, cid)],
                         [t2])
        ok, msg = svc.delete_campaign(self.conn, self.uid, cid)
        self.assertTrue(ok, msg)
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM campaign_templates").fetchone()[0], 0)


@unittest.skipUnless(os.environ.get("DISPLAY"), "needs a display (run under xvfb-run)")
class CampaignTemplateRotationUiTest(unittest.TestCase):
    """The workspace shows the rotation pool, and the button exists."""

    def setUp(self):
        FakeSMTP.sent = []
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "test.db")
        self.conn = connect(self.db)
        init_db(self.conn)
        self.user = make_user(self.conn)
        self.uid = self.user["id"]
        self.root = tk.Tk()
        self.root.geometry("1240x800")
        fake_app = types.SimpleNamespace(conn=self.conn, user=self.user,
                                         pal=palette("light"),
                                         current="campaigns")
        self.page = pages_campaigns.CampaignsPage(self.root, fake_app)
        self.page.pack(fill="both", expand=True)
        self.root.update_idletasks()
        self.root.update()

    def tearDown(self):
        self.root.destroy()
        self.conn.close()
        self.tmp.cleanup()

    def test_workspace_shows_rotation_pool(self):
        ok, _, t1 = svc.create_template(self.conn, self.uid, "Offer A", "A", "<p>A</p>")
        self.assertTrue(ok)
        ok, _, t2 = svc.create_template(self.conn, self.uid, "Offer B", "B", "<p>B</p>")
        self.assertTrue(ok)
        ok, msg, _sid = svc.create_smtp_server(self.conn, self.user, {
            "label": "S1", "host": "smtp.example.com", "port": 587,
            "encryption": "tls", "username": "u", "password": "p",
            "from_email": "sender@example.com", "from_name": "S"})
        self.assertTrue(ok, msg)
        ok, _, lid = svc.create_contact_list(self.conn, self.uid, "L")
        ok, msg, cid = svc.create_campaign(self.conn, self.uid, {
            "name": "Launch", "subject": "Hi", "sender_name": "Brand",
            "html_body": "<p>Hello</p>", "contact_list_id": lid,
            "batch_size": 1, "send_interval_seconds": 30})
        self.assertTrue(ok, msg)
        self.assertIn("Rotate templates…", self.page._action_buttons)
        ok, msg = svc.set_campaign_templates(self.conn, self.uid, cid, [t1, t2])
        self.assertTrue(ok, msg)
        self.page.selected_id = cid
        self.page.refresh()
        self.root.update_idletasks()
        self.root.update()
        detail = self.page.detail.cget("text")
        self.assertIn("rotating randomly", detail)
        self.assertIn("Offer A", detail)
        self.assertIn("Offer B", detail)


@unittest.skipUnless(os.environ.get("DISPLAY"), "needs a display (run under xvfb-run)")
class WorkspaceWindowsTest(unittest.TestCase):
    """Regression: the Attachments and Recipients windows must actually
    open. Their reload() ran before the tree was created, so opening
    either window crashed (NameError) and the click did nothing at all
    in the windowed exe, where there is no console to show the error."""

    def setUp(self):
        FakeSMTP.sent = []
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "test.db")
        self.conn = connect(self.db)
        init_db(self.conn)
        self.user = make_user(self.conn)
        self.uid = self.user["id"]
        self.root = tk.Tk()
        self.root.geometry("1240x800")
        fake_app = types.SimpleNamespace(conn=self.conn, user=self.user,
                                         pal=palette("light"),
                                         current="campaigns")
        self.page = pages_campaigns.CampaignsPage(self.root, fake_app)
        self.page.pack(fill="both", expand=True)
        self.root.update_idletasks()
        self.root.update()
        ok, _, lid = svc.create_contact_list(self.conn, self.uid, "L")
        self.assertTrue(ok)
        ok, msg, self.cid = svc.create_campaign(self.conn, self.uid, {
            "name": "Launch", "subject": "Hi", "sender_name": "Brand",
            "html_body": "<p>Hello</p>", "contact_list_id": lid,
            "batch_size": 1, "send_interval_seconds": 30})
        self.assertTrue(ok, msg)
        self.page.selected_id = self.cid

    def tearDown(self):
        self.root.destroy()
        self.conn.close()
        self.tmp.cleanup()

    def _toplevel(self):
        # The window's parent is the page, not the root — search the
        # whole widget tree.
        found = []

        def walk(w):
            for child in w.winfo_children():
                if isinstance(child, tk.Toplevel):
                    found.append(child)
                walk(child)

        walk(self.root)
        return found[-1]

    def _find_tree(self, win):
        found = []

        def walk(w):
            for child in w.winfo_children():
                if child.winfo_class() == "Treeview":
                    found.append(child)
                walk(child)

        walk(win)
        return found[0] if found else None

    def _click_button(self, win, text):
        def walk(w):
            for child in w.winfo_children():
                if child.winfo_class() == "TButton" and child.cget("text") == text:
                    child.invoke()
                    return True
                if walk(child):
                    return True
            return False

        return walk(win)

    def test_attachments_window_opens_and_add_file_works(self):
        pdf = os.path.join(self.tmp.name, "offer.pdf")
        with open(pdf, "wb") as f:
            f.write(b"%PDF-1.4\nhello\n")
        # The file picker + popups stay patched for the whole add flow —
        # the real picker would wait forever for a click.
        with mock.patch.object(pages_campaigns.filedialog, "askopenfilename",
                               return_value=pdf), \
             mock.patch.object(pages_campaigns, "info"), \
             mock.patch.object(pages_campaigns, "error"):
            self.page.manage_attachments()
            self.root.update_idletasks()
            self.root.update()
            win = self._toplevel()
            self.assertIn("Attachments", win.title())
            tree = self._find_tree(win)
            self.assertIsNotNone(tree)
            rows = tree.get_children()
            self.assertEqual(len(rows), 1)
            self.assertIn("No attachments yet", tree.item(rows[0])["values"][1])
            self.assertTrue(self._click_button(win, "Add file"))
            self.root.update_idletasks()
            self.root.update()
        rows = tree.get_children()
        self.assertEqual(len(rows), 1)
        self.assertIn("offer.pdf", tree.item(rows[0])["values"][1])
        items = svc.list_attachments(self.conn, self.uid, self.cid)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["original_filename"], "offer.pdf")
        self.assertTrue(svc.delete_attachment(self.conn, self.uid, self.cid, items[0]["id"]))

    def test_recipients_window_opens(self):
        self.page.show_recipients()
        self.root.update_idletasks()
        self.root.update()
        win = self._toplevel()
        self.assertIn("Recipient Queue", win.title())
        self.assertIsNotNone(self._find_tree(win))


class SpreadsheetTest(unittest.TestCase):
    """CSV and Excel (.xlsx) contacts import/export, stdlib only."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "test.db")
        self.conn = connect(self.db)
        init_db(self.conn)
        self.user = make_user(self.conn)
        self.uid = self.user["id"]

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_xlsx_roundtrip(self):
        path = os.path.join(self.tmp.name, "contacts.xlsx")
        headers = ["email", "first_name", "last_name", "var1"]
        rows = [
            ["sara@example.com", "Sara", "Ahmed", "VIP"],
            ["ali@example.com", "Ali", "Khan", ""],
            ["zoe@example.com", "Zo\u00eb", "O'Brien", "=cmd"],
        ]
        write_xlsx(path, headers, rows)
        self.assertEqual(read_rows(path), [headers] + rows)

    def test_read_real_world_xlsx(self):
        """A hand-built workbook using shared strings, inline strings,
        formula strings, booleans, numbers and sparse cells, like real
        Excel files do, not just our own writer's output."""
        ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
        rns = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
        path = os.path.join(self.tmp.name, "real.xlsx")
        shared = ("<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>"
                  f"<sst xmlns=\"{ns}\" count=\"4\" uniqueCount=\"4\">"
                  "<si><t>email</t></si><si><t>first_name</t></si>"
                  "<si><t>sara@example.com</t></si><si><t>Khan</t></si></sst>")
        sheet = ("<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>"
                 f"<worksheet xmlns=\"{ns}\"><sheetData>"
                 "<row r=\"1\"><c r=\"A1\" t=\"s\"><v>0</v></c>"
                 "<c r=\"B1\" t=\"s\"><v>1</v></c>"
                 "<c r=\"C1\" t=\"inlineStr\"><is><t>last_name</t></is></c></row>"
                 "<row r=\"2\"><c r=\"A2\" t=\"s\"><v>2</v></c>"
                 "<c r=\"B2\" t=\"str\"><v>Sara</v></c>"
                 "<c r=\"C2\"><v>42</v></c>"
                 "<c r=\"D2\" t=\"b\"><v>1</v></c></row>"
                 "<row r=\"3\"><c r=\"A3\" t=\"inlineStr\"><is><t>bad-email</t></is></c>"
                 "<c r=\"C3\" t=\"s\"><v>3</v></c></row>"
                 "<row r=\"4\"><c r=\"A4\" t=\"e\"><v>#DIV/0!</v></c></row>"
                 "</sheetData></worksheet>")
        workbook = ("<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>"
                    f"<workbook xmlns=\"{ns}\" xmlns:r=\"{rns}\">"
                    "<sheets><sheet name=\"Sheet1\" sheetId=\"1\" r:id=\"rId1\"/></sheets></workbook>")
        rels = ("<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>"
                "<Relationships xmlns=\"http://schemas.openxmlformats.org/package/2006/relationships\">"
                "<Relationship Id=\"rId1\" Type=\"http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet\" Target=\"worksheets/sheet1.xml\"/>"
                "</Relationships>")
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("xl/workbook.xml", workbook)
            zf.writestr("xl/_rels/workbook.xml.rels", rels)
            zf.writestr("xl/sharedStrings.xml", shared)
            zf.writestr("xl/worksheets/sheet1.xml", sheet)
        self.assertEqual(read_rows(path), [
            ["email", "first_name", "last_name", ""],
            ["sara@example.com", "Sara", "42", "TRUE"],
            ["bad-email", "", "Khan", ""],
            ["", "", "", ""],
        ])

    def test_analyze_xlsx_matches_csv(self):
        svc.create_contact(self.conn, self.uid, "ali@example.com", "Ali", "Khan")
        path = os.path.join(self.tmp.name, "contacts.xlsx")
        write_xlsx(path, ["email", "first_name", "last_name"], [
            ["sara@example.com", "Sara", "Ahmed"],
            ["bad-email", "Bad", "User"],
            ["ali@example.com", "Ali", "Dup"],
            ["sara@example.com", "Sara", "Dup"],
        ])
        result = analyze_file(path, self.uid, self.conn)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["valid_count"], 1)
        self.assertEqual(result["invalid_count"], 1)
        self.assertEqual(result["duplicate_in_file_count"], 1)
        self.assertEqual(result["duplicate_in_db_count"], 1)
        res = commit_rows(self.conn, self.uid, result["valid_rows"],
                          source="xlsx_import")
        self.assertEqual(res["created"], 1)
        row = self.conn.execute(
            "SELECT consent_source FROM contacts WHERE email='sara@example.com'"
        ).fetchone()
        self.assertEqual(row[0], "xlsx_import")

    def test_analyze_file_accepts_csv_too(self):
        path = os.path.join(self.tmp.name, "contacts.csv")
        with open(path, "w") as f:
            f.write("email,first_name,last_name\nsara@example.com,Sara,Ahmed\n")
        result = analyze_file(path, self.uid, self.conn)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["valid_count"], 1)

    def test_analyze_rejects_other_extensions(self):
        path = os.path.join(self.tmp.name, "contacts.txt")
        with open(path, "w") as f:
            f.write("email\nsara@example.com\n")
        result = analyze_file(path, self.uid, self.conn)
        self.assertFalse(result["ok"])
        self.assertIn(".csv and .xlsx", result["error"])

    def test_export_xlsx(self):
        svc.create_contact(self.conn, self.uid, "ali@example.com", "=cmd", "Khan")
        svc.create_contact(self.conn, self.uid, "sara@example.com", "Sara", "Ahmed")
        path = os.path.join(self.tmp.name, "out.xlsx")
        n = svc.export_contacts(self.conn, self.uid, path)
        self.assertEqual(n, 2)
        rows = read_rows(path)
        self.assertEqual(rows[0],
                         ["email", "first_name", "last_name", "status", "created_at"])
        self.assertEqual(len(rows), 3)
        first_names = {r[1] for r in rows[1:]}
        self.assertIn("'=cmd", first_names)
        self.assertIn("Sara", first_names)

    def test_export_csv_still_works(self):
        svc.create_contact(self.conn, self.uid, "ali@example.com", "Ali", "Khan")
        path = os.path.join(self.tmp.name, "out.csv")
        n = svc.export_contacts(self.conn, self.uid, path)
        self.assertEqual(n, 1)
        with open(path) as f:
            self.assertEqual(f.readline().strip(),
                             "email,first_name,last_name,status,created_at")


class CustomVariablesTest(unittest.TestCase):
    """User-defined variables: any file column becomes a {{variable}};
    email_body / email_subject become that recipient's own mail."""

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

    def test_import_accepts_any_column(self):
        path = os.path.join(self.tmp.name, "contacts.csv")
        with open(path, "w") as f:
            f.write("email,first_name,Email Body,city,var1\n"
                    "sara@example.com,Sara,Hi Sara 50 off,Lahore,VIP\n")
        result = analyze_file(path, self.uid, self.conn)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["valid_count"], 1)
        data = json.loads(result["valid_rows"][0]["custom_data"])
        self.assertEqual(data, {"email_body": "Hi Sara 50 off",
                                "city": "Lahore", "variable1": "VIP"})
        self.assertEqual(result["custom_keys"],
                         ["city", "email_body", "variable1"])

    def test_xlsx_import_custom_vars(self):
        path = os.path.join(self.tmp.name, "contacts.xlsx")
        write_xlsx(path, ["email", "Discount-Code", "email_subject"], [
            ["sara@example.com", "SAVE20", "Special for Sara"],
        ])
        result = analyze_file(path, self.uid, self.conn)
        self.assertTrue(result["ok"], result)
        data = json.loads(result["valid_rows"][0]["custom_data"])
        self.assertEqual(data, {"discount_code": "SAVE20",
                                "email_subject": "Special for Sara"})

    def test_parse_custom_vars_text(self):
        self.assertEqual(parse_custom_vars_text(
            "email_body=Hi Sara\nbad line\ncity = Lahore \nempty=\n"),
            {"email_body": "Hi Sara", "city": "Lahore"})
        self.assertEqual(custom_vars_text({"email_body": "Hi", "city": "Lahore"}),
                         "email_body=Hi\ncity=Lahore")
        self.assertEqual(custom_vars_text('{"a": "1"}'), "a=1")

    def test_update_contact_custom_vars(self):
        ok, _, cid = svc.create_contact(self.conn, self.uid,
                                        "sara@example.com", "Sara", "Ahmed")
        self.assertTrue(ok)
        ok, msg = svc.update_contact(self.conn, self.uid, cid,
                                     custom_data={"email_body": "Hi Sara",
                                                  "city": "Lahore"})
        self.assertTrue(ok, msg)
        row = self.conn.execute(
            "SELECT custom_data FROM contacts WHERE id=?", (cid,)).fetchone()
        self.assertEqual(json.loads(row[0]),
                         {"email_body": "Hi Sara", "city": "Lahore"})
        self.assertEqual(svc.known_variables(self.conn, self.uid),
                         ["city", "email_body"])
        ok, msg = svc.update_contact(self.conn, self.uid, cid, custom_data=None)
        self.assertTrue(ok, msg)
        row = self.conn.execute(
            "SELECT custom_data FROM contacts WHERE id=?", (cid,)).fetchone()
        self.assertIsNone(row[0])

    def test_render_uses_custom_variable(self):
        from app.personalization import render, variables_for_contact
        contact = {"first_name": "Sara", "last_name": "Ahmed",
                   "email": "sara@example.com",
                   "custom_data": json.dumps({"email_body": "Hi Sara, 50% off"})}
        self.assertEqual(render("Body: {{email_body}}",
                                variables_for_contact(contact)),
                         "Body: Hi Sara, 50% off")

    def _smtp(self):
        ok, msg, sid = svc.create_smtp_server(self.conn, self.user,
                                              {"label": "S1", "host": "smtp.example.com",
                                               "port": "587", "encryption": "tls",
                                               "username": "user", "password": "secret",
                                               "from_email": "server1@example.com"})
        self.assertTrue(ok, msg)
        return sid

    def test_email_body_becomes_override_at_start(self):
        self._smtp()
        ok, _, lid = svc.create_contact_list(self.conn, self.uid, "Launch")
        self.assertTrue(ok)
        ok, _, cid_a = svc.create_contact(
            self.conn, self.uid, "a@example.com", "Ali", "Khan",
            custom_data={"email_body": "<p>File body for Ali</p>",
                         "email_subject": "File subject for Ali"})
        self.assertTrue(ok)
        ok, _, cid_b = svc.create_contact(self.conn, self.uid,
                                          "b@example.com", "Bilal", "Ahmed")
        self.assertTrue(ok)
        svc.add_members(self.conn, self.uid, lid, [cid_a, cid_b])
        ok, _, tid = svc.create_template(
            self.conn, self.uid, "Tpl", "Template subject {{first_name}}",
            "<p>Template body {{first_name}}</p>")
        self.assertTrue(ok)
        data = {"name": "Launch", "subject": "Campaign subject",
                "sender_name": "MailerPro", "sender_email": "",
                "html_body": "<p>Campaign body</p>",
                "batch_size": 2, "send_interval_seconds": 30,
                "contact_list_id": lid}
        ok, msg, camp_id = svc.create_campaign(self.conn, self.uid, data)
        self.assertTrue(ok, msg)
        ok, msg = svc.set_campaign_templates(self.conn, self.uid, camp_id, [tid])
        self.assertTrue(ok, msg)
        ok, msg = svc.start_campaign(self.conn, self.uid, camp_id)
        self.assertTrue(ok, msg)
        rows = {r[0]: (r[1], r[2]) for r in self.conn.execute(
            "SELECT email_snapshot, subject_override, html_body_override"
            " FROM campaign_recipients WHERE campaign_id=?", (camp_id,))}
        self.assertEqual(rows["a@example.com"],
                         ("File subject for Ali", "<p>File body for Ali</p>"))
        self.assertEqual(rows["b@example.com"], (None, None))
        worker = QueueWorker(self.db, smtp_factory=lambda c, u, p=None: SmtpPool(c, u, p, smtp_class=FakeSMTP))
        for _ in range(3):
            if len(FakeSMTP.sent) >= 2:
                break
            self.conn.execute("UPDATE email_jobs SET available_at=CURRENT_TIMESTAMP"
                              " WHERE campaign_id=? AND status='pending'", (camp_id,))
            self.conn.commit()
            worker.run_once()
        self.assertEqual(len(FakeSMTP.sent), 2)
        by_to = {m["To"]: m for m in FakeSMTP.sent}
        self.assertEqual(by_to["a@example.com"]["Subject"], "File subject for Ali")
        self.assertIn("File body for Ali",
                      by_to["a@example.com"].get_body(("html",)).get_content())
        self.assertEqual(by_to["b@example.com"]["Subject"], "Template subject Bilal")
        self.assertIn("Template body Bilal",
                      by_to["b@example.com"].get_body(("html",)).get_content())


class LicensingTest(unittest.TestCase):
    """License gate: machine fingerprint, offline grace, activation
    and server checks, all without a real server (urlopen is stubbed)."""

    NOW = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)
    URL = "http://localhost/license/api"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, ".license.json")

    def tearDown(self):
        self.tmp.cleanup()

    def _stored(self, days_since_check=1, expires="2030-01-01 00:00:00"):
        last = (self.NOW - timedelta(days=days_since_check)).strftime("%Y-%m-%d %H:%M:%S")
        return {"key": "EB-AAAA-BBBB-CCCC-DDDD", "plan": "monthly",
                "expires_at": expires, "last_check": last}

    def _fake_response(self, payload):
        resp = mock.MagicMock()
        resp.read.return_value = json.dumps(payload).encode()
        resp.__enter__.return_value = resp
        return resp

    def test_machine_id_is_stable(self):
        first = lic_mod.machine_id()
        self.assertEqual(first, lic_mod.machine_id())
        self.assertRegex(first, r"^[0-9a-f]{64}$")

    def test_evaluate_offline_rules(self):
        self.assertEqual(lic_mod.evaluate_offline(None, self.NOW)[0],
                         lic_mod.NEED_ACTIVATION)
        self.assertEqual(lic_mod.evaluate_offline(
            self._stored(expires="2026-12-01 00:00:00"), self.NOW)[0],
            lic_mod.NEED_ACTIVATION)
        self.assertEqual(lic_mod.evaluate_offline(self._stored(1), self.NOW)[0],
                         lic_mod.OK)
        self.assertEqual(lic_mod.evaluate_offline(self._stored(8), self.NOW)[0],
                         lic_mod.NEED_ACTIVATION)
        future = dict(self._stored(1))
        future["last_check"] = "2026-12-05 12:00:00"
        self.assertEqual(lic_mod.evaluate_offline(future, self.NOW)[0],
                         lic_mod.NEED_ACTIVATION)
        no_check = {"key": "EB-AAAA-BBBB-CCCC-DDDD", "plan": "monthly",
                    "expires_at": "2030-01-01 00:00:00"}
        self.assertEqual(lic_mod.evaluate_offline(no_check, self.NOW)[0],
                         lic_mod.NEED_ACTIVATION)

    def test_activate_key_success_saves_license(self):
        payload = {"valid": True, "plan": "monthly",
                   "expires_at": "2027-01-04 12:00:00", "days_left": 30,
                   "max_machines": 1, "machines_used": 1}
        with mock.patch("app.licensing.urlopen",
                        return_value=self._fake_response(payload)) as call:
            ok, msg = lic_mod.activate_key(self.URL, "eb-aaaa-bbbb-cccc-dddd",
                                           path=self.path)
        self.assertTrue(ok, msg)
        self.assertIn("2027-01-04", msg)
        self.assertIn("activate.php", call.call_args[0][0].full_url)
        saved = lic_mod.load_license(self.path)
        self.assertEqual(saved["key"], "EB-AAAA-BBBB-CCCC-DDDD")
        self.assertEqual(saved["plan"], "monthly")
        self.assertEqual(saved["expires_at"], "2027-01-04 12:00:00")

    def test_activate_key_invalid(self):
        payload = {"valid": False, "error": "Invalid license key."}
        with mock.patch("app.licensing.urlopen",
                        return_value=self._fake_response(payload)):
            ok, msg = lic_mod.activate_key(self.URL, "EB-WRONG", path=self.path)
        self.assertFalse(ok)
        self.assertEqual(msg, "Invalid license key.")
        self.assertIsNone(lic_mod.load_license(self.path))

    def test_activate_key_offline(self):
        from urllib.error import URLError
        with mock.patch("app.licensing.urlopen", side_effect=URLError("nope")):
            ok, msg = lic_mod.activate_key(self.URL, "EB-AAAA", path=self.path)
        self.assertFalse(ok)
        self.assertIn("Could not reach", msg)

    def test_gate_status_online_ok(self):
        lic_mod.save_license(self._stored(1), self.path)
        payload = {"valid": True, "plan": "monthly",
                   "expires_at": "2030-01-01 00:00:00", "days_left": 400,
                   "max_machines": 1, "machines_used": 1}
        with mock.patch("app.licensing.urlopen",
                        return_value=self._fake_response(payload)):
            status, msg = lic_mod.gate_status(self.URL, now=self.NOW, path=self.path)
        self.assertEqual(status, lic_mod.OK)
        self.assertIn("2030-01-01", msg)
        saved = lic_mod.load_license(self.path)
        self.assertEqual(saved["last_check"], "2026-12-04 12:00:00")

    def test_gate_status_offline_grace(self):
        from urllib.error import URLError
        lic_mod.save_license(self._stored(1), self.path)
        with mock.patch("app.licensing.urlopen", side_effect=URLError("nope")):
            status, _msg = lic_mod.gate_status(self.URL, now=self.NOW, path=self.path)
        self.assertEqual(status, lic_mod.OK)

    def test_gate_status_offline_stale(self):
        from urllib.error import URLError
        lic_mod.save_license(self._stored(8), self.path)
        with mock.patch("app.licensing.urlopen", side_effect=URLError("nope")):
            status, msg = lic_mod.gate_status(self.URL, now=self.NOW, path=self.path)
        self.assertEqual(status, lic_mod.NEED_ACTIVATION)
        self.assertIn("7 days", msg)

    def test_gate_status_disabled_without_url(self):
        status, _msg = lic_mod.gate_status("", now=self.NOW, path=self.path)
        self.assertEqual(status, lic_mod.DISABLED)

    def test_gate_status_server_says_expired(self):
        lic_mod.save_license(self._stored(1), self.path)
        payload = {"valid": False, "error": "This license expired on 2026-12-01 00:00:00."}
        with mock.patch("app.licensing.urlopen",
                        return_value=self._fake_response(payload)):
            status, msg = lic_mod.gate_status(self.URL, now=self.NOW, path=self.path)
        self.assertEqual(status, lic_mod.NEED_ACTIVATION)
        self.assertIn("expired", msg)

    def test_deactivate_key(self):
        lic_mod.save_license(self._stored(1), self.path)
        with mock.patch("app.licensing.urlopen",
                        return_value=self._fake_response({"ok": True})):
            ok, msg = lic_mod.deactivate_key(self.URL, path=self.path)
        self.assertTrue(ok, msg)
        self.assertIsNone(lic_mod.load_license(self.path))


if __name__ == "__main__":
    unittest.main()
