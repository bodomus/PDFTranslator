"""Turn a translated book into chapters and write it as EPUB, DOCX or PDF.

The translated JSON keeps everything OCR saw: cover noise, running headers, photo captions,
and chapter numbers set in display type that OCR misreads ("FIFTEEO", "DIXRTEE I"). Before
typesetting, :func:`build_export` keeps the reading text, numbers the chapters itself and
groups the paragraphs into sections that become EPUB files, DOCX page breaks and PDF bookmarks.
"""

from __future__ import annotations

import html
import io
import re
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from pdftranslate.book.models import BookDocument, BookParagraph

BlockKind = Literal["heading", "body", "note"]

# Spelled-out chapter numbers as they appear above chapter titles.
_UNITS = ["ONE", "TWO", "THREE", "FOUR", "FIVE", "SIX", "SEVEN", "EIGHT", "NINE"]
_TEENS = ["TEN", "ELEVEN", "TWELVE", "THIRTEEN", "FOURTEEN", "FIFTEEN", "SIXTEEN"]
_TEENS += ["SEVENTEEN", "EIGHTEEN", "NINETEEN"]
NUMBER_WORDS = frozenset(
    _UNITS
    + _TEENS
    + ["TWENTY", "THIRTY", "FORTY"]
    + [f"{tens}-{unit}" for tens in ("TWENTY", "THIRTY") for unit in _UNITS]
)

# Long enough to survive OCR noise at the end of "TWENTY-o1t" or "THIRTEEN".
_NUMBER_PREFIXES = ("TWENTY", "THIRTY", "FORTY", "THIRTEEN", "FOURTEEN", "FIFTEEN", "SIXTEEN")
_LETTER = re.compile(r"[A-Za-z]")
_NOTE = re.compile(r"^\d{1,3}\.\s")
_RUNNING_HEADER = re.compile(r"/\s*\d+\s*$|^\S{1,3}\s*\|")
_APPENDIX_SECTION = re.compile(r"^APPENDIX\s+\S?[A-E]$")
_TOP_SECTIONS = (
    "FOREWORD",
    "INTRODUCTION",
    "PREFACE",
    "CONCLUSION",
    "NOTES",
    "EPILOGUE",
    "BIBLIOGRAPHY",
)
_BACK_SECTIONS = ("BIBLIOGRAPHY", "NOTES")
_SECTION_WORDS = (*_TOP_SECTIONS, "APPENDIX", "CONTENTS", "INDEX", "PART ")
_REFUSALS = ("я не могу перевести", "эта страница намеренно")


@dataclass(frozen=True)
class ExportOptions:
    title: str
    author: str = ""
    start_page: int = 1
    skip_pages: frozenset[int] = frozenset()
    keep_index: bool = False


@dataclass(frozen=True)
class Block:
    kind: BlockKind
    text: str


@dataclass
class Section:
    """One part of the reading flow: a chapter, the notes, an appendix."""

    title: str
    blocks: list[Block] = field(default_factory=list)


@dataclass(frozen=True)
class ExportBook:
    title: str
    author: str
    sections: tuple[Section, ...]

    @property
    def paragraphs(self) -> int:
        return sum(len(section.blocks) for section in self.sections)


def build_export(book: BookDocument, options: ExportOptions) -> ExportBook:
    """Keep the reading text of a translated book and split it into numbered chapters.

    Chapters are found only before the conclusion and the notes: a chapter number heading
    followed by its capitalised title on the same page, or a title followed within a few
    paragraphs by a dash-prefixed number ("— TWENTY-FIVE") that OCR put after it. Front and
    back matter (foreword, notes, bibliography, lettered appendices) become sections of their
    own, and the alphabetical index is dropped unless ``keep_index`` is set.
    """
    items = [
        item
        for item in book.paragraphs
        if item.pages[0] >= options.start_page and item.pages[0] not in options.skip_pages
    ]
    sections: list[Section] = []
    current: Section | None = None
    chapter = 0
    back_matter = False
    skip: set[int] = set()

    def start(title: str) -> Section:
        section = Section(title)
        sections.append(section)
        return section

    for index, item in enumerate(items):
        if index in skip:
            continue
        source = item.text.strip()
        upper = source.upper()
        if item.kind == "heading" and upper == "INDEX" and not options.keep_index:
            break
        if not back_matter:
            title_index = _chapter_title(items, index)
            if title_index is not None:
                chapter += 1
                current = start(f"Глава {chapter}. {_russian(items[title_index])}")
                skip.update({title_index, *_trailing_numbers(items, index)})
                continue
        if item.kind == "heading" and _starts_section(source):
            if back_matter and not upper.startswith(_BACK_SECTIONS):
                # Inside the notes, "Conclusion" and the like are just subheadings.
                block = _block(item)
                if block is not None and current is not None:
                    current.blocks.append(block)
                continue
            if chapter and upper.startswith(("CONCLUSION", "NOTES", "BIBLIOGRAPHY")):
                back_matter = True
            current = start(_russian(item))
            continue
        block = _block(item)
        if block is not None:
            if current is None:
                current = start(options.title)
            current.blocks.append(block)
    return ExportBook(
        title=options.title,
        author=options.author,
        sections=tuple(section for section in sections if section.blocks),
    )


