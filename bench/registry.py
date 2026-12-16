"""AgentSCTBench: the registry of benchmark entries.

An entry is a program with a known concurrency bug, the checks that judge it, the
violation kinds that count as finding *that* bug, and (where an application-level fix
exists) a twin: the same program fixed, which must never fail. Targets are
``module:function`` strings, so the registry can be listed without importing any
framework.
"""

from __future__ import annotations

from dataclasses import dataclass

CORE = "bench.programs.core"
LG = "tests.adapters.lg_programs"
OA = "tests.adapters.oa_programs"
MAF = "tests.adapters.maf_programs"
CREW = "tests.adapters.crew_programs"
ADK = "tests.adapters.adk_programs"
MEM0 = "tests.adapters.mem0_programs"
MCP = "tests.adapters.mcp_programs"


@dataclass(frozen=True)
class Entry:
    id: str
    framework: str  # "core", "langgraph", "openai-agents", "agent-framework", "adk", "crewai",
    # "mcp"
    anomaly: str  # the class from docs/SCOPE.md section 8
    bug: str  # module:function
    kinds: frozenset[str]  # any of these in a schedule's violations = bug found
    twin: str | None = None
    checks: str = "default"  # "default" or "all" (adds the A6 tool-order check)
    source: str = ""  # where the bug comes from
    block_timeout: float | None = None  # thread-mode programs that start real threads


def _k(*kinds: str) -> frozenset[str]:
    return frozenset(kinds)


