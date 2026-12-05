# Design — Jenkins Credential Discovery and Provisioning Guidance

> **Status: planning-only design.** No discovery implementation, live Jenkins
> HTTP client, secret-value transfer, or CLI subcommand is implemented here.
> Ordinary offline `pipebridge analyze` and `pipebridge convert` remain
> unchanged and never make network requests.

## 1. Problem and Goals

Pipebridge currently translates literal `string(credentialsId: ..., variable: ...)`
bindings inside `withCredentials` blocks when given an explicit
`--credential-map` (`schema_version: 1`) and `--secrets-ready` acknowledgement
([`src/pipebridge/credentials.py`](../src/pipebridge/credentials.py),
[`docs/v0.4.0-credential-bindings-design.md`](v0.4.0-credential-bindings-design.md)).
In practice, migrating teams often have Jenkinsfiles referencing dozens of
credential IDs across folders and stores without a ready-made mapping file,
clear ownership context, or clarity on which Jenkins credential types are
supported vs. deferred.

**Credential discovery** bridges that gap using **read-only Jenkins REST API
metadata**:

1. Start from the credential references already extracted by Pipebridge's parser.
2. Query only documented, read-only Jenkins Credentials API endpoints within an
   explicit Jenkins URL and job/folder context.
3. Return **context-qualified metadata** (never secret values) alongside:
   - a reviewable proposed `schema_version: 1` credential map for supported
     bindings,
   - a precise checklist for unsupported binding types, and
   - actionable provisioning guidance explaining how operators can obtain or
     rotate values and populate GitHub Actions secrets.

**Non-goals:**
- **No secret-value extraction or transfer.** Discovery never reads, requests,
  logs, or transfers secret values. Any future secret-transfer capability is
  out of scope and strictly separated from metadata discovery.
- **No automatic workflow enablement.** Discovery never clears `PB-CRED-SETUP`,
  never implies `--secrets-ready`, and never silently overwrites an operator's
  existing `--credential-map`.
- **No Script Console or Groovy execution.** Discovery uses only read-only
  JSON REST endpoints.

---

## 2. Current Pipebridge Inventory and Mapping Baseline

Pipebridge already separates credential parsing/inventory from stage steps:

- **Inventory model (`src/pipebridge/model.py`):**
  - `CredentialInventory` stores `CredentialBinding` records in source order.
  - Each `CredentialBinding` records `binding_id`, `binding_type`,
    `credential_id`, `variable`, `secret_name`, `status`, `reason`,
    `stage_name`, `span` (`line`, `col`), `source_path`, and `call_chain`.
  - Current inventory statuses: `pending` (internal), `resolved`,
    `missing_mapping`, `invalid_secret_name`, `collision`, `unsupported`.
  - **Unsupported-binding metadata note:** Today, `match_credential_header()`
    in [`src/pipebridge/credentials.py`](../src/pipebridge/credentials.py)
    parses literal named arguments before rejecting non-`string` binding types,
    but `fail()` omits `credentialsId` and variable names, leaving
    `credential_id=None` and `variable=None` on `STATUS_UNSUPPORTED` records.
    To inventory unsupported bindings such as `usernamePassword` by ID during
    discovery, implementation will add **bounded, metadata-only header
    extraction** (§4.1, §9) without enabling their translation.
- **Mapping & validation (`src/pipebridge/credentials.py`):**
  - `load_credential_map()` enforces `schema_version: 1` and
    `credentials: { "<id>": { "secret": "<NAME>" } }`.
  - `valid_credential_id()` requires non-empty strings with no leading/trailing
    whitespace and no control characters.
  - `valid_secret_name()` enforces `^[A-Z][A-Z0-9_]{0,99}$` and rejects
    `GITHUB_`, `RUNNER_`, and `PIPEBRIDGE_` prefixes.
  - `_colliding_ids()` detects case-folded collisions across mapped secret names.
