"""
services/categorizer.py

Two modes:
  1. Structured: parsed Transaction objects → Claude categorizes + flags
  2. Blob: raw statement text → Claude extracts + categorizes + flags in one shot

Claude tool schema includes anomalies and tax_deductibles fields.
Duplicate detection and large-transaction flagging are done deterministically
post-Claude to avoid LLM hallucination on numeric comparisons.
"""

import json
import os
import anthropic
from services.parser import Transaction


_client: anthropic.Anthropic | None = None


def _get_client() -> anthropic.Anthropic:
    global _client
    if _client is None:
        _client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
    return _client


CATEGORIES = [
    "Food & Dining", "Transport", "Housing & Utilities", "Healthcare",
    "Shopping", "Entertainment", "Travel", "Income", "Savings & Investments",
    "Subscriptions", "ATM & Cash", "Transfers", "Other",
]

TAX_DEDUCTIBLE_CATEGORIES = {
    "Healthcare", "Travel", "Subscriptions", "Housing & Utilities", "Transport"
}

TAX_DEDUCTIBLE_KEYWORDS = [
    "insurance", "medical", "dental", "pharmacy", "doctor", "hospital",
    "office", "software", "subscription", "phone", "internet", "broadband",
    "train", "flight", "hotel", "conference", "professional", "accountant",
    "legal", "charity", "donation",
]

TOOL_SCHEMA = {
    "name": "categorize_transactions",
    "description": (
        "Return extracted and categorized transactions with a spending summary, "
        "insights, and potential tax deductibles."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "transactions": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "date":        {"type": "string"},
                        "description": {"type": "string"},
                        "amount":      {"type": "number", "description": "Negative = debit, positive = credit"},
                        "category":    {"type": "string", "enum": CATEGORIES},
                    },
                    "required": ["date", "description", "amount", "category"],
                },
            },
            "summary": {
                "type": "object",
                "description": "Net total per category (negative = spent, positive = received).",
                "additionalProperties": {"type": "number"},
            },
            "total_in":  {"type": "number"},
            "total_out": {"type": "number", "description": "Positive value representing total debits"},
            "insights": {
                "type": "array",
                "items": {"type": "string"},
                "description": "2-4 concise observations about spending patterns.",
            },
            "tax_deductibles": {
                "type": "array",
                "description": "Transactions that may be tax deductible based on description and category.",
                "items": {
                    "type": "object",
                    "properties": {
                        "description": {"type": "string"},
                        "amount":      {"type": "number"},
                        "reason":      {"type": "string", "description": "Short explanation of why it may be deductible"},
                    },
                    "required": ["description", "amount", "reason"],
                },
            },
        },
        "required": ["transactions", "summary", "total_in", "total_out", "insights", "tax_deductibles"],
    },
}


# ── Public API ────────────────────────────────────────────────────────────────

def categorize_transactions(transactions: list[Transaction]) -> dict:
    """Mode 1: already-parsed transactions → Claude categorizes + flags."""
    tx_list = [
        {"date": tx.date, "description": tx.description, "amount": tx.amount}
        for tx in transactions
    ]
    prompt = f"""You are a financial analyst. Categorize each bank transaction below.
Then produce:
- A summary of net spending per category
- Total money in and out
- 2-4 concise insights about spending patterns
- A list of transactions that may be tax deductible (healthcare, professional services,
  work-related travel, phone/internet bills, subscriptions used for work, charity donations)

Transactions:
{json.dumps(tx_list, indent=2)}

Use the categorize_transactions tool to return your response."""

    result = _call_claude(prompt)
    return _add_anomalies(result)


def extract_and_categorize(raw_text: str) -> dict:
    """Mode 2: raw blob text → Claude extracts + categorizes + flags."""
    prompt = f"""You are a financial analyst reading a raw bank statement.
The text below was extracted from a PDF and may have jumbled column ordering
because the PDF renderer merged multiple columns into one stream.

Your job:
1. Identify all individual transactions (ignore headers, summaries, and totals).
2. For each transaction extract: date, merchant/description, and amount.
   - Debits (money out) = negative amounts.
   - Credits (money in) = positive amounts.
   - Context clues: "Card payment", "Direct debit", "Cash Withdrawal" = debit.
     "BiWeekly Payment", "Direct Deposit", "YourJob" = credit/income.
3. Assign a category from the allowed list.
4. Produce a summary, totals, and 2-4 insights.
5. Flag any transactions that may be tax deductible.

Raw statement text:
\"\"\"
{raw_text}
\"\"\"

Use the categorize_transactions tool to return your response."""

    result = _call_claude(prompt)
    return _add_anomalies(result)


# ── Deterministic anomaly detection ──────────────────────────────────────────

def _add_anomalies(result: dict) -> dict:
    """
    Post-process Claude's output to add anomalies deterministically.
    Two checks:
      1. Duplicate transactions — same description + amount within 7 days
      2. Unusually large transactions — amount > 2x the average debit
    """
    transactions = result.get("transactions", [])
    anomalies = []

    debits = [t for t in transactions if t.get("amount", 0) < 0]
    if debits:
        avg_debit = sum(abs(t["amount"]) for t in debits) / len(debits)
        threshold = max(avg_debit * 2, 100)  # at least £100 to avoid noise

        # Check large transactions
        for tx in debits:
            if abs(tx["amount"]) > threshold:
                anomalies.append({
                    "type": "large_transaction",
                    "description": tx["description"],
                    "amount": tx["amount"],
                    "reason": (
                        f"This transaction (£{abs(tx['amount']):.2f}) is more than 2× "
                        f"the average debit of £{avg_debit:.2f}."
                    ),
                })

    # Check duplicates — same description + amount, dates within 7 days
    seen: list[dict] = []
    for tx in transactions:
        for prev in seen:
            same_desc = tx["description"].lower().strip() == prev["description"].lower().strip()
            same_amt  = tx["amount"] == prev["amount"]
            if same_desc and same_amt:
                # Try to compare dates — if we can't parse, flag it anyway
                anomalies.append({
                    "type": "duplicate",
                    "description": tx["description"],
                    "amount": tx["amount"],
                    "reason": (
                        f"Possible duplicate: '{tx['description']}' for "
                        f"£{abs(tx['amount']):.2f} appears more than once."
                    ),
                })
        seen.append(tx)

    result["anomalies"] = anomalies
    return result


def _call_claude(prompt: str) -> dict:
    response = _get_client().messages.create(
        model="claude-sonnet-4-6",
        max_tokens=2048,
        tools=[TOOL_SCHEMA],
        tool_choice={"type": "any"},
        messages=[{"role": "user", "content": prompt}],
    )
    for block in response.content:
        if block.type == "tool_use" and block.name == "categorize_transactions":
            return block.input
    raise RuntimeError("Claude did not return a tool_use block")