def _chapter_title(items: Sequence[BookParagraph], index: int) -> int | None:
    """Index of the chapter title when a chapter starts at ``index``, else None."""
    item = items[index]
    following = items[index + 1] if index + 1 < len(items) else None
    if (
        _is_number(item)
        and following is not None
        and following.pages[0] == item.pages[0]
        and _is_title(following)
    ):
        return index + 1
    if item.kind == "heading" and _is_title(item) and _trailing_numbers(items, index):
        return index
    return None


def _trailing_numbers(items: Sequence[BookParagraph], index: int) -> list[int]:
    """Dash-prefixed chapter numbers that OCR placed a few paragraphs after the title."""
    page = items[index].pages[0]
    return [
        other
        for other in range(index + 1, min(len(items), index + 13))
        if items[other].pages[0] == page
        and items[other].text.lstrip().startswith(("—", "-"))
        and _is_number(items[other])
    ]


def _is_number(item: BookParagraph) -> bool:
    """A chapter number heading: a spelled-out number, or the few glyphs OCR made of one."""
    if item.kind != "heading":
        return False
    text = item.text.strip()
    letters = _letters(text)
    if letters.upper() in NUMBER_WORDS or letters.upper().startswith(_NUMBER_PREFIXES):
        return True
    if not letters or len(letters) > 14 or any(character.isdigit() for character in text):
        return False
    if text.upper().lstrip("—- ").startswith(_SECTION_WORDS):
        return False
    if len(re.findall(r"[A-Za-z]+", text)) > 3:
        return False
    # A few glyphs ("UNE", "Id") or something that still reads like a number word ("DIXRTEE").
    folded = letters.upper()
    return (
        len(folded) <= 5
        or max(
            SequenceMatcher(None, folded, word.replace("-", "")).ratio() for word in NUMBER_WORDS
        )
        >= 0.65
    )


def _is_title(item: BookParagraph) -> bool:
    """A chapter title: capitalised, short, and not itself a number."""
    text = item.text.strip()
    letters = _letters(text)
    return (
        len(letters) >= 3
        and letters.isupper()
        and len(text) <= 120
        and letters.upper() not in NUMBER_WORDS
        and not text.upper().startswith(_SECTION_WORDS)
    )


def _starts_section(source: str) -> bool:
    upper = source.upper()
    return upper.startswith(_TOP_SECTIONS) or bool(_APPENDIX_SECTION.match(upper))


def _block(item: BookParagraph) -> Block | None:
    source = item.text.strip()
    translation = (item.translation or "").strip()
    if translation and translation.casefold().startswith(_REFUSALS):
        return None
    if item.kind == "heading":
        if len(_letters(source)) < 3 or _RUNNING_HEADER.search(source):
            return None
        if not translation or len(translation) > 3 * len(source) + 40:
            return None
        # OCR marks some lines of body text as headings; a real heading starts with a capital.
        first = next((character for character in source if character.isalpha()), "")
        return Block("heading" if first.isupper() else "body", translation)
    if _NOTE.match(source):
        return Block("note", translation or source)
    if translation:
        return Block("body", translation)
    # Untranslated body text is OCR noise from pictures and covers.
    return None


def _russian(item: BookParagraph) -> str:
    translation = (item.translation or "").strip()
    refused = translation.casefold().startswith(_REFUSALS)
    text = (item.text if refused or not translation else translation).strip().rstrip(".")
    return text[:1].upper() + text[1:]


def _letters(text: str) -> str:
    return "".join(_LETTER.findall(text))


# ---------------------------------------------------------------- HTML (EPUB and PDF)


