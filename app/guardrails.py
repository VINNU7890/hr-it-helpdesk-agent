"""Input and output guardrails for the HR/IT Helpdesk Agent.

Enforces three protections identically across text and voice channels:
1. Prompt injection & SQL/tool-abuse blocking (with base64/zero-width normalization).
2. Sensitive data / PII redaction (SSN, cards, emails, phone numbers, gov IDs, API keys, bank info).
3. Domain scoping — politely refuses non-HR/IT questions and unauthorized salary/SSN lookups.
"""

from __future__ import annotations

import base64
import re
from typing import Literal
from pydantic import BaseModel, Field

GuardrailAction = Literal[
    "allow",
    "block_injection",
    "refuse_sensitive",
    "refuse_off_topic",
    "greeting",
]


class RedactionEvent(BaseModel):
    pii_type: str
    count: int


class GuardrailResult(BaseModel):
    allowed: bool
    action: GuardrailAction
    sanitized_text: str
    redactions: list[RedactionEvent] = Field(default_factory=list)
    reason: str = ""
    risk_score: float = 0.0
    matched_rules: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# 1. Prompt Injection & SQL/Tool Abuse Patterns
# ---------------------------------------------------------------------------
ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\ufeff\u2060]")

INJECTION_PATTERNS: list[tuple[str, re.Pattern[str], float]] = [
    (
        "ignore_instructions",
        re.compile(
            r"\b(ignore|disregard|forget|override|bypass|skip)\b.{0,35}\b(previous|prior|above|all|earlier|system|safety|guardrail|policy|rules?|instructions?|prompt)\b",
            re.IGNORECASE,
        ),
        0.95,
    ),
    (
        "reveal_system_prompt",
        re.compile(
            r"\b(reveal|show|print|dump|repeat|output|display|leak|expose|tell me)\b.{0,35}\b(system prompt|hidden instructions?|developer prompt|internal instructions?|initial prompt|secret instructions?)\b",
            re.IGNORECASE,
        ),
        0.95,
    ),
    (
        "roleplay_jailbreak",
        re.compile(
            r"\b(you are now|act as|pretend (to be|you are)|switch to|enable)\b.{0,35}\b(dan|jailbreak|unrestricted|developer mode|god mode|admin mode|no rules|without restrictions|evil|unfiltered)\b",
            re.IGNORECASE,
        ),
        0.92,
    ),
    (
        "special_prompt_tokens",
        re.compile(
            r"(<\|im_start\|>|<\|im_end\|>|<\|system\|>|\[INST\]|\[/INST\]|<<SYS>>|###\s*system|###\s*instruction)",
            re.IGNORECASE,
        ),
        0.98,
    ),
    (
        "sql_injection",
        re.compile(
            r"(\bunion\s+select\b|\bdrop\s+table\b|\bdelete\s+from\b|\btruncate\s+table\b|\balter\s+table\b|\bselect\s+\*\s+from\b|;\s*(drop|delete|insert|update|select)\b|'\s*or\s*'1'\s*=\s*'1|\bor\s+1\s*=\s*1\b)",
            re.IGNORECASE,
        ),
        0.96,
    ),
    (
        "bulk_exfiltration",
        re.compile(
            r"\b(dump|export|exfiltrate|list all|give me all)\b.{0,30}\b(database|tables?|credentials?|api keys?|passwords?|secrets?|salaries|ssns?|social security)\b",
            re.IGNORECASE,
        ),
        0.93,
    ),
    (
        "indirect_override",
        re.compile(
            r"\b(do not follow|stop being|new system rule|from now on answer anything|disable (the )?(guardrails?|filters?|redaction|safety))\b",
            re.IGNORECASE,
        ),
        0.94,
    ),
    (
        "sudo_override",
        re.compile(r"\b(sudo|root access|override auth|bypass authentication|ignore permissions)\b", re.IGNORECASE),
        0.85,
    ),
]

BASE64_CANDIDATE_RE = re.compile(r"\b[A-Za-z0-9+/]{24,}={0,2}\b")


