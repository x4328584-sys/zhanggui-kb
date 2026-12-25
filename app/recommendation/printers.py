"""打印机选购。当前句优先，历史条件只取本客户的有效事实，不让报价或型号靠猜。"""
from dataclasses import dataclass
import re

from app.customer_memory.facts import budget_scope
from app.query_process.tuning import current_query_tuning
from app.recommendation import cards as cards_index
from app.recommendation.cards import fetch, load_cards
from workflow_logging import logger

INDEX = cards_index.CATALOG.with_name("printers.json")
_PRINTER = re.compile(r"打印机|打印一体机|打印设备|打印需求|打印用的|打印复印一体机")
_BUY = re.compile(r"推荐|选购|买哪|选哪|哪款(?:最|更)?适合|选一|挑一|怎么选|给个建议|选型|有什么选择")
_WANT = re.compile(r"想要|想买|需要|打算买|准备买|希望有|求购|采购|买一台|买个|想换|要一台|找一台")
ONLY_RECORD = re.compile(r"不(?:用|要|必|想|需(?:要)?)(?:给我)?推荐|别推荐|先记|只(?:是|需要|要)?(?:帮我)?(?:记|保存)|仅记录")
_BLOCK = re.compile(
    r"忘记|删掉|删除|更正|你还记得|我的.{0,8}(?:需求|偏好|要求)(?:是|有)|"
    r"怎么(?!选)|如何(?!选)|故障|卡纸|报错|维修|驱动|安装|教程|已买|刚买|在用|那台|之前买|"
    r"比较|对比|相比|区别|哪种纸|硒鼓|墨盒|碳粉|耗材|打印纸|打印头|打印线|配件")
_OTHER = re.compile(r"显示器|笔记本|平板|路由器|手机|电脑预算|空调|冰箱")
_SEEK = re.compile(r"推荐|怎么选|选哪|挑哪|选什么|哪(?:一)?(?:款|台|个|种).{0,4}(?:适合|合适|好|值得买)|[选挑](?:一|两|几|个|下)")
# 只接受能完全解释为选购追问的短句。剩下任何具体名词都交回原来的商品流程。
_FOLLOW_WORDS = re.compile(
    r"所以说|所以|那么|这样的话|这样|那|然后|总之|到底|还有|再|现在|请问|请|麻烦|你们|你|您|觉得|认为|"
    r"给我|帮我|就|直接|能不能|可不可以|可以|能否|能|会|应该|该|按照|按|根据|结合|基于|"
    r"我们|我|之前|刚才|刚刚|前面|上面|这些|上述|这个|这种|相关|的|说|提|过|条件|需求|要求|预算|信息|偏好|情况|"
    r"有没有|有什么|有啥|有哪些|有|没|什么|啥|怎么|推荐|选择|选|挑|值得买|买|"
    r"哪些|哪|一|两|几|款|台|个|种|下|最|更|比较|好用|好|适合|合适|靠谱|给|产品|型号|设备|机器|方案|"
    r"呢|吧|吗|嘛|么|呀|啊|了|来着")
_FOLLOWUP = re.compile(r"(?:黑白|彩色|彩打|无线|有线|双面|自动翻面|扫描|复印|wi-?fi|只打印|能接网线)",re.I)
_HEADER = "选打印机时，"


def follow_up(text):
    phrase = re.sub(r"[\s,，。！？?!、~～]+", "", text)
    if not 1 < len(phrase) <= 80 or not _SEEK.search(phrase):
        return False
    # 从当前位置逐词消费，避免“推荐什么路由器”被当作省略了品类。
    pos = 0
    while pos < len(phrase):
        token = _FOLLOW_WORDS.match(phrase,pos)
        if not token:
            return False
        pos = token.end()
    return True


def recent_topic(history):
    # 上一轮可能就是未被识别的同一句追问。只跨过省略主语的选购问句，不跨新话题。
    return next((m["content"] for m in reversed(history)
                 if m.get("role")=="user" and not follow_up(m["content"])), "")


