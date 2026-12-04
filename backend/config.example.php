<?php
/* Email Blaster license server: configuration.
   Copy this file to config.php and fill in your values.
   Never commit config.php to a public repo. */
return [
    /* MySQL connection (XAMPP defaults: user root, empty password). */
    'db_host' => 'localhost',
    'db_name' => 'email_blaster_license',
    'db_user' => 'root',
    'db_pass' => '',

    /* Default machines per new license (admin can change per license). */
    'default_max_machines' => 1,

    /* Days a license stays usable without contacting the server.
       The desktop app enforces this; the server only reports the
       expiry date, the app decides the offline grace. */
    'offline_grace_days' => 7,
];

/* The admin password is NOT stored here. The first time you open the
   admin panel, a one-time setup form creates the admin account.
   Whoever completes it first becomes the admin, and the form never
   appears again. To reset a forgotten password, run:
   C:\xampp\php\php.exe tools\reset-admin-password.php NewPassword */
