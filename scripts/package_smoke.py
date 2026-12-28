"""Exercise built packages in a disposable consumer directory without source imports."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import venv


CLIENT = """
import assert from 'node:assert/strict';
import { CortexState } from 'cortexstate-client';
const api = new CortexState({url: process.env.TEST_URL, apiKey: process.env.TEST_KEY});
const scope = {user: 'alice'};
const row = await api.add('violet compass', {scope});
const hits = await api.search('compass', {scope, ranking: 'bm25'});
assert.deepEqual(hits.map(hit => hit.id), [row.id]);
await assert.rejects(api.list({scope: {user: 'bob'}}), {status: 403});
await api.delete(row.id, {scope, expected_revision: row.revision});
assert.deepEqual(await api.search('compass', {scope, ranking: 'bm25'}), []);
"""


def exercise(mode):
    import importlib.metadata as metadata
    import secrets
    from cortexstate import Memory, Scope, memory
    from cortexstate.server import PERMISSIONS, make_server

    version = metadata.version('cortexstate')
    package = Path('node_modules/cortexstate-client/package.json')
    if json.loads(package.read_text(encoding='utf-8'))['version'] != version:
        raise RuntimeError('Client and core versions differ')
    if (memory._rust_rank is not None) != (mode == 'native'):
        raise RuntimeError(f'Unexpected ranking backend for {mode}')
    if mode == 'native' and metadata.version('cortexstate-rank') != version:
        raise RuntimeError('Native and core versions differ')

    db = Memory(Path(mode + '.db'))
    db.add('private compass', scope=Scope('team', 'bob'))
    key = secrets.token_hex(24)
    policy = {key: {'tenant': 'team', 'principal': 'package-check',
                    'allowed_users': ['alice'], 'permissions': sorted(PERMISSIONS)}}
    server = make_server(db, policy, port=0, require_user_scope=True)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        url = f'http://127.0.0.1:{server.server_port}'
        subprocess.run(['node', '--input-type=module', '-e', CLIENT], check=True,
                       env=dict(os.environ, TEST_URL=url, TEST_KEY=key), timeout=45)
    finally:
        server.shutdown()
        worker.join()
        server.server_close()
    print(f'Installed package check passed: {version} ({mode})')


def check(core, client, native):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        venv.EnvBuilder(with_pip=True).create(root / 'env')
        python = root / 'env' / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
        pip = [str(python), '-I', '-m', 'pip', 'install', '--no-index', '--no-deps']
        subprocess.run(pip + [str(core)], cwd=root, check=True)
        (root / 'package.json').write_text('{"private":true}', encoding='utf-8')
        subprocess.run([shutil.which('npm'), 'install', '--offline', '--ignore-scripts',
                        '--no-audit', '--no-fund', str(client)], cwd=root, check=True)
        for mode in ('portable', 'native'):
            if mode == 'native':
                subprocess.run(pip + [str(native)], cwd=root, check=True)
            subprocess.run([str(python), '-I', str(Path(__file__).resolve()), mode],
                           cwd=root, check=True, env=dict(os.environ, CORTEXSTATE_PYTHON_RANKER='0'))


if __name__ == '__main__':
    if len(sys.argv) == 2:
        exercise(sys.argv[1])
    else:
        work = Path('work').resolve()
        core, = (work / 'wheels').glob('cortexstate-*.whl')
        client, = work.glob('cortexstate-client-*.tgz')
        native, = (work / 'rust-wheel').glob('*.whl')
        check(core, client, native)
