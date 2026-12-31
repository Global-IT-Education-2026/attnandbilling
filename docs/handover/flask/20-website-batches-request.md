# Website batches request

**Requested by the website team.** Requests 1 and 2 are needed before Monday, 11 January 2027.

1. Add a **Show on website** checkbox to batch create and edit and a **Website** indicator on the batch list. Existing and new batches start with visibility off. Keep the setting in a separate table so it can be edited independently of the April Head Office lock.
2. Add a bearer-authenticated, read-only `GET /api/v1/website-batches`. The key identifies the institute. Include only explicitly enabled active batches at active branches and courses owned by that institute, with valid schedules ending today or later in IST. Return the course and branch display names, start and end dates, and start and end times. Do not return internal IDs, staff or student data, capacity, or fees.
3. The supplied handover reports two exact branch matches, and 13 new courses added live via PR #30 with the previous 22 untouched.
4. The supplied ERP snapshot reports 3 enquiries and a latest enquiry at `2026-12-31T12:00:52+05:30`.

The request leaves the existing enquiry endpoint and its keys independent. Handover 03 covers the April lock, and handover 04 covers the Django copy and schema notice. The API contract and operational handoff are in [handover 21](21-website-batches-api-handover-for-gitwebsite.md).
