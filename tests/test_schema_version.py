"""Disposable core-schema compatibility and restore fixtures."""
from contextlib import closing
import hashlib
from pathlib import Path
import sqlite3
import tempfile
import unittest

from cortexstate import Memory, Scope
from cortexstate.recovery import _copy


class SchemaVersionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'memory.db'
        self.scope = Scope('team', 'alice')

    def version(self):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute('PRAGMA user_version').fetchone()[0]

    def legacy(self):
        # Version-zero layout is the same core tables, without a schema marker.
        memory = Memory(self.path)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('PRAGMA user_version=0')
            db.commit()
        return memory

    def checksum(self):
        return hashlib.sha256(self.path.read_bytes()).hexdigest()

    def test_new_schema_and_repeated_open(self):
        Memory(self.path)
        self.assertEqual(self.version(), 1)
        Memory(self.path)
        self.assertEqual(self.version(), 1)

    def test_legacy_transition_preserves_scope_revision_and_replay(self):
        memory = self.legacy()
        fact = memory.add('original', scope=self.scope, idempotency_key='retry')
        memory.update(fact['id'], 'corrected', scope=self.scope, expected_revision=1)
        restored = Memory(self.path)
        self.assertEqual(self.version(), 1)
        self.assertEqual(restored.get(fact['id'], scope=self.scope)['revision'], 2)
        self.assertEqual(len(restored.history(fact['id'], scope=self.scope)), 2)
        self.assertEqual(restored.add('original', scope=self.scope, idempotency_key='retry')['id'], fact['id'])
        self.assertEqual(restored.list(scope=Scope('other', 'alice')), [])

    def test_future_schema_rejected_before_schema_or_journal_writes(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('CREATE TABLE future_data (value TEXT)')
            db.execute("INSERT INTO future_data VALUES ('preserve')")
            db.execute('PRAGMA user_version=99')
            db.commit()
        before = self.checksum()
        with self.assertRaisesRegex(ValueError, 'schema version'):
            Memory(self.path)
        self.assertEqual(self.checksum(), before)
        self.assertFalse(Path(str(self.path) + '-wal').exists())

    def test_unrecognized_legacy_schema_is_not_adopted(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('CREATE TABLE unrelated (value TEXT)')
            db.commit()
        before = self.checksum()
        with self.assertRaisesRegex(ValueError, 'legacy schema'):
            Memory(self.path)
        self.assertEqual(self.checksum(), before)

    def test_failed_embedding_check_does_not_mark_legacy_upgrade(self):
        self.legacy()
        with self.assertRaisesRegex(ValueError, 'embedding_id'):
            Memory(self.path, embedder=lambda text: [1.0], embedding_id='different')
        self.assertEqual(self.version(), 0)

    def test_backup_restore_preserves_schema_and_scoped_data(self):
        memory = Memory(self.path)
        fact = memory.add('restore fixture', scope=self.scope)
        copy = Path(self.tmp.name) / 'restored.db'
        _copy(self.path, copy)
        with closing(sqlite3.connect(copy)) as db:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 1)
        restored = Memory(copy)
        self.assertEqual(restored.get(fact['id'], scope=self.scope)['text'], 'restore fixture')
        self.assertEqual(restored.list(scope=Scope('other', 'alice')), [])
