#!/usr/bin/env python3
"""Offline, lossless PDF optimizer. All file processing stays on this machine."""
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


def compress_pdf(data: bytes) -> tuple[bytes, dict[str, int]]:
    """Rewrite a PDF using lossless stream compression and object streams.

    Image data is never converted to another format. Existing Flate streams
    aren't recompressed. If rewriting grows the file, return the original.
    """
    if not data.startswith(b"%PDF-") and b"%PDF-" not in data[:1024]:
        raise CompressionError("Это не похоже на PDF-файл. Выберите файл с расширением .pdf.")
    try:
        # Disabling recovery avoids silently repairing and then rewriting damaged input.
        doc = pikepdf.Pdf.open(io.BytesIO(data), attempt_recovery=False)
    except pikepdf.PasswordError as exc:
        raise CompressionError("PDF защищён паролем. Сначала откройте его и снимите защиту.") from exc
    except Exception as exc:
        raise CompressionError("Не удалось прочитать PDF. Возможно, файл повреждён.") from exc

    try:
        if _has_digital_signature(doc):
            raise CompressionError(
                "В PDF есть цифровая подпись. Пересохранение нарушит её проверку, поэтому файл не изменён."
            )
        output_buffer = io.BytesIO()
        doc.save(
            output_buffer,
            compress_streams=True,  # losslessly compress eligible uncompressed streams
            recompress_flate=False, # leave existing Flate streams, including image streams, untouched
            object_stream_mode=pikepdf.ObjectStreamMode.generate,
            normalize_content=False,
        )
        optimized = output_buffer.getvalue()
    except CompressionError:
        raise
    except Exception as exc:
        raise CompressionError("Не удалось безопасно оптимизировать этот PDF.") from exc
    finally:
        doc.close()

    used_original = len(optimized) >= len(data)
    output = data if used_original else optimized
    return output, {
        "original": len(data),
        "result": len(output),
        "saved": max(0, len(data) - len(output)),
        "used_original": int(used_original),
    }


def extract_pdf_from_multipart(content_type: str, body: bytes) -> tuple[str, bytes]:
    envelope = (
        f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("ascii", "strict")
        + body
    )
    message = BytesParser(policy=policy.default).parsebytes(envelope)
    if not message.is_multipart():
        raise CompressionError("Не удалось получить файл из формы загрузки.")
    for part in message.iter_parts():
        filename = part.get_filename()
        payload = part.get_payload(decode=True)
        if filename and payload is not None:
            safe_name = Path(filename.replace("\\", "/")).name
            if not safe_name.lower().endswith(".pdf"):
                raise CompressionError("Поддерживаются только файлы PDF.")
            return safe_name, payload
    raise CompressionError("Выберите PDF-файл для сжатия.")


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
            filename, data = extract_pdf_from_multipart(
                self.headers.get("Content-Type", ""), self.rfile.read(length)
            )
            if len(data) > MAX_UPLOAD_BYTES:
                return self._json(413, {"error": "Размер файла превышает лимит 120 МБ."})
            output, stats = compress_pdf(data)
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
    parser = argparse.ArgumentParser(description="Локальное сжатие PDF без потери качества")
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
