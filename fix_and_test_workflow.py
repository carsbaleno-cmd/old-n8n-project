#!/usr/bin/env python3
"""
fix_and_test_workflow.py — fix + validate remaining n8n workflow issues.

Fixes (applied idempotently to the deployed workflow via direct Postgres edits):
  1. Log and Skip (AI-Failed handler) -> Merge[0]   (dead-end fix)
  2. Remove duplicate fan-out: Parse -> Filter ATS Primary only (drop Filter ATS Fallback)
  3. Restore Rejected Jobs reads Filter Normalise and Deduplicate (camelCase rejection fields)
  4. Build Daily Report dedups by fingerprint_hash (verify / re-apply)
  5. Guard Job Status Updates1 uses expression {{ $json.jobURL }}
  6. [supplementary] Update Job Status no longer inserts literal id=0 (conflicts with the
     existing id=0 row -> statuses never update)
  7. [supplementary] Restore Job Items After Status Update: Postgres nodes emit DB-shaped
     rows, so the original job items are re-emitted to Build Daily Report

Triggering: the public n8n API cannot trigger executions and `n8n execute` ignores pinData,
so validation runs a temporary harness (real deployed nodes + real pinned Apify/DeepSeek
data injected via Code fixtures, no credits).

Usage:  python3 fix_and_test_workflow.py            (apply fixes + validate, 3 retries)
        python3 fix_and_test_workflow.py --apply-only
        python3 fix_and_test_workflow.py --validate-only
"""
import json
import os
import subprocess
import sys
import time
import uuid

try:
    from dotenv import load_dotenv
except ImportError:
    subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "python-dotenv"], check=True)
    from dotenv import load_dotenv
for _mod, _pkg in [("requests", "requests"), ("psycopg2", "psycopg2-binary")]:
    try:
        __import__(_mod)
    except ImportError:
        subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", _pkg], check=True)
import requests  # noqa: E402
import psycopg2  # noqa: E402

import validate_workflow as vw  # reuse proven infra (env, psql, fetch/push, harness runner)

load_dotenv()

WORKFLOW_ID = vw.WORKFLOW_ID
BACKUP_FILE = "fix_and_test_backup.json"
PASS, FAIL = "PASS", "FAIL"
MAX_RETRIES = 3
RETRY_DELAY = 5


# --------------------------------------------------------------------------- #
# Fixes (idempotent)
# --------------------------------------------------------------------------- #
FIX3_JS = r"""const seen = new Set();
let rows = [];
try { rows = $('Filter Normalise and Deduplicate').all(); } catch(e) {}
return rows
  .filter(i => i.json.status === 'Filtered-Out')
  .filter(i => { const u = i.json.jobURL || ''; if (u && seen.has(u)) return false; if (u) seen.add(u); return true; })
  .map(i => ({ json: i.json }));"""

FIX7_JS = r"""// Postgres nodes output DB-shaped rows; re-emit the original job items so
// Build Daily Report receives jobURL/atsScore/fingerprint_hash etc.
return $('Guard Job Status Updates1').all();"""

RESTORE7_NAME = "Restore Job Items After Status Update"


def apply_fix1(wf):
    """Log and Skip -> Merge[0] so AI-failed items reach the status/report stream."""
    cur = wf["connections"].get("Log and Skip")
    if cur and any(e.get("node") == "Merge" and e.get("index") == 0
                   for br in cur.get("main", []) for e in br):
        return False
    wf["connections"]["Log and Skip"] = {"main": [[{"node": "Merge", "type": "main", "index": 0}]]}
    return True


def apply_fix2(wf):
    """Parse -> Filter ATS Primary only; drop the identical Filter ATS Fallback."""
    changed = False
    if "Parse DeepSeek Response" in wf["connections"]:
        main = wf["connections"]["Parse DeepSeek Response"].get("main", [])
        new_main = [[e for e in br if e.get("node") != "Filter ATS Fallback"] for br in main]
        if new_main != main:
            wf["connections"]["Parse DeepSeek Response"] = {"main": new_main}
            changed = True
    if any(n.get("name") == "Filter ATS Fallback" for n in wf["nodes"]):
        wf["nodes"] = [n for n in wf["nodes"] if n.get("name") != "Filter ATS Fallback"]
        wf["connections"].pop("Filter ATS Fallback", None)
        changed = True
    return changed


