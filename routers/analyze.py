"""
routers/analyze.py

Pipeline:
  1. Hash scrubbed text → check cache
  2. Cache hit → return cached result + duplicate flag
  3. Cache miss:
       a. Try regex parsing → categorize structured transactions
       b. If regex yields nothing (blob PDF) → Claude extracts + categorizes directly
  4. Cache + return
"""

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from services.parser import parse_transactions, is_blob
from services.categorizer import categorize_transactions, extract_and_categorize
from services.cache import cache, AnalysisCache

router = APIRouter()


class RedactionMeta(BaseModel):
    redactions: dict[str, int] = {}

class AnalyzeRequest(BaseModel):
    text: str
    fileName: str
    fileSize: int
    numPages: int
    meta: RedactionMeta

class AnalyzeResponse(BaseModel):
    transactions_found: int
    result: dict
    cached: bool
    cache_age_seconds: int
    extraction_mode: str   # "regex" | "llm" — useful for debugging


@router.post("/analyze", response_model=AnalyzeResponse)
def analyze_statement(body: AnalyzeRequest):

    if not body.text or not body.text.strip():
        raise HTTPException(status_code=400, detail="No text provided.")

    content_hash = AnalysisCache.hash(body.text)

    # ── Cache check ───────────────────────────────────────────────────────────
    cached_entry = cache.get(content_hash)
    if cached_entry:
        return AnalyzeResponse(
            transactions_found=cached_entry.result["transactions_found"],
            result=cached_entry.result["result"],
            cached=True,
            cache_age_seconds=cached_entry.age_seconds(),
            extraction_mode=cached_entry.result.get("extraction_mode", "unknown"),
        )

    # ── Try regex parsing first ───────────────────────────────────────────────
    transactions = parse_transactions(body.text)
    extraction_mode = "regex"

    if transactions:
        result = categorize_transactions(transactions)
        transactions_found = len(transactions)
    else:
        # ── Fallback: let Claude extract + categorize from raw blob ───────────
        extraction_mode = "llm"
        result = extract_and_categorize(body.text)
        transactions_found = len(result.get("transactions", []))

        if transactions_found == 0:
            raise HTTPException(
                status_code=422,
                detail="Could not extract any transactions from this statement.",
            )

    # ── Cache + return ────────────────────────────────────────────────────────
    payload = {
        "transactions_found": transactions_found,
        "result": result,
        "extraction_mode": extraction_mode,
    }
    cache.set(content_hash, payload)

    return AnalyzeResponse(
        transactions_found=transactions_found,
        result=result,
        cached=False,
        cache_age_seconds=0,
        extraction_mode=extraction_mode,
    )


@router.get("/cache/stats")
def cache_stats():
    return {"entries": cache.size(), "ttl_seconds": 1800}