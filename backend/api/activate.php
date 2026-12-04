<?php
/* POST /api/activate.php
   Body (JSON): {"key": "EB-XXXX-XXXX-XXXX-XXXX", "hwid": "machine-id",
                 "machine_name": "Shahzad-PC"}
   First activation of a key on a machine. Returns the license state
   the desktop app stores: plan, expiry date and days left. */
require __DIR__ . '/../includes/db.php';
require __DIR__ . '/../includes/helpers.php';

if ($_SERVER['REQUEST_METHOD'] !== 'POST') {
    json_out(['valid' => false, 'error' => 'POST only.'], 405);
}

try {
    $in = json_input();
    $key = trim((string) ($in['key'] ?? ''));
    $hwid = normalise_hwid($in['hwid'] ?? '');
    $machine_name = substr(trim((string) ($in['machine_name'] ?? '')), 0, 190);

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

    /* Already activated on this machine: refresh last seen and done. */
    $stmt = $pdo->prepare('SELECT id FROM activations WHERE license_id = ? AND hwid = ?');
    $stmt->execute([$lic['id'], $hwid]);
    if ($stmt->fetch()) {
        $pdo->prepare('UPDATE activations SET last_seen_at = NOW(), machine_name = ? WHERE license_id = ? AND hwid = ?')
            ->execute([$machine_name ?: null, $lic['id'], $hwid]);
    } else {
        $used = machines_used($pdo, (int) $lic['id']);
        if ($used >= (int) $lic['max_machines']) {
            json_out(['valid' => false, 'error' => 'Machine limit reached for this license. Deactivate it on another machine first.'], 403);
        }
        $pdo->prepare('INSERT INTO activations (license_id, hwid, machine_name) VALUES (?, ?, ?)')
            ->execute([$lic['id'], $hwid, $machine_name ?: null]);
        $used++;
    }

    json_out([
        'valid' => true,
        'plan' => $lic['plan'],
        'expires_at' => $lic['expires_at'],
        'days_left' => days_left($lic['expires_at']),
        'max_machines' => (int) $lic['max_machines'],
        'machines_used' => machines_used($pdo, (int) $lic['id']),
    ]);
} catch (Throwable $e) {
    error_log('activate error: ' . $e->getMessage());
    json_out(['valid' => false, 'error' => 'Server error. Try again later.'], 500);
}