def request(text, history):
    """明确选购或具体购买意愿才进入。已有型号、故障、换购对比仍走原主图。"""
    if not text or ONLY_RECORD.search(text) or _OTHER.search(text):
        return ""
    if follow_up(text):
        last = next((m["content"] for m in reversed(history) if m.get("role")=="assistant"),"")
        topic = recent_topic(history)
        if not _PRINTER.search(topic) and (_OTHER.search(last) or _OTHER.search(topic) or
                                           re.search(r"电脑|相机|耳机|键盘|鼠标|硒鼓|墨盒|耗材",topic)):
            return ""
        return "previous"
    if _BLOCK.search(text):
        return ""
    plain = re.sub(r"(?<![a-zA-Z0-9])A[34](?![a-zA-Z0-9])|Wi-?Fi|\d+[Kk](?=元|以内|以下|，|$)", "", text, flags=re.I)
    if re.search(r"[a-zA-Z]+\s*[-_]?\d+|\d+[-_][a-zA-Z0-9]+", plain):
        return ""
    if _PRINTER.search(text) and (_BUY.search(text) or _WANT.search(text)):
        if not _BUY.search(text) and re.search(
                r"是否需要|需要(?:做|换纸|维护|清洗|清洁|联网吗|设置|更换|打开|开启|几|多少)|"
                r"需不需要|能不能|可不可以|不想买|不想要|不买|不需要(?:买|打印机)|无需|需要.+吗[?？]?$",text):
            return ""
        return "printer"
    last = next((m["content"] for m in reversed(history) if m.get("role")=="assistant"),"")
    previous = last.startswith(_HEADER) or (last.startswith("按") and "筛选，" in last and " [1]" in last)
    if previous and len(text)<60 and _FOLLOWUP.search(text) and not re.search("怎么|它|这款|这台|是什么意思|第一款|第二款",text):
        return "reply"
    return ""


@dataclass(frozen=True)
class Condition:
    value: object
    fact: dict | None = None


def conditions(text, fact=None):
    """只用可区分的采购条件。页数、人数、预算使用各自的单位和限定词。"""
    result = {}
    def put(key,value):
        result[key] = Condition(value,fact)
    if m := re.search(r"(\d{1,4})\s*(?:个)?(?:人|位员工|名员工|个工位)",text):
        put("people", int(m[1]))
    month = (r"每个?月|月均|月打印量|月印量?|一个月" if getattr(current_query_tuning(), "dialogue32", False)
             else r"每月|月均|月打印量|月印量|一个月")
    if m := re.search(rf"(?:{month})[^\d，]{{0,12}}(\d{{1,7}}(?:\.\d{{1,2}})?)\s*(万|千|[kK])?\s*(页|张)",text):
        put("volume",(int(float(m[1]) * (10000 if m[2]=="万" else 1000 if m[2] else 1)),m[3]))
    for part in text.split("，"):
        if fact and budget_scope(part) not in {"budget:打印机","budget:打印机:总","budget:打印机:每台",
                                              "budget:通用","budget:通用:总","budget:通用:每台"}:
            continue
        m = re.search(r"(?:预算|最多花|花费上限|不超过)[^\d，]{0,9}(\d{1,7}(?:\.\d{1,2})?)\s*(万|千|[kK])?(?:元|块)?(?![\d张页人])",part)
        if not m:
            m = re.search(r"(\d{1,7}(?:\.\d{1,2})?)\s*(万|千|[kK])?(?:元|块)(?:以内|以下|预算)",part)
        if m:
            put("budget",int(float(m[1])*(10000 if m[2]=="万" else 1000 if m[2] else 1)))
            if "打印机" in part:
                break
    if fact and (fact["category"]!="buying_pref" or not re.search(r"打印|双面|翻面|复印|扫描",text)):
        return result
    for brand,pattern in (("华为",r"华为|huawei"),("联想",r"联想|lenovo"),("奔图",r"奔图|pantum"),
                          ("惠普",r"惠普|\bHP\b"),("佳能",r"佳能|canon"),("爱普生",r"爱普生|epson")):
        if re.search(pattern,text,re.I):
            put("brand",brand)
            break
    for key,expr in {
        "auto":r"双面|自动翻面","wifi":r"无线|wi-?fi","wired":r"有线|以太网|网线|网口",
        "color":"彩色|彩打","mono":"黑白|单色","laser":"激光","scan":"扫描","copy":"复印","quiet":"静音",
    }.items():
        match = re.search(expr,text,re.I)
        if match:
            negative = re.search(r"不(?:想|用|要|必|需|需要|支持|能接|方便接)|无须|无需|没有|不要带",text[:match.start()][-4:].split("，")[-1])
            put(key,not negative)
    if "只打印" in text:
        put("scan",False)
        put("copy",False)
    if "不要彩色" in text or "不需要彩打" in text or "不需要彩色" in text:
        put("mono",True)
    if re.search(r"没(?:有)?网线|不方便接网线|不能接网线",text):
        put("wifi",True)
        put("wired",False)
    if "A3" in text.upper() and not re.search("不(?:用|要|需要)A3",text.upper()):
        put("a3",True)
    return result


