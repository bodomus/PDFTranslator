from __future__ import annotations

import zipfile
from pathlib import Path

import pymupdf
import pytest
from typer.testing import CliRunner

from pdftranslate.book import BookDocument
from pdftranslate.book.export import (
    ExportOptions,
    build_export,
    discover_book_fonts,
    write_docx,
    write_epub,
    write_pdf,
)
from pdftranslate.book.models import BookOcrInfo, BookParagraph, BookStatistics
from pdftranslate.cli import app
from pdftranslate.domain.document import SourceDocument

# (kind, page, source, translation, error)
ROWS: list[tuple[str, int, str, str | None, str | None]] = [
    ("body", 1, "ey ea cee, ate: e é a Sere", None, "output contains no Russian text"),
    ("heading", 2, "FOREWORD", "ПРЕДИСЛОВИЕ", None),
    ("body", 2, "A foreword.", "Предисловие к книге.", None),
    ("heading", 3, "UNE", "Эта страница намеренно оставлена пустой", None),
    ("heading", 3, "THE MITROKHIN ARCHIVE", "АРХИВ МИТРОХИНА", None),
    ("body", 3, "First chapter.", "Первая глава.", None),
    ("heading", 3, "oY THE SWORD AND THE SHIELD / 292", "О мече и щите / 292", None),
    ("heading", 4, "an engineer at a reactor, and COOPER", "инженер на реакторе и КУПЕР", None),
    ("heading", 5, "FIVE", "ПЯТЕРКА", None),
    ("heading", 5, "TERROR", "ТЕРРОР", None),
    ("heading", 5, "Part 1: The Purges", "Часть 1: Чистки", None),
    ("body", 5, "Second chapter.", "Вторая глава.", None),
    ("heading", 6, "Id", "Даже с учётом трудностей длинный выдуманный абзац модели", None),
    ("heading", 6, "FROM WAR TO COLD WAR", "ОТ ВОЙНЫ К ХОЛОДНОЙ ВОЙНЕ", None),
    ("body", 6, "Third chapter.", "Третья глава.", None),
    ("heading", 7, "COLD WAR OPERATIONS AGAINST BRITAIN", "ОПЕРАЦИИ ПРОТИВ БРИТАНИИ", None),
    ("body", 7, "Fourth chapter.", "Четвёртая глава.", None),
    ("heading", 7, "— TWEAaTY-FIVi", "— Двадцать пять", None),
    ("body", 8, "Garbage from a photo", "Я не могу перевести этот фрагмент", None),
    ("heading", 9, "CONCLUSION: TO PUTIN", "ЗАКЛЮЧЕНИЕ: К ПУТИНУ", None),
    ("body", 9, "Conclusion text.", "Текст заключения.", None),
    ("heading", 10, "NOTES", "ПРИМЕЧАНИЯ", None),
    ("heading", 10, "Chapter One The Mitrokhin Archive", "Глава первая. Архив Митрохина", None),
    ("body", 10, "1. Barron, KGB Today, p. 5.", None, "output contains no Russian text"),
    ("body", 10, "2. On the Five, see below.", "2. О пятёрке см. ниже.", None),
    ("heading", 10, "Conclusion. From the One-Party State", "Заключение. От однопартийного", None),
    ("heading", 11, "INDEX", "УКАЗАТЕЛЬ", None),
    ("body", 11, "Abel, Rudolf, 12", "Абель, Рудольф, 12", None),
]


def _book() -> BookDocument:
    paragraphs = tuple(
        BookParagraph(
            id=f"b{index + 1:05d}",
            kind=kind,  # type: ignore[arg-type]
            text=text,
            pages=(page,),
            translation=translation,
            translation_error=error,
        )
        for index, (kind, page, text, translation, error) in enumerate(ROWS)
    )
    return BookDocument(
        source=SourceDocument(path="book.pdf", file_size=1, sha256="0" * 64),
        page_count=11,
        selected_pages=tuple(range(1, 12)),
        ocr=BookOcrInfo(),
        statistics=BookStatistics(
            pages=11,
            paragraphs=len(paragraphs),
            headings=0,
            removed_headers=0,
            cross_page_merges=0,
            dehyphenated_words=0,
            note_markers=0,
            low_confidence_words=0,
        ),
        paragraphs=paragraphs,
    )


def test_build_export_numbers_chapters_and_drops_noise() -> None:
    book = build_export(_book(), ExportOptions(title="Меч и щит", author="Эндрю"))
    titles = [section.title for section in book.sections]
    assert titles == [
        "ПРЕДИСЛОВИЕ",
        "Глава 1. АРХИВ МИТРОХИНА",
        "Глава 2. ТЕРРОР",
        "Глава 3. ОТ ВОЙНЫ К ХОЛОДНОЙ ВОЙНЕ",
        "Глава 4. ОПЕРАЦИИ ПРОТИВ БРИТАНИИ",
        "ЗАКЛЮЧЕНИЕ: К ПУТИНУ",
        "ПРИМЕЧАНИЯ",
    ]
    text = [block.text for section in book.sections for block in section.blocks]
    joined = "\n".join(text)
    assert "Эта страница" not in joined  # misread chapter number
    assert "мече и щите" not in joined  # running header
    assert "выдуманный" not in joined  # hallucinated heading
    assert "Я не могу" not in joined  # model refusal
    assert "ey ea" not in joined  # untranslated OCR noise
    assert "Абель" not in joined  # index dropped
    first = book.sections[1].blocks
    assert [block.kind for block in first] == ["body", "body"]  # lowercase heading is text
    assert book.sections[2].blocks[0].kind == "heading"  # "Часть 1"
    notes = book.sections[-1].blocks
    assert [block.kind for block in notes] == ["heading", "note", "note", "heading"]
    assert notes[1].text == "1. Barron, KGB Today, p. 5."  # untranslated reference kept


