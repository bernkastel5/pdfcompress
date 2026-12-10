#!/usr/bin/env python3
"""Offline PDF optimizer with strict lossless and target-driven image modes."""
from __future__ import annotations

import argparse
import io
import json
from email import policy
from email.parser import BytesParser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import pikepdf
from PIL import Image

ROOT = Path(__file__).resolve().parent
WEB_ROOT = ROOT / "web"
MAX_UPLOAD_BYTES = 120 * 1024 * 1024


class CompressionError(Exception):
    """An expected, user-facing PDF processing error."""


def _has_digital_signature(pdf: pikepdf.Pdf) -> bool:
    permissions = pdf.Root.get("/Perms", None)
    if permissions is not None and permissions.get("/DocMDP", None) is not None:
        return True
    for obj in pdf.objects:
        try:
            if obj.get("/Type", None) == "/Sig":
                return True
            if obj.get("/FT", None) == "/Sig" and obj.get("/V", None) is not None:
                return True
        except (AttributeError, ValueError):
            continue
    return False


def _save_lossless(data: bytes, check_signature: bool = True) -> bytes:
    try:
        # Disabling recovery avoids silently repairing and then rewriting damaged input.
        doc = pikepdf.Pdf.open(io.BytesIO(data), attempt_recovery=False)
    except pikepdf.PasswordError as exc:
        raise CompressionError("PDF защищён паролем. Сначала откройте его и снимите защиту.") from exc
    except Exception as exc:
        raise CompressionError("Не удалось прочитать PDF. Возможно, файл повреждён.") from exc

    try:
        if check_signature and _has_digital_signature(doc):
            raise CompressionError(
                "В PDF есть цифровая подпись. Пересохранение нарушит её проверку, поэтому файл не изменён."
            )
        output = io.BytesIO()
        doc.save(
            output,
            compress_streams=True,
            recompress_flate=False,
            object_stream_mode=pikepdf.ObjectStreamMode.generate,
            normalize_content=False,
        )
        return output.getvalue()
    except CompressionError:
        raise
    except Exception as exc:
        raise CompressionError("Не удалось безопасно оптимизировать этот PDF.") from exc
    finally:
        doc.close()


def _eligible_image(obj: pikepdf.Object) -> bool:
    """Only re-encode ordinary RGB/gray images with no alpha or decode tricks."""
    if obj.get("/Subtype", None) != "/Image":
        return False
    if any(key in obj for key in ("/ImageMask", "/SMask", "/Mask", "/Matte", "/Decode", "/Alternates")):
        return False
    colorspace = obj.get("/ColorSpace", None)
    if colorspace in ("/DeviceRGB", "/DeviceGray"):
        return True
    if isinstance(colorspace, pikepdf.Array) and len(colorspace) == 2 and colorspace[0] == "/ICCBased":
        return colorspace[1].get("/N", 0) in (1, 3)
    return False


def _recompress_images(data: bytes, quality: int, scale: float) -> tuple[bytes, int]:
    try:
        doc = pikepdf.Pdf.open(io.BytesIO(data), attempt_recovery=False)
    except Exception as exc:
        raise CompressionError("Не удалось подготовить PDF для сжатия изображений.") from exc
    changed = 0
    try:
        for obj in doc.objects:
            try:
                if not _eligible_image(obj):
                    continue
                width, height = int(obj.get("/Width", 0)), int(obj.get("/Height", 0))
                if width < 500 or height < 500 or width * height > 25_000_000:
                    continue
                image = pikepdf.PdfImage(obj).as_pil_image()
                if image.mode not in ("RGB", "L"):
                    continue
                if scale < 0.999:
                    new_size = (max(1, round(width * scale)), max(1, round(height * scale)))
                    image = image.resize(new_size, Image.Resampling.LANCZOS)
                encoded = io.BytesIO()
                image.save(
                    encoded,
                    format="JPEG",
                    quality=quality,
                    optimize=True,
                    progressive=False,
                    subsampling=2 if image.mode == "RGB" else 0,
                )
                raw = encoded.getvalue()
                if len(raw) >= len(obj.read_raw_bytes()):
                    continue
                obj.write(raw, filter=pikepdf.Name("/DCTDecode"))
                obj["/Width"], obj["/Height"] = image.size
                obj["/BitsPerComponent"] = 8
                if "/DecodeParms" in obj:
                    del obj["/DecodeParms"]
                changed += 1
            except (AttributeError, KeyError, ValueError, pikepdf.PdfError):
                # Unsupported or malformed image objects are left untouched.
                continue
        output = io.BytesIO()
        doc.save(
            output,
            compress_streams=True,
            recompress_flate=False,
            object_stream_mode=pikepdf.ObjectStreamMode.generate,
            normalize_content=False,
        )
        return output.getvalue(), changed
    except Exception as exc:
        raise CompressionError("Не удалось безопасно пересжать изображения в этом PDF.") from exc
    finally:
        doc.close()


