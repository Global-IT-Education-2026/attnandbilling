-- Manual MySQL migration. Apply only after separate approval.
-- Check that institutes.id is BIGINT and leads.id is INT before applying.
-- MySQL DDL commits implicitly. If table creation is interrupted, inspect both
-- definitions before rerunning. Roll back application traffic and key access
-- first. Preserve the mappings for retries; dropping either table loses intake
-- history or credentials. If separately approved after backup and reconciliation,
-- DROP TABLE website_enquiries; DROP TABLE website_enquiry_api_keys;

CREATE TABLE IF NOT EXISTS website_enquiry_api_keys (
    id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    institute_id BIGINT NOT NULL,
    label VARCHAR(120) NOT NULL,
    key_hash CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    is_active TINYINT NOT NULL DEFAULT 1,
    created_at VARCHAR(40) NOT NULL,
    revoked_at VARCHAR(40) NULL,
    UNIQUE KEY uq_website_enquiry_key_hash (key_hash),
    CONSTRAINT fk_website_enquiry_key_institute FOREIGN KEY (institute_id) REFERENCES institutes(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS website_enquiries (
    id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    institute_id BIGINT NOT NULL,
    enquiry_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    lead_id INT NULL,
    source VARCHAR(120) NOT NULL,
    submitted_at VARCHAR(40) NOT NULL,
    created_at VARCHAR(40) NOT NULL,
    UNIQUE KEY uq_website_enquiry_institute_id (institute_id, enquiry_id),
    CONSTRAINT fk_website_enquiry_institute FOREIGN KEY (institute_id) REFERENCES institutes(id),
    CONSTRAINT fk_website_enquiry_lead FOREIGN KEY (lead_id) REFERENCES leads(id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
