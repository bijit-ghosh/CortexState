"""Local authorization regressions; no external identity provider."""
import json
from pathlib import Path
import tempfile
import threading
import unittest
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from cortexstate import Memory, Scope
from cortexstate.authorization import ScopedTokens, AuthorizedMemory, _credential_policy
from cortexstate.server import make_server

KEY = 'p' * 40
POLICIES = {KEY: {'tenant': 'team', 'principal': 'alice', 'allowed_users': ['alice'], 'roles': ['writer']}}

class ScopedTokenTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.memory = Memory(Path(self.tmp.name)/'test.db')
        self.now = 1000
        self.tokens = ScopedTokens(POLICIES, clock=lambda: self.now)
        self.server = make_server(self.memory, POLICIES, port=0, scoped_tokens=self.tokens)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown(); self.server.server_close(); self.thread.join(); self.tmp.cleanup()

    def call(self, token, route='stats', scope=None, **payload):
        request = Request(f'http://127.0.0.1:{self.server.server_port}/v1/memories/{route}',
                          json.dumps({'scope': scope or {'user': 'alice'}, **payload}).encode(),
                          {'Authorization': 'Bearer '+token, 'Content-Type':'application/json'})
        try:
            with urlopen(request, timeout=5) as response: return response.status
        except HTTPError as error:
            status = error.code; error.close(); return status

    def token(self, **kwargs):
        return self.tokens.issue(KEY, user='alice', permissions=['memory:read'], **kwargs)

    def test_http_token_scope_and_read_only_role(self):
        token = self.token(agent='support', session='s1')
        scope = {'user':'alice', 'agent':'support', 'session':'s1'}
        self.assertEqual(self.call(token, scope=scope), 200)
        self.assertEqual(self.call(token, 'add', scope=scope, text='no'), 403)
        for wrong in [dict(scope,user='bob'),dict(scope,agent='other'),dict(scope,session='s2')]:
            self.assertEqual(self.call(token,scope=wrong),403)
        self.assertEqual(self.call(token,scope=dict(scope,tenant='other')),400)
        self.assertEqual(self.call(token+'x',scope=scope),401)

    def test_expiry_revocation_and_restart(self):
        token = self.token(ttl_seconds=5)
        self.assertEqual(self.call(token),200)
        self.now += 5
        self.assertEqual(self.call(token),401)
        token = self.token()
        self.assertTrue(self.tokens.revoke(token))
        self.assertEqual(self.call(token),401)
        self.assertIsNone(ScopedTokens(POLICIES).resolve(self.token(),{KEY:_credential_policy(POLICIES[KEY])}))

    def test_cannot_escalate_or_delegate_from_token(self):
        for options in [{'user':'bob','permissions':['memory:read']},
                        {'user':'alice','permissions':['learning:approve']},
                        {'user':'alice','permissions':['*']}]:
            with self.assertRaises(PermissionError): self.tokens.issue(KEY,**options)
        with self.assertRaises(PermissionError):
            self.tokens.issue(self.token(), user='alice',permissions=['memory:read'])
        for ttl in [0,901,True,1.5]:
            with self.assertRaises(ValueError): self.token(ttl_seconds=ttl)

    def test_native_memory_boundary_and_dynamic_revocation(self):
        token = self.token()
        current = {KEY:_credential_policy(POLICIES[KEY])}
        client = self.tokens.bind(self.memory, token)
        client.stats(scope=Scope('team','alice'))
        for scope in [Scope('team','bob'),Scope('other','alice')]:
            with self.assertRaises(PermissionError): client.stats(scope=scope)
        with self.assertRaises(PermissionError):client.add('no',scope=Scope('team','alice'))
        self.tokens.revoke(token)
        with self.assertRaises(PermissionError):client.stats(scope=Scope('team','alice'))

    def test_roles_parent_change_and_capacity(self):
        reader=_credential_policy({'tenant':'team','roles':['reader']})
        self.assertNotIn('memory:write',reader['permissions'])
        reviewer=_credential_policy({'tenant':'team','roles':['reviewer']})
        self.assertIn('learning:approve',reviewer['permissions'])
        self.assertNotIn('memory:write',reviewer['permissions'])
        for roles in [[],['unknown'],'reader']:
            with self.assertRaises(ValueError):_credential_policy({'tenant':'team','roles':roles})
        with self.assertRaises(ValueError):_credential_policy({'tenant':'team','roles':['reader'],'permissions':['memory:write']})
        token=self.token()
        self.assertIsNone(self.tokens.resolve(token,{}))
        self.assertIsNone(self.tokens.resolve(token,{KEY:reader}))
        bounded=ScopedTokens(POLICIES,capacity=1)
        bounded.issue(KEY,user='alice',permissions=['memory:read'])
        with self.assertRaises(ValueError):bounded.issue(KEY,user='alice',permissions=['memory:read'])

    def test_explicit_tenant_wide_compatibility_option(self):
        server=make_server(self.memory,{'l'*40:'team'},port=0,require_explicit_permissions=False)
        server.server_close()
        with self.assertRaises(ValueError):make_server(self.memory,{'l'*40:'team'},port=0)

    def test_parent_revocation_denies_existing_native_and_http_children(self):
        tokens = [self.token(), self.token(agent='support')]
        client = self.tokens.bind(self.memory, tokens[0])
        client.stats(scope=Scope('team', 'alice'))
        self.assertEqual(self.call(tokens[0]), 200)
        self.assertTrue(self.tokens.revoke_parent(KEY))
        self.assertFalse(self.tokens.revoke_parent(KEY))
        with self.assertRaises(PermissionError):
            client.stats(scope=Scope('team', 'alice'))
        for token in tokens:
            self.assertEqual(self.call(token), 401)
        with self.assertRaises(PermissionError): self.token()
        # Service-key rotation remains the server operator's responsibility.
        self.assertEqual(self.call(KEY), 200)

    def test_parent_revocation_preserves_other_principals(self):
        other = 'o' * 40
        tokens = ScopedTokens({**POLICIES, other: POLICIES[KEY]})
        revoked = tokens.issue(KEY, user='alice', permissions=['memory:read'])
        retained = tokens.issue(other, user='alice', permissions=['memory:read'])
        client = tokens.bind(self.memory, retained)
        tokens.revoke_parent(KEY)
        self.assertIsNone(tokens.resolve(revoked, {KEY:_credential_policy(POLICIES[KEY])}))
        client.stats(scope=Scope('team', 'alice'))
        tokens.issue(other, user='alice', permissions=['memory:read'])

    def test_parent_revocation_during_issuance_cannot_leave_valid_child(self):
        entered, release = threading.Event(), threading.Event()
        original = self.tokens._clock
        def clock():
            entered.set()
            if not release.wait(3): raise RuntimeError('test synchronization timeout')
            return original()
        self.tokens._clock = clock
        issued = []
        issuer = threading.Thread(target=lambda: issued.append(self.token()))
        issuer.start()
        self.assertTrue(entered.wait(3))
        revoker = threading.Thread(target=lambda: self.tokens.revoke_parent(KEY))
        revoker.start()
        release.set()
        issuer.join(3); revoker.join(3)
        self.assertFalse(issuer.is_alive()); self.assertFalse(revoker.is_alive())
        self.assertEqual(len(issued), 1)
        self.assertIsNone(self.tokens.resolve(issued[0], {KEY:_credential_policy(POLICIES[KEY])}))
        with self.assertRaises(PermissionError): self.token()
