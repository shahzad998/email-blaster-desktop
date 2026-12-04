<?php
/* Generate an admin password hash for config.php.
   Run from the command line inside the backend folder:
   C:\xampp\php\php.exe tools\make-admin-password.php YourPassword
   Copy the printed hash into config.php as admin_password_hash. */
if (PHP_SAPI !== 'cli') {
    header('Content-Type: text/plain');
    echo "Run this from the command line:\n";
    echo "C:\\xampp\\php\\php.exe tools\\make-admin-password.php YourPassword\n";
    exit;
}
if ($argc < 2) {
    echo "Usage: php tools/make-admin-password.php YourPassword\n";
    exit(1);
}
echo password_hash($argv[1], PASSWORD_DEFAULT) . PHP_EOL;
