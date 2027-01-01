-- Manual MySQL migration. Apply only after separate approval, and before the
-- application release that contains modules/course_delivery.
-- New tables only. No existing table is changed.
-- MySQL DDL commits implicitly. If creation is interrupted, inspect the
-- definitions before rerunning. For rollback, roll back the application first.
-- Keep the tables unless it is separately approved to discard the opening and
-- download history after a backup:
-- DROP TABLE course_delivery_batch_ends, course_delivery_downloads, course_delivery_trainer_views, course_delivery_openings,
--   course_delivery_files, course_delivery_days, course_delivery_imports, course_delivery_courses;

-- A program with an active row here is a "new course" and uses the course day pages.
-- Every other program keeps the old chapter and topic pages.
CREATE TABLE IF NOT EXISTS course_delivery_courses (
    id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    institute_id INT NOT NULL,
    program_id INT NOT NULL,
    title VARCHAR(200) NOT NULL,
    student_reference LONGTEXT NULL,
    trainer_reference LONGTEXT NULL,
    is_active TINYINT(1) NOT NULL DEFAULT 1,
    imported_by INT NULL,
    imported_at VARCHAR(40) NOT NULL,
    UNIQUE KEY uq_course_delivery_program (institute_id, program_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS course_delivery_days (
    id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    course_id INT NOT NULL,
    day_number INT NOT NULL,
    title VARCHAR(200) NOT NULL,
    book_page INT NULL,
    notes_html LONGTEXT NOT NULL,
    trainer_json LONGTEXT NOT NULL,
    is_active TINYINT(1) NOT NULL DEFAULT 1,
    updated_at VARCHAR(40) NOT NULL,
    UNIQUE KEY uq_course_delivery_day (course_id, day_number)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS course_delivery_files (
    id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    day_id INT NOT NULL,
    file_name VARCHAR(150) NOT NULL,
    size_bytes BIGINT NOT NULL,
    storage_path VARCHAR(255) NOT NULL,
    opens VARCHAR(20) NOT NULL,
    opens_when VARCHAR(200) NOT NULL DEFAULT '',
    sort_order INT NOT NULL DEFAULT 0,
    is_active TINYINT(1) NOT NULL DEFAULT 1,
    updated_at VARCHAR(40) NOT NULL,
    UNIQUE KEY uq_course_delivery_file (day_id, file_name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- is_live is 1 while open and NULL after closing, so the unique key allows one
-- live opening and any number of closed ones (the history). file_id is 0 for the
-- day itself, or the id of one by_trainer file that the trainer opens alone.
CREATE TABLE IF NOT EXISTS course_delivery_openings (
    id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    institute_id INT NOT NULL,
    batch_id INT NOT NULL,
    day_id INT NOT NULL,
    file_id INT NOT NULL DEFAULT 0,
    is_live TINYINT(1) NULL,
    opened_by INT NOT NULL,
    opened_at VARCHAR(40) NOT NULL,
    closed_by INT NULL,
    closed_at VARCHAR(40) NULL,
    UNIQUE KEY uq_course_delivery_live_opening (batch_id, day_id, file_id, is_live),
    KEY idx_course_delivery_opening_day (day_id, is_live)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS course_delivery_trainer_views (
    id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    institute_id INT NOT NULL,
    user_id INT NOT NULL,
    batch_id INT NOT NULL,
    course_id INT NOT NULL,
    day_id INT NULL,
    section VARCHAR(20) NOT NULL,
    viewed_at VARCHAR(40) NOT NULL,
    KEY idx_course_delivery_view_day (day_id, viewed_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS course_delivery_downloads (
    id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    institute_id INT NOT NULL,
    file_id INT NOT NULL,
    file_name VARCHAR(150) NOT NULL,
    student_id INT NULL,
    user_id INT NULL,
    batch_id INT NOT NULL,
    downloaded_at VARCHAR(40) NOT NULL,
    KEY idx_course_delivery_download_file (file_id, downloaded_at),
    KEY idx_course_delivery_download_student (student_id, downloaded_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- A checked package waits here (its zip is in private storage) until the admin confirms it.
CREATE TABLE IF NOT EXISTS course_delivery_imports (
    id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    institute_id INT NOT NULL,
    program_id INT NOT NULL,
    status VARCHAR(20) NOT NULL,
    package_sha256 CHAR(64) NOT NULL,
    storage_path VARCHAR(255) NOT NULL,
    created_by INT NOT NULL,
    created_at VARCHAR(40) NOT NULL,
    finished_at VARCHAR(40) NULL,
    KEY idx_course_delivery_import_program (institute_id, program_id, status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- The date when a batch with openings was marked completed, and its students on
-- that date. student_id 0 is the batch itself. completed_on (date in India) is
-- NULL after the batch is set back to active. Students keep access for 30 days.
CREATE TABLE IF NOT EXISTS course_delivery_batch_ends (
    batch_id INT NOT NULL,
    student_id INT NOT NULL,
    completed_on VARCHAR(10) NULL,
    PRIMARY KEY (batch_id, student_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
