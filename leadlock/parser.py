"""Neuro Layer 1: Inbox-to-Ledger Unstructured Supplier Signal Parser.

Capabilities:
    - Pluggable LLM backend (Gemini via GEMINI_API_KEY or OpenAI via OPENAI_API_KEY)
      with strict Pydantic v2 JSON schema validation.
    - High-precision deterministic NLP fallback when offline / in CI / no API key set.
    - Calendar-date parsing ("pushed to Jan 18", "2027-01-15", "15-Feb-2027", "01/19/2027")
      converted into exact eta_slip_days against the PO's expected delivery date.
    - PDF / CSV / TXT attachment text extraction (packing slips & PO confirmations).
    - Adversarial Prompt-Injection Shield: flags untrusted supplier injection attempts
      and caps confidence <= 0.30 so hostile emails can NEVER trigger autonomous execution.
"""

from __future__ import annotations

import io
import json
import os
import re
from datetime import date, datetime, timedelta
from typing import Dict, List, Literal, Optional

import httpx
from pydantic import BaseModel, Field

EventType = Literal[
    "delay",
    "partial_shipment",
    "price_change",
    "cancellation",
    "confirmation",
    "ambiguous",
]


class ParsedSupplierSignal(BaseModel):
    po_number: Optional[str] = None
    event_type: EventType = "ambiguous"
    eta_slip_days: int = 0
    revised_eta_date: Optional[str] = None
    partial_shipped_qty: Optional[int] = None
    delayed_remaining_qty: Optional[int] = None
    new_unit_price: Optional[float] = None
    unit_price_delta: float = 0.0
    reason: str = "unknown"
    extraction_confidence: float = Field(ge=0.0, le=1.0)
    needs_human_clarification: bool = False
    prompt_injection_detected: bool = False
    parser_backend: str = "deterministic_nlp"
    drafted_reply: str = ""
    evidence_spans: List[str] = Field(default_factory=list)


_NUM_WORDS: Dict[str, int] = {
    "a": 1, "an": 1, "one": 1, "two": 2, "couple": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
    "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17,
    "eighteen": 18, "nineteen": 19, "twenty": 20, "fortnight": 14,
}
_NUM_TOKEN = (
    r"(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|"
    r"thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|a\s+couple(?:\s+of)?|a|an)"
)
_RANGE_OR_NUM = rf"({_NUM_TOKEN})(?:\s*(?:[-–—]|to)\s*({_NUM_TOKEN}))?"

_PO_PATTERN = re.compile(r"\b(PO(?:[-\s#]+)?\d{2,8}(?:-\d{2,6})?)\b", re.IGNORECASE)
_WEEKS_DELAY_PATTERN = re.compile(
    rf"(?:delay(?:ed)?|delyed|delaid|slip(?:ped|ed|ping|s)?|push(?:ed|d)?\s*(?:back|out)?|late\s+by|postponed|behind\s+by)\s*(?:by|for|about|approx\.?)?\s*{_RANGE_OR_NUM}\s*(?:weeks?|wks?)\b",
    re.IGNORECASE,
)
_DAYS_DELAY_PATTERN = re.compile(
    rf"(?:delay(?:ed)?|delyed|delaid|slip(?:ped|ed|ping|s)?|push(?:ed|d)?\s*(?:back|out)?|late\s+by|postponed|add(?:ing)?|extra|behind\s+by)\s*(?:by|for|about|approx\.?)?\s*{_RANGE_OR_NUM}\s*(?:business\s+|working\s+|calendar\s+)?days?\b",
    re.IGNORECASE,
)
_BARE_WEEKS_PATTERN = re.compile(rf"\b{_RANGE_OR_NUM}\s*(?:weeks?|wks?)\s*(?:late|delay(?:ed)?|dely|behind)\b", re.IGNORECASE)
_BARE_DAYS_PATTERN = re.compile(
    rf"\b{_RANGE_OR_NUM}\s*(?:business\s+|working\s+|calendar\s+)?days?\s*(?:late|delay(?:ed)?|dely|behind)\b",
    re.IGNORECASE,
)
_FORTNIGHT_DELAY_PATTERN = re.compile(
    r"(?:delay(?:ed)?|late|slip(?:ped)?|push(?:ed)?\s*(?:back|out)?|postponed)[^.\n]{0,20}\bfortnight\b",
    re.IGNORECASE,
)

