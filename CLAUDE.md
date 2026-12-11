# CLAUDE.md

Guidance for Claude Code (and Cline) in this repository. The rules are in
**`RULES.md`**. Read it first; it wins over this file. Before changing any area,
check `docs/SOURCE_OF_TRUTH.md` for the file that governs it.

## What this is

A self-hosted **n8n** pipeline that scrapes Project Manager / Scrum Master jobs in
Ontario (Indeed via an Apify actor), filters and scores them against the
candidate's baseline resume, asks DeepSeek to tailor the resume for each job that
passes, and emails a daily HTML report with resume attachments. Data lives in
PostgreSQL. There is no Python `main.py`: the pipeline is the n8n workflow, and the
Python/JS files are tooling around it. The pipeline is described in
`docs/WORKFLOW.md`.

## Commands

```bash
docker compose up -d                         # start postgres + n8n (http://localhost:5678)
docker compose logs -f n8n                   # follow n8n logs (debug level; contains PII, never share)

# Gate before calling a task done (RULES.md rule 6)
node scripts/test_resume_pipeline.js
node scripts/test_resolve_logic.js
python3 scripts/validate_n8n_workflow.py     # static checks against the LIVE DB
docker compose config -q
```

Running the workflow outside the schedule: the `n8n execute` CLI cannot start from
a Schedule Trigger. Use a temporary harness copy with a Manual Trigger (see
`docs/WORKFLOW.md`, "Running it manually"), or the editor UI's "Test workflow".

## Key facts

- **Deployed workflow:** `nLstSDBUwMLzMHc0` in the n8n Postgres DB (inactive,
  schedule `0 8 * * 1-5`). Two other copies exist (`eZXoMiXucquHQKVe`,
  `M3qSheoVe7kEH81P`, the second empty). See `docs/QUESTIONS.md` Q1.
- **Export:** `workflows/v3_workflow.json`. It has **drifted** from the DB: it holds
  the newer ranking-only resume design that was never deployed. Never assume the
  export is what runs. Check the DB.
- **Candidate facts:** `resumes/baseline_resume.json` is the only source of truth.
  It is PII (RULES.md rule 4).
- **Prompts:** `docs/RESUME_PROMPT.md` (proposed strategy),
  `prompts/resume_tailor_prompt.md` (ranking-only contract),
  `prompts/job_scraper.md` (original requirements), `prompts/PROJECT_CONTEXT.md`
  (Cline system context).
- **Env vars** reach Code nodes only if whitelisted in
  `N8N_EXPRESSIONS_ALLOWED_ENV_VARS` in `docker-compose.yml`.
- **n8n 2.33 gotchas:** `{{ $json.x | raw }}` evaluates as bitwise OR (renders `0`).
  The Read/Write File node rejects `.html`, so Code nodes read templates with `fs`
  (`NODE_FUNCTION_ALLOW_BUILTIN=fs`).
- Root-level `fix_*.py`, `final_patch_*.py`, `validate_workflow.py` and `tmp/` are
  one-off patch scripts from earlier sessions that edit the DB directly. Don't run
  them without reading them; they can overwrite the deployed workflow.

## Docs

| Need | File |
|---|---|
| Which doc governs what | `docs/SOURCE_OF_TRUTH.md` |
| Pipeline, nodes, data flow | `docs/WORKFLOW.md` |
| V1 / V2 / known bugs | `docs/SCOPE.md` |
| Open questions | `docs/QUESTIONS.md` |
| Last real run + diagnosis | `docs/EXECUTION_LOG.md` |
| Resume prompt strategy | `docs/RESUME_PROMPT.md` |
