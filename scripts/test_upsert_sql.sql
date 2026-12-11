BEGIN;

-- --- job_tracker upsert: INSERT path ---
INSERT INTO job_tracker (job_url, fingerprint_hash, job_title, company, status, location, source, salary, description, posted_date, hours_ago, posted_label, scraped_at)
VALUES ('https://test.example.com/upsert-1', repeat('f',64), 'Test Job', 'Test Co', 'New', 'Toronto', 'test', '100k', 'desc', NOW(), 2, '2h ago', NOW())
ON CONFLICT (job_url) DO UPDATE SET status = EXCLUDED.status;

-- --- job_tracker upsert: UPDATE path (same job_url) ---
INSERT INTO job_tracker (job_url, fingerprint_hash, job_title, company, status)
VALUES ('https://test.example.com/upsert-1', repeat('f',64), 'Test Job Updated', 'Test Co', 'Filtered-Out')
ON CONFLICT (job_url) DO UPDATE SET status = EXCLUDED.status, job_title = EXCLUDED.job_title;

SELECT 'job_tracker' AS tbl, job_url, status, job_title FROM job_tracker WHERE job_url='https://test.example.com/upsert-1';

-- --- job_applications upsert (FK to job_tracker.job_url must exist) ---
INSERT INTO job_applications (job_url, ats_score, apply_recommendation, apply_reason, professional_summary, core_competencies, cover_letter, tailored_resume_json, ats_report_json, docx_status, attachment_name)
VALUES ('https://test.example.com/upsert-1', 85, 'Yes', 'Good fit', 'Summary', 'Agile, Scrum', 'Cover letter', '{}', '{}', 'Resume Sent', 'resume-1.doc')
ON CONFLICT (job_url) DO UPDATE SET ats_score = EXCLUDED.ats_score;

SELECT 'job_applications' AS tbl, job_url, ats_score, docx_status FROM job_applications WHERE job_url='https://test.example.com/upsert-1';

ROLLBACK;
