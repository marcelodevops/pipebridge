"""Read-only Jenkins Credentials REST API client.

Implements Increment 1 of ``docs/jenkins-credential-discovery-design.md``:
- Read-only ``GET`` requests only; never fetches secret values, ``config.xml``,
  or Groovy Script Console endpoints.
- Authentication via environment variables or a permission-checked auth file
  only; never accepts credentials in CLI flags or controller URLs.
- HTTPS with certificate verification by default (optional ``ca_bundle``),
  explicit timeouts, bounded response sizes, and cross-origin redirect
  rejection before forwarding ``Authorization`` headers.
- Strict field allowlisting and untrusted-text sanitization; raw response
  bodies and authentication material are never logged, persisted, or included
  in exceptions or ``repr()`` output.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
import http.client
import json
import os
from pathlib import Path
import re
import ssl
import stat
from typing import Literal, Mapping
import urllib.error
import urllib.parse
import urllib.request

from .errors import PipebridgeError

DEFAULT_TIMEOUT_SECONDS = 10.0
MIN_TIMEOUT_SECONDS = 1.0
MAX_TIMEOUT_SECONDS = 60.0
MAX_RESPONSE_BYTES = 2 * 1024 * 1024  # 2 MiB
MAX_REDIRECTS = 5
MAX_ANCESTOR_DEPTH = 16
MAX_STORES = 16
MAX_DOMAINS = 64
MAX_CREDENTIALS = 2000
MAX_TEXT_CHARS = 200

_ALLOWED_CREDENTIAL_FIELDS = frozenset(
    {"id", "typeName", "description", "displayName", "fullName"}
)
_ALLOWED_DOMAIN_FIELDS = frozenset({"urlName", "name", "description"})
_ALLOWED_STORE_FIELDS = frozenset({"urlName", "displayName", "id"})

_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")


class JenkinsClientError(PipebridgeError):
    """Base error for read-only Jenkins API client failures."""


class JenkinsConfigError(JenkinsClientError):
    """Invalid URL, auth source, TLS configuration, or traversal bound."""


class JenkinsAuthError(JenkinsClientError):
    """Authentication failed (HTTP 401 or root 403)."""


class JenkinsRedirectError(JenkinsClientError):
    """Cross-origin redirect rejected or redirect limit exceeded."""


class JenkinsTransportError(JenkinsClientError):
    """Network, TLS, timeout, or unexpected HTTP status failure."""


class JenkinsMalformedResponseError(JenkinsClientError):
    """Oversized, non-UTF-8, non-JSON, or structurally invalid API response."""


@dataclass(frozen=True)
class JenkinsAuth:
    """Jenkins username + API token with redacted string representations."""

    username: str
    api_token: str

    def __repr__(self) -> str:
        return f"JenkinsAuth(username={self.username!r}, api_token='***')"

    def __str__(self) -> str:
        return self.__repr__()

    def authorization_header(self) -> str:
        raw = f"{self.username}:{self.api_token}".encode("utf-8")
        encoded = base64.b64encode(raw).decode("ascii")
        return f"Basic {encoded}"


@dataclass(frozen=True)
class JenkinsStoreMeta:
    """Allowlisted metadata for one credential store."""

    store_id: str
    display_name: str | None = None


@dataclass(frozen=True)
class JenkinsDomainMeta:
    """Allowlisted metadata for one credential domain."""

    url_name: str
    name: str | None = None
    description: str | None = None


@dataclass(frozen=True)
class JenkinsCredentialMeta:
    """Allowlisted metadata for one credential entry (never secret values)."""

    id: str
    type_name: str | None = None
    description: str | None = None
    display_name: str | None = None
    full_name: str | None = None


ApiStatus = Literal["ok", "unauthorized", "forbidden", "not_found"]


@dataclass(frozen=True)
class StoreListResult:
    status: ApiStatus
    stores: tuple[JenkinsStoreMeta, ...] = ()


@dataclass(frozen=True)
class DomainListResult:
    status: ApiStatus
    domains: tuple[JenkinsDomainMeta, ...] = ()


@dataclass(frozen=True)
class CredentialListResult:
    status: ApiStatus
    credentials: tuple[JenkinsCredentialMeta, ...] = ()


def sanitize_untrusted_text(value: object, max_chars: int = MAX_TEXT_CHARS) -> str | None:
    """Sanitize untrusted Jenkins metadata text (strip ANSI/controls, bound length)."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise JenkinsMalformedResponseError("expected string or null in metadata field")
    cleaned = _ANSI_ESCAPE_RE.sub("", value)
    cleaned = cleaned.replace("\r", " ").replace("\n", " ").replace("\t", " ")
    cleaned = "".join(ch for ch in cleaned if ord(ch) >= 32 and ord(ch) != 127)
    cleaned = cleaned.strip()
    if len(cleaned) > max_chars:
        cleaned = cleaned[:max_chars]
    return cleaned