def compress_pdf(
    data: bytes,
    target_bytes: int | None = None,
    allow_image_recompression: bool = False,
) -> tuple[bytes, dict[str, int]]:
    """Losslessly optimize first; optionally find a conservative image setting for a target."""
    if not data.startswith(b"%PDF-") and b"%PDF-" not in data[:1024]:
        raise CompressionError("Это не похоже на PDF-файл. Выберите файл с расширением .pdf.")

    optimized = _save_lossless(data)
    output = optimized if len(optimized) < len(data) else data
    image_count = quality_used = scale_used = 0

    # Try increasing levels of image compression, highest visual fidelity first.
    candidates = [
        (90, 1.00), (85, 1.00), (80, 1.00), (75, 1.00), (70, 1.00), (65, 1.00), (60, 1.00),
        (82, 0.85), (76, 0.85), (70, 0.85), (64, 0.85),
        (78, 0.70), (72, 0.70), (66, 0.70), (60, 0.70),
        (72, 0.55), (64, 0.55),
    ]
    if allow_image_recompression and target_bytes and len(output) > target_bytes:
        best = output
        for quality, scale in candidates:
            candidate, count = _recompress_images(output, quality, scale)
            if count and len(candidate) < len(best):
                best, image_count = candidate, count
                quality_used, scale_used = quality, round(scale * 1000)
            if count and len(candidate) <= target_bytes:
                best, image_count = candidate, count
                quality_used, scale_used = quality, round(scale * 1000)
                break
        output = best

    if len(output) >= len(data):
        output = data
    used_original = int(output is data)
    return output, {
        "original": len(data),
        "result": len(output),
        "saved": max(0, len(data) - len(output)),
        "used_original": used_original,
        "images": image_count,
        "quality": quality_used,
        "scale": scale_used,
        "target_met": int(bool(target_bytes and len(output) <= target_bytes)),
    }


def extract_pdf_from_multipart(content_type: str, body: bytes) -> tuple[str, bytes, dict[str, str]]:
    envelope = (
        f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("ascii", "strict")
        + body
    )
    message = BytesParser(policy=policy.default).parsebytes(envelope)
    if not message.is_multipart():
        raise CompressionError("Не удалось получить файл из формы загрузки.")
    fields: dict[str, str] = {}
    selected_file: tuple[str, bytes] | None = None
    for part in message.iter_parts():
        filename = part.get_filename()
        payload = part.get_payload(decode=True)
        if filename and payload is not None:
            safe_name = Path(filename.replace("\\", "/")).name
            if not safe_name.lower().endswith(".pdf"):
                raise CompressionError("Поддерживаются только файлы PDF.")
            selected_file = (safe_name, payload)
        elif payload is not None:
            field_name = part.get_param("name", header="content-disposition")
            if field_name:
                fields[field_name] = payload.decode("utf-8", errors="replace").strip()
    if selected_file is None:
        raise CompressionError("Выберите PDF-файл для сжатия.")
    return selected_file[0], selected_file[1], fields


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(WEB_ROOT), **kwargs)

    def log_message(self, fmt, *args):
        # Avoid logging uploaded names or other request data.
        print(f"{self.address_string()} - {fmt % args}")

    def do_GET(self):
        if urlparse(self.path).path == "/health":
            return self._json(200, {"ok": True})
        if urlparse(self.path).path.startswith("/api/"):
            return self._json(404, {"error": "Неизвестный адрес API."})
        return super().do_GET()

    def do_POST(self):
        if urlparse(self.path).path != "/api/compress":
            return self._json(404, {"error": "Неизвестный адрес API."})
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return self._json(400, {"error": "Некорректный размер запроса."})
        if length <= 0 or length > MAX_UPLOAD_BYTES + 1024 * 1024:
            return self._json(413, {"error": "Файл пустой или превышает лимит 120 МБ."})
        try:
            filename, data, fields = extract_pdf_from_multipart(
                self.headers.get("Content-Type", ""), self.rfile.read(length)
            )
            if len(data) > MAX_UPLOAD_BYTES:
                return self._json(413, {"error": "Размер файла превышает лимит 120 МБ."})
            target_mb = float(fields.get("target_mb", "2"))
            if not 0.1 <= target_mb <= 120:
                raise CompressionError("Целевой размер должен быть от 0,1 до 120 МБ.")
            mode = fields.get("mode", "lossless")
            if mode not in {"lossless", "quality"}:
                raise CompressionError("Неизвестный режим сжатия.")
            output, stats = compress_pdf(
                data,
                target_bytes=round(target_mb * 1_000_000),
                allow_image_recompression=(mode == "quality"),
            )
            stats["mode_quality"] = int(mode == "quality")
        except (CompressionError, UnicodeError, ValueError) as exc:
            return self._json(422, {"error": str(exc)})
        self.send_response(200)
        self.send_header("Content-Type", "application/pdf")
        self.send_header("Content-Length", str(len(output)))
        self.send_header("Content-Disposition", 'attachment; filename="compressed.pdf"')
        for key, value in stats.items():
            self.send_header("X-PDF-" + key.replace("_", "-"), str(value))
        self.send_header("X-PDF-Name", "compressed.pdf")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(output)

    def _json(self, status: int, payload: dict):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)


def main() -> None:
    parser = argparse.ArgumentParser(description="Локальное сжатие PDF: lossless или к целевому размеру")
    parser.add_argument("--host", default="127.0.0.1", help="Адрес привязки (по умолчанию только этот компьютер)")
    parser.add_argument("--port", type=int, default=8765, help="Порт веб-интерфейса")
    args = parser.parse_args()
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"PDF Сжато запущен: http://{args.host}:{args.port}")
    print("Обработка выполняется локально; остановите сервер сочетанием Ctrl+C.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nСервер остановлен.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
