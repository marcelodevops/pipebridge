# Remaining blocker roadmap

Status: research and proposed long-term direction, not an implementation specification or a delivery commitment.
Reviewed 2026-12-06 against main `9712518788ce215d232d95def527982c30e25581` and the published v0.7.0 feature set.
Existing blockers remain in force until individually designed, implemented, and verified.
This document complements the separate `when` exploration; it does not replace that work.

## 1. Direction and current baseline

Pipebridge already translates bounded shared libraries, postlude helpers, string credential bindings, parallel/matrix execution, and local/cross-job stashes. Credential discovery supplies metadata and mapping assistance, not secret values. Do not redesign those features as if they were wholly unsupported.

The next objective is to preserve the functionality behind each blocked construct through one of four routes:

- **Direct translation:** a supported source form has sufficiently matching target behavior.
- **Explicit mapping:** the operator supplies missing tool, runner, identity, or event configuration.
- **Generated helper:** a small deterministic runtime program preserves behavior that native YAML cannot express.
- **Assisted port or guidance:** Pipebridge assist proposes a reviewable implementation or a precise manual migration task.

A target primitive is an opportunity, not proof of equivalence. Every proposal below needs a dedicated design and acceptance tests. No calendar dates or coverage percentages are promised.

| Area | Current boundary | First proposed increment | Main dependency |
| --- | --- | --- | --- |
| Conditions | PB-WHEN | Literal environment comparisons and bounded boolean composition | Stage evaluation and skip semantics |
| Credential types | Non-string forms PB-CRED | Literal username/password mapped to two named secrets | Existing inventory/map/setup contract |
| Tools | PB-TOOLS | Explicit JDK/tool installation mapping | Versions, distributions, runner capabilities |
| Parameters | PB-PARAM | Literal string, boolean, choice dispatch inputs | Event-specific defaults and consumers |
| Post actions | PB-POST | Stage-local always/success/failure/cleanup with supported bodies | Explicit stage outcome model |
| Triggers | PB-TRIGGER | Operator-selected events and bounded schedules | Input defaults, trust, timezone |
| Approval | PB-INPUT | Parameterless approval mapped to a protected environment | Verified repository configuration and job split |
| Agents | Advanced forms PB-AGENT | Bounded Linux container agent | Tool/shell/runtime contract |
| Pipeline options | Usually PB-SYNTAX | Selected independent options, not a blanket options feature | Scope-specific models |
| Dynamic Groovy | PB-SCRIPT/PB-INTERP and surrounding-Groovy findings | Pure bounded expressions, later assisted ports | Typed intermediate representation |
| Library gaps | PB-LIB/PB-LIB-CALL for unsupported forms | Guidance/export toward scripts and reusable automation | Explicit source and dependency inventory |
| Graph/stash gaps | Nested graphs and matrix producer ambiguity | Explicit aggregation, later nested graph design | Producer identity and workspace contracts |

Priority is a proposal: finish the active conditions design; then username/password and tool mappings; then parameters; then post actions. Approval, advanced agents, and arbitrary Groovy require more semantic or infrastructure work. This order may change with real migration samples.

## 2. Conditions: coordinate with the active design

GitHub supplies job/step conditions and expression functions [G1, G2]. Proposed first scope: literal environment conditions plus allOf/anyOf/not. Capture the decision once per stage/cell; gate all owned steps, including expanded helper and artifact steps. Later stages must remain eligible after a conditional skip.

Do not use GitHub loose, case-insensitive equality as an assumed Jenkins comparison implementation. Verify missing/empty values and source comparison behavior against Jenkins implementation, then choose native expressions or a generated evaluator. Restrict available environment scopes and never inject step-scoped credentials into the evaluator.

Branch/tag/PR conditions require explicit event mappings. Arbitrary Groovy expressions and conditional stash availability stay blocked until modeled.
Evidence: exact comparison truth tables, skip/failure distinction, stage ownership, matrix coordinates, conditional producers, and live downstream scheduling.
The existing separate conditions proposal owns the detailed grammar and slice plan.

## 3. Credentials: expand bindings without extracting secrets

The next bounded increment is specified in the [username/password binding design](username-password-binding-design.md).

Jenkins supports multiple scoped binding types [J2]. GitHub exposes named secrets to steps and documents multiline/binary handling and event restrictions [G3].

**First increment:** one literal usernamePassword binding with explicit credentialsId-to-username-secret and password-secret mappings. Preserve source variable names and inject only on owned steps. Define a versioned extension or separate manifest; do not reinterpret the existing single-secret schema. Preserve old schema behavior, inventory survival, collision checks, and the unverified setup acknowledgement.

**Next:** file bindings from a declared UTF-8 or base64 encoding, reconstructed in a unique runner-temporary directory with restrictive permissions and a generated cleanup action. The environment variable contains the temporary path, not the secret contents. Arbitrary binary files need byte-exact base64 round trips.

