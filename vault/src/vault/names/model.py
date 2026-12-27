"""Runs the name model (GLiNER small v2.5) on this machine. It never needs a network.

This is the little of the GLiNER package that finding names takes, without PyTorch.
"""

import os
import re
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, NamedTuple

import numpy as np

from contracts import ValueKind

MODEL_FILE: Final = "model.onnx"
TOKENIZER_FILE: Final = "tokenizer.model"

# What the model is asked for. Other words for the same thing found fewer names.
_LABELS: Final = (("person", ValueKind.PERSON), ("company", ValueKind.COMPANY))
# Low on purpose: a word hidden by mistake comes back in the answer, a missed name does not.
_THRESHOLD: Final = 0.15
_MAX_NAME_WORDS: Final = 12

# Fixed by the model.
_START, _END, _LABEL, _LABELS_END = 1, 2, 128001, 128002
_WORD: Final = re.compile(r"\w[\w\u0300-\u036f]*(?:[-_][\w\u0300-\u036f]+)*|\S|\t|\n(?=[^\n]*\t)")
# The model does not see white space, so it would read the cells of a table as one sentence.
_CELL_BORDER: Final = "|"

# Attention needs memory for every pair of tokens, so hostile text must not choose their number.
_CHUNK_WORDS: Final = 250
_CHUNK_TOKENS: Final = 600
_WORD_TOKENS: Final = 16
_WORD_CHARS: Final = 64


class Found(NamedTuple):
    start: int
    end: int
    kind: ValueKind


@dataclass(frozen=True)
class _Word:
    start: int
    end: int
    tokens: Sequence[int]


class NameModel:
    """Loading takes about a second, and raises if a file is missing or broken."""

    def __init__(self, folder: Path, threads: int) -> None:
        # The library reports its use to Microsoft unless this is set before it is imported.
        os.environ["ORT_DISABLE_TELEMETRY"] = "1"
        # Imported here because tests and vaults without a model should not pay for it.
        import onnxruntime  # pyright: ignore[reportMissingTypeStubs]
        import sentencepiece

        runtime: Any = onnxruntime
        options = runtime.SessionOptions()
        options.intra_op_num_threads = threads
        options.log_severity_level = 4  # fatal only: nothing about the document in a log
        self._session: Any = runtime.InferenceSession(
            str(folder / MODEL_FILE), options, providers=["CPUExecutionProvider"]
        )
        tokenizer: Any = sentencepiece.SentencePieceProcessor(
            model_file=str(folder / TOKENIZER_FILE)
        )
        self._encode: Callable[[str], list[int]] = tokenizer.encode
        self._prompt = [
            token for label, _ in _LABELS for token in (_LABEL, *self._encode(label))
        ] + [_LABELS_END]

    def find(self, text: str) -> Iterator[list[Found]]:
        """The names in each chunk of the text, so that a caller can stop between two."""
        for words in _chunks(self._words(text)):
            yield self._find(words)

    def _words(self, text: str) -> Iterator[_Word]:
        for match in _WORD.finditer(text):
            shown = _CELL_BORDER if match[0] in "\t\n" else match[0][:_WORD_CHARS]
            tokens = self._encode(shown)[:_WORD_TOKENS]
            if tokens:
                yield _Word(match.start(), match.end(), tokens)

    def _find(self, words: Sequence[_Word]) -> list[Found]:
        ids = [_START, *self._prompt]
        # The number of each word at its first token, and 0 everywhere else.
        numbers = [0] * len(ids)
        for number, word in enumerate(words, 1):
            ids += word.tokens
            numbers += [number] + [0] * (len(word.tokens) - 1)
        ids.append(_END)
        numbers.append(0)
        starts = np.repeat(np.arange(len(words)), _MAX_NAME_WORDS)
        ends = starts + np.tile(np.arange(_MAX_NAME_WORDS), len(words))
        fits = ends < len(words)
        spans = np.stack([starts, ends], axis=1) * fits[:, None]
        [logits] = self._session.run(
            ["logits"],
            {
                "input_ids": np.array([ids], dtype=np.int64),
                "attention_mask": np.ones((1, len(ids)), dtype=np.int64),
                "words_mask": np.array([numbers], dtype=np.int64),
                "text_lengths": np.array([[len(words)]], dtype=np.int64),
                "span_idx": spans[None].astype(np.int64),
                "span_mask": fits[None],
            },
        )
        scores = np.asarray(logits, dtype=np.float32).reshape(-1, len(_LABELS))
        scores[~fits] = -np.inf
        minimum = np.log(_THRESHOLD / (1 - _THRESHOLD))
        places, labels = np.nonzero(scores > minimum)
        # The surest first. A less sure one that overlaps it is a worse reading of the same words.
        order = np.argsort(-scores[places, labels], kind="stable")
        taken = [False] * len(words)
        found: list[Found] = []
        for index in order.tolist():
            start, last = int(starts[places[index]]), int(ends[places[index]])
            if not any(taken[start : last + 1]):
                taken[start : last + 1] = [True] * (last + 1 - start)
                found.append(Found(words[start].start, words[last].end, _LABELS[labels[index]][1]))
        return found


def _chunks(words: Iterator[_Word]) -> Iterator[list[_Word]]:
    """Chunks overlap by the longest name, so that none is cut in two."""
    chunk: list[_Word] = []
    size = new = 0
    for word in words:
        if chunk and (len(chunk) == _CHUNK_WORDS or size + len(word.tokens) > _CHUNK_TOKENS):
            yield chunk
            chunk = chunk[-_MAX_NAME_WORDS:]
            size = sum(len(kept.tokens) for kept in chunk)
            new = 0
        chunk.append(word)
        size += len(word.tokens)
        new += 1
    if new:
        yield chunk
