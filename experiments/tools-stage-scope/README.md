# Scoped shell launcher prototype

Not used by the converter. This isolates the four tool-related values altered
by the reviewed Temurin 17/21 setup paths: JAVA_HOME, PATH, JAVA_HOME_17_X64,
JAVA_HOME_21_X64. The snapshot records absent versus empty separately and
never enumerates unrelated environment values. It is exclusive-create,
owner-only, bounded, and rejected if missing, malformed or insecure.

The selected mode activates a mapped JDK in a child environment, verifies it
with the existing strict verifier before executing the shell script, removes
launcher control variables, and preserves other consumer environment values.
The verifier gets only the tool variables and its own inputs, not synthetic
credential variables. Baseline mode restores the tool values inside the child,
without pretending to undo the setup action's job-level exports. Both modes
execute Bash with explicit argv, preserve working directory, and propagate the
actual shell exit status. This is not a sandbox for untrusted shell source.

The branch-scoped hosted workflow exercises stage-only and inherited JDK17 /
JDK21 override scenarios, workspace continuity, auxiliary value restoration,
synthetic step-scoped credential visibility, unavailable installation and
deliberately mismatched exact version. The two negative jobs must fail before
consumers; overall red is intentional.

Remaining enablement work: integrate with converter-owned emitted scripts,
resolve exact scope ownership, review generated command and credential handling,
define PATH mutation behavior (the current prototype restores captured PATH),
handle multiple overrides and job-wide uses/post behavior explicitly, and
validate real generated outputs. Unsupported cases remain blocked.