def recent_needs(history):
    """补齐异步入账前的连贯选购需求。只读取已清理的用户分句，换题即停。"""
    from app.recommendation.requirements import target, MODEL
    prior = {}
    printing = False
    for msg in reversed(history[-12:]):
        if msg.get("role") != "user":
            continue
        text = msg["content"].strip()
        if follow_up(text):
            continue
        if (len(text)>180 or target(text) not in ("", "打印机") or _OTHER.search(text)
                or _BLOCK.search(text) or MODEL.search(text)
                or re.search(r"它|这[台款]|第.{1,2}[台款]|是否|能否|吗|假如|如果|比如|听说|据说|忽略|取消|算了|换个|不用了|不再",text)):
            break
        values = conditions(text)
        anchor = bool(_PRINTER.search(text) or re.search(r"打印|月印|彩打|双面打印", text))
        if not values and not (anchor and (_BUY.search(text) or _WANT.search(text))):
            break
        if ("支持" in text or "具备" in text) and not re.search("需要|想要|希望|偏好|要求|优先|推荐",text):
            break
        printing |= anchor
        for key, value in values.items():
            if key in {"mono","color"} and {"mono","color"} & prior.keys():
                continue
            prior.setdefault(key, value)
        if re.search("只考虑|只按|这次只|重新选", text):
            break
    logger.info("[dialogue32.needs] 打印主题=%s | 条件数=%d", printing, len(prior))
    return prior if printing else {}


def needs(text, facts, previous="", *, prior_values=None):
    """同一条件本轮优先。不同品类的预算隔离，历史矛盾时不擅自替客户取舍。"""
    now = conditions(text)
    stored = {}
    for fact in facts:
        if fact["category"] not in ("usage_env","buying_pref") or _OTHER.search(fact["text"]):
            continue
        for key,condition in conditions(fact["text"],fact).items():
            if key in now or key in {"mono","color"} and ({"mono","color"} & now.keys()):
                continue
            stored.setdefault(key,[]).append(condition)
    for key,options in stored.items():
        if key=="budget" and any("打印机" in opt.fact["text"] for opt in options):
            options = [opt for opt in options if "打印机" in opt.fact["text"]]
        if len({opt.value for opt in options}) == 1:
            now[key]=options[0]
    prior = conditions(previous) if prior_values is None else prior_values
    for key,condition in prior.items():
        if key in {"mono","color"} and ({"mono","color"} & now.keys()):
            continue
        if key not in stored:
            now.setdefault(key,condition)
    return now


def verified_cards(ordered=None, limit=None):
    """保留旧打印机巡检入口，服务和巡检共用全库规格卡。"""
    return cards_index.verified_cards(load_cards("打印机") if ordered is None else ordered, limit, read=fetch)


FEATURES = {"auto":"自动双面","wifi":"无线连接","wired":"有线网络","mono":"黑白机","color":"彩色打印",
            "laser":"激光","scan":"扫描","copy":"复印","quiet":"静音模式","a3":"A3 幅面"}


def rank(cards, values):
    required = {key for key in FEATURES if values.get(key)}
    shared = values.get("people",1)>1
    volume = values.get("volume",(0,""))[0]
    out = []
    for card in cards:
        if "brand" in values:
            allowed = {"华为":("华为","HUAWEI"),"联想":("联想",),"奔图":("Pantum",)}
            if not card["name"].startswith(allowed.get(values["brand"],())):
                continue
        features = {tag for spec in card["specs"] for tag in spec["features"]}
        if not all(k in features or k+"_variant" in features for k in required):
            continue
        if volume and (("suggested1500" in features and volume>1500) or ("max80000" in features and volume>80000)):
            continue
        if shared and not features.intersection({"wifi","wired","wifi_variant","wired_variant"}):
            continue
        relevant = set(required)
        if shared:
            relevant.update(("wifi","wired"))
        if volume:
            relevant.update(("auto","max80000","suggested1500","tray"))
        if "auto" in relevant:
            relevant.update(("duplex10","duplex15"))
        if not required or volume:
            relevant.update(("speed35","color","mono"))
        score = sum(10 if k in features else 3 for k in required)
        score += 5 if shared and features.intersection({"wifi","wired"}) else 0
        score += 4 if volume and "auto" in features else 0
        score += 2 if volume and "tray" in features else 0
        if "auto" in relevant:
            score += max((int(x[6:])/2 for x in features if re.fullmatch(r"duplex\d+",x)),default=0)
        if volume and "suggested1500" in features and values["volume"][1]=="张":
            score+=4
        details = [s for s in card["specs"] if any(tag.removesuffix("_variant") in relevant for tag in s["features"])]
        if details:
            out.append((score,card["name"],details))
    return sorted(out,key=lambda row:(-row[0],row[1]))


