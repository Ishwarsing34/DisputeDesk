"""Receipt checks. The extracted text is untrusted data: it can help find a payment, never decide."""

import io
import re
from dataclasses import dataclass

from PIL import Image, UnidentifiedImageError
from pypdf import PdfReader
from pypdf.errors import PyPdfError

from api.guards.injection import clean
from api.guards.pii import mask
from api.money import rupees_to_paise

MAX_BYTES = 2 * 1024 * 1024
MAX_PAGES = 3
MAX_PIXELS = 20_000_000
MAX_TEXT = 4_000


class FileRejected(ValueError):
    """The message is safe to show to the customer."""


@dataclass(frozen=True)
class Receipt:
    media_type: str
    text: str  # empty when nothing could be read


def _kind(content: bytes) -> str:
    """Trust the bytes, not the file name or the browser's content type."""
    if content.startswith(b"%PDF-"):
        return "application/pdf"
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    raise FileRejected("Upload a PDF, PNG or JPEG file.")


def safe_text(text: str) -> str:
    return mask(clean(text))[:MAX_TEXT]


def read_receipt(content: bytes) -> Receipt:
    """CPU-bound: call it in a thread."""
    if not content:
        raise FileRejected("This file is empty.")
    if len(content) > MAX_BYTES:
        raise FileRejected("Files can be up to 2 MB.")
    kind = _kind(content)
    if kind != "application/pdf":
        try:
            with Image.open(io.BytesIO(content)) as image:
                if image.width * image.height > MAX_PIXELS:
                    raise FileRejected("This image is too large. Try a smaller one.")
                image.verify()
        except (UnidentifiedImageError, OSError, SyntaxError, Image.DecompressionBombError) as exc:
            raise FileRejected("This image could not be opened.") from exc
        return Receipt(kind, "")
    try:
        reader = PdfReader(io.BytesIO(content))
        if reader.is_encrypted:
            raise FileRejected("This PDF is locked. Upload an unlocked copy.")
        if len(reader.pages) > MAX_PAGES:
            raise FileRejected(f"Receipts can have up to {MAX_PAGES} pages.")
        text = "\n".join(page.extract_text() or "" for page in reader.pages)
    except FileRejected:
        raise
    except (PyPdfError, ValueError, KeyError, TypeError, RecursionError, OSError) as exc:
        raise FileRejected("This PDF could not be opened.") from exc
    return Receipt(kind, safe_text(text))


_AMOUNT = re.compile(r"(?:₹|\brs\.?|\binr)\s*(\d[\d,]*(?:\.\d{1,2})?)", re.I)


def conflicts_with(text: str, payment_ids: set[str], amount_paise: int) -> bool:
    """The receipt names one of these payments but shows only other amounts."""
    if not any(payment_id in text for payment_id in payment_ids):
        return False
    amounts = {rupees_to_paise(m.rstrip(".")) for m in _AMOUNT.findall(text)}
    return bool(amounts) and amount_paise not in amounts
