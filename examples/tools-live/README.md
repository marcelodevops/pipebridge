# Slice 5 initial live probe (not an enablement)

Generated drafts use the existing positive postlude-helper and unavailable-version fixtures and maps under `docs/tools-translation`. Conversion returned 2 in both cases with PB-TOOLS and literal `if: false`. The checked-in drafts are unchanged.

The separate branch-scoped CI probe copies their steps, removes the job guard **only in the disposable probe**, disables checkout credential persistence, and adds timeout and positive assertions for workspace continuity, default Maven settings preservation, isolated settings and generated toolchain location. It repeats the exact generated JDK verifier after both consumers. The unavailable-release job intentionally expects failure before the verifier and consumers; inspect job step conclusions, not just the run result. A failure during checkout/runner verification is inconclusive. The setup-action pin and inputs are unchanged.

This initial probe does not establish signature-failure injection, network-failure behavior, shared-library expansion or credential isolation. Those remain separate evidence gates, even if positive and unavailable-release cases succeed. No generated tools workflow is enabled.

## First live result — 2026-12-08

[Run 48180701136](https://github.com/marcelodevops/pipebridge/actions/runs/48180701136), head `1de7d6a07afef9b8b8eb581482bbade8bf5fbdc1`:

- Positive postlude job: checkout, runner contract and settings snapshot succeeded; setup-java rejected `21.0.5+11` with `No matching version found for SemVer`. Its own catalog listed `21.0.5+11.0.LTS`. Verifier and all consumers were skipped. This is a real adapter compatibility blocker, not successful runtime verification.
- Unavailable job: setup-java rejected `21.0.999+999` with the same no-matching-version diagnostic; verifier and consumers skipped. This establishes the intended unavailable-version failure path only, not signature or network failure.
- No download verification or Maven/workspace assertions reached in the positive job. Do not enable tools. Next: investigate exact catalog normalization and verify the selected version/build from actual runtime metadata without permitting fallback or weakening signature requirements.

### Diagnostic follow-up

Only the disposable positive probe's setup input is changed to the exact catalog spelling `21.0.5+11.0.LTS`; the generated draft, original canonical expected version, verifier, strict signature policy and unavailable case remain unchanged. This intentionally tests whether catalog spelling alone reaches download/setup and whether the unmodified verifier accepts the actual outputs. It does not approve normalization for production.

The diagnostic [run 48180909668](https://github.com/marcelodevops/pipebridge/actions/runs/48180909668) proved setup-java downloaded/installed the requested Temurin asset with signature verification enabled and emitted `21.0.5+11.0.LTS`. The unmodified verifier rejected that output before consumers. The next candidate encodes the literal `.0.LTS` catalog suffix in the disabled adapter and accepts only the exact canonical or exact catalog representation; all runtime vendor, patch/build, release-file, compiler and path checks are unchanged. Re-generated drafts retain `PB-TOOLS` and `if: false`. Live revalidation is required, including independent JDK 17 evidence before any enablement decision.

[Run 48187083357](https://github.com/marcelodevops/pipebridge/actions/runs/48187083357), candidate `ca11e89`: exact JDK verifier passed before and after both consumers; Java and Javac ran successfully. The isolation assertion failed because the action wrote both settings.xml and toolchains.xml under the isolated settings directory, contradicting the earlier probe's assumption of a home-directory toolchain file. The default settings comparison and workspace marker preceded the failed Python assertion. Follow-up checks both default Maven files for unchanged state and verifies the actual isolated toolchain points to JAVA_HOME. The unavailable release again failed before consumers. This is partial runtime success, not enablement.

[Run 48187226358](https://github.com/marcelodevops/pipebridge/actions/runs/48187226358), head c104234: JDK 21 positive job passed all runtime, consumer, re-verification, workspace and Maven isolation assertions. The unavailable-release job failed at setup with the expected no-matching-version diagnostic and skipped verifier and consumers. Standard CI passed independently. The next probe adds JDK 17.0.13+11 as a separate positive job using a generated disabled draft and identical assertions; the JDK 21 and unavailable cases are retained unchanged.

JDK 17 initial run [48199137988](https://github.com/marcelodevops/pipebridge/actions/runs/48199137988) rejected `17.0.13+11.0.LTS` at setup. The Adoptium API (`https://api.adoptium.net/v3/assets/version/17.0.13%2B11?architecture=x64&image_type=jdk&jvm_impl=hotspot&os=linux&vendor=eclipse`) returned `semver=17.0.13+11`, `build=11`, `release_name=jdk-17.0.13+11`. The candidate now uses canonical spelling for JDK 17 and the observed `.0.LTS` spelling for JDK 21, with exact output/runtime checks and explicit regression tests. Other releases not matching those forms still fail closed; this is not a guarantee for every release. Existing positive and negative probes are retained.

## Additional acceptance probes

The library/credential fixture is converted through the normal CLI with a local library map and credential map. Its generated draft retains the secret expression only on the bound consumer and remains disabled. The isolated live job substitutes a fixed non-secret sentinel for that one expression, checks absence in the shared helper and later stage, requires the helper marker, verifies the JDK before and after consumers, and repeats workspace/Maven assertions. No real secret is provisioned or printed.

The invalid-signature job uses the pinned action's documented public-key override with an unrelated freshly generated disposable public key. Signature checking stays enabled; the real GPG check must reject the upstream signature, and consumers must be skipped. The network-failure job scopes a closed loopback proxy to the setup step only; it must fail before consumers. Inspect logs for the exact fault, not just a red job. The original JDK 17/21 and unavailable-version probes are retained. All these are synthetic disposable CI probes, not generated-workflow enablement.
