import re
from collections.abc import Sequence
from html import unescape
from html.parser import HTMLParser
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from tests.fakes import samples

from contracts import SessionStatus, ValueKind
from vault.interfaces import (
    AnswerPage,
    ClueReport,
    Finding,
    HiddenValue,
    Leak,
    PageRenderer,
    Reason,
    RestoredAnswer,
    ReviewPage,
    ReviewProblem,
)
from vault.pages import STATIC_PATH, Pages, static_files

# The annotation makes Pyright check that `Pages` satisfies the protocol.
PAGES: PageRenderer = Pages()
NO_CLUES = ClueReport(findings=(), used_model=True)
ACME = {"[COMPANY_1]": HiddenValue("Acme Corp", ValueKind.COMPANY, Reason.COMPANY_LIST)}
VOID = {"meta", "link", "input", "br"}


class Element:
    def __init__(self, tag: str, attrs: dict[str, str]) -> None:
        self.tag = tag
        self.attrs = attrs
        self.text = ""

    @property
    def classes(self) -> set[str]:
        return set(self.attrs.get("class", "").split())


class Document(HTMLParser):
    """Every element with all the text inside it."""

    def __init__(self, html: str) -> None:
        super().__init__()
        self._source = html
        self.elements: list[Element] = []
        self.text = ""
        self._open: list[Element] = []
        self.feed(html)
        self.close()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        element = Element(tag, {name: value or "" for name, value in attrs})
        self.elements.append(element)
        if tag not in VOID:
            self._open.append(element)

    def handle_endtag(self, tag: str) -> None:
        assert self._open.pop().tag == tag, "tags do not nest"

    def handle_data(self, data: str) -> None:
        self.text += data
        for element in self._open:
            element.text += data

    def all(self, tag: str) -> list[Element]:
        return [element for element in self.elements if element.tag == tag]

    def panes(self) -> list[str]:
        return [e.text for e in self.all("div") if "pane" in e.classes]

    def marks(self) -> list[tuple[str, str]]:
        """Highlights inside the panes, leaving out the legend and the lists."""
        panes = "".join(
            re.findall(r'<div class="doc pane".*?</div>', self._source, flags=re.DOTALL)
        )
        return [
            (classes, unescape(text))
            for classes, text in re.findall(r'<mark class="([^"]*)">(.*?)</mark>', panes, re.DOTALL)
        ]


def review_page(
    text: str = "masked text",
    *,
    task: str = "a task",
    hidden: dict[str, HiddenValue] | None = None,
    clues: Sequence[Finding] = (),
    used_model: bool = True,
    leaks: Sequence[Leak] = (),
    csrf: str = "token",
) -> str:
    return PAGES.review(
        ReviewPage(text, task, hidden or {}, ClueReport(clues, used_model), leaks, csrf)
    )


def answer_page(
    answer: str = "restored answer",
    *,
    original: str = "original text",
    approved: str = "approved text",
    warnings: Sequence[Finding] = (),
    csrf: str = "token",
) -> str:
    return PAGES.answer(AnswerPage(original, approved, RestoredAnswer(answer, warnings), csrf))


def every_page() -> list[str]:
    text = "Acme runs the only hospital"
    return [
        review_page(
            text,
            hidden=ACME,
            clues=[Finding(10, 27, Reason.ONLY_ONE)],
            leaks=[Leak(0, 4, Reason.COMPANY_LIST, ValueKind.COMPANY)],
        ),
        review_page(),
        answer_page(warnings=[Finding(0, 8, Reason.UNKNOWN_PLACEHOLDER)]),
        answer_page(),
        *(PAGES.waiting(status, "token") for status in SessionStatus),
        *(PAGES.final(status) for status in SessionStatus),
    ]


def submitted_by_a_browser(html: str) -> str:
    """What the vault receives if the employee approves without touching the text box."""
    assert html.count("</textarea>") == 1
    source = html.split("<textarea", 1)[1].split(">", 1)[1].split("</textarea>", 1)[0]
    # The HTML rules in order: newlines become LF, one leading LF is dropped, references decode.
    value = unescape(re.sub("\r\n?", "\n", source).removeprefix("\n"))
    # A form sends every newline as CRLF, and the gate turns CRLF back into LF.
    return re.sub("\r\n?|\n", "\r\n", value).replace("\r\n", "\n")


@pytest.mark.parametrize("status", SessionStatus)
def test_waiting_and_final_render_for_every_status(status: SessionStatus) -> None:
    for html in (PAGES.waiting(status, "token"), PAGES.final(status)):
        heading = Document(html).all("h1")

        assert len(heading) == 1
        assert heading[0].text


