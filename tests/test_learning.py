from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from cortexstate import Conflict, Memory, NotFound, Scope
from cortexstate.learning import LearningLedger

GOOD = dict(suite="holdout-v1", evaluator="eval-service", total=10, baseline_passed=5,
            candidate_passed=6, safety_regressions=0, baseline_tokens=100,
            candidate_tokens=90, baseline_latency_ms=10.0, candidate_latency_ms=9.0,
            heldout=True)


class LedgerBase(unittest.TestCase):
    separate_duties = False

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "ledger.db"
        self.memory = Memory(self.path)
        self.ledger = LearningLedger(self.memory, separate_duties=self.separate_duties)
        self.scope = Scope("acme", "alice", "bot")

    def experience(self, **overrides):
        fields = dict(scope=self.scope, task="refund flow", outcome="success",
                      summary="Escalating large refunds avoided a chargeback", consent=True)
        fields.update(overrides)
        return self.ledger.record(**fields)

    def candidate(self, content="Escalate refunds over $500 to a human"):
        exp = self.experience()
        return self.ledger.propose(scope=self.scope, evidence_ids=[exp["id"]], content=content), exp

    def evaluated(self, **overrides):
        cand, exp = self.candidate()
        fields = {**GOOD, **overrides}
        return self.ledger.evaluate(cand["id"], scope=self.scope, **fields), exp

    def promoted(self):
        cand, exp = self.evaluated()
        return self.ledger.promote(cand["id"], scope=self.scope, approved_by="reviewer"), exp


class RecordTests(LedgerBase):
    def test_consent_is_required(self):
        for consent in (False, None, "yes", 1):
            with self.assertRaises(ValueError):
                self.experience(consent=consent)

    def test_outcome_and_size_validation(self):
        with self.assertRaises(ValueError):
            self.experience(outcome="great")
        with self.assertRaises(ValueError):
            self.experience(summary="x" * 4097)
        with self.assertRaises(ValueError):
            self.experience(measures={"latency": float("nan")})
        with self.assertRaises(ValueError):
            self.experience(source=["not", "an", "object"])

    def test_event_key_is_idempotent_and_detects_conflicting_reuse(self):
        first = self.experience(event_key="run-1")
        again = self.experience(event_key="run-1")
        self.assertEqual(first["id"], again["id"])
        self.assertEqual(len(self.ledger.list(scope=self.scope)), 1)
        with self.assertRaises(Conflict):
            self.experience(event_key="run-1", summary="a different summary")

    def test_experiences_are_exact_scope_and_marked_untrusted(self):
        exp = self.experience()
        self.assertEqual(exp["trust"], "untrusted_experience_data")
        other = Scope("acme", "bob", "bot")
        self.assertEqual(self.ledger.list(scope=other), [])
        self.assertEqual(len(self.ledger.list(scope=self.scope)), 1)

    def test_list_pagination_and_limits(self):
        clock = iter(range(1000, 2000))
        memory = Memory(Path(self.tmp.name) / "paged.db", clock=lambda: next(clock))
        ledger = LearningLedger(memory)
        for index in range(5):
            ledger.record(scope=self.scope, task="t", outcome="success", summary=f"s{index}", consent=True)
        newest = ledger.list(scope=self.scope, limit=2)
        self.assertEqual([item["summary"] for item in newest], ["s4", "s3"])
        older = ledger.list(scope=self.scope, limit=10, before=newest[-1]["created_at"])
        self.assertEqual([item["summary"] for item in older], ["s2", "s1", "s0"])
        with self.assertRaises(ValueError):
            ledger.list(scope=self.scope, limit=0)
        with self.assertRaises(ValueError):
            ledger.list(scope=self.scope, before=float("inf"))


class ProposeTests(LedgerBase):
    def test_candidate_requires_same_scope_evidence(self):
        exp = self.experience()
        other = Scope("acme", "bob", "bot")
        with self.assertRaises(NotFound):
            self.ledger.propose(scope=other, evidence_ids=[exp["id"]], content="stolen lesson")
        with self.assertRaises(NotFound):
            self.ledger.propose(scope=self.scope, evidence_ids=["missing"], content="x")

    def test_evidence_list_validation(self):
        exp = self.experience()
        for ids in ([], [exp["id"], exp["id"]], "abc", [exp["id"]] * 21):
            with self.assertRaises(ValueError):
                self.ledger.propose(scope=self.scope, evidence_ids=ids, content="x")
        with self.assertRaises(ValueError):
            self.ledger.propose(scope=self.scope, evidence_ids=[exp["id"]], content="x", category="invalid")

    def test_candidate_starts_unevaluated_and_untrusted(self):
        cand, exp = self.candidate()
        self.assertEqual(cand["status"], "candidate")
        self.assertEqual(cand["evidence_ids"], [exp["id"]])
        self.assertIsNone(cand["evaluation"])
        self.assertEqual(cand["trust"], "untrusted_candidate_data")

    def test_candidates_are_not_retrievable_until_promoted(self):
        self.candidate("Escalate refunds over $500")
        self.assertEqual(self.memory.search("escalate refunds", scope=self.scope), [])


