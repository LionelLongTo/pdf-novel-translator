import json
import logging
import os
import re
import shutil
import subprocess
from typing import Dict, List, Optional, Tuple, Any
from openai import OpenAI
from app.config import settings

logger = logging.getLogger(__name__)

TONE_STYLES = {
    "literary": "Văn học (mượt mà, uyển chuyển, giàu tính hình tượng và cảm xúc)",
    "detective": "Trinh thám / Kịch tính (ngắn gọn, hồi hộp, câu văn sắc sảo, tập trung vào chi tiết)",
    "modern": "Hiện đại (tự nhiên, gần gũi, đời thường, ngôn ngữ trẻ trung nếu phù hợp)",
    "classic": "Cổ điển (trang trọng, cổ kính, sử dụng từ Hán-Việt phù hợp với bối cảnh lịch sử hoặc giả tưởng kiếm hiệp)",
}

class TranslatorService:
    def __init__(self):
        self.api_key = settings.OPENROUTER_API_KEY
        self.model = settings.OPENROUTER_MODEL
        self._current_key_idx = 0
        
        self.client = OpenAI(
            base_url="https://openrouter.ai/api/v1",
            api_key=self.api_key or "mock",
            default_headers={
                "HTTP-Referer": "https://github.com/google-gemini",
                "X-Title": "PDF Novel AI Translator"
            }
        )

    def _clean_and_parse_json(self, response_text: str) -> Dict[str, Any]:
        text = response_text.strip()
        if text.startswith("```json"):
            text = text[7:]
        elif text.startswith("```"):
            text = text[3:]
        if text.endswith("```"):
            text = text[:-3]
        text = text.strip()
        
        # Thử parse toàn bộ văn bản trước
        try:
            return json.loads(text)
        except json.JSONDecodeError as e:
            logger.warning(f"Lỗi phân giải JSON trực tiếp (đang thử trích xuất thông minh): {e}")
            
            # Thử trích xuất bằng raw_decode bắt đầu từ dấu '{' đầu tiên
            start_idx = text.find('{')
            if start_idx != -1:
                try:
                    obj, _ = json.JSONDecoder().raw_decode(text[start_idx:])
                    return obj
                except json.JSONDecodeError:
                    pass
                    
            # Fallback cuối cùng dùng regex greedy
            match = re.search(r"\{.*\}", text, re.DOTALL)
            if match:
                try:
                    return json.loads(match.group(0))
                except json.JSONDecodeError:
                    pass
                    
            logger.error(f"Thất bại hoàn toàn khi phân giải JSON. Nội dung thô: {response_text}")
            raise e

    def _call_gemini_api(self, system_prompt: str, user_content: str, json_mode: bool = False) -> str:
        """
        Gọi trực tiếp Google Gemini API sử dụng cơ chế xoay vòng 5 API key.
        - Nếu lỗi 429: Chuyển ngay sang key kế tiếp.
        - Nếu lỗi khác: Thử lại tối đa 3 lần trên key hiện tại trước khi chuyển key.
        """
        import httpx
        keys = [k.strip() for k in settings.GEMINI_API_KEYS.split(",") if k.strip()]
        if not keys:
            raise ValueError("Không có GEMINI_API_KEYS nào được cấu hình trong file .env.")

        num_keys = len(keys)
        
        # Thử tối đa 3 keys khác nhau (mỗi key thử đúng 1 lần). Nếu lỗi, chuyển sang key tiếp theo ngay lập tức.
        max_attempts = min(num_keys, 3)
        for key_attempt in range(max_attempts):
            idx = (self._current_key_idx + key_attempt) % num_keys
            api_key = keys[idx]
            
            try:
                logger.info(f"Đang gọi Gemini API sử dụng Key số {idx+1}/{num_keys}...")
                
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{settings.GEMINI_MODEL}:generateContent?key={api_key}"
                
                payload = {
                    "contents": [
                        {
                            "role": "user",
                            "parts": [{"text": user_content}]
                        }
                    ]
                }
                
                if system_prompt:
                    payload["systemInstruction"] = {
                        "parts": [{"text": system_prompt}]
                    }
                    
                generation_config = {}
                if json_mode:
                    generation_config["responseMimeType"] = "application/json"
                
                if generation_config:
                    payload["generationConfig"] = generation_config

                # Gọi request đồng bộ bằng httpx với timeout 60s
                with httpx.Client(timeout=60.0) as client:
                    response = client.post(url, json=payload)
                    response.raise_for_status()
                    
                    data = response.json()
                    candidates = data.get("candidates", [])
                    if not candidates:
                        raise ValueError(f"Không nhận được candidates từ Gemini API. Response: {data}")
                        
                    content_parts = candidates[0].get("content", {}).get("parts", [])
                    if not content_parts:
                        raise ValueError(f"Không nhận được parts text từ Gemini API. Response: {data}")
                        
                    self._current_key_idx = idx
                    return content_parts[0].get("text", "")
                    
            except httpx.HTTPStatusError as e:
                status_code = e.response.status_code
                response_text = e.response.text
                logger.warning(f"Key {idx+1} trả về lỗi HTTP {status_code}: {response_text}. Đang chuyển sang key tiếp theo ngay lập tức...")
            except Exception as e:
                logger.warning(f"Gặp lỗi kết nối/hệ thống với Key {idx+1}: {e}. Đang chuyển sang key tiếp theo ngay lập tức...")
                
        raise RuntimeError("TẤT CẢ các API Key Gemini được thử đều gặp lỗi và không thể hoàn thành yêu cầu.")

    def _call_openrouter_api(self, system_prompt: str, user_content: str, json_mode: bool = False) -> str:
        """
        Gọi OpenRouter API sử dụng client cấu hình mặc định.
        """
        if not self.api_key or self.api_key == "your_openrouter_api_key_here":
            raise ValueError("Không cấu hình OpenRouter API Key hợp lệ.")
            
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": user_content})
        
        response_format = None
        if json_mode:
            response_format = {"type": "json_object"}
            
        response = self.client.chat.completions.create(
            model=self.model,
            messages=messages,
            response_format=response_format,
            temperature=0.2 if json_mode else 0.3,
            extra_body={
                "provider": {
                    "allow_fallbacks": settings.OPENROUTER_ALLOW_FALLBACKS
                }
            }
        )
        return response.choices[0].message.content

    def _call_alibaba_api(self, system_prompt: str, user_content: str, model: str = "deepseek-v4-pro", json_mode: bool = False) -> str:
        """
        Gọi trực tiếp Alibaba Model Studio sử dụng OpenAI-compatible SDK client.
        """
        api_key = settings.ALIBABA_API_KEY
        base_url = settings.ALIBABA_BASE_URL
        if not api_key:
            raise ValueError("Không tìm thấy ALIBABA_API_KEY nào được cấu hình trong file .env.")

        # Sử dụng API tương thích OpenAI
        client = OpenAI(
            api_key=api_key,
            base_url=base_url
        )

        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": user_content})

        response_format = None
        if json_mode:
            response_format = {"type": "json_object"}

        response = client.chat.completions.create(
            model=model or "deepseek-v4-pro",
            messages=messages,
            response_format=response_format,
            temperature=0.2 if json_mode else 0.3
        )
        return response.choices[0].message.content

    @staticmethod
    def _resolve_antigravity_model(model: Optional[str]) -> str:
        """
        Job lưu translator_model chung cho mọi provider (mặc định 'deepseek-v4-pro').
        Chỉ dùng model của job nếu nó là slug của agy (gemini-...), nếu không thì lấy từ .env.
        """
        if model and model.lower().startswith("gemini"):
            return model
        return settings.ANTIGRAVITY_MODEL

    def _call_antigravity_cli(self, system_prompt: str, user_content: str, model: Optional[str] = None, json_mode: bool = False) -> str:
        """
        Gọi Antigravity CLI (`agy`) ở chế độ headless.
        Prompt được gửi qua stdin dạng stream-json (tránh giới hạn độ dài dòng lệnh của Windows),
        kết quả đọc từ event `result` trong NDJSON trả về ở stdout.
        Yêu cầu: đã cài `agy` và đăng nhập một lần bằng phiên `agy` tương tác.
        """
        cli = settings.ANTIGRAVITY_CLI_PATH
        exe = shutil.which(cli) or (cli if os.path.isfile(cli) else None)
        if not exe:
            raise RuntimeError(
                f"Không tìm thấy Antigravity CLI ('{cli}'). Hãy cài agy và/hoặc đặt ANTIGRAVITY_CLI_PATH trong file .env."
            )

        cmd = [exe, "--input-format", "stream-json", "--output-format", "stream-json"]
        model_slug = self._resolve_antigravity_model(model)
        if model_slug:
            cmd += ["--model", model_slug]
        if settings.ANTIGRAVITY_EFFORT:
            cmd += ["--effort", settings.ANTIGRAVITY_EFFORT]

        # agy không có cờ system prompt riêng: ghép hướng dẫn hệ thống vào đầu tin nhắn
        guard = (
            "IMPORTANT: This is a pure text task. Do NOT use any tools, do NOT read, create or edit files, "
            "do NOT run commands. Answer directly in your reply."
        )
        if json_mode:
            guard += " Reply with a single valid JSON object only, no markdown fences, no extra text."
        parts = [guard]
        if system_prompt:
            parts.append(system_prompt)
        parts.append(user_content)
        prompt = "\n\n".join(parts)

        stdin_payload = json.dumps({"event": "user", "message": {"content": prompt}}, ensure_ascii=False) + "\n"

        workdir = settings.ANTIGRAVITY_WORKDIR
        workdir.mkdir(parents=True, exist_ok=True)

        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        logger.info(f"Đang gọi Antigravity CLI (model: {model_slug or 'mặc định'}, {len(prompt)} ký tự)...")
        try:
            proc = subprocess.run(
                cmd,
                input=stdin_payload,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=settings.ANTIGRAVITY_TIMEOUT,
                cwd=str(workdir),
                creationflags=creationflags,
            )
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"Antigravity CLI quá thời gian chờ ({settings.ANTIGRAVITY_TIMEOUT}s).")

        result_event = None
        deltas: List[str] = []
        for line in proc.stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if event.get("event") == "result":
                result_event = event.get("result") or {}
            elif event.get("event") == "step_update":
                step = event.get("step_update") or {}
                if step.get("step_type") == "agent_response" and step.get("text_delta"):
                    deltas.append(step["text_delta"])

        stderr_tail = (proc.stderr or "").strip()[-1000:]
        if result_event is not None:
            status = result_event.get("status")
            if status != "SUCCESS":
                raise RuntimeError(
                    f"Antigravity CLI trả về status={status}: {result_event.get('error') or stderr_tail}"
                )
            response = result_event.get("response") or ""
            if response.strip():
                return response

        if proc.returncode != 0:
            raise RuntimeError(f"Antigravity CLI lỗi (exit {proc.returncode}): {stderr_tail}")
        if deltas:
            return "".join(deltas)
        raise RuntimeError(f"Antigravity CLI không trả về nội dung. stderr: {stderr_tail}")

    def scan_glossary_suggestions(self, text: str, provider: str = "openrouter", model: str = "deepseek-v4-pro") -> List[Dict[str, str]]:
        """
        Quét văn bản để tự động gợi ý nhân vật và thuật ngữ bản dịch.
        """
        prompt = f"""You are a professional literary translator and editor.
Analyze the following introductory text from an English novel. Extract key character names, unique terminology, place names, or specialized vocabulary, and suggest their optimal Vietnamese translations or representation, keeping in mind the literary tone.
Output your response as a valid JSON object matching the following structure:
{{
  "glossary": [
    {{
      "term_en": "Character name or term in English (e.g. John)",
      "term_vi": "Suggested Vietnamese translation (e.g. John or hắn/chàng nếu dịch ngữ cảnh, hoặc giữ nguyên tên riêng)",
      "description": "Brief description of who/what this is or translation notes"
    }}
  ]
}}

Introductory Text:
{text}
"""

        if provider == "google":
            max_retries = 3
            for attempt in range(max_retries):
                try:
                    logger.info(f"Đang quét Glossary từ Google Gemini (Lượt thử {attempt+1}/{max_retries})...")
                    content = self._call_gemini_api(
                        system_prompt="",
                        user_content=prompt,
                        json_mode=True
                    )
                    parsed = self._clean_and_parse_json(content)
                    return parsed.get("glossary", [])
                except Exception as e:
                    logger.warning(f"Lỗi khi quét/phân tích Glossary từ Google Gemini API ở lượt thử {attempt+1}: {e}")
                    if attempt == max_retries - 1:
                        logger.warning("Tất cả các Gemini keys quét Glossary đều thất bại. Thử quét bằng OpenRouter làm dự phòng cuối cùng...")
                        try:
                            content = self._call_openrouter_api(
                                system_prompt="",
                                user_content=prompt,
                                json_mode=True
                            )
                            parsed = self._clean_and_parse_json(content)
                            return parsed.get("glossary", [])
                        except Exception as openrouter_err:
                            logger.error(f"Lỗi quét bằng OpenRouter dự phòng: {openrouter_err}")
                            raise e

        if provider == "alibaba":
            max_retries = 3
            for attempt in range(max_retries):
                try:
                    logger.info(f"Đang quét Glossary từ Alibaba Cloud ({model}) (Lượt thử {attempt+1}/{max_retries})...")
                    content = self._call_alibaba_api(
                        system_prompt="",
                        user_content=prompt,
                        model=model,
                        json_mode=True
                    )
                    parsed = self._clean_and_parse_json(content)
                    return parsed.get("glossary", [])
                except Exception as e:
                    logger.warning(f"Lỗi khi quét/phân tích Glossary từ Alibaba Cloud API ở lượt thử {attempt+1}: {e}")
                    logger.warning("Bộ lọc an toàn Alibaba kích hoạt hoặc lỗi API. Tự động chuyển hướng sang quét bằng Google Gemini dự phòng...")
                    try:
                        content = self._call_gemini_api(
                            system_prompt="",
                            user_content=prompt,
                            json_mode=True
                        )
                        parsed = self._clean_and_parse_json(content)
                        return parsed.get("glossary", [])
                    except Exception as gemini_err:
                        logger.warning(f"Lỗi khi quét dự phòng bằng Google Gemini: {gemini_err}. Thử quét bằng OpenRouter dự phòng cuối cùng...")
                        try:
                            content = self._call_openrouter_api(
                                system_prompt="",
                                user_content=prompt,
                                json_mode=True
                            )
                            parsed = self._clean_and_parse_json(content)
                            return parsed.get("glossary", [])
                        except Exception as openrouter_err:
                            logger.error(f"Lỗi quét bằng OpenRouter dự phòng cuối cùng: {openrouter_err}")
                            if attempt == max_retries - 1:
                                raise e

        if provider == "antigravity":
            max_retries = 2
            for attempt in range(max_retries):
                try:
                    logger.info(f"Đang quét Glossary bằng Antigravity CLI (Lượt thử {attempt+1}/{max_retries})...")
                    content = self._call_antigravity_cli(
                        system_prompt="",
                        user_content=prompt,
                        model=model,
                        json_mode=True
                    )
                    parsed = self._clean_and_parse_json(content)
                    return parsed.get("glossary", [])
                except Exception as e:
                    logger.warning(f"Lỗi khi quét Glossary bằng Antigravity CLI ở lượt thử {attempt+1}: {e}")
                    if attempt == max_retries - 1:
                        raise e

        if not self.api_key or self.api_key == "your_openrouter_api_key_here":
            return [
                {"term_en": "Example Character", "term_vi": "Nhân vật mẫu", "description": "Tên nhân vật gợi ý từ chế độ chạy thử."}
            ]

        max_retries = 3
        for attempt in range(max_retries):
            try:
                logger.info(f"Đang quét Glossary từ OpenRouter (Lượt thử {attempt+1}/{max_retries})...")
                response = self.client.chat.completions.create(
                    model=self.model,
                    messages=[{"role": "user", "content": prompt}],
                    response_format={"type": "json_object"},
                    temperature=0.2,
                    extra_body={
                        "provider": {
                            "allow_fallbacks": settings.OPENROUTER_ALLOW_FALLBACKS
                        }
                    }
                )
                content = response.choices[0].message.content
                parsed = self._clean_and_parse_json(content)
                return parsed.get("glossary", [])
            except Exception as e:
                logger.warning(f"Lỗi khi quét/phân tích Glossary từ OpenRouter ở lượt thử {attempt+1}: {e}")
                if attempt == max_retries - 1:
                    logger.error(f"Đã thử quét {max_retries} lần từ OpenRouter nhưng đều thất bại: {e}")
                    raise e


    def translate_chunk(
        self,
        text: str,
        running_summary: str,
        glossary_list: List[Dict[str, Any]],
        tone_style: str,
        custom_instructions: str,
        translator_provider: str = "openrouter",
        translator_model: str = "deepseek-v4-pro"
    ) -> Tuple[str, str]:
        """
        Dịch một chunk text bằng cách gọi API OpenRouter hoặc Google Gemini.
        """
        no_openrouter_key = not self.api_key or self.api_key == "your_openrouter_api_key_here"
        if no_openrouter_key and translator_provider != "antigravity":
            pages = re.findall(r"--- PAGE (\d+) ---", text)
            page_info = f"Pages: {', '.join(pages)}" if pages else "chunk"
            mock_translation = f"--- BẢN DỊCH DEMO ({page_info}) ---\nĐây là bản dịch mẫu vì chưa có API Key OpenRouter. Văn bản gốc bắt đầu bằng: '{text[:100]}...'"
            return mock_translation, f"Tóm tắt cập nhật cho trang {', '.join(pages) if pages else ''}."

        glossary_str = ""
        if glossary_list:
            glossary_str = "\n".join([
                f"- '{g['term_en']}' dịch là '{g['term_vi']}' ({g.get('description', '')})"
                for g in glossary_list
            ])
        else:
            glossary_str = "Không có thiết lập cụ thể. Hãy tự nhận diện xưng hô phù hợp."

        style_desc = TONE_STYLES.get(tone_style, tone_style)

        system_prompt = f"""You are a master translator specializing in translating novels from English to Vietnamese.
Your translations must be smooth, natural, and respect Vietnamese grammar and idiom while keeping the original author's voice and formatting.
Avoid rigid word-for-word translation. Instead, adapt pronouns ("he", "she", "they") dynamically depending on characters' relationships and ages (e.g., "anh ấy", "cô ấy", "hắn", "nàng", "ông", "bà", "y").

Follow these guidelines strictly:
1. Target Tone/Style: {style_desc}
2. Glossary & Name Translations (You MUST use these translations):
{glossary_str}
3. Custom Instructions (if any):
{custom_instructions or "None"}
4. Novel Plot Summary So Far (use this to ensure plot continuity and logical pronoun evolution):
{running_summary or "Bắt đầu tiểu thuyết."}

Output format: You MUST respond in plain text using the following exact structure with the tag markers. Do NOT wrap in JSON. Your output must strictly look like this:

[START_TRANSLATION]
(The complete translated text of the input chunk in Vietnamese, keeping all page header markers like '--- PAGE X ---' and paragraphs exactly where they are)
[END_TRANSLATION]

[START_SUMMARY]
(A concise list of new plot points, character interactions, or details introduced in this chunk, limited to 100-150 words in Vietnamese)
[END_SUMMARY]
"""

        user_content = f"Translate this text chunk using the system instructions:\n\n{text}"

        try:
            if translator_provider == "google":
                try:
                    content = self._call_gemini_api(
                        system_prompt=system_prompt,
                        user_content=user_content,
                        json_mode=False
                    )
                except Exception as e:
                    logger.warning(f"Tất cả các Gemini keys đều thất bại: {e}. Tự động chuyển hướng sang OpenRouter làm dự phòng cuối cùng...")
                    content = self._call_openrouter_api(
                        system_prompt=system_prompt,
                        user_content=user_content
                    )
            elif translator_provider == "alibaba":
                try:
                    content = self._call_alibaba_api(
                        system_prompt=system_prompt,
                        user_content=user_content,
                        model=translator_model,
                        json_mode=False
                    )
                except Exception as e:
                    logger.warning(f"Alibaba API gặp lỗi hoặc kích hoạt bộ lọc nội dung (400): {e}. Tự động sử dụng Google Gemini làm dự phòng...")
                    try:
                        content = self._call_gemini_api(
                            system_prompt=system_prompt,
                            user_content=user_content,
                            json_mode=False
                        )
                    except Exception as gemini_err:
                        logger.warning(f"Tất cả các Gemini keys dự phòng cũng thất bại: {gemini_err}. Tự động chuyển hướng sang OpenRouter làm dự phòng cuối cùng...")
                        content = self._call_openrouter_api(
                            system_prompt=system_prompt,
                            user_content=user_content
                        )
            elif translator_provider == "antigravity":
                # Không tự chuyển sang provider khác: lỗi sẽ được translation_manager thử lại
                content = self._call_antigravity_cli(
                    system_prompt=system_prompt,
                    user_content=user_content,
                    model=translator_model,
                    json_mode=False
                )
            else:
                content = self._call_openrouter_api(
                    system_prompt=system_prompt,
                    user_content=user_content
                )
            
            # Parse text bằng tag ranh giới
            translated_text = ""
            summary_updates = ""
            
            translation_match = re.search(r'\[START_TRANSLATION\](.*?)\[END_TRANSLATION\]', content, re.DOTALL | re.IGNORECASE)
            summary_match = re.search(r'\[START_SUMMARY\](.*?)\[END_SUMMARY\]', content, re.DOTALL | re.IGNORECASE)
            
            if translation_match:
                translated_text = translation_match.group(1).strip()
            else:
                idx = content.find("[START_TRANSLATION]")
                if idx != -1:
                    end_idx = content.find("[START_SUMMARY]")
                    if end_idx != -1:
                        translated_text = content[idx + len("[START_TRANSLATION]"):end_idx].strip()
                    else:
                        translated_text = content[idx + len("[START_TRANSLATION]"):].strip()
                        
            if summary_match:
                summary_updates = summary_match.group(1).strip()
            else:
                idx = content.find("[START_SUMMARY]")
                if idx != -1:
                    end_idx = content.find("[END_SUMMARY]")
                    if end_idx != -1:
                        summary_updates = content[idx + len("[START_SUMMARY]"):end_idx].strip()
                    else:
                        summary_updates = content[idx + len("[START_SUMMARY]"):].strip()
            
            # Fallback nếu AI hoàn toàn không dùng tag ranh giới
            if not translated_text and not summary_updates:
                logger.warning("Không tìm thấy thẻ định dạng ranh giới trong phản hồi của AI. Coi toàn bộ là bản dịch.")
                translated_text = content.strip()
                
            return translated_text, summary_updates
            
        except Exception as e:
            logger.error(f"Lỗi khi thực hiện dịch thuật: {e}")
            raise e
