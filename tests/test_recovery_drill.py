"""Disposable restore checks; no production database is opened."""
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from cortexstate.recovery import _copy,run_drill

class RecoveryDrillTests(unittest.TestCase):
    def test_snapshot_restore_scope_and_attribution(self):
        report=run_drill()
        self.assertTrue(report['passed']);self.assertEqual(len(report['checks']),5)
        self.assertTrue(all(report['checks'].values()))
    def test_cli_outputs_only_redacted_check_results(self):
        result=subprocess.run([sys.executable,'-m','cortexstate.recovery'],capture_output=True,text=True,check=True)
        report=json.loads(result.stdout);self.assertTrue(report['passed'])
        for secret in ['Private restore fixture','fixture-user','fixture-evaluator','source.db']:
            self.assertNotIn(secret,result.stdout)
    def test_copy_refuses_overwrite_and_removes_failed_destination(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=root/'bad.db';destination=root/'backup.db'
            source.write_bytes(b'not a sqlite database');destination.write_bytes(b'keep')
            with self.assertRaises(FileExistsError):_copy(source,destination)
            self.assertEqual(destination.read_bytes(),b'keep')
            destination.unlink()
            with self.assertRaises(sqlite3.DatabaseError):_copy(source,destination)
            self.assertFalse(destination.exists());self.assertEqual(source.read_bytes(),b'not a sqlite database')
