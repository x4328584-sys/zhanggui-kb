"""实时意图服务和生效主体库。读取合成问题，不提交用户历史，不调用答案生成。"""
import asyncio
from pathlib import Path
from uuid import uuid4

from app.query_process.dialogue.engine import process_dialogue_turn
from app.query_process.tuning import use_query_profile
from kb.eval.phase25.common import execute,log,save,require
from kb.eval.phase25.runtime import device_setup

CASES = [
    ("same_manual","LJ2268和LJ2268W有什么区别？",None),
    ("other_brand","惠普 P3030D 的卡纸怎么排除？",None),
    ("wrong_end","联想 Z35 Pro 怎么安装驱动？",None),
    ("unknown_suffix","奔图 P3500X 支持双面打印吗？",None),
    ("triple","P3030D 和 P3500 还有 XZ990 三款的速度分别是多少？",None),
    ("ambiguous","Z26 打印机怎么清理？",None),
    ("unconfirmed","我之前买的那台路由器如何重置？",None),
    ("single","联想 LJ2680DN 的纸盒怎么拆卸？",["LJ2680DN"]),
    ("pair","奔图 P3500 和 P3030D 怎么更换硒鼓？请分别说明。",["Pantum P3500","Pantum P3030D"]),
    ("router","华三 NER214W 怎么修改无线网络密码？",["H3C NER214W 路由器"]),
    ("notebook","擎云 L420x 怎么打开摄像头？",["华为擎云 L420x"]),
    ("station","MateStation B515 如何连接网线？",["HUAWEI MateStation B515"]),
]


async def main():
    device_setup("cpu")
    dest=Path("outputs/retrieval_eval/manual_rag_20261215/guards.json")
    records=[]
    with use_query_profile("p26-subject"):
        for tag,q,expected in CASES:
            r=await process_dialogue_turn(q,[],{},uuid4().hex)
            asks=r["intent_status"]=="needs_clarification"
            picked=r["item_names"]
            correct=(asks and not picked) if expected is None else (not asks and picked==expected)
            records.append(dict(case=tag,pass_check=correct,clarified=asks,selected=len(picked),
                                wrong=bool(not asks and picked and set(picked)!=set(expected or ()))))
            log("边界复核",tag,correct,asks,len(picked))
            save(dest,dict(rows=records,passed=sum(r["pass_check"] for r in records),
                           wrong=sum(r["wrong"] for r in records)))
    require(all(r["pass_check"] for r in records),"需要进一步核对手册范围")


if __name__=="__main__":
    execute(lambda:asyncio.run(main()))
