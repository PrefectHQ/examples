"""Render a recorded trial-policy experiment as a portable HTML document."""

from html import escape

_TITLE = "The Trouble With Teaching Computers Things"
_LABELS = {
    "baseline": "First answer",
    "missed": "Policy change",
    "blocked": "Failed check",
    "guarded": "Safety check",
    "fixed": "Recovery",
}

_STYLE = """
:root{--ink:#172e32;--muted:#466166;--line:#cddbd8;--green:#006856;--wash:#eaf4ef;
  --paper:#f8f8f3;--blue:#244ed0}
*{box-sizing:border-box}
body{margin:0;background:var(--paper);color:var(--ink);
  font:100%/1.5 system-ui,-apple-system,sans-serif;overflow-wrap:anywhere}
main{max-width:1120px;margin:auto;padding:clamp(18px,4vw,52px) clamp(16px,4vw,42px)}
h1,h2,p,blockquote,dd{margin:0}
h1{font:normal clamp(2rem,4.2vw,3.35rem)/1.09 Georgia,serif;letter-spacing:-.04em;margin:.26em 0 .72em}
h2{font-size:clamp(1.45rem,2.6vw,2rem);line-height:1.16;letter-spacing:-.035em;margin:.24em 0 .5em}
.label,.badge{font-size:.73rem;letter-spacing:.085em;text-transform:uppercase;font-weight:720;color:var(--muted)}
.badge{display:flex;align-items:center;gap:.7em}
.badge:before{content:"";width:9px;height:9px;background:var(--green);border-radius:50%}
nav{display:flex;margin-bottom:16px;gap:6px;scroll-margin-top:12px}
nav a{flex:1;display:flex;gap:.6em;align-items:center;justify-content:center;text-decoration:none;
  min-height:48px;padding:6px;border-radius:10px;color:var(--muted);font-size:.88rem;font-weight:600}
nav span{border:1px solid #a6bcb5;display:grid;place-items:center;width:26px;height:26px;
  flex:none;border-radius:50%;font-size:.82rem;font-variant-numeric:tabular-nums}
nav a:hover,button:hover:enabled{background:#dbeae6}
nav a[aria-current]{background:var(--ink);color:white}
nav a[aria-current] span{background:#b5f7d7;color:var(--ink);border-color:transparent}
:focus-visible{outline:3px solid var(--blue);outline-offset:3px}
article{background:white;border-radius:20px;border:1px solid var(--line);overflow:hidden;
  box-shadow:0 8px 28px #1b363208;margin:0 0 18px;scroll-margin-top:18px}
.grid{display:grid;grid-template-columns:1.28fr 1fr}
.conversation,.evidence{min-width:0;padding:clamp(20px,3vw,36px)}
.conversation{display:flex;flex-direction:column}
.conversation>.label{color:var(--green)}
.explanation{color:var(--muted);margin-bottom:1.8rem}
.speaker{font-size:.8rem;font-weight:650;color:var(--muted);margin-bottom:.35rem}
.question{margin-left:auto;text-align:right;max-width:95%}
.question blockquote{padding:12px 17px;border-radius:18px 18px 3px 18px;color:#18367b;
  background:#eaf0ff;text-align:left;font-size:1.06rem}
.response{margin-top:1.3rem}
.response blockquote{font:normal clamp(1.46rem,2.3vw,1.8rem)/1.27 Georgia,serif;letter-spacing:-.016em}
blockquote{white-space:pre-wrap}
.evidence{background:var(--wash);--signal:var(--green);--chip:#c5ebdc}
.evidence.stale{background:#fff5e7;--signal:#91400d;--chip:#ffdfbc}
.status{padding:.36em .9em;background:var(--chip);color:var(--signal);border-radius:30px;
  display:inline-flex;align-items:center;gap:7px;font-weight:700;font-size:.8rem}
.status:before{content:"";width:7px;height:7px;border-radius:50%;background:currentColor}
.days{display:grid;grid-template-columns:1fr 1fr;margin:1.3rem 0 1.6rem}
.days div+div{border-left:1px solid #50675e44;padding-left:clamp(12px,2vw,24px)}
.days dt{font-size:.85rem;color:var(--muted);font-weight:600}
.days dd{display:flex;align-items:baseline;gap:6px;flex-wrap:wrap}
.days strong{font-size:clamp(2.4rem,4vw,3.35rem);line-height:1.2;letter-spacing:-.05em;font-weight:620}
.days div+div dd{color:var(--signal)}
.evidence blockquote{margin:.7rem 0 0;border-left:3px solid var(--signal);padding-left:14px}
.citation{font-size:.84rem;margin:.6rem 0 0 17px;color:var(--muted)}
details{border-top:1px solid var(--line);padding:0 clamp(20px,3vw,36px)}
summary{cursor:pointer;padding:15px 0;color:var(--muted);font-weight:600;font-size:.9rem}
details dl{display:grid;grid-template-columns:minmax(100px,24%) 1fr;font-size:.84rem;
  gap:9px 15px;margin:0 0 20px}
details dt{color:var(--muted)}
details dd{font-family:ui-monospace,monospace}
footer{display:flex;align-items:center;justify-content:space-between;gap:8px;font-size:.88rem;color:var(--muted)}
button{font:inherit;font-weight:650;cursor:pointer;border-radius:10px;min-height:46px;
  border:1px solid var(--line);background:white;color:var(--ink);padding:10px 18px}
button:disabled{cursor:default;color:#637673;background:transparent}
#next{color:white;background:var(--green);border-color:var(--green)}
#next:hover{background:#00483c}
[hidden]{display:none}
.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}
@media(max-width:870px){
  nav a{flex-direction:column;font-size:.78rem;gap:4px;text-align:center}
}
@media(max-width:740px){
  .grid{grid-template-columns:1fr}
  main{padding-top:22px}
  nav b{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}
  nav{margin-bottom:10px}
  .days{margin:12px 0 18px}
  .explanation{margin-bottom:1rem}
  .response{margin-top:1rem}
  button{padding:9px 12px}
  footer{font-size:.81rem}
}
@media(max-width:355px){footer{flex-wrap:wrap}#count{order:3;width:100%;text-align:center}}
@media print{
  nav,footer{display:none}
  article[hidden]{display:block}
  article{break-inside:avoid}
  main{padding:0}
}
"""

