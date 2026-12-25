"""选型条件仅用于本地筛选。显式品类限定历史事实的作用域。"""
import re

from app.recommendation import printers
from app.recommendation.printers import Condition

CATEGORIES = {
    "显示器": r"显示器|显示屏|外接屏|电脑屏幕|显示屏幕",
    "笔记本": r"笔记本(?:电脑)?|轻薄本|商务本|手提电脑|MateBook",
    "台式机": r"台式(?:机|电脑|计算机)?|电脑主机|台机|MateStation",
    "平板": r"平板(?:电脑)?|平板机",
    "路由器": r"路由器?|无线路由",
    "网关": r"网关",
    "网桥": r"网桥",
    "网络集中器": r"(?:网络)?集中器",
    "烫金设备": r"烫金(?:机|设备|转印|膜转印)",
    "打印机": r"打印机|打印设备|打印(?:复印)?一体机|打印需求|双面打印|彩打|黑白打印",
}
TOPIC = re.compile("|".join(f"(?P<{k}>{p})" for k,p in CATEGORIES.items()),re.I)
ASK = {
    "显示器":"电脑用 HDMI、DP 还是 USB-C 连接？需要升降支架吗？",
    "笔记本":"需要直连网线或 HDMI 吗？平时是否经常开视频会议？",
    "台式机":"要接哪种显示接口？还需要串口或有线网络吗？",
    "平板":"主要是阅读、手写笔记，还是分屏办公或投屏演示？",
    "路由器":"是否需要无线接入？有双宽带或 VPN 的需求吗？",
    "网关":"主要用于米家设备接入，还是通过 SIM 卡接入移动网络？",
    "网桥":"需要在 Cable 网络下接入无线设备吗？",
    "网络集中器":"需要管理 Cable 子端口或做 QoS 配置吗？",
    "烫金设备":"需要做烫金膜转印吗？",
}
# 搜索词、展示名称、适用品类。规格卡没列出的性能不从型号推算。
PC = ("笔记本","台式机")
SCREEN = ("显示器",*PC)
NET = ("路由器","网关","网桥")
FEATURES = {
    "dual_hdmi": ("双 HDMI", r"双\s*HDMI|(?:2|两)个?\s*HDMI", SCREEN),
    "dual_dp": ("双 DP", r"双\s*DP|(?:2|两)个?\s*DP", SCREEN),
    "hdmi": ("HDMI", "HDMI", SCREEN),
    "mini_dp": ("Mini DP", r"mini\s*DP", SCREEN),
    "dp": ("DP", r"(?<![a-z])DP(?![a-z])|DisplayPort", SCREEN),
    "vga": ("VGA", "VGA", SCREEN),
    "usb_c": ("USB-C", r"USB[\s-]?C|Type[\s-]?C|一线通", SCREEN),
    "pd": ("USB-C 供电", r"PD(?:协议|充电|供电)?|反向充电|给.*?充电|一线通|给笔记本供电|(?:USB[\s-]?C|Type[\s-]?C)\s*(?:接口)?(?:能)?(?:充电|供电)", ("显示器",)),
    "eye": ("护眼模式", "护眼|低蓝光模式", ("显示器","平板")),
    "height": ("高度调节", "升降|调高|可调高度|高度调节|调节高度|上下调节", ("显示器",)),
    "fhd": ("1080p", r"1080[pP]?|全高清|FHD", ("显示器",)),
    "hz75": ("75 Hz", r"75\s*(?:hz|赫兹)", ("显示器",)),
    "mic": ("麦克风", "麦克风|话筒|收音", ("显示器",)),
    "cast": ("无线投屏", "无线投屏|投屏|投到大屏|无线投影",("显示器","平板")),
    "split": ("分屏", "分屏|多窗口|多窗|多任务", ("平板",)),
    "pen": ("手写笔", "手写|用笔记|写笔记|做笔记|触控笔|画画", ("平板",)),
    "collab": ("多屏协同", "多屏协同|电脑协同|跨屏协同", ("平板",)),
    "ebook": ("电子书模式", "电子书|读书|阅读|看书", ("平板",)),
    "serial": ("串口", "串口|串行打印机", ("台式机",)),
    "camera": ("摄像头", "摄像头|视频会议|视频交流|开视频", ("笔记本",)),
    "hidden": ("隐藏式摄像头", "隐藏式?摄像头|弹出式?摄像头|摄像头.{0,3}隐藏", ("笔记本",)),
    "finger": ("指纹电源键", "指纹", ("笔记本",)),
    "face": ("人脸登录", "人脸|刷脸", ("笔记本",)),
    "wired": ("有线网络", "网线|网口|有线网络|有线接入|以太网|内网直连|RJ-?45", (*PC,"网桥")),
    "wifi": ("无线接入", "无线|wi-?fi|无线路由", NET),
    "vpn": ("IPsec VPN", "VPN|IPsec", ("路由器",)),
    "l2tp": ("L2TP", "L2TP", ("路由器",)),
    "multiwan": ("多 WAN", r"(?:双|两条|两路|多条?|多个|2个?)\s*(?:WAN|外网|宽带|线路)|双线|负载均衡", ("路由器",)),
    "balance": ("负载均衡", "负载均衡", ("路由器",)),
    "limit": ("带宽或流量限制", "带宽限速|限速|流量限制|限制流量", ("路由器",)),
    "control": ("上网行为管理", "行为管理|上网管理|上网行为|应用控制", ("路由器",)),
    "mapping": ("端口映射", "端口映射|虚拟服务器", ("路由器",)),
    "qos": ("QoS", "QoS|服务质量", ("路由器","网络集中器")),
    "cellular": ("移动网络接入", "SIM卡?|4G|3G|移动网络|插卡", ("网关",)),
    "mijia": ("米家接入", "米家|小米|绿米", ("网关",)),
    "cable": ("Cable 网络", "Cable|有线电视|同轴", ("网桥","网络集中器")),
    "foil": ("烫金膜转印", "烫金", ("烫金设备",)),
}
UNVERIFIED = {
    "分辨率":r"(?<!\d)[248]\s*K(?![元块]|以内|以下|预算)|1440p|2160p|超高清",
    "尺寸":r"\d+(?:\.\d+)?\s*(?:英寸|寸)|大屏幕",
    "高刷新率":r"(?<!\d)(?:[89]\d|[1-9]\d{2})\s*(?:Hz|赫兹)|高刷",
    "重量":r"轻薄|重量|便携|轻一点|公斤|千克|kg",
    "续航":r"续航|电池|待机时长",
    "硬件配置":r"内存|硬盘|处理器|CPU|显卡|独显|大容量|[1-9]\d+\s*(?:GB?|TB?)(?![a-z])|酷睿|锐龙",
    "触控屏":r"触屏|触控屏|触摸屏",
    "无线标准":r"Wi-?Fi\s*[567]|双频|三频|5G网络",
    "网络性能":r"万兆|千兆|覆盖|带机量|穿墙|带宽\d|带\d+人",
    "VPN 类型":r"SSL\s*VPN|OpenVPN|WireGuard|PPTP",
    "接口版本":r"(?:HDMI|DP|USB)\s*[1-4]\.\d",
    "扬声器":r"音响|音箱|扬声器",
    "摄像头配置":r"内置摄像头|带摄像头",
    "功率":r"\d+\s*(?:瓦|W)",
    "旋转竖屏":r"竖屏|旋转",
    "色彩表现":r"色域|色准|修图|专业绘图",
    "游戏性能":r"游戏|电竞|高性能",
}
BRANDS = {"华为":"华为|Huawei|MateBook|MateStation|擎云","H3C":"华三|H3C",
          "迅饶":"迅饶","Aolynk":"Aolynk","其他":"戴尔|惠普|联想|小新|苹果|MacBook|华硕|宏碁|三星|ThinkPad|Dell|小米(?!设备|产品)"}
