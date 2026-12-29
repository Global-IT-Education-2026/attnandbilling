# Invoice 7 installment repair

This runbook is for PM review. Production execution and any rollback require separate authorization. Rehearse with an approved isolated MySQL clone before scheduling a production repair.

## Scope and expected result

The manifest pins invoice 7 (GIT/B/257), institute 1, posted total ₹22,000, and installment rows 172, 173 and 174. The starting amounts must be ₹22,000, ₹6,000 and ₹6,000. The ledger must show ₹15,000 in receipts and net cash, ₹0 net write-off, and ₹7,000 outstanding.

| Installment | Scheduled | Applied | Collectible | Status |
| --- | ---: | ---: | ---: | --- |
| 1 | ₹10,000 | ₹10,000 | ₹0 | paid |
| 2 | ₹6,000 | ₹5,000 | ₹1,000 | partially_paid |
| 3 | ₹6,000 | ₹0 | ₹6,000 | pending |

The repair sets row 1's remark to “Fully paid” and preserves manual notes on rows 2 and 3. It changes the scheduled amount of row 172 and refreshes the three installment rows’ derived fields through the finance ledger. It verifies the invoice, receipts, receipt details, write-offs and finance adjustments by fingerprint. The invoice’s legacy payment-type label stays as recorded.

## Dry run

Run from the reviewed commit on a POSIX operator host with the repository dependencies. Load a pinned read-only database credential in `INSTALLMENT_REPAIR_MYSQL_PASSWORD`. The repository DB adapter needs `SECRET_KEY` to import application configuration. An operator-local placeholder suffices for that import. The script uses its explicit Cloud SQL Connector parameters for all DB access.

```sh
python -m ops.repair_invoice_7_installments \
  --instance "$REPAIR_INSTANCE" --database "$REPAIR_DATABASE" \
  --server-uuid "$REPAIR_SERVER_UUID" --user "$REPAIR_READ_USER" \
  --manifest-sha256 7c7200c162ebbb2972db7cd9df034250fc468f63765846b88dbe3a5907da88c8
```

Use the full Cloud SQL connection name `project:region:instance`. The connector defaults to `--ip-type private`. Use `--ip-type public` for a public-only target in each mode. Obtain the UUID independently for each target. A restored clone has its own UUID. Dry run starts a read-only transaction with a five-second statement limit. Expect `ready` with scheduled paise `[2200000, 600000, 600000]` and projected collectible paise `[0, 100000, 600000]`, or `already_repaired` after a verified repair. Any refusal calls for a fresh PM review of the drift.

## Apply and guarded inverse

1. Record the approved target, manifest, change ticket, successful recoverable backup ID and previous web/job image digests, traffic and scheduler settings. Confirm the maintenance freeze covers custom domains, direct and tagged URLs, in-flight requests and all automated or manual writers. Have a second operator verify the freeze and drain.
2. Verify InnoDB, trigger and cascade behavior, and the lock plan for the invoice and installment queries against the target version. Verify the installment scan uses an index beginning with `invoice_id`. Grant the repair account SELECT on the required fields of the seven read tables and UPDATE on `installment_plans(amount_due, amount_paid, status, remarks, updated_at)` only. Verify with the approved account on the clone. The `students` lookup needs only `id` and `institute_id`.
3. Prepare an operator-owned directory outside Git with mode `0700`. Load an independent Fernet key in `INSTALLMENT_REPAIR_BACKUP_KEY` from approved secret storage. The script writes and reads back the encrypted before-image before its first UPDATE.
4. With the write credential in `INSTALLMENT_REPAIR_MYSQL_PASSWORD`, run the dry-run command with the approved write user and append `--apply --ack 'apply invoice 7 GIT/B/257' --backup-id "$REPAIR_BACKUP_ID" --before-image "$REPAIR_PRIVATE_DIR/invoice-7.fernet" --freeze-evidence "$REPAIR_EVIDENCE" --freeze-sha256 "$REPAIR_EVIDENCE_SHA256"`. The evidence JSON needs `target` (keys `instance`, `database`, `server_uuid`), `action`, `manifest_sha256`, `backup_id`, `ticket`, `verified_by`, `freeze_owner`, ISO 8601 `verified_at` and `expires_at`, and each shared `FREEZE_CHECKS` key under `checks` with value `true`. For this repair, the trigger and cascade checks attest that the installment table is trigger-free and the changes cause no cascades. The evidence window is at most one hour.
5. Save the returned `backup_sha256` and `post_sha256` in the restricted ticket. Repeat the dry run and verify `already_repaired`. If commit confirmation is lost, keep the freeze and verify read-only before attempting another write.
6. A separately approved inverse uses the same target, backup ID and before-image with `--rollback --ack 'rollback invoice 7 GIT/B/257'`, new pinned rollback evidence, and `--backup-sha256` and `--post-sha256` from the apply result. It refuses if any installment field or protected finance record has drifted. Success restores the original anomalous schedule and its cached fields, so keep collections frozen pending PM review. Any failure before commit rolls back the transaction.

## Dated dump findings

The 28 December 2026 snapshot has the pinned installment amounts for invoice 7, ₹10,000 in receipts and a ₹12,000 write-off with no matching invoice adjustment in that snapshot. It therefore fails the live-state financial guard. The disposable test fixture models the later ₹15,000 receipt total and the reversed write-off.

| Invoice ID | Invoice no. | Net total | Scheduled amounts in row order |
| ---: | --- | ---: | --- |
| 453 | GIT/B/453 | ₹15,300 | ₹8,375 / ₹5,000 / ₹5,300 |
| 588 | GIT/B/525 | ₹7,500 | ₹7,500 / ₹3,000 / ₹4,000 |

These two schedules require separate PM decisions.
