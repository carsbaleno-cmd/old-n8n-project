# POST_FIX_VALIDATION.md — Post-Fix Testing Guide (Batch-Attachment Architecture)

Applies to workflow **`nLstSDBUwMLzMHc0`** after the batch-attachment + template fixes.

## What changed

1. **Fix 1 — `Aggregation Code Node`** now separates the single report item (has `json.html`, no binary) from the resume items (have binary), emits one binary key per resume (`attachment0..N`) instead of stuffing an array under one key, and returns a single email item with `{ html, reportDate, totalScraped, resumeSentCount }` + a binary **map**.
2. **Fix 2 — `Build Word Attachment`** now reads the styled template via
   `$('Read Tailored Resume Template').first().json.data`, replaces the template's
   `{{ $json.* }}` placeholders (plus complex `$now.format(...)` expressions), skips
   the template item, and emits a `.doc` binary built from the template.
3. **Gmail `Send Daily Email Summary`** — `emailType = html`, `message = {{ $json.html }}`,
   attachments property `{{ Object.keys($binary).join(',') }}`.
4. **Wiring** — `Merge_Binary_Bypass → Aggregation Code Node → Send Daily Email Summary`.
   `Has Email Attachments?` and `Send Daily Email Summary Report` are dead-ends.

## Important n8n 2.33 gotcha (verified empirically)

n8n 2.33 does **NOT** support the `| filter` expression syntax. `{{ $json.html | raw }}`
is parsed as a **bitwise OR** and evaluates to **`0`** (empty/broken email body). Use
plain `{{ $json.html }}` — the evaluated string is used verbatim as the HTML body.

## Automated validation

`scripts/validate_n8n_workflow.py` performs static + dynamic validation:

```bash
python3 scripts/validate_n8n_workflow.py                 # static checks (live DB)
python3 scripts/validate_n8n_workflow.py --dynamic       # + live harness run (7 jobs)
python3 scripts/validate_n8n_workflow.py --dynamic --jobs one    # 1-job scenario
python3 scripts/validate_n8n_workflow.py --dynamic --jobs none   # 0-job scenario
```

Static checks (26): aggregation binary-map logic, template reference + placeholder
replacement in `Build Word Attachment`, Gmail `emailType`/message/dynamic attachments,
wiring, `$('...')` reference resolution.

Dynamic checks run a **temporary harness workflow** (created, executed, deleted) that
reuses the **real deployed node jsCode + the real `tailored_resume_template.html` + the
real pinned DeepSeek data + the real Gmail node** (credential `Gmail -APIpush`, sent to
the test address `cars.baleno@gmail.com`). It asserts:

- `html` is non-empty and contains markup (not a blank/`0` body).
- binary is a map `attachment0..N`; `attachmentCount == resumeSentCount`.
- every decoded `.doc` contains `font-family:Calibri` (template styling) and no
  unresolved `{{ $... }}` placeholders.
- `{{ Object.keys($binary).join(',') }}` resolves to the exact attachment keys.
- the **real Gmail node completes without error** (the exact node that failed before
  with `Received undefined (item 0)`).

## Last run results (2026-08-26)

| Scenario | Static | Dynamic |
|---|---|---|
| 7 jobs (`--jobs all`)  | 26/26 PASS | 12/12 PASS, 1 info WARN (`| raw` quirk) |
| 1 job (`--jobs one`)   | 26/26 PASS | 12/12 PASS, 1 info WARN (`| raw` quirk) |
| 0 jobs (`--jobs none`) | 26/26 PASS | 3/3 PASS |

## Known limitation

In the synthetic 0-job harness, n8n **halts a branch whose output is empty**, so the
report-only email cannot be reproduced there (the resume branch stops at
`Filter ATS Primary`; the FAILED placeholder item is correctly filtered so no spurious
resumes are built). The report-only path in production is fed by the independent
`Build Daily Report → … → Merge_Binary_Bypass[0]` branch.

## Rollback

`workflow_backup.json` holds the pre-fix workflow. To restore, push its `nodes` +
`connections` with `scripts/update_v3_workflow.js` (or re-run
`scripts/apply_email_fixes.py` to re-apply the fixes).

