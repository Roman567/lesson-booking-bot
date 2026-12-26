<?php
/**
 * Настройки публичного демо: подключение Telegram-бота (токен из @BotFather).
 * Доступ — по ключу администратора (config.php → admin_key):
 *   /demo/book-lesson/settings/?key=...
 */
declare(strict_types=1);

require __DIR__ . '/bot_core.php';

header('Content-Type: text/html; charset=utf-8');
header('Cache-Control: no-store, no-cache, must-revalidate');
header('X-Robots-Tag: noindex, nofollow');
header('X-Frame-Options: DENY');
header('Referrer-Policy: no-referrer');
header('X-Content-Type-Options: nosniff');

$adminKey = trim((string)($CONFIG['admin_key'] ?? ''));
$base = bz_public_url($CONFIG);
$settingsUrl = bz_public_url($CONFIG, 'settings/');
$cookiePath = parse_url($base, PHP_URL_PATH) ?: '/';
$cookiePath = '/' . trim($cookiePath, '/') . '/';
if ($cookiePath === '//') {
    $cookiePath = '/';
}
$cookieName = 'bz_admin';
$isHttps = (!empty($_SERVER['HTTPS']) && $_SERVER['HTTPS'] !== 'off')
    || (($_SERVER['HTTP_X_FORWARDED_PROTO'] ?? '') === 'https');
$cookieValue = $adminKey !== '' ? hash_hmac('sha256', 'bz-admin-session-v1', $adminKey) : '';
$csrf = $adminKey !== '' ? substr(hash_hmac('sha256', 'bz-admin-csrf-v1', $adminKey), 0, 32) : '';

