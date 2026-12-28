-- Standalone operator DDL. No application startup or repair runner invokes this file.
-- Select the reviewed schema first. Check SHOW INDEX on both tables and run only
-- the statement whose table lacks a suitable visible index led by the named column.
-- Rehearse both clauses on MySQL 8.0.46. If the server rejects either clause, stop
-- and review; do not silently fall back to a table copy or a stronger lock.
-- Online DDL can still wait for metadata locks. Check for long transactions.
-- Each ALTER implicitly commits. If the second fails, verify the first separately.

ALTER TABLE `lms_final_exam_staff_marks`
  ADD INDEX `ix_exam_staff_marks_attempt_id` (`attempt_id`),
  ALGORITHM=INPLACE, LOCK=NONE;

ALTER TABLE `certificates`
  ADD INDEX `ix_certificates_student_id` (`student_id`),
  ALGORITHM=INPLACE, LOCK=NONE;

-- Verify with SHOW INDEX (visible, Seq_in_index = 1), then run the repair
-- runner's default dry run for the selective EXPLAIN checks.
--
-- Separately approved DDL rollback, in reverse order. Drop only indexes created
-- by this change after checking their current use and dependencies.
-- ALTER TABLE `certificates` DROP INDEX `ix_certificates_student_id`,
--   ALGORITHM=INPLACE, LOCK=NONE;
-- ALTER TABLE `lms_final_exam_staff_marks` DROP INDEX `ix_exam_staff_marks_attempt_id`,
--   ALGORITHM=INPLACE, LOCK=NONE;
-- Index rollback does not undo any exam data repair.
