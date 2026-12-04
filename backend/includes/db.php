<?php
/* Shared database connection (PDO, prepared statements only). */
function db(): PDO
{
    static $pdo = null;
    if ($pdo === null) {
        $path = __DIR__ . '/../config.php';
        if (!file_exists($path)) {
            throw new RuntimeException('config.php is missing. Copy config.example.php to config.php and fill in your values.');
        }
        $cfg = require $path;
        $pdo = new PDO(
            'mysql:host=' . $cfg['db_host'] . ';dbname=' . $cfg['db_name'] . ';charset=utf8mb4',
            $cfg['db_user'],
            $cfg['db_pass'],
            [
                PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION,
                PDO::ATTR_DEFAULT_FETCH_MODE => PDO::FETCH_ASSOC,
                PDO::ATTR_EMULATE_PREPARES => false,
            ]
        );
    }
    return $pdo;
}
