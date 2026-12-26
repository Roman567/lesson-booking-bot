<?php
/**
 * HTTP-точка входа публичного демо и Telegram-вебхука.
 *
 * Через .htaccess:
 *   POST api/message         {chat_id, text}
 *   POST api/callback        {chat_id, data}
 *   GET  api/overview
 *   POST telegram/webhook    обновления от Telegram (секретный заголовок)
 */
declare(strict_types=1);

require __DIR__ . '/bot_core.php';

try {
    $pdo = bz_db();
    bz_maybe_cleanup($pdo);

    $action = isset($_GET['action']) ? (string)$_GET['action'] : '';
    header('Content-Type: application/json; charset=utf-8');
    header('Cache-Control: no-store, no-cache, must-revalidate');
    header('X-Content-Type-Options: nosniff');

    if ($action === 'overview') {
        echo json_encode(bz_overview($pdo, $CONFIG), JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES);
        exit;
    }

    if ($action === 'telegram') {
        $settings = bz_get_settings($pdo);
        $token = $settings['telegram_bot_token'];
        $secret = $settings['telegram_webhook_secret'];
        if ($token === '' || $secret === '') {
            http_response_code(404);
            echo json_encode(['ok' => false]);
            exit;
        }
        $header = isset($_SERVER['HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN'])
            ? (string)$_SERVER['HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN']
            : '';
        if ($header === '' || !hash_equals($secret, $header)) {
            http_response_code(403);
            echo json_encode(['ok' => false]);
            exit;
        }
        $raw = file_get_contents('php://input', false, null, 0, 262144);
        $update = json_decode($raw !== false ? $raw : '{}', true);
        if (is_array($update)) {
            bz_handle_telegram_update($pdo, $CONFIG, $update);
        }
        echo json_encode(['ok' => true]);
        exit;
    }

    if ($action !== 'message' && $action !== 'callback') {
        http_response_code(404);
        echo json_encode(['error' => 'Неизвестное действие'], JSON_UNESCAPED_UNICODE);
        exit;
    }

    $raw = file_get_contents('php://input', false, null, 0, 8192);
    $payload = json_decode($raw !== false ? $raw : '{}', true);
    if (!is_array($payload)) {
        $payload = [];
    }
    $chat = isset($payload['chat_id']) ? trim((string)$payload['chat_id']) : '';
    if ($chat === '' || !preg_match('/^[A-Za-z0-9._-]{4,64}$/', $chat)) {
        http_response_code(400);
        echo json_encode(['error' => 'Не передан или некорректен chat_id'], JSON_UNESCAPED_UNICODE);
        exit;
    }

    if ($action === 'message') {
        $text = isset($payload['text']) ? mb_substr((string)$payload['text'], 0, 1000, 'UTF-8') : '';
        $firstName = isset($payload['first_name']) ? mb_substr((string)$payload['first_name'], 0, 40, 'UTF-8') : '';
        $reply = bz_handle_message($pdo, $CONFIG, $chat, $text, $firstName);
    } else {
        $data = isset($payload['data']) ? mb_substr((string)$payload['data'], 0, 200, 'UTF-8') : '';
        $reply = bz_handle_callback($pdo, $CONFIG, $chat, $data);
    }
    echo json_encode($reply, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES);
} catch (Throwable $e) {
    error_log('[bot-zapisi-demo] ' . $e->getMessage() . ' @ ' . $e->getFile() . ':' . $e->getLine());
    http_response_code(500);
    header('Content-Type: application/json; charset=utf-8');
    echo json_encode(['error' => 'Внутренняя ошибка демо. Попробуйте ещё раз.'], JSON_UNESCAPED_UNICODE);
}
