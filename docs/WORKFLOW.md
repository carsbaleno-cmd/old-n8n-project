# WORKFLOW.md — The Pipeline

Governs: pipeline stages, node responsibilities, thresholds, data flow, deployment.
Describes the **deployed** workflow `nLstSDBUwMLzMHc0`
("Job Scraper + AI Resume Tailor — DeepSeek v3 (Batch Attachments)") as read from
the n8n Postgres DB on 2026-11-24. Where the export `workflows/v3_workflow.json`
differs, the difference is noted as **Export:**.

```
Indeed ──► Scraper ──► Filter ──► Dedupe/Track ──► Enrich ──► Pre-score ──► LLM Prompt ──► Parse/QA ──► Resume Output ──► Email
(Apify)    (resolve)   (title,    (fingerprint,    (fetch +   (local       (DeepSeek      (gate ≥80)   (.html → .docx)    (Gmail,
                        location,  Postgres)        DeepSeek)  heuristic,   primary +                                     daily report
                        age)                                   gate ≥40)    fallback)                                     + attachments)
```

## Stage 0 — Trigger and setup

| Node | Does |
|---|---|
| `Daily Trigger 8AM Weekdays` | Cron `0 8 * * 1-5` (container TZ). Workflow is **inactive**, so it does not fire today |
| `Create Job Tracker Table` | Idempotent DDL for `job_tracker` (+ columns). `onError: continue` |
| `Postgres Get Existing` | `SELECT *` from `job_tracker` for dedup |
| `Read Baseline Resume` | `fs` read of `resumes/baseline_resume.json` (mounted at `/home/node/.n8n/workflows/resumes/`) |
| `Read Daily Report Template`, `Read Tailored Resume Template` | `fs` read of `prompts/*.html` |

## Stage 1 — Indeed → Scraper

| Node | Status | Does |
|---|---|---|
| `Run an Actor and get dataset` | **Active** | Apify actor `misceres/indeed-scraper` (`hMvNSpz3JnHgl5jkh`), body `{position: "Project Manager OR Scrum Master OR IT Project Manager", country: "CA", location: "Toronto, Ontario", maxItems: 100, radius: 50}` |
| `Apify Indeed Run` | Disabled (pass-through) | Old HTTP call to the same actor |
| `Resolve Apify Indeed Items` | Active | Unwraps run stubs / dataset wrappers into one item per job. Polls up to 90 s |
| `Apify LinkedIn Run` → `Resolve Apify LinkedIn Items` | Disabled (pass-through) | LinkedIn actor `zn01OAlzP853oqn4Z` |
| `Indeed RSS Feed` | Disabled | `ca.indeed.com/rss` (Indeed retired public RSS). **Export:** enabled |
| `Merge All Job Sources` | Active | 3-input append |

Disabled nodes in n8n pass their input through, so the LinkedIn branch forwards the
trigger item, which the filter then rejects as `no_title`.

## Stage 2 — Filter

`Filter Normalise and Deduplicate` normalises fields across sources and rejects in
this order (first match wins):

| Check | Deployed rule | Export rule |
|---|---|---|
| Title present | Reject `no_title` | Same |
| Title include/exclude list | 41 PM/Scrum/Delivery titles included; marketing/construction/event/junior/assistant/coordinator/intern excluded | Same |
| Location | Must contain an Ontario city, "remote", "canada" or "hybrid". **Empty location passes** | Empty location rejected |
| IT industry | Not checked | Title/description must contain a tech term |
| Age | Reject if > **168 h**. **Unknown date passes** | Reject if > **12 h**; unknown date rejected |
| Duplicate in batch | By URL | By job ID, then normalised URL |

Output: passed items (`status: New`) followed by rejected items
(`status: Filtered-Out`, `rejectionReason`).

## Stage 3 — Fingerprint, track, keep only new jobs

| Node | Does |
|---|---|
| `Fingerprint Jobs` → `Fingerprint Hash` | `title|company|location` normalised (seniority + legal suffixes stripped), hashed |
| `Split Passed vs Rejected` | `status != Filtered-Out` |
| `Upsert Job Tracker` (passed) / `Save Filtered Out Jobs` + `Restore Rejected Jobs` (rejected) | Upsert to `job_tracker` on `job_url` |
| `Restore Jobs After Upsert` | Re-reads items from `Fingerprint Hash` (Postgres node output replaces items) |
| `Check New Jobs Only` | Skips URLs already in `job_tracker` with a final status; lets `failed/parseerror/ai-failed/retry` through for retry; skips matching fingerprints. Emits `_emptyRunner` if nothing is new |
| `Empty Runner?` | True → straight to `Build Daily Report`. False → continue |

## Stage 4 — Enrich missing descriptions

| Node | Does |
|---|---|
| `Has Description?` | `needsEnrichment == false` skips enrichment |
| `Fetch Job Page` | GET `jobURL` as text, 30 s, `onError: continue` |
| `Build Enrichment Prompt` → `DeepSeek Enrich Fields` → `Parse Enriched Data` | Asks DeepSeek to extract title/company/location/type/salary/description from page HTML, 1 req / 10 s |
| `Rejoin Enriched` | Merges the two branches |

## Stage 5 — Pre-score (local heuristic)

