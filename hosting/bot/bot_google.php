<?php
/**
 * Google Sheets как хранилище расписания и записей для публичного демо и Telegram-бота.
 *
 * Включается, если в config.php заданы google_spreadsheet_id и google_credentials_file
 * (путь к JSON сервисного аккаунта вне веб-корня).
 * Листы: «Расписание» (A1:J), «Записи» (A1:N). Сессии, профили, настройки и события
 * остаются в локальной SQLite.
 */
declare(strict_types=1);

const BZ_G_SHEETS_BASE = 'https://sheets.googleapis.com/v4/spreadsheets';
const BZ_G_RANGE_SCHEDULE = "'Расписание'!A1:J5000";
const BZ_G_RANGE_BOOKINGS = "'Записи'!A1:N5000";

function bz_google_enabled(): bool
{
    global $CONFIG;
    $id = trim((string)($CONFIG['google_spreadsheet_id'] ?? ''));
    $file = trim((string)($CONFIG['google_credentials_file'] ?? ''));
    return $id !== '' && $file !== '' && is_file($file) && function_exists('openssl_sign') && function_exists('curl_init');
}

function bz_google_spreadsheet_id(): string
{
    global $CONFIG;
    return trim((string)($CONFIG['google_spreadsheet_id'] ?? ''));
}

function bz_google_b64url(string $data): string
{
    return rtrim(strtr(base64_encode($data), '+/', '-_'), '=');
}

function bz_http_request(string $method, string $url, array $headers = [], ?string $body = null, int $timeout = 20): array
{
    $ch = curl_init($url);
    if ($ch === false) {
        return [0, '', 'не удалось инициализировать curl'];
    }
    curl_setopt_array($ch, [
        CURLOPT_CUSTOMREQUEST => $method,
        CURLOPT_RETURNTRANSFER => true,
        CURLOPT_HTTPHEADER => $headers,
        CURLOPT_CONNECTTIMEOUT => min(8, max(2, $timeout)),
        CURLOPT_TIMEOUT => max(3, $timeout),
    ]);
    if ($body !== null) {
        curl_setopt($ch, CURLOPT_POSTFIELDS, $body);
    }
    $raw = curl_exec($ch);
    $errno = curl_errno($ch);
    $error = (string)curl_error($ch);
    $code = (int)curl_getinfo($ch, CURLINFO_HTTP_CODE);
    curl_close($ch);
    if ($raw === false || $errno !== 0) {
        return [$code, '', $error !== '' ? $error : 'сетевая ошибка'];
    }
    return [$code, (string)$raw, ''];
}

function bz_google_credentials(): array
{
    global $CONFIG;
    $file = trim((string)($CONFIG['google_credentials_file'] ?? ''));
    if ($file === '' || !is_file($file)) {
        throw new RuntimeException('Google: файл сервисного аккаунта не найден');
    }
    $data = json_decode((string)@file_get_contents($file), true);
    if (!is_array($data) || empty($data['client_email']) || empty($data['private_key'])) {
        throw new RuntimeException('Google: некорректный JSON сервисного аккаунта');
    }
    return $data;
}

