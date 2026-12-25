"""捕获一次理解结果，在同一理解结果下对照两种主体对齐流程。"""
import asyncio
from copy import deepcopy
import os
from uuid import uuid4
from app.query_process.dialogue.engine import process_dialogue_turn
from app.query_process.dialogue.understanding import understand_turn
from app.query_process.tuning import use_query_profile
from .common import Catalog, LAB, developer_cases, save, execute, log, targets


async def run():
    import torch
    torch.set_num_threads(5)
    os.environ.update(BGE_M3_DEVICE="cpu", BGE_M3_USE_FP16="false")
    cat = Catalog()
    records = []
    for c in developer_cases():
        if c["id"] not in ("M01","P01","D03","L03","N02","L04","U01","X03","M06","D04"):
            continue
        values = []
        async def same(*args):
            if not values:
                values.append(await understand_turn(*args))
            return deepcopy(values[0])
        result = dict(id=c["id"])
        for profile in ("p25-50x8","p25-subject"):
            with use_query_profile(profile):
                reply = await process_dialogue_turn(c["question"],[],{},uuid4().hex,understand=same)
            names = set(reply["item_names"])
            result[profile] = ("clarify" if reply.get("answer") else
                               "exact" if names==targets([c]) else "other")
        records.append(result)
        log(c["id"],result["p25-50x8"],result["p25-subject"])
    cat.check()
    save(LAB/"subjects.json",records)


if __name__=="__main__":
    execute(lambda:asyncio.run(run()))
