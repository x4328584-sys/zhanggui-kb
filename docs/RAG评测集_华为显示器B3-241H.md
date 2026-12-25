# 华为显示器 B3-241H 问答评测集

本评测集含 24 道中文单轮问题。每题都写明入库主体名「华为显示器 B3-241H」，可直接用作一次独立查询。题目覆盖同一份手册，适合检查这个型号的回答质量，不能据此推断整库表现。

## 输入与入库凭证

- [手册原文](../outputs/web/20261110/67357fbc-ead7-4e49-b762-6a04150e7a25/pdf_olscaw0b/document/new.md) 是既有网页导入任务的处理结果。SHA-256 为 `e0646ca269d77b298b7507d4fb6a3bf175ffcc93feca08c0f03a23eb882611b6`。
- [导入报告](../outputs/web/20261110/67357fbc-ead7-4e49-b762-6a04150e7a25/main_graph_report.json) 记录 `PASS`、导入节点完成、48 片读回和 5 个混合检索命中。报告中的生效版本与[入库切片备份](../outputs/web/20261110/67357fbc-ead7-4e49-b762-6a04150e7a25/milvus_import_zoxgxwd0/chunks.json) 的版本一致。备份生成于发布前，历史发布结果以导入报告为据。本次制题未查询远程库，未重新验证今天的活动版本。

## 输出与制题流程

[qa.csv](../kb/eval/eval_doc/qa.csv) 是评测输入，UTF-8 无 BOM，表头为 `question,answer`。每个数据字段都以双引号包围，参考答案控制在 1～4 句。[qa.evidence.json](../kb/eval/eval_doc/qa.evidence.json) 用于核对来源，无需作为评测模型的输入。

从手册正文和菜单表中选择明确表述，每题以一个主要考点归类。先拟问题，再按限定对象整理答案，保留“仅部分配置”“建议”等条件。跳过难以辨认的 OCR 数值，不采用图片摘要中的推测。每题人工比对参考答案与原文，随后用下方检查确认引文的位置和切片归属。

| 主要考点 | 题号（表头不计） | 能发现的问题 |
| --- | --- | --- |
| 安全警告与原因 | 1、5、9、13、17、21 | 是否同时回答禁止行为、条件和手册明示的原因 |
| 多要点与多条件 | 2、6、10、14、18、22 | 是否漏掉菜单位置、操作环节、主机条件等要点 |
| 参数与操作步骤 | 3、7、11、15、19、23 | 是否混淆取值范围、建议值、方向或确认按键 |
| 部件与模式差异 | 4、8、12、16、20、24 | 是否把一个支架或模式的规则用于另一个 |

证据文件的 `row` 是从 1 开始的数据题号。每条 `evidence` 给出 `new.md` 从 1 开始的 `line`、该行内逐字匹配的 `quote` 和原始切片从 0 开始的 `chunk_index`。HTML 表格只截取有关菜单项。`qa_sha256` 对“问题 + 换行符 LF + 答案”的 UTF-8 字节求摘要，便于识别问答改动。修改题目或答案后，应重新人工核对事实，再更新证据。

## 本地验证与日志

在项目根目录用 PowerShell 执行下段即可复核。它仅使用项目 `.venv` 和标准库，读取本地文件，不调用模型或数据库。成功时只输出题数、覆盖类别数和切片数。断言失败时输出代码位置，可据此检查来源漂移、错行、错片或问答文本变动。自动检查不判断参考答案的语义质量。

```powershell
$env:PYTHONUTF8 = '1'
@'
import csv
import hashlib
import json
from collections import Counter
from pathlib import Path

data = Path('kb/eval/eval_doc')
e = json.loads((data / 'qa.evidence.json').read_text(encoding='utf8'))
source = Path(e['source_path'])
digest = lambda b: hashlib.sha256(b).hexdigest()
assert digest(source.read_bytes()) == e['source_sha256']
lines = source.read_text(encoding='utf-8-sig').splitlines()
load = lambda path: json.loads(Path(path).read_text(encoding='utf8'))
report, backup = load(e['import_report']), load(e['chunk_backup'])
assert report['status'] == 'PASS' and 'node_import_milvus' in report['completed_nodes']
assert report['task_id'] == backup['task_id']
assert Path(report['markdown_path']).name == source.name
assert Path(report['markdown_path']).as_posix().endswith('/' + e['source_path'])
assert Path(report['chunk_backup_path']).as_posix().endswith('/' + e['chunk_backup'])
assert report['checks']['active_version'] == backup['milvus_import_version'] == e['import_version']
assert backup['item_name'] == e['item_name'] and backup['chunk_storage_status'] == 'stored'
chunks = {c['index']: c for c in backup['chunks']}
assert report['checks']['readback_count'] == len(chunks) == e['readback_count']
with (data / 'qa.csv').open(encoding='utf8', newline='') as f:
    reader = csv.DictReader(f, strict=True)
    assert reader.fieldnames == ['question', 'answer']
    rows = list(reader)
cases = e['cases']
assert len(rows) == len(cases) == len({r['question'] for r in rows}) == 24
categories = Counter(c['category'] for c in cases)
assert categories == dict.fromkeys(['安全警告与原因', '多要点与多条件', '参数与操作步骤', '部件与模式差异'], 6)
used = set()
for i, (row, case) in enumerate(zip(rows, cases), 1):
    question, answer = row['question'], row['answer']
    assert len(row) == 2 and answer.strip() and question.startswith(e['item_name'])
    assert i == case['row'] and question == case['question']
    assert digest((question + '\n' + answer).encode()) == case['qa_sha256']
    assert case['evidence']
    for ref in case['evidence']:
        n, text, k = ref['line'], ref['quote'], ref['chunk_index']
        assert text and 1 <= n <= len(lines) and text in lines[n-1]
        c = chunks[k]
        assert c['start_line'] <= n <= c['end_line'] and text in c['content']
        used.add(k)
print(f'PASS  {len(rows)} cases, {len(categories)} categories, {len(used)} source chunks')
'@ | .venv/Scripts/python.exe -
```

## 离线切分对照

使用[切分对照入口](../kb/eval/compare_split.py)可比较两组参数。它复用导入流程的 `build_document_chunks`，在内存中切分同一份手册。启动时先验证原文 SHA-256，再把每条引文定位到标注行的唯一字符区间。摘要不符、引文找不到或在该行有多个匹配都会报错。对照过程不读取密钥、不加载模型、不检索或写入数据库。

```powershell
.venv/Scripts/python.exe -m kb.eval.compare_split
.venv/Scripts/python.exe -m kb.eval.compare_split --output outputs/eval/my_split_comparison.json
.venv/Scripts/python.exe -m unittest discover -s tests -p check_eval_split_boundaries.py
```

标准输出为 JSON，可用 `--output` 另存到新文件。进度和计数发到标准错误，不含引文、向量或模型文本。异常只记录类型与位置，失败退出码为 1。回归测试验证同一引文在其他行出现时仍以标注位置为准，并检查原文摘要不符时会终止。

| 最大 / 最小目标字符数 | 切片数 | 完整落在单片内的引文 / 标注 | 各条引文均完整的题数 / 总题数 |
| --- | ---: | ---: | ---: |
| 1200 / 200 | 48 | 43 / 43 | 24 / 24 |
| 600 / 120 | 73 | 43 / 43 | 24 / 24 |

[本次运行的 JSON](../outputs/eval/split_boundary_b3_241h_20261208.json) 仅反映标注引文是否被切片边界截断。一道题的不同引文可以分属不同切片。结果不能说明检索能找回哪些片段，也不能据此判断哪组参数的 RAGAS 分数更高。
