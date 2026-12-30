# Operations

## Deployment boundary

The HTTP adapter uses Python's stdlib threaded server with a 32-handler concurrency cap, a 64-connection accept queue, a 10-second socket timeout, a request body limit, and configurable per-key process-local rate limiting. It has explicit per-key operation permissions and `/ready` checks database connectivity. Treat it as a private service behind a reviewed TLS gateway; an optional `allowed_users` policy restricts each service key to exact user IDs. It does not implement end-user identity, distributed quotas, HA, or a production availability target. Do not expose the SQLite file or embed service keys in a public frontend.

The Docker recipe runs as a non-root user and Compose binds only to loopback. Use `docker compose config` to validate your resolved configuration without sharing its output: it contains credentials. Docker execution is not part of the Python test suite.

## Credentials

Generate random keys with at least 32 ASCII characters and map each key to a structured policy in `CORTEXSTATE_KEYS`:

```json
{"<secret>": {"tenant": "team-a", "principal": "memory-service", "permissions": ["memory:read", "memory:write"]}}
```

Use the smallest permission set needed. `principal` is only an operator-configured log label. Without `allowed_users`, a key authorizes those operations across all user/agent/session scopes within its tenant. With the list, only the listed users are allowed; agent/session access is not further restricted. Your trusted backend must still authenticate end users and enforce application access. The server rejects legacy key-to-tenant mappings by default. `--allow-legacy-tenant-keys` enables a temporary migration path with full permissions; remove it after all keys have explicit policies. Supply credentials through a secret manager or environment, never committed files. Rotation currently requires replacing the mapping and restarting. A deliberate overlap window can include old and new keys, then remove the old key.

The built-in limiter uses a token bucket per key and process: 600 requests/minute with a burst of 60 by default. Tune with `serve --requests-per-minute` and `--burst`. A 429 response includes `Retry-After`. Buckets reset on restart and are not coordinated between workers, replicas, or tenants sharing a key. Add gateway-level aggregate, tenant, and model-spend quotas for shared deployments.

Trusted operators using `ScopedTokens` can call `revoke_parent(parent_key)` to
invalidate that issuer's existing delegated tokens and prevent further issuance
from that parent. Native bound clients and HTTP delegated requests recheck this
state. Unrelated parents remain active. This action is terminal for the issuer
instance and returns false if the parent is already absent. It does not remove
the direct service key from the HTTP server's credential mapping: rotate that
mapping and restart to revoke direct key access. Revocation is process-local,
must be applied to each issuer, and cannot undo operations already authorized.
Do not expose token or parent revocation as an unauthenticated client endpoint.

## Persistence, backup, restore

Use a dedicated database file on persistent local storage. Each operation opens and closes its connection; writes are serialized by SQLite with a bounded 10-second busy wait. Do not use `:memory:` or a shared network filesystem.

The core memory engine reserves SQLite `user_version` for its schema version.
New databases use core version 1. Recognized version-0 core tables are checked
and marked as version 1 in a transaction, after the embedding identity check;
records are not rewritten. Empty databases are initialized in the same
transaction. Unrecognized legacy layouts and unsupported versions are rejected
before schema or journal-mode writes. Reopening a supported database preserves
its version. SQLite backup/restore preserves this marker along with the data.
The marker covers core memory tables, not every extension's schema. Learning
ledger additive columns remain a separate compatibility path.

Back up before upgrading and rehearse against a separate restored copy with the
original embedding configuration. This is one limited compatibility transition,
not an online migration framework, automatic downgrade or target-environment
upgrade certification. Older releases that never checked `user_version` cannot
be made safe by this guard; do not use them to open an upgraded live database.
Use an appropriate pre-upgrade backup for rollback and reconcile later writes.

For a consistent backup, stop writers or use SQLite's online backup API. Example with writers stopped:

```python
import sqlite3
from contextlib import closing
with closing(sqlite3.connect("cortexstate.db")) as source:
    with closing(sqlite3.connect("backup.db")) as destination:
        source.backup(destination)
```

Protect backup permissions and retention like the primary database. Restore into a separate path, open with the original embedding configuration, and verify a known scoped read before switching traffic. No automatic backup job is installed.

## Expiry and deletion

Expiry hides live facts but does not immediately remove their history. Schedule `purge_expired` separately for each authorized scope. Deletion and purge remove logical rows, history, and idempotency responses. They are not secure disk erasure: free pages and existing backups can retain prior content. Apply storage encryption, filesystem controls, and backup deletion policies appropriate to your data.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| HTTP 401 | Exact key and Bearer header; the service has no anonymous mode |
| HTTP 400 for scope | Omit tenant in HTTP; supply a nonempty user |
| No search hits | Exact scope, expiry, word overlap, metadata filters, embedding configuration |
| HTTP 409 | Fetch latest revision or use the original payload for a retry |
| Embedding identity mismatch | Reuse original model/version or create a new database |
| Database locked | Slow embedder or concurrent writes; investigate before increasing timeouts |
| Empty context | Facts may exceed the character budget; increase budget deliberately |

