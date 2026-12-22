import collections
import html
import re
import logging
import os
import urllib.request
from pathlib import Path
from typing import Dict

logger = logging.getLogger(__name__)

class HTMLGeneratorService:
    @staticmethod
    def page_image_files(job_id: str, page_num: str) -> list:
        """Các file ảnh của một trang (page_{page_num}_{thứ tự}.ext), xếp theo số thứ tự."""
        if not job_id:
            return []
        image_dir = Path(__file__).resolve().parent.parent / "resources" / "images" / job_id
        if not image_dir.exists():
            return []
        files = [f for f in image_dir.glob(f"page_{page_num}_*.*") if f.suffix.lower() in ('.png', '.jpg', '.jpeg', '.gif')]
        return sorted(files, key=lambda f: (int(re.sub(r"\D", "", f.stem.rsplit("_", 1)[-1]) or 0), f.name))

    @classmethod
    def _get_page_images_html(cls, job_id: str, page_num: str) -> str:
        images_html = []
        for file in cls.page_image_files(job_id, page_num):
            # Đường dẫn tương đối từ workspace root, link_callback sẽ phân tích thành đường dẫn tuyệt đối
            img_path = f"app/resources/images/{job_id}/{file.name}"
            images_html.append(
                f'<div class="image-wrapper" style="text-align: center; margin: 1.5em 0; page-break-inside: avoid;">'
                f'<img src="{img_path}" style="max-width: 100%; max-height: 8cm; display: block; margin: 0 auto;"/>'
                f'</div>'
            )
        return "\n".join(images_html)

    # Dòng tiêu đề chương / phần
    _HEADING_RE = re.compile(r'^(?:CHƯƠNG|Chương|CHAPTER|Chapter|PHẦN|Phần|PART|Part|HỒI|Hồi|PROLOGUE|Prologue|EPILOGUE|Epilogue|PHẦN KẾT|Phần kết|MỞ ĐẦU|Mở đầu)\b.{0,60}$')
    # Ký tự kết thúc câu/đoạn (xét trên văn bản đã bỏ dấu * và _ của markdown)
    _TERMINAL_RE = re.compile(r'[.!?…:”"’»)\]—–―-]$')
    _PAGE_MARK_RE = re.compile(r'(?i)-+\s*(?:page|trang)\s*(\d+)\s*-+')

    @staticmethod
    def _inline_markup(text: str) -> str:
        """Escape HTML rồi đổi **đậm** / *nghiêng* (markdown do AI sinh ra) thành thẻ HTML."""
        text = html.escape(text, quote=False)
        text = re.sub(r'\*\*(?=\S)(.+?)(?<=\S)\*\*', r'<b>\1</b>', text)
        text = re.sub(r'(?<![*\w])\*(?=\S)(.+?)(?<=\S)\*(?![*\w])', r'<i>\1</i>', text)
        return text

    @classmethod
    def build_blocks(cls, text: str, structured: bool = False) -> list:
        """
        Dựng cấu trúc sách từ bản dịch có marker '--- PAGE X ---'. Trả về danh sách (kind, value, _):
        kind là 'h' (tiêu đề chương), 'p' (đoạn văn), 'sec' (số đoạn), 'brk' (chuyển cảnh),
        'toc' (dòng mục lục) hoặc 'img' (ảnh của trang value). Dùng chung cho PDF/HTML/EPUB và chế độ đọc truyện.
        structured=True cho sách gốc EPUB: mỗi dòng đã là một đoạn trọn vẹn, tiêu đề có tiền tố '## ' / '### '.
        """
        if not text:
            return []
        if structured:
            return cls._build_structured_blocks(text)

        # 1. Tách thành chuỗi dòng kèm số trang
        lines = []  # (page_num, line)
        current_page = "1"
        parts = cls._PAGE_MARK_RE.split(text)
        for idx, part in enumerate(parts):
            if idx % 2 == 1:
                current_page = part
                lines.append((current_page, None))  # đánh dấu bắt đầu trang
                continue
            for raw in part.split("\n"):
                line = raw.strip()
                if line:
                    lines.append((current_page, line))

        # 1b. Bỏ watermark lặp lại trên nhiều trang (vd. 'OceanofPDF.com') và ghép chữ cái lớn đầu chương bị tách
        page_count = len({p for p, l in lines if l is not None})
        counts = collections.Counter(l for _, l in lines if l is not None)
        watermarks = {
            l for l, k in counts.items()
            if len(l) <= 60 and re.search(r"[A-Za-zÀ-ỹ]{3}", l) and k >= max(5, 0.1 * page_count)
        }
        if watermarks:
            logger.info(f"Bỏ dòng watermark lặp lại: {sorted(watermarks)}")
        lines = [(p, l) for p, l in lines if l is None or l not in watermarks]
        text_idx = [i for i, (_, l) in enumerate(lines) if l is not None]
        for pos, i in enumerate(text_idx):
            letter = lines[i][1]
            if not re.fullmatch(r"[A-ZÀ-Ỹ]", letter):
                continue
            # 'M' / ['2'] / 'inor được thả...' -> 'Minor được thả...'
            for j in text_idx[pos + 1:pos + 3]:
                target = lines[j][1]
                if target and target[0].islower():
                    lines[j] = (lines[j][0], letter + target)
                    lines[i] = (lines[i][0], "")
                    break
                if not re.fullmatch(r"\d{1,3}\.?", target or ""):
                    break
        lines = [(p, l) for p, l in lines if l is None or l]

        # 2. Gom dòng thành khối: ("h", text) | ("p", text) | ("img", page)
        blocks = []
        pending_images = []
        prev_page = None

        def last_text_block():
            return blocks[-1] if blocks and blocks[-1][0] in ("p", "h") else None

        def plain(t: str) -> str:
            return t.rstrip(" *_")

        def is_title_like(t: str) -> bool:
            p = plain(t)
            return len(p) < 40 and p.upper() == p

        def next_line(k):
            for _, l in lines[k + 1:]:
                if l is not None:
                    return l
            return None

        part_number = None
        for k, (page, line) in enumerate(lines):
            if line is None:
                if prev_page is not None and prev_page != page:
                    pending_images.append(prev_page)
                prev_page = page
                continue
            if prev_page is None:
                prev_page = page

            last = last_text_block()
            is_heading = bool(cls._HEADING_RE.match(plain(line)))
            is_number = bool(re.fullmatch(r"\d{1,3}", plain(line)))
            is_scene_break = plain(line) in ("—", "–", "―", "*", "* * *", "***", "#", "§", "~")

            # Số đứng riêng + dòng tên in hoa ngay sau = tiêu đề phần/chương ('1' / 'CHỦ ÂM CỦA ĐỊA NGỤC')
            if is_number and not part_number:
                nxt = next_line(k)
                if nxt and is_title_like(nxt) and not re.fullmatch(r"\d{1,3}\.?", plain(nxt)):
                    part_number = line
                    continue
            if part_number:
                line, part_number, is_heading, is_number = f"{part_number}\n{line}", None, True, False

            # Dòng ngắn ngay sau tiêu đề chương (vd. số '246' trong Thinner) -> gộp vào tiêu đề
            if last and last[0] == "h" and not is_heading and len(plain(line)) <= 30 \
                    and plain(last[1]).endswith((":", "-", "—", "–")) \
                    and not cls._TERMINAL_RE.search(plain(line).rstrip(".")) and blocks[-1] is last \
                    and not last[2]:
                blocks[-1] = ("h", f"{last[1]} {line}", True)
                continue

            # Câu chưa kết thúc ở dòng trước -> nối tiếp (kể cả khi vắt qua trang)
            if last and last[0] == "p" and not (is_heading or is_number or is_scene_break or is_title_like(line)) \
                    and not is_title_like(last[1]):
                prev_plain = plain(last[1])
                first_char = plain(line).lstrip(' “"‘\'(*_')[:1]
                if not cls._TERMINAL_RE.search(prev_plain) and (len(prev_plain) >= 40 or first_char.islower()):
                    blocks[-1] = ("p", f"{last[1]} {line}", False)
                    continue

            # Bắt đầu khối mới: chèn ảnh của các trang đã đi qua trước
            for img_page in pending_images:
                blocks.append(("img", img_page, False))
            pending_images = []
            kind = "h" if is_heading else "sec" if is_number else "brk" if is_scene_break else "p"
            blocks.append((kind, line, False))

        if prev_page is not None:
            pending_images.append(prev_page)
        for img_page in pending_images:
            blocks.append(("img", img_page, False))

        # 3. Từ 3 tiêu đề liên tiếp trở lên (không có đoạn văn xen giữa) là mục lục: không ngắt trang cho từng dòng
        text_idx = [i for i, b in enumerate(blocks) if b[0] in ("p", "h")]
        run = []
        for i in text_idx + [None]:
            if i is not None and blocks[i][0] == "h":
                run.append(i)
                continue
            if len(run) >= 3:
                for j in run:
                    blocks[j] = ("toc", blocks[j][1], False)
            run = []

        return blocks

    @classmethod
    def _build_structured_blocks(cls, text: str) -> list:
        """build_blocks cho sách gốc EPUB: không cần đoán để nối câu, bỏ watermark hay ghép chữ cái đầu chương."""
        blocks = []
        has_marks = bool(re.search(r"(?m)^\s*##\s+\S", text))
        parts = cls._PAGE_MARK_RE.split(text)
        page = None
        for idx, part in enumerate(parts):
            if idx % 2 == 1:
                page = part
                continue
            for raw in part.split("\n"):
                line = raw.strip()
                if not line or re.fullmatch(r"(?i)\W*oceanofpdf\.com\W*", line):
                    continue
                mark = re.match(r"(#{1,6})\s+(.+)", line)
                if mark and len(mark.group(1)) <= 2 or not has_marks and cls._HEADING_RE.match(line.strip("*_ ")):
                    title = (mark.group(2) if mark else line).strip("*_ ")
                    # Tên phần / số chương / tên chương nằm liền nhau: gộp thành một tiêu đề
                    if blocks and blocks[-1][0] == "h":
                        blocks[-1] = ("h", f"{blocks[-1][1]}\n{title}", False)
                    else:
                        blocks.append(("h", title, False))
                elif mark:
                    blocks.append(("sec", mark.group(2), False))
                elif re.fullmatch(r"[*#§~—–―•⁂\s]{1,9}", line):
                    blocks.append(("brk", line, False))
                elif re.fullmatch(r"\d{1,3}\.?", line):
                    blocks.append(("sec", line, False))
                else:
                    blocks.append(("p", line, False))
            if page is not None:
                blocks.append(("img", page, False))
        return blocks

    @classmethod
    def _text_to_html_paragraphs(cls, text: str, job_id: str = None, structured: bool = False) -> str:
        """
        Dựng HTML từ bản dịch có marker '--- PAGE X ---' (xem build_blocks): mỗi dòng là một đoạn văn,
        câu vắt trang được nối lại, có tiêu đề chương, mục lục và ảnh minh họa theo trang.
        """
        blocks = cls.build_blocks(text, structured=structured)
        if not blocks:
            return ""

        # 4. Xuất HTML
        html_output = []
        after_break = True
        for kind, value, _ in blocks:
            if kind == "toc":
                html_output.append(f'<p class="toc-line">{cls._inline_markup(value)}</p>')
                after_break = True
            elif kind == "img":
                if job_id:
                    images_html = cls._get_page_images_html(job_id, value)
                    if images_html:
                        html_output.append(images_html)
                        after_break = True
            elif kind == "h":
                html_output.append(f'<h2 class="chapter-title">{cls._inline_markup(value).replace(chr(10), "<br/>")}</h2>')
                after_break = True
            elif kind == "sec":
                html_output.append(f'<p class="section-num">{cls._inline_markup(value)}</p>')
                after_break = True
            elif kind == "brk":
                html_output.append(f'<p class="scene-break">{cls._inline_markup(value)}</p>')
                after_break = True
            else:
                class_attr = ' class="first-p"' if after_break else ""
                html_output.append(f'<p{class_attr}>{cls._inline_markup(value)}</p>')
                after_break = False

        return "\n".join(html_output)

    @staticmethod
    def _flatten_font(src: Path) -> Path:
        """
        Tạo bản sao 'phẳng' của font: mọi chữ ghép (chữ gốc + dấu, vd. 'ở' = 'ơ' + dấu hỏi) được đổi thành
        một hình vẽ liền, và bỏ toàn bộ hinting. Một số trình xem PDF vẽ sai chữ ghép / hinting của font
        nhúng nên làm mất dấu tiếng Việt; font phẳng thì trình xem nào cũng vẽ đúng.
        Bản phẳng được lưu ở app/resources/fonts/<tên>-flat.ttf và dùng lại cho các lần sau.
        """
        font_dir = Path(__file__).resolve().parent.parent / "resources" / "fonts"
        dest = font_dir / f"{src.stem}-flat.ttf"
        try:
            if dest.exists() and dest.stat().st_mtime >= src.stat().st_mtime:
                return dest
            from array import array
            from fontTools.ttLib import TTFont as FTFont
            from fontTools.ttLib.tables import ttProgram
            from fontTools.ttLib.tables._g_l_y_f import Glyph

            font = FTFont(str(src))
            if "glyf" not in font:
                return src
            glyf = font["glyf"]
            empty = ttProgram.Program()
            empty.fromBytecode(b"")
            flat = {}
            for name in font.getGlyphOrder():
                g = glyf[name]
                if g.isComposite():
                    coords, end_pts, flags = g.getCoordinates(glyf)  # tự xử lý cả kiểu đặt dấu theo điểm neo
                    ng = Glyph()
                    ng.numberOfContours = len(end_pts)
                    ng.coordinates = coords
                    ng.endPtsOfContours = list(end_pts)
                    ng.flags = array("B", [f & 0x01 for f in flags])
                    ng.program = empty
                    flat[name] = ng
            for name, ng in flat.items():
                glyf[name] = ng
            for name in font.getGlyphOrder():
                g = glyf[name]
                if g.numberOfContours != 0 and hasattr(g, "program"):
                    g.program = empty
            for tag in ("fpgm", "prep", "cvt ", "hdmx", "LTSH", "VDMX", "gasp"):
                if tag in font:
                    del font[tag]
            maxp = font["maxp"]
            for attr in ("maxSizeOfInstructions", "maxFunctionDefs", "maxInstructionDefs",
                         "maxStackElements", "maxStorage", "maxTwilightPoints"):
                if hasattr(maxp, attr):
                    setattr(maxp, attr, 0)
            font_dir.mkdir(parents=True, exist_ok=True)
            font.save(str(dest))
            logger.info(f"Đã tạo font phẳng {dest.name} ({len(flat)} chữ ghép đã được làm liền)")
            return dest
        except Exception as e:
            logger.warning(f"Không tạo được font phẳng từ {src}: {e}. Dùng font gốc.")
            return src

    @classmethod
    def _flat_font_files(cls, font_files: Dict[str, Path]) -> Dict[str, Path]:
        return {k: cls._flatten_font(Path(v)) for k, v in font_files.items()}

    @classmethod
    def download_font(cls, url: str, dest_path: Path) -> bool:
        """
        Tải font chữ từ URL về thư mục cục bộ nếu chưa tồn tại.
        """
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        if dest_path.exists():
            return True
        logger.info(f"Đang tải font {dest_path.name} từ Google Fonts...")
        try:
            # Thiết lập User-Agent giả lập trình duyệt để tránh bị GitHub block
            request = urllib.request.Request(
                url, headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'}
            )
            # Có giới hạn thời gian: mạng nghẽn thì dùng font hệ thống, không để việc xuất PDF treo mãi
            with urllib.request.urlopen(request, timeout=8) as response:
                data = response.read()
            dest_path.write_bytes(data)
            logger.info(f"Tải thành công font: {dest_path.name}")
            return True
        except Exception as e:
            logger.error(f"Không thể tải font {dest_path.name} từ {url}: {e}")
            return False

    @classmethod
    def register_system_fonts(cls):
        """
        Đăng ký font chữ Unicode trực tiếp vào ReportLab.
        Ưu tiên tải font Lora (Google Fonts) cực đẹp cho tiểu thuyết.
        Nếu không có mạng, tự động fallback sang font hệ thống Windows (Times New Roman hoặc Arial).
        """
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.lib.fonts import addMapping
        
        # Thư mục lưu trữ font cục bộ của dự án
        font_dir = Path(__file__).resolve().parent.parent / "resources" / "fonts"
        font_dir.mkdir(parents=True, exist_ok=True)
        
        font_files = {
            "reg": font_dir / "Lora-Regular.ttf",
            "bold": font_dir / "Lora-Bold.ttf",
            "italic": font_dir / "Lora-Italic.ttf",
            "bi": font_dir / "Lora-BoldItalic.ttf"
        }
        
        urls = {
            "reg": "https://github.com/google/fonts/raw/main/ofl/lora/static/Lora-Regular.ttf",
            "bold": "https://github.com/google/fonts/raw/main/ofl/lora/static/Lora-Bold.ttf",
            "italic": "https://github.com/google/fonts/raw/main/ofl/lora/static/Lora-Italic.ttf",
            "bi": "https://github.com/google/fonts/raw/main/ofl/lora/static/Lora-BoldItalic.ttf"
        }
        
        # Thử tải bộ font Lora
        download_success = True
        for key, path in font_files.items():
            if not path.exists():
                success = cls.download_font(urls[key], path)
                if not success:
                    download_success = False
                    break
                    
        # Nếu tải thất bại hoặc không có file, tự động dùng font Times New Roman của Windows làm fallback
        if not download_success or not font_files["reg"].exists():
            logger.warning("Không thể tải font Lora từ internet. Đang fallback sang font hệ thống Windows...")
            font_files = {
                "reg": Path("C:/Windows/Fonts/times.ttf"),
                "bold": Path("C:/Windows/Fonts/timesbd.ttf"),
                "italic": Path("C:/Windows/Fonts/timesi.ttf"),
                "bi": Path("C:/Windows/Fonts/timesbi.ttf")
            }
            # Nếu không tìm thấy Times New Roman, dùng Arial
            if not font_files["reg"].exists():
                font_files = {
                    "reg": Path("C:/Windows/Fonts/arial.ttf"),
                    "bold": Path("C:/Windows/Fonts/arialbd.ttf"),
                    "italic": Path("C:/Windows/Fonts/ariali.ttf"),
                    "bi": Path("C:/Windows/Fonts/arialbi.ttf")
                }
                
        font_files = cls._flat_font_files(font_files)
        try:
            # Đăng ký các tệp font này với ReportLab
            pdfmetrics.registerFont(TTFont('BookFont', str(font_files["reg"])))
            pdfmetrics.registerFont(TTFont('BookFont-Bold', str(font_files["bold"])))
            pdfmetrics.registerFont(TTFont('BookFont-Italic', str(font_files["italic"])))
            pdfmetrics.registerFont(TTFont('BookFont-BoldItalic', str(font_files["bi"])))
            
            # Ánh xạ thuộc tính bold/italic của CSS sang font tương ứng
            addMapping('BookFont', 0, 0, 'BookFont')
            addMapping('BookFont', 1, 0, 'BookFont-Bold')
            addMapping('BookFont', 0, 1, 'BookFont-Italic')
            addMapping('BookFont', 1, 1, 'BookFont-BoldItalic')
            
            logger.info(f"Đăng ký font thành công sử dụng file: {font_files['reg']}")
            return True
        except Exception as e:
            logger.error(f"Lỗi nghiêm trọng khi đăng ký font vào ReportLab: {e}", exc_info=True)
            return False

    @classmethod
    def get_font_paths(cls) -> Dict[str, str]:
        """
        Lấy đường dẫn tuyệt đối của các tệp font sẽ được sử dụng.
        Đảm bảo đồng bộ với logic trong register_system_fonts.
        """
        font_dir = Path(__file__).resolve().parent.parent / "resources" / "fonts"
        font_files = {
            "reg": font_dir / "Lora-Regular.ttf",
            "bold": font_dir / "Lora-Bold.ttf",
            "italic": font_dir / "Lora-Italic.ttf",
            "bi": font_dir / "Lora-BoldItalic.ttf"
        }
        
        # Nếu font cục bộ đã tồn tại hoàn chỉnh, dùng luôn
        if all(path.exists() for path in font_files.values()):
            return {k: str(v.resolve()).replace("\\", "/") for k, v in cls._flat_font_files(font_files).items()}
            
        # Thử tải hoặc tìm font hệ thống
        cls.register_system_fonts()
        
        if all(path.exists() for path in font_files.values()):
            return {k: str(v.resolve()).replace("\\", "/") for k, v in cls._flat_font_files(font_files).items()}
            
        # Fallback sang font hệ thống Windows
        sys_fonts = {
            "reg": Path("C:/Windows/Fonts/times.ttf"),
            "bold": Path("C:/Windows/Fonts/timesbd.ttf"),
            "italic": Path("C:/Windows/Fonts/timesi.ttf"),
            "bi": Path("C:/Windows/Fonts/timesbi.ttf")
        }
        if sys_fonts["reg"].exists():
            return {k: str(v.resolve()).replace("\\", "/") for k, v in cls._flat_font_files(sys_fonts).items()}
            
        sys_fonts_arial = {
            "reg": Path("C:/Windows/Fonts/arial.ttf"),
            "bold": Path("C:/Windows/Fonts/arialbd.ttf"),
            "italic": Path("C:/Windows/Fonts/ariali.ttf"),
            "bi": Path("C:/Windows/Fonts/arialbi.ttf")
        }
        return {k: str(v.resolve()).replace("\\", "/") for k, v in cls._flat_font_files(sys_fonts_arial).items()}

    @classmethod
    def generate_html(cls, title: str, author: str, translated_text: str, job_id: str = None, structured: bool = False) -> str:
        title, author = html.escape(title), html.escape(author)
        body_content = cls._text_to_html_paragraphs(translated_text, job_id, structured)
        font_paths = cls.get_font_paths()
        
        html_template = f"""<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <title>{title}</title>
    <style>
        @font-face {{
            font-family: BookFont;
            src: url('{font_paths["reg"]}');
        }}
        @font-face {{
            font-family: BookFont;
            src: url('{font_paths["bold"]}');
            font-weight: bold;
        }}
        @font-face {{
            font-family: BookFont;
            src: url('{font_paths["italic"]}');
            font-style: italic;
        }}
        @font-face {{
            font-family: BookFont;
            src: url('{font_paths["bi"]}');
            font-weight: bold;
            font-style: italic;
        }}

        @page {{
            size: A5;
            margin: 2.2cm 1.8cm 2.2cm 1.8cm;
            @frame footer {{
                -pdf-frame-content: footer_content;
                bottom: 1cm;
                left: 1.8cm;
                width: 11.2cm;
                height: 1cm;
            }}
            @frame header {{
                -pdf-frame-content: header_content;
                top: 1cm;
                left: 1.8cm;
                width: 11.2cm;
                height: 1cm;
            }}
        }}

        body {{
            font-family: BookFont;
            font-size: 11pt;
            line-height: 1.5;
            color: #1a1a1a;
        }}

        /* Bố cục trang bìa */
        .cover-page {{
            text-align: center;
            padding-top: 4cm;
            page-break-after: always;
        }}

        .cover-title {{
            font-size: 24pt;
            font-weight: bold;
            color: #111111;
            margin-bottom: 0.5cm;
            line-height: 1.3;
        }}

        .cover-author {{
            font-size: 14pt;
            font-style: italic;
            color: #444444;
            margin-top: 0.5cm;
            margin-bottom: 3cm;
        }}

        .cover-divider {{
            width: 80px;
            height: 2px;
            background-color: #333333;
            margin: 1cm auto;
        }}

        .cover-subtitle {{
            font-size: 10pt;
            color: #777777;
            margin-top: 3cm;
            text-transform: uppercase;
        }}

        /* Bố cục trang nội dung */
        .page {{
        }}
        
        .page-marker {{
            display: none;
        }}

        h2.chapter-title {{
            page-break-before: always;
            font-size: 15pt;
            font-weight: bold;
            text-align: center;
            margin-top: 2cm;
            margin-bottom: 1.5cm;
            color: #000000;
        }}
        
        .first-p {{
            text-indent: 0 !important;
        }}

        p.section-num {{
            text-indent: 0;
            text-align: center;
            font-weight: bold;
            margin-top: 1.2em;
            margin-bottom: 0.6em;
        }}

        p.scene-break {{
            text-indent: 0;
            text-align: center;
            margin: 0.8em 0;
        }}

        p.toc-line {{
            text-indent: 0;
            text-align: left;
            margin-bottom: 0.2em;
        }}

        p {{
            text-indent: 1.5em;
            margin-top: 0;
            margin-bottom: 0.4em;
            text-align: justify;
        }}
        
        blockquote {{
            margin: 1em 2em;
            font-style: italic;
            color: #333333;
        }}
    </style>
</head>
<body>
    <!-- Định nghĩa nội dung Header và Footer cho xhtml2pdf -->
    <div id="header_content" style="text-align: center; font-size: 8pt; font-family: 'BookFont'; font-style: italic; color: #888888; display: none;">
        {title}
    </div>
    
    <div id="footer_content" style="text-align: center; font-size: 9pt; font-family: 'BookFont'; color: #666666; display: none;">
        <pdf:pagenumber />
    </div>

    <!-- Trang bìa sách -->
    <div class="cover-page">
        <div class="cover-title">{title}</div>
        <div class="cover-author">{author}</div>
        <div class="cover-divider"></div>
        <div class="cover-subtitle">Bản dịch tiếng Việt bằng AI</div>
    </div>

    <!-- Nội dung bản dịch -->
    <div class="book-content">
        {body_content}
    </div>
</body>
</html>
"""
        return html_template

    @classmethod
    def compile_pdf(cls, html_content: str, output_path: str) -> bool:
        output_path_obj = Path(output_path)
        output_path_obj.parent.mkdir(parents=True, exist_ok=True)
        
        # Ghi file HTML dự phòng
        html_backup_path = output_path_obj.with_suffix('.html')
        with open(html_backup_path, 'w', encoding='utf-8') as f:
            f.write(html_content)
            
        # Thử dùng xhtml2pdf trước (Pure Python, không phụ thuộc GTK/thư viện ngoài)
        try:
            # Đăng ký font Unicode hệ thống trực tiếp vào ReportLab trước
            cls.register_system_fonts()
            
            # Khắc phục lỗi Windows NamedTemporaryFile file-lock bằng cách monkey-patch xhtml2pdf
            import os
            from xhtml2pdf.files import pisaFileObject
            
            # Lưu gốc để fallback nếu cần
            if not hasattr(pisaFileObject, '_original_getNamedFile'):
                pisaFileObject._original_getNamedFile = pisaFileObject.getNamedFile
                
            def patched_getNamedFile(self):
                # Nếu URI là đường dẫn tệp cục bộ hợp lệ, trả về trực tiếp để tránh tạo file tạm bị khóa trên Windows
                uri = self.uri
                if uri:
                    path_str = uri
                    if path_str.startswith('file://'):
                        path_str = path_str[7:]
                        if path_str.startswith('/') and len(path_str) > 2 and path_str[2] == ':':
                            path_str = path_str[1:]
                        from urllib.parse import unquote
                        path_str = unquote(path_str)
                    
                    path_str = os.path.normpath(path_str)
                    if not os.path.isabs(path_str):
                        path_str = os.path.abspath(path_str)
                    if os.path.exists(path_str):
                        return path_str
                return pisaFileObject._original_getNamedFile(self)
                
            pisaFileObject.getNamedFile = patched_getNamedFile
            
            # Định nghĩa link_callback để giải quyết các đường dẫn tài nguyên (như font, ảnh)
            def link_callback(uri, rel):
                path_str = uri
                if path_str.startswith('file://'):
                    path_str = path_str[7:]
                    if path_str.startswith('/') and len(path_str) > 2 and path_str[2] == ':':
                        path_str = path_str[1:]
                    from urllib.parse import unquote
                    path_str = unquote(path_str)
                
                path_str = os.path.normpath(path_str)
                if not os.path.isabs(path_str):
                    path_str = os.path.abspath(path_str)
                    
                if os.path.exists(path_str):
                    return path_str
                    
                # Thử tìm trong thư mục font cục bộ của dự án
                font_dir = Path(__file__).resolve().parent.parent / "resources" / "fonts"
                filename = os.path.basename(path_str)
                local_font_path = font_dir / filename
                if local_font_path.exists():
                    return str(local_font_path.resolve())
                    
                # Trả về uri gốc nếu không tìm thấy
                return uri

            from xhtml2pdf import pisa
            logger.info("Đang biên dịch HTML sang PDF bằng xhtml2pdf...")
            
            with open(output_path, "wb") as result_file:
                pisa_status = pisa.CreatePDF(
                    html_content,
                    dest=result_file,
                    encoding='utf-8',
                    link_callback=link_callback
                )
                
            if not pisa_status.err and Path(output_path).exists() and Path(output_path).stat().st_size > 0:
                logger.info(f"Xuất PDF thành công bằng xhtml2pdf tại: {output_path}")
                return True
            else:
                logger.error(f"Lỗi khi biên dịch PDF bằng xhtml2pdf: Status Err={pisa_status.err}")
                if Path(output_path).exists():
                    os.remove(output_path)
        except ImportError:
            logger.info("Chưa cài xhtml2pdf. Thử dùng WeasyPrint làm dự phòng...")
            if Path(output_path).exists():
                os.remove(output_path)
        except Exception as e:
            logger.error(f"Lỗi hệ thống khi chạy xhtml2pdf: {e}", exc_info=True)
            if Path(output_path).exists():
                try:
                    os.remove(output_path)
                except:
                    pass

        # Thử dùng WeasyPrint làm phương án dự phòng
        try:
            from weasyprint import HTML
            logger.info("Đang biên dịch HTML sang PDF bằng WeasyPrint...")
            HTML(string=html_content).write_pdf(output_path)
            
            if Path(output_path).exists() and Path(output_path).stat().st_size > 0:
                logger.info(f"Xuất PDF thành công bằng WeasyPrint tại: {output_path}")
                return True
            else:
                if Path(output_path).exists():
                    os.remove(output_path)
                return False
        except Exception as e:
            logger.error(
                f"Cả xhtml2pdf và WeasyPrint đều thất bại: {e}. "
                f"Vui lòng in file HTML dự phòng: {html_backup_path} trực tiếp từ Chrome/Edge sang PDF."
            )
            if Path(output_path).exists():
                try:
                    os.remove(output_path)
                except:
                    pass
            return False