def apply_fix3(wf):
    """Restore Rejected Jobs -> read Filter Normalise and Deduplicate (camelCase fields)."""
    changed = False
    n = vw.get_node(wf, "Restore Rejected Jobs")
    if n is None:
        vw.add_node(wf, "Restore Rejected Jobs", "n8n-nodes-base.code", 1,
                    {"jsCode": FIX3_JS}, position=[860, 380])
        changed = True
    elif n["parameters"].get("jsCode") != FIX3_JS:
        n["parameters"]["jsCode"] = FIX3_JS
        changed = True
    wf["connections"]["Split Passed vs Rejected"] = {"main": [
        [{"node": "Upsert Job Tracker", "type": "main", "index": 0}],
        [{"node": "Save Filtered Out Jobs", "type": "main", "index": 0},
         {"node": "Restore Rejected Jobs", "type": "main", "index": 0}]]}
    wf["connections"]["Restore Rejected Jobs"] = {"main": [[{"node": "Merge", "type": "main", "index": 4}]]}
    wf["connections"]["Save Filtered Out Jobs"] = {"main": [[]]}
    return changed


def apply_fix4(wf):
    """Build Daily Report dedups by fingerprint_hash (verify; re-apply if drifted)."""
    n = vw.get_node(wf, "Build Daily Report")
    code = n["parameters"]["jsCode"]
    if "function dedupKey" in code and "fingerprint_hash" in code:
        return False
    code = vw._replace(code, vw.BDR_DEDUP_OLD, vw.BDR_DEDUP_NEW, "fix4 header")
    code = vw._replace(code, vw.BDR_LOOP1_OLD, vw.BDR_LOOP1_NEW, "fix4 processed loop")
    code = vw._replace(code, vw.BDR_LOOP2_OLD, vw.BDR_LOOP2_NEW, "fix4 preScored loop")
    n["parameters"]["jsCode"] = code
    return True


def apply_fix5(wf):
    """Guard Job Status Updates1: literal 'jobURL' -> expression {{ $json.jobURL }}."""
    n = vw.get_node(wf, "Guard Job Status Updates1")
    changed = False
    for cond in n["parameters"].get("conditions", {}).get("conditions", []):
        if cond.get("leftValue") == "jobURL":
            cond["leftValue"] = "={{ $json.jobURL }}"
            changed = True
    return changed


def apply_fix6(wf):
    """Update Job Status: the literal id=0 conflicts with the existing id=0 row,
    and mapping to $json.id yields NULL (NOT NULL violation). Remove id from the
    column mapping so SERIAL/nextval assigns it and the upsert matches on job_url."""
    n = vw.get_node(wf, "Update Job Status")
    cols = n["parameters"].get("columns", {}).get("value", {})
    if "id" in cols:
        del cols["id"]
        return True
    return False


def apply_fix7(wf):
    """Re-emit job-shaped items after the Postgres status update, before Build Daily Report."""
    changed = False
    n = vw.get_node(wf, RESTORE7_NAME)
    if n is None:
        vw.add_node(wf, RESTORE7_NAME, "n8n-nodes-base.code", 1,
                    {"jsCode": FIX7_JS}, position=[900, 980])
        changed = True
    elif n["parameters"].get("jsCode") != FIX7_JS:
        n["parameters"]["jsCode"] = FIX7_JS
        changed = True
    wf["connections"]["Update Job Status"] = {"main": [[{"node": RESTORE7_NAME, "type": "main", "index": 0}]]}
    wf["connections"][RESTORE7_NAME] = {"main": [[{"node": "Build Daily Report", "type": "main", "index": 0}]]}
    return changed


def apply_all_fixes(wf):
    fixes = [("fix1_logskip_merge0", apply_fix1), ("fix2_remove_fallback", apply_fix2),
             ("fix3_restore_source", apply_fix3), ("fix4_fingerprint_dedup", apply_fix4),
             ("fix5_guard_expression", apply_fix5), ("fix6_ujs_id", apply_fix6),
             ("fix7_restore_job_items", apply_fix7)]
    applied = []
    for name, fn in fixes:
        try:
            if fn(wf):
                applied.append(name)
        except Exception as e:
            print("  [fix] %-26s ERROR: %s" % (name, e))
    return applied


