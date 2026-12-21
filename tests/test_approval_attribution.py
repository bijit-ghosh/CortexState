"""Learning approval attribution through real local HTTP requests."""
import json
from pathlib import Path
import tempfile
import threading
import unittest
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from cortexstate import Memory, Scope
from cortexstate.learning import LearningLedger
from cortexstate.authorization import ScopedTokens
from cortexstate.server import make_server

KEY='a'*40
READER='r'*40
POLICIES={KEY:{'tenant':'team','principal':'reviewer-alice','allowed_users':['alice'],'roles':['reviewer']},
          READER:{'tenant':'team','principal':'read-only','allowed_users':['alice'],'roles':['reader']}}

class ApprovalAttributionTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.memory=Memory(Path(self.tmp.name)/'db')
        self.scope=Scope('team','alice')
        self.ledger=LearningLedger(self.memory)
        experience=self.ledger.record(scope=self.scope,task='support',outcome='success',summary='Verified fix',consent=True)
        self.candidate=self.ledger.propose(scope=self.scope,evidence_ids=[experience['id']],content='Use the verified fix')
        self.ledger.evaluate(self.candidate['id'],scope=self.scope,suite='local-fixture',evaluator='fixture',total=10,
                             baseline_passed=8,candidate_passed=9,safety_regressions=0,baseline_tokens=100,
                             candidate_tokens=100,baseline_latency_ms=10,candidate_latency_ms=10,heldout=True)
        self.now=1000
        self.tokens=ScopedTokens(POLICIES,clock=lambda: self.now)
        self.server=make_server(self.memory,POLICIES,port=0,scoped_tokens=self.tokens)
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()

    def tearDown(self):
        self.server.shutdown();self.server.server_close();self.thread.join();self.tmp.cleanup()

    def call(self,key=KEY,user='alice',**payload):
        return self.request('/v1/learning/promote',key,user,
                            {'identifier':self.candidate['id'],**payload})

    def request(self,route,key,user,payload=None):
        request=Request(f'http://127.0.0.1:{self.server.server_port}{route}',
                        json.dumps({'scope':{'user':user},**(payload or {})}).encode(),
                        {'Authorization':'Bearer '+key,'Content-Type':'application/json'})
        try:
            with urlopen(request,timeout=5) as response:return response.status,json.load(response)
        except HTTPError as error:
            status=error.code;error.close();return status,None

    def test_omitted_identity_is_assigned_from_principal(self):
        status,body=self.call()
        self.assertEqual(status,200)
        self.assertEqual(body['result']['approved_by'],'reviewer-alice')
        self.assertEqual(body['result']['status'],'promoted')

    def test_matching_identity_remains_compatible_and_retry_keeps_attribution(self):
        self.assertEqual(self.call(approved_by='reviewer-alice')[0],200)
        self.assertEqual(self.call()[1]['result']['approved_by'],'reviewer-alice')

    def test_forged_identity_does_not_mutate_candidate_or_memory(self):
        for value in ['someone-else',None,[],{'principal':'reviewer-alice'}]:
            self.assertEqual(self.call(approved_by=value)[0],403)
        candidate=self.ledger.get_candidate(self.candidate['id'],scope=self.scope)
        self.assertEqual(candidate['status'],'evaluated')
        self.assertIsNone(candidate['approved_by'])
        self.assertEqual(self.memory.list(scope=self.scope),[])

    def test_reader_and_foreign_user_still_denied(self):
        self.assertEqual(self.call(key=READER)[0],403)
        self.assertEqual(self.call(user='bob')[0],403)
        self.assertEqual(self.ledger.get_candidate(self.candidate['id'],scope=self.scope)['status'],'evaluated')

    def test_delegated_token_keeps_parent_principal_attribution(self):
        token=self.tokens.issue(KEY,user='alice',permissions=['learning:approve'])
        self.assertEqual(self.call(key=token,approved_by='forged')[0],403)
        status,body=self.call(key=token)
        self.assertEqual(status,200)
        self.assertEqual(body['result']['approved_by'],'reviewer-alice')

    def test_scoped_token_lifecycle_across_promotion_and_retrieval(self):
        permissions=['memory:read','learning:approve']
        list_route='/v1/memories/list'
        reader=self.tokens.issue(KEY,user='alice',permissions=['memory:read'])
        expired=self.tokens.issue(KEY,user='alice',permissions=permissions,ttl_seconds=5)
        self.now+=5
        revoked=self.tokens.issue(KEY,user='alice',permissions=permissions)
        self.assertTrue(self.tokens.revoke(revoked))
        active=self.tokens.issue(KEY,user='alice',permissions=permissions)

        for token,user,status in [(expired,'alice',401),(revoked,'alice',401),(active,'bob',403)]:
            with self.subTest(expected_status=status,user=user):
                self.assertEqual(self.call(key=token,user=user)[0],status)
                self.assertEqual(self.request(list_route,token,user)[0],status)
        self.assertEqual(self.call(key=reader)[0],403)
        self.assertEqual(self.ledger.get_candidate(self.candidate['id'],scope=self.scope)['status'],'evaluated')
        self.assertEqual(self.memory.list(scope=self.scope),[])

        status,promotion=self.call(key=active)
        self.assertEqual(status,200)
        lesson=promotion['result']
        self.assertEqual(lesson['approved_by'],'reviewer-alice')
        self.assertEqual(lesson['status'],'promoted')
        status,result=self.request(list_route,reader,'alice')
        self.assertEqual(status,200)
        self.assertEqual([record['id'] for record in result['result']],[lesson['memory_id']])
        self.assertEqual(result['result'][0]['text'],'Use the verified fix')
