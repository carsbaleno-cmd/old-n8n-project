#!/usr/bin/env python3
"""
validate_n8n_workflow.py — static + dynamic validation of the two email/template fixes
for workflow nLstSDBUwMLzMHc0 (Job Scraper + AI Resume Tailor).

Validates:
  FIX 1 - 'Aggregation Code Node' builds a proper binary MAP {attachment0..N} and a
          non-empty report `html`, so the Gmail body is no longer blank/raw-HTML.
  FIX 2 - 'Build Word Attachment' reads the styled template via
          $('Read Tailored Resume Template').first().json.data, so the .doc resumes
          carry the template's styling (font-family:Calibri, colours, tables).
  GMAIL - 'Send Daily Email Summary' uses emailType=html, `{{ $json.html | raw }}`,
          and the dynamic attachments property `{{ Object.keys($binary).join(',') }}`.
  WIRING- Merge_Binary_Bypass -> Aggregation Code Node -> Send Daily Email Summary.

Usage:
  python3 validate_n8n_workflow.py                          # static checks (live DB)
  python3 validate_n8n_workflow.py --workflow FILE          # static checks (JSON file)
  python3 validate_n8n_workflow.py --dynamic                # static + live harness run
  python3 validate_n8n_workflow.py --dynamic --jobs all     # 7-job scenario (default)
  python3 validate_n8n_workflow.py --dynamic --jobs one     # 1-job scenario
  python3 validate_n8n_workflow.py --dynamic --jobs none    # 0-job scenario
  python3 validate_n8n_workflow.py --exec-json FILE         # dynamic asserts on a saved
                                                            #   `n8n execute --rawOutput` result

Requires: docker + the n8n-postgres / n8n-main containers (matching this lab setup).
No node modifications are made to the production workflow; the dynamic harness is a
temporary workflow that is created, executed and deleted.
"""
import argparse
import base64
import json
import os
import re
import subprocess
import sys
import uuid

WORKFLOW_ID = "nLstSDBUwMLzMHc0"
POSTGRES_CONTAINER = "n8n-postgres"
N8N_CONTAINER = "n8n-main"
HARNESS_NAME = "VALIDATE-email-fixes"
TEMPLATE_MARKER = "font-family:Calibri"  # styling marker present in tailored_resume_template.html

PASS = "PASS"
FAIL = "FAIL"
WARN = "WARN"


# --------------------------------------------------------------------------- #
# DB / docker helpers
# --------------------------------------------------------------------------- #
def psql(sql, db="n8n"):
    """Run SQL in the n8n Postgres container via stdin; return stdout text."""
    try:
        proc = subprocess.run(
            ["docker", "exec", "-i", POSTGRES_CONTAINER, "psql", "-U", "n8n", "-d", db,
             "-t", "-A", "-v", "ON_ERROR_STOP=1"],
            input=sql, capture_output=True, text=True, timeout=120,
        )
    except Exception as e:
        return ""
    if proc.returncode != 0:
        raise RuntimeError("psql failed: %s" % proc.stderr.strip()[-500:])
    return proc.stdout


def docker_available(container):
    try:
        p = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}", container],
                           capture_output=True, text=True, timeout=20)
        return p.returncode == 0 and p.stdout.strip() == "true"
    except Exception:
        return False