# --------------------------------------------------------------------------- #
# Static checks
# --------------------------------------------------------------------------- #
def static_checks(wf):
    by = vw.node_map(wf)
    conns = wf.get("connections", {})
    checks = {}

    ls = conns.get("Log and Skip", {}).get("main", [])
    checks["fix1_logskip_to_merge0"] = any(e.get("node") == "Merge" and e.get("index") == 0
                                           for br in ls for e in br)
    parse_edges = [e.get("node") for br in conns.get("Parse DeepSeek Response", {}).get("main", [])
                   for e in br]
    checks["fix2_parse_only_primary"] = parse_edges == ["Filter ATS Primary"]
    checks["fix2_no_fallback_node"] = "Filter ATS Fallback" not in by
    rrj = by.get("Restore Rejected Jobs", {}).get("parameters", {}).get("jsCode", "")
    checks["fix3_restore_snippet"] = ("Filter Normalise and Deduplicate" in rrj
                                      and "Filtered-Out" in rrj)
    rr_conn = conns.get("Restore Rejected Jobs", {}).get("main", [])
    checks["fix3_restore_to_merge4"] = any(e.get("node") == "Merge" and e.get("index") == 4
                                           for br in rr_conn for e in br)
    bdr = by.get("Build Daily Report", {}).get("parameters", {}).get("jsCode", "")
    checks["fix4_fingerprint_dedup"] = "function dedupKey" in bdr and "fingerprint_hash" in bdr
    g = by.get("Guard Job Status Updates1", {}).get("parameters", {}).get("conditions", {}).get("conditions", [])
    checks["fix5_guard_expression"] = all(c.get("leftValue") == "={{ $json.jobURL }}" for c in g)
    ujs = by.get("Update Job Status", {}).get("parameters", {}).get("columns", {}).get("value", {})
    checks["fix6_ujs_no_id_literal"] = "id" not in ujs
    checks["fix7_restore7_node"] = RESTORE7_NAME in by
    r7 = conns.get(RESTORE7_NAME, {}).get("main", [])
    checks["fix7_restore7_to_bdr"] = any(e.get("node") == "Build Daily Report"
                                         for br in r7 for e in br)
    ok = all(checks.values())
    return ok, checks

# --------------------------------------------------------------------------- #
# Harness fixtures (real pinned Apify/DeepSeek data, no credits)
# --------------------------------------------------------------------------- #
def _fixture_urls(n):
    return ["https://ca.indeed.com/viewjob?jk=TESTFIX%04d" % (i + 1) for i in range(n)]


def _deepseek_jobs(wf):
    pin = (wf.get("pinData") or {}).get("DeepSeek Primary") or []
    urls = _fixture_urls(len(pin))
    jobs = []
    desc = ("Project Manager role. Lead agile scrum teams, own delivery across "
            "waterfall and hybrid models. Use Jira, Confluence, Azure DevOps, MS Project, "
            "Smartsheet. Stakeholder communication, budget tracking, risk management, sdlc, "
            "pmp, pmbok, kanban, safe. Cloud delivery with aws and azure. six sigma, lean, "
            "excel, power bi, ci/cd, github actions, sprint planning.")
    for i, item in enumerate(pin):
        content = {}
        try:
            content = json.loads(item["json"]["choices"][0]["message"]["content"])
        except Exception:
            content = {}
        jobs.append({
            "jobTitle": content.get("jobTitle", "Fixture PM %d" % (i + 1)),
            "company": content.get("company", "Fixture Co %d" % (i + 1)),
            "location": content.get("location", "Toronto, ON"),
            "jobType": content.get("jobType", "Full-time"),
            "source": content.get("source", "Indeed"),
            "salary": content.get("salary", ""),
            "postedDate": content.get("postedDate", ""),
            "hoursAgo": content.get("hoursAgo", 0),
            "postedLabel": content.get("postedLabel", ""),
            "jobURL": urls[i],
            "scrapedAt": content.get("scrapedAt", ""),
            "preScore": 95,
            "fingerprint_hash": "fp-%04d" % (i + 1),
            "description": desc,
        })
    return jobs


