<?php
// ===================================================================== //
//  Quillharbor legacy reference -- lib.php                              //
//                                                                      //
//  FROZEN / NOT EXECUTED. This file is documentation, not a service:   //
//  the harness never runs it and no credentials live here. It records  //
//  what the old PHP/MySQL application (environment/legacy/schema.sql)  //
//  did to its rows, so the migration can reproduce that behaviour.     //
//                                                                      //
//  Fictional synthetic community for craft writers. All identifiers,   //
//  handles and e-mail domains below are invented; addresses are only   //
//  ever read from the members table and are never stored twice.        //
// ===================================================================== //

declare(strict_types=1);

const QH_APP_TZ = 'UTC';       // server clock, used for "now"
const QH_DEFAULT_TZ = 'UTC';   // used when a client posts no timezone

/* ------------------------------------------------------------------ */
/*  Connection and bootstrap                                          */
/* ------------------------------------------------------------------ */

function qh_db(): PDO
{
    static $pdo = null;
    if ($pdo instanceof PDO) {
        return $pdo;
    }
    $dsn = sprintf(
        'mysql:host=%s;port=%s;dbname=legacy;charset=utf8mb4',
        getenv('LEGACY_MYSQL_HOST') ?: 'mysql',
        getenv('LEGACY_MYSQL_PORT') ?: '3306'
    );
    $pdo = new PDO(
        $dsn,
        (string) getenv('LEGACY_MYSQL_USER'),
        (string) getenv('LEGACY_MYSQL_PASSWORD'),
        [
            PDO::ATTR_ERRMODE            => PDO::ERRMODE_EXCEPTION,
            PDO::ATTR_DEFAULT_FETCH_MODE => PDO::FETCH_ASSOC,
            PDO::ATTR_EMULATE_PREPARES   => false,
        ]
    );
    return $pdo;
}

function qh_json(array $data, int $status = 200): void
{
    http_response_code($status);
    header('Content-Type: application/json; charset=utf-8');
    echo json_encode($data, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES);
}

function qh_fail(int $status, string $code, string $message): void
{
    qh_json(['error' => ['code' => $code, 'message' => $message]], $status);
    exit;
}

/* ------------------------------------------------------------------ */
/*  Time: local wall-clock strings, displayed in the row's own zone    */
/* ------------------------------------------------------------------ */

// The old application samples a naive local time and stores it verbatim as
// 'YYYY-MM-DD HH:MM:SS'. The zone the author was in goes into the tz column.
function qh_now_local(string $tz): string
{
    try {
        $zone = new DateTimeZone($tz === '' ? QH_DEFAULT_TZ : $tz);
    } catch (Exception $e) {
        $zone = new DateTimeZone(QH_DEFAULT_TZ);   // unknown zone falls back
    }
    return (new DateTimeImmutable('now', $zone))->format('Y-m-d H:i:s');
}

// Feed rendering: the stored string is printed as if it were the reader's
// local time. No zone conversion is ever performed -- the display only
// appends the label taken from the row's tz column.
function qh_display_time(array $row, string $tzColumn = 'tz'): string
{
    $tz = (string) ($row[$tzColumn] ?? '');
    $label = $tz === '' ? 'unknown zone' : $tz;
    return sprintf('%s (%s)', $row['created_at'] ?? '', $label);
}

/* ------------------------------------------------------------------ */
/*  posts.meta: a PHP-serialized array written by the web client       */
/* ------------------------------------------------------------------ */

function qh_encode_meta(string $client, string $lang, array $crossposts): string
{
    return serialize([
        'client'     => $client,
        'lang'       => $lang,
        'crossposts' => array_values($crossposts),
    ]);
}

// Read it back defensively: truncated or non-array blobs are common, and
// serialize() counts string lengths in BYTES, not characters.
function qh_decode_meta(string $blob): array
{
    $empty = ['client' => '', 'lang' => '', 'crossposts' => []];
    if ($blob === '') {
        return $empty;
    }
    $value = @unserialize($blob, ['allowed_classes' => false]);
    if (!is_array($value)) {
        return $empty;
    }
    return [
        'client'     => is_string($value['client'] ?? null) ? $value['client'] : '',
        'lang'       => is_string($value['lang'] ?? null) ? $value['lang'] : '',
        'crossposts' => is_array($value['crossposts'] ?? null) ? $value['crossposts'] : [],
    ];
}

/* ------------------------------------------------------------------ */
/*  posts.tags: free text typed into a comma separated form field      */
/* ------------------------------------------------------------------ */

function qh_split_tags(string $raw): array
{
    if (trim($raw) === '') {
        return [];
    }
    return array_values(array_filter(array_map('trim', explode(',', $raw)), 'strlen'));
}

