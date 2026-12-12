import re
from decimal import Decimal
from typing import Optional, Tuple
from django.db.models import Q


def _parse_amount(num_str: str, k_suffix: Optional[str]) -> Optional[Decimal]:
    try:
        val = Decimal(num_str)
        if k_suffix:
            val *= Decimal("1000")
        return val
    except Exception:
        return None


def extract_price_filters(query: str) -> Tuple[Optional[Decimal], Optional[Decimal], str]:
    """
    Extract min_price and max_price from natural-language search queries such as:
    - 'hotel in hyderabad under 500'
    - 'villas in goa below ₹5,000'
    - 'rooms between 1000 and 3000'
    - 'hotels above 2k in mumbai'
    Returns (min_price, max_price, remaining_query).
    """
    if not query:
        return None, None, ""

    # Preserve numbers with commas (e.g. 1,500 -> 1500) before cleaning
    text = re.sub(r"(?<=\d),(?=\d)", "", query.lower())
    min_price: Optional[Decimal] = None
    max_price: Optional[Decimal] = None

    # 1. Range patterns: "between 1000 and 3000", "from 1000 to 3000", "1000 to 3000", "1000 - 3000"
    range_patterns = [
        r"\b(?:between|from)\s*(?:rs\.?|inr|₹)?\s*(\d+(?:\.\d+)?)\s*(k)?\s*(?:and|to|-)\s*(?:rs\.?|inr|₹)?\s*(\d+(?:\.\d+)?)\s*(k)?\b",
        r"(?:rs\.?|inr|₹)?\s*(\d+(?:\.\d+)?)\s*(k)?\s*(?:to|-)\s*(?:rs\.?|inr|₹)?\s*(\d+(?:\.\d+)?)\s*(k)?\b",
    ]
    for idx, pattern in enumerate(range_patterns):
        match = re.search(pattern, text)
        if match:
            low = _parse_amount(match.group(1), match.group(2))
            high = _parse_amount(match.group(3), match.group(4))
            # Avoid misinterpreting small numbers like "2-3" unless preceded by between/from or >= 50
            if low is not None and high is not None and (idx == 0 or low >= 50 or high >= 50):
                min_price, max_price = (low, high) if low <= high else (high, low)
                text = text[: match.start()] + " " + text[match.end() :]
                break

    # 2. Upper bound patterns: "under 500", "below rs 1500", "less than 2k", "<= 1000", "within 3000", "lower 6k"
    if max_price is None:
        upper_patterns = [
            r"(?:\b(?:under|below|lower(?:\s+than)?|less\s+than|upto|up\s+to|within|max|maximum|cheaper\s+than|not\s+more\s+than|budget)\b|<=|<)\s*(?:rs\.?|inr|₹)?\s*(\d+(?:\.\d+)?)\s*(k)?\b",
            r"\b(\d+(?:\.\d+)?)\s*(k)?\s*(?:or\s+less|or\s+below|or\s+under|or\s+lower)\b",
        ]
        for pattern in upper_patterns:
            match = re.search(pattern, text)
            if match:
                val = _parse_amount(match.group(1), match.group(2))
                if val is not None:
                    max_price = val
                    text = text[: match.start()] + " " + text[match.end() :]
                    break

    # 3. Lower bound patterns: "above 1000", "over 2k", "more than 1500", ">= 500", "starting from 1000", "higher 6k"
    if min_price is None:
        lower_patterns = [
            r"(?:\b(?:above|over|higher(?:\s+than)?|more\s+than|greater\s+than|min|minimum|at\s+least|starting(?:\s+from|\s+at)?)\b|>=|>)\s*(?:rs\.?|inr|₹)?\s*(\d+(?:\.\d+)?)\s*(k)?\b",
            r"\b(\d+(?:\.\d+)?)\s*(k)?\s*(?:and\s+above|or\s+more|or\s+higher|\+)\b",
        ]
        for pattern in lower_patterns:
            match = re.search(pattern, text)
            if match:
                val = _parse_amount(match.group(1), match.group(2))
                if val is not None:
                    min_price = val
                    text = text[: match.start()] + " " + text[match.end() :]
                    break

    # 4. Approximate price: "around 2000" -> allow up to 20% above
    if min_price is None and max_price is None:
        approx_match = re.search(
            r"\b(?:around|approx|approximately)\s*(?:rs\.?|inr|₹)?\s*(\d+(?:\.\d+)?)\s*(k)?\b",
            text,
        )
        if approx_match:
            val = _parse_amount(approx_match.group(1), approx_match.group(2))
            if val is not None:
                max_price = (val * Decimal("1.2")).quantize(Decimal("1"))
                text = text[: approx_match.start()] + " " + text[approx_match.end() :]

    # 5. Bare currency token: "rs 500", "inr 1000", "₹500"
    if min_price is None and max_price is None:
        curr_match = re.search(r"(?:\brs\.?|\binr|₹)\s*(\d+(?:\.\d+)?)\s*(k)?\b", text)
        if curr_match:
            val = _parse_amount(curr_match.group(1), curr_match.group(2))
            if val is not None:
                max_price = val
                text = text[: curr_match.start()] + " " + text[curr_match.end() :]

    # 6. Bare price with place without keyword: "hyderabad 6k", "goa 5000", "hyderabad 500"
    if min_price is None and max_price is None:
        k_match = re.search(r"\b(\d+(?:\.\d+)?)\s*(k)\b", text)
        if k_match:
            val = _parse_amount(k_match.group(1), k_match.group(2))
            if val is not None:
                max_price = val
                text = text[: k_match.start()] + " " + text[k_match.end() :]
        else:
            bare_num_match = re.search(
                r"\b(\d{3,5}(?:\.\d+)?)\b(?!\s*(?:star|bhk|bedroom|bedrooms|bed|beds|guest|guests|room|rooms|night|nights|day|days)\b)",
                text,
            )
            if bare_num_match:
                val = _parse_amount(bare_num_match.group(1), None)
                if val is not None and Decimal("100") <= val <= Decimal("99999"):
                    max_price = val
                    text = text[: bare_num_match.start()] + " " + text[bare_num_match.end() :]

    return min_price, max_price, text


def build_price_q(
    min_price: Optional[Decimal],
    max_price: Optional[Decimal],
    base_field: str,
    dynamic_field: str,
) -> Q:
    """Build a Q filter respecting dynamic price overrides with fallback to base price."""
    q = Q()
    if min_price is not None:
        q &= (
            Q(**{f"{dynamic_field}__gte": min_price})
            | Q(**{f"{dynamic_field}__isnull": True, f"{base_field}__gte": min_price})
        )
    if max_price is not None:
        q &= (
            Q(**{f"{dynamic_field}__lte": max_price})
            | Q(**{f"{dynamic_field}__isnull": True, f"{base_field}__lte": max_price})
        )
    return q
