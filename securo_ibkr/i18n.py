"""The notifications' texts, from `locales/<language>.json`, laid out like Securo's own (D29).

`{{name}}` in a text is a placeholder. Pass keys whole, as literals:
`tests/test_notifications.py` then finds one that is missing.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

_PLACEHOLDER = re.compile(r"\{\{(\w+)\}\}")
ENGLISH = "en"
#: A language's code as Securo takes it. It drops a whole notification, in every language, over one it doesn't.
_LOCALE = re.compile(r"[a-z]{2,3}(-[A-Z]{2})?")

#: Each language's texts, by its code ("en", "pt-BR").
LOCALES: dict[str, dict] = {
    path.stem: json.loads(path.read_text(encoding="utf-8"))
    for path in sorted((Path(__file__).parent / "locales").glob("*.json"))
    if _LOCALE.fullmatch(path.stem)
}


def _text(locale: str, key: str, values: dict[str, object]) -> str:
    found = LOCALES[locale]
    for part in key.split("."):
        found = found[part]
    # In one pass, so a value that holds braces of its own is left as it is.
    return _PLACEHOLDER.sub(lambda match: str(values[match.group(1)]), found)


def texts(key: str, **values: object) -> dict[str, str]:
    """The text at `key` ("notifications.queryToFix.section") in every language, as Securo takes it.

    A language whose own text is missing or wrong is left out: Securo shows its readers the English one.
    """
    found = {ENGLISH: _text(ENGLISH, key, values)}
    for locale in LOCALES.keys() - {ENGLISH}:
        try:
            found[locale] = _text(locale, key, values)
        except (KeyError, TypeError):
            continue
    return found
