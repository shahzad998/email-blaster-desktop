<?php
/* Admin login for the license server. */
session_start();
require __DIR__ . '/../includes/db.php';
require __DIR__ . '/../includes/helpers.php';

if (admin_logged_in()) {
    header('Location: index.php');
    exit;
}

$cfg = require __DIR__ . '/../config.php';
$error = '';
if ($_SERVER['REQUEST_METHOD'] === 'POST') {
    $password = (string) ($_POST['password'] ?? '');
    $hash = (string) ($cfg['admin_password_hash'] ?? '');
    if ($hash === '') {
        $error = 'Admin password is not set yet. Run tools/make-admin-password.php and paste the hash into config.php.';
    } elseif (password_verify($password, $hash)) {
        session_regenerate_id(true);
        $_SESSION['license_admin'] = true;
        header('Location: index.php');
        exit;
    } else {
        $error = 'Wrong password.';
    }
}
?>
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>License Admin - Sign in</title>
<style>
body { font-family: Segoe UI, Arial, sans-serif; background: #f3f4f6; margin: 0; }
.card { max-width: 380px; margin: 120px auto; background: #fff; padding: 28px; border-radius: 10px; box-shadow: 0 2px 12px rgba(0,0,0,.08); }
h1 { font-size: 20px; margin: 0 0 16px; color: #111827; }
label { display: block; font-size: 13px; color: #374151; margin: 12px 0 4px; }
input[type=password] { width: 100%; padding: 9px; border: 1px solid #d1d5db; border-radius: 6px; box-sizing: border-box; }
button { margin-top: 18px; width: 100%; padding: 10px; background: #6547d5; color: #fff; border: 0; border-radius: 6px; font-size: 15px; cursor: pointer; }
.err { background: #fef2f2; color: #b91c1c; padding: 10px; border-radius: 6px; font-size: 13px; }
</style>
</head>
<body>
<div class="card">
<h1>License Admin</h1>
<?php if ($error): ?>
<p class="err"><?php echo htmlspecialchars($error); ?></p>
<?php endif; ?>
<form method="post">
<label for="password">Admin password</label>
<input type="password" id="password" name="password" autofocus>
<button type="submit">Sign in</button>
</form>
</div>
</body>
</html>
