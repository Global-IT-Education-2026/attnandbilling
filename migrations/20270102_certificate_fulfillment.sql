-- Manual MySQL migration. Apply before enabling physical certificate tracking.
CREATE TABLE IF NOT EXISTS certificate_fulfillment (
    id INT AUTO_INCREMENT PRIMARY KEY,
    institute_id INT NOT NULL,
    certificate_id INT NOT NULL,
    fulfillment_status VARCHAR(24) NOT NULL DEFAULT 'pending_print',
    print_count INT NOT NULL DEFAULT 0,
    printed_at VARCHAR(40) NULL,
    printed_by INT NULL,
    distributed_at VARCHAR(40) NULL,
    distributed_by INT NULL,
    handover_mode VARCHAR(24) NULL,
    received_by VARCHAR(150) NULL,
    reference_note VARCHAR(255) NULL,
    created_at VARCHAR(40) NOT NULL,
    updated_at VARCHAR(40) NOT NULL,
    UNIQUE KEY uq_certificate_fulfillment (institute_id, certificate_id),
    KEY idx_certificate_fulfillment_status (institute_id, fulfillment_status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Rollback: stop fulfillment writes and preserve any needed tracking rows
-- through the approved backup process. Then DROP TABLE certificate_fulfillment;
-- Dropping the table loses current tracking state. Existing certificate audit
-- entries are retained, and the list falls back to tracking unavailable.
