const { execSync } = require('child_process');
const crypto = require('crypto');

function normalize(s) {
  if (!s) return '';
  let v = String(s).toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim();
  let prev;
  do {
    prev = v;
    v = v.replace(/(^| )(inc|llc|ltd|corp|co|limited|corporation|incorporated)( |$)/g, ' ')
         .replace(/(^| )(sr|jr|senior|junior|principal|lead|staff)( |$)/g, ' ')
         .replace(/ +/g, ' ').trim();
  } while (v !== prev);
  return v.replace(/^the /, '').trim();
}

function jsFingerprint(title, company, location) {
  const t = normalize(title);
  const c = normalize(company);
  let l = normalize(location);
  if (!l) l = 'unknown';
  return crypto.createHash('sha256').update(t + '|' + c + '|' + l).digest('hex');
}

const rows = JSON.parse(execSync(
  "docker exec n8n-postgres psql -U n8n -d n8n -t -A -c \"SELECT jsonb_agg(jsonb_build_object('job_title',job_title,'company',company,'location',location,'fingerprint_hash',fingerprint_hash)) FROM job_tracker;\"",
  { encoding: 'utf8' }
).trim());

let pass = 0, fail = 0;
const failures = [];
for (const r of rows) {
  const js = jsFingerprint(r.job_title, r.company, r.location);
  if (js === r.fingerprint_hash) pass++;
  else { fail++; if (failures.length < 5) failures.push({ title: r.job_title, company: r.company, db: r.fingerprint_hash, js }); }
}
console.log('Fingerprint consistency: ' + pass + ' match, ' + fail + ' mismatch (of ' + rows.length + ')');
for (const f of failures) console.log('  MISMATCH:', f.title, '@', f.company, '\n    db:', f.db, '\n    js:', f.js);
console.log('FINGERPRINT CONSISTENCY:', fail === 0 ? 'PASS' : 'FAIL');
process.exit(fail === 0 ? 0 : 1);
