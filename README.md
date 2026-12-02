# MailerPro Desktop

Exact Python desktop port of the web **Email Blaster (MailerPro / MailX)** app —
PHP 8 + MySQL web app (`email-blaster-web/`, read-only source) rebuilt with
the Python standard library (tkinter, sqlite3, smtplib, csv, threading,
hashlib) plus `tzdata` for IANA timezone support on Windows.

> `public/callx-widget/` from the web zip is **not** part of Email Blaster —
> it is an unrelated softphone widget bundled in the same zip, and it was
> deliberately excluded from this desktop app.

## Run on Windows

Requirements: **Python 3.10+** and `tzdata`.

```bat
cd email-blaster-desktop
python -m pip install -r requirements.txt
python main.py
```

First launch creates `email_blaster.db` (SQLite) next to `main.py` automatically.
Register the first account — it becomes **admin** automatically (same rule as
the web app). After that, registration is closed unless an admin enables it
in Settings; admins create further users from the **Users** page.

## Build a Windows .exe (PyInstaller)

```bat
cd email-blaster-desktop
python -m pip install -r requirements.txt
python -m pip install pyinstaller
python -m pyinstaller --onefile --windowed --name EmailBlaster --collect-data tzdata main.py
```

The exe lands in `dist\EmailBlaster.exe`. Keep it in the project folder (or
move `email_blaster.db` with it) — the database, settings and login session
live next to the exe. `--collect-data tzdata` bundles the timezone database
Windows needs for IANA names such as Asia/Karachi. `--windowed` hides the
console window; drop it for one build if the app ever fails to start and
you need to see the error. First build takes a couple of minutes.

Rebuild after every change with the same command (added `--clean` so no
stale files survive, and `--noconfirm` so it never asks before overwriting),
or just double-click `build-exe.bat` in the project folder:

```bat
python -m PyInstaller --clean --noconfirm --onefile --windowed --name EmailBlaster --collect-data tzdata main.py
```

## Run the tests (no GUI needed)

```bat
python -m unittest tests.smoke_test -v
```

## What is inside

| Area | Desktop implementation |
|---|---|
| Auth | Login / register; first user = admin; PBKDF2-HMAC-SHA256 password hashes; 5 failed logins / 15 min rate limit; inactive/suspended accounts blocked |
| Dashboard | 8 stat cards in 2 rows (web dashboard.php: total / running / completed / draft, then Total Recipients / Submitted / Failed / Bounced) + Delivery overview bar chart + recent campaigns (Name / Status / Recipients / Sent / Created, limit 5) + Quick Actions: New Campaign / Import Contacts / Create Template / Add SMTP Server (admin only) |
| Campaigns | Full CRUD (edit: draft or paused; delete: draft/paused/ended, web rules; bulk delete skips active), workspace with recipient list (searchable), test send (real audience sample for personalisation), prominent green "▶ Start Campaign" button for drafts + "Campaign created — Start now?" offer, web-style Start confirmation (list name, total + eligible counts, SMTP, pace), live progress bar + Total/Submitted/Failed/Pending tiles (polled every 4 s), status-aware lifecycle buttons (only the valid set per status is enabled), Recipient Queue window (pending/processing only, 25/page, first pending row "★ Next up", edit only when paused), Pause / Resume / Cancel / Retry Failed / Restart as Draft (creates a NEW "(Restart)" draft, old run stays in history), attachments (4 MB/file, 7 MB/campaign; PDF, Word, Excel, CSV, TXT, images, ZIP), per-recipient status table + per-recipient override editor (paused campaigns only), Save as Template, Preferred SMTP server picker |
| Contacts | CRUD (email is not editable, web rule; status auto-set from suppression list on create), search + status + list filters, 25/page pagination, CSV import with preview → commit, CSV export incl. `created_at` (formula-injection safe), bulk delete, bulk Add to list |
| Contact Lists | CRUD, add/remove members; double-click a list (or View in Contacts) opens Contacts filtered to that list |
| Templates | CRUD + duplicate, `{{first_name}}` `{{last_name}}` `{{email}}` `{{var1}}`… personalisation preview |
| SMTP Servers | CRUD (admin: global pool; permitted user: own pool only), test connection (failures count toward quarantine, success resets counters), reactivate (quarantine reset), CSV import (5 MB / 5,000 rows, header aliases, encryption normalisation, first bad row fails the whole file, one transaction), provider presets (Gmail / Brevo / SendGrid / Mailgun fill the Host) |
| SMTP Backup | Submit (audit-logged), list (no password material, contributors summary), import CSV — mine (rows become my contributions) or admin (rows attributed to their `giver_email`), my contributions count, reveal password (admin only, audit-logged), add to pool (admin only, global pool), bulk Add selected to pool (max 200, per-item failures), delete (admin only, audit-logged) |
| Users (admin) | User list (newest first, with Joined date), create users, grant/revoke SMTP permission (`can_manage_own_smtp`, web guards: unknown user / admin target / self-change rejected), set status (admin only) |
| Settings | Queue batch size, send delay, max attempts, lock timeout, backoff, CSV max size + max rows, app name, timezone (IANA, validated), open registration |
| Status | Diagnostics page (web status.php): Python version, DB connectivity + table count, storage writability, settings/key files, worker state |
| Analytics | Sent / delivered / failed / bounced / pending counts + per-campaign table, from local data |
| Sending engine | In-process background worker thread (see below) |

## Contact → list flow (fixed 2026-12-02)

This was the reported bug: adding a contact never put it in a list.
The web flow is now replicated exactly:

- **Add Contact** has an "Add to list (optional)" picker, pre-filled with
  the list you are currently viewing, plus "+ Create new list…" (with a
  new-list name field) and Variable 1–10 personalisation fields.
- Adding an **existing** contact with a list chosen does not error — the
  existing contact is added to that list (web `already_exists` behaviour).
  Only a duplicate with no list is rejected.
- **Bulk bar:** select contacts (Ctrl+click) → "Add selected to list…".
- **CSV import:** the preview lets you pick a list (or create a new one)
  and choose whether existing contacts are added to it or ignored;
  existing contacts matched in the file are added to the list too.
