# Website batch schedule API handover

**To:** Website team (`gitwebsite`)

**ERP status:** **LIVE in production** as of **31 December 2026** (`global-it-erp-production-release-a520888`, PR #33). Both `website_batches` and `website_batch_api_keys` are created on Cloud SQL, and the Institute 1 batch API key (`label = gitwebsite-batches`, ID `1`) is registered as a SHA-256 hash only. Naveen holds the raw key privately for server-side delivery.

## Production URL and authentication

```text
GET https://www.globaliterp.com/api/v1/website-batches
Authorization: Bearer <ERP_BATCH_KEY>
User-Agent: gitwebsite-batch-sync/1.0
```

Use the `www.` URL. The apex domain returns a 301 redirect and clients may drop the Authorization header on redirect. **Always send an explicit `User-Agent` header** (for example `gitwebsite-batch-sync/1.0` or use `requests`): Python's default `Python-urllib/3.12` User-Agent is blocked with HTTP `403` by Cloudflare before reaching the ERP. Configure `ERP_BATCH_URL` and `ERP_BATCH_KEY` privately on the website server. Fetch server-side and keep the key out of client code, Git, chat, and logs.

The batch API accepts only active batch keys. The enquiry key continues to be used with the existing enquiry POST. Query parameters, including `institute_id`, do not change the institute selected by the key.

## Response contract

```json
{
  "generated_at": "2026-12-31T11:00:00+05:30",
  "batches": [
    {
      "course": "TallyPrime Accounting & GST Foundation",
      "branch": "Hoskote Branch",
      "start_date": "2027-01-11",
      "end_date": "2027-02-06",
      "start_time": "10:00",
      "end_time": "12:00"
    }
  ]
}
```

Every batch object has exactly those six keys. Dates use `YYYY-MM-DD`, times use 24-hour `HH:MM`, and `generated_at` is an ISO 8601 timestamp in IST. Results sort by start date and time. No matches return an empty `batches` array with a fresh `generated_at`. An explicitly enabled batch must have active course and branch records in the key’s institute, active batch status, and valid dates and times. An end date of today in IST is included. Future active batches are included.

| HTTP | Body | Website handling |
| --- | --- | --- |
| 200 | `{"generated_at":"…","batches":[…]}` | Use the returned list, including an empty list. |
| 400 | `{"error":"https_required"}` | Correct the URL to HTTPS. |
| 401 | `{"error":"unauthorized"}` | Check the private batch key and its active status. |
| 429 | `{"error":"rate_limited"}` | Back off. The limit is 30 requests a minute per client address. |
| 503 | `{"error":"unavailable"}` | Retry with backoff and contact ERP if it persists. The migration may be pending. |

Responses use `Cache-Control: no-store`. Log only status and operational timing.

## ERP visibility setting

Select **Show on website** when creating a batch. On edit, use **Save website visibility** to update the checkbox independently of the batch details. This allows the visibility setting to continue through the future Head Office lock. The **Website** badge indicates that the checkbox is on. API eligibility also depends on status, dates, course and branch checks. Each change records the actor, batch, previous state and new state in the ERP activity log.

The response contract matches [handover 20](20-website-batches-request.md). The edit screen uses a dedicated save action. A missing manual migration leaves visibility off and the controls disabled until the table exists.

## Private key provisioning and rotation

Apply [the manual migration](../../../migrations/20270101_website_batches.sql) only after a separate approval. Then generate a new key offline on a POSIX host using a new file in an owner-only directory outside Git.

```sh
python -m ops.website_batch_keys --institute-id <id> --label <service-label> --out <private-directory>/website-batch-key.json
```

The JSON is private and contains the raw key and its SHA-256 digest. The command prints only a confirmation. For a separately authorized database operation, bind the institute, service label, digest and UTC creation timestamp from the file into the following SQL. Pass only the digest to MySQL.

```sql
INSERT INTO website_batch_api_keys (institute_id, label, key_hash, created_at)
VALUES (?, ?, ?, ?);
```

To rotate, generate another key with `--rotate-key-id <old-batch-key-id>` to record the intended replacement. Insert the new digest, update the server-side website configuration, and verify the new key on the batch endpoint before revoking the previous key. Bind the UTC revocation timestamp and old key ID for the same institute. Verify one row was affected and commit the revocation. Keep these operations confined to the batch key table.

```sql
UPDATE website_batch_api_keys
SET is_active = 0, revoked_at = ?
WHERE institute_id = ? AND id = ? AND is_active = 1 AND revoked_at IS NULL;
```

Transfer the raw key to the website operator through the approved secret channel. Remove the private handoff file according to the operator’s secret handling procedure.

## Verified live checks · 31 December 2026

- **Request 3 (branches & courses)** — Both branches (`Head Office`, `Hoskote Branch`) match exactly. All **13 new courses** (`GIT - 101` to `GIT - 302`) and their 39 fee components are live in Institute 1 via PR #30 (`ops/seed_new_courses_2027.py`, repeat dry-run `0 / 0`); the previous 22 courses remain untouched.
- **Request 4 (enquiries & retry task)** — Closed. ERP `website_enquiries` reported **`3` rows**, latest **`2026-12-31T12:00:52+05:30`**, and Naveen verified that `flask send-enquiries` is **enabled and error-free** on PythonAnywhere Tasks.
- **Live batch API smoke checks (`release-a520888`)**:
  - `GET https://www.globaliterp.com/api/v1/website-batches` without key → `401 {"error":"unauthorized"}`
  - `GET https://www.globaliterp.com/api/v1/website-batches` with live batch key + `User-Agent` → `200`, `cache-control: no-store`, `{"batches":[],"generated_at":"2026-12-31T17:40:14+05:30"}`
  - `POST https://www.globaliterp.com/api/v1/website-enquiries` with the batch key → `401 {"error":"unauthorized"}` (cross-key isolation verified live)
  - Note: Python's default `urllib.request` User-Agent received Cloudflare `403`; send a standard `User-Agent` header when calling the endpoint.
- **Pending final website-side check** — Naveen will tick **Show on website** on a real upcoming batch in `/attendance/batches` and verify it appears/disappears cleanly on the live endpoint after `ERP_BATCH_KEY` is configured on `gitwebsite`.
