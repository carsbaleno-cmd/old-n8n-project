# Open Questions

Per `RULES.md` rule 7: anything unclear, or any requirement that conflicts with
the architecture, is written here instead of guessed. Work continues on whatever
the question doesn't block. Questions marked **BLOCKING** stop the named work.

## Open

### Q1. Which workflow is canonical? — BLOCKING for any workflow edit
The n8n DB holds three copies:
- `nLstSDBUwMLzMHc0` "… (Batch Attachments)", updated 2026-09-01, 68 nodes. Referenced by
  `POST_FIX_VALIDATION.md` and all validator/patch scripts. **Assumed canonical for the
  2026-11-24 run.**
- `eZXoMiXucquHQKVe` "… - Fixed", updated 2026-10-19 (newest), 65 nodes.
- `M3qSheoVe7kEH81P` "… - Fixed", 0 nodes (empty).

`workflows/v3_workflow.json` (file dated 2026-11-18) matches none of them. It carries
the newer ranking-only resume design, an IT-industry filter, a 12 h age limit and a
70% gate, none of which are deployed.
**Need:** which one to keep, whether to deploy the export or re-export the DB, and
whether the other two copies can be deleted.

### Q2. Profile-match gate: 70% or 80%?
`prompts/job_scraper.md` §3 and the export say ≥ 70. The deployed `Filter ATS Primary`
says ≥ 80. Today the gate compares the LLM's own self-estimate, so neither number means
much yet (see `docs/EXECUTION_LOG.md`). Once the score comes from code
(`docs/RESUME_PROMPT.md` §2.5), which threshold should be used?

### Q3. Approve the resume prompt strategy in `docs/RESUME_PROMPT.md`? — BLOCKING for prompt code
It replaces free rewriting with select-and-cite plus code validation. Decisions needed:
- (a) Is a generated 2–3 sentence summary allowed (with per-sentence citations and
  number/skill checks), or should the summary stay verbatim from the baseline?
- (b) Should experience bullets stay verbatim (proposed), or may they be lightly
  reworded under the same citation checks?
- (c) Cover letter: keep the fixed template letter, drop it, or spec a separate prompt?
- (d) Remove the `Resume QA - Verb Dedupe` node (it rewrites baseline verbs)?

### Q4. Age window: 12 h, 168 h, or something else?
`job_scraper.md` and the export say "posted within the last 12 hours". The deployed
filter uses 168 h (7 days) and lets jobs with **no date** through. With a once-a-day
8 AM run, 12 h misses everything posted between 8 AM and 8 PM the previous day. 24–26 h
matches a daily schedule. Which window, and should unknown dates pass?

### Q5. Empty location: pass or reject?
Deployed: an empty location passes the Ontario filter. Export: rejected. Indeed rarely
omits location, but enrichment can blank it.

### Q6. Indeed source: keep Apify `misceres/indeed-scraper`?
Indeed RSS (`ca.indeed.com/rss`) is retired, and the node is disabled in the DB but
enabled in the export. Direct page fetches (`Fetch Job Page`) are often blocked by
Indeed's bot protection. Is the Apify actor (paid per run) the agreed only source? Should
LinkedIn (`zn01OAlzP853oqn4Z`, disabled) come back? Adding or switching an actor is a
dependency change (RULES.md rule 3).

### Q7. Type-checker for "no untyped Python"
`RULES.md` rule 1 requires strict type checking, but `mypy`/`pyright` aren't installed,
and installing them needs approval (rule 3). There's also no JS type-check tool (no
`package.json`). **Need:** approval to install `mypy` (dev-only, not in the n8n image),
or a decision to rely on annotation review only.

### Q8. Error Trigger workflow
`prompts/PROJECT_CONTEXT.md` requires every workflow to have an Error Trigger that sends
a Gmail alert. None exists. Should it be a separate "error handler" workflow (the n8n
convention, set under Workflow Settings → Error workflow) or a node in this workflow?

### Q9. Hardcoded recipient and PII in tracked files
`Send Daily Email Summary` has the recipient hardcoded instead of `$env.GMAIL_TO`, and
`POST_FIX_VALIDATION.md` (untracked) contains the same address in plain text. OK to
switch the node to `$env.GMAIL_TO` and redact the doc before it's committed?

### Q10. Debug logging contains PII
`N8N_LOG_LEVEL=debug` with `N8N_LOG_OUTPUT=console,file` writes node data, including
resume content, to `logs/` (about 450 MB today). The folder is git-ignored. Drop to
`info` for scheduled runs, and add log rotation/deletion?

### Q11. Root-level patch scripts
`fix_*.py`, `final_patch_and_validate.py`, `validate_workflow.py`, `tmp/*.js` and the
`*.bak` / `*.backup` / `workflow_snapshot_issue*.json` files edit or snapshot the live
DB from past sessions. Archive them under `archive/` (a new top-level folder), delete
them, or leave them?

### Q12. No CI and no single test entry point
The gate in `RULES.md` rule 6 is four separate commands. Add a stdlib-only
`scripts/check.sh` that runs them all?

### Q13. Reset the 20 false "Resume Sent" rows from the 2026-11-24 test run?
The run marked 20 jobs `Resume Sent` in `job_tracker` although the email crashed and
nothing was sent (EXECUTION_LOG E2). `Check New Jobs Only` will skip them forever.
Proposed (matches exactly those 20 rows, verified):
`UPDATE job_tracker SET status='Retry' WHERE status='Resume Sent' AND processed_at::date = '2026-11-24';`

### Q14. `resumes/`, `workflows/`, `prompts/` are untracked, and `resumes/` isn't git-ignored
`resumes/baseline_resume.json` is PII. If someone runs `git add .`, it gets committed.
Add `resumes/*.json` (keep the folder with a synthetic `example_resume.json`) to
`.gitignore`? And should `workflows/` and `prompts/` be committed?

## Resolved

_None yet._
