"""生成真实联调用两页 PDF：中文文本/表格/图形，以及纯扫描页。"""

from pathlib import Path
import io

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas
from reportlab.platypus import Table, TableStyle
import pypdfium2 as pdfium


root = Path(__file__).resolve().parents[1]
output = root / "output" / "pdf"
temporary = root / "tmp" / "pdfs"
output.mkdir(parents=True, exist_ok=True)
temporary.mkdir(parents=True, exist_ok=True)
pdfmetrics.registerFont(TTFont("Chinese", "C:/Windows/Fonts/simhei.ttf"))
width, height = A4
scan_source = io.BytesIO()
scan = canvas.Canvas(scan_source, pagesize=A4)
scan.setFont("Chinese", 23)
scan.drawString(50, height - 75, "扫描页验收")
scan.setFont("Chinese", 16)
scan.drawString(50, height - 125, "OCR2468")
scan.drawString(50, height - 170, "门店营业时间：09:00-21:00。")
scan.drawString(50, height - 215, "本页仅包含扫描图片，没有可复制的文字层。")
scan.save()
with pdfium.PdfDocument(scan_source.getvalue()) as source:
    scan_bitmap = source[0].render(scale=2).to_pil()

chart_source = io.BytesIO()
chart = canvas.Canvas(chart_source, pagesize=(460, 190))
chart.setFont("Helvetica", 15)
chart.drawString(25, 165, "Weekly stock movement")
for x, bar_height, label in [(65, 85, "IN"), (180, 50, "OUT"), (295, 110, "STOCK")]:
    chart.setFillColor(colors.HexColor("#287d9c"))
    chart.rect(x, 35, 65, bar_height, fill=1, stroke=0)
    chart.setFillColor(colors.black)
    chart.setFont("Helvetica", 11)
    chart.drawString(x, 17, label)
chart.save()
with pdfium.PdfDocument(chart_source.getvalue()) as source:
    chart_bitmap = source[0].render(scale=2).to_pil()

target = output / "mineru_smoke.pdf"
document = canvas.Canvas(str(target), pagesize=A4)
document.setTitle("掌柜智库 MinerU 部署验收样例")
document.setFont("Chinese", 24)
document.drawString(50, height - 70, "掌柜智库解析验收")
document.setFont("Chinese", 13)
document.drawString(50, height - 110, "验收编号：STORE-2026-001")
document.drawString(50, height - 142, "此文件仅用于测试任务分发、PDF解析和资源下载。")
document.drawString(50, height - 174, "以下为虚构的门店采购记录。")
table = Table([
    ["物料", "单价（元）", "数量", "金额（元）"],
    ["咖啡豆", "100", "2", "200"],
    ["纸杯", "20", "3", "60"],
    ["合计", "", "", "260"],
], colWidths=[150, 110, 80, 150], rowHeights=38)
table.setStyle(TableStyle([
    ("FONTNAME", (0, 0), (-1, -1), "Chinese"),
    ("FONTSIZE", (0, 0), (-1, -1), 13),
    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e6f0f4")),
    ("GRID", (0, 0), (-1, -1), 0.6, colors.HexColor("#89989e")),
    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ("ALIGN", (1, 0), (-1, -1), "CENTER"),
]))
table.wrapOn(document, 490, 180)
table.drawOn(document, 50, height - 370)
document.drawImage(ImageReader(chart_bitmap), 60, 205, width=460, height=190)
document.setFont("Chinese", 11)
document.drawString(50, 155, "图 1：测试图表，用于验证图片资源是否随正文返回。")
document.drawString(50, 50, "1 / 2")
document.showPage()
document.drawImage(ImageReader(scan_bitmap), 0, 0, width=width, height=height)
document.save()
print(target)
