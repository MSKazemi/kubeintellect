"""LLM factory — returns a configured chat model based on LLM_PROVIDER setting."""
from __future__ import annotations

import logging
import os
import re
from functools import lru_cache
from typing import Any

from langchain_core.language_models import BaseChatModel
from pydantic import SecretStr

from app.core.config import is_openai_api, settings, v2_provider_refusal

logger = logging.getLogger(__name__)


#: Sent as the bearer token to a `local` endpoint when OPENAI_API_KEY is unset. Not a secret.
LOCAL_LLM_PLACEHOLDER_KEY = "kubeintellect-local"


def _secret(value: str | None) -> SecretStr | None:
    """Wrap an API key so it is never rendered by a repr/traceback of the client."""
    return SecretStr(value) if value else None

# Resolved once at import time so the ImportError warning fires only on startup,
# not on every request.  None = not yet resolved, False = unavailable.
_LangfuseCallbackHandler: type[Any] | None | bool = None


def _resolve_langfuse() -> type[Any] | None:
    global _LangfuseCallbackHandler
    if _LangfuseCallbackHandler is not None:
        return None if _LangfuseCallbackHandler is False else _LangfuseCallbackHandler  # type: ignore[return-value]
    try:
        from langfuse.langchain import CallbackHandler
        _LangfuseCallbackHandler = CallbackHandler
        return CallbackHandler
    except ImportError:
        logger.warning("LANGFUSE_ENABLED=true but 'langfuse' is not installed. Run: uv add langfuse")
        _LangfuseCallbackHandler = False
        return None


def get_langfuse_callbacks() -> list[Any]:
    """Return [CallbackHandler()] if Langfuse tracing is enabled, else [].

    The Langfuse SDK reads LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY / LANGFUSE_BASE_URL
    from the environment automatically.  Session ID is passed via LangChain run metadata
    (key: "langfuse_session_id") — see get_langfuse_run_metadata().
    """
    if not settings.LANGFUSE_ENABLED:
        return []
    if not settings.LANGFUSE_PUBLIC_KEY or not settings.LANGFUSE_SECRET_KEY:
        logger.warning("LANGFUSE_ENABLED=true but PUBLIC_KEY or SECRET_KEY is missing — tracing disabled.")
        return []
    CallbackHandler = _resolve_langfuse()
    if CallbackHandler is None:
        return []
    # The Langfuse SDK reads credentials from os.environ, not from constructor args.
    # Pydantic BaseSettings populates Python attributes but not os.environ, so bridge here.
    os.environ["LANGFUSE_PUBLIC_KEY"] = settings.LANGFUSE_PUBLIC_KEY or ""
    os.environ["LANGFUSE_SECRET_KEY"] = settings.LANGFUSE_SECRET_KEY or ""
    # LANGFUSE_HOST is deprecated in the SDK in favour of LANGFUSE_BASE_URL. It is still set,
    # even when empty: the SDK falls back to Langfuse Cloud only when the variable is *absent*,
    # and an unconfigured server must not send cluster data there.
    os.environ["LANGFUSE_HOST"]       = settings.LANGFUSE_HOST or ""
    # A LANGFUSE_BASE_URL the operator set already wins inside the SDK; leave it alone.
    if settings.LANGFUSE_HOST and not os.environ.get("LANGFUSE_BASE_URL"):
        os.environ["LANGFUSE_BASE_URL"] = settings.LANGFUSE_HOST
    _stamp_otel_identity()
    return [CallbackHandler()]


