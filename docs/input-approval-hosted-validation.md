# Hosted validation for Jenkins approval migration

Run these probes in a disposable GitHub repository with no deployment
credentials. Use an environment provisioned by the repository owner and
two distinct identities, a dispatcher and a required reviewer. Record the
environment's required reviewers, self-review setting, administrator bypass
setting, and selected deployment branches before each run.

Keep this fixture in documentation until the environment is configured.
The fixture tests GitHub's native job gate independently of Pipebridge's
offline inspector.

```yaml
name: Approval gate probe
on:
  workflow_dispatch:
permissions: {}
jobs:
  prepare:
    runs-on: ubuntu-latest
    steps:
      - run: echo prepare-marker
  gated:
    needs: prepare
    runs-on: ubuntu-latest
    environment: approval-probe
    steps:
      - run: echo gated-body-marker
  downstream:
    needs: gated
    runs-on: ubuntu-latest
    steps:
      - run: echo downstream-marker
```

## Run and record

| Run | Action | Required evidence |
| --- | --- | --- |
| Pending then approved | Dispatch from the allowed branch. Observe the pending deployment before the required reviewer approves it. | Prepare completes. Neither body marker appears before review. Both markers appear after approval, in dependency order. |
| Rejected | Dispatch a fresh run and have the required reviewer reject it. | The review is rejected. Neither gated nor downstream body marker appears. |
| Self-review | Have the dispatcher check whether they can approve their own pending deployment. | The dispatcher cannot approve while self-review prevention is active. Cancel the probe after recording the result. |
| Wrong branch | Dispatch the same fixture from a ref outside the allowlist. | The environment denies the gated job and neither body marker appears. |

Record the workflow commit, ref, environment settings, run URL, pending
deployment observation, review decision, and final job and step outcomes.
Check marker steps individually. A failed workflow conclusion alone does
not establish that a gated command stayed unexecuted.

A later probe must verify explicit artifact transfer across the boundary.
Live enforcement remains unverified until the runs above are recorded,
and Pipebridge conversion continues to emit disabled drafts under
`PB-INPUT`.

## Reference

- [Reviewing GitHub deployments](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/review-deployments)
