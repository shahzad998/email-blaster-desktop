# MailerPro Desktop

Exact Python desktop port of the web **Email Blaster (MailerPro / MailX)** app —
PHP 8 + MySQL web app (`email-blaster-web/`, read-only source) rebuilt with
**only the Python standard library** (tkinter, sqlite3, smtplib, csv,
threading, hashlib). No pip packages at all.

> `public/callx-widget/` from the web zip is **not** part of Email Blaster —
> it is an unrelated softphone widget bundled in the same zip, and it was
> deliberately excluded from this desktop app.

## Run on Windows

Requirements: **Python 3.10+** (Shahzad already has Python). No installs needed.

```bat
cd email-blaster-desktop
python main.py
```

First launch creates `email_blaster.db` (SQLite) next to `main.py` automatically.
Register the first account — it becomes **admin** automatically (same rule as
the web app). After that, registration is closed unless an admin enables it
in Settings; admins create further users from the **Users** page.

## Run the tests (no GUI needed)

```bat
python -m unittest tests.smoke_test -v
```

## What is inside

| Area | Desktop implementation |
|---|---|
| Auth | Login / register; first user = admin; PBKDF2-HMAC-SHA256 password hashes; 5 failed logins / 15 min rate limit; inactive/suspended accounts blocked |
| Dashboard | Real stat cards (total / running / completed / draft campaigns, recipients, submitted, failed, bounced) + recent campaigns — zero counts shown honestly when empty |
| Campaigns | Full CRUD (draft-only edit/delete, web rule), workspace with recipient list, test send, Start / Pause / Resume / Cancel / Retry Failed / Restart as Draft, attachments (4 MB/file, 7 MB/campaign; PDF, Word, Excel, CSV, TXT, images, ZIP), per-recipient status table |
| Contacts | CRUD, search + status filter, CSV import with preview → commit, CSV export (formula-injection safe), bulk delete |
| Contact Lists | CRUD, add/remove members |
| Templates | CRUD + duplicate, `{{first_name}}` `{{last_name}}` `{{email}}` `{{var1}}`… personalisation preview |
| SMTP Servers | CRUD, test connection, reactivate (quarantine reset), CSV import (`label,host,port,encryption,username,password,from_email,from_name`) |
| SMTP Backup | Submit, list, import CSV, my contributions count, reveal password (admin only, audit-logged), add to pool |
| Users (admin) | User list, create users, grant/revoke SMTP permission (`can_manage_own_smtp`), set status |
| Settings | Queue batch size, send delay, max attempts, lock timeout, backoff, CSV limits, app name, open registration |
| Analytics | Sent / delivered / failed / bounced / pending counts + per-campaign table, from local data |
| Sending engine | In-process background worker thread (see below) |

## Sending engine (worker)

The web app sends via `workers/campaign-worker.php` driven by cron. A desktop
app has no cron, so the worker is a daemon thread inside the app that polls
every 2 seconds. Behaviour is otherwise identical to the web queue:

- Batch size **25**, **250 ms** delay between sends, max **5** attempts,
  exponential backoff `min(2^attempts, 30 min)`, stale `processing` jobs
  reclaimed after **300 s** (all configurable in Settings).
- Starting a campaign snapshots eligible recipients only
  (`subscribed` **and** not in `unsubscribe_list`) into
  `campaign_recipients` + one `email_jobs` row each, status → `queued`.
- Rotating SMTP pool: on a server-level error (connection/auth/timeout/4xx)
  it fails over to the next active server inline; message-level rejections
  do not rotate. **3 consecutive server failures quarantines a server**
  (Reactivate resets it). Per-SMTP pacing uses the campaign's
  `send_interval_seconds` / `batch_size`.
- Personalisation `{{token}}` is substituted per recipient; missing tokens
  render empty. Attachments are sent with the message.
- Cancelled campaigns keep not-yet-sent recipients as `pending` (never a
  fake `failed`) — the web app's deliberate decision. A campaign with all
  recipients failed ends as `failed`; otherwise `completed`.

## Feature-parity table

| Web feature | Desktop |
|---|---|
| 15 MySQL tables | Same tables/columns in SQLite (`email_blaster.db`), ENUM→TEXT+CHECK, JSON→TEXT |
| Campaign lifecycle draft/scheduled/queued/running/paused/completed/cancelled/failed | Same statuses; `scheduled` is stored but the desktop has no scheduler UI (campaigns start immediately) |
| Brevo provider | **Not included** — Brevo is a hosted API key integration; desktop sends via the SMTP pool only. The pool takes priority in the web app whenever an active server exists, so SMTP-only matches the common path |
| Webhooks / opens & clicks (Phase 8) | **Not built in the web app either** — analytics here are from local send data; no open/click tracking |
| Multi-user web sessions, CSRF, HTTP | Replaced by a single local session: one signed-in user at a time, data still scoped per user in the DB |
| PHP cron workers | In-process worker thread (starts on login, stops on exit) |
| CSV import (5 MB, 20,000 rows, dup/invalid/suppressed detection) | Identical rules |
| SMTP backup pool / contributions | Identical; on desktop all users share one local database, so "contributions" are local users |
| callx-widget softphone | Excluded (unrelated bundle) |
| Dark theme (cyan accent `#22d3ee`) | Matched in tkinter as closely as ttk allows; light theme palette also defined in `app/ui/theme.py` |

## Security notes

- Login passwords are one-way PBKDF2 hashes — never stored in plain text.
- SMTP passwords must be reversible to log in to the server. They are
  obfuscated with a key in the gitignored `.smtp_key` file (stdlib-only
  XOR stream, **not** AES-GCM like the web app's `APP_KEY` encryption).
  Keep `email_blaster.db` and `.smtp_key` private and never commit them.
- No secrets are in the code. No fake/demo data is shown in the UI.

## Project layout

```
main.py                  # entry point: python main.py
app/
  config.py              # defaults mirroring config/app.php; settings.json load/save
  database.py            # SQLite schema (port of database/mailerpro.sql)
  security.py            # PBKDF2 passwords + SMTP credential obfuscation
  auth.py                # register/login/rate limit/admin user management
  services.py            # business logic: campaigns, contacts, lists, templates,
                         #   SMTP servers, SMTP backup, settings, analytics
  personalization.py     # {{token}} rendering (port of PersonalizationService.php)
  csv_import.py          # CSV preview/commit (port of CsvImportService.php)
  smtp_sender.py         # smtplib sender + rotating pool (SmtpProvider/SmtpServerPool)
  queue_worker.py        # background worker thread (port of campaign-worker.php)
  ui/
    theme.py             # web dark/light colours
    helpers.py           # dialogs, treeviews
    app.py               # main window + sidebar (web sidebar order)
    auth_window.py       # login/register window
    pages_campaigns.py   # Dashboard + Campaigns
    pages_audience.py    # Contacts + Contact Lists + Templates
    pages_admin.py       # SMTP Servers + SMTP Backup + Users + Settings + Analytics
tests/smoke_test.py      # headless unittest suite (mock SMTP, no real email)
```
