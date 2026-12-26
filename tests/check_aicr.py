"""合成差异与模型替身。无 Git 进程、无远端请求。"""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".agents/skills/aicr/scripts"))
import prepare as review


def change(name, old, new):
    return (f"diff --git a/{name} b/{name}\n--- a/{name}\n+++ b/{name}\n"
            f"@@ -1 +1 @@\n-{old}\n+{new}\n")


class ReviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.root = self.home / "project"
        self.root.mkdir()
        self.file("AGENTS.md", "root")
        self.file("kb/query_process/AGENTS.md", "branches")
        self.file("kb/import_process/AGENTS.md", "publication")
        self.file("app/AGENTS.md", "app")
        self.file("deploy/AGENTS.md", "deployment")
        self.before = self.home / "before"

    def file(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def test_module_rules_for_single_file_patches(self):
        cases = {
            "kb/import_process/chunk_storage.py": {"publication"},
            "kb/milvus_client.py": {"publication"},
            "kb/milvus_versions.py": {"publication"},
            "kb/milvus_filters.py": {"publication"},
            "reimport_chunks.py": {"publication"},
            "app/tool/manual_batch_publish.py": {"app", "publication"},
            "image_processing.py": {"publication", "deployment"},
            "app/customer_memory/store.py": {"app"},
            "kb/history.py": {"app"},
            "kb/web/query_history.py": {"app"},
            "kb/web/query.html": {"app", "deployment"},
            "utils/mongo_history_utils.py": {"app"},
            "app/query_process/agent/prompts/answer.py": {"app"},
            "app/recommendation/cards.py": {"app", "publication"},
            "deploy/recovery/restore.py": {"deployment", "publication"},
            "utils/image_url_utils.py": {"deployment"},
            "app/query_process/agent/nodes/node_answer_output.py": {"app", "deployment"},
            "app/query_process/api/query_service.py": {"app", "deployment"},
            "kb/web/file_import_service.py": {"app", "publication"},
            "kb/query_process/node_item_name_confirm.py": {"branches", "app"},
            "state.py": {"branches"},
            "kb/eval/milvus_client.py": set(),
            "other/kb/milvus_client.py": set(),
            "other/image_processing.py": set(),
        }
        f = self.home / "review.diff"
        for path, expected in cases.items():
            with self.subTest(path=path):
                f.write_text(change(path, "old", "new"), encoding="utf-8")
                packet = review.prepare(self.root, patch=f)
                self.assertEqual(list(packet.patches), [path])
                self.assertEqual(set(packet.rules.values()), {"root"} | expected)
                self.assertEqual(packet.status(reviewed=True), "已审查")

    def test_cross_rules_union_and_missing_rule(self):
        self.file("kb/milvus_versions.py", "before\n")
        review.save_snapshot(self.root, self.before)
        (self.root / "kb/milvus_versions.py").unlink()
        self.file("app/tool/import_manuals_batch.py", "updated\n")
        self.file("utils/image_url_utils.py", "retrieval_results\n")
        packet = review.prepare(self.root, before=self.before)
        self.assertEqual(list(packet.rules), [
            "AGENTS.md", "app/AGENTS.md", "deploy/AGENTS.md",
            "kb/import_process/AGENTS.md", "kb/query_process/AGENTS.md",
        ])
        self.assertEqual(packet.status(reviewed=True), "已审查")
        (self.root / "kb/import_process/AGENTS.md").unlink()
        partial = review.prepare(self.root, before=self.before)
        self.assertEqual(partial.omitted, {"missing_rule": 1})
        self.assertTrue(partial.local_only)
        self.assertEqual(partial.status(reviewed=True), "部分审查")

    def test_snapshot(self):
        self.file("state.py", "old\n")
        self.file("app/deleted.py", "deleted")
        self.file("outputs/ignore.py", "local")
        review.save_snapshot(self.root, self.before)
        self.assertFalse((self.before / "outputs").exists())
        self.assertEqual(review.prepare(self.root, before=self.before).status(), "无可审查变更")
        self.file("state.py", "new\n")
        self.file("new.py", "")
        (self.root / "app/deleted.py").unlink()
        packet = review.prepare(self.root, before=self.before)
        self.assertEqual(set(packet.patches), {"state.py", "app/deleted.py", "new.py"})
        self.assertIn("-old", packet.patches["state.py"])
        self.assertIn("+new", packet.patches["state.py"])
        self.assertEqual(set(packet.rules), {"AGENTS.md", "app/AGENTS.md", "kb/query_process/AGENTS.md"})
        self.assertEqual(packet.status(), "未审查")
        self.assertEqual(packet.dispatch(authorized=Mock(return_value=[]))[0], "已审查")
        (self.before / "state.py").write_text("other", encoding="utf-8")
        self.assertEqual(review.prepare(self.root, before=self.before).status(True), "部分审查")

    def test_modes_and_masking(self):
        marker = "synthetic-sensitive-" + "value"
        raw = change("app/example.py", "password = '" + marker + "'", "logger.info(state)")
        self.file("app/AGENTS.md", "Bearer " + marker)
        f = self.home / "review.diff"
        f.write_text(raw, encoding="utf-8")
        packet = review.prepare(self.root, patch=f)
        self.assertTrue(packet.local_only)
        self.assertNotIn(marker, str((packet.rules, packet.patches)))
        cloud = Mock()
        self.assertEqual(packet.dispatch(authorized=cloud)[0], "未审查")
        self.assertEqual(packet.dispatch(local=Mock(return_value=[]), authorized=cloud)[0], "部分审查")
        f.write_text(change("state.py", "old", "new"), encoding="utf-8")
        packet = review.prepare(self.root, patch=f, offline=True)
        self.assertEqual(packet.dispatch(authorized=cloud)[0], "未审查")
        cloud.assert_not_called()
        self.assertEqual(packet.dispatch(local=Mock(return_value=[]))[0], "已审查")
        self.file("app/code.py", "password = '" + marker + "'")
        review.save_snapshot(self.root, self.before)
        self.assertNotIn(marker, (self.before / "app/code.py").read_text(encoding="utf-8"))
        self.assertEqual(review.prepare(self.root, before=self.before).status(), "无可审查变更")

    def test_missing_empty_truncated(self):
        self.assertEqual(review.prepare(self.root, before=self.home / "absent").status(), "未审查")
        with patch.object(review, "git", side_effect=OSError()):
            self.assertEqual(review.prepare(self.root).status(), "未审查")
        f = self.home / "input.patch"
        f.write_text("", encoding="utf-8")
        self.assertEqual(review.prepare(self.root, patch=f).status(), "无可审查变更")
        incomplete = change("broken.py", "x", "y").split("+y")[0]
        f.write_text(incomplete, encoding="utf-8")
        self.assertEqual(review.prepare(self.root, patch=f).status(True), "未审查")
        f.write_text(change("ok.py", "a", "b") + incomplete, encoding="utf-8")
        self.assertEqual(review.prepare(self.root, patch=f).status(True), "部分审查")

    def test_headers_without_hunks_require_empty_blobs_or_pure_mode_changes(self):
        path = self.home / "header.patch"
        header = "diff --git a/app/a.py b/app/a.py\n"
        new = "new file mode 100644\n"
        deleted = "deleted file mode 100644\n"
        old_mode = "old mode 100644\nnew mode 100755\n"
        complete = change("ok.py", "old", "new")
        for fragment in (new, new + "index 0000000..b917a72\n", deleted + "index b917a72..0000000\n",
                         new + "index 1234567..e69de29\n", new + "index 0000000..e69d\n",
                         deleted + "index e69de29..1111111\n", deleted + "index e69d..0000000\n",
                         "new mode 100755\n", old_mode + "index 1111111..2222222\n",
                         new + "index 0000000..e69de29\n--- /dev/null\n"):
            with self.subTest(fragment=fragment):
                path.write_text(header + fragment, encoding="utf8")
                packet = review.prepare(self.root, patch=path)
                self.assertEqual(packet.omitted, {"incomplete_patch": 1})
                self.assertFalse(packet.patches)
                reviewer = Mock(return_value=[])
                self.assertEqual(packet.dispatch(local=reviewer)[0], "未审查")
                reviewer.assert_not_called()
                path.write_text(complete + header + fragment, encoding="utf8")
                packet = review.prepare(self.root, patch=path)
                self.assertEqual(list(packet.patches), ["ok.py"])
                self.assertTrue(packet.local_only)
                self.assertEqual(packet.dispatch(local=reviewer)[0], "部分审查")
        from hashlib import sha256
        empty = sha256(b"blob 0\0").hexdigest()
        for valid in (new + "index 0000000..e69de29\n", deleted + "index e69de29..0000000\n",
                      new + f"index {'0' * 64}..{empty}\n", deleted + f"index {empty}..{'0' * 64}\n",
                      old_mode, new + "index 0000000..b917a72\n--- /dev/null\n+++ b/app/a.py\n@@ -0,0 +1 @@\n+x\n"):
            path.write_text(header + valid, encoding="utf8")
            packet = review.prepare(self.root, patch=path)
            self.assertEqual(packet.status(reviewed=True), "已审查")
            self.assertEqual(list(packet.patches), ["app/a.py"])

    def test_binary_words_in_source_are_text_only_structural_markers_skip(self):
        path = self.home / "mixed.patch"
        code = change("app/parser.py", "GIT binary patch", "Binary files a/x and b/x differ")
        context = ("diff --git a/app/notes.md b/app/notes.md\n"
                   "--- a/app/notes.md\n+++ b/app/notes.md\n"
                   "@@ -1,2 +1,2 @@ def parse_git():\n GIT binary patch\n-a\n+b\n")
        literal = change("app/check.py", "a", 'if "GIT binary patch" in section:')
        text = code + context + literal
        path.write_text(text, encoding="utf8")
        packet = review.prepare(self.root, patch=path)
        self.assertEqual("".join(packet.patches.values()), text)
        self.assertFalse(packet.omitted)
        self.assertEqual(packet.status(True), "已审查")

        header = "diff --git a/app/blob.py b/app/blob.py\nindex 1234567..9876543 100644\n"
        for marker in ("GIT binary patch\nliteral 1\nIcmZPo000310RR91\n",
                       "Binary files a/app/blob.py and b/app/blob.py differ\n"):
            with self.subTest(marker=marker.splitlines()[0]):
                path.write_text(header + marker + text, encoding="utf8")
                partial = review.prepare(self.root, patch=path)
                self.assertEqual(partial.omitted, {"binary": 1})
                self.assertEqual(partial.patches, packet.patches)
                self.assertTrue(partial.local_only)
                self.assertEqual(partial.status(True), "部分审查")
                path.write_text(header + marker, encoding="utf8")
                self.assertEqual(review.prepare(self.root, patch=path).status(True), "未审查")

    def test_worktree_and_staged(self):
        self.file("untracked.py", "pass\n")
        diff = change("kb/import_process/input.py", "1", "2")
        with patch.object(review, "git", side_effect=["", "abc", diff, "untracked.py\0"]):
            pkt = review.prepare(self.root)
        self.assertIn("untracked.py", pkt.patches)
        self.assertEqual(list(pkt.rules), ["AGENTS.md", "kb/import_process/AGENTS.md"])
        self.assertFalse(pkt.local_only)
        cloud = Mock(return_value=[])
        self.assertEqual(pkt.dispatch(authorized=cloud)[0], "已审查")
        cloud.assert_called_once_with(pkt.rules, pkt.patches)
        with patch.object(review, "git", side_effect=["", "abc", diff]) as git:
            pkt = review.prepare(self.root, staged=True)
            self.assertIn("--cached", git.call_args.args)
            self.assertNotIn("untracked.py", pkt.patches)
            self.assertEqual(pkt.rules["kb/import_process/AGENTS.md"], "publication")
        with patch.object(review, "git", side_effect=["", "abc", "", ".env\0secret.key\0"]):
            pkt = review.prepare(self.root)
        self.assertEqual(pkt.status(True), "未审查")
        self.assertFalse(pkt.patches)


if __name__ == "__main__":
    unittest.main()
