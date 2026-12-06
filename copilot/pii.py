"""Keep customer PII (phone numbers, emails) out of logs and traces.

Tools are designed not to return PII in the first place; this is the second
line of defence for everything that gets *logged*: user questions ("remind
+91 98470 12345 about her pickup"), model output and exception text all pass
through `redact()` via `PIIRedactingFilter` before reaching a handler.
"""

from __future__ import annotations

import logging
import re

# A phone-like run: optional +, then 10-15 digits that may be split by spaces,
# dots or dashes (e.g. +91 98470 12345, 98470-12345, 0484 2345678).
# Requiring >= 10 digits keeps dates (2026-12-20), SKUs and amounts intact.
_PHONE = re.compile(r"(?<![\w-])\+?\d(?:[\s.-]?\d){9,14}(?![\w-])")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def redact(text: str) -> str:
    """Replace phone numbers and email addresses with placeholders."""
    text = _EMAIL.sub("[email]", text)
    return _PHONE.sub("[phone]", text)


class PIIRedactingFilter(logging.Filter):
    """Redacts the fully formatted message, so `%s` arguments are covered too."""

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        if record.exc_info:
            # Exception text is formatted by the handler later; render it now
            # so it can be redacted, then drop the raw exception.
            message = f"{message}\n{logging.Formatter().formatException(record.exc_info)}"
            record.exc_info = None
            record.exc_text = None
        record.msg = redact(message)
        record.args = None
        return True


def configure_logging(level: str = "INFO") -> None:
    """Root logging with PII redaction on every handler."""
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    handler.addFilter(PIIRedactingFilter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
