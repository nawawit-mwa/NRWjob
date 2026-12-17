"""
build_nf_yearly_stats.py
แปลงไฟล์ NF สถิติรายปีงบ (nf_lowest_YYYYMMDD_HHMM.xlsx) เป็น static/data/nf_yearly_stats.json
สำหรับหน้า "สถิติ NF รายปีงบ" (/nf-yearly) ของ NRW Job

วิธีใช้ (รันที่เครื่องที่มี repo NRWjob แล้ว commit + push ไฟล์ json ขึ้น Render):
    python build_nf_yearly_stats.py "C:\\path\\nf_lowest_20261217_1223.xlsx"
    python build_nf_yearly_stats.py <xlsx> --out static/data/nf_yearly_stats.json

- อ่านเฉพาะชีต "สรุปรายตู้" (+ เวลา "สร้างเมื่อ" จากชีต "อ่านก่อน")
- ปีงบอ่านจากหัวคอลัมน์ "ปีงบ YYYY · ..." เอง — ไฟล์รอบหน้ามีปีงบเพิ่ม/เปลี่ยนก็ไม่ต้องแก้สคริปต์
- ต้องมี openpyxl (pip install openpyxl) — ใช้ที่เครื่องผู้ใช้เท่านั้น Render ไม่ต้องติดตั้ง
"""

import argparse
import json
import os
import re
import sys
from datetime import datetime

try:
    import openpyxl
except ImportError:
    sys.exit("ต้องติดตั้ง openpyxl ก่อน: pip install openpyxl")

SUMMARY_SHEET = "สรุปรายตู้"
README_SHEET = "อ่านก่อน"
BASE_COLUMNS = {"ภาค": "g", "สาขา": "b", "ชื่อ RTU": "r", "DMA": "d", "สัญญามาตร (Flow)": "c"}
# ลำดับค่าในอาร์เรย์รายปี (ต้องตรงกับ YEAR_FIELDS ใน templates/nf_yearly.html)
YEAR_FIELDS = [
    ("med", "NF median"),
    ("min", "NF ต่ำสุด"),
    ("rng", "ช่วงวันที่ต่ำสุด"),
    ("n3", "ช่วง 3 วันที่ใช้ได้"),
    ("nd", "วันที่มี NF"),
    ("cut", "% ค่าที่ถูกตัด"),
    ("note", "หมายเหตุ"),
]
YEAR_HEADER_RE = re.compile(r"^ปีงบ\s*(\d{4})\s*·\s*(.+)$")


def _clean(v):
    if v is None:
        return None
    if isinstance(v, float):
        return round(v, 2)
    if isinstance(v, str):
        v = v.strip()
        return v or None
    return v


def build(xlsx_path: str) -> dict:
    wb = openpyxl.load_workbook(xlsx_path, read_only=True, data_only=True)
    if SUMMARY_SHEET not in wb.sheetnames:
        sys.exit(f"ไม่พบชีต '{SUMMARY_SHEET}' ในไฟล์ {xlsx_path}")

    created_at = None
    if README_SHEET in wb.sheetnames:
        for row in wb[README_SHEET].iter_rows(values_only=True):
            if row and str(row[0] or "").strip() == "สร้างเมื่อ":
                created_at = str(row[1] or "").strip() or None

    rows_iter = wb[SUMMARY_SHEET].iter_rows(values_only=True)
    header = [str(h or "").strip() for h in next(rows_iter)]

    base_idx = {}
    for name, key in BASE_COLUMNS.items():
        if name not in header:
            sys.exit(f"ไม่พบคอลัมน์ '{name}' ในชีต {SUMMARY_SHEET}")
        base_idx[key] = header.index(name)

    # {ปีงบ: {field_key: column_index}}
    year_idx = {}
    for i, h in enumerate(header):
        m = YEAR_HEADER_RE.match(h)
        if not m:
            continue
        year, label = int(m.group(1)), m.group(2)
        for key, prefix in YEAR_FIELDS:
            if label.startswith(prefix):
                year_idx.setdefault(year, {})[key] = i
                break
    years = sorted(year_idx)
    if not years:
        sys.exit("ไม่พบคอลัมน์ 'ปีงบ YYYY · ...' ในชีตสรุปรายตู้")
    for y in years:
        missing = [k for k, _ in YEAR_FIELDS if k not in year_idx[y]]
        if missing:
            sys.exit(f"ปีงบ {y} ขาดคอลัมน์: {missing}")

    out_rows = []
    for row in rows_iter:
        if not row or not row[base_idx["r"]]:
            continue
        rec = {k: _clean(row[i]) for k, i in base_idx.items()}
        rec["y"] = [[_clean(row[year_idx[y][k]]) for k, _ in YEAR_FIELDS] for y in years]
        out_rows.append(rec)

    return {
        "source_file": os.path.basename(xlsx_path),
        "source_created_at": created_at,
        "converted_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "years": years,
        "year_fields": [k for k, _ in YEAR_FIELDS],
        "rows": out_rows,
    }


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("xlsx", help="ไฟล์ nf_lowest_*.xlsx")
    ap.add_argument("--out", default=os.path.join(here, "static", "data", "nf_yearly_stats.json"))
    args = ap.parse_args()

    data = build(args.xlsx)
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))

    last = data["years"][-1]
    with_last = sum(1 for r in data["rows"] if r["y"][-1][0] is not None)
    print(f"เขียน {args.out}")
    print(f"  RTU {len(data['rows'])} ตู้ · ปีงบ {data['years']} · มี NF median ปี {last}: {with_last} ตู้")
    print(f"  ไฟล์ต้นทางสร้างเมื่อ {data['source_created_at']}")


if __name__ == "__main__":
    main()
