<?php
// ===================================================================== //
//  Quillharbor legacy reference -- index.php                            //
//                                                                      //
//  FROZEN / NOT EXECUTED. The old public front controller. Kept only   //
//  to document the routes the PHP application answered; the harness    //
//  never runs it and it holds no credentials.                          //
//                                                                      //
//  Routes                                                                //
//    GET    /posts                  feed, rendered in the row's local   //
//                                  wall-clock time (see qh_display_time) //
//    POST   /posts                  create (bumps rev to 1)              //
//    PATCH  /posts/{id}             edit: revision row + rev/updated_at //
//    DELETE /posts/{id}             soft delete: sets deleted_at, bumps //
//    POST   /posts/{id}/like        append-only insert (no dup check)   //
//    DELETE /posts/{id}/like        delete every row of the pair        //
//    POST   /users/{handle}/follow  append-only insert (no dup check)   //
//    DELETE /users/{handle}/follow  delete every row of the pair        //
// ===================================================================== //

declare(strict_types=1);

require_once __DIR__ . '/lib.php';

$method = strtoupper($_SERVER['REQUEST_METHOD'] ?? 'GET');
$route  = rtrim(parse_url($_SERVER['REQUEST_URI'] ?? '/', PHP_URL_PATH) ?: '/', '/');
$route  = $route === '' ? '/' : $route;

$raw = file_get_contents('php://input');
$input = [];
if (is_string($raw) && $raw !== '') {
    $decoded = json_decode($raw, true);
    if (is_array($decoded)) {
        $input = $decoded;
    }
}

try {
    qh_route($method, $route, $input);
} catch (Throwable $e) {
    // The old app returned PHP error text to the browser; the canonical
    // store is expected to be stricter than this.
    qh_fail(500, 'internal_error', 'legacy failure');
}

// --- Notes for whoever migrates the data ------------------------------- //
//                                                                        //
// * posts.body is whatever the form submitted: CRLF survives, trailing   //
//   spaces survive, hashtags and @mentions are never extracted here.     //
// * posts.meta is serialize() output and may be clipped by the TEXT      //
//   column or by a failed write, so truncated blobs are expected.        //
// * posts.parent_id is copied from the client and never validated, so it //
//   can point at a missing row, at a deleted row, at a later row or at   //
//   the row itself; the old reading code simply stopped at a miss.       //
// * members.email is only ever displayed to its owner; it is PII and     //
//   must not be carried into the canonical database in any form.         //
// * members.status is one of active, suspended, anonymized, deleted;     //
//   anonymized/deleted rows keep whatever handle they were created with. //
// ----------------------------------------------------------------------- //
