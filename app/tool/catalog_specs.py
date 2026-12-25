"""按准确目录名称维护审定规格。定位短语须在同一切片共同出现，不能跨型号补齐。"""
from app.tool.build_printer_cards import REVIEWED

SPECS = {name: ("打印机", rules) for name, rules in REVIEWED.items()}


def group(category, *names):
    for name in names:
        if name in SPECS:
            raise ValueError(f"重复品类 {name}")
        SPECS[name] = (category, [])
    return names


def include(names, tags, label, *anchors):
    for name in names:
        SPECS[name][1].append((anchors, tags, label))


# 同一系列内的接口和支架有区别。只有带明确条件的功能才加 _variant。
monitors = group("显示器",
    "华为擎云 M272Q",
    "华为显示器 B3-211H",
    "华为显示器 B3-241H",
    "华为显示器 B3-242H",
    "华为显示器 B3-243H",
    "华为显示器 B3-271Q",
    "华为显示器 B5-341W",
    "华为显示器 B7-281U")
basic = ("华为擎云 M272Q",
    "华为显示器 B3-241H",
    "华为显示器 B3-242H",)
include(basic, "hdmi", "可用 HDMI 连接电脑", "HDMI接口通过HDMI线缆可将显示器连接至计算机")
include(basic, "vga_variant", "仅部分配置提供 VGA 接口", "仅部分型号配置VGA接口")
include(basic, "eye", "可在菜单中开关护眼模式", "即可开启或关闭护眼")
include(("华为擎云 M272Q",), "dp", "提供 DP 接口", "DP接口通过DP线缆")
include(("华为擎云 M272Q",), "height_variant", "只有旋转升降支架版可调高度", "仅旋转升降支架版支持高度调节")
include(("华为显示器 B3-241H",
    "华为显示器 B3-242H",), "dp_variant", "仅部分配置提供 DP 接口", "仅部分型号配置DP接口")
include(("华为显示器 B3-241H",
    "华为显示器 B3-242H",), "height_variant", "仅部分配置可调高度，需核对外包装标签", "仅部分型号配置支持高度调节")
for name, port in [("华为显示器 B3-211H","VGA"), ("华为显示器 B3-243H","DP")]:
    include((name,), "hdmi fhd hz75 "+port.lower(),
            f"HDMI 和 {port} 最高均为 1920×1080、75 Hz，手册推荐 60 Hz",
            "最大分辨率1920x1080@75Hz(HDMI)", f"1920x1080@75Hz({port})", "推荐分辨率1920x1080@60Hz")
    include((name,), "eye", "可打开护眼模式", "可开启或关闭护眼模式")
for name, model in [("华为显示器 B3-271Q","XWU-CAA"), ("华为显示器 B5-341W","ZQE-CAA")]:
    include((name,), "hdmi dp", "提供 HDMI 和 DP 接口", "HDMI接口连接HDMI输入设备", "DP接口连接DP输入设备")
    include((name,), "usb_c_variant", f"仅 {model} 版提供 USB-C 视频输入，需兼容线缆",
            "支持显示,通过", "USB-C转USB-C线缆", f"仅{model}型号显示器配置此部件")
    include((name,), "mic_variant", f"仅 {model} 版配麦克风，使用 HDMI 或 DP 时还要连 USB 数据线",
            "麦克风使用麦克风进行视频会议", "USB-A线缆才能使用麦克风", f"仅{model}型号显示器配置此部件")
    include((name,), "height", "可调俯仰角度和高度", "俯仰角度及高度")
pro = ("华为显示器 B7-281U",)
include(pro, "hdmi mini_dp", "提供 HDMI 和 Mini DP 接口", "HDMI接口接入HDMI", "MiniDP接口接入MiniDP")
include(pro, "usb_c pd", "USB-C 可接电脑显示，并能为兼容 PD 的笔记本供电，最大 20 V / 3.25 A",
        "USB-C接口", "支持PD协议的笔记本电脑", "最大20V/3.25A", "支持显示,通过")
include(pro, "mic", "配有麦克风，需按手册连接 USB 数据线", "麦克风位于显示器底座两侧", "才能使用显示器的麦克风功能")
include(pro, "cast_variant", "仅 HSN-CBA 版支持无线投屏", "##无线投屏(仅HSN-CBA型号显示器支持)")
include(pro, "height", "可调俯仰角度和高度", "调整显示器俯仰角度和高度")
include(pro, "eye", "可打开护眼模式", "开启和关闭护眼模式")

