# Gradle exact distribution experiment

Not a converter adapter; Gradle declarations remain blocked.
Historical test release 8.14.3, binary-only ZIP, SHA-256 pin from
https://gradle.org/release-checksums/ (not a current production recommendation).
The fixed HTTPS endpoint may redirect over HTTPS, with a bounded redirect count;
no credentials or curl configuration are inherited. The archive is never
executed before checking its fixed digest. ZIP extraction rejects escaped paths,
links, duplicate members and excessive uncompressed size.

The version verifier uses a minimal subprocess environment, private Gradle user
home and verified Temurin 17. The positive consumer runs a real offline Gradle
task asserting exact Gradle and JVM identity and user-home selection.
The corruption and connection failure controls must fail before consumers.
No Gradle wrapper, plugin or dependency provenance assertion is made; this is
not a sandbox for arbitrary build scripts. Adoption requires strict mapping,
an explicit enablement gate and actual generated workflow evidence.
