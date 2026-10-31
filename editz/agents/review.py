"""Checkpoint pages: self-contained local HTML under <project>/review/ (no scripts, no network).

Every string that came from an agent, a file name or metadata is HTML-escaped; media are referenced by
relative paths inside the project; a Content-Security-Policy blocks anything remote."""
import html
import os
from pathlib import Path

from editz.edit import ReelPlan

CSP = ("default-src 'none'; img-src 'self' file: data:; media-src 'self' file:; style-src 'unsafe-inline'; "
       "form-action 'none'; base-uri 'none'")
STYLE = """body{font:15px/1.45 -apple-system,system-ui,sans-serif;margin:24px;max-width:1200px;color:#111;background:#fafafa}
h1{font-size:22px}h2{font-size:18px;margin-top:32px;border-top:1px solid #ddd;padding-top:16px}
table{border-collapse:collapse;width:100%;margin:8px 0}td,th{border:1px solid #ddd;padding:6px;vertical-align:top;text-align:left}
th{background:#f0f0f0}img{max-height:140px;margin:2px;border-radius:4px}.hook img{max-height:420px}
.looks img{max-height:360px}.ok{color:#0a6}.bad{color:#c00}.muted{color:#666}code{background:#eee;padding:1px 4px}"""


def esc(x) -> str:
    return html.escape("" if x is None else str(x), quote=True)


def rel(page: Path, target: Path) -> str:
    return esc(os.path.relpath(target, page.parent).replace(os.sep, "/"))


def img(page: Path, target: Path | None, alt: str) -> str:
    return f'<img src="{rel(page, target)}" alt="{esc(alt)}">' if target and target.is_file() else \
        f'<span class="muted">({esc(alt)}: no image)</span>'


def document(title: str, body: str) -> str:
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
            f'<meta http-equiv="Content-Security-Policy" content="{CSP}">'
            f"<title>{esc(title)}</title><style>{STYLE}</style></head><body>{body}</body></html>\n")


