<?php
/* License admin panel: list licenses, create a new key, extend,
   revoke, and remove machine activations. */
session_start();
require __DIR__ . '/../includes/db.php';
require __DIR__ . '/../includes/helpers.php';
require_admin();

$pdo = null;
try {
    $pdo = db();
} catch (Throwable $e) {
    http_response_code(500);
    echo '<p>Setup needed: ' . htmlspecialchars($e->getMessage()) . '</p>';
    exit;
}
$q = trim((string) ($_GET['q'] ?? ''));
if ($q !== '') {
    $stmt = $pdo->prepare("SELECT l.*, COUNT(a.id) AS machines_used FROM licenses l LEFT JOIN activations a ON a.license_id = l.id WHERE l.customer_email LIKE ? GROUP BY l.id ORDER BY l.created_at DESC");
    $stmt->execute(['%' . $q . '%']);
} else {
    $stmt = $pdo->query('SELECT l.*, COUNT(a.id) AS machines_used FROM licenses l LEFT JOIN activations a ON a.license_id = l.id GROUP BY l.id ORDER BY l.created_at DESC');
}
$licenses = $stmt->fetchAll();

/* A key created in this session is shown once, then forgotten. */
$new_key = $_SESSION['new_key'] ?? null;
unset($_SESSION['new_key']);
$flash = $_SESSION['flash'] ?? null;
unset($_SESSION['flash']);
?>
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>License Admin</title>
<style>
body { font-family: Segoe UI, Arial, sans-serif; background: #f3f4f6; margin: 0; color: #111827; }
.wrap { max-width: 1020px; margin: 0 auto; padding: 24px; }
h1 { font-size: 22px; }
h2 { font-size: 17px; margin-top: 30px; }
a { color: #6547d5; }
table { width: 100%; background: #fff; border-collapse: collapse; border-radius: 8px; overflow: hidden; }
th, td { padding: 9px 10px; border-bottom: 1px solid #e5e7eb; font-size: 13px; text-align: left; vertical-align: top; }
th { background: #f8f8fb; }
form.inline { display: inline; }
button, .btn { padding: 5px 10px; border-radius: 5px; border: 1px solid #d1d5db; background: #fff; cursor: pointer; font-size: 12px; }
button.danger { border-color: #fca5a5; color: #b91c1c; }
button.primary { background: #6547d5; color: #fff; border-color: #6547d5; }
input, select { padding: 7px; border: 1px solid #d1d5db; border-radius: 5px; }
.newkey { background: #ecfdf5; border: 1px solid #6ee7b7; padding: 14px; border-radius: 8px; font-size: 15px; }
.newkey code { font-size: 17px; font-weight: bold; }
.flash { background: #eff6ff; border: 1px solid #93c5fd; padding: 10px; border-radius: 8px; font-size: 13px; }
.badge { padding: 2px 8px; border-radius: 20px; font-size: 11px; }
.badge.active { background: #dcfce7; color: #166534; }
.badge.revoked { background: #fee2e2; color: #b91c1c; }
.badge.expired { background: #fef3c7; color: #92400e; }
.top { display: flex; justify-content: space-between; align-items: center; }
.muted { color: #6b7280; font-size: 12px; }
</style>
</head>
<body>
<div class="wrap">
<div class="top">
<h1>License Admin</h1>
<a href="logout.php">Log out</a>
</div>

<?php if ($new_key): ?>
<p class="newkey">New license key (save it now, it will not be shown again):<br><code><?php echo htmlspecialchars($new_key); ?></code></p>
<?php endif; ?>
<?php if ($flash): ?>
<p class="flash"><?php echo htmlspecialchars($flash); ?></p>
<?php endif; ?>

<h2>Create license</h2>
<form method="post" action="action.php">
<input type="hidden" name="csrf_token" value="<?php echo htmlspecialchars(csrf_token()); ?>">
<input type="hidden" name="action" value="create">
<input type="email" name="customer_email" placeholder="Customer email" required style="width: 260px">
<select name="plan">
<option value="monthly">Monthly (30 days)</option>
<option value="3months">3 Months (90 days)</option>
<option value="6months">6 Months (180 days)</option>
<option value="yearly">Yearly (365 days)</option>
<option value="lifetime">Lifetime (no expiry)</option>
</select>
<label class="muted">Machines <input type="number" name="max_machines" value="1" min="1" max="10" style="width: 60px"></label>
<button type="submit" class="primary">Create key</button>
</form>

<h2>Licenses</h2>
<form method="get" style="margin-bottom: 10px">
<input type="search" name="q" placeholder="Search by email" value="<?php echo htmlspecialchars($q); ?>" style="width: 260px">
<button type="submit">Search</button>
<?php if ($q !== ''): ?><a href="index.php">Clear</a><?php endif; ?>
</form>

<table>
<tr><th>Customer</th><th>Plan</th><th>Expires</th><th>Machines</th><th>Status</th><th>Actions</th></tr>
<?php foreach ($licenses as $lic): ?>
<?php $expired = is_expired($lic); ?>
<tr>
<td><?php echo htmlspecialchars($lic['customer_email']); ?><br><span class="muted">#<?php echo (int) $lic['id']; ?> created <?php echo htmlspecialchars(substr($lic['created_at'], 0, 10)); ?></span></td>
<td><?php echo htmlspecialchars($lic['plan']); ?></td>
<td><?php echo $lic['expires_at'] ? htmlspecialchars(substr($lic['expires_at'], 0, 10)) : 'Never'; ?><?php if ($lic['expires_at'] && !$expired): ?><br><span class="muted"><?php echo (int) days_left($lic['expires_at']); ?> days left</span><?php endif; ?></td>
<td><?php echo (int) $lic['machines_used']; ?> / <?php echo (int) $lic['max_machines']; ?></td>
<td>
<?php if ($lic['status'] === 'revoked'): ?><span class="badge revoked">Revoked</span>
<?php elseif ($expired): ?><span class="badge expired">Expired</span>
<?php else: ?><span class="badge active">Active</span><?php endif; ?>
</td>
<td>
<form class="inline" method="post" action="action.php">
<input type="hidden" name="csrf_token" value="<?php echo htmlspecialchars(csrf_token()); ?>">
<input type="hidden" name="action" value="extend">
<input type="hidden" name="license_id" value="<?php echo (int) $lic['id']; ?>">
<select name="days">
<option value="30">+30 days</option>
<option value="365">+365 days</option>
</select>
<button type="submit">Extend</button>
</form>
<?php if ($lic['status'] === 'revoked'): ?>
<form class="inline" method="post" action="action.php">
<input type="hidden" name="csrf_token" value="<?php echo htmlspecialchars(csrf_token()); ?>">
<input type="hidden" name="action" value="unrevoke">
<input type="hidden" name="license_id" value="<?php echo (int) $lic['id']; ?>">
<button type="submit">Unrevoke</button>
</form>
<?php else: ?>
<form class="inline" method="post" action="action.php" onsubmit="return confirm('Revoke this license? Activated machines will stop working.');">
<input type="hidden" name="csrf_token" value="<?php echo htmlspecialchars(csrf_token()); ?>">
<input type="hidden" name="action" value="revoke">
<input type="hidden" name="license_id" value="<?php echo (int) $lic['id']; ?>">
<button type="submit" class="danger">Revoke</button>
</form>
<?php endif; ?>
<form class="inline" method="post" action="action.php" onsubmit="return confirm('Delete this license and all its activations?');">
<input type="hidden" name="csrf_token" value="<?php echo htmlspecialchars(csrf_token()); ?>">
<input type="hidden" name="action" value="delete_license">
<input type="hidden" name="license_id" value="<?php echo (int) $lic['id']; ?>">
<button type="submit" class="danger">Delete</button>
</form>
<?php
$acts = $pdo->prepare('SELECT * FROM activations WHERE license_id = ? ORDER BY last_seen_at DESC');
$acts->execute([$lic['id']]);
$rows = $acts->fetchAll();
if ($rows):
?>
<div class="muted" style="margin-top: 6px">Machines:</div>
<?php foreach ($rows as $a): ?>
<div class="muted">
<?php echo htmlspecialchars($a['machine_name'] ?: 'Unnamed machine'); ?>
(<?php echo htmlspecialchars(substr($a['hwid'], 0, 16)); ?>...) last seen <?php echo htmlspecialchars($a['last_seen_at']); ?>
<form class="inline" method="post" action="action.php">
<input type="hidden" name="csrf_token" value="<?php echo htmlspecialchars(csrf_token()); ?>">
<input type="hidden" name="action" value="remove_activation">
<input type="hidden" name="activation_id" value="<?php echo (int) $a['id']; ?>">
<button type="submit">Remove</button>
</form>
</div>
<?php endforeach; ?>
<?php endif; ?>
</td>
</tr>
<?php endforeach; ?>
<?php if (!$licenses): ?>
<tr><td colspan="6" class="muted">No licenses yet. Create the first one above.</td></tr>
<?php endif; ?>
</table>
</div>
</body>
</html>
