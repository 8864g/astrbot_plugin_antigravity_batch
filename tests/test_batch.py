import io
import logging
import tempfile
import time
import unittest
from pathlib import Path
from zipfile import ZipFile

from aiohttp.test_utils import TestClient, TestServer

from astrbot_plugin_antigravity_batch.artifacts import package_text, package_word, validate_report
from astrbot_plugin_antigravity_batch.bridge import create_bridge
from astrbot_plugin_antigravity_batch.configuration import GroupSettings, parse_window, read_groups
from astrbot_plugin_antigravity_batch.onebot import QQAdapter
from astrbot_plugin_antigravity_batch.service import ReportService
from astrbot_plugin_antigravity_batch.storage import JobStore
from astrbot_plugin_antigravity_batch.worker import Worker


SAMPLE_GROUP = 123456789
SETTINGS = GroupSettings(SAMPLE_GROUP, "example", 120, 2, 350, "First line\nSecond line")
DOC_XML = b'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Fixture report</w:t></w:r></w:p></w:body></w:document>'


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "state.db"
        self.store = JobStore(self.path)
        self.addCleanup(lambda: self.store.close())

    def test_threshold_is_atomic_and_group_scoped(self):
        self.assertTrue(self.store.question(SAMPLE_GROUP, "1", "One", 100))
        self.assertFalse(self.store.question(SAMPLE_GROUP, "1", "Repeat", 110))
        self.assertIsNone(self.store.batch(SETTINGS, 110))
        self.store.question(SAMPLE_GROUP + 1, "1", "Other group", 110)
        self.store.question(SAMPLE_GROUP, "2", "Two", 110)
        job = self.store.batch(SETTINGS, 110)
        self.assertEqual(self.store.pending(SAMPLE_GROUP), 0)
        self.assertEqual(self.store.pending(SAMPLE_GROUP + 1), 1)
        payload = self.store.claim("main", 110)
        self.assertEqual(payload["id"], job)
        self.assertEqual(payload["items"], [{"text": "One"}, {"text": "Two"}])
        self.assertEqual(payload["prompt"], "First line\nSecond line")

    def test_age_or_manual_submission(self):
        self.store.question(SAMPLE_GROUP, "1", "One", 100)
        self.assertIsNone(self.store.batch(SETTINGS, 219))
        self.assertIsNotNone(self.store.batch(SETTINGS, 220))
        self.store.question(SAMPLE_GROUP, "2", "Two", 225)
        self.assertIsNotNone(self.store.batch(SETTINGS, 226, force=True))

    def test_dedupe_history_and_recover_worker(self):
        first = self.store.history(SETTINGS, [{"text": "One"}], 98, 105, 110)
        self.assertEqual(first, self.store.history(SETTINGS, [{"text": "Repeat"}], 98, 105, 112))
        self.assertEqual(self.store.claim("main", 115)["id"], first)
        self.store.close()
        self.store = JobStore(self.path)
        self.assertIsNone(self.store.claim("another", 120))
        self.assertEqual(self.store.claim("main", 121)["items"], [{"text": "One"}])
        self.store.set_pause(True)
        self.assertIsNone(self.store.claim("another", 122))
        self.assertEqual(self.store.claim("main", 123)["id"], first)
        self.store.expire(205, 90)
        self.assertEqual(self.store.get(first)["state"], "timeout")
        self.assertIsNone(self.store.claim("main", 206))

    def test_interrupted_delivery_is_not_retried(self):
        ident = self.store.history(SETTINGS, [{"text": "One"}], 98, 105, 110)
        self.store.claim("main", 115)
        self.store.mark(ident, "running", "sending")
        self.store.close()
        self.store = JobStore(self.path)
        self.assertEqual(self.store.get(ident)["state"], "uncertain")
        self.assertIsNone(self.store.claim("main", 200))

    def test_size_limit_spills_into_next_batch(self):
        self.store.question(SAMPLE_GROUP, "1", "A" * 230, 100)
        self.store.question(SAMPLE_GROUP, "2", "B" * 230, 101)
        self.store.batch(SETTINGS, 101)
        self.assertEqual(self.store.pending(SAMPLE_GROUP), 1)
        self.assertEqual(len(self.store.claim("main", 101)["items"]), 1)


class ConfigurationTests(unittest.TestCase):
    def test_time_is_beijing_and_end_is_exclusive(self):
        self.assertEqual(
            parse_window("2026-11-29T13:35", "2026-11-29T13:39"),
            parse_window("2026-11-29T05:35+00:00", "2026-11-29T05:39+00:00"),
        )

    def test_reject_duplicate_groups_and_preserve_prompt(self):
        row = {"group_id": str(SAMPLE_GROUP), "platform_id": "onebot", "report_prompt": "line1\nline2"}
        self.assertEqual(read_groups({"groups": [row]})[SAMPLE_GROUP].prompt, "line1\nline2")
        with self.assertRaises(ValueError):
            read_groups({"groups": [row, row]})