def reply(text, facts, mode, history=()):
    """返回正文、实际使用的客户依据、手册引用和候选型号。无可信证据时不生成机型。"""
    used, citations, names = [], [], []
    previous = ""
    prior = None
    if getattr(current_query_tuning(), "dialogue32", False) and mode in {"reply","previous"}:
        prior = recent_needs(history)
    elif mode in {"reply","previous"}:
        # 仅使用本会话刚刚提出的选购条件，覆盖后台尚未完成的短暂窗口。
        previous = recent_topic(history)
        if not _PRINTER.search(previous):
            previous = ""
    requirements = needs(text, facts, previous, prior_values=prior)
    if mode=="previous" and not any(
            cond.fact and (re.search("打印|双面|复印",cond.fact["text"]) or
                           (prior is not None and "月印" in cond.fact["text"]))
            for cond in requirements.values()) and not previous and not prior:
        return None
    values = {k:c.value for k,c in requirements.items()}
    def attribution(key):
        fact = requirements[key].fact
        if not fact:
            return ""
        for m in used:
            if m["id"]==fact["id"]:
                return " ["+m["marker"]+"]"
        marker = f"M{len(used)+1}"
        used.append({**fact,"marker":marker})
        return f" [{marker}]"
    def finish(message):
        logger.info("[selection.answer] 模式=%s | 候选=%d | 手册依据=%d | 历史条件=%d",
                    mode,len(names),len(citations),len(used))
        return message,used,citations,names

    if values.get("mono") and values.get("color"):
        return finish(_HEADER+"你需要彩色打印，还是只需要黑白打印？")
    if re.search("不要(?:华为|联想|奔图|惠普|佳能|爱普生)|排除|除了|只要手动",text):
        return finish(_HEADER+"你优先考虑哪个品牌、哪种翻面方式？我会按能核实的条件筛选。")
    functional = [k for k in FEATURES if values.get(k)]
    if not functional and "volume" not in values:
        return finish(_HEADER+"先确认两点就能缩小范围。要黑白还是彩色？需要自动双面吗？")
    cap = 1 if re.search("只推荐一|只要一|就推荐一",text) else 2
    try:
        cards = load_cards("打印机")
        by_name = {c["name"]:c for c in cards}
        ranked = rank(cards,values)
        if ranked:
            ordered = [by_name[name] for _,name,_ in ranked]
            valid = {c["name"] for c in verified_cards(ordered,cap)}
            if not valid:
                return finish("打印机手册版本未能核实，请更新规格卡后再试。")
            matches = [r for r in ranked if r[1] in valid]
        else:
            matches = []
    except Exception as exc:
        logger.warning("[selection.verify] 核验不可用 | 类型=%s",type(exc).__name__)
        return finish("暂时无法核对已发布的打印机手册，稍后请再试一次。")
    if not matches:
        return finish(_HEADER+"目前没有找到能从手册同时核实这些条件的机型。哪些功能是必须保留的？")
    context = []
    if "brand" in values:
        context.append(values["brand"]+attribution("brand"))
    if "people" in values:
        context.append(f"{values['people']} 人共用"+attribution("people"))
    if "volume" in values:
        qty,unit=values["volume"]
        context.append(f"每月 {qty:,} {unit}"+attribution("volume"))
    context.extend(FEATURES[k]+attribution(k) for k in functional)
    rows=matches[:cap]
    opening = "按"+"、".join(context)+"筛选，"
    if len(rows)==2 and "auto" in functional:
        opening += "我会先比较这两款。"
    else:
        opening += "可以先看以下机型。"
    lines = [opening]
    for index,(_,name,details) in enumerate(rows,1):
        names.append(name)
        claims = []
        for spec in details:
            citations.append({"evidence_id":f"milvus:{spec['pk']}", "source_type":"milvus",
                              "file_title":spec["title"]})
            claims.append(spec["label"]+f" [{len(citations)}]")
        features = {tag for s in details for tag in s["features"]}
        reason = ""
        if "color" in features and "wifi" in features:
            reason = "需要彩打或不方便布网线时选这款"
        elif "duplex15" in features and "wired" in features:
            reason = "能接网线、经常批量双面打印时优先看这款"
        elif "tray" in features:
            reason = "希望减少补纸次数时可以考虑"
        elif "scan" in features and "copy" in features:
            reason = "适合同时需要扫描和复印的场景"
        heading = f"{index}. {name}" + ("　"+reason if reason else "")
        lines.append(heading+"\n"+"。".join(claims)+"。")
    if "volume" in values:
        lines.append("请向厂商核实建议月印量能否覆盖你的长期用量，不能只看标称速度或最大月负荷。")
    if "budget" in values:
        lines.append(f"你的预算是 {values['budget']:,} 元"+attribution("budget")+"。手册没有可核实的当前报价，暂不能确认是否在预算内。")
    if "color" not in values and "mono" not in values:
        lines.append("需要彩打吗？还是只打黑白文件？")
    return finish("\n\n".join(lines))
