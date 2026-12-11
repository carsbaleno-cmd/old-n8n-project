const { execSync } = require('child_process');
const fs = require('fs');

async function main() {
  const wf = JSON.parse(fs.readFileSync('/Users/hitin/AI-Automation-Lab/workflows/v3_workflow.json', 'utf8'));
  const checkNode = wf.nodes.find(n => n.name === 'Check New Jobs Only');
  const jsCode = checkNode.parameters.jsCode;

  const rowsOut = execSync(
    "docker exec n8n-postgres psql -U n8n -d n8n -t -A -c \"SELECT jsonb_agg(jsonb_build_object('job_url',job_url,'fingerprint_hash',fingerprint_hash,'status',status)) FROM job_tracker;\"",
    { encoding: 'utf8' }
  ).trim();
  const pgRows = JSON.parse(rowsOut).map(j => ({ json: j }));
  console.log('Existing rows loaded:', pgRows.length);

  const row0 = pgRows[0].json;
  const items = [
    { json: { jobURL: row0.job_url, fingerprint_hash: row0.fingerprint_hash, jobTitle: 'Dup by URL', company: 'A', status: 'New' } },
    { json: { jobURL: 'https://new.example.com/1', fingerprint_hash: row0.fingerprint_hash, jobTitle: 'Dup by fp', company: 'X', status: 'New' } },
    { json: { jobURL: 'https://new.example.com/2', fingerprint_hash: 'a'.repeat(64), jobTitle: 'Brand New', company: 'Y', status: 'New' } },
    { json: { jobURL: 'https://new.example.com/3', fingerprint_hash: 'a'.repeat(64), jobTitle: 'Brand New 2', company: 'Z', status: 'New' } },
    { json: { jobURL: '', fingerprint_hash: 'b'.repeat(64), jobTitle: 'No Url Job', company: 'W', status: 'New' } },
  ];

  const staticData = {};
  const sandbox = new Function('$input', '$', '$getWorkflowStaticData', `
    return (async () => {
      ${jsCode}
    })()
  `);

  const result = await sandbox(
    { all: () => items },
    (name) => ({ all: () => (name === 'Postgres Get Existing' ? pgRows : []) }),
    () => staticData
  );

  console.log('--- Check New Jobs Only result ---');
  console.log('static stats:', JSON.stringify(staticData._checkNewStats));
  console.log('output items:', result.length);
  for (const it of result) console.log('  ->', it.json.jobTitle, '| _emptyRunner:', it.json._emptyRunner);
  const passedTitles = result.map(i => i.json.jobTitle);
  const ok = result.length === 2 && passedTitles.includes('Brand New') && passedTitles.includes('No Url Job') &&
    !passedTitles.includes('Dup by URL') && !passedTitles.includes('Dup by fp') && !passedTitles.includes('Brand New 2') &&
    staticData._checkNewStats.skippedFingerprint >= 2;
  console.log('DEDUP GATE VALIDATION:', ok ? 'PASS' : 'FAIL');

  const emptyItems = [
    { json: { jobURL: row0.job_url, fingerprint_hash: row0.fingerprint_hash, jobTitle: 'dup1', company: 'A', status: 'New' } },
    { json: { jobURL: (pgRows[1] || row0).json.job_url, fingerprint_hash: (pgRows[1] || row0).json.fingerprint_hash, jobTitle: 'dup2', company: 'B', status: 'New' } },
  ];
  const emptyResult = await sandbox(
    { all: () => emptyItems },
    (name) => ({ all: () => (name === 'Postgres Get Existing' ? pgRows : []) }),
    () => ({})
  );
  console.log('--- 0-new-jobs sentinel test ---');
  console.log('output items:', emptyResult.length, '| _emptyRunner:', emptyResult[0] && emptyResult[0].json._emptyRunner);
  console.log('EMPTY RUNNER:', emptyResult.length === 1 && emptyResult[0].json._emptyRunner === true ? 'PASS' : 'FAIL');
}

main().catch(e => { console.error('ERROR:', e.message); process.exit(1); });
