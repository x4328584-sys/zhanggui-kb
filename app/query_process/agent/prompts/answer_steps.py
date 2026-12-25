"""按手册连续关系调整模型阅读顺序，引用依然由原始证据分配。"""
from app.query_process.manual_context import _steps

STEP_RULES = """
连续步骤片段已按手册顺序放在一起。每个动作后紧贴该片自己的 citation_marker，编号不随展示顺序变化。
沿 continues_from 逐步写明前置条件、界面原名、按键和最终确认，每步末尾标该步来源，不合并成一句总结。
区分首次与后续操作，勿将图注或相邻的其他流程当作步骤。
"""


def adjacent_reading(payload, docs):
    """只使用上一步已判定同手册、同节、同子题、未截断的连续步骤。"""
    rows = payload["documents"]
    groups = {}
    for chain in payload["reading_sequences"]:
        indices = tuple(int(marker[1:-1])-1 for marker in chain)
        if len(indices)<2:
            continue
        steps = [_steps(docs[i]["text"]) for i in indices]
        if (not all(steps) or any(a[-1][0]!=b[0][0] or a[-1][1]+1!=b[0][1]
                                  for a,b in zip(steps,steps[1:]))):
            continue
        for i in indices:
            groups[i] = indices
    if not groups:
        return payload,False
    ordered = []
    for i,row in enumerate(rows):
        if i not in groups:
            ordered.append(row)
        elif i==min(groups[i]):
            previous=None
            for j in groups[i]:
                part=dict(rows[j])
                section=part.get("section_path")
                if not section:
                    names=(docs[j].get("metadata") or {}).get("headings")
                    if isinstance(names,list):
                        section=" > ".join(n.strip() for n in names if isinstance(n,str) and n.strip())
                if section:
                    part["section"]=section
                if previous:
                    part["continues_from"]=previous
                ordered.append(part)
                previous=part["citation_marker"]
    return {**payload,"documents":ordered},True