NO = re.compile(r"不(?:想要|需要|用|想|要|必|需|考虑|支持|带)|不要带|无需|无须|排除|别带|不能有")
MODEL = re.compile(r"[a-z]{1,8}[-_]?\d{2,}[a-z\d-]*|[a-z]\d+-\d+|\d+[-_]\d+[a-z]", re.I)
BUY = re.compile(r"推荐|采购|选购|挑选|选型|买哪|选哪|怎么选|如何选|哪款|适合我|帮(?:我|忙)[选挑]|给个建议|配一?台|挑一|选一")
WANT = re.compile(r"想要|想买|打算买|准备买|希望有|求购|想换|要一台|买一?台|买个|需要(?!做|安装|更换|设置|升级|连接|开通|维修|多少)")
BLOCK = re.compile(r"忘记|清除|删除|更正|你还记得|我的.{0,8}(?:需求|偏好|要求)(?:是|有)|怎么(?!选)|如何(?!选)|故障|报错|维修|安装|驱动|设置方法|教程|已买|刚买|在用|那台|之前买|对比|相比|区别|上一款|第一款|第二款|这[台款个]|配件|不要推荐|不想买|不想要|不需要买|能不能|是否需要|需不需要|建议零售价")


def categories(text):
    return list(dict.fromkeys(m.lastgroup for m in TOPIC.finditer(text)))


def target(text):
    kinds = categories(text)
    if len(kinds) <= 1:
        return next(iter(kinds),"")
    # 目标品类和要连接的已有设备分开，多个明确采购目标不能混在一组条件内。
    if "笔记本" in kinds and re.search(r"(?:能接|外接|连接|接两台)显示器的笔记本|(?:买|推荐)(?:一台)?笔记本.{0,5}(?:外接|连接)显示器",text):
        return "笔记本"
    if "显示器" in kinds and re.search(r"外接(?:一台)?显示器|给笔记本(?:充电|供电)|笔记本(?:用的|用|外接)|显示器接笔记本",text):
        return "显示器"
    if "平板" in kinds and re.search(r"平板.{0,12}协同|协同.{0,12}平板",text):
        return "平板"
    if "台式机" in kinds and "串行打印机" in text:
        return "台式机"
    return "multiple"


