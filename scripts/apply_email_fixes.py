#!/usr/bin/env python3
"""Apply the email/template fixes to workflow nLstSDBUwMLzMHc0 and push to the live DB.

Fixes:
  Fix 1 - Aggregation Code Node: proper binary MAP {attachment0, ...}, report detection.
  Fix 2 - Build Word Attachment: read styled template via $('Read Tailored Resume Template').
  Gmail  - Send Daily Email Summary: emailType=html, dynamic attachments property.
  Wiring - Merge_Binary_Bypass -> Aggregation Code Node; orphan Has Email Attachments?.
"""
import json
import subprocess
import sys

WORKFLOW_ID = "nLstSDBUwMLzMHc0"
RAW_BACKUP = "/tmp/workflow_backup_raw.json"
REPO_BACKUP = "/Users/hitin/AI-Automation-Lab/workflow_backup.json"
CANONICAL = "/Users/hitin/AI-Automation-Lab/workflows/v3_workflow.json"

AGG_JS = r"""const items = $input.all();

let reportItem = null;
const resumeItems = [];

// Separate the report item (has html, no binary) from resume items (have binary)
for (const item of items) {
    const hasBinary = item.binary && Object.keys(item.binary).length > 0;
    const hasHtml = item.json.html || item.json.output || item.json.content;
    if (!hasBinary && hasHtml) {
        reportItem = item;
    } else if (hasBinary) {
        resumeItems.push(item);
    }
}

// Fallback: search by field names
if (!reportItem) {
    for (const item of items) {
        if (item.json.html || item.json.output || item.json.content) {
            reportItem = item;
            break;
        }
    }
}

// Ultimate fallback
if (!reportItem) {
    reportItem = {
        json: {
            html: '<p>Report generated successfully.</p>',
            reportDate: new Date().toISOString().slice(0, 10),
            totalScraped: items.length,
            resumeSentCount: resumeItems.length
        }
    };
}

// Build a proper binary map: { attachment0: {data,mimeType,fileName}, ... }
const binary = {};
resumeItems.forEach((item, idx) => {
    const key = Object.keys(item.binary)[0];
    if (item.binary && item.binary[key]) {
        binary['attachment' + idx] = item.binary[key];
    }
});

return [{
    json: {
        html: reportItem.json.html || reportItem.json.output || reportItem.json.content || 'No report content.',
        reportDate: reportItem.json.reportDate || new Date().toISOString().slice(0, 10),
        totalScraped: reportItem.json.totalScraped || items.length,
        resumeSentCount: resumeItems.length
    },
    binary
}];"""

BWA_JS = r"""const items = $input.all();
const results = [];

// Read the styled template (Read Tailored Resume Template outputs { json: { data: template } })
const templateNode = $('Read Tailored Resume Template').first();
let templateHtml = '';
if (templateNode.binary && templateNode.binary.data) {
    templateHtml = Buffer.from(templateNode.binary.data.data, 'base64').toString('utf8');
} else {
    templateHtml = (templateNode.json && (templateNode.json.data || templateNode.json.html)) || '';
}

for (let i = 0; i < items.length; i++) {
    const item = items[i];
    const job = item.json;

    // Skip the template item (it only carries `data`, no job fields)
    if (!job.jobTitle && !job.jobURL && !job.company) continue;

    let html = templateHtml;

    // Replace simple {{ $json.xxx }} placeholders
    const placeholders = {
        '{{ $json.tailoredTitle }}': job.tailoredTitle || job.jobTitle || '',
        '{{ $json.jobTitle }}': job.jobTitle || '',
        '{{ $json.company }}': job.company || '',
        '{{ $json.location }}': job.location || '',
        '{{ $json.summary }}': job.summary || '',
        '{{ $json.atsScore }}': job.atsScore ?? '',
        '{{ $json.applyRecommendation }}': job.applyRecommendation || '',
        '{{ $json.applyReason }}': job.applyReason || '',
        '{{ $json.jobType }}': job.jobType || '',
        '{{ $json.jobURL }}': job.jobURL || '',
        '{{ $json.salary }}': job.salary || '',
        '{{ $json.top5Keywords }}': job.top5Keywords || '',
        '{{ $json.identifiedGaps }}': job.identifiedGaps || '',
    };
    for (const [key, value] of Object.entries(placeholders)) {
        html = html.split(key).join(String(value));
    }

    // Evaluate remaining complex {{ ... }} expressions (e.g. $now.format, fallbacks)
    const now = new Date();
    const pad2 = (n) => String(n).padStart(2, '0');
    now.format = function (pattern) {
        const map = {
            'yyyy': String(now.getFullYear()),
            'MM': pad2(now.getMonth() + 1),
            'dd': pad2(now.getDate()),
            'HH': pad2(now.getHours()),
            'mm': pad2(now.getMinutes()),
            'ss': pad2(now.getSeconds()),
        };
        return String(pattern || '').replace(/yyyy|MM|dd|HH|mm|ss/g, (m) => map[m] || m);
    };
    const context = { $json: job, $now: now };
    html = html.replace(/\{\{([\s\S]*?)\}\}/g, function(match, expression) {
        try {
            const trimmed = expression.trim();
            const fn = new Function('$json', '$now', 'return (' + trimmed + ');');
            const result = fn(context.$json, context.$now);
            return (result !== undefined && result !== null) ? String(result) : '';
        } catch (e) {
            return match;
        }
    });

    if (!html.trim()) {
        html = '<h1>' + (job.jobTitle || 'Resume') + '</h1><p>' + (job.summary || '') + '</p>';
    }

    const jobTitle = (job.jobTitle || 'resume').replace(/[^a-zA-Z0-9]/g, '_');
    const company = (job.company || 'company').replace(/[^a-zA-Z0-9]/g, '_');
    const fileName = 'resume_' + jobTitle + '_' + company + '.doc';

    results.push({
        json: Object.assign({}, job, { attachmentName: fileName }),
        binary: {
            data: {
                data: Buffer.from(html, 'utf8').toString('base64'),
                mimeType: 'application/msword',
                fileName: fileName
            }
        }
    });
}

return results;"""


