<?php
/**
 * Ядро публичного демо бота записи (aiacademiya.ru/demo/book-lesson/):
 * конфигурация, SQLite, слоты, сценарий, настройки Telegram и вебхук.
 * PHP 8.1+ (на хостинге 8.2), PDO SQLite, без внешних зависимостей.
 *
 * API (через .htaccess):
 *   POST api/message   {chat_id, text}
 *   POST api/callback  {chat_id, data}
 *   GET  api/overview
 *
 * Данные демо хранятся в SQLite вне веб-корня. Публичное демо:
 * телефоны и chat_id посетителей не отдаются в overview, события — без персданных,
 * старые записи автоматически вычищаются.
 */
declare(strict_types=1);

ini_set('display_errors', '0');
ini_set('log_errors', '1');
error_reporting(E_ALL);

$BZ_DEFAULTS = [
    'center_name' => 'Центр «Маяк»',
    'center_contact' => '@mayak_admin',
    'center_address' => 'Москва, ул. Лесная, 7 (вход со двора)',
    'timezone' => 'Europe/Moscow',
    'horizon_days' => 14,
    'min_lead_minutes' => 60,
    'slot_page_size' => 6,
    'alternatives_limit' => 3,
    'db_path' => getenv('BOT_DEMO_DB') ?: sys_get_temp_dir() . '/bot-zapisi-demo.sqlite3',
    'public_url' => getenv('BOT_PUBLIC_URL') ?: 'https://aiacademiya.ru/demo/book-lesson/',
    'admin_key' => getenv('BOT_ADMIN_KEY') ?: '',
];
$BZ_LOCAL = is_file(__DIR__ . '/config.php') ? require __DIR__ . '/config.php' : [];
$CONFIG = array_merge($BZ_DEFAULTS, is_array($BZ_LOCAL) ? $BZ_LOCAL : []);
if (getenv('BOT_DEMO_DB')) {
    $CONFIG['db_path'] = getenv('BOT_DEMO_DB');
}
if (getenv('BOT_PUBLIC_URL')) {
    $CONFIG['public_url'] = getenv('BOT_PUBLIC_URL');
}
if (getenv('BOT_ADMIN_KEY')) {
    $CONFIG['admin_key'] = getenv('BOT_ADMIN_KEY');
}
$CONFIG['public_url'] = rtrim((string)$CONFIG['public_url'], '/') . '/';
date_default_timezone_set((string)$CONFIG['timezone']);

const BZ_RESERVED_PHRASE = 'Время педагога зарезервировано.';
const BZ_ACTIVE_STATUS = 'подтверждена';
const BZ_CANCELLED_STATUS = 'отменена';
const BZ_RESCHEDULED_STATUS = 'перенесена';

// ============================================================================
// Время, строки, телефоны
// ============================================================================

function bz_now(): DateTimeImmutable
{
    global $CONFIG;
    return new DateTimeImmutable('now', new DateTimeZone((string)$CONFIG['timezone']));
}

function bz_norm($value): string
{
    $text = str_replace('ё', 'е', (string)$value);
    $text = str_replace('Ё', 'Е', $text);
    $text = preg_replace('/\s+/u', ' ', trim($text)) ?? '';
    return mb_strtolower($text, 'UTF-8');
}

function bz_is_active_template($status): bool
{
    $s = bz_norm($status);
    $inactive = ['выходной', 'не работает', 'нет', '0', 'false', 'выкл', 'архив', 'отключено', 'отключена'];
    $active = ['', 'работает', 'активна', 'активен', 'активно', 'да', 'yes', '1', 'true', 'вкл'];
    if (in_array($s, $inactive, true)) {
        return false;
    }
    return in_array($s, $active, true);
}

function bz_is_active_booking_status($status): bool
{
    return in_array(
        bz_norm($status),
        ['подтверждена', 'подтвержден', 'записан', 'записана', 'активна', 'активен'],
        true
    );
}

function bz_time_to_min($hhmm): int
{
    if (preg_match('/^(\d{1,2}):(\d{2})$/', trim((string)$hhmm), $m)) {
        return ((int)$m[1]) * 60 + ((int)$m[2]);
    }
    return 0;
}

function bz_min_to_time(int $minutes): string
{
    $minutes = max(0, $minutes);
    return sprintf('%02d:%02d', intdiv($minutes, 60), $minutes % 60);
}

function bz_weekday_short(string $date): string
{
    static $days = ['пн', 'вт', 'ср', 'чт', 'пт', 'сб', 'вс'];
    $dow = (int)(new DateTimeImmutable($date))->format('N') - 1;
    return $days[$dow];
}

function bz_date_short(string $date): string
{
    return (new DateTimeImmutable($date))->format('d.m') . ', ' . bz_weekday_short($date);
}

function bz_date_full(string $date): string
{
    return (new DateTimeImmutable($date))->format('d.m.Y') . ', ' . bz_weekday_short($date);
}

function bz_dt(string $date, int $minutes, DateTimeZone $tz): DateTimeImmutable
{
    return new DateTimeImmutable($date . ' ' . bz_min_to_time($minutes), $tz);
}

function bz_sha_slot(string $templateId, string $date, int $startMin): string
{
    return substr(sha1($templateId . '|' . $date . '|' . bz_min_to_time($startMin)), 0, 10);
}

function bz_subject_token(string $subject): string
{
    return substr(sha1('subject|' . bz_norm($subject)), 0, 8);
}

function bz_normalize_name($raw): ?string
{
    $name = preg_replace('/\s+/u', ' ', trim(str_replace("\n", ' ', (string)$raw))) ?? '';
    $len = mb_strlen($name, 'UTF-8');
    if ($len < 2 || $len > 80) {
        return null;
    }
    if (!preg_match('/\p{L}/u', $name)) {
        return null;
    }
    if (preg_match('/^[\d\s+()\-]+$/u', $name)) {
        return null;
    }
    return $name;
}

function bz_normalize_phone($raw): ?string
{
    $digits = preg_replace('/\D+/', '', (string)$raw) ?? '';
    $len = strlen($digits);
    if ($len < 10 || $len > 15) {
        return null;
    }
    if ($len === 11 && $digits[0] === '8') {
        $digits = '7' . substr($digits, 1);
    } elseif ($len === 10) {
        $digits = '7' . $digits;
    }
    return '+' . $digits;
}

function bz_format_phone(string $phone): string
{
    $digits = preg_replace('/\D+/', '', $phone) ?? '';
    if (strlen($digits) === 11 && $digits[0] === '7') {
        return '+7 ' . substr($digits, 1, 3) . ' ' . substr($digits, 4, 3) . '-' . substr($digits, 7, 2) . '-' . substr($digits, 9, 2);
    }
    return $digits !== '' ? '+' . $digits : $phone;
}

function bz_append_comment(string $existing, string $addition): string
{
    $existing = trim($existing);
    $addition = trim($addition);
    if ($existing === '') {
        return mb_substr($addition, 0, 500, 'UTF-8');
    }
    if ($addition === '') {
        return $existing;
    }
    return mb_substr($existing . '; ' . $addition, 0, 500, 'UTF-8');
}

function bz_cmp_tuple(array $a, array $b): int
{
    $n = min(count($a), count($b));
    for ($i = 0; $i < $n; $i++) {
        $c = $a[$i] <=> $b[$i];
        if ($c !== 0) {
            return $c;
        }
    }
    return count($a) <=> count($b);
}

// ============================================================================
// База данных
// ============================================================================

function bz_db(): PDO
{
    global $CONFIG;
    static $pdo = null;
    if ($pdo instanceof PDO) {
        return $pdo;
    }
    $path = (string)$CONFIG['db_path'];
    $dir = dirname($path);
    if (!is_dir($dir)) {
        @mkdir($dir, 0700, true);
    }
    $pdo = new PDO('sqlite:' . $path, null, null, [
        PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION,
        PDO::ATTR_DEFAULT_FETCH_MODE => PDO::FETCH_ASSOC,
    ]);
    $pdo->exec('PRAGMA busy_timeout = 10000');
    $pdo->exec('PRAGMA journal_mode = WAL');
    bz_init_schema($pdo);
    if ((int)$pdo->query('SELECT COUNT(*) FROM templates')->fetchColumn() === 0) {
        bz_seed_templates($pdo);
    }
    return $pdo;
}

function bz_init_schema(PDO $pdo): void
{
    $pdo->exec(
        'CREATE TABLE IF NOT EXISTS templates (
            id TEXT PRIMARY KEY,
            teacher TEXT NOT NULL,
            subject TEXT NOT NULL,
            weekday INTEGER NOT NULL,
            start TEXT NOT NULL,
            end TEXT NOT NULL,
            duration_min INTEGER NOT NULL DEFAULT 60,
            format TEXT NOT NULL DEFAULT "",
            price TEXT NOT NULL DEFAULT "",
            status TEXT NOT NULL DEFAULT "работает"
        )'
    );
    $pdo->exec(
        'CREATE TABLE IF NOT EXISTS bookings (
            id TEXT PRIMARY KEY,
            created_at TEXT NOT NULL,
            date TEXT NOT NULL,
            start TEXT NOT NULL,
            duration_min INTEGER NOT NULL DEFAULT 60,
            teacher TEXT NOT NULL,
            subject TEXT NOT NULL DEFAULT "",
            format TEXT NOT NULL DEFAULT "",
            student_name TEXT NOT NULL,
            phone TEXT NOT NULL,
            chat_id TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT "подтверждена",
            updated_at TEXT NOT NULL DEFAULT "",
            comment TEXT NOT NULL DEFAULT ""
        )'
    );
    $pdo->exec('CREATE INDEX IF NOT EXISTS idx_bz_bookings_chat ON bookings(chat_id)');
    $pdo->exec('CREATE INDEX IF NOT EXISTS idx_bz_bookings_date ON bookings(date)');
    $pdo->exec(
        'CREATE TABLE IF NOT EXISTS sessions (
            chat_id TEXT PRIMARY KEY,
            state TEXT NOT NULL DEFAULT "idle",
            data TEXT NOT NULL DEFAULT "{}",
            updated_at INTEGER NOT NULL
        )'
    );
    $pdo->exec(
        'CREATE TABLE IF NOT EXISTS profiles (
            chat_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            phone TEXT NOT NULL,
            updated_at INTEGER NOT NULL
        )'
    );
    $pdo->exec(
        'CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT NOT NULL,
            text TEXT NOT NULL
        )'
    );
    $pdo->exec(
        'CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )'
    );
}

function bz_seed_templates(PDO $pdo): void
{
    $demos = [
        ['math-anna-mon', 'Анна Петрова', 'Математика', 0, '15:00', '19:00', 60, 'офлайн', '1 500 ₽', 'работает'],
        ['math-anna-wed', 'Анна Петрова', 'Математика', 2, '15:00', '19:00', 60, 'офлайн', '1 500 ₽', 'работает'],
        ['math-anna-fri', 'Анна Петрова', 'Математика', 4, '15:00', '19:00', 60, 'офлайн', '1 500 ₽', 'работает'],
        ['math-anna-sat', 'Анна Петрова', 'Математика', 5, '10:00', '14:00', 60, 'офлайн', '1 500 ₽', 'работает'],
        ['phys-igor-tue', 'Игорь Соколов', 'Физика', 1, '16:00', '20:00', 60, 'онлайн', '1 400 ₽', 'работает'],
        ['phys-igor-thu', 'Игорь Соколов', 'Физика', 3, '16:00', '20:00', 60, 'онлайн', '1 400 ₽', 'работает'],
        ['eng-maria-mon', 'Мария Лебедева', 'Английский язык', 0, '17:00', '21:00', 60, 'онлайн', '1 300 ₽', 'работает'],
        ['eng-maria-wed', 'Мария Лебедева', 'Английский язык', 2, '17:00', '21:00', 60, 'онлайн', '1 300 ₽', 'работает'],
        ['eng-maria-sat', 'Мария Лебедева', 'Английский язык', 5, '11:00', '15:00', 60, 'онлайн', '1 300 ₽', 'работает'],
        ['rus-olga-tue', 'Ольга Смирнова', 'Русский язык', 1, '15:00', '19:00', 60, 'офлайн', '1 400 ₽', 'работает'],
        ['rus-olga-thu', 'Ольга Смирнова', 'Русский язык', 3, '15:00', '19:00', 60, 'офлайн', '1 400 ₽', 'работает'],
        ['inf-igor-fri', 'Игорь Соколов', 'Информатика', 4, '16:00', '20:00', 60, 'онлайн', '1 400 ₽', 'работает'],
    ];
    $stmt = $pdo->prepare(
        'INSERT OR IGNORE INTO templates (id, teacher, subject, weekday, start, end, duration_min, format, price, status)
         VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)'
    );
    foreach ($demos as $row) {
        $stmt->execute($row);
    }
}

