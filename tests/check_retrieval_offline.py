"""只导入已核验的合成用例类。四个原入口仍分别运行完整的模型、封存和原文检查。"""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from check_p29_gate import Thresholds
from check_p30_independent import TestScoring
from check_rerank_tuning import RerankRules
from check_retrieval_eval import Dataset, Metrics


if __name__ == "__main__":
    unittest.main()