def test_each_status_says_what_happened() -> None:
    def shown(html: str) -> str:
        return Document(html).all("main")[0].text

    waiting = {
        s: shown(PAGES.waiting(s, "token"))
        for s in (SessionStatus.PREPARING, SessionStatus.APPROVED)
    }
    final = {
        status: shown(PAGES.final(status))
        for status in (
            SessionStatus.CLOSED,
            SessionStatus.REJECTED,
            SessionStatus.EXPIRED,
            SessionStatus.FAILED,
        )
    }

    assert "Preparing your document" in waiting[SessionStatus.PREPARING]
    assert "Approved" in waiting[SessionStatus.APPROVED]
    assert "Session finished" in final[SessionStatus.CLOSED]
    assert "Rejected. Nothing was sent" in final[SessionStatus.REJECTED]
    assert "expired" in final[SessionStatus.EXPIRED]
    # A session can expire after the text was released.
    assert "Nothing was sent" not in final[SessionStatus.EXPIRED]
    assert "could not be prepared" in final[SessionStatus.FAILED]


def test_only_the_waiting_page_has_the_reload_hook() -> None:
    for status in SessionStatus:
        hooks = [
            e
            for e in Document(PAGES.waiting(status, "token")).elements
            if e.attrs.get("id") == "waiting"
        ]
        assert [e.attrs["data-status"] for e in hooks] == [status.value]
        assert 'id="waiting"' not in PAGES.final(status)


HOSTILE = [
    "<script>alert(1)</script>",
    '"><img src=x onerror=alert(1)>',
    "' onmouseover='alert(1)",
    "{{ 7*7 }}{% raw %}{# x #}",
    "</textarea></title></div></mark></main><b>bold</b>",
    "<style>body{display:none}</style><!--",
    "&lt;already escaped&gt; &amp;",
]


def structure(html: str) -> list[tuple[str, dict[str, str]]]:
    # The CSRF token is one of the hostile fields, so its own value differs by design.
    return [
        (e.tag, {k: v for k, v in e.attrs.items() if k != "value"}) for e in Document(html).elements
    ]


def hostile_pages(payload: str) -> list[str]:
    span = Finding(0, 3, Reason.ONLY_ONE)
    return [
        review_page(
            payload,
            task=payload,
            hidden={"[COMPANY_1]": HiddenValue(payload, ValueKind.COMPANY, Reason.COMPANY_LIST)},
            clues=[span],
            leaks=[Leak(0, 3, Reason.COMPANY_LIST, ValueKind.COMPANY)],
            csrf=payload,
        ),
        answer_page(payload, original=payload, approved=payload, warnings=[span], csrf=payload),
    ]


@pytest.mark.parametrize("payload", HOSTILE)
def test_hostile_text_shows_as_plain_text(payload: str) -> None:
    for html, harmless in zip(hostile_pages(payload), hostile_pages("plain words"), strict=True):
        document = Document(html)

        assert structure(html) == structure(harmless)
        assert payload in document.text
        assert all(pane == payload for pane in document.panes())
        tokens = [e.attrs["value"] for e in document.all("input") if e.attrs["name"] == "csrf"]
        assert tokens
        assert set(tokens) == {payload}


def test_hostile_task_and_hidden_value_appear_exactly() -> None:
    document = Document(hostile_pages(HOSTILE[4])[0])

    assert document.all("dd")[0].text == HOSTILE[4]
    assert [e.text for e in document.all("span") if "value" in e.classes] == [HOSTILE[4]]


def test_pages_have_no_inline_code_and_no_outside_address() -> None:
    for html in every_page():
        for element in Document(html).elements:
            assert element.tag not in {"style", "img", "iframe", "object", "embed", "base"}
            assert "style" not in element.attrs
            assert not [name for name in element.attrs if name.startswith("on")]
            if element.tag == "script":
                assert element.attrs["src"]
                assert not element.text
            for name in ("src", "href", "action", "formaction"):
                if name in element.attrs:
                    assert re.match(r"/(?!/)", element.attrs[name])


def test_static_files_are_served_and_stay_inside_the_page_policy() -> None:
    app = FastAPI()
    app.mount(STATIC_PATH, static_files)
    linked = {
        element.attrs[name]
        for html in every_page()
        for element in Document(html).elements
        for name in ("src", "href")
        if name in element.attrs
    }

    with TestClient(app) as client:
        responses = {path: client.get(path) for path in linked}

    types = {path: r.headers["content-type"].split(";")[0] for path, r in responses.items()}
    assert types == {"/static/pages.css": "text/css", "/static/pages.js": "text/javascript"}
    for response in responses.values():
        assert response.status_code == 200
        # The policy blocks images and fonts, and nothing may come from another address.
        assert not re.search(r"https?:|url\(|@import|@font-face", response.text)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "plain",
        "\nleading newline",
        "\n\n\ntwo lines of space\n\n",
        "\r\nWindows\r\nline endings\r\n",
        "\ttabbed\t\ttext  ",
        "emoji 😀 👩‍👩‍👧 é 中",
        "</textarea><script>alert(1)</script>",
        "&amp; &lt; &#10; {{ x }}",
        samples.read("masked.txt"),
    ],
)
def test_text_box_round_trips_exactly(text: str) -> None:
    assert submitted_by_a_browser(review_page(text)) == text.replace("\r\n", "\n")


