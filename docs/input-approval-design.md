# Declarative input approval migration

## First deliverable

Pipebridge reports review-only inventory for a top-level sequential stage with one
Declarative `input` directive and a literal message. Accept literal
optional `id` and `ok` as source metadata. Identify the stage by source
span, since stage names can repeat. Reports should identify the stage,
directive location, and whether it fits the approval-only subset. Keep
the message and button label out of the default reports and generated YAML.

Keep `PB-INPUT` and literal `if: false` on every draft job. Classify
duplicate directives, dynamic arguments, submitted parameters,
`submitter`, and `submitterParameter` as outside this initial subset.
Skip their bodies without interpreting arbitrary Groovy. Step-level
`input`, approvals inside graph stages, and combinations with `when`
require separate ordering and workspace review.

## Target approval boundary

Jenkins stage input occurs before the stage body and can have ordering
interactions with `when`. An eventual GitHub mapping would split the
workflow at the approval, with the protected stage job depending on the
preceding job. Every protected consumer must depend on the gated job.
Carry required files through an explicit workspace contract, and scope any
mapped environment secrets to the protected job.

A workflow environment reference alone is insufficient evidence. GitHub
can create a missing environment when a workflow first references it, and
the new environment generally has no protection rules. Keep the workflow
disabled while establishing an explicit repository and environment mapping
and verifying required reviewers, self-review and bypass settings, and the
deployment ref policy. Verify that the repository plan supports the
selected protection rules. Treat a missing environment, a permission error,
or incomplete evidence as an unresolved gate. Configuration observed at
conversion time is a snapshot. Review drift and privileges before designing
an executable opt-in.

Conversion and inventory can run offline. A future verification command
may read a named target repository using explicit authorization. Provisioning
environments, changing reviewers, or granting bypass permissions are
separate operator actions.

## Inspect a saved reviewer policy

For a GitHub.com repository, save the read-only environment response
and inspect it locally. Substitute your repository and environment name.
URL-encode the environment name in the API path when required.

```sh
gh api repos/OWNER/REPO/environments/production > environment.json
pipebridge inspect-approval-environment environment.json \
  --repository OWNER/REPO --environment production
```

Exit 0 means the snapshot names the expected target and contains required
reviewers with self-review prevention. Exit 2 means that evidence is
missing or inconsistent. Invalid JSON, duplicate object members, or usage errors return exit 1.
The command makes no requests and emits no reviewer names. It does not
authenticate the snapshot, establish current reviewer authorization, or
check runtime enforcement. The reviewer-only invocation leaves
administrator bypass and ref policy unchecked. It never
enables conversion or clears `PB-INPUT`.

### Compare the expected reviewer list

Repeat `--reviewer User:ID` or `--reviewer Team:ID` for every intended
reviewer. The comparison is order independent and distinguishes user
IDs from team IDs. A missing, extra, or duplicate saved reviewer leaves
the match unconfirmed. Without the option, the command checks the presence
of the reviewer rule. A match establishes the saved identities only.
Current repository access and team membership require separate review.

### Inspect an explicit deployment branch

For an environment configured to allow one literal branch, save the
deployment policy response from the same repository and environment and
pass both optional arguments.

```sh
gh api repos/OWNER/REPO/environments/production/deployment-branch-policies > branches.json
pipebridge inspect-approval-environment environment.json \
  --repository OWNER/REPO --environment production \
  --branch main --branch-policies branches.json
```

Exit 0 additionally requires one complete policy of type `branch` with
the exact name supplied. Additional policies, tags, patterns, missing
policy types, and incomplete results leave branch evidence unconfirmed.
The branch policy response does not identify its environment, so pair
the two snapshots from the same target. The check does not verify that
the intended workflow runs on that ref or that the saved policy is current.

The report includes SHA-256 digests of the exact saved snapshot bytes it
inspected. This lets a reviewer compare the report with archived inputs,
including reports with policy blockers. A digest does not verify who
captured the snapshot or whether it is current.