- **Lists page:** double-click a list (or "View in Contacts") opens
  Contacts filtered to that list's members; member count updates
  immediately after any add/remove.
- Creating a contact whose email is on the suppression list creates it
  as `unsubscribed` (web rule); editing a contact cannot change its email.

## Campaign start (fixed 2026-12-02)

Shahzad's report: he created a campaign but could not see how to start it.
The web flow (`public/assets/js/campaigns.js` + `CampaignLifecycleService`)
is now cloned exactly:

- **Unmissable Start:** a draft campaign's workspace shows a prominent
  green "▶ Start Campaign" button on its own row, and creating a campaign
  immediately offers "Campaign created — Start now?".
- **Web confirmation before starting:** `Start "<name>" and send only to
  "<list>" (<member_count> contacts)?` plus the eligible-recipient count
  (subscribed, not suppressed), the preferred SMTP server (or the active
  pool with its server count) and the pace (`batch_size` per SMTP every
  `send_interval_seconds`). If the list is missing, no SMTP server is
  active, or nobody is eligible, Start is blocked with the exact reason —
  never silently.
- **Defaults match the web:** send interval **30 s**, batch size **1**
  (per SMTP), both clamped to the web ranges (30–86400 s, 1–200).
  A new campaign starts as **"Untitled Campaign"** with the web's
  default HTML body (`<h1>Hello!</h1><p>Write your email content here.</p>`).
- **SMTP is Automatic — never a required choice:** the campaign dialog's
  server field is "SMTP server (optional — Automatic: all active
  servers)" and its default is "Automatic — use all active servers
  (pool)". Picking nothing stores **no** preferred server, and
  Start / Resume / Retry / test-send then auto-use every active server
  in the pool (round-robin, web pacing). Picking a server only tries it
  first — the pool is still the fallback. The start confirmation and
  the workspace detail line both show
  "Automatic (active SMTP pool — N server(s))" or the preferred label.
- **Pacing, not a burst:** starting snapshots eligible recipients and
  creates one `email_jobs` row each, staggered in waves of
  `active_servers × batch_size`, each wave `send_interval_seconds` after
  the previous (`available_at = now + wave × interval`), with the SMTP
  server assigned round-robin inside each wave. The worker only sends
  jobs whose `available_at` is due, and re-reads the campaign status
  before each send — pausing releases claimed jobs back to `pending`,
  cancelling marks them `cancelled`. On top of the wave staggering, the
  worker reserves a per-(campaign, server) pacing slot
  (`campaign_smtp_pacing`, web `CampaignSmtpPacingRepository::reserve`:
  up to `batch_size` sends per slot, then the slot advances by the
  interval; a stale slot is discarded, so a resumed/retried campaign
  sends one mail immediately instead of catching up in a burst).
- **Progress:** the workspace shows a live progress bar and
  Total / Submitted / Failed / Pending tiles, refreshed every 4 s
  (web polls the same way). The Recipients window is the web's
  Recipient Queue: pending/processing jobs only, 25/page, first pending
  row marked "★ Next up", per-recipient edit only while paused.
- **Lifecycle buttons are status-aware** (web `lifecycleButtonsHtml`):
  draft → Start only; queued/running → Pause + Cancel; paused →
  Resume + Cancel; completed/failed → Restart + Retry Failed;
  cancelled → Restart only. Buttons for other actions are greyed out.
- **Restart = new campaign** (web `restartAsDraft`): it creates a NEW
  draft named `"<name> (Restart)"` preserving subject/bodies/list/SMTP/
  interval/batch — the old run stays in campaign history untouched.
- **Retry:** reopens completed/failed campaigns to `running`; with no
  failed sends it reports "No failed sends to retry."
- **Resume:** clears pacing reservations, re-staggers pending jobs, sets
  the campaign queued; if nothing is outstanding it marks it completed.
- **Submitted vs sent:** a successful send marks the recipient
  `submitted` (web `markSubmitted`), and both `submitted_count` and
  `sent_count` are incremented.

## Sending engine (worker)

The web app sends via `workers/campaign-worker.php` driven by cron. A desktop
app has no cron, so the worker is a daemon thread inside the app that polls
every 2 seconds. Behaviour is otherwise identical to the web queue:

- Each worker batch sends **one campaign's batch** = the campaign's
  `batch_size` (1–200) × the number of active SMTP servers, with
  `queue_send_delay_ms` (default 250 ms) between sends, max **5** attempts,
  exponential backoff `min(2^attempts, 30 min)`, stale `processing` jobs
  reclaimed after **300 s** (all configurable in Settings).
- Starting a campaign snapshots eligible recipients only
  (`subscribed` **and** not in `unsubscribe_list`) into
  `campaign_recipients` + one `email_jobs` row each, status → `queued`.
- Rotating SMTP pool: on a server-level error (connection/auth/timeout/4xx)
  it fails over to the next active server inline; message-level rejections
  do not rotate. **3 consecutive server failures quarantines a server**
  (Reactivate resets it). The pool is own-active-servers-only when the
  user has any (else the global pool), preferred server first, then
  least-recently-used — matching web `ProviderSettingsService`.
- **From / Reply-To (web `SmtpProvider`):** the sent message's From is
  the sending SMTP server's own identity (SMTP accounts reject a
  mismatched From); the campaign sender is Reply-To when it differs.
- Job claiming is one atomic UPDATE (web `EmailJobRepository` claim),
  so two workers can never send the same job twice.
- Personalisation `{{token}}` is substituted per recipient; missing tokens
  render empty. Attachments are sent with the message.
- Cancelled campaigns keep not-yet-sent recipients as `pending` (never a
  fake `failed`) — the web app's deliberate decision. A campaign with all
  recipients failed ends as `failed`; otherwise `completed`.

## 100% clone audit (2026-12-02)

Every web feature, read from the web source (`email-blaster-web/`:
`public/`, `app/`, `config/`, `database/mailerpro.sql`, `workers/`,
`README.md`), compared with the desktop before and after this audit.

