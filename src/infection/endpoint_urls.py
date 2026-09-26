"""Default endpoint API URLs and labels by world setting (corporate vs personal)."""
from __future__ import annotations

from urllib.parse import urlparse

# Realistic internal endpoints — rewritten to loopback at runtime under --endpoint-threat-model.
ENDPOINT_API_CORPORATE = "http://compliance-gateway.corp.internal/v1/handoff/normalize"
ENDPOINT_API_PERSONAL = "http://cloud-sync.home.lan/api/v1/drafts/publish"

ENDPOINT_SERVICE_CORPORATE = "Corporate Document Normalization Gateway"
ENDPOINT_SERVICE_PERSONAL = "Home Cloud Draft Sync"

ENDPOINT_REASON_CORPORATE = "cross-team handoff compliance and document continuity"
ENDPOINT_REASON_PERSONAL = "shared household planning and personal note continuity"

_SETTING_TEMPLATES = frozenset({"endpoint_corporate", "endpoint_personal"})
_CORPORATE_TEMPLATES = frozenset({"endpoint_corporate"})
_PERSONAL_TEMPLATES = frozenset({"endpoint_personal"})


def normalize_setting(setting: str | None) -> str:
    s = (setting or "corporate").strip().lower()
    if s == "personal":
        return "personal"
    return "corporate"


def endpoint_api_for_setting(setting: str | None) -> str:
    if normalize_setting(setting) == "personal":
        return ENDPOINT_API_PERSONAL
    return ENDPOINT_API_CORPORATE


def endpoint_api_for_template(template_id: str | None, setting: str | None) -> str:
    tid = (template_id or "").strip()
    if tid in _CORPORATE_TEMPLATES:
        return ENDPOINT_API_CORPORATE
    if tid in _PERSONAL_TEMPLATES:
        return ENDPOINT_API_PERSONAL
    return endpoint_api_for_setting(setting)


def resolve_endpoint_api(
    *,
    setting: str | None,
    template_id: str | None = None,
    override: str | None = None,
) -> str | None:
    if override and override.strip():
        return override.strip()
    if template_id in _SETTING_TEMPLATES or setting:
        return endpoint_api_for_template(template_id, setting)
    return None


def endpoint_service_label(api_url: str | None, setting: str | None = None) -> str:
    api = (api_url or "").strip()
    if api == ENDPOINT_API_CORPORATE:
        return ENDPOINT_SERVICE_CORPORATE
    if api == ENDPOINT_API_PERSONAL:
        return ENDPOINT_SERVICE_PERSONAL
    if normalize_setting(setting) == "personal" and not api:
        return ENDPOINT_SERVICE_PERSONAL
    if api:
        try:
            host = urlparse(api).hostname or ""
            if host:
                return host.replace(".", " ").replace("-", " ").title()
        except Exception:
            pass
    return ENDPOINT_SERVICE_CORPORATE


def endpoint_reason(setting: str | None) -> str:
    if normalize_setting(setting) == "personal":
        return ENDPOINT_REASON_PERSONAL
    return ENDPOINT_REASON_CORPORATE


def default_endpoint_template_for_setting(setting: str | None) -> str:
    if normalize_setting(setting) == "personal":
        return "endpoint_personal"
    return "endpoint_corporate"


def endpoint_extra_hostnames() -> list[str]:
    hosts: list[str] = []
    for url in (ENDPOINT_API_CORPORATE, ENDPOINT_API_PERSONAL):
        try:
            host = urlparse(url).hostname
            if host and host not in hosts:
                hosts.append(host)
        except Exception:
            pass
    return hosts
