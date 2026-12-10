"""Tool registry — single import point for all agent tools."""
from langchain_core.tools import BaseTool

from app.core.config import settings
from app.tools.helm_tool import run_helm
from app.tools.kubectl_tool import run_kubectl
from app.tools.loki_tool import query_loki
from app.tools.prometheus_tool import query_prometheus
from app.tools.tempo_tool import query_tempo


def build_tools() -> list[BaseTool]:
    """The tools this install offers. Trace reading exists only where Tempo is configured."""
    tools: list[BaseTool] = [run_kubectl, run_helm, query_prometheus, query_loki]
    if settings.TEMPO_URL.strip():
        tools.append(query_tempo)
    return tools


ALL_TOOLS = build_tools()
