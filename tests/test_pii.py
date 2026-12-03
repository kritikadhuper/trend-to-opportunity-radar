"""Tests for app/pii.py. All text is FAKE."""

from app.pii import scrub


def test_email_is_replaced():
    assert scrub("mail me at fake.person@example.com pls") == ("mail me at [EMAIL] pls", True)


def test_plus91_phone_is_replaced():
    assert scrub("call +91 98765 43210 for info") == ("call [PHONE] for info", True)
    assert scrub("call +919876543210") == ("call [PHONE]", True)


def test_ten_digit_phone_is_replaced():
    assert scrub("whatsapp 9876543210 now") == ("whatsapp [PHONE] now", True)


def test_handle_is_replaced():
    assert scrub("@FAKEhandle_99 thanks for this") == ("[USER] thanks for this", True)


def test_url_is_replaced():
    assert scrub("buy at https://fake.example.com/x?y=1 today") == ("buy at [URL] today", True)


def test_hinglish_sentence_is_unchanged():
    text = "mujhe white cast aata hai, oily skin ke liye kya use karu?"
    assert scrub(text) == (text, False)


def test_prices_and_years_are_not_phones():
    text = "bought it for ₹1299 in 2025, SPF 50"
    assert scrub(text) == (text, False)