### Identify the source approval

Add `--jenkinsfile Jenkinsfile --input-line 12` to select a single
`input` directive by the line reported in the approval inventory.
The report includes the stage, directive position, and analyzed source
SHA-256. A missing or ambiguous match or an unsupported directive exits 2.
This identifies the source gate for review. Other Jenkinsfile constructs
and the suitability of the target mapping still require separate review.

The [complete offline example](../examples/approval-evidence/README.md)
exercises reviewer matching, branch matching, and source selection together.

Use `--require-no-admin-bypass` to require the saved environment
response to contain `"can_admins_bypass": false`. An enabled, absent, or
malformed setting leaves this check unconfirmed and returns exit 2.
This is a snapshot check. Live enforcement and configuration changes
after capture require separate verification.

## Acceptance before runtime enablement

| Case | Required observation |
| --- | --- |
| Inventory only | `PB-INPUT` remains and every draft job stays disabled. |
| Missing or unprotected environment | Verification rejects the mapping and the protected body stays disabled. |
| Approval pending | A disposable workflow shows the protected job waiting and no body or downstream consumer has started. |
| Approved by an authorized reviewer | The body starts after approval and restores only declared inputs. |
| Rejected, cancelled, or unauthorized | The protected body and its downstream consumers do not execute. |
| Configuration changed after verification | The operator can identify stale evidence and the design defines how execution remains gated. |

See the [hosted validation runbook](input-approval-hosted-validation.md) for
the inert fixture and evidence to capture.

Use an isolated repository and inert steps for the approval probes. Record
the exact commit, environment policy, and observed job outcomes before
considering a runtime opt-in.

## References

