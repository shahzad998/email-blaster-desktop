<?php
/* Shared helpers for the license API and the admin panel. */

/* Read a JSON POST body as an array. Returns [] on bad input. */
function json_input(): array
{
    $raw = file_get_contents('php://input');
    $data = json_decode($raw, true);
    return is_array($data) ? $data : [];
}

/* Send a JSON response and stop. */
function json_out(array $data, int $code = 200): void
{
    http_response_code($code);
    header('Content-Type: application/json');
    echo json_encode($data);
    exit;
}

/* Generate a license key like EB-7K4Q-9X2M-D8RT-5W6P.
   Ambiguous characters (0, 1, I, L, O) are left out on purpose. */
function generate_license_key(): string
{
    $alphabet = 'ABCDEFGHJKMNPQRSTUVWXYZ23456789';
    $parts = [];
    for ($g = 0; $g < 4; $g++) {
        $group = '';
        for ($i = 0; $i < 4; $i++) {
            $group .= $alphabet[random_int(0, strlen($alphabet) - 1)];
        }
        $parts[] = $group;
    }
    return 'EB-' . implode('-', $parts);
}

/* Keys are stored hashed, never in plain text. The plain key is
   shown to the admin exactly once, at creation time. */
function license_key_hash(string $key): string
{
    return hash('sha256', strtoupper(trim($key)));
}

/* Normalise a machine fingerprint sent by the desktop app. */
function normalise_hwid($hwid): string
{
    return substr(trim((string) $hwid), 0, 128);
}

/* Find a license row by its plain key. Returns null when unknown. */
function find_license(PDO $pdo, string $key): ?array
{
    $stmt = $pdo->prepare('SELECT * FROM licenses WHERE key_hash = ?');
    $stmt->execute([license_key_hash($key)]);
    $row = $stmt->fetch();
    return $row === false ? null : $row;
}

/* Whole days left until expiry. Null means a lifetime license. */
function days_left(?string $expires_at): ?int
{
    if ($expires_at === null || $expires_at === '') {
        return null;
    }
    $seconds = strtotime($expires_at) - time();
    if ($seconds <= 0) {
        return 0;
    }
    return (int) ceil($seconds / 86400);
}

/* Is this license expired right now? Lifetime licenses never expire. */
function is_expired(?array $lic): bool
{
    if ($lic === null) {
        return true;
    }
    if (empty($lic['expires_at'])) {
        return false;
    }
    return strtotime($lic['expires_at']) <= time();
}

/* Count how many machines currently use this license. */
function machines_used(PDO $pdo, int $license_id): int
{
    $stmt = $pdo->prepare('SELECT COUNT(*) FROM activations WHERE license_id = ?');
    $stmt->execute([$license_id]);
    return (int) $stmt->fetchColumn();
}

/* Admin session helpers. */
function admin_logged_in(): bool
{
    return !empty($_SESSION['license_admin']);
}

function require_admin(): void
{
    if (!admin_logged_in()) {
        header('Location: login.php');
        exit;
    }
}

function csrf_token(): string
{
    if (empty($_SESSION['csrf_token'])) {
        $_SESSION['csrf_token'] = bin2hex(random_bytes(32));
    }
    return $_SESSION['csrf_token'];
}

function check_csrf(): void
{
    $sent = $_POST['csrf_token'] ?? '';
    if (!hash_equals($_SESSION['csrf_token'] ?? '', (string) $sent)) {
        http_response_code(403);
        exit('Invalid request. Go back and try again.');
    }
}
