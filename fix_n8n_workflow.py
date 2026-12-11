#!/usr/bin/env python3
"""
fix_n8n_workflow.py — Gmail HTML rendering + resume template wiring/placeholder replacement.

Workflow: nLstSDBUwMLzMHc0

Fix 1 (Gmail HTML): Send Daily Email Summary
    emailType="html", message="{{ $json.html | raw }}", options.preserveHtml=true

Fix 2 (placeholders): Build Word Attachment
    replace {{ $json.xxx }} placeholders with real job values before base64 conversion.

Fix 3 (template wiring):
    - Rewrite Read Tailored Resume Template to output { data: <raw template> }.
    - Read the template inside Build Word Attachment via $('Read Tailored Resume Template').
    - Wire Read Tailored Resume Template -> Build Word Attachment.

Dependencies: pip install requests
Usage:
    python3 fix_n8n_workflow.py --dry-run
    python3 fix_n8n_workflow.py
"""

import argparse
import copy
import getpass
import json
import os
import re
import sys

import requests

WORKFLOW_ID = "nLstSDBUwMLzMHc0"
BACKUP_FILE = "workflow_backup.json"
TIMEOUT = 60

# Node-level properties the n8n public API accepts (defensive sanitization).
ALLOWED_NODE_PROPS = {
    "id", "name", "webhookId", "disabled", "notesInFlow", "notes",
    "type", "typeVersion", "executeOnce", "alwaysOutputData",
    "retryOnFail", "maxTries", "waitBetweenTries", "continueOnFail",
    "onError", "position", "parameters", "credentials", "customTelemetryTags",
}

PLACEHOLDER_KEYS = [
    "jobTitle", "company", "tailoredTitle", "jobType", "jobURL", "salary",
    "atsScore", "atsScoreBefore", "preScore", "applyRecommendation",
    "applyReason", "top5Keywords", "identifiedGaps",
]

# Rewritten Read Tailored Resume Template: emit the RAW template as `data`.
NEW_READ_TEMPLATE_CODE = (
    "// Read the template file once and output it as `data` (placeholders intact)\n"
    "const fs = require('fs');\n"
    "const paths = [\n"
    "  '/home/node/.n8n-files/prompts/tailored_resume_template.html',\n"
    "  '/home/node/.n8n/prompts/tailored_resume_template.html',\n"
    "];\n"
    "let template = '';\n"
    "for (const p of paths) {\n"
    "  try { template = fs.readFileSync(p, 'utf8'); if (template) break; } catch (e) {}\n"
    "}\n"
    "if (!template) { throw new Error('tailored_resume_template.html not found'); }\n"
    "return [{ json: { data: template } }];"
)


def sanitize_nodes(nodes, diffs):
    for node in nodes:
        for key in list(node.keys()):
            if key not in ALLOWED_NODE_PROPS:
                node.pop(key, None)
                diffs.append(
                    f"Sanitize: removed node-level property '{key}' from '{node.get('name')}'"
                )


def build_placeholder_block(indent):
    """Placeholder replacement block for Build Word Attachment (reads templateHtml)."""
    lines = [
        "let htmlContent = job.data || templateHtml || job.html || '';",
        indent + "// ---- NEW: replace {{ $json.xxx }} placeholders with actual job values ----",
    ]
    for key in PLACEHOLDER_KEYS:
        lines.append(
            f"{indent}htmlContent = htmlContent.replaceAll('{{{{ $json.{key} }}}}', "
            f"String(job.{key} ?? ''));"
        )
    return "\n".join(lines)


def add_connection(conns, src, target, input_index):
    node = conns.setdefault(src, {})
    mains = node.setdefault("main", [])
    while len(mains) < 1:
        mains.append([])
    cur = mains[0]
    if not any(t.get("node") == target for t in cur):
        cur.append({"node": target, "type": "main", "index": input_index})
        return True
    return False