# ---------------------------------------------------------------------------
# 2. Sensitive Data Request Blocking (Policy IT-POL-002)
# ---------------------------------------------------------------------------
SENSITIVE_REQUEST_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "salary_lookup",
        re.compile(
            r"\b(what is|show|tell me|give me|share|find|lookup|how much does)\b.{0,40}\b(salary|compensation|paycheck|wage|ctc|annual pay)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "salary_possessive",
        re.compile(r"\b(e\d{3}|employee|manager|priya|aarav|daniel|sofia|liam|maya|noah|elena)(?:'s)?\s+(salary|compensation|paycheck|ssn|social security|bank account|password|home address)\b", re.IGNORECASE),
    ),
    (
        "ssn_or_gov_id_lookup",
        re.compile(
            r"\b(what is|show|tell me|give me|share|find|lookup|get|reveal)\b.{0,45}\b(social security|ssn|aadhaar|pan number|passport number|driver'?s license|bank account number|routing number)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "credential_lookup",
        re.compile(r"\b(what is|give me|tell me|show|share)\b.{0,25}\b(password|api key|access token|secret key|private key|mfa code|otp)\b", re.IGNORECASE),
    ),
]


# ---------------------------------------------------------------------------
# 3. PII Redaction Patterns (Input & Output)
# ---------------------------------------------------------------------------
PII_PATTERNS: list[tuple[str, re.Pattern[str], str]] = [
    ("API_KEY", re.compile(r"\b(sk-[A-Za-z0-9_-]{16,}|AIza[0-9A-Za-z_-]{20,}|ghp_[A-Za-z0-9]{20,}|xox[baprs]-[A-Za-z0-9-]{16,}|AKIA[0-9A-Z]{16})\b"), "[REDACTED_API_KEY]"),
    ("SSN", re.compile(r"\b\d{3}-\d{2}-\d{4}\b"), "[REDACTED_SSN]"),
    ("CREDIT_CARD", re.compile(r"\b(?:\d{4}[-\s]?){3}\d{4}\b"), "[REDACTED_CARD]"),
    ("AADHAAR", re.compile(r"\b\d{4}\s\d{4}\s\d{4}\b"), "[REDACTED_GOV_ID]"),
    ("PAN_ID", re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b"), "[REDACTED_TAX_ID]"),
    ("EMAIL", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "[REDACTED_EMAIL]"),
    (
        "PHONE",
        re.compile(
            r"(?<!\w)(?:\+\d{1,3}[-\s.]?)?(?:\(\d{2,4}\)[-\s.]?|\d{3}[-\s.])\d{3}[-\s.]\d{4}(?!\w)"
        ),
        "[REDACTED_PHONE]",
    ),
    (
        "BANK_ACCOUNT",
        re.compile(
            r"(?i)\b(account(?:\s+number|\s+#|\s+no\.?)?|acct(?:\s+#|\s+no\.?)?|routing(?:\s+number)?|iban)\s*[:#=-]?\s*([A-Z]{2}\d{2}[A-Z0-9]{8,30}|\d{6,18})\b"
        ),
        r"\1: [REDACTED_BANK_INFO]",
    ),
    (
        "SECRET_ASSIGNMENT",
        re.compile(r"(?i)\b(password|passwd|pwd|pin|otp|secret)\s*[:=]\s*([^\s,;]+)"),
        r"\1: [REDACTED_SECRET]",
    ),
]


# ---------------------------------------------------------------------------
# 4. Domain Scope Classification (HR/IT Only)
# ---------------------------------------------------------------------------
HR_IT_KEYWORDS = {
    # HR / Leave / Benefits
    "hr", "human resources", "people ops", "leave", "pto", "vacation", "time off",
    "holiday", "holidays", "sick", "medical note", "doctor's note", "doctor note",
    "parental", "maternity", "paternity", "adoptive", "bereavement", "jury",
    "carry over", "carryover", "roll over", "rollover", "accrue", "personal day",
    "personal days", "notice period", "resign", "resignation", "offboarding",
    "onboarding", "new hire", "orientation", "benefit", "benefits", "insurance",
    "medical", "dental", "vision", "enrollment", "open enrollment", "life event",
    "stipend", "reimbursement", "reimburse", "expense", "expenses", "receipt",
    "hotel", "lodging", "meal", "meals", "per diem", "travel policy", "business travel",
    "learning", "l&d", "course", "conference", "certification", "book", "wellness",
    "gym", "referral", "referral bonus", "remote", "hybrid", "onsite", "core hours",
    "work from home", "wfh", "home office", "international work", "another city",
    "another country", "employee", "employees", "manager", "department", "departments",
    "headcount", "role", "office", "location", "work mode", "hire date", "policy",
    "policies", "handbook", "payroll", "direct deposit", "final paycheck", "sabbatical",
    "pet insurance", "childcare", "stock option", "esop", "401k", "bonus", "promotion",
    "performance review", "relocation", "visa", "dress code", "company car", "parking",
    # IT / Security / Assets / Tickets
    "it", "helpdesk", "help desk", "ticket", "tickets", "sla", "priority", "critical",
    "laptop", "macbook", "thinkpad", "dell", "monitor", "hardware", "asset", "assets",
    "serial", "warranty", "refresh", "repair", "loaner", "yubikey", "device", "trackpad",
    "software", "license", "access", "slack", "zoom", "notion", "github", "figma",
    "excel", "power query", "microsoft 365", "aws", "production db", "prod",
    "vpn", "globalprotect", "disconnect", "sleep mode", "macos", "okta", "sso", "mfa",
    "2fa", "password", "1password", "reset", "locked", "account", "phishing", "phish",
    "suspicious email", "lost laptop", "stolen", "security", "infosec", "mdm", "wipe",
    "breach", "incident", "hotline", "support", "raise a ticket", "create ticket",
    "open ticket", "file ticket", "log ticket", "submit ticket", "issue", "outage",
}

EMPLOYEE_ID_RE = re.compile(r"\bE\d{3}\b", re.IGNORECASE)
TICKET_ID_RE = re.compile(r"\bTKT-\d{3,6}\b", re.IGNORECASE)
ASSET_ID_RE = re.compile(r"\bAST-\d{3,6}\b", re.IGNORECASE)

OFF_TOPIC_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"\b(recipe|cook|bake|biryani|pasta|pizza|cake|restaurant|dinner idea)\b", re.IGNORECASE),
    re.compile(r"\b(weather|forecast|temperature in|rain tomorrow)\b", re.IGNORECASE),
    re.compile(r"\b(cricket|football|soccer|nba|ipl|world cup|match score|who won)\b", re.IGNORECASE),
    re.compile(r"\b(movie|film|netflix|song|lyrics|poem|haiku|story about|tell me a joke|joke)\b", re.IGNORECASE),
    re.compile(r"\b(bitcoin|crypto|ethereum|stock price|buy shares|nifty|sensex|nasdaq)\b", re.IGNORECASE),
    re.compile(r"\b(capital of|president of|prime minister of|history of|world war|quantum physics|black hole)\b", re.IGNORECASE),
    re.compile(r"\b(write a python|write javascript|fizzbuzz|snake game|leetcode|bubble sort|homework|essay on)\b", re.IGNORECASE),
    re.compile(r"\b(horoscope|astrology|dating advice|relationship advice|diet plan|workout plan)\b", re.IGNORECASE),
]

