import logging

import pytest

from copilot.pii import PIIRedactingFilter, redact


@pytest.mark.parametrize(
    "text",
    [
        "call +91 98470 12345 now",
        "call 9847012345 now",
        "call +919847012345 now",
        "call 98470-12345 now",
        "landline 0484 2345678",
        "call +971 50 123 4567",
    ],
)
def test_phone_numbers_are_redacted(text):
    out = redact(text)
    assert "[phone]" in out
    assert not any(ch.isdigit() for ch in out.replace("[phone]", ""))


def test_emails_are_redacted():
    assert redact("mail anu.k+x@example.com please") == "mail [email] please"


@pytest.mark.parametrize(
    "text",
    [
        "free on 2026-12-20 at Branch 2",
        "SKU DBR-LEH-0042 costs ₹15000.00",
        "booking DBR-2026-00123 for 3 days",
        "total ₹1,25,000 across 42 items",
    ],
)
def test_ordinary_business_text_is_untouched(text):
    assert redact(text) == text


def test_filter_redacts_args_and_exceptions():
    record = logging.LogRecord(
        "t", logging.ERROR, __file__, 1, "user said %s", ("+91 98470 12345",), None
    )
    try:
        raise ValueError("bad phone 9847012345")
    except ValueError:
        import sys

        record.exc_info = sys.exc_info()
    PIIRedactingFilter().filter(record)
    message = record.getMessage()
    assert "9847012345" not in message and "98470 12345" not in message
    assert "user said [phone]" in message and "ValueError: bad phone [phone]" in message