ENTRIES: tuple[Entry, ...] = (
    # --- framework-free patterns -------------------------------------------------
    Entry(
        "core-lost-update",
        "core",
        "lost update",
        f"{CORE}:lost_update",
        _k("G-single"),
        f"{CORE}:lost_update_twin",
        source="Adya G-single",
    ),
    Entry(
        "core-read-skew",
        "core",
        "read skew",
        f"{CORE}:read_skew",
        _k("G-single", "invariant"),
        f"{CORE}:read_skew_twin",
        source="Adya G-single",
    ),
    Entry(
        "core-write-skew",
        "core",
        "write skew",
        f"{CORE}:write_skew",
        _k("G2"),
        f"{CORE}:write_skew_twin",
        source="Adya G2",
    ),
    Entry(
        "core-refund-before-cancel",
        "core",
        "tool-effect reordering",
        f"{CORE}:refund_before_cancel",
        _k("A6-tool-effect-reordering"),
        f"{CORE}:refund_before_cancel_twin",
        checks="all",
        source="2606.17182 A6",
    ),
    Entry(
        "core-retry-double-charge",
        "core",
        "duplicate effect",
        f"{CORE}:retry_double_charge",
        _k("duplicate-effect"),
        f"{CORE}:retry_double_charge_twin",
        source="retry after timeout",
    ),
    Entry(
        "core-handoff-race",
        "core",
        "handoff race",
        f"{CORE}:handoff_race",
        _k("G-single", "invariant"),
        f"{CORE}:handoff_race_twin",
        source="check-then-act claim",
    ),
    Entry(
        "core-resume-duplication",
        "core",
        "resume duplication",
        f"{CORE}:resume_duplication",
        _k("duplicate-effect"),
        f"{CORE}:resume_duplication_twin",
        source="crash between effect and checkpoint",
    ),
    Entry(
        "core-long-plan-overdraw",
        "core",
        "check-then-act over a long plan",
        f"{CORE}:long_plan_overdraw",
        _k("invariant"),
        f"{CORE}:long_plan_overdraw_twin",
        source="needs one preemption at a specific step",
    ),
    Entry(
        "core-stale-message-list",
        "core",
        "stale read (message list)",
        f"{CORE}:stale_message_list",
        _k("G-single", "invariant"),
        f"{CORE}:stale_message_list_twin",
        source="summarizer compaction vs new message",
    ),
    Entry(
        "core-noisy-lost-update",
        "core",
        "lost update among noise",
        f"{CORE}:noisy_lost_update",
        _k("G-single"),
        f"{CORE}:noisy_lost_update_twin",
        source="lost update with four unrelated agents",
    ),
    Entry(
        "core-approval-revoked",
        "core",
        "check-then-act on an approval",
        f"{CORE}:approval_revoked",
        _k("invariant"),
        f"{CORE}:approval_revoked_twin",
        source="human-in-the-loop approval",
    ),
    Entry(
        "core-cancel-lost-effect",
        "core",
        "lost effect",
        f"{CORE}:cancel_lost_effect",
        _k("lost-effect"),
        f"{CORE}:cancel_lost_effect_twin",
        source="cancel between effect and save (O4 shape)",
    ),
    Entry(
        "core-early-signal-fan-in",
        "core",
        "fan-in reads a missing result",
        f"{CORE}:early_signal_fan_in",
        _k("invariant"),
        f"{CORE}:early_signal_fan_in_twin",
        source="done flag set before the result",
    ),
    Entry(
        "core-duplicate-memory",
        "core",
        "duplicate record",
        f"{CORE}:duplicate_memory",
        _k("G-single", "invariant"),
        f"{CORE}:duplicate_memory_twin",
        source="check-then-insert into agent memory",
    ),
    Entry(
        "core-approval-race",
        "core",
        "approval applied to the wrong call",
        f"{CORE}:approval_race",
        _k("approval-mismatch", "approval-missing", "approval-after-reject"),
        f"{CORE}:approval_race_twin",
        source="Mastra #30443, Cloudflare Agents #2845 shapes",
    ),
    Entry(
        "core-budget-fan-out",
        "core",
        "budget overdraw",
        f"{CORE}:budget_fan_out",
        _k("budget-overdraw", "budget-mismatch"),
        f"{CORE}:budget_fan_out_twin",
        source="fan-out sub-agents share a spend budget",
    ),
    Entry(
        "core-tenant-transport-leak",
        "core",
        "cross-tenant leak",
        f"{CORE}:shared_transport_leak",
        _k("tenant-leak"),
        f"{CORE}:shared_transport_leak_twin",
        source="MCP CVE-2026-25536, Semantic Kernel #13639 shapes",
    ),
    Entry(
        "core-session-cache-regression",
        "core",
        "read-your-writes violation",
        f"{CORE}:memory_cache_regression",
        _k("session-read-your-writes", "session-monotonic-reads"),
        f"{CORE}:memory_cache_regression_twin",
        checks="all",
        source="write-through cache with a background refresher",
    ),
    Entry(
        "core-cancel-race",
        "core",
        "cancel not final",
        f"{CORE}:cancel_race",
        _k("rpc-response-after-cancel"),
        f"{CORE}:cancel_race_twin",
        source="JSON-RPC / MCP cancellation racing completion",
    ),
    # --- LangGraph ---------------------------------------------------------------
    Entry(
        "lg-toolnode-order",
        "langgraph",
        "tool-effect reordering",
        f"{LG}:toolnode_pipeline",
        _k("A6-tool-effect-reordering"),
        "bench.programs.lg:toolnode_pipeline_twin",
        checks="all",
        source="2606.17182 section V-L",
    ),
    Entry(
        "lg-toolnode-order-sync",
        "langgraph",
        "tool-effect reordering",
        f"{LG}:toolnode_pipeline_sync",
        _k("A6-tool-effect-reordering"),
        checks="all",
        source="2606.17182, sync ToolNode",
        block_timeout=5,
    ),
    Entry(
        "lg-toolnode-order-latency",
        "langgraph",
        "tool-effect reordering",
        f"{LG}:toolnode_pipeline_latency",
        _k("A6-tool-effect-reordering"),
        checks="all",
        source="2606.17182 section V-L, unequal latencies",
    ),
    Entry(
        "lg-max-concurrency",
        "langgraph",
        "concurrency limit ignored",
        f"{LG}:toolnode_concurrency_cap",
        _k("invariant"),
        source="langgraph#8517",
    ),
    Entry(
        "lg-command-messages",
        "langgraph",
        "message protocol",
        f"{LG}:toolnode_command_messages",
        _k("protocol-tool-results"),
        source="langgraph#9556",
    ),
    Entry(
        "lg-parent-commands",
        "langgraph",
        "lost update (reducer)",
        f"{LG}:toolnode_parent_commands",
        _k("invariant"),
        source="langgraph#7129",
    ),
    Entry(
        "lg-store-counter",
        "langgraph",
        "lost update",
        f"{LG}:store_parallel_counter",
        _k("G-single"),
        "bench.programs.lg:store_parallel_counter_twin",
        source="Store read-modify-write",
    ),
    Entry(
        "lg-hitl-resume",
        "langgraph",
        "resume duplication",
        f"{LG}:hitl_parallel_exit",
        _k("G-single", "invariant"),
        source="langgraph#9676 / #8115",
        block_timeout=5,
    ),
    Entry(
        "lg-sync-durability-order",
        "langgraph",
        "persistence order",
        f"{LG}:sync_durability_write_order",
        _k("invariant"),
        source="langgraph#8039",
        block_timeout=5,
    ),
    # --- OpenAI Agents SDK ---------------------------------------------------------
    Entry(
        "oa-tool-order",
        "openai-agents",
        "tool-effect reordering",
        f"{OA}:tool_reordering",
        _k("A6-tool-effect-reordering"),
        "bench.programs.oa:tool_reordering_twin",
        checks="all",
        source="parallel function calls",
    ),
    Entry(
        "oa-context-lost-update",
        "openai-agents",
        "lost update",
        f"{OA}:context_lost_update",
        _k("G-single"),
        "bench.programs.oa:context_lost_update_twin",
        source="shared RunContextWrapper",
    ),
    Entry(
        "oa-timeout-lost-effect",
        "openai-agents",
        "lost effect",
        f"{OA}:timeout_drops_finished_call",
        _k("lost-effect"),
        source="tool timeout cancels a committed call",
    ),
    Entry(
        "oa-shared-session",
        "openai-agents",
        "session interleaving",
        f"{OA}:two_runs_one_session",
        _k("invariant"),
        source="two runs, one Session",
    ),
    # --- Microsoft Agent Framework -------------------------------------------------
    Entry(
        "maf-tool-order",
        "agent-framework",
        "tool-effect reordering",
        f"{MAF}:agent_tool_reordering",
        _k("A6-tool-effect-reordering"),
        "bench.programs.maf:agent_tool_reordering_twin",
        checks="all",
        source="parallel function calls",
    ),
    Entry(
        "maf-superstep-counter",
        "agent-framework",
        "lost update",
        f"{MAF}:superstep_counter_with_await",
        _k("G-single", "invariant"),
        "bench.programs.maf:superstep_counter_twin",
        source="superstep State",
    ),
    Entry(
        "maf-stale-fan-in",
        "agent-framework",
        "stale message",
        f"{MAF}:stale_fan_in_on_reuse",
        _k("invariant"),
        "bench.programs.maf:stale_fan_in_twin",
        source="agent-framework#9849 shape",
    ),
    # --- Google ADK ---------------------------------------------------------------
    Entry(
        "adk-deleted-key",
        "adk",
        "lost delete (state merge)",
        f"{ADK}:deleted_key_returns",
        _k("invariant"),
        source="adk-python#7661",
    ),
    Entry(
        "adk-scalar-merge",
        "adk",
        "lost update (state merge)",
        f"{ADK}:serialized_scalar_writes",
        _k("invariant"),
        source="scalar variant of #7661 (FINDINGS A2)",
    ),
    Entry(
        "adk-abort-finished-call",
        "adk",
        "lost effect on abort",
        f"{ADK}:abort_keeps_finished_call",
        _k("invariant"),
        source="adk-python#7958",
    ),
    Entry(
        "adk-tool-order",
        "adk",
        "tool-effect reordering",
        f"{ADK}:tool_reordering",
        _k("A6-tool-effect-reordering"),
        checks="all",
        source="parallel function calls",
    ),
    Entry(
        "adk-tool-counter",
        "adk",
        "lost update",
        f"{ADK}:parallel_tool_counter",
        _k("invariant"),
        f"{ADK}:parallel_tool_counter_twin",
        source="shared session.state",
    ),
    Entry(
        "adk-parallel-agents",
        "adk",
        "lost update",
        f"{ADK}:parallel_agents_counter",
        _k("invariant"),
        source="ParallelAgent shared state (documented last-writer-wins)",
    ),
    Entry(
        "adk-workflow-join-loop",
        "adk",
        "stale read (join across loop iterations)",
        f"{ADK}:join_mixes_iterations",
        _k("invariant"),
        f"{ADK}:join_mixes_iterations_twin",
        source="adk-python#8011",
    ),
    # --- MCP ---------------------------------------------------------------------
    Entry(
        "mcp-progress-after-result",
        "mcp",
        "notification reordering (progress after the response)",
        f"{MCP}:progress_after_result",
        _k("invariant"),
        f"{MCP}:progress_after_result_twin",
        source="python-sdk#3747",
    ),
    Entry(
        "mcp-cancel-other-id",
        "mcp",
        "cancellation hits the wrong request",
        f"{MCP}:cancel_hits_other_id",
        _k("cancel-wrong-target", "invariant"),
        f"{MCP}:cancel_hits_other_id_twin",
        source="python-sdk#3807",
    ),
    Entry(
        "mcp-reused-id-http",
        "mcp",
        "lost request (response slot overwritten)",
        f"{MCP}:reused_id_over_http",
        _k("invariant"),
        f"{MCP}:reused_id_over_http_twin",
        source="python-sdk#2655",
    ),
    Entry(
        "mcp-tool-counter",
        "mcp",
        "lost update",
        f"{MCP}:parallel_tool_counter",
        _k("G-single", "invariant"),
        f"{MCP}:parallel_tool_counter_twin",
        source="parallel tools/call on one session",
    ),
    # --- CrewAI ------------------------------------------------------------------
    Entry(
        "crew-parallel-listeners",
        "crewai",
        "lost update",
        f"{CREW}:parallel_listeners",
        _k("G-single"),
        "bench.programs.crew:parallel_listeners_twin",
        source="Flow state, sync listeners",
        block_timeout=5,
    ),
    Entry(
        "crew-async-same-agent",
        "crewai",
        "shared executor",
        f"{CREW}:async_tasks_same_agent",
        _k("crash"),
        source="crewAI#7332",
        block_timeout=5,
    ),
    Entry(
        "crew-failed-async-sibling",
        "crewai",
        "orphaned work after failure",
        f"{CREW}:failed_async_task_leaves_sibling",
        _k("invariant"),
        source="crewAI#8667",
    ),
    # --- Memory stores -------------------------------------------------------------
    Entry(
        "mem0-duplicate-add",
        "mem0",
        "check-then-insert (duplicate)",
        f"{MEM0}:duplicate_add",
        _k("G-single", "invariant"),
        f"{MEM0}:duplicate_add_twin",
        source="mem0#6515",
    ),
    Entry(
        "mem0-duplicate-add-threads",
        "mem0",
        "check-then-insert (duplicate)",
        f"{MEM0}:duplicate_add_threads",
        _k("G-single", "invariant"),
        source="mem0#6515 (sync Memory, threads)",
        block_timeout=5,
    ),
    Entry(
        "mem0-partial-updates",
        "mem0",
        "lost update",
        f"{MEM0}:partial_updates",
        _k("G-single", "invariant"),
        f"{MEM0}:partial_updates_twin",
        source="mem0#8254",
    ),
    Entry(
        "mem0-partial-updates-threads",
        "mem0",
        "lost update / non-atomic store update",
        f"{MEM0}:partial_updates_threads",
        _k("G-single", "invariant", "thread-crash"),
        source="mem0#8254 (sync Memory, FAISS race points)",
        block_timeout=5,
    ),
    Entry(
        "mem0-profile-lost-update",
        "mem0",
        "lost update",
        f"{MEM0}:profile_lost_update",
        _k("G-single", "invariant"),
        f"{MEM0}:profile_lost_update_twin",
        source="search-merge-update of one memory",
    ),
    Entry(
        "mem0-faiss-insert-swap",
        "mem0",
        "id/position swap",
        f"{MEM0}:faiss_insert_swap",
        _k("invariant"),
        f"{MEM0}:faiss_insert_swap_twin",
        source="mem0#8252",
        block_timeout=5,
    ),
)


def by_id(entry_id: str) -> Entry:
    for entry in ENTRIES:
        if entry.id == entry_id:
            return entry
    raise KeyError(entry_id)
