#!/usr/bin/env python3
"""Single public room with anonymous text and file messages."""
from __future__ import annotations

import json
import hashlib
import hmac
import os
import re
import secrets
import shutil
import sqlite3
import threading
import time
import unicodedata
import uuid
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, urlsplit

ROOT = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("CHAT_DB", "/data/chat.sqlite3"))
RETENTION_SECONDS = 7 * 24 * 60 * 60
MAX_ATTACHMENT_BYTES = 5 * 1024 * 1024 * 1024
MAX_REQUEST_BYTES = MAX_ATTACHMENT_BYTES + 1024 * 1024
MIN_FREE_BYTES = 1024 * 1024 * 1024
MAX_MESSAGES = 100
IMAGE_TYPES = ("image/jpeg", "image/png", "image/gif", "image/webp")
STORE: "ChatStore | None" = None


def image_type(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def clean_text(value: object) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("訊息格式錯誤。")
    text = unicodedata.normalize("NFC", value)
    return "".join(
        ch for ch in text
        if ch in "\n\t" or not unicodedata.category(ch).startswith("C")
    ).strip()


def safe_filename(value: str) -> str:
    value = value.replace("\\", "/").split("/")[-1]
    value = "".join(ch for ch in value if not unicodedata.category(ch).startswith("C"))
    value = value.strip().strip(".")[:180]
    return value or "file"


class ChatStore:
    def __init__(self, path: Path, retention_seconds: int = RETENTION_SECONDS):
        self.path = Path(path)
        self.retention_seconds = retention_seconds
        self.upload_dir = self.path.parent / "uploads"
        self.lock = threading.RLock()
        self.last_vacuum = 0
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.upload_dir.mkdir(parents=True, exist_ok=True)
        with self.lock:
            db = self._open()
            try:
                db.execute("PRAGMA journal_mode=DELETE")
                self._ensure_schema(db)
                db.commit()
            finally:
                db.close()
        self.purge_expired()

    def _open(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=5000")
        db.execute("PRAGMA secure_delete=ON")
        return db

    @staticmethod
    def _ensure_schema(db: sqlite3.Connection) -> None:
        exists = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='messages'"
        ).fetchone()
        new_schema = """CREATE TABLE messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            body TEXT NOT NULL DEFAULT '',
            created_at INTEGER NOT NULL,
            attachment_id TEXT,
            attachment_name TEXT,
            attachment_type TEXT,
            attachment_size INTEGER,
            delete_token_hash TEXT
        )"""
        if not exists:
            db.execute(new_schema)
        else:
            columns = {row[1] for row in db.execute("PRAGMA table_info(messages)")}
            attachment_columns = {"attachment_id", "attachment_name", "attachment_type", "attachment_size"}
            if not attachment_columns.issubset(columns):
                db.execute("DROP INDEX IF EXISTS messages_created_at")
                db.execute("ALTER TABLE messages RENAME TO messages_legacy")
                db.execute(new_schema)
                legacy_columns = {row[1] for row in db.execute("PRAGMA table_info(messages_legacy)")}
                copy_columns = [
                    name for name in (
                        "id", "body", "created_at", "attachment_id", "attachment_name",
                        "attachment_type", "attachment_size", "delete_token_hash",
                    ) if name in legacy_columns
                ]
                names = ",".join(copy_columns)
                db.execute(
                    f"INSERT INTO messages({names}) SELECT {names} FROM messages_legacy"
                )
                db.execute("DROP TABLE messages_legacy")
            elif "delete_token_hash" not in columns:
                db.execute("ALTER TABLE messages ADD COLUMN delete_token_hash TEXT")
        db.execute("CREATE INDEX IF NOT EXISTS messages_created_at ON messages(created_at)")

    def purge_expired(self, now: int | None = None) -> int:
        now = int(time.time() if now is None else now)
        cutoff = now - self.retention_seconds
        with self.lock:
            db = self._open()
            try:
                expired_ids = [
                    row[0] for row in db.execute(
                        "SELECT attachment_id FROM messages "
                        "WHERE created_at < ? AND attachment_id IS NOT NULL",
                        (cutoff,),
                    )
                ]
                result = db.execute("DELETE FROM messages WHERE created_at < ?", (cutoff,))
                removed = max(0, result.rowcount)
                referenced = {
                    row[0] for row in db.execute(
                        "SELECT attachment_id FROM messages WHERE attachment_id IS NOT NULL"
                    )
                }
                db.commit()
                if removed and now - self.last_vacuum >= 3600:
                    db.execute("VACUUM")
                    self.last_vacuum = now
            finally:
                db.close()
            for attachment_id in expired_ids:
                self._unlink_attachment(attachment_id)
            self._remove_orphans(referenced)
            return removed

    def _unlink_attachment(self, attachment_id: str) -> None:
        if re.fullmatch(r"[0-9a-f]{32}", attachment_id):
            try:
                (self.upload_dir / f"{attachment_id}.bin").unlink(missing_ok=True)
            except OSError:
                pass

    def _remove_orphans(self, referenced: set[str]) -> None:
        try:
            for path in self.upload_dir.iterdir():
                if not path.is_file():
                    continue
                if path.suffix == ".tmp" or (path.suffix == ".bin" and path.stem not in referenced):
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        pass
        except OSError:
            pass

    def add(
        self,
        body: str,
        file: tuple[str, bytes] | None = None,
        now: int | None = None,
    ) -> tuple[dict, str]:
        now = int(time.time() if now is None else now)
        if not body and file is None:
            raise ValueError("請輸入訊息或選擇檔案。")
        if file is not None and not 0 < len(file[1]) <= MAX_ATTACHMENT_BYTES:
            raise ValueError("檔案大小需介於 1 byte 至 5 GB。")
        self.purge_expired(now)
        delete_token = secrets.token_urlsafe(32)
        delete_token_hash = hashlib.sha256(delete_token.encode("ascii")).hexdigest()
        with self.lock:
            attachment_id = None
            filename = None
            media_type = None
            size = None
            final_path = None
            if file is not None:
                filename, content = file
                filename = safe_filename(filename)
                media_type = image_type(content) or "application/octet-stream"
                size = len(content)
                if shutil.disk_usage(self.upload_dir).free - size < MIN_FREE_BYTES:
                    raise OSError("聊天室可用儲存空間不足。")
                attachment_id = uuid.uuid4().hex
                temp_path = self.upload_dir / f"{attachment_id}.tmp"
                final_path = self.upload_dir / f"{attachment_id}.bin"
                try:
                    with temp_path.open("xb") as stream:
                        stream.write(content)
                        stream.flush()
                        os.fsync(stream.fileno())
                    os.replace(temp_path, final_path)
                except Exception:
                    temp_path.unlink(missing_ok=True)
                    raise
            db = self._open()
            try:
                cur = db.execute(
                    "INSERT INTO messages(body,created_at,attachment_id,attachment_name,attachment_type,attachment_size,delete_token_hash) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (body, now, attachment_id, filename, media_type, size, delete_token_hash),
                )
                db.commit()
                result = {"id": cur.lastrowid, "text": body, "created_at": now}
                if attachment_id:
                    result["attachment"] = {
                        "id": attachment_id,
                        "name": filename,
                        "size": size,
                        "media_type": media_type,
                        "is_image": media_type in IMAGE_TYPES,
                    }
                return result, delete_token
            except Exception:
                db.rollback()
                if final_path:
                    final_path.unlink(missing_ok=True)
                raise
            finally:
                db.close()

    def recent(self, now: int | None = None) -> list[dict]:
        now = int(time.time() if now is None else now)
        self.purge_expired(now)
        cutoff = now - self.retention_seconds
        with self.lock:
            db = self._open()
            try:
                rows = db.execute(
                    "SELECT id,body,created_at,attachment_id,attachment_name,attachment_type,attachment_size "
                    "FROM messages WHERE created_at >= ? ORDER BY id DESC LIMIT ?",
                    (cutoff, MAX_MESSAGES),
                ).fetchall()
                messages = []
                for row in reversed(rows):
                    item = {"id": row["id"], "text": row["body"], "created_at": row["created_at"]}
                    if row["attachment_id"]:
                        item["attachment"] = {
                            "id": row["attachment_id"],
                            "name": row["attachment_name"],
                            "size": row["attachment_size"],
                            "media_type": row["attachment_type"],
                            "is_image": row["attachment_type"] in IMAGE_TYPES,
                        }
                    messages.append(item)
                return messages
            finally:
                db.close()

    def attachment(self, attachment_id: str) -> dict | None:
        if not re.fullmatch(r"[0-9a-f]{32}", attachment_id):
            return None
        self.purge_expired()
        with self.lock:
            db = self._open()
            try:
                row = db.execute(
                    "SELECT attachment_id,attachment_name,attachment_type,attachment_size "
                    "FROM messages WHERE attachment_id=? AND created_at>=?",
                    (attachment_id, int(time.time()) - self.retention_seconds),
                ).fetchone()
                if not row:
                    return None
                return {
                    "id": row["attachment_id"],
                    "name": row["attachment_name"],
                    "media_type": row["attachment_type"],
                    "size": row["attachment_size"],
                    "is_image": row["attachment_type"] in IMAGE_TYPES,
                }
            finally:
                db.close()


    def delete_message(self, message_id: int, token: str) -> bool:
        if not token or len(token) > 200:
            return False
        try:
            supplied_hash = hashlib.sha256(token.encode("ascii")).hexdigest()
        except UnicodeEncodeError:
            return False
        cutoff = int(time.time()) - self.retention_seconds
        with self.lock:
            db = self._open()
            try:
                row = db.execute(
                    "SELECT attachment_id,delete_token_hash FROM messages WHERE id=? AND created_at>=?",
                    (message_id, cutoff),
                ).fetchone()
                if not row or not row["delete_token_hash"]:
                    return False
                if not hmac.compare_digest(row["delete_token_hash"], supplied_hash):
                    return False
                db.execute("DELETE FROM messages WHERE id=?", (message_id,))
                db.commit()
                if row["attachment_id"]:
                    self._unlink_attachment(row["attachment_id"])
                return True
            finally:
                db.close()


def parse_multipart(content_type: str, body: bytes) -> tuple[str, tuple[str, bytes] | None]:
    try:
        header = (
            f"MIME-Version: 1.0\r\nContent-Type: {content_type}\r\n\r\n"
        ).encode("ascii")
        parsed = BytesParser(policy=policy.default).parsebytes(header + body)
    except (UnicodeEncodeError, ValueError) as exc:
        raise ValueError("上傳格式錯誤。") from exc
    if not parsed.is_multipart():
        raise ValueError("上傳格式錯誤。")
    text = ""
    file_part = None
    for part in parsed.iter_parts():
        field = part.get_param("name", header="content-disposition")
        payload = part.get_payload(decode=True) or b""
        if field == "text":
            charset = part.get_content_charset() or "utf-8"
            try:
                text = payload.decode(charset)
            except (LookupError, UnicodeDecodeError) as exc:
                raise ValueError("訊息文字編碼錯誤。") from exc
        elif field == "file" and part.get_filename():
            if file_part is not None:
                raise ValueError("一次只能附加一個檔案。")
            file_part = (safe_filename(part.get_filename()), payload)
    return clean_text(text), file_part


class Handler(BaseHTTPRequestHandler):
    server_version = "PublicRoom"
    sys_version = ""
    protocol_version = "HTTP/1.1"

    def log_message(self, _format: str, *args: object) -> None:
        # Do not persist message content or source addresses in access logs.
        return

    def _headers(self, content_type: str, length: int) -> None:
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; "
            "img-src 'self' data:; object-src 'none'; base-uri 'self'; frame-ancestors 'none'",
        )

    def _bytes(self, status: int, content_type: str, body: bytes, extra: dict | None = None) -> None:
        self.send_response(status)
        self._headers(content_type, len(body))
        for key, val in (extra or {}).items():
            self.send_header(key, str(val))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, value: dict, extra: dict | None = None) -> None:
        body = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self._bytes(status, "application/json; charset=utf-8", body, extra)

    def _origin_allowed(self) -> bool:
        origin = self.headers.get("Origin")
        return not origin or urlsplit(origin).netloc.lower() == (self.headers.get("Host") or "").lower()

    def _delete_message(self, message_id: int) -> None:
        if not self._origin_allowed():
            self._json(403, {"error": "來源不允許。"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 4096 or self.headers.get_content_type() != "application/json":
                raise ValueError
            payload = json.loads(self.rfile.read(length))
            token = payload.get("token") if isinstance(payload, dict) else None
        except (ValueError, json.JSONDecodeError, UnicodeDecodeError):
            self._json(400, {"error": "刪除請求格式錯誤。"})
            return
        assert STORE is not None
        if not isinstance(token, str) or not STORE.delete_message(message_id, token):
            self._json(404, {"error": "無法刪除此訊息。"})
            return
        self._bytes(204, "application/json; charset=utf-8", b"")

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        if path == "/healthz":
            self._json(200, {"ok": True})
            return
        if path == "/chat/messages":
            assert STORE is not None
            self._json(200, {"messages": STORE.recent(), "retention_seconds": RETENTION_SECONDS})
            return
        if path.startswith("/chat/attachments/"):
            assert STORE is not None
            attachment_id = path.rsplit("/", 1)[-1]
            item = STORE.attachment(attachment_id)
            if not item:
                self._json(404, {"error": "找不到檔案。"})
                return
            file_path = STORE.upload_dir / f"{attachment_id}.bin"
            try:
                body = file_path.read_bytes()
            except OSError:
                self._json(404, {"error": "找不到檔案。"})
                return
            encoded_name = quote(item["name"], safe="")
            disposition = "inline" if item["is_image"] else "attachment"
            headers = {"Content-Disposition": f"{disposition}; filename*=UTF-8''{encoded_name}"}
            self._bytes(200, item["media_type"], body, headers)
            return
        files = {"/": "index.html", "/app.js": "app.js", "/styles.css": "styles.css", "/favicon.svg": "favicon.svg"}
        if path not in files:
            self._json(404, {"error": "找不到頁面。"})
            return
        file_path = ROOT / files[path]
        try:
            body = file_path.read_bytes()
        except OSError:
            self._json(500, {"error": "聊天室暫時無法使用。"})
            return
        content_type = {
            "/": "text/html; charset=utf-8",
            "/app.js": "text/javascript; charset=utf-8",
            "/styles.css": "text/css; charset=utf-8",
            "/favicon.svg": "image/svg+xml",
        }[path]
        self._bytes(200, content_type, body)

    def do_POST(self) -> None:
        path = urlsplit(self.path).path
        delete_match = re.fullmatch(r"/chat/messages/([1-9][0-9]*)/delete", path)
        if delete_match:
            self._delete_message(int(delete_match.group(1)))
            return
        if path != "/chat/messages":
            self._json(404, {"error": "找不到頁面。"})
            return
        if not self._origin_allowed():
            self._json(403, {"error": "來源不允許。"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._json(400, {"error": "請求格式錯誤。"})
            return
        if length <= 0:
            self._json(400, {"error": "請輸入訊息或選擇檔案。"})
            return
        if length > MAX_REQUEST_BYTES:
            self._json(413, {"error": "單次上傳不得超過 5 GB。"})
            return
        raw = self.rfile.read(length)
        try:
            media_type = self.headers.get_content_type()
            if media_type == "application/json":
                payload = json.loads(raw)
                text = clean_text(payload.get("text") if isinstance(payload, dict) else None)
                file = None
            elif media_type == "multipart/form-data":
                text, file = parse_multipart(self.headers.get("Content-Type", ""), raw)
            else:
                raise ValueError("上傳格式錯誤。")
            if file is not None and len(file[1]) > MAX_ATTACHMENT_BYTES:
                raise ValueError("單一檔案不得超過 5 GB。")
            if not text and file is None:
                raise ValueError("請輸入訊息或選擇檔案。")
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
            self._json(400, {"error": str(exc) or "請求格式錯誤。"})
            return
        assert STORE is not None
        try:
            message, delete_token = STORE.add(text, file)
        except ValueError as exc:
            self._json(400, {"error": str(exc)})
            return
        except OSError as exc:
            self._json(507, {"error": str(exc) or "無法儲存檔案。"})
            return
        self._json(201, {"message": message, "delete_token": delete_token})


def retention_loop(store: ChatStore) -> None:
    while True:
        time.sleep(60)
        try:
            store.purge_expired()
        except Exception:
            continue


def main() -> None:
    global STORE
    STORE = ChatStore(DB_PATH, RETENTION_SECONDS)
    threading.Thread(target=retention_loop, args=(STORE,), daemon=True).start()
    server = ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", "8080"))), Handler)
    server.request_queue_size = 64
    server.serve_forever()


if __name__ == "__main__":
    main()
