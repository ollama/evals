"""Generate a local-only, readable view beside the saved attempt."""
import html
import os
import re
import tempfile
from pathlib import Path

from ..common import read_json
from .report import STYLE


def write_transcript(area, record):
    if record.get('mode') == 'smoke' or not re.fullmatch(r'[0-9a-f]{20}', area.name):
        return None
    evidence = record.get('evidence') or {}
    if not evidence and (area / 'evidence.json').is_file():
        evidence = read_json(area / 'evidence.json')
    turns = evidence.get('turns', []) if isinstance(evidence, dict) else []
    content = []
    for i, turn in enumerate(turns if isinstance(turns, list) else [], 1):
        if not isinstance(turn, dict):
            continue
        content.append(f'<section><h2>Turn {i}</h2>')
        for label, field in [('User', 'question'), ('Assistant', 'answer')]:
            value = turn.get(field)
            text = html.escape(value) if isinstance(value, str) and value else 'No message recorded.'
            content.append(f'<h3>{label}</h3><div class="message">{text}</div>')
        content.append('</section>')
    model = html.escape(str(record.get('model_id', 'Unknown model')))
    case = html.escape(str(record.get('case_id', 'Unknown conversation')))
    error = html.escape(str(record.get('error') or ''))
    status = f'<p class="note">{error}</p>' if error else ''
    body = ''.join(content) or '<p>No conversation turns were saved for this attempt.</p>'
    checks = (record.get('guide_assessment') or {}).get('criteria', [])
    check_items = []
    labels = record.get('report_labels') or []
    for i, check in enumerate(checks):
        criterion = html.escape(check['criterion'])
        # Older cases have only a private criterion. Give it a compact preview.
        words = check['criterion'].split()
        fallback = ' '.join(words[:8]) + ('…' if len(words) > 8 else '')
        label = html.escape(labels[i] if i < len(labels) else fallback)
        if 'turn' in check:
            label += f" · Turn {int(check['turn'])}"
        reason = html.escape(check['reason'])
        result = {'pass': 'Passed', 'fail': 'Failed', 'unclear': 'Unclear'}[check['verdict']]
        check_items.append(f'<li><span>{label}</span> <strong>{result}</strong>'
                           f'<details><summary>Show evidence</summary><p>{criterion}</p>'
                           f'<p class="note">{reason}</p></details></li>')
    grading = ('<section id="checks"><h2>Grading checks</h2><ol>' + ''.join(check_items) + '</ol></section>'
               if check_items else '')
    document = f'''<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>Private transcript · {model}</title><style>{STYLE}
.message{{white-space:pre-wrap;overflow-wrap:anywhere;max-width:80ch}}li{{margin:12px 0}}li strong{{margin-left:8px;font-size:14px}}summary{{cursor:pointer;color:#555;font-size:14px}}section{{border-top:1px solid #ddd;margin-top:24px}}h3{{font-size:14px;color:#555}}</style>
<main><p class="note">Private local transcript · May contain personal information</p><h1>{model}</h1>
<p class="lead">{case}</p><p class="note">Run {area.name}</p>{status}{body}{grading}</main></html>'''
    # A private transcript must never be readable through a partially written or world-readable file.
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=area, delete=False) as tmp:
        path = Path(tmp.name)
        try:
            tmp.write(document)
            tmp.close()
            os.replace(path, area / 'transcript.html')
        finally:
            path.unlink(missing_ok=True)
    return area.name