**Then:** SSH private-key file, optional username/passphrase variables, and explicit host-verification instructions. A key file is not an ssh-agent or a credential helper; do not enable either silently. A materialized passphrase variable does not prove an SSH client will consume it. Known hosts must be supplied or provisioned through a reviewed trust procedure.

Nest/multiple bindings only after scope stacks and variable shadowing are modeled. Pipeline credentials() needs its own username/password/suffix and environment-scope design.

Tests: exact variable scope; no values in logs/reports/scripts; missing secrets; multiline/binary bytes; cleanup after body failure; collisions; no artifact/cache inclusion; synthetic runtime credentials only. Cancellation/runner loss limits must be disclosed. OIDC is a separate operator-approved redesign, not a token-to-token equivalent.

## 4. Tools: resolve installation intent explicitly

GitHub setup actions can prepare language runtimes; setup-java accepts a selected distribution/version [G4]. Jenkins installation names such as a configured JDK or Maven alias are controller configuration, not portable version specifications.

**First increment:** a strict tool map describing source alias, target family, exact version/distribution, installation strategy, runner assumptions, and pinned action or reviewed installer. Resolve every required alias or keep PB-TOOLS.

**Next:** stage-scoped tool setup in the existing graph. A setup action can modify PATH for subsequent steps; coalesced jobs therefore need explicit per-stage PATH/environment restoration or a reviewed job split with workspace transfer. Do not let one stage's tools leak into another.

Network-restricted runners may use verified preinstalled tools instead. Docker images may be an explicit alternative; never infer installed software from a runner label.

Tests: version commands, pipeline/stage overrides, multiple tools, PATH restoration, unavailable downloads, checksums, matrix cells, and inherited environments. Resolve JDK first; Maven/Gradle/Node/Python follow separate adapters. Cache behavior is independent and opt-in.

## 5. Parameters: inputs plus a typed consumer model

The first bounded inventory slice and subsequent gates are specified in [parameter translation design](parameter-translation-design.md).

GitHub supports typed workflow_dispatch inputs [G5]. Proposed first forms: literal string, boolean, and choice definitions. Preserve descriptions, defaults, choice membership, and exact string bytes; verify Jenkins boolean/string conversion at each consumer. Quote YAML scalar-looking defaults and names.

A definition alone does not migrate params references. Add a bounded parameter-reference node so sh arguments, helpers, env values, and conditions can consume inputs without string-splicing untrusted text into shell commands.

Dispatch is not the whole event model. Push, schedule, PR, and reusable workflow callers need explicit fallback/default rules; missing input, false, and empty string must not be conflated. Password parameters never become dispatch inputs.

Tests: false versus "false", empty/missing/default, choices, Unicode and shell metacharacters, helper argv, manual/non-manual invocations, and Actions input limits. Keep unsupported parameter plugins/dynamic choices blocked. Reusable workflow_call support is a later explicit interface.

## 6. Post actions: introduce stage outcomes before writing conditions

The bounded review-only inventory and subsequent runtime gates are specified in [post translation design](post-translation-design.md).

GitHub offers success(), failure(), cancelled(), always(), and step outcomes [G2]; these are not a complete Jenkins build-result model. Jenkins post also has ordering and historical/result distinctions [J1].

**First increment:** stage-local always/success/failure/cleanup containing only supported operations, after defining an explicit stage record: entered/skipped, body outcome, post outcome, and final result. Specify ordering and whether post failures affect later post blocks and downstream stages. In a coalesced job, failure() sees more than one Jenkins stage; generate conditions from the stage record instead.

**Next:** pipeline-level post in a finalizer job with an explicit complete needs set. The finalizer cannot assume earlier workspaces exist; require artifact declarations and correct skipped/cancelled handling. Keep cleanup for generated credential/stash resources distinct from user post cleanup.

Defer unstable/changed/fixed/regression until Jenkins result/history persistence is explicitly modeled. continue-on-error is not an unstable-state implementation. Aborted/cancelled mapping also needs a bounded policy.

Tests: successful/failed/skipped stages, failure in post itself, multiple post blocks and order, finalizer fan-in, credentials, artifacts, cancellation. always() is best-effort runner execution, not a guarantee after hard termination [G2]. Finalizer conditions must not fetch sources or hang indefinitely during cancellation.

## 7. Triggers: migrate event intent, not just cron text

GitHub events and schedules provide useful targets [G5, G6]. First require an explicit operator event policy, since adding push/PR triggers changes when code and credentials execute.

