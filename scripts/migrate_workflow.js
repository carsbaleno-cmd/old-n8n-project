#!/usr/bin/env node
/**
 * Apply the Google Sheets -> PostgreSQL migration changes to workflows/v3_workflow.json
 * (canonical 58-node snapshot of workflow nLstSDBUwMLzMHc0).
 */
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');

const WF_PATH = path.join(__dirname, '..', 'workflows', 'v3_workflow.json');
const POSTGRES_CRED = { postgres: { id: 'cjMcoDPv54Ka7WVN', name: 'Postgres-13thaug' } };
const PG_SETTINGS = { onError: 'continueRegularOutput', executeInBatches: true, batchSize: 50 };

const wf = JSON.parse(fs.readFileSync(WF_PATH, 'utf8'));
const byName = {};
for (const n of wf.nodes) byName[n.name] = n;
const uuid = () => crypto.randomUUID();

const fpJobsCode = [
  "function normalize(s) {",
  "  if (!s) return '';",
  "  let v = String(s).toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim();",
  "  let prev;",
  "  do {",
  "    prev = v;",
  "    v = v.replace(/(^| )(inc|llc|ltd|corp|co|limited|corporation|incorporated)( |$)/g, ' ')",
  "         .replace(/(^| )(sr|jr|senior|junior|principal|lead|staff)( |$)/g, ' ')",
  "         .replace(/ +/g, ' ').trim();",
  "  } while (v !== prev);",
  "  return v.replace(/^the /, '').trim();",
  "}",
  "const items = $input.all();",
  "const out = [];",
  "for (const item of items) {",
  "  const j = item.json;",
  "  const t = normalize(j.jobTitle);",
  "  const c = normalize(j.company);",
  "  let l = normalize(j.location);",
  "  if (!l) l = 'unknown';",
  "  out.push({ json: { ...j, fingerprintKey: t + '|' + c + '|' + l } });",
  "}",
  "return out;"
].join('\n');


const checkNewJobsCode = [
  "const SKIP_STATUSES = ['applied', 'new', 'scored', 'resume sent', 'low ats - skipped', 'rejected', 'not interested', 'interview', 'offer', 'closed'];",
  "const RETRY_STATUSES = ['failed', 'parseerror', 'ai-failed', 'retry'];",
  "",
  "let pgRows = [];",
  "try { pgRows = $('Postgres Get Existing').all(); } catch (e) { console.log('Postgres Get Existing not executed; treating as empty'); }",
  "",
  "const existingMap = new Map();",
  "const existingFp = new Set();",
  "for (const row of pgRows) {",
  "  const url = String(row.json.job_url || row.json.jobURL || '').trim().toLowerCase();",
  "  const fp = String(row.json.fingerprint_hash || '').trim();",
  "  if (fp) existingFp.add(fp);",
  "  if (!url) continue;",
  "  const status = String(row.json.status || '').trim().toLowerCase();",
  "  existingMap.set(url, { status, docxStatus: '' });",
  "}",
  "",
  "const items = $input.all();",
  "const out = [];",
  "const seenFpInBatch = new Set();",
  "let stats = { passed: 0, skipDone: 0, skipRetry: 0, skipFp: 0 };",
  "",
  "for (const item of items) {",
  "  const url = String(item.json.jobURL || '').trim().toLowerCase();",
  "  const fp = String(item.json.fingerprint_hash || '').trim();",
  "",
  "  // URL/status logic first (allows retries of previously failed jobs)",
  "  if (url) {",
  "    const existing = existingMap.get(url);",
  "    if (existing) {",
  "      const s = existing.docxStatus || existing.status;",
  "      if (RETRY_STATUSES.some(x => s.includes(x))) { out.push(item); stats.skipRetry++; if (fp) seenFpInBatch.add(fp); continue; }",
  "      if (SKIP_STATUSES.some(x => s.includes(x))) { stats.skipDone++; continue; }",
  "      if (s) { stats.skipDone++; continue; }",
  "    }",
  "  }",
  "",
  "  // Fingerprint dedup (cross-platform + in-batch)",
  "  if (fp) {",
  "    if (seenFpInBatch.has(fp) || existingFp.has(fp)) { stats.skipFp++; continue; }",
  "    seenFpInBatch.add(fp);",
  "  }",
  "",
  "  out.push(item);",
  "  stats.passed++;",
  "}",
  "",
  "const sd = $getWorkflowStaticData('global');",
  "sd._checkNewStats = { totalInput: items.length, passed: stats.passed, skippedAlreadyDone: stats.skipDone, newJobs: stats.passed, retries: stats.skipRetry, skippedFingerprint: stats.skipFp };",
  "",
  "// Empty-runner guarantee: always output at least one item downstream",
  "if (out.length === 0) {",
  "  return [{ json: { _emptyRunner: true, _empty: true, status: 'NoNewJobs' } }];",
  "}",
  "return out;"
].join('\n');

