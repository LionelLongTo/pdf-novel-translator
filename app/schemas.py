from pydantic import BaseModel, Field
from typing import List, Optional, Any
from datetime import datetime

from app.services.languages import LANGUAGE_PATTERN

class GlossaryItemBase(BaseModel):
    term_en: str = Field(..., description="Từ/tên riêng trong ngôn ngữ gốc của sách")
    term_vi: str = Field(..., description="Bản dịch tiếng Việt đề xuất")
    description: Optional[str] = Field(None, description="Mô tả hoặc lưu ý xưng hô")

class GlossaryItemCreate(GlossaryItemBase):
    pass

class GlossaryItemResponse(GlossaryItemBase):
    id: int
    job_id: str
    is_auto_suggested: bool
    
    class Config:
        from_attributes = True

class JobSettingsUpdate(BaseModel):
    tone_style: Optional[str] = Field("literary", description="Văn phong dịch: literary, detective, modern, classic, horror")
    custom_instructions: Optional[str] = Field("", description="Hướng dẫn xưng hô bổ sung từ người dùng")
    translator_provider: Optional[str] = Field("openrouter", description="Nhà cung cấp dịch: openrouter, google, alibaba, antigravity, claude")
    translator_model: Optional[str] = Field("deepseek-v4-pro", description="Model dịch thuật")
    source_language: Optional[str] = Field(None, pattern=LANGUAGE_PATTERN, description="Ngôn ngữ gốc của sách: en, fr, es, de, it, ru, nl, ja, zh (bỏ trống = giữ nguyên)")
    glossary: Optional[List[GlossaryItemBase]] = Field(None, description="Danh sách từ vựng tùy chỉnh")

class JobCreateResponse(BaseModel):
    job_id: str
    filename: str
    total_pages: int
    total_words: int
    estimated_cost: float
    estimated_time: int
    status: str
    source_language: str = "en"  # ngôn ngữ nhận diện được

class ReadingPositionUpdate(BaseModel):
    index: int = Field(..., ge=0, le=1_000_000, description="Đoạn đang đọc (thứ tự trong nội dung chế độ đọc)")
    percent: int = Field(0, ge=0, le=100)

class BookDetailsUpdate(BaseModel):
    title: str = Field("", max_length=255, description="Tên sách hiển thị (bỏ trống = tự nhận từ file gốc)")
    author: str = Field("", max_length=255, description="Tác giả (bỏ trống = tự nhận từ file gốc)")

class SpineColors(BaseModel):
    bg: str
    fg: str
    accent: str

class JobStatusResponse(BaseModel):
    id: str
    filename: str
    status: str
    progress: float
    current_page: int
    total_pages: int
    total_words: int
    estimated_cost: float
    estimated_time: int
    tone_style: str
    custom_instructions: str
    translator_provider: str
    translator_model: str
    source_language: Optional[str] = "en"
    running_summary: str
    error_message: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    has_pdf: bool = False
    has_html: bool = False
    # True khi vòng lặp dịch đang chạy thật (status 'translating' mà False = bị gián đoạn)
    is_running: bool = False
    display_name: str = ""
    author: Optional[str] = ""
    cover_ratio: Optional[float] = None  # rộng / cao của ảnh bìa; None = sách không có bìa
    spine: Optional[SpineColors] = None  # màu gáy sách trên kệ; None = đang chuẩn bị
    read_percent: Optional[int] = None  # đã đọc tới đâu; None = chưa đọc
    last_read_at: Optional[datetime] = None
    queue_position: Optional[int] = None  # vị trí trong hàng đợi (1 = sắp chạy)
    eta_seconds: Optional[int] = None  # thời gian dịch còn lại ước tính theo tốc độ thực tế
    sec_per_page: Optional[float] = None  # tốc độ dùng để ước tính (giây/trang)

    class Config:
        from_attributes = True

class AutoGlossaryResponse(BaseModel):
    job_id: str
    suggestions: List[GlossaryItemBase]
