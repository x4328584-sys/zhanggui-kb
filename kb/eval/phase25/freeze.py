"""旧两组转为开发集。新题只能由冻结验收命令打开，禁止按题输出。"""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import re
from .common import (Catalog, DEV, PRIVATE, LAB, MANIFEST, P2, read, save, get, targets, load_cases,
                     require, match_evidence, fingerprint, source_key, structured, execute, log)

ASK = """你是中文商品手册测试题编辑。给定商品名和三段编号从0开始的手册切片，选出一段最清楚的操作指引或技术规格。
为普通用户写一道自然、简洁、只问一个点的问题，不要把答案抄到问题里。不要写商品名，程序会添加。
禁止目录、免责声明、售后电话、网址、图号、页码、合规认证。只依赖一段即可回答。
返回 {"i":切片序号,"q":"中文问句","quote":"原文逐字摘取包含答案的连续一段10到200字","fact":"简明参考答案"}。"""
CHECK = """判断给定引文能否独立回答问题且支持参考答案。拒绝目录、依赖缺失的图片、问句泄露答案或主题不相关。
仅返回 {"valid":true或false}。"""
# 仅生成独立的缺失事实题，必须对整个目标手册核查术语缺失。
ABSENT = [
    ("这款商品获得过哪些国际设计奖项？", r"设计奖|红点|设计大奖|reddot|ifdesign"),
    ("能用以旧换新的方式抵扣多少购机费用？", r"以旧换新|折抵|换购|抵扣"),
    ("包装清单里有没有附赠清洁布？", r"清洁布|擦拭布|清洁巾|抹布|镜头布"),
    ("这款的手册写了支持语音助手控制吗？",r"语音|声控|智能助理|siri|alexa|小爱同学"),
    ("购买后最迟几天可以无理由退货？",r"退货|退款|退换|无理由"),
    ("包装外箱是用多少比例的再生纸做的？",r"再生纸|再生材料|回收纸|再生纤维|再生原料"),
]


async def build_piece(name, rows, semaphore):
    choices = sorted((r for r in rows if 120 <= len(r["content"]) <= 1800 and
                      not re.search(r"目录|版权所有|https?://|免责声明|法律声明", r["content"]) and
                      len(re.findall(r"[\u4e00-\u9fff]",r["content"])) >= 70),
                     key=lambda r:fingerprint(source_key(r)))
    async with semaphore:
        for index in range(0, min(12,len(choices)), 3):
            bucket = choices[index:index+3]
            v = await structured(ASK, {"item":name,"excerpts":[x["content"] for x in bucket]})
            if type(v.get("i")) is not int or not 0 <= v["i"] < len(bucket):
                continue
            r = bucket[v["i"]]
            question, quote, fact = (str(v.get(k) or "").strip() for k in ["q","quote","fact"])
            if not (6 <= len(question) <= 100 and 10 <= len(quote) <= 240
                    and quote in r["content"] and fact and len(fact) <= 240):
                continue
            if (await structured(CHECK, {"question":question,"quote":quote,"fact":fact},80)).get("valid") is True:
                ref = dict(item_name=name, source_chunk_id=r["source_chunk_id"], quote=quote)
                return {"question":question, "answer":fact,"ref":ref}
    return None


async def build(catalog, old):
    known = targets(old)
    names = sorted(set(catalog.versions)-known, key=fingerprint)
    require(len(names)>=16, "不足16个独立目标商品")
    with catalog.reg.search_filter() as active:
        files = catalog.client.query(catalog.coll, filter=active, output_fields=["item_name","file_title"],
                                     limit=16384, consistency_level="Strong", timeout=20)
    require(len(files)<16384,"来源清单可能截断")
    old_files = {r["file_title"] for r in files if r["item_name"] in known}
    names = [n for n in names if not any(r["file_title"] in old_files and r["item_name"]==n for r in files)]
    pool, accepted = {}, {}
    sem = asyncio.Semaphore(3)
    for first in range(0,len(names),4):
        batch = names[first:first+4]
        for n in batch:
            pool[n] = catalog.fetch("item_name",[n])
        results = await asyncio.gather(*(build_piece(n,pool[n],sem) for n in batch))
        accepted.update({n:v for n,v in zip(batch,results) if v})
        log("已核对新手册数", len(pool), "合格引文数",len(accepted))
        if len(accepted)>=16:
            break
    require(len(accepted)>=16,"可核验引文不足")
    chosen = list(accepted)[:16]
    # 相近商品优先组合。每款商品有单独的子问题和依据。
    from difflib import SequenceMatcher
    pairs = []
    for _ in range(2):
        a,b = max(((a,b) for a in chosen for b in chosen if a<b),
                  key=lambda ab: SequenceMatcher(None,*ab).ratio())
        chosen.remove(a)
        chosen.remove(b)
        pairs.append([a,b])
    cases = []
    def add(group, question, names, refs, answer, **kw):
        cases.append(dict(id=f"V{len(cases)+1:02}",split="holdout_v2",group=group,
                          question=question,item_names=names,evidence=refs,answer=answer,**kw))
    for i,n in enumerate(chosen):
        piece = accepted[n]
        add("全库" if i<3 else "单品", n+" "+piece["question"], [] if i<3 else [n],
            [piece["ref"]], piece["answer"])
    for pair in pairs:
        add("多商品", "请分别核对两份手册。"+" ".join(n+" "+accepted[n]["question"] for n in pair),
            pair,[accepted[n]["ref"] for n in pair]," ".join(accepted[n]["answer"] for n in pair))
    used = set()
    for question,pattern in ABSENT:
        eligible = [n for n in chosen if n not in used and all(not re.search(pattern,
                  re.sub(r"\s+","",r["content"]),re.I) for r in pool[n])]
        require(eligible,"未找到合格的负例手册")
        n = eligible[0]
        used.add(n)
        add("无答案",n+" "+question,[n],[],"本手册未提供可核实的依据", absent_fact=question)
    require(len(cases)==20 and len({r["question"] for r in cases})==20 and
            not targets(cases)&known, "新题库不符合隔离要求")
    match_evidence(cases,[r for rows in pool.values() for r in rows])
    return cases


def main():
    require(not MANIFEST.exists() and not PRIVATE.exists(),"已冻结，禁止覆盖")
    catalog = Catalog()
    old = load_cases("all")
    hist = []
    for run in P2:
        root = LAB.parent/run
        report = get(root/"report.json")
        require(report["versions_sha256"] == fingerprint(catalog.versions), "旧版本不符")
        hist.append(dict(name=run,report=fingerprint(report),cases=fingerprint(read(root/"cases.jsonl"))))
    dev = [dict(c,split="dev_v2") for c in old]
    match_evidence(dev,catalog.documents({source_key(e) for c in dev for e in c["evidence"]}).values())
    save(DEV,dev)
    log("开发集已核对",len(dev),"商品数",len(targets(dev)))
    blind = asyncio.run(build(catalog,old))
    catalog.check()
    save(PRIVATE,blind)
    save(MANIFEST,dict(dev=fingerprint(dev),holdout=fingerprint(blind),versions=fingerprint(catalog.versions),
                       old_runs=hist,dev_count=len(dev),holdout_count=len(blind),holdout_products=len(targets(blind)),
                       holdout_negatives=sum(not c["evidence"] for c in blind)))
    log("冻结完成",len(blind),"独立商品数",len(targets(blind)),"输出",MANIFEST)


if __name__=="__main__":
    execute(main)