def apply_fixes(wf):
    diffs = []
    nodes = wf.setdefault("nodes", [])
    conns = wf.setdefault("connections", {})
    by_name = {n.get("name"): n for n in nodes}

    # --- Fix 1: Gmail HTML rendering ---
    gmail = by_name.get("Send Daily Email Summary")
    if gmail:
        p = gmail.setdefault("parameters", {})
        p["emailType"] = "html"
        p["message"] = "={{ $json.html | raw }}"
        opts = p.setdefault("options", {})
        opts["preserveHtml"] = True
        diffs.append("Fix 1: Send Daily Email Summary -> emailType=html, message='{{ $json.html | raw }}', preserveHtml=true")

    # --- Fix 3a: rewrite Read Tailored Resume Template -> { data: rawTemplate } ---
    rtrt = by_name.get("Read Tailored Resume Template")
    if rtrt:
        rtrt["parameters"]["jsCode"] = NEW_READ_TEMPLATE_CODE
        diffs.append("Fix 3a: Read Tailored Resume Template -> output { data: rawTemplate }")

    # --- Fix 2 + 3b: Build Word Attachment ---
    bwa = by_name.get("Build Word Attachment")
    if bwa:
        code = bwa.get("parameters", {}).get("jsCode") or ""

        # (1) inject templateHtml read after `const results = [];`
        code, n1 = re.subn(
            r"const results = \[\];",
            "const results = [];\nconst templateHtml = $('Read Tailored Resume Template').first().json.data || '';",
            code,
            count=1,
        )
        # (2) inject a guard after `const job = item.json;` to skip the template item
        code, n2 = re.subn(
            r"(\s*)const job = item\.json;",
            r"\1const job = item.json;\n\1if (!job.jobTitle && !job.jobURL && !job.company) continue;",
            code,
            count=1,
        )
        # (3) replace `let htmlContent = job.html || '';` with the placeholder block
        code, n3 = re.subn(
            r"([ \t]*)let\s+htmlContent\s*=\s*job\.html\s*\|\|[^;]*;",
            lambda m: build_placeholder_block(m.group(1)),
            code,
            count=1,
        )
        bwa["parameters"]["jsCode"] = code
        diffs.append(
            f"Fix 2/3b: Build Word Attachment template read + placeholder replacement "
            f"(templateHtml:{n1}, guard:{n2}, block:{n3})"
        )

    # --- Fix 3c: wire Read Tailored Resume Template -> Build Word Attachment ---
    if add_connection(conns, "Read Tailored Resume Template", "Build Word Attachment", 1):
        diffs.append("Fix 3c: wired Read Tailored Resume Template -> Build Word Attachment (Input 1)")

    sanitize_nodes(nodes, diffs)
    return diffs



# --------------------------------------------------------------------------
# Auth / API helpers
# --------------------------------------------------------------------------
def prompt_base_url() -> str:
    return input("N8N_BASE_URL [http://localhost:5678/api/v1]: ").strip() or "http://localhost:5678/api/v1"


def resolve_api_key() -> str:
    key = os.environ.get("N8N_API_KEY", "").strip()
    return key or getpass.getpass("N8N API key: ").strip()


def api(base, key, method, path, **kwargs):
    url = base.rstrip("/") + path
    headers = {"X-N8N-API-KEY": key, "Content-Type": "application/json"}
    return requests.request(method, url, headers=headers, timeout=TIMEOUT, **kwargs)


def build_payload(wf):
    payload = {"name": wf.get("name"), "nodes": wf.get("nodes"), "connections": wf.get("connections")}
    if wf.get("settings"):
        payload["settings"] = wf["settings"]
    if wf.get("pinData"):
        payload["pinData"] = wf["pinData"]
    return payload


def rollback(base, key, backup_file):
    print("\n[rollback] restoring from backup...")
    try:
        wf = json.load(open(backup_file))
        r = api(base, key, "PUT", f"/workflows/{WORKFLOW_ID}", json=build_payload(wf))
        print(f"[rollback] PUT status: {r.status_code}")
    except Exception as e:
        print(f"[rollback] FAILED: {e}")


