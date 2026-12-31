# Website enquiry intake

`POST /api/v1/website-enquiries` on the public ERP hostname accepts UTF-8 JSON over HTTPS in production. Send the server-side credential in `Authorization: Bearer <key>`. No browser session or form token is required. The existing `/enquire` form still uses its normal CSRF protection. Use the same enquiry UUID for every delivery attempt.

## Contract details

- Success returns exactly `{"status":"created"}` with HTTP 201 or `{"status":"already_received"}` with HTTP 200. The UUID is scoped to the institute authenticated by the key. Replays leave the first lead unchanged.
- Required fields are `enquiry_id`, `name`, `phone`, `course`, `source` and `submitted_at`. The body must be a JSON object. Additional fields are rejected except `institute_id`, which is ignored. Omit it in the sender.
- Name, course, and source limits are 120, 255, and 120 characters. Phone is exactly 10 ASCII digits starting with 6–9. A valid email is optional and may be omitted, null, or empty. Message is optional and, when present, must be text of at most 4,000 characters. Send a timestamp with an explicit offset or `Z`.
- Requests are limited to 16 KiB and 30 attempts per minute per client address. The limiter uses the app’s trusted proxy configuration and shared production storage. Clients behind the same egress address share the limit.
- HTTP 400 reports field names and fixed validation messages. HTTP 401 signals invalid credentials. HTTP 413 and 415 indicate an oversized body or unsupported media type. HTTP 429 signals throttling. HTTP 503 is retryable, including when the institute has no eligible active administrator.
- The website team should confirm how it records 413 and 415 delivery failures, confirm these field limits against its form, and pace scheduled retries within the shared limit. Keep response handling limited to status codes and fixed field diagnostics.

Leads go to the active institute administrator with the lowest user ID and a follow-up date of today in IST. The course is stored as text. A repeat phone is flagged in the new lead’s notes and has the same API response as any new enquiry. Intake diagnostics are fixed strings. Throttle logs use a keyed address digest. Keep body and Authorization capture disabled in any surrounding request tracing or log exports.

## Manual schema change

The standalone MySQL migration is `migrations/20261230_website_enquiry_intake.sql`. Before a separately approved change, verify InnoDB and the signed ID types on the target, rehearse on a disposable clone, and record the backup and rollback window. The migration adds two tables and leaves existing leads unchanged. SQLite initialization creates the two tables in the existing SQLite path. MySQL startup does not execute the intake migration. The application’s existing startup behavior still applies.

If rolling back the application, pause the sender and keep both intake tables so pending UUIDs keep their deduplication history. A destructive table rollback requires a separate backup, reconciliation and approval.

## Key handoff and rotation

Run the helper manually on a POSIX operator host. Use an operator-owned directory outside any Git checkout with permissions `0700`. The helper generates a 256-bit random credential and writes it and its SHA-256 digest to a new file with permissions `0600`. Standard output contains only a fixed success message.

```sh
python -m ops.website_enquiry_keys --institute-id "$INSTITUTE_ID" \
  --label website-worker --out "$PRIVATE_DIR/website-enquiry-handoff.json"
```

For a local test database, append `--sqlite "$LOCAL_DB_PATH"` to register the digest in an existing database with the intake schema. Also supply `--rotate-key-id "$OLD_KEY_ID"` to revoke that active key for the same institute in the registration transaction. With no SQLite argument, the helper is offline. A rotation ID in that mode records the intended replacement in the private handoff only.

For a separately approved MySQL change, use an authorized operator with access to the key table. Insert the institute ID, a non-personal label, the **digest** and a UTC creation timestamp using bound parameters. Transfer the credential from the private handoff directly into the sender’s secret storage. Confirm delivery with the new credential on the authorized target, then set `is_active=0` and `revoked_at` for the exact previous key ID and institute. The overlap permits a coordinated switch. Remove the temporary handoff under the operator’s secret-handling procedure.

Keep the credential out of command arguments, chat, logs, and Git. The application never generates keys during startup or deployment.
