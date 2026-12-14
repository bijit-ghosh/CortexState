"""Exercise a core-schema upgrade and backup rollback using disposable data."""
import argparse
from contextlib import closing, contextmanager
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from tempfile import TemporaryDirectory

from .authorization import ScopedTokens
from .server import make_server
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


@contextmanager
def _restored_server(path, policies, tokens):
    with make_server(Memory(path), policies, port=0, scoped_tokens=tokens) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()


def _read_record(url, credential, identifier):
    request = Request(
        url + "/v1/memories/get",
        data=json.dumps({"identifier": identifier, "scope": {"user": "fixture-user"}}).encode(),
        headers={"Authorization": f"Bearer {credential}", "Content-Type": "application/json"},
    )
    try:
        with urlopen(request, timeout=5) as response:
            return response.status, json.load(response)
    except HTTPError as error:
        with error:
            return error.code, None


def _check_restored_access(path, identifier):
    allowed, other = "a" * 40, "b" * 40
    policies = {
        key: {"tenant": tenant, "principal": name, "roles": ["reader"],
              "allowed_users": ["fixture-user"]}
        for key, tenant, name in (
            (allowed, "fixture-team", "fixture-reader"),
            (other, "other-team", "other-reader"),
        )
    }
    tokens = ScopedTokens(policies)
    token = tokens.issue(allowed, user="fixture-user", permissions=["memory:read"])
    with _restored_server(path, policies, tokens) as url:
        status, record = _read_record(url, token, identifier)
        cross_status, _ = _read_record(url, other, identifier)
        revoked = tokens.revoke(token)
        revoked_status, _ = _read_record(url, token, identifier)
    with _restored_server(path, policies, ScopedTokens(policies)) as url:
        restart_status, _ = _read_record(url, token, identifier)
        restart_allowed, _ = _read_record(url, allowed, identifier)
    return {
        "restored_scoped_read": status == 200 and record.get("result", {}).get("text") == "corrected",
        "restored_cross_tenant_denied": cross_status == 404,
        "revoked_token_denied_after_restart": revoked and revoked_status == restart_status == 401
        and restart_allowed == 200,
    }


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
        checks.update(_check_restored_access(restored, identifier))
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