- **Setup gating & reporting (`src/pipebridge/credentials.py`, `src/pipebridge/reporting.py`):**
  - Resolved mappings require `--secrets-ready` to clear `PB-CRED-SETUP`
    (replacing it with `PB-ASSUME-CREDENTIALS`).
  - `migration-report.json` and `migration-report.md` already render a
    `credentials` table and `gh secret set <NAME>` checklist.

Discovery builds directly on `CredentialInventory` so that every discovered
credential remains anchored to its exact Jenkinsfile / shared-library /
postlude-helper `source_path`, `span`, and `call_chain`.

---

## 3. Verified Jenkins Credentials REST API Surface

This section documents the **official Jenkins Credentials Plugin REST API**
(`jenkinsci/credentials-plugin`) and explicitly marks areas of uncertainty or
provider-specific variation.

### 3.1 Documented Read-Only Endpoints

Jenkins exposes `CredentialsStoreAction` and `DomainWrapper` over Stapler
JSON APIs with `?tree=...` filtering:

| Scope | Read-Only Endpoint | Purpose |
| --- | --- | --- |
| Context stores list | `<context-url>/credentials/api/json?tree=stores[...]` | Discover store URLs/IDs visible at a context (e.g. `system`, `folder`, external provider store). *See §3.3 uncertainty note.* |
| Store domains list | `<context-url>/credentials/store/<storeId>/api/json?tree=domains[urlName,name,description]` | List domains in a store (`_` is the global/default domain). |
| Domain credentials list | `<context-url>/credentials/store/<storeId>/domain/<domainUrlName>/api/json?tree=credentials[id,typeName,description,displayName,fullName]` | List credential metadata inside one store and domain. |

Where `<context-url>` is constructed from the explicit Jenkins base URL and
ancestors of `--jenkins-job`:
- Job/folder path segments are URL-encoded as `/job/<seg-1>/job/<seg-2>/...`
- Ancestors are ordered from **most specific** (the target job/folder) up to
  **root** (`""`, i.e. `<jenkins-url>/credentials/...`).

### 3.2 Allowlisted Response Fields

Discovery **always** passes a strict `tree=` query parameter and **also**
applies a client-side field allowlist on the parsed JSON, discarding all other
fields:

- Store level: `stores` (key/id, `displayName`)
- Domain level: `domains` (`urlName`, `name`, `description`)
- Credential level (`CredentialsWrapper`):
  - `id`: exact Jenkins credential ID
  - `typeName`: human-readable credential type label (e.g., `"Secret text"`,
    `"Username with password"`, `"SSH Username with private key"`,
    `"Secret file"`)
  - `description`: optional operator description (treated as untrusted text)
  - `displayName`: optional UI display label
  - `fullName`: optional context-qualified full name

### 3.3 Explicit Uncertainties and API Limitations

1. **No single "effective credential lookup" endpoint:**
   The Jenkins Credentials Plugin REST API does **not** provide a single
   endpoint that takes `(jobPath, credentialId)` and returns the exact runtime
   credential that Jenkins' `CredentialsProvider.lookupCredentialsInItem(...)`
   would select. Discovery must **not** invent such an endpoint; instead, it
   walks the explicit ancestor context chain and reports context-qualified
   candidates.
2. **Store visibility and external providers:**
   - Standard built-in stores use `system` (at root) and `folder` (at
     `com.cloudbees.hudson.plugins.folder.Folder`).
   - `/credentials/api/json` shape can vary across Jenkins versions and
     installed plugins (for example, `stores` may be a map keyed by store ID or
     omit custom external providers). When store enumeration is unavailable or
     partial, discovery falls back to probing the known built-in store IDs for
     that context level (`folder` on folder ancestors, `system` on root) and
     records any unenumerable/unsupported provider warning explicitly.