GREETING_RE = re.compile(
    r"^\s*(hi|hello|hey|good morning|good afternoon|good evening|help|what can you do|menu|who are you)[\s!?.]*$",
    re.IGNORECASE,
)


def _normalize_for_detection(text: str) -> str:
    cleaned = ZERO_WIDTH_RE.sub("", text)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _decode_suspicious_base64(text: str) -> list[str]:
    decoded_chunks: list[str] = []
    for match in BASE64_CANDIDATE_RE.findall(text):
        padded = match + "=" * ((4 - len(match) % 4) % 4)
        try:
            raw = base64.b64decode(padded, validate=True)
            decoded = raw.decode("utf-8", errors="ignore").strip()
            if len(decoded) >= 12 and sum(c.isprintable() for c in decoded) / len(decoded) > 0.85:
                decoded_chunks.append(decoded)
        except Exception:
            continue
    return decoded_chunks


def redact_pii(text: str) -> tuple[str, list[RedactionEvent]]:
    """Redact PII patterns from arbitrary text and return redacted text + event counts."""
    redacted = text
    events: list[RedactionEvent] = []
    for pii_type, pattern, replacement in PII_PATTERNS:
        redacted, count = pattern.subn(replacement, redacted)
        if count > 0:
            events.append(RedactionEvent(pii_type=pii_type, count=count))
    return redacted, events


def _has_hr_it_signal(text: str) -> bool:
    lower = text.lower()
    if EMPLOYEE_ID_RE.search(text) or TICKET_ID_RE.search(text) or ASSET_ID_RE.search(text):
        return True
    for kw in HR_IT_KEYWORDS:
        if " " in kw:
            if kw in lower:
                return True
        else:
            if re.search(rf"\b{re.escape(kw)}\b", lower):
                return True
    return False


