-- Manual MySQL migration. Apply only after separate approval.
-- No changes to the batches table or to existing enquiry tables.
-- MySQL DDL commits implicitly. If creation is interrupted, inspect both
-- definitions before rerunning. For rollback, stop the website integration and
-- roll back the application first. Preserve visibility settings and key hashes
-- unless separately approved to discard them after backup.
-- DROP TABLE website_batches;
-- DROP TABLE website_batch_api_keys;

CREATE TABLE IF NOT EXISTS website_batches (
    id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    institute_id INT NOT NULL,
    batch_id INT NOT NULL,
    show_on_website TINYINT(1) NOT NULL DEFAULT 0,
    updated_by INT NULL,
    created_at VARCHAR(40) NOT NULL,
    updated_at VARCHAR(40) NOT NULL,
    UNIQUE KEY uq_website_batches_institute_batch (institute_id, batch_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS website_batch_api_keys (
    id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    institute_id BIGINT NOT NULL,
    label VARCHAR(120) NOT NULL,
    key_hash CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    is_active TINYINT NOT NULL DEFAULT 1,
    created_at VARCHAR(40) NOT NULL,
    revoked_at VARCHAR(40) NULL,
    UNIQUE KEY uq_website_batch_key_hash (key_hash),
    CONSTRAINT fk_website_batch_key_institute FOREIGN KEY (institute_id) REFERENCES institutes(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
