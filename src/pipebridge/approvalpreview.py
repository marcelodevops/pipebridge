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