function bz_h($value): string
{
    return htmlspecialchars((string)$value, ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8');
}

function bz_admin_cookie(string $name, string $value, string $path, bool $secure, int $expires): void
{
    setcookie($name, $value, [
        'expires' => $expires,
        'path' => $path,
        'secure' => $secure,
        'httponly' => true,
        'samesite' => 'Lax',
    ]);
}

function bz_render_login(string $base, string $settingsUrl, string $centerName, string $error = ''): void
{
    ?>
<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex,nofollow">
<title>Настройки — <?= bz_h($centerName) ?></title>
<link rel="stylesheet" href="<?= bz_h($base) ?>styles.css">
<style>
.admin-wrap{max-width:520px;margin:40px auto 60px;padding:0 16px}
.admin-login{background:var(--white);border:1px solid var(--line);border-radius:20px;padding:26px 24px;box-shadow:var(--shadow)}
.admin-login h1{font-size:22px;margin:0 0 6px;letter-spacing:-.01em}
.admin-login p{color:var(--muted);font-size:14px;line-height:1.5;margin:0 0 18px}
.admin-field{display:flex;flex-direction:column;gap:6px;margin-bottom:14px}
.admin-field label{font-size:13px;font-weight:600}
.admin-field input{width:100%;border:1px solid var(--line);border-radius:11px;padding:11px 13px;font:inherit;background:var(--paper-3)}
.admin-field input:focus{outline:2px solid var(--terracotta);outline-offset:1px;border-color:var(--ink)}
.admin-btn{appearance:none;border:1px solid transparent;border-radius:11px;padding:11px 17px;font:inherit;font-weight:600;font-size:14px;cursor:pointer;background:var(--ink);color:var(--paper)}
.admin-btn:hover{background:var(--ink-2)}
.admin-btn-accent{background:var(--terracotta);color:#fff}
.admin-btn-accent:hover{background:var(--terracotta-dark)}
.admin-btn-ghost{background:transparent;color:var(--muted);border-color:var(--line)}
.admin-btn-ghost:hover{color:var(--ink);border-color:var(--ink);background:var(--paper-3)}
.admin-btn-danger{background:#fff;color:#A33A24;border-color:#E7B9AB}
.admin-btn-danger:hover{background:#FFF3EF}
.admin-alert{border-radius:12px;padding:11px 13px;font-size:13.5px;line-height:1.45;margin-bottom:10px}
.admin-alert-error{background:#FFF1EC;border:1px solid #E7B9AB;color:#8E2F1B}
.admin-alert-ok{background:var(--sage-soft);border:1px solid #C9D6C2;color:var(--sage-dark)}
.admin-top{display:flex;justify-content:space-between;align-items:center;gap:12px;max-width:920px;margin:0 auto;padding:22px 16px 0}
.admin-top a{font-size:13px;color:var(--muted);text-decoration:none}
.admin-top a:hover{color:var(--ink)}
.admin-back{display:inline-flex;align-items:center;gap:6px;font-size:13px;color:var(--muted);text-decoration:none;margin-top:14px}
.admin-back:hover{color:var(--ink)}
</style>
</head>
<body>
<div class="admin-top">
  <a href="<?= bz_h($base) ?>">← Открыть демо</a>
  <span class="eyebrow">Настройки</span>
</div>
<div class="admin-wrap">
  <div class="admin-login">
    <h1>Настройки Telegram</h1>
    <p>Введите ключ администратора, чтобы добавить токен Telegram-бота. Ключ выдаётся при выкладке демо и хранится в файле <code>.deploy/book-lesson-admin-key.txt</code>.</p>
    <?php if ($error !== ''): ?>
      <div class="admin-alert admin-alert-error"><?= bz_h($error) ?></div>
    <?php endif; ?>
    <form method="post" action="<?= bz_h($settingsUrl) ?>" autocomplete="off">
      <div class="admin-field">
        <label for="key">Ключ администратора</label>
        <input id="key" name="key" type="password" required autofocus autocomplete="current-password" spellcheck="false">
      </div>
      <button class="admin-btn admin-btn-accent" type="submit">Войти в настройки</button>
    </form>
    <a class="admin-back" href="<?= bz_h($base) ?>">← Вернуться в демо</a>
  </div>
</div>
</body>
</html>
    <?php
}

if ($adminKey === '') {
    http_response_code(403);
    bz_render_login($base, $settingsUrl, (string)$CONFIG['center_name'], 'Настройки не сконфигурированы: перевыложите демо скриптом deploy_aiacademiya.sh.');
    exit;
}

// Выход
if (isset($_GET['logout'])) {
    bz_admin_cookie($cookieName, '', $cookiePath, $isHttps, time() - 3600);
    header('Location: ' . $settingsUrl);
    exit;
}

// Вход по ключу из ссылки (?key=...) или из формы
$loginError = '';
$providedKey = '';
if (isset($_GET['key']) && is_string($_GET['key'])) {
    $providedKey = $_GET['key'];
} elseif (isset($_POST['key']) && is_string($_POST['key'])) {
    $providedKey = $_POST['key'];
}
if ($providedKey !== '') {
    if (hash_equals($adminKey, $providedKey)) {
        bz_admin_cookie($cookieName, $cookieValue, $cookiePath, $isHttps, time() + 7 * 86400);
        header('Location: ' . $settingsUrl);
        exit;
    }
    $loginError = 'Неверный ключ администратора.';
}

$authorized = isset($_COOKIE[$cookieName]) && is_string($_COOKIE[$cookieName])
    && hash_equals($cookieValue, $_COOKIE[$cookieName]);

if (!$authorized) {
    if ($loginError !== '') {
        http_response_code(401);
    }
    bz_render_login($base, $settingsUrl, (string)$CONFIG['center_name'], $loginError);
    exit;
}

$pdo = bz_db();
$notices = [];
$errors = [];
$webhookInfo = null;

if ($_SERVER['REQUEST_METHOD'] === 'POST') {
    $postedCsrf = isset($_POST['csrf']) && is_string($_POST['csrf']) ? $_POST['csrf'] : '';
    if (!hash_equals($csrf, $postedCsrf)) {
        http_response_code(403);
        $errors[] = 'Сессия формы устарела. Обновите страницу и попробуйте ещё раз.';
    } else {
        $do = isset($_POST['do']) && is_string($_POST['do']) ? $_POST['do'] : 'save';
        $newToken = isset($_POST['telegram_token']) && is_string($_POST['telegram_token']) ? $_POST['telegram_token'] : '';
        $adminChatRaw = isset($_POST['admin_chat_id']) && is_string($_POST['admin_chat_id']) ? $_POST['admin_chat_id'] : '';
        $result = bz_telegram_save($pdo, $CONFIG, $newToken, $adminChatRaw, $do === 'disconnect');
        $notices = array_merge($notices, $result['notices'] ?? []);
        $errors = array_merge($errors, $result['errors'] ?? []);
    }
}

$settings = bz_get_settings($pdo);
$hasToken = $settings['telegram_bot_token'] !== '';
$username = $settings['telegram_bot_username'];
$expectedWebhook = bz_public_url($CONFIG, 'telegram/webhook');
if ($hasToken) {
    $webhookInfo = bz_telegram_webhook_info($pdo, $CONFIG);
}
$webhookOk = $hasToken && is_array($webhookInfo) && ($webhookInfo['ok'] ?? false)
    && (($webhookInfo['result']['url'] ?? '') === $expectedWebhook);
$webhookResult = is_array($webhookInfo['result'] ?? null) ? $webhookInfo['result'] : [];
$webhookPending = (int)($webhookResult['pending_update_count'] ?? 0);
$webhookError = (string)($webhookResult['last_error_message'] ?? '');
$botUrl = $username !== '' ? 'https://t.me/' . rawurlencode($username) : '';
$googleEnabled = bz_google_enabled();
$googleUrl = $googleEnabled ? 'https://docs.google.com/spreadsheets/d/' . rawurlencode(bz_google_spreadsheet_id()) . '/edit' : '';
?>
<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex,nofollow">
<title>Настройки Telegram — <?= bz_h($CONFIG['center_name']) ?></title>
<link rel="stylesheet" href="<?= bz_h($base) ?>styles.css">
<style>
.admin-top{display:flex;justify-content:space-between;align-items:center;gap:12px;max-width:920px;margin:0 auto;padding:22px 16px 0}
.admin-top a{font-size:13px;color:var(--muted);text-decoration:none}
.admin-top a:hover{color:var(--ink)}
.admin-wrap{max-width:920px;margin:22px auto 60px;padding:0 16px;display:flex;flex-direction:column;gap:16px}
.admin-head h1{font-size:30px;line-height:1.15;letter-spacing:-.02em;margin:6px 0 8px}
.admin-head p{color:var(--muted);font-size:14.5px;line-height:1.5;margin:0;max-width:680px}
.admin-card{background:rgba(255,253,249,.94);border:1px solid var(--line);border-radius:18px;padding:20px 20px 22px;box-shadow:0 10px 28px rgba(20,24,31,.045)}
.admin-card h2{font-size:17px;margin:0 0 14px;letter-spacing:-.01em}
.admin-status{display:flex;flex-wrap:wrap;align-items:center;gap:10px 14px;margin-bottom:14px}
.admin-badge{display:inline-flex;align-items:center;gap:7px;padding:6px 11px;border-radius:999px;font-size:12px;font-weight:600;white-space:nowrap}
.admin-badge i{width:7px;height:7px;border-radius:50%;background:currentColor;display:inline-block}
.admin-badge-ok{background:var(--sage-soft);color:var(--sage-dark)}
.admin-badge-off{background:var(--paper-2);color:var(--muted)}
.admin-badge-warn{background:var(--terracotta-soft);color:var(--terracotta-dark)}
.admin-bot-link{font-weight:600;color:var(--ink);text-decoration:none;border-bottom:1px solid var(--terracotta)}
.admin-bot-link:hover{color:var(--terracotta-dark)}
.admin-meta{width:100%;display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}
.admin-meta-item{background:var(--paper-3);border:1px solid var(--line-soft);border-radius:11px;padding:9px 11px;min-width:0}
.admin-meta-label{font-family:var(--mono);font-size:9.5px;letter-spacing:.03em;text-transform:uppercase;color:var(--fog);margin-bottom:3px}
.admin-meta-val{font-size:12.5px;line-height:1.4;overflow-wrap:anywhere;color:var(--ink-2)}
.admin-field{display:flex;flex-direction:column;gap:6px;margin-bottom:15px}
.admin-field label{font-size:13.5px;font-weight:600}
.admin-field input{width:100%;border:1px solid var(--line);border-radius:11px;padding:11px 13px;font:inherit;font-size:14px;background:var(--paper-3);color:var(--ink)}
.admin-field input:focus{outline:2px solid var(--terracotta);outline-offset:1px;border-color:var(--ink);background:#fff}
.admin-hint{font-size:12.5px;line-height:1.45;color:var(--muted);margin:0}
.admin-actions{display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin-top:4px}
.admin-btn{appearance:none;border:1px solid transparent;border-radius:11px;padding:11px 17px;font:inherit;font-weight:600;font-size:14px;cursor:pointer;background:var(--ink);color:var(--paper);transition:background-color .15s ease,border-color .15s ease,color .15s ease}
.admin-btn:hover{background:var(--ink-2)}
.admin-btn-accent{background:var(--terracotta);color:#fff}
.admin-btn-accent:hover{background:var(--terracotta-dark)}
.admin-btn-danger{background:#fff;color:#A33A24;border-color:#E7B9AB}
.admin-btn-danger:hover{background:#FFF3EF}
.admin-alert{border-radius:12px;padding:11px 13px;font-size:13.5px;line-height:1.45}
.admin-alert-error{background:#FFF1EC;border:1px solid #E7B9AB;color:#8E2F1B}
.admin-alert-ok{background:var(--sage-soft);border:1px solid #C9D6C2;color:var(--sage-dark)}
.admin-alerts{display:flex;flex-direction:column;gap:8px}
.admin-steps{margin:0;padding-left:20px;display:flex;flex-direction:column;gap:9px}
.admin-steps li{font-size:14px;line-height:1.5;color:var(--ink-2);padding-left:2px}
.admin-steps li::marker{font-family:var(--mono);font-size:11px;color:var(--terracotta-dark);font-weight:500}
.admin-note{font-size:12.5px;line-height:1.5;color:var(--muted);margin:12px 0 0}
.admin-code{font-family:var(--mono);font-size:11.5px;background:var(--paper-3);border:1px solid var(--line-soft);border-radius:6px;padding:2px 5px;overflow-wrap:anywhere}
.admin-link{color:var(--terracotta-dark);text-decoration:none;border-bottom:1px solid rgba(183,71,39,.35)}
.admin-link:hover{border-bottom-color:var(--terracotta-dark)}
.admin-footer{display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap;font-family:var(--mono);font-size:11px;color:var(--fog);padding:0 2px}
.admin-footer a{color:var(--muted);text-decoration:none}
.admin-footer a:hover{color:var(--ink)}
@media (max-width:640px){
  .admin-head h1{font-size:24px}
  .admin-meta{grid-template-columns:1fr}
  .admin-card{padding:16px 15px 18px}
  .admin-actions .admin-btn{width:100%}
}
</style>
</head>
<body>
<div class="admin-top">
  <a href="<?= bz_h($base) ?>">← Открыть демо</a>
  <span class="eyebrow">Настройки · <?= bz_h($CONFIG['center_name']) ?></span>
</div>

<main class="admin-wrap">
  <div class="admin-head">
    <span class="eyebrow">Публичное демо · настройки</span>
    <h1>Подключение Telegram-бота</h1>
    <p>Добавьте токен от @BotFather — бот сам проверит токен, установит вебхук и начнёт отвечать ученикам в Telegram. Тот же сценарий, что и в веб-демо: запись, свободное время, «Время педагога зарезервировано.» и альтернативы, перенос и отмена.</p>
  </div>

  <?php if ($notices || $errors): ?>
    <div class="admin-alerts">
      <?php foreach ($notices as $notice): ?>
        <div class="admin-alert admin-alert-ok"><?= bz_h($notice) ?></div>
      <?php endforeach; ?>
      <?php foreach ($errors as $error): ?>
        <div class="admin-alert admin-alert-error"><?= bz_h($error) ?></div>
      <?php endforeach; ?>
    </div>
  <?php endif; ?>

  <section class="admin-card">
    <h2>Состояние</h2>
    <div class="admin-status">
      <?php if ($hasToken): ?>
        <span class="admin-badge admin-badge-ok"><i></i>Токен сохранён</span>
        <?php if ($botUrl !== ''): ?>
          <a class="admin-bot-link" href="<?= bz_h($botUrl) ?>" target="_blank" rel="noopener noreferrer">@<?= bz_h($username) ?> →</a>
        <?php endif; ?>
        <?php if ($webhookOk): ?>
          <span class="admin-badge admin-badge-ok"><i></i>Вебхук подключён</span>
        <?php else: ?>
          <span class="admin-badge admin-badge-warn"><i></i>Вебхук не подтверждён</span>
        <?php endif; ?>
      <?php else: ?>
        <span class="admin-badge admin-badge-off"><i></i>Telegram-бот не подключён</span>
      <?php endif; ?>
    </div>

    <div class="admin-meta">
      <div class="admin-meta-item">
        <div class="admin-meta-label">Токен</div>
        <div class="admin-meta-val"><?= $hasToken ? bz_h(bz_mask_token($settings['telegram_bot_token'])) . ' · хранится в базе на сервере' : '—' ?></div>
      </div>
      <div class="admin-meta-item">
        <div class="admin-meta-label">Вебхук Telegram</div>
        <div class="admin-meta-val"><?= bz_h($expectedWebhook) ?></div>
      </div>
      <div class="admin-meta-item">
        <div class="admin-meta-label">Очередь обновлений</div>
        <div class="admin-meta-val"><?= $hasToken ? ((int)$webhookPending . ' · ' . ($webhookOk ? 'адрес совпадает' : 'нужно переподключить')) : '—' ?></div>
      </div>
      <div class="admin-meta-item">
        <div class="admin-meta-label">Уведомления администратору</div>
        <div class="admin-meta-val"><?= $settings['admin_chat_id'] !== '' ? 'chat_id ' . bz_h($settings['admin_chat_id']) : 'не настроены (необязательно)' ?></div>
      </div>
      <div class="admin-meta-item">
        <div class="admin-meta-label">Расписание и записи</div>
        <div class="admin-meta-val"><?= $googleEnabled
            ? 'Google Таблица · <a class="admin-link" href="' . bz_h($googleUrl) . '" target="_blank" rel="noopener noreferrer">открыть →</a>'
            : 'Локальная таблица на сервере (SQLite)' ?></div>
      </div>
      <div class="admin-meta-item">
        <div class="admin-meta-label">Вебхук и публичная таблица</div>
        <div class="admin-meta-val"><?= $googleEnabled ? 'Google Таблица доступна только владельцу и сервисному аккаунту; в публичном демо телефоны скрыты' : 'Демо на сервере: данные общие для посетителей, без телефонов' ?></div>
      </div>
    </div>
    <?php if ($webhookError !== ''): ?>
      <p class="admin-note">Последняя ошибка Telegram: <?= bz_h($webhookError) ?></p>
    <?php endif; ?>
    <?php if ($hasToken && is_array($webhookInfo) && !($webhookInfo['ok'] ?? false)): ?>
      <p class="admin-note">Не удалось запросить getWebhookInfo: <?= bz_h($webhookInfo['description'] ?? 'неизвестная ошибка') ?></p>
    <?php endif; ?>
  </section>

  <section class="admin-card">
    <h2><?= $hasToken ? 'Обновить настройки' : 'Добавить токен' ?></h2>
    <form method="post" action="<?= bz_h($settingsUrl) ?>" autocomplete="off">
      <input type="hidden" name="csrf" value="<?= bz_h($csrf) ?>">
      <div class="admin-field">
        <label for="telegram_token">Токен Telegram-бота</label>
        <input id="telegram_token" name="telegram_token" type="password" placeholder="<?= $hasToken ? 'Оставьте пустым, чтобы не менять сохранённый токен' : '123456789:AA…' ?>" autocomplete="new-password" spellcheck="false" autocapitalize="off">
        <p class="admin-hint">Создайте бота в <a class="admin-link" href="https://t.me/BotFather" target="_blank" rel="noopener noreferrer">@BotFather</a> командой <span class="admin-code">/newbot</span> и скопируйте токен целиком. После сохранения токен не показывается на странице и не попадает в публичное демо.</p>
      </div>
      <div class="admin-field">
        <label for="admin_chat_id">Chat ID администратора для уведомлений <span style="font-weight:400;color:var(--muted)">(необязательно)</span></label>
        <input id="admin_chat_id" name="admin_chat_id" type="text" inputmode="numeric" value="<?= bz_h($settings['admin_chat_id']) ?>" placeholder="например, 123456789">
        <p class="admin-hint">Напишите боту <span class="admin-code">/whoami</span> — он пришлёт ваш chat_id. На этот ID будут приходить уведомления о новых записях, отменах и переносах.</p>
      </div>
      <div class="admin-actions">
        <button class="admin-btn admin-btn-accent" type="submit" name="do" value="save"><?= $hasToken ? 'Сохранить и переподключить' : 'Сохранить и подключить' ?></button>
        <?php if ($hasToken): ?>
          <button class="admin-btn admin-btn-danger" type="submit" name="do" value="disconnect" onclick="return confirm('Отключить Telegram-бота и удалить токен с сайта?');">Отключить и удалить токен</button>
        <?php endif; ?>
      </div>
    </form>
  </section>

  <section class="admin-card">
    <h2>Как это работает</h2>
    <ol class="admin-steps">
      <li>В Telegram откройте <a class="admin-link" href="https://t.me/BotFather" target="_blank" rel="noopener noreferrer">@BotFather</a> → <span class="admin-code">/newbot</span> → задайте имя и username с окончанием <span class="admin-code">bot</span>. Скопируйте выданный токен.</li>
      <li>Вставьте токен в поле выше и нажмите «Сохранить и подключить». Сервер проверит токен через <span class="admin-code">getMe</span>, сохранит его в базе вне веб-корня и установит вебхук <span class="admin-code"><?= bz_h($expectedWebhook) ?></span> с секретным заголовком.</li>
      <li>Откройте своего бота в Telegram<?= $botUrl !== '' ? ' (<a class="admin-link" href="' . bz_h($botUrl) . '" target="_blank" rel="noopener noreferrer">@' . bz_h($username) . '</a>)' : '' ?> и напишите <span class="admin-code">/start</span> — дальше тот же сценарий записи, что и в веб-демо.</li>
      <li><?= $googleEnabled
          ? 'Расписание и записи бот читает и пишет в Google Таблицу (листы «Расписание», «Исключения», «Записи»). Сессии, настройки и уведомления хранятся на сервере.'
          : 'Сейчас расписание и записи хранятся в локальной таблице на сервере.' ?>
      Записи из Telegram в публичном демо показываются без имён («Ученик (Telegram)») и без телефонов.</li>
    </ol>
    <p class="admin-note">Команды бота: <span class="admin-code">/start</span> <span class="admin-code">/book</span> <span class="admin-code">/free</span> <span class="admin-code">/my</span> <span class="admin-code">/help</span> <span class="admin-code">/cancel</span> <span class="admin-code">/whoami</span>. Бот работает 24/7 на хостинге через вебхук — отдельный Python-процесс не нужен.</p>
  </section>

  <div class="admin-footer">
    <span><a href="<?= bz_h($base) ?>">Открыть демо</a></span>
    <span><a href="<?= bz_h($settingsUrl) ?>?logout=1">Выйти из настроек</a></span>
  </div>
</main>
</body>
</html>