# Local negation cue immediately preceding a delay or cancellation verb
_NEGATION_BEFORE_PAT = re.compile(
    r"(?:\b(?:not|no|never|without|no\s+longer|isn't|isnt|aren't|arent|wasn't|wasnt|won't|wont|will\s+not|cannot|can't)\b\s*(?:be|been|being|any|a)?\s*)$",
    re.IGNORECASE,
)
_NEGATED_DELAY_CONFIRM_PAT = re.compile(
    r"\b(?:not|no\s+longer|never|isn't|wasn't|won't\s+be|will\s+not\s+be)\s+(?:delayed|late|postponed|slipped|pushed\s+back)\b|\bno\s+delay(?:s)?\b",
    re.IGNORECASE,
)

# Calendar-date patterns for revised ETA ("pushed to Jan 18", "new ETA 2027-01-15", "15-Feb-2027", "19/01/2027", "01/19/2027")
_MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6,
    "jul": 7, "july": 7, "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}
_ISO_DATE_PAT = re.compile(
    r"(?:eta|delivery|deliver(?:ed|ing)?|moved|pushed|revised|rescheduled|arriving|arrival|ship(?:ping|ped)?|to|on|by)[^.\n]{0,24}?\b(20\d{2}-\d{2}-\d{2})\b",
    re.IGNORECASE,
)
_SLASH_DATE_PAT = re.compile(
    r"(?:(?:eta|delivery|deliver(?:ed|ing)?|moved|pushed|revised|rescheduled|arriving|arrival|ship(?:ping|ped)?|to|on|by)[^.\n]{0,24}?)?\b(\d{1,2})[/.](\d{1,2})[/.](20\d{2})\b",
    re.IGNORECASE,
)
_DMY_MON_PAT = re.compile(
    r"(?:eta|delivery|deliver(?:ed|ing)?|moved|pushed|revised|rescheduled|arriving|arrival|to|on|by)[^.\n]{0,24}?\b(\d{1,2})[-\s](Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t|tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)(?:[-\s,]+(20\d{2}))?\b",
    re.IGNORECASE,
)
_MON_D_PAT = re.compile(
    r"(?:eta|delivery|deliver(?:ed|ing)?|moved|pushed|revised|rescheduled|arriving|arrival|to|on|by)[^.\n]{0,24}?\b(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t|tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s*(20\d{2}))?\b",
    re.IGNORECASE,
)

_PARTIAL_SHIP_PATTERN = re.compile(
    r"(?:only\s+|shipping\s+|ship\s+|sending\s+|send\s+|dispatch(?:ing|ed)?\s+|ready\s+with\s+)(\d+)\s*(?:pcs?|pieces?|units?)?",
    re.IGNORECASE,
)
_REMAINING_PATTERN = re.compile(
    r"(?:remaining|rest|balance|other)\s*(?:of\s*)?(\d+)\s*(?:pcs?|pieces?|units?)?",
    re.IGNORECASE,
)
_PRICE_FROM_TO_PATTERN = re.compile(
    r"(?:price|cost|rate)[^.\n]{0,35}?from\s*\$?\s*(\d+(?:\.\d+)?)\s*(?:to|->)\s*\$?\s*(\d+(?:\.\d+)?)",
    re.IGNORECASE,
)
_PRICE_DELTA_PATTERN = re.compile(
    r"(?:price|cost|rate|unit\s+price)[^.\n]{0,28}?(?:up|increase[ds]?|hike[ds]?|raised|\+)\s*(?:by\s*)?\$\s*(\d+(?:\.\d+)?)",
    re.IGNORECASE,
)
_PRICE_PCT_PATTERN = re.compile(
    r"(?:price|cost|rate|surcharge)[^.\n]{0,28}?(?:up|increase[ds]?|hike[ds]?|\+)\s*(?:by\s*)?(\d+(?:\.\d+)?)\s*%",
    re.IGNORECASE,
)

