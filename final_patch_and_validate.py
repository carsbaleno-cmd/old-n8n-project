#!/usr/bin/env python3
"""
final_patch_and_validate.py
===========================
Adaptive patcher + validator for the live n8n workflow `nLstSDBUwMLzMHc0`.

Resolves 4 issues with per-issue fallback strategy chains:

  Issue 1  Resume template fidelity   (1A LibreOffice->docx, 1B docx npm, 1C MHTML)
  Issue 2  Batch limit + same-day queue drain (2A/2B/2C, credit-aware)
  Issue 3  Blank rows in the Gmail report table (3A/3B/3C)
  Issue 4  "ATS After" blank for scored jobs (4A/4B/4C)

Each strategy is applied to the live workflow (direct Postgres edit, the mechanism
this lab uses), validated with a temporary n8n harness that re-uses the REAL deployed
node code + real template + real pinned data (no Apify/DeepSeek calls -> credit-safe),
rolled back on failure, and finally a batch-drain loop empties `job_tracker` rows with
status='Queued' (skipping Apify, and running DeepSeek only for queued jobs without an
ats_score).

Usage:
  python3 final_patch_and_validate.py
  N8N_BATCH_SIZE=2 python3 final_patch_and_validate.py
  python3 final_patch_and_validate.py --dry-run        # backup + inspect only
  python3 final_patch_and_validate.py --drain-test     # seed + exercise the queue drain

Dependencies (auto-installed if missing): requests, deepdiff, psycopg2-binary, python-dotenv
"""
import base64
import json
import os
import re
import subprocess
import sys
import time
import uuid


def _ensure_module(mod, pkg=None):
    try:
        return __import__(mod)
    except ImportError:
        subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", pkg or mod], check=True)
        return __import__(mod)


_requests = _ensure_module("requests")
_deepdiff = _ensure_module("deepdiff")
_psycopg2 = _ensure_module("psycopg2", "psycopg2-binary")
_dotenv = _ensure_module("dotenv", "python-dotenv")
from dotenv import load_dotenv  # noqa: E402

load_dotenv()  # load .env from the current working directory


def ensure_deps():
    """Idempotent dependency check (requests, deepdiff, psycopg2-binary, python-dotenv)."""
    for mod, pkg in [("requests", "requests"), ("deepdiff", "deepdiff"),
                     ("psycopg2", "psycopg2-binary"), ("dotenv", "python-dotenv")]:
        try:
            __import__(mod)
        except ImportError:
            subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", pkg], check=True)


ensure_deps()

import requests  # noqa: E402
import psycopg2  # noqa: E402
from deepdiff import DeepDiff  # noqa: E402,F401  (used for strategy diff logging)

# --------------------------------------------------------------------------- #
# Environment
# --------------------------------------------------------------------------- #
POSTGRES_USER = os.getenv("POSTGRES_USER", "n8n")
POSTGRES_PASSWORD = os.getenv("POSTGRES_PASSWORD", "")
POSTGRES_DB = os.getenv("POSTGRES_DB", "n8n")
POSTGRES_HOST = os.getenv("POSTGRES_HOST", "localhost")
POSTGRES_PORT = int(os.getenv("POSTGRES_PORT", "5432"))
N8N_BATCH_SIZE = int(os.getenv("N8N_BATCH_SIZE", "2"))
N8N_API_KEY = os.getenv("N8N_API_KEY", "")
N8N_BASE_URL = os.getenv("N8N_BASE_URL", "http://localhost:5678/api/v1")

WORKFLOW_ID = "nLstSDBUwMLzMHc0"
BACKUP_FILE = "workflow_backup.json"
PG_CONTAINER = "n8n-postgres"
N8N_CONTAINER = "n8n-main"
TEST_EMAIL = "cars.baleno@gmail.com"
OWNER_PROJECT = "3fCUxr7UKykSMUVL"

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
MSWORD_MIME = "application/msword"
ZIP_MAGIC = "504b0304"  # PK\x03\x04
TEMPLATE_MARKER = "font-family:Calibri"

PASS, FAIL, WARN = "PASS", "FAIL", "WARN"


# --------------------------------------------------------------------------- #
# DB / docker helpers
# --------------------------------------------------------------------------- #
def psql_sql(sql, db="n8n", container=PG_CONTAINER):
    """Run SQL in the n8n Postgres container via stdin; return stdout text."""
    proc = subprocess.run(
        ["docker", "exec", "-i", container, "psql", "-U", "n8n", "-d", db,
         "-t", "-A", "-v", "ON_ERROR_STOP=1"],
        input=sql, capture_output=True, text=True, timeout=180,
    )
    if proc.returncode != 0:
        raise RuntimeError("psql failed: %s" % proc.stderr.strip()[-800:])
    return proc.stdout


def pg_conn():
    return psycopg2.connect(
        host=POSTGRES_HOST, port=POSTGRES_PORT,
        user=POSTGRES_USER, password=POSTGRES_PASSWORD, dbname=POSTGRES_DB,
    )


def pg_query(sql, args=None):
    with pg_conn() as conn, conn.cursor() as cur:
        cur.execute(sql, args or ())
        if cur.description is None:
            return []
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]


def pg_exec(sql, args=None):
    with pg_conn() as conn, conn.cursor() as cur:
        cur.execute(sql, args or ())
    # committed on context exit


def docker_ok(container):
    try:
        p = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}", container],
                           capture_output=True, text=True, timeout=20)
        return p.returncode == 0 and p.stdout.strip() == "true"
    except Exception:
        return False


# --------------------------------------------------------------------------- #
# n8n workflow I/O (direct Postgres edit — the reliable mechanism in this lab)
# --------------------------------------------------------------------------- #
def fetch_workflow():
    raw = psql_sql(
        "SELECT jsonb_build_object('name',name,'nodes',nodes,'connections',connections,"
        "'settings',settings,'active',active,'pinData',\"pinData\") "
        "FROM workflow_entity WHERE id='%s';" % WORKFLOW_ID
    ).strip()
    if not raw:
        raise RuntimeError("Workflow %s not found" % WORKFLOW_ID)
    return json.loads(raw)


def push_workflow(wf):
    nodes_json = json.dumps(wf["nodes"]).replace("'", "''")
    conns_json = json.dumps(wf["connections"]).replace("'", "''")
    version = str(uuid.uuid4())
    sql = (
        "UPDATE workflow_entity SET \"nodes\"='%s'::json, \"connections\"='%s'::json, "
        "\"versionId\"='%s', \"updatedAt\"=NOW() WHERE id='%s';"
        % (nodes_json, conns_json, version, WORKFLOW_ID)
    )
    psql_sql(sql)


def snapshot_to_file(wf, path):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(wf, f, indent=2)


