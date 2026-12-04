# Email Blaster

A desktop bulk email sender for Windows. Manage contacts and lists,
write reusable templates, and send campaigns to whole lists through
your own SMTP servers, with live progress and per-campaign analytics.
Built with Python, standard library only: tkinter GUI, SQLite database,
smtplib sending, in-process background worker.

## Requirements

- Python 3.10 or newer (3.11 recommended)
- `pip install -r requirements.txt` (only tzdata, for timezones on Windows)
- To build the exe: `pip install pyinstaller`

## Installation

```bat
git clone https://github.com/shahzad998/email-blaster-desktop.git
cd email-blaster-desktop
python -m pip install -r requirements.txt
python main.py
```

## License

This is a paid app. Before building the exe you sell, set
`LICENSE_SERVER_URL` in `app/config.py` to your license server (see
`backend/README.md`), for example
`https://licenses.example.com/api`. On first run the app asks for a
license key and activates it on that machine. The server is checked
on every launch: the plan and expiry date always come from the
server, and only the key itself is stored, in the app database.
There is no license file on the PC, so there is nothing to edit.
Leave the URL empty only for development: then no license is
needed at all. The app needs internet on every launch to check
the license. Settings shows the active key and can deactivate
the license on that machine.

## Workflow

1. First run: create an account. The first account is the admin.
2. Settings: allow open self-registration if you want others to sign up.
   New accounts stay pending until an admin approves them in Users.
3. SMTP Servers: add your sending servers. With no preferred server, a
   campaign uses all active servers in rotation.
4. Contacts: add contacts or import a CSV or Excel (.xlsx) file, and
   organise them into lists. Export works in both formats too. Any
   extra column in the file becomes a variable ({{name}}) you can use
   in templates and campaigns; an email_body column sets that
   contact's own mail body, and email_subject sets its own subject.
   Otherwise the campaign uses the rotating template.
5. Templates: create reusable mail templates.
6. Campaigns: create a campaign, pick a list, write the subject and body,
   then press Start Campaign. Use Rotate templates to let each mail
   randomly use one of several templates. Attach files from the workspace
   (PDF, Word, Excel, CSV, TXT, images, ZIP; max 4 MB per file, 7 MB total).
7. Watch progress in the workspace and the Now Sending strip. Pause,
   resume, retry failed, or restart as a draft from the workspace buttons.

The database (`email_blaster.db`), settings and login session live next to
`main.py` (or next to the exe when built).

## Build a Windows exe

Double-click `build-exe.bat`, or run:

```bat
python -m PyInstaller EmailBlaster.spec
```

The exe is created at `dist\EmailBlaster.exe`. Keep it in the project
folder, or move `email_blaster.db` with it.

Or build with Nuitka instead (compiles the code to machine code, so
the source cannot be unpacked and read like a PyInstaller exe):
double-click `build-exe-nuitka.bat`. It needs a C compiler on
Windows: Visual Studio Build Tools with the C++ workload, or add
the mingw64 option to the command in the bat file. The exe is
created at `dist-nuitka\EmailBlaster.exe`. First build takes
several minutes.