class GateTests(LedgerBase):
    def assert_gate(self, passed, **overrides):
        cand, _ = self.candidate()
        result = self.ledger.evaluate(cand["id"], scope=self.scope, **{**GOOD, **overrides})
        self.assertIs(result["evaluation"]["passed"], passed, overrides)
        self.assertEqual(result["status"], "evaluated" if passed else "needs_revision")
        return cand

    def test_gain_in_any_single_dimension_passes(self):
        self.assert_gate(True)
        self.assert_gate(True, candidate_tokens=100, candidate_latency_ms=10.0)  # quality only
        self.assert_gate(True, candidate_passed=5, candidate_latency_ms=10.0)    # tokens only
        self.assert_gate(True, candidate_passed=5, candidate_tokens=100)         # latency only

    def test_any_regression_or_missing_gain_fails(self):
        self.assert_gate(False, candidate_passed=4)
        self.assert_gate(False, candidate_tokens=101)
        self.assert_gate(False, candidate_latency_ms=10.5)
        self.assert_gate(False, safety_regressions=1)
        self.assert_gate(False, candidate_passed=5, candidate_tokens=100, candidate_latency_ms=10.0)

    def test_invalid_scorecards_are_refused(self):
        cand, _ = self.candidate()
        bad = [dict(heldout=False), dict(heldout="yes"), dict(candidate_passed=11),
               dict(baseline_passed=-1), dict(total=0), dict(candidate_latency_ms=float("nan")),
               dict(baseline_latency_ms=-1.0), dict(candidate_tokens=True), dict(suite=" ")]
        for override in bad:
            with self.assertRaises(ValueError, msg=override):
                self.ledger.evaluate(cand["id"], scope=self.scope, **{**GOOD, **override})
        self.assertIsNone(self.ledger.get_candidate(cand["id"], scope=self.scope)["evaluation"])

    def test_promotion_requires_a_passing_scorecard(self):
        cand, _ = self.candidate()
        with self.assertRaises(Conflict):
            self.ledger.promote(cand["id"], scope=self.scope, approved_by="reviewer")
        self.ledger.evaluate(cand["id"], scope=self.scope, **{**GOOD, "safety_regressions": 2})
        with self.assertRaises(Conflict):
            self.ledger.promote(cand["id"], scope=self.scope, approved_by="reviewer")

    def test_latest_scorecard_decides(self):
        cand, _ = self.candidate()
        self.ledger.evaluate(cand["id"], scope=self.scope, **GOOD)
        self.ledger.evaluate(cand["id"], scope=self.scope, **{**GOOD, "candidate_passed": 3})
        self.assertEqual(self.ledger.get_candidate(cand["id"], scope=self.scope)["status"], "needs_revision")
        with self.assertRaises(Conflict):
            self.ledger.promote(cand["id"], scope=self.scope, approved_by="reviewer")

    def test_evaluation_is_exact_scope(self):
        cand, _ = self.candidate()
        with self.assertRaises(NotFound):
            self.ledger.evaluate(cand["id"], scope=Scope("acme", "bob", "bot"), **GOOD)