def section_html(section: Section, *, heading_id: str | None = None) -> str:
    """Body markup for one section: an h1 title, h2 subheadings and paragraphs."""
    anchor = f' id="{heading_id}"' if heading_id else ""
    parts = [f"<h1{anchor}>{_e(section.title)}</h1>"]
    for block in section.blocks:
        if block.kind == "heading":
            parts.append(f"<h2>{_e(block.text)}</h2>")
        elif block.kind == "note":
            parts.append(f'<p class="note">{_e(block.text)}</p>')
        else:
            parts.append(f"<p>{_e(block.text)}</p>")
    return "\n".join(parts)


_CSS = """body { font-family: serif; line-height: 1.45; }
h1 { font-size: 1.5em; text-align: center; margin: 1.5em 0 1em; }
h2 { font-size: 1.15em; margin: 1.2em 0 .6em; }
p { text-indent: 1.5em; margin: 0 0 .3em; text-align: justify; }
p.note { text-indent: 0; font-size: .9em; }
.title { text-align: center; margin-top: 30%; }
.title h1 { font-size: 2em; }
.title p { text-indent: 0; text-align: center; font-size: 1.2em; }
"""


def _e(text: str) -> str:
    return html.escape(text, quote=True)


# ---------------------------------------------------------------- EPUB


def write_epub(book: ExportBook, path: Path, *, language: str = "ru") -> None:
    """EPUB 3 with an EPUB 2 table of contents, one XHTML file per section."""
    identifier = f"urn:uuid:{uuid4()}"
    modified = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    files = [f"s{number:03d}.xhtml" for number in range(1, len(book.sections) + 1)]
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        archive.writestr("META-INF/container.xml", _CONTAINER, compress_type=zipfile.ZIP_DEFLATED)

        def put(name: str, text: str) -> None:
            archive.writestr(f"OEBPS/{name}", text, compress_type=zipfile.ZIP_DEFLATED)

        put("style.css", _CSS)
        put("title.xhtml", _xhtml(book.title, _title_page(book), language))
        for name, section in zip(files, book.sections, strict=True):
            put(name, _xhtml(section.title, section_html(section), language))
        put("nav.xhtml", _nav(book, files, language))
        put("toc.ncx", _ncx(book, files, identifier))
        put("content.opf", _opf(book, files, identifier, modified, language))


def _title_page(book: ExportBook) -> str:
    author = f"<p>{_e(book.author)}</p>" if book.author else ""
    return f'<div class="title"><h1>{_e(book.title)}</h1>{author}</div>'


def _xhtml(title: str, body: str, language: str) -> str:
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE html>\n'
        f'<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="{language}" lang="{language}">'
        f'<head><meta charset="utf-8"/><title>{_e(title)}</title>'
        '<link rel="stylesheet" type="text/css" href="style.css"/></head>'
        f"<body>\n{body}\n</body></html>\n"
    )


def _nav(book: ExportBook, files: Sequence[str], language: str) -> str:
    items = "".join(
        f'<li><a href="{name}">{_e(section.title)}</a></li>'
        for name, section in zip(files, book.sections, strict=True)
    )
    body = (
        '<nav xmlns:epub="http://www.idpf.org/2007/ops" epub:type="toc" id="toc">'
        f"<h1>Содержание</h1><ol>{items}</ol></nav>"
    )
    return _xhtml("Содержание", body, language).replace(
        '<html xmlns="http://www.w3.org/1999/xhtml"',
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops"',
    )


def _ncx(book: ExportBook, files: Sequence[str], identifier: str) -> str:
    points = "".join(
        f'<navPoint id="n{number}" playOrder="{number}"><navLabel><text>{_e(section.title)}'
        f'</text></navLabel><content src="{name}"/></navPoint>'
        for number, (name, section) in enumerate(zip(files, book.sections, strict=True), 1)
    )
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">'
        f'<head><meta name="dtb:uid" content="{identifier}"/></head>'
        f"<docTitle><text>{_e(book.title)}</text></docTitle><navMap>{points}</navMap></ncx>\n"
    )


