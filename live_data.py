"""
live_data.py
คัดข้อมูลทดสอบออกจากหน้าจอ — ใส่ค่าในคอลัมน์ "TEST" (หลังบ้านใน Google Sheet) ของแถวที่ต้องการซ่อน

- คอลัมน์ TEST ต่อท้ายใน sheet Incidents (และ Jobs ถ้าต้องการซ่อนเป็นรายงาน)
- ค่าใดๆ ที่ไม่ว่าง = ซ่อน (เช่น Y, 1, TRUE, test) ยกเว้น 0 / FALSE / N / NO / - ที่ถือว่าไม่ซ่อน
- งานสั่งการที่ติด TEST -> งาน (Jobs) ทุกใบของงานสั่งการนั้นถูกซ่อนตามไปด้วย ไม่ต้องติดทีละใบ
- ยังไม่ได้เพิ่มคอลัมน์ TEST ในชีต = ไม่มีอะไรถูกซ่อน (ทำงานเหมือนเดิม)
ข้อมูลยังอยู่ในชีตครบ แค่ไม่แสดงในตาราง/ตัวนับของหน้าติดตามงาน
"""

import sheets_client as sc

TEST_FLAG_COLUMN = "TEST"
_NOT_TEST_VALUES = {"", "0", "false", "n", "no", "-"}


def is_test_row(row: dict) -> bool:
    return str(row.get(TEST_FLAG_COLUMN, "") or "").strip().lower() not in _NOT_TEST_VALUES


def test_incident_ids() -> set:
    return {str(i.get("IncidentID")) for i in sc.get_all_records("Incidents") if is_test_row(i)}


def live_incidents() -> list:
    """Incidents ทั้งหมดที่ไม่ติด TEST"""
    return [i for i in sc.get_all_records("Incidents") if not is_test_row(i)]


def live_jobs() -> list:
    """Jobs ทั้งหมดที่ไม่ติด TEST และไม่ได้อยู่ใต้งานสั่งการที่ติด TEST"""
    hidden = test_incident_ids()
    return [
        j for j in sc.get_all_records("Jobs")
        if not is_test_row(j) and str(j.get("IncidentID", "")) not in hidden
    ]
