-- ICD-10-CM codes and headers from the CMS order file (scripts/load_icd10cm.py).
-- billable = the order file's "valid for HIPAA-covered transactions" flag; headers are not billable.
CREATE TABLE icd10cm_codes (
    code        text PRIMARY KEY CHECK (code ~ '^[A-Z][0-9A-Z]{2,6}$'),  -- no dot, as in the file
    code_dotted text NOT NULL UNIQUE,                                    -- dot after 3rd character
    billable    boolean NOT NULL,
    short_desc  text NOT NULL,
    long_desc   text NOT NULL
);
