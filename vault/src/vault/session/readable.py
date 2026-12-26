import re
from typing import Final
from unicodedata import category

# Characters that reorder the text on screen, or are not visible at all. With them, the employee
# could approve something other than what they read, or a name could slip past the masking.
_UNSEEN: Final = re.compile(
    "["
    "\x00-\x08\x0e-\x1f\x7f-\x84\x86-\x9f"  # control characters
    "\u00ad\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b\u2060-\u2065\u3164"  # no width
    "\ufe00-\ufe0d\ufeff\uffa0\ufff0-\ufffb\U0001bca0-\U0001bca3\U0001d173-\U0001d17a"
    "\u061c\u200e\u200f\u202a-\u202e\u2066-\u206f"  # writing direction
    "\U000e0000-\U000e0fff"  # tags and extra variation selectors, which can spell out text
    "]"
)
# Emoji need these two, which choose between a drawing and a plain symbol.
_EMOJI_STYLE: Final = re.compile("(.?)([\ufe0e\ufe0f]+)", re.DOTALL)
# Some scripts and emoji need these two joiners, one at a time and between their own letters.
_STRAY_JOINERS: Final = re.compile(
    "[\u200c\u200d]{2,}|(?<![^\x00-\x7f])[\u200c\u200d]|[\u200c\u200d](?![^\x00-\x7f])"
)
_PAGE_BREAKS: Final = re.compile("[\x0b\x0c\x85]")


def _keep_one_after_a_symbol(match: re.Match[str]) -> str:
    before, style = match.groups()
    symbol = bool(before) and not before.isascii() and category(before).startswith("S")
    return before + style[0] if symbol else before


def readable(text: str) -> str:
    """Remove what a reader cannot see, so that the text on screen is all there is.

    Cleaning a clean text changes nothing.
    """
    text = _UNSEEN.sub("", _PAGE_BREAKS.sub("\n", text))
    return _STRAY_JOINERS.sub("", _EMOJI_STYLE.sub(_keep_one_after_a_symbol, text))
