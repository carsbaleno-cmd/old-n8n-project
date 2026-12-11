# SCOPE.md — V1, V2, Known Bugs

Governs what is in and out of scope. Status as of 2026-11-24, from the code review
and the run logged in `docs/EXECUTION_LOG.md`.

## V1 — working today (deployed `nLstSDBUwMLzMHc0`)

| Capability | State |
|---|---|
| Indeed scraping via Apify `misceres/indeed-scraper` (Toronto, 50 km, 100 items) | Works (see run log) |
| Title / Ontario-location / age filter, in-batch URL dedup | Works, with loose rules (bugs B5, B6) |
| Cross-run dedup via `job_tracker` URL + title/company/location fingerprint | Works |
| Description enrichment (fetch page → DeepSeek extract) | Partly works (B9) |
| Local keyword pre-score, gate ≥ 40, top 20 to LLM, overflow queued | Works, but scores against a fixed list (B3) |
| DeepSeek resume tailoring with one retry | Runs. Output can't be trusted to be factual (B2) |
| HTML → `.docx` via LibreOffice, stored in `job_applications` | Works |
| Daily HTML report email with resume attachments | Sends (B8) |
| Postgres status tracking (`job_tracker`, `job_applications`) | Works |

## V2 — planned

Each item needs approval through `docs/QUESTIONS.md` before work starts.

1. **Select-and-cite resume prompt** with code validation (`docs/RESUME_PROMPT.md`, Q3).
2. **Profile-match score from code only.** Remove the LLM self-estimate (B2, Q2).
3. **Single source of truth for the workflow.** Export ↔ DB in sync, plus a deploy script
   and a drift check in the gate (B1, Q1).
4. **Error Trigger workflow** with a Gmail alert (B7, Q8).
5. **No silent failures.** Replace the empty `catch {}` blocks, and add a
   `scrapeErrors` / `enrichErrors` count to the daily report (B10).
6. **Filter tightening:** IT-industry check, age window matched to the schedule, unknown
   dates rejected (Q4, Q5).
7. **Weekend jobs** tagged and sent as a separate Monday email (`job_scraper.md` §2, not built).
8. **Weekly rejected-jobs digest** (`job_scraper.md` §5, not built. Today rejections only
   appear as counts in the daily report).
9. **PII hygiene:** `$env.GMAIL_TO`, no contact details in prompts, `info` log level for
   scheduled runs (Q9, Q10).
10. Optional: LinkedIn source back on (Q6).

### Out of scope

- Auto-applying to jobs.
- Any resume content not traceable to `resumes/baseline_resume.json`.
- HTML scraping of Indeed or LinkedIn pages as a primary source.
- New LLM providers or models without approval.

## Known bugs

Severity: **H** = wrong or unsafe output, **M** = wrong counts or a fragile path,
**L** = cleanup.