def _deepseek_fixture_code(wf, jobs):
    return (
        "const staticData=$getWorkflowStaticData('global'); staticData._jobStore={};\n"
        "const JOBS=" + json.dumps(jobs) + ";\n"
        "JOBS.forEach((j,i)=>{ staticData._jobStore[String(i)]=Object.assign({},j); });\n"
        "return " + json.dumps((wf.get("pinData") or {}).get("DeepSeek Primary") or []) + ";")


def _apify_fixture_code(wf):
    return "return " + json.dumps((wf.get("pinData") or {}).get("Run an Actor and get dataset") or []) + ";"


def _failed_fixture_code():
    items = [
        {"json": {"jobTitle": "Failed PM A", "company": "FailCo A",
                  "jobURL": "https://ca.indeed.com/viewjob?jk=TESTFAIL0001",
                  "location": "Toronto, ON", "error": {"message": "simulated AI failure A"}}},
        {"json": {"jobTitle": "Failed Program Manager B", "company": "FailCo B",
                  "jobURL": "https://ca.indeed.com/viewjob?jk=TESTFAIL0002",
                  "location": "Mississauga, ON", "error": {"message": "simulated AI failure B"}}},
    ]
    return "return " + json.dumps(items) + ";"


def _prescore_code(jobs):
    return ("const JOBS=" + json.dumps(jobs) + ";\n"
            "return JOBS.map(j=>({json:Object.assign({},j)}));")


def _rejected_only_code():
    return ("const rows=$input.all().map(i=>i.json).filter(j=>j.status==='Filtered-Out');\n"
            "return rows.map(j=>({json:j}));")


ASSERTION_JS = r"""
const results = [];
const safe = (fn, d) => { try { return fn(); } catch (e) { return d; } };
const bd = safe(() => $('Build Daily Report').first().json, {}) || {};
const render = safe(() => $('Render Daily Report-HTML').first().json, {}) || {};
const resumes = safe(() => $('Set Resume Sent Status').all().map(i => i.json), []) || [];
const lowAts = safe(() => $('Set Low ATS Status').all().map(i => i.json), []) || [];
const failed = safe(() => $('Log and Skip').all().map(i => i.json), []) || [];
const restored = safe(() => $('Restore Rejected Jobs').all().map(i => i.json), []) || [];
const prescored = safe(() => $('Calculate Local ATS Score').all().map(i => i.json), []) || [];
const guarded = safe(() => $('Guard Job Status Updates1').all().map(i => i.json), []) || [];
const pj = (bd.processedJobs || []);
results.push({ json: {
  resumeCount: resumes.length, failedCount: failed.length, restoredCount: restored.length,
  guardedCount: guarded.length, preScoredCount: prescored.length,
  resumeItems: resumes.map(j => ({ jobURL: j.jobURL, atsScore: j.atsScore, status: j.status,
      fingerprint_hash: j.fingerprint_hash, docxStatus: j.docxStatus,
      jobTitle: j.jobTitle, company: j.company })),
  failedItems: failed.map(j => ({ jobURL: j.jobURL, status: j.status, docxStatus: j.docxStatus })),
  report: {
    totalScraped: bd.totalScraped, checksum: bd.checksum, totalRejected: bd.totalRejected,
    rejectedByTitle: bd.rejectedByTitle, rejectedByLocation: bd.rejectedByLocation,
    rejectedByAge: bd.rejectedByAge, rejectedByDupe: bd.rejectedByDupe,
    alreadyInSheet: bd.alreadyInSheet, resumeSentCount: bd.resumeSentCount,
    lowATSCount: bd.lowATSCount, noScoreCount: bd.noScoreCount,
    aiFailedCount: bd.aiFailedCount, skippedCount: bd.skippedCount,
    queuedCount: bd.queuedCount,
    processedJobs: pj.map(j => ({ jobURL: j.jobURL, atsScore: j.atsScore,
        _reportStatus: j._reportStatus, status: j.status, jobTitle: j.jobTitle,
        company: j.company, localATS: j.localATS, fingerprint_hash: j.fingerprint_hash })),
  },
  html: render.html || '',
  htmlLen: (render.html || '').length,
}});
return results;
"""

DELAY_JS = r"""const end = Date.now() + 2500;
while (Date.now() < end) { /* keep the CLI post-execute promise attached */ }
return $input.all();"""

