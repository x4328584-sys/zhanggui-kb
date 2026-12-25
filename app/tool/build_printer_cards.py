"""用人工复核过的规格和定位短语构建本地索引。只读取当前版本，不写业务库。"""
import hashlib
import json
import os
from pathlib import Path
import re
import unicodedata

from dotenv import dotenv_values
from deploy.recovery.catalog import ROOT, read, snapshot

TARGET = ROOT / ".local" / "selection" / "printers.json"

# 每行包含定位短语、可用于筛选的属性、可展示的结论。系列的限制条件保留在结论中。
# 多个短语必须在同一个切片内。未核准的特性保持未知。
REVIEWED = {
    "CS2610DNW": [
        (["自动双面打印是","彩色最快10面/分钟","Letter或A4尺寸"], "auto color duplex10", "A4 自动双面，黑白和彩色均最快 10 面/分钟"),
        (["接口规格","1000Base-T","无线局域网"], "wired wifi", "有千兆网口，也能接无线局域网"),
    ],
    "LJ2680DN": [
        (["打印机规格自动双面打印是","双面最快15面/分钟","7.5张/分钟","A4或Letter尺寸"], "auto duplex15", "A4 自动双面最快 15 面/分钟（7.5 张纸/分钟）"),
        (["以太网10Base-T/100Base-TX","网络服务(打印)"],"wired","可通过有线以太网共享打印"),
        (["打印机类型激光"],"laser","激光打印"),
        (["打印(静音模式)LpAm=45dB"],"quiet","有静音打印模式"),
    ],
    "Pantum P3500": [
        (["本机驱动程序支持普通纸的自动双面打印","A4、Letter"],"auto","普通 A4 纸可自动双面打印"),
        (["最大月打印量","80,000页","A433ppm"],"max80000","A4 标称 33 页/分钟，最大月打印量 80,000 页，不能据此认定长期建议印量"),
        (["1000Base-T(除USB型号)","仅Wi-Fi型号"],"wired_variant wifi_variant","纯 USB 版没有该网口，无线连接须选 Wi-Fi 版"),
        (["P3500Series黑白单功能激光打印机"],"mono laser","黑白单功能激光机"),
    ],
    "Z35打印机": [
        (["自动双面纸张尺寸","A4,Letter","有线网络|支持","550页"],"auto wired tray","支持 A4 自动双面和有线网络，纸盒标称容量 550 页（70 g/m² 纸）"),
        (["每分钟35页(A4,600dpi)"],"speed35","A4、600 dpi 的标称打印速度为 35 页/分钟"),
    ],
    "GC251 DNS": [
        (["每月建议打印张数1,500张","每月最大打印张数15,000张","双面打印单元内建","10/100MbpsEthernet"],
         "duplex wired suggested1500","内置双面打印单元，带有线网口，建议每月打印 1,500 张"),
    ],
    "联想至像 Z1": [
        (["自动双面打印纸张尺寸A4/Letter","IEEE802.11b/g/n"],"auto wifi","支持 A4 自动双面和无线连接"),
        (["黑白激光多功能双面一体机"],"mono laser","黑白激光多功能一体机"),
        (["扫描类型平板"],"scan","可用平板扫描"),
    ],
    "Pantum P3030D": [
        (["图示自动双面打印"],"auto","支持自动双面打印"),
        (["P3030D黑白激光打印机"],"mono laser","黑白激光机"),
    ],
    "Pantum P3000 Series高速黑白激光打印机": [
        (["图示功能自动双面打印"],"auto","手册列出自动双面打印"),
        (["P3000Series高速黑白激光打印机"],"mono laser","黑白激光机"),
    ],
    "华为擎云 P5 激光多功能一体机": [
        (["双面打印支持的纸张规格为A4、Letter"],"duplex","可选 A4、Letter 双面打印，未核实自动翻面"),
        (["LAN口(网口)插入网线"],"wired","带有线网口"),
        (["快速复印","打印、扫描功能"],"copy scan","面板可复印，扫描需在电脑端配置"),
    ],
    "HUAWEI PixLab B5": [
        (["可根据需要选择双面打印(沿长边翻转)"],"duplex","可选长边或短边翻转，未核实自动翻面"),
    ],
    "M3070系列": [
        (["使用自动双面打印功能时","M3070DNA","自动在纸张两面打印"],"auto_variant","系列内有自动双面机型，须核对具体后缀"),
        (["按此键可开始复印。按此键可开始扫描文档"],"copy scan","手册提供复印、扫描操作"),
    ],
    "M3系列&T3&M3470系列": [
        (["使用自动双面打印功能时,选择A4尺寸的纸张"],"auto_variant","系列内有 A4 自动双面机型，须核对具体后缀"),
        (["按此键可开始复印。按此键可开始扫描文档"],"copy scan","手册提供复印、扫描操作"),
        (["接口规格","无线局域网","10Base-T/100Base-TX"],"wifi_variant wired_variant","可选网络版本，有线接口须核对具体后缀"),
    ],
    "Z26通用机型打印机": [
        (["带自动双面打印功能的机型使用流程","不带自动双面打印功能"],"auto_variant","系列内有不同的翻面方式，须确认自动双面版本"),
        (["无线网络连接IEEE802.11b/g/n"],"wifi_variant","有 2.4 GHz 无线机型"),
    ],
    "Z26 MIC机型打印机": [
        (["有线网络接口|10/100BASE-TX以太网端口"],"wired","有 10/100BASE-TX 网口"),
    ],
    "Panda Pro系列打印机": [
        (["手动双面打印时打印第二面"],"manual","手册给出手动翻面操作"),
        (["Wi-Fi802.11b/g/n"],"wifi","支持 Wi-Fi 连接"),
    ],
    "Z2": [(["手动双面打印时打印第二面"],"manual","手册给出手动翻面操作")],
}
for name in ("M7208W Pro", "M7268/M7268W", "LJ2268/LJ2268W"):
    REVIEWED[name] = [
        (["手动双面打印如果您想进行双面打印"],"manual","手册给出手动翻面操作"),
        (["仅限带Wi-Fi机型"],"wifi_variant","无线连接须选带 Wi-Fi 的版本"),
    ]
