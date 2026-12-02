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
        added, skipped = svc.bulk_add_backups_to_pool(self.conn, self.user, [b1, b2])
        self.assertEqual((added, skipped), (2, 0))
        added, skipped = svc.bulk_add_backups_to_pool(self.conn, self.user, [b1])
        self.assertEqual((added, skipped), (0, 1))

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


if __name__ == "__main__":
    unittest.main()
