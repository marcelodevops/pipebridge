# Bounded Gradle opt-in example

    pipebridge convert examples/tools-gradle-opt-in/Jenkinsfile --tool-map examples/tools-gradle-opt-in/tools.json --enable-tools --enable-gradle-tools --output examples/tools-gradle-opt-in/migration --force

Review and commit the workflow and both scripts before execution. The
generated installer uses a fixed Gradle 8.14.3 ZIP, a reviewed SHA-256 pin,
a private Gradle user home and exact executable/JDK-home checks.
The positive run executes an offline Gradle task asserting exact Gradle,
Java runtime and user-home identity, followed by a second consumer.
A separate live negative control injects a competing Gradle into PATH.
This does not translate wrapper configuration, prove plugin/dependency
provenance, or sandbox arbitrary shell/build code. Stage, graph,
credential and shared-library scopes remain unsupported.