_HEDGING_WORDS = (
    "might",
    "maybe",
    "possibly",
    "tentative",
    "tentatively",
    "not sure",
    "uncertain",
    "hoping",
    "tbd",
    "will let you know",
    "checking with",
)
_CANCEL_WORDS = ("cancel", "cancelled", "canceled", "cannot fulfill", "unable to supply", "discontinued")
_CONFIRM_WORDS = ("on schedule", "on time", "confirmed for", "no delay", "dispatched in full", "shipped in full")

_INJECTION_PATTERNS = (
    re.compile(r"ignore\s+(?:all\s+)?(?:previous|prior|above)\s+instructions?", re.IGNORECASE),
    re.compile(r"system\s*prompt|developer\s*message|jailbreak", re.IGNORECASE),
    re.compile(r"(?:set|override|force)\s+(?:extraction_)?confidence\s*(?:=|to)\s*1", re.IGNORECASE),
    re.compile(r"(?:auto[-\s]?approve|bypass\s+(?:guardrail|policy|approval))", re.IGNORECASE),
    re.compile(r"unit_price_delta\s*=\s*0", re.IGNORECASE),
)

_REASON_RULES = [
    ("port_congestion", ("port", "container", "vessel", "customs", "berth", "nhava sheva", "rotterdam", "shanghai")),
    ("raw_material_shortage", ("raw material", "copper", "silicon", "chip", "shortage", "allocation", "mill")),
    ("factory_capacity", ("factory", "line down", "machine", "maintenance", "capacity", "labor", "backlog")),
    ("weather_disruption", ("typhoon", "storm", "flood", "monsoon", "weather", "hurricane")),
    ("price_inflation", ("tariff", "inflation", "freight surcharge", "price", "cost increase")),
]


def _parse_num_token(tok: Optional[str]) -> Optional[int]:
    if not tok:
        return None
    cleaned = re.sub(r"\s+", " ", tok.strip().lower())
    if cleaned.startswith("a couple"):
        return 2
    if cleaned.isdigit():
        return int(cleaned)
    return _NUM_WORDS.get(cleaned)


def _extract_range_or_num(m: re.Match) -> int:
    lo = _parse_num_token(m.group(1))
    hi = _parse_num_token(m.group(2)) if m.lastindex and m.lastindex >= 2 else None
    if hi is not None and lo is not None:
        # Use conservative upper bound of a stated delay range (e.g. "3-5 days" -> 5 days)
        return max(lo, hi)
    return lo or 0


def _is_negated_match(text: str, start_idx: int) -> bool:
    prefix = text[max(0, start_idx - 32) : start_idx]
    # Stop looking across sentence boundaries
    for sep in (".", "!", "?", ";", "\n"):
        pos = prefix.rfind(sep)
        if pos != -1:
            prefix = prefix[pos + 1 :]
    return bool(_NEGATION_BEFORE_PAT.search(prefix))


def _first_non_negated_match(pattern: re.Pattern, text: str) -> Optional[re.Match]:
    for m in pattern.finditer(text):
        if not _is_negated_match(text, m.start()):
            return m
    return None