function bz_maybe_cleanup(PDO $pdo): void
{
    if (random_int(1, 12) !== 1) {
        return;
    }
    $now = bz_now();
    $pdo->prepare('DELETE FROM sessions WHERE updated_at < ?')->execute([time() - 86400]);
    $pdo->prepare('DELETE FROM profiles WHERE updated_at < ?')->execute([time() - 7 * 86400]);
    $cutoff = $now->modify('-3 days')->format('Y-m-d H:i:s');
    $pdo->prepare('DELETE FROM bookings WHERE created_at < ?')->execute([$cutoff]);
    $pdo->exec('DELETE FROM bookings WHERE id NOT IN (SELECT id FROM bookings ORDER BY rowid DESC LIMIT 80)');
    $pdo->exec('DELETE FROM events WHERE id NOT IN (SELECT id FROM events ORDER BY id DESC LIMIT 15)');
}

function bz_add_event(PDO $pdo, string $text): void
{
    $now = bz_now();
    $pdo->prepare('INSERT INTO events (created_at, text) VALUES (?, ?)')->execute([$now->format('H:i:s'), $text]);
    $pdo->exec('DELETE FROM events WHERE id NOT IN (SELECT id FROM events ORDER BY id DESC LIMIT 15)');
}

// ============================================================================
// Загрузка данных
// ============================================================================

function bz_template_active(array $tpl): bool
{
    return bz_is_active_template($tpl['status'] ?? '');
}

function bz_load_templates(PDO $pdo): array
{
    if (bz_google_enabled()) {
        return bz_google_load_templates();
    }
    $rows = $pdo->query('SELECT * FROM templates ORDER BY rowid')->fetchAll();
    $out = [];
    foreach ($rows as $r) {
        $start = bz_time_to_min($r['start']);
        $end = bz_time_to_min($r['end']);
        $out[] = [
            'id' => (string)$r['id'],
            'teacher' => (string)$r['teacher'],
            'subject' => (string)$r['subject'],
            'weekday' => (int)$r['weekday'],
            'start_min' => $start,
            'end_min' => $end,
            'duration_min' => (int)$r['duration_min'],
            'format' => (string)$r['format'],
            'price' => (string)$r['price'],
            'status' => (string)$r['status'],
            'teacher_key' => bz_norm($r['teacher']),
            'subject_key' => bz_norm($r['subject']),
        ];
    }
    return $out;
}

function bz_booking_from_row(array $r): array
{
    $b = [
        'id' => (string)$r['id'],
        'created_at' => (string)$r['created_at'],
        'date' => (string)$r['date'],
        'start_min' => bz_time_to_min($r['start']),
        'duration_min' => (int)$r['duration_min'],
        'teacher' => (string)$r['teacher'],
        'subject' => (string)$r['subject'],
        'format' => (string)$r['format'],
        'student_name' => (string)$r['student_name'],
        'phone' => (string)$r['phone'],
        'chat_id' => (string)$r['chat_id'],
        'status' => (string)$r['status'],
        'updated_at' => (string)$r['updated_at'],
        'comment' => (string)$r['comment'],
    ];
    $b['teacher_key'] = bz_norm($b['teacher']);
    $b['subject_key'] = bz_norm($b['subject']);
    $b['active'] = bz_is_active_booking_status($b['status']);
    $b['end_min'] = $b['start_min'] + max(1, $b['duration_min']);
    return $b;
}

function bz_load_bookings(PDO $pdo): array
{
    if (bz_google_enabled()) {
        return bz_google_load_bookings();
    }
    $rows = $pdo->query('SELECT * FROM bookings ORDER BY rowid')->fetchAll();
    return array_map('bz_booking_from_row', $rows);
}

function bz_get_booking(PDO $pdo, string $id): ?array
{
    if (bz_google_enabled()) {
        foreach (bz_google_load_bookings() as $b) {
            if ($b['id'] === $id) {
                return $b;
            }
        }
        return null;
    }
    $stmt = $pdo->prepare('SELECT * FROM bookings WHERE id = ?');
    $stmt->execute([$id]);
    $row = $stmt->fetch();
    return $row ? bz_booking_from_row($row) : null;
}

// ---------- сессии и профили ----------

function bz_get_session(PDO $pdo, string $chat): array
{
    $stmt = $pdo->prepare('SELECT state, data FROM sessions WHERE chat_id = ?');
    $stmt->execute([$chat]);
    $row = $stmt->fetch();
    if (!$row) {
        return ['state' => 'idle', 'data' => []];
    }
    $data = json_decode((string)$row['data'], true);
    return ['state' => (string)($row['state'] ?: 'idle'), 'data' => is_array($data) ? $data : []];
}

function bz_save_session(PDO $pdo, string $chat, array $sess): void
{
    $stmt = $pdo->prepare(
        'INSERT INTO sessions (chat_id, state, data, updated_at) VALUES (?, ?, ?, ?)
         ON CONFLICT(chat_id) DO UPDATE SET state = excluded.state, data = excluded.data, updated_at = excluded.updated_at'
    );
    $stmt->execute([
        $chat,
        (string)($sess['state'] ?? 'idle'),
        json_encode($sess['data'] ?? [], JSON_UNESCAPED_UNICODE),
        time(),
    ]);
}

function bz_clear_session(PDO $pdo, string $chat): void
{
    $pdo->prepare('DELETE FROM sessions WHERE chat_id = ?')->execute([$chat]);
}

function bz_get_profile(PDO $pdo, string $chat): ?array
{
    $stmt = $pdo->prepare('SELECT name, phone FROM profiles WHERE chat_id = ?');
    $stmt->execute([$chat]);
    $row = $stmt->fetch();
    return $row ? ['name' => (string)$row['name'], 'phone' => (string)$row['phone']] : null;
}

function bz_save_profile(PDO $pdo, string $chat, string $name, string $phone): void
{
    $stmt = $pdo->prepare(
        'INSERT INTO profiles (chat_id, name, phone, updated_at) VALUES (?, ?, ?, ?)
         ON CONFLICT(chat_id) DO UPDATE SET name = excluded.name, phone = excluded.phone, updated_at = excluded.updated_at'
    );
    $stmt->execute([$chat, $name, $phone, time()]);
}

// ============================================================================
// Слоты, конфликты, альтернативы
// ============================================================================

function bz_generate_candidates(array $templates, DateTimeImmutable $now, array $cfg): array
{
    $tz = $now->getTimezone();
    $leadTs = $now->getTimestamp() + max(0, (int)$cfg['min_lead_minutes']) * 60;
    $today = $now->setTime(0, 0, 0);
    $horizon = max(0, (int)$cfg['horizon_days']);
    $slots = [];
    for ($offset = 0; $offset <= $horizon; $offset++) {
        $day = $today->modify("+{$offset} day");
        $date = $day->format('Y-m-d');
        $dow = (int)$day->format('N') - 1;
        foreach ($templates as $tpl) {
            if (!bz_template_active($tpl) || $tpl['weekday'] !== $dow) {
                continue;
            }
            $duration = ($tpl['duration_min'] >= 5 && $tpl['duration_min'] <= 600) ? (int)$tpl['duration_min'] : 60;
            if ($tpl['end_min'] <= $tpl['start_min']) {
                continue;
            }
            for ($start = $tpl['start_min']; $start + $duration <= $tpl['end_min']; $start += $duration) {
                $startTs = bz_dt($date, $start, $tz)->getTimestamp();
                if ($startTs < $leadTs) {
                    continue;
                }
                $slots[] = [
                    'template_id' => $tpl['id'],
                    'teacher' => $tpl['teacher'],
                    'subject' => $tpl['subject'],
                    'date' => $date,
                    'start_min' => $start,
                    'end_min' => $start + $duration,
                    'duration_min' => $duration,
                    'format' => $tpl['format'],
                    'price' => $tpl['price'],
                    'token' => bz_sha_slot($tpl['id'], $date, $start),
                    'teacher_key' => bz_norm($tpl['teacher']),
                    'subject_key' => bz_norm($tpl['subject']),
                    'subject_token' => bz_subject_token($tpl['subject']),
                ];
            }
        }
    }
    usort($slots, function ($a, $b) {
        return bz_cmp_tuple(
            [$a['date'], $a['start_min'], $a['subject_key'], $a['teacher_key']],
            [$b['date'], $b['start_min'], $b['subject_key'], $b['teacher_key']]
        );
    });
    return $slots;
}

function bz_slot_interval(array $slot): array
{
    return [$slot['start_min'], $slot['start_min'] + max(1, (int)$slot['duration_min'])];
}

function bz_booking_interval(array $b): array
{
    return [$b['start_min'], $b['start_min'] + max(1, (int)$b['duration_min'])];
}

function bz_ranges_overlap(int $a1, int $a2, int $b1, int $b2): bool
{
    return $a1 < $b2 && $b1 < $a2;
}

function bz_booking_overlaps_slot(array $b, array $slot): bool
{
    if ($b['date'] !== $slot['date']) {
        return false;
    }
    [$bs, $be] = bz_booking_interval($b);
    [$ss, $se] = bz_slot_interval($slot);
    return bz_ranges_overlap($bs, $be, $ss, $se);
}

function bz_booking_overlaps_booking(array $a, array $b): bool
{
    if ($a['date'] !== $b['date']) {
        return false;
    }
    [$as, $ae] = bz_booking_interval($a);
    [$bs, $be] = bz_booking_interval($b);
    return bz_ranges_overlap($as, $ae, $bs, $be);
}

function bz_same_booking_conflict(array $slot, string $chat, array $bookings, ?string $ignoreId = null): ?array
{
    foreach ($bookings as $b) {
        if (!$b['active'] || $b['id'] === $ignoreId) {
            continue;
        }
        if ($b['chat_id'] === $chat && $b['teacher_key'] === $slot['teacher_key'] && bz_booking_overlaps_slot($b, $slot)) {
            return $b;
        }
    }
    return null;
}

function bz_find_student_conflict(array $slot, string $chat, array $bookings, ?string $ignoreId = null): ?array
{
    foreach ($bookings as $b) {
        if (!$b['active'] || $b['id'] === $ignoreId) {
            continue;
        }
        if ($b['chat_id'] === $chat && bz_booking_overlaps_slot($b, $slot)) {
            return $b;
        }
    }
    return null;
}

function bz_teacher_conflict(array $slot, array $bookings, ?string $ignoreId = null): ?array
{
    foreach ($bookings as $b) {
        if (!$b['active'] || $b['id'] === $ignoreId) {
            continue;
        }
        if ($b['teacher_key'] === $slot['teacher_key'] && bz_booking_overlaps_slot($b, $slot)) {
            return $b;
        }
    }
    return null;
}

function bz_is_slot_free(array $slot, array $bookings): bool
{
    return bz_teacher_conflict($slot, $bookings) === null;
}

function bz_free_slots(array $candidates, array $bookings): array
{
    return array_values(array_filter($candidates, fn($s) => bz_is_slot_free($s, $bookings)));
}

function bz_free_slots_for_subject(array $candidates, array $bookings, string $subject): array
{
    $key = bz_norm($subject);
    return array_values(array_filter(
        $candidates,
        fn($s) => $s['subject_key'] === $key && bz_is_slot_free($s, $bookings)
    ));
}