| Web feature | Desktop before | Desktop after |
|---|---|---|
| Auth: login, register (first user admin, closed after) | Same | Same; `register` now checks closed-registration before validation, name ≤150, email ≤190, duplicate message matches web |
| Auth: login rate limit 5 failed / 15 min per email+IP | Email-only, substring JSON match | Email-only (no IP on desktop — single local user); 5/15 min kept |
| Auth: logout audits `logout` | App just closed | `auth.logout()` audits `logout` before closing |
| Auth: `login_blocked` audit for inactive account | No audit | Audited with status |
| Auth: `password_hash` never in returned user dicts | Present in dicts | Stripped via `_public_user` everywhere (`authenticate`/`register`/`get_user`/`list_users`/`create_user_by_admin`) |
| Auth: session revalidated on every request | Never revalidated | `App.show_page` reloads the user row; suspended/inactive user is signed out immediately |
| Auth: admin-only user management | `set_user_status` had no admin check | Admin check added; `create_user_by_admin` verifies the caller is admin |
| Users: `set-smtp-permission` guards (404 / admin target / self) | No guards, no return value | All three guards + `(ok, message)` return; UI shows the message |
| Users list: newest first, Joined date | Oldest first, no Joined column | `ORDER BY created_at DESC`, Joined column added |
| Dashboard: 8 cards (2 rows of 4) | Only first row of 4 | Second row added: Total Recipients / Submitted / Failed / Bounced |
| Dashboard: recent campaigns limit 5, `ORDER BY created_at`, Name/Status/Recipients/Sent/Created | Limit 10, `updated_at`, ID/Failed/Total/Updated columns | Limit 5, `created_at`, web columns |
| Dashboard: quick actions New Campaign / Import Contacts / Create Template / Add SMTP Server (admin) | Campaign Workspace / Manage Contacts / Email Templates | Web actions, admin-only SMTP button |
| Analytics page | Local-data analytics (extra over web) | Kept — web analytics is a placeholder ("Analytics arrive in Phase 8"), sidebar entry commented out in web |
| Campaigns: Start button + confirmation | Small "Start" among 13 buttons, no confirmation | Prominent green "▶ Start Campaign" + "Start now?" offer after create + web confirmation (list name, total + eligible counts, SMTP, pace) |
| Campaigns: delivery defaults interval 30, batch 1 | UI default batch 25 | Defaults 30 / 1, clamped 30–86400 / 1–200, invalid → web message |
| Campaigns: start pacing (waves, round-robin SMTP, `available_at`) | Jobs all due at once | Exact web staggering (see "Campaign start" above) |
| Campaigns: progress panel (pct, tiles, 4 s poll) | None | Progress bar + tiles, 4 s poll while queued/running |
| Campaigns: recipient queue (pending only, 25/page, "Next up", paused-only edit) | All recipients, no pagination, no "Next up" | Web pending queue implemented |
| Campaigns: lifecycle buttons per status | All buttons always enabled | Only the valid set enabled per status |
| Campaigns: restart creates NEW "(Restart)" draft | Reverted same campaign to draft, deleted recipients/jobs | NEW draft, old run untouched |
| Campaigns: resume clears pacing + reschedules | Set queued only | Clears reservations, reschedules pending, completes if finished |
| Campaigns: retry reopens to `running`, 0-failed message | Reopened to `queued`, no message | Web behaviour |
| Campaigns: cancel only queued/running/paused | Also allowed other states | Web rule |
| Campaigns: pause only queued/running | Had a "finished → completed" shortcut | Removed; web pause only |
| Campaigns: success marks recipient `submitted`, counts both `submitted_count` + `sent_count` | Marked `sent`, only `sent_count` | Web behaviour |
| Campaigns: worker re-reads status per send, releases claimed jobs on pause/cancel | Sent regardless | Release to `pending` (pause) / `cancelled` (cancel) |
| Campaigns: worker batch = campaign batch × server count | Global `queue_batch_size` | Web formula; early exit with note if no active SMTP |
| Campaigns: campaign never ends as `failed` from worker | Could set `failed` | Always `completed` (web `markCompletedIfFinished`) |
| Campaigns: attachments 4 MB/file, 7 MB/campaign | Same | Same |
| Campaigns: scheduled status | Stored, no scheduler UI | Stored, no scheduler UI (starts immediately) — documented |
| Campaigns: tabs + autosave (10 unsaved localStorage tabs) | Not implemented | Not implemented — one campaign at a time via Save dialog; test-send uses the saved campaign |
| Contacts: create with list picker + new list, var1–10, suppressed → unsubscribed | Same | Same |
| Contacts: edit (email not editable), delete/bulk, search/status/list filters, 25/page | Same | Same |
| Contacts: CSV import preview/commit (ignore-existing, suppressed tile, error rows) | Same (error-report download not cloned — preview lists invalid/duplicate rows on screen) | Same |
| Contacts: CSV export incl. `created_at` | Same | Same |
| Contact Lists: CRUD, add/remove members, click list → filtered contacts | Same | Same |
| Templates: CRUD + duplicate, tokens, HTML preview | Same; preview opens rendered HTML in browser | Same |
| SMTP Servers: CRUD, test, reactivate, CSV import, provider presets | Same | Same |
| SMTP Servers: bounce IMAP fields | Not in UI | Not in UI — web form does not expose them either (backend columns only) |
| SMTP Servers: pool scope own-only-else-global, preferred first, LRU | Global OR own combined, id order | Web scope + ordering |
| SMTP Servers: per-server pacing slots (`campaign_smtp_pacing`) | No pacing slots | Implemented in round 3 (see below) — `reserve_pacing()` in `queue_worker.py`, one row per (campaign, server) |
| SMTP Backup: submit/list/import/import-mine/my count/reveal (admin, audited)/add-to-pool/bulk | Same | Same |
| Settings: queue batch/delay/max attempts/backoff, app name, registration flag | Same | Same + `csv_max_size_bytes` and timezone (IANA, validated) |
| Settings: `csv_max_size_bytes`/timezone/debug/session | No UI | CSV size + timezone added; debug/session are web-server concepts, config-only |
| Status page (Python/PHP version, DB + table count, storage, settings/key) | None | New Status page in sidebar |
| Workers: campaign-worker (one batch/campaign/run), retry-worker (stale-lock reaper 5 min), daemon variant | In-process thread, 2 s poll | Same thread; stale-lock reclaim 300 s kept; daemon variant not needed (thread is the daemon) |
| API endpoints under `public/api/` | — | Every endpoint maps to a `services.py`/`auth.py` function of the same name and rules; HTTP-only concerns (sessions, CSRF, JSON) have no desktop equivalent |

