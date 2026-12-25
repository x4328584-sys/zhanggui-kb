"""离线恢复回归：仅临时合成数据，禁止网络与真实模型推理。"""
from bisect import bisect_right
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.tool import repair_manual_batch_vectors as repair
from kb.import_process.item_services import ItemRecognitionConfig


class CharacterTokenizer:
    def __call__(self, text, *, add_special_tokens, truncation):
        assert add_special_tokens is True and truncation is False
        return {"input_ids": [0] * (len(text) + 2)}


class RepairChecks(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.settings = ItemRecognitionConfig(embedding_backend="bge_m3", embedding_dimension=1024,
                                               milvus_uri="http://offline.invalid", bge_device="cuda:0",
                                               bge_fp16=True, bge_batch_size=4)
        self.tokenizer = CharacterTokenizer()
        self.dense = [1.0] + [0.0] * 1023
        self.sparse = {"7": 0.5}
        self.network = patch("requests.sessions.Session.request", side_effect=AssertionError("network forbidden"))
        self.network.start()
        self.addCleanup(self.network.stop)

    def fixture(self, reused=2):
        source = self.root / "source.pdf"
        source.write_bytes(b"synthetic source")
        self.source = source
        parts = [f"ordinary {i}\n" for i in range(reused)]
        parts += ["<table>\n" + f"<tr><td>{i}" + "汉" * 2200 + "</td></tr>\n</table>\n" for i in range(3)]
        markdown = "".join(parts)
        offsets = repair.line_offsets(markdown)
        chunks, position = [], 0
        for index, content in enumerate(parts):
            end = position + len(content)
            chunks.append(dict(index=index, content=content, start_char=position, end_char=end,
                               start_line=bisect_right(offsets, position), end_line=bisect_right(offsets, end - 1),
                               char_count=len(content), oversized=len(content) > 1200,
                               source_path=str(source), file_title="fixture",
                               chunk_id=repair._chunk_id(str(source), position, end, content)))
            position = end
        state = dict(task_id="offline-repair", file_title="fixture", source_path=str(source),
                     markdown=markdown, chunks=chunks)
        backup = dict(repair.build_item_update(state, "商品", [], "llm"), source_path=str(source), file_title="fixture",
                      item_storage_status="stored", item_missing_settings=[], chunk_embedding_status="partial",
                      item_dense_vector=self.dense, item_sparse_vector=self.sparse,
                      chunk_embedding_failed_ids=[c["chunk_id"] for c in chunks[reused:]],
                      chunk_embedding_stats=dict(total=len(chunks), succeeded=reused, failed=3, max_tokens=2048))
        for chunk in backup["chunks"][:reused]:
            chunk.update(dense_vector=self.dense[:], sparse_vector=self.sparse.copy())
        self.directory = self.root / "tasks" / "003"
        (self.directory / "items_fixture").mkdir(parents=True)
        self.checkpoint = self.directory / "checkpoint.json"
        self.checkpoint.write_text(json.dumps(dict(state=state, completed_stages=["node_document_split"])), encoding="utf8")
        (self.directory / "items_fixture" / "chunks.json").write_text(json.dumps(backup), encoding="utf8")
        self.manifest = self.root / "manifest.json"
        self.manifest.write_text(json.dumps({"files": [dict(index=3, task_id=state["task_id"], filename=source.name,
                                                           source_path=str(source), sha256=sha256(source.read_bytes()).hexdigest(),
                                                           status="failed", stage=repair.STAGE)]}), encoding="utf8")
        self.original = self.checkpoint.read_bytes()
        self.manifest_original = self.manifest.read_bytes()
        self.backup = backup
        return backup

    def encode(self, chunks, item_name, settings):
        self.assertEqual((settings.bge_device, settings.bge_fp16, settings.bge_batch_size, settings.bge_chunk_max_length),
                         ("cpu", False, 1, 2048))
        self.assertTrue(all("parent_source_chunk_id" in c for c in chunks))
        self.assertTrue(all(repair._token_count(self.tokenizer, item_name + "\n" + c["content"]) <= 2048 for c in chunks))
        result = deepcopy(chunks)
        for chunk in result:
            chunk.update(dense_vector=self.dense[:], sparse_vector=self.sparse.copy())
        return dict(chunks=result, chunk_embedding_status="complete", chunk_embedding_failed_ids=[])

    def run_repair(self, encode=None, upsert=None):
        with patch.object(repair, "vectorize_document_chunks", side_effect=encode or self.encode) as encoder, \
             patch.object(repair, "upsert_item_record", side_effect=upsert) as sync:
            result = repair.repair_batch_vectors(self.manifest, 3, self.settings, tokenizer=self.tokenizer)
        return result, encoder, sync

    def test_complete_backup_precedes_newer_partial_and_invalid_candidates_are_skipped(self):
        partial = self.fixture()
        full = deepcopy(partial)
        full.update(schema_version=2, previous_chunk_json_path="", statistics={},
                    chunk_embedding_status="complete", chunk_embedding_failed_ids=[])
        full["chunk_embedding_stats"].update(failed=0, succeeded=len(full["chunks"]))
        for chunk in full["chunks"]:
            chunk.update(dense_vector=self.dense, sparse_vector=self.sparse)

        def candidate(name, data, timestamp):
            path = self.directory / name / "chunks.json"
            path.parent.mkdir(exist_ok=True)
            path.write_text(json.dumps(data), encoding="utf8")
            os.utime(path, (timestamp, timestamp))
            return path

        def selected():
            return repair._load_inputs(self.manifest, 3, self.settings)[4]

        candidate("items_fixture", partial, 1000)
        older = candidate("items_full", full, 2000)
        latest = candidate("items_new", partial, 3000)
        candidate("items_invalid", {**full, "task_id": "other"}, 4000)
        self.assertEqual(selected(), older)
        older.write_text("{", encoding="utf8")
        self.assertEqual(selected(), latest)
        self.assertEqual(self.checkpoint.read_bytes(), self.original)

    def test_lossless_coordinates_stability_and_no_mutation(self):
        backup = self.fixture()
        before = deepcopy(backup)
        chunks, replacements = repair.split_failed_chunks(backup["chunks"], "商品", self.tokenizer, 2048)
        again, mappings = repair.split_failed_chunks(backup["chunks"], "商品", self.tokenizer, 2048)
        self.assertEqual((chunks, replacements), (again, mappings))
        self.assertEqual(backup, before)
        self.assertEqual(len(replacements), 3)
        self.assertEqual("".join(c["content"] for c in chunks), "".join(c["content"] for c in backup["chunks"]))
        position = 0
        for index, chunk in enumerate(chunks):
            self.assertEqual((chunk["index"], chunk["start_char"], chunk["end_char"]), (index, position, position + len(chunk["content"])))
            self.assertEqual(chunk["chunk_id"], repair._chunk_id(chunk["source_path"], position, chunk["end_char"], chunk["content"]))
            self.assertLessEqual(repair._token_count(self.tokenizer, "商品\n" + chunk["content"]), 2048)
            position = chunk["end_char"]

    def test_844_vectors_reused_and_metadata_precedes_checkpoint(self):
        self.fixture(reused=844)
        def upsert(record, settings, session):
            self.assertEqual(self.checkpoint.read_bytes(), self.original)
            self.assertFalse(session.trust_env)
            self.assertEqual(record["id"], self.backup["item_document_id"])
            self.assertEqual(len(record["metadata"]["chunk_ids"]), 844 + 9)
        report, encoder, sync = self.run_repair(upsert=upsert)
        self.assertEqual((report["reused_chunks"], report["replacement_chunks"], report["status"]), (844, 9, "complete"))
        self.assertEqual(len(encoder.call_args.args[0]), 9)
        sync.assert_called_once()
        payload = json.loads(self.checkpoint.read_bytes())
        self.assertEqual(payload["state"]["chunks"][:844], self.backup["chunks"][:844])
        self.assertEqual(payload["completed_stages"][-1], repair.STAGE)
        self.assertEqual(self.manifest.read_bytes(), self.manifest_original)
        self.assertFalse((self.directory / ".vector-repair.lock").exists())

    def test_partial_vectors_preserve_checkpoint(self):
        self.fixture()
        with self.assertRaisesRegex(ValueError, "replacement_vectors_incomplete"):
            self.run_repair(encode=lambda *args: {"chunk_embedding_status": "partial"})
        self.assertEqual(self.checkpoint.read_bytes(), self.original)
        self.assertFalse((self.directory / ".vector-repair.lock").exists())

    def test_sync_failure_preserves_checkpoint(self):
        self.fixture()
        with self.assertRaises(ConnectionError):
            self.run_repair(upsert=lambda *args: (_ for _ in ()).throw(ConnectionError("synthetic")))
        self.assertEqual(self.checkpoint.read_bytes(), self.original)
        self.assertEqual(json.loads((self.directory / "repair_result.json").read_bytes())["manual_vector_repair"]["status"],
                         "vectors_complete_metadata_sync_pending")

    def test_failure_logs_omit_exception_body_and_credentials(self):
        self.fixture()
        sensitive = "secret-token https://example.invalid/?signature=private BODY-CONTENT"
        def fail(*args):
            raise ConnectionError(sensitive)
        with self.assertLogs(repair.logger, level="DEBUG") as captured:
            with self.assertRaises(ConnectionError):
                self.run_repair(upsert=fail)
        log = "\n".join(captured.output)
        self.assertIn("ConnectionError", log)
        self.assertIn("位置=", log)
        for forbidden in ("secret-token", "signature=private", "BODY-CONTENT", self.backup["chunks"][-1]["content"]):
            self.assertNotIn(forbidden, log)

    def test_checkpoint_change_during_sync_not_overwritten(self):
        self.fixture()
        newer = b'{"newer": true}'
        with self.assertRaisesRegex(ValueError, "checkpoint_changed"):
            self.run_repair(upsert=lambda *args: self.checkpoint.write_bytes(newer))
        self.assertEqual(self.checkpoint.read_bytes(), newer)

    def test_manifest_change_during_sync_preserves_checkpoint(self):
        self.fixture()
        def mutate(*args):
            manifest = json.loads(self.manifest.read_bytes())
            manifest["files"][0]["task_id"] = "new-task"
            self.manifest.write_text(json.dumps(manifest), encoding="utf8")
        with self.assertRaisesRegex(ValueError, "manifest_target_changed"):
            self.run_repair(upsert=mutate)
        self.assertEqual(self.checkpoint.read_bytes(), self.original)

    def test_source_change_during_sync_preserves_checkpoint(self):
        self.fixture()
        with self.assertRaisesRegex(ValueError, "source_content_changed"):
            self.run_repair(upsert=lambda *args: self.source.write_bytes(b"new source"))
        self.assertEqual(self.checkpoint.read_bytes(), self.original)

    def test_profile_change_rejected(self):
        self.fixture()
        self.settings = replace(self.settings, bge_chunk_max_length=8192)
        with self.assertRaisesRegex(ValueError, "original_bge_2048_profile"):
            self.run_repair()
        self.assertEqual(self.checkpoint.read_bytes(), self.original)

    def test_partial_html_within_token_limit_never_reencodes_or_syncs(self):
        self.fixture()
        with patch.object(repair, "vectorize_document_chunks") as encode, \
             patch.object(repair, "upsert_item_record") as sync:
            with self.assertRaisesRegex(ValueError, "not_supported_oversized_html"):
                repair.repair_batch_vectors(self.manifest, 3, self.settings,
                                            tokenizer=lambda *args, **kwargs: {"input_ids": [1, 2]})
        encode.assert_not_called()
        sync.assert_not_called()
        self.assertEqual(self.checkpoint.read_bytes(), self.original)

    def test_partial_single_vector_is_not_discarded(self):
        backup = self.fixture()
        backup["chunks"][-1]["dense_vector"] = self.dense
        with self.assertRaisesRegex(ValueError, "not_supported_oversized_html"):
            repair.split_failed_chunks(backup["chunks"], "商品", self.tokenizer, 2048)


if __name__ == "__main__":
    unittest.main(verbosity=2)
