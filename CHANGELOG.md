# Changelog

## Unreleased

- Fix: a promoted lesson could be edited through the ordinary memory update call while keeping its `evaluation_id` provenance. Promoted lessons are now read-only, and the provenance keys `learning_candidate_id` and `evaluation_id` can only be written by the ledger.
- Fix: deleting a promoted memory through the memory API left its candidate `promoted` with no way to roll it back. `rollback` now reconciles an already-deleted memory, and repeating a half-finished rollback completes it.
- Add role-scoped API keys (`memory`, `learning`, `evaluator`, `approver`), server-assigned principals on scorecards and approvals, an opt-in separation-of-duties rule (`--separate-duties`), and a startup warning for keys that can self-approve. Existing string keys keep every role. Existing 0.4.0 databases gain two nullable columns automatically.
- Add `GET /ready`, which opens the store, and make learning-route 404 messages name the missing object.
- Speed up retrieval with a bounded token cache and lazy metadata decoding; measured results and the reproducible `evals.scale` probe are in `evals/README.md`. Search still scans the whole scope.
- Add 72 tests: ledger gate, promotion, rollback, erasure, and migration; HTTP roles and principals; RL reward helpers; cache invalidation.
- Add a coding-agent workflow for source-checked project rules, budgeted pre-edit recall, verification-driven revision, and measured outcome learning; token and outage reductions are stated as pilot targets, not results.
- Publish CAMI 0.1.0 as a proposed, project-maintained open interchange specification with record and bundle JSON Schemas.
- Document interoperability boundaries, project governance, and evidence-based security, operational, learning, RL, and specification readiness scores.
- Clarify that CortexState remains a developer preview and does not yet implement CAMI bundle import/export or conformance.

## 0.4.0 — cross-stack continual improvement

- Added a provider-, harness-, and skill-neutral deployment outcome ledger with exact-scope evidence and idempotent event capture.
- Added evidence-linked lesson candidates, held-out scorecards, a non-regression/strict-gain promotion gate, reviewer approval, rollback, rejection, and source-experience deletion.
- Added matching authenticated HTTP operations and Python/TypeScript SDK methods, including candidate listing.
- Added a live dashboard panel for recording consented outcomes and reviewing staged candidates and scorecards.
- Added the continual-improvement guide and deployment-learning architecture flow; clarified that evaluation and model-weight training run outside CortexState.
- Added an optional offline actor–writer RL training design for trainable model weights; the repository does not include an RL trainer or weight-update path.
- Added dependency-free actor, delayed writer-improvement, safety eligibility, and group-relative advantage calculations for external RL trainers.
- Aligned Python, JavaScript, Rust, CI, and release artifact versions at 0.4.0. No performance or benchmark results are claimed.

## 0.3.0 — bounded service and optional Rust ranking core

- Release assets: Python wheel and source archive, JavaScript tarball, optional Rust wheels for Linux/Windows/macOS and Python 3.10/3.12, and GitHub source archives.
- Added an optional PyO3 Rust BM25 scorer with a deterministic Python fallback and score-parity coverage.
- Capped HTTP handler concurrency, bounded the connection queue, tightened Content-Length validation, and retained socket timeouts.
- Enabled SQLite WAL, explicit busy timeout and synchronous policy; indexed expiry and erasure lookups.
- Added an original GitHub README banner and native Rust build coverage to Linux/Windows CI and package builds.
- Kept memory API, persistence, provider integration, and dashboard in Python; Rust accelerates only BM25 scoring.
- Versioned as a developer preview; no performance improvement is claimed until measured on a representative workload.

## 0.2.0 — memory console and SDK packages

- Live operator dashboard with exact scopes, counts, memory editing, history, and retention actions.
- One-command disposable demo, BM25 ranking, and scoped statistics.
- Python named client methods and an installable JavaScript SDK with TypeScript declarations.
- Optional OpenAI embeddings, extraction proposals, and context-backed answers with server-side credentials.
- SDK package artifact workflow and expanded regression checks. Public registry publication remains pending account setup.

## Documentation and adoption update

- Expanded CortexState architecture with request sequence, storage, lifecycle, and deployment diagrams.
- Added guided installation, use cases, integration patterns, FAQ, and a documentation index.
- Added a runnable offline support workflow and included it in CI.

## 0.1.0 — initial developer preview

- Original SQLite memory engine with exact scopes, revision history, TTL, deletion, and idempotent writes.
- Explainable lexical retrieval and optional embedding callable; bounded JSON context.
- Reviewed extraction proposal boundary with validated source references.
- Authenticated local HTTP service, Python and JavaScript clients, and CLI.
- Unit/integration tests, synthetic evaluation runner, and Windows/Linux CI configuration.
- Setup, architecture, API, operations, ownership, and capability documentation.
