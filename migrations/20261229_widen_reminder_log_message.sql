-- Standalone MySQL operator migration. No startup or job executes this file.
-- Confirm SHOW CREATE TABLE matches VARCHAR(255) NOT NULL with the collation
-- below on the reviewed InnoDB schema. Take a separately approved backup and
-- rehearse on the target MySQL version before scheduling this table copy.
-- LOCK=SHARED allows reads and blocks writes. Drain reminder writers, including
-- manual send/log routes and jobs, and check metadata lock waits and disk space.

ALTER TABLE `reminder_logs`
  MODIFY COLUMN `message_text` TEXT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci NOT NULL,
  ALGORITHM=COPY, LOCK=SHARED;

-- Verify the type, nullability and collation with SHOW CREATE TABLE.
-- Prefer retaining TEXT on application rollback. If a schema rollback is
-- separately approved, keep writers drained and verify this count is zero:
-- SELECT COUNT(*) FROM `reminder_logs` WHERE CHAR_LENGTH(`message_text`) > 255;
-- If any rows exceed the old width, stop. Preserve their full messages.
-- With strict SQL mode and a zero count, the reverse DDL is:
-- ALTER TABLE `reminder_logs`
--   MODIFY COLUMN `message_text` VARCHAR(255) CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci NOT NULL,
--   ALGORITHM=COPY, LOCK=SHARED;