def load_jenkins_auth(
    auth_file: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> JenkinsAuth:
    """Load Jenkins credentials from a protected file or environment variables.

    Rejects group/world-accessible auth files on POSIX and never embeds tokens
    in raised exception messages.
    """
    if auth_file is not None:
        return _load_auth_file(auth_file)

    env = os.environ if environ is None else environ
    user = env.get("PIPEBRIDGE_JENKINS_USER") or env.get("JENKINS_USER") or ""
    token = env.get("PIPEBRIDGE_JENKINS_API_TOKEN") or env.get("JENKINS_API_TOKEN") or ""
    if not user.strip() or not token.strip():
        raise JenkinsConfigError(
            "Jenkins authentication not configured; set PIPEBRIDGE_JENKINS_USER/"
            "PIPEBRIDGE_JENKINS_API_TOKEN (or JENKINS_USER/JENKINS_API_TOKEN) or "
            "supply --jenkins-auth-file"
        )
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in user + token):
        raise JenkinsConfigError("Jenkins authentication contains invalid control characters")
    return JenkinsAuth(username=user.strip(), api_token=token.strip())


def _load_auth_file(path: Path) -> JenkinsAuth:
    if not path.exists():
        raise JenkinsConfigError(f"Jenkins auth file not found: {path}")
    if not path.is_file():
        raise JenkinsConfigError(f"Jenkins auth path is not a regular file: {path}")
    if os.name == "posix":
        mode = stat.S_IMODE(path.stat().st_mode)
        if mode & 0o077 != 0:
            raise JenkinsConfigError(
                f"Jenkins auth file {path} has overly permissive mode {oct(mode)}; "
                "restrict permissions to owner-only (e.g. chmod 600)"
            )
    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise JenkinsConfigError(f"cannot read Jenkins auth file {path}: {exc}") from exc

    stripped = raw.strip()
    username = ""
    api_token = ""
    if stripped.startswith("{"):
        try:
            data = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise JenkinsConfigError(f"Jenkins auth file {path} is not valid JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise JenkinsConfigError(f"Jenkins auth file {path} must be a JSON object")
        u_val = data.get("username")
        t_val = data.get("api_token")
        if not isinstance(u_val, str) or not isinstance(t_val, str):
            raise JenkinsConfigError(
                f"Jenkins auth file {path} must contain string 'username' and 'api_token'"
            )
        username = u_val.strip()
        api_token = t_val.strip()
    else:
        kv: dict[str, str] = {}
        for line in stripped.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" not in line:
                raise JenkinsConfigError(f"Jenkins auth file {path} contains malformed line")
            k, v = line.split("=", 1)
            kv[k.strip()] = v.strip()
        username = kv.get("username", "")
        api_token = kv.get("api_token", "")

    if not username or not api_token:
        raise JenkinsConfigError(
            f"Jenkins auth file {path} must provide non-empty username and api_token"
        )
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in username + api_token):
        raise JenkinsConfigError("Jenkins auth file contains invalid control characters")
    return JenkinsAuth(username=username, api_token=api_token)


