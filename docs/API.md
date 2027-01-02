# API contract

Memory endpoints use `POST /v1/memories/{operation}` and outcome-learning endpoints use `POST /v1/learning/{operation}`. Both require `Authorization: Bearer <key>`, `Content-Type: application/json`, and a single Content-Length header. Maximum body size is 65,536 bytes. Chunked request bodies are unsupported. The unauthenticated `GET /health` endpoint returns liveness only. `GET /ready` runs a lightweight database connectivity check; it does not validate provider availability or prove that the service can meet a workload target.

## Authentication and authorization

The default Docker command requires an explicit, nonempty `allowed_users` list on every key. Before upgrading, inventory tenant-wide keys, issue scoped replacements and verify each intended user. Startup fails if any list is missing. Direct CLI deployments must pass `--require-user-scope` to enforce the same rule.

`CORTEXSTATE_KEYS` is a JSON object whose values must specify a tenant, audit principal label, and non-empty permission list. For example:

```json
{"<secret>": {"tenant": "team-a", "principal": "memory-api", "allowed_users": ["alice"], "permissions": ["memory:read", "memory:write"]}}
```

The service rejects legacy `secret -> tenant` mappings by default. The CLI offers `--allow-legacy-tenant-keys` only as a temporary migration option; legacy keys receive every permission. Permission names are `memory:read`, `memory:write`, `memory:delete`, `memory:purge`, `learning:read`, `learning:record`, `learning:propose`, `learning:evaluate`, `learning:approve`, `learning:rollback`, `learning:delete`, and `model:invoke`. `principal` is a log label, not an authenticated user identity. Without an `allowed_users` list, authorized operations span every user scope in the assigned tenant. With the list, every scoped operation requires exact user membership. A trusted backend must still authenticate the end user and enforce application access before calling CortexState.

| Permission | Routes |
| --- | --- |
| `memory:read` | get, list, search, history, context, stats |
| `memory:write` | add, update |
| `memory:delete` | delete |
| `memory:purge` | purge-expired |
| `model:invoke` | propose, answer |
| `learning:record` | learning record |
| `learning:read` | learning list, candidates |
| `learning:propose` | learning propose |
| `learning:evaluate` | learning evaluate |
| `learning:approve` | learning promote, reject |
| `learning:rollback` | learning rollback |
| `learning:delete` | learning delete-experience |

Each authenticated key has an in-process token-bucket limit, configurable with `serve --requests-per-minute` (default 600) and `--burst` (default 60). A rejected request returns HTTP 429 and `Retry-After`. Limits reset on restart and are not shared across workers or replicas; enforce aggregate and tenant quotas at a trusted gateway for multi-process deployments.

Every body includes `scope`. The API assigns `tenant` from the credential; callers send:

```json
{"scope": {"user": "alice", "agent": "assistant", "session": "persistent"}}
```

`user` is required. Defaults: `agent=default`, `session=persistent`. These fields match exactly: a session query does not automatically include persistent memories, and an agent cannot implicitly read another agent's scope. Your authorized backend can deliberately combine separate calls.

| Operation | Additional body fields | Result |
| --- | --- | --- |
| `add` | `text`; optional `metadata`, `ttl_seconds`, `idempotency_key` | Memory record |
| `get` | `identifier` | Current live record |
| `list` | Optional `limit` (1–1000), `offset` | Live records ordered by created time and ID |
| `search` | `query`; optional `limit` (1–100), `metadata`, `semantic_weight` (0–1) | Ranked records with `score` and `signals` |
| `stats` | None | Scoped live/expired counts, revision count, embedding identity, generation availability |
| `propose` | `messages` (user/assistant role/content objects) | Unpersisted review proposals; calls configured generation model |
| `answer` | `question` | Model answer, retrieved memory IDs and reported token usage |
| `context` | `query`; optional `max_chars` (2–1,000,000), `limit` (1–100), `metadata` | JSON string, exact character count, memory IDs, trust marker |
| `update` | `identifier`, `text`, `expected_revision`; optional `metadata` | Updated record |
| `history` | `identifier` | Ordered revision events; includes expired memories until purged |
| `delete` | `identifier`, `expected_revision` | `null`; current row, history, replay data removed |
| `purge-expired` | None | Number removed from this scope |

## Deployment learning endpoints

All learning endpoints also require the same exact `scope`; the server assigns the tenant from the API key. Outcomes and candidate text are returned as untrusted data and are never added to normal retrieval automatically.

