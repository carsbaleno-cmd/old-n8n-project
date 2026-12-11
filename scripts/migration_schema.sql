-- =====================================================================
-- Phase 1: job_tracker (20 cols) + job_applications (13 cols) + helpers
-- Workflow: nLstSDBUwMLzMHc0  |  DB: n8n (n8n-postgres)
-- Idempotent: safe to run repeatedly. fingerprint_hash is INDEXED (not
-- UNIQUE) per the 'URL wins' rule (a normalized fingerprint may legitimately
-- collide across distinct postings, e.g. 'Senior PM' vs 'PM' at one company).
-- =====================================================================

-- ---------- job_tracker: ensure exists + all columns ----------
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

-- ---------- job_applications: 13 cols, FK to job_tracker.job_url ----------
DROP TABLE IF EXISTS job_applications CASCADE;
CREATE TABLE job_applications (
  id SERIAL PRIMARY KEY,
  job_url TEXT UNIQUE REFERENCES job_tracker(job_url) ON DELETE CASCADE,
  ats_score INTEGER,
  apply_recommendation TEXT,
  apply_reason TEXT,
  professional_summary TEXT,
  core_competencies TEXT,
  cover_letter TEXT,
  tailored_resume_json TEXT,
  ats_report_json TEXT,
  docx_status TEXT,
  attachment_name TEXT,
  processed_at TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_job_applications_job_url ON job_applications (job_url);
CREATE INDEX IF NOT EXISTS idx_job_applications_docx_status ON job_applications (docx_status);

-- ---------- pgcrypto (sha256) ----------
CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- ---------- normalize_fp(): canonical fingerprint normalization ----------
-- MUST match the JS normalize() in the 'Fingerprint Jobs' Code node.
CREATE OR REPLACE FUNCTION normalize_fp(s text) RETURNS text AS $$
DECLARE
  v text;
  prev text;
BEGIN
  v := regexp_replace(lower(coalesce(s, '')), '[^a-z0-9]+', ' ', 'g');
  v := btrim(v);
  LOOP
    prev := v;
    v := regexp_replace(v, '(^| )(inc|llc|ltd|corp|co|limited|corporation|incorporated)( |$)', ' ', 'g');
    v := regexp_replace(v, '(^| )(sr|jr|senior|junior|principal|lead|staff)( |$)', ' ', 'g');
    v := btrim(regexp_replace(v, ' +', ' ', 'g'));
    EXIT WHEN v = prev;
  END LOOP;
  v := regexp_replace(v, '^the ', '');
  RETURN btrim(v);
END;
$$ LANGUAGE plpgsql IMMUTABLE;

-- ---------- fingerprint backfill (idempotent) ----------
UPDATE job_tracker
SET fingerprint_hash = encode(digest(
  normalize_fp(job_title) || '|' || normalize_fp(company) || '|' ||
  COALESCE(NULLIF(normalize_fp(location), ''), 'unknown'),
  'sha256'
), 'hex'),
last_updated = NOW()
WHERE fingerprint_hash IS NULL OR fingerprint_hash = '';
