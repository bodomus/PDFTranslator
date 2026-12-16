from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import pytest
from typer.testing import CliRunner

from pdftranslate.book import BookDocument, translate_book
from pdftranslate.book.compare import CompareColumn, compare_html, latin_words, summarize
from pdftranslate.book.models import BookTranslationInfo
from pdftranslate.cli import app
from pdftranslate.engines import EngineCapabilities, EngineRequest, EngineResult
from pdftranslate.translation.cache import TranslationCache
from tests.test_book_translate import _book


class MapEngine:
    """Answers from a fixed source-to-translation map."""

    def __init__(self, answers: dict[str, str], engine_id: str = "map:1") -> None:
        self.answers = answers
        self._engine_id = engine_id

    @property
    def engine_id(self) -> str:
        return self._engine_id

    @property
    def capabilities(self) -> EngineCapabilities:
        return EngineCapabilities(uses_context=False)

    def translate(self, requests: Sequence[EngineRequest]) -> list[EngineResult]:
        return [EngineResult(self.answers.get(request.text)) for request in requests]


def _translated(answers: dict[str, str], engine_id: str = "map:1") -> BookDocument:
    return translate_book(_book(list(answers)), MapEngine(answers, engine_id), engine_name="map")


def test_translate_book_counts_engine_work_but_not_cache_hits(tmp_path: Path) -> None:
    book = _book(["one", "two"])
    engine = MapEngine({"one": "один", "two": "два"})
    with TranslationCache(tmp_path / "tm.sqlite3") as cache:
        first = translate_book(book, engine, engine_name="map", cache=cache)
        second = translate_book(book, engine, engine_name="map", cache=cache)

    assert first.translation is not None and first.translation.engine_paragraphs == 2
    assert first.translation.engine_seconds >= 0
    assert second.translation is not None and second.translation.engine_paragraphs == 0


def test_latin_words_lists_leftover_english_once() -> None:
    assert latin_words("Он был unrelated и снова unrelated, КГБ, a NKVD") == (
        "unrelated",
        "NKVD",
    )
    assert latin_words(None) == ()


def test_summarize_reports_speed_and_full_book_estimate() -> None:
    book = _translated({"one": "один unrelated", "two": "два"})
    info = book.translation
    assert info is not None
    timed = book.model_copy(
        update={
            "translation": info.model_copy(update={"engine_paragraphs": 2, "engine_seconds": 12.0})
        }
    )

    summary = summarize(CompareColumn("fast", timed), book_paragraphs=900)

    assert summary.seconds_per_paragraph == pytest.approx(6.0)
    assert summary.book_hours == pytest.approx(1.5)
    assert summary.latin_words == 1
    assert summary.failed == 0


def test_compare_html_puts_models_side_by_side_and_escapes_text() -> None:
    good = _translated({"A <b> & KGB": "А <b> & КГБ", "two": "два"}, "llm:good")
    rough = _translated({"A <b> & KGB": "А <b> & KGB amp", "two": "два"}, "llm:rough")

    page = compare_html([CompareColumn("good", good), CompareColumn("rough", rough)])

    assert "<th>good</th>" in page and "<th>rough</th>" in page
    assert "А &lt;b&gt; &amp; КГБ" in page
    assert "&amp; <mark>KGB</mark> <mark>amp</mark>" in page
    assert "<b> &" not in page
    assert "нет данных" not in page


def test_compare_html_rejects_different_samples() -> None:
    first = _translated({"one": "один"})
    other = _translated({"two": "два"})
    with pytest.raises(ValueError, match="other paragraphs"):
        compare_html([CompareColumn("a", first), CompareColumn("b", other)])
    with pytest.raises(ValueError, match="at least two"):
        compare_html([CompareColumn("a", first)])
    with pytest.raises(ValueError, match="no translation"):
        compare_html([CompareColumn("a", first), CompareColumn("b", _book(["one"]))])


def test_compare_html_flags_failures_and_glossary_misses() -> None:
    failed = _translated({"one": "один"})
    paragraph = failed.paragraphs[0].model_copy(
        update={"translation": None, "translation_error": "timeout"}
    )
    missed = _translated({"one": "один"})
    missed_paragraph = missed.paragraphs[0].model_copy(update={"glossary_misses": ("Kryuchkov",)})
    info = BookTranslationInfo(engine="map", engine_id="map:1", translated=1, failed=1)

    page = compare_html(
        [
            CompareColumn(
                "a", failed.model_copy(update={"paragraphs": (paragraph,), "translation": info})
            ),
            CompareColumn("b", missed.model_copy(update={"paragraphs": (missed_paragraph,)})),
        ]
    )

    assert "НЕ ПЕРЕВЕДЕНО: timeout" in page
    assert "Глоссарий: Kryuchkov" in page


def test_book_compare_cli_writes_page(tmp_path: Path) -> None:
    runner = CliRunner()
    first = tmp_path / "sample.qwen27b.json"
    second = tmp_path / "sample.a3b.json"
    first.write_text(_translated({"one": "один"}).model_dump_json(), encoding="utf-8")
    second.write_text(_translated({"one": "раз"}).model_dump_json(), encoding="utf-8")
    output = tmp_path / "compare.html"

    result = runner.invoke(
        app,
        ["book-compare", str(first), str(second), "-o", str(output), "--book-paragraphs", "9000"],
    )

    assert result.exit_code == 0, result.output
    page = output.read_text(encoding="utf-8")
    assert "sample.qwen27b" in page and "раз" in page and "Вся книга (9000 абз.)" in page
    again = runner.invoke(app, ["book-compare", str(first), str(second), "-o", str(output)])
    assert again.exit_code != 0
    same = runner.invoke(app, ["book-compare", str(first), str(second), "-o", str(first)])
    assert same.exit_code != 0
