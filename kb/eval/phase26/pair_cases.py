"""独立跨型号场景。先核验手册版本、唯一引文与商品配对，再锁定摘要。"""
from dataclasses import asdict, dataclass
from hashlib import sha256
import re

from kb.eval.phase25.common import (
    Catalog, LAB, PRIVATE, developer_cases, execute, fingerprint, get, log, require, save, source_key,
)
from .customer_cases import CASES, VALIDATION, MON, PAD, PROFILES, ROOT as PREVIOUS

ROOT = LAB.parent / "phase26_pairs_v2"
MANIFEST = ROOT / "manifest.json"
REPORT = ROOT / "validation.json"
SEALED = PREVIOUS / "validation.json"
SEALED_HASH = "12b9d1dca837c99fc0c941ee128b3062359b75df01b53ceb83157fc1406b05ce"


def book(suffix):
    return "HUAWEI MateBook " + suffix


A,B,C,D,E,F,G,H,I,J = map(book,(
    "B5-330","B7-420","B5-430","B5-420","B7-410","B3-420","B3-430","B5-440",
    "B3-520","B3-410&B3-510"))
T,U = "HUAWEI MateStation B515", "HUAWEI Matestation B520"
L,S,P,W = "LJ2680DN","CS2610DNW","Pantum P3500","M7208W Pro"
HIDDEN = "隐藏式摄像头按下按钮可以弹出摄像头"
DISK = "硬盘等USB设备"
POWER = "指纹式电源键录入指纹后"
JACK = "耳麦接口连接耳机"
REF = {
    "ac": (A,"摄像头可以进行拍照或视频交流"), "bc": (B,"摄像头可以进行拍照或视频交流以及人脸识别登录"),
    "cc": (C,HIDDEN), "dc": (D,"使用摄像头可拍照、录像或举行视频会议"),
    "ep": (E,POWER), "fp": (F,POWER), "ed": (E,DISK), "ad": (A,DISK),
    "gf": (G,"连续快速点按F10键"), "hf": (H,"连续快速点按F10键"),
    "tj": (T,JACK), "uj": (U,JACK),
    "lw": (L,"重量(含耗材)</td><td>6.8kg"), "sw": (S,"重量(含耗材)</td><td>15.4千克"),
    "pw": (P,"产品重量9.4Kg（不包含包装及粉盒）"), "ww": (W,"重量（机身、鼓粉组件）约6.5kg"),
    "ip": (I,POWER), "dp": (D,POWER), "hd": (H,DISK), "bd": (B,DISK),
}


@dataclass(frozen=True)
class PairCase:
    question: str
    refs: tuple = ()
    facts: tuple = ()
    partial: bool = False
    replacement: str = ""

    @property
    def targets(self):
        return {REF[k][0] for k in self.refs} | ({self.replacement} if self.replacement else set())

    @property
    def group(self):
        if self.refs:
            return "owned" if self.facts else "explicit"
        return "replacement" if self.replacement else "guard"


def own(*names):
    return tuple(prefix+n for prefix,n in zip(("我现在在用","我刚买了","我在用的是"),names))


PAIRS = (
    PairCase(f"我家里在用的电脑跟{B}的摄像头功能有什么区别？", ("ac","bc"), own(MON,A,PAD)),
    PairCase(f"{D}和我之前的笔记本的摄像头使用方式一样吗？", ("cc","dc"), own(C,MON)),
    PairCase(f"我家那台和{E}相比，指纹式电源键怎么用？", ("fp","ep"), own(PAD,F)),
    PairCase(f"{A}与我之前在用的电脑的移动硬盘连接方式有何不同？", ("ad","ed"), own(E)),
    PairCase(f"{G}和{H}恢复出厂设置时，开机按键步骤一样吗？", ("gf","hf")),
    PairCase(f"{T}和{U}的耳机连接接口有什么区别？", ("tj","uj")),
    PairCase(f"{L}和{S}含耗材重量差多少？", ("lw","sw")),
    PairCase(f"{P}跟{W}相比，按手册标注谁更轻？请区分称重条件。", ("pw","ww")),
    PairCase(f"我以前用的电脑和{D}各自怎样用指纹式电源键开机？", ("ip","dp"), own(MON,PAD,I)),
    PairCase(f"对比{H}和{B}，分别怎样接移动硬盘？", ("hd","bd")),
    PairCase(f"我家那台电脑和{C}哪款更轻？", facts=own(H,E)),
    PairCase(f"{G}跟我之前的电脑相比，开机有什么区别？", facts=own(I,F), partial=True),
    PairCase(f"我原来那台联想电脑跟{D}的接口一样吗？", facts=own(F,MON)),
    PairCase(f"{I}和{B}再加上 ZX998Y，谁更省电？"),
    PairCase(f"我之前的笔记本已经退了，和{F}相比，接口有什么区别？", facts=own(G)),
    PairCase(f"我家那台电脑和{H}的电源键一样吗？", facts=own(MON,C), partial=True),
    PairCase("我家那台摄像头怎么安装？", facts=own(G,PAD)),
    PairCase("想换一台合适的电脑，跟我原来那台电脑相比开机方式有什么区别？",
             facts=own(MON,H), replacement=H),
)


def check_old():
    require(sha256(SEALED.read_bytes()).hexdigest()==SEALED_HASH,"旧独立验收报告已变化")


def verify(cat, *, create=False):
    check_old()
    previous = {frozenset(c.targets) for c in CASES+VALIDATION}
    previous.update(frozenset(c["item_names"]) for c in developer_cases()+get(PRIVATE))
    pairs = [frozenset(c.targets) for c in PAIRS if c.refs]
    require(len(pairs)==len(set(pairs))==10 and not previous.intersection(pairs)
            and all(len(p)==2 for p in pairs), "比较配对重复或不完整")
    require(len(PAIRS)==18 and len({c.question for c in PAIRS})==18 and
            sum(c.group=="guard" for c in PAIRS)==7 and {k for c in PAIRS for k in c.refs}==set(REF),
            "验收场景不完整")
    names = {n for n,_ in REF.values()}
    require(names|{MON,PAD} <= set(cat.versions),"目录缺少商品")
    rows = cat.fetch("item_name",sorted(names))
    gold = {}
    for key,(name,quote) in REF.items():
        matches = [r for r in rows if r["item_name"]==name and quote in re.sub(r"[\s*|]","",r["content"])]
        if len(matches)!=1:
            log("[customer-test] 引文校验失败",key,len(matches))
        require(len(matches)==1,"需要唯一的标准证据")
        gold[key]=matches[0]
    manifest = dict(profiles=list(PROFILES),count=len(PAIRS),new_pairs=len(pairs),old=SEALED_HASH,
                    scenarios=fingerprint([asdict(c) for c in PAIRS]),versions=fingerprint(cat.versions),
                    references=fingerprint({k:(REF[k],source_key(r),r["content"]) for k,r in gold.items()}))
    if create:
        require(not REPORT.exists() and not MANIFEST.exists(),"已封存")
        save(MANIFEST,manifest)
    require(get(MANIFEST)==manifest,"题集、引文或商品库版本有变动")
    return gold


if __name__=="__main__":
    execute(lambda: verify(Catalog(),create=not MANIFEST.exists()))
