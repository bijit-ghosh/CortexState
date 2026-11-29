"""Run with python -m evals.scale --out work/scale.json; measures retrieval latency vs store size.

One scope, synthetic 25-word facts drawn from a 4,000-word vocabulary, fixed seed.
Search scans every live fact in the scope, so latency grows linearly with scope size.
This probe is not part of CI because the largest size takes about a minute to load.
"""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import platform
import random
import statistics
import tempfile
import time
from cortexstate import Memory, Scope
import cortexstate.memory as engine


def run(sizes, repeats):
    rng = random.Random(1)
    vocabulary = [f"w{i}" for i in range(4000)]
    rows, total = [], 0
    with tempfile.TemporaryDirectory() as directory:
        memory = Memory(Path(directory) / "scale.db")
        scope = Scope("scale", "alice")
        for size in sizes:
            started = time.perf_counter()
            added = size - total
            while total < size:
                memory.add(" ".join(rng.choices(vocabulary, k=25)) + f" n{total}", scope=scope)
                total += 1
            load_seconds = time.perf_counter() - started
            row = {"facts": size, "adds_per_second": added / load_seconds if load_seconds else None}
            for ranking in ("overlap", "bm25"):
                samples = []
                for _ in range(repeats):
                    start = time.perf_counter()
                    memory.search("w17 w900 w3333", scope=scope, ranking=ranking, limit=10)
                    samples.append((time.perf_counter() - start) * 1000)
                row[f"{ranking}_p50_ms"] = statistics.median(samples)
            rows.append(row)
    return {"status": "measured", "evaluated_at_utc": datetime.now(timezone.utc).isoformat(),
            "python": platform.python_version(), "platform": platform.system(),
            "native_ranker_loaded": engine._rust_rank is not None, "repeats": repeats,
            "results": rows,
            "limitations": "Single machine and run; synthetic lexical data; one scope; machine-specific timings."}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--sizes", type=int, nargs="+", default=[1000, 5000, 20000])
    parser.add_argument("--repeats", type=int, default=5)
    args = parser.parse_args()
    result = run(sorted(set(args.sizes)), args.repeats)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("x", encoding="utf-8") as output:
        json.dump(result, output, indent=2)
        output.write("\n")
    for row in result["results"]:
        print(f"{row['facts']:>7} facts | overlap p50 {row['overlap_p50_ms']:7.1f} ms | bm25 p50 {row['bm25_p50_ms']:7.1f} ms")
