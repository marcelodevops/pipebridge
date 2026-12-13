"""Inspect saved GitHub environment metadata without authorizing a deployment."""

import re
from urllib.parse import unquote, urlsplit

from .errors import PipebridgeError


def inspect_environment(
    snapshot: object, repository: str, environment: str, *,
    branch: str | None = None, branch_snapshot: object = None,
) -> dict:
    """Check the named target and the required-reviewer policy in a REST snapshot."""
    if not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", repository) or not environment.strip():
        raise PipebridgeError("expected an owner/repository and a nonempty environment name")
    if not isinstance(snapshot, dict):
        raise PipebridgeError("environment snapshot must be a JSON object")

    blockers = []
    url = snapshot.get("url")
    try:
        target = urlsplit(url) if isinstance(url, str) else None
    except ValueError:
        target = None
    owner, repo = repository.split("/")
    path = [unquote(segment) for segment in target.path.split("/")] if target else []
    target_matches = (
        target is not None and target.scheme == "https" and target.netloc == "api.github.com"
        and not target.query and not target.fragment and len(path) == 6
        and [segment.casefold() for segment in path[:5]]
        == ["", "repos", owner.casefold(), repo.casefold(), "environments"]
        and path[5] == environment and snapshot.get("name") == environment
    )
    if not target_matches:
        blockers.append("snapshot does not identify the requested repository and environment")

    rules = snapshot.get("protection_rules")
    reviewers = [rule for rule in rules if isinstance(rule, dict)
                 and rule.get("type") == "required_reviewers"] if isinstance(rules, list) else []
    if len(reviewers) != 1:
        blockers.append("snapshot must contain exactly one required-reviewers rule")
    else:
        entries = reviewers[0].get("reviewers")
        if not isinstance(entries, list) or not entries or not all(_valid_reviewer(item) for item in entries):
            blockers.append("required-reviewers rule must contain valid user or team IDs")
        if reviewers[0].get("prevent_self_review") is not True:
            blockers.append("required-reviewers rule must prevent self-review")

    report = {
        "repository": repository,
        "environment": environment,
        "reviewer_policy": "unconfirmed" if blockers else "present_in_snapshot",
        "blockers": blockers,
        "not_checked": ["snapshot authenticity or freshness", "reviewer authorization",
                        "administrator bypass", "deployment ref policy", "runtime enforcement"],
        "workflow_enablement": False,
    }

    if branch is not None:
        issue = _branch_issue(snapshot, branch_snapshot, branch)
        if issue:
            blockers.append(issue)
        report["deployment_branch"] = {
            "name": branch,
            "policy": "exact_match_in_snapshots" if not issue and target_matches else "unconfirmed",
        }
        report["not_checked"].remove("deployment ref policy")
        report["not_checked"].append("branch snapshot provenance")
    return report


def _branch_issue(environment: dict, snapshot: object, branch: str) -> str | None:
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_./-]*", branch) or any(
        not component or component.startswith(".") or component.endswith((".", ".lock"))
        for component in branch.split("/")
    ) or ".." in branch or branch.startswith("refs/"):
        raise PipebridgeError("expected a supported literal branch name without a refs/ prefix")
    policy = environment.get("deployment_branch_policy")
    if (not isinstance(policy, dict) or policy.get("custom_branch_policies") is not True
            or policy.get("protected_branches") is not False):
        return "environment snapshot must select explicit deployment branches"
    policies = snapshot.get("branch_policies") if isinstance(snapshot, dict) else None
    if (not isinstance(policies, list) or len(policies) != 1
            or type(snapshot.get("total_count")) is not int or snapshot["total_count"] != 1):
        return "branch snapshot must contain exactly one deployment policy"
    rule = policies[0]
    if not isinstance(rule, dict) or rule.get("type") != "branch" or rule.get("name") != branch:
        return "deployment policy must allow only the exact requested branch"
    return None


def _valid_reviewer(entry: object) -> bool:
    if not isinstance(entry, dict) or entry.get("type") not in ("User", "Team"):
        return False
    reviewer = entry.get("reviewer")
    if not isinstance(reviewer, dict):
        return False
    identity = reviewer.get("id")
    return type(identity) is int and identity > 0