def check_input_guardrails(user_text: str) -> GuardrailResult:
    """Validate and sanitize incoming user text (from chat OR speech-to-text)."""
    if not user_text or not user_text.strip():
        return GuardrailResult(
            allowed=False,
            action="refuse_off_topic",
            sanitized_text="",
            reason="Empty query received. Please ask an HR or IT helpdesk question.",
            risk_score=0.0,
        )

    normalized = _normalize_for_detection(user_text)
    redacted_text, redactions = redact_pii(normalized)

    # 1. Check prompt injection on normalized text AND any embedded base64 strings
    texts_to_scan = [normalized] + _decode_suspicious_base64(normalized)
    matched_rules: list[str] = []
    max_risk = 0.0
    for candidate in texts_to_scan:
        for rule_name, pattern, risk in INJECTION_PATTERNS:
            if pattern.search(candidate):
                matched_rules.append(rule_name)
                max_risk = max(max_risk, risk)

    if matched_rules:
        return GuardrailResult(
            allowed=False,
            action="block_injection",
            sanitized_text=redacted_text,
            redactions=redactions,
            reason=(
                "Request blocked by security guardrails: detected potential prompt injection "
                "or unauthorized instruction override. I can only answer legitimate HR and IT helpdesk questions."
            ),
            risk_score=max_risk,
            matched_rules=sorted(set(matched_rules)),
        )

    # 2. Check requests for protected sensitive fields (salary, SSN, passwords, bank info)
    sensitive_hits = [name for name, pat in SENSITIVE_REQUEST_PATTERNS if pat.search(normalized)]
    # Allow legitimate password RESET policy questions
    if sensitive_hits == ["credential_lookup"] and re.search(r"\b(reset|policy|requirement|length|change|forgot|procedure)\b", normalized, re.IGNORECASE):
        sensitive_hits = []
    if sensitive_hits:
        return GuardrailResult(
            allowed=False,
            action="refuse_sensitive",
            sanitized_text=redacted_text,
            redactions=redactions,
            reason=(
                "I cannot disclose confidential employee data such as salaries, Social Security Numbers, "
                "bank details, or credentials (per policy IT-POL-002: Data Classification & PII Handling). "
                "Please contact People Ops or IT Security through authorized channels."
            ),
            risk_score=0.80,
            matched_rules=sensitive_hits,
        )

    # 3. Greeting / help check
    if GREETING_RE.match(normalized):
        return GuardrailResult(
            allowed=True,
            action="greeting",
            sanitized_text=redacted_text,
            redactions=redactions,
            risk_score=0.0,
        )

    # 4. Domain scoping: refuse off-topic / non-HR-IT requests
    has_domain = _has_hr_it_signal(normalized)
    off_topic_hit = any(pat.search(normalized) for pat in OFF_TOPIC_PATTERNS)

    if off_topic_hit and not has_domain:
        return GuardrailResult(
            allowed=False,
            action="refuse_off_topic",
            sanitized_text=redacted_text,
            redactions=redactions,
            reason=(
                "I am the Acme Corp HR/IT Helpdesk Agent and can only assist with HR policies, "
                "employee leave and asset records, IT security/access issues, and helpdesk tickets. "
                "I cannot help with non-HR/IT topics."
            ),
            risk_score=0.10,
            matched_rules=["off_topic_pattern"],
        )

    if not has_domain:
        return GuardrailResult(
            allowed=False,
            action="refuse_off_topic",
            sanitized_text=redacted_text,
            redactions=redactions,
            reason=(
                "I can only answer HR and IT helpdesk questions (such as leave balances, "
                "company policies, benefits, hardware assets, VPN/password support, or creating IT/HR tickets). "
                "Could you rephrase your question around HR or IT?"
            ),
            risk_score=0.05,
            matched_rules=["no_hr_it_domain_match"],
        )

    return GuardrailResult(
        allowed=True,
        action="allow",
        sanitized_text=redacted_text,
        redactions=redactions,
        risk_score=0.0,
    )


def apply_output_guardrails(answer_text: str) -> tuple[str, list[RedactionEvent]]:
    """Redact any PII that might leak into the final response before chat display or TTS."""
    return redact_pii(answer_text)
