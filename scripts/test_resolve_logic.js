#!/usr/bin/env node
/**
 * Unit-test the Resolve Apify Items Code node logic with mock data.
 *
 * Tests:
 * 1. Pass-through: input is already an array of job items → passthrough unchanged.
 * 2. Run-stub single: response contains defaultDatasetId → resolves via mock fetch.
 * 3. Run-stub array: response is an array of run stubs → resolves each.
 * 4. Wrapper object: {data: [...]} → unwraps.
 * 5. No datasetId → returns [] gracefully.
 */

function makeResolveNode(inputItems, mockFetchImpl) {
  // Simulates the n8n Code node sandbox environment
  const env = { APIFY_API_TOKEN: 'test-token' };
  const fetchOverride = mockFetchImpl;

  const jsCode = `
const token=$env.APIFY_API_TOKEN;
const input=$input.all();
const out=[];
async function sleep(ms){return new Promise(r=>setTimeout(r,ms));}
async function pollRun(runId){try{const res=await fetch('https://api.apify.com/v2/actor-runs/'+runId+'?token='+token);if(!res.ok)return null;const j=await res.json();return j.data||j;}catch(e){return null;}}
async function fetchItems(datasetId){try{const res=await fetch('https://api.apify.com/v2/datasets/'+datasetId+'/items?token='+token);if(!res.ok)return null;return await res.json();}catch(e){return null;}}
async function resolveStub(stub){const runId=stub.id||stub.runId;const datasetId=stub.defaultDatasetId||stub.datasetId;if(!datasetId)return [];try{const deadline=Date.now()+90000;let status=String(stub.status||'RUNNING').toUpperCase();if(runId){while(['RUNNING','READY','PENDING'].includes(status)&&Date.now()<deadline){await sleep(10000);const polled=await pollRun(runId);if(!polled)break;status=String(polled.status||'RUNNING').toUpperCase();}}if(status==='SUCCEEDED'||!runId){const items=await fetchItems(datasetId);if(Array.isArray(items))return items;if(items&&items.data&&Array.isArray(items.data))return items.data;}return [];}catch(e){return [];}}
for(const item of input){const d=item.json;if(Array.isArray(d)){if(d.length>0&&d[0]&&typeof d[0]==='object'&&!d[0].defaultDatasetId){for(const job of d)out.push({json:job});}else{for(const stub of d){if(stub&&(stub.defaultDatasetId||stub.datasetId)){const jobs=await resolveStub(stub);for(const job of jobs)out.push({json:job});}else{out.push({json:stub});}}}continue;}if(d&&(d.defaultDatasetId||d.datasetId)){const jobs=await resolveStub(d);for(const job of jobs)out.push({json:job});continue;}if(d&&d.data&&Array.isArray(d.data)){for(const job of d.data)out.push({json:job});continue;}out.push({json:d});}
return out;
`;

  // Minimal sandbox shims — wrap the n8n script in an async wrapper
  // since n8n Code nodes execute in an async context (top-level await allowed)
  const fetchMock = fetchOverride || (async () => { throw new Error('unexpected fetch'); });
  const asyncFn = new Function('$env', '$input', 'fetch', 'sleep', `
    return (async () => {
      ${jsCode}
    })()
  `);
  return asyncFn(env, { all: () => inputItems }, fetchMock, ms => new Promise(r => setTimeout(r, ms)));
}

