from sqlalchemy.orm import Session
from fastapi import BackgroundTasks
from datetime import datetime
from pathlib import Path
from typing import Optional
import logging
import os
import re
import threading
import time

from app.config import settings
from app.models import TranslationJob, TranslationChunk, GlossaryItem, ReadingPosition
from app.repositories import JobRepository, ChunkRepository, GlossaryRepository
from app.services.book_source import source_service, is_epub
from app.services.translator_service import TranslatorService, NonRetryableTranslationError
from app.services.html_generator_service import HTMLGeneratorService
from app.services.epub_generator_service import EpubGeneratorService
from app.database import SessionLocal
from app.services import runtime_settings
from app.services.languages import detect_language

logger = logging.getLogger(__name__)

class TranslationManager:
    # Các job đang có vòng lặp dịch chạy thật trong tiến trình này (trạng thái 'translating' trong DB có thể là
    # trạng thái cũ còn sót lại sau khi server khởi động lại)
    _active_jobs: set = set()
    _active_lock = threading.Lock()
    # Khóa cho việc xếp hàng / lấy job từ hàng đợi (tránh chạy quá số cuốn cho phép)
    _queue_lock = threading.RLock()
    # Mỗi lúc chỉ dựng một file PDF
    _pdf_lock = threading.Lock()
    # Tốc độ đo được của từng job trong lần chạy hiện tại: {job_id: {"sec_per_page": x, "samples": n}}
    _job_speed: dict = {}

    @classmethod
    def running_count(cls) -> int:
        with cls._active_lock:
            return len(cls._active_jobs)

    @classmethod
    def _spawn_loop(cls, job_id: str) -> None:
        """Chạy vòng dịch của job trên một luồng riêng; job phải được đăng ký vào _active_jobs trước."""
        threading.Thread(
            target=cls.execute_translation_loop, args=(job_id, True),
            daemon=True, name=f"translate-{job_id[:8]}"
        ).start()

    @classmethod
    def dispatch_queue(cls) -> None:
        """Lấy các job đang chờ trong hàng đợi (cũ nhất trước) và cho chạy khi còn chỗ."""
        with cls._queue_lock:
            db = SessionLocal()
            try:
                while cls.running_count() < runtime_settings.get_max_concurrent():
                    job = db.query(TranslationJob).filter(TranslationJob.status == "queued") \
                        .order_by(TranslationJob.queued_at.asc(), TranslationJob.created_at.asc()).first()
                    if not job:
                        break
                    job.status = "translating"
                    job.queued_at = None
                    job.error_message = ""
                    db.query(TranslationChunk).filter(
                        TranslationChunk.job_id == job.id, TranslationChunk.status == "translating"
                    ).update({"status": "pending"})
                    db.commit()
                    with cls._active_lock:
                        cls._active_jobs.add(job.id)
                    logger.info(f"Hàng đợi: bắt đầu dịch Job {job.id} ({job.filename}).")
                    cls._spawn_loop(job.id)
            except Exception as e:
                logger.error(f"Lỗi khi lấy job từ hàng đợi: {e}", exc_info=True)
            finally:
                db.close()

    @classmethod
    def queue_position(cls, db: Session, job: TranslationJob):
        if job.status != "queued":
            return None
        if not job.queued_at:
            return 1
        ahead = db.query(TranslationJob).filter(
            TranslationJob.status == "queued",
            TranslationJob.queued_at < job.queued_at
        ).count()
        return ahead + 1

    @classmethod
    def estimate_seconds(cls, db: Session, job: TranslationJob):
        """
        Ước tính thời gian dịch còn lại (giây) theo tốc độ thực tế: ưu tiên tốc độ đo được của chính job
        trong lần chạy này, nếu chưa có thì dùng tốc độ trung bình đã đo của provider/model đó.
        Trả về (eta_seconds, sec_per_page) hoặc (None, None) khi chưa có dữ liệu.
        """
        if job.status not in ("translating", "queued", "paused", "pending", "scanned") or (job.progress or 0) >= 100:
            return None, None
        speed = (cls._job_speed.get(job.id) or {}).get("sec_per_page") \
            or runtime_settings.get_speed(runtime_settings.speed_key(job.translator_provider, job.translator_model))
        if not speed:
            return None, None
        remaining_pages = 0
        for start, end in db.query(TranslationChunk.start_page, TranslationChunk.end_page).filter(
            TranslationChunk.job_id == job.id, TranslationChunk.status != "completed"
        ).all():
            remaining_pages += end - start + 1
        return int(remaining_pages * speed), round(speed, 1)

    @classmethod
    def fill_runtime_fields(cls, db: Session, job: TranslationJob, response) -> None:
        response.queue_position = cls.queue_position(db, job)
        response.eta_seconds, response.sec_per_page = cls.estimate_seconds(db, job)

    @classmethod
    def is_job_running(cls, job_id: str) -> bool:
        with cls._active_lock:
            return job_id in cls._active_jobs

    @staticmethod
    def display_title(filename: str) -> str:
        """Tên sách để hiển thị: bỏ đuôi file và tiền tố watermark kiểu '_OceanofPDF.com_'."""
        stem = Path(filename or "").stem
        stem = re.sub(r"(?i)_*oceanofpdf\.com_*", " ", stem)
        return re.sub(r"[\s_]+", " ", stem.replace("-", " ")).strip() or (filename or "")

    @staticmethod
    def create_job_from_upload(db: Session, filename: str, file_path: str) -> TranslationJob:
        """
        Tạo mới một Job dịch thuật từ tệp tin PDF hoặc EPUB tải lên.
        """
        # Phân tích sách lấy thông tin số trang, số từ, dự chi chi phí/thời gian
        source = source_service(file_path)
        info = source.get_book_info(file_path)
        
        # Khởi tạo bản ghi Job qua Repository
        job = TranslationJob(
            filename=filename,
            file_path=file_path,
            total_pages=info["total_pages"],
            total_words=info["total_words"],
            estimated_cost=info["estimated_cost"],
            estimated_time=info["estimated_time"],
            status="pending",
            progress=0.0
        )
        JobRepository.create(db, job)
        
        # Trích xuất toàn bộ hình ảnh minh họa từ PDF gốc
        try:
            img_count = source.extract_images(file_path, job.id)
            logger.info(f"Đã trích xuất {img_count} ảnh minh họa từ sách gốc cho Job {job.id}")
        except Exception as e:
            logger.error(f"Lỗi khi trích xuất hình ảnh minh họa từ sách gốc: {e}")
        
        # Phân chia và tạo sẵn các Chunks dịch (mặc định mỗi chunk 8 trang)
        chunks = source.generate_chunks(file_path, chunk_size=8)
        full_text = []
        for c in chunks:
            # Trích xuất văn bản gốc trước để lưu vào original_text (tránh lỗi NotNull và tối ưu tiến độ)
            source_text = source.extract_text_range(file_path, c["start_page"], c["end_page"])
            chunk = TranslationChunk(
                job_id=job.id,
                start_page=c["start_page"],
                end_page=c["end_page"],
                original_text=source_text,
                status="pending"
            )
            ChunkRepository.create(db, chunk)
            full_text.append(source_text)

        # Tự nhận diện ngôn ngữ nguồn từ toàn bộ văn bản (người dùng đổi lại được trước khi dịch)
        job.source_language = detect_language("\n".join(full_text))
        JobRepository.update(db, job)
        logger.info(f"Ngôn ngữ nguồn nhận diện được cho Job {job.id}: {job.source_language}")

        return job

    @classmethod
    def start_translation_job(
        cls,
        db: Session,
        job_id: str,
        settings_update,
        background_tasks: BackgroundTasks
    ) -> TranslationJob:
        """
        Thiết lập cấu hình văn phong/xưng hô và kích hoạt tiến trình dịch nền.
        """
        job = JobRepository.get_by_id(db, job_id)
        if not job:
            raise ValueError("Không tìm thấy Job dịch thuật.")
            
        # Kiểm tra xem thực tế tất cả các chunk đã dịch xong chưa (đề phòng lỗi kẹt trạng thái làm Job bị đánh dấu completed ảo)
        from app.models import TranslationChunk
        total_chunks = db.query(TranslationChunk).filter(TranslationChunk.job_id == job_id).count()
        completed_chunks = db.query(TranslationChunk).filter(
            TranslationChunk.job_id == job_id,
            TranslationChunk.status == "completed"
        ).count()
        
        # Chỉ chặn khởi chạy khi tất cả các chunk thực sự đã được hoàn thành
        if total_chunks > 0 and total_chunks == completed_chunks:
            if job.status != "completed":
                job.status = "completed"
                job.progress = 100.0
                db.commit()
            raise ValueError("Tài liệu đã được dịch hoàn thành.")
            
        # Áp dụng các thay đổi thiết lập nếu có
        if settings_update:
            if settings_update.tone_style:
                job.tone_style = settings_update.tone_style
            if settings_update.custom_instructions:
                job.custom_instructions = settings_update.custom_instructions
            if settings_update.translator_provider:
                job.translator_provider = settings_update.translator_provider
            if settings_update.translator_model:
                job.translator_model = settings_update.translator_model
            if settings_update.source_language:
                job.source_language = settings_update.source_language

                
            # Cập nhật bảng từ vựng tùy chỉnh (nếu được truyền lên)
            if settings_update.glossary is not None:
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
                
        # Chuyển trạng thái các chunk bị kẹt ở 'translating' về 'pending' để dịch lại khi resume
        # (bỏ qua nếu vòng lặp đang chạy: chunk đó đang được dịch thật)
        from app.models import TranslationChunk
        if not cls.is_job_running(job_id):
            db.query(TranslationChunk).filter(
                TranslationChunk.job_id == job_id,
                TranslationChunk.status == "translating"
            ).update({"status": "pending"})

        with cls._queue_lock:
            if cls.is_job_running(job_id):
                # Đang dịch: chỉ cập nhật cấu hình, không mở thêm vòng lặp
                JobRepository.update_status(db, job_id, status="translating", error_message="")
                db.commit()
                logger.info(f"Job {job_id} đang được dịch, chỉ cập nhật cấu hình, không mở thêm vòng lặp.")
            elif cls.running_count() >= runtime_settings.get_max_concurrent():
                # Đủ số cuốn chạy cùng lúc: xếp vào hàng đợi
                job.status = "queued"
                job.queued_at = job.queued_at or datetime.utcnow()
                job.error_message = ""
                db.commit()
                logger.info(f"Job {job_id} vào hàng đợi (đang chạy {cls.running_count()} cuốn).")
            else:
                job.status = "translating"
                job.queued_at = None
                job.error_message = ""
                db.commit()
                with cls._active_lock:
                    cls._active_jobs.add(job_id)
                cls._spawn_loop(job_id)
        db.refresh(job)
        return job

    @classmethod
    def delete_job(cls, db: Session, job_id: str) -> None:
        """
        Xóa hẳn một cuốn sách: bản ghi job, các chunk, glossary, file gốc đã tải lên,
        file PDF/EPUB/HTML bản dịch và ảnh minh họa đã trích xuất. Không xóa được khi đang dịch.
        """
        job = JobRepository.get_by_id(db, job_id)
        if not job:
            raise LookupError("Không tìm thấy Job dịch thuật.")
        if cls.is_job_running(job_id):
            raise RuntimeError("Cuốn sách đang được dịch. Hãy tạm dừng trước khi xóa.")

        files = []
        if job.file_path:
            files.append(Path(job.file_path))
        if job.output_pdf_path:
            files += [Path(job.output_pdf_path), Path(job.output_pdf_path).with_suffix(".html")]
        files.append(cls.epub_output_path(job_id))
        image_dir = Path(__file__).resolve().parent.parent / "resources" / "images" / job_id
        filename = job.filename

        db.query(ReadingPosition).filter(ReadingPosition.job_id == job_id).delete()
        db.delete(job)  # cascade xóa chunks + glossary
        db.commit()

        import shutil
        for f in files:
            try:
                if f.exists():
                    f.unlink()
            except OSError as e:
                logger.warning(f"Không xóa được file {f}: {e}")
        if image_dir.exists():
            shutil.rmtree(image_dir, ignore_errors=True)
        logger.info(f"Đã xóa Job {job_id} ({filename}).")

    @staticmethod
    def pause_translation_job(db: Session, job_id: str) -> TranslationJob:
        """
        Tạm dừng tiến trình dịch.
        """
        job = JobRepository.get_by_id(db, job_id)
        if not job:
            raise ValueError("Không tìm thấy Job dịch thuật.")
            
        if job.status in ("translating", "queued"):
            job.queued_at = None
            JobRepository.update_status(db, job_id, status="paused")
            
        return job

    @classmethod
    def execute_translation_loop(cls, job_id: str, preregistered: bool = False):
        if not preregistered:
            with cls._active_lock:
                if job_id in cls._active_jobs:
                    logger.info(f"Job {job_id} đã có vòng lặp dịch đang chạy, bỏ qua lần gọi trùng.")
                    return
                cls._active_jobs.add(job_id)
        try:
            cls._run_translation_loop(job_id)
        except Exception as e:
            logger.error(f"Vòng dịch của Job {job_id} dừng do lỗi: {e}", exc_info=True)
        finally:
            with cls._active_lock:
                cls._active_jobs.discard(job_id)
            cls._job_speed.pop(job_id, None)
            # Còn chỗ trống: cho cuốn tiếp theo trong hàng đợi chạy
            cls.dispatch_queue()

    @classmethod
    def _run_translation_loop(cls, job_id: str):
        """
        Vòng lặp dịch nền cuốn chiếu.
        Mở và đóng DB session độc lập cho từng chunk để tránh giữ kết nối nhàn rỗi (idle timeout) khi gọi API LLM.
        """
        translator = TranslatorService()
        
        # 1. Lấy cấu hình glossary và giải phóng các chunk bị kẹt (đóng DB ngay sau đó)
        db: Session = SessionLocal()
        try:
            job = JobRepository.get_by_id(db, job_id)
            if not job or job.status != "translating":
                logger.info(f"Không thể chạy dịch Job {job_id} do trạng thái không phải translating.")
                return
            
            # Giải phóng tất cả các chunk bị kẹt ở trạng thái translating về pending để dịch lại
            from app.models import TranslationChunk
            db.query(TranslationChunk).filter(
                TranslationChunk.job_id == job_id,
                TranslationChunk.status == "translating"
            ).update({"status": "pending"})
            db.commit()
            
            glossary_items = GlossaryRepository.get_by_job(db, job_id)
            glossary_list = [
                {"term_en": g.term_en, "term_vi": g.term_vi, "description": g.description}
                for g in glossary_items
            ]
        finally:
            db.close()
            
        while True:
            # 2. Mở DB session mới để kiểm tra trạng thái và tìm chunk cần dịch tiếp theo
            db = SessionLocal()
            try:
                job = JobRepository.get_by_id(db, job_id)
                if not job or job.status == "paused" or job.status == "failed":
                    logger.info(f"Dừng vòng lặp dịch Job {job_id} do trạng thái: {job.status if job else 'None'}")
                    break
                    
                chunk = ChunkRepository.get_next_pending_chunk(db, job_id)
                if not chunk:
                    # Đã dịch xong hết toàn bộ các chunk
                    logger.info(f"Hoàn thành dịch tất cả các chunk cho Job {job_id}. Đang xuất PDF...")
                    cls.compile_final_document(db, job)
                    db.commit()
                    break
                
                # Lưu các thông tin cần thiết vào biến cục bộ
                chunk_id = chunk.id
                start_page = chunk.start_page
                end_page = chunk.end_page
                file_path = job.file_path
                running_summary = job.running_summary
                tone_style = job.tone_style
                custom_instructions = job.custom_instructions
                translator_provider = job.translator_provider or "openrouter"
                translator_model = getattr(job, 'translator_model', 'deepseek-v4-pro') or 'deepseek-v4-pro'
                source_language = job.source_language

                
                # Đảm bảo có văn bản gốc
                en_text = chunk.original_text or ""
                if not en_text:
                    en_text = source_service(file_path).extract_text_range(file_path, start_page, end_page)
                    chunk.original_text = en_text
                
                # Cập nhật trạng thái chunk và job trước khi giải phóng kết nối DB
                ChunkRepository.update_status(db, chunk_id, status="translating")
                JobRepository.update_status(db, job_id, status="translating", current_page=start_page)
                db.commit()
                
            except Exception as e:
                logger.error(f"Lỗi truy cập DB ở đầu vòng lặp: {e}")
                break
            finally:
                db.close() # ĐÓNG KẾT NỐI DB TRƯỚC KHI GỌI API DỊCH để tránh hết hạn kết nối (timeout)
                
            # 3. Gọi API dịch ngoài DB session (chờ 10-30s mà không tốn kết nối DB)
            max_retries = 3
            retry_count = 0
            translation_success = False
            last_error = None
            vi_text = ""
            summary_updates = ""
            
            chunk_started = time.monotonic()
            while retry_count < max_retries and not translation_success:
                try:
                    vi_text, summary_updates = translator.translate_chunk(
                        text=en_text,
                        running_summary=running_summary,
                        glossary_list=glossary_list,
                        tone_style=tone_style,
                        custom_instructions=custom_instructions,
                        translator_provider=translator_provider,
                        translator_model=translator_model,
                        source_language=source_language
                    )
                    translation_success = True
                except NonRetryableTranslationError as e:
                    # Thử lại cũng vô ích (tài khoản bị khóa, chưa đăng nhập, sai model...): dừng ngay
                    retry_count += 1
                    last_error = e
                    logger.error(f"Lỗi không thể thử lại khi dịch chunk {start_page}-{end_page}: {e}")
                    break
                except Exception as e:
                    retry_count += 1
                    last_error = e
                    logger.warning(
                        f"Lỗi dịch chunk {start_page}-{end_page} lần {retry_count}/{max_retries}: {e}"
                    )
                    if retry_count < max_retries:
                        wait_time = retry_count * 3  # Chờ tăng dần: 3s, 6s
                        logger.info(f"Đang đợi {wait_time} giây trước khi thử lại...")
                        time.sleep(wait_time)
            
            # 4. Mở DB session mới để lưu kết quả hoặc ghi nhận thất bại
            db = SessionLocal()
            try:
                job = JobRepository.get_by_id(db, job_id)
                chunk = ChunkRepository.get_by_id(db, chunk_id)
                
                if not job or not chunk:
                    logger.error(f"Không tìm thấy Job {job_id} hoặc Chunk {chunk_id} để lưu kết quả.")
                    break
                    
                if translation_success:
                    # Lưu kết quả dịch thành công
                    ChunkRepository.update_status(
                        db, chunk_id,
                        status="completed",
                        translated_text=vi_text,
                        summary_update=summary_updates
                    )
                    chunk.translated_at = datetime.utcnow()

                    # Ghi nhận tốc độ thực tế (giây/trang) cho job này và cho provider/model
                    elapsed = time.monotonic() - chunk_started
                    pages = end_page - start_page + 1
                    if pages > 0 and elapsed > 0:
                        prev = cls._job_speed.get(job_id)
                        spp = elapsed / pages
                        cls._job_speed[job_id] = {
                            "sec_per_page": spp if not prev else 0.3 * spp + 0.7 * prev["sec_per_page"],
                            "samples": (prev or {}).get("samples", 0) + 1,
                        }
                        runtime_settings.record_speed(
                            runtime_settings.speed_key(translator_provider, translator_model), elapsed, pages
                        )
                    
                    # Cập nhật tóm tắt cốt truyện cuộn chiếu
                    new_summary = job.running_summary
                    if summary_updates:
                        if new_summary:
                            new_summary += f"\n- {summary_updates}"
                        else:
                            new_summary = f"- {summary_updates}"
                    JobRepository.update_summary(db, job_id, new_summary)
                    
                    # Cập nhật tiến độ % Job
                    completed = ChunkRepository.count_completed_chunks(db, job_id)
                    total = ChunkRepository.count_total_chunks(db, job_id)
                    progress = round((completed / total) * 100, 2)
                    JobRepository.update_status(db, job_id, status="translating", progress=progress)
                    
                    logger.info(f"Lưu thành công kết quả dịch trang {start_page}-{end_page} cho Job {job_id}.")
                else:
                    # Ghi nhận lỗi sau 3 lần thử thất bại
                    error_msg = f"Lỗi dịch tại trang {start_page}-{end_page} sau {retry_count} lần thử: {str(last_error)}"
                    ChunkRepository.update_status(db, chunk_id, status="failed", error_message=str(last_error))
                    JobRepository.update_status(db, job_id, status="failed", error_message=error_msg)
                    logger.error(f"Ghi nhận thất bại dịch chunk {start_page}-{end_page}: {last_error}")
                    break
                    
            except Exception as e:
                logger.error(f"Lỗi khi lưu kết quả vào DB: {e}")
                break
            finally:
                db.close()

    @staticmethod
    def epub_output_path(job_id: str) -> Path:
        return settings.OUTPUT_DIR / f"translated_{job_id}.epub"

    @staticmethod
    def book_author(job: TranslationJob) -> str:
        """Tên tác giả ghi trong file EPUB gốc; PDF thường không có thông tin này."""
        if is_epub(job.file_path):
            try:
                from app.services.epub_service import load_epub
                return load_epub(job.file_path).author or "Tác giả gốc"
            except Exception as e:
                logger.warning(f"Không đọc được tên tác giả từ EPUB gốc: {e}")
        return "Tác giả gốc"

    @classmethod
    def export_epub(cls, db: Session, job: TranslationJob) -> Path:
        """Dựng file EPUB từ bản dịch trong DB. Chỉ mất khoảng một giây nên luôn dựng mới khi người dùng tải."""
        text = "\n\n".join(c.translated_text for c in ChunkRepository.get_all_by_job(db, job.id) if c.translated_text)
        source, cover, cover_is_first_page = source_service(job.file_path), None, True
        try:
            image_dir = Path(__file__).resolve().parent.parent / "resources" / "images" / job.id
            if not image_dir.exists():
                source.extract_images(job.file_path, job.id)
            cover = source.get_cover(job.file_path)
            if is_epub(job.file_path):
                from app.services.epub_service import load_epub
                book = load_epub(job.file_path)
                cover_is_first_page = book.pages[0].images == [book.cover]
        except Exception as e:  # mất file gốc thì vẫn xuất được phần chữ
            logger.warning(f"Không lấy được ảnh từ sách gốc cho Job {job.id}: {e}")
        path = cls.epub_output_path(job.id)
        EpubGeneratorService.generate(
            cls.display_title(job.filename).title(), cls.book_author(job), text, str(path),
            job_id=job.id, structured=is_epub(job.file_path), cover=cover,
            cover_is_first_page=cover_is_first_page,
        )
        return path

    @classmethod
    def ensure_pdf(cls, db: Session, job: TranslationJob, force: bool = False) -> Optional[Path]:
        """File PDF bản dịch; dựng lại nếu bị thiếu, rỗng hoặc force=True. Trả về None nếu chưa có được."""
        def existing() -> Optional[Path]:
            path = Path(job.output_pdf_path) if job.output_pdf_path else None
            return path if path and path.exists() and path.stat().st_size > 0 else None

        # Máy tính và điện thoại cùng tải một lúc: chỉ dựng một lần, bên kia chờ rồi dùng luôn
        with cls._pdf_lock:
            db.refresh(job)
            path = existing()
            finished = job.status == "completed" or (job.progress or 0) >= 100
            if finished and (force or not path):
                logger.info(f"Đang dựng file PDF cho Job {job.id} (force={force})...")
                if path:
                    try:
                        path.unlink()  # tránh trả về bản cũ nếu dựng lại bị lỗi
                    except OSError as e:
                        logger.warning(f"Không xóa được file PDF cũ {path}: {e}")
                cls.compile_final_document(db, job)
                path = existing()
            return path

    @staticmethod
    def compile_final_document(db: Session, job: TranslationJob):
        """
        Tổng hợp tất cả các đoạn dịch đã lưu trong DB và xuất ra file HTML + PDF cuối cùng.
        """
        try:
            chunks = ChunkRepository.get_all_by_job(db, job.id)
            full_translation_parts = [c.translated_text for c in chunks if c.translated_text]
            full_translation = "\n\n".join(full_translation_parts)
            
            # Chuẩn hóa tên tiêu đề
            filename_no_ext = Path(job.filename).stem
            title = TranslationManager.display_title(job.filename).title()
            author = TranslationManager.book_author(job)
            
            # Đảm bảo hình ảnh được trích xuất (tự hồi phục cho các Job cũ hoặc khi tải lại)
            image_dir = Path(__file__).resolve().parent.parent / "resources" / "images" / job.id
            if not image_dir.exists() or not any(image_dir.iterdir()):
                try:
                    logger.info(f"Đang kiểm tra và trích xuất ảnh minh họa cho Job {job.id}...")
                    source_service(job.file_path).extract_images(job.file_path, job.id)
                except Exception as img_err:
                    logger.warning(f"Lỗi khi trích xuất hình ảnh bổ sung: {img_err}")
            
            # Sinh mã HTML (truyền job_id để chèn hình ảnh tương ứng với từng trang)
            html_content = HTMLGeneratorService.generate_html(
                title, author, full_translation, job_id=job.id, structured=is_epub(job.file_path)
            )
            
            # Đường dẫn lưu file
            pdf_filename = f"translated_{job.id}.pdf"
            output_pdf_path = settings.OUTPUT_DIR / pdf_filename
            
            # Compile sang PDF
            success = HTMLGeneratorService.compile_pdf(html_content, str(output_pdf_path))
            
            # Cập nhật kết quả vào Job
            job.output_pdf_path = str(output_pdf_path)
            job.status = "completed"
            job.progress = 100.0
            
            if not success:
                job.error_message = "Dịch hoàn tất nhưng biên dịch PDF gặp lỗi (Đã lưu bản dự phòng HTML)."
                
            db.commit()
            
        except Exception as e:
            logger.error(f"Lỗi khi tổng hợp PDF cuối cùng cho Job {job.id}: {e}")
            JobRepository.update_status(db, job.id, status="failed", error_message=f"Lỗi biên dịch tài liệu: {str(e)}")
