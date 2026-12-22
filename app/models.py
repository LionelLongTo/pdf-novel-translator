from datetime import datetime
import uuid
from sqlalchemy import Column, String, Integer, Float, Text, Boolean, DateTime, ForeignKey
from sqlalchemy.orm import relationship
from app.database import Base

def generate_uuid():
    return str(uuid.uuid4())

class TranslationJob(Base):
    __tablename__ = "translation_jobs"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    filename = Column(String(255), nullable=False)
    # Tên sách / tác giả do người dùng tự sửa; bỏ trống = tự nhận từ file gốc (xem app/services/book_info.py)
    title = Column(String(255), nullable=True)
    author = Column(String(255), nullable=True)
    _file_path = Column("file_path", String(512), nullable=False)
    _output_pdf_path = Column("output_pdf_path", String(512), nullable=True)
    
    @property
    def file_path(self):
        if self._file_path:
            return self._file_path.replace("\\", "/")
        return self._file_path
        
    @file_path.setter
    def file_path(self, value):
        self._file_path = value
        
    @property
    def output_pdf_path(self):
        if self._output_pdf_path:
            return self._output_pdf_path.replace("\\", "/")
        return self._output_pdf_path
        
    @output_pdf_path.setter
    def output_pdf_path(self, value):
        self._output_pdf_path = value
    
    total_pages = Column(Integer, default=0)
    total_words = Column(Integer, default=0)
    estimated_cost = Column(Float, default=0.0)
    estimated_time = Column(Integer, default=0) # tính bằng giây
    
    status = Column(String(50), default="pending") # pending, scanning, scanned, queued, translating, paused, completed, failed
    queued_at = Column(DateTime, nullable=True)  # thời điểm vào hàng đợi (xếp thứ tự FIFO)
    progress = Column(Float, default=0.0)
    current_page = Column(Integer, default=0)
    
    running_summary = Column(Text, default="")
    tone_style = Column(String(100), default="literary") # literary (văn học), detective (trinh thám), modern (hiện đại), classic (cổ điển), horror (kinh dị), custom
    custom_instructions = Column(Text, default="") # các lưu ý khác từ người dùng
    translator_provider = Column(String(50), default="openrouter") # openrouter, google, alibaba, antigravity, claude
    translator_model = Column(String(100), default="deepseek-v4-pro")
    source_language = Column(String(10), default="en") # ngôn ngữ gốc của sách: en, fr, es, de, it, ru, nl, ja, zh (xem app/services/languages.py)

    
    error_message = Column(Text, nullable=True)
    
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    # Relationships
    chunks = relationship("TranslationChunk", back_populates="job", cascade="all, delete-orphan")
    glossary = relationship("GlossaryItem", back_populates="job", cascade="all, delete-orphan")

class TranslationChunk(Base):
    __tablename__ = "translation_chunks"

    id = Column(Integer, primary_key=True, autoincrement=True)
    job_id = Column(String(36), ForeignKey("translation_jobs.id"), nullable=False)
    
    start_page = Column(Integer, nullable=False) # 1-indexed
    end_page = Column(Integer, nullable=False)
    
    original_text = Column(Text, nullable=True)
    translated_text = Column(Text, nullable=True)
    
    # Tóm tắt bổ sung rút ra được sau chunk này
    summary_update = Column(Text, nullable=True)
    
    status = Column(String(50), default="pending") # pending, translating, completed, failed
    error_message = Column(Text, nullable=True)
    
    translated_at = Column(DateTime, nullable=True)

    # Relationships
    job = relationship("TranslationJob", back_populates="chunks")

class ReadingPosition(Base):
    """Vị trí đang đọc của mỗi cuốn, dùng chung cho máy tính và điện thoại."""
    __tablename__ = "reading_positions"

    job_id = Column(String(36), primary_key=True)
    block_index = Column(Integer, nullable=False)  # đoạn thứ mấy trong nội dung chế độ đọc
    percent = Column(Integer, default=0)
    device = Column(String(10), nullable=False)  # pc, phone
    updated_at = Column(DateTime, default=datetime.utcnow)


class GlossaryItem(Base):
    __tablename__ = "glossary_items"

    id = Column(Integer, primary_key=True, autoincrement=True)
    job_id = Column(String(36), ForeignKey("translation_jobs.id"), nullable=False)
    
    term_en = Column(String(255), nullable=False)
    term_vi = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)
    
    is_auto_suggested = Column(Boolean, default=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    # Relationships
    job = relationship("TranslationJob", back_populates="glossary")
