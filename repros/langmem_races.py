"""Stock LangMem 0.0.30 on LangGraph's ``InMemoryStore``, no tanglefuzz: three races in
``MemoryStoreManager.ainvoke`` (``create_memory_store_manager``). No network or API
keys: a scripted chat model that takes 10 ms (an LLM call) replaces the provider, and
plain ``asyncio.gather`` runs the calls. Run: ``uv run python repros/langmem_races.py``.
Exits 1 if any race shows (all three do on 0.0.30).

1. langmem #227 case 1 (profile mode): two calls patch different fields of one profile;
   the later ``aput`` of the whole document erases the other field.
2. langmem #227 case 2 (collection mode, cold start): two calls with contradictory facts
   both find no memory and both insert; a search returns both facts.
3. langmem #217, concurrent form: a delete that lands during the model call is undone by
   the manager's ``aput``.
"""

from __future__ import annotations

import asyncio
import re
import sys
from collections.abc import Callable
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.store.memory import InMemoryStore
from langmem import create_memory_store_manager
from pydantic import BaseModel, ConfigDict

NS = ("memories", "alice")
Decide = Callable[[str, list[str]], list[tuple[str, dict[str, Any]]]]


class SlowScriptedModel(BaseChatModel):
    """Replies with the tool calls ``decide(conversation, existing ids)`` returns."""

    decide: Any
    model_config = ConfigDict(arbitrary_types_allowed=True)

    @property
    def _llm_type(self) -> str:
        return "repro-scripted"

    def bind_tools(self, tools: Any, **kwargs: Any) -> SlowScriptedModel:
        return self

    def _generate(self, messages: list[BaseMessage], *a: Any, **k: Any) -> ChatResult:
        raise NotImplementedError

    async def _agenerate(self, messages: list[BaseMessage], *a: Any, **k: Any) -> ChatResult:
        text = "\n".join(str(m.content) for m in messages)
        ids = re.findall(r"<instance id=(\S+) ", text)
        convo = text.rsplit("<session_", 1)[-1]
        calls = self.decide(convo, ids)
        await asyncio.sleep(0.01)  # the LLM call
        message = AIMessage(
            content="",
            tool_calls=[
                {"name": n, "args": args, "id": f"c{i}", "type": "tool_call"}
                for i, (n, args) in enumerate(calls)
            ],
        )
        return ChatResult(generations=[ChatGeneration(message=message)])


def patch(doc_id: str, **fields: Any) -> tuple[str, dict[str, Any]]:
    ops = [{"op": "replace", "path": f"/{k}", "value": v} for k, v in fields.items()]
    return "PatchDoc", {"json_doc_id": doc_id, "planned_edits": "-", "patches": ops}


class Profile(BaseModel):
    name: str | None = None
    city: str | None = None
    employer: str | None = None


def user(text: str) -> dict[str, Any]:
    return {"messages": [{"role": "user", "content": text}]}


async def profile_lost_update() -> bool:
    def decide(convo: str, ids: list[str]) -> list[tuple[str, dict[str, Any]]]:
        change = {"city": "Paris"} if "Paris" in convo else {"employer": "Acme"}
        return [patch(ids[0], **change)]

    store = InMemoryStore()
    await store.aput(
        NS, "profile", {"kind": "Profile", "content": Profile(name="Alice").model_dump()}
    )
    manager = create_memory_store_manager(
        SlowScriptedModel(decide=decide), schemas=[Profile], enable_inserts=False,
        namespace=NS, store=store,
    )  # fmt: skip
    await asyncio.gather(
        manager.ainvoke(user("I live in Paris")), manager.ainvoke(user("I work at Acme"))
    )
    profiles = [d.value["content"] for d in await store.asearch(NS)]
    bad = not (profiles[0]["city"] == "Paris" and profiles[0]["employer"] == "Acme")
    print(f"#227 case 1 profile: {profiles}{'  <- BUG' if bad else ''}")
    return bad


async def cold_start_duplicates() -> bool:
    def decide(convo: str, ids: list[str]) -> list[tuple[str, dict[str, Any]]]:
        fact = "Alice lives in " + ("Paris" if "Paris" in convo else "Berlin")
        return [patch(ids[0], content=fact)] if ids else [("Memory", {"content": fact})]

    store = InMemoryStore()
    manager = create_memory_store_manager(
        SlowScriptedModel(decide=decide), namespace=NS, store=store
    )
    await asyncio.gather(
        manager.ainvoke(user("I live in Paris")),
        manager.ainvoke(user("Actually I moved to Berlin")),
    )
    homes = sorted(d.value["content"]["content"] for d in await store.asearch(NS))
    bad = len(homes) != 1
    print(f"#227 case 2 cold start: {homes}{'  <- BUG' if bad else ''}")
    return bad


async def deleted_memory_resurrected() -> bool:
    def decide(convo: str, ids: list[str]) -> list[tuple[str, dict[str, Any]]]:
        fact = "Alice's home address is 2 Example St"
        return [patch(ids[0], content=fact)] if ids else [("Memory", {"content": fact})]

    store = InMemoryStore()
    old = {"kind": "Memory", "content": {"content": "Alice's home address is 1 Example St"}}
    await store.aput(NS, "address", old)
    manager = create_memory_store_manager(
        SlowScriptedModel(decide=decide), namespace=NS, store=store
    )

    async def forget() -> None:
        await asyncio.sleep(0.005)  # lands during the manager's model call
        await store.adelete(NS, "address")

    await asyncio.gather(manager.ainvoke(user("I moved to 2 Example St")), forget())
    back = await store.aget(NS, "address")
    bad = back is not None
    print(f"#217 delete during update: address={back and back.value}{'  <- BUG' if bad else ''}")
    return bad


async def main() -> int:
    results = [
        await profile_lost_update(),
        await cold_start_duplicates(),
        await deleted_memory_resurrected(),
    ]
    return 1 if any(results) else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