| ID | Sev | Bug | Where |
|---|---|---|---|
| B1 | H | Export `workflows/v3_workflow.json` matches none of the 3 DB workflows. The tested code (ranking-only prompt, `test_resume_pipeline.js`) is not what runs | repo vs DB |
| B2 | H | Deployed prompt asks for metrics on 80% of bullets, keyword weaving, "aggressive reframing" and a self-graded ATS score ≥ 90. That score is the ≥ 80 send gate, so the gate checks the model's own claim | `Build Resume Prompt`, `Parse DeepSeek Response`, `Filter ATS Primary` |
| B3 | H | Deployed pre-score compares the JD to a hardcoded `RESUME_PROFILE` list (includes Figma, ClickUp, Asana, ...), not to the baseline resume. It measures how technical the JD is, not how well the candidate fits | `Calculate Local ATS Score` |
| B4 | H | `Build Word Attachment` evaluates every `{{ … }}` left in the filled template with `new Function`. Scraped fields (title, company) are substituted first and HTML escaping doesn't touch braces, so a job posting containing `{{ … }}` runs as code in the Code-node sandbox (which has `fs`) | `Build Word Attachment` |
| B5 | M | Age filter is 168 h and passes jobs with no date. The spec says 12 h, and unknown dates should be rejected | `Filter Normalise and Deduplicate` |
| B6 | M | Empty location passes the Ontario filter. There's no IT-industry check | same |
| B7 | M | No Error Trigger. A failed run sends nothing | workflow |
| B8 | M | Gmail node: `emailType` not set to `html`, and the recipient is hardcoded (validator fails 3/26) | `Send Daily Email Summary` |
| B9 | M | `Fetch Job Page` hits Indeed directly and is usually blocked. The error is swallowed (`onError: continue`), and the enrichment LLM then "extracts" a description from a block page | Stage 4 |
| B10 | M | Empty `catch {}` blocks hide failures: Apify resolve returns `[]` on any error, report counters fall back to 0, file reads swallow errors | `Resolve Apify Indeed Items`, `Build Daily Report`, `Read *` nodes, `Restore *` nodes |
| B11 | M | `Resume QA - Verb Dedupe` rewrites lead verbs in resume bullets with synonyms. It changes candidate text after generation | QA node |
| B12 | M | Candidate name, email, phone and LinkedIn are sent to DeepSeek in every prompt | `Build Resume Prompt` |
| B13 | L | `Upsert Job Tracker` maps `posted_date` to `$json.currentDateTime`, which doesn't exist (always null). **Export only** | export |
| B14 | L | Three workflow copies in the DB, one empty | DB |
| B15 | L | `debug` log level writes PII to `logs/` (~450 MB) | `docker-compose.yml` |
| B16 | L | `Parse DeepSeek Response` output 2 and `Merge Accepted` are unwired | workflow |

### Found in the 2026-11-24 run (`docs/EXECUTION_LOG.md` §5)

| ID | Sev | Bug | Where |
|---|---|---|---|
| B17 | H | Raw-SQL Postgres node outputs 1 `{success}` item in place of 20 items with `.docx` binaries, so all resumes are lost. It also string-builds SQL from scraped fields (injection, apostrophes), and marks jobs `Resume Sent` before any email goes out | `insert the data into job_appilcation` |
| B18 | H | Gmail crashes when there are 0 attachments (`Object.keys($binary).join(',')` = `''`). The run ends in `error` with no email and no alert | `Send Daily Email Summary` |
| B19 | H | Every LLM self-score lands at 91–92 (from 32–62), so the ≥ 80 gate passes everything, including non-IT roles. 7/20 resumes claim skills not in the baseline, 2/20 invent metrics, 19/20 drop 10 bullets | `Build Resume Prompt` (confirms B2) |
| B20 | M | `Upsert Job Tracker` fails on every item: `Key (id)=(0) already exists` (maps `id: 0`) | `Upsert Job Tracker` |
| B21 | M | `Save Tailored Data to Sheets` fails ("Column to match on not found"), so `job_applications` is never written | same |
| B22 | M | `Code - Overflow` slices at 2 while `Limit` is 20, so 18 jobs are both processed and marked Queued | `Code - Overflow` |
| B23 | M | Daily report counters wrong (`resumeSentCount 0`, `queuedCount 34`, rejected 66 vs 68) | `Build Daily Report` |
| B24 | M | `preScore` is dropped to 0 on every LLM output | `Parse DeepSeek Response` |
| B25 | L | "Aurora, ON" rejected: city list incomplete, province code not matched | filter |
| B26 | L | 40% of scraped jobs are > 7 days old; actor input has no date limit | `Run an Actor and get dataset` |
| B27 | L | LibreOffice converts stale `.html` files left in `/tmp/resumes_fp` by earlier runs | `Convert to Docx` |
| B28 | L | `n8n execute` can't run the workflow headless (Schedule Trigger only) | trigger |
