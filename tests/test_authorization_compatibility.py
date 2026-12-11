"""Local HTTP compatibility of scoped authorization and ledger separation of duties."""
import json
from pathlib import Path
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request,urlopen
from cortexstate import Memory,Scope
from cortexstate.authorization import ScopedTokens
from cortexstate.learning import LearningLedger
from cortexstate.server import make_server

A='a'*40; E='e'*40; P='p'*40
POLICIES={A:{'tenant':'team','principal':'admin','roles':['admin'],'allowed_users':['alice']},
          E:{'tenant':'team','principal':'evaluator','roles':['evaluator'],'allowed_users':['alice']},
          P:{'tenant':'team','principal':'approver','roles':['approver'],'allowed_users':['alice']}}
SCORE=dict(suite='fixture',evaluator='fixture-label',total=10,baseline_passed=8,candidate_passed=9,
           safety_regressions=0,baseline_tokens=100,candidate_tokens=100,baseline_latency_ms=10,
           candidate_latency_ms=10,heldout=True)

class AuthorizationCompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.memory=Memory(Path(self.tmp.name)/'db')
        self.scope=Scope('team','alice');self.ledger=LearningLedger(self.memory)
        exp=self.ledger.record(scope=self.scope,task='task',outcome='success',summary='verified fixture',consent=True)
        self.candidate=self.ledger.propose(scope=self.scope,evidence_ids=[exp['id']],content='Fixture lesson')
        self.tokens=ScopedTokens(POLICIES)
        self.server=make_server(self.memory,POLICIES,port=0,scoped_tokens=self.tokens,separate_duties=True)
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()

    def tearDown(self):
        self.server.shutdown();self.server.server_close();self.thread.join();self.tmp.cleanup()

    def call(self,key,operation,user='alice',**payload):
        request=Request(f'http://127.0.0.1:{self.server.server_port}/v1/learning/{operation}',
                        json.dumps({'scope':{'user':user},'identifier':self.candidate['id'],**payload}).encode(),
                        {'Authorization':'Bearer '+key,'Content-Type':'application/json'})
        try:
            with urlopen(request,timeout=5) as response:return response.status,json.load(response)
        except HTTPError as error:
            status=error.code;error.close();return status,None

    def test_distinct_role_aliases_complete_pipeline_with_credential_attribution(self):
        status,evaluation=self.call(E,'evaluate',**SCORE);self.assertEqual(status,200)
        status,promotion=self.call(P,'promote');self.assertEqual(status,200)
        self.assertNotEqual(evaluation['result']['evaluation']['principal'],promotion['result']['approved_principal'])
        self.assertEqual(promotion['result']['approved_by'],'approver')
        self.assertNotIn(P,json.dumps(promotion));self.assertNotIn(E,json.dumps(evaluation))

    def test_same_credential_cannot_evaluate_and_approve(self):
        self.assertEqual(self.call(A,'evaluate',**SCORE)[0],200)
        self.assertEqual(self.call(A,'promote')[0],409)
        self.assertEqual(self.memory.list(scope=self.scope),[])

    def test_delegated_tokens_do_not_create_a_new_approver_identity(self):
        evaluator=self.tokens.issue(A,user='alice',permissions=['learning:evaluate'])
        approver=self.tokens.issue(A,user='alice',permissions=['learning:approve'])
        self.assertEqual(self.call(evaluator,'evaluate',**SCORE)[0],200)
        self.assertEqual(self.call(approver,'promote')[0],409)
        self.assertEqual(self.call(P,'promote')[0],200)

    def test_role_and_user_boundaries_are_preserved(self):
        self.assertEqual(self.call(E,'promote')[0],403)
        self.assertEqual(self.call(P,'evaluate',**SCORE)[0],403)
        for key,operation,payload in [(E,'evaluate',SCORE),(P,'promote',{})]:
            self.assertEqual(self.call(key,operation,user='bob',**payload)[0],403)

    def test_request_body_cannot_choose_authenticated_identity(self):
        self.assertEqual(self.call(E,'evaluate',principal='forged',**SCORE)[0],400)
        self.assertEqual(self.call(E,'evaluate',**SCORE)[0],200)
        self.assertEqual(self.call(P,'promote',principal='forged')[0],400)
        self.assertEqual(self.call(P,'promote',approved_by='forged')[0],403)
        self.assertEqual(self.memory.list(scope=self.scope),[])

    def test_additive_schema_upgrade_preserves_existing_candidate(self):
        with self.memory._db() as db:
            db.execute('ALTER TABLE learning_candidates DROP COLUMN approved_principal')
            db.execute('ALTER TABLE learning_evaluations DROP COLUMN principal')
        LearningLedger(self.memory);LearningLedger(self.memory)
        self.assertEqual(self.ledger.get_candidate(self.candidate['id'],scope=self.scope)['content'],'Fixture lesson')
        self.assertEqual(self.call(E,'evaluate',**SCORE)[0],200)
        self.assertEqual(self.call(P,'promote')[0],200)

    def test_unattributed_old_scorecard_needs_authenticated_re_evaluation(self):
        self.ledger.evaluate(self.candidate['id'],scope=self.scope,**SCORE)
        self.assertEqual(self.call(P,'promote')[0],409)
        self.assertEqual(self.memory.list(scope=self.scope),[])
        self.assertEqual(self.call(E,'evaluate',**SCORE)[0],200)
        self.assertEqual(self.call(P,'promote')[0],200)
