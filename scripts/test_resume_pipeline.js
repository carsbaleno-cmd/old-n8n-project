#!/usr/bin/env node
'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const root = path.resolve(__dirname, '..');
const workflow = JSON.parse(fs.readFileSync(path.join(root, 'workflows/v3_workflow.json'), 'utf8'));
const baseline = JSON.parse(fs.readFileSync(path.join(root, 'resumes/baseline_resume.json'), 'utf8'));
const template = fs.readFileSync(path.join(root, 'prompts/tailored_resume_template.html'), 'utf8');
const byName = new Map(workflow.nodes.map(node => [node.name, node]));

function code(name) {
  const node = byName.get(name);
  assert.ok(node, `missing workflow node: ${name}`);
  return node.parameters.jsCode;
}

async function runCode(name, input, options = {}) {
  const source = code(name);
  const wrapped = new Function(
    '$input', '$', '$getWorkflowStaticData', '$execution', '$env', 'fetch',
    `return (async () => { ${source}\n })();`
  );
  const readBaseline = { json: { data: baseline } };
  const lookup = nodeName => {
    if (nodeName === 'Read Baseline Resume') {
      return { all: () => [readBaseline], first: () => readBaseline };
    }
    throw new Error(`unexpected node lookup: ${nodeName}`);
  };
  return wrapped(
    { all: () => input },
    lookup,
    () => options.staticData || {},
    options.execution || { id: 'test-execution' },
    {},
    async () => { throw new Error('unexpected network request'); }
  );
}

function permutationsFor(source) {
  const range = length => Array.from({ length }, (_, index) => index);
  return {
    projectOrder: range(source.key_projects.length).reverse(),
    coreCompetencyOrder: range(source.core_competencies.length).reverse(),
    technicalSkillOrder: range(source.skills.technical.length).reverse(),
    softSkillOrder: range(source.skills.soft.length).reverse(),
    experienceBulletOrder: source.professional_experience.map(role => range(role.bullets.length).reverse())
  };
}

async function testNormalization() {
  const now = Date.now();
  const baseJob = {
    jobTitle: 'Technical Project Manager',
    company: 'Example Co',
    location: 'Toronto, ON',
    description: '<style>ignore this</style><p>Lead a software platform delivery using Jira and AWS.</p>',
    url: 'https://ca.indeed.com/viewjob?jk=job-1'
  };
  const inputs = [
    { json: { ...baseJob, id: 'job-1', postedDate: new Date(now - 3 * 3600000).toISOString() } },
    { json: { ...baseJob, id: 'job-2', postedDate: new Date(now - 13 * 3600000).toISOString() } },
    { json: { ...baseJob, id: 'job-3' } },
    { json: { ...baseJob, jobTitle: 'Project Manager', id: 'job-4', description: 'Coordinate a construction site and vendor schedules.', postedDate: new Date(now - 1 * 3600000).toISOString() } },
    { json: { ...baseJob, id: 'job-1', postedDate: new Date(now - 2 * 3600000).toISOString() } }
  ];
  const output = await runCode('Filter Normalise and Deduplicate', inputs);
  assert.equal(output[0].json.status, 'New');
  assert.equal(output[0].json.description.includes('ignore this'), false);
  assert.equal(output[1].json.rejectionReason, 'age_expired');
  assert.equal(output[2].json.rejectionReason, 'age_unknown');
  assert.equal(output[3].json.rejectionReason, 'industry_mismatch');
  assert.equal(output[4].json.rejectionReason, 'duplicate');
}

async function testBaselineScoring() {
  const goodDescription = 'Project Manager requires Jira, Agile, Scrum, AWS, stakeholder management, risk management, PMP, and enterprise integrations. '.repeat(2);
  const missingSkillsDescription = 'Project Manager requires Kubernetes, Terraform, Kafka, and Snowflake platform migration delivery. '.repeat(2);
  const output = await runCode('Calculate Local ATS Score', [
    { json: { jobTitle: 'Project Manager', description: goodDescription } },
    { json: { jobTitle: 'Project Manager', description: missingSkillsDescription } }
  ]);
  assert.ok(output[0].json.localATS > output[1].json.localATS);
  assert.equal(output[0].json.preScore, output[0].json.localATS);
  assert.ok(output[0].json.localATSSkills.includes('jira'));
  assert.ok(output[1].json.localATSMissingSkills.includes('kubernetes'));
}