function bz_alternatives_for(array $busy, array $available, int $limit): array
{
    $limit = max(0, $limit);
    if ($limit === 0) {
        return [];
    }
    $pool = array_values(array_filter(
        $available,
        fn($s) => $s['subject_key'] === $busy['subject_key'] && $s['token'] !== $busy['token']
    ));
    $busyDate = new DateTimeImmutable($busy['date']);
    $distance = function (array $slot) use ($busy, $busyDate): array {
        $d = new DateTimeImmutable($slot['date']);
        $diffDays = (int)$busyDate->diff($d)->format('%r%a');
        $minutesDiff = $diffDays * 1440 + ($slot['start_min'] - $busy['start_min']);
        return [abs($minutesDiff), $slot['date'], $slot['start_min']];
    };
    $sameTeacher = array_values(array_filter($pool, fn($s) => $s['teacher_key'] === $busy['teacher_key']));
    $otherTeachers = array_values(array_filter($pool, fn($s) => $s['teacher_key'] !== $busy['teacher_key']));
    usort($sameTeacher, fn($a, $b) => bz_cmp_tuple($distance($a), $distance($b)));
    usort($otherTeachers, fn($a, $b) => bz_cmp_tuple($distance($a), $distance($b)));
    return array_slice(array_merge($sameTeacher, $otherTeachers), 0, $limit);
}

function bz_slot_by_token(array $candidates, string $token): ?array
{
    foreach ($candidates as $s) {
        if ($s['token'] === $token) {
            return $s;
        }
    }
    return null;
}

function bz_subject_map(array $templates): array
{
    $map = [];
    foreach ($templates as $tpl) {
        if (!bz_template_active($tpl)) {
            continue;
        }
        $token = bz_subject_token($tpl['subject']);
        if (!isset($map[$token])) {
            $map[$token] = $tpl['subject'];
        }
    }
    return $map;
}

// ============================================================================
// Атомарные операции с записями
// ============================================================================

