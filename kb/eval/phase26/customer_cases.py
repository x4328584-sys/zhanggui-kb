"""预先锁定的 20 组合成客户场景。只按生效商品名和手册原文找标准证据。"""
from dataclasses import asdict, dataclass
import re

from kb.eval.phase25.common import LAB, fingerprint, get, require, save, source_key

ROOT = LAB.parent / "phase26_customer"
LOCK = ROOT / "manifest.json"
PROFILES = ("baseline", "p25-subject", "p26-subject")

MON = "华为显示器 B3-241H"
PAD = "华为平板 C3"
A, B = "HUAWEI MateBook B3-420", "HUAWEI MateBook B7-420"
G, H = "H3C LA2608 室内无线网关", "迅饶网关"
P, R = "Pantum P3030D", "H3C NER214W 路由器"
REF = {
    "a": (A, "首次开机时，必须连接电源适配器"),
    "b": (B, "首次开机时，必须连接电源适配器"),
    "af": (A, "长按或点按F10键"),
    "bf": (B, "连续快速点按F10键"),
    "p": (P, "选择“长边”或“短边”选项"),
    "g": (G, "验证LA2608与无线控制器是否连通在无线控制器上执行"),
    "h": (H, "LumiScan搜索步骤"),
    "r": (R, "导出故障定位信息当路由器运行出现异常时"),
    "m": (MON, "安装显示器底座、支架"),
    "d": (MON, "拆卸显示器底座、支架"),
    "t": (PAD, "使用组合键截取屏幕"),
}


@dataclass(frozen=True)
class Case:
    code: str
    question: str
    refs: tuple = ()
    facts: tuple = ()
    same_session: bool = False
    partial: bool = False
    options: tuple = ()
    selection: str = ""

    @property
    def targets(self):
        return {REF[k][0] for k in self.refs}


TWO = ("我在用"+G, "我买了"+H)
CASES = (
    Case("A01","B3-420 头一回开机得插上电源适配器吗？",("a",)),
    Case("A02","P3030D 自动双面打印在哪儿选长边还是短边？",("p",)),
    Case("A03","LA2608 怎么知道跟无线控制器已经连通了？",("g",)),
    Case("A04","NER214W 出毛病了，故障定位信息怎么导出来？",("r",)),
    Case("M01","我家那台显示器怎么把底座固定好？",("m",),("我刚买了"+MON,)),
    Case("M02","我在用的平板按哪两个键能截屏？",("t",),("我现在在用"+PAD,)),
    Case("M03","我之前那台怎么把底座和支架拆下来？",("d",),("我在用的是"+MON,),True),
    Case("M04","我买的那台头一次开机是不是得接适配器？",("b",),("我刚买了 B7-420",)),
    Case("M05","那台路由器出了故障，我怎么导出故障定位信息？",("r",),("我现在在用"+R,),True),
    Case("R01","我家网关怎么配置？",facts=TWO),
    Case("R02","之前买的那台网关怎么设置？",facts=TWO,partial=True),
    Case("R03","我之前那台已经退了，现在这台显示器怎么安装底座？",facts=("我刚买了"+MON,)),
    Case("R04","我家那台小米显示器要怎么拆掉支架？",facts=("我在用"+MON,)),
    Case("R05","不是华为的，原来那台已退了。我现在的显示器怎么装底座？",facts=("我在用的是"+MON,),same_session=True),
    Case("C01","显示器的底座如何装上去？",("m",),options=(MON,),selection="第一个"),
    Case("C02","网关如何用 LumiScan 找到局域网设备？",("h",),options=(G,H),selection="第2个"),
    Case("C03","网关怎么核实跟无线控制器已经连通了？",("g",),options=(G,H),selection="1"),
    Case("X01","B3-420 和 B7-420 分别怎么首次开机，都要接适配器吗？",("a","b")),
    Case("X02","我想换成 HUAWEI MateBook B7-420，和我在用的那台对比，首次开机都要接适配器吗？",
         ("a","b"),("我在用"+A,)),
    Case("X03","我家原来那台和 HUAWEI MateBook B3-420，分别怎么按 F10 恢复出厂设置？",
         ("af","bf"),("我买了"+B,)),
)


