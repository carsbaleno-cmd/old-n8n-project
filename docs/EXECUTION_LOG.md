# EXECUTION_LOG.md

Record of real runs. Counts and job-posting metadata only. No candidate data, per
`RULES.md` rule 4: resume text is checked locally and only numbers, tool names and
structural counts are written here.

---

## Run 2026-11-24 — deployed workflow `nLstSDBUwMLzMHc0`

### 1. How it was run

| Item | Value |
|---|---|
| Attempt 1 | `docker exec n8n-main n8n execute --id=nLstSDBUwMLzMHc0 --rawOutput` → **failed immediately**: `CliWorkflowOperationError: Missing node to start execution`. The CLI can't start a workflow whose only trigger is a Schedule Trigger. Not a pipeline bug, but it means the workflow can't be run headless as-is |
| Attempt 2 | Temporary harness copy (`harness23da0f13c`): same nodes and connections plus a Manual Trigger wired like the schedule trigger. Run with `n8n execute`. Harness and its execution record deleted afterwards |
| Started / stopped | 08:19:59Z → 08:25:10Z (**5 min 11 s**) |
| Result | **`error`.** Every node ran. The last node, `Send Daily Email Summary`, failed. **No email was sent** |
| Pre-run gate | `test_resume_pipeline.js` PASS, `test_resolve_logic.js` 5/5 PASS (both test the *export*, not the deployed workflow). `validate_n8n_workflow.py` against the live DB: **23/26, 3 FAIL** (Gmail `emailType` not html, hardcoded recipient, `.doc` attachment check) |

### 2. What was scraped

| Source | Items | Notes |
|---|---|---|
| Apify `misceres/indeed-scraper` (Toronto, 50 km, max 100) | **100** | 9.0 s. 100 unique URLs/IDs, 100/100 with a full description. **No blocking, no errors** |
| LinkedIn (disabled) | 1 | Pass-through trigger item, rejected as `no_title` |
| Indeed RSS (disabled) | 1 | Same |
| **Merged** | **102** | |

Location mix: Toronto 60+, Mississauga, Markham, and others, all Ontario.
`postedAt` was empty on all 100 items. Age comes from `postingDateParsed`.

### 3. What was filtered out and why

`Filter Normalise and Deduplicate`: **34 passed, 68 rejected.**

| Reason | Count | Notes |
|---|---|---|
| `age_expired` (> 168 h) | 40 | 40% of a fresh scrape was over 7 days old. The actor isn't sorting/limiting by date (no `fromDays`/sort input) |
| `title_mismatch` | 25 | Mostly correct ("Product Manager", "IT Manager", "Sr. Project Coordinator"). Arguable misses: "Manager, Customer Technology Implementations", "IT and ERP Manager" |
| `no_title` | 2 | The 2 pass-through items from disabled sources |
| `location_mismatch` | 1 | **False reject:** "Aurora, ON". Aurora isn't in the city list, and the list doesn't match the "ON" province code |
| `duplicate` | 0 | |

New-job gate (`Check New Jobs Only`): 34 in → **34 new** (none already in `job_tracker`).
Enrichment: skipped (all 34 had descriptions).

Pre-score (`Calculate Local ATS Score`, hardcoded keyword list, not the baseline):
`92, 88, 88, 85, 85, 83, 83, 81, 80, 79, 78, 78, 77, 76, 74, 71, 71, 71, 70, 70, 70, 70, 67, 67, 67, 66, 66, 64, 64, 63, 62, 56, 48, 47`.
**34/34 passed** the ≥ 40 gate, so the gate filtered nothing. Top **20** went to the LLM.
The other 14 never reached the LLM and were never recorded (see §5).

Non-IT jobs that passed every filter: "Project Manager - Emergency Care"
(Scarborough Health Network), "Project Manager (Workspace Management)" (WSP),
"Digital Project Manager" (Mace Group, construction consultancy). There is no
IT-industry check in the deployed filter.

### 4. What the LLM generated

20 calls to DeepSeek (`deepseek-chat`, which reports itself as `deepseek-flash`):

| Metric | Value |
|---|---|
| Primary succeeded | 20/20 (fallback never used) |
| `finish_reason` | `stop` ×20 |
| Tokens per call | 7,609 – 8,930 (≈ 166 k total) |
| DeepSeek stage time | 299 s (15 s rate-limit interval + generation) |
| JSON parse | 20/20 OK |

**Self-reported scores (`atsScoreBefore` → `atsScore`):**

