# Email Blaster License Server

License backend for the Email Blaster desktop app. Plain PHP + MySQL,
built to run on XAMPP. The server is the source of truth: it issues
keys, binds them to machines, and reports the expiry date. The desktop
app asks the server on launch and caches the answer for offline use.

## Files

- `database.sql` — schema: `licenses`, `activations` and `admin_users` tables
- `config.example.php` — copy to `config.php` and fill in
- `includes/db.php`, `includes/helpers.php` — shared code
- `api/activate.php` — first activation of a key on a machine
- `api/check.php` — license + expiry + machine check
- `api/deactivate.php` — free one machine slot
- `admin/` — panel to create keys, extend, revoke, remove machines.
  The first visit shows a one-time setup form: whoever completes
  it first becomes the admin, and the form never appears again.
  There is no registration page.
- `tools/reset-admin-password.php` — resets the admin password in
  the database, for when it is forgotten.

## Setup on XAMPP

1. Copy this `backend` folder to `C:\xampp\htdocs\email-blaster-license`.
2. Start Apache and MySQL in the XAMPP Control Panel.
3. Open phpMyAdmin (`http://localhost/phpmyadmin`), Import tab,
   choose `database.sql`, Go. This creates the
   `Email_blaster_license` database.
4. Copy `config.example.php` to `config.php`. XAMPP MySQL defaults
   (user `root`, empty password) already match.
5. Open `http://localhost/email-blaster-license/admin/`. The first
   visit shows a setup form: set the admin password and you become
   the admin. The form never appears again, and there is no
   registration page. If you forget the password later, reset it
   with `C:\xampp\php\php.exe tools\reset-admin-password.php
   NewPassword` from inside the backend folder.
6. Create the first license and save the key it shows (it is shown
   only once, keys are stored hashed).

## Updating an existing database

If the database already exists, re-importing `database.sql` is safe
(it only creates what is missing), but you can also run just these
two queries instead. In phpMyAdmin, open the
`Email_blaster_license` database first, then the SQL tab, and paste:

```sql
CREATE TABLE IF NOT EXISTS admin_users (
    id INT AUTO_INCREMENT PRIMARY KEY,
    password_hash VARCHAR(255) NOT NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB;

ALTER TABLE licenses MODIFY plan
    ENUM('monthly', '3months', '6months', 'yearly', 'lifetime')
    NOT NULL DEFAULT 'monthly';
```

The first query adds the admin account table (first-run setup).
The second adds the 3 and 6 month plans to old license tables.

## API contract (for the desktop app)

Base URL: `http://localhost/email-blaster-license/api/`
All calls are JSON POST. Every response has a `valid` boolean.

Activate (first run, sends the key and the machine fingerprint):
`POST activate.php {"key": "EB-XXXX-XXXX-XXXX-XXXX", "hwid": "machine-id", "machine_name": "Shahzad-PC"}`
Success: `{"valid": true, "plan": "monthly", "expires_at": "2027-01-04 10:00:00", "days_left": 30, "max_machines": 1, "machines_used": 1}`
Errors: invalid key (401), revoked or expired (403), machine limit
reached (403).

Check (on launch and on a schedule):
`POST check.php {"key": "EB-XXXX-XXXX-XXXX-XXXX", "hwid": "machine-id"}`
Same success shape. Fails when the key is revoked, expired, or this
machine was never activated.

Deactivate (user moves to a new PC):
`POST deactivate.php {"key": "EB-XXXX-XXXX-XXXX-XXXX", "hwid": "machine-id"}`
Success: `{"ok": true, "message": "Machine deactivated..."}`

## Going live

- Serve over HTTPS and point the app at the live URL.
- Change the admin password and keep `config.php` out of any repo
  (it is already in `.gitignore`).
- Keys are stored hashed; only the admin sees a plain key once.
- Next hardening step: sign check responses with an RSA private key
  and verify them in the app with the public key, so a fake server
  cannot forge a valid answer.
