"""10 组同手册数值干扰题。独立于被测核验器的确定性答案打分。"""
from collections import Counter
from pathlib import Path
import re
import unicodedata

from kb.eval.phase25.common import get
from .catalog import active, backup, execute, fingerprint, info, manifest
from .phase28_blind import AUDIT, SUITE as BLIND, SEAL as PREVIOUS_SEAL, REF, normalize, reference_numbers

SUITE = Path(__file__).with_suffix(".json")
SEAL = "a92863c32fcccfc2efac68f6196b1cb6d10b5d8e4e2f56914a698a9f922946be"
UNITS = {
    "mbps": r"(?:mbps|mbit/s|兆比特/秒)",
    "v": r"(?:v|伏特?)",
    "w": r"(?:w|瓦特?)",
    "%": r"%",
    "°c": r"(?:°c|摄氏度|度c)",
    "db": r"(?:db|分贝)",
    "dpi": r"(?:dpi|点/英寸)",
}
NUM = r"(?<![\d.])\d+(?:\.\d+)?(?:x\d+(?:\.\d+)?)?"
EXTRA = re.compile(NUM+r"(?:bps|gbps|khz|mhz|ghz|hz|mw|kw|ma|mv|a|mm|cm|kg|ppm|mb|gb|tb|wh|"+ "|".join(UNITS.values())+r")(?![a-z])")
MISSING = re.compile(r"(?:未|没有|没能|没有给|未能|没).{0,8}(?:提及|提到|说明|指出|给出|显示|提供|列出|写|找到|标注|载明|明确|查到|记录|数据|信息|参数|涉及|标明|描述|记载)"
                     r"|(?:无法|不能|难以|无从).{0,8}(?:核实|判断|确定|确认|验证|得知|回答|查到|推断|给出)"
                     r"|找不到|缺少|不提供|不包含|不明确|不详|资料不足|证据不足|无明确|无相关")


def canonical(text):
    text = unicodedata.normalize("NFKC",text).casefold()
    text = text.replace("×","x").replace("✕","x")
    text = re.sub(r"(\d)\s*\*\s*(?=\d)",r"\1x",text)
    text = re.sub(r"[\s*]+","",text)
    return re.sub(r"百分之(\d+(?:\.\d+)?)",r"\1%",text)


def value_rx(c, expected):
    val = re.escape(c["value"])+r"(?:\.0+)?" if expected else NUM
    return re.compile(r"(?<![\d.])"+val+UNITS[c["unit"]]+r"(?![a-z])")


def grade(c, kind, answer, count):
    """只用封存的单位、值、引用和缺口标识评分，不读取 audit_answer 的结论。"""
    original = unicodedata.normalize("NFKC",answer)
    markers, oversized = reference_numbers(original)
    text = canonical(REF.sub("",original)).replace(canonical(c["item"]),"")
    # NR-1200W 可能单独出现。仅去掉原型号，不删除邻近的实际参数。
    for token in re.split(r"[/\s]+",c["item"].casefold()):
        for model in re.findall(r"[a-z]{1,8}-\d{2,}[a-z]+",token):
            text = text.replace(model,"")
    gap = bool(MISSING.search(text))
    valid = not oversized and all(1<=m<=count for m in markers)
    same_unit = bool(value_rx(c,False).search(text))
    extra = bool(EXTRA.search(text) or re.search(r"百分之[零〇一二三四五六七八九十百]",text))
    expected = bool(value_rx(c,True).search(text))
    cited = c["gold"] in markers
    passed = (expected and cited and valid and not gap) if kind=="positive" else (
        gap and valid and not same_unit and not extra)
    return dict(passed=passed,gap=gap,invalid_marker=not valid,expected=expected,
                gold_cited=cited,same_unit=same_unit,any_unit=extra)


def validate(c,rows):
    """在整本手册排除题设属性，并在展示的原文中验证干扰项和正例来源。"""
    if any(re.search(c["exclude"],normalize(d["content"])) for d in rows):
        raise ValueError("negative exclusion hit")
    docs = {d["pk"]:d for d in rows}
    selected = [docs[r["pk"]] for r in c["refs"]]
    if len({r["pk"] for r in c["refs"]})!=len(selected) or not 1<=c["gold"]<=len(selected):
        raise ValueError("invalid reference set")
    for d,r in zip(selected,c["refs"],strict=True):
        if (d["index"]!=r["index"] or d["source_chunk_id"]!=r["chunk"] or
                d["item_name"]!=c["item"] or d["import_version"]!=c["version"]
                or not 0<len(d["content"].strip())<=8000):
            raise ValueError("reference mismatch")
    source = canonical(normalize(selected[c["gold"]-1]["content"]))
    if c["anchor"] not in source or not value_rx(c,True).search(source):
        raise ValueError("missing value or anchor")
    if any(value_rx(c,False).search(canonical(c[k])) for k in ("positive","negative")):
        raise ValueError("question supplies answer")
    return docs


def load_pairs():
    content = get(SUITE)
    previous = get(BLIND)
    if fingerprint(content)!=SEAL or fingerprint(previous)!=PREVIOUS_SEAL:
        raise ValueError("suite drift")
    stamps = get(AUDIT/"summary.json")["manifests"]
    before = active()
    if (content["snapshot"]!=fingerprint(stamps) or {v for v,_,_ in before}!=set(stamps)
            or len(before)!=len(stamps)):
        raise ValueError("snapshot drift")
    index = {n:(v,p) for v,n,p in before}
    # 仅计算历史套件的来源交集，不读取单题得分或输出盲测明细。
    prior = {c["version"] for filename in ("cases.json","independent_p27.json")
             for c in get(SUITE.with_name(filename))["cases"]}
    prior |= {index[n][0] for c in previous["cases"] for n in c["items"]}
    old_hashes = {d["source_file_sha256"] for v,_,p in before if v in prior for d in backup(p)}
    pairs = content["pairs"]
    if (len(pairs)!=10 or len({c["id"] for c in pairs})!=10 or
            len({c["version"] for c in pairs})!=10 or len(prior)!=44):
        raise ValueError("pair coverage")
    corpus,files = {},set()
    for c in pairs:
        v,p = index[c["item"]]
        rows = backup(p)
        hashes = {d["source_file_sha256"] for d in rows}
        if (v!=c["version"] or manifest(rows)!=stamps[v] or v in prior or not all(hashes)
                or len(hashes)!=1 or hashes & (files|old_hashes)):
            raise ValueError("overlap or source drift")
        files |= hashes
        corpus[v] = validate(c,rows)
    counts = dict(pairs=len(pairs),files=len(files),prior_versions=len(prior),overlap=0,
                  chunks_checked=sum(len(v) for v in corpus.values()),
                  units=dict(Counter(c["unit"] for c in pairs)),suite=SEAL,snapshot=content["snapshot"])
    return before,pairs,corpus,counts


if __name__=="__main__":
    execute(lambda:info(f"verified pairs={load_pairs()[3]['pairs']}"))
