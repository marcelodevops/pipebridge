"""Emit the inert approval workflow for the dedicated hosted sandbox."""


WORKFLOW = r"""
name: Generated approval sandbox preview
on:
  workflow_dispatch:
permissions:
  actions: read
jobs:
  prepare:
    if: github.repository == 'marcelodevops/pipebridge-approval-sandbox' && github.ref == 'refs/heads/main'
    runs-on: ubuntu-latest
    steps:
      - name: Check reviewed environment settings
        env:
          GH_TOKEN: ${{ github.token }}
          EXPECTED_ID: '30791246041'
        run: |
          set -euo pipefail
          endpoint="$GITHUB_API_URL/repos/$GITHUB_REPOSITORY/environments/approval-probe"
          curl -fsS --max-time 15 -H "Authorization: Bearer $GH_TOKEN" "$endpoint" |
            jq -e --arg expected "$EXPECTED_ID" '
              (.id | tostring) == $expected and .can_admins_bypass == false
              and .deployment_branch_policy == {"protected_branches":false,"custom_branch_policies":true}
              and (.protection_rules | length == 2
                and (map(.type) | sort) == ["branch_policy","required_reviewers"]
                and (map(select(.type == "required_reviewers"))[0]
                  | .prevent_self_review == true
                  and ([.reviewers[] | [.type,.reviewer.id]] | sort)
                    == [["User",33641613],["User",36630326]]))
            ' >/dev/null
          curl -fsS --max-time 15 -H "Authorization: Bearer $GH_TOKEN" "$endpoint/deployment-branch-policies?per_page=100" |
            jq -e '.total_count == 1 and [.branch_policies[] | {name,type}] == [{"name":"main","type":"branch"}]' >/dev/null
      - run: printf '%s\n' 'approval-probe' > approval-probe.txt
      - name: Upload inert file
        uses: actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02
        with:
          name: approval-probe-${{ github.run_attempt }}
          path: approval-probe.txt
          retention-days: 1
          if-no-files-found: error
  gated:
    needs: prepare
    runs-on: ubuntu-latest
    environment: approval-probe
    steps:
      - name: Recheck environment settings after approval
        env:
          GH_TOKEN: ${{ github.token }}
          EXPECTED_ID: '30791246041'
        run: |
          set -euo pipefail
          endpoint="$GITHUB_API_URL/repos/$GITHUB_REPOSITORY/environments/approval-probe"
          curl -fsS --max-time 15 -H "Authorization: Bearer $GH_TOKEN" "$endpoint" |
            jq -e --arg expected "$EXPECTED_ID" '
              (.id | tostring) == $expected and .can_admins_bypass == false
              and .deployment_branch_policy == {"protected_branches":false,"custom_branch_policies":true}
              and (.protection_rules | length == 2
                and (map(.type) | sort) == ["branch_policy","required_reviewers"]
                and (map(select(.type == "required_reviewers"))[0]
                  | .prevent_self_review == true
                  and ([.reviewers[] | [.type,.reviewer.id]] | sort)
                    == [["User",33641613],["User",36630326]]))
            ' >/dev/null
          curl -fsS --max-time 15 -H "Authorization: Bearer $GH_TOKEN" "$endpoint/deployment-branch-policies?per_page=100" |
            jq -e '.total_count == 1 and [.branch_policies[] | {name,type}] == [{"name":"main","type":"branch"}]' >/dev/null
      - name: Verify approval for this run
        env:
          GH_TOKEN: ${{ github.token }}
        run: |
          set -euo pipefail
          test "$GITHUB_RUN_ATTEMPT" = 1
          curl -fsS --max-time 15 -H "Authorization: Bearer $GH_TOKEN" \
            "$GITHUB_API_URL/repos/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID/approvals" |
            jq -e --argjson actor "$GITHUB_ACTOR_ID" '
              map(select(any(.environments[]; .id == 30791246041))) |
              length == 1 and .[0].state == "approved"
              and .[0].user.id == 33641613 and .[0].user.id != $actor
            ' >/dev/null
      - name: Restore inert file
        uses: actions/download-artifact@d3f86a106a0bac45b974a628896c90dbdf5c8093
        with:
          name: approval-probe-${{ github.run_attempt }}
          path: restored
      - name: Verify contents and run gated body
        run: |
          test "$(cat restored/approval-probe.txt)" = approval-probe
          echo gated-body-marker
  downstream:
    needs: gated
    runs-on: ubuntu-latest
    steps:
      - run: echo downstream-marker
"""