| Endpoint | Required fields | Result |
| --- | --- | --- |
| `POST /v1/learning/record` | `task`, `outcome`, `summary`, `consent: true`; optional `source`, `measures`, `event_key` | Idempotent experience record for success, failure, correction, blocked, or unsafe outcome |
| `POST /v1/learning/list` | Optional `limit` (1–100), `before` | Recent same-scope experiences |
| `POST /v1/learning/candidates` | Optional `limit` (1–100), `status` | Same-scope candidate lessons and their most recent evaluation |
| `POST /v1/learning/propose` | `evidence_ids`, `content`; optional `category` | Staged candidate linked to retained same-scope evidence |
| `POST /v1/learning/evaluate` | `identifier`, `suite`, `evaluator`, `heldout: true`, `total`, baseline/candidate pass counts, safety regressions, baseline/candidate tokens and latency | Immutable scorecard; reports whether all non-regression and strict-gain gates pass |
| `POST /v1/learning/promote` | `identifier`, `approved_by` | Adds an evaluated lesson to ordinary memory after explicit trusted-backend approval |
| `POST /v1/learning/reject` | `identifier`, `reason` | Marks an unpromoted candidate rejected |
| `POST /v1/learning/rollback` | `identifier`, `expected_revision` | Revision-checked removal of a promoted lesson; scorecard remains |
| `POST /v1/learning/delete-experience` | `identifier` | Deletes the experience and derived candidates/promoted lessons |

The promotion gate requires the candidate to match or exceed baseline task success, tokens, and latency; have zero reported safety regressions; and strictly improve at least one of task success, tokens, or latency. Both versions must be scored against the same protected holdout suite. The caller supplies the evaluator label and `heldout` flag; CortexState cannot verify that the caller's evaluator is independent, that the suite was actually held out, or that scorecard values are truthful. The static tenant-key model has no fine-grained roles: every accepted key can call every operation for its tenant. Put evaluator and approval authorization in your trusted backend; `approved_by` is an audit label, not authentication.

Experience `summary` is limited to 4,096 characters. `source` and `measures` are finite JSON objects limited to 4 KiB each. Record only consented, redacted summaries; do not send raw transcripts, secrets, or credentials by default. `event_key` deduplicates a repeated event and returns HTTP 409 if reused with a different payload.

Successful responses use `{"result": ...}`. Errors use `{"error": ...}` with 400/401/403/404/409/411/413/415/429/500/503 statuses. Both clients reject remote plaintext URLs and do not follow HTTP redirects. Python exposes HTTP failures as `urllib.error.HTTPError`; JavaScript errors include `.status`.

Search also accepts `ranking="overlap"` (default) or `ranking="bm25"`. `context` retains the default overlap ranking. Generation endpoints return HTTP 503 when no generation model is configured. Propose never stores its output; review it and call add explicitly. Provider calls may incur costs. The static console assets are public; every data operation remains authenticated.

Memory records contain `id`, `text`, `metadata`, `revision`, `created_at`, `updated_at`, and `expires_at`. Timestamps are UTC Unix seconds; absent expiry is `null`. TTL is an integer from 1 to 315,360,000 seconds. Updating preserves the existing expiry; TTL extension is not implemented. Omitted update metadata preserves the previous object; `{}` clears it.

Text: nonblank, at most 32,768 characters. Query: at most 8,192 characters. Scope fields and idempotency keys: nonblank, at most 256 characters. Metadata must be a finite JSON object and fit in 16 KiB when serialized. Search metadata filters match top-level values by equality; no expression language is evaluated.

Example add:

```json
{
  "scope": {"user": "alice"},
  "text": "Alice prefers tea",
  "metadata": {"source": "confirmed"},
  "ttl_seconds": 86400,
  "idempotency_key": "conversation-17-fact-1"
}
```

The CLI supports local add, search, list, context, purge-expired, and serving. Use Python or HTTP for revision editing and history. `python -m cortexstate --help` lists arguments; `--db` precedes the subcommand.

### Restrict a service principal to user scopes

Use `serve --require-user-scope` or `make_server(..., require_user_scope=True)`
to reject the entire configuration before listening if any key lacks a nonempty
`allowed_users` list. This includes legacy tenant keys even in migration mode.
Populate each key’s list before enabling this option. By default, tenant-wide
service keys remain supported. The backend still authenticates the caller.

Add an optional `allowed_users` list to a key policy:

```json
{"<secret>": {"tenant": "team-a", "principal": "alice-backend", "permissions": ["memory:read", "memory:write"], "allowed_users": ["alice"]}}
```

The list must contain 1–1000 unique, non-empty user IDs. Every scoped memory, model, and learning operation checks exact user membership before dispatch; a different user receives HTTP 403. Tenant assignment still comes from the key and cannot be supplied in a request. Operation permissions remain mandatory, including separate learning approval permissions. Omission deliberately preserves tenant-wide trusted-backend access. This is a static credential boundary, not end-user login, SSO, agent/session restrictions, or dynamic identity provisioning. Apply TLS and trusted-backend authorization before deployment; use separate keys for separate principals.

## Principal roles and short-lived delegated tokens

Credential policies may specify `roles` **or** explicit `permissions`. Built-in
roles are `reader` (memory/learning reads), `writer` (memory read/write/delete and
learning read/record), `reviewer` (memory/learning reads, evaluation and approval),
and `admin` (all supported operations). Roles are operation bundles; use
`allowed_users` to bind them to users. Omitting `allowed_users` deliberately grants
that service principal tenant-wide scope. Never infer a user's identity from an
unverified request field.

Trusted backend setup:

