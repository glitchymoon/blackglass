from itertools import product

from vault.pages.highlight import highlight

TEXT = "abcde"


def test_any_two_spans_cover_exactly_their_own_characters() -> None:
    offsets = range(-2, len(TEXT) + 3)
    for first_start, first_end, second_start, second_end in product(offsets, repeat=4):
        spans = [(first_start, first_end, "one"), (second_start, second_end, "two")]

        segments = highlight(TEXT, spans)

        assert "".join(segment.text for segment in segments) == TEXT
        marks = [segment.marks for segment in segments for _ in segment.text]
        expected = [
            " ".join(
                mark
                for start, end, mark in spans
                if start <= index < end and start >= 0 and end <= len(TEXT)
            )
            for index in range(len(TEXT))
        ]
        assert marks == expected, spans


def test_nested_spans_of_one_kind_stay_marked_until_the_last_ends() -> None:
    segments = highlight(TEXT, [(0, 4, "clue"), (1, 2, "clue")])

    assert [(s.text, s.marks) for s in segments] == [
        ("a", "clue"),
        ("b", "clue"),
        ("cd", "clue"),
        ("e", ""),
    ]


def test_a_highlight_never_splits_a_windows_line_break() -> None:
    for span in [(0, 2), (2, 3), (1, 2)]:
        segments = highlight("a\r\nb", [(*span, "clue")])

        assert "".join(s.text for s in segments) == "a\r\nb"
        assert not any(s.text.endswith("\r") for s in segments)


def test_empty_text_has_no_segments() -> None:
    assert highlight("", [(0, 5, "clue")]) == []