for name in ("联想至像 CM407/CM408", "联想至像 CS407"):
    REVIEWED[name] = [
        (["手动双面打印纸张的一面打印完成后进行手动翻转"],"manual","双面打印需要手动翻纸"),
        (["一般模式多页打印速度","彩色每分钟4页"],"color","一般模式下彩色多页打印标称 4 页/分钟"),
    ]


def normalize(text):
    return re.sub(r"\s+|<[^>]*>|!\[.*?\]\([^)]*\)|https?://[^\s)]*", "",
                  unicodedata.normalize("NFKC",text))


def compile_card(version, name, path, rules):
    chunks = read(path)["chunks"]
    contents = [normalize(c["content"]) for c in chunks]
    specs = []
    for anchors,features,label in rules:
        found = [i for i,t in enumerate(contents) if all(s in t for s in anchors)]
        if not found:
            raise ValueError(f"待重新核对的手册条目 {name} {features}")
        chunk = chunks[found[0]]
        if chunk["import_version"]!=version or chunk["item_name"]!=name:
            raise ValueError("手册版本不匹配")
        specs.append(dict(features=features.split(), label=label, pk=int(chunk["pk"]),
                          chunk=chunk["source_chunk_id"], title=chunk["file_title"],
                          sha256=hashlib.sha256(chunk["content"].encode()).hexdigest()))
    return dict(name=name, version=version, specs=specs,
                source=chunks[0].get("source_file_sha256") or version)


def build():
    rows = list(snapshot(dotenv_values(ROOT/".env")))
    cards = []
    for version,name,path in sorted(rows,key=lambda r:r[1]):
        if name not in REVIEWED:
            continue
        card = compile_card(version, name, path, REVIEWED[name])
        cards.append(card)
        print("verified",name,len(card["specs"]),flush=True)
    if not cards:
        raise ValueError("当前版本没有已核准的打印机手册")
    TARGET.parent.mkdir(parents=True,exist_ok=True)
    tmp = TARGET.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(dict(catalog_size=len(rows),cards=cards),ensure_ascii=False,indent=2),encoding="utf8")
    os.replace(tmp,TARGET)
    print("catalog",len(rows),"printers",len(cards),"specs",sum(len(c["specs"]) for c in cards))


if __name__=="__main__":
    build()
