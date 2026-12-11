# Bounded Maven opt-in example

Run from the repository root:

    pipebridge convert examples/tools-maven-opt-in/Jenkinsfile --tool-map examples/tools-maven-opt-in/tools.json --enable-tools --enable-maven-tools --output examples/tools-maven-opt-in/migration --force

Review and commit the generated workflow and both scripts before running.
The example first installs and verifies exact Temurin 17, then downloads
and verifies the fixed Apache Maven 3.9.11 archive, and runs offline Maven
validate followed by a second consumer. The separate live workflow includes
an explicitly injected competing PATH entry as an expected-negative control.
This is not a shell sandbox or Maven dependency provenance verification.
Only sequential pipeline-level JDK/Maven pairs with literal shell/echo
consumers and no credential bindings or shared-library calls are supported.
Without both opt-in flags, PB-TOOLS remains a blocker.