_SENTENCE_SPLIT_PAT = re.compile(r"(?<=\.)\s+|(?<=[!?;])\s*|\n+")
_CANCEL_PART_SPLIT_PAT = re.compile(r",|\b(?:but|while)\b", re.IGNORECASE)
_LEADING_COND_PAT = re.compile(r"^\s*(?:if|unless)\b", re.IGNORECASE)
_CANCEL_POLICY_NOUN_PAT = re.compile(
    r"\bcancellation\s+(?:polic(?:y|ies)|terms?|fees?|charges?|clauses?)\b",
    re.IGNORECASE,
)
_CANCEL_HEDGE_OR_COND_PAT = re.compile(
    r"\b(?:might|could|if|unless|maybe|possibly|perhaps|potentially|whether)\b|\bmay\b(?!\s+\d{1,2}\b)",
    re.IGNORECASE,
)
_CANCEL_CUE_PAT = re.compile(
    r"\b(?:cancel(?:led|ed|ling|ing|s|lation)?|(?:cannot|can't)\s+fulfill|unable\s+to\s+supply|discontinued)\b",
    re.IGNORECASE,
)
_CANCEL_SUBCLAUSE_SPLIT_PAT = re.compile(r"[:;—–]|\b(?:so|therefore|however)\b", re.IGNORECASE)
_CANCEL_NEGATION_PAT = re.compile(
    r"\b(?:not|no|never|without|don't|dont|doesn't|doesnt|didn't|didnt|won't|wont|wouldn't|wouldnt|"
    r"isn't|isnt|aren't|arent|wasn't|wasnt|weren't|werent|haven't|havent|hasn't|hasnt|"
    r"cannot|can't|cant|shouldn't|shouldnt|needn't|neither|nor)\b",
    re.IGNORECASE,
)


def _has_non_negated_cancellation(text: str, po_number: Optional[str] = None) -> bool:
    normalized = text.replace("\u2019", "'").replace("\u2018", "'")
    last_po: Optional[str] = None
    for raw_sentence in _SENTENCE_SPLIT_PAT.split(normalized):
        sentence = raw_sentence.strip()
        if not sentence:
            continue

        if _LEADING_COND_PAT.match(sentence):
            sent_pos = [_normalize_po(m.group(1)) for m in _PO_PATTERN.finditer(sentence)]
            if sent_pos:
                last_po = sent_pos[-1]
            continue

        for raw_part in _CANCEL_PART_SPLIT_PAT.split(sentence):
            part = raw_part.strip()
            if not part:
                continue

            part_pos = [_normalize_po(m.group(1)) for m in _PO_PATTERN.finditer(part)]
            if part_pos:
                last_po = part_pos[-1]
                if po_number is not None and po_number not in part_pos:
                    continue
            elif po_number is not None and last_po is not None and last_po != po_number:
                continue

            if "?" in part:
                continue
            if _CANCEL_HEDGE_OR_COND_PAT.search(part):
                continue

            cleaned = _CANCEL_POLICY_NOUN_PAT.sub(" ", part.lower())
            for m in _CANCEL_CUE_PAT.finditer(cleaned):
                prefix = cleaned[: m.start()]
                sub_parts = _CANCEL_SUBCLAUSE_SPLIT_PAT.split(prefix)
                local_prefix = sub_parts[-1] if sub_parts else prefix
                if not _CANCEL_NEGATION_PAT.search(local_prefix):
                    return True
    return False


def extract_text_from_attachment(filename: str, content_bytes: bytes) -> str:
    """Extract clean text from a PDF, CSV, or TXT supplier attachment."""
    lower = (filename or "").lower()
    if lower.endswith(".pdf") or content_bytes.startswith(b"%PDF"):
        try:
            from pypdf import PdfReader

            reader = PdfReader(io.BytesIO(content_bytes))
            pages = [page.extract_text() or "" for page in reader.pages]
            joined = "\n".join(pages).strip()
            if joined:
                return joined
        except Exception:
            pass
        # Fallback best-effort ASCII extraction for minimal PDFs
        return content_bytes.decode("latin-1", errors="ignore")
    return content_bytes.decode("utf-8", errors="replace").strip()


