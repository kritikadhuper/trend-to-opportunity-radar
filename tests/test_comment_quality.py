"""Tests for app/comment_quality.py. All text is FAKE."""

from pathlib import Path

import yaml

from app.comment_quality import is_low_signal

CONFIG = Path(__file__).resolve().parent.parent / "config" / "youtube.yaml"
PHRASES = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))["low_signal_phrases"]


def test_short_praise_with_emoji_is_low_signal():
    assert is_low_signal("nice video 🔥", PHRASES) is True


def test_hinglish_question_is_not_low_signal():
    text = "mujhe white cast aata hai, oily skin ke liye kya use karu?"
    assert is_low_signal(text, PHRASES) is False


def test_only_emojis_and_punctuation_is_low_signal():
    assert is_low_signal("🔥🔥❤️ !!!", PHRASES) is True


def test_mainly_generic_praise_is_low_signal():
    # 6 words, but only "so much" is left once the phrases are removed.
    assert is_low_signal("Thank you mam, very helpful so much", PHRASES) is True


def test_praise_plus_real_question_is_not_low_signal():
    assert is_low_signal("thank you mam, can I use retinol with niacinamide?", PHRASES) is False


def test_placeholders_do_not_count_as_words():
    assert is_low_signal("@FAKEuser https://fake.example.com wow", PHRASES) is True