class QQTests(unittest.IsolatedAsyncioTestCase):
    async def test_history_applies_interval_and_anonymizes(self):
        row = lambda stamp, number: {
            "time": stamp, "group_id": SAMPLE_GROUP, "user_id": 81818181, "message_id": number,
            "message": [{"type": "text", "data": {"text": f"Message {number}"}}],
        }
        qq = QQAdapter(None)

        async def call(platform, action, **kwargs):
            return {"messages": [row(105, 3), row(99, 1), row(100, 2)]}

        qq.call = call
        history = await qq.history("example", SAMPLE_GROUP, 100, 105)
        self.assertEqual([entry["text"] for entry in history], ["Message 2"])
        self.assertEqual(history[0]["speaker"], "群成员 1")
        self.assertNotIn("81818181", str(history))

    async def test_history_paginates_backwards(self):
        qq = QQAdapter(None)

        async def call(platform, action, **kwargs):
            first = 50 if "message_seq" in kwargs else 100
            return {"messages": [
                {"message_id": ident, "time": ident, "message": f"record {ident}"}
                for ident in range(first, first + 50)
            ]}

        qq.call = call
        selected = await qq.history("example", SAMPLE_GROUP, 98, 102)
        self.assertEqual([row["text"] for row in selected], [f"record {i}" for i in range(98, 102)])

    async def test_deliver_needs_confirmation(self):
        qq = QQAdapter(None)
        actions = []

        async def call(platform, action, **kwargs):
            actions.append(action)
            return {} if action == "upload_group_file" else {"files": [{"file_name": "test.docx"}]}

        qq.call = call
        await qq.send_report("example", SAMPLE_GROUP, Path("test.docx"), "test.docx")
        self.assertEqual(actions, ["upload_group_file", "get_group_root_files"])


class ReportTests(unittest.TestCase):
    def test_word_container_preserves_authored_xml(self):
        data = package_word(DOC_XML)
        validate_report(".docx", data)
        with ZipFile(io.BytesIO(data)) as doc:
            self.assertEqual(doc.read("word/document.xml"), DOC_XML)

    def test_reject_invalid_document_and_archive(self):
        with self.assertRaises(ValueError):
            package_word(DOC_XML.replace(b"<w:t>Fixture report</w:t>", b"<w:instrText>field</w:instrText>"))
        with self.assertRaises(ValueError):
            validate_report(".docx", b"not a document")
        with self.assertRaises(ValueError):
            validate_report(".txt", b"\x00")
        validate_report(".zip", package_text("完整备用报告".encode()))

    def test_worker_accepts_only_current_batch(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            marker = root / "done.json"
            marker.write_text('{"id":"wrong","format":"word"}', encoding="utf-8")
            worker = object.__new__(Worker)
            with self.assertRaises(ValueError):
                worker.finish(root, marker, "actual")
            marker.write_text('{"id":"actual","format":"word"}', encoding="utf-8")
            (root / "document.xml").write_bytes(DOC_XML)
            actual, _ = worker.finish(root, marker, "actual")
            self.assertEqual(actual, ".docx")
            (root / "document.xml").write_bytes(b"<broken")
            (root / "report.txt").write_text("fallback", encoding="utf-8")
            actual, _ = worker.finish(root, marker, "actual")
            self.assertEqual(actual, ".zip")


class BridgeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = JobStore(self.root / "db")
        self.addCleanup(self.store.close)
        self.service = ReportService(self.store, QQAdapter(None), {SAMPLE_GROUP: SETTINGS},
                                     self.root, 600, 30, logging.getLogger(__name__))
        self.client = TestClient(TestServer(create_bridge(self.service, "worker", "admin")))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.worker = {"Authorization": "Bearer worker", "X-Worker-ID": "1" * 32}
        self.admin = {"Authorization": "Bearer admin"}

    async def test_api_permissions_and_static_assets(self):
        page = await self.client.get("/")
        self.assertEqual(page.status, 200)
        self.assertIn("script-src 'self'", page.headers["Content-Security-Policy"])
        self.assertEqual((await self.client.get("/app.js")).status, 200)
        self.assertEqual((await self.client.get("/app.css")).status, 200)
        self.assertEqual((await self.client.get("/admin/status", headers=self.worker)).status, 401)
        self.assertEqual((await self.client.post("/worker/claim", headers=self.admin)).status, 401)
        self.assertEqual((await self.client.get("/admin/status", headers=self.admin)).status, 200)

    async def test_report_upload_is_idempotent_and_rejects_bad_file(self):
        now = int(time.time())
        ident = self.store.history(SETTINGS, [{"text": "test"}], 98, 105, now)
        self.assertEqual((await (await self.client.post("/worker/claim", headers=self.worker)).json())["job"]["id"], ident)
        endpoint = "/worker/jobs/" + ident
        headers = {**self.worker, "X-Report-Extension": ".docx"}
        self.assertEqual((await self.client.post(endpoint, headers=headers, data=b"wrong")).status, 400)
        wrong = {**headers, "X-Worker-ID": "2" * 32}
        self.assertEqual((await self.client.post(endpoint, headers=wrong, data=package_word(DOC_XML))).status, 404)
        for _ in range(2):
            response = await self.client.post(endpoint, headers=headers, data=package_word(DOC_XML))
            self.assertEqual((await response.json())["state"], "ready")
        self.assertEqual(len(list(self.service.archive.glob("*.docx"))), 1)
