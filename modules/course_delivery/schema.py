"""SQLite tables for local use and tests. MySQL uses migrations/20270101_course_delivery.sql."""


def init_sqlite_schema(conn):
    for statement in (
        """CREATE TABLE IF NOT EXISTS course_delivery_courses (
            id INTEGER PRIMARY KEY, institute_id INTEGER NOT NULL, program_id INTEGER NOT NULL,
            title TEXT NOT NULL, student_reference TEXT, trainer_reference TEXT,
            is_active INTEGER NOT NULL DEFAULT 1, imported_by INTEGER, imported_at TEXT NOT NULL, UNIQUE (institute_id, program_id))""",
        """CREATE TABLE IF NOT EXISTS course_delivery_days (
            id INTEGER PRIMARY KEY, course_id INTEGER NOT NULL, day_number INTEGER NOT NULL,
            title TEXT NOT NULL, book_page INTEGER, notes_html TEXT NOT NULL, trainer_json TEXT NOT NULL,
            is_active INTEGER NOT NULL DEFAULT 1, updated_at TEXT NOT NULL, UNIQUE (course_id, day_number))""",
        """CREATE TABLE IF NOT EXISTS course_delivery_files (
            id INTEGER PRIMARY KEY, day_id INTEGER NOT NULL, file_name TEXT NOT NULL,
            size_bytes INTEGER NOT NULL, storage_path TEXT NOT NULL, opens TEXT NOT NULL,
            opens_when TEXT NOT NULL DEFAULT '', sort_order INTEGER NOT NULL DEFAULT 0,
            is_active INTEGER NOT NULL DEFAULT 1, updated_at TEXT NOT NULL, UNIQUE (day_id, file_name))""",
        """CREATE TABLE IF NOT EXISTS course_delivery_openings (
            id INTEGER PRIMARY KEY, institute_id INTEGER NOT NULL, batch_id INTEGER NOT NULL,
            day_id INTEGER NOT NULL, file_id INTEGER NOT NULL DEFAULT 0, is_live INTEGER,
            opened_by INTEGER NOT NULL, opened_at TEXT NOT NULL, closed_by INTEGER, closed_at TEXT,
            UNIQUE (batch_id, day_id, file_id, is_live))""",
        """CREATE TABLE IF NOT EXISTS course_delivery_trainer_views (
            id INTEGER PRIMARY KEY, institute_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
            batch_id INTEGER NOT NULL, course_id INTEGER NOT NULL, day_id INTEGER,
            section TEXT NOT NULL, viewed_at TEXT NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS course_delivery_downloads (
            id INTEGER PRIMARY KEY, institute_id INTEGER NOT NULL, file_id INTEGER NOT NULL,
            file_name TEXT NOT NULL, student_id INTEGER, user_id INTEGER, batch_id INTEGER NOT NULL,
            downloaded_at TEXT NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS course_delivery_imports (
            id INTEGER PRIMARY KEY, institute_id INTEGER NOT NULL, program_id INTEGER NOT NULL,
            status TEXT NOT NULL, package_sha256 TEXT NOT NULL, storage_path TEXT NOT NULL,
            created_by INTEGER NOT NULL, created_at TEXT NOT NULL, finished_at TEXT)""",
        """CREATE TABLE IF NOT EXISTS course_delivery_batch_ends (
            batch_id INTEGER NOT NULL, student_id INTEGER NOT NULL, completed_on TEXT,
            PRIMARY KEY (batch_id, student_id))""",
    ):
        conn.execute(statement)