def normalize_jenkins_url(
    jenkins_url: str,
    *,
    allow_insecure_http: bool = False,
) -> tuple[str, tuple[str, str, int]]:
    """Validate and normalize a Jenkins controller URL (preserving context prefix).

    Returns ``(normalized_base_url, (scheme, host, port))``.
    """
    if not isinstance(jenkins_url, str) or not jenkins_url.strip():
        raise JenkinsConfigError("Jenkins URL must be a non-empty string")
    parsed = urllib.parse.urlsplit(jenkins_url.strip())
    scheme = parsed.scheme.lower()
    if scheme not in ("https", "http"):
        raise JenkinsConfigError(f"unsupported Jenkins URL scheme: {parsed.scheme!r}")
    if scheme == "http" and not allow_insecure_http:
        raise JenkinsConfigError(
            "insecure http:// Jenkins URL rejected; use https:// (or explicit opt-in for local testing)"
        )
    if parsed.username is not None or parsed.password is not None:
        raise JenkinsConfigError(
            "embedded credentials in Jenkins URL are forbidden; use environment variables or --jenkins-auth-file"
        )
    if not parsed.hostname:
        raise JenkinsConfigError("Jenkins URL must include a hostname")
    if parsed.query or parsed.fragment:
        raise JenkinsConfigError("Jenkins controller URL must not include a query string or fragment")
    port = parsed.port if parsed.port is not None else (443 if scheme == "https" else 80)
    path = parsed.path.rstrip("/")
    normalized = urllib.parse.urlunsplit((scheme, parsed.netloc, path, "", ""))
    return normalized, (scheme, parsed.hostname.lower(), port)


def _origin_of(url: str) -> tuple[str, str, int]:
    parsed = urllib.parse.urlsplit(url)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    port = parsed.port if parsed.port is not None else (443 if scheme == "https" else 80)
    return (scheme, host, port)


def _format_context_prefix(job_path: str | None) -> str:
    if not job_path:
        return ""
    segments = [seg for seg in job_path.strip("/").split("/") if seg]
    if len(segments) > MAX_ANCESTOR_DEPTH:
        raise JenkinsConfigError(
            f"Jenkins job path exceeds maximum depth of {MAX_ANCESTOR_DEPTH} segments"
        )
    encoded = [urllib.parse.quote(seg, safe="") for seg in segments]
    return "".join(f"/job/{seg}" for seg in encoded)