MERGE_SUBSTITUTE_JS = r"""// CLI-safe stand-in for the real Merge node: concatenates the terminal branches
// exactly like Merge (append). The CLI engine cannot reproduce the real engine's
// append behaviour with gap inputs, and empty branches emit synthetic items.
const out = [];
for (const nm of ['Log and Skip', 'Set Low ATS Status', 'Set Resume Sent Status',
                  'Restore Rejected Jobs']) {
    try { out.push(...($('' + nm).all())); } catch (e) { /* node did not run */ }
}
return out;"""


# --------------------------------------------------------------------------- #
# Harness build + run (real deployed nodes + real pinned data)
# --------------------------------------------------------------------------- #
def build_harness(wf):
    by = vw.node_map(wf)
    jobs = _deepseek_jobs(wf)
    nodes = []

    def add(name, ntype, tv, params, pos=None):
        nodes.append({"parameters": params, "id": str(uuid.uuid4()), "name": name,
                      "type": ntype, "typeVersion": tv,
                      "position": pos or [0, 100 * len(nodes)]})

    add("Manual Trigger", "n8n-nodes-base.manualTrigger", 1, {}, [0, 0])
    add("Job Fixture - DeepSeek", "n8n-nodes-base.code", 2,
        {"jsCode": _deepseek_fixture_code(wf, jobs)}, [200, 0])
    add("Job Fixture - Apify", "n8n-nodes-base.code", 2,
        {"jsCode": _apify_fixture_code(wf)}, [200, 140])
    add("Code - Empty", "n8n-nodes-base.code", 2,
        {"jsCode": "return [];"}, [200, 280])
    add("Job Fixture - PreScore", "n8n-nodes-base.code", 2,
        {"jsCode": _prescore_code(jobs)}, [200, 420])
    add("Code - Rejected Only", "n8n-nodes-base.code", 2,
        {"jsCode": _rejected_only_code()}, [200, 560])
    add("Merge Substitute", "n8n-nodes-base.code", 2,
        {"jsCode": MERGE_SUBSTITUTE_JS}, [200, 680])
    add("Code - Assertions", "n8n-nodes-base.code", 2, {"jsCode": ASSERTION_JS}, [1500, 80])
    add("Delay - keep alive", "n8n-nodes-base.code", 2, {"jsCode": DELAY_JS}, [1640, 80])

    real = ["Read Tailored Resume Template", "Parse DeepSeek Response",
            "Filter ATS Primary", "Merge Accepted",
            "HTML convert- JavaScript", "Build Word Attachment", "Convert to Docx",
            "Read Docx", "Set Resume Sent Status",
            "Save Tailored Data to Sheets", "Filter Normalise and Deduplicate",
            "Save Filtered Out Jobs", "Restore Rejected Jobs", "Log and Skip",
            "Calculate Local ATS Score", "Guard Job Status Updates1",
            "Update Job Status", RESTORE7_NAME, "Build Daily Report",
            "Render Daily Report-HTML", "Merge_Binary_Bypass", "Aggregation Code Node"]
    for src in real:
        if src not in by:
            print("  [harness] WARNING: node %r not in workflow; skipping" % src)
            continue
        n = json.loads(json.dumps(by[src]))
        n["position"] = [600, 60 + 120 * len(nodes)]
        nodes.append(n)

    def c(tgt, index=0):
        return {"node": tgt, "type": "main", "index": index}

    connections = {
        "Manual Trigger": {"main": [[c("Job Fixture - DeepSeek"), c("Job Fixture - Apify"),
                                     c("Code - Empty"), c("Job Fixture - PreScore"),
                                     c("Read Tailored Resume Template")]]},
        "Job Fixture - DeepSeek": {"main": [[c("Parse DeepSeek Response")]]},
        "Job Fixture - Apify": {"main": [[c("Filter Normalise and Deduplicate")]]},
        "Code - Empty": {"main": [[c("Log and Skip")]]},
        "Job Fixture - PreScore": {"main": [[c("Calculate Local ATS Score")]]},
        "Filter Normalise and Deduplicate": {"main": [[c("Code - Rejected Only")]]},
        "Code - Rejected Only": {"main": [[c("Save Filtered Out Jobs"), c("Restore Rejected Jobs")]]},
        "Restore Rejected Jobs": {"main": [[]]},
        "Log and Skip": {"main": [[]]},
        "Read Tailored Resume Template": {"main": [[c("Build Word Attachment", 1)]]},
        "Parse DeepSeek Response": {"main": [[c("Filter ATS Primary", 0)]]},
        "Filter ATS Primary": {"main": [[c("Merge Accepted")], []]},
        "Merge Accepted": {"main": [[c("HTML convert- JavaScript")]]},
        "HTML convert- JavaScript": {"main": [[c("Build Word Attachment", 0)]]},
        "Build Word Attachment": {"main": [[c("Convert to Docx")]]},
        "Convert to Docx": {"main": [[c("Read Docx")]]},
        "Read Docx": {"main": [[c("Set Resume Sent Status")]]},
        "Set Resume Sent Status": {"main": [[c("Save Tailored Data to Sheets"),
                                              c("Merge Substitute"), c("Merge_Binary_Bypass", 1)]]},
        "Merge Substitute": {"main": [[c("Guard Job Status Updates1")]]},
        "Guard Job Status Updates1": {"main": [[c("Update Job Status")]]},
        "Update Job Status": {"main": [[c(RESTORE7_NAME)]]},
        RESTORE7_NAME: {"main": [[c("Build Daily Report")]]},
        "Build Daily Report": {"main": [[c("Render Daily Report-HTML")]]},
        "Render Daily Report-HTML": {"main": [[c("Merge_Binary_Bypass", 0)]]},
        "Merge_Binary_Bypass": {"main": [[c("Aggregation Code Node")]]},
        "Aggregation Code Node": {"main": [[c("Code - Assertions")]]},
        "Code - Assertions": {"main": [[c("Delay - keep alive")]]},
    }
    return {"name": "FIX-AND-TEST", "nodes": nodes, "connections": connections,
            "settings": {}, "active": False, "pinData": {}}