### Audit round 2 (2026-12-02) — contacts / templates / SMTP / backup / queue

Second pass over the two remaining audit reports (contacts-lists-templates-SMTP-backup and campaigns-queue-workers-attachments).

| Web feature | Desktop before | Desktop after |
|---|---|---|
| `From` = SMTP server identity, campaign sender as Reply-To | From was the campaign sender, no Reply-To | Per-server From + Reply-To when different |
| Cancel cancels pending jobs only; in-flight jobs finish | Cancelled pending AND processing jobs (message then lied) | Pending only; "in flight will still complete" is now true |
| Job claiming atomic (one UPDATE) | SELECT then per-job UPDATE (double-claim race) | Single atomic UPDATE … WHERE id IN (SELECT … LIMIT n) |
| Permanent failure = pool connected (server id set) | Text classifier (`_is_transient`) | Server-id rule, exactly like web QueueService |
| SMTP list scope: admin → global only; permitted user → own only; others 403 | Non-admin saw global + own combined | Web scope; list rows never include password material |
| SMTP create/update/delete/reactivate audited | No audit | `smtp_server_created/updated/deleted/reactivated` |
| SMTP validation lengths (label ≤150, host ≤255 no spaces, username ≤255, from_email ≤190, from_name ≤150, password ≤10000) | Only presence/format checks | All length checks |
| SMTP test connection records outcome | Returned bool only | Failure counts toward quarantine (3 = quarantined); success resets counters while active |
| SMTP CSV import: 5 MB / 5,000 rows, header aliases, encryption normalisation, first bad row fails whole file, one transaction, per-server audit | CSV only, per-row skip, no limits/aliases/transaction/audit, port optional | Web rules (CSV only — no stdlib XLSX reader) |
| SMTP backup list: no password material, contributors aggregation, added-with-gone-server reads as available | `SELECT *` incl. `encrypted_password`, no aggregation | Stripped + `backup_contributors()` + status normalisation |
| SMTP backup submit: audit + count | No audit | `smtp_backup_contributed` audited |
| SMTP backup admin import (giver_email attributed, contributor resolved by email) | No equivalent | Implemented; missing/invalid `giver_email` fails the file |
| SMTP backup import-mine | Partial (no audit/validation) | Full shared file rules + `smtp_backup_imported_by_contributor` audit |
| SMTP backup add-to-pool: admin-only, global pool server | Non-admins allowed, private-pool server | Admin-only, global pool, added-with-NULL-server edge handled, audited |
| SMTP backup bulk add: max 200, per-item failures | No cap, (added, skipped) only | Max 200, returns (added, skipped, failures[]) |
| SMTP backup delete: admin-only + audit | Contributor could delete, no audit | Admin-only, `smtp_backup_deleted` audited |
| My contributions endpoint | No dedicated function | `my_contributions()` added |
| Contact create: status not a create field; consent_source/timestamp set | Caller status honoured; consent NULL | Always subscribed unless suppressed; `consent_source='manual_entry'` + timestamp |
| Contact custom_data: scalars coerced to strings | Non-str values rejected | Web coercion |
| Contact edit: suppression row has reason; "No changes were made." | No reason; always "Contact updated." | Reason `Marked <status> via contact edit`, source `manual`; no-change message |
| Bulk contact delete: 1–500 ids, validated, one DELETE | Loop, no cap/validation | Web rules |
| Contact list/export: invalid status ignored; export streams all rows | Invalid status → 0 rows; export capped at 100,000 | Web rules |
| Contact lists: name ≤190, description ≤500, duplicate rejected (DB UNIQUE too) | No limits, no dup check, no DB UNIQUE | All enforced + `CREATE UNIQUE INDEX` in `init_db` |
| Templates: name ≤190, html_body required, duplicate rejected (DB UNIQUE too), list `ORDER BY updated_at DESC` | No limits, no html check, no dup check, `created_at` order | All enforced |
| Template duplicate: `"<name> (Copy)"`, `" (Copy) 2"…` until unique | `"<name> (copy)"`, no uniqueness loop | Web naming + loop |
| Template load in campaign dialog | Applied only if body blank | Replaces subject/body with confirm when the campaign has content |
| Save as Template | Used campaign name silently | Prompts for the template name (web `window.prompt`) |
| CSV import: var columns canonicalised to `variableN` | `var1`/`var_1` kept verbatim, so `{{variable1}}` rendered empty | Canonicalised; `{{variable1}}` now renders |
| CSV import: blank rows skipped (not counted, not invalid) | Blank rows counted as invalid | Web rule |
| CSV import commit: `consent_source='csv_import'`, names truncated to 100, audit `contacts_csv_imported`, new-list creation inside commit | Consent NULL, no audit, UI created the list | Web rules; `sample_valid` (first 10) shown in preview + error-report `.csv` download added |
| Campaign delete: refused while an email is in flight | No processing check | Processing-job check with web message |
| Campaign bulk delete: max 1000 ids | No cap | Capped at 1000 |
| Recipient override update audited | No audit | `campaign_recipient_content_updated` |
| Attachments: MIME detected from content (finfo), no draft-only gate, relative storage path, list returns only id/filename/mime/size/created | Extension-only check, draft-only gate, absolute path, full rows | Magic-byte sniffing (PDF/PNG/JPEG/GIF/ZIP/OLE + text detection), any-status upload, relative path, web list shape |
| Test-send sample: campaign-recipient snapshot first, then contact, then first eligible; test vars filtered to `variable1–10` | Contact first, fallback "Test User", unfiltered vars | Web priority + filtering |

### Audit round 3 (2026-12-02) — campaign workflow + auto-pick SMTP