function bz_google_access_token(): string
{
    global $CONFIG;
    $dataDir = dirname((string)$CONFIG['db_path']);
    $cacheFile = $dataDir . '/google-token-cache.json';
    if (is_file($cacheFile)) {
        $cache = json_decode((string)@file_get_contents($cacheFile), true);
        if (is_array($cache) && !empty($cache['access_token']) && (int)($cache['expires_at'] ?? 0) > time() + 90) {
            return (string)$cache['access_token'];
        }
    }
    $cred = bz_google_credentials();
    $tokenUri = (string)($cred['token_uri'] ?? 'https://oauth2.googleapis.com/token');
    $now = time();
    $header = bz_google_b64url((string)json_encode(['alg' => 'RS256', 'typ' => 'JWT'], JSON_UNESCAPED_SLASHES));
    $claims = bz_google_b64url((string)json_encode([
        'iss' => (string)$cred['client_email'],
        'scope' => 'https://www.googleapis.com/auth/spreadsheets',
        'aud' => $tokenUri,
        'iat' => $now,
        'exp' => $now + 3600,
    ], JSON_UNESCAPED_SLASHES));
    $signingInput = $header . '.' . $claims;
    $privateKey = openssl_pkey_get_private(str_replace('\\n', "\n", (string)$cred['private_key']));
    if ($privateKey === false) {
        throw new RuntimeException('Google: не удалось прочитать private_key сервисного аккаунта');
    }
    $signature = '';
    if (!openssl_sign($signingInput, $signature, $privateKey, OPENSSL_ALGO_SHA256)) {
        throw new RuntimeException('Google: не удалось подписать JWT');
    }
    $jwt = $signingInput . '.' . bz_google_b64url($signature);
    [$status, $raw, $error] = bz_http_request(
        'POST',
        $tokenUri,
        ['Content-Type: application/x-www-form-urlencoded', 'Accept: application/json'],
        http_build_query(['grant_type' => 'urn:ietf:params:oauth:grant-type:jwt-bearer', 'assertion' => $jwt]),
        15
    );
    if ($error !== '' || $status < 200 || $status >= 300) {
        throw new RuntimeException('Google OAuth: не удалось получить токен (HTTP ' . $status . ($error !== '' ? ': ' . $error : '') . ')');
    }
    $data = json_decode($raw, true);
    if (!is_array($data) || empty($data['access_token'])) {
        throw new RuntimeException('Google OAuth: некорректный ответ');
    }
    $cache = ['access_token' => (string)$data['access_token'], 'expires_at' => time() + (int)($data['expires_in'] ?? 3600)];
    @file_put_contents($cacheFile, json_encode($cache), LOCK_EX);
    @chmod($cacheFile, 0600);
    return $cache['access_token'];
}

function bz_google_api(string $method, string $path, string $query = '', ?array $jsonBody = null): array
{
    $url = BZ_G_SHEETS_BASE . '/' . rawurlencode(bz_google_spreadsheet_id()) . $path . ($query !== '' ? '?' . $query : '');
    $headers = ['Authorization: Bearer ' . bz_google_access_token(), 'Accept: application/json'];
    $body = null;
    if ($jsonBody !== null) {
        $headers[] = 'Content-Type: application/json';
        $body = (string)json_encode($jsonBody, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES);
    }
    [$status, $raw, $error] = bz_http_request($method, $url, $headers, $body, 20);
    if ($error !== '') {
        throw new RuntimeException('Нет связи с Google Sheets: ' . $error);
    }
    $data = json_decode($raw, true);
    if ($status < 200 || $status >= 300 || !is_array($data)) {
        $message = is_array($data) ? (string)($data['error']['message'] ?? $data['error'] ?? ('HTTP ' . $status)) : ('HTTP ' . $status);
        throw new RuntimeException('Google Sheets API: ' . $message);
    }
    return $data;
}

function bz_google_values_get(string $range): array
{
    $data = bz_google_api('GET', '/values/' . rawurlencode($range), 'valueRenderOption=FORMATTED_VALUE');
    $rows = $data['values'] ?? [];
    return is_array($rows) ? $rows : [];
}

function bz_google_batch_get(array $ranges): array
{
    $query = 'valueRenderOption=FORMATTED_VALUE';
    foreach ($ranges as $range) {
        $query .= '&ranges=' . rawurlencode($range);
    }
    $data = bz_google_api('GET', '/values:batchGet', $query);
    $valueRanges = $data['valueRanges'] ?? [];
    $out = [];
    foreach ($ranges as $i => $_range) {
        $rows = $valueRanges[$i]['values'] ?? [];
        $out[] = is_array($rows) ? $rows : [];
    }
    return $out;
}

function bz_g_cell(array $row, int $index, string $default = ''): string
{
    if (!array_key_exists($index, $row)) {
        return $default;
    }
    $value = $row[$index];
    if (is_float($value) && floor($value) === $value) {
        $value = (int)$value;
    }
    $text = trim((string)$value);
    return $text !== '' ? $text : $default;
}

function bz_g_parse_date($value): ?string
{
    $text = trim((string)$value);
    if ($text === '') {
        return null;
    }
    $parts = preg_split('/[ T]/', $text);
    $text = rtrim((string)($parts[0] ?? ''), ',');
    foreach (['Y-m-d', 'd.m.Y', 'd.m.y', 'd/m/Y', 'd-m-Y', 'm/d/Y'] as $format) {
        $dt = DateTimeImmutable::createFromFormat('!' . $format, $text);
        $errors = DateTimeImmutable::getLastErrors();
        $ok = $dt !== false && ($errors === false || (($errors['warning_count'] ?? 0) === 0 && ($errors['error_count'] ?? 0) === 0));
        if ($ok) {
            return $dt->format('Y-m-d');
        }
    }
    return null;
}

