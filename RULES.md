# RULES.md — The Strict Rules

These rules are mandatory for every change to this repository, whether a human or
an AI agent (Claude Code, Cline) makes it. `CLAUDE.md` is the short version; this
file is authoritative. When a rule here conflicts with any other doc, this file
wins. When a rule conflicts with the architecture itself, apply rule 7.

## 1. Type Safety

No `any` or untyped Python. Use strict type checking.

- **Python** (`scripts/*.py`, root `*.py`): every function has parameter and
  return annotations. Code must pass `mypy --strict` once it is approved for
  installation (see `docs/QUESTIONS.md` Q7). Until then, annotations are still
  required and are reviewed by hand.
- **JavaScript** (n8n Code nodes, `scripts/*.js`): no implicit coercion of
  unknown input into trusted shapes. Validate external data (Apify items, RSS
  items, LLM responses, Postgres rows) at the node boundary before use. Prefer
  JSDoc types with `// @ts-check` in `scripts/*.js`.
- **LLM output** is untyped until validated. Parse it against the JSON schema in
  `docs/RESUME_PROMPT.md` and reject anything that does not match. Never repair
  model output by guessing.

## 2. No Silent Failures

Every `try/catch` must either log the error with context or re-raise it. Never
swallow errors.

- `catch (e) {}` and `except Exception: pass` are forbidden.
- "Context" means: node name, job identifier (job URL hash or fingerprint, never
  candidate data), and the error message.
- Returning an empty array from a `catch` counts as swallowing unless the error is
  also logged *and* surfaced in the run's counters (for example `aiFailedCount`,
  a `scrapeErrors` field in the daily report).
- n8n nodes set to `onError: continueRegularOutput` must be followed by a node that
  detects and counts the error item. A silent "continue" is a swallowed error.
- Every workflow has an Error Trigger that notifies by Gmail
  (see `prompts/PROJECT_CONTEXT.md`).

## 3. Dependency Control

Do not install new packages without explicit approval. Prefer built-in libraries.

- This covers npm packages, pip packages, n8n community nodes, Apify actors,
  Docker base images and `apk add` lines in the `Dockerfile`.
- Python scripts use the standard library only (`json`, `subprocess`, `urllib`,
  `hashlib`, ...). JavaScript uses Node built-ins only.
- Changing the LLM provider or model ID counts as a dependency change.
- Ask in `docs/QUESTIONS.md`, wait for approval, then install.

## 4. Data Protection

Never log PII (resume data, phone numbers, emails). Mask sensitive data in logs.

- PII here means: candidate name, email, phone, LinkedIn URL, home location, and
  the content of `resumes/baseline_resume.json` and generated resumes.
- Mask emails and phones to the last 4 characters (`****1234`).
- `console.log` in Code nodes, Python `print`, execution logs, docs, commit
  messages and test fixtures must not contain PII. `docs/EXECUTION_LOG.md` records
  counts and job metadata only, never resume text.
- No hardcoded recipient addresses or secrets in workflow JSON, scripts or docs.
  Use `$env.*` (whitelisted in `docker-compose.yml`) or the n8n credential store.
- `N8N_LOG_LEVEL=debug` writes node data to `logs/`. `logs/` must stay
  git-ignored and must never be shared or attached to an issue.
- Send candidate PII to a third-party LLM only when the output needs it. Contact
  details are added by workflow code after the model call, not sent to it.

## 5. Commit Messages

Use Conventional Commits (`feat:`, `fix:`, `chore:`).

- Allowed types: `feat`, `fix`, `chore`, `docs`, `refactor`, `test`, `perf`.
- Optional scope is the area: `fix(scraper):`, `feat(prompt):`, `chore(docker):`.
- One logical change per commit. Workflow JSON changes are committed together
  with the export in `workflows/` so the repo and the n8n DB never drift.

## 6. Zero-Error Loop

Run the test suite and build before declaring a task complete.

The gate for this repo (all must pass, zero errors):

```bash
node scripts/test_resume_pipeline.js        # export-level resume pipeline tests
node scripts/test_resolve_logic.js          # Apify resolve node unit tests
python3 scripts/validate_n8n_workflow.py    # static checks against the LIVE n8n DB
docker compose config -q                    # "build": compose file is valid
```

- If a check fails, the code is wrong until proven otherwise. Never edit a test or
  a validator to match new output.
- A workflow change is not complete until the export in `workflows/` and the
  deployed workflow in the n8n DB match (see `docs/WORKFLOW.md`, "Deployment").
- A change to scraping, filtering or the LLM call also needs one real run, logged
  in `docs/EXECUTION_LOG.md`.

## 7. Stop and Ask

If a requirement conflicts with the architecture, stop and log the question in
`docs/QUESTIONS.md` instead of guessing.

- Write the question, the options, and what is blocked. Then continue only with
  work the question does not block.
- A conflict about *which document governs* an area is always stop-and-ask
  (see `docs/SOURCE_OF_TRUTH.md`).

## 8. Deploy and Test Logging

Applies to `n8n-pipeline-fix/deploy.js` and its logs in `n8n-pipeline-fix/docs/`.

- After every `deploy.js` execution (dry run or live), write a timestamped entry
  to `docs/EXECUTION_LOG.md`: mode, target workflow ID, backup file, result, and
  any error.
- After every manual test-run result the owner shares, append the findings to
  `docs/EXECUTION_LOG.md`. Put detailed output in `logs/test-runs.md`.
- All pending improvements go in the backlog file (`docs/IMPROVEMENTS.md`), never
  mixed into deploy work.
- If a deploy fails, or the workflow breaks after one, restore it from the
  verified backup immediately via the n8n API (`PUT /workflows/{id}` with the
  backup JSON) before any retry.