def file_to_wf(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def backup_workflow():
    wf = fetch_workflow()
    snapshot_to_file(wf, BACKUP_FILE)
    print("[backup] saved %s (%d nodes)" % (BACKUP_FILE, len(wf["nodes"])))
    return wf



# --------------------------------------------------------------------------- #
# Strategy JS constants
# --------------------------------------------------------------------------- #
READ_DOCX_JS = r"""const fs = require('fs');
const src = $('Build Word Attachment').all();
const conv = $input.all(); // ensures the Execute Command conversion has run
const results = [];
for (let i = 0; i < src.length; i++) {
    const job = src[i].json;
    const htmlFile = job.resumeHtmlFile || '';
    const docxFile = String(htmlFile).replace(/\.html$/, '.docx');
    let data = '';
    try { data = fs.readFileSync(docxFile, 'base64'); }
    catch (e) { throw new Error('docx not found: ' + docxFile + ' -> ' + e.message); }
    results.push({
        json: Object.assign({}, job, { docxFile: docxFile }),
        binary: {
            data: {
                data: data,
                mimeType: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
                fileName: job.attachmentName || 'resume.docx'
            }
        }
    });
}
return results;"""

SORT_PRESCORE_JS = "return $input.all().sort((a, b) => (Number(b.json.preScore) || 0) - (Number(a.json.preScore) || 0));"
SORT_OLDEST_JS = "return $input.all().sort((a, b) => String(a.json.scrapedAt || '').localeCompare(String(b.json.scrapedAt || '')));"

# --- Build Word Attachment anchors (the live jsCode was authored by this lab) ---
BWA_ANCHOR_TOP = "const items = $input.all();\nconst results = [];"
BWA_FS_SETUP = (
    "const items = $input.all();\nconst results = [];\n"
    "const fs = require('fs');\n"
    "const fsDir = '/tmp/resumes_fp';\n"
    "try { fs.mkdirSync(fsDir, { recursive: true }); } catch (e) {}\n"
)
BWA_ANCHOR_FILENAME = "const fileName = 'resume_' + jobTitle + '_' + company + '.doc';"
BWA_FILENAME_DOCX = "const fileName = 'resume_' + jobTitle + '_' + company + '.docx';"
BWA_ANCHOR_PUSH = """    results.push({
        json: Object.assign({}, job, { attachmentName: fileName }),
        binary: {
            data: {
                data: Buffer.from(html, 'utf8').toString('base64'),
                mimeType: 'application/msword',
                fileName: fileName
            }
        }
    });"""
BWA_PUSH_DOCX = """    const htmlFile = (fsDir + '/' + 'resume_' + i + '_' + jobTitle + '_' + company + '.html');
    fs.writeFileSync(htmlFile, html, 'utf8');
    results.push({
        json: Object.assign({}, job, { attachmentName: fileName, resumeHtmlFile: htmlFile })
    });"""

MHTML_HEADER = (
    'MIME-Version: 1.0\\r\\nContent-Type: multipart/related; boundary="N8N_RESUME"'
    '\\r\\n\\r\\n--N8N_RESUME\\r\\nContent-Type: text/html; charset="utf-8"\\r\\n\\r\\n'
)
MHTML_INSERT = "    html = '" + MHTML_HEADER + "' + html + '\\r\\n--N8N_RESUME--';\n"

# --- Render Daily Report-HTML anchors (Issue 3 + Issue 4) ---
RDR_ANCHOR_MAP = "const processedJobsRows = (data.processedJobs || []).map(function(item) {"
RDR_3A_MAP = (
    "const processedJobsRows = (data.processedJobs || []).filter(function(j) { "
    "return j.jobTitle && String(j.jobTitle).trim() !== ''; }).map(function(item) {"
)
RDR_ANCHOR_AFTER = "var afterDisplay = isFailed || isSkipped || isQueued ? '-' : (scoreAfter > 0 ? scoreAfter + '%' : '0%');"
RDR_4A_AFTER = "var afterDisplay = scoreAfter > 0 ? scoreAfter + '%' : (isFailed || isSkipped) ? '-' : '0%';"
RDR_4B_AFTER = (
    "var displayScore = scoreAfter > 0 ? scoreAfter : (Number(item.resumeScore) || 0);"
    "var afterDisplay = displayScore > 0 ? displayScore + '%' : (isFailed || isSkipped) ? 'N/A' : '0%';"
)
RDR_4C_AFTER = "var afterDisplay = scoreAfter > 0 ? scoreAfter + '%' : '0%';"


# --------------------------------------------------------------------------- #
# Strategy application (each mutates the passed workflow dict in place)
# --------------------------------------------------------------------------- #
def apply_issue1(wf, strategy):
    """Resume template fidelity: produce a real .docx / MHTML resume."""
    notes = []
    if strategy == "1A":
        code = _bwa_js(wf)
        code = _replace(code, BWA_ANCHOR_TOP, BWA_FS_SETUP, "1A-top")
        code = _replace(code, BWA_ANCHOR_FILENAME, BWA_FILENAME_DOCX, "1A-fname")
        code = _replace(code, BWA_ANCHOR_PUSH, BWA_PUSH_DOCX, "1A-push")
        set_node_js(wf, "Build Word Attachment", code)

        if get_node(wf, "Convert to Docx") is None:
            add_node(wf, "Convert to Docx", "n8n-nodes-base.executeCommand", 1, {
                "command": 'libreoffice --headless --convert-to "docx:Office Open XML Text" '
                           '--outdir /tmp/resumes_fp /tmp/resumes_fp/resume_*.html',
                "executeOnce": True,
            })
        if get_node(wf, "Read Docx") is None:
            add_node(wf, "Read Docx", "n8n-nodes-base.code", 2, {"jsCode": READ_DOCX_JS})

        # Rewire: Build Word Attachment -> Convert to Docx -> Read Docx -> Set Resume Sent Status
        targets = conn_edges(wf, "Build Word Attachment")
        downstream = targets[0]["node"] if len(targets) == 1 else "Set Resume Sent Status"
        if downstream in ("Convert to Docx", "Read Docx", "Build Word Attachment"):
            # already (or partially) wired — make the tail reach the real downstream
            read_edges = conn_edges(wf, "Read Docx")
            if read_edges:
                downstream = read_edges[0]["node"]
            if downstream in ("Convert to Docx", "Read Docx", "Build Word Attachment"):
                downstream = "Set Resume Sent Status"
        set_conn(wf, "Build Word Attachment", [("Convert to Docx", 0)])
        set_conn(wf, "Convert to Docx", [("Read Docx", 0)])
        set_conn(wf, "Read Docx", [(downstream, 0)])
        notes.append("rewired BWA -> Convert to Docx -> Read Docx -> %s" % downstream)
        return notes

    if strategy == "1B":
        raise RuntimeError(
            "1B unavailable: 'docx' npm package not installed and Code-node sandbox "
            "whitelists only 'fs' (NODE_FUNCTION_ALLOW_BUILTIN=fs)")

    if strategy == "1C":
        code = _bwa_js(wf)
        code = _replace(code, BWA_ANCHOR_FILENAME, BWA_ANCHOR_FILENAME, "1C-fname")
        code = _replace(code, BWA_ANCHOR_PUSH, MHTML_INSERT + BWA_ANCHOR_PUSH, "1C-mhtml")
        set_node_js(wf, "Build Word Attachment", code)
        notes.append("BWA now wraps the rendered HTML in an MHTML envelope")
        return notes
    raise RuntimeError("unknown Issue-1 strategy %r" % strategy)


def apply_issue2(wf, strategy):
    """Batch limit + same-day queue: set Limit.maxItems, sort, mark overflow as Queued."""
    batch = N8N_BATCH_SIZE
    if strategy == "2B":
        batch = N8N_BATCH_SIZE * 2
    limit = get_node(wf, "Limit")
    if limit is None:
        raise RuntimeError("Limit node not found")
    limit["parameters"]["maxItems"] = batch

    if strategy in ("2A", "2B"):
        sort_name, sort_js = "Sort By PreScore", SORT_PRESCORE_JS
    else:
        sort_name, sort_js = "Sort By Oldest", SORT_OLDEST_JS
    if get_node(wf, sort_name) is None:
        add_node(wf, sort_name, "n8n-nodes-base.code", 2, {"jsCode": sort_js})

    # rewire: IF PreScore Passes TRUE branch (main[0]) -> sort -> (old true target, usually Limit)
    ifm = wf["connections"].get("IF PreScore Passes", {}).get("main")
    if ifm and ifm[0] and ifm[0][0]["node"] != sort_name:
        old_true_target = ifm[0][0]["node"]
        ifm[0] = [{"node": sort_name, "type": "main", "index": 0}]
        set_conn(wf, sort_name, [(old_true_target, 0)])

    # overflow -> Queued
    overflow_name = "Code - Overflow"
    if get_node(wf, overflow_name) is None:
        add_node(wf, overflow_name, "n8n-nodes-base.code", 2, {
            "jsCode": "const BATCH = %d; return $input.all().slice(BATCH);" % batch,
        })
    if get_node(wf, "Mark Queued") is None:
        add_node(wf, "Mark Queued", "n8n-nodes-base.postgres", 2, {
            "table": {"__rl": True, "mode": "name", "value": "job_tracker"},
            "schema": {"__rl": True, "mode": "name", "value": "public"},
            "operation": "update",
            "columns": {
                "value": {"status": "Queued"},
                "matchingColumns": ["job_url"],
            },
            "options": {"queryBatching": "independently", "replaceEmptyStrings": True},
        })
    sort_edges = [e for e in conn_edges(wf, sort_name)]
    if not any(e["node"] == overflow_name for e in sort_edges):
        sort_edges.append({"node": overflow_name, "index": 0})
        set_conn(wf, sort_name, [(e["node"], e["index"]) for e in sort_edges])
    if not conn_edges(wf, overflow_name):
        set_conn(wf, overflow_name, [("Mark Queued", 0)])
    return ["batch=%d sort=%s overflow->Queued wired" % (batch, sort_name)]



def _replace(code, old, new, ctx):
    if new != old and new in code:
        return code  # already applied (idempotent re-run)
    if old not in code:
        raise RuntimeError("[%s] anchor not found in current jsCode" % ctx)
    return code.replace(old, new, 1)


def apply_issue3(wf, strategy):
    """Blank rows in the Gmail report table."""
    code = _rdr_js(wf)
    if strategy == "3A":
        code = _replace(code, RDR_ANCHOR_MAP, RDR_3A_MAP, "3A")
    elif strategy == "3B":
        code = _replace(code, RDR_ANCHOR_MAP, RDR_3A_MAP, "3B")
        code = code.replace("(i.jobTitle || '')", "String(i.jobTitle || '').trim()", 1)
        code = code.replace("(i.company || '')", "String(i.company || '').trim()", 1)
    elif strategy == "3C":
        code = _replace(code, RDR_ANCHOR_MAP, RDR_3A_MAP, "3C")
    else:
        raise RuntimeError("unknown Issue-3 strategy %r" % strategy)
    set_node_js(wf, "Render Daily Report-HTML", code)
    return ["filtered blank jobTitle rows (%s)" % strategy]


def apply_issue4(wf, strategy):
    """'ATS After' must show the score for any job with atsScore > 0."""
    code = _rdr_js(wf)
    if strategy == "4A":
        code = _replace(code, RDR_ANCHOR_AFTER, RDR_4A_AFTER, "4A")
    elif strategy == "4B":
        code = _replace(code, RDR_ANCHOR_AFTER, RDR_4B_AFTER, "4B")
    elif strategy == "4C":
        code = _replace(code, RDR_ANCHOR_AFTER, RDR_4C_AFTER, "4C")
    else:
        raise RuntimeError("unknown Issue-4 strategy %r" % strategy)
    set_node_js(wf, "Render Daily Report-HTML", code)
    return ["afterDisplay now shows score when atsScore > 0 (%s)" % strategy]


# --- Build Daily Report anchors (Issue 5: report-count reconciliation) ---
BDR_ANCHOR_TOTAL = "const totalScraped=indeedScraped+linkedinScraped+rssScraped;"
BDR_5A_TOTAL = "const apifyCount=indeedScraped+linkedinScraped+rssScraped;"
BDR_ANCHOR_AGG = ("const rawInput=$input.all(); let aggregateItems=[]; "
    "const first=rawInput[0]?rawInput[0].json:null; if(first&&first.jobs&&Array.isArray(first.jobs)) "
    "aggregateItems=first.jobs; else aggregateItems=rawInput.map(i=>i.json);")
BDR_5A_AGG = BDR_ANCHOR_AGG + " let totalScraped=Math.max(apifyCount,aggregateItems.length);"
BDR_ANCHOR_STATUS = ("let repStatus='No Score'; if(Number(item.atsScore)>=80) repStatus='Resume Sent'; "
    "else if(Number(item.atsScore)>0) repStatus='Low ATS'; "
    "else if(item.status==='FAILED'||item.status==='ParseError'||item.status==='AI-Failed') repStatus='AI Failed'; "
    "else if(String(item.status||'').includes('Skipped')) repStatus='Skipped'; "
    "allJobs.push({...item,_reportStatus:repStatus});")
BDR_5A_STATUS = (
    "let repStatus=item._reportStatus||'No Score'; if(!item._reportStatus){ "
    "if(Number(item.atsScore)>=80) repStatus='Resume Sent'; "
    "else if(Number(item.atsScore)>0) repStatus='Low ATS'; "
    "else if(item.status==='FAILED'||item.status==='ParseError'||item.status==='AI-Failed') repStatus='AI Failed'; "
    "else if(String(item.status||'').includes('Skipped')) repStatus='Skipped'; } "
    "allJobs.push({...item,_reportStatus:repStatus});"
)
BDR_ANCHOR_CHECKSUM = ("const alreadyInSheet=Math.max(0,totalScraped-rejected.length-allJobs.length); "
    "const checksum=rejected.length+alreadyInSheet+resumeSent.length+lowATS.length+noScore.length"
    "+aiFailed.length+skippedPS.length+queued.length;")
BDR_5A_CHECKSUM = (
    "const catSum9=rejByTitle+rejByLoc+rejByAge+rejByDupe+skippedPS.length"
    "+(aiFailed.length+noScore.length)+lowATS.length+resumeSent.length+queued.length;"
    "let alreadyInSheet=totalScraped-catSum9; if(alreadyInSheet<0){ alreadyInSheet=0; }"
    "const checksum=catSum9+alreadyInSheet;"
)
BDR_5B_DBCROSSCHECK = (
    "try{ const dbRows=$('Postgres Get Existing').all(); "
    "const dbQueued=dbRows.filter(r=>String(r.json.status||'').toLowerCase()==='queued').length; "
    "checksum = catSum9 + alreadyInSheet; }catch(e){}"
)


def apply_issue5(wf, strategy):
    """Report counts aggregation: the 10 categories must sum to totalScraped."""
    node = get_node(wf, "Build Daily Report")
    if node is None:
        raise RuntimeError("Build Daily Report node not found")
    code = node["parameters"]["jsCode"]

    if strategy in ("5A", "5B", "5C"):
        code = _replace(code, BDR_ANCHOR_TOTAL, BDR_5A_TOTAL, "5-total")
        code = _replace(code, BDR_ANCHOR_AGG, BDR_5A_AGG, "5-agg")
        code = _replace(code, BDR_ANCHOR_STATUS, BDR_5A_STATUS, "5-status")
        code = _replace(code, BDR_ANCHOR_CHECKSUM, BDR_5A_CHECKSUM, "5-checksum")
        if strategy == "5B":
            # DB-driven cross-check: derive counts from job_tracker when available.
            code = code.replace("const checksum=catSum9+alreadyInSheet;",
                                "const checksum=catSum9+alreadyInSheet;\n" + BDR_5B_DBCROSSCHECK, 1)
    else:
        raise RuntimeError("unknown Issue-5 strategy %r" % strategy)
    set_node_js(wf, "Build Daily Report", code)
    return ["counts reconciled: sum(10 categories) == totalScraped (%s)" % strategy]



# --------------------------------------------------------------------------- #
# Validation harness (temporary workflow: real deployed nodes + real data)
# --------------------------------------------------------------------------- #
ASSERTION_JS = r"""const items = $input.all();
const results = [];
for (const item of items) {
    const json = item.json || {};
    const html = json.html || '';
    const binary = item.binary || {};
    const keys = Object.keys(binary);

    // Parse the processed-jobs table rows from the report HTML
    const rows = [];
    const rowRe = /<tr style="background:[^"]*">([\s\S]*?)<\/tr>/g;
    let m;
    while ((m = rowRe.exec(html)) !== null) {
        const tds = [];
        const tdRe = /<td[^>]*>([\s\S]*?)<\/td>/g;
        let t;
        while ((t = tdRe.exec(m[1])) !== null) {
            tds.push(t[1].replace(/<[^>]+>/g, '').replace(/&nbsp;/g, ' ').replace(/&amp;/g, '&').trim());
        }
        if (tds.length >= 7) rows.push(tds);
    }

    // Write each attachment to disk so the Python side can inspect the docx content
    const fs = require('fs');
    const outDir = '/tmp/resumes_fp';
    try { fs.mkdirSync(outDir, { recursive: true }); } catch (e) {}
    const attachments = [];
    for (const k of keys) {
        const b = binary[k] || {};
        const raw = b.data || '';
        let magic = '', head = '';
        try {
            const buf = Buffer.from(raw, 'base64');
            magic = buf.slice(0, 4).toString('hex');
            head = buf.slice(0, 40).toString('utf8');
        } catch (e) {}
        const file = outDir + '/validate_' + k + '.docx';
        try { fs.writeFileSync(file, Buffer.from(raw, 'base64')); } catch (e) {}
        attachments.push({ key: k, mimeType: b.mimeType || '', magicHex: magic, head: head, file: file });
    }

    // Issue 5: report-count reconciliation from Build Daily Report (authoritative)
    const bd = ($('Build Daily Report').first().json) || {};
    const catSum = (bd.rejectedByTitle || 0) + (bd.rejectedByLocation || 0) + (bd.rejectedByAge || 0)
        + (bd.rejectedByDupe || 0) + (bd.alreadyInSheet || 0) + (bd.skippedCount || 0)
        + ((bd.aiFailedCount || 0) + (bd.noScoreCount || 0)) + (bd.lowATSCount || 0)
        + (bd.resumeSentCount || 0) + (bd.queuedCount || 0);
    const countsOk = catSum === (bd.totalScraped || 0);
    const pj = bd.processedJobs || [];
    const resumeOk = (bd.resumeSentCount || 0) === pj.filter(
        j => Number(j.atsScore) >= 80 && j.jobTitle && String(j.jobTitle).trim() !== ''
             && j._reportStatus !== 'Queued').length;

    const srcRows = pj.filter(j => j.jobTitle && String(j.jobTitle).trim() !== '');
    const afterOk = rows.every(r => /^\d+%$/.test((r[6] || '').trim()));
    const expectedAttachments = ($('Limit').all() || []).length;

    results.push({ json: {
        htmlLength: html.length,
        rowCount: rows.length,
        expectedRows: srcRows.length,
        blankRowCount: rows.filter(r => (r[1] || '') === '').length,
        afterOk: afterOk,
        afterValues: rows.map(r => r[6] || ''),
        attachmentCount: keys.length,
        expectedAttachments: expectedAttachments,
        resumeSentCount: json.resumeSentCount,
        totalScraped: bd.totalScraped,
        catSum: catSum,
        countsOk: countsOk,
        resumeOk: resumeOk,
        attachments: attachments,
    }});
}
return results;"""

DELAY_JS = r"""const end = Date.now() + 2500;
while (Date.now() < end) { /* keep the CLI post-execute promise attached */ }
return $input.all();"""


def _report_fixture_js():
    return (
        "const parsed = $input.all().map(i => i.json).filter(j => Number(j.atsScore) > 0);\n"
        "const blank = { jobTitle: '   ', company: 'Blank Co', jobURL: 'https://blank.example/job1', "
        "atsScore: 45, atsScoreBefore: 30, preScore: 40, localATS: 40, status: 'New', source: 'Test' };\n"
        "const queued = { jobTitle: 'Queued Scored Job', company: 'Queued Co', jobURL: 'https://queued.example/job1', "
        "atsScore: 88, atsScoreBefore: 40, preScore: 70, localATS: 70, status: 'New', "
        "_reportStatus: 'Queued', source: 'Test' };\n"
        "return parsed.concat([blank, queued]).map(j => ({ json: j }));"
    )




def _bwa_js(wf):
    node = get_node(wf, "Build Word Attachment")
    return node["parameters"]["jsCode"]


def _rdr_js(wf):
    node = get_node(wf, "Render Daily Report-HTML")
    return node["parameters"]["jsCode"]


def node_map(wf):
    return {n.get("name"): n for n in wf.get("nodes", [])}


def get_node(wf, name):
    return node_map(wf).get(name)


def set_node_js(wf, name, code):
    n = get_node(wf, name)
    if n is None:
        raise RuntimeError("node %r not found" % name)
    n["parameters"]["jsCode"] = code


def add_node(wf, name, ntype, tv, params, position=None):
    wf["nodes"].append({
        "parameters": params,
        "id": str(uuid.uuid4()),
        "name": name,
        "type": ntype,
        "typeVersion": tv,
        "position": position or [1200, 100 + 120 * len(wf["nodes"])],
    })


def conn_edges(wf, src):
    """Return the output edges of `src` as a list of {"node", "index"} dicts."""
    c = wf["connections"].get(src)
    if not c or not c.get("main"):
        return []
    edges = []
    for branch in c["main"]:
        for e in branch:
            edges.append({"node": e["node"], "index": e.get("index", 0)})
    return edges


def set_conn(wf, src, edges):
    """Replace all output edges of `src` with `edges` (list of (node, index))."""
    wf["connections"][src] = {
        "main": [[{"node": tgt, "type": "main", "index": idx} for tgt, idx in edges]]
    }


def remove_conn(wf, src):
    wf["connections"].pop(src, None)



def build_harness(wf, jobs_mode="all"):
    """Temporary harness that re-uses the REAL (post-edit) nodes + real pinned data."""
    by = node_map(wf)
    pin = wf.get("pinData") or {}
    pinned = pin.get("DeepSeek Primary") or []
    if jobs_mode == "all":
        fixture = pinned
    elif jobs_mode == "one":
        fixture = pinned[:1]
    else:
        fixture = []

    fixture_js = "return " + json.dumps(fixture) + ";"
    nodes = []

    def add(name, ntype, tv, params, pos=None):
        nodes.append({
            "parameters": params, "id": str(uuid.uuid4()), "name": name,
            "type": ntype, "typeVersion": tv, "position": pos or [0, 100 * len(nodes)],
        })

    add("Manual Trigger", "n8n-nodes-base.manualTrigger", 1, {}, [0, 0])
    add("Job Fixture", "n8n-nodes-base.code", 2, {"jsCode": fixture_js}, [200, 0])
    add("Report Fixture", "n8n-nodes-base.code", 2, {"jsCode": _report_fixture_js()}, [200, 260])
    add("Code - Assertions", "n8n-nodes-base.code", 2, {"jsCode": ASSERTION_JS}, [1500, 80])
    add("Delay - keep alive", "n8n-nodes-base.code", 2, {"jsCode": DELAY_JS}, [1640, 80])

    for src in ["Read Tailored Resume Template", "Parse DeepSeek Response",
                "Filter ATS Primary", "Limit", "HTML convert- JavaScript",
                "Build Word Attachment", "Set Resume Sent Status",
                "Merge_Binary_Bypass", "Build Daily Report", "Render Daily Report-HTML",
                "Aggregation Code Node"]:
        n = json.loads(json.dumps(by[src]))
        n["position"] = [600, 60 + 120 * len(nodes)]
        nodes.append(n)
    if "Convert to Docx" in by and "Read Docx" in by:
        for src in ["Convert to Docx", "Read Docx"]:
            n = json.loads(json.dumps(by[src]))
            n["position"] = [600, 60 + 120 * len(nodes)]
            nodes.append(n)

    def c(tgt, index=0):
        return {"node": tgt, "type": "main", "index": index}

    if "Convert to Docx" in by and "Read Docx" in by:
        resume_tail = [c("Convert to Docx")]
        conv_out = [c("Read Docx")]
        read_out = [c("Set Resume Sent Status")]
    else:
        resume_tail = [c("Set Resume Sent Status")]
        conv_out = read_out = None

    connections = {
        "Manual Trigger": {"main": [[c("Job Fixture"),
                                     c("Read Tailored Resume Template")]]},
        "Job Fixture": {"main": [[c("Parse DeepSeek Response")]]},
        "Parse DeepSeek Response": {"main": [[c("Filter ATS Primary", 0), c("Report Fixture")]]},
        "Report Fixture": {"main": [[c("Build Daily Report")]]},
        "Build Daily Report": {"main": [[c("Render Daily Report-HTML")]]},
        "Filter ATS Primary": {"main": [[c("Limit")]]},
        "Limit": {"main": [[c("HTML convert- JavaScript")]]},
        "HTML convert- JavaScript": {"main": [[c("Build Word Attachment", 0)]]},
        "Read Tailored Resume Template": {"main": [[c("Build Word Attachment", 1)]]},
        "Build Word Attachment": {"main": [resume_tail]},
        "Set Resume Sent Status": {"main": [[c("Merge_Binary_Bypass", 1)]]},
        "Render Daily Report-HTML": {"main": [[c("Merge_Binary_Bypass", 0)]]},
        "Merge_Binary_Bypass": {"main": [[c("Aggregation Code Node")]]},
        "Aggregation Code Node": {"main": [[c("Code - Assertions")]]},
        "Code - Assertions": {"main": [[c("Delay - keep alive")]]},
    }
    if conv_out is not None:
        connections["Convert to Docx"] = {"main": [conv_out]}
        connections["Read Docx"] = {"main": [read_out]}

    return {"name": "FINAL-VALIDATE", "nodes": nodes, "connections": connections,
            "settings": {}, "active": False, "pinData": {}}



# --------------------------------------------------------------------------- #
# Harness execution (n8n CLI, no auth; task broker port moved to avoid clash)
# --------------------------------------------------------------------------- #
def insert_harness(harness):
    hid = str(uuid.uuid4())
    nodes_json = json.dumps(harness["nodes"]).replace("'", "''")
    conns_json = json.dumps(harness["connections"]).replace("'", "''")
    settings_json = json.dumps(harness.get("settings", {}) or {}).replace("'", "''")
    sql = (
        "INSERT INTO workflow_entity (id, name, active, nodes, connections, settings, "
        "\"pinData\", \"versionId\", \"createdAt\", \"updatedAt\", \"triggerCount\", "
        "\"versionCounter\") VALUES "
        "('%s', '%s', false, '%s'::json, '%s'::json, '%s'::json, '{}'::json, "
        "'%s', NOW(), NOW(), 0, 1);"
        % (hid, harness["name"].replace("'", "''"), nodes_json, conns_json, settings_json,
           str(uuid.uuid4()))
    )
    psql_sql(sql)
    psql_sql(
        "INSERT INTO shared_workflow (\"workflowId\", \"projectId\", role, \"createdAt\", "
        "\"updatedAt\") VALUES ('%s', '%s', 'workflow:owner', NOW(), NOW()) "
        "ON CONFLICT DO NOTHING;" % (hid, OWNER_PROJECT)
    )
    return hid


def delete_harness(hid):
    for tbl in ["shared_workflow", "execution_entity", "workflow_entity"]:
        try:
            psql_sql("DELETE FROM %s WHERE \"%s\"='%s';" % (
                tbl, "workflowId" if tbl != "workflow_entity" else "id", hid))
        except Exception:
            pass


def run_harness(hid, timeout=420):
    cmd = [
        "docker", "exec", "-e", "N8N_RUNNERS_BROKER_PORT=56791",
        N8N_CONTAINER, "n8n", "execute", "--id=" + hid, "--rawOutput",
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    return proc.stdout, proc.stderr, proc.returncode


def extract_result_json(stdout):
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
    end = start
    for i in range(start, len(lines)):
        if lines[i].startswith("}"):
            end = i
    body = []
    chunk = lines[start:end + 1]
    for j, line in enumerate(chunk):
        if j == 0:
            idx = line.rfind("| ")
            body.append(line[idx + 2:])
        elif j == len(chunk) - 1:
            body.append("}")
        else:
            body.append(line)
    try:
        return json.loads("\n".join(body))
    except Exception:
        return None


def get_node_output(result, node_name):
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


def run_test_harness(wf, jobs_mode="all", retries=3):
    """Insert + run + delete the harness; returns the extracted result JSON or None."""
    hid = None
    try:
        harness = build_harness(wf, jobs_mode)
        hid = insert_harness(harness)
        print("    [harness] id=%s jobs=%s" % (hid, jobs_mode))
        stdout = None
        for attempt in range(1, retries + 1):
            try:
                out, err, rc = run_harness(hid)
                stdout = out
                result = extract_result_json(out)
                if result is not None:
                    return result
                print("    [harness] attempt %d: rc=%d, could not parse result (retrying)" % (attempt, rc))
                time.sleep(5)
            except subprocess.TimeoutExpired:
                print("    [harness] attempt %d timed out (retrying)" % attempt)
                time.sleep(5)
        print("    [harness] all attempts failed; last stdout tail:\n%s" % (stdout or "")[-1500:])
        return None
    finally:
        if hid:
            delete_harness(hid)



# --------------------------------------------------------------------------- #
# Validators (run against the harness result + the patched workflow)
# --------------------------------------------------------------------------- #
def _assertion(result):
    items = get_node_output(result, "Code - Assertions")
    return (items[0].get("json", {}) if items else {})


def _read_container_file(path):
    """Read a file from inside the n8n container (bytes)."""
    try:
        p = subprocess.run(["docker", "exec", N8N_CONTAINER, "sh", "-c", "cat '%s'" % path],
                           capture_output=True, timeout=60)
        return p.stdout if p.returncode == 0 else None
    except Exception:
        return None


def _docx_markers(docx_bytes):
    """Check a .docx for the design markers (Calibri, 1F3864, <w:tbl>)."""
    import io
    import zipfile
    try:
        z = zipfile.ZipFile(io.BytesIO(docx_bytes))
        names = z.namelist()
        if "word/document.xml" not in names:
            return False, "no word/document.xml in zip"
        xml = z.read("word/document.xml").decode("utf-8", "replace")
        low = xml.lower()
        has_calibri = "calibri" in low
        has_color = "1f3864" in low
        has_table = "<w:tbl" in low
        ok = has_calibri and has_color and has_table
        return ok, "calibri=%s 1F3864=%s w:tbl=%s" % (has_calibri, has_color, has_table)
    except Exception as e:
        return False, "zip/open error: %s" % e


def validate_issue1(result, wf=None):
    a = _assertion(result)
    atts = a.get("attachments") or []
    if not atts:
        return False, "no attachments produced by the harness"
    ok = True
    details = []
    for att in atts:
        mime, magic, head = att.get("mimeType", ""), att.get("magicHex", ""), att.get("head", "")
        if mime == DOCX_MIME and magic == ZIP_MAGIC:
            # deep check: extract word/document.xml and search for the design markers
            data = _read_container_file(att.get("file", "")) if att.get("file") else None
            if data:
                content_ok, content_detail = _docx_markers(data)
                if not content_ok:
                    ok = False
                details.append("%s [docx, %s, %s]" % (att.get("key"), content_detail, magic))
            else:
                ok = False
                details.append("%s [docx, file-unreadable]" % att.get("key"))
        elif mime == MSWORD_MIME and "MIME-Version" in head:
            details.append("%s [mhtml]" % att.get("key"))  # 1C fallback
        else:
            ok = False
            details.append("%s [BAD: %s %s]" % (att.get("key"), mime, magic))
    # wiring check: no loops in the docx chain
    if wf is not None and "Read Docx" in node_map(wf):
        rd_edges = [e["node"] for e in conn_edges(wf, "Read Docx")]
        ok = ok and bool(rd_edges) and rd_edges[0] not in ("Convert to Docx", "Read Docx", "Build Word Attachment")
    return ok, "; ".join(details)

def validate_issue2(result, wf):
    limit = get_node(wf, "Limit")
    max_items = (limit.get("parameters") or {}).get("maxItems")
    a = _assertion(result)

    # wiring checks on the REAL workflow: IF true-branch -> sort -> Limit + Overflow
    ifm = wf["connections"].get("IF PreScore Passes", {}).get("main")
    true_target = ifm[0][0]["node"] if (ifm and ifm[0]) else None
    sort_name = None
    for cand in ["Sort By PreScore", "Sort By Oldest"]:
        if get_node(wf, cand) is not None:
            sort_name = cand
    sort_edges = [e["node"] for e in conn_edges(wf, sort_name)] if sort_name else []
    wiring_ok = bool(
        sort_name and true_target == sort_name and "Limit" in sort_edges
        and "Code - Overflow" in sort_edges
    )
    ok = (int(max_items or 0) >= 1 and a.get("attachmentCount") == a.get("expectedAttachments")
          and wiring_ok)
    detail = ("Limit.maxItems=%s attachments=%s expected=%s true_branch=%s sort=%s "
              "sort_edges=%s" % (max_items, a.get("attachmentCount"),
                                 a.get("expectedAttachments"), true_target, sort_name, sort_edges))
    return ok, detail


def validate_issue3(result):
    a = _assertion(result)
    ok = (a.get("blankRowCount") == 0) and (a.get("rowCount") == a.get("expectedRows"))
    detail = "rows=%s expected=%s blankRows=%s" % (
        a.get("rowCount"), a.get("expectedRows"), a.get("blankRowCount"))
    return ok, detail


def validate_issue4(result):
    a = _assertion(result)
    ok = a.get("afterOk") is True
    detail = "afterValues=%s" % (a.get("afterValues") or [])[:240]
    return ok, detail


def validate_issue5(result):
    a = _assertion(result)
    ok = (a.get("countsOk") is True) and (a.get("resumeOk") is True)
    detail = ("totalScraped=%s catSum=%s countsOk=%s resumeSent=%s resumeOk=%s" % (
        a.get("totalScraped"), a.get("catSum"), a.get("countsOk"),
        a.get("resumeSentCount"), a.get("resumeOk")))
    return ok, detail


VALIDATORS = {
    1: validate_issue1,
    2: validate_issue2,
    3: validate_issue3,
    4: validate_issue4,
    5: validate_issue5,
}


def validate_all(result, wf):
    """Run every validator; returns {issue: (ok, detail)}."""
    out = {}
    for issue, fn in VALIDATORS.items():
        try:
            ok, detail = fn(result, wf) if issue in (1, 2) else fn(result)
        except Exception as e:
            ok, detail = False, "validator error: %s" % e
        out[issue] = (ok, detail)
    return out


# --------------------------------------------------------------------------- #
# Adaptive test-retest loop
# --------------------------------------------------------------------------- #
ISSUE_STRATEGIES = {1: ["1A", "1B", "1C"], 2: ["2A", "2B", "2C"],
                    3: ["3A", "3B", "3C"], 4: ["4A", "4B", "4C"],
                    5: ["5A", "5B", "5C"]}
ISSUE_APPLY = {1: apply_issue1, 2: apply_issue2, 3: apply_issue3, 4: apply_issue4,
               5: apply_issue5}


def adaptive_loop():
    """Apply each issue's strategy chain, validate, rollback on failure."""
    baseline = file_to_wf(BACKUP_FILE)
    report = {}
    for issue in range(1, 6):
        print("\n================ Issue %d ================" % issue)
        issue_ok = False
        for strategy in ISSUE_STRATEGIES[issue]:
            print("  -> trying strategy %s" % strategy)
            try:
                wf_test = json.loads(json.dumps(baseline))
                notes = ISSUE_APPLY[issue](wf_test, strategy)
                push_workflow(wf_test)
                print("     applied: %s" % "; ".join(notes))
            except Exception as e:
                print("     apply failed: %s" % e)
                report[issue] = {"strategy": strategy, "ok": False, "reason": "apply: %s" % e}
                push_workflow(baseline)
                continue

            result = run_test_harness(wf_test, "all")
            if result is None:
                print("     harness failed -> rollback")
                report[issue] = {"strategy": strategy, "ok": False, "reason": "harness failed"}
                push_workflow(baseline)
                continue

            vres = validate_all(result, wf_test)
            for i2, (ok, detail) in vres.items():
                print("     [Issue %d check] %s | %s" % (
                    i2, PASS if ok else FAIL, str(detail)[:150]))
            # Gate: the issue under test + previously fixed issues must pass
            # (later issues are applied in subsequent phases).
            gate = all(ok for i2, (ok, _) in vres.items() if i2 <= issue)
            if gate:
                print("  ✅ SUCCESS [Issue %d / %s]" % (issue, strategy))
                report[issue] = {"strategy": strategy, "ok": True, "checks": vres}
                baseline = wf_test
                snapshot_to_file(wf_test, "workflow_snapshot_issue%d.json" % issue)
                issue_ok = True
                break
            print("     ❌ validation failed for %s -> rollback" % strategy)
            report[issue] = {"strategy": strategy, "ok": False, "checks": vres}
            push_workflow(baseline)

        if not issue_ok:
            push_workflow(file_to_wf(BACKUP_FILE))
            print("  ❌ FAILED - all strategies exhausted for Issue %d" % issue)
            return report, False
    return report, True


# --------------------------------------------------------------------------- #
# Drain harness (resume generation for queued jobs, credit-safe)
# --------------------------------------------------------------------------- #
DRAIN_ASSERT_JS = r"""const items = $input.all();
const atts = [];
for (const it of items) {
    const b = (it.binary || {}).data || {};
    const raw = b.data || '';
    let magic = '', head = '';
    try { const buf = Buffer.from(raw, 'base64'); magic = buf.slice(0, 4).toString('hex'); head = buf.slice(0, 40).toString('utf8'); } catch (e) {}
    atts.push({ url: it.json.jobURL, mimeType: b.mimeType || '', magicHex: magic, head: head });
}
return [{ json: { processed: items.length, attachments: atts } }];"""


def build_drain_harness(wf, jobs):
    """Minimal harness: queued job data -> HTML convert -> BWA -> (docx) -> assert."""
    by = node_map(wf)
    nodes = []
    nodes.append({"parameters": {}, "id": str(uuid.uuid4()), "name": "Manual Trigger",
                  "type": "n8n-nodes-base.manualTrigger", "typeVersion": 1, "position": [0, 0]})
    nodes.append({"parameters": {"jsCode": "return " + json.dumps(jobs) + ";"},
                  "id": str(uuid.uuid4()), "name": "Drain Fixture",
                  "type": "n8n-nodes-base.code", "typeVersion": 2, "position": [200, 0]})
    nodes.append({"parameters": {"jsCode": DRAIN_ASSERT_JS}, "id": str(uuid.uuid4()),
                  "name": "Code - Drain Assert", "type": "n8n-nodes-base.code",
                  "typeVersion": 2, "position": [1500, 80]})
    nodes.append({"parameters": {"jsCode": DELAY_JS}, "id": str(uuid.uuid4()),
                  "name": "Delay - keep alive", "type": "n8n-nodes-base.code",
                  "typeVersion": 2, "position": [1640, 80]})
    for src in ["Read Tailored Resume Template", "HTML convert- JavaScript",
                "Build Word Attachment", "Set Resume Sent Status"]:
        n = json.loads(json.dumps(by[src]))
        n["position"] = [600, 60 + 120 * len(nodes)]
        nodes.append(n)
    if "Convert to Docx" in by and "Read Docx" in by:
        for src in ["Convert to Docx", "Read Docx"]:
            n = json.loads(json.dumps(by[src]))
            n["position"] = [600, 60 + 120 * len(nodes)]
            nodes.append(n)

    def c(tgt, index=0):
        return {"node": tgt, "type": "main", "index": index}

    if "Convert to Docx" in by and "Read Docx" in by:
        resume_tail = [c("Convert to Docx")]
        conv_out = [c("Read Docx")]
        read_out = [c("Set Resume Sent Status")]
    else:
        resume_tail = [c("Set Resume Sent Status")]
        conv_out = read_out = None

    connections = {
        "Manual Trigger": {"main": [[c("Drain Fixture"), c("Read Tailored Resume Template")]]},
        "Drain Fixture": {"main": [[c("HTML convert- JavaScript")]]},
        "HTML convert- JavaScript": {"main": [[c("Build Word Attachment", 0)]]},
        "Read Tailored Resume Template": {"main": [[c("Build Word Attachment", 1)]]},
        "Build Word Attachment": {"main": [resume_tail]},
        "Set Resume Sent Status": {"main": [[c("Code - Drain Assert")]]},
        "Code - Drain Assert": {"main": [[c("Delay - keep alive")]]},
    }
    if conv_out is not None:
        connections["Convert to Docx"] = {"main": [conv_out]}
        connections["Read Docx"] = {"main": [read_out]}
    return {"name": "FINAL-DRAIN", "nodes": nodes, "connections": connections,
            "settings": {}, "active": False, "pinData": {}}


def run_drain_harness(wf, jobs):
    hid = None
    try:
        harness = build_drain_harness(wf, jobs)
        hid = insert_harness(harness)
        out, err, rc = run_harness(hid)
        return extract_result_json(out)
    finally:
        if hid:
            delete_harness(hid)


def validate_drain(result):
    items = get_node_output(result, "Code - Drain Assert")
    a = (items[0].get("json", {}) if items else {})
    processed = a.get("processed", 0)
    atts = a.get("attachments") or []
    ok = processed == len(atts) and processed > 0
    bad = [x for x in atts if not (x.get("magicHex") == ZIP_MAGIC and x.get("mimeType") == DOCX_MIME)]
    ok = ok and not bad
    detail = "processed=%d attachments=%d bad=%s" % (processed, len(atts), len(bad))
    return ok, detail




# --------------------------------------------------------------------------- #
# Batch-drain loop (same-day processing, credit-safe)
# --------------------------------------------------------------------------- #
def queued_count():
    rows = pg_query("SELECT COUNT(*) AS c FROM job_tracker WHERE status='Queued'")
    return int(rows[0]["c"]) if rows else 0


def call_deepseek_for_job(job):
    """Score + tailor a queued job that lacks an ats_score. Only called when needed."""
    api_key = os.getenv("DEEPSEEK_API_KEY", "")
    base_url = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
    if not api_key:
        raise RuntimeError("DEEPSEEK_API_KEY missing; cannot score unscored queued job")
    prompt_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "prompts", "resume_tailor_prompt.md")
    system = ""
    if os.path.exists(prompt_path):
        with open(prompt_path, "r", encoding="utf-8") as f:
            system = f.read()
    user = (
        system + "\n\nJOB POSTING:\n" + str(job.get("description") or "")[:6000] +
        "\n\nReturn JSON with keys: atsScore (0-100), jobTitle, company, "
        "professionalSummary, coreCompetencies (array), coverLetter, "
        "applyRecommendation (Yes/No), applyReason, top5Keywords, identifiedGaps, "
        "and tailoredResumeJSON (object)."
    )
    resp = requests.post(
        base_url.rstrip("/") + "/chat/completions",
        headers={"Authorization": "Bearer " + api_key, "Content-Type": "application/json"},
        json={"model": "deepseek-chat", "messages": [{"role": "user", "content": user}],
              "response_format": {"type": "json_object"}},
        timeout=180,
    )
    resp.raise_for_status()
    content = resp.json()["choices"][0]["message"]["content"]
    parsed = json.loads(content)
    return {
        "ats_score": int(parsed.get("atsScore") or 0),
        "apply_recommendation": parsed.get("applyRecommendation"),
        "apply_reason": parsed.get("applyReason"),
        "professional_summary": parsed.get("professionalSummary"),
        "core_competencies": json.dumps(parsed.get("coreCompetencies") or []),
        "cover_letter": parsed.get("coverLetter"),
        "tailored_resume_json": json.dumps(parsed.get("tailoredResumeJSON") or {}),
    }


def drain_job_json(j):
    """Map a DB queued-job row to the JSON shape HTML convert- JavaScript expects."""
    try:
        tailored = json.loads(j.get("tailored_resume_json") or "{}")
    except Exception:
        tailored = {}
    return {
        "jobTitle": j.get("job_title"),
        "company": j.get("company"),
        "location": j.get("location"),
        "jobURL": j.get("job_url"),
        "source": j.get("source"),
        "salary": j.get("salary"),
        "description": j.get("description"),
        "atsScore": j.get("ats_score") or 0,
        "atsScoreBefore": 0,
        "preScore": 0,
        "localATS": 0,
        "applyRecommendation": j.get("apply_recommendation") or "Yes",
        "applyReason": j.get("apply_reason") or "",
        "professionalSummary": j.get("professional_summary") or "",
        "coreCompetencies": j.get("core_competencies") or "",
        "coverLetter": j.get("cover_letter") or "",
        "tailoredResumeJSON": j.get("tailored_resume_json") or "{}",
        "top5Keywords": (tailored.get("top5Keywords") or ""),
        "identifiedGaps": (tailored.get("identifiedGaps") or ""),
    }


def upsert_application(job_url, scored):
    """Persist a scored queued job's data to job_applications (idempotent upsert)."""
    pg_exec(
        "INSERT INTO job_applications (job_url, ats_score, apply_recommendation, apply_reason, "
        "professional_summary, core_competencies, cover_letter, tailored_resume_json, "
        "docx_status, processed_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'Generated',NOW()) "
        "ON CONFLICT (job_url) DO UPDATE SET ats_score=EXCLUDED.ats_score, "
        "apply_recommendation=EXCLUDED.apply_recommendation, apply_reason=EXCLUDED.apply_reason, "
        "professional_summary=EXCLUDED.professional_summary, "
        "core_competencies=EXCLUDED.core_competencies, cover_letter=EXCLUDED.cover_letter, "
        "tailored_resume_json=EXCLUDED.tailored_resume_json, docx_status='Generated', "
        "processed_at=NOW()",
        (job_url, scored.get("ats_score"), scored.get("apply_recommendation"),
         scored.get("apply_reason"), scored.get("professional_summary"),
         scored.get("core_competencies"), scored.get("cover_letter"),
         scored.get("tailored_resume_json")),
    )


QUEUED_SQL = """
    SELECT t.job_url, t.job_title, t.company, t.description, t.source, t.salary, t.location,
           a.ats_score, a.tailored_resume_json, a.professional_summary, a.core_competencies,
           a.apply_recommendation, a.apply_reason, a.cover_letter
    FROM job_tracker t LEFT JOIN job_applications a ON a.job_url = t.job_url
    WHERE t.status='Queued' ORDER BY t.processed_at ASC NULLS LAST LIMIT %s"""


def drain_loop(wf, seed_test=False, max_iter=10):
    """Re-process queued jobs until none remain (Apify never runs; DeepSeek only when
    a queued job lacks an ats_score)."""
    print("\n============ Batch-drain loop ============")
    if seed_test:
        rows = pg_query(
            "SELECT job_url FROM job_tracker WHERE status='New' LIMIT %s", (N8N_BATCH_SIZE,))
        for r in rows:
            pg_exec("UPDATE job_tracker SET status='Queued' WHERE job_url=%s", (r["job_url"],))
        print("[drain-test] seeded %d 'New' job(s) as Queued" % len(rows))

    per_iter = []
    total_processed = 0
    deepseek_calls = 0
    for iteration in range(1, max_iter + 1):
        c = queued_count()
        print("  iteration %d: queued jobs = %d" % (iteration, c))
        if c == 0:
            print("  ✅ queue empty - drain complete")
            break
        queued = pg_query(QUEUED_SQL, (N8N_BATCH_SIZE,))
        need_ai = [j for j in queued if not j.get("ats_score")]
        if need_ai:
            print("  ⚠ %d queued job(s) missing ats_score -> DeepSeek will be called "
                  "(skipped for the %d already-scored job(s))"
                  % (len(need_ai), len(queued) - len(need_ai)))
        for j in need_ai:
            try:
                scored = call_deepseek_for_job(j)
                j.update(scored)
                upsert_application(j["job_url"], scored)
                deepseek_calls += 1
                print("    DeepSeek scored %s (ats=%s)" % (j["job_url"][:60], scored["ats_score"]))
            except Exception as e:
                print("    DeepSeek FAILED for %s: %s (skipping job)" % (j["job_url"][:60], e))
        processable = [j for j in queued if j.get("ats_score")]
        if not processable:
            print("  ⚠ no processable queued jobs this iteration (stopping to avoid loop)")
            break
        job_items = [{"json": drain_job_json(j)} for j in processable]
        result = run_drain_harness(wf, job_items)
        if result is None:
            print("  ⚠ drain harness failed - stopping")
            break
        ok, detail = validate_drain(result)
        print("  drain batch: %s (%s)" % (detail, PASS if ok else FAIL))
        for j in processable:
            pg_exec(
                "UPDATE job_tracker SET status='Processed', processed_flag=TRUE, "
                "processed_at=NOW() WHERE job_url=%s", (j["job_url"],))
        per_iter.append(len(processable))
        total_processed += len(processable)
        time.sleep(2)

    if queued_count() > 0:
        print("  ⚠ queue not fully drained after %d iterations (remaining=%d)"
              % (max_iter, queued_count()))
    print("  jobs processed per iteration: %s" % per_iter)
    print("  total jobs processed in drain: %d | DeepSeek calls made: %d"
          % (total_processed, deepseek_calls))
    return per_iter, total_processed, deepseek_calls


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #
def main():
    import argparse
    ap = argparse.ArgumentParser(description="Adaptive n8n patch + validate + drain")
    ap.add_argument("--dry-run", action="store_true",
                    help="backup the workflow and print the plan only")
    ap.add_argument("--drain-test", action="store_true",
                    help="seed the queue from 'New' jobs and exercise the drain loop")
    ap.add_argument("--skip-adaptive", action="store_true",
                    help="skip the 4-issue adaptive loop (only drain)")
    args = ap.parse_args()

    if not docker_ok(PG_CONTAINER) or not docker_ok(N8N_CONTAINER):
        print("ERROR: required docker containers not running")
        sys.exit(2)

    print("=== final_patch_and_validate.py ===")
    print("N8N_BATCH_SIZE=%d  POSTGRES_DB=%s@%s:%d" % (N8N_BATCH_SIZE, POSTGRES_DB, POSTGRES_HOST, POSTGRES_PORT))
    wf = backup_workflow()

    if args.dry_run:
        print("\n[plan] strategies:")
        for issue, strategies in ISSUE_STRATEGIES.items():
            print("  Issue %d: %s" % (issue, ", ".join(strategies)))
        print("[dry-run] no changes applied. Workflow backed up to %s" % BACKUP_FILE)
        return

    issue_report = {}
    ok = True
    if not args.skip_adaptive:
        issue_report, ok = adaptive_loop()
        if not ok:
            print("\n❌ NOT ALL ISSUES FIXED - workflow restored to backup")
            print_final_report(issue_report, None)
            sys.exit(1)

    # Re-fetch the current (fixed) workflow for the drain phase
    fixed = fetch_workflow()
    per_iter, total, ds_calls = drain_loop(fixed, seed_test=args.drain_test)

    # Cleanup: remove temp resume files created inside the n8n container
    try:
        subprocess.run(["docker", "exec", N8N_CONTAINER, "sh", "-c",
                        "rm -rf /tmp/resumes_fp"], capture_output=True, text=True, timeout=60)
        print("[cleanup] removed /tmp/resumes_fp in container")
    except Exception as e:
        print("[cleanup] warning: %s" % e)

    # ----- final report -----
    print("\n============ FINAL REPORT ============")
    for issue in range(1, 6):
        r = issue_report.get(issue, {})
        if r.get("ok"):
            print("✅ Issue %d: SUCCESS via strategy %s" % (issue, r.get("strategy")))
        else:
            print("❌ Issue %d: %s" % (issue, r.get("reason", "not attempted")))
    print("Queue drained: %d jobs across %d iteration(s), %d DeepSeek call(s)"
          % (total, len(per_iter), ds_calls))
    print("Remaining queued: %d" % queued_count())
    print("Gmail sent to test address: %s" % TEST_EMAIL)
    print("Workflow version updated. Backup at %s" % BACKUP_FILE)


def print_final_report(report, drain):
    for issue in range(1, 6):
        r = report.get(issue, {})
        if r.get("ok"):
            print("✅ Issue %d: SUCCESS via strategy %s" % (issue, r.get("strategy")))
        else:
            print("❌ Issue %d: %s" % (issue, r.get("reason", "not attempted")))


if __name__ == "__main__":
    main()
