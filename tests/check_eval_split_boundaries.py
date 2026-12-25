"""离线切分对照的回归测试。"""

import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kb.eval.compare_split import compare_split


class SplitEvidenceTest(unittest.TestCase):
    def test_counts_the_annotated_occurrence_and_rejects_changed_source(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "new.md"
            # 第一个同文短句完整；标注指定的是第二次出现且可能跨片的位置。
            source.write_bytes(("# 一\r\n\r\n甲。乙\r\n\r\n# 二\r\n\r\n"
                                + "甲" * 400 + "。" + "乙" * 400 + "。\r\n").encode())
            data = {"source_path": source.name, "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                    "item_name": "样例", "cases": [{"row": 1, "evidence": [{"line": 7, "quote": "甲。乙"}]},
                                                 {"row": 2, "evidence": [{"line": 3, "quote": "甲。乙"}]}]}
            evidence = root / "evidence.json"
            evidence.write_text(json.dumps(data), encoding="utf-8")
            baseline, small = compare_split(evidence, root=root)["results"]
            self.assertEqual((baseline["retained_quotes"], baseline["fully_retained_cases"]), (2, 2))
            self.assertEqual((small["retained_quotes"], small["fully_retained_cases"]), (1, 1))
            self.assertEqual(small["incomplete_rows"], [1])
            evidence.write_text(json.dumps(dict(data, source_sha256="0" * 64)), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "摘要"):
                compare_split(evidence, root=root)


if __name__ == "__main__":
    unittest.main()