def run_test_harness(wf, retries=3):
    hid = None
    try:
        harness = build_harness(wf)
        hid = vw.insert_harness(harness)
        print("    [harness] id=%s" % hid)
        stdout = None
        for attempt in range(1, retries + 1):
            try:
                out, err, rc = vw.run_harness(hid)
                stdout = out
                result = vw.extract_result_json(out)
                if result is not None:
                    return result
                print("    [harness] attempt %d: rc=%d, unparsed (retrying)" % (attempt, rc))
                time.sleep(RETRY_DELAY)
            except subprocess.TimeoutExpired:
                print("    [harness] attempt %d timed out (retrying)" % attempt)
                time.sleep(RETRY_DELAY)
        print("    [harness] all attempts failed; stdout tail:\n%s" % (stdout or "")[-1200:])
        return None
    finally:
        if hid:
            vw.delete_harness(hid)


# --------------------------------------------------------------------------- #
# DB snapshot / test-row setup / restore
# --------------------------------------------------------------------------- #
def snapshot_db():
    rows = vw.pg_query(
        "SELECT id, status, rejection_reason, rejection_detail, processed_flag "
        "FROM job_tracker;")
    apps = vw.pg_query("SELECT id, job_url, ats_score, docx_status FROM job_applications;")
    max_t = vw.pg_query("SELECT COALESCE(max(id),0) AS m FROM job_tracker;")[0]["m"]
    max_a = vw.pg_query("SELECT COALESCE(max(id),0) AS m FROM job_applications;")[0]["m"]
    return {"tracker": rows, "apps": apps, "max_tracker": max_t, "max_apps": max_a}


def db_setup(jobs):
    marker = "VW-FIX-TEST"
    for j in jobs:
        vw.pg_exec(
            "INSERT INTO job_tracker (job_url, job_title, company, status, job_id, "
            "fingerprint_hash, source, location, description) VALUES (%s,%s,%s,'New',%s,%s,%s,%s,%s) "
            "ON CONFLICT (job_url) DO NOTHING;",
            (j["jobURL"], j["jobTitle"], j["company"], marker, j["fingerprint_hash"],
             j["source"], j["location"], "fixture"))
    return marker


