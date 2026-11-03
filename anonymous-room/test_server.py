import sqlite3
import tempfile
import time
import unittest
import zlib
import struct
from pathlib import Path

from server import ChatStore, clean_text, image_type, safe_filename


def one_pixel_png():
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(b"\x00\xff\x00\x00\xff"))
        + chunk(b"IEND", b"")
    )


class PublicRoomTests(unittest.TestCase):
    def test_text_is_normalized_without_a_character_quota(self):
        self.assertEqual(clean_text("  hello\x00\nworld  "), "hello\nworld")
        self.assertEqual(clean_text("x" * 5000), "x" * 5000)
        self.assertEqual(clean_text("  \n "), "")

    def test_existing_text_db_migrates(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "chat.sqlite3"
            db = sqlite3.connect(path)
            db.execute("CREATE TABLE messages(id INTEGER PRIMARY KEY AUTOINCREMENT, body TEXT NOT NULL CHECK(length(body) BETWEEN 1 AND 2000), created_at INTEGER NOT NULL)")
            db.execute("CREATE INDEX messages_created_at ON messages(created_at)")
            db.execute("INSERT INTO messages(body,created_at) VALUES (?,?)", ("keep this", int(time.time())))
            db.commit(); db.close()
            store = ChatStore(path)
            store.add("x" * 2500)
            messages = store.recent()
            self.assertEqual(messages[0]["text"], "keep this")
            self.assertEqual(len(messages[1]["text"]), 2500)

    def test_attachment_schema_adds_delete_token_hash_in_place(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "chat.sqlite3"
            db = sqlite3.connect(path)
            db.execute("CREATE TABLE messages(id INTEGER PRIMARY KEY AUTOINCREMENT, body TEXT NOT NULL DEFAULT '', created_at INTEGER NOT NULL, attachment_id TEXT, attachment_name TEXT, attachment_type TEXT, attachment_size INTEGER)")
            db.execute("CREATE INDEX messages_created_at ON messages(created_at)")
            db.execute("INSERT INTO messages(body,created_at) VALUES (?,?)", ("keep this", int(time.time())))
            db.commit(); db.close()
            store = ChatStore(path)
            db = sqlite3.connect(path)
            columns = {row[1] for row in db.execute("PRAGMA table_info(messages)")}
            db.close()
            self.assertIn("delete_token_hash", columns)
            self.assertEqual(store.recent()[0]["text"], "keep this")

    def test_attachment_delivery_and_seven_day_deletion(self):
        with tempfile.TemporaryDirectory() as folder:
            store = ChatStore(Path(folder) / "chat.sqlite3")
            now = int(time.time())
            png = one_pixel_png()
            old, _ = store.add("", ("../old.png", png), now=now - 8 * 86400)
            old_path = store.upload_dir / f"{old['attachment']['id']}.bin"
            self.assertTrue(old_path.exists())
            fresh, _ = store.add("caption", ("photo.png", png), now=now - 30)
            self.assertEqual(fresh["attachment"]["media_type"], "image/png")
            self.assertEqual(fresh["attachment"]["name"], "photo.png")
            self.assertEqual(image_type(png), "image/png")
            self.assertEqual(safe_filename("../../report.txt"), "report.txt")
            messages = store.recent(now=now)
            self.assertEqual(len(messages), 1)
            self.assertEqual(messages[0]["text"], "caption")
            self.assertFalse(old_path.exists())
            self.assertTrue((store.upload_dir / f"{fresh['attachment']['id']}.bin").exists())

    def test_non_image_files_are_downloads(self):
        with tempfile.TemporaryDirectory() as folder:
            store = ChatStore(Path(folder) / "chat.sqlite3")
            message, _ = store.add("", ("notes.txt", b"plain text"))
            self.assertFalse(message["attachment"]["is_image"])
            self.assertEqual(message["attachment"]["media_type"], "application/octet-stream")

    def test_only_originating_browser_token_can_delete(self):
        with tempfile.TemporaryDirectory() as folder:
            store = ChatStore(Path(folder) / "chat.sqlite3")
            message, token = store.add("mine")
            self.assertFalse(store.delete_message(message["id"], "wrong-token"))
            self.assertEqual(len(store.recent()), 1)
            self.assertTrue(store.delete_message(message["id"], token))
            self.assertEqual(store.recent(), [])

    def test_deleting_attachment_removes_file_too(self):
        with tempfile.TemporaryDirectory() as folder:
            store = ChatStore(Path(folder) / "chat.sqlite3")
            message, token = store.add("", ("photo.png", one_pixel_png()))
            path = store.upload_dir / f"{message['attachment']['id']}.bin"
            self.assertTrue(path.exists())
            self.assertTrue(store.delete_message(message["id"], token))
            self.assertFalse(path.exists())
            self.assertEqual(store.recent(), [])


if __name__ == "__main__":
    unittest.main()
