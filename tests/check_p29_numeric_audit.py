"""独立模拟数据验证与性能采样，不连接外部服务。"""
from copy import deepcopy
import json
from math import ceil
from pathlib import Path
from statistics import median
import sys
from time import perf_counter_ns
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from app.query_process.numeric_audit import audit_answer


def doc(text,item_name="",**fields):
    return dict(text=text,item_name=item_name,source_type="milvus",**fields)


class CheckNumeric(unittest.TestCase):
    def audit(self,q,a,text,expected,**options):
        documents = [doc(text)] if isinstance(text,str) else text
        original = deepcopy(documents)
        result = audit_answer(q,a,documents,**options)
        self.assertEqual(result["status"],expected,result["reasons"])
        self.assertEqual(documents,original)
        return result

    def test_aliases_and_fullwidth(self):
        self.audit("净重？","重量１．２５千克［１］。","设备净重 1.250 kg","supported")
        self.audit("刷新率？","刷新率 120㎐[1]。","刷新频率 120 赫兹","supported")
        self.audit("保修期？","两年[1]。","保修期 2 年","supported")
        self.audit("分辨率？","分辨率 1920×1080[1]","分辨率 1920 x 1080","supported")
        self.audit("亮度？","亮度 300 尼特[1]","亮度300cd/m²","supported")
        self.audit("打印速度？","每分钟打印速度 30ppm[1]","打印速度 30 页/分钟","supported")

    def test_models(self):
        out=self.audit("B3-241H 多少瓦？","B3-241H 未说明功耗 [1]。","5G 网络，USB3.0","abstained")
        self.assertEqual(out["numeric_count"],0)
        self.audit("B3-241H 功耗多少？","B3-241H 功耗 120W[1]。",
                   [doc("功耗120W","B3-241H")],"supported")
        self.audit("B3-241H 功耗？","功耗120W[1]。",[doc("功耗120W","B3-242H")],"unsupported")
        self.audit("B3-241H 功耗？","B3-242H 功耗120W[1]。",[doc("功耗120W","B3-242H")],"unsupported")
        self.audit("A100 和 B200 内存各是多少？","A100 内存8GB[1]，B200 内存16GB[2]。",
                   [doc("内存8GB","A100"),doc("内存16GB","B200")],"supported")

    def test_citations(self):
        self.audit("重量？","净重1.5kg。[1]","净重1.5kg","supported")
        self.audit("重量？","净重小于1.5kg[1]","净重1.5kg","review")
        self.audit("重量？","净重1.5kg[1]","净重不超过1.5kg","review")
        self.audit("内存和硬盘？","内存8GB、硬盘16GB[1]","内存8GB、硬盘16GB","review")
        self.audit("重量？","重量 3kg","重量 3kg","unsupported")
        self.audit("重量？","重量 3kg[M1]","重量 3kg","unsupported")
        self.audit("重量？","重量 3kg[2]。",[doc("重量 3kg"),doc("重量 5kg")],"unsupported")
        self.assertTrue(self.audit("重量？","重量 3kg[0]。","重量 3kg","unsupported")["invalid_marker"])
        self.audit("重量？","重量 3kg[1][2]。",[doc("重量 3kg"),doc("重量 5kg")],"supported")
        self.audit("内存和硬盘容量？","内存8GB[1]，硬盘16GB[2]。",
                   [doc("内存8GB"),doc("硬盘16GB")],"supported")

    def test_attribute(self):
        self.audit("显存容量？","显存8GB[1]。","内存8GB","unsupported")
        self.audit("存储容量？","硬盘8GB[1]。","硬盘8TB","unsupported")
        self.audit("待机功耗？","3W[1]。","工作功率 3 W","unsupported")
        self.audit("待机功耗？","3W[1]。","功率 3 W","review")
        self.audit("工作温度？","温度 35℃[1]。","工作温度35°C","supported")
        self.audit("机身净重？","重量2kg[1]。","毛重2kg","unsupported")
        self.audit("传输速率？","传输速率10MB/s[1]。","传输速率10Mbps","unsupported")
        self.audit("额定功率？","20W[1]。","20W","review")

    def test_signed_values_and_query_scope(self):
        self.audit("工作温度？","工作温度为 45 ℃[1]","工作温度为 +45°C","supported")
        self.audit("工作温度？","工作温度为 45 ℃[1]","工作温度为 -45°C","unsupported")
        self.audit("工作温度上限？","45 ℃[1]","工作温度 -10℃ ~ +45℃","review")
        self.audit("蓝牙工作电压？","工作电压 1.8 V[1]","NFC 工作电压 1.8 V","unsupported")
        self.audit("蓝牙工作电压？","NFC 工作电压 1.8 V[1]","NFC 工作电压 1.8 V","unsupported")
        self.audit("蓝牙工作电压？","1.8 V[1]","Bluetooth 工作电压 1.8 V","supported")
        self.audit("WAN 口带宽？","带宽 100Mbps[1]","LAN 口带宽 100Mbps","unsupported")
        self.audit("实测 TCP 吞吐量？","300Mbps[1]","无线传输速率 300Mbps","unsupported")
        self.audit("标称速率？","300Mbps[1]","速率 300Mbps","review")
        self.audit("H3C ER100 带宽？","H3C ER100 带宽 300Mbps[1]",
                   [doc("带宽300Mbps","H3C ER200")],"unsupported")

    def test_tables(self):
        table="| 型号 | 内存(GB) | 硬盘(GB) |\n|---|---|---|\n|P100|8|256|\n|P200|16|512|"
        self.audit("P100内存？","内存8GB[1]",table,"supported")
        self.audit("P100内存？","内存256GB[1]",table,"unsupported")
        self.audit("P100内存？","内存16GB[1]",table,"unsupported")
        self.audit("重量？","重量1.2kg[1]","<table><tr><th>参数</th><th>数值</th></tr>"
                   "<tr><td>重量</td><td>1.2 kg</td></tr></table>","supported")
        self.audit("净重？","净重1.2kg[2]",[doc("|型号|净重(kg)|"),doc("|设备|1.2|")],"review")
        self.audit("重量？","重量1.2kg[1]","<table><tr><td rowspan='2'>重量</td><td>1.2kg</td></tr></table>","review")

    def test_gaps(self):
        self.audit("重量？","手册未给出重量。",[],"abstained")
        self.audit("设备重量？","未提及重量，但功耗为30W[1]。","功耗30W","unsupported")
        self.audit("设备重量和功耗？","未提及重量，但功耗为30W[1]。","功耗30W","partial")
        self.audit("设备信息？","未提及重量，但功耗为30W[1]。","功耗30W","partial",single_attribute=False)
        self.audit("设备重量？","当前手册未说明重量是否为 20kg。",[],"review")
        self.audit("尺寸？","答案是 123[1]。","尺寸为123","review")
        self.audit("怎么重启？","按电源键[1]。","按电源键。","not_applicable")

    def test_private(self):
        result=self.audit("秘密客户","秘密机型，功耗约87654W[1]。","秘密段落，功耗87654W。","supported")
        self.assertNotIn("秘密",str(result))
        self.assertNotIn("87654",str(result))


