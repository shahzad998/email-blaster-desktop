<?php
/* Admin login. First run: no admin exists yet, so this page shows a
   one-time setup form instead. Whoever completes it first becomes
   the admin. After that only the login form ever appears, there is
   no registration option anywhere. */
session_start();
require __DIR__ . '/../includes/db.php';
require __DIR__ . '/../includes/helpers.php';

if (admin_logged_in()) {
    header('Location: index.php');
    exit;
}

$error = '';
$setup_mode = false;
$pdo = null;
try {
    $pdo = db();
    $setup_mode = !admin_exists($pdo);
} catch (Throwable $e) {
    $error = 'Setup needed: ' . $e->getMessage();
}

if ($_SERVER['REQUEST_METHOD'] === 'POST' && $pdo !== null && $error === '') {
    if ($setup_mode) {
        $password = (string) ($_POST['password'] ?? '');
        $confirm = (string) ($_POST['password_confirm'] ?? '');
        if (strlen($password) < 8) {
            $error = 'Password must be at least 8 characters.';
        } elseif ($password !== $confirm) {
            $error = 'Passwords do not match.';
        } elseif (create_admin($pdo, $password)) {
            session_regenerate_id(true);
            $_SESSION['license_admin'] = true;
            header('Location: index.php');
            exit;
        } else {
            /* Someone else finished setup a moment ago. */
            header('Location: login.php');
            exit;
        }
    } else {
        $password = (string) ($_POST['password'] ?? '');
        if (admin_password_ok($pdo, $password)) {
            session_regenerate_id(true);
            $_SESSION['license_admin'] = true;
            header('Location: index.php');
            exit;
        }
        $error = 'Wrong password.';
    }
}
?>
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>License Admin - <?php echo $setup_mode ? 'Set up' : 'Sign in'; ?></title>
<style>
body { font-family: Segoe UI, Arial, sans-serif; background: #f3f4f6; margin: 0; }
.card { max-width: 380px; margin: 120px auto; background: #fff; padding: 28px; border-radius: 10px; box-shadow: 0 2px 12px rgba(0,0,0,.08); }
h1 { font-size: 20px; margin: 0 0 8px; color: #111827; }
p.note { font-size: 13px; color: #6b7280; margin: 0 0 8px; }
label { display: block; font-size: 13px; color: #374151; margin: 12px 0 4px; }
input[type=password] { width: 100%; padding: 9px; border: 1px solid #d1d5db; border-radius: 6px; box-sizing: border-box; }
button { margin-top: 18px; width: 100%; padding: 10px; background: #6547d5; color: #fff; border: 0; border-radius: 6px; font-size: 15px; cursor: pointer; }
.err { background: #fef2f2; color: #b91c1c; padding: 10px; border-radius: 6px; font-size: 13px; }
</style>
</head>
<body>
<div class="card">
<?php if ($setup_mode): ?>
<h1>Set up your admin account</h1>
<p class="note">No admin exists yet. Whoever completes this first becomes the admin. This form never appears again.</p>
<?php else: ?>
<h1>License Admin</h1>
<?php endif; ?>
<?php if ($error): ?>
<p class="err"><?php echo htmlspecialchars($error); ?></p>
<?php endif; ?>
<form method="post">
<label for="password">Admin password</label>
<input type="password" id="password" name="password" autofocus>
<?php if ($setup_mode): ?>
<label for="password_confirm">Confirm password</label>
<input type="password" id="password_confirm" name="password_confirm">
<button type="submit">Create admin account</button>
<?php else: ?>
<button type="submit">Sign in</button>
<?php endif; ?>
</form>
</div>
</body>
</html>