class _SameOriginGetRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Redirect handler that rejects cross-origin hops before sending Authorization."""

    def __init__(self, expected_origin: tuple[str, str, int], max_redirects: int) -> None:
        super().__init__()
        self._expected_origin = expected_origin
        self._max_redirects = max_redirects
        self._hop_count = 0

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        self._hop_count += 1
        if self._hop_count > self._max_redirects:
            raise JenkinsRedirectError(
                f"exceeded maximum of {self._max_redirects} HTTP redirects"
            )
        resolved = urllib.parse.urljoin(req.full_url, newurl)
        new_origin = _origin_of(resolved)
        if new_origin != self._expected_origin:
            raise JenkinsRedirectError(
                "rejected cross-origin redirect from Jenkins endpoint without forwarding credentials"
            )
        if code not in (301, 302, 303, 307, 308):
            return None
        new_headers = {
            k: v for k, v in req.header_items() if k.lower() != "content-length"
        }
        return urllib.request.Request(resolved, headers=new_headers, method="GET")


class JenkinsClient:
    """Read-only GET-only client for Jenkins Credentials Plugin REST APIs."""

    def __init__(
        self,
        jenkins_url: str,
        auth: JenkinsAuth,
        *,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        ca_bundle: Path | None = None,
        allow_insecure_http: bool = False,
        max_response_bytes: int = MAX_RESPONSE_BYTES,
        max_redirects: int = MAX_REDIRECTS,
    ) -> None:
        if not (MIN_TIMEOUT_SECONDS <= timeout <= MAX_TIMEOUT_SECONDS):
            raise JenkinsConfigError(
                f"timeout must be between {MIN_TIMEOUT_SECONDS} and {MAX_TIMEOUT_SECONDS} seconds"
            )
        if max_response_bytes <= 0:
            raise JenkinsConfigError("max_response_bytes must be positive")
        self.base_url, self._origin = normalize_jenkins_url(
            jenkins_url, allow_insecure_http=allow_insecure_http
        )
        self._auth = auth
        self.timeout = float(timeout)
        self.max_response_bytes = int(max_response_bytes)
        self.max_redirects = int(max_redirects)
        self._ssl_context = self._build_ssl_context(ca_bundle)

    @staticmethod
    def _build_ssl_context(ca_bundle: Path | None) -> ssl.SSLContext:
        if ca_bundle is None:
            return ssl.create_default_context()
        if not ca_bundle.exists() or not ca_bundle.is_file():
            raise JenkinsConfigError(f"CA bundle not found or not a file: {ca_bundle}")
        try:
            return ssl.create_default_context(cafile=str(ca_bundle))
        except (OSError, ssl.SSLError) as exc:
            raise JenkinsConfigError(f"cannot load CA bundle {ca_bundle}: {exc}") from exc

    def build_endpoint_url(
        self,
        relative_api_path: str,
        *,
        job_path: str | None = None,
        tree: str | None = None,
    ) -> str:
        """Build a context-prefix-aware Jenkins REST API URL."""
        ctx = _format_context_prefix(job_path)
        rel = relative_api_path.lstrip("/")
        url = f"{self.base_url}{ctx}/{rel}"
        if tree is not None:
            query = urllib.parse.urlencode({"tree": tree})
            url = f"{url}?{query}"
        return url

    def _get_json(self, url: str) -> tuple[ApiStatus, dict | None]:
        """Issue a single read-only GET request and parse bounded JSON."""
        handler = _SameOriginGetRedirectHandler(self._origin, self.max_redirects)
        https_handler = urllib.request.HTTPSHandler(context=self._ssl_context)
        opener = urllib.request.build_opener(handler, https_handler)
        request = urllib.request.Request(
            url,
            method="GET",
            headers={
                "Accept": "application/json",
                "Authorization": self._auth.authorization_header(),
            },
        )
        try:
            with opener.open(request, timeout=self.timeout) as response:
                raw = response.read(self.max_response_bytes + 1)
        except JenkinsRedirectError:
            raise
        except urllib.error.HTTPError as exc:
            if exc.code == 401:
                return "unauthorized", None
            if exc.code == 403:
                return "forbidden", None
            if exc.code == 404:
                return "not_found", None
            raise JenkinsTransportError(
                f"Jenkins API request failed with HTTP {exc.code}"
            ) from None
        except urllib.error.URLError as exc:
            reason = exc.reason
            if isinstance(reason, JenkinsRedirectError):
                raise reason from None
            if isinstance(reason, TimeoutError):
                raise JenkinsTransportError("Jenkins API request timed out") from None
            if isinstance(reason, ssl.SSLCertVerificationError):
                raise JenkinsTransportError(
                    f"Jenkins TLS verification failed: {reason.verify_message}"
                ) from None
            if isinstance(reason, ssl.SSLError):
                raise JenkinsTransportError(f"Jenkins TLS error: {reason}") from None
            raise JenkinsTransportError("Jenkins API transport error") from None
        except (TimeoutError, http.client.HTTPException, OSError):
            raise JenkinsTransportError("Jenkins API request failed or timed out") from None

        if len(raw) > self.max_response_bytes:
            raise JenkinsMalformedResponseError(
                f"Jenkins API response exceeded maximum size of {self.max_response_bytes} bytes"
            )
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise JenkinsMalformedResponseError("Jenkins API response is not valid UTF-8") from exc
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as exc:
            raise JenkinsMalformedResponseError("Jenkins API response is not valid JSON") from exc
        if not isinstance(payload, dict):
            raise JenkinsMalformedResponseError("Jenkins API response root must be a JSON object")
        return "ok", payload

    def probe_root_auth(self) -> None:
        """Verify controller authentication and root credentials API availability."""
        url = self.build_endpoint_url("credentials/api/json", tree="stores[displayName,urlName]")
        status, payload = self._get_json(url)
        if status == "unauthorized":
            raise JenkinsAuthError("Jenkins authentication failed (HTTP 401)")
        if status == "forbidden":
            raise JenkinsAuthError("Jenkins authentication lacks root credentials permission (HTTP 403)")
        if status == "not_found":
            raise JenkinsTransportError(
                "Jenkins root credentials endpoint not found (HTTP 404)"
            )
        if payload is None or not isinstance(payload.get("stores"), (dict, list)):
            raise JenkinsMalformedResponseError(
                "Jenkins root credentials response missing valid 'stores' collection"
            )

    def list_stores(self, *, job_path: str | None = None) -> StoreListResult:
        """List allowlisted store metadata at the given job/folder or root context."""
        url = self.build_endpoint_url(
            "credentials/api/json",
            job_path=job_path,
            tree="stores[displayName,urlName]",
        )
        status, payload = self._get_json(url)
        if status == "unauthorized" and not job_path:
            raise JenkinsAuthError("Jenkins authentication failed (HTTP 401)")
        if status != "ok" or payload is None:
            return StoreListResult(status=status)

        if "stores" not in payload or payload["stores"] is None:
            raise JenkinsMalformedResponseError(
                "Jenkins response missing valid 'stores' collection"
            )
        raw_stores = payload["stores"]

        items: list[JenkinsStoreMeta] = []
        if isinstance(raw_stores, dict):
            iterable = [
                (key, val) for key, val in raw_stores.items()
            ]
        elif isinstance(raw_stores, list):
            iterable = [(None, item) for item in raw_stores]
        else:
            raise JenkinsMalformedResponseError("Jenkins 'stores' field must be an object or array")

        if len(iterable) > MAX_STORES:
            raise JenkinsMalformedResponseError(
                f"Jenkins store count exceeds bound of {MAX_STORES}"
            )
        for key, raw_item in iterable:
            if not isinstance(raw_item, dict):
                raise JenkinsMalformedResponseError("Jenkins store entry must be a JSON object")
            filtered = {k: v for k, v in raw_item.items() if k in _ALLOWED_STORE_FIELDS}
            store_id = filtered.get("urlName") or filtered.get("id") or key
            if not isinstance(store_id, str) or not store_id.strip():
                raise JenkinsMalformedResponseError("Jenkins store entry missing valid store ID")
            display_name = sanitize_untrusted_text(filtered.get("displayName"))
            items.append(JenkinsStoreMeta(store_id=store_id.strip(), display_name=display_name))
        return StoreListResult(status="ok", stores=tuple(items))

    def list_domains(
        self,
        store_id: str,
        *,
        job_path: str | None = None,
    ) -> DomainListResult:
        """List allowlisted domain metadata in one store."""
        encoded_store = urllib.parse.quote(store_id, safe="")
        url = self.build_endpoint_url(
            f"credentials/store/{encoded_store}/api/json",
            job_path=job_path,
            tree="domains[urlName,name,description]",
        )
        status, payload = self._get_json(url)
        if status == "unauthorized" and not job_path:
            raise JenkinsAuthError("Jenkins authentication failed (HTTP 401)")
        if status != "ok" or payload is None:
            return DomainListResult(status=status)

        if "domains" not in payload or payload["domains"] is None:
            raise JenkinsMalformedResponseError(
                "Jenkins response missing valid 'domains' collection"
            )
        raw_domains = payload["domains"]
        if isinstance(raw_domains, dict):
            iterable = list(raw_domains.values())
        elif isinstance(raw_domains, list):
            iterable = raw_domains
        else:
            raise JenkinsMalformedResponseError("Jenkins 'domains' field must be an object or array")

        if len(iterable) > MAX_DOMAINS:
            raise JenkinsMalformedResponseError(
                f"Jenkins domain count exceeds bound of {MAX_DOMAINS}"
            )
        domains: list[JenkinsDomainMeta] = []
        for raw_item in iterable:
            if not isinstance(raw_item, dict):
                raise JenkinsMalformedResponseError("Jenkins domain entry must be a JSON object")
            filtered = {k: v for k, v in raw_item.items() if k in _ALLOWED_DOMAIN_FIELDS}
            url_name = filtered.get("urlName")
            if not isinstance(url_name, str) or not url_name:
                raise JenkinsMalformedResponseError("Jenkins domain entry missing valid 'urlName'")
            domains.append(
                JenkinsDomainMeta(
                    url_name=url_name,
                    name=sanitize_untrusted_text(filtered.get("name")),
                    description=sanitize_untrusted_text(filtered.get("description")),
                )
            )
        return DomainListResult(status="ok", domains=tuple(domains))

    def list_domain_credentials(
        self,
        store_id: str,
        domain_url_name: str = "_",
        *,
        job_path: str | None = None,
    ) -> CredentialListResult:
        """List allowlisted credential metadata inside a single store and domain."""
        encoded_store = urllib.parse.quote(store_id, safe="")
        encoded_domain = urllib.parse.quote(domain_url_name, safe="")
        url = self.build_endpoint_url(
            f"credentials/store/{encoded_store}/domain/{encoded_domain}/api/json",
            job_path=job_path,
            tree="credentials[id,typeName,description,displayName,fullName]",
        )
        status, payload = self._get_json(url)
        if status == "unauthorized" and not job_path:
            raise JenkinsAuthError("Jenkins authentication failed (HTTP 401)")
        if status != "ok" or payload is None:
            return CredentialListResult(status=status)

        if "credentials" not in payload or payload["credentials"] is None:
            raise JenkinsMalformedResponseError(
                "Jenkins response missing valid 'credentials' collection"
            )
        raw_creds = payload["credentials"]
        if not isinstance(raw_creds, list):
            raise JenkinsMalformedResponseError("Jenkins 'credentials' field must be an array")
        if len(raw_creds) > MAX_CREDENTIALS:
            raise JenkinsMalformedResponseError(
                f"Jenkins credential count exceeds bound of {MAX_CREDENTIALS}"
            )

        creds: list[JenkinsCredentialMeta] = []
        for raw_item in raw_creds:
            if not isinstance(raw_item, dict):
                raise JenkinsMalformedResponseError("Jenkins credential entry must be a JSON object")
            filtered = {k: v for k, v in raw_item.items() if k in _ALLOWED_CREDENTIAL_FIELDS}
            cred_id = filtered.get("id")
            if not isinstance(cred_id, str) or cred_id == "":
                raise JenkinsMalformedResponseError("Jenkins credential entry missing valid 'id'")
            creds.append(
                JenkinsCredentialMeta(
                    id=cred_id,
                    type_name=sanitize_untrusted_text(filtered.get("typeName")),
                    description=sanitize_untrusted_text(filtered.get("description")),
                    display_name=sanitize_untrusted_text(filtered.get("displayName")),
                    full_name=sanitize_untrusted_text(filtered.get("fullName")),
                )
            )
        return CredentialListResult(status="ok", credentials=tuple(creds))
