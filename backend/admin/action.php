<?php
/* Admin actions: create / extend / revoke / unrevoke / delete a
   license, or remove one machine activation. POST only, CSRF checked. */
session_start();
require __DIR__ . '/../includes/db.php';
require __DIR__ . '/../includes/helpers.php';
require_admin();

if ($_SERVER['REQUEST_METHOD'] !== 'POST') {
    header('Location: index.php');
    exit;
}
check_csrf();

$pdo = db();
$action = (string) ($_POST['action'] ?? '');
$license_id = (int) ($_POST['license_id'] ?? 0);

try {
    if ($action === 'create') {
        $email = trim((string) ($_POST['customer_email'] ?? ''));
        $plan = (string) ($_POST['plan'] ?? 'monthly');
        $max = max(1, min(10, (int) ($_POST['max_machines'] ?? 1)));
        if (!filter_var($email, FILTER_VALIDATE_EMAIL)) {
            $_SESSION['flash'] = 'Enter a valid customer email.';
            header('Location: index.php');
            exit;
        }
        $plan_days = ['monthly' => 30, '3months' => 90, '6months' => 180, 'yearly' => 365];
        if (!array_key_exists($plan, $plan_days) && $plan !== 'lifetime') {
            $plan = 'monthly';
        }
        $days = $plan === 'lifetime' ? null : $plan_days[$plan];
        $expires = $days ? date('Y-m-d H:i:s', strtotime('+' . $days . ' days')) : null;
        $key = generate_license_key();
        $pdo->prepare('INSERT INTO licenses (key_hash, customer_email, plan, max_machines, expires_at) VALUES (?, ?, ?, ?, ?)')
            ->execute([license_key_hash($key), $email, $plan, $max, $expires]);
        $_SESSION['new_key'] = $key;
    } elseif ($action === 'extend' && $license_id > 0) {
        $days = (int) ($_POST['days'] ?? 30);
        if (!in_array($days, [30, 365], true)) {
            $days = 30;
        }
        $pdo->prepare("UPDATE licenses SET expires_at = CASE WHEN expires_at IS NULL OR expires_at < NOW() THEN DATE_ADD(NOW(), INTERVAL ? DAY) ELSE DATE_ADD(expires_at, INTERVAL ? DAY) END WHERE id = ?")
            ->execute([$days, $days, $license_id]);
        $_SESSION['flash'] = 'License extended by ' . $days . ' days.';
    } elseif ($action === 'revoke' && $license_id > 0) {
        $pdo->prepare("UPDATE licenses SET status = 'revoked' WHERE id = ?")->execute([$license_id]);
        $_SESSION['flash'] = 'License revoked.';
    } elseif ($action === 'unrevoke' && $license_id > 0) {
        $pdo->prepare("UPDATE licenses SET status = 'active' WHERE id = ?")->execute([$license_id]);
        $_SESSION['flash'] = 'License is active again.';
    } elseif ($action === 'delete_license' && $license_id > 0) {
        $pdo->prepare('DELETE FROM licenses WHERE id = ?')->execute([$license_id]);
        $_SESSION['flash'] = 'License deleted.';
    } elseif ($action === 'remove_activation') {
        $activation_id = (int) ($_POST['activation_id'] ?? 0);
        $pdo->prepare('DELETE FROM activations WHERE id = ?')->execute([$activation_id]);
        $_SESSION['flash'] = 'Machine removed. That slot is free again.';
    }
} catch (Throwable $e) {
    error_log('admin action error: ' . $e->getMessage());
    $_SESSION['flash'] = 'Something went wrong. Try again.';
}

header('Location: index.php');
exit;
