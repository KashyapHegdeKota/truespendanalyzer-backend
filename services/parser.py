"""
services/parser.py

For PDFs where unpdf extracts text as a single blob with misaligned columns,
we skip regex parsing entirely and let Claude extract transactions directly
from the raw text. The regex approach is kept as _parse_structured() for
PDFs that do have proper line-separated text.
"""

import os
import re
from dataclasses import dataclass, field


DEBUG = os.getenv("DEBUG", "false").lower() == "true"


@dataclass
class Transaction:
    date: str
    description: str
    amount: float
    balance: float | None = None
    raw: str = field(default="", repr=False)


def parse_transactions(text: str) -> list[Transaction]:
    
    lines = _split_into_lines(text)
    transactions: list[Transaction] = []

    for line in lines:
        line = line.strip()
        if not line or _SKIP_PATTERNS.match(line):
            continue
        tx = _try_layout_b(line) or _try_layout_a(line)
        if tx:
            transactions.append(tx)
            if DEBUG:
                print(f"[PARSED] {tx}")
        else:
            if DEBUG:
                print(f"[SKIP]   {line!r}")

    return transactions


def is_blob(text: str) -> bool:
    """True when the PDF text came out as a single unstructured blob."""
    lines = [l for l in text.splitlines() if l.strip()]
    return len(lines) <= 5


# ── Helpers ───────────────────────────────────────────────────────────────────

def _split_into_lines(text: str) -> list[str]:
    lines = text.splitlines()
    if len([l for l in lines if l.strip()]) > 5:
        return lines

    # Inject newline before each date token
    date_boundary = re.compile(
        r"(?<!\d)(?=\b(?:\d{1,2}\s+(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?"
        r"|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?"
        r"|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?))\b)",
        re.IGNORECASE,
    )
    reconstructed = date_boundary.sub("\n", text)
    if DEBUG:
        print("[SPLIT] Reconstructed lines:")
        for l in reconstructed.splitlines():
            if l.strip():
                print(f"  {l!r}")
    return reconstructed.splitlines()


def _parse_amount(raw: str) -> float:
    return float(re.sub(r"[^\d.]", "", raw))


_AMT = r"(?:£|\$|€)?(\d{1,3}(?:,\d{3})*\.\d{2})"

_DATE_PATTERNS = [
    r"(\d{1,2}\s+(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?"
    r"|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)(?:\s+\d{4})?)",
    r"(\d{1,2}[\/\-]\d{1,2}[\/\-]\d{2,4})",
    r"(\d{4}[\/\-]\d{2}[\/\-]\d{2})",
]
_DATE = r"(?:" + "|".join(_DATE_PATTERNS) + r")"

_LAYOUT_B = re.compile(
    rf"^{_DATE}\s+(?P<description>.+?)\s+{_AMT}?\s*{_AMT}?\s*{_AMT}$",
    re.IGNORECASE,
)
_LAYOUT_A = re.compile(
    rf"^{_DATE}\s+(?P<description>.+?)\s+{_AMT}\s+{_AMT}$",
    re.IGNORECASE,
)
_SKIP_PATTERNS = re.compile(
    r"^\s*(?:date|description|balance|total|statement|page|brought forward"
    r"|opening|closing|summary|continued|account)\b",
    re.IGNORECASE,
)
_CREDIT_KEYWORDS = re.compile(
    r"\b(?:deposit|credit|salary|payment\s+received|refund|transfer\s+in"
    r"|direct\s+deposit|payroll|income|interest\s+earned"
    r"|biweekly|bi-weekly|wages|bacs|faster\s+payment)\b",
    re.IGNORECASE,
)


def _extract_date(m: re.Match) -> str:
    for g in m.groups():
        if g and re.search(r"\d", g) and not re.match(r"[\d,]+\.\d{2}", g):
            return g.strip()
    return ""


def _try_layout_b(line: str) -> Transaction | None:
    m = _LAYOUT_B.match(line)
    if not m:
        return None
    description = m.group("description").strip()
    amounts = [g for g in m.groups() if g and re.match(r"[\d,]+\.\d{2}", g.replace("£","").replace("$","").replace("€",""))]
    if len(amounts) < 2:
        return None
    balance = _parse_amount(amounts[-1])
    value = _parse_amount(amounts[0])
    if len(amounts) == 3:
        amount = _parse_amount(amounts[1]) - value
    else:
        is_credit = bool(_CREDIT_KEYWORDS.search(description))
        amount = value if is_credit else -value
    return Transaction(date=_extract_date(m), description=description, amount=amount, balance=balance, raw=line)


def _try_layout_a(line: str) -> Transaction | None:
    m = _LAYOUT_A.match(line)
    if not m:
        return None
    description = m.group("description").strip()
    amounts = [g for g in m.groups() if g and re.match(r"[\d,]+\.\d{2}", g.replace("£","").replace("$","").replace("€",""))]
    if len(amounts) < 2:
        return None
    value = _parse_amount(amounts[0])
    balance = _parse_amount(amounts[1])
    is_credit = bool(_CREDIT_KEYWORDS.search(description))
    amount = value if is_credit else -value
    return Transaction(date=_extract_date(m), description=description, amount=amount, balance=balance, raw=line)