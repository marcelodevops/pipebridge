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
