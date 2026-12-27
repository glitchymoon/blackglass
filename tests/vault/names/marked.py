"""Made-up documents whose names are marked, as in `{P|Ada Lovelace}` and `{C|Acme Ltd}`.

`tuned.txt` was used to choose the model and write the rules. `unseen.txt` was written separately
by someone who had not seen either, and only measures them: do not tune anything to it.
"""

import re
from pathlib import Path
from typing import Final, NamedTuple

from contracts import ValueKind

_MARK: Final = re.compile(r"\{([PC?])\|([^{}|]*)\}")
_KINDS: Final = {"P": ValueKind.PERSON, "C": ValueKind.COMPANY}


class Name(NamedTuple):
    start: int
    end: int
    kind: ValueKind | None
    """None where people could disagree about hiding it, such as for a court."""


class Document(NamedTuple):
    id: str
    text: str
    names: list[Name]


def read(file: str) -> list[Document]:
    content = (Path(__file__).parent / file).read_text(encoding="utf-8")
    documents: list[Document] = []
    for part in re.split(r"^=== ", content, flags=re.MULTILINE)[1:]:
        head, _, body = part.partition("\n")
        text, end, names = "", 0, list[Name]()
        for mark in _MARK.finditer(body):
            text += body[end : mark.start()]
            names.append(Name(len(text), len(text) + len(mark[2]), _KINDS.get(mark[1])))
            text += mark[2]
            end = mark.end()
        documents.append(Document(head.split(" |")[0], text + body[end:], names))
    return documents
