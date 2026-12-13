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

## Acceptance before runtime enablement

| Case | Required observation |
| --- | --- |
| Inventory only | `PB-INPUT` remains and every draft job stays disabled. |
| Missing or unprotected environment | Verification rejects the mapping and the protected body stays disabled. |
| Approval pending | A disposable workflow shows the protected job waiting and no body or downstream consumer has started. |
| Approved by an authorized reviewer | The body starts after approval and restores only declared inputs. |
| Rejected, cancelled, or unauthorized | The protected body and its downstream consumers do not execute. |
| Configuration changed after verification | The operator can identify stale evidence and the design defines how execution remains gated. |

Use an isolated repository and inert steps for the approval probes. Record
the exact commit, environment policy, and observed job outcomes before
considering a runtime opt-in.

## References

- [Jenkins Declarative Pipeline syntax](https://www.jenkins.io/doc/book/pipeline/syntax/#input)
- [GitHub Actions environments](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/manage-environments)
