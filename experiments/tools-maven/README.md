# Maven distribution runtime experiment

This experiment is not connected to the converter. Maven declarations remain
blocked. It selects Apache Maven 3.9.11 as a fixed historical test version,
not a recommendation for production use. The binary tarball and SHA-512 pin
come from the Apache release archive:
https://archive.apache.org/dist/maven/maven-3/3.9.11/binaries/apache-maven-3.9.11-bin.tar.gz.sha512

The digest is reviewed and committed independently of the runtime download.
This checks byte integrity against the pin, not independent publisher identity
or signature verification. The installer checks the digest before unpacking,
rejects links, paths outside the expected root and duplicate files (repeated directory headers are idempotent), stages
the extraction in a private directory, and publishes PATH and MAVEN_HOME only
after exact version and executable/home checks succeed.

The hosted probe selects the existing exact Temurin 17 installation before
Maven. Positive consumers verify the installed Maven in later steps; the
corrupt control must fail at digest verification and skip both consumers.
No fallback to preinstalled Maven is allowed. Production integration still
requires a reviewed mapping schema, runtime isolation and reserved-environment
checks, download-failure evidence, credential/shared-library boundaries, and
explicit opt-in. No claim is made about Maven plugin or dependency provenance.

## Isolation and download failure follow-up
The fixed downloader uses a fresh temporary directory, disables curl config and
proxies, passes only PATH and LC_ALL to curl, bounds transfer time and size,
and publishes no partial archive on failure. The verifier starts Maven with a
minimal environment, private HOME, no Maven RC, and the selected JAVA_HOME.
This is deliberately only installer/verifier isolation, not a sandbox for user
builds or an assertion about Maven plugin credentials. The live positive probe
injects synthetic proxy and JVM-option values into setup steps and exercises an
offline Maven validate lifecycle in a later normal consumer. The connection
negative control injects a loopback connection override only in the experiment;
the actual downloader must fail and publish no archive. Both negative scenarios
must skip subsequent consumers.