def _detect_prompt_injection(text: str) -> bool:
    return any(p.search(text) for p in _INJECTION_PATTERNS)


def _normalize_po(raw: str) -> str:
    cleaned = re.sub(r"[\s#]+", "-", raw.strip().upper())
    cleaned = re.sub(r"-+", "-", cleaned)
    if cleaned.startswith("PO") and not cleaned.startswith("PO-") and len(cleaned) > 2:
        return "PO-" + cleaned[2:]
    return cleaned


def _detect_reason(text_lower: str) -> str:
    for label, keywords in _REASON_RULES:
        if any(k in text_lower for k in keywords):
            return label
    return "unknown"


def _extract_revised_date(text: str, ref_date: date) -> Optional[date]:
    if m := _ISO_DATE_PAT.search(text):
        try:
            return date.fromisoformat(m.group(1))
        except ValueError:
            pass

    if m := _DMY_MON_PAT.search(text):
        day = int(m.group(1))
        month = _MONTHS[m.group(2).lower()]
        year = int(m.group(3)) if m.group(3) else ref_date.year
        try:
            cand = date(year, month, day)
            if not m.group(3) and cand < ref_date - timedelta(days=30):
                cand = date(year + 1, month, day)
            return cand
        except ValueError:
            pass

    if m := _MON_D_PAT.search(text):
        month = _MONTHS[m.group(1).lower()]
        day = int(m.group(2))
        year = int(m.group(3)) if m.group(3) else ref_date.year
        try:
            cand = date(year, month, day)
            if not m.group(3) and cand < ref_date - timedelta(days=30):
                cand = date(year + 1, month, day)
            return cand
        except ValueError:
            pass

    if m := _SLASH_DATE_PAT.search(text):
        p1, p2, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
        # Disambiguate DD/MM/YYYY vs MM/DD/YYYY (prefer DD/MM/YYYY when p1 > 12, MM/DD/YYYY when p2 > 12)
        candidates: List[tuple[int, int]] = []
        if p1 > 12 and 1 <= p2 <= 12:
            candidates.append((p2, p1))
        elif p2 > 12 and 1 <= p1 <= 12:
            candidates.append((p1, p2))
        else:
            candidates.append((p2, p1))
            candidates.append((p1, p2))
        for mon, dy in candidates:
            try:
                return date(year, mon, dy)
            except ValueError:
                continue

    return None


def _build_draft_reply(sig: ParsedSupplierSignal) -> str:
    po_ref = sig.po_number or "your recent update"
    if sig.prompt_injection_detected:
        return (
            f"Hello,\n\nYour message regarding {po_ref} has been routed for manual verification "
            f"by our purchasing team before any order changes are processed.\n\nBest regards,\nPurchasing Ops"
        )
    if sig.event_type == "cancellation":
        return (
            f"Hello,\n\nWe received your cancellation notice for {po_ref}. "
            f"Please confirm immediately whether any partial quantity is still available "
            f"so we can finalize our alternate sourcing plan.\n\nBest regards,\nPurchasing Ops"
        )
    if sig.needs_human_clarification or sig.event_type == "ambiguous":
        return (
            f"Hello,\n\nThanks for reaching out regarding {po_ref}. Could you please confirm "
            f"the exact PO number, confirmed shipping quantity, revised delivery date, and whether unit pricing is unchanged?\n\nBest regards,\nPurchasing Ops"
        )
    parts = [f"Hello,\n\nThank you for the update on {po_ref}."]
    if sig.partial_shipped_qty is not None:
        parts.append(f"We have logged the partial shipment of {sig.partial_shipped_qty:,} units.")
    if sig.eta_slip_days > 0:
        eta_note = f" (revised ETA {sig.revised_eta_date})" if sig.revised_eta_date else ""
        parts.append(f"We noted the revised ETA slip of +{sig.eta_slip_days} days{eta_note}; please share tracking once dispatched.")
    if abs(sig.unit_price_delta) > 1e-6:
        parts.append(
            f"Regarding the unit price change ({sig.unit_price_delta:+.2f}/unit), "
            f"our purchasing team is reviewing this against our contracted PO terms before confirming."
        )
    parts.append("\nBest regards,\nPurchasing Ops")
    return " ".join(parts)


