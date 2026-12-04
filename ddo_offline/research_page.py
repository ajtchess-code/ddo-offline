"""Browser-side viewer for locally selected research reports."""

from html import escape

from .research import REFERENCES

_sources = "".join(
    f'<li><a href="{escape(url)}" rel="noreferrer">{escape(name)}</a> {escape(use)}</li>'
    for name, url, use in REFERENCES
)
RESEARCH_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Research Workbench | DDO Offline</title>
<style>
:root{color-scheme:dark;--bg:#141619;--surface:#20242a;--line:#3b4149;--ink:#e8eaee;--muted:#b5bec9;--accent:#f1cb83}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.55 system-ui,sans-serif}
main{max-width:1080px;margin:auto;padding:28px 20px 48px}h1,h2{line-height:1.15}h1{margin-bottom:12px}
p{color:var(--muted);margin:8px 0 18px}a{color:var(--accent)}section,details{border:1px solid var(--line);border-radius:10px;padding:18px;margin-top:18px;background:var(--surface)}
summary{cursor:pointer;font-weight:600}button,input,textarea,select{font:inherit;color:inherit;background:var(--bg);border:1px solid var(--line);padding:8px;border-radius:6px}
button{cursor:pointer;color:var(--accent)}label{display:block;margin:8px 0}textarea{width:100%}
.table{overflow:auto;max-height:58vh}table{width:100%;border-collapse:collapse;text-align:left}th,td{padding:8px 10px;border-bottom:1px solid var(--line)}
th{background:var(--surface);position:sticky;top:0}li{padding:4px 0}pre{white-space:pre-wrap;overflow-wrap:anywhere}#status{min-height:1.5em}
[hidden]{display:none!important}
</style>
</head>
<body><main>
<a href="/ui">DDO Offline dashboard</a>
<h1>Research Workbench</h1>
<p>Review a local zone coverage report, session comparison, or quest draft. Files stay in this browser.</p>
<section>
<label for="report">Open a JSON research report</label>
<input id="report" type="file" accept=".json,application/json">
<p id="status" role="status" aria-live="polite"></p>
<div id="result"></div>
<div id="review" hidden>
<h2>Quest rules</h2>
<p>Record the condition and outcome your evidence supports.</p>
<form id="rule-form">
<label>Evidence status <select id="confidence"><option value="hypothesis">Hypothesis</option><option value="observed">Observed once</option><option value="verified">Verified in a repeat run</option></select></label>
<label>Condition and outcome <textarea id="rule" rows="2" required></textarea></label>
<label>Evidence reference <input id="evidence" placeholder="Session marker, timestamp, or source URL" required></label>
<button>Add rule</button>
</form>
<ol id="rules"></ol>
<button id="save" type="button">Download reviewed draft</button>
</div>
</section>
<details><summary>Research commands</summary><pre>python -m ddo_offline research coverage SESSION --zone the_harbor --output harbor.json
python -m ddo_offline research compare REFERENCE CANDIDATE --marker "start test" --output compare.json
python -m ddo_offline research draft SESSION --output quest.json
python -m ddo_offline research tree SESSION --start 60 --end 90 --output tree.json
python -m ddo_offline research sources</pre></details>
<details><summary>Reference tools</summary><ul>""" + _sources + """</ul></details>
</main>
<script>
const file = document.getElementById('report');
const status = document.getElementById('status');
const result = document.getElementById('result');
const review = document.getElementById('review');
let report;
function text(parent, tag, value) {
  const node = document.createElement(tag);
  node.textContent = value ?? '';
  parent.append(node);
  return node;
}
function table(headers, rows) {
  const wrap = document.createElement('div');
  wrap.className = 'table';
  const grid = document.createElement('table');
  const header = grid.createTHead().insertRow();
  headers.forEach(value => text(header, 'th', value));
  const body = grid.createTBody();
  rows.forEach(values => {
    const row = body.insertRow();
    values.forEach(value => text(row, 'td', value));
  });
  wrap.append(grid);
  result.append(wrap);
}
function drawRules() {
  const list = document.getElementById('rules');
  list.replaceChildren();
  report.reviewed_rules.forEach((rule, index) => {
    const item = text(list, 'li', rule.confidence + ' · ' + rule.rule + ' · ' + rule.evidence + ' ');
    const remove = text(item, 'button', 'Remove');
    remove.type = 'button';
    remove.addEventListener('click', () => { report.reviewed_rules.splice(index, 1); drawRules(); });
  });
}
function drawTree() {
  text(result, 'h2', 'Message tree');
  text(result, 'p', report.packets.length + ' packets' + (report.truncated ? ' (limit reached; narrow with --start/--end/--port/--grep)' : '') +
    '. Expand a packet for its sub-objects, and a sub-object for its decoded fields and bytes.');
  const filter = document.createElement('input');
  filter.placeholder = 'Filter: name, flag, string or hex';
  filter.setAttribute('aria-label', 'Filter packets');
  result.append(filter);
  const list = document.createElement('div');
  result.append(list);
  const render = () => {
    list.replaceChildren();
    const q = filter.value.trim().toLowerCase();
    let shown = 0;
    for (const p of report.packets) {
      const names = p.children.map(c => c.name);
      const hay = [p.flags.join(' '), names.join(' '), (p.strings || []).join(' '), (p.texts || []).join(' '),
        p.children.map(c => c.data).join(' ')].join(' ').toLowerCase();
      if (q && !hay.includes(q)) continue;
      if (++shown > 500) { text(list, 'p', 'Showing the first 500 matches; refine the filter.'); break; }
      const pkt = document.createElement('details');
      const counts = {};
      names.forEach(n => { counts[n] = (counts[n] || 0) + 1; });
      text(pkt, 'summary', p.t.toFixed(3) + 's ' + p.dir + ' :' + p.port + ' seq ' + (p.seq ?? '-') + ' [' + p.flags.join(' ') + '] ' +
        Object.entries(counts).map(([n, c]) => c > 1 ? n + ' ×' + c : n).join(', '));
      if (p.strings) text(pkt, 'p', p.strings.join(' / '));
      if (p.split_error) text(pkt, 'p', 'Not split: ' + p.split_error);
      for (const c of p.children) {
        const sub = document.createElement('details');
        sub.style.marginLeft = '18px';
        text(sub, 'summary', c.name + ' · ' + c.size + ' bytes');
        if (c.fields) text(sub, 'pre', Object.entries(c.fields).map(([k, v]) => k + ': ' + (typeof v === 'object' ? JSON.stringify(v) : v)).join('\n'));
        text(sub, 'pre', 'header ' + c.header + '\ndata   ' + c.data);
        pkt.append(sub);
      }
      list.append(pkt);
    }
    if (!shown) text(list, 'p', 'No packets match.');
  };
  filter.addEventListener('input', render);
  render();
}
function show() {
  if (report.schema_version !== 1) throw Error('Unsupported research report version.');
  if (report.kind === 'zone_coverage') {
    text(result, 'h2', report.zone || report.session);
    const c = report.counts;
    text(result, 'p', c.entry_entities + ' entities at entry · ' + c.later_entities +
      ' first observed later · ' + c.templates_first_seen_later + ' additional templates');
    if (!report.quality.expected) text(result, 'p', 'Loss estimate unavailable for this interval.');
    else text(result, 'p', report.quality.missing + ' estimated missing packets (' + report.quality.pct + '%).');
    if (report.reference_unobserved.length) {
      text(result, 'h3', 'Reference entries without a match');
      table(['Name', 'Data ID', 'Source'], report.reference_unobserved.map(item => [item.name, item.did, item.source]));
    }
    table(['Phase', 'Time (s)', 'Data ID', 'Name'], report.entities.map(e => [e.phase, e.time, e.did, e.name]));
  } else if (report.kind === 'capture_comparison') {
    text(result, 'h2', 'Capture comparison');
    text(result, 'p', report.reference.session + ' → ' + report.candidate.session);
    if (!report.reference.events || !report.candidate.events) text(result, 'p', 'At least one session has no comparable quest events.');
    text(result, 'p', report.differences.length + ' differing event blocks' + (report.aligned_on ? ' after ' + report.aligned_on : ''));
    table(['Change', 'Reference', 'Candidate'], report.differences.map(d => {
      const describe = rows => rows.map(e => e.time + 's ' + e.event +
        (e.packet_strings ? ' (' + e.packet_strings.join(' / ') + ')' : '')).join(' · ');
      return [d.change, describe(d.reference), describe(d.candidate)];
    }));
    for (const side of [report.reference, report.candidate]) {
      if (side.client_log_highlights.length) {
        const details = document.createElement('details');
        text(details, 'summary', side.session + ' client log highlights');
        text(details, 'pre', side.client_log_highlights.join('\\n'));
        result.append(details);
      }
    }
  } else if (report.kind === 'quest_draft') {
    text(result, 'h2', report.zone || report.session);
    table(['Time (s)', 'Observation', 'Source', 'Note or packet strings'], report.observations.map(e =>
      [e.time, e.event, e.source, e.note || (e.packet_strings || []).join(' / ')]));
    drawRules();
    review.hidden = false;
  } else if (report.kind === 'zone_coverage_comparison') {
    text(result, 'h2', 'Entry and walkthrough');
    text(result, 'p', report.entry + ' → ' + report.walkthrough + ' · ' + report.new_templates.length + ' newly observed templates');
    table(['Data ID', 'Name', 'Entry', 'Walkthrough'], report.count_changes.map(row =>
      [row.did, row.name, row.entry, row.walkthrough]));
  } else if (report.kind === 'quest_scenario') {
    text(result, 'h2', report.passed ? 'Quest scenario passed' : 'Quest scenario failed at step ' + report.first_failed_step);
    table(['Time (s)', 'Action', 'Completed', 'XP', 'Differences'], report.steps.map(step =>
      [step.time, step.action, step.completed.join(', '), step.xp, Object.keys(step.differences).length ? JSON.stringify(step.differences) : '']));
  } else if (report.kind === 'message_tree') {
    drawTree();
  } else {
    throw Error('Choose a coverage, comparison, quest draft, quest scenario or message tree report.');
  }
}
file.addEventListener('change', async () => {
  result.replaceChildren();
  review.hidden = true;
  status.textContent = '';
  try {
    if (!file.files.length) return;
    report = JSON.parse(await file.files[0].text());
    show();
    status.textContent = file.files[0].name;
  } catch (error) {
    status.textContent = error.message;
    result.replaceChildren();
    review.hidden = true;
    report = undefined;
  }
});
document.getElementById('rule-form').addEventListener('submit', event => {
  event.preventDefault();
  const rule = document.getElementById('rule').value.trim();
  const evidence = document.getElementById('evidence').value.trim();
  if (!rule || !evidence) return;
  report.reviewed_rules.push({confidence:document.getElementById('confidence').value, rule, evidence});
  event.target.reset();
  drawRules();
});
document.getElementById('save').addEventListener('click', () => {
  const url = URL.createObjectURL(new Blob([JSON.stringify(report, null, 2) + '\\n'], {type:'application/json'}));
  const link = document.createElement('a');
  link.href = url;
  link.download = 'reviewed-quest-draft.json';
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
});
</script></body></html>
"""