def test_text_box_is_the_one_the_approve_button_sends() -> None:
    document = Document(review_page("masked text"))
    [box] = document.all("textarea")
    [approve] = [e for e in document.all("form") if e.attrs.get("id") == box.attrs["form"]]

    assert box.attrs["name"] == "text"
    assert approve.attrs["action"] == "/review/approve"
    # A browser spell checker may send what it checks to an outside service.
    assert box.attrs["spellcheck"] == "false"
    assert "disabled" not in box.attrs
    assert "readonly" not in box.attrs
    assert box.attrs.get("wrap") != "hard"


@pytest.mark.parametrize(
    ("html", "actions"),
    [
        (review_page(), ["/review/approve", "/review/reject", "/review/drill"]),
        (answer_page(), ["/review/finish", "/review/drill"]),
    ],
)
def test_every_form_posts_the_csrf_token(html: str, actions: list[str]) -> None:
    forms = re.findall(r"<form.*?</form>", html, flags=re.DOTALL)

    assert [Document(form).all("form")[0].attrs["action"] for form in forms] == actions
    for form in forms:
        document = Document(form)
        assert document.all("form")[0].attrs["method"] == "post"
        assert [e.attrs for e in document.all("input")] == [
            {"type": "hidden", "name": "csrf", "value": "token"}
        ]
        assert [e.attrs["type"] for e in document.all("button")] == ["submit"]


def test_highlights_land_on_the_right_characters_after_emoji() -> None:
    text = "😀👩‍👩‍👧 [COMPANY_1] runs the only hospital. Call Acme."
    clue = text.index("the only hospital")
    leak = text.index("Acme")

    html = review_page(
        text,
        hidden=ACME,
        clues=[Finding(clue, clue + len("the only hospital"), Reason.ONLY_ONE)],
        leaks=[Leak(leak, leak + 4, Reason.COMPANY_LIST, ValueKind.COMPANY)],
    )

    assert Document(html).marks() == [
        ("hidden", "[COMPANY_1]"),
        ("clue", "the only hospital"),
        ("leak", "Acme"),
    ]
    assert Document(html).panes() == [text]


def test_only_placeholders_from_the_map_are_highlighted() -> None:
    html = review_page("[COMPANY_1] and [COMPANY_9]", hidden=ACME)

    assert Document(html).marks() == [("hidden", "[COMPANY_1]")]


@pytest.mark.parametrize("text", ["\nstarts on line two", "ends\n\n", "a\r\nb"])
def test_read_only_panes_keep_every_line(text: str) -> None:
    assert Document(review_page(text)).panes() == [text]
    assert Document(answer_page(text, original=text, approved=text)).panes() == [text] * 3


def test_overlapping_and_invalid_findings_lose_no_text() -> None:
    text = "one two three"
    offsets = [(4, 7), (0, 13), (6, 9), (-5, 3), (8, 99), (9, 2), (5, 5), (50, 60), (-9, -1)]
    clues = [Finding(start, end, Reason.UNUSUAL_DETAIL) for start, end in offsets]
    leaks = [Leak(start, end, Reason.SECRET, ValueKind.SECRET) for start, end in offsets[::-1]]

    for html in (review_page(text, clues=clues, leaks=leaks), answer_page(text, warnings=clues)):
        assert text in Document(html).panes()


def test_a_finding_that_fits_nothing_is_still_listed() -> None:
    html = review_page("short", leaks=[Leak(40, 50, Reason.SECRET, ValueKind.SECRET)], clues=[])

    [alert] = [e for e in Document(html).all("section") if e.attrs.get("role") == "alert"]
    assert "position could not be shown" in alert.text
    assert Reason.SECRET in alert.text


@pytest.mark.parametrize("span", [(-3, 5), (6, 99), (5, 5), (5, 2)])
def test_a_span_that_does_not_fit_marks_and_quotes_nothing(span: tuple[int, int]) -> None:
    html = review_page("start and end", clues=[Finding(*span, Reason.UNUSUAL_DETAIL)])

    assert Document(html).all("q") == []
    assert [e.text for e in Document(html).all("mark")] == [
        "[Hidden value]",
        "Clue flagged by local AI",
    ]


