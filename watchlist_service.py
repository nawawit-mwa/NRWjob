"""
watchlist_service.py
รายการ DMA ที่เฝ้าดู (watchlist) ของผู้ใช้แต่ละคน — ใช้เป็นตัวกรองในหน้า "ติดตามงาน"

เก็บใน Google Sheet tab "DmaWatchlist" (ต้องสร้าง tab นี้เองก่อน พร้อม header แถวแรก):
    UserID | ZoneIDs | UpdatedAt
- 1 แถวต่อ 1 ผู้ใช้ (ไม่ใช่ 1 แถวต่อ DMA) — บันทึกทั้งรายการด้วย API call เดียว ไม่ชนโควตา
- ZoneIDs = ZoneID คั่นด้วยจุลภาค เช่น "Z1,Z7,Z12"
"""

from datetime import datetime

import sheets_client as sc

WATCHLIST_SHEET_NAME = "DmaWatchlist"


def _split(value) -> list:
    return [z.strip() for z in str(value or "").split(",") if z.strip()]


def get_watchlist(user_id: str) -> list:
    """คืน list ของ ZoneID ที่ผู้ใช้คนนี้เฝ้าดู (ว่าง = ยังไม่เคยเลือก)
    ถ้ายังไม่ได้สร้าง tab DmaWatchlist ใน Sheet -> ValueError (จาก sheets_client.get_worksheet)"""
    row = sc.find_one(WATCHLIST_SHEET_NAME, "UserID", user_id)
    return _split(row.get("ZoneIDs")) if row else []


def save_watchlist(user_id: str, zone_ids: list) -> list:
    """เขียนทับรายการ DMA ที่เฝ้าดูของผู้ใช้คนนี้ทั้งชุด (ตัดค่าซ้ำ คงลำดับเดิม) คืน list ที่บันทึกจริง"""
    clean = list(dict.fromkeys(z.strip() for z in zone_ids if z and z.strip()))
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    value = ",".join(clean)
    if sc.find_one(WATCHLIST_SHEET_NAME, "UserID", user_id):
        sc.update_row(WATCHLIST_SHEET_NAME, "UserID", user_id, {"ZoneIDs": value, "UpdatedAt": now})
    else:
        sc.append_row(WATCHLIST_SHEET_NAME, {"UserID": user_id, "ZoneIDs": value, "UpdatedAt": now})
    return clean
