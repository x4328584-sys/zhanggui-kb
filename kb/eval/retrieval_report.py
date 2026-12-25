"""将检索汇总输出为本地可读的 Markdown，不附原始输入或手册正文。"""


def percent(value):
    return "—" if value is None else f"{value:.2%}"


def dev_delta(report, baseline):
    """只在相同的调参集和知识库版本下报告变化，不读取留出集成绩参与选择。"""
    cfg, old = report["config"], baseline["config"]
    if cfg.get("case") or cfg["split"] != "dev":
        return None
    if (report["dataset_sha256"] != baseline["dev_sha256"]
            or report["versions_sha256"] != baseline["versions_sha256"]
            or (cfg["profile"].startswith("p1-") and any(cfg[key] != old[key] for key in
                ("rerank_min", "rerank_max", "score_drop", "min_relevance",
                 "rerank_batch", "rerank_max_length")))
            or any(cfg[k] != old[k] for k in ("at","device","bge_fp16","rerank_fp16",
                                             "hyde","generation","packages"))):
        return {"compatible": False}
    delta = {"compatible": True, "reference": baseline["run"]}
    for name in ("rrf","rerank"):
        new = report["overall"][name]
        before = baseline["split"]["dev"][name]
        delta[name] = {k:round(new[k] - before[k],6) for k in
                       ("recall_at_k","precision_at_k","mrr_at_k","all_evidence_at_k","all_evidence_retained",
                        "mean_retained","negative_nonempty_rate")}
        delta[name]["gained"] = sorted(set(before["incomplete_ids"]) - set(new["incomplete_ids"]))
        delta[name]["lost"] = sorted(set(new["incomplete_ids"]) - set(before["incomplete_ids"]))
        # 冻结的第零阶段每路最多返回 5 条，K=5，完整池未齐题号与 Top5 相同。
        previous = set(before.get("incomplete_pool_ids", before["incomplete_ids"]))
        current = set(new.get("incomplete_pool_ids", new["incomplete_ids"]))
        delta[name].update(pool_gained=sorted(previous-current), pool_lost=sorted(current-previous))
    return delta


def markdown(report):
    cfg, total = report["config"], report["overall"]
    k = cfg["at"]
    device = cfg["device"].upper()
    split = {"dev": "调参集", "holdout": "留出集", "all": "全量"}[cfg["split"]]
    title = f"{split}检索评测"
    if cfg.get("case"):
        title = "单题复现 " + cfg["case"] + ("（客户入口清洗）" if cfg["sanitize"] else "（原句）")
    lines = [f"# {title}", "",
             f"{cfg['profile']} · {device} · 共 {total['cases']} 题，"
             f"其中 {total['answerable']} 题有标注证据，{total['unanswerable']} 题在指定手册中无答案。",
             "", "使用原问题向量分支、RRF 和重排，关闭 HyDE、联网、历史与生成。此处只评估检索。",
             "", "## 阶段对照", "",
             f"| 阶段 | Recall@{k} | Precision@{k} | MRR@{k} | 证据齐全率@{k} | 完整池齐全率 | 平均保留数 | 无答案题返回非空率 |",
             "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for stage, name in (("rrf","RRF"),("rerank","重排后")):
        row = total[stage]
        mrr = "—" if row["mrr_at_k"] is None else f"{row['mrr_at_k']:.4f}"
        lines.append(f"| {name} | {percent(row['recall_at_k'])} | {percent(row['precision_at_k'])} | "
                     f"{mrr} | {percent(row['all_evidence_at_k'])} | {percent(row['all_evidence_retained'])} | {row['mean_retained']:.2f} | "
                     f"{percent(row['negative_nonempty_rate'])} |")
    lines += ["", f"前五项按有答案题取宏平均，Precision 的分母固定为 {k}。平均保留数包含无答案题。"
              "非空率表示返回了候选，不能判断最终回答是否拒答。", "",
              "## 分组结果", "",
              f"| 维度 | 组别 | 有答案 / 总题数 | RRF 召回率@{k} | 重排召回率@{k} | 重排证据齐全率@{k} |",
              "|---|---|---:|---:|---:|---:|"]
    labels = {"dev":"调参集","holdout":"留出集","catalog":"全库","multiple":"多商品","single":"单商品"}
    for group, kind in (("split","用途"),("group","题型"),("scope","商品范围")):
        for key, sub in report[group].items():
            lines.append(f"| {kind} | {labels.get(key,key)} | {sub['answerable']} / {sub['cases']} | "
                         f"{percent(sub['rrf']['recall_at_k'])} | {percent(sub['rerank']['recall_at_k'])} | "
                         f"{percent(sub['rerank']['all_evidence_at_k'])} |")
    missed = set(total["rrf"]["incomplete_ids"])
    after = set(total["rerank"]["incomplete_ids"])
    def ids(values):
        return "、".join(sorted(values)) or "无"
    lines += ["", "## 定位问题", "", f"- RRF 前 {k} 条证据未齐的题号为 {ids(missed)}。",
              f"- RRF 完整池仍缺证据的题号为 {ids(total['rrf'].get('incomplete_pool_ids',missed))}。",
              f"- 重排后新增未齐的题号为 {ids(after-missed)}，补齐的题号为 {ids(missed-after)}。",
              f"- 重排后仍有候选的无答案题为 {ids(total['rerank']['negative_nonempty_ids'])}。",
              "", "## 单题耗时", "", "| 阶段 | P50（毫秒） | P95（毫秒） |", "|---|---:|---:|"]
    for key, name in (("search","编码及检索"),("rrf","RRF"),("rerank","重排"),("total","合计")):
        times = total["latency_ms"][key]
        lines.append(f"| {name} | {times['p50']:.2f} | {times['p95']:.2f} |")
    peak = report["peak_cuda_allocated_mib"]
    if cfg["profile"].startswith("p2-"):
        lines += ["", "## 本地证据筛选", "",
                  f"最低分 {cfg['min_relevance']}，相邻分差 {cfg['score_drop']}，"
                  f"保底 {cfg['rerank_min']}，最多 {cfg['local_cap']} 条。"
                  f"明确型号匹配{'开启' if cfg['match_model'] else '关闭'}，"
                  f"数值单位检查{'开启' if cfg['check_units'] else '关闭'}。"]
    delta = report.get("vs_baseline")
    if delta:
        lines += ["", "## 相对第零阶段调参集基线", ""]
        if not delta["compatible"]:
            lines.append("评测条件、题库或生效版本已变化，跳过自动比较。")
        else:
            for key, name in (("rrf","RRF"),("rerank","重排后")):
                change = delta[key]
                lines.append(f"- {name}召回率变化 {change['recall_at_k']*100:+.2f} 个百分点，"
                             f"MRR 变化 {change['mrr_at_k']:+.4f}。"
                             f"新补齐 {ids(change['gained'])}，新漏掉 {ids(change['lost'])}。")
                lines.append(f"- {name}完整池齐全率变化 {change['all_evidence_retained']*100:+.2f} 个百分点，"
                             f"新补齐 {ids(change['pool_gained'])}，新漏掉 {ids(change['pool_lost'])}。")
    lines += ["", f"已排除模型预热，评测用时 {report['elapsed_seconds']:.2f} 秒。",
              "本次未使用 GPU。" if peak is None else f"本进程 PyTorch 显存分配峰值为 {peak} MiB。",
              "", "详见[汇总及版本指纹](report.json)和[逐题排名](cases.jsonl)。", ""]
    return "\n".join(lines)
