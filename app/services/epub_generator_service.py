"""
Xuất bản dịch ra EPUB 3 (kèm toc.ncx để máy đọc sách đời cũ cũng có mục lục).
Dùng chung cách dựng đoạn văn / tiêu đề với PDF: HTMLGeneratorService.build_blocks.
"""
import html
import os
import re
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional
from xml.etree import ElementTree as ET

from app.services.html_generator_service import HTMLGeneratorService

_MEDIA_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".gif": "image/gif"}
_MAX_SECTION_CHARS = 200_000  # file XHTML quá dài làm máy đọc sách chậm
_XML_INVALID = re.compile(r"[^\t\n\r\u0020-\uD7FF\uE000-\uFFFD\U00010000-\U0010FFFF]")

_CSS = """body { margin: 0 5%; line-height: 1.5; }
p { margin: 0 0 0.35em; text-indent: 1.5em; text-align: justify; }
p.first-p, p.toc-line { text-indent: 0; }
p.toc-line { text-align: left; }
p.section-num, p.scene-break { text-indent: 0; text-align: center; margin: 1.1em 0 0.7em; }
p.section-num { font-weight: bold; }
h1, h2 { text-align: center; line-height: 1.3; }
h2 { margin: 2.5em 0 1.6em; font-size: 1.35em; }
div.image { text-align: center; margin: 1.2em 0; page-break-inside: avoid; }
div.image img { max-width: 100%; max-height: 95vh; }
div.title-page { text-align: center; margin-top: 25%; }
div.title-page p { text-align: center; text-indent: 0; }
div.cover { text-align: center; margin: 0; }
div.cover img { max-width: 100%; max-height: 100vh; }
"""


def _esc(text: str) -> str:
    return html.escape(_XML_INVALID.sub("", text), quote=True)


def _inline(text: str) -> str:
    """Chữ đậm / nghiêng thành thẻ XHTML; nếu dấu * lồng nhau sai thì bỏ dấu để file vẫn hợp lệ."""
    text = _XML_INVALID.sub("", text)
    markup = HTMLGeneratorService._inline_markup(text).replace("\n", "<br/>")
    try:
        ET.fromstring(f"<p>{markup}</p>")
        return markup
    except ET.ParseError:
        return html.escape(text.replace("*", ""), quote=False).replace("\n", "<br/>")


def _page(title: str, body: str, body_attrs: str = "") -> str:
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE html>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" lang="vi" xml:lang="vi">\n'
        f'<head><meta charset="utf-8"/><title>{_esc(title)}</title>'
        '<link rel="stylesheet" type="text/css" href="style.css"/></head>\n'
        f'<body{body_attrs}>\n{body}\n</body>\n</html>\n'
    )


