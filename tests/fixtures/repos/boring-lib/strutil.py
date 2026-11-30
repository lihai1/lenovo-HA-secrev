"""A small, clean string utility library — the "boring repo" fixture (SPEC §6).

Expected outcome: zero observations, honest coverage notes.
"""


def shout(text: str) -> str:
    return text.upper() + "!"


def is_palindrome(text: str) -> bool:
    cleaned = "".join(c.lower() for c in text if c.isalnum())
    return cleaned == cleaned[::-1]


def truncate(text: str, limit: int) -> str:
    if limit < 0:
        raise ValueError("limit must be non-negative")
    return text if len(text) <= limit else text[: limit - 1] + "…"