function bz_g_parse_time($value): ?int
{
    $text = trim((string)$value);
    if (preg_match('/^(\d{1,2}):(\d{2})(?::\d{2})?$/', $text, $m)) {
        $hour = (int)$m[1];
        $minute = (int)$m[2];
        if ($hour <= 23 && $minute <= 59) {
            return $hour * 60 + $minute;
        }
    }
    return null;
}

function bz_g_parse_weekday($value): ?int
{
    static $map = [
        'пн' => 0, 'понедельник' => 0, 'mon' => 0, 'monday' => 0, '1' => 0,
        'вт' => 1, 'вторник' => 1, 'tue' => 1, 'tuesday' => 1, '2' => 1,
        'ср' => 2, 'среда' => 2, 'wed' => 2, 'wednesday' => 2, '3' => 2,
        'чт' => 3, 'четверг' => 3, 'thu' => 3, 'thursday' => 3, '4' => 3,
        'пт' => 4, 'пятница' => 4, 'fri' => 4, 'friday' => 4, '5' => 4,
        'сб' => 5, 'суббота' => 5, 'sat' => 5, 'saturday' => 5, '6' => 5,
        'вс' => 6, 'воскресенье' => 6, 'sun' => 6, 'sunday' => 6, '7' => 6,
    ];
    $key = bz_norm($value);
    return $map[$key] ?? null;
}

function bz_google_load_templates(): array
{
    static $cache = null;
    if ($cache !== null) {
        return $cache;
    }
    $rows = bz_google_values_get(BZ_G_RANGE_SCHEDULE);
    $out = [];
    $seen = [];
    $count = count($rows);
    for ($i = 1; $i < $count; $i++) {
        $row = is_array($rows[$i]) ? $rows[$i] : [];
        if (!array_filter($row, fn($v) => trim((string)$v) !== '')) {
            continue;
        }
        $teacher = bz_g_cell($row, 1);
        $subject = bz_g_cell($row, 2);
        $weekday = bz_g_parse_weekday(bz_g_cell($row, 3));
        $start = bz_g_parse_time(bz_g_cell($row, 4));
        $end = bz_g_parse_time(bz_g_cell($row, 5));
        if ($teacher === '' || $subject === '' || $weekday === null || $start === null || $end === null || $end <= $start) {
            error_log('[bot-zapisi-demo] Google «Расписание», строка ' . ($i + 1) . ' пропущена: проверьте педагога, предмет, день, начало и конец.');
            continue;
        }
        $id = bz_g_cell($row, 0, 'auto-' . ($i + 1));
        if (isset($seen[$id])) {
            $id .= '-' . ($i + 1);
        }
        $seen[$id] = true;
        $duration = (int)bz_g_cell($row, 6, '60');
        if ($duration <= 0) {
            $duration = 60;
        }
        $out[] = [
            'id' => $id,
            'teacher' => $teacher,
            'subject' => $subject,
            'weekday' => $weekday,
            'start_min' => $start,
            'end_min' => $end,
            'duration_min' => $duration,
            'format' => bz_g_cell($row, 7),
            'price' => bz_g_cell($row, 8),
            'status' => bz_g_cell($row, 9, 'работает'),
            'teacher_key' => bz_norm($teacher),
            'subject_key' => bz_norm($subject),
        ];
    }
    $cache = $out;
    return $out;
}