- [Jenkins Declarative Pipeline syntax](https://www.jenkins.io/doc/book/pipeline/syntax/#input)
- [GitHub Actions environments](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/manage-environments)

## Protection drift experiment

Use `--environment-id ID` to compare a snapshot with the numeric ID of
the environment you reviewed. A same-name replacement, missing ID, or
malformed ID leaves the identity unconfirmed and returns exit 2.


GitHub can create an environment when a workflow references a missing
name. That makes a same-name replacement an important test case. The
[environment documentation](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/manage-environments)
describes this behavior.

Prototype a read-only preflight before the gated job. Compare the live
environment ID, reviewers, self-review policy, administrator bypass
setting, and branch policy against the reviewed configuration. Stop if
a check fails or the API is unavailable. Repeat the checks in the gated
job before checkout, artifact restore, or user commands. Require an
approval in GitHub's review history for that run and environment ID
from the expected reviewer. Keep the first prototype free of deployment
credentials.

The [review history API](https://docs.github.com/en/rest/actions/workflow-runs#get-the-review-history-for-a-workflow-run)
is scoped to the run. The observed sandbox response included the
environment ID, reviewer, and decision, with no attempt identifier.
Limit the prototype to first attempts until approval can be bound to
a rerun. A preflight alone leaves a window for changes before job start.
The second check reduces that window and provides evidence before the
body runs. Test the remaining race before claiming runtime protection.

In the sandbox, exercise a changed rule and a replacement environment
using a separate disposable environment. Capture the preflight result,
whether the gated job started, and whether any restore or body step ran.
Include an unchanged control that reaches approval and runs the body.

The offline inspector accepts a saved review history through
`--review-history` with `--environment-id`, `--dispatcher-id`,
`--run-attempt`, and explicit `--reviewer User:ID` entries. It expects
one approval for that environment from a listed user other than the
dispatcher. Only attempt 1 is supported. The review history response
does not carry its run or attempt, so the caller must retrieve it for
the exact run being reviewed. This offline comparison leaves workflow
enablement disabled.

## Generated workflow integration

The [hosted validation runbook](input-approval-hosted-validation.md)
records the sandbox evidence for the native gate, first-attempt review
matching, policy drift, and environment identity. Use that evidence to
build a generated sandbox preview before reviewing a runtime opt-in.

1. Bind one supported source input directive and its source digest to an
   explicitly reviewed target repository, numeric environment ID, reviewer
   IDs, and exact protection policy. Keep the preview disabled if the
   mapping is missing, ambiguous, or unsupported.
2. In the sandbox preview, run a read-only preflight before the protected
   job. Match the environment identity and complete reviewed rule set,
   including the exact branch or tag policy. Treat API errors, malformed
   responses, incomplete listings, and unknown rules as verification
   failures. Use GitHub's native environment for the human gate.
3. Repeat the policy check in the protected job before checkout, artifact
   restore, or user commands. Verify review history for the current run
   on attempt one. Require a single matching approval by an allowed
   reviewer distinct from the dispatcher. Require successful verification
   and artifact restore before executing the body or downstream consumers.

Use inert inputs and the sandbox's Actions read token for the preview.
Keep credentials out of the fixture and scope artifacts to the run attempt.
A policy check observes a snapshot. It cannot guarantee the policy stays
fixed between verification and the body.

Before opt-in review, test the actual generated workflow in the sandbox.
Assert the gate, verification, restore, and downstream ordering in
emitter tests. Hosted checks should cover an unchanged control, policy
drift, missing or mismatched review evidence, and reruns. Verify the job
and step outcomes individually. Keep the normal migration output disabled
under `PB-INPUT` while the generated preview is being validated.

## Runtime opt-in review

The standalone sandbox preview has hosted evidence for the approved
first attempt, native rejection, rerun rejection, a changed deployment
rule, and empty or mismatched review history. The preview uses hard-coded
sandbox settings and an inert artifact. The migration emitter still
needs source-to-target binding and tests against its actual output.

Keep runtime approval disabled under `PB-INPUT`. The first implementation
slice adds a validated mapping consumed by a disabled preview. Bind the
mapping to the Jenkinsfile digest and the selected input directive. Require
an exact target repository, environment name and numeric ID, user reviewer
IDs, and deployment ref policy. Reject ambiguous source selection and
unsupported policies. Test stale digests, invalid mappings, and the
default conversion path before adding runnable preview output.

Validate the next runnable preview using the actual migration emitter
in the disposable repository. Confirm that a failed policy or review
check skips artifact restore, source commands, and all dependent jobs.
Keep the first candidate limited to first attempts and credential-free
workflows with a single supported approval. A separate enablement review
must consider which credentials GitHub makes available as the gated job
starts and the residual window between a successful policy check and
execution. Passing the sandbox cases supports that review.

Use `inspect-approval-environment --emit-disabled-preview --source-sha256 DIGEST`
with the reviewed Jenkinsfile and input line, environment ID, explicit
user reviewers, branch policy snapshot, and `--require-no-admin-bypass`.
On a match, the command emits the normal disabled migration workflow
with the reviewed mapping and snapshot digests in a YAML comment.
Here exit 0 means the offline mapping matched and the preview was emitted.
It carries no GitHub environment binding and every job stays disabled.

### Single-stage runtime opt-in

Use `--emit-approval-workflow` in place of `--emit-disabled-preview`
with the same reviewed digest, input line, and saved policy evidence.
This emits a manual workflow for the reviewed repository and `main`.
The accepted subset is one `agent any` pipeline with one stage,
one parameterless input directive, and literal echo steps. Use a
dedicated environment with no deployment credentials. The generated
workflow uses an Actions read token for policy and review queries.

Preflight must pass before the native environment gate. After approval
the job checks the policy again and verifies the first-attempt review
record before running the migrated steps. This subset has no artifact
handoff or dependent stages. The policy recheck observes a point in time.
Ordinary conversion keeps `PB-INPUT` and emits disabled drafts.
