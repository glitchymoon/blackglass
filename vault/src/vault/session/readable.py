import re
from typing import Final

# Characters that reorder the text on screen, or are not visible at all. With them, the employee
# could approve something other than what they read.
_UNSEEN: Final = re.compile(
    "["
    "\\x00-\\x08\\x0e-\\x1f\\x7f-\\x84\\x86-\\x9f"  # control characters
    "\\u00ad\\u200b\\u2060-\\u2065\\ufeff\\ufff9-\\ufffb"  # no width
    "\\u061c\\u200e\\u200f\\u202a-\\u202e\\u2066-\\u206f"  # writing direction
    "\\U000e0000-\\U000e0fff"  # tags and extra variation selectors, which can spell out text
    "]"
    # Some scripts and emoji need these two joiners, one at a time and between their own letters.
    "|[\\u200c\\u200d]{2,}"
    "|(?<![^\\x00-\\x7f])[\\u200c\\u200d]"
    "|[\\u200c\\u200d](?![^\\x00-\\x7f])"
)
_PAGE_BREAKS: Final = re.compile("[\\x0b\\x0c\\x85]")


def readable(text: str) -> str:
    """Remove what a reader cannot see, so that the text on screen is all there is."""
    return _PAGE_BREAKS.sub("\n", _UNSEEN.sub("", text))
