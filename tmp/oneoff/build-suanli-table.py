# -*- coding: utf-8 -*-
"""把「算力租赁概念」表格图片转成 xlsx + md 两份文件。

数据来源：用户提供的开盘啦 App 截图（26-08-04 创建，26-12-01 更新）。
"""
import os

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

# 本文件在 tmp/oneoff/ 下，向上 3 层才是仓库根
OUT_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "tmp", "算力租赁概念")

TITLE = "算力租赁概念"
META = "板块涨跌 -2.86%｜26-08-04 创建，26-12-01 更新｜数据来源：开盘啦"

# (大类, [(子类 or None, [股票...])])
DATA = [
    ("规划算力", [(None, [
        "大位科技", "润建股份", "东易日盛", "华孚时尚",
        "华策影视", "首都在线", "奥飞数据", "湖北广电",
        "海兰信", "蜂助手", "贵广网络", "汇纳科技",
    ])]),
    ("落地算力", [(None, [
        "莲花控股", "利通电子", "华升股份", "中贝通信",
        "宏景科技", "盛视科技", "行云科技", "奥瑞德",
        "艾布鲁", "高乐股份", "航锦科技", "南兴股份",
        "群兴玩具", "奥飞数据", "优刻得", "亚康股份",
        "光环新网", "锦鸡股份", "平治信息", "江苏有线",
        "迈信林",
    ])]),
    ("算力服务", [
        ("云计算", ["鸿博股份", "青云科技", "优刻得", "中青宝", "盈峰环境",
                    "蜂助手", "宇顺电子"]),
        ("解决方案", ["三人行", "佳力图", "罗曼股份", "深城交", "蕾奥规划"]),
        ("算力调度平台", ["证通电子", "天娱数科", "直真科技", "朗科科技",
                          "安诺其", "神州泰岳"]),
        ("其他", ["美利云", "东易日盛", "智微智能", "数据港", "润泽科技",
                  "协鑫能科", "深桑达A", "世纪华通", "奥尼电子", "顺网科技",
                  "东方材料", "锦鸡股份", "开普云", "金海高科", "农尚环境"]),
    ]),
    ("业务覆盖", [(None, ["奥瑞德", "长信科技", "安联锐视"])]),
    ("其他", [(None, [
        "华胜天成", "中嘉博创", "智微智能", "香江控股",
        "东方新能", "协创数据", "东阳光", "云赛智联",
        "中青宝", "国恩股份", "扬电科技", "农尚环境",
    ])]),
]

# 图里高亮成红色的个股
HIGHLIGHT = {"证通电子"}


def all_stocks():
    out = []
    for major, groups in DATA:
        for sub, stocks in groups:
            for s in stocks:
                out.append((major, sub, s))
    return out


