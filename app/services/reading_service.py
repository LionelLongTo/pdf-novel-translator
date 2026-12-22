"""Đọc truyện: nội dung đã dựng thành đoạn văn và vị trí đang đọc (dùng chung cho máy tính và điện thoại)."""
from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models import ReadingPosition, TranslationChunk, TranslationJob
from app.services.book_source import is_epub
from app.services.html_generator_service import HTMLGeneratorService
from app.services.translation_manager import TranslationManager


class ReadingService:
    @staticmethod
    def is_finished(job: TranslationJob) -> bool:
        return job.status == "completed" or (job.progress or 0) >= 100

    @staticmethod
    def content(db: Session, job: TranslationJob) -> Dict[str, Any]:
        """
        Chỉ bản tiếng Việt, đã dựng thành đoạn văn / tiêu đề chương (cùng logic với PDF: bỏ watermark,
        nối câu vắt trang, nhận tiêu đề chương). Dùng được cả khi đang dịch dở.
        """
        chunks = db.query(TranslationChunk).filter(TranslationChunk.job_id == job.id).order_by(TranslationChunk.start_page.asc()).all()
        done = [c for c in chunks if c.status == "completed" and c.translated_text]
        blocks = HTMLGeneratorService.build_blocks(
            "\n\n".join(c.translated_text for c in done), structured=is_epub(job.file_path)
        )
        return {
            "job_id": job.id,
            "title": TranslationManager.display_title(job.filename),
            "translated_chunks": len(done),
            "total_chunks": len(chunks),
            "blocks": [{"type": kind, "text": value} for kind, value, _ in blocks if kind != "img"],
        }

    @classmethod
    def list_books(cls, db: Session) -> List[Dict[str, Any]]:
        """Các cuốn đã dịch được ít nhất một phần; cuốn đọc gần đây nhất đứng đầu."""
        readable = {
            job_id for (job_id,) in db.query(TranslationChunk.job_id)
            .filter(TranslationChunk.status == "completed").group_by(TranslationChunk.job_id)
        }
        positions = {p.job_id: p for p in db.query(ReadingPosition)}
        jobs = [j for j in db.query(TranslationJob).order_by(TranslationJob.created_at.desc()) if j.id in readable]
        jobs.sort(key=lambda j: positions[j.id].updated_at if j.id in positions else datetime.min, reverse=True)
        return [{
            "id": j.id,
            "title": TranslationManager.display_title(j.filename),
            "finished": cls.is_finished(j),
            "translated_percent": round(j.progress or 0),
            "read_percent": positions[j.id].percent if j.id in positions else None,
        } for j in jobs]

    @staticmethod
    def _to_dict(p: ReadingPosition) -> Dict[str, Any]:
        return {"index": p.block_index, "percent": p.percent, "device": p.device, "updated_at": p.updated_at.isoformat()}

    @classmethod
    def get_position(cls, db: Session, job_id: str) -> Optional[Dict[str, Any]]:
        p = db.get(ReadingPosition, job_id)
        return cls._to_dict(p) if p else None

    @classmethod
    def save_position(cls, db: Session, job_id: str, index: int, percent: int, device: str) -> Dict[str, Any]:
        p = db.merge(ReadingPosition(
            job_id=job_id, block_index=index, percent=percent, device=device, updated_at=datetime.utcnow()
        ))
        db.commit()
        return cls._to_dict(p)