def _opf(
    book: ExportBook, files: Sequence[str], identifier: str, modified: str, language: str
) -> str:
    manifest = [
        '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
        '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>',
        '<item id="css" href="style.css" media-type="text/css"/>',
        '<item id="title" href="title.xhtml" media-type="application/xhtml+xml"/>',
    ]
    manifest += [
        f'<item id="s{number}" href="{name}" media-type="application/xhtml+xml"/>'
        for number, name in enumerate(files, 1)
    ]
    spine = ['<itemref idref="title"/>'] + [
        f'<itemref idref="s{number}"/>' for number in range(1, len(files) + 1)
    ]
    creator = f"<dc:creator>{_e(book.author)}</dc:creator>" if book.author else ""
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
        f'<dc:identifier id="uid">{identifier}</dc:identifier>'
        f"<dc:title>{_e(book.title)}</dc:title>{creator}<dc:language>{language}</dc:language>"
        f'<meta property="dcterms:modified">{modified}</meta></metadata>'
        f"<manifest>{''.join(manifest)}</manifest>"
        f'<spine toc="ncx">{"".join(spine)}</spine></package>\n'
    )


_CONTAINER = (
    '<?xml version="1.0" encoding="utf-8"?>\n'
    '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
    '<rootfiles><rootfile full-path="OEBPS/content.opf" '
    'media-type="application/oebps-package+xml"/></rootfiles></container>\n'
)


# ---------------------------------------------------------------- DOCX


def write_docx(book: ExportBook, path: Path) -> None:
    """A plain Word document: Title, Heading 1 per section on a new page, Heading 2, text."""
    body: list[str] = [_docx_paragraph(book.title, "Title")]
    if book.author:
        body.append(_docx_paragraph(book.author, "Subtitle"))
    for section in book.sections:
        body.append(_docx_paragraph(section.title, "Heading1", page_break=True))
        for block in section.blocks:
            style = {"heading": "Heading2", "note": "Note", "body": None}[block.kind]
            body.append(_docx_paragraph(block.text, style))
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        f'<w:document xmlns:w="{_W}"><w:body>{"".join(body)}'
        '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1134" w:right="1134" '
        'w:bottom="1134" w:left="1418" w:header="709" w:footer="709" w:gutter="0"/>'
        "</w:sectPr></w:body></w:document>"
    )
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", _DOCX_TYPES)
        archive.writestr("_rels/.rels", _DOCX_RELS)
        archive.writestr("word/_rels/document.xml.rels", _DOCX_DOC_RELS)
        archive.writestr("word/document.xml", document)
        archive.writestr("word/styles.xml", _DOCX_STYLES)
        archive.writestr("docProps/core.xml", _docx_core(book))


def _docx_paragraph(text: str, style: str | None, *, page_break: bool = False) -> str:
    properties = f'<w:pStyle w:val="{style}"/>' if style else ""
    if page_break:
        properties += "<w:pageBreakBefore/>"
    escaped = html.escape(text, quote=False)
    run = f'<w:r><w:t xml:space="preserve">{escaped}</w:t></w:r>'
    return f"<w:p><w:pPr>{properties}</w:pPr>{run}</w:p>"


def _docx_core(book: ExportBook) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/'
        'metadata/core-properties" xmlns:dc="http://purl.org/dc/elements/1.1/">'
        f"<dc:title>{html.escape(book.title)}</dc:title>"
        f"<dc:creator>{html.escape(book.author)}</dc:creator><dc:language>ru-RU</dc:language>"
        "</cp:coreProperties>"
    )


_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_DOCX_TYPES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.'
    'relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>'
    '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-'
    'officedocument.wordprocessingml.document.main+xml"/>'
    '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-'
    'officedocument.wordprocessingml.styles+xml"/>'
    '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-'
    'package.core-properties+xml"/></Types>'
)
_DOCX_RELS = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
    'relationships/officeDocument" Target="word/document.xml"/>'
    '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/'
    'relationships/metadata/core-properties" Target="docProps/core.xml"/></Relationships>'
)
_DOCX_DOC_RELS = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
    'relationships/styles" Target="styles.xml"/></Relationships>'
)


def _docx_style(style_id: str, name: str, *, size: int, bold: bool = False, extra: str = "") -> str:
    weight = "<w:b/>" if bold else ""
    return (
        f'<w:style w:type="paragraph" w:styleId="{style_id}"><w:name w:val="{name}"/>'
        f'<w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/>{extra}'
        f'<w:rPr>{weight}<w:sz w:val="{size}"/></w:rPr></w:style>'
    )


