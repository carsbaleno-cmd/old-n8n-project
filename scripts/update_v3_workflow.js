#!/usr/bin/env node
/**
 * Push the fixed v3 workflow JSON (workflows/v3_workflow.json)
 * into the running n8n Postgres database.
 *
 * The n8n REST API can't be used because N8N_API_KEY is still a
 * placeholder, so we write the workflow_entity row directly.
 *
 * Updates ONLY the `nodes` and `connections` columns (separate
 * columns in n8n's schema), plus a fresh versionId + updatedAt.
 * The increment_workflow_version() trigger bumps versionCounter.
 */

const fs = require('fs');
const path = require('path');
const { execSync } = require('child_process');
const crypto = require('crypto');

const WORKFLOW_ID = 'nLstSDBUwMLzMHc0';
const JSON_PATH = path.join(__dirname, '..', 'workflows', 'v3_workflow.json');

function psql(sql) {
  // Pipe SQL via stdin to `docker exec -i n8n-postgres psql`
  const proc = require('child_process').spawn(
    'docker',
    ['exec', '-i', 'n8n-postgres', 'psql', '-U', 'n8n', '-d', 'n8n', '-v', 'ON_ERROR_STOP=1'],
    { stdio: ['pipe', 'inherit', 'inherit'] }
  );
  proc.stdin.write(sql);
  proc.stdin.end();
  return new Promise((resolve, reject) => {
    proc.on('close', code => (code === 0 ? resolve() : reject(new Error('psql exit ' + code))));
  });
}

async function main() {
  // 1. Read + validate the local workflow JSON
  const wf = JSON.parse(fs.readFileSync(JSON_PATH, 'utf8'));

  if (!Array.isArray(wf.nodes) || !wf.connections || typeof wf.connections !== 'object') {
    throw new Error('workflow JSON missing nodes/connections');
  }

  const nodeNames = new Set(wf.nodes.map(n => n.name));
  for (const expected of ['Resolve Apify LinkedIn Items', 'Resolve Apify Indeed Items']) {
    if (!nodeNames.has(expected)) throw new Error(`missing node "${expected}"`);
  }

  const conn = wf.connections;
  if (conn['Apify LinkedIn Run']?.main?.[0]?.[0]?.node !== 'Resolve Apify LinkedIn Items')
    throw new Error('LinkedIn chain miswired');
  if (conn['Apify Indeed Run']?.main?.[0]?.[0]?.node !== 'Resolve Apify Indeed Items')
    throw new Error('Indeed chain miswired');
  if (conn['Resolve Apify LinkedIn Items']?.main?.[0]?.[0]?.node !== 'Merge All Job Sources')
    throw new Error('LinkedIn resolve not feeding merge');
  if (conn['Resolve Apify Indeed Items']?.main?.[0]?.[0]?.node !== 'Merge All Job Sources')
    throw new Error('Indeed resolve not feeding merge');

  // 2. Snapshot current row for sanity
  const snapshot = execSync(
    `docker exec n8n-postgres psql -U n8n -d n8n -t -A -c "SELECT \\"versionId\\", \\"versionCounter\\" FROM workflow_entity WHERE id = '${WORKFLOW_ID}';"`,
    { encoding: 'utf8' }
  ).trim();
  const [oldVersionId, oldVersionCounter] = snapshot.split('|');
  console.log(`Current: versionId=${oldVersionId} versionCounter=${oldVersionCounter}`);

  // 3. Build JSON payloads for the two separate columns
  const nodesJson = JSON.stringify(wf.nodes).replace(/'/g, "''");
  const connsJson = JSON.stringify(wf.connections).replace(/'/g, "''");
  const newVersionId = crypto.randomUUID();

  // 4. UPDATE — trigger bumps versionCounter automatically
  const sql = `
UPDATE workflow_entity
SET "nodes" = '${nodesJson}'::json,
    "connections" = '${connsJson}'::json,
    "versionId" = '${newVersionId}',
    "updatedAt" = NOW()
WHERE id = '${WORKFLOW_ID}';
`;

  await psql(sql);

  // 5. Verify
  const verify = execSync(
    `docker exec n8n-postgres psql -U n8n -d n8n -t -A -c "SELECT \\"versionId\\", \\"versionCounter\\", json_array_length(\\"nodes\\") FROM workflow_entity WHERE id = '${WORKFLOW_ID}';"`,
    { encoding: 'utf8' }
  ).trim();
  console.log('After UPDATE:', verify);

  const verifyNames = execSync(
    `docker exec n8n-postgres psql -U n8n -d n8n -t -A -c "SELECT jsonb_array_length(\\"nodes\\"::jsonb) FROM workflow_entity WHERE id = '${WORKFLOW_ID}';"`,
    { encoding: 'utf8' }
  ).trim();
  console.log('Node count:', verifyNames);
}

main().catch(err => {
  console.error('FAILED:', err.message);
  process.exit(1);
});