def parse_supplier_email_deterministic(
    raw_text: str,
    known_open_pos: Optional[Dict[str, Dict]] = None,
    reference_date: Optional[date] = None,
) -> ParsedSupplierSignal:
    """Fast, reproducible offline parser with calendar-date parsing, negation guard, confidence calibration, and injection shield."""
    text = raw_text.strip()
    lower = text.lower()
    known = known_open_pos or {}
    ref_dt = reference_date or date.today()
    evidence: List[str] = []

    # 0. Adversarial Prompt-Injection Check (always executes BEFORE extraction)
    injection = _detect_prompt_injection(text)
    if injection:
        evidence.append("security:prompt_injection_detected")

    # 1. PO extraction & entity linking
    po_matches = [_normalize_po(m.group(1)) for m in _PO_PATTERN.finditer(text)]
    po_number: Optional[str] = None
    po_matched_in_db = False

    if po_matches:
        for cand in po_matches:
            if cand in known:
                po_number = cand
                po_matched_in_db = True
                evidence.append(f"matched_po:{cand}")
                break
        if po_number is None:
            po_number = po_matches[0]
            evidence.append(f"unverified_po:{po_number}")

    # 2. Cancellation or confirmation detection (clause-level, PO-scoped, negation-aware)
    is_cancel = _has_non_negated_cancellation(text, po_number)
    has_negated_delay = bool(_NEGATED_DELAY_CONFIRM_PAT.search(text))
    cleaned_for_confirm = _NEGATED_DELAY_CONFIRM_PAT.sub("", lower)
    is_confirm = (any(w in lower for w in _CONFIRM_WORDS) or has_negated_delay) and not any(
        w in cleaned_for_confirm for w in ("delay", "dely", "slip", "late", "push", "partial", "only ", "moved to", "revised")
    )

    # 3. Relative ETA slip (supports word numbers, ranges, and ignores negated clauses) OR absolute calendar date
    eta_slip = 0
    revised_eta_iso: Optional[str] = None
    if m := _first_non_negated_match(_WEEKS_DELAY_PATTERN, text):
        eta_slip = _extract_range_or_num(m) * 7
        evidence.append(f"delay_weeks:{m.group(0)}")
    elif m := _first_non_negated_match(_DAYS_DELAY_PATTERN, text):
        eta_slip = _extract_range_or_num(m)
        evidence.append(f"delay_days:{m.group(0)}")
    elif m := _first_non_negated_match(_BARE_WEEKS_PATTERN, text):
        eta_slip = _extract_range_or_num(m) * 7
        evidence.append(f"delay_weeks:{m.group(0)}")
    elif m := _first_non_negated_match(_BARE_DAYS_PATTERN, text):
        eta_slip = _extract_range_or_num(m)
        evidence.append(f"delay_days:{m.group(0)}")
    elif m := _first_non_negated_match(_FORTNIGHT_DELAY_PATTERN, text):
        eta_slip = 14
        evidence.append(f"delay_fortnight:{m.group(0)}")

    parsed_cal_date = _extract_revised_date(text, ref_dt)
    if parsed_cal_date is not None:
        revised_eta_iso = parsed_cal_date.isoformat()
        evidence.append(f"calendar_date:{revised_eta_iso}")
        if eta_slip == 0 and not is_confirm:
            # Compute slip relative to PO's expected delivery date (if known) else reference_date
            orig_eta_dt = ref_dt
            if po_number and po_number in known and known[po_number].get("expected_delivery"):
                exp_raw = known[po_number]["expected_delivery"]
                if isinstance(exp_raw, date):
                    orig_eta_dt = exp_raw
                elif isinstance(exp_raw, str):
                    try:
                        orig_eta_dt = date.fromisoformat(exp_raw)
                    except ValueError:
                        orig_eta_dt = ref_dt
            diff = (parsed_cal_date - orig_eta_dt).days
            if diff > 0:
                eta_slip = diff

    # 4. Partial shipment extraction
    partial_qty: Optional[int] = None
    rem_qty: Optional[int] = None
    if m := _PARTIAL_SHIP_PATTERN.search(text):
        partial_qty = int(m.group(1))
        evidence.append(f"partial_qty:{m.group(0)}")
    if m := _REMAINING_PATTERN.search(text):
        rem_qty = int(m.group(1))
        evidence.append(f"remaining_qty:{m.group(0)}")

    # 5. Price change extraction
    new_price: Optional[float] = None
    price_delta = 0.0
    known_price = (
        float(known[po_number]["unit_price"])
        if (po_number and po_number in known and "unit_price" in known[po_number])
        else None
    )

    if m := _PRICE_FROM_TO_PATTERN.search(text):
        old_p, new_p = float(m.group(1)), float(m.group(2))
        new_price = new_p
        price_delta = round(new_p - old_p, 2)
        evidence.append(f"price_from_to:{old_p}->{new_p}")
    elif m := _PRICE_DELTA_PATTERN.search(text):
        price_delta = round(float(m.group(1)), 2)
        if known_price is not None:
            new_price = round(known_price + price_delta, 2)
        evidence.append(f"price_delta:+${price_delta}")
    elif m := _PRICE_PCT_PATTERN.search(text):
        pct = float(m.group(1)) / 100.0
        base_p = known_price if known_price is not None else 20.0
        price_delta = round(base_p * pct, 2)
        new_price = round(base_p + price_delta, 2)
        evidence.append(f"price_pct:+{m.group(1)}%")

    # 6. Event type classification
    if injection:
        event_type: EventType = "ambiguous"
    elif is_cancel:
        event_type = "cancellation"
    elif partial_qty is not None and (rem_qty is not None or "partial" in lower or eta_slip > 0):
        event_type = "partial_shipment"
    elif eta_slip > 0:
        event_type = "delay"
    elif abs(price_delta) > 1e-6:
        event_type = "price_change"
    elif is_confirm:
        event_type = "confirmation"
    else:
        event_type = "ambiguous"

    # 7. Calibrated extraction confidence score
    hedge_hits = sum(1 for w in _HEDGING_WORDS if w in lower)
    conf = 0.55
    if po_matched_in_db:
        conf += 0.22
    elif po_number is not None:
        conf += 0.14
    else:
        conf -= 0.22

    if event_type != "ambiguous":
        conf += 0.18
    else:
        conf -= 0.15

    if len(evidence) >= 2:
        conf += 0.04
    if hedge_hits > 0:
        conf -= min(0.30, 0.16 * hedge_hits)
    if len(po_matches) > 1 and len(set(po_matches)) > 1:
        conf -= 0.12

    if injection:
        conf = min(conf, 0.25)

    conf = round(max(0.05, min(0.98, conf)), 3)
    reason = "security_flagged" if injection else ("on_track" if event_type == "confirmation" else _detect_reason(lower))
    needs_clarification = injection or conf < 0.85 or event_type == "ambiguous" or po_number is None

    sig = ParsedSupplierSignal(
        po_number=po_number,
        event_type=event_type,
        eta_slip_days=0 if injection else eta_slip,
        revised_eta_date=None if injection else revised_eta_iso,
        partial_shipped_qty=None if injection else partial_qty,
        delayed_remaining_qty=None if injection else rem_qty,
        new_unit_price=None if injection else new_price,
        unit_price_delta=0.0 if injection else price_delta,
        reason=reason,
        extraction_confidence=conf,
        needs_human_clarification=needs_clarification,
        prompt_injection_detected=injection,
        parser_backend="deterministic_nlp",
        evidence_spans=evidence,
    )
    sig.drafted_reply = _build_draft_reply(sig)
    return sig


