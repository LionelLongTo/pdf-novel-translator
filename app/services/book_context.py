"""Ghép nội dung đang đọc (các đoạn của chế độ đọc) với từng phần đã dịch, để biết đoạn nào thuộc phần nào và đã đọc tới đâu."""
import math
import re
from bisect import bisect_right
from collections import Counter
from typing import Any, Dict, List

from sqlalchemy.orm import Session

from app.models import TranslationChunk, TranslationJob
from app.services.reading_service import ReadingService

PASSAGE_CHARS = 700


def _plain(text: str) -> str:
    return re.sub(r"[\W_]+", "", text.lower())


class BookContext:
    def __init__(self, db: Session, job: TranslationJob):
        self.blocks = self.blocks_of(db, job)
        chunks = db.query(TranslationChunk).filter(
            TranslationChunk.job_id == job.id, TranslationChunk.status == "completed",
            TranslationChunk.translated_text.isnot(None),
        ).order_by(TranslationChunk.start_page.asc()).all()
        self.summaries = [(c.summary_update or "").strip() for c in chunks]
        self.chunk_of = self._locate([c.translated_text for c in chunks])

    @staticmethod
    def blocks_of(db: Session, job: TranslationJob) -> List[Dict[str, str]]:
        return ReadingService.content(db, job)["blocks"]

    def _locate(self, texts: List[str]) -> List[int]:
        """Đoạn thứ i nằm trong phần thứ mấy: dò lần lượt phần đầu mỗi đoạn trong bản dịch nối liền."""
        starts, parts, size = [], [], 0
        for text in texts:
            starts.append(size)
            parts.append(_plain(text))
            size += len(parts[-1])
        whole, cursor, result = "".join(parts), 0, []
        for block in self.blocks:
            head = _plain(block["text"])[:40]
            if len(head) >= 12:  # đoạn quá ngắn ('31', 'Ừ.') dễ khớp nhầm chỗ: coi như nằm ngay sau đoạn trước
                found = whole.find(head, cursor, cursor + 20000)
                if found >= 0:
                    cursor = found
            result.append(max(0, bisect_right(starts, cursor) - 1))
        return result

    def summary_before(self, end: int) -> str:
        """Tóm tắt các phần đã đọc trọn vẹn trước đoạn `end` (phần đang đọc dở bị bỏ ra vì tóm tắt của nó kể cả chỗ chưa đọc)."""
        if end >= len(self.blocks):
            done = len(self.summaries)
        else:
            done = self.chunk_of[end]
        return "\n".join(f"[Phần {i + 1}] {s}" for i, s in enumerate(self.summaries[:done]) if s)

    def first_of_chunk(self, index: int) -> int:
        """Đoạn đầu tiên của phần chứa đoạn `index`."""
        chunk = self.chunk_of[index]
        while index > 0 and self.chunk_of[index - 1] == chunk:
            index -= 1
        return index

    def search(self, query: str, end: int, limit: int) -> List[int]:
        """Các chỗ trong phần đã đọc (trước đoạn `end`) khớp câu hỏi nhất (BM25 theo tiếng và cặp tiếng liền nhau). Trả về đoạn đầu mỗi chỗ."""
        def terms(text: str) -> List[str]:
            words = re.findall(r"\w+", text.lower())
            return words + [f"{a} {b}" for a, b in zip(words, words[1:])]

        passages, start, size = [], 0, 0
        for i in range(end):
            size += len(self.blocks[i]["text"])
            if size >= PASSAGE_CHARS or i == end - 1:
                passages.append((start, i + 1))
                start, size = i + 1, 0
        wanted = set(terms(query))
        counts = []
        for a, b in passages:
            words = terms("\n".join(self.blocks[i]["text"] for i in range(a, b)))
            counts.append((Counter(w for w in words if w in wanted), len(words)))
        if not counts:
            return []
        average = sum(n for _, n in counts) / len(counts) or 1
        seen_in = Counter(w for c, _ in counts for w in c)
        scored = []
        for (a, _), (c, n) in zip(passages, counts):
            score = sum(
                math.log(1 + (len(counts) - seen_in[w] + 0.5) / (seen_in[w] + 0.5)) * k * 2.2 / (k + 1.2 * (0.25 + 0.75 * n / average))
                for w, k in c.items()
            )
            if score > 0:
                scored.append((score, a))
        return sorted(a for _, a in sorted(scored, reverse=True)[:limit])

    def numbered(self, start: int, chars: int, end: int) -> str:
        """Các đoạn từ `start`, mỗi đoạn kèm số thứ tự để agent chỉ lại đúng chỗ."""
        lines, size = [], 0
        for i in range(start, end):
            text = self.blocks[i]["text"].replace("\n", " ")
            lines.append(f"[{i}] {text}")
            size += len(text)
            if size >= chars:
                break
        return "\n".join(lines)
