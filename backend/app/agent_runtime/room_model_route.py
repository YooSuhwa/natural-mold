"""Physical provider endpoints admitted for a room's registered model."""

from app.agent_runtime.lease_google_transport import GOOGLE_CANONICAL_BASE_URL
from app.agent_runtime.lease_owned_model_client import ANTHROPIC_CANONICAL_BASE_URL
from app.agent_runtime.model_provider_registry import _OPENAI_FAMILY_BASE_URLS


def room_model_base_url(provider: str, base_url: str | None) -> str | None:
    if base_url:
        return base_url
    if provider == "google":
        return GOOGLE_CANONICAL_BASE_URL
    if provider == "anthropic":
        return ANTHROPIC_CANONICAL_BASE_URL
    return _OPENAI_FAMILY_BASE_URLS.get(provider)