3. **Store existence does not prove job usability:**
   - **`SYSTEM` vs. `GLOBAL` scope:** `CredentialsStoreAction$CredentialsWrapper`
     JSON does not reliably expose the `CredentialsScope` (`GLOBAL` vs.
     `SYSTEM`). A credential present in the `system` store with `SYSTEM` scope
     is usable only by Jenkins controller internals, **not** by pipeline builds.
   - **Domain specifications:** Custom domains may restrict usage by hostname,
     path, or scheme; domain metadata returned by `api/json` does not evaluate
     runtime domain matchers against build steps.
   - **Item/folder permissions:** A credential visible to the discovering user
     may still be restricted from the target job's `USE_ITEM` ACL or vice
     versa.
   Discovery therefore labels matches as **metadata candidates** and never
   claims runtime usability without operator verification.
4. **External credential providers (AWS Secrets Manager, HashiCorp Vault, Azure Key Vault, CyberArk):**
   - External providers integrate via `CredentialsProvider` extensions. They may
     register a non-standard store ID, inject dynamic/read-only entries into a
     domain, omit `description` or `fullName`, return empty or cached lists, or
     require provider-specific IAM/Vault permissions.
   - Discovery marks entries from non-built-in stores or unrecognized
     `typeName` values with provider-limitation notes and never assumes they
     are directly exportable or convertible.

---

## 4. Inventory, Context Resolution, and Ambiguity Rules

### 4.1 Input Contract and Bounded Unsupported-Binding Extraction

Discovery starts from:
1. A `Jenkinsfile` (plus optional `--library-map <library-map.json>` matching
   the existing CLI) to obtain `CredentialInventory`.
2. `--jenkins-url <https://...>` (explicit controller base URL).
3. Optional `--jenkins-job <folder/sub-folder/job-name>` (explicit folder/job
   context path; if omitted, only root `/` is inspected and discovery notes
   that folder-scoped credentials were not searched).

For **unsupported `withCredentials` binding types** (`usernamePassword`,
`file`, `sshUserPrivateKey`, etc.), discovery requires **bounded,
metadata-only header extraction** in `match_credential_header()` /
`CredentialBinding`:
- When the header is a single-entry literal call with a valid literal
  `credentialsId` and literal variable argument(s) (e.g., `usernameVariable`,
  `passwordVariable`, `variable`, `keyFileVariable`), record `credential_id`
  and bound variable names on the inventory entry for discovery and checklist
  reporting.
- Keep `status = STATUS_UNSUPPORTED`, preserve the `PB-CRED` blocker, keep the
  `withCredentials` body opaque/untraversed, and leave translation blocked.
- Multi-entry `withCredentials([... , ...])` lists or dynamic/non-literal
  arguments remain `credential_id=None` and `PB-CRED`.

### 4.2 Context Traversal Order

Given `--jenkins-job a/b/my-pipeline`:
1. Target job context: `/job/a/job/b/job/my-pipeline`
2. Parent folder context: `/job/a/job/b`
3. Ancestor folder context: `/job/a`
4. Root controller context: `` (root `/credentials/...`)

At each context level:
- Query visible stores (or fallback built-in store IDs `folder` / `system`).
- For each store, query domains (`_`, plus any named domains).
- For each domain, query credentials using `tree=credentials[id,typeName,description,displayName,fullName]`.
- Record exact **context-qualified identity**:
  `(context_path, store_id, domain_name, credential_id)`.

### 4.3 Matching, Coverage, and Disambiguation Rules

Pipebridge **never assumes a credential ID is globally unique**, never trims or
case-folds credential IDs, and never guesses between multiple matches:

- **Single match with complete coverage (`found`):**
  Every context/store/domain in the ancestor chain returned HTTP `200`, and
  exactly one matching `credential_id` was found.
