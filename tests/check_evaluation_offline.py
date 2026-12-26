"""只用合成题和内存切片跑评测逻辑，不打开开发集、封存集或生效版本表。"""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import check_gpu_acceptance
import check_p33_compare
from check_p33_blind import SyntheticEvidence
from check_phase28_blind import synthetic
from kb.eval.manual_audit import phase28_blind, phase29_blind, phase33_compare
from kb.eval.manual_audit.gpu_preview import SCREEN
from kb.eval.phase26 import gpu_quality


class CpuAcceptance(check_gpu_acceptance.AcceptanceTests):
    def setUp(self):
        codes = [*gpu_quality.CODES, *(f"sample-{i}" for i in range(40))]
        cases = []
        for i, code in enumerate(codes):
            ref = dict(item_name="样机", source_chunk_id=str(i), quote=f"锚点{i}")
            cases.append(dict(id=code, question=f"合成问题{i}", evidence=[ref] if i < 46 else []))
        self.enterContext(patch.object(gpu_quality, "developer_cases", return_value=cases))
        cuda = SimpleNamespace(reset_peak_memory_stats=None, max_memory_allocated=None)
        self.enterContext(patch.dict(sys.modules, torch=SimpleNamespace(cuda=cuda)))


class Grade(check_p33_compare.Grade):
    def setUp(self):
        fragments = {27: "向上选择恢复出厂设置", 18: "向上提高亮度", 20: "对比度 0-100",
                     21: "响应时间标准或极快", 34: "使用本设备的工作温度为 0℃～35℃"}
        rows = [dict(index=i, pk=i, content=text, item_name=SCREEN, import_version="v",
                     source_chunk_id=str(i)) for i, text in fragments.items()]
        self.enterContext(patch.object(phase33_compare, "active", return_value=[("v", SCREEN, "fixture")]))
        self.enterContext(patch.object(phase33_compare, "backup", return_value=rows))


class Safety(check_p33_compare.Safety):
    def setUp(self):
        # 非法盲测组合必须在模型、检索和注册之前被拒绝。
        self.enterContext(patch.dict(sys.modules, torch=SimpleNamespace()))


class Isolation(unittest.TestCase):
    def test_compatible_grading_rejects_swapped_sources(self):
        self.assertIs(phase29_blind.assess, phase28_blind.assess)
        case, result, catalog = synthetic()
        self.assertTrue(phase29_blind.assess(case, result, catalog)["strict"])
        result["context_chunks"][0]["source_chunk_id"] = "c2"
        self.assertFalse(phase29_blind.assess(case, result, catalog)["strict"])

    def test_reused_source_or_body(self):
        rows = {i: dict(content=f"样本【{i}】", source_file_sha256="a" * 64) for i in range(24)}
        gold = [dict(pk=i, version="v", terms=[row["content"]]) for i, row in rows.items()]
        cases = [dict(kind="heading", gold=gold)]
        phase29_blind._isolated(cases, {"v": rows}, set(), set())
        with self.assertRaisesRegex(ValueError, "源文件重复"):
            phase29_blind._isolated(cases, {"v": rows}, {"a" * 64}, set())
        with self.assertRaisesRegex(ValueError, "正文重复"):
            phase29_blind._isolated(cases, {"v": rows}, set(), {phase29_blind.normalize(rows[1]["content"])})


if __name__ == "__main__":
    unittest.main()
