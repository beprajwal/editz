"""Offline owner review of verified assets. The page only copies CLI commands."""
from html import escape
import json
from pathlib import Path
import shlex

from editz.assetlib.store import _json, _read, _walk, _write


def used_by(project_roots):
    """Map full content hashes to readable lockfile locations."""
    result = {}
    for root in project_roots:
        root = Path(root)
        for path in _walk(root / "reels", max_file=None):
            if path.name != "assets.lock.json":
                continue
            data = _json(path)
            hashes = set()
            def scan(value):
                if isinstance(value, dict):
                    for child in value.values():
                        scan(child)
                elif isinstance(value, list):
                    for child in value:
                        scan(child)
                elif isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value):
                    hashes.add(value)
            scan(data)
            for digest in hashes:
                result.setdefault(digest, []).append(str(path))
    return result


def summary(asset, usage=None):
    m = asset.manifest
    return {"ref": asset.ref, "kind": m.kind, "title": m.title, "status": asset.status,
            "tags": m.tags, "moods": m.moods, "tier": m.tier, "created": m.created.isoformat(),
            "params": {k: v.model_dump(mode="json") for k, v in m.params.items()},
            "cost": m.cost.model_dump(mode="json"), "flags": list(asset.flags),
            "blocked_by": list(asset.blocked_by),
            "used_by": (usage or {}).get(m.content_sha256, [])}


STYLE = """
body{margin:0;background:#f5f3ef;color:#252722;font:15px/1.5 system-ui,sans-serif}
main{max-width:1400px;margin:auto;padding:40px}h1{font-size:38px;letter-spacing:-1px;margin:0}
header p{color:#686a62}nav{display:flex;gap:12px;flex-wrap:wrap;margin:28px 0}
select,input,button{font:inherit;border:1px solid #b8bcb1;background:#fff;padding:8px;border-radius:5px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:20px}
article{background:#fff;border:1px solid #d8dad2;border-radius:8px;padding:20px;overflow:hidden}
h2{margin:0;font-size:21px}h3{font-size:14px}.meta{color:#60665a;font-size:13px}pre{font-size:12px;white-space:pre-wrap;overflow-wrap:anywhere}
img,video{width:100%;max-height:320px;object-fit:contain;background:#e8eae3;margin-top:12px}
.actions{display:flex;gap:6px;flex-wrap:wrap;margin-top:16px}button{cursor:pointer}
details{border-top:1px solid #e6e7df;margin-top:16px;padding-top:10px}article[hidden]{display:none}
"""
SCRIPT = """
const controls=[...document.querySelectorAll('[data-filter]')];
function filter(){document.querySelectorAll('article').forEach(card=>{
 card.hidden=controls.some(c=>c.value && !(card.dataset[c.dataset.filter]||'').toLowerCase().includes(c.value.toLowerCase()));
});}
controls.forEach(c=>c.addEventListener('input',filter));
document.querySelectorAll('[data-command]').forEach(b=>b.addEventListener('click',async()=>{
 const command=b.dataset.command;try{await navigator.clipboard.writeText(command);b.textContent='Copied';}
 catch(e){window.prompt('Copy this command',command);}
}));
"""


def write_review(library, project_roots=(), *, project=None):
    if library.overlay is not None and not project:
        raise ValueError("project library review requires a project name")
    project_flag = " --project " + shlex.quote(project) if project else ""
    usage = used_by(project_roots)
    assets = library.list(status="all", include_unavailable=True)
    root = (library.overlay or library.root) / "review"
    cards = []
    for asset in assets:
        m = asset.manifest
        data = summary(asset, usage)
        fields = {"kind": m.kind, "status": asset.status, "tag": " ".join(m.tags), "mood": " ".join(m.moods),
                  "project": m.provenance.project or "", "run": m.provenance.run or "", "tier": str(m.tier)}
        attributes = " ".join(f'data-{key}="{escape(value, quote=True)}"' for key, value in fields.items())
        previews = []
        for path in _walk(asset.path / "previews"):
            ext = path.suffix.lower()
            if ext not in (".png", ".mp4", ".wav"):
                continue
            raw = _read(path, 200 * 1024 * 1024)
            if ((ext == ".png" and not raw.startswith(b"\x89PNG\r\n\x1a\n")) or (ext == ".mp4" and raw[4:8] != b"ftyp")
                    or (ext == ".wav" and (raw[:4] != b"RIFF" or raw[8:12] != b"WAVE"))):
                continue
            name = f"media/{m.content_sha256}-{len(previews)}{ext}"
            _write(root / name, raw)
            previews.append(f'<img alt="Asset preview" loading="lazy" src="{name}">' if ext == ".png" else
                            f'<audio controls preload="none" src="{name}"></audio>' if ext == ".wav" else
                            f'<video controls loop muted playsinline preload="none" src="{name}"></video>')
        actions = "".join(f'<button data-command="{escape(f"editz library {action} {asset.ref}{project_flag}", quote=True)}">{label}</button>'
                          for action, label in (("fav", "Favourite"), ("keep", "Keep"), ("reject", "Reject")))
        details = {"params": data["params"], "provenance": m.provenance.model_dump(mode="json"),
                   "validation": asset.validation, "dependencies": m.requires, "used_by": data["used_by"]}
        cards.append(f'<article {attributes}><h2>{escape(m.title)}</h2>'
                     f'<p class="meta">{escape(asset.ref)} · {escape(asset.status)}</p>'
                     f'<p>{escape(m.description)}</p>{"".join(previews)}<div class="actions">{actions}</div>'
                     f'<details><summary>Parameters, validation and usage</summary><pre>'
                     f'{escape(json.dumps(details, indent=2, ensure_ascii=False))}</pre></details></article>')
    controls = []
    for key in ("kind", "status", "tier"):
        values = sorted({str(getattr(a.manifest, key) if key != "status" else a.status) for a in assets})
        opts = "".join(f'<option value="{escape(v, quote=True)}">{escape(v)}</option>' for v in values)
        controls.append(f'<select aria-label="{key}" data-filter="{key}"><option value="">All {key}s</option>{opts}</select>')
    controls += [f'<input aria-label="{key}" placeholder="Filter {key}" data-filter="{key}">'
                 for key in ("tag", "mood", "project", "run")]
    html = (f'<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
            f'<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; img-src \'self\'; media-src \'self\'; '
            f'style-src \'unsafe-inline\'; script-src \'unsafe-inline\'; base-uri \'none\'; form-action \'none\'">'
            f'<title>editz asset library</title><style>{STYLE}</style><main><header><h1>Your asset library</h1>'
            f'<p>{len(assets)} assets · Works offline. Buttons copy a command to run in your terminal.</p></header>'
            f'<nav>{"".join(controls)}</nav><div class="grid">{"".join(cards)}</div></main><script>{SCRIPT}</script></html>')
    page = root / "index.html"
    _write(page, html.encode())
    return page
