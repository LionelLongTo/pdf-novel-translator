"""
Tiến trình đọc giọng VieNeu-TTS, chạy bằng Python của môi trường đã cài `vieneu`
(VIENEU_PYTHON trong .env, vd. môi trường .venv-tts của repo Video Making).

Giao tiếp qua stdin/stdout, mỗi dòng một JSON:
  {"id": 1, "cmd": "voices", "mode": "v3nano"}
  {"id": 2, "cmd": "speak", "mode": "v3turbo", "voice": "Thiện Minh", "text": "...", "out": "C:/.../x.wav"}
Trả về:
  {"id": 1, "ok": true, "voices": [{"name", "description", "gender", "style"}]}
  {"id": 2, "ok": true, "duration": 8.4}
  {"id": 2, "ok": false, "error": "..."}
Model của mỗi chế độ được nạp một lần rồi giữ lại trong bộ nhớ.
"""
import json
import os
import sys
import warnings

os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
warnings.filterwarnings("ignore")

_models = {}


def _model(mode):
    if mode not in _models:
        import vieneu
        _models[mode] = vieneu.Vieneu(mode=mode)
    return _models[mode]


def _voices(mode):
    tts = _model(mode)
    presets = getattr(tts, "_preset_voices", None) or {}
    voices = []
    for name, meta in presets.items():
        meta = meta if isinstance(meta, dict) else {}
        style = meta.get("style")
        voices.append({
            "name": name,
            "description": meta.get("description") or "",
            "gender": meta.get("gender") or "",
            "style": style if isinstance(style, str) else "",
        })
    return voices


def _speak(req):
    tts = _model(req["mode"])
    audio = tts.infer(req["text"], voice=req["voice"])
    out = req["out"]
    os.makedirs(os.path.dirname(out), exist_ok=True)
    tmp = out + ".part.wav"
    tts.save(audio, tmp)
    os.replace(tmp, out)
    sample_rate = getattr(tts, "sample_rate", None) or 24000
    return round(len(audio) / float(sample_rate), 2)


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stdin.reconfigure(encoding="utf-8")
    print(json.dumps({"ready": True}), flush=True)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        req = {}
        try:
            req = json.loads(line)
            if req.get("cmd") == "voices":
                tts = _model(req["mode"])
                device = getattr(getattr(tts, "engine", None), "device", None)
                on_gpu = getattr(tts, "backend", "") == "pytorch" and "cuda" in str(device or "")
                resp = {"ok": True, "voices": _voices(req["mode"]), "gpu": on_gpu}
            elif req.get("cmd") == "speak":
                resp = {"ok": True, "duration": _speak(req)}
            else:
                resp = {"ok": False, "error": f"Lệnh không hợp lệ: {req.get('cmd')}"}
        except Exception as e:  # trả lỗi về cho backend, không làm chết tiến trình
            resp = {"ok": False, "error": f"{type(e).__name__}: {e}"}
        resp["id"] = req.get("id")
        print(json.dumps(resp, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