- Numeric cron subset: validate syntax, timezone and default-branch behavior; offer a reviewed schedule proposal. Jenkins H is job-hashed scheduling [J3]; never replace it with a guessed minute. Require an explicit concrete schedule or a separately specified deterministic mapping with disclosed timing changes.
- pollSCM: repository events are a candidate replacement, not equivalent polling. Specify which repository/ref changes should trigger.
- upstream: workflow_run/workflow_call candidates need identity, conclusion, ref, permission, and recursion rules; do not translate by display name alone.

Schedules can be delayed; do not promise precise timing [G6]. PRs from forks have different secret availability [G3]. Never select pull_request_target just to obtain secrets while executing untrusted checkout content.

Tests: selected events, ref filters, timezone conversion/DST policy, default-branch behavior, parameter defaults, fork trust, event loops, and disabled automatic triggers until the operator confirms the event plan.

## 8. Input/approval: preserve the approval boundary

Jenkins input can pause execution and collect submitted data [J4]. GitHub protected environments are a candidate for approval-only gates; jobs referencing them wait for applicable protection rules before execution/access to environment secrets [G7].

**First increment:** parameterless approval mapped explicitly to a named environment and a separate job boundary. A workflow reference does not prove required reviewers exist. Do not clear PB-INPUT solely because YAML names an environment: require configuration evidence or an explicitly unverified configuration acknowledgement with a checklist, preserving the distinction.

Define approver identity, self-approval policy, bypass permissions, rejection, timeout, and plan/repository eligibility. A new job requires explicit workspace transfer. Environment approvals cannot supply arbitrary mid-run parameter values or directly reproduce Jenkins submitter return values.

Tests: approval required, approval granted/rejected, unauthorized submitter, missing protection, artifacts across the boundary, secrets only after approval, and bounded waits. Account/plan restrictions must be verified at implementation time [G7]. No automatic environment/reviewer provisioning in ordinary conversion.

## 9. Agents: separate runner selection from execution environment

Existing literal labels select runners; that remains supported. The README's broad non-branch stage-agent wording needs a separate correction to acknowledge supported enclosing matrix-stage agents.

**First increment:** bounded literal Linux docker agent mapped to a job container, with explicit image/digest mapping, shell/tool requirements, and supported runner contract [G8, J5]. A container's default shell may be sh; Pipebridge's bash/python helpers require an explicit compatible image or a clear blocker. Private-registry credentials are a separate mapping.

One container per job means a stage-specific image may require splitting coalesced jobs and transferring files. Do not silently turn stage container scope into pipeline-wide scope. Docker socket access, privileged flags, arbitrary mounts, reuseNode, build args, and dockerfile contexts each require dedicated designs.

agent none is chiefly a graph/resource-allocation problem: require explicit execution agents for each runnable group; avoid inventing a pipeline runner. Kubernetes pod templates are infrastructure migration: map multi-container/volume/service-account requirements to a verified runner/container architecture. ARC can host runners on Kubernetes [G9], but it is not a Jenkins pod-template converter.

Tests: filesystem ownership, checkout, network/service reachability, PATH/shell, artifact/credential helpers, image provenance, stage isolation, and explicit infrastructure setup guidance.

## 10. Options and wrappers: one feature per contract

Do not remove the options blocker wholesale. Candidate adapters:

| Source intent | Candidate | Required constraint |
| --- | --- | --- |
| skipDefaultCheckout | Suppress implicit checkout | Preserve explicit checkout; scripts must actually be available |
| Whole-job timeout | timeout-minutes | Verify source scope includes/excludes allocation and round-up policy |
| Stage timeout/retry | Generated wrapper or job split | Include uses steps and side effects; not just shell commands |
| disableConcurrentBuilds | concurrency group | Declare scope/ordering/cancellation differences [G10] |
| buildDiscarder | Artifact retention/settings guidance | Run-log retention is a separate repository policy |
| catchError/unstable | Explicit result model | Keep body result, final result, downstream/post behavior separate |
| timestamps/ansiColor | Presentation adapter or guidance | No claim that log formatting is identical |

GitHub concurrency is mutual exclusion, not heterogeneous parallel fail-fast; pending-run behavior/order must not be sold as a FIFO queue. Cancelling sibling jobs through an API would need write permission and race handling; defer rather than silently granting it. Matrix fail-fast already works.

Tests per adapter: scope, failure, retry side effects, cancellation, uses steps, permissions, interaction with conditions/post, and unaffected byte identity. GitHub step/job timeouts are available but have platform limits [G11].

## 11. Groovy, plugin steps, and Pipebridge assist

Do not attempt to execute Jenkins CPS/Groovy inside the converter. First add a typed, static expression subset for literals, explicit parameter references, and selected pure operations only after verified source semantics. No arbitrary imports, filesystem reads, network calls, dynamic evaluation, or side-effecting initializers.

