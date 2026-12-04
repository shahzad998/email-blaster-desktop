<?php
/* POST /api/deactivate.php
   Body (JSON): {"key": "EB-XXXX-XXXX-XXXX-XXXX", "hwid": "machine-id"}
   Frees one machine slot, for example when the user moves to a new
   PC. The key itself stays valid. */
require __DIR__ . '/../includes/db.php';
require __DIR__ . '/../includes/helpers.php';

if ($_SERVER['REQUEST_METHOD'] !== 'POST') {
    json_out(['ok' => false, 'error' => 'POST only.'], 405);
}

try {
    $in = json_input();
    $key = trim((string) ($in['key'] ?? ''));
    $hwid = normalise_hwid($in['hwid'] ?? '');

    if ($key === '' || $hwid === '') {
        json_out(['ok' => false, 'error' => 'License key and machine id are required.'], 400);
    }

    $pdo = db();
    $lic = find_license($pdo, $key);
    if ($lic === null) {
        json_out(['ok' => false, 'error' => 'Invalid license key.'], 401);
    }

    $stmt = $pdo->prepare('DELETE FROM activations WHERE license_id = ? AND hwid = ?');
    $stmt->execute([$lic['id'], $hwid]);
    json_out(['ok' => true, 'message' => 'Machine deactivated. You can now activate on another machine.']);
} catch (Throwable $e) {
    error_log('deactivate error: ' . $e->getMessage());
    json_out(['ok' => false, 'error' => 'Server error. Try again later.'], 500);
}
