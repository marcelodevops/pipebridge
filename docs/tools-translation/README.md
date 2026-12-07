# Proposed tools fixtures and maps

Planning data only. These files are not executable examples or passing translator tests.
Current Pipebridge still blocks `tools` with `PB-TOOLS`; no `--tool-map` flag exists.
Nothing here runs Jenkins or installs a tool.

See [the design](../tools-translation-design.md) for the complete proposed schema,
acceptance criteria and enablement gates. [cases.json](cases.json) pairs each
Jenkinsfile with a map and its **future milestone 1** expectation. `candidate`
means eligible only after every implementation/runtime gate passes. The positive
credential case also requires the existing credential contract. Negative map
examples are deliberately JSON-parseable, including one duplicate-member file;
strict duplicate-member decoding must reject that file. `invalid-runner-ack.json`
is structurally valid but unacknowledged. `unavailable-version.json` has a valid
shape and makes no claim that a download exists. The fixture corpus is synthetic,
contains no real Jenkins installation inventory, and is kept outside active
translator fixtures to avoid changing their discovery or Agy's tests.

`jdk.json` is an illustrative operator choice of a historical exact release,
not a recommendation or a claim about current vendor support or availability.
Its alias `Corporate Java` intentionally contains no version. Map entries cannot
supply action YAML, commands, installer URLs, arbitrary environment, or secrets.