async function testPromptAndParser() {
  const execution = { id: 'test-execution' };
  const staticData = {
    _jobStoreByExecution: {
      'test-execution': {
        createdAt: Date.now(),
        jobs: {
          '0': {
            jobTitle: 'Project <script>alert(1)</script> Manager',
            company: 'Example Co',
            location: 'Toronto',
            jobType: 'Full-time',
            source: 'Indeed',
            salary: 'Not specified',
            postedDate: '',
            hoursAgo: 3,
            postedLabel: '3 hours ago',
            jobURL: 'javascript:alert(1)',
            scrapedAt: new Date().toISOString(),
            localATS: 73,
            localATSSkills: 'jira, agile',
            localATSMissingSkills: 'kubernetes',
            description: 'Project Manager role requires Jira, Agile, and AWS.'
          }
        }
      }
    }
  };
  const promptOutput = await runCode('Build Resume Prompt', [{
    json: {
      ...staticData._jobStoreByExecution['test-execution'].jobs['0'],
      _storeIndex: 0,
      localATS: 73,
      description: 'Project Manager role requires Jira, Agile, and AWS.',
      baseResume: JSON.stringify(baseline)
    }
  }], { staticData, execution });
  const request = JSON.parse(promptOutput[0].json.deepseekBodyStr);
  assert.deepEqual(request.response_format, { type: 'json_object' });
  assert.equal(request.max_tokens, 1800);
  assert.match(request.messages[1].content, /Do not write, alter, summarize/);

  const ranking = {
    requestId: 'test-execution:0',
    ...permutationsFor(baseline)
  };
  const parsed = await runCode('Parse DeepSeek Response', [{
    json: { model: 'deepseek-chat', choices: [{ message: { content: JSON.stringify(ranking) } }] }
  }], { staticData, execution });
  const row = parsed[0].json;
  assert.equal(row.atsScore, 73);
  assert.equal(row.atsScoreBefore, 73);
  assert.equal(row.status, 'Resume Sent');
  assert.equal(row.contactEmail, baseline.personal_info.email);
  assert.equal(row.jobURL, '');
  assert.match(row.jobTitle, /&lt;script&gt;/);
  const resume = JSON.parse(row.tailoredResumeJSON);
  assert.deepEqual(Object.keys(resume), Object.keys(baseline));
  assert.deepEqual(resume.personal_info, baseline.personal_info);
  assert.deepEqual(resume.style_metadata, baseline.style_metadata);
  assert.deepEqual(resume.key_projects.map(project => project.name), baseline.key_projects.map(project => project.name).reverse());
  assert.deepEqual(resume.professional_experience.map(role => role.bullets.length), baseline.professional_experience.map(role => role.bullets.length));
}

async function testInvalidRankingRejected() {
  const execution = { id: 'test-execution' };
  const staticData = {
    _jobStoreByExecution: {
      'test-execution': {
        jobs: {
          '0': { requestId: 'test-execution:0', baseResume: JSON.stringify(baseline), localATS: 90, jobTitle: 'PM', company: 'Example' }
        }
      }
    }
  };
  const invalid = { requestId: 'test-execution:0', ...permutationsFor(baseline), projectOrder: Array(baseline.key_projects.length).fill(0) };
  const output = await runCode('Parse DeepSeek Response', [{
    json: { choices: [{ message: { content: JSON.stringify(invalid) } }] }
  }], { staticData, execution });
  assert.equal(output[0].json.status, 'ParseError');
}

async function testWorkflowConfiguration() {
  assert.equal(byName.has('Apify Indeed Run'), false);
  assert.equal(byName.get('Indeed RSS Feed').disabled, false);
  assert.equal(workflow.connections['Run an Actor and get dataset'].main[0][0].node, 'Resolve Apify Indeed Items');
  for (const name of ['Filter ATS Primary', 'Filter ATS Fallback']) {
    const condition = byName.get(name).parameters.conditions.conditions[0];
    assert.equal(condition.rightValue, 70);
  }
  assert.match(template, /\{\{ \$json\.contactEmail \}\}/);
  assert.doesNotMatch(template, /cars\\.baleno|carbaleno|123-123-1234/);
}

(async () => {
  await testNormalization();
  await testBaselineScoring();
  await testPromptAndParser();
  await testInvalidRankingRejected();
  await testWorkflowConfiguration();
  console.log('Resume pipeline tests passed.');
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
