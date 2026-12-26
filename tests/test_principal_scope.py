"""Authorization checks through a real local HTTP server; no external services."""
import json
from pathlib import Path
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from cortexstate import Memory, Scope
from cortexstate.learning import LearningLedger
from cortexstate.recovery import _copy
from cortexstate.server import make_server, PERMISSIONS

KEY = 's' * 40

class PrincipalScopeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.memory = Memory(Path(self.tmp.name) / 'memory.db')
        self.bob = self.memory.add('private bob fact', scope=Scope('team', 'bob'))
        self.start_server()

    def start_server(self, users=('alice',)):
        self.server = make_server(self.memory, {KEY: {
            'tenant': 'team', 'principal': 'alice-client',
            'allowed_users': list(users),
            'permissions': sorted(PERMISSIONS - {'learning:approve'}),
        }}, port=0, require_user_scope=True)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f'http://127.0.0.1:{self.server.server_port}'

    def stop_server(self):
        self.server.shutdown(); self.server.server_close(); self.thread.join()

    def tearDown(self):
        self.stop_server()
        self.tmp.cleanup()

    def call(self, route, user='alice', **payload):
        scope = payload.pop('scope', {'user': user})
        request = Request(self.url + route, json.dumps({'scope': scope, **payload}).encode(),
                          {'Authorization': 'Bearer ' + KEY, 'Content-Type': 'application/json'})
        return urlopen(request, timeout=5)

    def test_strict_scope_after_snapshot_restore(self):
        root = Path(self.tmp.name)
        ledger = LearningLedger(self.memory)
        for user in ('alice', 'bob'):
            ledger.record(scope=Scope('team', user), task='restore', outcome='success',
                          summary=f'{user} outcome', consent=True)
        with self.call('/v1/memories/add', text='before snapshot') as response:
            self.assertEqual(response.status, 200)
        # This same key could read both users when the snapshot was taken.
        self.stop_server()
        self.start_server(('alice', 'bob'))
        for route, marker in [('/v1/memories/list', 'private bob fact'),
                              ('/v1/learning/list', 'bob outcome')]:
            with self.call(route, user='bob') as response:
                self.assertIn(marker, response.read().decode())
        _copy(root / 'memory.db', root / 'backup.db')
        with self.call('/v1/memories/add', text='after snapshot') as response:
            self.assertEqual(response.status, 200)
        self.stop_server()
        _copy(root / 'backup.db', root / 'restored.db')
        # Apply the current, narrower policy independently of restored data.
        self.memory = Memory(root / 'restored.db')
        self.start_server()

        for route, allowed, forbidden in [
            ('/v1/memories/list', 'before snapshot', 'private bob fact'),
            ('/v1/learning/list', 'alice outcome', 'bob outcome'),
        ]:
            with self.subTest(route=route):
                with self.call(route) as response:
                    body = response.read().decode()
                self.assertIn(allowed, body)
                self.assertNotIn(forbidden, body)
                self.assertNotIn('after snapshot', body)
                with self.assertRaises(HTTPError) as denied:
                    self.call(route, user='bob')
                self.assertEqual(denied.exception.code, 403)
        with self.assertRaises(HTTPError) as hidden:
            self.call('/v1/memories/get', identifier=self.bob['id'])
        self.assertEqual(hidden.exception.code, 404)
        self.assertEqual(self.memory.get(self.bob['id'], scope=Scope('team', 'bob'))['text'],
                         'private bob fact')

    def test_allowed_user_can_write_and_retrieve(self):
        with self.call('/v1/memories/add', text='alice fact') as response:
            self.assertEqual(response.status, 200)
        with self.call('/v1/memories/list') as response:
            self.assertIn('alice fact', response.read().decode())

    def test_other_user_denied_across_memory_and_learning_routes(self):
        for route in ['list', 'get', 'search', 'context', 'history', 'stats',
                      'add', 'update', 'delete', 'purge-expired', 'propose', 'answer']:
            with self.subTest(route=route), self.assertRaises(HTTPError) as caught:
                self.call('/v1/memories/' + route, user='bob', identifier=self.bob['id'])
            self.assertEqual(caught.exception.code, 403)
        for route in ['record', 'list', 'candidates', 'propose', 'evaluate', 'rollback', 'delete-experience']:
            with self.subTest(route=route), self.assertRaises(HTTPError) as caught:
                self.call('/v1/learning/' + route, user='bob')
            self.assertEqual(caught.exception.code, 403)
        self.assertEqual(self.memory.get(self.bob['id'], scope=Scope('team', 'bob'))['text'], 'private bob fact')

    def test_foreign_record_id_is_not_accessible_with_allowed_scope(self):
        with self.assertRaises(HTTPError) as caught:
            self.call('/v1/memories/get', identifier=self.bob['id'])
        self.assertEqual(caught.exception.code, 404)

    def test_forged_tenant_is_rejected(self):
        with self.assertRaises(HTTPError) as caught:
            self.call('/v1/memories/list', scope={'tenant': 'other', 'user': 'alice'})
        self.assertEqual(caught.exception.code, 400)

    def test_allowed_user_cannot_bypass_operation_permission(self):
        with self.assertRaises(HTTPError) as caught:
            self.call('/v1/learning/promote')
        self.assertEqual(caught.exception.code, 403)

    def test_invalid_user_policies_fail_at_startup(self):
        for users in [None, [], 'alice', ['alice', 'alice'], [''], [None], ['alice'] * 1001]:
            with self.subTest(users=str(users)[:50]), self.assertRaises(ValueError):
                make_server(self.memory, {KEY: {'tenant': 'team', 'permissions': ['memory:read'],
                                              'allowed_users': users}}, port=0)

    def test_strict_scope_rejects_unbounded_keys_before_binding(self):
        scoped = dict(tenant="team", permissions=["memory:read"], allowed_users=["alice"])
        for bad in ("team", dict(tenant="team", permissions=["memory:read"])):
            with self.subTest(policy=type(bad)), self.assertRaisesRegex(ValueError, "allowed_users"):
                make_server(self.memory, {KEY: scoped, "b"*40: bad}, port=0,
                            require_explicit_permissions=False, require_user_scope=True)

    def test_strict_scope_requires_boolean(self):
        with self.assertRaisesRegex(ValueError, "require_user_scope"):
            make_server(self.memory, {KEY: "team"}, port=0, require_user_scope="false")