def _stamp_otel_identity() -> None:
    """Say which deployment a trace came from.

    Langfuse traces through OpenTelemetry, and an OTel resource with no attributes set reports
    `service.name = "unknown_service"`. Every trace this server has ever emitted carried that,
    plus a `service.instance.id` that is a fresh UUID per process — so a shared Langfuse project
    collecting from several clusters holds traces that cannot be attributed to any of them, and
    the only way to guess which deployment produced one is the timestamp.

    That failed concretely. A multi-cluster campaign tried to attribute traces to a run by time
    window and got the wrong lane's traces: two lanes overlapped in wall-clock time on different
    clusters, both wrote to one project, and nothing in the trace could tell them apart. The
    counts looked entirely plausible.

    `setdefault`, not assignment: an operator who has set OTEL_SERVICE_NAME or
    OTEL_RESOURCE_ATTRIBUTES for their own collector means it, and this must not overwrite them.
    These are read when the SDK builds its resource, so they are stamped before the first handler
    is constructed; a provider already initialised by something else keeps its own resource.
    """
    os.environ.setdefault("OTEL_SERVICE_NAME", "kubeintellect")
    attrs = [f"service.name={os.environ.get('OTEL_SERVICE_NAME', 'kubeintellect')}"]
    if settings.KI_VERSION:
        attrs.append(f"service.version={settings.KI_VERSION}")
    if settings.CLUSTER_ID:
        # The one field that makes a trace attributable to a cluster in a shared project.
        attrs.append(f"kubeintellect.cluster_id={settings.CLUSTER_ID}")
    os.environ.setdefault("OTEL_RESOURCE_ATTRIBUTES", ",".join(attrs))


def get_langfuse_run_metadata(session_id: str) -> dict:
    """Return metadata dict to inject session_id into a LangChain/LangGraph run.

    Langfuse picks up 'langfuse_session_id' from LangChain run metadata and
    attaches it to the trace, making it queryable by session. It also reads
    'langfuse_tags' — we stamp version:<KI_VERSION> so the shared Langfuse project
    can break cost/tokens down per KubeIntellect version.
    """
    metadata: dict = {"langfuse_session_id": session_id}
    if settings.KI_VERSION:
        metadata["langfuse_tags"] = [f"version:{settings.KI_VERSION}"]
    return metadata


def _make_azure(deployment: str, temperature: float | None = None, max_tokens: int = 4096, streaming: bool = True) -> BaseChatModel:
    from langchain_openai import AzureChatOpenAI
    temperature = settings.LLM_TEMPERATURE if temperature is None else temperature
    endpoint = settings.AZURE_OPENAI_ENDPOINT or ""
    if endpoint and not endpoint.startswith(("http://", "https://")):
        logger.warning(
            f"AZURE_OPENAI_ENDPOINT '{endpoint}' has no protocol — prepending https://. "
            "Set AZURE_OPENAI_ENDPOINT=https://... in ~/.kubeintellect/.env to silence this."
        )
        endpoint = f"https://{endpoint}"
    if not endpoint:
        raise RuntimeError(
            "AZURE_OPENAI_ENDPOINT is not set. Run 'kubeintellect init' or set it in ~/.kubeintellect/.env"
        )
    return AzureChatOpenAI(
        azure_deployment=deployment,
        azure_endpoint=endpoint,
        api_key=_secret(settings.AZURE_OPENAI_API_KEY),
        api_version=settings.AZURE_OPENAI_API_VERSION,
        temperature=temperature,
        # `max_completion_tokens` is the public alias of the `max_tokens` field in
        # langchain-openai ≥1.x; both set the same value, the alias is the typed one.
        max_completion_tokens=max_tokens,
        streaming=streaming,
        disable_streaming=not streaming,
    )


_NO_REASONING_FOR_TOOLS = re.compile(r"gpt-6-(sol|luna)(-\d{4}-\d{2}-\d{2})?")

_RESPONSES_API_FOR_TOOLS = re.compile(r"gpt-6\.(1-terra|2-sol)(-\d{4}-\d{2}-\d{2})?")


def _openai_model_options(model: str) -> dict[str, Any]:
    """Client options a model needs on OpenAI's own API, and nowhere else.

    GPT-6 Sol and Luna call functions through Chat Completions only with reasoning off
    (https://developers.openai.com/api/docs/guides/latest-model/gpt-6-astra). Left alone,
    langchain-openai moves a tool-bound request to the Responses API and keeps sending
    `temperature`. Another OpenAI-compatible server is not sent a parameter it may reject.
    """
    if settings.LLM_PROVIDER != "openai" or not is_openai_api(settings.OPENAI_BASE_URL):
        return {}
    if _RESPONSES_API_FOR_TOOLS.fullmatch(model):
        return {"use_responses_api": True}
    if _NO_REASONING_FOR_TOOLS.fullmatch(model):
        return {"reasoning_effort": "none", "use_responses_api": False}
    return {}


