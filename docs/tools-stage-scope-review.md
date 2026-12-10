# Stage-level JDK scope: runtime research

Status: research only; stage tools and version overrides remain blocked.

PR #77 established pipeline inheritance across jobs and cells. A stage
override is different: Jenkins restores the enclosing tool environment on
scope exit, whereas the pinned setup-java action normally modifies job-wide
JAVA_HOME and PATH. Re-running the pipeline setup after a stage is not a safe
restoration strategy: it appends PATH entries and changes auxiliary exports.

## Candidate evaluation

At the reviewed immutable setup-java pin, set-default:false avoids
setJavaDefault (JAVA_HOME and PATH) but still invokes setJavaEnvironment,
which sets outputs and exports JAVA_HOME_<major>_X64 for the entire job.
See [base-installer source](https://github.com/actions/setup-java/blob/dd06d9cba3e5552c54d9f8ea23572deb30010f7c/src/distributions/base-installer.ts).
The action also creates isolated Maven files. Neither fact is equivalent to
a scoped Jenkins tool. An empty environment value is not the same as an
absent variable; GITHUB_ENV is not a general undo mechanism.

The disposable workflow probes installation without changing the default,
step-local JAVA_HOME/PATH activation, exact verifier checks, workspace
continuity, restoration of a pipeline JDK 17 after a stage JDK 21, and
the auxiliary export. A separate expected-red unavailable override must
stop before any stage consumers.

The research also tests explicit child-process environment restoration of
the captured baseline, including absent values. This is not a production
adapter: it does not restore the actual runner job environment and cannot
automatically scope arbitrary uses steps or post steps.

## Proposed bounded implementation after evidence

- Begin with single-job sequential, shell-only consumers, including expanded
  shell helpers when their environment handling is independently verified.
- Preserve workspace continuity; do not split a sequential stage into a
  separate job just to hide the environment.
- Use exact local tool maps, distinct setup IDs and isolated settings paths.
  Keep strict signature and exact runtime checks.
- Evaluate a code-owned process launcher that restores captured values and
  removes absent auxiliary variables, then activates the requested JDK in
  each affected child process. Scope the launcher deliberately, not by
  rewriting user shell source or broadly suppressing errors.
- Keep unsupported action consumers, stage tools/when, parallel/matrix
  stage tools, non-JDK types and unverified restoration blocked.
- Require actual generated positive and expected-negative workflows before
  clearing any stage PB-TOOLS blocker. Do not claim full Jenkins equivalence.
