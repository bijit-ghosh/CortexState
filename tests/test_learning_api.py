import json
from pathlib import Path
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from cortexstate import Memory
from cortexstate.client import Client
from cortexstate.server import make_server, self_approving_keys

RECORDER = "r" * 40
EVALUATOR = "e" * 40
APPROVER = "p" * 40
ADMIN = "a" * 40
OTHER_TENANT = "o" * 40
SCOPE = {"user": "alice", "agent": "bot"}
SCORECARD = dict(suite="holdout-v1", evaluator="eval-service", total=10, baseline_passed=5,
                 candidate_passed=6, safety_regressions=0, baseline_tokens=100,
                 candidate_tokens=90, baseline_latency_ms=10.0, candidate_latency_ms=9.0,
                 heldout=True)


class Service:
    def __init__(self, credentials, **options):
        self.tmp = tempfile.TemporaryDirectory()
        self.memory = Memory(Path(self.tmp.name) / "service.db")
        self.server = make_server(self.memory, credentials, port=0, **options)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def client(self, key):
        return Client(self.url, key)

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.tmp.cleanup()


def status_of(call):
    try:
        call()
    except HTTPError as error:
        return error.code, json.load(error)
    return 200, None


class RoleScopedKeyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.service = Service({
            RECORDER: {"tenant": "acme", "roles": ["memory", "learning"]},
            EVALUATOR: {"tenant": "acme", "roles": ["evaluator"]},
            APPROVER: {"tenant": "acme", "roles": ["approver"]},
            ADMIN: "acme",
            OTHER_TENANT: {"tenant": "globex", "roles": ["memory", "learning", "evaluator", "approver"]},
        })

    @classmethod
    def tearDownClass(cls):
        cls.service.close()

    def setUp(self):
        self.recorder = self.service.client(RECORDER)
        self.evaluator = self.service.client(EVALUATOR)
        self.approver = self.service.client(APPROVER)
        self.admin = self.service.client(ADMIN)

    def staged_candidate(self, content="Escalate refunds over $500 to a human"):
        exp = self.recorder.call("learning-record", scope=SCOPE, task="refunds", outcome="success",
                                 summary="escalation avoided a chargeback", consent=True)
        return self.recorder.call("learning-propose", scope=SCOPE, evidence_ids=[exp["id"]], content=content)

    def test_each_role_can_only_call_its_own_routes(self):
        cand = self.staged_candidate()
        code, body = status_of(lambda: self.recorder.call(
            "learning-evaluate", scope=SCOPE, identifier=cand["id"], **SCORECARD))
        self.assertEqual(code, 403)
        self.assertIn("evaluator", body["detail"])
        code, _ = status_of(lambda: self.recorder.call("learning-promote", scope=SCOPE, identifier=cand["id"], approved_by="x"))
        self.assertEqual(code, 403)
        code, _ = status_of(lambda: self.evaluator.call("learning-record", scope=SCOPE, task="t", outcome="success", summary="s", consent=True))
        self.assertEqual(code, 403)
        code, _ = status_of(lambda: self.evaluator.call("add", scope=SCOPE, text="a fact"))
        self.assertEqual(code, 403)
        code, _ = status_of(lambda: self.approver.call("add", scope=SCOPE, text="a fact"))
        self.assertEqual(code, 403)

    def test_split_roles_complete_the_pipeline(self):
        cand = self.staged_candidate()
        evaluated = self.evaluator.call("learning-evaluate", scope=SCOPE, identifier=cand["id"], **SCORECARD)
        self.assertEqual(evaluated["status"], "evaluated")
        promoted = self.approver.call("learning-promote", scope=SCOPE, identifier=cand["id"], approved_by="on-call reviewer")
        self.assertEqual(promoted["status"], "promoted")
        hits = self.recorder.call("search", scope=SCOPE, query="escalate refunds")
        self.assertEqual([hit["id"] for hit in hits], [promoted["memory_id"]])

    def test_principals_are_assigned_from_the_key_not_the_body(self):
        cand = self.staged_candidate("Lesson with audit trail")
        evaluated = self.evaluator.call("learning-evaluate", scope=SCOPE, identifier=cand["id"], **SCORECARD)
        promoted = self.approver.call("learning-promote", scope=SCOPE, identifier=cand["id"], approved_by="any label")
        self.assertRegex(evaluated["evaluation"]["principal"], r"^key:[0-9a-f]{12}$")
        self.assertRegex(promoted["approved_principal"], r"^key:[0-9a-f]{12}$")
        self.assertNotEqual(evaluated["evaluation"]["principal"], promoted["approved_principal"])
        self.assertNotIn(EVALUATOR, json.dumps(evaluated))
        self.assertNotIn(APPROVER, json.dumps(promoted))

    def test_clients_cannot_choose_their_principal(self):
        cand = self.staged_candidate("Spoof attempt")
        code, body = status_of(lambda: self.evaluator.call(
            "learning-evaluate", scope=SCOPE, identifier=cand["id"], principal="key:forged", **SCORECARD))
        self.assertEqual(code, 400)
        self.assertIn("principal", body["detail"])
        self.evaluator.call("learning-evaluate", scope=SCOPE, identifier=cand["id"], **SCORECARD)
        code, _ = status_of(lambda: self.approver.call(
            "learning-promote", scope=SCOPE, identifier=cand["id"], approved_by="x", principal="key:forged"))
        self.assertEqual(code, 400)
        code, _ = status_of(lambda: self.approver.call(
            "learning-reject", scope=SCOPE, identifier=cand["id"], reason="x", principal="key:forged"))
        self.assertEqual(code, 400)

    def test_legacy_string_key_keeps_every_role(self):
        cand = self.staged_candidate("Admin path")
        self.admin.call("learning-evaluate", scope=SCOPE, identifier=cand["id"], **SCORECARD)
        self.assertEqual(self.admin.call("learning-promote", scope=SCOPE, identifier=cand["id"],
                                         approved_by="admin")["status"], "promoted")

    def test_roles_do_not_cross_tenants(self):
        cand = self.staged_candidate("Tenant isolation")
        foreign = self.service.client(OTHER_TENANT)
        code, _ = status_of(lambda: foreign.call("learning-evaluate", scope=SCOPE, identifier=cand["id"], **SCORECARD))
        self.assertEqual(code, 404)
        self.assertEqual(foreign.call("learning-candidates", scope=SCOPE), [])

    def test_unknown_routes_are_404_not_403(self):
        request = Request(self.service.url + "/v1/nowhere/op", json.dumps({"scope": SCOPE}).encode(),
                          {"Authorization": f"Bearer {EVALUATOR}", "Content-Type": "application/json"})
        with self.assertRaises(HTTPError) as caught:
            urlopen(request)
        self.assertEqual(caught.exception.code, 404)

    def test_not_found_messages_name_the_missing_object(self):
        code, body = status_of(lambda: self.admin.call("learning-promote", scope=SCOPE, identifier="missing", approved_by="x"))
        self.assertEqual(code, 404)
        self.assertEqual(body["error"], "learning candidate not found")
        code, body = status_of(lambda: self.admin.call("get", scope=SCOPE, identifier="missing"))
        self.assertEqual((code, body["error"]), (404, "memory not found"))

    def test_http_cannot_edit_or_forge_promoted_lessons(self):
        cand = self.staged_candidate("Immutable once promoted")
        self.evaluator.call("learning-evaluate", scope=SCOPE, identifier=cand["id"], **SCORECARD)
        promoted = self.approver.call("learning-promote", scope=SCOPE, identifier=cand["id"], approved_by="reviewer")
        record = self.recorder.call("get", scope=SCOPE, identifier=promoted["memory_id"])
        code, body = status_of(lambda: self.recorder.call(
            "update", scope=SCOPE, identifier=record["id"], text="tampered", expected_revision=record["revision"]))
        self.assertEqual(code, 409)
        self.assertIn("read-only", body["error"])
        code, _ = status_of(lambda: self.recorder.call(
            "add", scope=SCOPE, text="forged", metadata={"evaluation_id": "fake"}))
        self.assertEqual(code, 400)

    def test_rollback_after_memory_api_delete_over_http(self):
        cand = self.staged_candidate("Delete then roll back")
        self.evaluator.call("learning-evaluate", scope=SCOPE, identifier=cand["id"], **SCORECARD)
        promoted = self.approver.call("learning-promote", scope=SCOPE, identifier=cand["id"], approved_by="reviewer")
        record = self.recorder.call("get", scope=SCOPE, identifier=promoted["memory_id"])
        self.recorder.call("delete", scope=SCOPE, identifier=record["id"], expected_revision=record["revision"])
        rolled = self.approver.call("learning-rollback", scope=SCOPE, identifier=cand["id"], expected_revision=record["revision"])
        self.assertEqual(rolled["status"], "rolled_back")


class SeparatedDutiesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.service = Service({ADMIN: "acme", APPROVER: {"tenant": "acme", "roles": ["approver"]},
                               EVALUATOR: {"tenant": "acme", "roles": ["evaluator"]},
                               RECORDER: {"tenant": "acme", "roles": ["memory", "learning"]}},
                              separate_duties=True)

    @classmethod
    def tearDownClass(cls):
        cls.service.close()

    def staged(self):
        recorder = self.service.client(RECORDER)
        exp = recorder.call("learning-record", scope=SCOPE, task="t", outcome="success", summary="s", consent=True)
        return recorder.call("learning-propose", scope=SCOPE, evidence_ids=[exp["id"]], content="a lesson")

    def test_one_key_cannot_evaluate_and_approve(self):
        admin = self.service.client(ADMIN)
        cand = self.staged()
        admin.call("learning-evaluate", scope=SCOPE, identifier=cand["id"], **SCORECARD)
        code, body = status_of(lambda: admin.call("learning-promote", scope=SCOPE, identifier=cand["id"], approved_by="me"))
        self.assertEqual(code, 409)
        self.assertIn("must differ", body["error"])
        self.assertEqual(admin.call("learning-candidates", scope=SCOPE, status="evaluated")[0]["id"], cand["id"])

    def test_a_second_key_can_approve(self):
        cand = self.staged()
        self.service.client(EVALUATOR).call("learning-evaluate", scope=SCOPE, identifier=cand["id"], **SCORECARD)
        promoted = self.service.client(APPROVER).call("learning-promote", scope=SCOPE, identifier=cand["id"], approved_by="reviewer")
        self.assertEqual(promoted["status"], "promoted")


