from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, BackgroundTasks
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session
from pathlib import Path
import os
import uuid
import logging
from typing import Optional, List

from app.database import get_db
from app.config import settings
from app.schemas import JobCreateResponse, JobStatusResponse, JobSettingsUpdate
from app.repositories import JobRepository
from app.services.translation_manager import TranslationManager
from app.services.book_source import SUPPORTED_EXTENSIONS, is_epub
from app.models import TranslationJob

router = APIRouter(prefix="/translate", tags=["translate"])
logger = logging.getLogger(__name__)

@router.get("/", response_model=List[JobStatusResponse])
def list_jobs(db: Session = Depends(get_db)):
    """
    Lấy danh sách tất cả các Job dịch thuật.
    """
    jobs = db.query(TranslationJob).order_by(TranslationJob.created_at.desc()).all()
    result = []
    for job in jobs:
        has_pdf = False
        has_html = False
        if job.output_pdf_path:
            has_pdf = Path(job.output_pdf_path).exists()
            has_html = Path(job.output_pdf_path).with_suffix('.html').exists()
        response = JobStatusResponse.from_orm(job)
        response.has_pdf = has_pdf
        response.has_html = has_html
        response.is_running = TranslationManager.is_job_running(job.id)
        response.display_name = TranslationManager.display_title(job.filename)
        TranslationManager.fill_runtime_fields(db, job, response)
        result.append(response)
    return result


@router.post("/upload", response_model=JobCreateResponse)
async def upload_book(file: UploadFile = File(...), db: Session = Depends(get_db)):
    """
    Upload file PDF hoặc EPUB tiếng Anh, Pháp, Tây Ban Nha, Đức, Ý, Nga, Hà Lan, Nhật hoặc Trung (tự nhận diện ngôn ngữ).
    Hệ thống phân tích đếm số trang/từ, ước lượng chi phí/thời gian và khởi tạo Job ở trạng thái 'pending'.
    """
    if not file.filename.lower().endswith(SUPPORTED_EXTENSIONS):
        raise HTTPException(status_code=400, detail="Chỉ hỗ trợ tải lên tệp tin định dạng PDF hoặc EPUB.")
        
    job_id = str(uuid.uuid4())
    file_ext = Path(file.filename).suffix
    saved_filename = f"{job_id}{file_ext}"
    saved_path = settings.UPLOAD_DIR / saved_filename
    
    with open(saved_path, "wb") as buffer:
        content = await file.read()
        buffer.write(content)
        
    try:
        # Gọi TranslationManager để thiết lập Job & Chunks
        job = TranslationManager.create_job_from_upload(db, file.filename, str(saved_path))
        
        return JobCreateResponse(
            job_id=job.id,
            filename=job.filename,
            total_pages=job.total_pages,
            total_words=job.total_words,
            estimated_cost=job.estimated_cost,
            estimated_time=job.estimated_time,
            status=job.status,
            source_language=job.source_language
        )
    except Exception as e:
        if saved_path.exists():
            os.remove(saved_path)
        if isinstance(e, ValueError):  # file hỏng, có DRM hoặc không có chữ
            raise HTTPException(status_code=400, detail=str(e))
        logger.error(f"Lỗi khi upload và khởi tạo Job: {e}")
        raise HTTPException(status_code=500, detail=f"Không thể khởi tạo Job dịch: {str(e)}")


@router.post("/{job_id}/start", response_model=JobStatusResponse)
def start_translation(
    job_id: str,
    settings_update: Optional[JobSettingsUpdate] = None,
    background_tasks: BackgroundTasks = BackgroundTasks(),
    db: Session = Depends(get_db)
):
    """
    Bắt đầu dịch hoặc tiếp tục dịch (Resume).
    """
    try:
        job = TranslationManager.start_translation_job(db, job_id, settings_update, background_tasks)
        
        has_pdf = False
        has_html = False
        if job.output_pdf_path:
            has_pdf = Path(job.output_pdf_path).exists()
            has_html = Path(job.output_pdf_path).with_suffix('.html').exists()
            
        response = JobStatusResponse.from_orm(job)
        response.has_pdf = has_pdf
        response.has_html = has_html
        response.is_running = TranslationManager.is_job_running(job.id)
        response.display_name = TranslationManager.display_title(job.filename)
        TranslationManager.fill_runtime_fields(db, job, response)
        return response
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Lỗi khởi động tiến trình dịch: {e}")
        raise HTTPException(status_code=500, detail=f"Lỗi hệ thống: {str(e)}")


