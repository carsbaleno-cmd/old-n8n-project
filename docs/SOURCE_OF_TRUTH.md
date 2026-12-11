# Source of truth — registry

This file is a registry only. It holds no requirements; it names the one file that
governs each area.

## Rule

- The file listed for an area is the only authoritative spec for that area. This
  registry wins on any conflict about which file governs.
- Never treat two files as both authoritative for one area.
- `RULES.md` applies to every area and wins over every other file.
- A conflict about which document governs an area that this registry does not
  settle, or an area not listed here, means **stop and ask the owner**. Do not pick
  one.
- Ordinary implementation questions are logged in `docs/QUESTIONS.md`, and work
  carries on with whatever they don't block.

## Registry

| Area | Governing file | Status |
|---|---|---|
| Rules for all changes (types, errors, deps, PII, commits, gate, stop-and-ask) | `RULES.md` | Live |
| Agent quick reference | `CLAUDE.md` | Summary of `RULES.md` plus project context. Not a spec |
| Pipeline: stages, nodes, data flow, deployment | `docs/WORKFLOW.md` | Live (describes deployed `nLstSDBUwMLzMHc0`) |
| What's in V1, what's planned for V2, known bugs | `docs/SCOPE.md` | Live |
| Resume-generation prompt and output schema | `docs/RESUME_PROMPT.md` | **Proposed.** Supersedes the deployed prompt and `prompts/resume_tailor_prompt.md` once approved (Q3) |
| Filtering thresholds (title, location, age, pre-score, profile match) | `docs/WORKFLOW.md` (stage 3–5 tables) | Live. `prompts/job_scraper.md` numbers are historical |
| Email templates (layout, placeholders) | `prompts/daily_report_template.html`, `prompts/tailored_resume_template.html` | Live |
| Candidate facts | `resumes/baseline_resume.json` | Live. PII |
| Runtime config (env vars, mounts, n8n flags) | `docker-compose.yml` | Live |
| DB schema | `Create Job Tracker Table` node (DDL in the workflow) | Live. `scripts/*.sql` are migration history |
| Run results and diagnosis | `docs/EXECUTION_LOG.md` | Record, not a spec |
| Open questions | `docs/QUESTIONS.md` | Record, not a spec |

## Background (not authoritative)

- `prompts/job_scraper.md` is the original requirements brief. Where it differs
  from `docs/WORKFLOW.md` (for example the 70% vs 80% profile-match gate), the
  difference is logged in `docs/QUESTIONS.md`. It is not a second spec.
- `prompts/PROJECT_CONTEXT.md` is Cline's system context. Its rules are carried into
  `RULES.md` and `docs/RESUME_PROMPT.md`.
- `POST_FIX_VALIDATION.md` describes one past fix and its validator.
