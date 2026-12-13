# Declarative post migration
By default, Pipebridge inventories Declarative post actions and blocks execution
with `PB-POST`. Bounded stage and pipeline post can be enabled separately.
The supported scopes and workspace contracts are described below.

## Source and target constraints

[Jenkins Declarative Pipeline syntax](https://www.jenkins.io/doc/book/pipeline/syntax/#post)
defines stage and pipeline post separately. Condition evaluation follows
Jenkins' prescribed condition ordering, not the source declaration order.
The supported order is always, failure, success, unsuccessful, cleanup.
Cleanup runs after the other conditions have been evaluated. Historical
conditions and unstable or aborted outcomes remain outside the executable
contract. Within the supported success and failure outcomes, unsuccessful
runs when the current result is failure, including a failure in an earlier
post condition.

[GitHub Actions status checks](https://docs.github.com/en/actions/reference/workflows-and-actions/expressions#status-check-functions)
operate in a different execution model: failure() sees previous job steps,
and success() is the default unless a status function is present. always()
also includes cancellation; it does not guarantee execution after worker
loss. Never simply substitute status functions for stage-local results.

## Inventory contract

Direct pipeline and directly encountered top-level stage post sections:
always, failure, success, unsuccessful and cleanup, each at most once; one or more
literal sh/echo arguments, with statement separators, at most 32 steps
and 16 KiB UTF-8 per literal. Parenthesized and bare literal forms are
recognized. Reject interpolation, GitHub expression-shaped text, NUL,
unknown steps, nested closures, duplicate conditions and malformed sections
atomically. Duplicate direct pipeline sections invalidate both. The report
retains source order, condition/step kinds and line/column provenance;
it discards all command text. This is shape inventory only and does not
claim the commands are safe or executable.

The parser's existing diagnostic-only traversal intentionally does not mine
already-blocked, parallel/matrix or opaque nested scopes for post bodies.
Inventory is consequently partial where earlier blockers exist; PB-POST
findings remain authoritative. To preserve the existing report schema for
complex blocked pipelines, the new JSON/Markdown inventory is exposed only
when PB-POST is the sole blocker family. Other findings still appear normally. A directly encountered stage section is
identified by the stage's source span, not a potentially duplicate name.
No workflow or runtime behavior changes.

## Implementation history

1. Inventory and source provenance (PR #99).
2. Model the stage outcome record for a single sequential hosted job (this slice):
   entered, body result, per-condition state, post result, final stage
   result. Explicitly distinguish not-entered from failed. Evaluate the
   four conditions in source-language order, with post failures contributing
   to later effective status. Jenkins recomputes its logical result before
   each condition using the stage error and retains the first failure in
   [ModelInterpreter](https://github.com/jenkinsci/pipeline-model-definition-plugin/blob/master/pipeline-model-definition/src/main/resources/org/jenkinsci/plugins/pipeline/modeldefinition/ModelInterpreter.groovy).
   The bounded evaluator receives step results through a callback and exposes
   a stage outcome to the future workflow integration. Validate generated
   jobs with runtime fixtures before enabling conversion. Within a condition, stop remaining
   commands on the first failure while still considering later conditions.
   A failed body or post must keep the overall job failed and stop subsequent
   ordinary stages. Do not use continue-on-error to erase a failure.
3. First executable opt-in limited to standalone sequential stages, literal
   shell/echo, no when/graph/credentials/tools/parameters/helpers or mutable
   environment composition. Stage status records must be isolated, and
   conditions must not trigger for a stage never entered. Build tests for
   success, body failure, post failure, skip, fixed condition order and cleanup
   propagation. Runtime acceptance uses exact CLI-generated workflows and
   positive/expected-red step evidence.
4. Pipeline-level post and graph finalizers need complete dependency and
   workspace contracts. Don't infer workspace availability in a new job.
   Cancellation and hard runner termination remain outside the executable
   contract.

## Sequential stage opt-in

Pass `--enable-stage-post` to analyze or convert a standalone sequential
`agent any` pipeline with literal shell and echo steps. Run conditions in
the declared Jenkins precedence using GitHub step outcomes. A condition
only runs for a stage whose body entered. Steps within a selected condition
run until the first failure. Later conditions see failures from the current
stage body and earlier conditions. GitHub preserves the failed job result
and skips downstream stage bodies. Cleanup is eligible after success or
failure while the run is active.

A supported stage `when` runs before the body. If it evaluates false,
the body and its stage post conditions are skipped. If the evaluator
fails, stage post stays skipped and the evaluator failure contributes
to the pipeline result.

Literal pipeline environment values are available throughout the job.
Stage environment values apply to the stage body and stage post, and
can override pipeline values there. Evaluation of `when` and pipeline
post both use the pipeline scope.

Cancellation semantics and composition with parameters, tools, credentials,
and libraries are outside this stage opt-in.
The disabled draft is preserved for those shapes.

## Sequential pipeline opt-in

Pass `--enable-pipeline-post` for the same standalone sequential hosted
runner contract. Supply both post flags if the Jenkinsfile uses both scopes.
Pipeline post steps run at the end of the same job and use its workspace.
A successful implicit checkout is required. Conditions are evaluated in
Jenkins order against the accumulated job result, including failures in
stage post or earlier pipeline post steps. Cleanup can run after failure and
the failure remains visible in the job result.

Checkout failure handling and cancellation parity remain outside the
sequential contract.

## Stage post in graph workflows

With `--enable-stage-post` and a version 1 workspace contract, top-level
sequential stages, individual parallel branches, and inner stages of a
matrix with fail-fast disabled can run stage post in the same job as their
body. Matrix axes remain available to each cell's post steps. A failed
stage post keeps that job failed and skips dependent jobs. To add pipeline
post, supply both opt-ins and a version 2 workspace contract. Post on the
enclosing parallel or matrix stage remains blocked.

See the [matrix post example](../examples/parallel-matrix/README.md#matrix-stage-post-and-pipeline-post)
for a Jenkinsfile, a workspace contract, and a conversion command.

## Graph finalizer outcome contract

A graph finalizer must explicitly depend on every executable job so its
dependency context contains the complete set of outcomes. Exact job IDs
are part of the contract. All-success produces success, while a failure
takes precedence over success and downstream skips. A skip must follow
a failed or skipped direct prerequisite. Cancellation, unknown results,
incomplete snapshots, and outcomes inconsistent with job dependencies
are ineligible. Supported `when` conditions on executable stages gate
steps inside the job. A false condition can skip stage steps while the
job remains successful. A job containing a conditional stage cannot
supply a required finalizer input.

Graph workflow emission requires a workspace contract. The finalizer
preserves the original failed workflow conclusion after successful cleanup.

### Finalizer workspace contract version 2

Version 2 extends the existing workspace contract with a required
`finalizer_inputs` list. Each entry gives an exact `producer_job`,
a literal workspace-relative `source` file, and a single `destination`
filename under `.pipebridge-finalizer/` in the finalizer. The list is
bounded to 16 entries and destinations must be unique. An empty list
explicitly declares that cleanup needs no files from earlier jobs.

The validator checks producer IDs against the planned sequential jobs and
parallel branches.
Pass `--enable-pipeline-post` with a version 2 workspace contract to emit
a graph finalizer for hosted workflows containing parallel or matrix stages,
with literal shell and echo steps. Matrix stages require fail-fast to be
disabled. The finalizer uses the aggregate matrix job result, and artifact
inputs may come from sequential jobs or parallel branches. Each successful producer stages and uploads
its declared files with a one-day GitHub artifact retention period.
Finalizer cleanup affects the local copy. The finalizer has its own workspace without a checkout
and restores the declared filenames before running any post commands.
Post commands receive literal pipeline environment values. Stage and
matrix environments stay in their own jobs. Finalizer artifact and
outcome helpers run outside the post command environment.
If any required artifact is missing, the finalizer fails and skips every
post command, including cleanup. Artifact names include the run attempt,
so rerun all jobs to recreate the handoff. A failed branch skips dependent
jobs, but the finalizer can still run failure and cleanup actions if every
declared input is available.

### Finalizer file staging

The file staging helper accepts one workspace-relative source and one
destination filename inside a pre-existing staging directory. It opens
each source directory without following symlinks, requires a regular
file with one link, and enforces a 16 MiB limit while copying. It publishes
the completed bytes with restrictive permissions and fails if the
destination already exists. The runner applies this boundary before upload and after download.