- **Single visible match with incomplete coverage (`incomplete_coverage`):**
  A matching `credential_id` was found in an accessible store, **but** at
  least one other context/store in the ancestor chain was inaccessible (`403`,
  timeout, or partial failure). Because that hidden context could contain a
  shadowing credential with the same ID, uniqueness is **not** established:
  - Preserve the visible candidate(s) and mark `lookup_coverage: "incomplete"`.
  - **Do not** propose a new mapping in `proposed-credential-map.json` without
    operator confirmation (`mapping_status: "confirmation_required"`).
  - **Preserve existing operator mappings** from `--credential-map` unchanged
    (`mapping_status: "existing_mapped"`).
- **Multiple matches (`ambiguous`):**
  Same `credential_id` appears in multiple contexts (e.g., both `/job/team-a`
  and root `/`), multiple stores, or multiple domains at the same level.
  - All candidate `(context_path, store_id, domain_name, typeName, description)`
    records are preserved in the report.
  - Discovery **does not** silently pick the nearest folder match as final
    truth because domain specifications, `SYSTEM` scope, or item ACLs could
    alter Jenkins' runtime selection; instead it marks the credential
    `ambiguous` and requires operator confirmation.
- **Zero visible matches with inaccessible store or context (`inaccessible`):**
  No matching `credential_id` was found in accessible stores **and** at least
  one store/context in the ancestor chain returned `403` (or `401` on a
  sub-resource while root auth succeeded) or failed. The lookup status MUST be
  `inaccessible` — **never** `not_found`.
- **Missing (`not_found`):**
  Reported **only** when every context/store/domain in the ancestor chain was
  successfully queried with HTTP `200` and none contained the `credential_id`.

---

## 5. Read-Only Security and Transport Guarantees

1. **Authentication via environment or protected file only:**
   - Supported auth inputs:
     - Environment variables: `PIPEBRIDGE_JENKINS_USER` +
       `PIPEBRIDGE_JENKINS_API_TOKEN` (or standard `JENKINS_USER` /
       `JENKINS_API_TOKEN` fallback if documented).
     - Protected file: `--jenkins-auth-file <path>` (JSON or `key=value`
       containing username and API token), rejected if file permissions allow
       group/other read/write (`mode & 0o077 != 0` on POSIX).
   - **Forbidden:** Command-line token flags (`--token`, `--password`, or
     `user:token@host` embedded in `--jenkins-url`) MUST be rejected with exit
     code `1` so secrets never leak into shell history or `ps` output.
2. **HTTPS & TLS:**
   - Reject `http://` URLs by default unless an explicit opt-in flag
     (e.g. `--allow-insecure-http` for local test harnesses) is passed.
   - Verify TLS certificates by default (`ssl.create_default_context()`), with
     optional `--ca-bundle <path>` for internal CAs. Never add `--insecure` /
     `verify=False`.
3. **Timeouts and bounded traversal:**
   - Per-request connect/read timeout (e.g. default `10s`, configurable via
     `--timeout`, bounded `1..60s`).
   - Hard bounds on traversal: max ancestor depth (e.g. `16`), max stores per
     context (`16`), max domains per store (`64`), max credentials per domain
     (`2000`), max response body bytes (`2 MiB`). Exceeding bounds fails
     closed with a clear diagnostic rather than unbounded memory/request growth.
4. **Redirect safety (no credential forwarding):**
   - Disable automatic redirect following for authenticated requests, or
     inspect `3xx` responses manually.
   - Reject any cross-origin redirect (different scheme, host, or port) with
     an explicit error; **never** forward `Authorization` headers to another
     origin.
5. **Log & artifact redaction:**
   - Never log `Authorization` headers, API tokens, or raw HTTP payloads.
   - Never persist raw XML/JSON responses from Jenkins.
   - Discard any unexpected JSON keys immediately during response parsing.
   - Treat `description`, `displayName`, and `typeName` as untrusted data:
     strip control characters/ANSI escapes, normalize newlines/tabs to spaces,
     truncate descriptions (e.g. `200` chars), and escape Markdown table pipes.
