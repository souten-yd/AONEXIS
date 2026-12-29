# Knowledge URL/PDF/EPUB intake lineage — isolated validation

This is an opt-in Linux/Python 3.11+ fixture harness, outside the backend's
ordinary pytest `testpaths = ["tests"]`. It does not change normal pytest
configuration, fixtures, or deployment. Run from any directory with an already
installed, trusted backend Python environment:

```sh
bash backend/validation/knowledge_ingest_lineage/run.sh
# or explicitly choose an existing environment
PYTHON=/path/to/backend/venv/bin/python bash backend/validation/knowledge_ingest_lineage/run.sh
```

The default selects `backend/.venv/bin/python`, if present, otherwise
`python3`. Missing dependencies are errors, not automatically installed.
The runner creates one 0700 temporary workspace, sets an empty environment
with explicit disposable HOME, config, data, cache and SQLite paths, invokes
Python isolated mode without bytecode writing, and removes the workspace at
exit (including failures). It runs the fixed suite serially. Stdout/stderr
contain the evidence; retain them if desired. Do not pass actual documents,
tokens, URL credentials, live service addresses or production configuration.
The product test corpus in the repository plus generated fixture content is the
only intended source data.

## Scope and isolation

- Five validation modules exercise actual application intake/storage, policy and
  current DB-backed actor paths against synthetic bytes, local fixture SQLite
  databases and temporary file trees. They cover delayed original/layout
  publication and replacement, policy/scope/cancellation/owner changes, prior
  to first fetch, before parser/layout/embedding/model work, URL handoff MAC
  and manifest agreement, actual current upload digest, missing/changed
  origin, legacy aliases, and stable metadata-only inputs.
- All network transport, PDF decoder/model calls and job progress callbacks
  on these paths are inert synthetic boundaries. EPUB runs the existing ZIP
  parser on generated test bytes. The public origin fixture uses reserved
  `.invalid` names and never contacts them; no real model or live job is launched. The new resume fixtures exercise an
  actual in-process Job queue and SQLite records in the disposable workspace;
  restart is logical (memory and relevant caches cleared), not an OS process restart.
- Existing isolated product tests are also selected explicitly:
  `test_knowledge_url_origin.py`, `test_knowledge_store.py`, one pure EPUB
  parser test in `test_reader_harness.py`, `test_policy_sheet.py`, and
  `test_standards_license.py`.
- For that one EPUB test, its shared fixture module imports a header constant
  from the usual ASGI conftest. The harness provides only that constant so
  actual app lifespan/monitoring initialization is not imported. The normal
  pytest process is unaffected. Host filesystem classification is fixed to a
  synthetic local workspace; psutil import-time CPU statistics and CPU
  model-file selection use fixed synthetic values only for those imports.
  No real mount, GPU/CPU, process or model probe is needed for these tests.
- `guard.py` rejects attempted network/DNS, subprocess, process signals,
  external SQLite, file mutation outside the workspace and file reads outside
  the workspace, source, trusted interpreter dependencies and small required
  system-library allowlist. Captured violations fail the whole run even if
  application code catches an exception. The existing optional amd-smi
  capability probe is reported absent without executing it. The wrapper
  checks fd-relative opens, including Python's safe temp-directory cleanup.
- The audit hook is **not an OS sandbox**: native extensions or malicious
  Python cannot be treated as isolated by it. Use a trusted checkout and
  installed dependencies; in CI a separate disposable runner with OS network
  restriction is preferable. The shell creates and removes its own private
  workspace; no product subprocess is permitted. Do not use this harness as
  a security certification or with arbitrary untrusted code/documents.

## Gates that remain unfinished

- The URL entry's `rag.ingest_url` job is not registered as resumable.
  The sealed URL handoff requires the same active job, actor/scope and
  current upload proof; a missing URL origin or runtime scope fails closed.
  The ordinary PDF/EPUB candidate captures a collection incarnation, policy
  epoch and current authenticated account fingerprint before queuing, plus
  the SHA-256 of the selected source. The core Job service binds these
  parameters and other inputs to the original Job ID with a local HMAC,
  then checks the predecessor's persisted owner, kind and interrupted
  status and original seal before binding a successor. Current scope and
  source SHA are rechecked before register. Legacy unsigned resumes and
  forged records intentionally fail closed; the user must select the
  original again. Ordinary stale source/scope failures retain their upload
  until normal cleanup; they do not publish a document. The fixture verifies
  both automatic and manual restart paths, queued changes and valid non-URL
  PDF/EPUB identity. The ordinary backend's startup resume tests and actual
  PDF decoder are not run by this harness.
- The standard-registration resume path is intentionally NOT changed.
  The new binder does not provide atomic consumption of the old record
  and creation of its successor; restored or copied records after a crash,
  replay during restart windows, simultaneous ownership of one upload,
  expiry/manual-resume retention and cleanup authorization remain separate
  lifecycle gates. Legacy records are closed by startup's existing error
  handling; the staged upload may be swept later under existing policy.
  There is no new expiry policy and no migration of unauthenticated records.
- File digest checks do not guarantee immutable paths across every PDF
  renderer/layout/profile invocation. Source/asset snapshot semantics and
  full ordinary regression/CI remain required before release.
- The current main-user DB authorization and Knowledge shard transaction
  are not a common atomic transaction. Role/owner ABA, in-flight
  fetch/decode/model/blob writes, external file changes, whole-store restore,
  checkpoint/staging cleanup, legacy reader/front/layout writes and
  source/figure/read-time consistency need separate gates.
- The authorized URL origin does not make all URL credential heuristics or
  lower transport/library logging universally safe. It is not a general
  crawler, Patent URL, classification-text, raw SHA read, or figure serving
  security fix.
- These are source/fixture checks only. No full CI, release, deployment,
  user data, real request, model, or physical operation is certified.

The combined candidate was pinned against upstream
`19c9b7ea00cb08d366648736d001af640ac68343`
(tree `e72e0471e1e18b727fb28eb5d39d47bc94da7c1d`).