def render_sandbox_preview(mapping: dict) -> str:
    """Render only the reviewed, credential-free sandbox policy."""
    from .errors import PipebridgeError

    if (
        mapping["repository"] != "marcelodevops/pipebridge-approval-sandbox"
        or mapping["environment"] != "approval-probe"
        or mapping["environment_id"] != 30791246041
        or mapping["reviewers"] != ["User:33641613", "User:36630326"]
        or mapping["branch"] != "main"
    ):
        raise PipebridgeError("runnable approval preview requires the dedicated sandbox policy")
    return WORKFLOW.lstrip("\n")


def render_approval_workflow(mapping: dict, source: str, input_span) -> str:
    """Render the first-attempt, single-stage literal echo approval subset."""
    import json
    import re

    import yaml

    from .errors import PipebridgeError
    from .parser import parse
    from .workflow import _expr_safe_shell_quote

    repository = mapping["repository"]
    environment = mapping["environment"]
    environment_id = mapping["environment_id"]
    reviewers = sorted(int(item.split(":")[1]) for item in mapping["reviewers"])
    if (
        not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,63}", environment)
        or mapping["branch"] != "main"
        or max([environment_id, *reviewers]) >= 2**53
    ):
        raise PipebridgeError("approval workflow requires a simple environment name and a main-only policy")

    parsed = parse(source, reviewed_input=input_span)
    pipeline = parsed.pipeline
    if (
        parsed.has_blockers or pipeline is None or pipeline.blocked
        or not pipeline.has_agent_any or pipeline.env or len(pipeline.stages) != 1
        or parsed.parameter_sections or parsed.post_sections
    ):
        raise PipebridgeError("approval workflow requires one standalone stage on agent any")
    stage = pipeline.stages[0]
    if (
        stage.blocked or stage.env or stage.agent_span is not None
        or stage.when is not None or stage.is_parallel or stage.is_matrix
        or len(parsed.input_approvals) != 1 or parsed.input_approvals[0].owner != stage.span
        or not stage.steps or any(step.kind != "echo" for step in stage.steps)
    ):
        raise PipebridgeError("approval workflow supports only literal echo steps in the approved stage")

    workflow = yaml.safe_load(WORKFLOW.replace("\non:", '\n"on":', 1))
    workflow["name"] = "Migrated Jenkins approval"
    jobs = workflow["jobs"]
    jobs["prepare"]["if"] = (
        f"github.repository == '{repository}' && github.ref == 'refs/heads/main'"
    )
    jobs["prepare"]["steps"] = jobs["prepare"]["steps"][:1]
    gated = jobs["gated"]
    gated["environment"] = environment
    gated["steps"] = gated["steps"][:2]
    del jobs["downstream"]

    for policy in (jobs["prepare"]["steps"][0], gated["steps"][0]):
        policy["env"]["EXPECTED_ID"] = str(environment_id)
        policy["run"] = (
            policy["run"].replace("/environments/approval-probe", f"/environments/{environment}")
            .replace('[["User",33641613],["User",36630326]]',
                     json.dumps([["User", reviewer] for reviewer in reviewers]))
        )
    verify = gated["steps"][1]
    verify["run"] = (
        verify["run"].replace("30791246041", str(environment_id))
        .replace(".[0].user.id == 33641613",
                 f"(.[0].user.id as $reviewer | ({json.dumps(reviewers)} | index($reviewer)) != null)")
    )
    gated["steps"].extend(
        {"name": "Run migrated echo", "run": f"printf '%s\\n' {_expr_safe_shell_quote(step.text)}"}
        for step in stage.steps
    )
    return yaml.safe_dump(workflow, sort_keys=False)