def test_build_export_page_filters_and_index() -> None:
    book = build_export(
        _book(),
        ExportOptions(title="T", start_page=3, skip_pages=frozenset({7}), keep_index=True),
    )
    titles = [section.title for section in book.sections]
    assert "ПРЕДИСЛОВИЕ" not in titles
    assert not any("БРИТАНИИ" in title for title in titles)
    assert book.sections[-1].blocks[-1].text == "Абель, Рудольф, 12"


def test_write_epub_is_a_valid_package(tmp_path: Path) -> None:
    book = build_export(_book(), ExportOptions(title="Меч & щит", author="Эндрю"))
    path = tmp_path / "book.epub"
    write_epub(book, path)
    with zipfile.ZipFile(path) as archive:
        first = archive.infolist()[0]
        assert first.filename == "mimetype" and first.compress_type == zipfile.ZIP_STORED
        names = archive.namelist()
        assert "OEBPS/content.opf" in names and "OEBPS/s007.xhtml" in names
        nav = archive.read("OEBPS/nav.xhtml").decode()
        opf = archive.read("OEBPS/content.opf").decode()
        chapter = archive.read("OEBPS/s002.xhtml").decode()
    assert "Глава 4. ОПЕРАЦИИ ПРОТИВ БРИТАНИИ" in nav
    assert "<dc:title>Меч &amp; щит</dc:title>" in opf
    assert "<h1>Глава 1. АРХИВ МИТРОХИНА</h1>" in chapter


def test_write_docx_has_headings_and_page_breaks(tmp_path: Path) -> None:
    book = build_export(_book(), ExportOptions(title="Меч и щит", author="Эндрю"))
    path = tmp_path / "book.docx"
    write_docx(book, path)
    with zipfile.ZipFile(path) as archive:
        document = archive.read("word/document.xml").decode()
        assert "word/styles.xml" in archive.namelist()
    assert document.count('<w:pStyle w:val="Heading1"/><w:pageBreakBefore/>') == 7
    assert "Часть 1: Чистки" in document


def test_write_pdf_has_bookmarks_per_section(tmp_path: Path) -> None:
    try:
        regular, bold = discover_book_fonts()
    except FileNotFoundError:
        pytest.skip("no serif Cyrillic font on this machine")
    book = build_export(_book(), ExportOptions(title="Меч и щит", author="Эндрю"))
    path = tmp_path / "book.pdf"
    pages = write_pdf(book, path, regular, bold)
    with pymupdf.open(str(path)) as document:
        assert document.page_count == pages == 8
        toc = document.get_toc()
        # Some fonts (Times New Roman) extract spaces as no-break spaces.
        text = document[2].get_text().replace("\xa0", " ")
    assert [entry[1] for entry in toc][1] == "Глава 1. АРХИВ МИТРОХИНА"
    assert toc[1][2] == 3
    assert "Первая глава." in text


def test_discover_book_fonts_accepts_explicit_font(tmp_path: Path) -> None:
    font = tmp_path / "f.ttf"
    assert discover_book_fonts(font) == (font, None)


def test_book_export_cli(tmp_path: Path) -> None:
    runner = CliRunner()
    source = tmp_path / "book.ru.json"
    source.write_text(_book().model_dump_json(), encoding="utf-8")
    output = tmp_path / "out" / "book.ru"
    args = ["book-export", str(source), "-o", str(output), "--title", "Меч и щит"]

    result = runner.invoke(app, [*args, "--formats", "epub,docx", "--skip-pages", "1-2"])

    assert result.exit_code == 0, result.output
    assert (tmp_path / "out" / "book.ru.epub").exists()
    assert (tmp_path / "out" / "book.ru.docx").exists()
    assert "4 chapter(s)" in result.output
    again = runner.invoke(app, [*args, "--formats", "epub"])
    assert again.exit_code != 0
    bad = runner.invoke(app, [*args, "--formats", "mobi"])
    assert bad.exit_code != 0


def test_ordinary_short_heading_is_not_a_chapter_number() -> None:
    rows = [
        BookParagraph(
            id="b00001", kind="heading", text="THE FILES", pages=(3,), translation="ДЕЛА"
        ),
        BookParagraph(
            id="b00002",
            kind="heading",
            text="SECRET POLICE",
            pages=(3,),
            translation="ТАЙНАЯ ПОЛИЦИЯ",
        ),
        BookParagraph(id="b00003", kind="body", text="Text.", pages=(3,), translation="Текст."),
    ]
    book = build_export(_book().model_copy(update={"paragraphs": tuple(rows)}), ExportOptions("T"))
    assert [section.title for section in book.sections] == ["T"]


def test_refused_chapter_title_falls_back_to_source() -> None:
    rows = [
        BookParagraph(id="b00001", kind="heading", text="TWO", pages=(3,), translation="ДВА"),
        BookParagraph(
            id="b00002",
            kind="heading",
            text="THE GREAT ILLEGALS",
            pages=(3,),
            translation="Я не могу перевести этот фрагмент",
        ),
        BookParagraph(id="b00003", kind="body", text="Text.", pages=(3,), translation="Текст."),
    ]
    book = build_export(_book().model_copy(update={"paragraphs": tuple(rows)}), ExportOptions("T"))
    assert book.sections[0].title == "Глава 1. THE GREAT ILLEGALS"