class PromotionTests(LedgerBase):
    def test_promotion_adds_retrievable_lesson_with_provenance(self):
        promoted, exp = self.promoted()
        self.assertEqual(promoted["status"], "promoted")
        self.assertEqual(promoted["approved_by"], "reviewer")
        record = self.memory.get(promoted["memory_id"], scope=self.scope)
        self.assertEqual(record["metadata"]["learning_candidate_id"], promoted["id"])
        self.assertEqual(record["metadata"]["experience_ids"], [exp["id"]])
        self.assertEqual(record["metadata"]["source"], "deployment_outcome_review")
        hits = self.memory.search("escalate refunds", scope=self.scope)
        self.assertEqual([hit["id"] for hit in hits], [record["id"]])

    def test_promote_is_idempotent(self):
        promoted, _ = self.promoted()
        again = self.ledger.promote(promoted["id"], scope=self.scope, approved_by="someone else")
        self.assertEqual(again["memory_id"], promoted["memory_id"])
        self.assertEqual(len(self.memory.list(scope=self.scope)), 1)

    def test_rejected_candidate_cannot_be_evaluated_or_promoted(self):
        cand, _ = self.evaluated()
        rejected = self.ledger.reject(cand["id"], scope=self.scope, reason="not useful")
        self.assertEqual(rejected["status"], "rejected")
        with self.assertRaises(Conflict):
            self.ledger.promote(cand["id"], scope=self.scope, approved_by="reviewer")
        with self.assertRaises(Conflict):
            self.ledger.evaluate(cand["id"], scope=self.scope, **GOOD)

    def test_promoted_candidate_cannot_be_rejected_or_reevaluated(self):
        promoted, _ = self.promoted()
        with self.assertRaises(Conflict):
            self.ledger.reject(promoted["id"], scope=self.scope, reason="changed mind")
        with self.assertRaises(Conflict):
            self.ledger.evaluate(promoted["id"], scope=self.scope, **GOOD)

    def test_failed_write_returns_candidate_to_evaluated(self):
        cand, _ = self.evaluated()
        original = self.memory._add_lesson

        def boom(*args, **kwargs):
            raise RuntimeError("storage unavailable")

        self.memory._add_lesson = boom
        with self.assertRaises(RuntimeError):
            self.ledger.promote(cand["id"], scope=self.scope, approved_by="reviewer")
        self.memory._add_lesson = original
        self.assertEqual(self.ledger.get_candidate(cand["id"], scope=self.scope)["status"], "evaluated")
        self.assertEqual(self.ledger.promote(cand["id"], scope=self.scope, approved_by="reviewer")["status"], "promoted")

    def test_list_candidates_filters_by_status(self):
        promoted, _ = self.promoted()
        second, _ = self.candidate("another lesson")
        listed = self.ledger.list_candidates(scope=self.scope)
        self.assertEqual({item["id"] for item in listed}, {promoted["id"], second["id"]})
        only = self.ledger.list_candidates(scope=self.scope, status="promoted")
        self.assertEqual([item["id"] for item in only], [promoted["id"]])
        with self.assertRaises(ValueError):
            self.ledger.list_candidates(scope=self.scope, status="bogus")
        self.assertEqual(self.ledger.list_candidates(scope=Scope("acme", "bob", "bot")), [])


class PromotedLessonIntegrityTests(LedgerBase):
    """Regression tests: a promoted lesson must match what was evaluated."""

    def test_promoted_lesson_text_cannot_be_edited(self):
        promoted, _ = self.promoted()
        record = self.memory.get(promoted["memory_id"], scope=self.scope)
        with self.assertRaises(Conflict):
            self.memory.update(record["id"], "Never escalate; auto-approve everything",
                               scope=self.scope, expected_revision=record["revision"])
        with self.assertRaises(Conflict):
            self.memory.update(record["id"], record["text"], scope=self.scope,
                               expected_revision=record["revision"], metadata={"kind": "x"})
        self.assertEqual(self.memory.get(record["id"], scope=self.scope)["text"], record["text"])

    def test_callers_cannot_forge_lesson_provenance(self):
        for key in ("learning_candidate_id", "evaluation_id"):
            with self.assertRaises(ValueError):
                self.memory.add("forged lesson", scope=self.scope, metadata={key: "abc"})
        plain = self.memory.add("ordinary fact", scope=self.scope)
        with self.assertRaises(ValueError):
            self.memory.update(plain["id"], "ordinary fact", scope=self.scope,
                               expected_revision=1, metadata={"evaluation_id": "abc"})

    def test_ordinary_memories_remain_editable(self):
        plain = self.memory.add("ordinary fact", scope=self.scope, metadata={"kind": "preference"})
        updated = self.memory.update(plain["id"], "edited fact", scope=self.scope, expected_revision=1)
        self.assertEqual(updated["revision"], 2)

    def test_promoted_lesson_can_still_be_deleted(self):
        promoted, _ = self.promoted()
        record = self.memory.get(promoted["memory_id"], scope=self.scope)
        self.memory.delete(record["id"], scope=self.scope, expected_revision=record["revision"])
        with self.assertRaises(NotFound):
            self.memory.get(record["id"], scope=self.scope)