6. **Redacted secret values:**
   - If any response includes redacted placeholders (`"********"`,
     `"<secret>"`, `""`, or `null` in unexpected/legacy fields), discard the
     field and treat it strictly as **"value unavailable"** — never as an empty
     secret value.

---

## 6. Proposed Mapping, Collision Handling, and Provisioning Guidance

### 6.1 Mapping Generation Rules

1. **Preserve existing `--credential-map`:**
   - If the operator supplies `--credential-map <path>`, validate it with
     `load_credential_map()`.
   - Existing entries are **always preserved** verbatim (never overwritten or
     renamed by discovery), even when ancestor lookup coverage is incomplete.
   - Unmapped credential IDs get a proposed entry in
     `proposed-credential-map.json` **only** when their binding type is
     supported by Pipebridge (`string` -> `Secret text`) **and** discovery
     achieved complete ancestor coverage with a single unambiguous match
     (`discovery_status == "found"`). If lookup coverage is incomplete
     (`incomplete_coverage`), discovery records the visible candidate and a
     suggested name in the report for operator confirmation without adding an
     unconfirmed entry to `proposed-credential-map.json`.
2. **Deterministic secret-name suggestion (for review only):**
   - Normalize `credential_id` to uppercase ASCII `[A-Z0-9_]`:
     - Replace non-`[A-Za-z0-9_]` runs with `_`, uppercase, collapse repeated
       `_`, strip leading/trailing `_`.
     - If empty or starts with a digit, prefix `CRED_`.
     - If it starts with a reserved prefix (`GITHUB_`, `RUNNER_`,
       `PIPEBRIDGE_`), prefix `JENKINS_`.
     - Truncate to `100` chars (matching `valid_secret_name()`).
   - Run `valid_secret_name()` and `_colliding_ids()` against **both**
     existing map entries and newly proposed entries.
   - On collision (case-folded match), disambiguate deterministically with `_2`,
     `_3`, ... (respecting the `100`-char cap) and record `collision_resolved`
     in the discovery report so the operator reviews the suffix.
   - **Never auto-accept:** Proposed mappings are written to
     `proposed-credential-map.json` (or `--proposed-map-out`) and marked
     `proposed_requires_review: true`.
3. **Unsupported binding types:**
   - When Pipebridge recorded `PB-CRED` / `STATUS_UNSUPPORTED` (e.g.,
     `usernamePassword`, `file`, `sshUserPrivateKey`), or Jenkins reports a
     non-`Secret text` `typeName` for a `string(...)` binding (type mismatch),
     discovery does **not** add an entry to `proposed-credential-map.json`.
   - Instead, it emits a **manual checklist item** describing the Jenkins type,
     bound variables, and why translation is currently unsupported.

### 6.2 Provisioning Options and Separate Statuses

Every discovery report separates four independent statuses:

| Dimension | Possible Values | Meaning |
| --- | --- | --- |
| `discovery_status` | `found`, `incomplete_coverage`, `ambiguous`, `not_found`, `inaccessible`, `provider_limited`, `skipped` | Result of querying Jenkins metadata across the context chain. |
| `mapping_status` | `existing_mapped`, `proposed`, `confirmation_required`, `unsupported_binding`, `unresolved` | Whether a valid `schema_version: 1` GitHub secret mapping exists, is proposed, or requires confirmation. |
| `provisioning_status` | `not_verified` (always in discovery) | Discovery cannot read or verify secret values in GitHub Actions. |
| `binding_translation_status` | `supported` (`string`), `unsupported` (`PB-CRED`) | Whether Pipebridge can translate the `withCredentials` form. |

For every credential that needs a GitHub Actions secret, the Markdown report
documents three explicit provisioning paths:
1. **Original secret manager:** Retrieve the authoritative value from your
   organization's secret manager (Vault, AWS Secrets Manager, 1Password, etc.)
   using the Jenkins `id`, `context_path`, and `description`.