class EpubGeneratorService:
    @staticmethod
    def _build_sections(blocks: list, job_id: str, images: dict) -> List[dict]:
        """Chia sách thành các file theo tiêu đề chương. title = None: phần không có tên trong mục lục."""
        sections = [{"title": None, "body": [], "size": 0}]
        first = True
        for kind, value, _ in blocks:
            section = sections[-1]
            if kind == "h" or section["size"] > _MAX_SECTION_CHARS:
                title = " – ".join(t.strip() for t in value.replace("*", "").split("\n") if t.strip()) if kind == "h" else None
                if section["body"]:
                    section = {"title": title, "body": [], "size": 0}
                    sections.append(section)
                else:
                    section["title"] = title
            if kind == "img":
                for path in HTMLGeneratorService.page_image_files(job_id, value):
                    images[path.name] = path
                    section["body"].append(f'<div class="image"><img src="images/{path.name}" alt=""/></div>')
                    first = True
                continue
            if kind == "p":
                line = f'<p{" class=" + chr(34) + "first-p" + chr(34) if first else ""}>{_inline(value)}</p>'
            elif kind == "h":
                line = f"<h2>{_inline(value)}</h2>"
            else:
                css = {"sec": "section-num", "brk": "scene-break", "toc": "toc-line"}[kind]
                line = f'<p class="{css}">{_inline(value)}</p>'
            first = kind != "p"
            section["body"].append(line)
            section["size"] += len(line)
        return [s for s in sections if s["body"]]

    @classmethod
    def generate(
        cls, title: str, author: str, translated_text: str, output_path: str,
        job_id: str, structured: bool = False, cover: Optional[tuple] = None,
        cover_is_first_page: bool = False,
    ) -> None:
        images: dict = {}
        blocks = HTMLGeneratorService.build_blocks(translated_text, structured=structured)
        if cover and cover_is_first_page and blocks and blocks[0][0] == "img":
            blocks = blocks[1:]  # trang đầu chỉ có ảnh bìa: không in lại sau trang bìa
        sections = cls._build_sections(blocks, job_id, images)
        if not sections:
            raise ValueError("Chưa có nội dung bản dịch để xuất EPUB.")

        files = {"style.css": ("text/css", _CSS, "")}
        spine = []
        if cover:
            data, ext = cover
            files[f"images/cover{ext}"] = (_MEDIA_TYPES[ext], data, "cover-image")
            files["cover.xhtml"] = (
                "application/xhtml+xml",
                _page(title, f'<div class="cover"><img src="images/cover{ext}" alt="Bìa sách"/></div>', ' epub:type="cover"'), "")
            spine.append("cover.xhtml")
        files["title.xhtml"] = ("application/xhtml+xml", _page(
            title, f'<div class="title-page"><h1>{_esc(title)}</h1><p><i>{_esc(author)}</i></p>'
                   '<p>Bản dịch tiếng Việt bằng AI</p></div>'), "")
        spine.append("title.xhtml")

        toc = []
        for i, section in enumerate(sections, 1):
            name = f"part_{i:04d}.xhtml"
            files[name] = ("application/xhtml+xml", _page(section["title"] or title, "\n".join(section["body"])), "")
            spine.append(name)
            if section["title"]:
                toc.append((name, section["title"]))
        if not toc:
            toc = [("part_0001.xhtml", title)]
        for name, path in images.items():
            files[f"images/{name}"] = (_MEDIA_TYPES[path.suffix.lower()], path.read_bytes(), "")

        files["nav.xhtml"] = ("application/xhtml+xml", _page(
            "Mục lục", '<nav epub:type="toc" id="toc"><h2>Mục lục</h2><ol>'
            + "".join(f'<li><a href="{n}">{_esc(t)}</a></li>' for n, t in toc) + "</ol></nav>"), "nav")
        book_id = f"urn:uuid:{uuid.UUID(job_id)}"
        files["toc.ncx"] = ("application/x-dtbncx+xml", (
            '<?xml version="1.0" encoding="utf-8"?>\n<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">'
            f'<head><meta name="dtb:uid" content="{book_id}"/></head><docTitle><text>{_esc(title)}</text></docTitle><navMap>'
            + "".join(
                f'<navPoint id="n{i}" playOrder="{i}"><navLabel><text>{_esc(t)}</text></navLabel><content src="{n}"/></navPoint>'
                for i, (n, t) in enumerate(toc, 1)) + "</navMap></ncx>"), "")

        ids = {name: f"f{i}" for i, name in enumerate(files)}
        cover_meta = "".join(f'<meta name="cover" content="{ids[n]}"/>' for n, f in files.items() if f[2] == "cover-image")
        manifest = "".join(
            f'<item id="{ids[n]}" href="{n}" media-type="{media}"' + (f' properties="{props}"' if props else "") + "/>"
            for n, (media, _, props) in files.items())
        opf = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="book-id" xml:lang="vi">'
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
            f'<dc:identifier id="book-id">{book_id}</dc:identifier><dc:title>{_esc(title)}</dc:title>'
            f'<dc:creator>{_esc(author)}</dc:creator><dc:language>vi</dc:language>'
            f'<meta property="dcterms:modified">{datetime.now(timezone.utc):%Y-%m-%dT%H:%M:%SZ}</meta>{cover_meta}</metadata>'
            f'<manifest>{manifest}</manifest><spine toc="{ids["toc.ncx"]}">'
            + "".join(f'<itemref idref="{ids[n]}"/>' for n in spine) + "</spine></package>")

        output = Path(output_path)
        output.parent.mkdir(parents=True, exist_ok=True)
        temp = output.with_suffix(f".{uuid.uuid4().hex}.tmp")
        try:
            with zipfile.ZipFile(temp, "w", zipfile.ZIP_DEFLATED) as z:
                z.writestr("mimetype", "application/epub+zip", zipfile.ZIP_STORED)  # phải đứng đầu và không nén
                z.writestr("META-INF/container.xml", (
                    '<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                    '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>'))
                z.writestr("OEBPS/content.opf", opf)
                for name, (_, data, _) in files.items():
                    z.writestr(f"OEBPS/{name}", data)
            os.replace(temp, output)
        finally:
            temp.unlink(missing_ok=True)