notebooks = group("笔记本",
    "HUAWEI MateBook B3-410&B3-510",
    "HUAWEI MateBook B3-420",
    "HUAWEI MateBook B3-430",
    "HUAWEI MateBook B3-520",
    "HUAWEI MateBook B5-330",
    "HUAWEI MateBook B5-420",
    "HUAWEI MateBook B5-430",
    "HUAWEI MateBook B5-440",
    "HUAWEI MateBook B7-410",
    "HUAWEI MateBook B7-420",
    "华为擎云 G540",
    "华为擎云 G740",
    "华为擎云 HM740",
    "华为擎云 HM940",
    "华为擎云 L410",
    "华为擎云 L420",
    "华为擎云 L420x",
    "华为擎云 L540",
    "华为擎云 L540x",
    "华为擎云 S520 Gen2",
    "华为擎云 S540")
# 扩展坞上的 HDMI、RJ45 不算原生接口。只记录实际可核实的机身接口。
computers = group("台式机",
    "HUAWEI MateStation B515",
    "HUAWEI MateStation S 12代酷睿版",
    "HUAWEI Matestation B520",
    "华为擎云 B530",
    "华为擎云 B730",
    "华为擎云 W515",
    "华为擎云 W515X",
    "华为擎云 W515y",
    "华为擎云 W525",
    "华为擎云 W585",
    "华为擎云 W585X",
    "华为擎云 W585y")
include(("HUAWEI MateBook B3-410&B3-510",
    "HUAWEI MateBook B3-420",
    "HUAWEI MateBook B3-430",
    "HUAWEI MateBook B3-520",
    "HUAWEI MateBook B5-420",
    "HUAWEI MateBook B5-440",
    "华为擎云 G540",
    "华为擎云 G740",
    "华为擎云 HM740",
    "华为擎云 L410",
    "华为擎云 L420",
    "华为擎云 L420x",
    "华为擎云 L540",
    "华为擎云 L540x",
    "华为擎云 S520 Gen2",
    "华为擎云 S540",
    "HUAWEI MateStation S 12代酷睿版",
    "HUAWEI Matestation B520",
    "华为擎云 W515X",
    "华为擎云 W515y",
    "华为擎云 W525",
    "华为擎云 W585",
    "华为擎云 W585X",
    "华为擎云 W585y",),
        "hdmi", "机身 HDMI 接口可接显示设备", "HDMI接口", "高清晰度多媒体接口,连接显示设备")
include(("HUAWEI MateBook B5-430",), "hdmi", "机身提供 HDMI 接口", "耳机接口连接耳机。HDMI接口")
include(("华为擎云 B530",
    "华为擎云 B730",), "hdmi dual_hdmi", "有两个 HDMI 接口", "HDMI接口x2高清晰度多媒体接口")
include(("华为擎云 B530",
    "华为擎云 B730",), "dp dual_dp", "手册列出两个 DP 接口，订购时核对具体配置", "DP接口x2接入DP线缆")
include(("HUAWEI MateStation S 12代酷睿版",), "dp", "可用 DP 连接显示器", "DP接口接入DP线缆")
include(("HUAWEI MateStation B515",
    "HUAWEI Matestation B520",
    "华为擎云 W515X",
    "华为擎云 W515y",
    "华为擎云 W525",
    "华为擎云 W585",
    "华为擎云 W585X",
    "华为擎云 W585y",), "vga", "可连接 VGA 显示器", "VGA接口接入VGA线缆")
include(("HUAWEI MateStation B515",
    "HUAWEI Matestation B520",
    "华为擎云 B530",
    "华为擎云 B730",
    "华为擎云 W515",
    "华为擎云 W515X",
    "华为擎云 W525",
    "华为擎云 W585",
    "华为擎云 W585X",), "serial", "提供串口，可接串行打印机等设备", "串口连接调制解调器、串行打印机")
include(("HUAWEI MateStation B515",
    "HUAWEI MateStation S 12代酷睿版",
    "HUAWEI Matestation B520",
    "华为擎云 B530",
    "华为擎云 B730",
    "华为擎云 W515X",
    "华为擎云 W515y",
    "华为擎云 W525",
    "华为擎云 W585",
    "华为擎云 W585X",
    "华为擎云 W585y",
    "华为擎云 G540",
    "华为擎云 HM740",
    "华为擎云 L420x",
    "华为擎云 L540x",
    "华为擎云 S520 Gen2",
    "华为擎云 S540",),
        "wired", "可直接连接 RJ45 网线", "RJ45接口连接网线。")
include(("华为擎云 W515",), "wired", "有可接网线的接口", "接口连接网线。", "串口连接调制解调器")
include(("HUAWEI MateBook B3-410&B3-510",
    "HUAWEI MateBook B5-420",), "adapter", "接网线需要迷你 RJ45 转接器", "迷你RJ45接口", "迷你RJ45转RJ45")
