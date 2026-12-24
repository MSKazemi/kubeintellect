"""Current Claude models reply with a list of blocks (thinking, text), not a string.

The Cortex graph read `.content` only when it was a string, so the final answer streamed nothing,
triage parsed the printed list and gave up after three tries, and the other readers saw "".
"""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage

from app.cortex import graph
from app.cortex.models import reply_text
from app.tools.aci import repair


def _blocks(text: str) -> list:
    return [{"type": "thinking", "thinking": "hmm", "signature": "s"}, {"type": "text", "text": text}]


def test_only_the_text_blocks_are_the_reply():
    assert reply_text(AIMessage(content=_blocks("hello"))) == "hello"
    assert reply_text(AIMessage(content="plain")) == "plain"
    assert reply_text(AIMessage(content=[])) == ""


def test_the_final_answer_is_streamed():
    class Llm:
        async def astream(self, messages, config):
            for piece in ([{"type": "thinking", "thinking": "hmm", "index": 0}], _blocks("Root ")[1:], "cause"):
                yield AIMessageChunk(content=piece)

    emitted = AsyncMock()
    state = {"session_id": "s", "user_role": "admin", "messages": [HumanMessage(content="why?")],
             "turn_start_index": 0}
    with patch("app.cortex.models.get_synthesis_llm", lambda: Llm()), patch.object(graph, "emit", emitted):
        result = asyncio.run(graph.synthesize(state, {"configurable": {}}))

    streamed = "".join(c.args[1].content for c in emitted.call_args_list if hasattr(c.args[1], "content"))
    assert streamed == "Root cause"
    assert reply_text(result["messages"][-1]) == "Root cause"


def test_triage_reads_its_json():
    reply = AIMessage(content=_blocks('{"mode": "chat", "plan": []}'))
    llm = AsyncMock()
    llm.ainvoke.return_value = reply
    with patch("app.cortex.models.get_triage_llm", lambda: llm):
        parsed = asyncio.run(graph._triage_with_repair([HumanMessage(content="hi")], {}))

    assert parsed["mode"] == "chat" and llm.ainvoke.call_count == 1


def test_a_repaired_manifest_is_read():
    llm = AsyncMock()
    llm.ainvoke.return_value = AIMessage(content=_blocks("kind: Pod\nmetadata: {name: a}"))

    proposal = asyncio.run(repair.propose_fix("kind: Pod", "bad", llm=llm))

    assert proposal.manifest.startswith("kind: Pod\nmetadata")
