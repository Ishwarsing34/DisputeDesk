"""Money is whole paise everywhere. Rupees exist only at the edges, as text."""

from decimal import Decimal, InvalidOperation


def rupees_to_paise(text: str) -> int:
    try:
        paise = Decimal(text.replace(",", "").strip()) * 100
    except InvalidOperation as exc:
        raise ValueError(f"not an amount: {text!r}") from exc
    if not paise.is_finite() or paise != paise.to_integral_value():
        raise ValueError(f"not a whole number of paise: {text!r}")
    return int(paise)


def format_inr(paise: int) -> str:
    """₹1,23,456.50, using Indian digit grouping."""
    rupees, rest = divmod(abs(paise), 100)
    digits = str(rupees)
    head, tail = digits[:-3], digits[-3:]
    groups: list[str] = []
    while head:
        groups.insert(0, head[-2:])
        head = head[:-2]
    text = ",".join([*groups, tail])
    return f"{'-' if paise < 0 else ''}₹{text}" + (f".{rest:02d}" if rest else "")
