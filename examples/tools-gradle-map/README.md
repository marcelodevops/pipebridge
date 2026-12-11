# Static Gradle mapping

    pipebridge analyze examples/tools-gradle-map/Jenkinsfile --tool-map examples/tools-gradle-map/tools.json --format json

Exact Gradle 8.14.3 and its reviewed vendor SHA-256 pin are retained in
the report. Exit 2 and PB-TOOLS are expected: no Gradle setup script is
generated and existing opt-in flags cannot enable Gradle conversion.
The legacy runner acknowledgement is retained for schema compatibility.
Unknown fields, alternative versions, custom URLs and caller-provided
checksums are not accepted. This historical release is a runtime test
baseline, not a production recommendation.
