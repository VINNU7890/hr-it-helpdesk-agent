"""LangGraph StateGraph orchestrating the Acme Corp HR/IT Helpdesk Agent.

Graph flow:
    START -> input_guardrail -> (router)
        ├── blocked / greeting -> output_guardrail -> END
        ├── ticket             -> execute_ticket   -> synthesize -> output_guardrail -> END
        ├── mcp                -> execute_mcp      -> synthesize -> output_guardrail -> END
        ├── rag                -> execute_rag      -> synthesize -> output_guardrail -> END
        └── hybrid             -> execute_rag      -> execute_mcp -> synthesize -> output_guardrail -> END

Both text chat and voice endpoints execute `run_helpdesk_agent()` so identical
guardrails, PII redaction, and topic scoping apply on every channel.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any, Literal, TypedDict

from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field

from app.config import get_settings
from app.guardrails import (
    apply_output_guardrails,
    check_input_guardrails,
)
from app.mcp_client import call_mcp_tool
from app.rag import PolicyChunk, get_rag_store


EMPLOYEE_ID_RE = re.compile(r"\b(E\d{3})\b", re.IGNORECASE)

# High-specificity benefit/topic terms that must actually appear in retrieved policy docs
# to prevent false-positive RAG answers (e.g., "pet insurance" matching "health insurance").
UNCOVERED_TOPIC_TERMS = {
    "pet", "sabbatical", "childcare", "daycare", "401k", "pension", "esop",
    "equity", "stock", "rsu", "commuter", "parking", "bicycle", "car",
    "relocation", "visa", "sponsorship", "tuition", "alumni", "bonus",
    "cryptocurrency", "mars", "laundry", "massage", "nap", "dog", "cat",
}

TICKET_INTENT_RE = re.compile(
    r"\b(create|open|file|log|raise|submit)\b.{0,30}\b(ticket|request|issue|incident)\b",
    re.IGNORECASE,
)

MCP_PROFILE_RE = re.compile(
    r"\b(profile|who is|department|role|title|manager|office|location|work mode|hire date|status)\b",
    re.IGNORECASE,
)
MCP_LEAVE_RE = re.compile(
    r"\b(leave|pto|vacation|time off|sick|personal|days? left|remaining|balance|carry\s?over)\b",
    re.IGNORECASE,
)
MCP_ASSET_RE = re.compile(
    r"\b(asset|assets|laptop|macbook|thinkpad|dell|monitor|yubikey|hardware|serial|warranty|device|assigned)\b",
    re.IGNORECASE,
)
MCP_TICKET_LIST_RE = re.compile(
    r"\b(tickets?|open tickets?|existing tickets?|my tickets?|ticket status|tkt-\d+)\b",
    re.IGNORECASE,
)
DEPT_LIST_RE = re.compile(
    r"\b(list departments|all departments|how many employees|headcount|department breakdown|departments)\b",
    re.IGNORECASE,
)


class HelpdeskState(TypedDict, total=False):
    query: str
    sanitized_query: str
    channel: str
    input_guardrail: dict[str, Any]
    route: str
    employee_id: str | None
    rag_chunks: list[dict[str, Any]]
    mcp_calls: list[dict[str, Any]]
    ticket_created: dict[str, Any] | None
    answer: str
    sources: list[dict[str, Any]]
    answerable: bool
    output_redactions: list[dict[str, Any]]
    provider_mode: str


class AgentResponse(BaseModel):
    query: str
    sanitized_query: str
    channel: str
    route: str
    answer: str
    answerable: bool
    guardrail_action: str
    guardrail_allowed: bool
    guardrail_reason: str = ""
    matched_rules: list[str] = Field(default_factory=list)
    redactions: list[dict[str, Any]] = Field(default_factory=list)
    sources: list[dict[str, Any]] = Field(default_factory=list)
    mcp_calls: list[dict[str, Any]] = Field(default_factory=list)
    ticket_created: dict[str, Any] | None = None
    provider_mode: str = "deterministic"


# ---------------------------------------------------------------------------
# Intent & Parameter Helpers
# ---------------------------------------------------------------------------
def _extract_employee_id(text: str) -> str | None:
    m = EMPLOYEE_ID_RE.search(text)
    return m.group(1).upper() if m else None


def _parse_ticket_params(text: str, employee_id: str | None) -> dict[str, str]:
    lower = text.lower()
    category = "HR" if any(k in lower for k in ["leave", "pto", "payroll", "benefit", "insurance", "hr ", "onboarding", "offboarding", "stipend", "reimbursement"]) else "IT"

    priority = "medium"
    if any(k in lower for k in ["lost laptop", "stolen", "breach", "critical", "outage", "urgent", "security incident"]):
        priority = "critical"
    elif any(k in lower for k in ["high priority", "high", "locked out", "broken", "dead laptop", "cannot login", "can't login", "blocked", "lost mfa"]):
        priority = "high"
    elif any(k in lower for k in ["low priority", "low", "minor", "cosmetic", "general question"]):
        priority = "low"

    # Extract subject from after ":" / "for" / "about" / "saying"
    subject = text
    for sep in [":", " - ", " about ", " for issue ", " saying "]:
        if sep in text:
            candidate = text.split(sep, 1)[1].strip()
            if len(candidate) >= 5:
                subject = candidate
                break
    else:
        cleaned = re.sub(
            r"(?i)^(please\s+)?(create|open|file|log|raise|submit)\s+(a|an)?\s*(critical|high|medium|low)?\s*(priority\s+)?(it|hr)?\s*(helpdesk\s+)?ticket\s*(for\s+E\d{3})?\s*",
            "",
            text,
        ).strip(" .:-")
        if len(cleaned) >= 5:
            subject = cleaned

    subject = subject[:120].strip()
    if not subject:
        subject = f"{category} support request"
    subject = subject[0].upper() + subject[1:]

    return {
        "employee_id": employee_id or "E102",
        "category": category,
        "priority": priority,
        "subject": subject,
        "description": text,
    }


def _classify_route(sanitized_query: str, employee_id: str | None) -> str:
    if TICKET_INTENT_RE.search(sanitized_query):
        return "ticket"

    wants_dept = bool(DEPT_LIST_RE.search(sanitized_query))
    wants_mcp_entity = bool(employee_id) and bool(
        MCP_PROFILE_RE.search(sanitized_query)
        or MCP_LEAVE_RE.search(sanitized_query)
        or MCP_ASSET_RE.search(sanitized_query)
        or MCP_TICKET_LIST_RE.search(sanitized_query)
    )
    wants_mcp = wants_dept or wants_mcp_entity

    # Check if query also asks a general policy question
    policy_cues = re.search(
        r"\b(policy|rule|rules|how many days do|carry\s?over|stipend|reimburs|sla|refresh|parental|bereavement|jury|notice|password|mfa|1password|phish|vpn|globalprotect|sleep mode|lost|stolen|onboarding|offboarding|insurance|wellness|l&d|learning|referral|remote|hybrid|core hours|doctor'?s note|medical certificate|pet|sabbatical|401k|childcare)\b",
        sanitized_query,
        re.IGNORECASE,
    )
    if wants_mcp and policy_cues and not re.search(r"\b(how many leave days does|leave balance for|what assets|tickets for|who is)\b", sanitized_query, re.IGNORECASE):
        return "hybrid"
    if wants_mcp and re.search(r"\b(policy|eligible|refresh|carry\s?over|sla|when does|doctor'?s note|troubleshoot|fix|disconnect)\b", sanitized_query, re.IGNORECASE):
        return "hybrid"
    if wants_mcp:
        return "mcp"
    return "rag"


def _check_policy_grounding(query: str, chunks: list[dict[str, Any]]) -> bool:
    if not chunks:
        return False
    combined_text = " ".join(c["text"].lower() for c in chunks)
    query_words = set(re.findall(r"[a-z0-9]+", query.lower()))
    suspicious_hits = query_words & UNCOVERED_TOPIC_TERMS
    for term in suspicious_hits:
        # Special case: "car" vs "carry"; regex guarantees exact word match
        if not re.search(rf"\b{re.escape(term)}\b", combined_text):
            return False
    return True


def _strip_heading_line(chunk_text: str) -> str:
    lines = chunk_text.splitlines()
    return "\n".join(lines[1:]).strip() if len(lines) > 1 else chunk_text.strip()


# ---------------------------------------------------------------------------
# Deterministic Evidence Synthesizer (zero hallucination, strict citations)
# ---------------------------------------------------------------------------
def _synthesize_deterministic(state: HelpdeskState) -> tuple[str, bool]:
    query = state.get("sanitized_query", "")
    route = state.get("route", "rag")
    mcp_calls = state.get("mcp_calls", [])
    chunks = state.get("rag_chunks", [])
    ticket = state.get("ticket_created")

    parts: list[str] = []
    answerable = True

    if route == "ticket" and ticket:
        if ticket.get("created"):
            parts.append(
                f"I have created helpdesk ticket **{ticket['ticket_id']}** for **{ticket['full_name']} ({ticket['employee_id']})**.\n"
                f"- **Category:** {ticket['category']}\n"
                f"- **Priority:** {ticket['priority'].title()}\n"
                f"- **Subject:** {ticket['subject']}\n"
                f"- **Status:** {ticket['status']}\n"
                f"- **Database:** `{ticket.get('backend', 'mcp')}`"
            )
            if state.get("input_guardrail", {}).get("redactions"):
                parts.append(
                    "_Note: Sensitive PII detected in your request was automatically redacted before saving the ticket (per IT-POL-002)._"
                )
            return "\n\n".join(parts), True
        return f"I could not create the ticket: {ticket.get('error', 'unknown error')}.", False

    # Format MCP results
    for call in mcp_calls:
        tool = call["tool"]
        res = call["result"]
        if not res or res.get("error"):
            parts.append(res.get("error", f"Could not retrieve data from `{tool}`."))
            answerable = False
            continue

        if tool == "get_leave_balance" and res.get("found"):
            parts.append(
                f"**{res['full_name']} ({res['employee_id']})** — {res['leave_year']} Leave Balance:\n"
                f"- **Annual Leave:** **{res['annual_remaining_total']} days remaining** "
                f"({res['annual_remaining_current_year']} from {res['annual_total']} annual − {res['annual_used']} used, "
                f"plus {res['carry_over']} carry-over day(s) expiring March 31)\n"
                f"- **Sick Leave:** **{res['sick_remaining']} days remaining** ({res['sick_used']} of {res['sick_total']} used)\n"
                f"- **Personal Days:** **{res['personal_remaining']} days remaining** ({res['personal_used']} of {res['personal_total']} used)\n"
                f"- **Total Remaining (all leave types):** **{res['total_remaining_all_types']} days**\n"
                f"_Source: MCP tool `get_leave_balance` ({res.get('backend', 'postgres')})_"
            )
        elif tool == "get_employee_profile" and res.get("found"):
            parts.append(
                f"**{res['full_name']} ({res['employee_id']})** — Employee Profile:\n"
                f"- **Role:** {res['role_title']} ({res['department']})\n"
                f"- **Office / Work Mode:** {res['office_location']} ({res['work_mode']})\n"
                f"- **Manager ID:** {res.get('manager_id') or 'Executive / None'}\n"
                f"- **Hire Date:** {res['hire_date']} | **Status:** {res['status']}\n"
                f"_Source: MCP tool `get_employee_profile` ({res.get('backend', 'postgres')})_"
            )
        elif tool == "get_employee_assets" and res.get("found"):
            assets = res.get("assets", [])
            if not assets:
                parts.append(f"No hardware assets are currently assigned to **{res['full_name']} ({res['employee_id']})**.")
            else:
                lines = [f"**{res['full_name']} ({res['employee_id']})** — Assigned Assets ({len(assets)}):"]
                for a in assets:
                    lines.append(
                        f"- **{a['asset_id']}** ({a['asset_type']}): {a['model']} | "
                        f"Serial: `{a['serial_number']}` | Assigned: {a['assigned_date']} | "
                        f"Warranty: {a['warranty_expiry']} | Status: **{a['status']}**"
                    )
                lines.append(f"_Source: MCP tool `get_employee_assets` ({res.get('backend', 'postgres')})_")
                parts.append("\n".join(lines))
        elif tool == "list_employee_tickets":
            tickets = res.get("tickets", [])
            if not tickets:
                parts.append(f"No helpdesk tickets found for **{res['employee_id']}**.")
            else:
                lines = [f"**Helpdesk Tickets for {res['employee_id']} ({len(tickets)}):**"]
                for t in tickets:
                    lines.append(
                        f"- **{t['ticket_id']}** [{t['category']} | {t['priority'].upper()} | {t['status']}]: {t['subject']}"
                    )
                lines.append(f"_Source: MCP tool `list_employee_tickets` ({res.get('backend', 'postgres')})_")
                parts.append("\n".join(lines))
        elif tool == "list_departments":
            depts = res.get("departments", [])
            lines = [f"**Acme Corp Department Headcount (Total: {res.get('total_employees', 0)}):**"]
            for d in depts:
                lines.append(f"- **{d['department']}:** {d['employee_count']} employee(s)")
            lines.append(f"_Source: MCP tool `list_departments` ({res.get('backend', 'postgres')})_")
            parts.append("\n".join(lines))

    # Format RAG results
    if route in {"rag", "hybrid"}:
        grounded = _check_policy_grounding(query, chunks)
        if not grounded:
            if not parts:
                return (
                    "I could not find this topic in the indexed HR or IT policy documents, so I cannot provide an authoritative answer. "
                    "I only answer from verified Acme Corp policies and employee records. "
                    "You can ask me to **create an HR or IT helpdesk ticket** so a specialist can confirm this for you.",
                    False,
                )
        else:
            top_chunks = chunks[:2] if route == "rag" else chunks[:1]
            # Keep answers crisp and well-cited
            for idx, c in enumerate(top_chunks):
                body = _strip_heading_line(c["text"])
                citation = f"[{c['doc_id']} § {c['section']} — {c['source_file']}]"
                if idx == 0:
                    parts.append(f"**{c['section']}** {citation}\n{body}")
                else:
                    # Short supporting excerpt for secondary chunk
                    short_lines = body.splitlines()[:6]
                    parts.append(f"**Related: {c['section']}** {citation}\n" + "\n".join(short_lines))

    if not parts:
        return (
            "I could not find enough information in the HR/IT policy base or employee database to answer that question.",
            False,
        )

    return "\n\n".join(parts), answerable


async def _synthesize_with_llm(state: HelpdeskState) -> tuple[str, bool, str]:
    settings = get_settings()
    query = state.get("sanitized_query", "")
    chunks = state.get("rag_chunks", [])
    mcp_calls = state.get("mcp_calls", [])
    ticket = state.get("ticket_created")
    route = state.get("route", "rag")

    # Enforce strict grounding before calling LLM on RAG-only queries
    if route == "rag" and not _check_policy_grounding(query, chunks):
        ans, ok = _synthesize_deterministic(state)
        return ans, ok, "deterministic-grounded"

    context_blocks: list[str] = []
    if mcp_calls:
        context_blocks.append(f"MCP DATABASE RESULTS:\n{mcp_calls}")
    if ticket:
        context_blocks.append(f"TICKET CREATED:\n{ticket}")
    if chunks:
        formatted_chunks = "\n\n".join(
            f"[{c['doc_id']} | {c['source_file']} | Section: {c['section']} | Score: {c['score']}]\n{c['text']}"
            for c in chunks
        )
        context_blocks.append(f"POLICY DOCUMENTS:\n{formatted_chunks}")

    system_prompt = (
        "You are the Acme Corp HR/IT Helpdesk Agent. Answer strictly using the provided "
        "POLICY DOCUMENTS and MCP DATABASE RESULTS. Always cite policy sources inline as "
        "[DOC-ID § Section]. Never invent policy numbers. Never expose salaries, SSNs, or PII. "
        "If the context does not answer the question, explicitly state it is not covered in the "
        "policy documents and offer to create a helpdesk ticket. Keep responses concise and clear."
    )
    user_prompt = f"Question: {query}\n\n{chr(10).join(context_blocks)}"

    try:
        if settings.llm_provider == "gemini":
            from langchain_google_genai import ChatGoogleGenerativeAI
            from langchain_core.messages import HumanMessage, SystemMessage

            llm = ChatGoogleGenerativeAI(
                model=settings.gemini_model,
                google_api_key=settings.gemini_api_key,
                temperature=0.0,
            )
            resp = await llm.ainvoke([SystemMessage(content=system_prompt), HumanMessage(content=user_prompt)])
            return str(resp.content).strip(), True, "gemini"
        if settings.llm_provider == "openai":
            from langchain_openai import ChatOpenAI
            from langchain_core.messages import HumanMessage, SystemMessage

            llm = ChatOpenAI(
                model=settings.openai_model,
                api_key=settings.openai_api_key,
                temperature=0.0,
            )
            resp = await llm.ainvoke([SystemMessage(content=system_prompt), HumanMessage(content=user_prompt)])
            return str(resp.content).strip(), True, "openai"
    except Exception:
        # Graceful fallback so demo never crashes on transient API/quota issues
        ans, ok = _synthesize_deterministic(state)
        return ans, ok, "deterministic-fallback"

    ans, ok = _synthesize_deterministic(state)
    return ans, ok, "deterministic"


# ---------------------------------------------------------------------------
# LangGraph Nodes
# ---------------------------------------------------------------------------
async def input_guardrail_node(state: HelpdeskState) -> HelpdeskState:
    res = check_input_guardrails(state["query"])
    if res.action == "greeting":
        return {
            "input_guardrail": res.model_dump(),
            "sanitized_query": res.sanitized_text,
            "route": "greeting",
            "answerable": True,
            "answer": (
                "Hello! I am the **Acme Corp HR/IT Helpdesk Agent**. I can help you with:\n"
                "- **HR & IT policies** with citations (leave, remote work, benefits, expenses, security, VPN, SLAs)\n"
                "- **Employee records** via MCP + Postgres (e.g., *\"How many leave days does E102 have left?\"*, assets, tickets)\n"
                "- **Creating helpdesk tickets** (e.g., *\"Create an IT ticket for E102: VPN keeps dropping\"*)\n\n"
                "Ask via text or voice — the same security guardrails and PII redaction protect both."
            ),
        }
    if not res.allowed:
        return {
            "input_guardrail": res.model_dump(),
            "sanitized_query": res.sanitized_text,
            "route": "blocked",
            "answerable": False,
            "answer": res.reason,
        }

    emp_id = _extract_employee_id(res.sanitized_text)
    route = _classify_route(res.sanitized_text, emp_id)
    return {
        "input_guardrail": res.model_dump(),
        "sanitized_query": res.sanitized_text,
        "employee_id": emp_id,
        "route": route,
    }


async def rag_node(state: HelpdeskState) -> HelpdeskState:
    store = get_rag_store()
    chunks: list[PolicyChunk] = store.search(state["sanitized_query"])
    chunk_dicts = [c.model_dump() for c in chunks]
    sources = [
        {
            "doc_id": c.doc_id,
            "doc_title": c.doc_title,
            "section": c.section,
            "source_file": c.source_file,
            "category": c.category,
            "score": c.score,
        }
        for c in chunks
    ]
    return {"rag_chunks": chunk_dicts, "sources": sources}


async def mcp_node(state: HelpdeskState) -> HelpdeskState:
    query = state["sanitized_query"]
    emp_id = state.get("employee_id")
    calls: list[dict[str, Any]] = list(state.get("mcp_calls", []))

    if DEPT_LIST_RE.search(query):
        result = await call_mcp_tool("list_departments", {})
        calls.append({"tool": "list_departments", "args": {}, "result": result})

    if emp_id:
        did_any = False
        if MCP_LEAVE_RE.search(query):
            result = await call_mcp_tool("get_leave_balance", {"employee_id": emp_id, "leave_year": 2026})
            calls.append({"tool": "get_leave_balance", "args": {"employee_id": emp_id, "leave_year": 2026}, "result": result})
            did_any = True
        if MCP_ASSET_RE.search(query):
            result = await call_mcp_tool("get_employee_assets", {"employee_id": emp_id})
            calls.append({"tool": "get_employee_assets", "args": {"employee_id": emp_id}, "result": result})
            did_any = True
        if MCP_TICKET_LIST_RE.search(query):
            result = await call_mcp_tool("list_employee_tickets", {"employee_id": emp_id})
            calls.append({"tool": "list_employee_tickets", "args": {"employee_id": emp_id}, "result": result})
            did_any = True
        if MCP_PROFILE_RE.search(query) or not did_any:
            result = await call_mcp_tool("get_employee_profile", {"employee_id": emp_id})
            calls.append({"tool": "get_employee_profile", "args": {"employee_id": emp_id}, "result": result})

    return {"mcp_calls": calls}


async def ticket_node(state: HelpdeskState) -> HelpdeskState:
    params = _parse_ticket_params(state["sanitized_query"], state.get("employee_id"))
    result = await call_mcp_tool("create_ticket", params)
    return {
        "ticket_created": result,
        "mcp_calls": [{"tool": "create_ticket", "args": params, "result": result}],
    }


async def synthesize_node(state: HelpdeskState) -> HelpdeskState:
    answer, answerable, mode = await _synthesize_with_llm(state)
    return {"answer": answer, "answerable": answerable, "provider_mode": mode}


async def output_guardrail_node(state: HelpdeskState) -> HelpdeskState:
    raw_answer = state.get("answer", "")
    clean_answer, out_events = apply_output_guardrails(raw_answer)
    return {
        "answer": clean_answer,
        "output_redactions": [e.model_dump() for e in out_events],
    }


def _route_after_guardrail(state: HelpdeskState) -> Literal["rag_node", "mcp_node", "ticket_node", "output_guardrail_node"]:
    route = state.get("route", "rag")
    if route in {"blocked", "greeting"}:
        return "output_guardrail_node"
    if route == "ticket":
        return "ticket_node"
    if route == "mcp":
        return "mcp_node"
    return "rag_node"


def _route_after_rag(state: HelpdeskState) -> Literal["mcp_node", "synthesize_node"]:
    if state.get("route") == "hybrid":
        return "mcp_node"
    return "synthesize_node"


def build_helpdesk_graph():
    builder = StateGraph(HelpdeskState)
    builder.add_node("input_guardrail_node", input_guardrail_node)
    builder.add_node("rag_node", rag_node)
    builder.add_node("mcp_node", mcp_node)
    builder.add_node("ticket_node", ticket_node)
    builder.add_node("synthesize_node", synthesize_node)
    builder.add_node("output_guardrail_node", output_guardrail_node)

    builder.add_edge(START, "input_guardrail_node")
    builder.add_conditional_edges("input_guardrail_node", _route_after_guardrail)
    builder.add_conditional_edges("rag_node", _route_after_rag)
    builder.add_edge("mcp_node", "synthesize_node")
    builder.add_edge("ticket_node", "synthesize_node")
    builder.add_edge("synthesize_node", "output_guardrail_node")
    builder.add_edge("output_guardrail_node", END)

    return builder.compile()


_graph_singleton = None


def get_helpdesk_graph():
    global _graph_singleton
    if _graph_singleton is None:
        _graph_singleton = build_helpdesk_graph()
    return _graph_singleton


async def run_helpdesk_agent(query: str, channel: str = "text") -> AgentResponse:
    """Run the full LangGraph pipeline on a text or voice-transcribed query."""
    graph = get_helpdesk_graph()
    final_state = await graph.ainvoke({"query": query, "channel": channel})

    ig = final_state.get("input_guardrail", {})
    combined_redactions: list[dict[str, Any]] = []
    for item in ig.get("redactions", []):
        combined_redactions.append({"stage": "input", **item})
    for item in final_state.get("output_redactions", []):
        combined_redactions.append({"stage": "output", **item})

    # Keep only relevant sources when RAG answer was marked unanswerable
    sources = final_state.get("sources", [])
    if final_state.get("route") == "rag" and not final_state.get("answerable", False):
        sources = []

    return AgentResponse(
        query=query,
        sanitized_query=final_state.get("sanitized_query", query),
        channel=channel,
        route=final_state.get("route", "unknown"),
        answer=final_state.get("answer", ""),
        answerable=bool(final_state.get("answerable", False)),
        guardrail_action=ig.get("action", "allow"),
        guardrail_allowed=bool(ig.get("allowed", True)),
        guardrail_reason=ig.get("reason", ""),
        matched_rules=ig.get("matched_rules", []),
        redactions=combined_redactions,
        sources=sources,
        mcp_calls=final_state.get("mcp_calls", []),
        ticket_created=final_state.get("ticket_created"),
        provider_mode=final_state.get("provider_mode", get_settings().llm_provider),
    )


def run_helpdesk_agent_sync(query: str, channel: str = "text") -> AgentResponse:
    """Synchronous helper for CLI scripts and pytest."""
    return asyncio.run(run_helpdesk_agent(query, channel=channel))