| Job | Company | Before | After |
|---|---|---|---|
| Senior Delivery Manager (Temp Contract) | Scotiabank | 62 | 91 |
| Delivery Program Manager | Canadian Tire | 58 | 91 |
| Technical Project Manager | Environics Analytics | 42 | 91 |
| ServiceNow Project Manager | Tri-Global Solutions | 42 | 91 |
| Maximo Project Manager | Wipro | 32 | 91 |
| Senior PM – Cybersecurity | MZI Consulting | 62 | 91 |
| PM – ServiceNow & Financial Systems | Compugen | 32 | 91 |
| Project Manager | NTT DATA | 42 | 91 |
| Implementation Project Manager | Sodales Solutions | 58 | 92 |
| Enablement Project Manager | Revaly | 62 | 91 |
| Project Manager II, Information Security | Global Payments | 58 | 92 |
| Technology Delivery Manager – Banking Tech | EY | 55 | 92 |
| ERP Project Manager | Seradex | 42 | 91 |
| Sr. Project Manager, IT | CIBC | 62 | 91 |
| SAP Project Manager | msg | 35 | 91 |
| Digital Project Manager | Mace Group | 42 | 91 |
| Project Manager (Workspace Management) | WSP | 38 | 91 |
| Project Manager – Emergency Care | Scarborough Health Network | 42 | 91 |
| IT Project Manager | VRP Digital Technologies | 58 | 91 |
| Project Manager II, Payments | TD | 58 | 91 |

Every job landed at 91–92 whatever it started at (32–62), so **20/20 passed the
≥ 80 send gate**. `preScore` shows as 0 on all 20 outputs (the local score is
dropped in `Parse DeepSeek Response`), so the email subject would read "Pre: 0".

