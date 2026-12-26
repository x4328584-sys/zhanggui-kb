"""P33 独立盲测。公开测试只用合成的无业务数据，绝不把真实题干或断言一并打印。"""
from contextlib import redirect_stdout
from io import StringIO
import unittest
from unittest.mock import Mock, patch

from kb.eval.manual_audit import phase33_blind as blind


class CheckBlind(unittest.TestCase):
    def test_single_use_material_not_disclosed(self):
        """本机真实封存自检不需要模型，不产生使用标记或逐题结果。"""
        before = {p.name: blind._digest(p) for p in (blind.SUITE, blind.LOCK)}
        output = StringIO()
        with redirect_stdout(output):
            blind.verify()
        lines = output.getvalue().splitlines()
        self.assertTrue(bool(lines))
        for line in lines:
            self.assertTrue(line.startswith("[INFO] "))
            self.assertTrue(line.split(" elapsed_s=")[0] in {
                "[INFO] P33 read-only blind verification started",
                *(f"[INFO] frozen manual checks {n}/81" for n in (20, 40, 60, 80)),
                f"[INFO] sealed cases=28 versions=81 sources=32 setup=4 sha256={blind.SEAL}",
            })
        self.assertEqual(before, {p.name: blind._digest(p) for p in (blind.SUITE, blind.LOCK)})

    def test_modified_manifest_fails_before_reading_questions(self):
        with patch.object(blind, "LOCK", read_bytes=Mock(return_value=b"{}")), \
                patch.object(blind, "SUITE") as file:
            with self.assertRaises(ValueError):
                blind.load_suite()
            file.read_bytes.assert_not_called()

    def test_old_suite_drift_blocks_read(self):
        with patch.object(blind, "_history_digest", return_value={}), \
                patch.object(blind, "SUITE") as file:
            with self.assertRaises(ValueError):
                blind.load_suite()
            file.read_bytes.assert_not_called()

    def test_modified_fixture_never_reaches_evaluator(self):
        with patch.object(blind, "SUITE", read_bytes=Mock(return_value=b"changed")), \
                patch.object(blind, "_validated") as validated:
            with self.assertRaises(ValueError):
                blind.load_suite()
            validated.assert_not_called()


class SyntheticEvidence(unittest.TestCase):
    def test_errors_do_not_expose_input(self):
        with patch.object(blind, "_load", side_effect=KeyError("private case material")):
            with self.assertRaisesRegex(ValueError, r"^blind verification failed \(KeyError\)$"):
                blind.load_suite()

    def test_near_duplicate_filter(self):
        base = blind._norm("ABC　应用测试：第一层级中的菜单是否能够左右滑动？")
        prior = [blind._grams(base, 3)]
        self.assertTrue(blind._overlaps(prior, blind._norm("ＡＢＣ 应用测试第一层级中的菜单是否能够左右滑动呢？"), 3, 70))
        self.assertFalse(blind._overlaps(prior, blind._norm("测试颜色编码能不能区分蓝绿？"), 3, 70))

    def test_fake_and_reused_evidence(self):
        rows = {4: dict(pk=4, source_chunk_id="z", item_name="a", index=3, import_version="b",
                        content="蓝色与橙色是两种不同的案例颜色。")}
        ref = dict(pk=4, chunk="z", item="a", version="b", index=3, terms=["蓝色", "橙色"])
        used, bodies = set(), []
        blind._check_reference(ref, rows, set(), used, bodies)
        for change, prior, seen, texts in (
            (dict(chunk="x"), set(), set(), []),
            (dict(terms=["蓝色", "另一颜色"]), set(), set(), []),
            ({}, {4}, set(), []),
            ({}, set(), used, []),
            ({}, set(), set(), bodies),
        ):
            with self.assertRaises(ValueError):
                blind._check_reference(ref | change, rows, prior, seen, texts)

    def test_ambiguous_anchor(self):
        rows = {i: dict(pk=i, source_chunk_id=str(i), item_name="a", index=i, import_version="b",
                        content=f"合成短句，红色与蓝色的说明 {i}。") for i in (3, 4)}
        ref = dict(pk=4, chunk="4", item="a", version="b", index=4, terms=["蓝色", "红色"])
        with self.assertRaises(ValueError):
            blind._check_reference(ref, rows, set(), set(), [])


if __name__ == "__main__":
    unittest.main()
