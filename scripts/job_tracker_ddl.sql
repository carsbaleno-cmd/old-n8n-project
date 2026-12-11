DO $$
BEGIN
  CREATE TABLE IF NOT EXISTS job_tracker (
    id SERIAL PRIMARY KEY,
    job_url TEXT UNIQUE,
    job_title TEXT,
    company TEXT,
    status TEXT,
    processed_at TIMESTAMPTZ DEFAULT NOW()
  );
  ALTER TABLE job_tracker ADD COLUMN IF NOT EXISTS location TEXT;
  ALTER TABLE job_tracker ADD COLUMN IF NOT EXISTS job_id TEXT;
  ALTER TABLE job_tracker ADD COLUMN IF NOT EXISTS source TEXT;
  ALTER TABLE job_tracker ADD COLUMN IF NOT EXISTS salary TEXT;
  ALTER TABLE job_tracker ADD COLUMN IF NOT EXISTS description TEXT;
  ALTER TABLE job_tracker ADD COLUMN IF NOT EXISTS posted_date TEXT;
  ALTER TABLE job_tracker ADD COLUMN IF NOT EXISTS hours_ago INTEGER;
  ALTER TABLE job_tracker ADD COLUMN IF NOT EXISTS posted_label TEXT;
  ALTER TABLE job_tracker ADD COLUMN IF NOT EXISTS scraped_at TIMESTAMPTZ DEFAULT NOW();
  ALTER TABLE job_tracker ADD COLUMN IF NOT EXISTS rejection_reason TEXT;
  ALTER TABLE job_tracker ADD COLUMN IF NOT EXISTS rejection_detail TEXT;
  ALTER TABLE job_tracker ADD COLUMN IF NOT EXISTS fingerprint_hash TEXT;
  ALTER TABLE job_tracker ADD COLUMN IF NOT EXISTS processed_flag BOOLEAN DEFAULT FALSE;
  ALTER TABLE job_tracker ADD COLUMN IF NOT EXISTS last_updated TIMESTAMPTZ DEFAULT NOW();
  CREATE INDEX IF NOT EXISTS idx_job_tracker_fingerprint ON job_tracker (fingerprint_hash);
  CREATE INDEX IF NOT EXISTS idx_job_tracker_status ON job_tracker (status);
  CREATE INDEX IF NOT EXISTS idx_job_tracker_job_url ON job_tracker (job_url);
END
$$;
