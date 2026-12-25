"""从生效目录筛选，对候选按型号核验，再从已核实的规格构造推荐。"""
import re

from app.recommendation import printers
from app.query_process.tuning import current_query_tuning
from app.recommendation.cards import load_cards, verified_cards
from app.recommendation.requirements import ASK, FEATURES, recent, requirements, target
from workflow_logging import logger, log_step

# 没有说明书证明的性能不参与打分。办公、出差作为软偏好，只说明建议核查的接口。
EXTRAS = {
    "显示器": ("height","eye","usb_c","hdmi","dp","mic","vga","hz75"),
    "台式机": ("wired","dual_hdmi","dual_dp","vga","serial","hdmi","dp"),
    "笔记本": ("wired","hdmi","face","usb_c","finger","hidden","camera"),
    "平板": ("split","cast","collab","pen","ebook","eye"),
    "路由器": ("multiwan","vpn","wifi","qos","control","limit","mapping"),
    "网关": ("cellular","mijia"), "网桥": ("wired","wifi"),
    "网络集中器": ("qos",), "烫金设备": ("foil",),
}
WORK = {"显示器":("height","eye"),"笔记本":("camera","hdmi","wired"),
        "台式机":("wired","hdmi"),"平板":("split","collab")}


def rank(cards, category, values):
    """遍历全目录。硬条件取交集，配置受限项排后，排序相同时优先不同手册。"""
    required = {k for k in FEATURES if values.get(k)}
    preferred = WORK.get(category,()) if values.get("work") else ()
    if values.get("travel") and category=="笔记本":
        preferred = ("usb_c","face","finger")
    brand = values.get("brand")
    ordered = []
    for card in cards:
        if card["category"] != category or not card["specs"]:
            continue
        if brand and not card["name"].startswith({"华为":("华为","HUAWEI"),"H3C":("H3C",),
                                                   "Aolynk":("Aolynk",),"迅饶":("迅饶",)}.get(brand,())):
            continue
        tags = {t for s in card["specs"] for t in s["features"]}
        # 已核实的显示上限与需求冲突时，即使其他接口吻合也不列为备选。
        if "hz75" in tags and (values.get("?分辨率") or values.get("?高刷新率")):
            continue
        if not all(k in tags or k+"_variant" in tags for k in required):
            continue
        score = (len(required & tags), sum(1 for t in preferred if t in tags))
        ordered.append((score,card))
    ordered.sort(key=lambda pair:pair[1]["name"])
    ordered.sort(key=lambda pair:pair[0],reverse=True)
    seen, distinct, duplicate = set(), [], []
    for score,card in ordered:
        key = score,card["source"]
        (duplicate if key in seen else distinct).append((score,card))
        seen.add(key)
    return [c for _,c in sorted(distinct+duplicate,key=lambda pair:pair[0],reverse=True)]


def _details(card, keys, values, other):
    specs = card["specs"]
    chosen = [s for s in specs if any(t.removesuffix("_variant") in keys for t in s["features"])]
    tags = {t for s in chosen for t in s["features"]}
    others = {t for c in other for s in c["specs"] for t in s["features"]}
    category = card["category"]
    extras = EXTRAS[category]
    if values.get("work"):
        extras = WORK.get(category,()) + extras
    if values.get("travel"):
        extras = ("usb_c","face","finger") + extras
    # 额外列出一项有区分度的能力，只有有依据的规格才占用引用号。
    for t in sorted(extras,key=lambda tag:tag in others):
        if len(chosen)>=max(2,len(keys)+1):
            break
        if t in tags or values.get(t) is False:
            continue
        s = next((s for s in specs if t in s["features"]),None)
        if s and s not in chosen:
            chosen.append(s)
            tags.update(s["features"])
    return chosen


def _decision(rows, shown):
    """仅从已展示且无版本限制的差异给出选择理由。"""
    if len(rows)<2 or len(shown)!=len(rows):
        return ""
    for key,scenario in (
            ("pd","希望一根线同时传画面并给兼容笔记本供电"),
            ("height","需要调整屏幕高度"),("eye","经常阅读文档，想用护眼模式"),
            ("face","希望直接刷脸登录"),("hidden","希望不用时能收起摄像头"),
            ("wired","工位有网线，想直接接入"),("serial","还在使用串口设备"),
            ("vga","要继续用 VGA 设备"),("collab","要和兼容电脑协同办公"),
            ("ebook","主要用来读书"),("multiwan","有多条宽带线路"),("wifi","需要无线接入")):
        ids = [i for i,tags in enumerate(shown) if key in tags]
        if len(ids)==1 and not any(key+"_variant" in tags for tags in shown):
            i = ids[0]
            return f"如果{scenario}，优先看{rows[i]['name']} [{shown[i][key]}]。"
    if len({c["source"] for c in rows})==1:
        return "这几款共用同一份手册。仅凭以上条件无法区分优劣，建议再核对具体配置和报价。"
    return ""