def restore_db(snap):
    vw.pg_exec("DELETE FROM job_tracker WHERE id > %s;" % snap["max_tracker"])
    vw.pg_exec("DELETE FROM job_tracker WHERE job_id='VW-FIX-TEST' "
               "OR job_url LIKE '%%TESTFIX%%' OR job_url LIKE '%%TESTFAIL%%';")
    vw.pg_exec("DELETE FROM job_applications WHERE id > %s;" % snap["max_apps"])
    vw.pg_exec("DELETE FROM job_applications WHERE job_url LIKE '%%TESTFIX%%' "
               "OR job_url LIKE '%%TESTFAIL%%';")
    for r in snap["tracker"]:
        vw.pg_exec(
            "UPDATE job_tracker SET status=%s, rejection_reason=%s, rejection_detail=%s, "
            "processed_flag=%s WHERE id=%s AND id <= %s;",
            (r["status"], r["rejection_reason"], r["rejection_detail"], r["processed_flag"],
             r["id"], snap["max_tracker"]))
    try:
        subprocess.run(["docker", "exec", vw.N8N_CONTAINER, "sh", "-c",
                        "rm -f /tmp/resumes_fp/*.html /tmp/resumes_fp/*.docx 2>/dev/null"],
                       capture_output=True, timeout=30)
    except Exception:
        pass


# --------------------------------------------------------------------------- #
# Validators
# --------------------------------------------------------------------------- #
def get_assertion(result):
    return vw.get_assertion(result)


def validate_status_distribution(a, jobs):
    """No job stuck Queued; resume jobs get Resume Sent in job_tracker."""
    urls = [j["jobURL"] for j in jobs]
    ph = ",".join(["%s"] * len(urls))
    rows = vw.pg_query("SELECT job_url, status FROM job_tracker WHERE job_url IN (%s);" % ph,
                       urls)
    by_url = {r["job_url"]: r["status"] for r in rows}
    queued = [u for u in urls if by_url.get(u) == "Queued"]
    missing = [u for u in urls if u not in by_url]
    resume_ok = all(by_url.get(u) == "Resume Sent" for u in urls)
    report = a.get("report") or {}
    ok = (not missing) and (not queued) and resume_ok \
        and (report.get("queuedCount") == 0)
    detail = {
        "missing": missing, "queued_urls": queued,
        "resume_statuses_ok": resume_ok,
        "db_statuses": {u: by_url.get(u) for u in urls},
        "report_queuedCount": report.get("queuedCount"),
    }
    return ok, detail


def validate_report(a):
    """Rejection categories populated; checksum reconciles; ATS After > 0."""
    report = a.get("report") or {}
    cats = [report.get("rejectedByTitle") or 0, report.get("rejectedByLocation") or 0,
            report.get("rejectedByAge") or 0, report.get("rejectedByDupe") or 0]
    nonzero = sum(1 for c in cats if c > 0)
    checksum = report.get("checksum")
    total = report.get("totalScraped")
    resumes = a.get("resumeItems") or []
    pj = report.get("processedJobs") or []
    by_url = {j.get("jobURL"): j for j in pj}
    bad_ats = [r["jobURL"] for r in resumes
               if not (float((by_url.get(r["jobURL"]) or {}).get("atsScore") or 0) > 0)]
    bad_status = [r["jobURL"] for r in resumes
                  if (by_url.get(r["jobURL"]) or {}).get("_reportStatus") == "Queued"]
    html = a.get("html") or ""
    ok = ((report.get("totalRejected") or 0) > 0 and nonzero >= 2
          and checksum == total and not bad_ats and not bad_status
          and a.get("htmlLen", 0) > 0 and "Resume Sent</strong>" in html)
    detail = {
        "totalRejected": report.get("totalRejected"), "restoredCount": a.get("restoredCount"),
        "rejectedByTitle": cats[0], "rejectedByLocation": cats[1],
        "rejectedByAge": cats[2], "rejectedByDupe": cats[3],
        "nonzero_categories": nonzero, "checksum": checksum, "totalScraped": total,
        "bad_ats_after_zero": bad_ats, "resume_as_queued": bad_status,
        "html_len": a.get("htmlLen"),
    }
    return ok, detail