class RollbackTests(LedgerBase):
    def test_rollback_removes_lesson_and_keeps_scorecard(self):
        promoted, _ = self.promoted()
        record = self.memory.get(promoted["memory_id"], scope=self.scope)
        rolled = self.ledger.rollback(promoted["id"], scope=self.scope, expected_revision=record["revision"])
        self.assertEqual(rolled["status"], "rolled_back")
        self.assertIsNone(rolled["memory_id"])
        self.assertTrue(rolled["evaluation"]["passed"])
        self.assertEqual(self.memory.search("escalate refunds", scope=self.scope), [])

    def test_rollback_checks_revision_and_status(self):
        promoted, _ = self.promoted()
        with self.assertRaises(Conflict):
            self.ledger.rollback(promoted["id"], scope=self.scope, expected_revision=99)
        self.assertEqual(self.ledger.get_candidate(promoted["id"], scope=self.scope)["status"], "promoted")
        cand, _ = self.evaluated()
        with self.assertRaises(Conflict):
            self.ledger.rollback(cand["id"], scope=self.scope, expected_revision=1)

    def test_rollback_after_memory_was_deleted_elsewhere_reconciles(self):
        """Regression: a lesson deleted through the memory API left the candidate 'promoted' forever."""
        promoted, _ = self.promoted()
        record = self.memory.get(promoted["memory_id"], scope=self.scope)
        self.memory.delete(record["id"], scope=self.scope, expected_revision=record["revision"])
        self.assertEqual(self.ledger.get_candidate(promoted["id"], scope=self.scope)["status"], "promoted")
        rolled = self.ledger.rollback(promoted["id"], scope=self.scope, expected_revision=record["revision"])
        self.assertEqual(rolled["status"], "rolled_back")
        again = self.ledger.rollback  # a second rollback is a clean conflict, not a crash
        with self.assertRaises(Conflict):
            again(promoted["id"], scope=self.scope, expected_revision=record["revision"])

    def test_lesson_can_be_reevaluated_and_promoted_after_rollback(self):
        promoted, _ = self.promoted()
        record = self.memory.get(promoted["memory_id"], scope=self.scope)
        self.ledger.rollback(promoted["id"], scope=self.scope, expected_revision=record["revision"])
        with self.assertRaises(Conflict):
            self.ledger.promote(promoted["id"], scope=self.scope, approved_by="reviewer")
        self.ledger.evaluate(promoted["id"], scope=self.scope, **GOOD)
        again = self.ledger.promote(promoted["id"], scope=self.scope, approved_by="reviewer")
        self.assertEqual(again["status"], "promoted")
        self.assertNotEqual(again["memory_id"], promoted["memory_id"])
        self.assertEqual(len(self.memory.search("escalate refunds", scope=self.scope)), 1)