The service logs method, normalized route, HTTP status, configured principal label, and duration; it omits request bodies, credentials, query strings, and user scope. Keep principal labels non-sensitive. `/health` is liveness; `/ready` confirms only that a simple database query succeeds. Add external metrics, alerting, request tracing with privacy controls, and a monitored readiness/liveness setup before relying on it operationally.

## Production deployment checklist

Before internet-facing or sensitive use, place the service behind a maintained TLS gateway; authenticate callers and enforce user-level authorization in a trusted backend; configure shared rate, request-size, and provider-spend quotas; restrict dashboard access; pin and scan dependencies and container images; define retention and backup encryption; establish tested restore and incident procedures; and complete a threat model and independent security review. Test migrations before upgrades because this version has no online migration framework. The included checks do not provide load, multi-process isolation, failover, or recovery certification.

## Probe an authorized HTTPS gateway

Use a dedicated service key with only `memory:read` and an `allowed_users` list containing a disposable allowed user. Choose a distinct disposable denied user that is not in the list. Provision the key through your secret manager into `CORTEXSTATE_API_KEY`; do not put it in command arguments, reports, or issue text.

```bash
python -m cortexstate.qualification \
  --url https://your-authorized-gateway.example \
  --allowed-user probe-allowed --denied-user probe-denied
```

For a private CA, add `--ca-file /path/to/approved-ca-bundle.pem`. Certificate and hostname validation remain enabled. The probe rejects plaintext, credential-bearing URLs, query strings, fragments, and redirects. It makes four status checks: authorized statistics (200 with a statistics-shaped JSON result), denied user (403), forged tenant (400), and forbidden learning promotion (403). The promotion request omits required arguments so that an overprivileged key cannot promote a candidate. It does not write memories or output returned data, keys, URLs, or user identifiers. The JSON report contains check names, expected/observed statuses, and pass/fail; exit code 0 means these four checks passed, 1 means a check failed, and 2 means invalid configuration.

Run only against an endpoint you are authorized to test. With neither revision flag the report retains schema 1. Keep the deployment record separately in that case.

For a schema 2 report, append both flags to the command above.

```bash
--source-revision "$DEPLOYED_COMMIT" --gateway-config-sha256 "$GATEWAY_CONFIG_SHA256"
```

Use the deployed application's full 40-character lowercase Git SHA and the 64-character lowercase SHA-256 digest of the approved, non-secret gateway configuration artifact. Never pass credentials or raw configuration. Invalid or incomplete pairs exit with code 2 before network access. Both passing and failing reports record the pair under `operator_supplied`. These fields stay local. They identify the operator's intended deployment and cannot attest which version served a request. Compare them with the deployment inventory before accepting the report.

Local TLS fixture tests validate the probe, not your real gateway. A pass does not qualify SSO, key revocation, quotas, retention, load, or regulated production. End-user authentication and application authorization remain separate controls.

## Synthetic restore validation

Run `python -m cortexstate.recovery` to exercise a disposable local database,
SQLite online backup, a separate restored file, integrity checks, tenant-scoped
reads, principal attribution, and restored separation-of-duties enforcement.
The command creates its own fixtures; it never opens your configured database.
It prints only boolean check results and exits nonzero if a check fails. Backup
copying refuses to overwrite an existing destination and removes incomplete
copies on failure. This is a repeatable local regression drill, not a backup
scheduler, customer-data backup, target-environment restore qualification or
upgrade/rollback certification. Rehearse the documented operational restore with
your embedding configuration, encryption, permissions and retention policies
before relying on a deployment. Do not upload real backup files as test evidence.

## Rehearse a core schema upgrade and rollback

Run `python -m cortexstate.upgrade_rehearsal /path/to/trusted-legacy-checkout`
against a trusted pre-guard checkout such as commit
`9a8fad2b11c2730e336f6bf2f8ec43fba736f23b`. The command executes that checkout
with the current Python interpreter in a separate process. It generates its
own databases, backs up the old layout, upgrades a copy of the workload in
place and verifies that the older runtime can reopen a separately restored
backup. It reports only boolean results. It never opens a deployment database.

The restored backup intentionally excludes post-upgrade writes. For a real
rollback, stop writers, preserve the newer database separately, and reconcile
post-backup writes before reopening traffic. Rehearse with your deployment's
storage, embedding configuration and recovery targets.

The rehearsal also opens the restored copy through a local HTTP server. It
checks an authorized read, a denied cross-tenant read, and rejection of a
revoked delegated token before and after restart. A fresh issuer starts
without delegated tokens. This exercises process-local behavior.
