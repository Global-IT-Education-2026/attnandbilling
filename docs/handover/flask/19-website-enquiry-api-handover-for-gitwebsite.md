# Handover to Website Team (`gitwebsite`): ERP Enquiry API is Live

**Date:** 31 December 2026
**From:** Flask ERP (`attnandbilling`) team
**To:** Website (`gitwebsite`) team — Task **T7**
**ERP Status:** **ACCEPTED & LIVE** on `main` (`5a45f4f`, Cloud Run revision `global-it-erp-production-release-5a45f4f`).
**Security Note:** Do **not** commit or paste API keys in chat, code, or PRs. Naveen holds the live `ERP_ENQUIRY_KEY` separately and will add it to PythonAnywhere when T7 is ready.

---

## 1. Live Endpoint (Important: Use `www.`)

```text
POST https://www.globaliterp.com/api/v1/website-enquiries
```

> **Important:** Always use **`https://www.globaliterp.com`**. The bare domain `https://globaliterp.com` returns a Cloudflare **`301 Moved Permanently`** redirect, which can break `POST` requests or drop the `Authorization` header.

Live unauthenticated probe verified on 31 December 2026:
- `POST https://globaliterp.com/api/v1/website-enquiries` → `301` (Cloudflare)
- `POST https://www.globaliterp.com/api/v1/website-enquiries` → **`401 {"error":"unauthorized"}`** (HTTPS, `ProxyFix`, `@csrf.exempt`, and Bearer auth all confirmed working)

---

## 2. Environment Variables for PythonAnywhere

```text
ERP_ENQUIRY_URL=https://www.globaliterp.com/api/v1/website-enquiries
ERP_ENQUIRY_KEY=<supplied privately by Naveen>
```

Keep sending **off** whenever either variable is empty.

---

## 3. Request Contract

- **Headers:**
  - `Authorization: Bearer <ERP_ENQUIRY_KEY>`
  - `Content-Type: application/json`
- **Maximum body size:** **16 KiB** (`16,384` bytes)
- **Strict JSON:** No duplicate keys, no `NaN`/`Infinity`, UTF-8 JSON object.
- **No unknown fields:** Extra keys return `400` (`institute_id` is ignored if sent, and always derived solely from the Bearer key).

| Field | Required | Exact ERP Validation Rule |
|---|---|---|
| `enquiry_id` | Yes | Valid UUID string (same UUID on every retry; unique per institute) |
| `name` | Yes | Non-empty string, **≤ 120 characters**, no control characters |
| `phone` | Yes | Exact **10 digits** matching `^[6-9][0-9]{9}$` |
| `email` | No | Valid email (**≤ 254 characters**) or omitted / `null` / `""` |
| `course` | Yes | Non-empty string, **≤ 255 characters** (unknown course names are accepted and saved as text) |
| `message` | No | Text, **≤ 4,000 characters** (newlines/tabs allowed) |
| `source` | Yes | Non-empty string, **≤ 120 characters** (e.g. `course_detail`) |
| `submitted_at` | Yes | ISO 8601 timestamp **with explicit timezone offset** (e.g. `+05:30` or `Z`; naive timestamps rejected `400`) |

Example payload (synthetic):

```json
{
  "enquiry_id": "7f0c1c0e-8a53-4c58-9a55-0d6f3a1b2c4d",
  "name": "Test Student",
  "phone": "9876543210",
  "course": "TallyPrime Accounting & GST Foundation",
  "source": "course_detail",
  "submitted_at": "2026-12-30T10:15:00+05:30"
}
```

---

## 4. Responses & Website Retry Rules

| HTTP Status | Response Body | Website Action (T7) |
|---|---|---|
| **`201`** | `{"status": "created"}` | Mark as **sent** |
| **`200`** | `{"status": "already_received"}` | Mark as **sent** (duplicate `enquiry_id` retry safely ignored) |
| **`400`** | `{"error": "...", "fields": {...}}` | **Do NOT retry.** Mark failed, log status & field names only (no PII) |
| **`413`** | `{"error": "payload_too_large"}` | **Do NOT retry** (> 16 KiB). Mark failed, log status only |
| **`415`** | `{"error": "unsupported_media_type"}` | **Do NOT retry** (missing/wrong `Content-Type`). Mark failed, log status only |
| **`401`** | `{"error": "unauthorized"}` | **Keep & retry**, log an error (key missing, wrong, or revoked) |
| **`429`** | `{"error": "rate_limited"}` | **Keep & retry** with backoff (limit: **30 requests/minute** per client IP) |
| **`5xx` / timeout** | `{"error": "unavailable"}` or timeout | **Keep & retry** (use 5-second request timeout) |

Never expect or parse `lead_id` or duplicate-phone status from the response.

---

## 5. ERP Behavior Confirmed
- **Lead created with:** `lead_source = 'Website'`, `stage = 'New Lead'`, `status = 'active'`, `next_followup_date` = today (IST), assigned to an active Institute 1 admin.
- **Repeat phone number:** Still creates a new lead, returns normal `201 {"status": "created"}`, and adds a repeat-phone note visible to staff.
- **Unknown course name:** Still creates the lead and stores the course string as text.
- **Logging:** The ERP never logs names, phones, emails, messages, raw client IPs, or API keys.

Website enquiry SMS alerts are off unless ERP sets `WEBSITE_ENQUIRY_ALERT_PHONES_INST_<id>`.
Set it to one E.164 number for an authorized staff recipient in that institute.
ERP attempts one generic SMS after a new lead commits.
Replays and invalid submissions do not send an SMS.
The delivery response contract is unchanged, including if the SMS attempt fails.

---

## 6. Going Live Checklist
1. Finish and merge **Task T7** in `gitwebsite` (sending stays off until env vars are set).
2. Naveen sets `ERP_ENQUIRY_URL` (with `www.`) and `ERP_ENQUIRY_KEY` on PythonAnywhere and enables the scheduled `flask send-enquiries` retry task.
3. Submit **one made-up test enquiry** from the website.
4. Confirm it appears in **ERP → Leads** (`Website`, `New Lead`, due today), then delete the test lead.
5. Repeat with the same `enquiry_id` only in tests (against a fake ERP — never spam live).
6. For key rotation later, ERP hashes are replaceable in `website_enquiry_api_keys` with zero code changes.