| Node | Does |
|---|---|
| `Calculate Local ATS Score` | Weighted keyword heuristic (hard skills 30%, title 20%, soft 10%, PM activities 10%, industry 10%, experience 10%, certs 5%, density 5%). **Deployed version matches the JD against a hardcoded `RESUME_PROFILE` list, not the baseline resume.** Description < 100 chars → score 0. **Export:** matches JD terms against the baseline resume (80% coverage + 20% title) |
| `IF PreScore Passes` | `localATS >= 40` |
| `Sort By PreScore` → `Limit` | Top **20** go to the LLM (**Export:** 7). `Code - Overflow` → `Mark Queued` stores the rest as Queued |
| `Set Skipped Low PreScore` | Tags < 40 as `Skipped (Low PreScore)` |

## Stage 6 — LLM Prompt (resume generation)

| Node | Does |
|---|---|
| `Store Job Data` → `Inject Baseline Resume` | Per-job state in workflow static data; attaches baseline JSON |
| `Build Resume Prompt` | **Deployed:** generative prompt (~19 KB code). The model rewrites summary, projects, experience bullets and cover letter, self-estimates `atsScore` / `atsScoreBefore`, temperature 0.3, `max_tokens` 7000, no `response_format`. Candidate name/email/phone/LinkedIn are sent in the prompt. **Export:** ranking-only prompt (returns index permutations, temperature 0, `response_format: json_object`) |
| `DeepSeek Primary` → `Did Primary Succeed?` | 1 req / 15 s, 120 s timeout. Success = response content ≥ 100 chars |
| `Rebuild Fallback Body` → `DeepSeek Fallback` → `Did Fallback Succeed?` | Same model, same body, retried once |
| `Log and Skip` | Both failed → `AI-Failed` |

The full current and proposed prompts are in `docs/RESUME_PROMPT.md`.

## Stage 7 — Parse, QA, gate

| Node | Does |
|---|---|
| `Parse DeepSeek Response` | Strips code fences, `JSON.parse`, maps to template fields. **`atsScore` is the model's own self-estimate** |
| `Resume QA - Verb Dedupe & Contamination Check` | Replaces 3rd+ repeat lead verbs with synonyms; flags 4-gram+ phrases copied from the JD |
| `Filter ATS Primary` | `atsScore >= 80` (**Export / `job_scraper.md`:** 70). Fail → `Merge Low ATS` → `Set Low ATS Status` |

## Stage 8 — Resume Output

| Node | Does |
|---|---|
| `HTML convert- JavaScript` | Renders resume sections to HTML |
| `Build Word Attachment` | Fills `tailored_resume_template.html` placeholders, writes the file |
| `Convert to Docx` (Execute Command) → `Read Docx` | LibreOffice headless converts HTML → `.docx`, read back as binary |
| `insert the data into job_appilcation` → `Set Resume Sent Status` → `Save Tailored Data to Sheets` | Postgres `job_applications` rows (the "Sheets" name is historical) |

## Stage 9 — Report and email

| Node | Does |
|---|---|
| `Merge` (5 inputs) → `Guard Job Status Updates1` (disabled) → `Update Job Status` | Final statuses to `job_tracker` |
| `Build Daily Report` | Counts: scraped per source, rejected by reason, resume sent, low ATS, AI failed, skipped, queued, checksum |
| `Render Daily Report-HTML` | Fills `daily_report_template.html` |
| `Merge_Binary_Bypass` → `Aggregation Code Node` | One email item: report HTML + `attachment0..N` binaries |
| `Send Daily Email Summary` | Gmail OAuth2 (`Gmail -APIpush`). Recipient is **hardcoded** in the node (should be `$env.GMAIL_TO`), `emailType` not set to `html` |

There is **no Error Trigger** node, although `prompts/PROJECT_CONTEXT.md` requires one.

## Data stores

| Store | Holds |
|---|---|
| `job_tracker` | One row per job URL: metadata, status, rejection reason, fingerprint |
| `job_applications` | Tailored resume JSON, cover letter, ATS report, attachment name (FK to `job_tracker`) |
| Workflow static data | Per-execution job store used to correlate LLM responses |
| `logs/n8n*.log` | Debug logs (contain node data, so PII) |

## Running it manually

`n8n execute --id=<id>` refuses workflows whose only trigger is a Schedule
Trigger ("Missing node to start execution"). To run outside the schedule:

1. Editor UI → open the workflow → **Test workflow**, or
2. A temporary harness copy: copy `nodes`/`connections` from `workflow_entity`, add a
   `n8n-nodes-base.manualTrigger` wired like the schedule trigger, insert it with a
   `shared_workflow` owner row, run
   `docker exec -e N8N_RUNNERS_BROKER_PORT=56791 n8n-main n8n execute --id=<harness> --rawOutput`,
   then delete the harness rows. `scripts/validate_n8n_workflow.py` uses the same
   pattern.

A real run calls Apify (paid credits), DeepSeek (paid), writes `job_tracker`, and
sends one email.

## Deployment

The n8n DB is what runs. `workflows/v3_workflow.json` is an export. Today they do
**not** match (see `docs/SCOPE.md`, bug B1). Until there is a deploy script, every
workflow change must:

1. be made in one place (the editor or a reviewed script),
2. be exported to `workflows/v3_workflow.json` in the same commit,
3. pass `python3 scripts/validate_n8n_workflow.py` against the live DB.
