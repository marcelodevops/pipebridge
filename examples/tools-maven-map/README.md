# Static Maven mapping example

From the repository root, run:

    pipebridge analyze examples/tools-maven-map/Jenkinsfile --tool-map examples/tools-maven-map/tools.json --format json

A matched Maven entry records the requested version, exact alias, map pointer
and code-owned reviewed Apache SHA-512 pin in the report. Exit 2 and PB-TOOLS
are expected: the converter does not yet emit Maven installation code, even
with --enable-tools. The existing schema v1 JDK entry shape is unchanged;
Maven uses its own strict entry shape. The legacy runner acknowledgement is
retained for schema compatibility, not proof that Maven uses a setup action.
No custom URLs, digests, credentials, scripts or unreviewed versions are
accepted. 3.9.11 is the historical version validated in our runtime experiment,
not a production version recommendation.
