# Tools Slice 6 — bounded enablement review

Status: **review candidate; generated tools workflows remain disabled.**
The merged Slice 5 evidence is not permission to remove PB-TOOLS globally.

## Evidence accepted for review

PR [#74](https://github.com/marcelodevops/pipebridge/pull/74) merged at
`d2c1c02d6d8db02320c1440daa749295361a0411`. The tested candidate
`4dfd3d7bd8ca400847dc18a76225ca4c54da067c` passed:

- [CI](https://github.com/marcelodevops/pipebridge/actions/runs/48220768688):
  1,307 tests on each of Python 3.10 and 3.13, lint, package smoke, example.
- [Runtime run](https://github.com/marcelodevops/pipebridge/actions/runs/48220762351):
  Temurin 17.0.13+11 and 21.0.5+11 on hosted Linux x64, exact verifier
  before and after consumers, workspace continuity, isolated Maven settings
  and toolchains, shared-library helper and synthetic credential step scope.
- Expected-red jobs: unavailable catalog version, wrong disposable signing
  key (actual GPG failure), and network refusal (ECONNREFUSED).
  Each failed setup before verification or consumer execution.
  The [observer](https://github.com/marcelodevops/pipebridge/actions/runs/48220762351/job/148020194340)
  passed. The overall red is intentional; no failure suppression.

These are disposable copies of generated adapter steps, not proof that every
future generated workflow or Jenkins installation is equivalent. Synthetic
credential scope does not establish a real secret-service integration.

## Proposed first enablement contract

One explicit pipeline-level literal JDK mapping, exactly Temurin JDK 17 or
21 patch/build, hosted ubuntu-latest Linux x64, one sequential job, no
stage tools, overrides, parallel/matrix, labeled/self-hosted runner,
container, tools/when combination, or other tool type. Existing runner and
Maven acknowledgements remain mandatory. No alias guessing, install fallback,
or conversion-time probing. The action SHA and strict signature and runtime
verifier inputs stay fixed.

Prefer a separate deliberate opt-in (default disabled) for initial runnable
output. Clear only the identified pipeline tools blocker after complete
static eligibility and confirmation that the emitter can insert its verifier
script and steps before consumers. Unrelated blockers or deferred helper
emission must still disable the workflow. The report must distinguish adapter
evidence from per-conversion runtime verification (not performed).

## Review findings and safeguards

- The existing collision list protected PATH/JAVA_HOME but omitted input
  variables capable of affecting Java, Python, shell startup, Node, TLS,
  GPG and network setup. Extend the case-insensitive reservation policy
  for declarative and credential bindings before considering enablement.
  This is conservative, not a complete sandbox or proof that arbitrary
  trusted shell commands cannot modify their own runtime environment.
- Correct the report's Maven side-effect disclosure: the pinned action
  generated both Maven files below the unique runner-temp settings-path
  in the observed probes, leaving the default Maven files unchanged.
- Preserve blocked fixtures and their tests. Add runnable opt-in fixtures
  separately rather than mutating previous expected-red evidence.
- Verify actual generated opt-in artifacts on hosted Actions and enforce
  no consumer execution on setup/verification failure. Repeat full
  regression, no-tools byte compatibility, package and lint validation.
- Require explicit maintainer review of this bounded policy before
  clearing the product gate. No release or enablement in this review PR.

Later versions and runner images can change vendor availability; every
generated workflow must still fail closed at execution if the requested
exact tool cannot be installed and verified. No general Jenkins runtime
equivalence is asserted.
