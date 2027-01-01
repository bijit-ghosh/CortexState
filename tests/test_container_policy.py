"""Exercise the shipped container arguments without requiring Docker."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import os


class ContainerPolicyTests(unittest.TestCase):
    def test_default_command_rejects_unscoped_key(self):
        root = Path(__file__).resolve().parents[1]
        cmd = next(line for line in (root / 'Dockerfile').read_text().splitlines()
                   if line.startswith('CMD '))
        args = json.loads(cmd[4:])
        keys = {'a' * 40: {'tenant': 'team', 'principal': 'service',
                           'permissions': ['memory:read']}}
        with tempfile.TemporaryDirectory() as tmp:
            args[args.index('--db') + 1] = str(Path(tmp) / 'test.db')
            args[args.index('--host') + 1] = '127.0.0.1'
            result = subprocess.run(
                [sys.executable, '-m', 'cortexstate.cli', *args[1:], '--port', '0'],
                cwd=root, env={**os.environ, 'CORTEXSTATE_KEYS': json.dumps(keys)},
                capture_output=True, text=True, timeout=5)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('every key requires allowed_users', result.stderr)