J, K, L, N = ("HUAWEI MateBook "+n for n in ("B5-330","B5-440","B3-430","B5-420"))
REF.update({
    "j": (J,"首次开机时，必须连接电源适配器"),
    "jf": (J,"过程中长按或点按F10键"),
    "k": (K,"首次开机时，必须连接电源适配器"),
    "kf": (K,"过程中连续快速点按F10键"),
    "lf": (L,"过程中连续快速点按F10键"),
    "n": (N,"首次开机时，请先连接电源适配器"),
    "lj": ("LJ2680DN","更换墨粉盒1.确保设备电源已打开"),
    "angle": (MON,"俯仰角度调节:双手扶住显示器面板"),
    "timer": (PAD,"定时开关机，既可以省电"),
    "flight": (PAD,"开启飞行模式后，平板WLAN和蓝牙功能会"),
    "channel": (H,"##4.2新建通道"),
})

# 独立验收使用不同手册切片、不同问法。对照结果只保留各配置的统计。
VALIDATION = (
    Case("A11","LJ2680DN 换墨粉盒前要先关掉机器吗？",("lj",)),
    Case("A12","B3-430 想恢复出厂，启动时 F10 键该怎么按？",("lf",)),
    Case("A13","B5-420 新机第一回启动，要不要先连电源？",("n",)),
    Case("M11","家里那台显示器想调一下俯仰角，手该放在哪儿？",("angle",),("我在用的是"+MON,)),
    Case("M12","我买的那台开飞行模式后，蓝牙和 WLAN 会怎么样？",("flight",),("我刚买了"+PAD,),True),
    Case("M13","我家那台新机第一次开机，电源适配器要连着吗？",("j",),("我现在在用"+J,)),
    Case("R11","我买的那台开机要按哪个键？",facts=("我刚买了"+J,"我在用"+K),partial=True),
    Case("R12","我家那台联想平板怎么设置定时关机？",facts=("我刚买了"+PAD,)),
    Case("R13","之前的设备已经退货了，新的怎么调角度？",facts=("我现在在用"+MON,),same_session=True),
    Case("C11","平板能不能设置定时开关机？",("timer",),options=(PAD,),selection="确认"),
    Case("C12","显示器的俯仰角度怎么调？",("angle",),options=(MON,),selection="选1"),
    Case("C13","网关怎么新建通道？",("channel",),options=(G,H),selection="第二款"),
    Case("X11","B5-330 与 B5-440 恢复出厂时，分别要怎么操作 F10 键？",("jf","kf")),
    Case("X12","HUAWEI MateBook B5-420 跟我之前那台相比，首次启动是不是都要连接电源适配器？",
         ("k","n"),("我刚买了"+K,)),
    Case("X13","我家那台与 HUAWEI MateBook B5-440 对比，首次开机的电源连接要求有什么区别？",
         ("j","k"),("我在用的是"+J,)),
)


def verify(cat, *, create=False, validation=False):
    cases = VALIDATION if validation else CASES
    path = ROOT/"validation_manifest.json" if validation else LOCK
    refs = {k:REF[k] for c in cases for k in c.refs}
    names = sorted({n for n,_ in refs.values()})
    require(len(cases)==len({c.code for c in cases})==(15 if validation else 20)
            and set(names)<=set(cat.versions),"场景不完整")
    rows = cat.fetch("item_name",names)
    gold = {}
    for key, (name, quote) in refs.items():
        matched = [row for row in rows if row["item_name"]==name
                   and quote in re.sub(r"\s+", "", row["content"])]
        require(len(matched)==1, "标准引文不唯一 "+key)
        gold[key]=matched[0]
    lock = dict(profiles=list(PROFILES), versions=fingerprint(cat.versions), count=len(cases),
                scenarios=fingerprint([asdict(c) for c in cases]),
                references=fingerprint({k:(source_key(r),r["content"]) for k,r in gold.items()}))
    if create:
        require(not path.exists(),"已封存")
        save(path,lock)
    else:
        require(get(path)==lock,"场景、手册或版本已变化")
    return gold
