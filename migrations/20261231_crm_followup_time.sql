-- Manual MySQL migration. Apply once to each CRM database after approval.
-- If only one ALTER completes, inspect both tables and apply only the missing ALTER.
ALTER TABLE leads ADD COLUMN next_followup_time VARCHAR(20) NULL;
ALTER TABLE followups ADD COLUMN next_followup_time VARCHAR(20) NULL;

-- Rollback after backing up populated values. Dropping these columns discards slots.
-- ALTER TABLE followups DROP COLUMN next_followup_time;
-- ALTER TABLE leads DROP COLUMN next_followup_time;
