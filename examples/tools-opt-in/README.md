# Slice 6 generated opt-in probe

`scripts/generate-tools-opt-in-probe.py` invokes the actual convert CLI with
`--enable-tools` and emits these artifacts. The branch-scoped live workflow
copies each generated job structurally unchanged, names the jobs independently,
and adds a push trigger for the review branch. No guard removal, adapter step
injection, or change to signature verification occurs after conversion.

Expected outcomes: JDK 21 postlude and JDK 17 jobs succeed, unavailable exact
version fails setup and skips the verifier and consumers. The overall workflow
is therefore intentionally red. Inspect actual steps and the failure log.
Previous Slice 5 positive and fault-injection probes remain intact.