include(("HUAWEI MateBook B3-420",
    "HUAWEI MateBook B3-430",
    "HUAWEI MateBook B3-520",
    "HUAWEI MateBook B5-430",
    "HUAWEI MateBook B5-440",
    "华为擎云 L410",
    "华为擎云 L420",
    "华为擎云 L540",), "adapter", "接网线需要 Mini RJ45 转接器", "MiniRJ45接口连接HUAWEIMiniRJ45转RJ45")
for name in notebooks:
    if name in ("HUAWEI MateBook B3-430",
    "HUAWEI MateBook B5-330",
    "HUAWEI MateBook B5-440",
    "HUAWEI MateBook B7-420",
    "华为擎云 G540",
    "华为擎云 G740",
    "华为擎云 HM740",
    "华为擎云 HM940",
    "华为擎云 S520 Gen2",
    "华为擎云 S540",):
        include((name,), "finger", "配有指纹电源键", "指纹电源键")
    else:
        include((name,), "finger", "配有指纹电源键", "指纹式电源键")
include(("HUAWEI MateBook B3-410&B3-510",
    "HUAWEI MateBook B3-420",
    "HUAWEI MateBook B3-430",
    "HUAWEI MateBook B3-520",
    "HUAWEI MateBook B5-420",
    "HUAWEI MateBook B5-430",
    "HUAWEI MateBook B5-440",
    "HUAWEI MateBook B7-410",
    "华为擎云 G740",
    "华为擎云 L410",
    "华为擎云 L420",
    "华为擎云 L540",), "camera hidden", "使用隐藏式摄像头", "隐藏式摄像头")
include(("HUAWEI MateBook B5-330",
    "HUAWEI MateBook B7-420",
    "华为擎云 G540",
    "华为擎云 HM740",
    "华为擎云 HM940",
    "华为擎云 L420x",
    "华为擎云 L540x",
    "华为擎云 S520 Gen2",
    "华为擎云 S540",), "camera", "摄像头可用于视频交流", "摄像头", "拍照或视频交流")
include(("HUAWEI MateBook B7-420",
    "华为擎云 L420x",
    "华为擎云 L540x",), "face", "摄像头可用于人脸识别登录", "人脸识别登录")
include(("HUAWEI MateBook B3-410&B3-510",
    "HUAWEI MateBook B3-420",
    "HUAWEI MateBook B3-430",
    "HUAWEI MateBook B3-520",
    "HUAWEI MateBook B5-330",
    "HUAWEI MateBook B5-420",
    "HUAWEI MateBook B5-440",
    "HUAWEI MateBook B7-420",
    "华为擎云 G740",
    "华为擎云 L410",
    "华为擎云 L420",
    "华为擎云 L420x",
    "华为擎云 L540",
    "华为擎云 L540x",), "usb_c", "可通过 USB-C 接电源适配器充电", "USB-C接口", "连接电源适配器给计算机充电")
include(("华为擎云 HM740",
    "华为擎云 HM940",), "usb_c", "可通过 USB-C 接电源适配器充电", "USB-C接口", "连接电源适配器给电脑充电")

tablets = group("平板",
    "华为平板 C3",
    "华为平板 C5e",
    "华为平板 C7",
    "华为平板C5",
    "华为擎云 C5 (第4代)",
    "华为擎云 C5e (第2代)")
include(("华为平板 C3",
    "华为平板 C5e",), "split", "支持三指上滑进入分屏，需应用适配", "进入分屏:三指从屏幕内上滑")
include(("华为平板 C7",
    "华为平板C5",
    "华为擎云 C5 (第4代)",
    "华为擎云 C5e (第2代)",), "split", "可在支持的应用间分屏操作", "开启分屏")
include(("华为平板 C3",
    "华为平板C5",), "ebook", "提供电子书模式，适合阅读文档", "电子书模式长时间阅读文章")
include(("华为平板 C5e",
    "华为平板C5",), "cast", "可无线投屏到兼容的大屏", "无线投屏将平板通过无线投屏连接至大屏")
include(("华为平板 C7",), "cast", "可搜索大屏设备进行无线投屏", "点击无线投屏,平板开始搜索大屏设备")
include(("华为擎云 C5 (第4代)",), "cast", "可将应用单独无线投屏到兼容大屏", "点击无线投屏,根据界面提示将应用单独投送至大屏")
include(("华为平板 C7",
    "华为平板C5",
    "华为擎云 C5 (第4代)",), "pen", "手册有手写笔操作说明，需另核对笔的兼容性及是否随附", "使用手写笔轻松书写")