def timing():
    from platform import python_version
    fill = "这是模拟设备安装说明，操作之前请查看设备标签。"
    def pad(n):
        return (fill*(n//len(fill)+1))[:n]
    table = "| 型号 | 内存(GB) | 硬盘(GB) |\n| --- | --- | --- |\n" + "\n".join(
        f"|P{100+i}|{8*(i+1)}|256|" for i in range(36))
    cases = {
        "single_1200":("重量？","净重1.5kg[1]",[doc(pad(1190)+"。净重1.5kg")]),
        "split_6000":("内存和功耗？","内存16GB[1]，功耗15W[2]。",
                      [doc(pad(2990)+"。内存16GB"),doc(pad(2990)+"。功率15W")]),
        "table_36":("P123内存？","P123 内存192GB[1]",[doc(table)]),
        "gap":("续航多久？","手册未说明，电池容量4300mAh[1]。",[doc("电池容量4300mAh")]),
        "long_24000":("内存和硬盘及功率？","内存16GB[1]，硬盘1TB[2]，功率30W[3]。",
                      [doc(pad(7990)+"。"+s) for s in ("内存16GB","硬盘1TB","功率30W")]),
    }
    times={name:[] for name in cases}
    status={}
    for cycle in range(210):
        for name,args in cases.items():
            start=perf_counter_ns()
            result=audit_answer(*args)
            duration=(perf_counter_ns()-start)/1e6
            status[name]=result["status"]
            if cycle>=10:
                times[name].append(duration)
    def stats(samples):
        p95=sorted(samples)[ceil(len(samples)*.95)-1]
        return dict(n=len(samples),p50_ms=round(median(samples),4),p95_ms=round(p95,4),
                    max_ms=round(max(samples),4),p95_lt_5ms=p95<5)
    summary=dict(python=python_version(),synthetic=True,warmups_per_case=10,
                 combined=stats(sum(times.values(),[])),
                 groups={k:dict(**stats(v),input_chars=sum(len(d["text"]) for d in cases[k][2]),
                                status=status[k]) for k,v in times.items()})
    out=ROOT/"outputs/retrieval_eval/p29_numeric_20261219/latency.json"
    out.parent.mkdir(parents=True,exist_ok=True)
    out.write_text(json.dumps(summary,indent=2)+"\n",encoding="utf8")
    print(json.dumps(summary))


if __name__=="__main__":
    if "--timing" in sys.argv:
        timing()
    else:
        unittest.main()
