"""在临时客户内复测打印机原链路，并测试全库推荐与实库手册归属。"""
from pathlib import Path
import re

from app.recommendation.cards import load_cards, verified_cards
from check_printer_selection_live import main

CASES = [
    ("monitor","推荐可以调高度的 HDMI 和 DP 显示器",{"华为显示器 B3-271Q","华为显示器 B5-341W"}),
    ("pd","推荐 USB-C 供电的显示器",{"华为显示器 B7-281U"}),
    ("network","推荐带 RJ45 网口和 HDMI 的笔记本",{"华为擎云 G540","华为擎云 HM740"}),
    ("desktop","推荐双 HDMI 的台式机",{"华为擎云 B530","华为擎云 B730"}),
    ("tablet","推荐一台能分屏写笔记的平板",{"华为平板 C7","华为平板C5"}),
    ("router","推荐带无线和多 WAN 负载均衡的路由器",{"H3C NR-1200W"}),
    ("mijia","推荐米家接入网关",{"迅饶网关"}),
    ("cellular","推荐插 SIM 卡的网关",{"H3C LA2608 室内无线网关"}),
    ("bridge","推荐能接入无线设备的 Cable 网桥",{"Aolynk CB304n Cable 网桥"}),
    ("hub","推荐支持 QoS 的集中器",{"Aolynk CC 系列室内型 Cable 网络集中器"}),
    ("foil","推荐烫金机",{"HAK 180"}),
]


def suite(ask,wait,check,report):
    cards = load_cards()
    verified = verified_cards(cards)
    sources = {f"milvus:{s['pk']}":c["name"] for c in verified for s in c["specs"]}
    report["catalog"] = dict(count=len(cards),verified=len(verified),specs=sum(len(c["specs"]) for c in verified),
                             primary_keys=len(sources), categories=len({c["category"] for c in verified}))
    check("complete_live_catalog",len(cards)==len(verified)==81 and len(sources)>=150)

    def cited(r,expected):
        refs = r["citations"]
        names = [sources.get(c["evidence_id"]) for c in refs]
        seen = set()
        for line in r["answer"].split("\n\n"):
            ids = [int(n) for n in re.findall(r"\[(\d+)\]",line)]
            for n in ids:
                if not 1<=n<=len(names) or not names[n-1] or names[n-1] not in line:
                    return False
                seen.add(n)
        return (set(names)==expected and seen==set(range(1,len(refs)+1)) and
                all(c["source_type"]=="milvus" for c in refs) and r["status"]=="completed")

    for tag,q,names in CASES:
        r = ask("catalog-"+tag,q)
        check(tag,cited(r,names) and not r["memory_refs"] and "3,000" not in r["answer"])
    broad = ask("follow","推荐一台显示器")
    check("clarify_feature",not broad["citations"] and "HDMI" in broad["answer"] and "型号" not in broad["answer"])
    follow = ask("follow","要 HDMI 和 VGA，75Hz")
    check("reply_with_requirements",cited(follow,{"华为显示器 B3-211H"}))
    lack = ask("lack","推荐一台 4K 144Hz 的显示器")
    check("no_invented_resolution",not lack["citations"] and "缺少" in lack["answer"])
    version = ask("variant","推荐支持无线投屏的显示器")
    check("condition_preserved",cited(version,{"华为显示器 B7-281U"}) and "仅 HSN-CBA" in version["answer"])
    first = ask("store","我想要有VGA接口的显示器，显示器预算2500元")
    check("implicit_screen",bool(first["citations"]) and "2,500 元" in first["answer"] and "不能确认" in first["answer"])
    wait()
    next_ = ask("transfer","帮我推荐一台显示器")
    check("screen_cross_session","VGA" in next_["answer"] and len(next_["memory_refs"])==2 and
          all(m["cited"] for m in next_["memory_refs"]) and "2,500 元" in next_["answer"] and "[M1]" in next_["answer"])
    check("no_print_leak","3,000" not in next_["answer"] and "打印" not in next_["answer"])
    again = ask("transfer","所以有什么推荐")
    check("context_over_other_memory",again["citations"]==next_["citations"] and "VGA" in again["answer"])
    other = ask("mixed","所以有什么推荐")
    check("ambiguous_domains",not other["citations"] and "哪类产品" in other["answer"])
    printer = ask("mixed","打印机")
    check("category_reply",cited(printer,{"LJ2680DN","CS2610DNW"}) and "2,500 元" not in printer["answer"])
    exact = ask("hard","推荐有HDMI的显示器，必须4K")
    check("no_partial_for_must",not exact["citations"] and "硬性" in exact["answer"])
    focus = ask("work","推荐办公显示器，HDMI，能调高度，只按这次的需求推荐")
    check("temporary_override","优先看" in focus["answer"] and not focus["memory_refs"]
          and "2,500" not in focus["answer"] and cited(focus,{"华为显示器 B7-281U","华为显示器 B3-271Q"}))
    b = ask("b","显示器预算改成1800元")
    check("budget_corrected","已更正" in b["answer"])
    wait()
    recent = ask("latest","推荐一台显示器")
    check("new_budget_only","1,800 元" in recent["answer"] and "2,500" not in recent["answer"])
    check("forget_budget","已停用" in ask("b","忘记显示器预算")["answer"])
    wait()
    fresh = ask("latest","所以有什么推荐")
    check("no_resurrection","1,800" not in fresh["answer"] and "2,500" not in fresh["answer"] and
          "VGA" in fresh["answer"] and bool(fresh["citations"]))


if __name__=="__main__":
    main(suite,Path("outputs/catalog_selection_20261215"))