Third pass, campaign-only: the web campaign code read line by line
(`public/campaigns.php`, `public/assets/js/campaigns.js`,
`campaign-history.js`, `CampaignController.php`,
`CampaignLifecycleController.php`, `AttachmentController.php`,
`CampaignService.php`, `CampaignLifecycleService.php`,
`CampaignRecipientOverrideService.php`, `QueueService.php`,
`SmtpProvider.php`, `SmtpServerPool.php`, `CampaignRepository.php`,
`CampaignRecipientRepository.php`, `EmailJobRepository.php`,
`CampaignSmtpPacingRepository.php`, `workers/campaign-worker.php`,
`retry-worker.php`, `campaign-worker-daemon.php`,
`public/api/campaigns/*.php`) against desktop `services.py`,
`queue_worker.py`, `smtp_sender.py`, `pages_campaigns.py`.
Shahzad's own UI update (commit `6f6e3f5`, on top of `f02a3d40`) was
pulled first and preserved: light palette retuned to accent `#087f6c`
/ bg `#f3f4f6` / text `#111827`, brighter sidebar text, responsive
`FormDialog` (640 px min, label wraplength), darker Dashboard colours.

| Web behaviour | Desktop before | Desktop after |
|---|---|---|
| SMTP auto-pick: create/edit default is `Automatic (active SMTP pool)`, `smtp_server_id: null`; no path requires a preferred server | Dialog forced a choice — first option "(pool default)", server shown as host, no SMTP line in workspace detail | Field renamed "SMTP server (optional — Automatic: all active servers)", default "Automatic — use all active servers (pool)", options show `Label — from_email`; Automatic stores NULL; start confirmation + workspace detail show "Automatic (active SMTP pool — N server(s))"; a stored preference for a deactivated server falls back to Automatic |
| Per-server pacing slots (`campaign_smtp_pacing` + `pacing_reserved`) | Table + column existed, no code used them; resume/retry could burst | `reserve_pacing()` mirrors web `CampaignSmtpPacingRepository::reserve` (clamp interval 30–86400, batch 1–200; stale slot resets; full slot defers to slot time); worker reserves before each send, deferred jobs return to `pending` with `pacing_reserved=1` (not counted sent/failed); retry clears `pacing_reserved`; a quarantined server mid-batch reschedules remaining pending jobs over the smaller pool |
| Error classification (web `SmtpServerPool::isServerLevelError`) | Bare `550`–`554`, `5.7.1`, `relay denied` treated as recipient faults | Those are server-level in web (incl. Gmail daily-limit 550 and `relay access denied` → rotate + quarantine); recipient markers are the web list (`user unknown`, `mailbox unavailable`, `5.1.1`, …); code regex kept after the recipient check |
| SMTP timeout | 15 s | 20 s (web) |
| From display name | Server `from_name` only | Campaign `sender_name` when set, else server `from_name` |
| `provider_message_id` | Always NULL on success | Real `Message-ID` (`make_msgid`, server host domain) stored on the recipient |
| `delivery_failures` counter | Incremented on failure | Never incremented (web never does) |
| Success path `attempts` | Incremented | Left untouched (web `markSubmitted`); only the failure path increments |
| Plain-text / subject / HTML overrides | `or` fallback (empty override re-applied campaign body) | Explicit `is not None` (web `??`) |
| `delivery_rate` | `delivered / total_recipients`, `0.0` when empty | `delivered / submitted × 100`, `null` when submitted is 0 (web `summaryForUser`) |
| `submitted_count` recompute | Excluded `delivered` recipients | Includes them — web's counter is cumulative at accept time and is never decremented on delivery |
| Campaign stats endpoint | Recipient counts only | + job counts, submitted/sent/failed/delivered/bounced, started/completed |
| Delete campaign | Check-then-delete (race with worker claim) | One atomic `DELETE … AND NOT EXISTS (processing job)` |
| Bulk delete | No dedupe | Ids deduped preserving order; still capped at 1000 |
| Recipient override edit | No `processing` check, no prefill helper | Blocked while the job is `processing` (web message); new `recipient_for_edit()` returns override-or-campaign subject/body/plain for the editor |
| Pending queue | Included recipients whose job was already sent; searched name too; ordered by recipient id; no override flags | Only `cr.status='pending'` with a pending/processing job; email-only search; ordered by job id; `has_subject_override` / `has_html_body_override` / `has_plain_text_body_override` flags |
| Retry failed | Message "reset to pending", pacing slot kept | Message "N failed send(s) queued for retry.", `pacing_reserved` cleared |
| Resume a finished campaign | Audited both `campaign_resumed` and `campaign_resumed_completed` | Only `campaign_resumed_completed` (web) |
| Test-send sample | Invented "Test User" when no sample; tier-3 sample was first eligible by id; `name` in allowed vars | Empty first/last name when no sample (web); tier-3 ordered by custom-data, then name, then id; `name` removed from allowed test variables |
| Campaign edit validation order | Status gate first | Delivery validation (interval/batch/SMTP) first, then the draft/paused gate (web `CampaignService::update`) |
| Delivery-settings errors | One combined "Choose an active SMTP server and valid sending pace." | Split messages (pace vs SMTP) so it never implies a server is required |
| Campaign list | All rows, no pagination | Optional pagination (page/per_page, default all) + `list_campaigns_count()`; UI: 25/page with Prev/Next, Created column, empty-state placeholder |
| Dashboard recent campaigns | No Failed column, no click-through | Failed column added; double-click opens the campaign workspace |
| Recipient queue editor | Prefill from override-or-blank; button only | Prefill via `recipient_for_edit()` (override else campaign content); double-click a row also opens the editor; progress polls while `paused` too |
| Attachments window | Raw byte sizes, no total, no empty state | Sizes in KB, "Total: X KB of 7 MB" label, empty-state text |
| Create-campaign defaults | Blank name/body | `Untitled Campaign` + web default HTML body |
| List picker | Name only | `Name (N contacts)` with member counts |
| Worker id | Set in `__init__` from the main-thread ident | Set in `run()` from the worker thread ident (two workers no longer share an id) |
| Unique index `(campaign_id, contact_id)` on `campaign_recipients` | None | Added in `init_db` (web `uq_campaign_contact`; tolerates pre-existing duplicates) |
| Tests | 44 | **57** — new `CampaignRound3Test`: auto-pick (2 servers, both used, Message-IDs stored), pacing-reserve unit test, pause→resume sends the rest, cancel, retry (incl. pacing cleared), start blocked with exact reasons (no list / no SMTP / no eligible), test-send empty fallback, delivery_rate, stats job counts, delete-many dedupe, recipient-edit processing block, pending-queue filter, list pagination; plus a regression test for the `start_preview` crash on a campaign with a preferred server (desktop has no `is_active` column — active servers use `status='active'`) |