def recent(history):
    return next((m["content"] for m in reversed(history) if m.get("role")=="assistant"),"")


def requested_features(text, category):
    result = {}
    for key,(_,pattern,kinds) in FEATURES.items():
        if category not in kinds:
            continue
        for m in re.finditer(pattern,text,re.I):
            before = re.split(r"[、,，。]|但是|但是要|改用|改成",text[:m.start()])[-1][-5:]
            result[key] = not NO.search(before)
    for specific,general in (("dual_hdmi","hdmi"),("dual_dp","dp"),("mini_dp","dp"),("l2tp","vpn"),("hidden","camera")):
        if specific in result:
            result.pop(general,None)
    return result


def request(text, history):
    """短追问复用上一轮需求，原有型号比较、已购咨询、记录操作不进入选型。"""
    if not text or printers.ONLY_RECORD.search(text):
        return ""
    if printers.follow_up(text):
        return "previous"
    if BLOCK.search(text):
        return ""
    kind = target(text)
    if kind=="打印机" and recent(history).startswith("你想选哪类产品") and not MODEL.search(text):
        return "printer"
    if kind == "打印机":
        return printers.request(text,history)
    if MODEL.search(re.sub(r"RJ-?45|L2TP|H3C|Wi-?Fi|HDMI\d+|A[34]|FHD|USB-?C","",text,flags=re.I)):
        return ""
    if kind:
        if BUY.search(text) or (WANT.search(text) and not re.search(r"吗|呢|[?？]|不需要(?:一台)?"+kind,text)):
            return kind
        if recent(history).startswith(("你想选哪类产品",f"选{kind}时，")) and (
                text.strip("。?!？") == kind or requested_features(text,kind)):
            return kind
        return ""
    if "电脑" in text and (BUY.search(text) or WANT.search(text)):
        return "computer"
    last = recent(history)
    if len(text)<=90 and not re.search("这款|这台|它|第[一二三123]|什么意思|充电器|硒鼓|耳机|键盘|手机|耳麦|鼠标",text):
        for cat in ASK:
            if last.startswith(f"选{cat}时，") and (requested_features(text,cat) or "预算" in text):
                return cat
    return printers.request(text,history)


def requirements(text, category, facts, previous=""):
    """当轮条件覆盖历史。只读取同类客户需求和明确可用的办公环境。"""
    def parse(sentence,fact=None):
        out = {k:Condition(v,fact) for k,v in requested_features(sentence,category).items()}
        for brand, pattern in BRANDS.items():
            m = re.search(pattern,sentence,re.I)
            if m and not (brand=="其他" and category=="网关" and "小米" in sentence):
                out["brand"]=Condition("排除" if NO.search(sentence[max(0,m.start()-6):m.start()]) else brand,fact)
                break
        # 不从页数、投屏尺寸、频率、带宽推算花费。
        # “重量不超过 1.5 kg”及“尺寸不超过 27 英寸”均不是金额。
        budget = printers.conditions(re.sub(
            r"不超过(?=\s*\d+(?:\.\d+)?\s*(?:kg|克|千克|公斤|英?寸|hz|米|瓦|W|GB))","",sentence,flags=re.I)).get("budget")
        if budget:
            out["budget"] = Condition(budget.value,fact)
        for name,pattern in UNVERIFIED.items():
            if name=="摄像头配置" and category=="笔记本":
                continue
            for m in re.finditer(pattern,sentence,re.I):
                before=sentence[:m.start()].split("，")[-1]
                if re.search("预算[约为是 ]*$",before) and name=="分辨率" and "k" in m[0].lower():
                    continue
                out["?"+name]=Condition(not NO.search(before[-5:]),fact)
        if category=="笔记本" and re.search("经常出差|移动办公|常出差",sentence):
            out["travel"]=Condition(True,fact)
        if "办公" in sentence and category in (*SCREEN,"平板"):
            out["work"]=Condition(True,fact)
        return out
    now = parse(text)
    isolated = bool(re.search("只要|只看|只考虑|只按|不参考之前|忽略之前",text))
    if isolated:
        return now
    stored = {}
    for f in facts:
        if f["category"] not in {"buying_pref","usage_env"}:
            continue
        value = f["text"]
        subject = target(value)
        if not subject:
            if f["category"]!="usage_env" or category!="笔记本" or not re.search("视频会议|经常出差|移动办公",value):
                continue
        elif subject!=category:
            continue
        for key,entry in parse(value,f).items():
            stored.setdefault(key,[]).append(entry)
    for key,opts in stored.items():
        if len({e.value for e in opts})==1:
            now.setdefault(key,opts[0])
    if previous and target(previous) in ("",category):
        for key,val in parse(previous).items():
            if key not in stored:
                now.setdefault(key,val)
    return now
