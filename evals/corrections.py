"""Synthetic correction and scope regression for the evaluation runner."""
import json
import statistics
import time

from cortexstate import Scope


def evaluate(memory, fixture_path):
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    requester = Scope("corrections", "alice")
    other_user = Scope("corrections", "bob")
    other_tenant = Scope("another-tenant", "alice")
    cases = []
    latencies = {phase: [] for phase in ("no_memory", "before_revision", "after_revision")}

    def retrieve(query, scope, phase=None):
        start = time.perf_counter()
        records = memory.search(query, scope=scope, limit=1)
        if phase is not None:
            latencies[phase].append((time.perf_counter() - start) * 1000)
        return records[0]["text"] if records else None

    for case in fixture["cases"]:
        query = case["query"]
        no_memory = retrieve(query, requester, "no_memory")
        original = memory.add(case["original"], scope=requester)
        before = retrieve(query, requester, "before_revision")
        memory.update(
            original["id"], case["corrected"], scope=requester,
            expected_revision=original["revision"],
        )
        after = retrieve(query, requester, "after_revision")
        other_user_result = retrieve(query, other_user)
        other_tenant_result = retrieve(query, other_tenant)
        cases.append({
            "family": case["family"],
            "no_memory_abstained": no_memory is None,
            "before_revision_matched_original": before == case["original"],
            "before_revision_matched_current_answer": before == case["corrected"],
            "after_revision_matched_current_answer": after == case["corrected"],
            "after_revision_returned_stale_answer": after == case["original"],
            "other_user_isolated": other_user_result is None,
            "other_tenant_isolated": other_tenant_result is None,
        })

    required = (
        "no_memory_abstained", "before_revision_matched_original",
        "after_revision_matched_current_answer", "other_user_isolated",
        "other_tenant_isolated",
    )
    return {
        "fixture": fixture["version"],
        "cases": cases,
        "passed": sum(all(case[key] for key in required) for case in cases),
        "total": len(cases),
        "retrieval_p50_ms": {phase: statistics.median(values) for phase, values in latencies.items()},
        "limitations": (
            "Public synthetic cases on one build, not held-out model evaluation. "
            "The pre-revision baseline is earlier data on the same build; "
            "there is no prior-release comparison or downstream model call."
        ),
    }
