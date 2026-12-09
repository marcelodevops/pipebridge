# Generated pipeline JDK inheritance probe

This synthetic Jenkinsfile combines a sequential preparation job, parallel
fan-out, two matrix cells, and a dependent finish job. Every job must verify
the same exact Temurin JDK before its consumers. The marker created in the
preparation job must not leak into other workspaces; each matrix cell writes
its own marker and reads it in its later stage. The workspace contract
explicitly acknowledges isolation.

The branch-scoped live workflow uses generated job structures without editing
steps or removing guards. It also runs a separately generated unavailable
version matrix: both cells must fail at setup before any consumer. The overall
workflow is intentionally red; inspect positive jobs and negative step outcomes.

Regenerate the positive example:

```sh
pipebridge convert examples/tools-graph-live/Jenkinsfile \
  --tool-map docs/tools-translation/maps/jdk.json \
  --workspace-contract examples/tools-graph-live/workspace-contract.json \
  --enable-tools --output examples/tools-graph-live/migration --force
```

The negative uses docs/tools-translation/fixtures/negative/matrix-inheritance.Jenkinsfile,
docs/tools-translation/maps/unavailable-version.json and the corresponding
workspace contract and migration directory under unavailable/.