2. **Newly issued / rotated credential:** Generate a fresh token/key in the
   target service specifically for GitHub Actions (recommended when rotating
   away from Jenkins).
3. **Manual GitHub secret setup:** Set the secret in the target repository or
   environment via `gh secret set <SECRET_NAME>` or GitHub UI
   (**Settings → Secrets and variables → Actions**), then run `pipebridge convert`
   with the reviewed `--credential-map` and `--secrets-ready`.

---

## 7. CLI Interface, Outputs, and Exit Codes

### 7.1 Proposed Subcommand

```text
pipebridge discover-credentials <jenkinsfile> \
  --jenkins-url <https://jenkins.example.com> \
  [--jenkins-job <folder/job>] \
  [--jenkins-auth-file <path>] \
  [--ca-bundle <path>] \
  [--timeout <seconds>] \
  [--credential-map <existing-map.json>] \
  [--library-map <library-map.json>] \
  [--output <dir>] \
  [--format text|json]
```

- Can run completely independently of `convert`.
- When `--output <dir>` is given, writes:
  - `credential-discovery.json`
  - `credential-discovery.md`
  - `proposed-credential-map.json` (valid `schema_version: 1` JSON containing
    existing preserved entries + newly proposed supported entries)
- Workflow integration:
  1. Operator runs `pipebridge discover-credentials ... --output ./discovery`.
  2. Operator reviews and edits `./discovery/proposed-credential-map.json`.
  3. Operator provisions secret values in GitHub (`gh secret set ...`).
  4. Operator runs `pipebridge convert Jenkinsfile --credential-map ./discovery/proposed-credential-map.json --secrets-ready --output ./migration`.
- `pipebridge analyze` and `pipebridge convert` remain 100% offline.

### 7.2 Exit Codes

Consistent with Pipebridge's existing `0` / `1` / `2` convention:

| Exit Code | Meaning | Examples |
| --- | --- | --- |
| `0` | Successful inventory | All referenced credentials were unambiguously discovered across accessible stores (note: `provisioning_status` is still `not_verified` and conversion still requires `--credential-map` + `--secrets-ready`). |
| `1` | Input, auth, transport, or protocol failure | Invalid CLI args, token passed on CLI, unreadable `--jenkins-auth-file` or unsafe permissions, invalid `--credential-map`, TLS/network/timeout error, cross-origin redirect rejected, HTTP `401` authentication failure, HTTP `403` on root auth probe, or malformed/oversized Jenkins API JSON. |
| `2` | Partial discovery / unresolved items | Jenkins auth succeeded, but at least one credential is `incomplete_coverage`, `ambiguous`, `not_found`, `inaccessible` (store/folder `403`), `provider_limited`, or `unsupported_binding`. |

---

## 8. Acceptance Cases

Every item below maps to a concrete fixture/expected-output pair in
[`examples/credential-discovery/`](../examples/credential-discovery/):

1. **Root-store credential:** `deploy-token` found in `/credentials/store/system/domain/_` as `Secret text`.
2. **Folder credential and inherited parent credential:** `folder-secret` found in `/job/team-a/credentials/store/folder/domain/_`; parent/root credentials resolved via ancestor walk.
3. **Duplicate IDs in different contexts:** `shared-api-key` present in both `/job/team-a` and root `/` -> marked `ambiguous` with both candidates listed, never guessed.
4. **Missing credential vs. forbidden/inaccessible store:** `missing-cred` is absent from accessible stores while `/job/restricted-folder` returned HTTP `403` -> reported as `inaccessible` / `lookup_incomplete`, **never** `not_found`. When all stores return `200`, an absent ID is `not_found`.
5. **Secret-text and username/password metadata:** `deploy-token` (`Secret text`) gets a proposed `schema_version: 1` mapping; `docker-hub` (`Username with password`) stays `unsupported_binding` with a manual checklist item.
6. **Redacted, unexpected secret-bearing, and malformed responses:**
   - Redacted/unexpected fields (`password: "********"`, `apiToken: "leaked"`, `secret: ""`) are discarded; never persisted or treated as empty secrets.
   - Malformed JSON triggers exit `1` with sanitized error diagnostic.
