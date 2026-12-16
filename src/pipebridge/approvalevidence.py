"""Inspect saved GitHub environment metadata without authorizing a deployment."""

import json
import re
from urllib.parse import unquote, urlsplit

from .errors import PipebridgeError


def parse_snapshot(text: str) -> object:
    """Reject ambiguous object members and non-JSON constants at any depth."""
    try:
        return json.loads(text, object_pairs_hook=_unique_members, parse_constant=_reject_constant)
    except (ValueError, RecursionError) as exc:
        raise PipebridgeError("approval snapshot must be valid JSON with unique object members") from exc


def _unique_members(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object member")
        result[key] = value
    return result


def _reject_constant(_: str) -> None:
    raise ValueError("non-JSON numeric constant")


def inspect_environment(
    snapshot: object, repository: str, environment: str, *,
    branch: str | None = None, branch_snapshot: object = None,
    expected_reviewers: tuple[str, ...] = (),
    require_no_admin_bypass: bool = False,
    expected_environment_id: int | None = None,
) -> dict:
    """Check the named target and the required-reviewer policy in a REST snapshot."""
    if not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", repository) or not environment.strip():
        raise PipebridgeError("expected an owner/repository and a nonempty environment name")
    if not isinstance(snapshot, dict):
        raise PipebridgeError("environment snapshot must be a JSON object")

    expected = _expected_reviewer_keys(expected_reviewers)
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

    if expected_environment_id is not None:
        if type(expected_environment_id) is not int or expected_environment_id <= 0:
            raise PipebridgeError("expected environment ID must be a positive integer")
        saved_id = snapshot.get("id")
        if type(saved_id) is not int or saved_id != expected_environment_id:
            blockers.append("snapshot environment ID does not match the expected environment ID")
            target_matches = False

    rules = snapshot.get("protection_rules")
    reviewers = [rule for rule in rules if isinstance(rule, dict)
                 and rule.get("type") == "required_reviewers"] if isinstance(rules, list) else []
    reviewer_set_matches = False
    if len(reviewers) != 1:
        blockers.append("snapshot must contain exactly one required-reviewers rule")
    else:
        entries = reviewers[0].get("reviewers")
        keys = [_reviewer_key(item) for item in entries] if isinstance(entries, list) else []
        if not keys or None in keys:
            blockers.append("required-reviewers rule must contain valid user or team IDs")
        elif expected:
            reviewer_set_matches = set(keys) == expected and len(keys) == len(expected)
            if not reviewer_set_matches:
                blockers.append("saved reviewer list does not match the expected user and team IDs")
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

    if expected_environment_id is not None:
        report["environment_identity"] = (
            "exact_match_in_snapshot" if target_matches else "unconfirmed"
        )
    if expected:
        report["reviewer_identity_match"] = (
            "exact_match_in_snapshot" if reviewer_set_matches and target_matches else "unconfirmed"
        )
    if require_no_admin_bypass:
        disabled = target_matches and snapshot.get("can_admins_bypass") is False
        report["administrator_bypass"] = "disabled_in_snapshot" if disabled else "unconfirmed"
        report["not_checked"].remove("administrator bypass")
        if not disabled:
            blockers.append("snapshot must explicitly disable administrator bypass for the requested environment")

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


def _expected_reviewer_keys(values: tuple[str, ...]) -> set[tuple[str, int]]:
    keys = set()
    for value in values:
        match = re.fullmatch(r"(User|Team):([1-9][0-9]{0,19})", value)
        if not match:
            raise PipebridgeError("expected reviewer must be User:ID or Team:ID with a positive integer ID")
        kind, identity = match.groups()
        keys.add((kind, int(identity)))
    if len(keys) != len(values):
        raise PipebridgeError("expected reviewer IDs must be unique within each reviewer type")
    return keys


def _reviewer_key(entry: object) -> tuple[str, int] | None:
    if not isinstance(entry, dict) or entry.get("type") not in ("User", "Team"):
        return None
    reviewer = entry.get("reviewer")
    if not isinstance(reviewer, dict):
        return None
    identity = reviewer.get("id")
    if type(identity) is int and identity > 0:
        return entry["type"], identity
    return None


def approved_review_matches(
    history: object, environment_id: int, reviewer_ids: set[int], dispatcher_id: int, run_attempt: int,
) -> bool:
    """Match a saved first-attempt review against the explicit user policy."""
    if run_attempt != 1 or not isinstance(history, list):
        return False
    matching = []
    for review in history:
        if not isinstance(review, dict) or not isinstance(review.get("environments"), list):
            return False
        for environment in review["environments"]:
            if not isinstance(environment, dict) or type(environment.get("id")) is not int:
                return False
            if environment["id"] == environment_id:
                matching.append(review)
    if len(matching) != 1 or matching[0].get("state") != "approved":
        return False
    user = matching[0].get("user")
    identity = user.get("id") if isinstance(user, dict) else None
    return type(identity) is int and identity in reviewer_ids and identity != dispatcher_id
