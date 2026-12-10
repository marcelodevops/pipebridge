# Bounded generated stage JDK workflows

Requires both --enable-tools and --enable-stage-tools. Exactly one direct
stage JDK declaration is supported, optionally inheriting a pipeline JDK.
Sequential literal shell/echo only; credential bindings, helpers, action
consumers, parallel/matrix stage scopes and when stay blocked.

The branch-scoped live probe copies job structures from the actual CLI
generated artifacts without modifying steps or removing guards:
- Pipeline JDK 17, stage override 21, inherited 17 after the stage.
- Stage-only JDK 21, exact inherited environment restored in subsequent child.
- Unavailable stage JDK fails setup; later consumers skipped (expected red).

The launcher restores the four captured tool values inside child processes,
not globally. It rejects PATH/JAVA_HOME drift before launching a consumer.
Explicit GITHUB_ENV/GITHUB_PATH writes are blocked in this bounded slice;
source shell is still trusted code, not sandboxed. Maven side effects remain
isolated at the pinned action's settings-path.