class CredentialValidationTests(unittest.TestCase):
    def build(self, credentials):
        with tempfile.TemporaryDirectory() as tmp:
            return make_server(Memory(Path(tmp) / "v.db"), credentials, port=0).server_close()

    def test_malformed_credentials_are_rejected(self):
        bad = [{ADMIN: {"tenant": "acme", "roles": []}},
               {ADMIN: {"tenant": "acme", "roles": ["root"]}},
               {ADMIN: {"tenant": "acme", "roles": "approver"}},
               {ADMIN: {"roles": ["memory"]}},
               {ADMIN: {"tenant": "acme", "extra": 1}},
               {ADMIN: 7},
               {"short": "acme"}]
        for credentials in bad:
            with self.assertRaises(ValueError, msg=credentials):
                self.build(credentials)
        self.build({ADMIN: {"tenant": "acme"}})  # roles default to all


class SelfApprovalWarningTests(unittest.TestCase):
    def test_flags_only_keys_that_can_evaluate_and_approve(self):
        flagged = self_approving_keys({
            ADMIN: "acme",
            RECORDER: {"tenant": "acme", "roles": ["memory", "learning"]},
            EVALUATOR: {"tenant": "acme", "roles": ["evaluator"]},
            APPROVER: {"tenant": "acme", "roles": ["approver"]},
        })
        self.assertEqual(len(flagged), 1)
        self.assertRegex(flagged[0], r"^key:[0-9a-f]{12}$")
        self.assertEqual(self_approving_keys({EVALUATOR: {"tenant": "acme", "roles": ["evaluator"]}}), [])


class ReadinessTests(unittest.TestCase):
    def test_ready_pings_the_store_and_health_stays_liveness_only(self):
        service = Service({ADMIN: "acme"})
        try:
            with urlopen(service.url + "/ready") as response:
                self.assertEqual(json.load(response), {"service": "cortexstate", "status": "ready"})
            with urlopen(service.url + "/health") as response:
                self.assertEqual(json.load(response)["status"], "alive")
            service.memory.path = str(Path(service.tmp.name) / "missing-dir" / "gone.db")
            with self.assertRaises(HTTPError) as caught:
                urlopen(service.url + "/ready")
            self.assertEqual(caught.exception.code, 503)
        finally:
            service.close()


if __name__ == "__main__":
    unittest.main()
