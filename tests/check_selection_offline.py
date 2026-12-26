"""用仓内审定的规格规则合成两份索引，不打开本机已发布商品卡或手册备份。"""
import hashlib
import itertools
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.recommendation import cards, printers
from app.tool import build_printer_cards
from app.tool.catalog_specs import SPECS


def write_indexes(directory):
    ids = itertools.count(1)
    catalog = []
    for i, (name, (category, rules)) in enumerate(sorted(SPECS.items()), 1):
        version = f"version-{i}"
        # 两款双 HDMI 台式机共用一份虚构手册，保留去重和选型提示的测试场景。
        shared = any("dual_hdmi" in tags.split() for _, tags, _ in rules)
        source = hashlib.sha256(("shared" if shared else version).encode()).hexdigest()
        chunks = [dict(pk=next(ids), source_chunk_id=f"chunk-{j}", item_name=name,
                       import_version=version, file_title=f"manual-{i}",
                       source_file_sha256=source,
                       content="；".join(anchors)) for j, (anchors, _, _) in enumerate(rules)]
        with patch.object(build_printer_cards, "read", return_value={"chunks": chunks}):
            card = build_printer_cards.compile_card(version, name, None, rules)
        catalog.append(dict(card, category=category))
    index = directory / "catalog.json"
    subset = directory / "printers.json"
    index.write_text(json.dumps(dict(schema=1, catalog_size=len(catalog), cards=catalog)), encoding="utf8")
    subset.write_text(json.dumps(dict(cards=[c for c in catalog if c["category"] == "打印机"])), encoding="utf8")
    return index, subset


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        index, subset = write_indexes(Path(directory))
        # 两个专项在导入时就读索引，替身必须先于导入且覆盖后续回读。
        with patch.object(cards, "CATALOG", index), patch.object(printers, "INDEX", subset):
            from check_catalog import Catalog
            from check_printer_selection import Selection

            unittest.main()