const schemaDdl = [
  "CREATE TABLE IF NOT EXISTS job_tracker (",
  "  id SERIAL PRIMARY KEY,",
  "  job_url TEXT UNIQUE,",
  "  job_title TEXT,",
  "  company TEXT,",
  "  status TEXT,",
  "  processed_at TIMESTAMPTZ DEFAULT NOW()",
  ");",
  "ALTER TABLE job_tracker ADD COLUMN IF NOT EXISTS location TEXT;",
  "ALTER TABLE job_tracker ADD COLUMN IF NOT EXISTS job_id TEXT;",
  "ALTER TABLE job_tracker ADD COLUMN IF NOT EXISTS source TEXT;",
  "ALTER TABLE job_tracker ADD COLUMN IF NOT EXISTS salary TEXT;",
  "ALTER TABLE job_tracker ADD COLUMN IF NOT EXISTS description TEXT;",
  "ALTER TABLE job_tracker ADD COLUMN IF NOT EXISTS posted_date TIMESTAMP;",
  "ALTER TABLE job_tracker ADD COLUMN IF NOT EXISTS hours_ago INTEGER;",
  "ALTER TABLE job_tracker ADD COLUMN IF NOT EXISTS posted_label TEXT;",
  "ALTER TABLE job_tracker ADD COLUMN IF NOT EXISTS scraped_at TIMESTAMPTZ DEFAULT NOW();",
  "ALTER TABLE job_tracker ADD COLUMN IF NOT EXISTS rejection_reason TEXT;",
  "ALTER TABLE job_tracker ADD COLUMN IF NOT EXISTS rejection_detail TEXT;",
  "ALTER TABLE job_tracker ADD COLUMN IF NOT EXISTS fingerprint_hash TEXT;",
  "ALTER TABLE job_tracker ADD COLUMN IF NOT EXISTS processed_flag BOOLEAN DEFAULT FALSE;",
  "ALTER TABLE job_tracker ADD COLUMN IF NOT EXISTS last_updated TIMESTAMPTZ DEFAULT NOW();",
  "CREATE INDEX IF NOT EXISTS idx_job_tracker_fingerprint ON job_tracker (fingerprint_hash);",
  "CREATE INDEX IF NOT EXISTS idx_job_tracker_status ON job_tracker (status);",
  "CREATE INDEX IF NOT EXISTS idx_job_tracker_job_url ON job_tracker (job_url);"
].join('\n');

// =====================================================================
// 1. NEW NODES
// =====================================================================
// --- 1a. Fingerprint Jobs (Code) ---
wf.nodes.push({
  parameters: { jsCode: fpJobsCode },
  id: uuid(),
  name: 'Fingerprint Jobs',
  type: 'n8n-nodes-base.code',
  typeVersion: 2,
  position: [736, 1152],
  notes: "Code node - canonical fingerprint normalization. fingerprintKey = normalize(title)|normalize(company)|normalize(location||'unknown'). Same normalize() rules as SQL normalize_fp() backfill."
});

// --- 1b. Fingerprint Hash (Crypto, SHA256 -> hex) ---
wf.nodes.push({
  parameters: {
    action: 'hash',
    type: 'SHA256',
    value: '={{ $json.fingerprintKey }}',
    dataPropertyName: 'fingerprint_hash',
    encoding: 'hex'
  },
  id: uuid(),
  name: 'Fingerprint Hash',
  type: 'n8n-nodes-base.crypto',
  typeVersion: 2,
  position: [816, 1152],
  notes: "Crypto node - SHA-256 hex of fingerprintKey -> fingerprint_hash on every item (matches SQL backfill)."
});

// --- 1c. Empty Runner? (IF) ---
wf.nodes.push({
  parameters: {
    options: {},
    conditions: {
      options: { version: 3, leftValue: '', caseSensitive: true, typeValidation: 'strict' },
      combinator: 'and',
      conditions: [
        {
          id: uuid(),
          operator: { type: 'boolean', operation: 'equals' },
          leftValue: '={{ $json._emptyRunner }}',
          rightValue: true
        }
      ]
    }
  },
  id: uuid(),
  name: 'Empty Runner?',
  type: 'n8n-nodes-base.if',
  typeVersion: 2.3,
  position: [1660, 1056],
  notes: "IF node - TRUE when 0 new jobs (_emptyRunner) -> Build Daily Report; FALSE -> Has Description? / AI pipeline."
});

// =====================================================================
// 2. MODIFIED NODES
// =====================================================================