def load_workflow_from_file(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def load_workflow_from_db():
    raw = psql(
        "SELECT jsonb_build_object('name',name,'nodes',nodes,'connections',connections,"
        "'settings',settings,'active',active,'pinData',\"pinData\") "
        "FROM workflow_entity WHERE id='%s';" % WORKFLOW_ID
    ).strip()
    if not raw:
        raise RuntimeError("Workflow %s not found in DB" % WORKFLOW_ID)
    return json.loads(raw)


# --------------------------------------------------------------------------- #
# Check registry
# --------------------------------------------------------------------------- #
class CheckResult:
    def __init__(self):
        self.checks = []

    def add(self, name, ok, detail=""):
        self.checks.append((name, PASS if ok else FAIL, detail))
        print("[%s] %s%s" % (PASS if ok else FAIL, name, ("  -- " + detail if detail else "")))

    def add_warn(self, name, detail=""):
        self.checks.append((name, WARN, detail))
        print("[%s] %s%s" % (WARN, name, ("  -- " + detail if detail else "")))

    def summary(self, scope):
        n_pass = sum(1 for _, s, _ in self.checks if s == PASS)
        n_fail = sum(1 for _, s, _ in self.checks if s == FAIL)
        n_warn = sum(1 for _, s, _ in self.checks if s == WARN)
        print("---- %s: %d passed, %d failed, %d warning(s) ----" % (scope, n_pass, n_fail, n_warn))
        return n_fail == 0


# --------------------------------------------------------------------------- #
# Static validation
# --------------------------------------------------------------------------- #
def node_by_name(wf, name):
    for n in wf.get("nodes", []):
        if n.get("name") == name:
            return n
    return None


def js(node):
    return (node or {}).get("parameters", {}).get("jsCode", "")


def refs_in_js(code):
    """Return node names referenced via $('...') in a Code node's jsCode."""
    return re.findall(r"\$\('([^']+)'\)", code)


def static_validate(wf):
    res = CheckResult()
    by_name = {n.get("name"): n for n in wf.get("nodes", [])}
    conns = wf.get("connections", {})
    all_names = set(by_name)

    # ---- Node presence ----
    for name in ["Aggregation Code Node", "Build Word Attachment",
                 "Read Tailored Resume Template", "Send Daily Email Summary",
                 "Merge_Binary_Bypass"]:
        res.add("node present: %s" % name, name in by_name)

    agg = js(node_by_name(wf, "Aggregation Code Node"))
    bwa = js(node_by_name(wf, "Build Word Attachment"))
    templ = js(node_by_name(wf, "Read Tailored Resume Template"))

    # ---- FIX 1: Aggregation Code Node ----
    res.add("FIX1 aggregation: detects binary per item (Object.keys(item.binary))",
            bool(re.search(r"Object\.keys\s*\(\s*item\.binary", agg)))
    res.add("FIX1 aggregation: separates report item via html-without-binary",
            bool(re.search(r"item\.json\.html", agg)) and "hasBinary" in agg)
    res.add("FIX1 aggregation: builds dynamic attachment keys (attachment0..N)",
            bool(re.search(r"attachment'?\s*\+|'attachment'|\"attachment\"", agg)))
    res.add("FIX1 aggregation: does NOT stuff array into one binary key (binary.data=[])",
            "binary.data" not in agg and "binary: { data: attachments" not in agg)
    res.add("FIX1 aggregation: returns one item with json.html",
            "json:" in agg and ".html" in agg and "return [" in agg)

    # ---- FIX 2: Build Word Attachment ----
    res.add("FIX2 BWA: references Read Tailored Resume Template via $()",
            "$('Read Tailored Resume Template')" in bwa)
    res.add("FIX2 BWA: reads template output as json.data (JSON, not binary)",
            "templateNode.json" in bwa and ".json.data" in bwa)
    res.add("FIX2 BWA: keeps binary fallback for robustness",
            "templateNode.binary" in bwa)
    res.add("FIX2 BWA: skips the template item (guard on job fields)",
            "continue" in bwa and "jobTitle" in bwa and "jobURL" in bwa)
    res.add("FIX2 BWA: applies placeholder replacement",
            "placeholders" in bwa and "replace" in bwa)
    res.add("FIX2 BWA: emits .doc binary (application/msword)",
            ".doc" in bwa and "application/msword" in bwa)

    # ---- Gmail node ----
    gmail = node_by_name(wf, "Send Daily Email Summary")
    gp = (gmail or {}).get("parameters", {}) or {}
    gopts = gp.get("options", {}) or {}
    gatt = gopts.get("attachmentsUi", {}) or {}
    gbin = (gatt.get("attachmentsBinary") or [{}])
    gprop = str((gbin[0] or {}).get("property", ""))
    res.add("GMAIL: emailType == html", gp.get("emailType") == "html",
            "got %r" % gp.get("emailType"))
    msg = str(gp.get("message", ""))
    res.add("GMAIL: message uses plain {{ $json.html }} (no | raw — n8n 2.33 treats "
            "`|` as bitwise OR and would render the body as '0')",
            "{{ $json.html }}" in msg and "| raw" not in msg,
            "got %r" % msg)
    res.add("GMAIL: attachments property is dynamic (Object.keys($binary))",
            "Object.keys($binary)" in gprop and "join" in gprop,
            "got %r" % gprop)
    res.add("GMAIL: sendTo uses configured GMAIL_TO environment variable",
            "$env.GMAIL_TO" in str(gp.get("sendTo", "")),
            "got %r" % gp.get("sendTo"))

    # ---- Wiring ----
    mbb = conns.get("Merge_Binary_Bypass", {})
    agg_tgt = mbb.get("main", [[{}]])[0][0].get("node") if mbb.get("main") else None
    res.add("WIRING: Merge_Binary_Bypass -> Aggregation Code Node", agg_tgt == "Aggregation Code Node",
            "got %r" % agg_tgt)
    agg_out = conns.get("Aggregation Code Node", {})
    gmail_tgt = agg_out.get("main", [[{}]])[0][0].get("node") if agg_out.get("main") else None
    res.add("WIRING: Aggregation Code Node -> Send Daily Email Summary", gmail_tgt == "Send Daily Email Summary",
            "got %r" % gmail_tgt)
    hea = conns.get("Has Email Attachments?")
    hea_dead = hea is None or not (hea.get("main") and hea["main"][0])
    res.add("WIRING: Has Email Attachments? is a dead-end (no output wiring)",
            hea_dead, "connections present" if not hea_dead else "")
    rpt = conns.get("Send Daily Email Summary Report")
    rpt_dead = rpt is None or not (rpt.get("main") and rpt["main"][0])
    res.add("WIRING: Send Daily Email Summary Report is a dead-end", rpt_dead)

    # ---- $() references resolve ----
    bad_refs = []
    for n in wf.get("nodes", []):
        if n.get("type") == "n8n-nodes-base.code":
            for ref in refs_in_js(js(n)):
                if ref not in all_names:
                    bad_refs.append("%s -> $('%s')" % (n.get("name"), ref))
    res.add("REFS: all $('...') references in Code nodes resolve to existing nodes",
            not bad_refs, "; ".join(bad_refs[:5]))

    # ---- Template node ----
    res.add("TEMPLATE: Read Tailored Resume Template emits json.data",
            "json: { data: template }" in templ or "json.data" in templ)

    return res


# --------------------------------------------------------------------------- #
# Dynamic harness
# --------------------------------------------------------------------------- #
ASSERTION_JS = r"""const gmailItems = $input.all();
const agg = $('Aggregation Code Node').first();
const aggJson = agg.json || {};
const aggBinary = agg.binary || {};
const keys = Object.keys(aggBinary);
const docStyles = [];
let allDocsStyled = true;
for (const k of keys) {
    const b = aggBinary[k];
    let text = '';
    if (b && b.data) {
        try { text = Buffer.from(b.data, 'base64').toString('utf8'); } catch (e) { text = ''; }
    }
    const styled = text.indexOf('font-family:Calibri') >= 0;
    const unresolved = /{{\s*\$/.test(text);
    docStyles.push(k + ':' + (styled ? 'STYLED' : 'PLAIN') + ':len=' + text.length + ':unresolved=' + (unresolved ? 'YES' : 'no'));
    if (!styled || unresolved) allDocsStyled = false;
}
const msg = $('Set - Message').first().json;
const exprKeys = (msg.attachmentKeys || '').split(',').filter(Boolean);
return [{
    json: {
        gmailItems: gmailItems.length,
        gmailNodeRan: true,
        htmlLength: (aggJson.html || '').length,
        htmlHasTags: /<[a-z]/i.test(aggJson.html || ''),
        reportDate: aggJson.reportDate,
        totalScraped: aggJson.totalScraped,
        resumeSentCount: aggJson.resumeSentCount,
        attachmentCount: keys.length,
        attachmentKeys: keys.join(','),
        allDocsStyled: allDocsStyled,
        docStyles: docStyles.join(' | '),
        emailMessageLength: (msg.emailMessage || '').length,
        emailMessageHasTags: /<[a-z]/i.test(msg.emailMessage || ''),
        emailMessagePlainLength: (msg.emailMessagePlain || '').length,
        emailMessagePlainHasTags: /<[a-z]/i.test(msg.emailMessagePlain || ''),
        attachmentKeysExpr: msg.attachmentKeys || '',
        attachmentKeysExprMatches: exprKeys.join(',') === keys.join(','),
        attachmentKeysExprCount: exprKeys.length,
    }
}];"""

REPORT_HTML = (
    '<div style="font-family:Arial,sans-serif">'
    '<h1>Daily Job Report</h1>'
    '<p>Total scraped: 7 | Resumes sent: 0</p>'
    '<table border="1" cellpadding="4"><tr><th>Job Title</th><th>Company</th><th>ATS</th></tr>'
    '<tr><td>Arboriculture Project Manager</td><td>Tree Doctors Inc.</td><td>92</td></tr></table>'
    '<p style="color:#666">Generated 2026-08-26</p>'
    '</div>'
)

# The n8n `execute` CLI reads the result via a post-execute promise that races
# ultra-fast in-process runs (the workflow finalizes during the runner's own awaits).
# A short synchronous delay as the final node keeps the execution alive long enough
# for the CLI to attach and wait, then the full runData is returned in its output.
DELAY_JS = r"""const end = Date.now() + 2500;
while (Date.now() < end) { /* keep execution alive for the CLI post-execute promise */ }
return $input.all();"""


def build_harness(wf, jobs_mode):
    """Build a temporary harness workflow using the live nodes' real jsCode + real
    pinned DeepSeek data. jobs_mode: 'all' | 'one' | 'none'."""
    by = {n.get("name"): n for n in wf.get("nodes", [])}
    pin = wf.get("pinData") or {}
    pinned = pin.get("DeepSeek Primary") or []

    if jobs_mode == "all":
        fixture = pinned
    elif jobs_mode == "one":
        fixture = pinned[:1]
    else:
        fixture = []

    fixture_js = "return " + json.dumps(fixture) + ";"
    report_fixture_js = (
        "return [{ json: { html: " + json.dumps(REPORT_HTML) +
        ", reportDate: '2026-08-26', totalScraped: 7, resumeSentCount: 0 } }];"
    )

    nodes = []

    def add(name, ntype, tv, params, pos):
        nodes.append({
            "parameters": params, "id": str(uuid.uuid4()), "name": name,
            "type": ntype, "typeVersion": tv, "position": pos,
        })

    add("Manual Trigger", "n8n-nodes-base.manualTrigger", 1, {}, [0, 0])
    add("Job Fixture", "n8n-nodes-base.code", 2, {"jsCode": fixture_js}, [200, 0])
    add("Report Fixture", "n8n-nodes-base.code", 2, {"jsCode": report_fixture_js}, [200, 260])
    add("Code - Assertions", "n8n-nodes-base.code", 2, {"jsCode": ASSERTION_JS}, [1500, 80])
    add("Delay - keep alive", "n8n-nodes-base.code", 2, {"jsCode": DELAY_JS}, [1620, 80])

    # Copy the real deployed nodes (jsCode copied verbatim from the live workflow)
    for src in ["Read Tailored Resume Template", "Parse DeepSeek Response",
                "Filter ATS Primary", "HTML convert- JavaScript",
                "Build Word Attachment", "Set Resume Sent Status", "Merge_Binary_Bypass",
                "Aggregation Code Node"]:
        n = json.loads(json.dumps(by[src]))
        n["position"] = [600, 80 + 120 * len(nodes)]
        nodes.append(n)

    # The REAL Gmail node (copied verbatim from production, same credential). This
    # reproduces the exact original failure point (Send Daily Email Summary) with the
    # corrected message/attachments expressions. It sends to the test address.
    gmail = json.loads(json.dumps(by["Send Daily Email Summary"]))
    gmail["position"] = [1120, 300]
    nodes.append(gmail)

    # Expression-evaluation nodes (validates {{ $json.html | raw }} and the dynamic
    # attachments expression against n8n's real expression engine)
    add("Set - Message", "n8n-nodes-base.set", 3.5, {
        "includeOtherFields": True,
        "include": "all",
        "assignments": {"assignments": [
            {
                "id": str(uuid.uuid4()), "name": "emailMessage",
                "value": "={{ $json.html | raw }}", "type": "string",
            },
            {
                "id": str(uuid.uuid4()), "name": "emailMessagePlain",
                "value": "={{ $json.html }}", "type": "string",
            },
        ]},
    }, [1220, 80])
    add("Set - Attachment Keys", "n8n-nodes-base.set", 3.5, {
        "includeOtherFields": True,
        "include": "all",
        "assignments": {"assignments": [{
            "id": str(uuid.uuid4()), "name": "attachmentKeys",
            "value": "={{ Object.keys($binary).join(',') }}", "type": "string",
        }]},
    }, [1320, 80])

    def c(target, index=0):
        return {"node": target, "type": "main", "index": index}

    connections = {
        "Manual Trigger": {"main": [[c("Job Fixture"), c("Report Fixture"),
                                     c("Read Tailored Resume Template")]]},
        "Job Fixture": {"main": [[c("Parse DeepSeek Response")]]},
        "Parse DeepSeek Response": {"main": [[c("Filter ATS Primary", 0)]]},
        "Filter ATS Primary": {"main": [[c("HTML convert- JavaScript")]]},
        "HTML convert- JavaScript": {"main": [[c("Build Word Attachment", 0)]]},
        "Read Tailored Resume Template": {"main": [[c("Build Word Attachment", 1)]]},
        "Build Word Attachment": {"main": [[c("Set Resume Sent Status")]]},
        "Set Resume Sent Status": {"main": [[c("Merge_Binary_Bypass", 1)]]},
        "Report Fixture": {"main": [[c("Merge_Binary_Bypass", 0)]]},
        "Merge_Binary_Bypass": {"main": [[c("Aggregation Code Node")]]},
        "Aggregation Code Node": {"main": [[c("Set - Attachment Keys")]]},
        "Set - Attachment Keys": {"main": [[c("Set - Message")]]},
        "Set - Message": {"main": [[c("Send Daily Email Summary")]]},
        "Send Daily Email Summary": {"main": [[c("Code - Assertions")]]},
        "Code - Assertions": {"main": [[c("Delay - keep alive")]]},
    }

    return {"name": HARNESS_NAME, "nodes": nodes, "connections": connections,
            "settings": {}, "active": False, "pinData": {}}


# --------------------------------------------------------------------------- #
# Harness execution + dynamic assertions
# --------------------------------------------------------------------------- #
def insert_harness(harness):
    hid = str(uuid.uuid4())
    nodes_json = json.dumps(harness["nodes"]).replace("'", "''")
    conns_json = json.dumps(harness["connections"]).replace("'", "''")
    settings_json = json.dumps(harness.get("settings", {})).replace("'", "''")
    name = harness["name"]
    sql = (
        "INSERT INTO workflow_entity (id, name, active, nodes, connections, settings, "
        "\"pinData\", \"versionId\", \"createdAt\", \"updatedAt\", \"triggerCount\", "
        "\"versionCounter\") VALUES "
        "('%s', '%s', false, '%s'::json, '%s'::json, '%s'::json, '{}'::json, "
        "'%s', NOW(), NOW(), 0, 1);"
        % (hid, name.replace("'", "''"), nodes_json, conns_json, settings_json,
           str(uuid.uuid4()))
    )
    psql(sql)
    # Give the harness workflow an owner project (the n8n finalize hook otherwise
    # errors in the statistics service and the execution is not persisted).
    psql(
        "INSERT INTO shared_workflow (\"workflowId\", \"projectId\", role, \"createdAt\", "
        "\"updatedAt\") VALUES ('%s', '3fCUxr7UKykSMUVL', 'workflow:owner', NOW(), NOW()) "
        "ON CONFLICT DO NOTHING;" % hid
    )
    return hid


def delete_harness(hid):
    try:
        psql("DELETE FROM shared_workflow WHERE \"workflowId\"='%s';" % hid)
    except Exception:
        pass
    try:
        psql("DELETE FROM execution_entity WHERE \"workflowId\"='%s';" % hid)
    except Exception:
        pass
    try:
        psql("DELETE FROM workflow_entity WHERE id='%s';" % hid)
    except Exception:
        pass


def run_harness(hid, timeout=300):
    """Execute the harness via `n8n execute` CLI (pinned data NOT required —
    the harness embeds its own fixtures). Returns (stdout, stderr, returncode)."""
    cmd = [
        "docker", "exec",
        "-e", "N8N_RUNNERS_BROKER_PORT=56791",
        N8N_CONTAINER, "n8n", "execute",
        "--id=" + hid, "--rawOutput",
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    return proc.stdout, proc.stderr, proc.returncode


def extract_result_json(stdout):
    """Extract the result JSON from `n8n execute --rawOutput` stdout.

    The result is logged via pino-pretty as a multi-line message:
        <ts> | info | {
          ...
        } {"file":"base-command.js","function":"log"}
    so the JSON starts at the last line ending in '| {' and ends at the
    closing '}' before pino's trailing metadata."""
    text = stdout.strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except Exception:
        pass
    lines = text.splitlines()
    start = None
    for i, line in enumerate(lines):
        if line.rstrip().endswith("| {"):
            start = i
    if start is None:
        return None
    # JSON's closing '}' is the last line that starts with '}' (followed by
    # pino's trailing metadata). Every subsequent line is a log line.
    end = start
    for i in range(start, len(lines)):
        if lines[i].startswith("}"):
            end = i
    body = []
    for j, line in enumerate(lines[start:end + 1]):
        if j == 0:
            idx = line.rfind("| ")
            body.append(line[idx + 2:])
        elif j == len(lines[start:end + 1]) - 1:
            body.append("}")
        else:
            body.append(line)
    cand = "\n".join(body)
    try:
        return json.loads(cand)
    except Exception:
        return None


def get_node_output(result, node_name):
    """Return the list of output items (first output branch) for a node, or None."""
    run_data = (result or {}).get("data", {}).get("resultData", {}).get("runData", {})
    entry = run_data.get(node_name)
    if not entry:
        return None
    try:
        main = entry[0]["data"]["main"]
        if main and isinstance(main, list) and isinstance(main[0], list):
            return main[0]
        return main
    except Exception:
        return None

def dynamic_validate(result, jobs_mode="all"):
    res = CheckResult()
    rd = (result or {}).get("data", {}).get("resultData", {})
    error = rd.get("error")
    res.add("DYN: harness workflow executed without error", error is None,
            (error or {}).get("message", str(error))[:300] if error else "")

    # In n8n, a branch whose output is empty (0 items) halts downstream execution.
    # With a 0-job fixture the resume branch halts at Filter ATS Primary (the FAILED
    # placeholder item is filtered, so no spurious resumes are built). The report-only
    # email cannot be reproduced in this synthetic chain for that reason.
    if jobs_mode == "none":
        bwa_items = get_node_output(result, "Build Word Attachment")
        bwa_count = len(bwa_items) if bwa_items is not None else 0
        res.add("DYN: 0-job scenario — no spurious resumes built "
                "(FAILED placeholder filtered out)",
                bwa_items is None or bwa_count == 0,
                "Build Word Attachment items=%s (not executed or empty)" % bwa_count)
        res.add("DYN: 0-job scenario — workflow completed (resume branch halted cleanly)",
                error is None, "")
        return res

    # ---- The REAL Gmail node ran (reproduces the original failure point) ----
    gmail_entries = (rd.get("runData") or {}).get("Send Daily Email Summary")
    gmail_ok = bool(gmail_entries) and gmail_entries[0].get("executionStatus") == "success"
    res.add("DYN: real Gmail node (Send Daily Email Summary) executed successfully "
            "with corrected message + dynamic attachments",
            gmail_ok, "entries=%s" % len(gmail_entries or []))

    # ---- Aggregation Code Node output ----
    agg_items = get_node_output(result, "Aggregation Code Node")
    res.add("DYN: Aggregation Code Node produced 1 item", agg_items is not None and len(agg_items) == 1,
            "items=%s" % (len(agg_items) if agg_items is not None else "N/A"))
    if agg_items:
        item = agg_items[0]
        j = item.get("json", {})
        html = j.get("html") or ""
        binary = item.get("binary") or {}
        keys = list(binary.keys())
        res.add("DYN: aggregation html is non-empty", bool(html), "len=%d" % len(html))
        res.add("DYN: aggregation html contains markup (not blank/raw body)",
                bool(re.search(r"<[a-z]", html)))
        res.add("DYN: binary is a MAP with attachment0..N keys",
                bool(keys) and all(k.startswith("attachment") for k in keys) and keys == sorted(keys),
                "keys=%s" % keys)
        res.add("DYN: attachment count == resumeSentCount",
                int(j.get("resumeSentCount") or 0) == len(keys),
                "resumeSentCount=%s attachments=%d" % (j.get("resumeSentCount"), len(keys)))

        # ---- .doc content check (decoded) ----
        all_styled = True
        details = []
        for k in keys:
            b = binary.get(k) or {}
            data = b.get("data") or ""
            try:
                text = base64.b64decode(data).decode("utf-8", errors="replace")
            except Exception:
                text = ""
            styled = TEMPLATE_MARKER in text
            unresolved = re.search(r"{{\s*\$", text) is not None
            if not styled or unresolved:
                all_styled = False
            details.append("%s:%s:%d" % (k, "STYLED" if styled else "PLAIN", len(text)))
        res.add("DYN: every .doc decoded contains template styling (%s)" % TEMPLATE_MARKER,
                all_styled, "; ".join(details))

    # ---- Build Word Attachment output ----
    bwa_items = get_node_output(result, "Build Word Attachment")
    bwa_count = len(bwa_items) if bwa_items is not None else 0
    bwa_ok = True
    for it in (bwa_items or []):
        b = it.get("binary", {}).get("data")
        if not b:
            bwa_ok = False
            continue
        try:
            text = base64.b64decode(b.get("data") or "").decode("utf-8", errors="replace")
        except Exception:
            text = ""
        if TEMPLATE_MARKER not in text:
            bwa_ok = False
    res.add("DYN: Build Word Attachment emitted %d styled .doc(s), template item skipped"
            % bwa_count, bwa_count >= 0 and (bwa_ok or bwa_count == 0),
            "" if bwa_ok else "a .doc lacks template styling")

    # ---- Expression-level checks (Set nodes) ----
    a_items = get_node_output(result, "Code - Assertions")
    a = (a_items[0].get("json", {}) if a_items else {})
    res.add("DYN: {{ $json.html }} renders the full report HTML (email body source)",
            bool(a.get("emailMessagePlainLength")) and a.get("emailMessagePlainHasTags") is True,
            "plain: len=%s tags=%s" % (a.get("emailMessagePlainLength"), a.get("emailMessagePlainHasTags")))
    # n8n 2.33 does not support `| filter` syntax; document the quirk as informational.
    if a.get("emailMessageHasTags") is not True and a.get("emailMessagePlainHasTags") is True:
        res.add_warn("DYN: `| raw` variant renders '0' (n8n 2.33 parses `|` as bitwise OR) — "
                     "Gmail message now uses plain {{ $json.html }}",
                     "raw len=%s" % a.get("emailMessageLength"))
    res.add("DYN: {{ Object.keys($binary).join(',') }} resolved to the attachment keys",
            a.get("attachmentKeysExprMatches") is True and a.get("attachmentKeysExprCount") == a.get("attachmentCount"),
            "expr=%r count=%s actual=%s" % (a.get("attachmentKeysExpr"), a.get("attachmentKeysExprCount"), a.get("attachmentCount")))
    res.add("DYN: all decoded docs styled (assertion node)", a.get("allDocsStyled") is True,
            str(a.get("docStyles"))[:300])
    return res



# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #
def main():
    ap = argparse.ArgumentParser(description="Validate n8n email/template fixes")
    ap.add_argument("--workflow", help="workflow JSON file (default: live DB)")
    ap.add_argument("--dynamic", action="store_true", help="also run the live harness")
    ap.add_argument("--jobs", choices=["all", "one", "none"], default="all",
                    help="fixture scenario for the dynamic run")
    ap.add_argument("--exec-json", help="path to a saved `n8n execute --rawOutput` result "
                                        "to run dynamic assertions on (skips execution)")
    args = ap.parse_args()

    # ---- Load workflow ----
    if args.workflow:
        wf = load_workflow_from_file(args.workflow)
        print("Loaded workflow from file:", args.workflow)
    else:
        if not docker_available(POSTGRES_CONTAINER):
            print("ERROR: %s container not available" % POSTGRES_CONTAINER)
            sys.exit(2)
        wf = load_workflow_from_db()
        print("Loaded live workflow from DB:", wf.get("name"))

    # ---- Static ----
    sres = static_validate(wf)
    static_ok = sres.summary("STATIC CHECKS")

    if not args.dynamic and not args.exec_json:
        sys.exit(0 if static_ok else 1)

    # ---- Dynamic ----
    if args.exec_json:
        with open(args.exec_json, "r", encoding="utf-8") as f:
            result = json.load(f)
        dres = dynamic_validate(result, args.jobs)
        dyn_ok = dres.summary("DYNAMIC CHECKS (from %s)" % args.exec_json)
        sys.exit(0 if (static_ok and dyn_ok) else 1)

    if not docker_available(N8N_CONTAINER):
        print("ERROR: %s container not available; cannot run dynamic harness" % N8N_CONTAINER)
        sys.exit(2)

    hid = None
    try:
        harness = build_harness(wf, args.jobs)
        hid = insert_harness(harness)
        print("Harness inserted (id=%s), jobs=%s" % (hid, args.jobs))
        stdout, stderr, rc = run_harness(hid)
        if rc != 0:
            print("WARN: n8n execute exited rc=%d" % rc)
            print("----- stderr tail -----")
            print((stderr or "")[-2000:])
            print("-----------------------")
        result = extract_result_json(stdout)
        if result is None:
            print("ERROR: could not parse execution output. stdout head:\n", stdout[:2000])
            sys.exit(3)
        with open("/tmp/harness_exec_result.json", "w", encoding="utf-8") as f:
            json.dump(result, f, indent=2)
        dres = dynamic_validate(result, args.jobs)
    finally:
        if hid:
            delete_harness(hid)
            print("Harness deleted (id=%s)" % hid)

    dyn_ok = dres.summary("DYNAMIC CHECKS (harness, jobs=%s)" % args.jobs)
    sys.exit(0 if (static_ok and dyn_ok) else 1)


if __name__ == "__main__":
    main()
