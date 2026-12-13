"""Exercise a core-schema upgrade and backup rollback using disposable data."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory

from .memory import CORE_SCHEMA_VERSION, Memory, Scope
from .recovery import _copy


_LEGACY_PROGRAM = """
import json, sys
from cortexstate import Memory, Scope

mode, database = sys.argv[1:]
memory = Memory(database)
scope = Scope("fixture-team", "fixture-user")
if mode == "seed":
    item = memory.add("original", scope=scope)
    memory.update(item["id"], "corrected", scope=scope, expected_revision=1)
    memory.add("other tenant", scope=Scope("other-team", "fixture-user"))
    print(json.dumps(item["id"]))
else:
    records = memory.list(scope=scope)
    print(json.dumps({
        "texts": [item["text"] for item in records],
        "history_length": len(memory.history(records[0]["id"], scope=scope)),
        "other_count": len(memory.list(scope=Scope("other-team", "fixture-user"))),
    }))
"""


def _legacy(checkout, mode, database):
    result = subprocess.run(
        [sys.executable, "-E", "-c", _LEGACY_PROGRAM, mode, str(database)],
        cwd=checkout, capture_output=True, text=True, check=True, timeout=30,
    )
    return json.loads(result.stdout)


def _version(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        return db.execute("PRAGMA user_version").fetchone()[0]


def rehearse(legacy_checkout):
    """Run against an operator-selected, trusted pre-guard source checkout."""
    legacy_checkout = Path(legacy_checkout).resolve()
    if not (legacy_checkout / "cortexstate" / "memory.py").is_file():
        raise ValueError("Provide a trusted pre-guard CortexState checkout")
    with TemporaryDirectory(prefix="cortexstate-upgrade-") as directory:
        root = Path(directory)
        source, backup, restored = (root / name for name in ("source.db", "backup.db", "restored.db"))
        identifier = _legacy(legacy_checkout, "seed", source)
        if _version(source) != 0:
            raise ValueError("Legacy checkout must create a version-zero database")
        _copy(source, backup)

        scope = Scope("fixture-team", "fixture-user")
        upgraded = Memory(source)
        record = upgraded.get(identifier, scope=scope)
        checks = {
            "schema_upgraded": _version(source) == CORE_SCHEMA_VERSION,
            "history_preserved": record["text"] == "corrected" and record["revision"] == 2
            and len(upgraded.history(identifier, scope=scope)) == 2,
            "scope_preserved": {r["id"] for r in upgraded.list(scope=scope)} == {identifier}
            and len(upgraded.list(scope=Scope("other-team", "fixture-user"))) == 1,
        }
        later = upgraded.add("post-upgrade write", scope=scope)
        checks["new_write_survives_reopen"] = Memory(source).get(later["id"], scope=scope)["text"] == "post-upgrade write"

        _copy(backup, restored)
        checks["backup_retains_legacy_version"] = _version(backup) == _version(restored) == 0
        checks["older_runtime_opens_restored_copy"] = _legacy(legacy_checkout, "verify", restored) == {
            "texts": ["corrected"], "history_length": 2, "other_count": 1,
        }
        return {"checks": checks, "passed": all(checks.values())}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("legacy_checkout", help="Trusted checkout of the pre-guard source")
    args = parser.parse_args()
    report = rehearse(args.legacy_checkout)
    print(json.dumps(report, sort_keys=True))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