// --- 2a. Create Job Tracker Table: full idempotent DDL ---
const schemaNode = byName['Create Job Tracker Table'];
if (schemaNode) {
  schemaNode.parameters = { operation: 'executeQuery', query: schemaDdl };
  schemaNode.credentials = POSTGRES_CRED;
  schemaNode.onError = 'continueRegularOutput';
  schemaNode.notes = "DDL node - idempotent schema bootstrap: CREATE TABLE IF NOT EXISTS + ALTER ADD COLUMN IF NOT EXISTS (20 cols) + indexes on fingerprint_hash/status/job_url. fingerprint_hash intentionally NON-UNIQUE (URL-wins rule).";
}

// --- 2b. Restore Jobs After Upsert: read from Fingerprint Hash ---
const restoreNode = byName['Restore Jobs After Upsert'];
if (restoreNode) {
  restoreNode.parameters.jsCode = restoreNode.parameters.jsCode.replace(
    "$('Filter Normalise and Deduplicate')",
    "$('Fingerprint Hash')"
  );
  restoreNode.notes = "Code node - re-reads fingerprint-enriched passed jobs from 'Fingerprint Hash' (restores fields consumed by the Postgres upsert), drops Filtered-Out, dedups by URL in-batch.";
}

// --- 2c. Check New Jobs Only: fingerprint dedup + empty-runner sentinel ---
const checkNode = byName['Check New Jobs Only'];
if (checkNode) {
  checkNode.parameters.jsCode = checkNewJobsCode;
  checkNode.notes = "Code node - dedup gate moved BEFORE any AI call. Passes ONLY if BOTH job_url AND fingerprint_hash are new (retries allowed for previously-failed URLs). 0-new-jobs -> single _emptyRunner sentinel => zero AI calls.";
}

// --- 2d. Save Filtered Out Jobs: Sheets -> Postgres upsert into job_tracker ---
const sfoNode = byName['Save Filtered Out Jobs'];
if (sfoNode) {
  sfoNode.type = 'n8n-nodes-base.postgres';
  sfoNode.typeVersion = 2.7;
  sfoNode.credentials = POSTGRES_CRED;
  sfoNode.parameters = {
    operation: 'upsert',
    schema: { __rl: true, mode: 'name', value: 'public' },
    table: { __rl: true, mode: 'name', value: 'job_tracker' },
    columns: {
      mappingMode: 'defineBelow',
      value: {
        job_url: '={{ $json.jobURL }}',
        fingerprint_hash: '={{ $json.fingerprint_hash }}',
        job_title: '={{ $json.jobTitle }}',
        company: '={{ $json.company }}',
        status: '={{ $json.status }}',
        location: '={{ $json.location }}',
        source: '={{ $json.source }}',
        salary: '={{ $json.salary }}',
        description: '={{ $json.description }}',
        posted_date: '={{ $json.postedDate }}',
        hours_ago: '={{ $json.hoursAgo }}',
        posted_label: '={{ $json.postedLabel }}',
        scraped_at: '={{ $json.scrapedAt }}'
      },
      matchingColumns: ['job_url']
    },
    options: { replaceEmptyStrings: true }
  };
  Object.assign(sfoNode, PG_SETTINGS);
  sfoNode.notes = "Postgres upsert (was Google Sheets) - persists Filtered-Out jobs into job_tracker keyed by job_url, with fingerprint_hash. Batched 50/run, onError continue.";
}

// --- 2e. Upsert Job Tracker: add fingerprint_hash + full columns + settings ---
const ujtNode = byName['Upsert Job Tracker'];
if (ujtNode) {
  ujtNode.parameters = {
    operation: 'upsert',
    schema: { __rl: true, mode: 'name', value: 'public' },
    table: { __rl: true, mode: 'name', value: 'job_tracker' },
    columns: {
      mappingMode: 'defineBelow',
      value: {
        job_url: '={{ $json.jobURL }}',
        fingerprint_hash: '={{ $json.fingerprint_hash }}',
        job_title: '={{ $json.jobTitle }}',
        company: '={{ $json.company }}',
        status: '={{ $json.status }}',
        location: '={{ $json.location }}',
        source: '={{ $json.source }}',
        salary: '={{ $json.salary }}',
        description: '={{ $json.description }}',
        posted_date: '={{ $json.postedDate }}',
        hours_ago: '={{ $json.hoursAgo }}',
        posted_label: '={{ $json.postedLabel }}',
        scraped_at: '={{ $json.scrapedAt }}'
      },
      matchingColumns: ['job_url']
    },
    options: { replaceEmptyStrings: true }
  };
  Object.assign(ujtNode, PG_SETTINGS);
  ujtNode.notes = "Postgres upsert - persists PASSED jobs into job_tracker keyed by job_url, incl. fingerprint_hash. Runs BEFORE Check New Jobs Only. Batched 50/run, onError continue.";
}