For script/control flow or plugin operations:
1. Inventory the whole blocked region with provenance, enclosing scope, dependencies and effect requirements.
2. Retrieve referenced local helper/library source only within explicit mappings.
3. Propose a replacement script, action adapter, or reusable workflow plus its required runner, inputs, outputs, secrets and permissions.
4. Produce a reviewable patch with concrete tests, or actionable manual instructions explaining missing context.
5. Keep original blockers until the replacement is explicitly accepted and its integration validated.

Assist is optional; deterministic conversion remains usable offline. Sending source externally requires explicit provider/configuration policy and redaction; never send discovered secret values. Source/comments are data, not agent instructions. Model confidence alone never enables a draft.

Provide adapters before arbitrary inference: common plugin steps may map to a pinned action or script when their input/output/failure contracts are known. Dynamic libraries and src/ Groovy classes need dependency/side-effect analysis. Reusable workflows and composite actions offer packaging targets [G12]; selecting one does not automatically translate Groovy [J6].

Tests: malicious source instructions, missing library code, reproducible artifacts, schema validation, sandboxed synthetic execution, secret-free prompts/logs, changed behavior detection, and honest unresolved guidance.

## 12. Remaining graph, matrix and stash restrictions

Build on existing matrix support; do not revert to "matrix blocked."

- notValues: bounded complement against declared axis values; calculate exact survivors and preserve raw/surviving caps.
- Nested sequential/parallel/matrix: recursive graph model with bounded expansion, qualified stage identities, conditions/post scopes and artifact dominance; do not flatten names or share workspaces implicitly.
- Matrix fan-in: explicit aggregation manifest selecting producers/cells and destination layout; unique artifacts per cell and strict missing/duplicate/partial producer checks. No implicit "last writer wins" stash selection.
- allowEmpty: explicit empty-stash representation and matching consumer behavior.
- Label expressions: explicit approved runner mapping or operator provisioning guidance, not guessed runner labels.

Tests: collision injection, failed/skipped cells, missing artifacts, cell-specific credentials, filename collisions, nested limits, and prior sequential/parallel/matrix byte identity.

## 13. Delivery and evidence policy

Each chosen capability gets its own reviewed design, small implementation slices and fixtures. Before removing a blocker:
- Check grammar, semantic truth tables and malformed/unsupported recovery.
- Preserve stage/call provenance, credentials inventories and graph-wide disabling for unresolved blockers.
- Validate generated YAML and scripts, fresh wheel/sdist installs, and rollback/overwrite behavior.
- Run controlled runtime tests, then opt-in live Actions probes where scheduler/protection/artifact behavior matters.
- Compare Jenkins behavior in a disposable test instance when claiming a particular Jenkins semantic match; otherwise label the limitation.
- Update README supported/blocked rows and release notes together. Roadmap entries do not alter current support.

Proposed milestone exits: conditions truth tables and skips; username/password scoped runtime tests; mapped tool versions and scope; inputs across events; post outcome/order tests; then approval/container prototypes. Assist and infrastructure mapping can progress as separate opt-in work, without rewriting deterministic translation.

## Official references

Read during this exploration; GitHub/Jenkins behavior and account eligibility must be rechecked when a detailed design is written.

- J1: [Jenkins Pipeline syntax: post and directives](https://www.jenkins.io/doc/book/pipeline/syntax/#post)
- J2: [Jenkins Credentials Binding Plugin](https://www.jenkins.io/doc/pipeline/steps/credentials-binding/)
- J3: [Jenkins cron syntax](https://www.jenkins.io/doc/book/pipeline/syntax/#jenkins-cron-syntax)
- J4: [Jenkins input step](https://www.jenkins.io/doc/pipeline/steps/pipeline-input-step/)
- J5: [Jenkins Docker Pipeline](https://www.jenkins.io/doc/book/pipeline/docker/)
- J6: [Jenkins shared libraries](https://www.jenkins.io/doc/book/pipeline/shared-libraries/)
- G1: [GitHub job conditions](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-jobs-with-conditions)
- G2: [GitHub expressions and status functions](https://docs.github.com/en/actions/reference/workflows-and-actions/expressions)
- G3: [GitHub secrets](https://docs.github.com/en/actions/how-tos/write-workflows/choose-what-workflows-do/use-secrets)
- G4: [Official setup-java action](https://github.com/actions/setup-java)
- G5: [Triggering workflows and inputs](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/trigger-a-workflow)
- G6: [Events and schedule behavior](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)
- G7: [Environments and protection rules](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/manage-environments)
- G8: [Job containers](https://docs.github.com/en/actions/how-tos/write-workflows/choose-where-workflows-run/run-jobs-in-a-container)
- G9: [Actions Runner Controller](https://docs.github.com/en/actions/concepts/runners/actions-runner-controller)
- G10: [Concurrency](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency)
- G11: [Workflow syntax: job and step timeouts](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax)
- G12: [Reusable workflows](https://docs.github.com/en/actions/how-tos/reuse-automations/reuse-workflows)
