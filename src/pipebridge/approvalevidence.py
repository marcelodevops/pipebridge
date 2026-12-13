"""Inspect saved GitHub environment metadata without authorizing a deployment."""

import re
from urllib.parse import unquote, urlsplit

from .errors import PipebridgeError


def inspect_environment(snapshot: object, repository: str, environment: str) -> dict:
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
    if (not target or target.scheme != "https" or target.netloc != "api.github.com"
            or target.query or target.fragment
            or len(path) != 6
            or [segment.casefold() for segment in path[:5]]
            != ["", "repos", owner.casefold(), repo.casefold(), "environments"]
            or path[5] != environment or snapshot.get("name") != environment):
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

    return {
        "repository": repository,
        "environment": environment,
        "reviewer_policy": "unconfirmed" if blockers else "present_in_snapshot",
        "blockers": blockers,
        "not_checked": ["snapshot authenticity or freshness", "reviewer authorization",
                        "administrator bypass", "deployment ref policy", "runtime enforcement"],
        "workflow_enablement": False,
    }


def _valid_reviewer(entry: object) -> bool:
    if not isinstance(entry, dict) or entry.get("type") not in ("User", "Team"):
        return False
    reviewer = entry.get("reviewer")
    if not isinstance(reviewer, dict):
        return False
    identity = reviewer.get("id")
    return type(identity) is int and identity > 0
