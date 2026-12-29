# Reopened receivables and stale installment remarks

The 28 Dec 2026 local dump records invoice 7 at ₹22,000, with ₹10,000 paid
and a ₹12,000 write-off. The invoice is marked `full`. Its first schedule row
is ₹22,000 and the next two are ₹6,000 each, giving ₹34,000 scheduled. Two
other invoices exceed their posted totals in the dump. One has the same
full-invoice first row pattern and one has a custom schedule.

The legacy full-payment invoice edit updates installment 1 to the full
invoice amount and leaves later rows in place. This explains how the
full-invoice pattern can arise. The dump records the resulting rows but
does not identify the historical edit or establish how the custom schedule
became oversized. The ledger caps collectible dues at the posted invoice
amount. It retains the schedule and its history.

## Read-only production inspection for a separate review

On a SELECT-only session, set the next transaction to `READ ONLY` and start
it. Bind the verified institute and invoice. For invoice 7, confirm the
tenant, the single original write-off, and the matching signed reversal
before comparing installment rows. Inspect only numeric fields, dates,
statuses and known system remark labels. Keep private staff notes out of
review output.

```sql
SET TRANSACTION READ ONLY;
START TRANSACTION;

SELECT i.id, i.institute_id, i.total_amount, i.status,
       w.id AS writeoff_id, w.amount_written_off, w.paid_amount,
       a.id AS reversal_id, a.effective_date, a.writeoff_delta
FROM invoices i
JOIN bad_debt_writeoffs w ON w.invoice_id = i.id AND w.institute_id = i.institute_id
LEFT JOIN finance_adjustments a ON a.invoice_id = i.id AND a.institute_id = i.institute_id
   AND a.writeoff_id = w.id AND a.kind = 'writeoff_reversal'
WHERE i.institute_id = :institute_id AND i.id = :invoice_id;

SELECT ip.id, ip.installment_no, ip.due_date, ip.amount_due, ip.amount_paid,
       ip.status, ip.updated_at,
       CASE
         WHEN ip.remarks IS NULL THEN 'empty'
         WHEN BINARY ip.remarks IN ('Fully paid', 'Written off', 'Written off 12000.00')
           THEN ip.remarks
         ELSE 'other'
       END AS remark_class
FROM installment_plans ip
JOIN invoices i ON i.id = ip.invoice_id
WHERE i.institute_id = :institute_id AND i.id = :invoice_id
ORDER BY ip.installment_no, ip.id;

ROLLBACK;
```

Use the ledger's balance and installment calculations to confirm the
current state. On the reported snapshot the expected collectible amounts
are ₹12,000, ₹0 and ₹0. Existing stale remarks will remain stored until a
ledger sync runs for that invoice or an operator performs a separately
approved correction.

## Optional remarks-only correction for approval

The normal ledger sync replaces only exact generated labels and exact legacy
payment/write-off formats. It keeps `Fully paid` only when cash covers the
entire paid row and otherwise clears the generated label. It preserves
manual notes verbatim. An exact match to a reserved legacy string has no
separate author provenance.

For invoice 7, a minimal correction would clear the three reported labels
on rows 172–174 if a fresh inspection still confirms them. This is a
separate operator action. No migration or automatic backfill is provided.
Capture the original labels in restricted rollback evidence. In one
transaction, lock the tenant-owned invoice, reversal and three installment
rows. Require the reviewed reversal, balances, row IDs, dates, payment
amounts, statuses, exact labels and timestamps to still match. Update only
`remarks` to NULL, require exactly three changed rows and verify that no
other fields changed. Roll back on any discrepancy. An inverse correction
would restore the captured labels only while those same rows, timestamps
and NULL remarks still match the reviewed state.