// --- 2f. Save Tailored Data to Sheets: Sheets -> Postgres upsert into job_applications ---
const stsNode = byName['Save Tailored Data to Sheets'];
if (stsNode) {
  stsNode.type = 'n8n-nodes-base.postgres';
  stsNode.typeVersion = 2.7;
  stsNode.credentials = POSTGRES_CRED;
  stsNode.parameters = {
    operation: 'upsert',
    schema: { __rl: true, mode: 'name', value: 'public' },
    table: { __rl: true, mode: 'name', value: 'job_applications' },
    columns: {
      mappingMode: 'defineBelow',
      value: {
        job_url: '={{ $json.jobURL }}',
        ats_score: '={{ $json.atsScore }}',
        apply_recommendation: '={{ $json.applyRecommendation }}',
        apply_reason: '={{ $json.applyReason }}',
        professional_summary: '={{ $json.professionalSummary }}',
        core_competencies: '={{ $json.coreCompetencies }}',
        cover_letter: '={{ $json.coverLetter }}',
        tailored_resume_json: '={{ $json.tailoredResumeJSON }}',
        ats_report_json: '={{ $json.atsReportJSON }}',
        docx_status: '={{ $json.docxStatus }}',
        attachment_name: '={{ $json.attachmentName }}'
      },
      matchingColumns: ['job_url']
    },
    options: { replaceEmptyStrings: true }
  };
  Object.assign(stsNode, PG_SETTINGS);
  stsNode.notes = "Postgres upsert (was Google Sheets) - persists Resume-Sent application data into job_applications keyed by job_url (FK to job_tracker). Batched 50/run, onError continue.";
}

// --- 2g. Update Job Status: add batch/error settings ---
const ujsNode = byName['Update Job Status'];
if (ujsNode) {
  Object.assign(ujsNode, PG_SETTINGS);
  ujsNode.notes = "Postgres upsert - final status write to job_tracker keyed by job_url after AI pipeline. Batched 50/run, onError continue.";
}

// --- 2h. Postgres Get Existing: ensure fingerprint_hash is returned (SELECT * already does) ---
const pgeNode = byName['Postgres Get Existing'];
if (pgeNode) {
  pgeNode.notes = "SELECT * FROM job_tracker at run start - loads existing job_url / fingerprint_hash / status so Check New Jobs Only dedups (fingerprint AND url) before any AI node.";
}

// --- 2i. Rejoin Enriched: append merge + alwaysOutputData ---
const rejoinNode = byName['Rejoin Enriched'];
if (rejoinNode) {
  rejoinNode.parameters = { mode: 'append', numberInputs: 2 };
  rejoinNode.alwaysOutputData = true;
  rejoinNode.notes = "Merge (append) - rejoins enrichment branch with fetched/enriched branch. alwaysOutputData keeps pipeline alive on empty branch.";
}

// =====================================================================
// 3. CONNECTIONS
// =====================================================================
const conn = wf.connections;
function setSource(source, outputIndex, targets) {
  if (!conn[source]) conn[source] = {};
  const arr = [];
  for (let i = 0; i < targets.length; i++) {
    arr.push(targets[i] ? [{ node: targets[i], type: 'main', index: 0 }] : []);
  }
  conn[source].main = arr;
  if (outputIndex !== undefined && !conn[source].main[outputIndex]) {
    conn[source].main[outputIndex] = [];
  }
}

// Filter Normalise -> Fingerprint Jobs -> Fingerprint Hash -> Split Passed vs Rejected
setSource('Filter Normalise and Deduplicate', 0, ['Fingerprint Jobs']);
setSource('Fingerprint Jobs', 0, ['Fingerprint Hash']);
setSource('Fingerprint Hash', 0, ['Split Passed vs Rejected']);

// Check New Jobs Only -> Empty Runner? -> (TRUE) Build Daily Report / (FALSE) Has Description?
setSource('Check New Jobs Only', 0, ['Empty Runner?']);
setSource('Empty Runner?', 0, ['Build Daily Report', 'Has Description?']);

// Log and Skip -> terminal no-op (remove connection to Merge)
delete conn['Log and Skip'];

// =====================================================================
fs.writeFileSync(WF_PATH, JSON.stringify(wf, null, 2));
console.log('Updated workflow. nodes=', wf.nodes.length, 'connections keys=', Object.keys(conn).length);
console.log('New nodes present:', ['Fingerprint Jobs', 'Fingerprint Hash', 'Empty Runner?'].map(n => byName[n] ? 'yes' : 'MISSING'));