def write_xlsx(path):
    """按图还原版式：大类/子类各自纵向合并，股票每行 4 只。

    行数从 81 行压到 12 行——和原图行数一致，便于逐行对照。
    """
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "算力租赁概念"

    head_fill = PatternFill("solid", fgColor="C00000")
    major_fill = PatternFill("solid", fgColor="FCE4EC")
    sub_fill = PatternFill("solid", fgColor="EDEDED")
    thin = Side(style="thin", color="BFBFBF")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    center = Alignment(horizontal="center", vertical="center", wrap_text=True)
    stock_align = Alignment(horizontal="left", vertical="center", wrap_text=True)

    ws["A1"] = TITLE
    ws["A1"].font = Font(size=14, bold=True, color="FFFFFF")
    ws["A1"].fill = head_fill
    ws["A1"].alignment = center
    ws.merge_cells("A1:C1")

    ws["A2"] = META
    ws["A2"].font = Font(size=9, color="666666")
    ws["A2"].alignment = Alignment(horizontal="left", vertical="center")
    ws.merge_cells("A2:C2")

    for c, h in enumerate(["大类", "子类", "股票"], 1):
        cell = ws.cell(row=3, column=c, value=h)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = head_fill
        cell.alignment = center
        cell.border = border

    row = 4
    for major, groups in DATA:
        major_start = row
        for sub, stocks in groups:
            block_start = row
            for i in range(0, len(stocks), 4):
                cell = ws.cell(row=row, column=3, value="　".join(stocks[i:i + 4]))
                cell.alignment = stock_align
                if any(s in HIGHLIGHT for s in stocks[i:i + 4]):
                    cell.font = Font(color="C00000", bold=True)
                row += 1
            # 子类名写在 B 列首行并纵向合并
            if sub:
                ws.cell(row=block_start, column=2, value=sub)
                ws.cell(row=block_start, column=2).alignment = center
                ws.cell(row=block_start, column=2).fill = sub_fill
                if row - block_start > 1:
                    ws.merge_cells(start_row=block_start, start_column=2,
                                   end_row=row - 1, end_column=2)
            for r in range(block_start, row):
                ws.cell(row=r, column=2).border = border
                ws.cell(row=r, column=3).border = border
        # 大类名写在 A 列首行并纵向合并
        ws.cell(row=major_start, column=1, value=major)
        ws.cell(row=major_start, column=1).alignment = center
        ws.cell(row=major_start, column=1).fill = major_fill
        ws.cell(row=major_start, column=1).font = Font(bold=True, size=11)
        if row - major_start > 1:
            ws.merge_cells(start_row=major_start, start_column=1,
                           end_row=row - 1, end_column=1)
        for r in range(major_start, row):
            ws.cell(row=r, column=1).border = border

    ws.column_dimensions["A"].width = 13
    ws.column_dimensions["B"].width = 15
    ws.column_dimensions["C"].width = 42
    ws.freeze_panes = "A4"
    ws.sheet_view.zoomScale = 110

    ws.row_dimensions[1].height = 26

    # 第二张表：按大类统计，方便核对
    ws2 = wb.create_sheet("分类统计")
    ws2["A1"] = "大类"
    ws2["B1"] = "子类"
    ws2["C1"] = "数量"
    for c in range(1, 4):
        cell = ws2.cell(row=1, column=c)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = head_fill
        cell.alignment = Alignment(horizontal="center")
        cell.border = border
    r = 2
    for major, groups in DATA:
        total = 0
        for sub, stocks in groups:
            ws2.cell(row=r, column=1, value=major).border = border
            ws2.cell(row=r, column=2, value=sub or "-").border = border
            ws2.cell(row=r, column=3, value=len(stocks)).border = border
            total += len(stocks)
            r += 1
        if len(groups) > 1:
            ws2.cell(row=r, column=1, value=major).border = border
            ws2.cell(row=r, column=2, value="小计").border = border
            ws2.cell(row=r, column=3, value=total).border = border
            ws2.cell(row=r, column=1).font = Font(bold=True)
            ws2.cell(row=r, column=2).font = Font(bold=True)
            ws2.cell(row=r, column=3).font = Font(bold=True)
            r += 1
    ws2.cell(row=r, column=1, value="合计").font = Font(bold=True)
    ws2.cell(row=r, column=2, value="")
    ws2.cell(row=r, column=3, value=len(all_stocks())).font = Font(bold=True)
    ws2.column_dimensions["A"].width = 14
    ws2.column_dimensions["B"].width = 16
    ws2.column_dimensions["C"].width = 10

    wb.save(path)


def write_md(path):
    rows = all_stocks()
    total = len(rows)
    lines = [
        f"# {TITLE}",
        "",
        f"> {META}",
        "",
        f"全表共 **{total}** 只个股，分 **{len(DATA)}** 大类。"
        f"图中红色高亮的「证通电子」已加粗标注。",
        "",
    ]
    idx = 1
    for major, groups in DATA:
        lines.append(f"## {major}")
        lines.append("")
        for sub, stocks in groups:
            if sub:
                lines.append(f"### {sub}")
                lines.append("")
            for s in stocks:
                name = f"**{s}**" if s in HIGHLIGHT else s
                lines.append(f"{idx}. {name}")
                idx += 1
            lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## 分类统计")
    lines.append("")
    for major, groups in DATA:
        cnt = sum(len(s) for _, s in groups)
        if len(groups) > 1:
            detail = "　".join(f"{sub} {len(s)} 只" for sub, s in groups)
            lines.append(f"- **{major}**：{cnt} 只（{detail}）")
        else:
            lines.append(f"- **{major}**：{cnt} 只")
    lines.append(f"- **合计**：{total} 只")
    lines.append("")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines))


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    xlsx = os.path.join(OUT_DIR, "算力租赁概念.xlsx")
    md = os.path.join(OUT_DIR, "算力租赁概念.md")
    write_xlsx(xlsx)
    write_md(md)
    rows = all_stocks()
    print(f"总股票数：{len(rows)}")
    for major, groups in DATA:
        cnt = sum(len(s) for _, s in groups)
        print(f"  {major}: {cnt}")
    print("xlsx:", xlsx)
    print("md:", md)


if __name__ == "__main__":
    main()