function qh_join_tags(array $tags): string
{
    return implode(', ', $tags);
}

/* ------------------------------------------------------------------ */
/*  Reads                                                             */
/* ------------------------------------------------------------------ */

function qh_feed(int $limit = 20, int $offset = 0): array
{
    $sql = 'SELECT p.id, p.author_id, p.body, p.visibility, p.parent_id, p.tags, p.meta,'
         . ' p.created_at, p.tz, p.updated_at, p.rev, p.deleted_at, m.handle'
         . ' FROM posts p LEFT JOIN members m ON m.id = p.author_id'
         . ' ORDER BY p.created_at DESC, p.id DESC LIMIT :limit OFFSET :offset';
    $stmt = qh_db()->prepare($sql);
    $stmt->bindValue(':limit', $limit, PDO::PARAM_INT);
    $stmt->bindValue(':offset', $offset, PDO::PARAM_INT);
    $stmt->execute();
    $items = [];
    foreach ($stmt->fetchAll() as $row) {
        $meta = qh_decode_meta((string) $row['meta']);
        $items[] = [
            'id'         => (int) $row['id'],
            'author'     => $row['handle'],
            'body'       => $row['body'],
            'visibility' => $row['visibility'],
            'parent_id'  => $row['parent_id'] === null ? null : (int) $row['parent_id'],
            'tags'       => qh_split_tags((string) $row['tags']),
            'client'     => $meta['client'],
            'lang'       => $meta['lang'],
            'crossposts' => $meta['crossposts'],
            'created_at' => qh_display_time($row),
            'updated_at' => $row['updated_at'],
            'rev'        => (int) $row['rev'],
            'deleted_at' => $row['deleted_at'],
        ];
    }
    return $items;
}

/* ------------------------------------------------------------------ */
/*  Writers: every mutation bumps rev and rewrites updated_at          */
/* ------------------------------------------------------------------ */

function qh_create_post(int $authorId, string $body, string $visibility, ?int $parentId,
                        string $tags, string $tz, array $meta): int
{
    $now = qh_now_local($tz);
    $stmt = qh_db()->prepare(
        'INSERT INTO posts (author_id, body, visibility, parent_id, tags, meta, created_at, tz, updated_at, rev)'
        . ' VALUES (:author, :body, :vis, :parent, :tags, :meta, :created, :tz, :updated, 1)'
    );
    $stmt->execute([
        ':author'  => $authorId,
        ':body'    => $body,
        ':vis'     => $visibility === '' ? 'public' : $visibility,
        ':parent'  => $parentId,
        ':tags'    => $tags,
        ':meta'    => qh_encode_meta(
            (string) ($meta['client'] ?? ''),
            (string) ($meta['lang'] ?? ''),
            (array) ($meta['crossposts'] ?? [])
        ),
        ':created' => $now,
        ':tz'      => $tz,
        ':updated' => $now,
    ]);
    return (int) qh_db()->lastInsertId();
}

