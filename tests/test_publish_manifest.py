"""Offline publisher/installer regressions (from the independent review): no builds or network commands."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest
from sandbox import python_env

ROOT = Path(__file__).resolve().parent.parent


def executable(path, body):
    path.write_text('#!' + sys.executable + '\n' + body)
    path.chmod(0o755)
    return path


@pytest.fixture
def env(tmp_path):
    fakes = tmp_path / 'fakes'
    fakes.mkdir()
    captured = tmp_path / 'captured'
    captured.mkdir()
    gh = executable(fakes / 'gh', '''import json, os, pathlib, shutil, sys
args = sys.argv[1:]
base = pathlib.Path(os.environ['CAPTURE'])
with (base/'calls.jsonl').open('a') as h: h.write(json.dumps(['gh', *args])+'\\n')
if args[:2] == ['release', 'view']: sys.exit(1)
if args[:2] in (['release', 'create'], ['release', 'upload']):
    for arg in args[3:]:
        p = pathlib.Path(arg)
        if p.is_file(): shutil.copy2(p, base/p.name)
''')
    git = executable(fakes / 'git', '''import json, os, pathlib, shutil, sys
args = sys.argv[1:]
base = pathlib.Path(os.environ['CAPTURE'])
with (base/'calls.jsonl').open('a') as h: h.write(json.dumps(['git', *args])+'\\n')
if args[0] == 'init': pathlib.Path('repo').mkdir()
if args[0] in ('fetch', 'diff'): sys.exit(1)
if args[0] == 'add':
    for p in ('Formula/editz.rb', 'install.sh', 'README.md'):
        shutil.copy2(p, base/pathlib.Path(p).name)
''')
    # No real gh/git/curl can be reached: publisher's entry points are fake, and this curl never sends requests.
    (fakes / 'python3').symlink_to(sys.executable)  # PATH hides the system python on minimal hosts
    executable(fakes / 'curl', 'import sys\nraise SystemExit("network forbidden by offline fixture")\n')
    return {**{k: os.environ[k] for k in ('HOME', 'USER', 'LOGNAME') if k in os.environ},
            'PATH': f'{fakes}:/usr/bin:/bin:/usr/sbin:/sbin', 'TMPDIR': str(tmp_path),
            'EDITZ_GH': str(gh), 'EDITZ_GIT': str(git), 'EDITZ_TAP': 'example/offline',
            'CAPTURE': str(captured), 'EDITZ_PREFIX': str(tmp_path/'prefix'), **python_env()}


def validated(tmp_path, tag='v0.1.1', target='macos-arm64'):
    dist = tmp_path / 'dist'
    dist.mkdir()
    name = f'editz-{tag}-{target}.tar.gz'
    tar = dist/name
    tar.write_bytes(b'smoke-tested binary bytes')
    sha = hashlib.sha256(tar.read_bytes()).hexdigest()
    (dist/(name+'.sha256')).write_text(f'{sha}  {name}\n')
    version = tag.removeprefix('v')
    for f in (f'editz-{version}-py3-none-any.whl', f'editz-{version}.tar.gz'):
        (dist/f).write_bytes(b'fixture')
    def step(kind, name, detail='', extra=''):
        return {'kind': kind, 'name': name, 'status': 'ok', 'detail': detail, 'extra': extra}
    results = {'dirty': False, 'ok': True, 'sha': 'a'*40, 'steps': [step('check','shellcheck'),
        *(step('suite', s) for s in ('macos-arm64-core', 'macos-arm64-agents', 'linux-arm64-core', 'linux-arm64-agents')),
        step('binary', target, name, sha)]}
    path = tmp_path/'results.json'
    path.write_text(json.dumps(results))
    r = subprocess.run([sys.executable, str(ROOT/'scripts/validated.py'), 'make', str(path), str(dist), tag],
                       text=True, capture_output=True, timeout=10)
    assert r.returncode == 0, r.stdout+r.stderr
    return dist/'validated.json', tar, sha


def publish(tmp_path, env, manifest, tag='v0.1.1'):
    return subprocess.run(['/bin/bash', str(ROOT/'scripts/publish-tap.sh'), tag, '--manifest', str(manifest)],
                          cwd=tmp_path, env=env, text=True, capture_output=True, timeout=10)


def calls(env):
    path = Path(env['CAPTURE'])/'calls.jsonl'
    return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


def test_documented_relative_manifest_publishes_formula(tmp_path, env):
    manifest, _, _ = validated(tmp_path)
    r = publish(tmp_path, env, manifest.relative_to(tmp_path))
    assert r.returncode == 0, {'output': r.stdout+r.stderr, 'calls': calls(env)}
    assert (Path(env['CAPTURE'])/'editz.rb').exists()


def test_absolute_manifest_control_advertises_only_validated_platform(tmp_path, env):
    manifest, tar, sha = validated(tmp_path)
    r = publish(tmp_path, env, manifest)
    assert r.returncode == 0, r.stdout+r.stderr
    capture = Path(env['CAPTURE'])
    assert hashlib.sha256((capture/tar.name).read_bytes()).hexdigest() == sha
    formula = (capture/'editz.rb').read_text().split('def caveats')[0]
    assert sha in formula and 'on_macos' in formula and 'on_linux' not in formula
    # the installer is the same file for every release: it decides from the requested release's own assets
    assert (capture/'install.sh').read_text() == (ROOT/'install.sh').read_text()


def test_invalid_manifest_is_rejected_without_publication(tmp_path, env):
    manifest = tmp_path/'invalid.json'
    manifest.write_text('{"artifacts": [')
    r = publish(tmp_path, env, manifest)
    assert r.returncode != 0
    assert not calls(env)


@pytest.mark.parametrize('change', ['asset-bytes', 'requested-tag'])
def test_publisher_rejects_assets_not_validated_for_requested_release(tmp_path, env, change):
    manifest, tar, sha = validated(tmp_path)
    tag = 'v0.1.1'
    if change == 'asset-bytes':
        tar.write_bytes(b'new untested rebuilt bytes')
    else:
        tag = 'v0.2.0'
        new_tar = tar.with_name(tar.name.replace('v0.1.1', tag))
        new_tar.write_bytes(b'other release build')
        tar = new_tar
    digest = hashlib.sha256(tar.read_bytes()).hexdigest()
    tar.with_name(tar.name+'.sha256').write_text(f'{digest}  {tar.name}\n')
    r = publish(tmp_path, env, manifest, tag)
    public = [c for c in calls(env) if c[:3] in (['gh','release','create'], ['gh','release','upload'])]
    if public:  # establish the concrete divergent installer/formula inputs, beyond the missing rejection
        capture = Path(env['CAPTURE'])
        assert hashlib.sha256((capture/tar.name).read_bytes()).hexdigest() == digest
        assert (capture/(tar.name+'.sha256')).read_text().split()[0] == digest
        assert sha in (capture/'editz.rb').read_text() and digest not in (capture/'editz.rb').read_text()
    assert r.returncode != 0 and not public, {'exit': r.returncode, 'publication': public,
        'manifest_sha': sha, 'uploaded_sha': digest,
        'formula': (Path(env['CAPTURE'])/'editz.rb').read_text() if (Path(env['CAPTURE'])/'editz.rb').exists() else ''}


def test_partial_latest_installer_can_select_older_supported_architecture(tmp_path, env):
    manifest, _, _ = validated(tmp_path, tag='v0.2.0', target='macos-arm64')
    r = publish(tmp_path, env, manifest, 'v0.2.0')
    assert r.returncode == 0, r.stdout+r.stderr
    fakebin = Path(env['EDITZ_GH']).parent
    executable(fakebin/'uname', "import sys\nprint('Linux' if sys.argv[1] == '-s' else 'x86_64')\n")
    # Older release does have a Linux asset. --dry-run with an explicit version requires no downloads.
    mirror = tmp_path/'mirror'/'v0.1.1'
    mirror.mkdir(parents=True)
    (mirror/'editz-v0.1.1-linux-x86_64.tar.gz').write_bytes(b'older existing release binary')
    installed_script = Path(env['CAPTURE'])/'install.sh'
    r = subprocess.run(['/bin/bash', str(installed_script), '--version', 'v0.1.1', '--dry-run'],
                       cwd=tmp_path, env={**env, 'EDITZ_RELEASE_URL': mirror.parent.as_uri()},
                       text=True, capture_output=True, timeout=10)
    assert r.returncode == 0, r.stdout+r.stderr
    assert 'editz-v0.1.1-linux-x86_64.tar.gz' in r.stdout


def test_missing_python_is_a_clear_error(tmp_path, env):
    manifest, _, _ = validated(tmp_path)
    r = subprocess.run(['/bin/bash', str(ROOT/'scripts/publish-tap.sh'), 'v0.1.1', '--manifest', str(manifest)],
                       cwd=tmp_path, env={**env, 'EDITZ_PYTHON': '/nonexistent/python'}, text=True, capture_output=True, timeout=10)
    assert r.returncode == 1 and 'python3 is required' in r.stderr and not calls(env)