async function run() {
  let pass = 0, fail = 0;

  // Test 1: array pass-through
  try {
    const items = [{ json: { jobTitle: 'Project Manager', company: 'Acme', location: 'Toronto' } }];
    const out = await makeResolveNode(items);
    if (out.length === 1 && out[0].json.jobTitle === 'Project Manager') {
      console.log('PASS Test 1: array passthrough'); pass++;
    } else { console.log('FAIL Test 1:', JSON.stringify(out)); fail++; }
  } catch (e) { console.log('FAIL Test 1 (exception):', e.message); fail++; }

  // Test 2: run-stub single → poll SUCCEEDED → fetch items
  try {
    const stub = { id: 'run_123', status: 'RUNNING', defaultDatasetId: 'ds_abc' };
    const items = [{ json: stub }];
    const fetchImpl = async (url) => {
      if (url.includes('/actor-runs/run_123')) {
        return { ok: true, json: async () => ({ data: { status: 'SUCCEEDED' } }) };
      }
      if (url.includes('/datasets/ds_abc/items')) {
        return { ok: true, json: async () => ([{ jobTitle: 'Scrum Master', company: 'Beta', location: 'Mississauga' }]) };
      }
      throw new Error('Unexpected URL: ' + url);
    };
    const out = await makeResolveNode(items, fetchImpl);
    if (out.length === 1 && out[0].json.jobTitle === 'Scrum Master' && out[0].json.company === 'Beta') {
      console.log('PASS Test 2: run-stub resolves to items'); pass++;
    } else { console.log('FAIL Test 2:', JSON.stringify(out)); fail++; }
  } catch (e) { console.log('FAIL Test 2 (exception):', e.message); fail++; }

  // Test 3: array of run stubs
  try {
    const stubs = [{ id: 'run_1', status: 'SUCCEEDED', defaultDatasetId: 'ds_1' },
                   { id: 'run_2', status: 'SUCCEEDED', defaultDatasetId: 'ds_2' }];
    const items = [{ json: stubs }];
    const fetchImpl = async (url) => {
      if (url.includes('/datasets/ds_1/items')) return { ok: true, json: async () => ([{ jobTitle: 'Job A' }]) };
      if (url.includes('/datasets/ds_2/items')) return { ok: true, json: async () => ([{ jobTitle: 'Job B' }]) };
      if (url.includes('/actor-runs/run_1')) return { ok: true, json: async () => ({ data: { status: 'SUCCEEDED' } }) };
      if (url.includes('/actor-runs/run_2')) return { ok: true, json: async () => ({ data: { status: 'SUCCEEDED' } }) };
      throw new Error('Unexpected URL: ' + url);
    };
    const out = await makeResolveNode(items, fetchImpl);
    if (out.length === 2 && out[0].json.jobTitle === 'Job A' && out[1].json.jobTitle === 'Job B') {
      console.log('PASS Test 3: array of run stubs'); pass++;
    } else { console.log('FAIL Test 3:', JSON.stringify(out)); fail++; }
  } catch (e) { console.log('FAIL Test 3 (exception):', e.message); fail++; }

  // Test 4: wrapper {data: [...]}
  try {
    const items = [{ json: { data: [{ jobTitle: 'Delivery Manager', company: 'Gamma' }] } }];
    const out = await makeResolveNode(items);
    if (out.length === 1 && out[0].json.jobTitle === 'Delivery Manager') {
      console.log('PASS Test 4: wrapper data unwrap'); pass++;
    } else { console.log('FAIL Test 4:', JSON.stringify(out)); fail++; }
  } catch (e) { console.log('FAIL Test 4 (exception):', e.message); fail++; }

  // Test 5: run-stub with no datasetId → graceful []
  try {
    const stub = { id: 'run_999', status: 'FAILED', defaultDatasetId: 'ds_missing' };
    const items = [{ json: stub }];
    const fetchImpl = async () => ({ ok: false, json: async () => null });
    const out = await makeResolveNode(items, fetchImpl);
    if (out.length === 0) {
      console.log('PASS Test 5: graceful empty on missing dataset'); pass++;
    } else { console.log('FAIL Test 5:', JSON.stringify(out)); fail++; }
  } catch (e) { console.log('FAIL Test 5 (exception):', e.message); fail++; }

  console.log(`\n${pass} passed, ${fail} failed`);
  process.exit(fail === 0 ? 0 : 1);
}

run();