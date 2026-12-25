"""Translated prompt files must use the placeholders of the English file.

A translated placeholder name is a KeyError in str.format(), or stays in the
prompt as literal text where the value is inserted with str.replace().
"""

import string
from pathlib import Path

import pytest

_PROMPTS = Path(__file__).resolve().parents[3] / "src" / "muse" / "data" / "prompts"
_TRANSLATED = sorted(
    path for path in _PROMPTS.glob("*/*.txt")
    if path.parent.name != "en" and (_PROMPTS / "en" / path.name).is_file()
)


def _placeholders(path):
    text = path.read_text(encoding="utf-8")
    return {name for _text, name, _spec, _conversion in string.Formatter().parse(text) if name is not None}


def test_translations_were_found():
    assert _TRANSLATED


@pytest.mark.unit
@pytest.mark.parametrize("path", _TRANSLATED, ids=lambda p: f"{p.parent.name}-{p.stem}")
def test_placeholders_match_the_english_prompt(path):
    assert _placeholders(path) == _placeholders(_PROMPTS / "en" / path.name)
