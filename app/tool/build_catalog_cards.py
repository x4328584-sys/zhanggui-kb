"""将当前生效手册编译为本机可直接查询的选型目录，不改写发布库或客户数据。"""
import argparse
from collections import Counter
import csv
from datetime import datetime
import json
import os
from pathlib import Path

from dotenv import dotenv_values
from deploy.recovery.catalog import ROOT, snapshot
from app.tool.build_printer_cards import compile_card
from app.tool.catalog_specs import SPECS

TARGET = ROOT / ".local/selection/catalog.json"


def build():
    env = dotenv_values(ROOT/".env")
    rows = sorted(snapshot(env), key=lambda r: r[1])
    cards = []
    for i,(version,name,path) in enumerate(rows,1):
        if name not in SPECS:
            cards.append(dict(name=name, version=version, category="待审", specs=[]))
            continue
        category, rules = SPECS[name]
        cards.append(dict(category=category, **compile_card(version, name, path, rules)))
        if i%10 == 0:
            print(f"已定位 {i}/{len(rows)}",flush=True)
    if not cards or len({c["name"] for c in cards}) != len(rows) or rows != sorted(snapshot(env),key=lambda r:r[1]):
        raise ValueError("构建期间目录发生变化或名称不唯一")
    return dict(schema=1, built_at=datetime.now().astimezone().isoformat(timespec="seconds"),
                catalog_size=len(rows), cards=cards)


def export(idx, folder):
    folder.mkdir(parents=True, exist_ok=True)
    cards = idx["cards"]
    with (folder/"商品规格卡.csv").open("w",newline="",encoding="utf-8-sig") as stream:
        writer = csv.writer(stream)
        writer.writerow(["目录名称","品类","已核验的规格及限制","手册证据主键（与规格顺序对应）","发布版本"])
        for c in cards:
            writer.writerow([c["name"], c["category"], "\n".join(s["label"] for s in c["specs"]),
                             "\n".join(str(s["pk"]) for s in c["specs"]), c["version"]])
    summary = dict(built_at=idx["built_at"],catalog_size=len(cards), categories=Counter(c["category"] for c in cards),
                   reviewed=sum(bool(c["specs"]) for c in cards),specs=sum(len(c["specs"]) for c in cards),
                   distinct_chunks=len({s["pk"] for c in cards for s in c["specs"]}))
    (folder/"coverage.json").write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding="utf8")
    print(summary)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--report",type=Path,default=ROOT/"outputs"/"catalog")
    args = parser.parse_args()
    idx = build()
    export(idx, args.report)
    TARGET.parent.mkdir(parents=True,exist_ok=True)
    tmp = TARGET.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(idx,ensure_ascii=False,indent=2),encoding="utf8")
    os.replace(tmp,TARGET)
    print("选型目录已更新",TARGET)


if __name__=="__main__":
    main()