_DOCX_STYLES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    f'<w:styles xmlns:w="{_W}">'
    '<w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Times New Roman" '
    'w:hAnsi="Times New Roman" w:cs="Times New Roman"/><w:sz w:val="24"/><w:lang w:val="ru-RU"/>'
    "</w:rPr></w:rPrDefault></w:docDefaults>"
    '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/>'
    '<w:pPr><w:spacing w:after="60" w:line="300" w:lineRule="auto"/><w:ind w:firstLine="425"/>'
    '<w:jc w:val="both"/></w:pPr></w:style>'
    + _docx_style(
        "Title", "Title", size=48, bold=True, extra='<w:pPr><w:jc w:val="center"/></w:pPr>'
    )
    + _docx_style("Subtitle", "Subtitle", size=32, extra='<w:pPr><w:jc w:val="center"/></w:pPr>')
    + _docx_style(
        "Heading1",
        "heading 1",
        size=34,
        bold=True,
        extra='<w:pPr><w:keepNext/><w:spacing w:before="480" w:after="240"/>'
        '<w:ind w:firstLine="0"/><w:jc w:val="center"/><w:outlineLvl w:val="0"/></w:pPr>',
    )
    + _docx_style(
        "Heading2",
        "heading 2",
        size=28,
        bold=True,
        extra='<w:pPr><w:keepNext/><w:spacing w:before="240" w:after="120"/>'
        '<w:ind w:firstLine="0"/><w:outlineLvl w:val="1"/></w:pPr>',
    )
    + _docx_style("Note", "Note", size=20, extra='<w:pPr><w:ind w:firstLine="0"/></w:pPr>')
    + "</w:styles>"
)


# ---------------------------------------------------------------- PDF


def write_pdf(book: ExportBook, path: Path, font: Path, bold_font: Path | None = None) -> int:
    """Typeset an A5 book with PyMuPDF, each section on a new page; returns the page count."""
    import pymupdf as typed_pymupdf

    # PyMuPDF's Story and DocumentWriter API is untyped.
    pymupdf: Any = typed_pymupdf
    archive = pymupdf.Archive(str(font.parent))
    faces = f'@font-face {{ font-family: book; src: url("{font.name}"); }}'
    if bold_font is not None:
        if bold_font.parent != font.parent:
            archive.add(str(bold_font.parent))
        faces += (
            f'@font-face {{ font-family: book; font-weight: bold; src: url("{bold_font.name}"); }}'
        )
    css = (
        faces
        + _CSS.replace("font-family: serif", "font-family: book")
        + "body { font-size: 10.5pt; }"
    )
    # PyMuPDF does not hyphenate, so justified lines in a narrow A5 column get wide gaps.
    css += " p { text-align: left; }"
    page = pymupdf.paper_rect("a5")
    frame = page + (48, 48, -42, -54)
    # Typeset in memory and save once: on Windows a file the writer opened stays locked.
    buffer = io.BytesIO()
    writer = pymupdf.DocumentWriter(buffer)
    starts: list[int] = []
    pages = 0
    chunks = [_title_page(book)] + [section_html(section) for section in book.sections]
    for number, chunk in enumerate(chunks):
        story = pymupdf.Story(html=chunk, user_css=css, archive=archive)
        if number > 0:
            starts.append(pages + 1)
        more = True
        while more:
            device = writer.begin_page(page)
            more, _filled = story.place(frame)
            story.draw(device)
            writer.end_page()
            pages += 1
    writer.close()
    document = pymupdf.open(stream=buffer.getvalue(), filetype="pdf")
    document.set_toc(
        [[1, section.title, start] for section, start in zip(book.sections, starts, strict=True)]
    )
    for index, pdf_page in enumerate(document):
        if index == 0:
            continue
        pdf_page.insert_text(
            (page.width / 2 - 6, page.height - 28), str(index + 1), fontsize=8, fontname="helv"
        )
    document.subset_fonts()
    document.save(str(path), garbage=3, deflate=True)
    document.close()
    return pages


def discover_book_fonts(explicit: Path | None = None) -> tuple[Path, Path | None]:
    """A serif font with Cyrillic, and its bold face when one sits next to it."""
    if explicit is not None:
        return explicit, None
    import os

    windows = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    pairs = [
        (windows / "times.ttf", windows / "timesbd.ttf"),
        (windows / "georgia.ttf", windows / "georgiab.ttf"),
        (
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf"),
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf"),
        ),
        (
            Path("/usr/share/fonts/truetype/liberation/LiberationSerif-Regular.ttf"),
            Path("/usr/share/fonts/truetype/liberation/LiberationSerif-Bold.ttf"),
        ),
    ]
    for regular, bold in pairs:
        if regular.is_file():
            return regular, bold if bold.is_file() else None
    raise FileNotFoundError("no serif font with Cyrillic was found; pass --font")
