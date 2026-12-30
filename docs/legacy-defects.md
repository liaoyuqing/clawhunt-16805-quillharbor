# Legacy defects the migration must neutralise

State observed in the frozen legacy application (see environment/legacy):

1. Wide `posts` table mixes content, visibility and presentation metadata.
2. `meta` is a PHP-serialized array; truncated or non-array values exist.
3. `tags` is a comma-joined form field; entries may be duplicated, prefixed with
   a hash, uppercase or invalid.
4. Timestamp columns are local wall-clock strings with a per-row IANA zone; some
   rows fall into a DST gap or an ambiguous fall-back hour, and some zones are
   empty or unknown.
5. `likes` and `follows` are append-only with duplicate pairs and no unique key.
6. Edits append `post_revisions` rows and bump `rev`; the newest body may equal or
   differ from the revision list.
7. Deletes set `deleted_at` but leave children pointing at the deleted parent;
   the parent graph also contains cycles and dangling ids.
8. `members.email` is PII; handles differ only by case, punctuation, Unicode
   compatibility forms, length or empties; statuses include anonymized/deleted.
9. Some bodies are blank after trimming, or authored by a deleted member; both act
   as tombstones once canonicalised.

The canonical rules in instruction.md resolve each of these; the grader's
`checks/expected.py` is an independent implementation of the same rules.