function bz_g_make_booking(array $row, int $sheetRow): ?array
{
    $date = bz_g_parse_date(bz_g_cell($row, 2));
    $start = bz_g_parse_time(bz_g_cell($row, 3));
    $teacher = bz_g_cell($row, 5);
    if ($date === null || $start === null || $teacher === '') {
        error_log('[bot-zapisi-demo] Google «Записи», строка ' . $sheetRow . ' пропущена: проверьте дату, время и педагога.');
        return null;
    }
    $duration = (int)bz_g_cell($row, 4, '60');
    if ($duration <= 0) {
        $duration = 60;
    }
    $chat = bz_g_cell($row, 10);
    if (preg_match('/^-?\d+\.0$/', $chat)) {
        $chat = substr($chat, 0, -2);
    }
    $subject = bz_g_cell($row, 6);
    $status = bz_g_cell($row, 11, 'подтверждена');
    $b = [
        'id' => bz_g_cell($row, 0, 'ROW' . $sheetRow),
        'created_at' => bz_g_cell($row, 1),
        'date' => $date,
        'start_min' => $start,
        'duration_min' => $duration,
        'teacher' => $teacher,
        'subject' => $subject,
        'format' => bz_g_cell($row, 7),
        'student_name' => bz_g_cell($row, 8),
        'phone' => bz_g_cell($row, 9),
        'chat_id' => $chat,
        'status' => $status,
        'updated_at' => bz_g_cell($row, 12),
        'comment' => bz_g_cell($row, 13),
        'row' => $sheetRow,
    ];
    $b['teacher_key'] = bz_norm($b['teacher']);
    $b['subject_key'] = bz_norm($b['subject']);
    $b['active'] = bz_is_active_booking_status($b['status']);
    $b['end_min'] = $b['start_min'] + max(1, $b['duration_min']);
    return $b;
}

function bz_google_load_bookings(): array
{
    $rows = bz_google_values_get(BZ_G_RANGE_BOOKINGS);
    $out = [];
    $count = count($rows);
    for ($i = 1; $i < $count; $i++) {
        $row = is_array($rows[$i]) ? $rows[$i] : [];
        if (!array_filter($row, fn($v) => trim((string)$v) !== '')) {
            continue;
        }
        $b = bz_g_make_booking($row, $i + 1);
        if ($b !== null) {
            $out[] = $b;
        }
    }
    return $out;
}

function bz_google_lock()
{
    global $CONFIG;
    $dir = dirname((string)$CONFIG['db_path']);
    $fp = @fopen($dir . '/google-sheets.lock', 'c');
    if ($fp === false) {
        throw new RuntimeException('Не удалось открыть lock-файл Google Sheets');
    }
    if (!flock($fp, LOCK_EX)) {
        fclose($fp);
        throw new RuntimeException('Не удалось захватить блокировку Google Sheets');
    }
    return $fp;
}

function bz_google_unlock($fp): void
{
    if (is_resource($fp)) {
        flock($fp, LOCK_UN);
        fclose($fp);
    }
}

function bz_google_booking_row(array $b): array
{
    return [
        (string)$b['id'],
        (string)$b['created_at'],
        (string)$b['date'],
        bz_min_to_time((int)$b['start_min']),
        (string)(int)$b['duration_min'],
        (string)$b['teacher'],
        (string)$b['subject'],
        (string)$b['format'],
        (string)$b['student_name'],
        (string)$b['phone'],
        (string)$b['chat_id'],
        (string)$b['status'],
        (string)$b['updated_at'],
        (string)$b['comment'],
    ];
}

function bz_google_append_booking(array $b): void
{
    $range = "'Записи'!A1:N1";
    bz_google_api(
        'POST',
        '/values/' . rawurlencode($range) . ':append',
        'valueInputOption=RAW&insertDataOption=INSERT_ROWS',
        ['values' => [bz_google_booking_row($b)]]
    );
}

function bz_google_update_booking(array $b): void
{
    if (empty($b['row'])) {
        throw new RuntimeException('Google: не известна строка листа для записи ' . (string)($b['id'] ?? '?'));
    }
    $rowNumber = (int)$b['row'];
    $range = "'Записи'!A{$rowNumber}:N{$rowNumber}";
    bz_google_api('PUT', '/values/' . rawurlencode($range), 'valueInputOption=RAW', ['values' => [bz_google_booking_row($b)]]);
}

function bz_google_new_id(array $bookings): string
{
    $ids = [];
    foreach ($bookings as $b) {
        $ids[(string)$b['id']] = true;
    }
    $alphabet = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789';
    for ($attempt = 0; $attempt < 50; $attempt++) {
        $id = '';
        for ($i = 0; $i < 6; $i++) {
            $id .= $alphabet[random_int(0, strlen($alphabet) - 1)];
        }
        if (!isset($ids[$id])) {
            return $id;
        }
    }
    throw new RuntimeException('Не удалось сгенерировать номер записи');
}

