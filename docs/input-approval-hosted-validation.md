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
      - run: printf '%s\n' 'approval-probe' > approval-probe.txt
      - name: Upload inert file
        uses: actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02
        with:
          name: approval-probe-${{ github.run_attempt }}
          path: approval-probe.txt
          retention-days: 1
          if-no-files-found: error
  gated:
    needs: prepare
    runs-on: ubuntu-latest
    environment: approval-probe
    steps:
      - name: Restore inert file
        uses: actions/download-artifact@d3f86a106a0bac45b974a628896c90dbdf5c8093
        with:
          name: approval-probe-${{ github.run_attempt }}
          path: restored
      - name: Verify contents and run gated body
        run: |
          test "$(cat restored/approval-probe.txt)" = approval-probe
          echo gated-body-marker
  downstream:
    needs: gated
    runs-on: ubuntu-latest
    steps:
      - run: echo downstream-marker
```

## Run and record

| Run | Action | Required evidence |
| --- | --- | --- |
| Pending then approved | Dispatch from the allowed branch. Observe the pending deployment before the required reviewer approves it. | Prepare completes. The restore step has not started and neither body marker appears before review. After approval, the restore and content check pass before the downstream marker. |
| Rejected | Dispatch a fresh run and have the required reviewer reject it. | The review is rejected. Neither gated nor downstream body marker appears. |
| Self-review | Have the dispatcher check whether they can approve their own pending deployment. | The dispatcher cannot approve while self-review prevention is active. Cancel the probe after recording the result. |
| Wrong branch | Dispatch the same fixture from a ref outside the allowlist. | The environment denies the gated job and neither body marker appears. |

Record the workflow commit, ref, environment settings, run URL, pending
deployment observation, review decision, and final job and step outcomes.
Check marker steps individually. A failed workflow conclusion alone does
not establish that a gated command stayed unexecuted.

To test a missing handoff, run a disposable fixture variant that omits the
upload step. Approve the pending deployment and verify that the restore
fails and neither body marker appears. Record that separately from a
rejection, where the restore step never starts. Artifact names are scoped
to the run attempt, so rerun all jobs to recreate the handoff.
Live enforcement remains unverified until the runs above are recorded,
and Pipebridge conversion continues to emit disabled drafts under
`PB-INPUT`.

## Reference

- [Reviewing GitHub deployments](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/review-deployments)