_SCRIPT = """
const panels = Array.from(document.querySelectorAll('article'));
const links = Array.from(document.querySelectorAll('nav a'));
const prev = document.getElementById('previous');
const next = document.getElementById('next');
const nav = document.querySelector('nav');
let current = 0;
function show(index, move = true) {
  current = index;
  panels.forEach((panel, i) => {
    panel.hidden = i !== current;
    if (i === current) links[i].setAttribute('aria-current', 'step');
    else links[i].removeAttribute('aria-current');
  });
  prev.disabled = current === 0;
  next.textContent = current === panels.length - 1 ? 'Replay ↺' : 'Next step →';
  const count = 'Step ' + (current + 1) + ' of ' + panels.length;
  document.getElementById('count').textContent = count;
  document.getElementById('announce').textContent =
    count + '. ' + panels[current].querySelector('h2').textContent;
  if (move && nav.getBoundingClientRect().top < 0) nav.scrollIntoView();
}
if (panels.length) {
  links.forEach((link, i) => link.addEventListener('click', event => {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    show(i);
  }));
  prev.addEventListener('click', () => show(Math.max(0, current - 1)));
  next.addEventListener('click', () => show((current + 1) % panels.length));
  document.addEventListener('keydown', event => {
    if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
    if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
    event.preventDefault();
    const target = current + (event.key === 'ArrowLeft' ? -1 : 1);
    if (target < 0 || target >= panels.length) return;
    show(target);
    links[target].focus({preventScroll:true});
  });
  document.querySelector('footer').hidden = panels.length < 2;
  show(Math.max(0, links.findIndex(link => link.hash === location.hash)), false);
}
"""


