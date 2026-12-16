"""Side-by-side comparison of one book sample translated by several engines or models."""

from __future__ import annotations

import html
import re
from collections.abc import Sequence
from dataclasses import dataclass

from pdftranslate.book.models import BookDocument, BookParagraph

# Latin words of three or more letters in a Russian translation: untranslated English,
# or names the engine left in the source script.
_LATIN_WORD = re.compile(r"\b[A-Za-z]{3,}\b")


@dataclass(frozen=True)
class CompareColumn:
    """One translation of the sample, shown under a short label."""

    label: str
    book: BookDocument


@dataclass(frozen=True)
class ColumnSummary:
    label: str
    engine_id: str
    paragraphs: int
    failed: int
    glossary_terms: int
    glossary_misses: int
    latin_words: int
    engine_paragraphs: int
    seconds_per_paragraph: float | None
    book_hours: float | None


def latin_words(text: str | None) -> tuple[str, ...]:
    """Latin-script words left in a translation, in order, without repeats."""
    if not text:
        return ()
    return tuple(dict.fromkeys(_LATIN_WORD.findall(text)))


def summarize(column: CompareColumn, *, book_paragraphs: int | None = None) -> ColumnSummary:
    """Counts for one column; speed comes only from paragraphs the engine itself translated."""
    info = column.book.translation
    if info is None:
        raise ValueError(f"{column.label}: book JSON has no translation; run book-translate")
    paragraphs = column.book.paragraphs
    speed = info.engine_seconds / info.engine_paragraphs if info.engine_paragraphs else None
    hours = speed * book_paragraphs / 3600 if speed is not None and book_paragraphs else None
    return ColumnSummary(
        label=column.label,
        engine_id=info.engine_id,
        paragraphs=len(paragraphs),
        failed=info.failed,
        glossary_terms=info.glossary_entries,
        glossary_misses=sum(len(item.glossary_misses) for item in paragraphs),
        latin_words=sum(len(latin_words(item.translation)) for item in paragraphs),
        engine_paragraphs=info.engine_paragraphs,
        seconds_per_paragraph=speed,
        book_hours=hours,
    )


def check_same_source(columns: Sequence[CompareColumn]) -> None:
    """All columns must translate the same paragraphs of the same book."""
    if len(columns) < 2:
        raise ValueError("give at least two translated book JSON files to compare")
    first = columns[0]
    expected = [(item.id, item.text) for item in first.book.paragraphs]
    for column in columns[1:]:
        if column.book.source.sha256 != first.book.source.sha256:
            raise ValueError(f"{column.label} comes from another source PDF than {first.label}")
        if [(item.id, item.text) for item in column.book.paragraphs] != expected:
            raise ValueError(
                f"{column.label} has other paragraphs than {first.label}; "
                "translate the same book-ocr JSON with every model"
            )


def compare_html(columns: Sequence[CompareColumn], *, book_paragraphs: int | None = None) -> str:
    """A self-contained HTML page: a summary table, then every paragraph side by side."""
    check_same_source(columns)
    summaries = [summarize(column, book_paragraphs=book_paragraphs) for column in columns]
    parts = [_HEAD, "<h1>Сравнение переводов</h1>", _summary_table(summaries, book_paragraphs)]
    parts.append(_LEGEND)
    parts.append("<table class='side'><tr><th>№</th><th>Оригинал</th>")
    parts += [f"<th>{_e(column.label)}</th>" for column in columns]
    parts.append("</tr>")
    rows = zip(*(column.book.paragraphs for column in columns), strict=True)
    for row in rows:
        source = row[0]
        css = " class='heading'" if source.kind == "heading" else ""
        parts.append(f"<tr{css}><td class='id'>{_e(source.id)}<br>с. {_pages(source)}</td>")
        parts.append(f"<td>{_e(source.text)}</td>")
        parts += [f"<td>{_cell(item)}</td>" for item in row]
        parts.append("</tr>")
    parts.append("</table></body></html>\n")
    return "\n".join(parts)


def _summary_table(summaries: Sequence[ColumnSummary], book_paragraphs: int | None) -> str:
    hours_header = f"<th>Вся книга ({book_paragraphs} абз.), ч</th>" if book_paragraphs else ""
    lines = [
        "<table class='summary'><tr><th>Вариант</th><th>Движок</th><th>Абзацев</th>"
        "<th>Не переведено</th><th>Термины глоссария не соблюдены</th>"
        f"<th>Латиница в переводе</th><th>Секунд на абзац</th>{hours_header}</tr>"
    ]
    for item in summaries:
        speed = (
            f"{item.seconds_per_paragraph:.1f}"
            if item.seconds_per_paragraph is not None
            else "нет данных (всё из кэша)"
        )
        hours = ""
        if book_paragraphs:
            hours = (
                f"<td>{item.book_hours:.1f}</td>" if item.book_hours is not None else "<td>—</td>"
            )
        lines.append(
            f"<tr><td><b>{_e(item.label)}</b></td><td><code>{_e(item.engine_id)}</code></td>"
            f"<td>{item.paragraphs}</td><td>{item.failed}</td><td>{item.glossary_misses}</td>"
            f"<td>{item.latin_words}</td><td>{speed}</td>{hours}</tr>"
        )
    lines.append("</table>")
    return "\n".join(lines)


def _cell(item: BookParagraph) -> str:
    if item.translation is None:
        reason = item.translation_error or "нет перевода"
        return f"<span class='fail'>НЕ ПЕРЕВЕДЕНО: {_e(reason)}</span>"
    pieces = _LATIN_WORD.split(item.translation)
    words = _LATIN_WORD.findall(item.translation)
    text = _e(pieces[0]) + "".join(
        f"<mark>{_e(word)}</mark>{_e(piece)}" for word, piece in zip(words, pieces[1:], strict=True)
    )
    if item.glossary_misses:
        missed = ", ".join(_e(source) for source in item.glossary_misses)
        text += f"<div class='miss'>Глоссарий: {missed}</div>"
    return text


def _pages(item: BookParagraph) -> str:
    return "–".join(str(page) for page in sorted({item.pages[0], item.pages[-1]}))


def _e(text: str) -> str:
    return html.escape(text, quote=True)


_HEAD = """<!DOCTYPE html>
<html lang="ru"><head><meta charset="utf-8"><title>Сравнение переводов</title>
<style>
body { font-family: Georgia, serif; margin: 1.5rem; color: #222; }
h1 { font-size: 1.4rem; }
table { border-collapse: collapse; margin-bottom: 1.5rem; }
th, td { border: 1px solid #ccc; padding: .4rem .6rem; vertical-align: top; text-align: left; }
th { background: #f3f3f3; }
table.side { table-layout: fixed; width: 100%; }
table.side td { line-height: 1.45; }
table.side th:first-child, td.id { width: 4.5rem; font-size: .8rem; color: #777; }
tr.heading td { font-weight: bold; }
mark { background: #ffe08a; }
.miss { margin-top: .3rem; font-size: .85rem; color: #a33; }
.fail { color: #a33; }
.legend { font-size: .9rem; color: #555; }
</style></head><body>"""

_LEGEND = (
    "<p class='legend'><mark>Жёлтым</mark> отмечены слова латиницей в переводе. "
    "<span class='miss'>Красным</span> под абзацем перечислены термины глоссария, "
    "которых нет в переводе (с учётом склонений).</p>"
)
