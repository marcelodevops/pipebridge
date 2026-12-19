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

## Observed sandbox results

| Case | Observation | Evidence |
| --- | --- | --- |
| Unprotected control | Upload, restore, content verification, and downstream execution succeeded. | [Run](https://github.com/marcelodevops/pipebridge-approval-sandbox/actions/runs/49391311332) |
| Pending and approved | Prepare passed and the gated job waited. GitHub reported that the dispatcher could not approve. After approval by the separate reviewer, restore, content verification, and the downstream job passed. | [Run](https://github.com/marcelodevops/pipebridge-approval-sandbox/actions/runs/49447381627) |
| Rejected | GitHub recorded the rejection. The gated job had no executed steps and the downstream job was skipped. | [Run](https://github.com/marcelodevops/pipebridge-approval-sandbox/actions/runs/49464992848) |
| Disallowed branch | GitHub attributed the gated failure to the deployment branch restriction. The gated job executed no steps and downstream was skipped. | [Run](https://github.com/marcelodevops/pipebridge-approval-sandbox/actions/runs/49561418327) |
| Missing artifact | GitHub recorded approval. The restore step failed and both the gated body and downstream job were skipped. | [Run](https://github.com/marcelodevops/pipebridge-approval-sandbox/actions/runs/49628049633) |

These runs cover the native GitHub environment gate and the inert
artifact handoff. Administrator bypass and configuration drift remain
open verification items before runtime enablement.

### Bypass disabled

For [this sandbox run](https://github.com/marcelodevops/pipebridge-approval-sandbox/actions/runs/49674033030),
the environment API reported administrator bypass disabled. Prepare passed
and the gated job waited. GitHub reported that the dispatcher could not
approve, and the operator observed no bypass action in the run UI. The
review API recorded approval by the separate reviewer. Restore, content
verification, and the downstream job then passed. This verifies the
observed UI and job behavior. No bypass request was submitted.

### Protection rule changed during review

In the [timer drift run](https://github.com/marcelodevops/pipebridge-approval-sandbox/actions/runs/49835639538),
preflight and artifact upload passed. After the job reached the approval
gate, the operator added a one-minute wait timer. GitHub recorded approval
by the designated reviewer. The job's first step re-read the rules and
failed before artifact restore. The gated body and downstream job skipped.

The API returned the same environment update timestamp when the timer was
first added during probe preparation. The measured run compared the timer
rule directly. The operator removed the sandbox timer after the run.
This probe covers a timer change. Same-name replacement during the waiting
period and changes to other rules remain separate cases.

The [unchanged-settings control](https://github.com/marcelodevops/pipebridge-approval-sandbox/actions/runs/49836495307)
used the same workflow revision as the timer drift run, with the temporary
timer removed. GitHub recorded approval by the designated reviewer.
The recheck passed, followed by artifact restore, content verification,
and downstream execution.

The two runs demonstrate both outcomes for the timer check. A production
check still needs to cover the other reviewed protection rules and verify
approval evidence before user commands. Run-level review history needs
separate analysis before permitting reruns.

### Live approval record before artifact restore

The [live approval record probe](https://github.com/marcelodevops/pipebridge-approval-sandbox/actions/runs/49949612168)
ran on sandbox commit `fa1af79df2f69a1ca808d831b34d4815a6ebc3e9`.
Prepare passed and the gated job waited for review. On attempt 1, the
gated job used its Actions read token to query the review history for
its own repository and run. It required a single decision for environment
ID `30791246041`, with state `approved` and the designated reviewer
`pcode66` distinct from the dispatcher.

The review history returned that approval. The
[gated job](https://github.com/marcelodevops/pipebridge-approval-sandbox/actions/runs/49949612168/job/153958106000)
passed the protection recheck and approval verification in order, then
restored the artifact and verified its contents. The downstream job passed.

### Mismatched reviewer rejected before restore

In the [reviewer mismatch probe](https://github.com/marcelodevops/pipebridge-approval-sandbox/actions/runs/49961425929),
GitHub recorded approval by `pcode66` for environment ID `30791246041`.
The sandbox workflow deliberately expected reviewer ID `0`. Prepare and
the post-approval protection recheck passed. **Verify approval for this
run** failed, and GitHub reported artifact restore, the gated body, and
the downstream job as skipped.

### Missing approval record rejected before restore

The [missing-evidence probe](https://github.com/marcelodevops/pipebridge-approval-sandbox/actions/runs/50138542884)
ran the verifier in a disposable job with no attached GitHub environment
so GitHub would return genuine empty review history for that run. Prepare
and the sandbox environment settings check passed. The verification step
confirmed the empty API response and exited with status 1. Artifact restore,
the gated body, and the downstream job were skipped.

### Rerun rejected before restore

The [second attempt of the matching-approval probe](https://github.com/marcelodevops/pipebridge-approval-sandbox/actions/runs/49949612168/attempts/2)
passed preparation and waited for a fresh GitHub environment approval.
After review, the protection recheck passed and the verification step
failed at the first-attempt guard, before querying review history.
GitHub skipped artifact restore, the gated body, and the downstream job.

Hosted coverage includes a matching first-attempt approval, a mismatched
reviewer, empty review history, and rejection of an approved rerun.
The full production protection recheck remains open. Pipebridge
continues to emit disabled drafts under `PB-INPUT`.

### Full protection recheck with unchanged settings

The [unchanged-settings control](https://github.com/marcelodevops/pipebridge-approval-sandbox/actions/runs/50191026404)
ran sandbox commit `26915666fe729b1894fcd4a76d0f85e306606dd8`.
Before and after approval, the probe checked the environment ID, exact
reviewer identities, self-review prevention, disabled administrator
bypass, the expected protection rule types, and the sole deployment
branch policy for `main`. Both checks passed. The gated job then verified
the run's approval record before restoring the inert artifact. Content
verification passed and the downstream job ran successfully.

### Added deployment rule rejected after approval

The [deployment policy drift probe](https://github.com/marcelodevops/pipebridge-approval-sandbox/actions/runs/50192449120)
passed preflight with the sole `main` branch rule. While the gate waited,
a temporary rule for a nonexistent tag was added to the disposable
sandbox environment. GitHub released the job after approval, and the
expanded policy recheck failed. Approval-record verification, artifact
restore, the gated body, and the downstream job were all skipped.

The temporary rule was removed after the run.

### Same-name environment replacement rejected

The [identity control](https://github.com/marcelodevops/pipebridge-approval-sandbox/actions/runs/50197490715)
passed with the dedicated empty sandbox environment
`approval-identity-probe-150` pinned to ID `31228920686`. The operator
deleted and recreated that environment under the same name. GitHub
assigned ID `31229107894`.

The [replacement probe](https://github.com/marcelodevops/pipebridge-approval-sandbox/actions/runs/50197772203)
logged both IDs and failed the identity check. The inert body and
downstream job were skipped. This isolates ID matching against a live
replacement. The replacement happened between runs, outside a pending
approval window. Pipebridge drafts remain disabled under `PB-INPUT`.

### Environment replaced while approval was pending

In the [pending replacement probe](https://github.com/marcelodevops/pipebridge-approval-sandbox/actions/runs/50198972367),
preflight passed against environment ID `31229107894`, and GitHub held
the gated job for approval. The dedicated environment was deleted
while the job waited and recreated with the same name and reviewed
policy. GitHub assigned ID `31229851992`.

GitHub marked the gated job failed at the deployment gate and reported
a rejection or unsatisfied protection rules. The gated job recorded
no executed steps and downstream was skipped. This observation covers
GitHub's native gate during replacement. The preceding between-run
probe exercises the explicit identity check.

### Generated sandbox preview control

The standalone preview generator added in [PR #154](https://github.com/marcelodevops/pipebridge/pull/154)
produced the workflow used in [sandbox run 50395067825](https://github.com/marcelodevops/pipebridge-approval-sandbox/actions/runs/50395067825).
Preflight passed and the gated job waited for approval. After approval,
the policy recheck and review-history verification passed before artifact
restore. The content check, gated body, and downstream job succeeded.

The [generated preview rerun](https://github.com/marcelodevops/pipebridge-approval-sandbox/actions/runs/50395067825/attempts/2)
passed preparation and waited for fresh approval. After approval, the
policy recheck passed and approval verification failed at the
first-attempt guard. GitHub skipped artifact restore, the gated body,
and downstream execution.

Normal migration drafts remain disabled under `PB-INPUT`.

### Generated preview rejected at the native gate

In [sandbox run 50435019477](https://github.com/marcelodevops/pipebridge-approval-sandbox/actions/runs/50435019477),
preparation passed and GitHub recorded a rejection by the designated
reviewer. The gated job failed with no executed steps. The downstream
job was skipped. This verifies the native rejection path for the
generated preview.

### Generated preview rejected a deployment policy change

In [sandbox run 50436089591](https://github.com/marcelodevops/pipebridge-approval-sandbox/actions/runs/50436089591),
preflight passed with the sole `main` branch rule. A temporary tag rule
was added while approval was pending. After GitHub released the job,
the generated workflow failed the policy recheck. Review-history
verification, artifact restore, the gated body, and downstream were
skipped. The temporary rule was removed and the main-only policy was
verified after the run.

### Generated verifier rejected empty review history

The [empty-history probe](https://github.com/marcelodevops/pipebridge-approval-sandbox/actions/runs/50438736336)
used the generated verifier in a disposable job without an attached
environment. Preparation and the environment policy check passed.
GitHub's review-history API returned zero records. Approval verification
failed, and artifact restore, the body, and the downstream job were skipped.

### Generated verifier rejected a mismatched reviewer

In the [mismatched-reviewer probe](https://github.com/marcelodevops/pipebridge-approval-sandbox/actions/runs/50438808005),
GitHub recorded approval by the designated environment reviewer. The
sandbox variant deliberately expected reviewer ID `0`. The policy
recheck passed, the approval verifier failed, and artifact restore,
the gated body, and downstream execution were skipped.

### Source-bound preview completed end to end

[Sandbox run 50539398425](https://github.com/marcelodevops/pipebridge-approval-sandbox/actions/runs/50539398425)
used the output of Pipebridge's reviewed-mapping preview command from
[PR #163](https://github.com/marcelodevops/pipebridge/pull/163).
Preflight passed and GitHub recorded approval from the designated
reviewer for the expected environment. The gated job passed the policy
recheck and approval verification before restoring the inert artifact.
Artifact content verification and the downstream job both passed.

This completes the hosted validation milestone for the source-bound
sandbox preview. Normal migrations retain the `PB-INPUT` blocker.
Production approval execution remains a separate enablement decision.