def main():
    # 1. Load current live workflow + save backup
    raw = open(RAW_BACKUP).read().strip()
    wf = json.loads(raw)
    with open(REPO_BACKUP, "w") as f:
        json.dump(wf, f, indent=2)
    print("Backup saved ->", REPO_BACKUP)

    nodes = wf["nodes"]
    conns = wf["connections"]
    by = {n["name"]: n for n in nodes}

    # Fix 2: Build Word Attachment
    if "Build Word Attachment" in by:
        by["Build Word Attachment"]["parameters"]["jsCode"] = BWA_JS
        print("Fix 2 applied: Build Word Attachment reads template + replaces placeholders.")
    else:
        print("!! Build Word Attachment not found")

    # Fix 1: Aggregation Code Node
    if "Aggregation Code Node" in by:
        by["Aggregation Code Node"]["parameters"]["jsCode"] = AGG_JS
        print("Fix 1 applied: Aggregation Code Node builds binary map.")
    else:
        print("!! Aggregation Code Node not found")

    # Gmail: Send Daily Email Summary
    if "Send Daily Email Summary" in by:
        p = by["Send Daily Email Summary"]["parameters"]
        p["emailType"] = "html"
        # IMPORTANT: n8n 2.33 does NOT support the `| raw` filter syntax (it is parsed
        # as a bitwise OR -> evaluates to 0). Plain `{{ $json.html }}` yields the raw
        # HTML string, which Gmail sends as the HTML body.
        p["message"] = "={{ $json.html }}"
        opts = p.setdefault("options", {})
        opts["attachmentsUi"] = {
            "attachmentsBinary": [{"property": "={{ Object.keys($binary).join(',') }}"}]
        }
        print("Gmail applied: emailType=html, message={{ $json.html }}, dynamic attachments.")
    else:
        print("!! Send Daily Email Summary not found")

    # Wiring: Merge_Binary_Bypass -> Aggregation Code Node (bypass Has Email Attachments?)
    if "Merge_Binary_Bypass" in conns:
        conns["Merge_Binary_Bypass"] = {
            "main": [[{"node": "Aggregation Code Node", "type": "main", "index": 0}]]
        }
        print("Wiring: Merge_Binary_Bypass -> Aggregation Code Node.")
    else:
        print("!! Merge_Binary_Bypass connection not found")

    if "Has Email Attachments?" in conns:
        del conns["Has Email Attachments?"]
        print("Orphaned Has Email Attachments? (removed from connections).")

    # 2. Write canonical workflow for the push script
    canonical = {
        "name": wf.get("name"),
        "nodes": nodes,
        "connections": conns,
    }
    with open(CANONICAL, "w") as f:
        json.dump(canonical, f, indent=2)
    print("Canonical workflow written ->", CANONICAL)

    # 3. Push via update_v3_workflow.js
    r = subprocess.run(["node", "/Users/hitin/AI-Automation-Lab/scripts/update_v3_workflow.js"],
                       capture_output=True, text=True)
    print(r.stdout)
    if r.returncode != 0:
        print(r.stderr)
        sys.exit(r.returncode)
    print("PUSHED.")


if __name__ == "__main__":
    main()