@router.post("/{job_id}/settings", response_model=JobStatusResponse)
def update_job_settings(
    job_id: str,
    settings_update: JobSettingsUpdate,
    db: Session = Depends(get_db)
):
    """
    Cập nhật cấu hình văn phong, xưng hô, cổng dịch và danh sách từ vựng (glossary) của Job mà không chạy dịch.
    """
    job = JobRepository.get_by_id(db, job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Không tìm thấy Job dịch thuật.")
        
    if settings_update.tone_style:
        job.tone_style = settings_update.tone_style
    if settings_update.custom_instructions is not None:
        job.custom_instructions = settings_update.custom_instructions
    if settings_update.translator_provider:
        job.translator_provider = settings_update.translator_provider
    if settings_update.translator_model:
        job.translator_model = settings_update.translator_model
    if settings_update.source_language:
        job.source_language = settings_update.source_language
        
    # Cập nhật bảng từ vựng tùy chỉnh (nếu được truyền lên)
    if settings_update.glossary is not None:
        from app.repositories.glossary_repository import GlossaryRepository
        from app.models import GlossaryItem
        # Xóa glossary cũ của Job
        GlossaryRepository.clear_by_job(db, job_id, is_auto_suggested_only=False)
        
        # Thêm danh sách glossary mới
        db_items = []
        for item in settings_update.glossary:
            db_item = GlossaryItem(
                term_en=item.term_en.strip(),
                term_vi=item.term_vi.strip(),
                description=item.description,
                is_auto_suggested=False
            )
            db_items.append(db_item)
        GlossaryRepository.bulk_create(db, job_id, db_items, commit=False)
        
    db.commit()
    db.refresh(job)
    
    has_pdf = False
    has_html = False
    if job.output_pdf_path:
        has_pdf = Path(job.output_pdf_path).exists()
        has_html = Path(job.output_pdf_path).with_suffix('.html').exists()
        
    response = JobStatusResponse.from_orm(job)
    response.has_pdf = has_pdf
    response.has_html = has_html
    response.is_running = TranslationManager.is_job_running(job.id)
    response.display_name = TranslationManager.display_title(job.filename)
    TranslationManager.fill_runtime_fields(db, job, response)
    return response


@router.post("/{job_id}/pause", response_model=JobStatusResponse)
def pause_translation(job_id: str, db: Session = Depends(get_db)):
    """
    Tạm dừng tiến trình dịch đang chạy.
    """
    try:
        job = TranslationManager.pause_translation_job(db, job_id)
        
        has_pdf = False
        has_html = False
        if job.output_pdf_path:
            has_pdf = Path(job.output_pdf_path).exists()
            has_html = Path(job.output_pdf_path).with_suffix('.html').exists()
            
        response = JobStatusResponse.from_orm(job)
        response.has_pdf = has_pdf
        response.has_html = has_html
        response.is_running = TranslationManager.is_job_running(job.id)
        response.display_name = TranslationManager.display_title(job.filename)
        TranslationManager.fill_runtime_fields(db, job, response)
        return response
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/{job_id}", response_model=JobStatusResponse)
def get_job_status(job_id: str, db: Session = Depends(get_db)):
    """
    Lấy thông tin tiến độ và trạng thái hiện tại của Job.
    """
    job = JobRepository.get_by_id(db, job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Không tìm thấy Job.")
        
    has_pdf = False
    has_html = False
    if job.output_pdf_path:
        has_pdf = Path(job.output_pdf_path).exists()
        has_html = Path(job.output_pdf_path).with_suffix('.html').exists()
        
    response = JobStatusResponse.from_orm(job)
    response.has_pdf = has_pdf
    response.has_html = has_html
    response.is_running = TranslationManager.is_job_running(job.id)
    response.display_name = TranslationManager.display_title(job.filename)
    TranslationManager.fill_runtime_fields(db, job, response)
    return response


@router.get("/{job_id}/chunks")
def get_job_chunks(job_id: str, db: Session = Depends(get_db)):
    """
    Lấy danh sách các chunk bản dịch để hiển thị bản dịch song ngữ song song.
    """
    from app.models import TranslationChunk
    chunks = db.query(TranslationChunk).filter(TranslationChunk.job_id == job_id).order_by(TranslationChunk.start_page.asc()).all()
    return [
        {
            "id": chunk.id,
            "start_page": chunk.start_page,
            "end_page": chunk.end_page,
            "original_text": chunk.original_text,
            "translated_text": chunk.translated_text,
            "status": chunk.status,
            "error_message": chunk.error_message
        }
        for chunk in chunks
    ]



@router.get("/{job_id}/download/pdf")
def download_pdf(job_id: str, force: bool = False, db: Session = Depends(get_db)):
    """
    Tải file PDF kết quả sau khi dịch hoàn tất.
    Tự động biên dịch lại nếu file PDF vật lý chưa tồn tại (ví dụ do lỗi thư viện ở lần chạy trước) hoặc truyền force=True.
    """
    job = JobRepository.get_by_id(db, job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Không tìm thấy Job.")
        
    # Kiểm tra sự tồn tại của file PDF và đảm bảo dung lượng file lớn hơn 0 bytes (không bị lỗi 0kb)
    pdf_path_obj = Path(job.output_pdf_path) if job.output_pdf_path else None
    pdf_exists = pdf_path_obj and pdf_path_obj.exists() and pdf_path_obj.stat().st_size > 0
    
    # Cơ chế tự động hồi phục: Nếu dịch xong 100% nhưng file PDF bị thiếu, rỗng (0kb), hoặc nhận cờ force=True
    if (force or not pdf_exists or (pdf_path_obj and pdf_path_obj.exists() and pdf_path_obj.stat().st_size == 0)) and (job.status == "completed" or (job.progress or 0) >= 100):
        logger.info(f"Phát hiện file PDF bị thiếu, lỗi 0kb hoặc yêu cầu biên dịch lại (force={force}) cho Job {job_id}. Đang tiến hành biên dịch tự động lại...")
        try:
            # Xóa file cũ nếu có để tránh xung đột ghi đè
            if pdf_path_obj and pdf_path_obj.exists():
                try:
                    os.remove(pdf_path_obj)
                except:
                    pass
            # Biên dịch lại (sử dụng xhtml2pdf mới được cải đặt)
            TranslationManager.compile_final_document(db, job)
            db.commit()
            
            # Cập nhật lại trạng thái file
            pdf_path_obj = Path(job.output_pdf_path) if job.output_pdf_path else None
            pdf_exists = pdf_path_obj and pdf_path_obj.exists() and pdf_path_obj.stat().st_size > 0
        except Exception as e:
            logger.error(f"Lỗi tự động biên dịch lại PDF: {e}")
            
    if not pdf_exists:
        raise HTTPException(
            status_code=400, 
            detail="File PDF bản dịch chưa sẵn sàng hoặc gặp lỗi trong quá trình biên dịch."
        )
        
    return FileResponse(
        path=job.output_pdf_path,
        media_type="application/pdf",
        filename=f"dich_{Path(job.filename).stem}.pdf"
    )


@router.get("/{job_id}/download/epub")
def download_epub(job_id: str, db: Session = Depends(get_db)):
    """
    Tải bản dịch dạng EPUB (cho máy đọc sách, điện thoại). Dùng được cho cả sách gốc PDF lẫn EPUB.
    """
    job = JobRepository.get_by_id(db, job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Không tìm thấy Job.")
    if job.status != "completed" and (job.progress or 0) < 100:
        raise HTTPException(status_code=400, detail="Sách chưa dịch xong nên chưa xuất được EPUB.")
    try:
        path = TranslationManager.export_epub(db, job)
    except Exception as e:
        logger.error(f"Lỗi khi xuất EPUB cho Job {job_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Không xuất được EPUB: {e}")
    return FileResponse(
        path=str(path),
        media_type="application/epub+zip",
        filename=f"dich_{Path(job.filename).stem}.epub"
    )


@router.get("/{job_id}/download/html")
def download_html(job_id: str, db: Session = Depends(get_db)):
    """
    Tải file HTML kết quả dịch làm phương án dự phòng.
    """
    job = JobRepository.get_by_id(db, job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Không tìm thấy Job.")
        
    html_path = None
    if job.output_pdf_path:
        html_path = Path(job.output_pdf_path).with_suffix('.html')
    else:
        html_path = settings.OUTPUT_DIR / f"translated_{job.id}.html"
        
    if not html_path.exists():
        raise HTTPException(status_code=400, detail="File HTML bản dịch chưa được tạo.")
        
    return FileResponse(
        path=str(html_path),
        media_type="text/html",
        filename=f"dich_{Path(job.filename).stem}.html"
    )


@router.get("/{job_id}/reader")
def get_reader_content(job_id: str, db: Session = Depends(get_db)):
    """
    Nội dung cho chế độ đọc truyện: chỉ bản tiếng Việt, đã dựng thành đoạn văn / tiêu đề chương
    (cùng logic với PDF: bỏ watermark, nối câu vắt trang, nhận tiêu đề chương). Dùng được cả khi đang dịch dở.
    """
    from app.models import TranslationChunk
    from app.services.html_generator_service import HTMLGeneratorService
    job = JobRepository.get_by_id(db, job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Không tìm thấy Job.")
    chunks = db.query(TranslationChunk).filter(TranslationChunk.job_id == job_id).order_by(TranslationChunk.start_page.asc()).all()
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


@router.delete("/{job_id}")
def delete_job(job_id: str, db: Session = Depends(get_db)):
    """
    Xóa hẳn một cuốn sách cùng bản dịch, glossary và các file liên quan. Không xóa được khi đang dịch.
    """
    try:
        TranslationManager.delete_job(db, job_id)
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))
    return {"deleted": job_id}


@router.post("/{job_id}/reset", response_model=JobStatusResponse)
def reset_job_translation(
    job_id: str,
    start_page: Optional[int] = None,
    end_page: Optional[int] = None,
    db: Session = Depends(get_db)
):
    """
    Reset trạng thái của Job và các Chunk để dịch lại.
    - Nếu truyền start_page và end_page: Chỉ reset các chunk chứa các trang nằm trong khoảng đó.
    - Nếu không truyền: Reset toàn bộ các chunk của Job.
    Sau khi reset, bạn có thể thay đổi glossary/xưng hô mới rồi gọi API start để dịch lại.
    """
    job = JobRepository.get_by_id(db, job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Không tìm thấy Job.")
        
    from app.models import TranslationChunk
    query = db.query(TranslationChunk).filter(TranslationChunk.job_id == job_id)
    
    if start_page is not None and end_page is not None:
        # Reset các chunk giao nhau hoặc nằm trong khoảng trang yêu cầu
        # Chúc mừng: bất kỳ chunk nào có start_page nằm trong [start_page, end_page] hoặc end_page nằm trong [start_page, end_page]
        query = query.filter(
            (TranslationChunk.start_page >= start_page) & (TranslationChunk.start_page <= end_page) |
            (TranslationChunk.end_page >= start_page) & (TranslationChunk.end_page <= end_page)
        )
        
    # Reset status và bản dịch của các chunk được chọn
    query.update({
        "status": "pending",
        "translated_text": None,
        "summary_update": None,
        "error_message": None,
        "translated_at": None
    }, synchronize_session=False)
    
    # Tính toán lại tiến độ Job dựa trên số lượng chunk hoàn thành còn lại
    completed_chunks = db.query(TranslationChunk).filter(
        TranslationChunk.job_id == job_id,
        TranslationChunk.status == "completed"
    ).count()
    total_chunks = db.query(TranslationChunk).filter(TranslationChunk.job_id == job_id).count()
    
    progress = round((completed_chunks / total_chunks) * 100, 2) if total_chunks > 0 else 0.0
    
    job.status = "paused"
    job.progress = progress
    job.error_message = None
    db.commit()
    db.refresh(job)
    
    has_pdf = False
    has_html = False
    if job.output_pdf_path:
        has_pdf = Path(job.output_pdf_path).exists()
        has_html = Path(job.output_pdf_path).with_suffix('.html').exists()
        
    response = JobStatusResponse.from_orm(job)
    response.has_pdf = has_pdf
    response.has_html = has_html
    response.is_running = TranslationManager.is_job_running(job.id)
    response.display_name = TranslationManager.display_title(job.filename)
    TranslationManager.fill_runtime_fields(db, job, response)
    return response