def _category(facts, history):
    topic = printers.recent_topic(history)
    kind = target(topic)
    if kind:
        return kind
    if getattr(current_query_tuning(), "dialogue32", False) and printers.recent_needs(history):
        return "打印机"
    last = recent(history)
    previous = next((k for k in ASK if last.startswith(f"选{k}时，")),"")
    if previous:
        return previous
    if topic and re.search("耳机|手机|电脑|鼠标|空调|冰箱|配件|硒鼓|相机|电视|书籍",topic):
        return ""
    topics = {target(f["text"]) for f in facts if f["category"]=="buying_pref"} - {""}
    if len(topics)>1:
        return "multiple"
    if topics:
        return next(iter(topics))
    if any(f["category"]=="usage_env" and ("打印" in f["text"] or (
            getattr(current_query_tuning(), "dialogue32", False) and "月印" in f["text"])) for f in facts):
        return "打印机"
    return ""


@log_step
def reply(text, facts, mode, history=()):
    kind = _category(facts,history) if mode=="previous" else mode
    if not kind:
        return None
    if kind in ("打印机","printer","reply"):
        return printers.reply(text,facts,"printer" if mode=="打印机" else mode,history)
    used, citations, names = [], [], []

    def finish(body):
        logger.info("[catalog.reply] 品类=%s | 推荐=%d | 引用=%d | 客户条件=%d",
                    kind,len(names),len(citations),len(used))
        return body,used,citations,names

    if kind=="computer":
        return finish("你想选哪类产品？经常带着走可以看笔记本，固定工位可以看台式机。")
    if kind=="multiple":
        return finish("你想选哪类产品？有几类需求可以分别筛选，请先告诉我这次优先看哪一类。")

    header = f"选{kind}时，"
    last = recent(history)
    previous = printers.recent_topic(history) if mode=="previous" or last.startswith((header,"你想选哪类产品")) else ""
    reqs = requirements(text,kind,facts,previous)
    values = {k:c.value for k,c in reqs.items()}

    def attr(k):
        fact = reqs[k].fact
        if not fact:
            return ""
        ref = next((m for m in used if m["id"]==fact["id"]),None)
        if not ref:
            ref = {**fact,"marker":f"M{len(used)+1}"}
            used.append(ref)
        return f" [{ref['marker']}]"

    def budget():
        if "budget" not in values:
            return ""
        return f"\n\n你的预算是 {values['budget']:,} 元"+attr("budget")+"。手册没有当前报价，不能确认是否在预算内。"

    if values.get("brand") in {"其他","排除"}:
        return finish(header+"现有手册无法核实符合品牌要求的设备"+attr("brand")+"。是否接受其他品牌？"+budget())
    keys = [k for k in FEATURES if values.get(k)]
    gaps = [k for k,v in values.items() if k.startswith("?") and v]
    unknown = ""
    if gaps:
        unknown = "、".join(k[1:]+attr(k) for k in gaps)+"缺少可核实的规格，不能确认符合这部分要求。"
    if gaps and re.search("必须|硬性|不能低于|至少|一定要|不可少|只要",text):
        return finish(header+unknown+"如这些是硬性条件，暂时没有足够依据推荐具体型号。"+budget())
    if not keys and not (values.get("work") or values.get("travel")):
        return finish(header+unknown+ASK[kind]+budget())
    try:
        cards = load_cards()
        ranked = rank(cards,kind,values)
        logger.info("[catalog.rank] 全库=%d | 手册可匹配=%d | 条件数=%d",len(cards),len(ranked),len(keys))
        if not ranked:
            return finish(header+unknown+"暂未找到可同时核实以下条件的手册。"
                          +"、".join(FEATURES[k][0]+attr(k) for k in keys)+"。哪些条件可以放宽？"+budget())
        cap = 1 if re.search(r"只推荐一|只要一|就推荐一",text) else 3 if re.search("三款|3款",text) else 2
        rows = verified_cards(ranked,cap)
    except Exception as exc:
        logger.warning("[catalog.verify] 手册回读失败 | 类型=%s",type(exc).__name__)
        rows = []
    if not rows:
        return finish(header+"暂时核对不到对应版本的原始手册，无法可靠推荐。请稍后重试。")

    context = []
    if values.get("brand"):
        context.append(values["brand"]+attr("brand"))
    if values.get("travel"):
        context.append("移动办公"+attr("travel"))
    elif values.get("work"):
        context.append("日常办公"+attr("work"))
    context.extend(FEATURES[k][0]+attr(k) for k in keys)
    lines = [header+unknown+"按"+"、".join(context)+"筛选，"+("可先核对这些备选的其他功能。" if gaps else "建议先看下面的型号。")]
    refs, shown = {}, []
    for i,card in enumerate(rows,1):
        name = card["name"]
        details = _details(card,keys,values,[r for r in rows if r is not card])
        if not details:
            continue
        names.append(name)
        claims = []
        shown.append({})
        for spec in details:
            if spec["pk"] not in refs:
                citations.append(dict(evidence_id=f"milvus:{spec['pk']}",source_type="milvus",file_title=spec["title"]))
                refs[spec["pk"]]=len(citations)
            claims.append(spec["label"]+f" [{refs[spec['pk']]}]")
            shown[-1].update({t:refs[spec["pk"]] for t in spec["features"]})
        conditional = any(t.endswith("_variant") for s in details for t in s["features"])
        lines.append(f"{i}. {name}"+("（需确认版本）" if conditional else "")+"\n"+"。".join(claims)+"。")
    if decision := _decision(rows, shown):
        lines.append(decision)
    if values.get("travel"):
        lines.append("出差时可以优先核对充电方式和登录方式。重量与续航还需要单独确认。")
    return finish("\n\n".join(lines)+budget())
