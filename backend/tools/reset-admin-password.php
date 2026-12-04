<?php
/* Reset the admin password in the database.
   Run from the command line inside the backend folder:
   C:\xampp\php\php.exe tools\reset-admin-password.php NewPassword */
if (PHP_SAPI !== 'cli') {
    header('Content-Type: text/plain');
    echo "Run this from the command line:\n";
    echo "C:\\xampp\\php\\php.exe tools\\reset-admin-password.php NewPassword\n";
    exit;
}
if ($argc < 2) {
    echo "Usage: php tools/reset-admin-password.php NewPassword\n";
    exit(1);
}
require __DIR__ . '/../includes/db.php';
require __DIR__ . '/../includes/helpers.php';
$pdo = db();
if (!admin_exists($pdo)) {
    echo "No admin account exists yet. Open the admin panel once to create it.\n";
    exit(1);
}
$pdo->prepare('UPDATE admin_users SET password_hash = ? ORDER BY id ASC LIMIT 1')
    ->execute([password_hash($argv[1], PASSWORD_DEFAULT)]);
echo "Admin password updated.\n";