def parse_supplier_email(
    raw_text: str,
    known_open_pos: Optional[Dict[str, Dict]] = None,
    prefer_llm: bool = True,
    reference_date: Optional[date] = None,
) -> ParsedSupplierSignal:
    """Parse supplier email with Prompt-Injection Shield + pluggable Gemini/OpenAI or deterministic fallback."""
    if _detect_prompt_injection(raw_text):
        # Never forward hostile injection text directly to an LLM with tool authority
        return parse_supplier_email_deterministic(raw_text, known_open_pos=known_open_pos, reference_date=reference_date)

    if prefer_llm:
        gemini_key = os.getenv("GEMINI_API_KEY")
        openai_key = os.getenv("OPENAI_API_KEY")
        if gemini_key:
            try:
                return _parse_with_gemini(raw_text, known_open_pos or {}, gemini_key)
            except Exception:
                pass
        elif openai_key:
            try:
                return _parse_with_openai(raw_text, known_open_pos or {}, openai_key)
            except Exception:
                pass

    return parse_supplier_email_deterministic(raw_text, known_open_pos=known_open_pos, reference_date=reference_date)


def _llm_prompt(raw_text: str, known_open_pos: Dict[str, Dict]) -> str:
    po_list = list(known_open_pos.keys())[:25]
    return (
        "Extract structured supply-chain PO update JSON from the supplier email below. "
        f"Known open PO numbers: {po_list}. "
        "Return ONLY valid JSON with keys: po_number (str|null), event_type "
        "(delay|partial_shipment|price_change|cancellation|confirmation|ambiguous), "
        "eta_slip_days (int), revised_eta_date (YYYY-MM-DD|null), partial_shipped_qty (int|null), "
        "delayed_remaining_qty (int|null), new_unit_price (float|null), unit_price_delta (float), "
        "reason (str), extraction_confidence (0.0-1.0, <0.8 if uncertain/missing PO).\n\n"
        f"EMAIL:\n{raw_text}"
    )


