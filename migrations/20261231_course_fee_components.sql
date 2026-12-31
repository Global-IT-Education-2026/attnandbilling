-- Manual migration. Apply before configuring or seeding course fee breakups.
CREATE TABLE IF NOT EXISTS course_fee_components (
    id INT NOT NULL AUTO_INCREMENT,
    institute_id INT NOT NULL,
    course_id INT NOT NULL,
    course_code VARCHAR(32) NULL,
    component_key VARCHAR(40) NOT NULL,
    label VARCHAR(120) NOT NULL,
    amount DECIMAL(12,2) NOT NULL,
    sort_order INT NOT NULL DEFAULT 1,
    is_refundable TINYINT(1) NOT NULL DEFAULT 1,
    allow_discount TINYINT(1) NOT NULL DEFAULT 1,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_course_fee_component (institute_id, course_id, component_key),
    KEY ix_course_fee_component_code (institute_id, course_code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Rollback: disable Fee Breakup writes and preserve a verified backup of the
-- side table before dropping it. MySQL DDL commits implicitly.
-- DROP TABLE course_fee_components;
-- Posted invoice items, admission links, receipts and ledger entries are
-- historical records. Keep them, along with any courses already referenced.
-- A code rollback can leave this table in place to retain configuration.