function bz_new_booking_id(PDO $pdo): string
{
    $ids = [];
    foreach ($pdo->query('SELECT id FROM bookings')->fetchAll() as $r) {
        $ids[(string)$r['id']] = true;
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

function bz_insert_booking(PDO $pdo, array $b): void
{
    $stmt = $pdo->prepare(
        'INSERT INTO bookings (id, created_at, date, start, duration_min, teacher, subject, format, student_name, phone, chat_id, status, updated_at, comment)
         VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)'
    );
    $stmt->execute([
        $b['id'], $b['created_at'], $b['date'], bz_min_to_time($b['start_min']), $b['duration_min'],
        $b['teacher'], $b['subject'], $b['format'], $b['student_name'], $b['phone'], $b['chat_id'],
        $b['status'], $b['updated_at'], $b['comment'],
    ]);
}

function bz_atomic_book(PDO $pdo, array $slot, string $name, string $phone, string $chat, DateTimeImmutable $now): array
{
    if (bz_google_enabled()) {
        return bz_google_atomic_book($slot, $name, $phone, $chat, $now);
    }
    $created = $now->format('Y-m-d H:i:s');
    $pdo->exec('BEGIN IMMEDIATE');
    try {
        $bookings = bz_load_bookings($pdo);

        $same = bz_same_booking_conflict($slot, $chat, $bookings);
        if ($same !== null) {
            $pdo->exec('COMMIT');
            return ['status' => 'already_booked', 'booking' => $same, 'existing' => $same];
        }
        $own = bz_find_student_conflict($slot, $chat, $bookings);
        if ($own !== null) {
            $pdo->exec('COMMIT');
            return ['status' => 'student_busy', 'booking' => null, 'existing' => $own];
        }
        $conflict = bz_teacher_conflict($slot, $bookings);
        if ($conflict !== null) {
            $pdo->exec('COMMIT');
            return ['status' => 'teacher_busy', 'booking' => null, 'existing' => $conflict];
        }

        $id = bz_new_booking_id($pdo);
        $b = [
            'id' => $id, 'created_at' => $created, 'date' => $slot['date'], 'start_min' => $slot['start_min'],
            'duration_min' => $slot['duration_min'], 'teacher' => $slot['teacher'], 'subject' => $slot['subject'],
            'format' => $slot['format'], 'student_name' => $name, 'phone' => $phone, 'chat_id' => $chat,
            'status' => BZ_ACTIVE_STATUS, 'updated_at' => $created, 'comment' => '',
        ];
        bz_insert_booking($pdo, $b);
        $pdo->exec('COMMIT');
        $saved = bz_get_booking($pdo, $id);
        return ['status' => 'booked', 'booking' => $saved, 'existing' => null];
    } catch (Throwable $e) {
        try {
            $pdo->exec('ROLLBACK');
        } catch (Throwable $ignored) {
        }
        throw $e;
    }
}

function bz_atomic_reschedule(PDO $pdo, string $oldId, string $chat, array $newSlot, DateTimeImmutable $now): array
{
    if (bz_google_enabled()) {
        return bz_google_atomic_reschedule($oldId, $chat, $newSlot, $now);
    }
    $changed = $now->format('Y-m-d H:i:s');
    $pdo->exec('BEGIN IMMEDIATE');
    try {
        $bookings = bz_load_bookings($pdo);
        $old = null;
        foreach ($bookings as $b) {
            if ($b['id'] === $oldId) {
                $old = $b;
                break;
            }
        }
        if ($old === null || $old['chat_id'] !== $chat) {
            $pdo->exec('COMMIT');
            return ['status' => 'not_found', 'booking' => null, 'existing' => null, 'previous' => null];
        }
        if (!$old['active']) {
            $pdo->exec('COMMIT');
            return ['status' => 'inactive', 'booking' => $old, 'existing' => null, 'previous' => null];
        }
        $others = array_values(array_filter($bookings, fn($b) => $b['id'] !== $old['id']));
        $own = bz_find_student_conflict($newSlot, $chat, $others);
        if ($own !== null) {
            $pdo->exec('COMMIT');
            return ['status' => 'student_busy', 'booking' => $old, 'existing' => $own, 'previous' => null];
        }
        $conflict = bz_teacher_conflict($newSlot, $others);
        if ($conflict !== null) {
            $pdo->exec('COMMIT');
            return ['status' => 'teacher_busy', 'booking' => $old, 'existing' => $conflict, 'previous' => null];
        }

        $newId = bz_new_booking_id($pdo);
        $newBooking = [
            'id' => $newId, 'created_at' => $changed, 'date' => $newSlot['date'], 'start_min' => $newSlot['start_min'],
            'duration_min' => $newSlot['duration_min'], 'teacher' => $newSlot['teacher'], 'subject' => $newSlot['subject'],
            'format' => $newSlot['format'], 'student_name' => $old['student_name'], 'phone' => $old['phone'],
            'chat_id' => $chat, 'status' => BZ_ACTIVE_STATUS, 'updated_at' => $changed,
            'comment' => 'Перенос записи ' . $old['id'],
        ];
        $oldComment = bz_append_comment($old['comment'], 'Перенесена в ' . $newId);
        $pdo->prepare('UPDATE bookings SET status = ?, updated_at = ?, comment = ? WHERE id = ?')
            ->execute([BZ_RESCHEDULED_STATUS, $changed, $oldComment, $old['id']]);
        bz_insert_booking($pdo, $newBooking);
        $pdo->exec('COMMIT');

        $newBooking = bz_get_booking($pdo, $newId);
        $old = bz_get_booking($pdo, $oldId);
        return ['status' => 'booked', 'booking' => $newBooking, 'existing' => null, 'previous' => $old];
    } catch (Throwable $e) {
        try {
            $pdo->exec('ROLLBACK');
        } catch (Throwable $ignored) {
        }
        throw $e;
    }
}

function bz_cancel_booking(PDO $pdo, string $id, string $chat, DateTimeImmutable $now): array
{
    if (bz_google_enabled()) {
        return bz_google_cancel_booking($id, $chat, $now);
    }
    $changed = $now->format('Y-m-d H:i:s');
    $pdo->exec('BEGIN IMMEDIATE');
    try {
        $old = null;
        foreach (bz_load_bookings($pdo) as $b) {
            if ($b['id'] === $id) {
                $old = $b;
                break;
            }
        }
        if ($old === null || $old['chat_id'] !== $chat) {
            $pdo->exec('COMMIT');
            return ['status' => 'not_found', 'booking' => null];
        }
        if (!$old['active']) {
            $pdo->exec('COMMIT');
            return ['status' => 'inactive', 'booking' => $old];
        }
        $comment = bz_append_comment($old['comment'], 'Отменена учеником');
        $pdo->prepare('UPDATE bookings SET status = ?, updated_at = ?, comment = ? WHERE id = ?')
            ->execute([BZ_CANCELLED_STATUS, $changed, $comment, $old['id']]);
        $pdo->exec('COMMIT');
        $old['status'] = BZ_CANCELLED_STATUS;
        $old['updated_at'] = $changed;
        $old['comment'] = $comment;
        $old['active'] = false;
        return ['status' => 'cancelled', 'booking' => $old];
    } catch (Throwable $e) {
        try {
            $pdo->exec('ROLLBACK');
        } catch (Throwable $ignored) {
        }
        throw $e;
    }
}

// ============================================================================
// Форматирование и кнопки
// ============================================================================

function bz_btn(string $text, string $data): array
{
    return ['text' => $text, 'data' => $data];
}

function bz_url_btn(string $text, string $url): array
{
    return ['text' => $text, 'url' => $url];
}

function bz_reply(array $messages, string $toast = ''): array
{
    return ['messages' => array_values($messages), 'toast' => $toast];
}

function bz_out(string $text, array $rows = []): array
{
    return ['text' => $text, 'buttons' => array_values($rows)];
}

function bz_short_teacher(string $name): string
{
    $parts = preg_split('/\s+/u', trim($name)) ?: [];
    if (count($parts) >= 2) {
        return $parts[0] . ' ' . mb_substr($parts[1], 0, 1, 'UTF-8') . '.';
    }
    return $name;
}

function bz_time_range_slot(array $slot): string
{
    return bz_min_to_time($slot['start_min']) . '–' . bz_min_to_time($slot['end_min']);
}

function bz_time_range_booking(array $b): string
{
    return bz_min_to_time($b['start_min']) . '–' . bz_min_to_time($b['end_min']);
}

function bz_format_slot_button(array $slot): string
{
    return bz_date_short($slot['date']) . ' · ' . bz_min_to_time($slot['start_min']) . ' · ' . bz_short_teacher($slot['teacher']);
}

function bz_format_slot_line(array $slot, ?int $index = null): string
{
    $prefix = $index !== null ? $index . '. ' : '';
    $details = array_values(array_filter([$slot['format'], $slot['price']], fn($x) => $x !== ''));
    $suffix = $details ? ' (' . implode(', ', $details) . ')' : '';
    return $prefix . bz_date_short($slot['date']) . ', ' . bz_time_range_slot($slot) . ' — ' . $slot['teacher'] . $suffix;
}

function bz_format_slot_card(array $slot): string
{
    $lines = [$slot['subject'], 'Педагог: ' . $slot['teacher']];
    $lines[] = 'Когда: ' . bz_date_full($slot['date']) . ', ' . bz_time_range_slot($slot) . ' (' . $slot['duration_min'] . ' мин)';
    if ($slot['format'] !== '') {
        $lines[] = 'Формат: ' . $slot['format'];
    }
    if ($slot['price'] !== '') {
        $lines[] = 'Стоимость: ' . $slot['price'];
    }
    return implode("\n", $lines);
}

function bz_format_booking_brief(array $b): string
{
    return bz_date_full($b['date']) . ', ' . bz_time_range_booking($b) . ' · ' . ($b['subject'] ?: 'Занятие') . ' · ' . $b['teacher'];
}

function bz_format_booking_card(array $b): string
{
    $lines = [
        'Запись №' . $b['id'],
        $b['subject'] ?: 'Занятие',
        'Педагог: ' . $b['teacher'],
        'Когда: ' . bz_date_full($b['date']) . ', ' . bz_time_range_booking($b),
    ];
    if ($b['format'] !== '') {
        $lines[] = 'Формат: ' . $b['format'];
    }
    if ($b['student_name'] !== '') {
        $lines[] = 'Ученик: ' . $b['student_name'];
    }
    if ($b['phone'] !== '') {
        $lines[] = 'Телефон: ' . bz_format_phone($b['phone']);
    }
    return implode("\n", $lines);
}

function bz_contact_button(array $cfg): ?array
{
    $contact = trim((string)$cfg['center_contact']);
    if ($contact === '') {
        return null;
    }
    if (preg_match('/^@[A-Za-z0-9_]{4,32}$/', $contact)) {
        return bz_url_btn('Написать администратору', 'https://t.me/' . ltrim($contact, '@'));
    }
    $digits = preg_replace('/\D+/', '', $contact) ?? '';
    if (str_starts_with($contact, '+') && strlen($digits) >= 10 && strlen($digits) <= 15) {
        return bz_url_btn('Позвонить администратору', 'tel:+' . $digits);
    }
    return null;
}

// ============================================================================
// Сообщения и сценарий
// ============================================================================

function bz_main_out(array $cfg, ?string $text = null): array
{
    return bz_out($text ?? 'Выберите действие:', [
        [bz_btn('Записаться на занятие', 'm:book')],
        [bz_btn('Свободное время', 'm:free')],
        [bz_btn('Мои записи', 'm:my')],
        [bz_btn('Вопросы и контакты', 'm:help')],
    ]);
}

function bz_help_out(array $cfg, string $low = ''): array
{
    $contactBtn = bz_contact_button($cfg);
    $addressKeys = ['адрес', 'где ', 'где находитесь', 'как добраться', 'метро', 'далеко'];
    foreach ($addressKeys as $k) {
        if (str_contains($low, $k)) {
            $text = "Адрес: {$cfg['center_address']}\nСвязь с администратором: {$cfg['center_contact']}\n\n"
                . 'Чтобы записаться, нажмите «Записаться на занятие» — покажу свободное время.';
            $rows = [[bz_btn('Записаться на занятие', 'm:book')]];
            if ($contactBtn) {
                $rows[] = [$contactBtn];
            }
            $rows[] = [bz_btn('В меню', 'm:menu')];
            return bz_out($text, $rows);
        }
    }
    $priceKeys = ['цен', 'стоимост', 'сколько стоит', 'оплат', 'прайс'];
    foreach ($priceKeys as $k) {
        if (str_contains($low, $k)) {
            $text = "Стоимость занятия указана в карточке при выборе времени.\n"
                . "Если стоимости нет в расписании — уточните у администратора: {$cfg['center_contact']}.";
            $rows = [[bz_btn('Записаться на занятие', 'm:book')]];
            if ($contactBtn) {
                $rows[] = [$contactBtn];
            }
            $rows[] = [bz_btn('В меню', 'm:menu')];
            return bz_out($text, $rows);
        }
    }
    $text = "{$cfg['center_name']} — бот записи на занятия.\n\n"
        . "Как записаться:\n"
        . "1. Нажмите «Записаться на занятие».\n"
        . "2. Выберите предмет и свободное время.\n"
        . "3. Укажите имя и телефон и подтвердите запись.\n\n"
        . "Если время уже занято, бот предложит другое свободное окно.\n"
        . "Перенести или отменить занятие можно в разделе «Мои записи».\n\n"
        . "Адрес: {$cfg['center_address']}\n"
        . "Связь с администратором: {$cfg['center_contact']}";
    $rows = [[bz_btn('Записаться на занятие', 'm:book')], [bz_btn('Мои записи', 'm:my')]];
    if ($contactBtn) {
        $rows[] = [$contactBtn];
    }
    $rows[] = [bz_btn('В меню', 'm:menu')];
    return bz_out($text, $rows);
}

function bz_begin_book_out(PDO $pdo, array $cfg, string $chat, bool $freeMode = false): array
{
    bz_save_session($pdo, $chat, ['state' => 'idle', 'data' => ['flow' => 'book']]);
    $templates = bz_load_templates($pdo);
    $map = bz_subject_map($templates);
    $subjects = [];
    foreach ($map as $token => $subject) {
        $subjects[] = ['token' => $token, 'subject' => $subject];
    }
    usort($subjects, fn($a, $b) => bz_norm($a['subject']) <=> bz_norm($b['subject']));
    if (!$subjects) {
        return bz_out(
            "Сейчас в расписании нет доступных занятий.\nНапишите администратору: {$cfg['center_contact']}.",
            [[bz_btn('В меню', 'm:menu')]]
        );
    }
    $heading = $freeMode
        ? "Свободное время\nВыберите предмет — покажу ближайшие свободные окна:"
        : "Запись на занятие\nШаг 1 из 3. Выберите предмет:";
    $rows = [];
    foreach ($subjects as $s) {
        $rows[] = [bz_btn($s['subject'], 'subj:' . $s['token'] . ':0')];
    }
    $rows[] = [bz_btn('В меню', 'm:menu')];
    return bz_out($heading, $rows);
}

function bz_reschedule_slots_messages(
    PDO $pdo,
    array $cfg,
    string $chat,
    array &$sess,
    array $old,
    array $candidates,
    array $bookings,
    int $page
): array {
    $available = bz_free_slots_for_subject($candidates, $bookings, $old['subject']);
    $available = array_values(array_filter($available, function ($s) use ($old) {
        return !($s['teacher_key'] === $old['teacher_key'] && $s['date'] === $old['date'] && $s['start_min'] === $old['start_min']);
    }));
    usort($available, function ($a, $b) use ($old) {
        $pa = $a['teacher_key'] === $old['teacher_key'] ? 0 : 1;
        $pb = $b['teacher_key'] === $old['teacher_key'] ? 0 : 1;
        return bz_cmp_tuple([$pa, $a['date'], $a['start_min']], [$pb, $b['date'], $b['start_min']]);
    });
    if (!$available) {
        return [bz_out(
            "Свободных окон для переноса по предмету «{$old['subject']}» на ближайшие {$cfg['horizon_days']} дн. пока нет.\n"
            . "Запись №{$old['id']} остаётся в силе.",
            [[bz_btn('Мои записи', 'm:my')], [bz_btn('В меню', 'm:menu')]]
        )];
    }
    $pageSize = max(1, (int)$cfg['slot_page_size']);
    $pages = max(1, (int)ceil(count($available) / $pageSize));
    $page = max(0, min($page, $pages - 1));
    $chunk = array_slice($available, $page * $pageSize, $pageSize);

    $lines = [
        "Перенос записи №{$old['id']}",
        'Сейчас: ' . bz_format_booking_brief($old),
        '',
        "Свободное время · {$old['subject']}",
        '',
    ];
    foreach ($chunk as $i => $slot) {
        $lines[] = bz_format_slot_line($slot, $page * $pageSize + $i + 1);
    }
    $lines[] = '';
    $lines[] = 'Выберите новое время:';

    $sess['state'] = 'idle';
    $sess['data']['flow'] = 'reschedule';
    $sess['data']['booking_id'] = $old['id'];
    unset($sess['data']['pending_slot']);
    bz_save_session($pdo, $chat, $sess);

    $subjToken = bz_subject_token($old['subject']);
    $rows = [];
    foreach ($chunk as $slot) {
        $rows[] = [bz_btn(bz_format_slot_button($slot), 'slot:' . $slot['token'])];
    }
    $nav = [];
    if ($page > 0) {
        $nav[] = bz_btn('← Назад', 'subj:' . $subjToken . ':' . ($page - 1));
    }
    if ($page < $pages - 1) {
        $nav[] = bz_btn('Ещё →', 'subj:' . $subjToken . ':' . ($page + 1));
    }
    if ($nav) {
        $rows[] = $nav;
    }
    $rows[] = [bz_btn('Назад к записи', 'm:my')];
    $rows[] = [bz_btn('В меню', 'm:menu')];
    return [bz_out(implode("\n", $lines), $rows)];
}

function bz_slots_messages(PDO $pdo, array $cfg, string $chat, string $subjectToken, int $page): array
{
    $sess = bz_get_session($pdo, $chat);
    $flow = $sess['data']['flow'] ?? 'book';
    $templates = bz_load_templates($pdo);
    $bookings = bz_load_bookings($pdo);
    $candidates = bz_generate_candidates($templates, bz_now(), $cfg);

    if ($flow === 'reschedule') {
        $old = null;
        $bid = (string)($sess['data']['booking_id'] ?? '');
        foreach ($bookings as $b) {
            if ($b['id'] === $bid && $b['chat_id'] === $chat && $b['active']) {
                $old = $b;
                break;
            }
        }
        if ($old === null) {
            bz_clear_session($pdo, $chat);
            return [bz_out('Запись для переноса не найдена или уже неактивна.', [
                [bz_btn('Мои записи', 'm:my')], [bz_btn('В меню', 'm:menu')],
            ])];
        }
        return bz_reschedule_slots_messages($pdo, $cfg, $chat, $sess, $old, $candidates, $bookings, $page);
    }

    $map = bz_subject_map($templates);
    if (!isset($map[$subjectToken])) {
        return [bz_begin_book_out($pdo, $cfg, $chat)];
    }
    $subject = $map[$subjectToken];
    $available = bz_free_slots_for_subject($candidates, $bookings, $subject);
    if (!$available) {
        return [bz_out(
            "Свободного времени по предмету «{$subject}» на ближайшие {$cfg['horizon_days']} дн. пока нет.\n"
            . "Попробуйте выбрать другой предмет или напишите администратору: {$cfg['center_contact']}.",
            [[bz_btn('Другой предмет', 'm:book')], [bz_btn('В меню', 'm:menu')]]
        )];
    }

    $pageSize = max(1, (int)$cfg['slot_page_size']);
    $pages = max(1, (int)ceil(count($available) / $pageSize));
    $page = max(0, min($page, $pages - 1));
    $chunk = array_slice($available, $page * $pageSize, $pageSize);
    $lines = ["Свободное время · {$subject}", ''];
    foreach ($chunk as $i => $slot) {
        $lines[] = bz_format_slot_line($slot, $page * $pageSize + $i + 1);
    }
    $lines[] = '';
    $lines[] = 'Выберите удобное время:';

    $sess['state'] = 'idle';
    $sess['data']['flow'] = 'book';
    unset($sess['data']['booking_id'], $sess['data']['pending_slot']);
    $sess['data']['subject_token'] = $subjectToken;
    $sess['data']['page'] = $page;
    bz_save_session($pdo, $chat, $sess);

    $rows = [];
    foreach ($chunk as $slot) {
        $rows[] = [bz_btn(bz_format_slot_button($slot), 'slot:' . $slot['token'])];
    }
    $nav = [];
    if ($page > 0) {
        $nav[] = bz_btn('← Назад', 'subj:' . $subjectToken . ':' . ($page - 1));
    }
    if ($page < $pages - 1) {
        $nav[] = bz_btn('Ещё →', 'subj:' . $subjectToken . ':' . ($page + 1));
    }
    if ($nav) {
        $rows[] = $nav;
    }
    $rows[] = [bz_btn('Другой предмет', 'm:book')];
    $rows[] = [bz_btn('В меню', 'm:menu')];
    return [bz_out(implode("\n", $lines), $rows)];
}

function bz_reserved_out(PDO $pdo, array $cfg, string $chat, array &$sess, array $busySlot, ?array $preserved = null): array
{
    $templates = bz_load_templates($pdo);
    $bookings = bz_load_bookings($pdo);
    $candidates = bz_generate_candidates($templates, bz_now(), $cfg);
    $available = bz_free_slots($candidates, $bookings);
    $alts = bz_alternatives_for($busySlot, $available, (int)$cfg['alternatives_limit']);

    $lines = [BZ_RESERVED_PHRASE, ''];
    if ($preserved !== null) {
        $lines[] = "Текущая запись №{$preserved['id']} сохранена: " . bz_format_booking_brief($preserved) . '.';
        $lines[] = '';
    }
    if ($alts) {
        $lines[] = "Предлагаю другое время по предмету «{$busySlot['subject']}»:";
        foreach ($alts as $i => $slot) {
            $lines[] = bz_format_slot_line($slot, $i + 1);
        }
    } else {
        $lines[] = "Свободных окон по предмету «{$busySlot['subject']}» на ближайшие {$cfg['horizon_days']} дн. сейчас нет.";
        $lines[] = "Попробуйте выбрать другой предмет или напишите администратору: {$cfg['center_contact']}.";
    }

    $flow = $sess['data']['flow'] ?? 'book';
    $sess['state'] = 'idle';
    unset($sess['data']['pending_slot'], $sess['data']['pending_name'], $sess['data']['pending_phone']);
    bz_save_session($pdo, $chat, $sess);

    $rows = [];
    foreach ($alts as $slot) {
        $rows[] = [bz_btn(bz_format_slot_button($slot), 'slot:' . $slot['token'])];
    }
    if ($flow === 'reschedule') {
        $rows[] = [bz_btn('Другое время', 'subj:' . $busySlot['subject_token'] . ':0'), bz_btn('Мои записи', 'm:my')];
    } else {
        $rows[] = [bz_btn('Другое время', 'subj:' . $busySlot['subject_token'] . ':0'), bz_btn('В меню', 'm:menu')];
    }
    return bz_out(implode("\n", $lines), $rows);
}

function bz_confirmation_out(array $cfg, array $slot, string $name, string $phone): array
{
    $text = "Проверьте данные записи:\n\n" . bz_format_slot_card($slot) . "\n"
        . "Ученик: {$name}\n"
        . 'Телефон: ' . bz_format_phone($phone) . "\n\n"
        . 'Всё верно? Подтвердите запись.';
    return bz_out($text, [
        [bz_btn('Подтвердить запись', 'confirm:' . $slot['token'])],
        [bz_btn('Выбрать другое время', 'subj:' . $slot['subject_token'] . ':0')],
        [bz_btn('Отмена', 'm:menu')],
    ]);
}

function bz_select_slot_messages(PDO $pdo, array $cfg, string $chat, string $token): array
{
    $sess = bz_get_session($pdo, $chat);
    $data = $sess['data'];
    $flow = $data['flow'] ?? 'book';
    $templates = bz_load_templates($pdo);
    $bookings = bz_load_bookings($pdo);
    $now = bz_now();
    $candidates = bz_generate_candidates($templates, $now, $cfg);
    $slot = bz_slot_by_token($candidates, $token);

    // ---------- перенос ----------
    if ($flow === 'reschedule') {
        $old = null;
        $bid = (string)($data['booking_id'] ?? '');
        foreach ($bookings as $b) {
            if ($b['id'] === $bid && $b['chat_id'] === $chat && $b['active']) {
                $old = $b;
                break;
            }
        }
        if ($old === null) {
            bz_clear_session($pdo, $chat);
            return [bz_out('Запись для переноса не найдена или уже неактивна.', [
                [bz_btn('Мои записи', 'm:my')], [bz_btn('В меню', 'm:menu')],
            ])];
        }
        if ($slot === null) {
            $first = bz_out('Это время уже недоступно. Выберите другое из списка:');
            return array_merge([$first], bz_reschedule_slots_messages($pdo, $cfg, $chat, $sess, $old, $candidates, $bookings, 0));
        }
        if ($slot['teacher_key'] === $old['teacher_key'] && $slot['date'] === $old['date'] && $slot['start_min'] === $old['start_min']) {
            $first = bz_out('Это то же самое время — выберите другое:');
            return array_merge([$first], bz_reschedule_slots_messages($pdo, $cfg, $chat, $sess, $old, $candidates, $bookings, 0));
        }
        $others = array_values(array_filter($bookings, fn($b) => $b['id'] !== $old['id']));
        if (bz_teacher_conflict($slot, $others) !== null) {
            return [bz_reserved_out($pdo, $cfg, $chat, $sess, $slot, $old)];
        }
        $own = bz_find_student_conflict($slot, $chat, $others);
        if ($own !== null) {
            unset($sess['data']['pending_slot']);
            bz_save_session($pdo, $chat, $sess);
            return [bz_out(
                "У вас уже есть другая запись на это время:\n\n" . bz_format_booking_card($own) . "\n\n"
                . "Текущая запись №{$old['id']} сохранена. Выберите другое время для переноса.",
                [
                    [bz_btn('Другое время', 'subj:' . bz_subject_token($old['subject']) . ':0')],
                    [bz_btn('Мои записи', 'm:my')],
                ]
            )];
        }
        $sess['state'] = 'idle';
        unset($sess['data']['pending_name'], $sess['data']['pending_phone']);
        $sess['data']['pending_slot'] = $slot['token'];
        bz_save_session($pdo, $chat, $sess);
        $text = "Подтвердите перенос записи №{$old['id']}:\n\n"
            . 'Было: ' . bz_format_booking_brief($old) . "\n\n"
            . "Станет:\n" . bz_format_slot_card($slot) . "\n\n"
            . "Ученик: {$old['student_name']}\n"
            . 'Телефон: ' . bz_format_phone($old['phone']);
        return [bz_out($text, [
            [bz_btn('Подтвердить перенос', 'confirm:' . $slot['token'])],
            [bz_btn('Выбрать другое время', 'subj:' . bz_subject_token($old['subject']) . ':0')],
            [bz_btn('Мои записи', 'm:my')],
        ])];
    }

    // ---------- новая запись ----------
    if ($slot === null) {
        bz_clear_session($pdo, $chat);
        $first = bz_out('Это время уже недоступно или прошло. Выберите другое время:');
        return [$first, bz_begin_book_out($pdo, $cfg, $chat)];
    }
    $sess['data']['flow'] = 'book';
    unset($sess['data']['booking_id']);

    $same = bz_same_booking_conflict($slot, $chat, $bookings);
    if ($same !== null) {
        bz_clear_session($pdo, $chat);
        return [bz_out(
            "Вы уже записаны на это время:\n\n" . bz_format_booking_card($same),
            [[bz_btn('Мои записи', 'm:my')], [bz_btn('В меню', 'm:menu')]]
        )];
    }
    $own = bz_find_student_conflict($slot, $chat, $bookings);
    if ($own !== null) {
        $sess['state'] = 'idle';
        unset($sess['data']['pending_slot']);
        bz_save_session($pdo, $chat, $sess);
        return [bz_out(
            "У вас уже есть запись на это время:\n\n" . bz_format_booking_card($own) . "\n\n"
            . 'На два занятия одновременно записаться нельзя. Сначала перенесите или отмените существующую запись.',
            [
                [bz_btn('Мои записи', 'm:my')],
                [bz_btn('Выбрать другое время', 'subj:' . $slot['subject_token'] . ':0')],
                [bz_btn('В меню', 'm:menu')],
            ]
        )];
    }
    if (bz_teacher_conflict($slot, $bookings) !== null) {
        return [bz_reserved_out($pdo, $cfg, $chat, $sess, $slot)];
    }

    $sess['state'] = 'idle';
    $sess['data']['flow'] = 'book';
    $sess['data']['pending_slot'] = $token;
    unset($sess['data']['pending_name'], $sess['data']['pending_phone']);
    bz_save_session($pdo, $chat, $sess);

    $profile = bz_get_profile($pdo, $chat);
    if ($profile && $profile['name'] !== '' && $profile['phone'] !== '') {
        return [bz_confirmation_out($cfg, $slot, $profile['name'], $profile['phone'])];
    }
    $sess['state'] = 'ask_name';
    bz_save_session($pdo, $chat, $sess);
    return [bz_out(
        bz_format_slot_card($slot) . "\n\nКак вас зовут? Напишите имя и фамилию — сохраню их для записи.",
        [[bz_btn('Отмена', 'm:menu')]]
    )];
}

function bz_confirm_messages(PDO $pdo, array $cfg, string $chat, string $token): array
{
    $sess = bz_get_session($pdo, $chat);
    $data = $sess['data'];
    $flow = $data['flow'] ?? 'book';
    $pending = (string)($data['pending_slot'] ?? '');
    $templates = bz_load_templates($pdo);
    $bookings = bz_load_bookings($pdo);
    $now = bz_now();
    $candidates = bz_generate_candidates($templates, $now, $cfg);
    $slot = bz_slot_by_token($candidates, $token);

    if ($slot === null) {
        bz_clear_session($pdo, $chat);
        return [[bz_out('Это время уже недоступно или прошло. Выберите другое время:'), bz_begin_book_out($pdo, $cfg, $chat)], ''];
    }

    // ---------- подтверждение переноса ----------
    if ($flow === 'reschedule') {
        $old = null;
        $bid = (string)($data['booking_id'] ?? '');
        foreach ($bookings as $b) {
            if ($b['id'] === $bid && $b['chat_id'] === $chat && $b['active']) {
                $old = $b;
                break;
            }
        }
        if ($old === null) {
            bz_clear_session($pdo, $chat);
            return [[bz_out('Запись для переноса не найдена или уже неактивна.', [
                [bz_btn('Мои записи', 'm:my')], [bz_btn('В меню', 'm:menu')],
            ])], ''];
        }
        if ($pending !== $token) {
            $activeSame = null;
            foreach ($bookings as $b) {
                if ($b['active'] && $b['chat_id'] === $chat && $b['id'] !== $old['id']
                    && $b['teacher_key'] === $slot['teacher_key'] && $b['date'] === $slot['date']
                    && $b['start_min'] === $slot['start_min']) {
                    $activeSame = $b;
                    break;
                }
            }
            if ($activeSame !== null) {
                bz_clear_session($pdo, $chat);
                return [[bz_out("Занятие уже перенесено на это время:\n\n" . bz_format_booking_card($activeSame), [
                    [bz_btn('Мои записи', 'm:my')], [bz_btn('В меню', 'm:menu')],
                ])], 'Занятие перенесено'];
            }
            $first = bz_out('Кнопка уже неактуальна. Выберите время для переноса заново:');
            return [array_merge([$first], bz_reschedule_slots_messages($pdo, $cfg, $chat, $sess, $old, $candidates, $bookings, 0)), ''];
        }

        $result = bz_atomic_reschedule($pdo, $old['id'], $chat, $slot, $now);
        if ($result['status'] === 'booked') {
            $newB = $result['booking'];
            $prev = $result['previous'] ?? $old;
            bz_clear_session($pdo, $chat);
            bz_add_event($pdo, 'Перенос записи: ' . $newB['subject'] . ' · ' . bz_date_short($newB['date']) . ' ' . bz_min_to_time($newB['start_min']));
            bz_notify_admin_telegram($pdo, $cfg, "Перенос записи №{$prev['id']} → №{$newB['id']}\n" . bz_format_booking_card($newB));
            $text = "Занятие перенесено.\n\n"
                . 'Было: ' . bz_format_booking_brief($prev) . "\n\n"
                . "Стало:\n" . bz_format_booking_card($newB) . "\n\n"
                . 'Если планы изменятся, запись снова можно перенести или отменить в разделе «Мои записи».';
            return [[bz_out($text, [[bz_btn('Мои записи', 'm:my')], [bz_btn('В меню', 'm:menu')]])], 'Занятие перенесено'];
        }
        if ($result['status'] === 'teacher_busy') {
            return [[bz_reserved_out($pdo, $cfg, $chat, $sess, $slot, $old)], 'Время педагога зарезервировано'];
        }
        if ($result['status'] === 'student_busy') {
            unset($sess['data']['pending_slot']);
            bz_save_session($pdo, $chat, $sess);
            $existing = $result['existing'];
            $card = $existing ? bz_format_booking_card($existing) : '';
            return [[bz_out(
                "У вас уже есть другая запись на это время:\n\n{$card}\n\n"
                . "Текущая запись №{$old['id']} сохранена. Выберите другое время для переноса.",
                [
                    [bz_btn('Другое время', 'subj:' . bz_subject_token($old['subject']) . ':0')],
                    [bz_btn('Мои записи', 'm:my')],
                ]
            )], ''];
        }
        // запись уже неактивна — возможно, повторное нажатие
        $fresh = bz_load_bookings($pdo);
        $activeAfter = null;
        foreach ($fresh as $b) {
            if ($b['active'] && $b['chat_id'] === $chat && $b['id'] !== $old['id'] && str_contains($b['comment'], $old['id'])) {
                $activeAfter = $b;
                break;
            }
        }
        if ($activeAfter !== null) {
            bz_clear_session($pdo, $chat);
            return [[bz_out("Занятие уже перенесено:\n\n" . bz_format_booking_card($activeAfter), [
                [bz_btn('Мои записи', 'm:my')], [bz_btn('В меню', 'm:menu')],
            ])], 'Занятие перенесено'];
        }
        bz_clear_session($pdo, $chat);
        return [[bz_out('Эта запись уже неактивна — перенос невозможен.', [
            [bz_btn('Мои записи', 'm:my')], [bz_btn('Записаться', 'm:book')],
        ])], ''];
    }

    // ---------- подтверждение новой записи ----------
    if ($pending !== $token) {
        $activeSame = null;
        foreach ($bookings as $b) {
            if ($b['active'] && $b['chat_id'] === $chat && $b['teacher_key'] === $slot['teacher_key'] && bz_booking_overlaps_slot($b, $slot)) {
                $activeSame = $b;
                break;
            }
        }
        if ($activeSame !== null) {
            bz_clear_session($pdo, $chat);
            return [[bz_out("Вы уже записаны на это время:\n\n" . bz_format_booking_card($activeSame), [
                [bz_btn('Мои записи', 'm:my')], [bz_btn('В меню', 'm:menu')],
            ])], ''];
        }
        bz_clear_session($pdo, $chat);
        return [[bz_out('Кнопка уже неактуальна. Выберите время заново:'), bz_begin_book_out($pdo, $cfg, $chat)], ''];
    }

    $profile = bz_get_profile($pdo, $chat);
    if (!$profile || $profile['name'] === '' || $profile['phone'] === '') {
        $sess['state'] = 'ask_name';
        $sess['data']['pending_name'] = '';
        bz_save_session($pdo, $chat, $sess);
        return [[bz_out(
            bz_format_slot_card($slot) . "\n\nКак вас зовут? Напишите имя и фамилию — сохраню их для записи.",
            [[bz_btn('Отмена', 'm:menu')]]
        )], ''];
    }

    $result = bz_atomic_book($pdo, $slot, $profile['name'], $profile['phone'], $chat, $now);
    if ($result['status'] === 'booked') {
        $booking = $result['booking'];
        bz_clear_session($pdo, $chat);
        bz_add_event($pdo, 'Новая запись: ' . $booking['subject'] . ' · ' . bz_date_short($booking['date']) . ' ' . bz_min_to_time($booking['start_min']) . ' · ' . $booking['teacher']);
        bz_notify_admin_telegram($pdo, $cfg, "Новая запись №{$booking['id']}\n" . bz_format_booking_card($booking) . "\nИсточник: " . (str_starts_with($chat, 'web-') ? 'веб-демо' : 'Telegram'));
        $text = "Вы записаны!\n\n" . bz_format_booking_card($booking) . "\n\n"
            . 'Если планы изменятся, запись можно перенести или отменить в разделе «Мои записи».';
        return [[bz_out($text, [[bz_btn('Мои записи', 'm:my')], [bz_btn('В меню', 'm:menu')]])], 'Запись оформлена'];
    }
    if ($result['status'] === 'teacher_busy') {
        return [[bz_reserved_out($pdo, $cfg, $chat, $sess, $slot)], 'Время педагога зарезервировано'];
    }
    if ($result['status'] === 'student_busy') {
        unset($sess['data']['pending_slot']);
        bz_save_session($pdo, $chat, $sess);
        $existing = $result['existing'];
        $card = $existing ? bz_format_booking_card($existing) : '';
        return [[bz_out(
            "У вас уже есть запись на это время:\n\n{$card}\n\n"
            . 'На два занятия одновременно записаться нельзя. Сначала перенесите или отмените существующую запись.',
            [
                [bz_btn('Мои записи', 'm:my')],
                [bz_btn('Выбрать другое время', 'subj:' . $slot['subject_token'] . ':0')],
                [bz_btn('В меню', 'm:menu')],
            ]
        )], ''];
    }
    if ($result['status'] === 'already_booked') {
        $existing = $result['booking'] ?? $result['existing'];
        bz_clear_session($pdo, $chat);
        return [[bz_out("Вы уже записаны на это время:\n\n" . bz_format_booking_card($existing), [
            [bz_btn('Мои записи', 'm:my')], [bz_btn('В меню', 'm:menu')],
        ])], ''];
    }
    bz_clear_session($pdo, $chat);
    return [[bz_main_out($cfg, 'Не получилось оформить запись. Попробуйте выбрать время ещё раз:')], ''];
}

function bz_my_messages(PDO $pdo, string $chat): array
{
    $bookings = array_values(array_filter(
        bz_load_bookings($pdo),
        fn($b) => $b['active'] && $b['chat_id'] === $chat
    ));
    usort($bookings, fn($a, $b) => bz_cmp_tuple(
        [$a['date'], $a['start_min'], $a['created_at']],
        [$b['date'], $b['start_min'], $b['created_at']]
    ));
    if (!$bookings) {
        return [bz_out('У вас пока нет активных записей.', [
            [bz_btn('Записаться на занятие', 'm:book')], [bz_btn('В меню', 'm:menu')],
        ])];
    }
    $messages = [];
    foreach ($bookings as $b) {
        $messages[] = bz_out(bz_format_booking_card($b), [
            [bz_btn('Перенести', 'move:' . $b['id']), bz_btn('Отменить', 'cancel:' . $b['id'])],
        ]);
    }
    $last = count($messages) - 1;
    $messages[$last]['buttons'][] = [bz_btn('В меню', 'm:menu')];
    return $messages;
}

function bz_ask_cancel_out(PDO $pdo, string $chat, string $id): array
{
    $booking = null;
    foreach (bz_load_bookings($pdo) as $b) {
        if ($b['id'] === $id) {
            $booking = $b;
            break;
        }
    }
    if ($booking === null || $booking['chat_id'] !== $chat || !$booking['active']) {
        return bz_out('Запись не найдена или уже неактивна.', [
            [bz_btn('Мои записи', 'm:my')], [bz_btn('В меню', 'm:menu')],
        ]);
    }
    $text = "Отменить это занятие?\n\n" . bz_format_booking_card($booking) . "\n\n"
        . 'После отмены время освободится для других учеников.';
    return bz_out($text, [
        [bz_btn('Да, отменить', 'cancelyes:' . $booking['id'])],
        [bz_btn('Нет, оставить', 'm:my')],
    ]);
}

function bz_cancel_yes_messages(PDO $pdo, array $cfg, string $chat, string $id): array
{
    $result = bz_cancel_booking($pdo, $id, $chat, bz_now());
    if ($result['status'] === 'cancelled') {
        $b = $result['booking'];
        bz_add_event($pdo, 'Отмена записи: ' . $b['subject'] . ' · ' . bz_date_short($b['date']) . ' ' . bz_min_to_time($b['start_min']));
        bz_notify_admin_telegram($pdo, $cfg, "Отмена записи №{$b['id']}\n" . bz_format_booking_card($b));
        return [bz_out("Запись отменена. Время снова свободно.\n\n" . bz_format_booking_card($b), [
            [bz_btn('Записаться на занятие', 'm:book')], [bz_btn('В меню', 'm:menu')],
        ])];
    }
    if ($result['status'] === 'inactive') {
        return [bz_out('Эта запись уже отменена или перенесена.', [
            [bz_btn('Мои записи', 'm:my')], [bz_btn('В меню', 'm:menu')],
        ])];
    }
    return [bz_out('Запись не найдена.', [[bz_btn('Мои записи', 'm:my')], [bz_btn('В меню', 'm:menu')]])];
}

function bz_move_messages(PDO $pdo, array $cfg, string $chat, string $id): array
{
    $bookings = bz_load_bookings($pdo);
    $old = null;
    foreach ($bookings as $b) {
        if ($b['id'] === $id && $b['chat_id'] === $chat && $b['active']) {
            $old = $b;
            break;
        }
    }
    if ($old === null) {
        return [bz_out('Запись не найдена или уже неактивна.', [
            [bz_btn('Мои записи', 'm:my')], [bz_btn('В меню', 'm:menu')],
        ])];
    }
    $sess = ['state' => 'idle', 'data' => ['flow' => 'reschedule', 'booking_id' => $old['id']]];
    bz_save_session($pdo, $chat, $sess);
    return bz_slots_messages($pdo, $cfg, $chat, bz_subject_token($old['subject']), 0);
}

// ============================================================================
// Ввод текста и callback-кнопки
// ============================================================================

function bz_is_cancel_text(string $text): bool
{
    return in_array(bz_norm($text), ['отмена', 'отменить', 'назад', 'стоп', 'cancel', 'нет'], true);
}

function bz_handle_phone_input(PDO $pdo, array $cfg, string $chat, string $rawPhone, bool $fromContact = false): array
{
    $sess = bz_get_session($pdo, $chat);
    if (($sess['state'] ?? 'idle') !== 'ask_phone') {
        if ($fromContact) {
            return bz_reply([bz_main_out($cfg, 'Спасибо! Чтобы записаться, выберите занятие и свободное время — телефон подставится автоматически.')]);
        }
        return bz_reply([bz_main_out($cfg, 'Сейчас телефон не нужен. Выберите действие:')]);
    }
    $phone = bz_normalize_phone($rawPhone);
    if ($phone === null) {
        return bz_reply([bz_out('Не похоже на номер телефона. Напишите в формате +7 999 123-45-67 или нажмите «Отмена».', [
            [bz_btn('Отмена', 'm:menu')],
        ])]);
    }
    $data = $sess['data'];
    $profile = bz_get_profile($pdo, $chat) ?? [];
    $name = (string)($data['pending_name'] ?? '') ?: (string)($profile['name'] ?? '') ?: 'Ученик';
    bz_save_profile($pdo, $chat, $name, $phone);

    $token = (string)($data['pending_slot'] ?? '');
    $sess['state'] = 'idle';
    $sess['data']['flow'] = 'book';
    unset($sess['data']['booking_id'], $sess['data']['pending_name']);
    $sess['data']['pending_slot'] = $token;
    bz_save_session($pdo, $chat, $sess);

    return bz_reply(bz_select_slot_messages($pdo, $cfg, $chat, $token));
}

function bz_handle_message(PDO $pdo, array $cfg, string $chat, ?string $text, string $firstName = '', ?string $contactPhone = null): array
{
    $text = trim((string)$text);

    if ($contactPhone !== null && trim($contactPhone) !== '') {
        return bz_handle_phone_input($pdo, $cfg, $chat, $contactPhone, true);
    }

    if (str_starts_with($text, '/')) {
        $parts = preg_split('/\s+/u', $text) ?: [$text];
        $cmd = mb_strtolower(explode('@', ltrim($parts[0], '/'))[0], 'UTF-8');
        if ($cmd === 'start') {
            bz_clear_session($pdo, $chat);
            $greeting = $firstName !== '' ? "Здравствуйте, {$firstName}!" : 'Здравствуйте!';
            return bz_reply([bz_main_out($cfg,
                "{$greeting} Это бот записи ({$cfg['center_name']}).\n\n"
                . 'Помогу выбрать свободное время и записаться на занятие, а также перенести или отменить запись.'
            )]);
        }
        if (in_array($cmd, ['book', 'zapis', 'запись', 'записаться'], true)) {
            return bz_reply([bz_begin_book_out($pdo, $cfg, $chat)]);
        }
        if (in_array($cmd, ['free', 'svobodno', 'свободно'], true)) {
            return bz_reply([bz_begin_book_out($pdo, $cfg, $chat, true)]);
        }
        if (in_array($cmd, ['my', 'moi', 'мои', 'записи'], true)) {
            bz_clear_session($pdo, $chat);
            return bz_reply(bz_my_messages($pdo, $chat));
        }
        if (in_array($cmd, ['help', 'pomosh', 'помощь'], true)) {
            bz_clear_session($pdo, $chat);
            return bz_reply([bz_help_out($cfg)]);
        }
        if (in_array($cmd, ['cancel', 'otmena', 'отмена'], true)) {
            bz_clear_session($pdo, $chat);
            return bz_reply([bz_main_out($cfg, 'Хорошо, действие отменено. Что хотите сделать?')]);
        }
        if ($cmd === 'whoami') {
            return bz_reply([bz_out("Ваш ID для настроек: {$chat}", [[bz_btn('В меню', 'm:menu')]])]);
        }
        return bz_reply([bz_main_out($cfg, 'Не знаю такой команды. Вот что я умею:')]);
    }

    if ($text === '') {
        return bz_reply([bz_main_out($cfg, 'Я понимаю текст и кнопки. Выберите действие в меню:')]);
    }

    $sess = bz_get_session($pdo, $chat);
    $state = $sess['state'] ?? 'idle';

    if ($state === 'ask_name') {
        if (bz_is_cancel_text($text)) {
            bz_clear_session($pdo, $chat);
            return bz_reply([bz_main_out($cfg, 'Хорошо, отменил. Если захотите записаться — выберите время заново.')]);
        }
        $name = bz_normalize_name($text);
        if ($name === null) {
            return bz_reply([bz_out('Пожалуйста, напишите имя и фамилию текстом — например, Иван Иванов.', [
                [bz_btn('Отмена', 'm:menu')],
            ])]);
        }
        $sess['data']['pending_name'] = $name;
        $sess['state'] = 'ask_phone';
        bz_save_session($pdo, $chat, $sess);
        return bz_reply([bz_out(
            "Приятно познакомиться, {$name}! Оставьте, пожалуйста, телефон для связи — например, +7 999 123-45-67.\n\n"
            . 'Можно просто написать номер сообщением.',
            [[bz_btn('Отмена', 'm:menu')]]
        )]);
    }

    if ($state === 'ask_phone') {
        if (bz_is_cancel_text($text)) {
            bz_clear_session($pdo, $chat);
            return bz_reply([bz_main_out($cfg, 'Хорошо, отменил. Если захотите записаться — выберите время заново.')]);
        }
        return bz_handle_phone_input($pdo, $cfg, $chat, $text);
    }

    $low = bz_norm($text);
    if (bz_is_cancel_text($text)) {
        bz_clear_session($pdo, $chat);
        return bz_reply([bz_main_out($cfg, 'Хорошо, действие отменено. Что хотите сделать?')]);
    }
    foreach (['мои запис', 'моя запись', 'перенес', 'отмен'] as $k) {
        if (str_contains($low, $k)) {
            bz_clear_session($pdo, $chat);
            return bz_reply(bz_my_messages($pdo, $chat));
        }
    }
    foreach (['свободн', 'окошк', 'окна', 'расписан'] as $k) {
        if (str_contains($low, $k)) {
            return bz_reply([bz_begin_book_out($pdo, $cfg, $chat, true)]);
        }
    }
    foreach (['запис', 'забронир', 'хочу на', 'можно на', 'запиши'] as $k) {
        if (str_contains($low, $k)) {
            return bz_reply([bz_begin_book_out($pdo, $cfg, $chat)]);
        }
    }
    foreach (['помощ', 'вопрос', 'контакт', 'телефон', 'адрес', 'как добраться', 'цен', 'стоимост', 'сколько стоит', 'оплат', 'прайс', 'метро', 'где вы'] as $k) {
        if (str_contains($low, $k)) {
            bz_clear_session($pdo, $chat);
            return bz_reply([bz_help_out($cfg, $low)]);
        }
    }
    return bz_reply([bz_main_out($cfg, 'Я помогаю записаться на занятие, проверить свободное время, перенести или отменить запись. Выберите, что нужно:')]);
}

function bz_handle_callback(PDO $pdo, array $cfg, string $chat, string $data): array
{
    $data = trim($data);
    try {
        if ($data === 'm:menu') {
            bz_clear_session($pdo, $chat);
            return bz_reply([bz_main_out($cfg)]);
        }
        if ($data === 'm:book') {
            return bz_reply([bz_begin_book_out($pdo, $cfg, $chat)]);
        }
        if ($data === 'm:free') {
            return bz_reply([bz_begin_book_out($pdo, $cfg, $chat, true)]);
        }
        if ($data === 'm:my') {
            bz_clear_session($pdo, $chat);
            return bz_reply(bz_my_messages($pdo, $chat));
        }
        if ($data === 'm:help') {
            bz_clear_session($pdo, $chat);
            return bz_reply([bz_help_out($cfg)]);
        }
        if (str_starts_with($data, 'subj:')) {
            $parts = explode(':', $data);
            $token = $parts[1] ?? '';
            $page = isset($parts[2]) ? (int)$parts[2] : 0;
            return bz_reply(bz_slots_messages($pdo, $cfg, $chat, $token, $page));
        }
        if (str_starts_with($data, 'slot:')) {
            return bz_reply(bz_select_slot_messages($pdo, $cfg, $chat, substr($data, 5)));
        }
        if (str_starts_with($data, 'confirm:')) {
            [$messages, $toast] = bz_confirm_messages($pdo, $cfg, $chat, substr($data, 8));
            return bz_reply($messages, $toast);
        }
        if (str_starts_with($data, 'cancel:')) {
            return bz_reply([bz_ask_cancel_out($pdo, $chat, substr($data, 7))]);
        }
        if (str_starts_with($data, 'cancelyes:')) {
            return bz_reply(bz_cancel_yes_messages($pdo, $cfg, $chat, substr($data, 10)));
        }
        if (str_starts_with($data, 'move:')) {
            return bz_reply(bz_move_messages($pdo, $cfg, $chat, substr($data, 5)));
        }
        return bz_reply([bz_main_out($cfg, 'Кнопка устарела. Вот главное меню:')], 'Кнопка устарела');
    } catch (Throwable $e) {
        error_log('[bot-zapisi-demo] callback error: ' . $e->getMessage() . ' @ ' . $e->getFile() . ':' . $e->getLine());
        return bz_reply([bz_main_out($cfg, 'Что-то пошло не так. Попробуйте ещё раз или напишите администратору: ' . $cfg['center_contact'])]);
    }
}

// ============================================================================
// Обзор для демо-таблицы
// ============================================================================

function bz_status_key(string $status): string
{
    $s = bz_norm($status);
    if (in_array($s, ['подтверждена', 'подтвержден', 'записан', 'записана', 'активна', 'активен'], true)) {
        return 'active';
    }
    if (str_contains($s, 'отмен')) {
        return 'cancelled';
    }
    if (str_contains($s, 'перенес')) {
        return 'rescheduled';
    }
    return 'other';
}

function bz_overview(PDO $pdo, array $cfg): array
{
    $templates = bz_load_templates($pdo);
    $bookings = bz_load_bookings($pdo);
    $now = bz_now();
    $candidates = bz_generate_candidates($templates, $now, $cfg);
    $available = bz_free_slots($candidates, $bookings);

    $activeTemplates = array_values(array_filter($templates, 'bz_template_active'));
    $teachers = [];
    $subjects = [];
    foreach ($activeTemplates as $t) {
        $teachers[$t['teacher']] = true;
        $subjects[$t['subject']] = true;
    }
    $teachers = array_keys($teachers);
    $subjects = array_keys($subjects);
    sort($teachers, SORT_NATURAL | SORT_FLAG_CASE);
    sort($subjects, SORT_NATURAL | SORT_FLAG_CASE);

    $activeCount = 0;
    foreach ($bookings as $b) {
        if ($b['active']) {
            $activeCount++;
        }
    }

    $rows = [];
    foreach (array_reverse($bookings) as $b) {
        $rows[] = [
            'id' => $b['id'],
            'date' => bz_date_full($b['date']),
            'date_short' => bz_date_short($b['date']),
            'time' => bz_time_range_booking($b),
            'teacher' => $b['teacher'],
            'subject' => $b['subject'],
            'format' => $b['format'],
            // Публичное демо не раскрывает имена учеников, пришедших через Telegram.
            'student' => str_starts_with($b['chat_id'], 'web-') ? $b['student_name'] : 'Ученик (Telegram)',
            'phone' => '', // публичное демо не отдаёт телефоны посетителей
            'chat_id' => '',
            'status' => $b['status'],
            'status_key' => bz_status_key($b['status']),
            'created_at' => $b['created_at'],
            'comment' => $b['comment'],
        ];
    }

    $events = [];
    foreach ($pdo->query('SELECT created_at, text FROM events ORDER BY id DESC LIMIT 15')->fetchAll() as $ev) {
        $events[] = ['time' => (string)$ev['created_at'], 'text' => (string)$ev['text']];
    }

    $overview = [
        'mode' => bz_google_enabled() ? 'hosted_google' : 'hosted',
        'center_name' => $cfg['center_name'],
        'contact' => $cfg['center_contact'],
        'now' => $now->format('d.m.Y H:i'),
        'stats' => [
            'free' => count($available),
            'active' => $activeCount,
            'teachers' => count($teachers),
            'subjects' => count($subjects),
            'total' => count($bookings),
        ],
        'subjects' => $subjects,
        'bookings' => $rows,
        'events' => $events,
    ];
    if (bz_google_enabled()) {
        $overview['sheet_url'] = 'https://docs.google.com/spreadsheets/d/' . rawurlencode(bz_google_spreadsheet_id()) . '/edit';
    }
    return $overview;
}

// ============================================================================
// Настройки Telegram (админка) и вебхук
// ============================================================================

function bz_get_settings(PDO $pdo): array
{
    $out = [
        'telegram_bot_token' => '',
        'telegram_bot_username' => '',
        'telegram_webhook_secret' => '',
        'admin_chat_id' => '',
    ];
    foreach ($pdo->query('SELECT key, value FROM settings')->fetchAll() as $row) {
        $key = (string)$row['key'];
        if (array_key_exists($key, $out)) {
            $out[$key] = (string)$row['value'];
        }
    }
    return $out;
}

function bz_set_setting(PDO $pdo, string $key, ?string $value): void
{
    if ($value === null || $value === '') {
        $pdo->prepare('DELETE FROM settings WHERE key = ?')->execute([$key]);
        return;
    }
    $pdo->prepare(
        'INSERT INTO settings (key, value) VALUES (?, ?)
         ON CONFLICT(key) DO UPDATE SET value = excluded.value'
    )->execute([$key, $value]);
}

function bz_mask_token(string $token): string
{
    if ($token === '') {
        return '';
    }
    $parts = explode(':', $token, 2);
    $head = $parts[0] ?? '';
    $tail = $parts[1] ?? '';
    return ($head !== '' ? $head . ':' : '') . str_repeat('•', 10) . ($tail !== '' ? mb_substr($tail, -4, null, 'UTF-8') : '');
}

function bz_public_url(array $cfg, string $path = ''): string
{
    return rtrim((string)$cfg['public_url'], '/') . '/' . ltrim($path, '/');
}

function bz_valid_bot_token(string $token): bool
{
    return (bool)preg_match('/^\d{5,20}:[A-Za-z0-9_-]{20,}$/', trim($token));
}

function bz_normalize_admin_chat($raw): ?string
{
    $value = trim((string)$raw);
    if ($value === '') {
        return '';
    }
    if (!preg_match('/^-?\d{1,20}$/', $value)) {
        return null;
    }
    return $value;
}

function bz_telegram_api(array $cfg, string $token, string $method, array $payload = [], int $timeout = 15): array
{
    $token = trim($token);
    if ($token === '') {
        return ['ok' => false, 'description' => 'Токен не задан'];
    }
    $url = 'https://api.telegram.org/bot' . $token . '/' . $method;
    $ch = curl_init($url);
    if ($ch === false) {
        return ['ok' => false, 'description' => 'Не удалось инициализировать curl'];
    }
    curl_setopt_array($ch, [
        CURLOPT_POST => true,
        CURLOPT_POSTFIELDS => json_encode($payload, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES),
        CURLOPT_HTTPHEADER => ['Content-Type: application/json', 'Accept: application/json'],
        CURLOPT_RETURNTRANSFER => true,
        CURLOPT_CONNECTTIMEOUT => min(8, max(2, $timeout)),
        CURLOPT_TIMEOUT => max(3, $timeout),
    ]);
    $raw = curl_exec($ch);
    $errno = curl_errno($ch);
    $error = curl_error($ch);
    $httpCode = (int)curl_getinfo($ch, CURLINFO_HTTP_CODE);
    curl_close($ch);
    if ($raw === false || $errno !== 0) {
        $safe = str_replace($token, '***', (string)$error);
        error_log('[bot-zapisi-demo] Telegram ' . $method . ' network error: ' . $safe);
        return ['ok' => false, 'description' => 'Нет связи с Telegram API' . ($safe !== '' ? ': ' . $safe : '')];
    }
    $data = json_decode((string)$raw, true);
    if (!is_array($data)) {
        return ['ok' => false, 'description' => 'Telegram API вернул некорректный ответ (HTTP ' . $httpCode . ')'];
    }
    if (!isset($data['error_code'])) {
        $data['error_code'] = $httpCode;
    }
    return $data;
}

function bz_telegram_send_outgoing(array $cfg, string $token, string $chatId, array $outgoing): array
{
    $keyboard = [];
    foreach (($outgoing['buttons'] ?? []) as $row) {
        $kbRow = [];
        foreach ($row as $btn) {
            if (!empty($btn['url'])) {
                $kbRow[] = ['text' => (string)$btn['text'], 'url' => (string)$btn['url']];
            } elseif (!empty($btn['data'])) {
                $kbRow[] = ['text' => (string)$btn['text'], 'callback_data' => (string)$btn['data']];
            }
        }
        if ($kbRow) {
            $keyboard[] = $kbRow;
        }
    }
    $payload = [
        'chat_id' => $chatId,
        'text' => mb_substr((string)$outgoing['text'], 0, 4096, 'UTF-8'),
        'disable_web_page_preview' => true,
    ];
    if ($keyboard) {
        $payload['reply_markup'] = ['inline_keyboard' => $keyboard];
    }
    return bz_telegram_api($cfg, $token, 'sendMessage', $payload, 15);
}

function bz_telegram_send_text(array $cfg, string $token, string $chatId, string $text): array
{
    return bz_telegram_api($cfg, $token, 'sendMessage', [
        'chat_id' => $chatId,
        'text' => mb_substr($text, 0, 4096, 'UTF-8'),
        'disable_web_page_preview' => true,
    ], 15);
}

function bz_telegram_set_webhook(array $cfg, string $token, string $secret): array
{
    return bz_telegram_api($cfg, $token, 'setWebhook', [
        'url' => bz_public_url($cfg, 'telegram/webhook'),
        'secret_token' => $secret,
        'allowed_updates' => ['message', 'callback_query'],
    ], 15);
}

function bz_telegram_set_commands(array $cfg, string $token): array
{
    $commands = [
        ['command' => 'start', 'description' => 'Главное меню'],
        ['command' => 'book', 'description' => 'Записаться на занятие'],
        ['command' => 'free', 'description' => 'Свободное время'],
        ['command' => 'my', 'description' => 'Мои записи'],
        ['command' => 'help', 'description' => 'Помощь и контакты'],
        ['command' => 'cancel', 'description' => 'Отменить действие'],
        ['command' => 'whoami', 'description' => 'Показать chat_id'],
    ];
    return bz_telegram_api($cfg, $token, 'setMyCommands', ['commands' => $commands], 15);
}

function bz_telegram_webhook_info(PDO $pdo, array $cfg): array
{
    $settings = bz_get_settings($pdo);
    $token = $settings['telegram_bot_token'];
    if ($token === '') {
        return ['ok' => false, 'description' => 'Токен не задан'];
    }
    return bz_telegram_api($cfg, $token, 'getWebhookInfo', [], 10);
}

function bz_telegram_save(PDO $pdo, array $cfg, string $newToken, string $adminChatRaw, bool $disconnect = false): array
{
    $notices = [];
    $errors = [];
    $settings = bz_get_settings($pdo);

    if ($disconnect) {
        $token = $settings['telegram_bot_token'];
        if ($token !== '') {
            $res = bz_telegram_api($cfg, $token, 'deleteWebhook', ['drop_pending_updates' => true], 12);
            if (!($res['ok'] ?? false)) {
                $errors[] = 'Не удалось удалить вебхук в Telegram: ' . ($res['description'] ?? 'неизвестная ошибка') . '. Токен всё равно удалён с сайта.';
            }
        }
        bz_set_setting($pdo, 'telegram_bot_token', null);
        bz_set_setting($pdo, 'telegram_bot_username', null);
        bz_set_setting($pdo, 'telegram_webhook_secret', null);
        $notices[] = 'Telegram-бот отключён, токен удалён с сайта.';
        return ['ok' => empty($errors), 'notices' => $notices, 'errors' => $errors];
    }

    $adminChat = bz_normalize_admin_chat($adminChatRaw);
    if ($adminChat === null) {
        $errors[] = 'Chat ID администратора должен быть числом (например, 123456789) или пустым.';
    }

    $newToken = trim($newToken);
    $token = $settings['telegram_bot_token'];

    if ($newToken !== '') {
        if (!bz_valid_bot_token($newToken)) {
            $errors[] = 'Токен не похож на токен Telegram-бота. Скопируйте его из @BotFather целиком: 123456789:AA…';
            return ['ok' => false, 'notices' => $notices, 'errors' => $errors];
        }
        $me = bz_telegram_api($cfg, $newToken, 'getMe', [], 12);
        if (!($me['ok'] ?? false)) {
            $errors[] = 'Telegram не принял токен: ' . ($me['description'] ?? 'неизвестная ошибка')
                . '. Проверьте, что токен скопирован полностью и не отозван в @BotFather.';
            return ['ok' => false, 'notices' => $notices, 'errors' => $errors];
        }
        $token = $newToken;
        $username = (string)($me['result']['username'] ?? '');
        bz_set_setting($pdo, 'telegram_bot_token', $token);
        bz_set_setting($pdo, 'telegram_bot_username', $username);
        if ($settings['telegram_webhook_secret'] === '') {
            bz_set_setting($pdo, 'telegram_webhook_secret', bin2hex(random_bytes(24)));
        }
        $notices[] = 'Токен проверен: бот @' . $username . '.';
    } elseif ($token === '') {
        if (!$errors) {
            $errors[] = 'Вставьте токен бота из @BotFather.';
        }
        return ['ok' => false, 'notices' => $notices, 'errors' => $errors];
    }

    if ($token !== '' && $adminChat !== null) {
        // Сохраняем chat ID только после того, как токен проверен (или уже был сохранён).
        bz_set_setting($pdo, 'admin_chat_id', $adminChat);
    }

    if ($token !== '') {
        $settings = bz_get_settings($pdo);
        $secret = $settings['telegram_webhook_secret'];
        if ($secret === '') {
            $secret = bin2hex(random_bytes(24));
            bz_set_setting($pdo, 'telegram_webhook_secret', $secret);
        }
        $hook = bz_telegram_set_webhook($cfg, $token, $secret);
        if (!($hook['ok'] ?? false)) {
            $errors[] = 'Токен сохранён, но вебхук не установлен: ' . ($hook['description'] ?? 'неизвестная ошибка')
                . '. Нажмите «Сохранить и подключить» ещё раз.';
        } else {
            $notices[] = 'Вебхук установлен: ' . bz_public_url($cfg, 'telegram/webhook');
        }
        $commands = bz_telegram_set_commands($cfg, $token);
        if (!($commands['ok'] ?? false)) {
            $errors[] = 'Не удалось установить меню команд: ' . ($commands['description'] ?? 'неизвестная ошибка');
        }
    }
    return ['ok' => empty($errors), 'notices' => $notices, 'errors' => $errors];
}

function bz_notify_admin_telegram(PDO $pdo, array $cfg, string $text): void
{
    try {
        $settings = bz_get_settings($pdo);
        $token = $settings['telegram_bot_token'];
        $admin = $settings['admin_chat_id'];
        if ($token === '' || $admin === '') {
            return;
        }
        $res = bz_telegram_send_text($cfg, $token, $admin, "Уведомление бота записи\n\n" . $text);
        if (!($res['ok'] ?? false)) {
            error_log('[bot-zapisi-demo] admin notify failed: ' . ($res['description'] ?? 'unknown'));
        }
    } catch (Throwable $e) {
        error_log('[bot-zapisi-demo] admin notify exception: ' . $e->getMessage());
    }
}

function bz_handle_telegram_update(PDO $pdo, array $cfg, array $update): void
{
    $settings = bz_get_settings($pdo);
    $token = $settings['telegram_bot_token'];
    if ($token === '') {
        return;
    }
    try {
        if (isset($update['callback_query']) && is_array($update['callback_query'])) {
            $cq = $update['callback_query'];
            $cbId = (string)($cq['id'] ?? '');
            $message = is_array($cq['message'] ?? null) ? $cq['message'] : [];
            $chatId = $message['chat']['id'] ?? ($cq['from']['id'] ?? null);
            if ($chatId === null) {
                return;
            }
            $data = (string)($cq['data'] ?? '');
            $reply = bz_handle_callback($pdo, $cfg, (string)$chatId, $data);
            if ($cbId !== '') {
                $payload = ['callback_query_id' => $cbId];
                if (($reply['toast'] ?? '') !== '') {
                    $payload['text'] = mb_substr((string)$reply['toast'], 0, 200, 'UTF-8');
                }
                bz_telegram_api($cfg, $token, 'answerCallbackQuery', $payload, 10);
            }
            foreach (($reply['messages'] ?? []) as $outgoing) {
                $res = bz_telegram_send_outgoing($cfg, $token, (string)$chatId, $outgoing);
                if (!($res['ok'] ?? false)) {
                    error_log('[bot-zapisi-demo] sendMessage failed: ' . ($res['description'] ?? 'unknown'));
                }
            }
            return;
        }
        if (isset($update['message']) && is_array($update['message'])) {
            $m = $update['message'];
            $chatId = $m['chat']['id'] ?? null;
            if ($chatId === null) {
                return;
            }
            $text = (string)($m['text'] ?? $m['caption'] ?? '');
            $firstName = (string)($m['from']['first_name'] ?? '');
            $contact = is_array($m['contact'] ?? null) ? ($m['contact']['phone_number'] ?? null) : null;
            $reply = bz_handle_message(
                $pdo,
                $cfg,
                (string)$chatId,
                $text,
                $firstName,
                $contact !== null ? (string)$contact : null
            );
            foreach (($reply['messages'] ?? []) as $outgoing) {
                $res = bz_telegram_send_outgoing($cfg, $token, (string)$chatId, $outgoing);
                if (!($res['ok'] ?? false)) {
                    error_log('[bot-zapisi-demo] sendMessage failed: ' . ($res['description'] ?? 'unknown'));
                }
            }
        }
    } catch (Throwable $e) {
        error_log('[bot-zapisi-demo] telegram update error: ' . $e->getMessage() . ' @ ' . $e->getFile() . ':' . $e->getLine());
    }
}

require_once __DIR__ . '/bot_google.php';
