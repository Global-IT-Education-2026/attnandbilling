-- Reconciles the existing production staff-grading schema. Additive; no data backfill.
-- Retain this table on application rollback: it contains reviewed exam marks.
CREATE TABLE IF NOT EXISTS `lms_final_exam_staff_marks` (
  `institute_id` int NOT NULL,
  `attempt_id` int NOT NULL,
  `assignment_marks` decimal(4,2) NOT NULL,
  `attendance_marks` decimal(4,2) NOT NULL,
  `updated_by` int NOT NULL,
  `updated_at` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`institute_id`,`attempt_id`),
  CONSTRAINT `lms_final_exam_staff_marks_chk_1` CHECK ((`assignment_marks` between 0 and 40)),
  CONSTRAINT `lms_final_exam_staff_marks_chk_2` CHECK ((`attendance_marks` between 0 and 10))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