function bz_google_resolve_conflicts(array &$bookings, DateTimeImmutable $now): array
{
    $changed = $now->format('Y-m-d H:i:s');
    $accepted = [];
    $cancelled = [];
    foreach ($bookings as $idx => $b) {
        if (!$b['active']) {
            continue;
        }
        $conflict = null;
        foreach ($accepted as $a) {
            if ($a['teacher_key'] === $b['teacher_key'] && bz_booking_overlaps_booking($a, $b)) {
                $conflict = $a;
                break;
            }
        }
        if ($conflict === null) {
            $accepted[] = $b;
            continue;
        }
        $b['status'] = BZ_CANCELLED_STATUS;
        $b['updated_at'] = $changed;
        $b['comment'] = bz_append_comment((string)$b['comment'], 'Автоотмена: время педагога уже занято');
        $b['active'] = false;
        bz_google_update_booking($b);
        $bookings[$idx] = $b;
        $cancelled[] = $b['id'];
        error_log('[bot-zapisi-demo] дубль записи ' . $b['id'] . ' автоотменён в пользу ' . $conflict['id']);
    }
    return $cancelled;
}

function bz_google_atomic_book(array $slot, string $name, string $phone, string $chat, DateTimeImmutable $now): array
{
    $lock = bz_google_lock();
    try {
        $bookings = bz_google_load_bookings();

        $same = bz_same_booking_conflict($slot, $chat, $bookings);
        if ($same !== null) {
            return ['status' => 'already_booked', 'booking' => $same, 'existing' => $same];
        }
        $own = bz_find_student_conflict($slot, $chat, $bookings);
        if ($own !== null) {
            return ['status' => 'student_busy', 'booking' => null, 'existing' => $own];
        }
        $conflict = bz_teacher_conflict($slot, $bookings);
        if ($conflict !== null) {
            return ['status' => 'teacher_busy', 'booking' => null, 'existing' => $conflict];
        }

        $created = $now->format('Y-m-d H:i:s');
        $id = bz_google_new_id($bookings);
        $booking = [
            'id' => $id,
            'created_at' => $created,
            'date' => $slot['date'],
            'start_min' => $slot['start_min'],
            'duration_min' => $slot['duration_min'],
            'teacher' => $slot['teacher'],
            'subject' => $slot['subject'],
            'format' => $slot['format'],
            'student_name' => $name,
            'phone' => $phone,
            'chat_id' => $chat,
            'status' => BZ_ACTIVE_STATUS,
            'updated_at' => $created,
            'comment' => '',
        ];
        bz_google_append_booking($booking);

        $fresh = bz_google_load_bookings();
        bz_google_resolve_conflicts($fresh, $now);
        $freshMe = null;
        foreach ($fresh as $b) {
            if ($b['id'] === $id) {
                $freshMe = $b;
                break;
            }
        }
        if ($freshMe === null) {
            throw new RuntimeException('Запись ' . $id . ' не найдена в Google Таблице после добавления');
        }
        if ($freshMe['active']) {
            return ['status' => 'booked', 'booking' => $freshMe, 'existing' => null];
        }
        $winner = null;
        foreach ($fresh as $b) {
            if ($b['active'] && $b['teacher_key'] === $slot['teacher_key'] && bz_booking_overlaps_slot($b, $slot)) {
                $winner = $b;
                break;
            }
        }
        return ['status' => 'teacher_busy', 'booking' => null, 'existing' => $winner ?? $freshMe];
    } finally {
        bz_google_unlock($lock);
    }
}