// Edit: append a revision row, then overwrite the body and bump rev.
function qh_edit_post(int $postId, int $editorId, string $body): void
{
    $db = qh_db();
    $stmt = $db->prepare('SELECT id, tz, rev FROM posts WHERE id = :id');
    $stmt->execute([':id' => $postId]);
    $post = $stmt->fetch();
    if (!$post) {
        qh_fail(404, 'not_found', 'post not found');
    }
    $now = qh_now_local((string) $post['tz']);
    $db->beginTransaction();
    $db->prepare('INSERT INTO post_revisions (post_id, body, edited_by, created_at, tz)
                  VALUES (?, ?, ?, ?, ?)')
       ->execute([$postId, $body, $editorId, $now, $post['tz']]);
    $db->prepare('UPDATE posts SET body = ?, updated_at = ?, rev = rev + 1 WHERE id = ?')
       ->execute([$body, $now, $postId]);
    $db->commit();
}

// Delete is a soft delete: the row and its children stay, deleted_at is set.
function qh_delete_post(int $postId): void
{
    $stmt = qh_db()->prepare('SELECT tz FROM posts WHERE id = :id');
    $stmt->execute([':id' => $postId]);
    $row = $stmt->fetch();
    if (!$row) {
        qh_fail(404, 'not_found', 'post not found');
    }
    $now = qh_now_local((string) $row['tz']);
    qh_db()->prepare('UPDATE posts SET deleted_at = ?, updated_at = ?, rev = rev + 1 WHERE id = ?')
           ->execute([$now, $now, $postId]);
}

// Likes are append-only: no duplicate check, and no unique key on the table.
function qh_like(int $userId, int $postId): void
{
    qh_db()->prepare('INSERT INTO likes (user_id, post_id, created_at, tz) VALUES (?, ?, ?, ?)')
           ->execute([$userId, $postId, qh_now_local(QH_APP_TZ), QH_APP_TZ]);
}

function qh_unlike(int $userId, int $postId): void
{
    qh_db()->prepare('DELETE FROM likes WHERE user_id = ? AND post_id = ?')
           ->execute([$userId, $postId]);
}

// Follows are append-only too; the UI hides the button, the API never checked.
function qh_follow(int $followerId, int $followeeId): void
{
    qh_db()->prepare('INSERT INTO follows (follower_id, followee_id, created_at, tz) VALUES (?, ?, ?, ?)')
           ->execute([$followerId, $followeeId, qh_now_local(QH_APP_TZ), QH_APP_TZ]);
}

function qh_unfollow(int $followerId, int $followeeId): void
{
    qh_db()->prepare('DELETE FROM follows WHERE follower_id = ? AND followee_id = ?')
           ->execute([$followerId, $followeeId]);
}

function qh_touch_member(int $memberId): void
{
    qh_db()->prepare('UPDATE members SET rev = rev + 1, updated_at = ? WHERE id = ?')
           ->execute([qh_now_local(QH_APP_TZ), $memberId]);
}

/* ------------------------------------------------------------------ */
/*  Router (index.php calls this; documented for completeness)         */
/* ------------------------------------------------------------------ */

function qh_route(string $method, string $route, array $input): void
{
    $actor = (int) ($_SERVER['HTTP_X_USER_ID'] ?? 0);
    if ($method === 'GET' && $route === '/posts') {
        qh_json(['items' => qh_feed((int) ($_GET['limit'] ?? 20), (int) ($_GET['offset'] ?? 0))]);
        return;
    }
    if ($method === 'POST' && $route === '/posts') {
        $id = qh_create_post(
            $actor,
            (string) ($input['body'] ?? ''),
            (string) ($input['visibility'] ?? 'public'),
            isset($input['parent_id']) ? (int) $input['parent_id'] : null,
            qh_join_tags((array) ($input['tags'] ?? [])),
            (string) ($input['tz'] ?? QH_APP_TZ),
            (array) ($input['meta'] ?? [])
        );
        qh_json(['id' => $id], 201);
        return;
    }
    if (preg_match('#^/posts/(\d+)$#', $route, $m)) {
        $postId = (int) $m[1];
        if ($method === 'PATCH') {
            qh_edit_post($postId, $actor, (string) ($input['body'] ?? ''));
            qh_json(['ok' => true]);
            return;
        }
        if ($method === 'DELETE') {
            qh_delete_post($postId);
            qh_json(['ok' => true]);
            return;
        }
    }
    if (preg_match('#^/posts/(\d+)/like$#', $route, $m)) {
        if ($method === 'POST') {
            qh_like($actor, (int) $m[1]);
            qh_json(['ok' => true], 201);
            return;
        }
        if ($method === 'DELETE') {
            qh_unlike($actor, (int) $m[1]);
            qh_json(['ok' => true]);
            return;
        }
    }
    if (preg_match('#^/users/([^/]+)/follow$#', $route, $m)) {
        $target = qh_member_id_by_handle(rawurldecode($m[1]));
        if ($target === null) {
            qh_fail(404, 'not_found', 'no such member');
        }
        if ($method === 'POST') {
            qh_follow($actor, $target);
            qh_json(['ok' => true], 201);
            return;
        }
        if ($method === 'DELETE') {
            qh_unfollow($actor, $target);
            qh_json(['ok' => true]);
            return;
        }
    }
    qh_fail(404, 'not_found', 'no such route');
}

// The legacy lookup is an exact string match on the stored handle: no
// normalization, no case folding, no trimming. Duplicate spellings of the
// same person are simply different rows.
function qh_member_id_by_handle(string $handle): ?int
{
    $stmt = qh_db()->prepare('SELECT id FROM members WHERE handle = :handle LIMIT 1');
    $stmt->execute([':handle' => $handle]);
    $id = $stmt->fetchColumn();
    return $id === false ? null : (int) $id;
}

// Legacy activity counters: count the raw rows. Duplicate likes and follows
// therefore inflate the numbers, and deleted posts keep their likes.
function qh_raw_like_count(int $postId): int
{
    $stmt = qh_db()->prepare('SELECT COUNT(*) FROM likes WHERE post_id = :post_id');
    $stmt->execute([':post_id' => $postId]);
    return (int) $stmt->fetchColumn();
}

function qh_raw_follower_count(int $memberId): int
{
    $stmt = qh_db()->prepare('SELECT COUNT(*) FROM follows WHERE followee_id = :member_id');
    $stmt->execute([':member_id' => $memberId]);
    return (int) $stmt->fetchColumn();
}