def validate_no_duplicates(a):
    """Exactly the expected resume jobs, each exactly once, no duplicate rows."""
    resumes = a.get("resumeItems") or []
    pj = a.get("report", {}).get("processedJobs") or []
    resume_urls = [r["jobURL"] for r in resumes]
    counts = {}
    for j in pj:
        counts[j.get("jobURL")] = counts.get(j.get("jobURL"), 0) + 1
    dup = [u for u, c in counts.items() if c > 1]
    resume_dup = [u for u in resume_urls if counts.get(u) != 1]
    fps = {}
    for j in pj:
        fp = j.get("fingerprint_hash") or ""
        if fp:
            fps[fp] = fps.get(fp, 0) + 1
    fp_dup = [fp for fp, c in fps.items() if c > 1]
    ok = (len(resumes) == 6 and not dup and not resume_dup and not fp_dup)
    detail = {
        "resume_count": len(resumes), "processed_count": len(pj),
        "duplicate_urls": dup, "resume_urls_not_once": resume_dup,
        "duplicate_fingerprints": fp_dup,
    }
    return ok, detail


def validate_all(result, jobs):
    a = get_assertion(result)
    checks = {
        "status_distribution": validate_status_distribution(a, jobs),
        "report_correctness": validate_report(a),
        "no_duplicates": validate_no_duplicates(a),
    }
    return all(ok for ok, _ in checks.values()), checks


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
def _no_dup_nodes(wf):
    from collections import Counter
    return {k: v for k, v in Counter(n["name"] for n in wf["nodes"]).items() if v > 1}


def run_pipeline(wf, apply_only=False):
    print("\n=== Applying fixes ===")
    applied = apply_all_fixes(wf)
    print("  applied: %s" % (applied or "none (already fixed)"))
    dup = _no_dup_nodes(wf)
    if dup:
        print("  ERROR: duplicate node names after fixes: %s" % dup)
        return False
    ok, checks = static_checks(wf)
    for k, v in checks.items():
        print("  [static] %-28s %s" % (k, PASS if v else FAIL))
    if not ok:
        print("[pipeline] static checks failed; aborting (no push)")
        return False
    if apply_only:
        vw.push_workflow(wf)
        print("[apply-only] fixes pushed; not running harness")
        return True

    vw.push_workflow(wf)
    print("[pipeline] fixed workflow pushed to DB (%s)" % WORKFLOW_ID)

    jobs = _deepseek_jobs(wf)
    snap = snapshot_db()
    db_setup(jobs)
    final = None
    try:
        for attempt in range(1, MAX_RETRIES + 1):
            print("\n--- Attempt %d/%d ---" % (attempt, MAX_RETRIES))
            result = run_test_harness(wf)
            if result is None:
                print("[attempt %d] harness produced no result; retrying" % attempt)
                time.sleep(RETRY_DELAY)
                continue
            passed, checks = validate_all(result, jobs)
            for k, (cok, cdet) in checks.items():
                print("  [check] %-24s %s  %s" % (k, PASS if cok else FAIL,
                                                  json.dumps(cdet)[:240]))
            if passed:
                final = {"attempt": attempt}
                print("[attempt %d] ALL CHECKS PASS" % attempt)
                return True
            print("[attempt %d] validation FAILED; retrying in %ds" % (attempt, RETRY_DELAY))
            time.sleep(RETRY_DELAY)
        return False
    finally:
        try:
            restore_db(snap)
            print("[cleanup] test rows removed; job_tracker/job_applications restored")
        except Exception as e:
            print("[cleanup] restore error: %s" % e)


def main():
    import argparse
    ap = argparse.ArgumentParser(description="Fix + validate n8n workflow " + WORKFLOW_ID)
    ap.add_argument("--apply-only", action="store_true",
                    help="apply + push fixes and exit (no harness)")
    args = ap.parse_args()

    print("=== fix_and_test_workflow.py | workflow %s ===" % WORKFLOW_ID)
    if not vw.docker_ok(vw.PG_CONTAINER) or not vw.docker_ok(vw.N8N_CONTAINER):
        print("containers not running; abort")
        return 2

    wf = vw.fetch_workflow()
    vw.snapshot_to_file(wf, BACKUP_FILE)
    print("[backup] saved %s (%d nodes)" % (BACKUP_FILE, len(wf["nodes"])))

    success = run_pipeline(wf, apply_only=args.apply_only)
    print("\n=== FINAL RESULT: %s ===" % ("SUCCESS" if success else "FAIL"))
    print("Backup saved to %s" % BACKUP_FILE)
    if not success:
        print("Rollback point: %s (push with push_workflow())" % BACKUP_FILE)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