function bz_google_atomic_reschedule(string $oldId, string $chat, array $newSlot, DateTimeImmutable $now): array
{
    $lock = bz_google_lock();
    try {
        $bookings = bz_google_load_bookings();
        $old = null;
        foreach ($bookings as $b) {
            if ($b['id'] === $oldId) {
                $old = $b;
                break;
            }
        }
        if ($old === null || $old['chat_id'] !== $chat) {
            return ['status' => 'not_found', 'booking' => null, 'existing' => null, 'previous' => null];
        }
        if (!$old['active']) {
            return ['status' => 'inactive', 'booking' => $old, 'existing' => null, 'previous' => null];
        }
        $others = array_values(array_filter($bookings, fn($b) => $b['id'] !== $old['id']));
        $own = bz_find_student_conflict($newSlot, $chat, $others);
        if ($own !== null) {
            return ['status' => 'student_busy', 'booking' => $old, 'existing' => $own, 'previous' => null];
        }
        $conflict = bz_teacher_conflict($newSlot, $others);
        if ($conflict !== null) {
            return ['status' => 'teacher_busy', 'booking' => $old, 'existing' => $conflict, 'previous' => null];
        }

        $changed = $now->format('Y-m-d H:i:s');
        $newId = bz_google_new_id($bookings);
        $savedComment = (string)$old['comment'];
        $savedUpdated = (string)$old['updated_at'];
        $newBooking = [
            'id' => $newId,
            'created_at' => $changed,
            'date' => $newSlot['date'],
            'start_min' => $newSlot['start_min'],
            'duration_min' => $newSlot['duration_min'],
            'teacher' => $newSlot['teacher'],
            'subject' => $newSlot['subject'],
            'format' => $newSlot['format'],
            'student_name' => $old['student_name'],
            'phone' => $old['phone'],
            'chat_id' => $chat,
            'status' => BZ_ACTIVE_STATUS,
            'updated_at' => $changed,
            'comment' => 'Перенос записи ' . $old['id'],
        ];
        $old['status'] = BZ_RESCHEDULED_STATUS;
        $old['updated_at'] = $changed;
        $old['comment'] = bz_append_comment((string)$old['comment'], 'Перенесена в ' . $newId);
        bz_google_update_booking($old);
        bz_google_append_booking($newBooking);

        $fresh = bz_google_load_bookings();
        bz_google_resolve_conflicts($fresh, $now);
        $freshNew = null;
        $freshOld = null;
        foreach ($fresh as $b) {
            if ($b['id'] === $newId) {
                $freshNew = $b;
            }
            if ($b['id'] === $old['id']) {
                $freshOld = $b;
            }
        }
        if ($freshNew !== null && $freshNew['active']) {
            return ['status' => 'booked', 'booking' => $freshNew, 'existing' => null, 'previous' => $freshOld ?? $old];
        }

        // Перенос не состоялся (время перехватили) — возвращаем старую запись в силу.
        if ($freshOld !== null) {
            $freshOld['status'] = BZ_ACTIVE_STATUS;
            $freshOld['updated_at'] = $savedUpdated !== '' ? $savedUpdated : $changed;
            $freshOld['comment'] = $savedComment;
            $freshOld['active'] = true;
            bz_google_update_booking($freshOld);
            $after = bz_google_load_bookings();
            bz_google_resolve_conflicts($after, $now);
            foreach ($after as $b) {
                if ($b['id'] === $old['id']) {
                    $freshOld = $b;
                    break;
                }
            }
        }
        $winner = null;
        foreach ($fresh as $b) {
            if ($b['active'] && $b['teacher_key'] === $newSlot['teacher_key'] && bz_booking_overlaps_slot($b, $newSlot)) {
                $winner = $b;
                break;
            }
        }
        return ['status' => 'teacher_busy', 'booking' => $freshOld, 'existing' => $winner, 'previous' => $freshOld];
    } finally {
        bz_google_unlock($lock);
    }
}

function bz_google_cancel_booking(string $id, string $chat, DateTimeImmutable $now): array
{
    $lock = bz_google_lock();
    try {
        $bookings = bz_google_load_bookings();
        $old = null;
        foreach ($bookings as $b) {
            if ($b['id'] === $id) {
                $old = $b;
                break;
            }
        }
        if ($old === null || $old['chat_id'] !== $chat) {
            return ['status' => 'not_found', 'booking' => null];
        }
        if (!$old['active']) {
            return ['status' => 'inactive', 'booking' => $old];
        }
        $changed = $now->format('Y-m-d H:i:s');
        $old['status'] = BZ_CANCELLED_STATUS;
        $old['updated_at'] = $changed;
        $old['comment'] = bz_append_comment((string)$old['comment'], 'Отменена учеником');
        $old['active'] = false;
        bz_google_update_booking($old);
        return ['status' => 'cancelled', 'booking' => $old];
    } finally {
        bz_google_unlock($lock);
    }
}
