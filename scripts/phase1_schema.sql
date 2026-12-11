-- =====================================================================
-- Phase 1: job_applications (13 cols) + normalize_fp() fingerprint helper
-- Workflow nLstSDBUwMLzMHc0  |  DB n8n
-- =====================================================================

-- 1) job_applications: drop + recreate (was 0 rows, expanded schema -> 13 cols)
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
CREATE INDEX IF NOT EXISTS idx_job_applications_docx_status ON job_applications (docx_status);

-- 2) normalize_fp(): canonical string normalization for fingerprinting.
--    MUST match the JS normalize() in the 'Fingerprint Jobs' Code node byte-for-byte.
--    lowercase -> strip punctuation/collapse -> trim -> loop-remove suffix/qualifier
--    tokens -> strip 'the ' prefix -> trim.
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