```python
from cortexstate.authorization import ScopedTokens
from cortexstate.server import make_server

# Obtain the long-lived root secret from your secret store, not client code.
credentials = {root_secret: {
    "tenant": "acme", "principal": "support-backend",
    "roles": ["writer"], "allowed_users": ["alice"],
}}
tokens = ScopedTokens(credentials)
server = make_server(memory, credentials, scoped_tokens=tokens)
# Only after your backend authenticates Alice and authorizes this session:
token = tokens.issue(root_secret, user="alice", permissions=["memory:read"],
                     agent="support", session="session-42", ttl_seconds=300)
# Clients send Authorization: Bearer <token> and the matching scope.
# tokens.revoke(token) invalidates it for subsequent authorization checks.
# tokens.revoke_parent(root_secret) invalidates all of this issuer's children
# and prevents further issuance from that parent in this issuer instance.
```

Tokens are opaque random bearer credentials, valid for at most 900 seconds. They
cannot delegate, expand parent permissions, or select a different user. Agent and
session restrictions are optional; omission deliberately leaves those dimensions
unrestricted. Removing or changing the parent's policy invalidates its tokens
when checked against the server's current credential configuration. Static server
policy changes still require restart; restart invalidates all delegated tokens.
Tokens and revocation are process-local, bounded to 10,000 active entries by
default. Multi-process deployments require a shared authority before relying on
cross-instance issuance or revocation. Rate limits are shared by tenant/principal
so issuing more tokens does not create separate request budgets.

There is no public token issuance endpoint and no OIDC/SSO implementation. The
application must verify end-user identity before calling `issue`. Use HTTPS in
deployment; never expose root service keys to browsers. Legacy tenant-only keys
require the explicit `require_explicit_permissions=False` migration option.

For in-process integrations, `tokens.bind(memory, token)` returns a principal-bound
client that checks permissions, tenant, user, agent/session scope, expiration and
revocation on every memory operation. For example:

```python
from cortexstate import Scope
client = tokens.bind(memory, token)
client.stats(scope=Scope("acme", "alice", "support", "session-42"))
```
Raw `Memory` remains a privileged storage API; it is not a security sandbox for
untrusted Python running in the same process. HTTP learning routes enforce the
same principal scope and their separate operation permissions.


### Learning approval attribution

HTTP `/v1/learning/promote` assigns `approved_by` from the authenticated
credential's configured principal. Delegated tokens retain their parent's
principal label. Omit `approved_by` in new clients; existing clients may provide
it only when it exactly matches that label. Conflicting values return 403 before
mutation. Permission and user-scope checks still apply. Legacy tenant keys, when
explicitly enabled, record `legacy-tenant-key`, not an individual identity.
Principal labels are operator-configured service identities, not verified OIDC
user identities. The privileged in-process `LearningLedger.promote` API still
requires its trusted caller to supply an authenticated `approved_by` value.

### Scoped authorization with separated learning duties

`make_server(..., separate_duties=True)` requires evaluation and promotion to
come from different authenticated **parent credentials**. Both routes attach a
stable SHA-256 credential fingerprint internally; request bodies cannot supply
`principal`. Delegated tokens retain the fingerprint of their parent key, even
when separate child tokens have different permissions. Issuing another token
therefore cannot turn the evaluator into a distinct approver. Rotating a root key
creates a new credential identity: protect root-key provisioning independently.
This is credential separation, not proof that two independent humans reviewed a
lesson. Display attribution (`approved_by`) remains the configured principal label.

Existing `reader`, `writer`, `reviewer`, `admin` roles and explicit permissions
remain supported. The ledger role aliases are also accepted: `memory` grants
memory operations/model invocation; `learning` grants read/record/propose;
`evaluator` grants evaluation; `approver` grants approval/rollback/deletion of
learning experiences. Combine aliases explicitly and retain `allowed_users`.
For example, provision one restricted credential with `roles=["evaluator"]` and
another with `roles=["approver"]`, then enable `separate_duties` on the server.
The option defaults to false for compatibility. Explicit legacy-key opt-in is
unchanged; do not treat a tenant-wide key as end-user authentication.

Opening the ledger adds nullable `principal`/`approved_principal` columns to
older databases without discarding candidates. With separation enabled, an older
scorecard lacking authenticated attribution must be re-evaluated before a new
promotion. Privileged native ledger callers must supply trusted identities;
HTTP derives them from credentials. This integrates the principal-tracking and
duty-separation contract, not every change on other development branches.

### Reserved learning provenance

Ordinary memory add/update requests cannot set `learning_candidate_id` or
`evaluation_id`. Successful ledger promotion writes these fields through a
private trusted-storage path. Memories carrying either reserved field cannot be
rewritten with the ordinary update API, including by stripping their metadata;
roll back the candidate and propose/evaluate a revised lesson instead. Scoped
read and deletion permissions remain in effect. This guards metadata provenance,
not the truth of the evaluator's evidence or arbitrary content in normal memories.

Existing records with these fields become read-only for updates but are not
retrospectively verified. Inspect historical attribution against the ledger;
there is no automatic cleanup or destructive migration. Privileged in-process
code can still access raw storage: the private ledger method is not a sandbox
against malicious Python in the same process. Only the provenance boundary is
ported here; the broader hardening branch remains separate.