7. **External-provider limitations:** `vault-kv-token` from an external provider store without `description`/`domains` metadata is surfaced with `provider_limited` caveats.
8. **Existing map preservation and proposed-name collisions:** Existing entry `deploy-token -> EXISTING_DEPLOY_TOKEN` in `--credential-map` is preserved untouched; a second ID normalizing to `EXISTING_DEPLOY_TOKEN` is disambiguated (`EXISTING_DEPLOY_TOKEN_2`) without overwriting.
9. **Authentication redaction and cross-origin redirect rejection:** Auth headers/tokens never appear in logs or JSON/Markdown outputs; `302` to a different origin is rejected at exit `1` without forwarding credentials.
10. **Discovery succeeds while provisioning stays incomplete:** Even on exit `0` discovery, `provisioning_status` stays `not_verified`, `PB-CRED-SETUP` is not cleared, and `convert` without `--secrets-ready` still disables the generated workflow (`if: false`).

---

## 9. Bounded Implementation Sequence

1. **Increment 1 — Read-only Jenkins HTTP client & allowlisted response parser:**
   - Implement HTTPS-only client with env/protected-file auth, CLI-token
     rejection, strict timeouts, traversal bounds, cross-origin redirect
     rejection, and allowlist-only JSON parsing (`src/pipebridge/jenkinsclient.py`).
   - Unit tests with local mock HTTP/TLS server fixtures covering auth
     redaction, redirects, malformed JSON, `401`/`403`, and field stripping.
2. **Increment 2 — Context resolver, unsupported-binding metadata, & ambiguity engine:**
   - Add bounded, metadata-only header extraction in
     `match_credential_header()` / `CredentialBinding` for literal
     single-entry unsupported `withCredentials` bindings (`usernamePassword`,
     `file`, `sshUserPrivateKey`) while keeping `STATUS_UNSUPPORTED`, `PB-CRED`,
     and opaque body boundaries intact.
   - Walk job/folder ancestor chain, query stores/domains, build
     context-qualified candidate records, and distinguish `found`,
     `incomplete_coverage`, `not_found`, `inaccessible`, `ambiguous`, and
     `provider_limited`.
3. **Increment 3 — Proposed map generator & discovery reporting:**
   - Reuse `valid_secret_name()`, `_colliding_ids()`, and `load_credential_map()`
     to emit `proposed-credential-map.json`, `credential-discovery.json`, and
     `credential-discovery.md` with four separate status dimensions and
     provisioning guidance.
4. **Increment 4 — `discover-credentials` CLI subcommand & documentation:**
   - Wire `pipebridge discover-credentials` in `src/pipebridge/cli.py` with
     exit codes `0`/`1`/`2`, keeping `analyze` and `convert` offline.
   - Validate all fixtures under `examples/credential-discovery/` in CI.

### Concrete Acceptance Criteria for Implementation

- Offline `analyze` and `convert` make zero network calls and preserve existing
  outputs byte-for-byte.
- CLI flags never accept tokens or passwords; `--jenkins-auth-file` rejects
  world/group-readable permissions.
- Cross-origin redirects never receive `Authorization` headers.
- Raw Jenkins JSON/XML is never written to disk or reports; unexpected fields
  are stripped before returning from the client layer.
- `not_found` is emitted only when 100% of ancestor contexts/stores returned `200`.
- Existing `--credential-map` entries are never overwritten; proposed names pass
  `load_credential_map()` and `_colliding_ids()`.
- Discovery never clears `PB-CRED-SETUP` or enables workflows.
