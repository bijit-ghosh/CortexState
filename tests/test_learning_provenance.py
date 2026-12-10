"""Memory provenance boundaries through native calls and a real local HTTP server."""
import json
from pathlib import Path
import tempfile
import threading
import unittest
from urllib.request import Request,urlopen
from urllib.error import HTTPError
from cortexstate import Memory,Scope,Conflict,NotFound
from cortexstate.learning import LearningLedger
from cortexstate.server import make_server

KEY='p'*40
class LearningProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.memory=Memory(Path(self.tmp.name)/'db');self.scope=Scope('team','alice')
        self.normal=self.memory.add('ordinary',scope=self.scope)
        ledger=LearningLedger(self.memory)
        exp=ledger.record(scope=self.scope,task='fixture',outcome='success',summary='verified fixture',consent=True)
        self.candidate=ledger.propose(scope=self.scope,evidence_ids=[exp['id']],content='Approved fixture lesson')
        ledger.evaluate(self.candidate['id'],scope=self.scope,suite='fixture',evaluator='fixture',total=10,baseline_passed=8,candidate_passed=9,safety_regressions=0,baseline_tokens=10,candidate_tokens=10,baseline_latency_ms=1,candidate_latency_ms=1,heldout=True)
        self.server=make_server(self.memory,{KEY:{'tenant':'team','principal':'admin','roles':['admin'],'allowed_users':['alice']}},port=0)
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
    def tearDown(self):self.server.shutdown();self.server.server_close();self.thread.join();self.tmp.cleanup()
    def call(self,route,user='alice',**payload):
        request=Request(f'http://127.0.0.1:{self.server.server_port}/v1/{route}',json.dumps({'scope':{'user':user},**payload}).encode(),{'Authorization':'Bearer '+KEY,'Content-Type':'application/json'})
        try:
            with urlopen(request,timeout=5) as response:return response.status,json.load(response)
        except HTTPError as error:
            code=error.code;error.close();return code,None
    def promote(self):
        status,body=self.call('learning/promote',identifier=self.candidate['id']);self.assertEqual(status,200)
        return self.memory.get(body['result']['memory_id'],scope=self.scope)
    def test_new_memory_cannot_forge_reserved_identifiers(self):
        for key in ['learning_candidate_id','evaluation_id']:
            with self.assertRaises(ValueError):self.memory.add('fake',scope=self.scope,metadata={key:'forged'})
            self.assertEqual(self.call('memories/add',text='fake',metadata={key:'forged'})[0],400)
        self.assertEqual(len(self.memory.list(scope=self.scope)),1)
    def test_updates_cannot_attach_forged_provenance(self):
        for key in ['learning_candidate_id','evaluation_id']:
            self.assertEqual(self.call('memories/update',identifier=self.normal['id'],text='fake',expected_revision=1,metadata={key:'forged'})[0],400)
        self.assertEqual(self.memory.get(self.normal['id'],scope=self.scope)['revision'],1)
    def test_promoted_lesson_cannot_be_rewritten_or_stripped(self):
        record=self.promote()
        for metadata in [None,{}, {'source':'ordinary'}]:
            with self.assertRaises(Conflict):self.memory.update(record['id'],'replacement',scope=self.scope,expected_revision=1,metadata=metadata)
            self.assertEqual(self.call('memories/update',identifier=record['id'],text='replacement',expected_revision=1,metadata=metadata)[0],409)
        self.assertEqual(len(self.memory.history(record['id'],scope=self.scope)),1)
    def test_promotion_and_retry_keep_valid_provenance(self):
        first=self.promote();second=self.promote()
        self.assertEqual(first['id'],second['id'])
        self.assertEqual(first['metadata']['learning_candidate_id'],self.candidate['id'])
        self.assertTrue(first['metadata']['evaluation_id'])
    def test_scope_checks_remain_enforced(self):
        record=self.promote()
        with self.assertRaises(NotFound):self.memory.get(record['id'],scope=Scope('other','alice'))
        self.assertEqual(self.call('memories/get',user='bob',identifier=record['id'])[0],403)