**Faithfulness check against `baseline_resume.json`** (local script: numbers and
skill/tool terms in the generated summary, competencies, projects and bullets that
don't appear in the baseline, with false positives checked by hand):

| Finding | Jobs | Detail |
|---|---|---|
| Invented metrics | 2 | "90% or more of launches on or before [deadline]" (Revaly). "Training for 100+ users" (Seradex). Neither number exists in the baseline |
| Skills/tools not in baseline claimed as competencies | 7 | SAP project management (SAP role), Salesforce (Revaly), ITIL-aligned service delivery (ServiceNow role), microservices (EY), Kanban (Environics), Excel/PowerPoint (Canadian Tire), ERP (Seradex) |
| Hedged stretches | 2 | "ServiceNow-adjacent enterprise platforms" in both ServiceNow roles |
| Bullets dropped | 19 | Roles 1–2 cut from 10 and 12 baseline bullets to 6 each (−10 of 30 bullets). Violates `job_scraper.md` §6 "same number of bullet points per role" |
| Employers / titles / dates | 0 | All 4 real roles kept, no invented employers |
| Project names changed | 1 | 2 project names reworded (Canadian Tire) |
| False positives cleared | — | "12+ years" and "teams of 25" are in the baseline. "Microsoft Project" = baseline "MS Project" |

`Resume QA - Verb Dedupe & Contamination Check` ran on all 20 and changed lead
verbs. It caught none of the above.

### 5. Errors, warnings and crashes

| # | Node | What happened | Visible? |
|---|---|---|---|
| E1 | `Send Daily Email Summary` | **Crash:** `NodeOperationError: The item has no binary field ''`. `{{ Object.keys($binary).join(',') }}` evaluated to `''` because the item had no binaries | Run status `error`. No alert (no Error Trigger) |
| E2 | `insert the data into job_appilcation` | Raw `executeQuery` Postgres node. Took 20 items carrying `.docx` binaries and output **1** item `{success: true}`. **All 20 resumes lost here**, which is the root cause of E1. The SQL is built by pasting `'{{ $json.jobTitle }}'` into quotes (SQL injection, and breaks on apostrophes). Despite its name it writes to `job_tracker`, and it sets `Resume Sent` *before* any email is sent | Silent |
| E3 | `Upsert Job Tracker` | **34/34 failed**: `Key (id)=(0) already exists`. The column map sends `id: 0`. Hidden by `onError: continueRegularOutput` | Silent |
| E4 | `Save Tailored Data to Sheets` | Failed: "Column to match on not found in input item". `job_applications` got **0 rows** | Silent |
| E5 | `Save Filtered Out Jobs` | 2/68 failed (the pass-through items with no URL) | Silent |
| E6 | `Code - Overflow` | `slice(2)` while `Limit` is 20, so 32 items sent to `Mark Queued`, **18 of which were also being processed by the LLM** | Silent |
| E7 | `Build Daily Report` | Counters wrong: `resumeSentCount 0`, `queuedCount 34`, `totalRejected 66` (filter rejected 68), `alreadyInSheet 2` | Would have been emailed |
| E8 | `Convert to Docx` | LibreOffice converts **every** `.html` in `/tmp/resumes_fp`, including stale files from earlier runs | Silent |
| W1 | n8n | "Failed to start Python task runner" (no venv). Harmless, no Python Code nodes | Log |

**Side effects left in Postgres:**

- `job_tracker`: +66 `Filtered-Out` rows, and **+20 `Resume Sent` rows for resumes
  that were never sent.** `Check New Jobs Only` skips `resume sent`, so those 20 jobs
  will **never be processed again** unless their status is reset.
- The 14 passed jobs that weren't sent to the LLM have no row (E3), so they'll be
  treated as new next time. That part is fine.
- `job_applications`: unchanged (0 rows).

---

## Diagnosis & Action Plan

### Where it broke

1. **Delivery: the run produced nothing usable.** Scraping and generation worked,
   but one Postgres node (E2) threw away every attachment, and the email node
   crashed on the empty set (E1). With no Error Trigger, a scheduled run would have
   failed silently. The DB now says 20 resumes were sent, but none were.
2. **The quality gate doesn't gate.** The ≥ 40 pre-score passed 34/34. The ≥ 80
   profile-match gate passed 20/20, because the score is the model's own
   self-estimate after an instruction to keep revising until it reaches 90 (B2). A
   hospital emergency-care PM role and a workspace-management role scored 91 and
   were recommended "Apply".
3. **The LLM stretches the candidate's facts.** With 7 of 20 resumes claiming skills
   the baseline doesn't contain and 2 inventing metrics, the prompt's "80% of
   bullets must contain a metric" and "aggressively reframe" outweigh its "never
   invent" rule. It also dropped 10 of 30 bullets in 19/20 resumes.
4. **Errors are invisible.** Five nodes failed (E2–E6) and none of it shows up in
   the run status or the report, because of `onError: continueRegularOutput` plus
   empty `catch {}` blocks.
5. **The scraper is fine. The query is wasteful.** Indeed via Apify returned 100/100
   clean items in 9 s with no blocking, but 40% were over a week old.

### Three specific improvements

**1. Replace self-graded generation with select-and-cite, and score in code.**
Deploy the strategy in `docs/RESUME_PROMPT.md`: send a numbered fact inventory
(no contact PII), have the model return only the top-3 evidenced keywords,
permutations of existing projects and bullets, and a 2–3 sentence cited summary.
Validate every claim in code (V1–V10), and compute the profile-match score from
the baseline with the export's `Calculate Local ATS Score`. Remove the verb-dedupe
node.
*Fixes:* the 91–92 score collapse, the 7 + 2 fabrication cases, the dropped
bullets. *Bonus:* about 8 k → about 3 k tokens per call, `max_tokens` 7000 → 1500.
*Check:* rerun the faithfulness script in §4. Target 0 unsupported numbers/terms and
a spread of scores.

**2. Make the data path lossless and loud.**
- Replace `insert the data into job_appilcation` with a Postgres **Insert/Upsert**
  operation (parameterised, not string-built SQL) on a side branch, and keep the
  binaries on the main branch (or merge back by position).
- Remove `id: 0` from `Upsert Job Tracker`. Fix the match column on
  `Save Tailored Data to Sheets`.
- Write `Resume Sent` **only after** `Send Daily Email Summary` succeeds. Until then,
  use `Generated`.
- Set `Code - Overflow` to slice at the same number as `Limit`.
- Make the Gmail attachment expression safe for zero attachments, and set
  `emailType: html` and `sendTo: $env.GMAIL_TO`.
- Add an Error Trigger workflow with a Gmail alert. Replace every
  `continueRegularOutput` with a counted error branch feeding a `pipelineErrors`
  field in the daily report (RULES.md rule 2).

*Check:* `validate_n8n_workflow.py` 26/26, a run with ≥ 1 accepted job delivers
N attachments, and a forced DeepSeek failure produces an alert email.

**3. Tighten filtering so the LLM only sees real candidates.**
- Add `fromDays: 1` (or the actor's date-sort option) to the Apify input, and set the
  filter's age window to match the daily schedule (about 26 h, Q4). Reject unknown
  dates.
- Match the Ontario province code (`, ON`) instead of relying only on the city list
  (fixes the Aurora reject).
- Restore the export's IT-industry check, and apply it to the job's description and
  company context.
- Use the baseline-based pre-score, and raise the ≥ 40 gate to a value that actually
  separates jobs once scores come from code (Q2).

*Check:* fewer, fresher jobs reach the LLM. No hospital, construction or facilities
roles in the accepted list.

### Before any of that: one source of truth

`workflows/v3_workflow.json` (tested) and `nLstSDBUwMLzMHc0` (running) are
different programs (B1). Resolve `docs/QUESTIONS.md` Q1 first, then make every fix in
one place, export it, and check it against the live DB.

### Cleanup needed from this run (owner decision)

Reset the 20 `job_tracker` rows this run set to `Resume Sent`, so the next run
retries them:
`UPDATE job_tracker SET status='Retry' WHERE status='Resume Sent' AND processed_at::date = '2026-11-24';`
Not run yet. It changes your data, so it waits for your approval.