### Fix 2026-12-02 — dead-tap lifecycle buttons

Shahzad tapped Pause and nothing happened at all: the workspace greyed out every lifecycle button that did not fit the campaign's current status, and a disabled ttk button swallows the click with zero feedback (a draft campaign shows Pause greyed out). All lifecycle buttons are now always clickable; the service validates the status and pops the exact reason instead — e.g. tapping Pause on a draft says "Cannot pause — this campaign is DRAFT. Pause only works while a campaign is queued or running. Start a draft first, then pause it." Resume / Cancel / Retry report their status the same way. No behaviour changed for valid clicks.

### Fix 2026-12-02 — server delete + every delete/edit reports its result

Shahzad reported SMTP servers would not delete, and asked that form data be deletable/editable everywhere. Root cause: the server delete returned a bare bool that the UI ignored — a refused delete (wrong owner / not found) looked exactly like a successful one, the row just stayed there with no message at all. The same silent pattern existed on delete list, delete template, delete attachment and delete backup. Now every delete shows a success or error popup: server delete returns `(ok, message)`, and on success it also clears the deleted server out of campaigns (preferred server → Automatic), jobs, recipients and pacing slots, so nothing keeps pointing at a server that no longer exists. Edit already existed on every form (contacts, lists, templates, SMTP servers, campaigns, recipient overrides, users' status/permission); the web app itself has no edit for SMTP backups or users, so none was added there.

### Fix 2026-12-02 — 24-hour login session + no sender email on campaigns

- **Login form no longer appears on every launch.** A successful login now creates a 24-hour session: a random token whose SHA-256 hash is stored in a new `user_sessions` table, with the token value in the gitignored `.session.json` file next to the database (no password is ever written there). Relaunching within 24 hours goes straight into the app. An expired, tampered or destroyed session — or a suspended/inactive account — falls back to the login form. Log out (sidebar) destroys the session, so the next launch asks to sign in again.
- **Campaigns no longer ask for a sender email.** The form field is gone (this is a deliberate deviation from the web form, at Shahzad's request): the mail always goes out from the SMTP server's own identity — the sending server's `from_email`, with the campaign's sender name as the display name and no Reply-To. The workspace detail line now shows that server identity instead of an empty sender address, and Test Send prefills the signed-in user's own email. Old stored sender emails are cleared on edit.

### Round 4 (2026-12-02) — CRUD everywhere

Shahzad repeated that SMTP server delete/edit must work and that CRUD must apply wherever there is a form or table data. First the SMTP claim was **verified at UI level, not just service level**: a headless Tk test (xvfb) builds the real `SmtpServersPage` with a stubbed confirm/info, selects a row and calls the real `delete_server` / `edit_server` handlers — delete removes the DB row and pops "SMTP server 'S1' deleted.", edit updates label/host/port/encryption/username/from, a blank password keeps the old one, a new password replaces it, and with nothing selected a "Select a server first." warning appears. **Result: delete/edit already worked on head `494f7242`** — the earlier silent failure was fixed in `b2422362`; if it still fails on his PC he is most likely running an older build and needs `git pull`. That UI test is now part of the suite (`SmtpServersPageUiTest`, skipped without a display).

Full audit — what existed before this round, and what was added:

| Page / table | Before | After |
|---|---|---|
| SMTP Servers | Add, Edit, Delete, Test, Reactivate, Import CSV | Same — verified working at UI level (see above) |
| SMTP Backup | Submit, Delete, Add to pool, Reveal, Import CSV | **+ Edit** (new `update_smtp_backup`: admin edits any, contributor edits own only; blank password keeps current; contributor never changes; editing an already-added backup notes the pool server is unchanged) |
| Users (admin) | Create, Toggle SMTP permission, Set status | **+ Edit** (new `update_user_by_admin`: name/email/role; duplicate email refused; demoting the last admin refused; promotion to admin grants SMTP access) **+ Delete** (new `delete_user_by_admin`: never yourself, never the last admin, non-admins refused; removes the user's own SMTP servers with reference clearing and revokes their login sessions) |
| Contacts | Add, Edit, bulk Delete, Import, Export, Add-to-list | Same + stale-selection warning in Edit |
| Contact Lists / members | Create, Edit, Delete, Add members, Remove member | Same + Remove member now pops success/error (was a silent no-op) |
| Templates | Create, Edit, Delete, Duplicate, Preview | Same |
| Campaigns | Create, Edit, Delete, lifecycle, recipients, attachments | Same + **Clear override** button in the Recipient Queue (deletes a per-recipient override so the email falls back to campaign content; same paused + pending guards as the editor) |
| Attachments | Add, Delete | Same — no Edit (files cannot be edited) |
| Settings | Edit (form) | Same — no Delete needed |
| Dashboard / Analytics / Status | Read-only | Same by nature — no CRUD invented |

Also fixed in this round: UsersPage Set status now pops success/error (its bool return was ignored). No click in the app may silently do nothing anymore: every create/edit/delete handler shows a success or error popup, and every no-selection click warns "Select X first."

Tests: **80** (was 66) — new `SmtpServersPageUiTest` (4 UI-level SMTP tests) and `CrudRound4Test` (10: backup edit ×4, user edit ×2, user delete ×2, clear-override, remove-member).

### Genuinely not clonable on desktop (and why)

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
| Light theme (Shahzad's UI updates, commits `960917f` then `6f6e3f5`) | Kept — never revert; current palette accent `#087f6c`, bg `#f3f4f6`, text `#111827` |
| Contacts pagination (25/page, web) | Implemented (25/page, Prev/Next, total count) |
| Campaign tabs / autosave (web workspace keeps several unsaved tabs) | Not implemented — desktop edits one campaign at a time via a Save dialog; test-send uses the saved campaign, not unsaved editor text |
| Test-send on an unsaved draft (web sends from the form, campaign optional) | Desktop test-send uses the saved campaign only — save the campaign first, then Test Send |
| Campaign recipient override (paused campaign, pending recipient) | Implemented (Edit recipient email in the Recipients window) |
| XLSX import (web accepts .xlsx via PhpSpreadsheet) | CSV only — stdlib-only desktop has no spreadsheet reader |
| Template / Campaign HTML preview (web sandboxed iframe) | Implemented — personalised HTML opens rendered in your default browser ("Open rendered HTML preview in browser" / "Preview HTML"); tkinter itself cannot render HTML, so the browser is the renderer |
| SMTP password storage (web AES-256-GCM) | XOR obfuscation with gitignored `.smtp_key` — stdlib has no AES; documented in Security notes |
| Per-server pacing slots (`campaign_smtp_pacing` table) | Implemented in round 3 — `reserve_pacing()` in `queue_worker.py`, one row per (campaign, server); `available_at` wave staggering kept alongside it, exactly like web (waves + slots, not either/or) |
| CSV error-report download in import preview | Preview already lists invalid/duplicate rows on screen; no file download |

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
    pages_admin.py       # SMTP Servers + SMTP Backup + Users + Settings + Analytics + Status
tests/smoke_test.py      # headless unittest suite (mock SMTP, no real email)
```

### Fix 2026-12-02 — hidden button rows (layout bug) + Analytics crash

Shahzad's screenshot showed the SMTP Servers page with NO Edit/Delete buttons at all — and he was right. Root cause: a Tk packer trap. `make_tree` packs the table with `expand=True`, which takes all remaining window space, so every button bar and workspace packed *after* a table collapsed to 1 px tall and became invisible. That hid the Edit/Test/Reactivate/Delete row on SMTP Servers, Backup and Users, the Edit row on Contacts/Lists/Templates, the whole Campaign workspace (Start/Pause/Resume/Cancel/…), the recipient-queue and attachment buttons, the import-preview controls, and the Dashboard Quick Actions. The fix: every button bar and workspace is now packed (side bottom) *before* its table, so it stays visible at the bottom while the table fills the rest; `make_tree` also gained a horizontal scrollbar (wide tables used to cut off columns with no way to scroll). The 13 campaign-workspace buttons were also split into two rows — in one row the last four overflowed the window and collapsed. A permanent `PageLayoutTest` now opens every page and fails if any button or workspace is shorter than 20 px. Found while testing this: the Analytics page crashed on open (`ambiguous column name: status` — both joined tables have one); fixed by qualifying it as `cr.status`. Tests: 82.

### Fix 2026-12-02 — campaign progress now shows on top, web-style

Shahzad reported the progress bar did not show properly when a campaign starts, and asked to copy the web. Web `campaigns.js` renders a "Sending Progress" panel for started campaigns: status badge, full-width bar with pct = (submitted + failed) / total, and Total / Submitted / Failed / Pending tiles, refreshed every 4 s. The desktop had the same numbers but buried as one small label + a 400 px bar under the detail text (and until the layout fix it was invisible entirely). Now the workspace opens with the progress panel at the TOP: "Sending Progress" + status, full-width bar, the four tiles, and a "% complete" line; drafts show "Not started yet" there instead. Finished campaigns show their real pct (before, they always showed 100%). Polling every 4 s while queued/running/paused is unchanged. Tests: 83 (new CampaignProgressTest drives a real start + worker send and asserts the bar moves 0 → 33% with tiles Total 3 / Submitted 1 / Pending 2).

### Fix 2026-12-02 — progress is now realtime, per mail sent

Shahzad reported the progress shows but not in realtime — mails that are sent should show at the moment they are sent. Root cause: the worker only fired its UI event once, after a whole wave finished (`run()` called `on_event` after `run_once()` returned), so with several mails per wave the bar jumped in chunks instead of moving per mail. Now the worker fires the event after EVERY mail is sent or fails (`QueueWorker._emit()`, right after the counts are committed), and the App refreshes the workspace on the main thread at once — the bar and the Submitted/Failed tiles move the moment each mail goes out. The end-of-pass event and the 4 s poll stay as a safety net. Tests: 85 (new: one event per mail in a 3-mail wave; `WorkerEventRefreshTest` proves the App refreshes the workspace when the event fires).

### Fix 2026-12-02 — "Now Sending" strip: running campaign stats without auto-select

Shahzad asked for the running campaign's stats to show without auto-selecting it. The workspace progress panel only appears for the campaign you click, so a running campaign was invisible unless you selected it. Now the Campaigns page has a slim "▶ Now Sending — <name>" strip above the list: status, progress bar and "X sent · Y failed · Z pending · P%" — updated on every worker event and every 4 s poll, like the workspace. It never touches `selected_id` or the tree selection: you can look at any other campaign (or none) while one runs. An "Open" button on the strip opens the running campaign in the workspace — only on your own click, never automatically. When nothing is sending, the strip hides itself. Tests: 87 (new: strip shows live stats with no selection after a real send; strip hides when the campaign completes).

### Fix 2026-12-02 — Select All + bulk delete for campaigns

Shahzad asked for multiple delete with Select All. The list already supported multi-select (Ctrl+click / Shift+click) and "Delete selected" (web rule: active/in-flight campaigns are skipped), but there was no way to select everything at once. Now the workspace buttons have "Select All" right next to "Delete selected": one click selects every campaign on the page, then "Delete selected" asks once and deletes them all (running ones are still skipped, with the result popup saying how many were deleted and how many skipped). Tests: 89 (new: Select All + Delete selected removes 2 drafts; a running campaign is skipped while the other is deleted).

### Fix 2026-12-02 — sidebar: no section headings, no border on the selected item

From Shahzad's screenshot: the selected sidebar item (Dashboard) had a dashed border around it, and the menu carried section headings (OVERVIEW, CAMPAIGNS, AUDIENCE, CONTENT, INSIGHTS, ADMINISTRATION, SYSTEM). The border was the theme's keyboard-focus ring — a clicked ttk button takes focus and the theme draws a dotted rectangle. All sidebar buttons (nav + Log out) now use `takefocus=0`, so clicking one never gives it focus and the border can never appear; the active page is still shown in bold accent colour. The heading labels are removed entirely; the pages stay in the same web order with a small gap between the old groups instead. Tests: 92 (new SidebarTest: no heading text in the sidebar, all pages still listed in web order, sidebar buttons take no focus).

### Fix 2026-12-02 — modern scrollbars across the whole app

Shahzad's screenshot showed the scrollbars as thin lines with arrow buttons at the ends — dated and hard to grab. Every scrollbar in the app is a ttk scrollbar (all tables via `make_tree`, long forms via FormDialog), so the fix is one global style in `style_for`: 18 px wide, flat thumb with no grip lines, no arrow buttons, light track; hover darkens the thumb, pressing it uses the purple accent. One Tk quirk found while testing: in the clam theme the bar's rendered width follows `arrowsize`, so `arrowsize=0` collapses the whole bar to 1 px — the arrows had to be removed from the scrollbar layout itself, with width and arrowsize both set to 18. Tests: 94 (new ModernScrollbarTest: style values, no arrows in the layout, rendered bar 18 px wide).

### Fix 2026-12-02 — Dashboard fits one screen, no scroll on the right

Shahzad asked for the content to fit one screen with no scroll on the right. Measured: the Dashboard needed 923 px in an 800 px window (123 px too tall), so the bottom was cut off and the recent table showed a scrollbar. Three causes found: (1) the header's "+ New Campaign" button was packed after the title labels, so it sat below them instead of beside them (+43 px); (2) the recent table asked for its default 10 rows even though it never shows more than 5 (+130 px); (3) generous paddings and a 230 px chart. Fixed: button packed before the labels, table height set to 5 rows, tighter paddings/fonts, chart 150 px, and the table column given more width than the chart so its columns fit without a horizontal scrollbar. The page now needs 622 px. Plus, scrollbars everywhere now hide themselves when the content fits and reappear the moment it overflows (`_auto_scrollbar` in helpers, used by `make_tree` and FormDialog) — a table that fits shows no scrollbar at all. Tests: 98 (new ModernScrollbarTest auto-hide + DashboardFitTest: page fits 800 px, no table scrollbar with 0 or 5 campaigns).

### Fix 2026-12-02 — English only, no Urdu anywhere in the project

Shahzad asked for nothing in Urdu anywhere — no notification or anything — everything in English. A full scan of the project found exactly one Roman Urdu string: the popup after creating a campaign told the user, in Roman Urdu, to press Start Campaign in the workspace when ready to send. It now says "When you're ready to send it, press ▶ Start Campaign in the workspace." No Urdu-script (or Hindi) characters exist anywhere in the code or docs. A permanent `NoUrduTextTest` now scans the app code and README on every test run and fails if any Urdu-script character or Roman Urdu word ever comes back. Tests: 99.

### Merge 2026-12-02 — Shahzad's UI styling (settings + campaigns)

Shahzad's own commit `0ce88c8c` ("Enhance UI styling and layout for settings and campaigns pages") merged in: coloured action buttons on campaigns (purple/blue/teal/green/orange/red/grey per action), a modern progress bar style, a bordered workspace frame, restyled Settings page (bigger title, wider entries, Settings entry style). None of my work was reverted — dashboard fit, auto-hide scrollbars, Select All, English popup and the NoUrdu test all still in place, verified by the full suite (99/99) after the merge.

### Fix 2026-12-02 — Admin approval for new accounts

New accounts no longer sign straight in: a self-registered account is created `pending` and cannot log in ("Your account is pending admin approval") until an admin approves it from the Users page (new green Approve button; approving a non-pending account is refused with the reason). The first account is still admin and active, so there is always someone who can approve, and accounts an admin creates directly from the Users page are active immediately. Self-registration still needs the "Allow registration" setting on; the login window tells a pending user to wait instead of signing them in. Old databases are migrated on launch: `init_db` rebuilds the users table once to add `pending` to the status check, keeping every row. Tests: 105 (new UserApprovalTest + UsersPageApproveTest, incl. the old-database migration).

### Fix 2026-12-02 — .exe-ready paths (PyInstaller)

Building a onefile .exe unpacks the app to a temp dir that is deleted on exit — with the old paths the database would have been created in that temp dir, so every launch would start empty. `config.py` now uses the .exe's own folder as the base dir when frozen (`sys.frozen`), so `email_blaster.db`, `settings.json`, the login session, the SMTP key and attachments all live next to the .exe. The README now has the build commands (`--onefile --windowed --name EmailBlaster --collect-data tzdata`). Tests: 106 (new FrozenPathsTest proves the frozen base dir in a subprocess).

### Fix 2026-12-02 — Template rotation (random)

Campaigns can now rotate randomly through templates, the same way the SMTP pool rotates servers: open a campaign's workspace and use the new **Rotate templates…** button to tick any of your templates (5, for example) — every mail sent then randomly uses one of them, subject and body both, personalised per recipient as usual. No templates ticked means the campaign uses its own body, exactly as before; a recipient's own override still wins over the template. The pool can only be changed while the campaign is a draft or paused, and deleting a template or a campaign clears it from the pool. The workspace detail line shows the rotating templates. Tests: 112 (new TemplateRotationTest + CampaignTemplateRotationUiTest).

### Fix 2026-12-02 — Attachments window (and Recipients) would not open

The Attachments window crashed the moment it opened, so clicking Attachments (or Recipients) did nothing at all — in the windowed exe there is no console to show the error. Root cause: the window's `reload()` ran before its table was created (`NameError: cannot access free variable 'tree'`), left over from the earlier button-bar layout fix that moved the bars before the table. Both windows now load their tables first, then fill them. Tests: 114 (new WorkspaceWindowsTest opens both windows and drives a real PDF through Add file).

### Merge 2026-12-02 — Shahzad's login window redesign

Shahzad's own commit `a0a49d4c` ("Refactor login window layout and enhance styling") merged in: fullscreen login window (Escape exits), decorative light-blue canvas background, brand header, centred white card with Sign in / Create account toggle. Note: his push dropped the Dashboard Quick Actions row (New Campaign / Import Contacts / Create Template / Add SMTP Server) — not mentioned in his commit message, and the buttons have no replacement, so they were kept; if the removal was deliberate, say so and they will go.