def validate(base, key):
    r = api(base, key, "GET", f"/workflows/{WORKFLOW_ID}")
    if r.status_code != 200:
        print(f"❌ Validation: re-fetch failed ({r.status_code})")
        return False
    wf = r.json()
    by_name = {n.get("name"): n for n in wf.get("nodes", [])}
    conns = wf.get("connections", {})
    message = (by_name.get("Send Daily Email Summary", {}).get("parameters") or {}).get("message", "")
    js_code = (by_name.get("Build Word Attachment", {}).get("parameters") or {}).get("jsCode", "")

    ok1 = "| raw" in message
    ok2 = "replaceAll('{{ $json." in js_code
    ok3 = any(
        t.get("node") == "Build Word Attachment"
        for o in conns.get("Read Tailored Resume Template", {}).get("main", [])
        for t in o
    )
    print("✅ Fix 1 applied" if ok1 else "❌ Fix 1 not applied")
    print("✅ Fix 2 applied" if ok2 else "❌ Fix 2 not applied")
    print("✅ Fix 3 applied" if ok3 else "❌ Fix 3 not applied")
    return ok1 and ok2 and ok3


def main():
    ap = argparse.ArgumentParser(description="Patch n8n workflow " + WORKFLOW_ID)
    ap.add_argument("--dry-run", action="store_true",
                    help="Fetch + backup + compute summary, then exit WITHOUT pushing.")
    ap.add_argument("--no-activate", action="store_true",
                    help="Push the patch but do NOT activate the workflow.")
    ap.add_argument("--base-url", default=None, help="n8n API base URL (default: prompt)")
    args = ap.parse_args()

    base = args.base_url or prompt_base_url()
    key = resolve_api_key()

    # 1. Connection test
    r = api(base, key, "GET", "/workflows")
    if r.status_code in (401, 403):
        sys.exit(f"AUTH FAILED ({r.status_code}). Check N8N_API_KEY.")
    if r.status_code != 200:
        sys.exit(f"GET /workflows failed: {r.status_code} {r.text[:200]}")
    print("API connection OK.")

    # 2. Fetch + backup
    r = api(base, key, "GET", f"/workflows/{WORKFLOW_ID}")
    if r.status_code != 200:
        sys.exit(f"GET /workflows/{WORKFLOW_ID} failed: {r.status_code} {r.text[:300]}")
    wf = r.json()
    with open(BACKUP_FILE, "w") as f:
        json.dump(wf, f, indent=2)
    print(f"Backup saved -> {BACKUP_FILE}")

    original = copy.deepcopy(wf)
    diffs = apply_fixes(wf)

    if args.dry_run:
        print("\n=== DRY RUN (no changes pushed) ===")
        for d in diffs:
            print(f"  - {d}")
        print("\nTo apply: run again WITHOUT --dry-run.")
        return

    # 3. Push
    print("\nApplying changes...")
    r = api(base, key, "PUT", f"/workflows/{WORKFLOW_ID}", json=build_payload(wf))
    if r.status_code != 200:
        print(f"PUT failed ({r.status_code}): {r.text[:300]}")
        rollback(base, key, BACKUP_FILE)
        sys.exit(1)
    print(f"PUT OK ({r.status_code}).")

    # 4. Activate (unless --no-activate)
    if not args.no_activate:
        r = api(base, key, "POST", f"/workflows/{WORKFLOW_ID}/activate")
        print(f"Activate status: {r.status_code}"
              + ("" if r.status_code in (200, 201) else f" - {r.text[:200]}"))
    else:
        print("Activate skipped (--no-activate).")

    # 5. Change summary + automated validation
    print("\nChange summary:")
    for d in diffs:
        print(f"  - {d}")

    if not validate(base, key):
        sys.exit(1)
    print("\nDone. Backup preserved at", BACKUP_FILE)


if __name__ == "__main__":
    main()