include(("华为平板 C7",), "collab", "可与兼容的华为或荣耀笔记本多屏协同", "多屏协同,连接平板和笔记本", "华为/荣耀")
include(("华为擎云 C5 (第4代)",
    "华为擎云 C5e (第2代)",), "collab", "可与兼容的华为电脑多屏协同", "多屏协同,连接平板和电脑", "华为电脑建立连接")
include(("华为平板 C7",
    "华为擎云 C5 (第4代)",
    "华为擎云 C5e (第2代)",), "eye", "可打开护眼模式", "开启或关闭护眼模式")
include(("华为平板 C5e",), "eye", "可打开护眼模式", "长按进入护眼模式设置界面")

routers = group("路由器",
    "H3C ER2100",
    "H3C MER 系列路由器",
    "H3C MSR WiNet 系列云简路由器",
    "H3C MSR 系列开放多业务路由器",
    "H3C MSR-XS 系列路由器",
    "H3C NER214W 路由器",
    "H3C NR-1200W",
    "H3C UG 系列路由器")
include(("H3C ER2100",
    "H3C NER214W 路由器",
    "H3C NR-1200W",), "vpn", "可配置 IPsec VPN", "实现设备IPSecVPN功能")
include(("H3C ER2100",
    "H3C NER214W 路由器",), "qos", "提供 QoS 设置", "设置QoS", "通过Web设置页面")
include(("H3C NER214W 路由器",
    "H3C NR-1200W",), "l2tp", "可配置 L2TP VPN", "实现设备IPSecVPN功能和L2TPVPN功能")
include(("H3C NER214W 路由器",), "wifi", "可设置无线网络及接入控制", "设置设备的无线网络基本属性、接入控制")
include(("H3C NR-1200W",), "wifi", "提供无线网络管理", "进行无线网络管理", "无线管理")
include(("H3C NR-1200W",), "multiwan balance limit", "可配置多 WAN 口负载均衡和流量限制", "流量限制、多WAN口负载均衡")
include(("H3C NR-1200W",), "control", "可管理上网行为", "上网行为管理", "上网管理")
include(("H3C ER2100",
    "H3C NER214W 路由器",
    "H3C NR-1200W",), "mapping", "提供端口映射设置", "虚拟服务器也可称为端口映射")
include(("H3C MER 系列路由器",
    "H3C MSR WiNet 系列云简路由器",
    "H3C MSR 系列开放多业务路由器",
    "H3C MSR-XS 系列路由器",), "multiwan_variant", "系列手册有多个 WAN 接口的配置说明，需确认子型号和端口数", "设备上会有多个WAN接口")
include(("H3C MER 系列路由器",
    "H3C MSR WiNet 系列云简路由器",
    "H3C MSR 系列开放多业务路由器",
    "H3C MSR-XS 系列路由器",), "limit control", "可配置上网行为管理和带宽限速", "上网行为管理的全局控制页面", "带宽限速")
include(("H3C MER 系列路由器",
    "H3C MSR WiNet 系列云简路由器",
    "H3C MSR 系列开放多业务路由器",
    "H3C MSR-XS 系列路由器",), "vpn", "可设置 IPsec VPN 策略", "跳转至IPsecVPN的IPsec策略页面")
include(("H3C UG 系列路由器",), "vpn", "提供 IPsec VPN 配置页面", "自动跳转至IPsecVPN页面")
include(("H3C UG 系列路由器",), "multiwan", "可设置双 WAN 和多 WAN 模式", "双WAN场景,多WAN模式可在")
include(("H3C UG 系列路由器",), "control", "提供上网行为管理和应用控制", "上网行为管理的应用控制页面")

group("网关", "H3C LA2608 室内无线网关",
    "迅饶网关")
include(("H3C LA2608 室内无线网关",), "cellular wifi", "可用 SIM 卡通过 3G/4G 接入运营商无线控制器，并提供无线服务", "安装了SIM卡", "通过3G/4G网络", "提供无线服务")
include(("迅饶网关",), "mijia", "手册介绍了经绿米网关接入米家设备的局域网方案", "米家APP将绿米网关接入现场的局域网络", "所有小米设备")
include(group("网桥", "Aolynk CB304n Cable 网桥"), "cable wifi wired", "面向 Cable 网络，兼有无线和有线客户端接入", "融合了Cable网络和无线路由器的功能", "提供有线客户端接入")
include(group("网络集中器", "Aolynk CC 系列室内型 Cable 网络集中器"), "cable qos", "可配置 Cable 子端口和 QoS", "QoS设置、子端口管理")
include(group("烫金设备", "HAK 180"), "foil", "使用烫金膜盒，可在面板上控制烫金膜转印", "烫金膜盒组件", "开始和结束烫金膜转印")