def write_page(path: Path, title: str, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(document(title, body), encoding="utf-8")
    os.replace(tmp, path)
    return path


def plan_section(page: Path, plan: ReelPlan, timings: list[tuple[float, float]], thumbs: dict[str, list[Path]],
                 hook: Path | None, hook_note: str, ranges: list[dict], track_title: str, cap_s: float) -> str:
    length = timings[-1][1] if timings else 0.0
    rows = []
    for c, (a, b) in zip(plan.clips, timings):
        speed = ", ".join(f"{s.speed:g}× {s.from_s:g}-{s.to_s:g}s" for s in c.speed) or "1×"
        rows.append(f"<tr><td>{esc(c.id)}</td><td>{''.join(img(page, t, c.id) for t in thumbs.get(c.id, []))}</td>"
                    f"<td>{esc(c.source)}</td><td>{c.in_s:.3f}–{c.out_s:.3f}</td><td>{a:.2f}–{b:.2f}</td>"
                    f"<td>{esc(speed)}</td><td>{esc(c.intent)}</td></tr>")
    cues = "".join(f"<tr><td>{esc(q.role)}</td><td>{esc(q.text)}</td><td>{q.start_s:g}–{q.end_s:g}</td>"
                   f"<td>{esc(q.style or q.role)}</td><td>{esc(q.position if isinstance(q.position, str) else 'point' if q.position else 'default')}</td></tr>"
                   for q in plan.cues)
    fonts = f"{esc(plan.fonts.display)} + {esc(plan.fonts.body)} — {esc(plan.fonts.reason)}" if plan.fonts else "none"
    stitch = "".join(f"<tr><td>{esc(r['source'])}</td><td>{esc(', '.join(r['files']))}</td>"
                     f"<td>{r['in_s']:.3f}–{r['out_s']:.3f}</td><td>{r['frames'][0]}–{r['frames'][1]}</td></tr>"
                     for r in ranges)
    return (f"<h2>Reel {plan.reel}: {length:.2f}s <span class='muted'>(cap {cap_s:g}s)</span></h2>"
            f"<p><b>Music:</b> {esc(track_title)} from {plan.music.start_s:g}s — {esc(plan.music.reason)}<br>"
            f"<b>Fonts:</b> {fonts}</p>"
            f"<div class='hook'>{img(page, hook, 'hook preview')} <span class='muted'>{esc(hook_note)}</span></div>"
            "<table><tr><th>clip</th><th>frames</th><th>source</th><th>source s</th><th>reel s</th><th>speed</th>"
            f"<th>intent</th></tr>{''.join(rows)}</table>"
            "<table><tr><th>text</th><th>words</th><th>reel s</th><th>style</th><th>position</th></tr>"
            f"{cues}</table>"
            "<details><summary>Ranges to stitch (for a manual Insta360 Studio export)</summary><table><tr>"
            f"<th>source</th><th>files</th><th>seconds</th><th>frames</th></tr>{stitch}</table></details>"
            f"<p class='muted'>{esc(plan.notes)}</p>")


def roles_panel(rows: list[dict]) -> str:
    """Dynamic roles on this page's reels: what ran where, what it returned, and a flag on a new (unreviewed) role.
    Everything a role wrote is agent-authored text and HTML-escaped."""
    if not rows:
        return ""
    out = []
    for r in rows:
        flag = (" <span class='bad'>new role (unreviewed): first use; review it with <code>editz library show "
                f"{esc(r['ref'])}</code></span>") if r["status"] == "unreviewed" else ""
        result = r.get("result") or {}
        what = esc(result.get("notes") or r.get("state") or "")
        ops = result.get("ops") or result.get("cues") or result.get("requests") or []
        out.append(f"<tr><td>{esc(r['reel'])}</td><td><b>{esc(r['title'])}</b> <code>{esc(r['ref'])}</code>{flag}</td>"
                   f"<td>{esc(r['hook'])}</td><td>{esc(r['output'])}</td><td>{len(ops)} item(s); {what}"
                   + "".join(f"<br>applied: {esc(a)}" for a in r.get("applied", []))
                   + "".join(f"<br><span class='muted'>dropped: {esc(d)}</span>" for d in r.get("dropped", []))
                   + "</td></tr>")
    return ("<h2>Dynamic roles</h2><table><tr><th>reel</th><th>role</th><th>hook</th><th>output</th><th>result</th>"
            "</tr>" + "".join(out) + "</table>")


def plan_page(path: Path, project: str, sections: list[str], asset_summary=None, roles=()) -> Path:
    body = (f"<h1>{esc(project)}: checkpoint 1 — the plan</h1><p>Approve in the terminal, edit "
            "<code>reels/&lt;n&gt;/plan.json</code> and choose <i>edited</i>, or describe what to change.</p>"
            + "".join(sections)) + roles_panel(list(roles))
    if asset_summary is not None:
        from editz.agents.asset_checkpoints import assets_panel
        body += assets_panel(path, asset_summary)
    return write_page(path, f"{project} plan", body)


def _formats(path: Path, others: list[tuple[str, Path, dict]]) -> str:
    """The reel's other output formats (Plan 5): each draft with its own platforms and framing notes."""
    if not others:
        return ""
    parts = []
    for fmt, draft, report in others:
        fits = ", ".join(f"{esc(k)} {'ok' if v else 'TOO LONG'}" for k, v in report.get("fits", {}).items())
        lost = "".join(f"<li class='bad'>clip {esc(x['clip'])}: subject #{esc(x['track'])} ({esc(x['label'])}) out of "
                       f"frame in {esc(x['frames'])} of {esc(x['shown'])} frames</li>" for x in report.get("framing", []))
        parts.append(f"<figure><figcaption><b>{esc(fmt)}</b> — platforms: {fits}</figcaption>"
                     f"<video controls width='360' src='{rel(path, draft)}'></video>"
                     + (f"<ul>{lost}</ul>" if lost else "") + "</figure>")
    return "<h2>Other formats</h2>" + "".join(parts)


def _sfx(path: Path, draft: Path, report: dict) -> str:
    """v0.9 #95: the sfx stem on its own, its cues and how loud each sits against the music."""
    sfx = report.get("sfx")
    if not sfx:
        return ""
    loud = {r["index"]: r for r in (sfx.get("qa") or {}).get("loudness", [])}
    rows = "".join(
        f"<tr><td>{esc(c['at_s'])}</td><td>{esc(c['ref'].split('#')[0])}</td><td>{esc(c['align'])}</td>"
        f"<td>{esc(c['gain_db'])}</td><td>{'auto' if c.get('auto') else 'plan'}</td>"
        f"<td>{esc(loud.get(c['index'], {}).get('over_music_lu'))}</td></tr>" for c in sfx.get("cues", []))
    return (f"<h2>Sound effects</h2><audio controls src='{rel(path, draft.parent / sfx['bus'])}'></audio>"
            "<table><tr><th>reel s</th><th>sound</th><th>align</th><th>gain dB</th><th>from</th>"
            f"<th>LU over music</th></tr>{rows}</table>")


def draft_page(path: Path, project: str, reel: int, draft: Path, report: dict, looks: list[dict],
               chosen: str | None, issues: list[dict], others: list[tuple[str, Path, dict]] = (),
               asset_summary=None, roles=()) -> Path:
    look_html = "".join(
        f"<figure>{img(path, Path(lk['still']) if lk.get('still') else None, lk['name'])}<figcaption>{k}. "
        f"<b>{esc(lk['name'])}</b>{' (chosen)' if lk['name'] == chosen else ''} — {esc(lk.get('reason'))}"
        "</figcaption></figure>" for k, lk in enumerate(looks, 1))
    rows = "".join(f"<tr><td>{esc(i['stage'])}</td><td>{esc(i.get('severity'))}</td><td>{esc(i.get('clip'))}</td>"
                   f"<td>{esc(i.get('aspect') or '')}</td><td>{esc(i.get('time_s'))}</td><td>{esc(i['issue'])}</td></tr>"
                   for i in issues)
    beats = report.get("beats", {})
    fits = ", ".join(f"{esc(k)} {'ok' if v else 'TOO LONG'}" for k, v in report.get("fits", {}).items())
    fmt = esc(report.get("aspect", "9:16"))
    body = (f"<h1>{esc(project)} reel {reel}: checkpoint 2 — the draft</h1><p><b>{fmt}</b></p>"
            f"<video controls width='360' src='{rel(path, draft)}'></video>"
            f"<p>{report.get('duration_s')}s, cuts on beats: "
            f"<span class='{'ok' if beats.get('ok') else 'bad'}'>{'yes' if beats.get('ok') else 'no'}</span>, "
            f"loudness {esc(report.get('music', {}).get('draft_lufs'))} LUFS, platforms: {fits}</p>"
            + _sfx(path, draft, report) + _formats(path, list(others)) +
            f"<h2>Looks</h2><div class='looks'>{look_html or '<p class=muted>none</p>'}</div>"
            f"<h2>Open QA issues</h2>"
            + (f"<table><tr><th>stage</th><th>severity</th><th>clip</th><th>format</th><th>reel s</th><th>issue</th></tr>"
               f"{rows}</table>"
               if rows else "<p class='ok'>none</p>")) + roles_panel(list(roles))
    if asset_summary is not None:
        from editz.agents.asset_checkpoints import assets_panel
        body += assets_panel(path, asset_summary)
    return write_page(path, f"{project} reel {reel} draft", body)