def _make_openai(model: str, temperature: float | None = None, max_tokens: int = 4096, streaming: bool = True) -> BaseChatModel:
    from langchain_openai import ChatOpenAI
    model_options = _openai_model_options(model)
    if model_options.get("use_responses_api"):
        temperature = None
    else:
        temperature = settings.LLM_TEMPERATURE if temperature is None else temperature
    api_key = settings.OPENAI_API_KEY
    if settings.LLM_PROVIDER == "local":
        if not settings.OPENAI_BASE_URL:
            # Settings fills this in; reaching here empty means something cleared it, and an
            # empty base URL is api.openai.com -- exactly where `local` promises data never goes.
            raise RuntimeError(
                "LLM_PROVIDER=local but OPENAI_BASE_URL is empty. Set it to your server's "
                "OpenAI-compatible URL, e.g. OPENAI_BASE_URL=http://localhost:11434/v1 (Ollama)."
            )
        # Ollama, LM Studio and an unauthenticated vLLM need no key, but the OpenAI client
        # refuses to start without one. A vLLM started with --api-key reads OPENAI_API_KEY.
        api_key = api_key or LOCAL_LLM_PLACEHOLDER_KEY
    return ChatOpenAI(
        model=model,
        api_key=_secret(api_key),
        base_url=settings.OPENAI_BASE_URL or None,  # OpenAI-compatible providers (Qwen/DashScope, LiteLLM, local); None → api.openai.com
        temperature=temperature,
        max_completion_tokens=max_tokens,  # public alias of `max_tokens` — see _make_azure
        streaming=streaming,
        disable_streaming=not streaming,
        **model_options,
    )


def _refuse_unsupported_provider() -> None:
    """Never fall through to the OpenAI-compatible client for a provider it does not serve.

    The fall-through is what sent `LLM_PROVIDER=anthropic` cluster data to OpenAI (#192).
    Checked on every build, not only at startup, so no caller can obtain a V2 client for a
    configuration the startup check would have refused. Anthropic is refused even with
    CORTEX_V4_ENABLED=true: the Cortex graph builds its own Anthropic client
    (app.cortex.models), so reaching this factory then is a caller bug, not a reason to
    hand back an OpenAI client.
    """
    if settings.LLM_PROVIDER == "anthropic":
        raise RuntimeError(
            v2_provider_refusal(settings)
            or "LLM_PROVIDER=anthropic: the V2 model factory has no Anthropic backend and "
            "will not substitute an OpenAI client. With CORTEX_V4_ENABLED=true, models "
            "come from app.cortex.models; this call is a bug in its caller."
        )


@lru_cache(maxsize=4)
def _coordinator_llm() -> BaseChatModel:
    _refuse_unsupported_provider()
    if settings.LLM_PROVIDER == "azure":
        return _make_azure(settings.AZURE_COORDINATOR_DEPLOYMENT, max_tokens=4096)
    return _make_openai(settings.OPENAI_COORDINATOR_MODEL, max_tokens=4096)


@lru_cache(maxsize=4)
def _subagent_llm() -> BaseChatModel:
    _refuse_unsupported_provider()
    if settings.LLM_PROVIDER == "azure":
        return _make_azure(settings.AZURE_SUBAGENT_DEPLOYMENT, max_tokens=2048)
    return _make_openai(settings.OPENAI_SUBAGENT_MODEL, max_tokens=2048)


def get_coordinator_llm() -> BaseChatModel:
    """Full-capability model for coordinator and synthesizer."""
    return _coordinator_llm()


def get_subagent_llm() -> BaseChatModel:
    """Faster/cheaper model for parallel RCA subagents."""
    return _subagent_llm()
