-- =====================================================================
-- Phase 2: backfill fingerprint_hash for all existing job_tracker rows
-- fingerprint = sha256(normalize(title)|normalize(company)|normalize(location||'unknown'))
-- =====================================================================

-- sanity snapshot before
SELECT 'before', count(*) FILTER (WHERE fingerprint_hash IS NULL OR fingerprint_hash='') AS empty_fp, count(*) AS total FROM job_tracker;

-- backfill
UPDATE job_tracker
SET fingerprint_hash = encode(digest(
  normalize_fp(job_title) || '|' || normalize_fp(company) || '|' ||
  COALESCE(NULLIF(normalize_fp(location), ''), 'unknown'),
  'sha256'
), 'hex'),
last_updated = NOW()
WHERE fingerprint_hash IS NULL OR fingerprint_hash = '';

-- verify coverage
SELECT 'after', count(*) FILTER (WHERE fingerprint_hash IS NULL OR fingerprint_hash='') AS empty_fp, count(*) AS total FROM job_tracker;

-- collision check (same fingerprint across different job_url)
SELECT 'collisions', count(*) FROM (
  SELECT fingerprint_hash, count(DISTINCT job_url) c FROM job_tracker GROUP BY fingerprint_hash HAVING count(DISTINCT job_url) > 1
) x;

-- duplicate url check (should be none; job_url is UNIQUE)
SELECT 'dup_url', count(*) FROM (SELECT job_url FROM job_tracker GROUP BY job_url HAVING count(*) > 1) y;