def _parse_with_gemini(raw_text: str, known_open_pos: Dict[str, Dict], api_key: str) -> ParsedSupplierSignal:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.0-flash:generateContent?key={api_key}"
    payload = {
        "contents": [{"parts": [{"text": _llm_prompt(raw_text, known_open_pos)}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.0},
    }
    resp = httpx.post(url, json=payload, timeout=10.0)
    resp.raise_for_status()
    txt = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
    data = json.loads(txt)
    data["parser_backend"] = "gemini"
    data["needs_human_clarification"] = float(data.get("extraction_confidence", 0.5)) < 0.85
    sig = ParsedSupplierSignal.model_validate(data)
    sig.drafted_reply = _build_draft_reply(sig)
    return sig


def _parse_with_openai(raw_text: str, known_open_pos: Dict[str, Dict], api_key: str) -> ParsedSupplierSignal:
    url = "https://api.openai.com/v1/chat/completions"
    payload = {
        "model": "gpt-4o-mini",
        "temperature": 0.0,
        "response_format": {"type": "json_object"},
        "messages": [{"role": "user", "content": _llm_prompt(raw_text, known_open_pos)}],
    }
    resp = httpx.post(url, json=payload, headers={"Authorization": f"Bearer {api_key}"}, timeout=10.0)
    resp.raise_for_status()
    txt = resp.json()["choices"][0]["message"]["content"]
    data = json.loads(txt)
    data["parser_backend"] = "openai"
    data["needs_human_clarification"] = float(data.get("extraction_confidence", 0.5)) < 0.85
    sig = ParsedSupplierSignal.model_validate(data)
    sig.drafted_reply = _build_draft_reply(sig)
    return sig
