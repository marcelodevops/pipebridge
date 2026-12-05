"""Context-qualified Jenkins credential discovery and ambiguity resolution.

Implements Increment 2 of ``docs/jenkins-credential-discovery-design.md``:
- Traverses the explicit job/folder ancestor chain down to controller root
  using the read-only :class:`~pipebridge.jenkinsclient.JenkinsClient`.
- Preserves context-qualified identity
  ``(context_path, store_id, domain_name, credential_id)``, source provenance,
  and deterministic ordering.
- Tracks lookup coverage independently of candidate count and treats ``404``,
  subresource ``401``, and ``403`` conservatively so hidden/inaccessible
  contexts never produce false ``found`` or ``not_found`` outcomes.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal
import urllib.parse

from .jenkinsclient import (
    MAX_ANCESTOR_DEPTH,
    MAX_CREDENTIALS,
    MAX_DOMAINS,
    MAX_STORES,
    JenkinsClient,
    JenkinsConfigError,
    JenkinsMalformedResponseError,
)
from .model import CredentialBinding, CredentialInventory, Span

BUILTIN_STORE_IDS = frozenset({"system", "folder"})

DiscoveryStatus = Literal[
    "found",
    "incomplete_coverage",
    "ambiguous",
    "inaccessible",
    "not_found",
    "provider_limited",
    "skipped",
]

LookupCoverage = Literal["complete", "incomplete"]


@dataclass(frozen=True)
class ContextQualifiedCredential:
    """One credential metadata candidate with its full Jenkins context identity."""

    context_path: str
    store_id: str
    domain_name: str
    credential_id: str
    type_name: str | None = None
    description: str | None = None
    display_name: str | None = None
    full_name: str | None = None
    is_external_provider: bool = False

    @property
    def identity(self) -> tuple[str, str, str, str]:
        return (self.context_path, self.store_id, self.domain_name, self.credential_id)


@dataclass(frozen=True)
class ContextQueryOutcome:
    """Outcome of querying one ancestor or root context."""

    context_path: str
    status: Literal["ok", "unauthorized", "forbidden", "not_found_or_unverified"]
    stores_queried: tuple[str, ...] = ()
    inaccessible_stores: tuple[str, ...] = ()
    unverified_stores: tuple[str, ...] = ()
    provider_limited_stores: tuple[str, ...] = ()


@dataclass(frozen=True)
class DiscoveredCredentialRecord:
    """Resolved discovery outcome for one CredentialInventory entry."""

    binding_id: str
    binding_type: str
    credential_id: str | None
    variable: str | None
    variables: tuple[str, ...]
    stage_name: str
    span: Span
    source_path: str | None
    call_chain: tuple[str, ...]
    discovery_status: DiscoveryStatus
    lookup_coverage: LookupCoverage
    candidates: tuple[ContextQualifiedCredential, ...] = ()


@dataclass(frozen=True)
class DiscoveryInventoryResult:
    """Complete context-resolved credential discovery result."""

    jenkins_url: str
    jenkins_job: str | None
    folder_context_searched: bool
    lookup_coverage: LookupCoverage
    contexts_queried: tuple[ContextQueryOutcome, ...]
    records: tuple[DiscoveredCredentialRecord, ...]
    has_provider_limitation: bool = False


def format_context_path(job_path: str | None) -> str:
    """Return canonical URL context path (``'/'`` for root, ``'/job/a/job/b'`` for folders)."""
    if not job_path:
        return "/"
    segments = [seg for seg in job_path.strip("/").split("/") if seg]
    if not segments:
        return "/"
    if len(segments) > MAX_ANCESTOR_DEPTH:
        raise JenkinsConfigError(
            f"Jenkins job path exceeds maximum depth of {MAX_ANCESTOR_DEPTH} segments"
        )
    encoded = [urllib.parse.quote(seg, safe="") for seg in segments]
    return "".join(f"/job/{seg}" for seg in encoded)


def build_ancestor_chain(jenkins_job: str | None) -> list[str | None]:
    """Return ancestor job_path values ordered most-specific -> root (``None``)."""
    if not jenkins_job or not jenkins_job.strip("/"):
        return [None]
    segments = [seg for seg in jenkins_job.strip("/").split("/") if seg]
    if len(segments) > MAX_ANCESTOR_DEPTH:
        raise JenkinsConfigError(
            f"Jenkins job path exceeds maximum depth of {MAX_ANCESTOR_DEPTH} segments"
        )
    chain: list[str | None] = []
    for end in range(len(segments), 0, -1):
        chain.append("/".join(segments[:end]))
    chain.append(None)
    return chain


def resolve_credential_contexts(
    inventory: CredentialInventory,
    client: JenkinsClient,
    *,
    jenkins_job: str | None = None,
) -> DiscoveryInventoryResult:
    """Resolve CredentialInventory entries against Jenkins context stores and domains."""
    chain = build_ancestor_chain(jenkins_job)
    folder_context_searched = any(item is not None for item in chain)

    client.probe_root_auth()

    coverage: LookupCoverage = "complete"
    has_inaccessible_or_unverified = False
    has_provider_limitation = False
    context_outcomes: list[ContextQueryOutcome] = []
    candidates_by_id: dict[str, list[ContextQualifiedCredential]] = {}
    seen_identities: set[tuple[str, str, str, str]] = set()

    for job_path in chain:
        ctx_path = format_context_path(job_path)
        stores_res = client.list_stores(job_path=job_path)
        if stores_res.status == "unauthorized":
            coverage = "incomplete"
            has_inaccessible_or_unverified = True
            context_outcomes.append(
                ContextQueryOutcome(context_path=ctx_path, status="unauthorized")
            )
            continue
        if stores_res.status == "forbidden":
            coverage = "incomplete"
            has_inaccessible_or_unverified = True
            context_outcomes.append(
                ContextQueryOutcome(context_path=ctx_path, status="forbidden")
            )
            continue
        if stores_res.status == "not_found":
            # 404 on /credentials/api/json cannot distinguish an item with no store
            # from a hidden/unavailable folder; treat coverage conservatively.
            coverage = "incomplete"
            has_inaccessible_or_unverified = True
            context_outcomes.append(
                ContextQueryOutcome(
                    context_path=ctx_path, status="not_found_or_unverified"
                )
            )
            continue

        if len(stores_res.stores) > MAX_STORES:
            raise JenkinsMalformedResponseError(
                f"Jenkins store count exceeds bound of {MAX_STORES}"
            )

        queried_stores: list[str] = []
        inaccessible_stores: list[str] = []
        unverified_stores: list[str] = []
        provider_limited_stores: list[str] = []

        for store in stores_res.stores:
            store_id = store.store_id
            is_external = store_id not in BUILTIN_STORE_IDS
            if is_external:
                # External credential providers can return HTTP 200 with partial or
                # runtime-only inventory, so completeness is not established.
                coverage = "incomplete"
                has_provider_limitation = True
                provider_limited_stores.append(store_id)
            domains_res = client.list_domains(store_id, job_path=job_path)
            if domains_res.status in ("unauthorized", "forbidden"):
                coverage = "incomplete"
                has_inaccessible_or_unverified = True
                inaccessible_stores.append(store_id)
                continue
            if domains_res.status == "not_found":
                coverage = "incomplete"
                has_inaccessible_or_unverified = True
                unverified_stores.append(store_id)
                continue

            if len(domains_res.domains) > MAX_DOMAINS:
                raise JenkinsMalformedResponseError(
                    f"Jenkins domain count exceeds bound of {MAX_DOMAINS}"
                )

            store_complete = True
            for domain in domains_res.domains:
                creds_res = client.list_domain_credentials(
                    store_id, domain.url_name, job_path=job_path
                )
                if creds_res.status in ("unauthorized", "forbidden"):
                    coverage = "incomplete"
                    has_inaccessible_or_unverified = True
                    store_complete = False
                    if store_id not in inaccessible_stores:
                        inaccessible_stores.append(store_id)
                    continue
                if creds_res.status == "not_found":
                    coverage = "incomplete"
                    has_inaccessible_or_unverified = True
                    store_complete = False
                    if store_id not in unverified_stores:
                        unverified_stores.append(store_id)
                    continue

                if len(creds_res.credentials) > MAX_CREDENTIALS:
                    raise JenkinsMalformedResponseError(
                        f"Jenkins credential count exceeds bound of {MAX_CREDENTIALS}"
                    )

                for cred in creds_res.credentials:
                    qualified = ContextQualifiedCredential(
                        context_path=ctx_path,
                        store_id=store_id,
                        domain_name=domain.url_name,
                        credential_id=cred.id,
                        type_name=cred.type_name,
                        description=cred.description,
                        display_name=cred.display_name,
                        full_name=cred.full_name,
                        is_external_provider=is_external,
                    )
                    if qualified.identity in seen_identities:
                        continue
                    seen_identities.add(qualified.identity)
                    candidates_by_id.setdefault(cred.id, []).append(qualified)

            if store_complete:
                queried_stores.append(store_id)

        context_outcomes.append(
            ContextQueryOutcome(
                context_path=ctx_path,
                status="ok",
                stores_queried=tuple(queried_stores),
                inaccessible_stores=tuple(inaccessible_stores),
                unverified_stores=tuple(unverified_stores),
                provider_limited_stores=tuple(provider_limited_stores),
            )
        )

    records = tuple(
        _classify_entry(
            entry,
            candidates_by_id,
            coverage,
            has_inaccessible_or_unverified=has_inaccessible_or_unverified,
            has_provider_limitation=has_provider_limitation,
        )
        for entry in inventory.entries
    )
    return DiscoveryInventoryResult(
        jenkins_url=client.base_url,
        jenkins_job=jenkins_job,
        folder_context_searched=folder_context_searched,
        lookup_coverage=coverage,
        contexts_queried=tuple(context_outcomes),
        records=records,
        has_provider_limitation=has_provider_limitation,
    )


def _classify_entry(
    entry: CredentialBinding,
    candidates_by_id: dict[str, list[ContextQualifiedCredential]],
    coverage: LookupCoverage,
    *,
    has_inaccessible_or_unverified: bool,
    has_provider_limitation: bool,
) -> DiscoveredCredentialRecord:
    if entry.credential_id is None:
        return DiscoveredCredentialRecord(
            binding_id=entry.binding_id,
            binding_type=entry.binding_type,
            credential_id=None,
            variable=entry.variable,
            variables=entry.variables,
            stage_name=entry.stage_name,
            span=entry.span,
            source_path=entry.source_path,
            call_chain=entry.call_chain,
            discovery_status="skipped",
            lookup_coverage=coverage,
            candidates=(),
        )

    matches = tuple(candidates_by_id.get(entry.credential_id, ()))
    if len(matches) > 1:
        status: DiscoveryStatus = "ambiguous"
    elif len(matches) == 1:
        if matches[0].is_external_provider:
            status = "provider_limited"
        elif coverage == "incomplete":
            status = "incomplete_coverage"
        else:
            status = "found"
    else:
        if has_inaccessible_or_unverified:
            status = "inaccessible"
        elif has_provider_limitation:
            status = "provider_limited"
        else:
            status = "not_found"

    return DiscoveredCredentialRecord(
        binding_id=entry.binding_id,
        binding_type=entry.binding_type,
        credential_id=entry.credential_id,
        variable=entry.variable,
        variables=entry.variables,
        stage_name=entry.stage_name,
        span=entry.span,
        source_path=entry.source_path,
        call_chain=entry.call_chain,
        discovery_status=status,
        lookup_coverage=coverage,
        candidates=matches,
    )
