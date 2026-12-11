BEGIN;

-- Bulk-test: 1100 rows through the same upsert pattern (job_url UNIQUE conflict path)
INSERT INTO job_tracker (job_url, fingerprint_hash, job_title, company, status, location, source, salary, description, posted_date, hours_ago, posted_label, scraped_at)
SELECT
  'https://bulk.example.com/job-' || i,
  encode(digest('bulk' || i, 'sha256'), 'hex'),
  'Bulk Job ' || i,
  'Bulk Co',
  CASE WHEN i % 2 = 0 THEN 'New' ELSE 'Filtered-Out' END,
  'Toronto',
  'bulk',
  '100k',
  'bulk description',
  NOW(),
  (i % 100),
  (i % 100) || 'h ago',
  NOW()
FROM generate_series(1, 1100) AS i
ON CONFLICT (job_url) DO UPDATE SET status = EXCLUDED.status;

-- Re-run same 1100 (exercises the UPDATE path) -> should not error, no duplicates
INSERT INTO job_tracker (job_url, fingerprint_hash, job_title, company, status)
SELECT 'https://bulk.example.com/job-' || i, encode(digest('bulk' || i, 'sha256'), 'hex'), 'Bulk Job ' || i, 'Bulk Co', 'Filtered-Out'
FROM generate_series(1, 1100) AS i
ON CONFLICT (job_url) DO UPDATE SET status = EXCLUDED.status;

SELECT 'job_tracker_count' AS metric, count(*) FROM job_tracker WHERE job_url LIKE 'https://bulk.example.com/%';

ROLLBACK;