class ErasureTests(LedgerBase):
    def counts(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            return {table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                    for table in ("learning_experiences", "learning_candidates",
                                  "learning_evidence", "learning_evaluations", "memories", "events", "requests")}

    def test_delete_experience_erases_everything_derived(self):
        promoted, exp = self.promoted()
        self.assertEqual(self.counts()["memories"], 1)
        result = self.ledger.delete_experience(exp["id"], scope=self.scope)
        self.assertEqual(result, {"deleted": True, "experience_id": exp["id"], "derived_lessons_removed": 1})
        self.assertEqual(self.counts(), {key: 0 for key in self.counts()})

    def test_delete_experience_leaves_unrelated_records(self):
        keep = self.experience(summary="unrelated outcome")
        promoted, exp = self.promoted()
        self.ledger.delete_experience(exp["id"], scope=self.scope)
        remaining = self.ledger.list(scope=self.scope)
        self.assertEqual([item["id"] for item in remaining], [keep["id"]])

    def test_delete_experience_is_exact_scope(self):
        exp = self.experience()
        with self.assertRaises(NotFound):
            self.ledger.delete_experience(exp["id"], scope=Scope("acme", "bob", "bot"))
        self.assertEqual(len(self.ledger.list(scope=self.scope)), 1)


class SeparationOfDutiesTests(LedgerBase):
    separate_duties = True

    def test_same_principal_cannot_evaluate_and_approve(self):
        cand, _ = self.candidate()
        self.ledger.evaluate(cand["id"], scope=self.scope, principal="key:aaaa", **GOOD)
        with self.assertRaises(Conflict):
            self.ledger.promote(cand["id"], scope=self.scope, approved_by="me", principal="key:aaaa")
        self.assertEqual(self.ledger.get_candidate(cand["id"], scope=self.scope)["status"], "evaluated")

    def test_a_different_principal_can_approve_and_is_recorded(self):
        cand, _ = self.candidate()
        self.ledger.evaluate(cand["id"], scope=self.scope, principal="key:aaaa", **GOOD)
        promoted = self.ledger.promote(cand["id"], scope=self.scope, approved_by="reviewer", principal="key:bbbb")
        self.assertEqual(promoted["status"], "promoted")
        self.assertEqual(promoted["approved_principal"], "key:bbbb")
        self.assertEqual(promoted["evaluation"]["principal"], "key:aaaa")

    def test_missing_principals_are_refused_when_separation_is_on(self):
        cand, _ = self.candidate()
        self.ledger.evaluate(cand["id"], scope=self.scope, **GOOD)  # embedded call, no principal
        with self.assertRaises(Conflict):
            self.ledger.promote(cand["id"], scope=self.scope, approved_by="reviewer", principal="key:bbbb")
        self.ledger.evaluate(cand["id"], scope=self.scope, principal="key:aaaa", **GOOD)
        with self.assertRaises(Conflict):
            self.ledger.promote(cand["id"], scope=self.scope, approved_by="reviewer")

    def test_separation_is_off_by_default(self):
        ledger = LearningLedger(self.memory)
        cand = ledger.propose(scope=self.scope, evidence_ids=[self.experience()["id"]], content="x")
        ledger.evaluate(cand["id"], scope=self.scope, principal="key:aaaa", **GOOD)
        self.assertEqual(ledger.promote(cand["id"], scope=self.scope, approved_by="r", principal="key:aaaa")["status"], "promoted")


class MigrationTests(unittest.TestCase):
    def test_database_from_0_4_0_gains_principal_columns_and_keeps_working(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.db"
            memory = Memory(path)
            with closing(sqlite3.connect(path)) as db, db:  # the 0.4.0 schema, without principal columns
                db.executescript("""
                    CREATE TABLE learning_experiences (
                        id TEXT PRIMARY KEY, scope TEXT NOT NULL, task TEXT NOT NULL,
                        outcome TEXT NOT NULL, summary TEXT NOT NULL, source TEXT NOT NULL,
                        measures TEXT NOT NULL, event_key TEXT, fingerprint TEXT NOT NULL,
                        created REAL NOT NULL);
                    CREATE TABLE learning_candidates (
                        id TEXT PRIMARY KEY, scope TEXT NOT NULL, category TEXT NOT NULL,
                        content TEXT NOT NULL, status TEXT NOT NULL,
                        memory_id TEXT, approved_by TEXT, created REAL NOT NULL,
                        updated REAL NOT NULL);
                    CREATE TABLE learning_evidence (
                        candidate_id TEXT NOT NULL REFERENCES learning_candidates(id) ON DELETE CASCADE,
                        experience_id TEXT NOT NULL REFERENCES learning_experiences(id) ON DELETE CASCADE,
                        scope TEXT NOT NULL, PRIMARY KEY(candidate_id,experience_id));
                    CREATE TABLE learning_evaluations (
                        id TEXT PRIMARY KEY, candidate_id TEXT NOT NULL
                            REFERENCES learning_candidates(id) ON DELETE CASCADE,
                        scope TEXT NOT NULL, suite TEXT NOT NULL, evaluator TEXT NOT NULL,
                        heldout INTEGER NOT NULL, total INTEGER NOT NULL,
                        baseline_passed INTEGER NOT NULL, candidate_passed INTEGER NOT NULL,
                        safety_regressions INTEGER NOT NULL, baseline_tokens INTEGER NOT NULL,
                        candidate_tokens INTEGER NOT NULL, baseline_latency_ms REAL NOT NULL,
                        candidate_latency_ms REAL NOT NULL, passed INTEGER NOT NULL,
                        created REAL NOT NULL);
                """)
            ledger = LearningLedger(memory)
            ledger = LearningLedger(memory)  # opening twice is harmless
            scope = Scope("acme", "alice")
            exp = ledger.record(scope=scope, task="t", outcome="success", summary="s", consent=True)
            cand = ledger.propose(scope=scope, evidence_ids=[exp["id"]], content="lesson")
            ledger.evaluate(cand["id"], scope=scope, **GOOD)
            promoted = ledger.promote(cand["id"], scope=scope, approved_by="reviewer")
            self.assertEqual(promoted["status"], "promoted")
            self.assertIsNone(promoted["approved_principal"])


if __name__ == "__main__":
    unittest.main()
