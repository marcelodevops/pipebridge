# Slice 5 initial live probe (not an enablement)

Generated drafts use the existing positive postlude-helper and unavailable-version fixtures and maps under `docs/tools-translation`. Conversion returned 2 in both cases with PB-TOOLS and literal `if: false`. The checked-in drafts are unchanged.

The separate branch-scoped CI probe copies their steps, removes the job guard **only in the disposable probe**, disables checkout credential persistence, and adds timeout and positive assertions for workspace continuity, default Maven settings preservation, isolated settings and generated toolchain location. It repeats the exact generated JDK verifier after both consumers. The unavailable-release job intentionally expects failure before the verifier and consumers; inspect job step conclusions, not just the run result. A failure during checkout/runner verification is inconclusive. The setup-action pin and inputs are unchanged.

This initial probe does not establish signature-failure injection, network-failure behavior, shared-library expansion or credential isolation. Those remain separate evidence gates, even if positive and unavailable-release cases succeed. No generated tools workflow is enabled.
