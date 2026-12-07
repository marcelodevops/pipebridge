# No-tools compatibility baselines

Captured from unchanged production code at main commit
`10905dc5cbd89cc88e2a74afd25efe02c7d75427`, before adding the standalone tool-map
loader. These are outputs of the real `analyze` and `convert` CLI paths, not
handwritten workflow approximations. No generated commands are executed.

`tests/test_tools_compatibility.py` defines the seven input cases: sequential
stage environment/checkout behavior, parallel jobs, matrix cells/excludes,
credential-scoped postlude helpers, local shared-library expansion, cross-job
stash artifacts/scripts, and an existing blocked pipeline. It compares every
workflow/report/script byte, analysis JSON, conversion stdout and exit code,
and rejects extra or missing artifacts. Each case runs both normally and after
standalone loading of a valid unused tool map; the CLI itself remains unwired.

The clock is fixed at `2026-12-07T00:00:00Z`; source, map and output argument
paths are fixed relative paths. Only the disposable absolute workspace prefix
in artifacts is replaced with `/fixture`. All other report fields, finding
order, job IDs, credential/library provenance and script contents are retained.
Optional actionlint is simulated absent to keep reports independent of local
installation/version; normal repository CI separately runs actual actionlint.
The production YAML parser and CLI transactional output path still run.

Future slices must review baseline differences rather than regenerate them to
hide changes in inputs without tools. No CLI tool-map option or tool activation
is exercised or implied by this Slice 1 baseline.
