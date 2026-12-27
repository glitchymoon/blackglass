import re
from typing import Final

# Characters that reorder the text on screen, or are not visible at all. With them, the employee
# could approve something other than what they read, or a name could slip past the masking.
# Joiners and variation selectors are included, although some emoji look plainer and some Persian
# and Indic words are spelled a little differently without them: no rule can tell for certain
# where they show. The employee reads the result before approving it.
_UNSEEN: Final = re.compile(
    "["
    "\x00-\x08\x0e-\x1f\x7f-\x84\x86-\x9f"  # control characters
    "\u00ad\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200d\u2060-\u2065\u3164"  # no width
    "\ufeff\uffa0\ufff0-\ufffb\U00013430-\U0001343f\U0001bca0-\U0001bca3\U0001d173-\U0001d17a"
    "\ufe00-\ufe0f"  # variation selectors
    "\u061c\u200e\u200f\u202a-\u202e\u2066-\u206f"  # writing direction
    "\U000e0000-\U000e0fff"  # tags and more variation selectors, which can spell out text
    "]"
)
_PAGE_BREAKS: Final = re.compile("[\x0b\x0c\x85]")
# Shows as a space, but the engine reads it as a character that a password may hold.
BLANK: Final = "\u2800"


def without_unseen(text: str) -> str:
    """Remove what a reader cannot see, but leave blank characters as they are."""
    return _UNSEEN.sub("", _PAGE_BREAKS.sub("\n", text))


def readable(text: str) -> str:
    """Remove what a reader cannot see, so that the text on screen is all there is.

    Cleaning a clean text changes nothing.
    """
    return without_unseen(text).replace(BLANK, " ")