def render(trace: dict) -> str:
    """Build a static, offline replay. Only the supplied trace supplies the evidence."""
    question = escape(str(trace["question"]))
    links, panels = [], []
    for i, record in enumerate(trace["records"], start=1):
        label = _LABELS.get(record["stage"], "Step")
        links.append(f'<a href="#step-{i}"><span>{i}</span> <b>{label}</b></a>')
        synced = (
            record["source_days"] == record["index_days"]
            and record["source_version"] == record["index_version"]
            and record.get("source_sha256") == record.get("index_source_sha256")
        )
        called = record["model_called"]
        model = trace["model"]
        display = (
            "Claude Opus 5.5" if model == "claude-opus-5-5" else escape(str(model))
        )
        speaker = display if called else "Support app · automatic message"
        heading = "What the model saw" if called else "Model skipped"
        passage = record.get("passage")
        if not called:
            passage = "The app stopped before sending the question to the model."
        elif passage is None:
            passage = "No passage recorded."
        citation = ""
        if called and record.get("citation"):
            citation = f'<p class="citation">{escape(str(record["citation"]))}</p>'
        fields = (
            ("Refresh check", record["check"]),
            (
                "Current help page",
                trace.get("sources", {})
                .get(record["source_version"], {})
                .get("docs", {})
                .get("trial.md", "—"),
            ),
            (
                "Imported text",
                record.get("check_metadata", {}).get("candidate_text", "No refresh"),
            ),
            (
                "Search updated",
                ("Yes" if "search_index" in record.get("materialized", []) else "No"),
            ),
            ("Version check", "On" if record.get("guard_enabled") else "Off"),
            ("Policy version", record["source_version"]),
            ("Search version", record["index_version"]),
            ("Search SHA-256", record["index_sha256"]),
            ("Dagster run", record.get("run_id") or "—"),
            ("Model called", "Yes" if called else "No"),
            ("Model", model if called else "Skipped"),
            ("Embedding model", trace["embedder"]),
        )
        details = "".join(
            f"<dt>{key}</dt><dd>{escape(str(value))}</dd>" for key, value in fields
        )
        panels.append(f"""
<article id="step-{i}" aria-labelledby="heading-{i}">
  <div class="grid">
    <section class="conversation">
      <p class="label">Step {i:02} · {label}</p>
      <h2 id="heading-{i}">{escape(str(record["title"]))}</h2>
      <p class="explanation">{escape(str(record["explanation"]))}</p>
      <div class="question">
        <p class="speaker">Customer</p>
        <blockquote>{question}</blockquote>
      </div>
      <div class="response">
        <p class="speaker">{speaker}</p>
        <blockquote>{escape(str(record["answer"]))}</blockquote>
      </div>
    </section>
    <section class="evidence{'' if synced else ' stale'}" aria-label="Policy comparison">
      <p class="status">{'In sync' if synced else 'Out of sync'}</p>
      <dl class="days">
        <div><dt>Current policy</dt><dd><strong>{escape(str(record["source_days"]))}</strong> days</dd></div>
        <div><dt>Live search copy</dt><dd><strong>{escape(str(record["index_days"]))}</strong> days</dd></div>
      </dl>
      <p class="label">{heading}</p>
      <blockquote>{escape(str(passage))}</blockquote>{citation}
    </section>
  </div>
  <details><summary>Technical details</summary><dl>{details}</dl></details>
</article>""")
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_TITLE}</title>
<style>{_STYLE}</style>
</head>
<body>
<main>
  <p class="badge">Recorded demo · Fictional help desk</p>
  <h1>{_TITLE}</h1>
  <nav aria-label="Demo steps">{"".join(links)}</nav>
  <p id="announce" class="sr" role="status" aria-atomic="true"></p>
{"".join(panels)}
  <footer hidden>
    <button id="previous" type="button" aria-keyshortcuts="ArrowLeft">← Previous</button>
    <span id="count"></span>
    <button id="next" type="button" aria-keyshortcuts="ArrowRight">Next step →</button>
  </footer>
</main>
<script>{_SCRIPT}</script>
</body>
</html>
"""
