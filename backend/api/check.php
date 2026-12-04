<?php
/* POST /api/check.php
   Body (JSON): {"key": "EB-XXXX-XXXX-XXXX-XXXX", "hwid": "machine-id"}
   Called by the desktop app on launch and on a schedule. The server
   is the source of truth: it checks the key, the expiry date and
   that this machine is still activated. */
require __DIR__ . '/../includes/db.php';
require __DIR__ . '/../includes/helpers.php';

if ($_SERVER['REQUEST_METHOD'] !== 'POST') {
    json_out(['valid' => false, 'error' => 'POST only.'], 405);
}

try {
    $in = json_input();
    $key = trim((string) ($in['key'] ?? ''));
    $hwid = normalise_hwid($in['hwid'] ?? '');

    if ($key === '' || $hwid === '') {
        json_out(['valid' => false, 'error' => 'License key and machine id are required.'], 400);
    }

    $pdo = db();
    $lic = find_license($pdo, $key);
    if ($lic === null) {
        json_out(['valid' => false, 'error' => 'Invalid license key.'], 401);
    }
    if ($lic['status'] === 'revoked') {
        json_out(['valid' => false, 'error' => 'This license has been revoked.'], 403);
    }
    if (is_expired($lic)) {
        json_out(['valid' => false, 'error' => 'This license expired on ' . $lic['expires_at'] . '.'], 403);
    }

    $stmt = $pdo->prepare('SELECT id FROM activations WHERE license_id = ? AND hwid = ?');
    $stmt->execute([$lic['id'], $hwid]);
    if (!$stmt->fetch()) {
        json_out(['valid' => false, 'error' => 'This machine is not activated for this license.'], 403);
    }
    $pdo->prepare('UPDATE activations SET last_seen_at = NOW() WHERE license_id = ? AND hwid = ?')
        ->execute([$lic['id'], $hwid]);

    json_out([
        'valid' => true,
        'plan' => $lic['plan'],
        'expires_at' => $lic['expires_at'],
        'days_left' => days_left($lic['expires_at']),
        'max_machines' => (int) $lic['max_machines'],
        'machines_used' => machines_used($pdo, (int) $lic['id']),
    ]);
} catch (Throwable $e) {
    error_log('check error: ' . $e->getMessage());
    json_out(['valid' => false, 'error' => 'Server error. Try again later.'], 500);
}