def test_too_many_highlights_are_cut_with_a_notice_but_no_text_is() -> None:
    text = "[COMPANY_1] " * 6000
    leak = Leak(len(text) - 5, len(text), Reason.SECRET, ValueKind.SECRET)

    html = review_page(text, hidden=ACME, leaks=[leak])

    assert "too many highlights" in html
    assert text in Document(html).panes()
    assert len(Document(html).all("mark")) < 5010
    # The one that blocks approval is still marked.
    assert "leak" in Document(html).all("mark")[-2].classes
    assert "too many highlights" not in review_page("[COMPANY_1]", hidden=ACME)


def test_each_placeholder_shows_what_it_stands_for_and_why() -> None:
    html = review_page("[COMPANY_1]", hidden=ACME)

    [row] = [e for e in Document(html).all("li") if "Acme Corp" in e.text]
    assert "[COMPANY_1]" in row.text
    assert "Company. On the company list." in row.text


@pytest.mark.parametrize(
    ("used_model", "source", "other"),
    [
        (True, "the local AI model", "fixed rules"),
        (False, "fixed rules", "Found by the local AI model"),
    ],
)
def test_clues_say_who_found_them(used_model: bool, source: str, other: str) -> None:
    html = review_page("only one", clues=[Finding(0, 8, Reason.ONLY_ONE)], used_model=used_model)

    [row] = [e for e in Document(html).all("li") if "only one" in e.text]
    assert f"Found by {source}" in row.text
    assert other not in row.text


def test_a_blocked_approval_explains_the_leak_and_keeps_the_edit() -> None:
    edit = "my edit mentions Acme Corp"
    html = review_page(edit, leaks=[Leak(17, 26, Reason.COMPANY_LIST, ValueKind.COMPANY)])

    [alert] = [e for e in Document(html).all("section") if e.attrs.get("role") == "alert"]
    assert "Not approved. Nothing was sent." in alert.text
    assert "Acme Corp" in alert.text
    assert "Company. On the company list." in alert.text
    assert submitted_by_a_browser(html) == edit
    # The gate sends no clues with an edited text, which must not read as a clean check.
    assert "No identifying phrases were flagged" not in html
    assert "checked the text" not in html
    assert "Checked by the local model" not in html
    assert 'role="alert"' not in review_page(edit)


def test_warnings_are_highlighted_and_explained() -> None:
    answer = "Ask [COMPANY_9] today"
    html = answer_page(answer, warnings=[Finding(4, 15, Reason.UNKNOWN_PLACEHOLDER)])

    document = Document(html)
    assert ("warning", "[COMPANY_9]") in document.marks()
    assert [e.text for e in document.all("q")] == ["[COMPANY_9]"]
    assert Reason.UNKNOWN_PLACEHOLDER in document.text
    assert "Check these" not in answer_page(answer)


def test_the_answer_page_shows_all_three_texts_in_order() -> None:
    original, approved, restored = (
        samples.read(name) for name in ("contract.txt", "approved.txt", "restored.txt")
    )

    html = answer_page(restored, original=original, approved=approved)

    assert Document(html).panes() == [original, approved, restored]


def test_the_stale_notice_starts_hidden() -> None:
    [notice] = [e for e in Document(review_page()).elements if e.attrs.get("id") == "stale"]

    assert "hidden" in notice.attrs


def test_every_element_the_script_looks_for_exists() -> None:
    script = (Path(str(static_files.directory)) / "pages.js").read_text(encoding="utf-8")
    wanted = set(re.findall(r'getElementById\("([^"]+)"\)', script))

    present = {
        element.attrs["id"]
        for html in every_page()
        for element in Document(html).elements
        if "id" in element.attrs
    }

    assert wanted
    assert wanted <= present


def test_text_no_page_can_carry_is_marked_not_dropped() -> None:
    text = "a\0b\ud800c"
    hidden = {"[COMPANY_1]": HiddenValue(text, ValueKind.COMPANY, Reason.COMPANY_LIST)}

    for html in (review_page(text, task=text, hidden=hidden), answer_page(text)):
        html.encode("utf-8")
        assert "a\ufffdb?c" in Document(html).panes()


@pytest.mark.parametrize("problem", ReviewProblem)
def test_a_text_that_was_not_approved_says_why(problem: ReviewProblem) -> None:
    page = ReviewPage("text", "task", {}, ClueReport((), used_model=True), (), "token", problem)

    [alert] = [e for e in Document(PAGES.review(page)).all("section") if "role" in e.attrs]

    assert "Nothing was sent" in alert.text
    assert problem.value in alert.text


@pytest.mark.parametrize("names_used_model", [True, False])
def test_the_page_warns_when_names_were_not_fully_checked(names_used_model: bool) -> None:
    html = PAGES.review(
        ReviewPage("text", "task", {}, NO_CLUES, (), "token", names_used_model=names_used_model)
    )
    assert ("Names were not fully checked" in html) is not names_used_model
