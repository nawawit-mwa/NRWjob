"""
app.py
Flask Web App สำหรับ Smart NRW (NRW Job Management)

รันในเครื่อง (dev):   python app.py
รันบนเซิร์ฟเวอร์จริง (production): gunicorn app:app --bind 0.0.0.0:$PORT
(ดูขั้นตอน deploy ใน README.md หัวข้อ "Deploy บน Render")
"""

import os
from functools import wraps

from flask import Flask, render_template, request, redirect, url_for, session, flash, jsonify

import alert_service
import auth_service
import dashboard_service
import incident_service
import datetime as _dt
import job_service
import org_service
import remark_service
import sheets_client as sc
import trend_remark_service
import watchlist_service
from constants import (
    ROLE_ADMIN, ROLE_DEPUTY_GOVERNOR, ROLE_ASSISTANT_GOVERNOR, ASSIGNER_ROLES,
    ROLE_ENGINEER, ROLE_LEVELS, ROLE_FIELD_TECH, ROLE_CONTRACTOR,
)
from schema_setup import SHEET_SCHEMAS

app = Flask(__name__)
# ในเครื่อง (dev): ไม่ตั้ง SECRET_KEY ก็ได้ จะใช้ค่า fallback ด้านล่างแทน
# บน Render (production): ต้องตั้ง environment variable SECRET_KEY เป็นค่าสุ่มที่คาดเดาไม่ได้
app.secret_key = os.environ.get("SECRET_KEY", "dev-secret-key-change-me-in-production")


def _status_badge_class(status):
    """แปลงสถานะงานเป็น CSS class ของ badge สี — ใช้เป็น Jinja filter |status_class
    เพื่อไม่ต้องประกาศ macro status_badge ซ้ำในทุกไฟล์ template"""
    progress_statuses = {"มอบหมายแล้ว รอรับ", "รับงานแล้ว", "กำลังดำเนินการ", "ตีกลับ"}
    if status == "รอมอบหมาย":
        return "status-pending"
    if status in progress_statuses:
        return "status-progress"
    if status == "เสร็จ รอตรวจสอบ":
        return "status-verify"
    if status == "ปิดงาน":
        return "status-done"
    if status == "ยกเลิกงาน":
        return "status-cancel"
    if status == "ปฏิเสธ":
        return "status-reject"
    return "status-pending"


app.jinja_env.filters["status_class"] = _status_badge_class


def _date_display(value):
    """แปลงวันที่จาก ISO (yyyy-mm-dd) ที่เก็บจริงในระบบ ให้แสดงผลเป็น dd/mm/yyyy (ค.ศ.)
    ใช้เฉพาะตอน 'แสดงผล' เท่านั้น — ค่าที่เก็บจริงยังเป็น ISO เหมือนเดิม (ใช้เทียบ string
    ในกฎ 'DueDate ใหม่ต้องไม่น้อยกว่าเดิม' ต่อไปได้ตามปกติ) ถ้าค่าไม่ตรงรูปแบบ ISO ที่คาดไว้
    คืนค่าเดิมโดยไม่แตะต้อง (กันพังกรณีข้อมูลเพี้ยน)"""
    if not value:
        return value
    parts = str(value).split("-")
    if len(parts) != 3:
        return value
    year, month, day = parts
    if not (len(year) == 4 and year.isdigit() and month.isdigit() and day.isdigit()):
        return value
    return f"{day}/{month}/{year}"


app.jinja_env.filters["date_display"] = _date_display
app.jinja_env.filters["idkey"] = dashboard_service._idk   # เทียบรหัสสาขา/ภาค/โซน ไม่สน int/str/เลข 0 นำหน้า


def _datetime_display(value):
    """แปลง timestamp ISO (เช่น '2026-10-15T10:00:23' หรือ '2026-10-15 10:00:23') เป็น
    'dd/mm/yyyy HH:MM' สำหรับแสดงผล — date_display ใช้กับค่าที่มีเวลาติดมาไม่ได้ (คืนค่าดิบ ISO ทั้งก้อน)
    ถ้ามีแต่วันที่ แสดงแค่วันที่ ถ้ารูปแบบไม่ตรงคืนค่าเดิม"""
    if not value:
        return value
    s = str(value).strip().replace("T", " ")
    date_part, _, time_part = s.partition(" ")
    shown_date = _date_display(date_part)
    if shown_date == date_part:  # วันที่ไม่ใช่ ISO ที่คาดไว้
        return value
    return f"{shown_date} {time_part[:5]}" if time_part else shown_date


app.jinja_env.filters["datetime_display"] = _datetime_display


def _user_short_display(user_id):
    """แปลง UserID -> 'ชื่อ(คำแรก) / ตำแหน่ง' สำหรับแสดงในตาราง (เช่น ปิดงานโดย)
    ถ้าหา user ไม่เจอ (เช่นถูกลบไปแล้ว) แสดง UserID ดิบแทน ไม่ error"""
    if not user_id:
        return "—"
    user = sc.find_one("Users", "UserID", user_id)
    if not user:
        return user_id
    name = (user.get("Name") or "").strip().split(" ")[0]
    role = user.get("Role") or ""
    return f"{name} / {role}" if name else user_id


app.jinja_env.filters["user_short"] = _user_short_display

# โหลดข้อมูลจาก Google Sheets เข้า cache ครั้งเดียวตอนโมดูลนี้ถูก import
# (ต้องอยู่นอก "if __name__ == '__main__'" เพราะตอน deploy จริงจะใช้ gunicorn
#  import ตัวแปร app จากไฟล์นี้โดยตรง ไม่ได้รันไฟล์นี้เป็นสคริปต์หลัก โค้ดใน
#  if __name__ == "__main__" จะไม่ถูกเรียกเลยในกรณีนั้น)
print("=== Warm up cache ===")
try:
    sc.warm_up(list(SHEET_SCHEMAS.keys()))
except Exception as e:
    # warm_up ล้มเหลว (เช่น โดน rate limit ชั่วคราวตอนเริ่มโปรแกรม) ไม่ควรทำให้แอปทั้งตัวสตาร์ทไม่ได้
    # แต่ละ sheet จะถูกโหลดแบบ lazy (ตอนถูกเรียกใช้จริงครั้งแรก) แทน — ช้าลงเล็กน้อยในการ request
    # แรกๆ แต่แอปยังใช้งานได้ปกติ ไม่ต้องรอ restart service ด้วยมือ
    print(f"[app.py] warm_up ล้มเหลว (จะโหลดแบบ lazy แทน): {type(e).__name__}: {e}")


def _resolve_user():
    """หา user จาก token ใน cookie — ถ้า token ไม่อยู่ใน memory แล้ว (เซิร์ฟเวอร์รีสตาร์ท)
    ลองกู้จาก UserID/เวลาหมดอายุที่เก็บใน cookie ก่อนสรุปว่าไม่ได้ login"""
    token = session.get("token")
    user = auth_service.get_current_user(token) if token else None
    if user:
        return user
    uid, exp = session.get("uid"), session.get("exp")
    if uid and exp:
        new_token, user = auth_service.restore_session(uid, exp)
        if new_token:
            session["token"] = new_token
            return user
        # หมดอายุ/ผู้ใช้ถูกระงับแล้ว — ล้างทิ้ง ไม่ต้องลองกู้ซ้ำทุก request
        session.pop("uid", None)
        session.pop("exp", None)
    return None


def _wants_json():
    """request จาก fetch()/AJAX ที่คาดหวัง JSON — ห้าม redirect ไปหน้า login (HTML) เพราะฝั่ง JS
    จะ parse ไม่ได้และขึ้น error 'Unexpected token <' ให้ผู้ใช้เห็นแทนข้อความที่อ่านรู้เรื่อง"""
    if request.is_json or request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return True
    best = request.accept_mimetypes.best_match(["application/json", "text/html"])
    return best == "application/json" and request.accept_mimetypes[best] > request.accept_mimetypes["text/html"]


def login_required(view_func):
    @wraps(view_func)
    def wrapped(*args, **kwargs):
        user = _resolve_user()
        if not user:
            if _wants_json():
                return jsonify(success=False, login_required=True,
                               error="เซสชันหมดอายุ กรุณาเข้าสู่ระบบใหม่"), 401
            flash("กรุณาเข้าสู่ระบบก่อนใช้งาน", "error")
            return redirect(url_for("login"))
        request.current_user = user
        return view_func(*args, **kwargs)
    return wrapped


def get_optional_user():
    """คืนข้อมูล user ถ้า login อยู่ ไม่ redirect ถ้าไม่ได้ login (ใช้กับหน้าที่ไม่บังคับ login
    แต่ต้องรู้ว่าใคร login อยู่หรือเปล่า เพื่อสลับเมนู sidebar)"""
    return _resolve_user()


@app.route("/", methods=["GET"])
def monitoring():
    user = get_optional_user()
    # จำกัด tab "การดำเนินการ" (บันทึกสถานะงาน) ให้เฉพาะวิศวกรขึ้นไปเท่านั้น (เดิมเปิดให้ทุกคน)
    can_manage_job = bool(user) and auth_service.role_level(user.get("Role")) <= ROLE_LEVELS[ROLE_ENGINEER]
    open_job_types = _open_job_types_safe() if user else []
    return render_template(
        "monitoring.html", user=user, active_page="monitoring", can_manage_job=can_manage_job,
        open_job_types=open_job_types
    )


@app.route("/mediumterm")
def mediumterm_trend():
    """หน้าใหม่: ระบบเตือนแนวโน้ม MNF/ปริมาณน้ำเข้าเพิ่มขึ้นระยะกลาง (เทียบ 7 วันล่าสุด กับ baseline
    เดือนคงที่) — แยกออกจากตัวจับสัญญาณเฉียบพลัน Case A/B/C ในหน้า monitoring เดิมโดยเจตนา (คนละกลไก
    คนละไฟล์ข้อมูล คนละ threshold ไม่ปนกัน) ตัวเลข MNF/ปริมาณน้ำเข้าทั้งหมดโหลดจาก
    static/data/mediumterm_*.csv ฝั่ง JS เอง (เหมือน monitoring.html เดิมที่โหลด dma_status_summary.csv
    ฝั่ง client) — route นี้แค่ส่ง option ตัวกรองภาค/สาขา + สิทธิ์บันทึก remark ให้ template
    ดูได้โดยไม่ต้อง login เหมือนหน้า monitoring หลัก — ช่วงนี้ (ตามที่ผู้ใช้ขอ) เปิดให้บันทึก remark ได้
    โดยไม่ต้อง login ด้วยเช่นกัน (can_add_remark เปิดเสมอ) แต่ยังฝั่ง server ยังแยกอยู่ว่าใครล็อกอินหรือไม่
    ผ่าน user เพื่อเลือกว่าจะเชื่อชื่อจาก session หรือรับชื่อที่พิมพ์เองจากฟอร์ม (ดู mediumterm_save_remark)"""
    user = get_optional_user()
    can_add_remark = True
    open_job_types = _open_job_types_safe() if user else []

    branch_groups = sc.get_all_records("BranchGroups")
    branches = sc.get_all_records("Branches")

    return render_template(
        "mediumterm.html", user=user, active_page="mediumterm",
        can_add_remark=can_add_remark,
        branch_groups=branch_groups, branches=branches,
        reason_categories=trend_remark_service.REASON_CATEGORIES,
        open_job_types=open_job_types,
    )


# baseline_id ตัวที่สอง (ต้องตรงกับ "secondary_baseline_id" ใน output/config.json ที่เครื่อง
# NRW_MediumTerm ทุกตัวอักษร — ไฟล์ static ชื่อ mediumterm_dma_summary{SECONDARY_BASELINE_SUFFIX}.csv /
# mediumterm_hourly_envelope{SECONDARY_BASELINE_SUFFIX}.csv ถูกเขียนโดย compute_weekly_trend.py ตาม
# output_suffix_for() ของมันเอง — ถ้าผู้ใช้เปลี่ยน secondary_baseline_id ที่เครื่องเป็นค่าอื่น (เช่นอยาก
# เปลี่ยนจาก 60 วันเป็น 45 วัน) ต้องมาแก้ค่านี้ในโค้ดเว็บด้วย เพราะ Render อ่าน config.json ที่เครื่องผู้ใช้
# ไม่ได้ (คนละเครื่องกัน — ข้อจำกัดสถาปัตยกรรมเดียวกับที่เมนู "ติดตาม MNF เทียบ ก.ย. 68" เป็น hardcode string
# อยู่แล้ว ดู nrw-medium-term-trend-monitoring-design.md)
SECONDARY_BASELINE_SUFFIX = "_custom_60d"


@app.route("/mediumterm/60d")
def mediumterm_60d_trend():
    """หน้าเดียวกับ mediumterm_trend() ทุกประการ (ใช้เทมเพลต mediumterm.html ร่วมกัน) แค่ชี้ไปอ่านไฟล์ CSV
    ของ baseline ตัวที่สอง (rolling "60 วัน") แทน — เพิ่มขึ้นตามที่ผู้ใช้ขอ (2026-09 รอบ 5) ให้มีเมนู
    "ติดตาม MNF ช่วง 60 วัน" แสดงคู่กับ "ติดตาม MNF เทียบ ก.ย. 68" เดิมพร้อมกันถาวร ไม่ใช่สลับกันไปมาแบบแผง
    ตั้งค่า Baseline (นั่นยังคงไว้สำหรับกรณีอยากเปลี่ยน baseline หลักของหน้า /mediumterm เอง แค่ไม่มีเมนูลิงก์
    ตรงในแถบข้างแล้วตามที่ผู้ใช้ขอ 2026-09 รอบ 6 — เข้าถึงได้ผ่านลิงก์ในหน้า mediumterm.html เอง)

    2026-09 รอบ 6: เปลี่ยนชื่อหัวข้อจาก "เทียบย้อนหลัง 60 วัน" เป็น "ช่วง 60 วัน" เพราะ baseline ตัวนี้ไม่ใช่
    ค่าเฉลี่ยของ 60 วันล่าสุดต่อเนื่องอีกต่อไป (เปลี่ยนวิธีคำนวณเป็นเฉลี่ยช่วง -75 ถึง -45 วันจากวันนี้แทน —
    ดู fetch_baseline_data.py --offset-start/--offset-end) ป้ายกำกับที่แม่นยำกว่าจึงมาจาก baseline_meta.json
    (label ต่อ baseline_id) ซึ่งหน้า mediumterm.html อ่านมาแสดงเองอยู่แล้ว ส่วน page_title/page_heading ที่นี่
    เป็นแค่หัวข้อกว้างๆ ของหน้า"""
    user = get_optional_user()
    can_add_remark = True
    open_job_types = _open_job_types_safe() if user else []

    branch_groups = sc.get_all_records("BranchGroups")
    branches = sc.get_all_records("Branches")

    return render_template(
        "mediumterm.html", user=user, active_page="mediumterm_60d",
        can_add_remark=can_add_remark,
        branch_groups=branch_groups, branches=branches,
        reason_categories=trend_remark_service.REASON_CATEGORIES,
        open_job_types=open_job_types,
        page_title="การเปลี่ยนแปลงน้ำเข้า/MNF ช่วง 60 วัน — Smart NRW",
        page_heading="การเปลี่ยนแปลงกราฟน้ำเข้าและ MNF ล่าสุด ช่วง 60 วัน",
        summary_csv_filename=f"mediumterm_dma_summary{SECONDARY_BASELINE_SUFFIX}.csv",
        envelope_csv_filename=f"mediumterm_hourly_envelope{SECONDARY_BASELINE_SUFFIX}.csv",
    )


@app.route("/nf-yearly")
def nf_yearly():
    """สถิติ NF รายปีงบ ราย RTU (เมนูเพิ่ม 2026-12-17) — ตัวเลขทั้งหมดโหลดฝั่ง JS จาก
    static/data/nf_yearly_stats.json (แปลงจากไฟล์ nf_lowest_*.xlsx ด้วย build_nf_yearly_stats.py)
    + static/data/dma_daily_series.csv (NF ปัจจุบันเฉลี่ยรายเดือน) — route นี้ส่งแค่ประเภทงานของปุ่ม "เปิดงาน"
    ดูได้โดยไม่ต้อง login เหมือนหน้าติดตาม MNF อื่น"""
    user = get_optional_user()
    open_job_types = _open_job_types_safe() if user else []
    return render_template("nf_yearly.html", user=user, active_page="nf_yearly",
                           open_job_types=open_job_types)


def _open_job_types_safe():
    """ประเภทงานสำหรับฟอร์ม "เปิดงาน" ใน popup กราฟ — โหลดไม่ได้ก็คืน [] (หน้ากราฟยังเปิดได้ปกติ)"""
    try:
        return incident_service.get_enabled_job_types()[0]
    except Exception as e:
        print(f"[open_job_types] โหลด JobTypes ไม่สำเร็จ: {e}")
        return []


def _find_rtu_for_dma(dma_code: str):
    """dma_code ในไฟล์ mediumterm/รายวัน = RTUID (บางแถวอาจเป็น RTUName) — คืนแถว RTUs หรือ None
    ไม่มีในชีต RTUs: ถอด DMA จากรหัส DM-AA-BB-CC-NN -> ZoneID "AA-BB-CC" แล้วหาสาขาจากชีต Zones
    (ผู้ใช้เลือก 2026-12-11) — คืน dict ที่มี "_derived": True"""
    code = str(dma_code or "").strip()
    if not code:
        return None
    rtu = sc.find_one("RTUs", "RTUID", code) or sc.find_one("RTUs", "RTUName", code)
    if rtu:
        return rtu
    parts = code.split("-")
    if len(parts) == 5 and parts[0].upper() == "DM":
        zone_key = dashboard_service._idk("-".join(parts[1:4]))
        for z in sc.get_all_records("Zones"):
            if dashboard_service._idk(z.get("ZoneID")) == zone_key and str(z.get("BranchID", "")).strip():
                return {"RTUID": code, "ZoneID": z["ZoneID"], "BranchID": z["BranchID"], "_derived": True}
    return None


@app.route("/rtus/open-job", methods=["POST"])
@login_required
def rtu_open_job():
    """ปุ่ม "เปิดงาน" ใน popup กราฟ (ติดตาม MNF/RTU รายวัน / ช่วง 60 วัน / เทียบ ก.ย.) — เปิดงานสั่งการของ DMA นี้
    พร้อมงานตามประเภทที่ติ๊กในครั้งเดียว ทุกคนที่ login กดได้ (ผู้ใช้กำหนด 2026-12-11)
    ถ้า DMA นี้มีงานสั่งการที่ยังไม่ปิดอยู่แล้ว ตอบ needs_confirm ก่อน (ฝั่งหน้าเว็บถามยืนยันแล้วส่ง force=1 มาใหม่)"""
    user = request.current_user
    data = request.get_json(silent=True) or request.form
    dma_code = str(data.get("dma_code", "")).strip()
    job_type_ids = data.get("job_type_ids") or []
    if isinstance(job_type_ids, str):
        job_type_ids = [job_type_ids]
    job_type_ids = list(dict.fromkeys(str(j).strip() for j in job_type_ids if str(j).strip()))
    description = str(data.get("description", "")).strip()
    # ไม่ใส่ระดับความรุนแรงจากปุ่มนี้แล้ว (ผู้ใช้สั่ง 2026-12-11) — รับค่าได้ถ้ามีส่งมา ไม่มีก็เว้นว่าง
    severity = str(data.get("severity", "")).strip()
    if severity not in ("สูง", "กลาง", "ต่ำ"):
        severity = ""
    # วันที่คาดว่าจะเสร็จ (บังคับ) -> ตั้งเป็น DueDate ของทุกงานที่เปิด; DueDate ของงานสั่งการคำนวณตามเอง
    due_date = str(data.get("due_date", "")).strip()[:10]
    force = str(data.get("force", "")) in ("1", "true", "True")
    source_page = str(data.get("source_page", "")).strip()
    case_label = str(data.get("case", "")).strip()[:20]

    if not dma_code:
        return jsonify(success=False, error="ไม่ระบุ DMA"), 400
    if not job_type_ids:
        return jsonify(success=False, error="กรุณาเลือกงานอย่างน้อย 1 งาน"), 400
    if not due_date:
        return jsonify(success=False, error="กรุณาระบุวันที่คาดว่าจะเสร็จ"), 400
    try:
        _dt.date.fromisoformat(due_date)
    except ValueError:
        return jsonify(success=False, error="รูปแบบวันที่คาดว่าจะเสร็จไม่ถูกต้อง"), 400
    bkk_today = (_dt.datetime.utcnow() + _dt.timedelta(hours=7)).date().isoformat()
    if due_date < bkk_today:
        return jsonify(success=False, error="วันที่คาดว่าจะเสร็จต้องไม่เป็นวันที่ผ่านมาแล้ว"), 400

    try:
        rtu = _find_rtu_for_dma(dma_code)
        if not rtu:
            return jsonify(success=False, error=(
                f"ไม่พบ {dma_code} ในตาราง RTUs และหา DMA จากรหัสไม่ได้ — ให้ Admin เพิ่ม RTU นี้ในชีตก่อน")), 400
        not_enabled = [j for j in job_type_ids if not incident_service.is_job_type_enabled(j)]
        if not_enabled:
            return jsonify(success=False, error=f"ประเภทงาน {', '.join(not_enabled)} ยังไม่เปิดให้ใช้"), 400

        rtu_id = str(rtu.get("RTUID")).strip()
        if not force:
            open_same = [
                i for i in sc.find_many("Incidents", "RTUID", rtu_id)
                if i.get("Status") != "ปิดแล้ว"
            ]
            if open_same:
                return jsonify(success=False, needs_confirm=True,
                               incident_ids=[i["IncidentID"] for i in open_same])

        # หาส่วนงานรับผิดชอบให้ครบก่อนเปิดงานสั่งการ — กันได้งานสั่งการเปล่าที่ไม่มีงาน
        branch_id = str(rtu.get("BranchID", "")).strip()
        for j in job_type_ids:
            if org_service.find_section_for_job(branch_id, j) is None:
                return jsonify(success=False, error=(
                    f"สาขา {branch_id} ยังไม่มีส่วนงานรองรับประเภทงาน {j} "
                    f"(ตรวจ SectionTypes/Divisions/Sections)")), 400

        if source_page == "รายวัน":
            incident_type = f"MNF ผิดปกติ ({case_label})" if case_label else "MNF ผิดปกติ"
            source = "กราฟ MNF รายวัน"
        elif source_page == "สถิติ NF รายปี":
            incident_type = "NF รายปีงบเพิ่มขึ้น"
            source = "สถิติ NF รายปีงบ"
        else:
            incident_type = "MNF/น้ำเข้าเพิ่มขึ้น" + (f" ({source_page})" if source_page else "")
            source = "กราฟ MNF ระยะกลาง"
        incident_id = incident_service.create_incident(
            incident_type=incident_type,
            description=description or f"เปิดงานจากกราฟ DMA {dma_code}",
            severity=severity,
            reported_by=user["UserID"],
            source=source,
            rtu_id=rtu_id,
            zone_id=str(rtu.get("ZoneID", "")),       # ใช้เมื่อ RTU ไม่มีในชีต (DMA ถอดจากรหัส)
            branch_id=str(rtu.get("BranchID", "")),
        )
        job_ids = incident_service.convert_incident_to_jobs(
            incident_id, job_type_ids, user, check_role=False)
        for job_id in job_ids:
            job_service.set_due_date(job_id, due_date, user, check_role=False)
        try:
            alert_service.link_active_alert_to_incident(rtu_id, incident_id)
        except Exception as e:  # ผูก ALT ไม่ได้ไม่ควรทำให้การเปิด job ที่สำเร็จแล้วกลายเป็น error
            print(f"[rtu_open_job] ผูก ALT ของ {rtu_id} กับ {incident_id} ไม่สำเร็จ: {e}")
    except (PermissionError, ValueError) as e:
        return jsonify(success=False, error=str(e)), 400
    except Exception as e:
        print(f"[mediumterm_open_job] เปิดงานไม่สำเร็จ: {type(e).__name__}: {e}")
        return jsonify(success=False, error=f"เปิดงานไม่สำเร็จ: {e}"), 500

    return jsonify(success=True, incident_id=incident_id, job_ids=job_ids,
                   tree_url=url_for("incident_tree", incident_id=incident_id) + "#tree")


@app.route("/mediumterm/baseline")
def mediumterm_baseline():
    """หน้าตั้งค่า Baseline แยกต่างหาก (2026-09 รอบ 4) — เดิมเป็นแผงพับเก็บอยู่ในหน้า mediumterm.html
    ผู้ใช้ขอให้แยกออกมาเป็นเมนูของตัวเองในแถบข้าง (อยู่ใต้ "ติดตาม MNF เทียบ ก.ย. 68") แทน ไม่ต้องส่ง
    branch_groups/branches/reason_categories เหมือน mediumterm_trend() เพราะหน้านี้ไม่มีตาราง DMA/remark
    ใดๆ แค่โชว์รายการ baseline (จาก baseline_meta.json) + ฟอร์มสร้างคำสั่งรัน fetch_baseline_data.py เอง
    (ไม่ยิง Oracle จากหน้าเว็บโดยตรง — กันหน้าเว็บค้าง/Flask timeout เหมือนที่ยืนยันไว้ตอนออกแบบแผงเดิม)
    ดูได้โดยไม่ต้อง login เหมือนหน้า mediumterm_trend (แค่ดูรายการ/สร้างคำสั่งคัดลอก ไม่มีการเขียนข้อมูลใดๆ
    จากหน้านี้)"""
    user = get_optional_user()
    return render_template("mediumterm_baseline.html", user=user, active_page="mediumterm_baseline")


@app.route("/mediumterm/rtu-branch-map")
def mediumterm_rtu_branch_map():
    """คืน {RTUID: {BranchID, BranchName, BranchGroupID, BranchGroupName}} ของทุก DMA ในครั้งเดียว —
    ให้ฝั่ง JS ใช้กรองตารางตามภาค/สาขาได้ (ตัวเลข MNF/ปริมาณน้ำเข้าอยู่ใน CSV แยกจาก Google Sheet
    จึงต้อง join กันฝั่ง client โดยจับคู่ dma_code ใน CSV กับ RTUID ใน sheet RTUs — เดียวกับที่ route
    /rtus/<rtu_id>/info ใช้อยู่แล้วสำหรับหน้า monitoring หลัก) ใช้ .get() แทน [] ทุกจุด + ห่อ try/except
    กันแถวไหนใน Sheet ไม่มีค่า RTUID (เซลล์ว่าง) แล้วทำให้ทั้ง endpoint 500 ไปเงียบๆ (พังแบบนี้เคยเจอมาแล้ว
    ตอน TrendRemarks — พอฝั่ง JS จับ error แบบเงียบ กลายเป็นตัวกรองภาค/สาขาไม่ขึ้นค่าเลยแทนที่จะเห็น error
    ชัดเจน จึงต้องกันตั้งแต่ backend ไม่ให้ error หลุดออกไปตั้งแต่ต้น)

    หมายเหตุบั๊กที่เจอจริง (ทำให้ error แบบไม่แน่นอน 'บางทีก็ได้บางทีก็ไม่ได้'): gspread.get_all_records()
    จะ numericise ค่าที่หน้าตาเป็นตัวเลขล้วนให้กลายเป็น int อัตโนมัติ (เช่นถ้า RTUID/BranchID/BranchGroupID
    แถวไหนเป็นตัวเลขล้วน จะได้ int ไม่ใช่ str) พอเอาไปเป็นคีย์ dict ตรงๆ จะได้ dict ที่คีย์ปนกันทั้ง int และ
    str แล้ว jsonify() (ใช้ json.dumps(..., sort_keys=True) เป็นค่าเริ่มต้นของ Flask) จะ error
    "'<' not supported between instances of 'int' and 'str'" ตอนเรียงคีย์ — แก้โดยบังคับ str() ทุกคีย์/
    ค่าที่ใช้จับคู่ เหมือนกับที่ sc.find_one()/find_many() ทำอยู่แล้ว (str(...) == str(...)) ด้วยเหตุผลเดียวกัน"""
    try:
        # force_refresh=True เฉพาะ endpoint นี้: ผู้ใช้เพิ่งแก้ RTUID/BranchID ใน Sheet เองสดๆ บ่อยครั้ง
        # (เจอแล้วว่าเพิ่มข้อมูลไปแล้วแต่ยังไม่ขึ้น เพราะติด cache 5 นาที) endpoint นี้ก็ยิง API ครั้งเดียว
        # ต่อการเปิดหน้าอยู่แล้ว ไม่ได้ยิงถี่จนเสี่ยงโควตา จึงยอมสละ cache เพื่อให้เห็นผลทันทีดีกว่า
        rtus = sc.get_all_records("RTUs", force_refresh=True)
        branches = {
            str(b.get("BranchID")).strip(): b
            for b in sc.get_all_records("Branches", force_refresh=True) if b.get("BranchID")
        }
        branch_groups = {
            str(g.get("BranchGroupID")).strip(): g
            for g in sc.get_all_records("BranchGroups", force_refresh=True) if g.get("BranchGroupID")
        }

        result = {}
        skipped_no_rtuid = 0
        for rtu in rtus:
            rtu_id_raw = rtu.get("RTUID")
            if not rtu_id_raw:
                skipped_no_rtuid += 1
                continue  # แถวว่าง/ไม่มี RTUID ใน Sheet — ข้ามแทนที่จะ error ทั้ง endpoint
            # .strip() กันเคสกรอกข้อมูลมีช่องว่างเกินมาโดยไม่รู้ตัว (เว้นวรรคหน้า/หลัง) ทำให้หน้าตาเหมือนกัน
            # ทุกอย่างแต่เทียบไม่ตรงกันเป๊ะๆ แบบไม่มีทางสังเกตเห็นด้วยตา — เจอปัญหานี้จริงกับ DM-14-11-18-01
            rtu_id = str(rtu_id_raw).strip()
            branch_id = str(rtu.get("BranchID")).strip() if rtu.get("BranchID") else ""
            branch = branches.get(branch_id, {})
            group_id = str(branch.get("BranchGroupID")).strip() if branch.get("BranchGroupID") else ""
            group = branch_groups.get(group_id, {})
            entry = {
                "BranchID": branch_id,
                "BranchName": branch.get("BranchName", ""),
                "BranchGroupID": group_id,
                "BranchGroupName": group.get("BranchGroupName", ""),
            }
            result[rtu_id] = entry
            # เผื่อ dma_code จาก CSV บางแถวตรงกับคอลัมน์ RTUName แทน RTUID (ข้อมูลกรอกไม่ตรงคอลัมน์ใน Sheet
            # เป็นบางแถว — เจอเคสจริงเช่น DM-14-11-18-01 หาไม่เจอตอนจับคู่ด้วย RTUID อย่างเดียว) จึงใส่คีย์
            # สำรองจาก RTUName ไว้ด้วย ถ้ามีค่าและไม่ซ้ำกับ RTUID — ให้ JS จับคู่ได้ไม่ว่า dma_code จะตรงกับ
            # คอลัมน์ไหนก็ตาม (RTUID ที่แท้จริงมาก่อนเสมอ ไม่ให้ RTUName ทับของจริง)
            rtu_name_raw = rtu.get("RTUName")
            if rtu_name_raw:
                rtu_name = str(rtu_name_raw).strip()
                if rtu_name != rtu_id and rtu_name not in result:
                    result[rtu_name] = entry
        # ถ้าจับคู่ไม่ได้เลยสักแถว แนบข้อมูลวินิจฉัยไปในคีย์สำรอง "_debug" ด้วย (RTUID จริงจะไม่ชนคีย์นี้
        # แน่นอน เพราะรูปแบบ DM-xx-xx-xx-xx) — ให้ฝั่งเว็บโชว์ตรงๆ ได้เลยโดยไม่ต้องเข้าไปดู log บนเซิร์ฟเวอร์
        # (ผู้ใช้เข้าถึง log ฝั่ง Render ไม่ได้สะดวก)
        if not result:
            result["_debug"] = {
                "rtus_total": len(rtus),
                "skipped_no_rtuid": skipped_no_rtuid,
                "sample_rtu_row_keys": list(rtus[0].keys()) if rtus else [],
                "sample_rtu_row": rtus[0] if rtus else None,
            }
        return jsonify(result)
    except Exception as e:
        print(f"[mediumterm_rtu_branch_map] โหลด branch map ไม่สำเร็จ: {e}")
        return jsonify({"_debug": {"error": str(e)}})


@app.route("/mediumterm/remarks-latest")
def mediumterm_remarks_latest():
    """คืน remark ล่าสุดของทุก DMA ในครั้งเดียว (bulk) — สำหรับโชว์แบบย่อในตารางหลัก
    ห่อ try/except ไว้เพราะถ้า tab "TrendRemarks" ยังไม่ถูกสร้าง (ยังไม่ได้รัน schema_setup.py รอบล่าสุด)
    sheets_client จะ raise ValueError ข้อความชัดเจน — ถ้าปล่อยให้หลุดออกไป Flask จะตอบเป็นหน้า error HTML
    กลับไป ทำให้ฝั่ง JS ที่ทำ fetch(...).then(r => r.json()) พังด้วย "Unexpected token '<'" (parse HTML เป็น
    JSON ไม่ได้) แล้วทั้งหน้าโหลดไม่ขึ้นเลยทั้งที่ CSV หลัก/branch map ใช้ได้ปกติ — ตอบ {} ไปแทนดีกว่า
    (หน้าเว็บยังใช้งานได้ แค่ remark ยังไม่ขึ้น จนกว่าจะรัน schema_setup ให้ครบ)"""
    try:
        return jsonify(trend_remark_service.get_latest_remarks_map())
    except Exception as e:
        print(f"[mediumterm_remarks_latest] โหลด remark ไม่สำเร็จ: {e}")
        return jsonify({})


@app.route("/mediumterm/remarks/<rtu_id>")
def mediumterm_remarks_for_rtu(rtu_id):
    """คืนประวัติ remark ทั้งหมดของ DMA นี้ เรียงใหม่สุดก่อน (สำหรับ popup กราฟ) — ห่อ try/except ด้วยเหตุผล
    เดียวกับ mediumterm_remarks_latest() ด้านบน"""
    try:
        return jsonify(trend_remark_service.get_remarks_for_rtu(rtu_id))
    except Exception as e:
        print(f"[mediumterm_remarks_for_rtu] โหลดประวัติ remark ของ {rtu_id} ไม่สำเร็จ: {e}")
        return jsonify([])


@app.route("/mediumterm/save-remark", methods=["POST"])
def mediumterm_save_remark():
    """บันทึก remark ใหม่ 1 แถว (append เข้าประวัติ ไม่ overwrite ของเดิม) — ตามที่ผู้ใช้ขอ (2026-09) เปิดให้
    ทุกคนบันทึกได้โดยไม่ต้อง login ก่อน (เดิมบังคับ @login_required) ถ้า login อยู่ ยังใช้ชื่อจาก session
    เสมือนเดิม (กันปลอมชื่อคนที่ login จริง) แต่ถ้าไม่ได้ login รับชื่อที่พิมพ์เองจากฟอร์มแทน"""
    user = get_optional_user()
    rtu_id = request.form.get("rtu_id", "").strip()
    reason_category = request.form.get("reason_category", "").strip()
    detail = request.form.get("detail", "").strip()
    event_date = request.form.get("event_date", "").strip()
    recorded_by_input = request.form.get("recorded_by", "").strip()
    if not rtu_id or not reason_category:
        return jsonify({"success": False, "error": "ข้อมูลไม่ครบ"}), 400

    recorded_by = (user.get("Name") or user.get("UserID")) if user else (recorded_by_input or "ไม่ระบุชื่อ")

    # save จริงห้ามเงียบเฉยๆ เหมือน 2 endpoint ข้างบน (ผู้ใช้ต้องรู้ว่าบันทึกไม่สำเร็จ) แต่ยัง catch ไว้กันหน้า
    # error HTML หลุดไปให้ JS parse พัง — ส่ง error message ที่อ่านออกกลับไปแทน
    try:
        row = trend_remark_service.save_trend_remark(
            rtu_id=rtu_id, reason_category=reason_category, detail=detail,
            recorded_by=recorded_by,
            event_date=event_date or None,
        )
    except Exception as e:
        print(f"[mediumterm_save_remark] บันทึก remark ไม่สำเร็จ: {e}")
        return jsonify({"success": False, "error": f"บันทึกไม่สำเร็จ: {e}"}), 500
    return jsonify({"success": True, "remark": row})


@app.route("/login", methods=["GET", "POST"])
def login():
    is_ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest"

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        try:
            token = auth_service.login(username, password)
            session["token"] = token
            # เก็บไว้กู้ session หลังเซิร์ฟเวอร์รีสตาร์ท (ดู _resolve_user)
            info = auth_service.session_info(token)
            session["uid"] = info.get("user_id", "")
            session["exp"] = info.get("expires_at", 0)
            if is_ajax:
                return jsonify(success=True, redirect=url_for("monitoring"))
            return redirect(url_for("monitoring"))
        except ValueError as e:
            if is_ajax:
                return jsonify(success=False, error=str(e))
            flash(str(e), "error")
    return render_template("login.html")


@app.route("/logout")
def logout():
    token = session.get("token")
    if token:
        auth_service.logout(token)
    session.clear()
    flash("ออกจากระบบแล้ว", "info")
    return redirect(url_for("monitoring"))


@app.route("/dashboard")
@login_required
def dashboard():
    """หน้า 'ติดตามงาน' เดิม — ยุบรวมเข้าหน้า 'ติดตามงานสั่งการ' แล้ว
    คง route ไว้ให้ลิงก์/บุ๊กมาร์กเก่ายังใช้ได้ (พกตัวกรอง ภาค/สาขา/DMA ไปด้วย)"""
    args = {k: request.args[k] for k in ("branch_group", "branch", "zone") if request.args.get(k)}
    return redirect(url_for("incident_tree", **args))


def _assign_candidates_map(jobs, job_permissions, user):
    """รายชื่อผู้ที่มอบหมายงานให้ได้ (dropdown ใน popup) — คำนวณเฉพาะงานที่ user มีสิทธิ์มอบหมาย"""
    return {
        j["JobID"]: (
            org_service.get_assignable_users_for_job(j, user)
            if job_permissions.get(j["JobID"], {}).get("can_assign") else []
        )
        for j in jobs
    }


def _branches_visible_to(user):
    """สาขาที่ user คนนี้เลือกได้ตอนแจ้งงานสั่งการ"""
    role = user.get("Role")
    all_branches = sc.get_all_records("Branches")
    if role == ROLE_ADMIN:
        return all_branches
    if role in (ROLE_DEPUTY_GOVERNOR, ROLE_ASSISTANT_GOVERNOR):
        return [b for b in all_branches if b.get("BranchGroupID") == user.get("BranchGroupID")]
    # Role อื่นๆ ผูกกับสาขาตนเองอยู่แล้ว
    return [b for b in all_branches if b.get("BranchID") == user.get("BranchID")]


@app.route("/incidents/new", methods=["GET", "POST"])
@login_required
def new_incident():
    user = request.current_user
    branches = _branches_visible_to(user)

    if request.method == "POST":
        branch_id = request.form.get("branch_id") or user.get("BranchID")
        zone_id = request.form.get("zone_id", "")
        incident_type = request.form.get("incident_type", "").strip()
        description = request.form.get("description", "").strip()
        severity = request.form.get("severity", "กลาง")

        if not branch_id or not incident_type:
            flash("กรุณาเลือกสาขาและระบุประเภทงานสั่งการ", "error")
        else:
            incident_id = incident_service.create_incident(
                incident_type=incident_type,
                description=description,
                severity=severity,
                reported_by=user["UserID"],
                zone_id=zone_id,
                branch_id=branch_id,
            )
            flash(f"เปิดงานสั่งการ {incident_id} เรียบร้อยแล้ว", "info")
            return redirect(url_for("convert_incident", incident_id=incident_id))

    zones = sc.get_all_records("Zones")
    incident_types = sc.get_all_records("IncidentTypes")
    return render_template("new_incident.html", user=user, active_page="new_incident",
                            branches=branches, zones=zones, incident_types=incident_types)


@app.route("/incidents/<incident_id>/convert", methods=["GET", "POST"])
@login_required
def convert_incident(incident_id):
    user = request.current_user
    incident = sc.find_one("Incidents", "IncidentID", incident_id)
    if not incident:
        flash("ไม่พบงานสั่งการนี้", "error")
        return redirect(url_for("incident_tree"))

    if request.method == "POST":
        job_type_ids = request.form.getlist("job_type_ids")
        if not job_type_ids:
            flash("กรุณาเลือกประเภทงานอย่างน้อย 1 ประเภท", "error")
        else:
            try:
                job_ids = incident_service.convert_incident_to_jobs(incident_id, job_type_ids, user)
                flash(f"จ่ายงานเรียบร้อย: {', '.join(job_ids)}", "info")
                return redirect(url_for("incident_tree", incident_id=incident_id))
            except (PermissionError, ValueError) as e:
                flash(str(e), "error")

    job_types, missing_job_type_ids = incident_service.get_enabled_job_types()
    zone_name_map = {z["ZoneID"]: z["ZoneName"] for z in sc.get_all_records("Zones")}
    branch_name_map = {b["BranchID"]: b["BranchName"] for b in sc.get_all_records("Branches")}
    zones = sc.get_all_records("Zones")
    incident_permissions = incident_service.get_incident_permissions(incident, user)
    return render_template("convert_incident.html", user=user, active_page="new_incident",
                            incident=incident, job_types=job_types,
                            missing_job_type_ids=missing_job_type_ids,
                            zone_name_map=zone_name_map, branch_name_map=branch_name_map,
                            zones=zones, incident_permissions=incident_permissions)


@app.route("/incidents/<incident_id>/update", methods=["POST"])
@login_required
def incident_update(incident_id):
    user = request.current_user
    description = request.form.get("description")
    severity = request.form.get("severity")
    zone_id = request.form.get("zone_id")
    due_date = request.form.get("due_date")
    try:
        incident_service.update_incident_details(
            incident_id, user,
            description=description, severity=severity,
            zone_id=zone_id, due_date=due_date,
        )
        flash(f"บันทึกรายละเอียดงานสั่งการ {incident_id} แล้ว", "info")
    except (PermissionError, ValueError) as e:
        flash(str(e), "error")
    return _safe_redirect("incident_tree")


@app.route("/incidents/<incident_id>/close", methods=["POST"])
@login_required
def incident_close(incident_id):
    user = request.current_user
    try:
        incident_service.close_incident(incident_id, user)
        flash(f"ปิดงานสั่งการ {incident_id} เรียบร้อยแล้ว", "info")
    except (PermissionError, ValueError) as e:
        flash(str(e), "error")
    return _safe_redirect("incident_tree")


@app.route("/remarks/clear", methods=["POST"])
@login_required
def remark_clear():
    user = request.current_user
    # จำกัดเฉพาะวิศวกรขึ้นไป (เช็คซ้ำฝั่ง server แม้ frontend จะซ่อน tab ไว้แล้วก็ตาม)
    if auth_service.role_level(user.get("Role")) > ROLE_LEVELS[ROLE_ENGINEER]:
        return jsonify(success=False, error="ไม่มีสิทธิ์ (ต้องเป็นวิศวกรขึ้นไป)")

    payload = request.get_json(silent=True) or {}
    rtu_id = payload.get("rtu_id", "")
    if not rtu_id:
        return jsonify(success=False, error="ไม่พบ RTU ID")

    try:
        removed = remark_service.clear_remark_for_rtu(rtu_id)
        return jsonify(success=True, removed=removed)
    except Exception as e:
        return jsonify(success=False, error=f"เกิดข้อผิดพลาดไม่คาดคิด: {e}")


@app.route("/rtus/<rtu_id>/info")
def rtu_info(rtu_id):
    # public endpoint (ไม่บังคับ login) — ใช้แสดงชื่อสาขาใน popup ของหน้า Monitoring ที่เปิดให้คนไม่ login ดูได้อยู่แล้ว
    return jsonify(branch_name=org_service.get_branch_name_for_rtu(rtu_id))


@app.route("/alerts/linked-map")
@login_required
def alerts_linked_map():
    # เฉพาะ login แล้วเท่านั้น (ตามที่สั่ง) — ใช้เป็นตัวกรอง "เปิดงานสั่งการแล้ว" ในหน้า Monitoring
    # ดึงทีเดียวหมดทั้งระบบ กันหน้า Monitoring ยิง API ทีละ RTU เป็นร้อยๆ ครั้ง
    return jsonify(alert_service.get_all_linked_rtu_ids())


@app.route("/alerts/saved-map")
def alerts_saved_map():
    # public endpoint (ไม่บังคับ login) เหมือน /alerts/status — {RTUID: AlertID} ของ RTU ที่บันทึกแจ้งเตือนไว้
    # ใช้แสดงเครื่องหมาย "บันทึกแล้ว" ในตาราง Monitoring (ส่งแค่เลข ALT ไม่มีหมายเหตุหรือเลขงานสั่งการ)
    return jsonify(alert_service.get_all_saved_rtu_ids())


@app.route("/alerts/save", methods=["POST"])
@login_required
def alert_save():
    user = request.current_user
    payload = request.get_json(silent=True) or {}
    try:
        alert_id = alert_service.save_alert(
            user=user,
            rtu_id=payload.get("rtu_id", ""),
            rtu_name=payload.get("rtu_name", ""),
            case_classification=payload.get("case", ""),
            current_mnf=payload.get("current_mnf", ""),
            baseline_mean=payload.get("baseline_mean", ""),
            night_flow_window=payload.get("night_flow_window", ""),
            mnf_value=payload.get("mnf_value", ""),
            cusum=payload.get("cusum", ""),
            trend_result=payload.get("trend", ""),
            chart_date=payload.get("chart_date", ""),
            note=payload.get("note", ""),
            image_data_url=payload.get("image_data_url", ""),
        )
        return jsonify(success=True, alert_id=alert_id)
    except (PermissionError, ValueError) as e:
        return jsonify(success=False, error=str(e))
    except Exception as e:
        return jsonify(success=False, error=f"เกิดข้อผิดพลาดไม่คาดคิด: {e}")


@app.route("/alerts")
@login_required
def alerts_list():
    user = request.current_user
    alerts = alert_service.get_alerts_for_user(user)
    alert_permissions = {a["AlertID"]: alert_service.get_alert_permissions(a, user) for a in alerts}
    # ไม่แสดงรายการที่งานสั่งการปลายทางปิดไปแล้ว (จบงานแล้ว ไม่ต้องติดตามต่อในหน้านี้)
    # แถวยังอยู่ในชีท SavedAlerts ครบ แค่ไม่โชว์บนหน้าเว็บ
    alerts = [a for a in alerts if not alert_permissions[a["AlertID"]]["incident_closed"]]
    return render_template(
        "alerts.html",
        user=user,
        active_page="alerts",
        alerts=alerts,
        alert_permissions=alert_permissions,
    )


@app.route("/alerts/<alert_id>/convert", methods=["POST"])
@login_required
def alert_convert(alert_id):
    user = request.current_user
    try:
        incident_id = alert_service.convert_alert_to_incident(alert_id, user)
        flash(f"เปิดงานสั่งการ {incident_id} จากแจ้งเตือนนี้เรียบร้อยแล้ว", "info")
    except (PermissionError, ValueError) as e:
        flash(str(e), "error")
    return redirect(url_for("alerts_list"))


@app.route("/alerts/<alert_id>/cancel", methods=["POST"])
@login_required
def alert_cancel(alert_id):
    user = request.current_user
    try:
        alert_service.cancel_alert(alert_id, user)
        flash(f"ยกเลิกแจ้งเตือน {alert_id} เรียบร้อยแล้ว — บันทึกใหม่ได้ทันที", "info")
    except (PermissionError, ValueError) as e:
        flash(str(e), "error")
    return redirect(url_for("alerts_list"))


@app.route("/alerts/cancel-bulk", methods=["POST"])
@login_required
def alert_cancel_bulk():
    """ยกเลิกหลายแจ้งเตือนพร้อมกันจากช่องติ๊กในหน้า 'MNF ที่บันทึกไว้'"""
    user = request.current_user
    alert_ids = request.form.getlist("alert_ids")
    if not alert_ids:
        flash("ยังไม่ได้เลือกรายการที่จะยกเลิก", "error")
        return redirect(url_for("alerts_list"))
    try:
        result = alert_service.cancel_alerts(alert_ids, user)
    except (PermissionError, ValueError) as e:
        flash(str(e), "error")
        return redirect(url_for("alerts_list"))

    if result["cancelled"]:
        flash(f"ยกเลิกแจ้งเตือน {len(result['cancelled'])} รายการเรียบร้อยแล้ว — RTU เหล่านี้บันทึกใหม่ได้ทันที", "info")
    if result["skipped"]:
        detail = ", ".join(f"{aid} ({why})" for aid, why in result["skipped"])
        flash(f"ข้าม {len(result['skipped'])} รายการ: {detail}", "error")
    return redirect(url_for("alerts_list"))


@app.route("/alerts/status/<rtu_id>")
def alert_status(rtu_id):
    # public endpoint (ไม่บังคับ login) — บอกว่า RTU นี้บันทึกไว้แล้วหรือยัง + เชื่อมโยงงานสั่งการหรือไม่
    # ใช้แสดงข้อความใน popup ของหน้า Monitoring ที่เปิดให้คนไม่ login ดูได้อยู่แล้ว
    return jsonify(**alert_service.get_alert_status_for_rtu(rtu_id))


@app.route("/incidents/tree")
@login_required
def incident_tree():
    """หน้าหลัก Job Management: แท็บ 'ผังงานสั่งการ' (ตารางงานสั่งการ + ผังงาน) และ
    แท็บ 'งานที่รับผิดชอบ' (งานของฉัน / รอตรวจ / รอปิด / เลยกำหนดในขอบเขต)
    รวมหน้า ติดตามงาน (/dashboard), มอบหมาย/ติดตามงาน (/jobs/manage), ติดตามงานที่รับผิดชอบ (/my-jobs) ไว้ที่นี่"""
    user = request.current_user
    today = dashboard_service.today_iso()
    selected_id = request.args.get("incident_id", "")

    # แท็บเริ่มต้นตามตำแหน่ง: ผู้ปฏิบัติ (วิศวกร/ช่างสนาม/ผู้รับจ้าง) เห็นงานของตัวเองก่อน
    tab = request.args.get("tab", "")
    if tab not in ("tree", "my"):
        field_first = user.get("Role") in (ROLE_ENGINEER, ROLE_FIELD_TECH, ROLE_CONTRACTOR)
        tab = "my" if (field_first and not selected_id and "view" not in request.args) else "tree"

    # ---- ตัวกรอง ภาค/สาขา/DMA + มุมมองการ์ดสรุป ----
    branch_group_filter = request.args.get("branch_group", "")
    branch_filter = request.args.get("branch", "")
    zone_filter = request.args.get("zone", "")
    watch_only = request.args.get("watch", "") == "1"   # กรองเฉพาะ DMA ในรายการเฝ้าดูของผู้ใช้คนนี้
    view = request.args.get("view", "open")
    if view not in ("open", "waiting", "overdue", "closed"):
        view = "open"
    filter_args = {k: v for k, v in (("branch_group", branch_group_filter), ("branch", branch_filter),
                                     ("zone", zone_filter), ("watch", "1" if watch_only else "")) if v}

    # ---- รายการ DMA ที่เฝ้าดู (tab DmaWatchlist) — ยังไม่สร้าง tab = ใช้งานส่วนนี้ไม่ได้ แต่หน้าอื่นยังปกติ ----
    watchlist_ready = True
    try:
        watch_zone_ids = watchlist_service.get_watchlist(user["UserID"])
    except ValueError:
        watchlist_ready = False
        watch_zone_ids = []
    watch_zone_set = set(watch_zone_ids)

    all_visible_incidents = dashboard_service.get_dashboard_incidents(user)
    incident_ids_visible = {i["IncidentID"] for i in all_visible_incidents}  # ใช้เช็คสิทธิ์เข้าดู (รวมที่ปิดแล้ว)
    scoped_incidents = dashboard_service.filter_by_branch_group_and_zone(
        all_visible_incidents, branch_group_filter, branch_filter, zone_filter)
    if watch_only:
        scoped_incidents = [i for i in scoped_incidents if i.get("ZoneID") in watch_zone_set]
    incident_stats = dashboard_service.get_incident_job_stats(scoped_incidents, today)
    open_incidents = dashboard_service.filter_active_incidents(scoped_incidents)
    closed_incidents = [i for i in scoped_incidents if i not in open_incidents]
    waiting_incidents = [i for i in open_incidents if incident_stats[i["IncidentID"]]["waiting"]]
    overdue_incidents = [i for i in open_incidents if incident_stats[i["IncidentID"]]["overdue"]]
    summary = {
        "open": len(open_incidents),
        "waiting": len(waiting_incidents),
        "overdue": len(overdue_incidents),
        "closed": len(closed_incidents),
    }
    incidents = {
        "open": open_incidents, "waiting": waiting_incidents,
        "overdue": overdue_incidents, "closed": closed_incidents,
    }[view]
    incidents = sorted(incidents, key=lambda i: i.get("IncidentID", ""), reverse=True)  # ใหม่สุดก่อน

    # ---- ผังของงานสั่งการที่เลือก ----
    selected_incident = None
    jobs = []
    incident_permissions = {}
    if selected_id:
        if selected_id not in incident_ids_visible:
            flash("ไม่พบงานสั่งการนี้ในขอบเขตของคุณ", "error")
        else:
            selected_incident = sc.find_one("Incidents", "IncidentID", selected_id)
            incident_permissions = incident_service.get_incident_permissions(selected_incident, user)
            jobs = sc.find_many("Jobs", "SiblingJobGroup", selected_id)
    assignment_chains = dashboard_service.get_assignment_chains([j["JobID"] for j in jobs])
    # ผูก hop สุดท้ายกับผู้ถือครองงานปัจจุบัน เพื่อไฮไลต์ node ว่า "อยู่ที่ใครตอนนี้"
    for j in jobs:
        hops = assignment_chains.get(j["JobID"])
        if hops and hops[-1]["to"] == j.get("CurrentAssigneeUserID"):
            hops[-1]["is_current"] = True

    # ---- แท็บงานที่รับผิดชอบ ----
    action_jobs = dashboard_service.get_my_action_jobs(user)
    my_assigned = [
        j for j in action_jobs["assigned_to_me"]
        if j.get("Status") not in dashboard_service.JOB_FINISHED_STATUSES
    ]
    my_lists = {
        "assigned": my_assigned,
        "verify": action_jobs["pending_verify"],
        "close": action_jobs["pending_close"],
        "overdue": dashboard_service.get_overdue_jobs_in_scope(user, today),
    }
    my_count = len({j["JobID"] for lst in my_lists.values() for j in lst})

    # popup ของทุกงานที่โชว์ในหน้านี้ (ไม่ซ้ำ JobID) — คำนวณสิทธิ์ + รายชื่อมอบหมาย/โอน ครั้งเดียว
    popup_jobs = {}
    for j in jobs + [j for lst in my_lists.values() for j in lst]:
        popup_jobs.setdefault(j["JobID"], j)
    popup_jobs = list(popup_jobs.values())
    job_permissions = {j["JobID"]: dashboard_service.get_job_permissions(j, user) for j in popup_jobs}
    lateral_candidates_map = {
        j["JobID"]: (
            org_service.get_lateral_transfer_candidates_for_job(j, user)
            if job_permissions[j["JobID"]]["can_transfer"] else []
        )
        for j in popup_jobs
    }

    job_type_name_map = {
        jt["JobTypeID"]: jt["JobTypeName"] for jt in sc.get_all_records("JobTypes")
    }
    zones = sc.get_all_records("Zones")
    zone_name_map = {z["ZoneID"]: z["ZoneName"] for z in zones}
    branch_name_map = {b["BranchID"]: b["BranchName"] for b in sc.get_all_records("Branches")}

    # ตัวเลือกใน popup จัดการรายการเฝ้าดู: ทุก DMA ในขอบเขตของผู้ใช้ จัดกลุ่มตามสาขา
    watch_options = sorted(
        dashboard_service.get_zone_options(user),
        key=lambda z: (branch_name_map.get(z.get("BranchID"), ""), str(z.get("ZoneName", ""))),
    )

    return render_template(
        "incident_tree.html",
        user=user,
        active_page="incident_tree",
        tab=tab,
        today=today,
        view=view,
        summary=summary,
        filter_args=filter_args,
        branch_group_filter=branch_group_filter,
        branch_filter=branch_filter,
        zone_filter=zone_filter,
        watch_only=watch_only,
        watchlist_ready=watchlist_ready,
        watch_zone_ids=watch_zone_ids,
        watch_options=watch_options,
        branch_group_options=dashboard_service.get_branch_group_options(user),
        branch_options=dashboard_service.get_branch_options(user, branch_group_filter),
        zone_options=dashboard_service.get_zone_options(user, branch_group_filter, branch_filter),
        incidents=incidents,
        incident_stats=incident_stats,
        selected_id=selected_id,
        selected_incident=selected_incident,
        jobs=jobs,
        assignment_chains=assignment_chains,
        my_lists=my_lists,
        my_count=my_count,
        popup_jobs=popup_jobs,
        job_type_name_map=job_type_name_map,
        job_permissions=job_permissions,
        lateral_candidates_map=lateral_candidates_map,
        assign_candidates_map=_assign_candidates_map(popup_jobs, job_permissions, user),
        zone_name_map=zone_name_map,
        branch_name_map=branch_name_map,
        zones=zones,
        incident_permissions=incident_permissions,
    )


@app.route("/watchlist/save", methods=["POST"])
@login_required
def watchlist_save():
    """บันทึกรายการ DMA ที่เฝ้าดูของผู้ใช้ (จาก popup ในหน้าติดตามงาน) — รับเฉพาะ DMA ในขอบเขตของผู้ใช้
    DMA เดิมในรายการที่ตอนนี้อยู่นอกขอบเขต (ไม่ได้แสดงให้ติ๊ก) เก็บไว้เหมือนเดิม ไม่ลบทิ้งเงียบๆ"""
    user = request.current_user
    allowed = {z["ZoneID"] for z in dashboard_service.get_zone_options(user)}
    picked = [z for z in request.form.getlist("zone_ids") if z in allowed]
    try:
        old = watchlist_service.get_watchlist(user["UserID"])
        saved = watchlist_service.save_watchlist(
            user["UserID"], [z for z in old if z not in allowed] + picked)
        flash(f"บันทึกรายการ DMA ที่เฝ้าดูแล้ว ({len(saved)} DMA)", "info")
    except ValueError as e:
        flash(str(e), "error")
    return _safe_redirect("incident_tree")


@app.route("/my-jobs")
@login_required
def my_jobs():
    """หน้า 'ติดตามงานที่รับผิดชอบ' เดิม — ย้ายเป็นแท็บในหน้า 'ติดตามงานสั่งการ' แล้ว"""
    return redirect(url_for("incident_tree", tab="my"))


def _safe_redirect(default_endpoint):
    """redirect กลับไปที่ 'next' ถ้ามีและเป็น path ภายในเว็บเราเท่านั้น (กัน open redirect)
    ถ้าไม่มีหรือไม่ปลอดภัย ใช้ default_endpoint แทน"""
    next_url = request.form.get("next", "")
    if next_url.startswith("/") and not next_url.startswith("//"):
        return redirect(next_url)
    return redirect(url_for(default_endpoint))


@app.route("/jobs/<job_id>/accept", methods=["POST"])
@login_required
def job_accept(job_id):
    user = request.current_user
    try:
        job_service.accept_job(job_id, user)
        flash(f"รับงาน {job_id} เรียบร้อยแล้ว", "info")
    except (PermissionError, ValueError) as e:
        flash(str(e), "error")
    return _safe_redirect("incident_tree")


@app.route("/jobs/<job_id>/reject", methods=["POST"])
@login_required
def job_reject(job_id):
    user = request.current_user
    reason = request.form.get("reason", "").strip()
    try:
        job_service.reject_job(job_id, user, reason or "ไม่ระบุเหตุผล")
        flash(f"ปฏิเสธงาน {job_id} แล้ว", "info")
    except (PermissionError, ValueError) as e:
        flash(str(e), "error")
    return _safe_redirect("incident_tree")


@app.route("/jobs/<job_id>/submit-completion", methods=["POST"])
@login_required
def job_submit_completion(job_id):
    user = request.current_user
    remarks = request.form.get("remarks", "").strip()
    try:
        job_service.submit_completion(job_id, user, remarks)
        flash(f"ส่งงาน {job_id} เสร็จแล้ว รอตรวจสอบ", "info")
    except (PermissionError, ValueError) as e:
        flash(str(e), "error")
    return _safe_redirect("incident_tree")


@app.route("/jobs/<job_id>/verify", methods=["POST"])
@login_required
def job_verify(job_id):
    user = request.current_user
    passed = request.form.get("passed") == "1"
    notes = request.form.get("notes", "").strip()
    try:
        job_service.verify_job(job_id, user, passed, notes)
        flash(f"บันทึกผลตรวจสอบงาน {job_id} แล้ว ({'ผ่าน' if passed else 'ไม่ผ่าน - ตีกลับ'})", "info")
    except (PermissionError, ValueError) as e:
        flash(str(e), "error")
    return _safe_redirect("incident_tree")


@app.route("/jobs/<job_id>/close", methods=["POST"])
@login_required
def job_close(job_id):
    user = request.current_user
    try:
        job_service.close_job(job_id, user)
        flash(f"ปิดงาน {job_id} เรียบร้อยแล้ว", "info")
    except (PermissionError, ValueError) as e:
        flash(str(e), "error")
    return _safe_redirect("incident_tree")


@app.route("/jobs/<job_id>/transfer", methods=["POST"])
@login_required
def job_transfer(job_id):
    user = request.current_user
    to_user_id = request.form.get("to_user_id", "")
    if not to_user_id:
        flash("กรุณาเลือกผู้รับโอนงาน", "error")
        return _safe_redirect("incident_tree")
    try:
        job_service.lateral_transfer(job_id, to_user_id, user)
        flash(f"โอนงาน {job_id} เรียบร้อยแล้ว", "info")
    except (PermissionError, ValueError) as e:
        flash(str(e), "error")
    return _safe_redirect("incident_tree")


@app.route("/jobs/manage")
@login_required
def manage_jobs():
    """หน้า 'มอบหมาย/ติดตามงาน' เดิม — มอบหมายได้จาก popup ในผังงานสั่งการแล้ว"""
    return redirect(url_for("incident_tree"))


@app.route("/jobs/<job_id>/assign", methods=["POST"])
@login_required
def job_assign(job_id):
    user = request.current_user
    to_user_id = request.form.get("to_user_id", "")
    if not to_user_id:
        flash("กรุณาเลือกผู้รับมอบหมาย", "error")
        return _safe_redirect("incident_tree")
    due_date = request.form.get("due_date", "")
    try:
        job_service.assign_job(job_id, to_user_id, user, due_date=due_date)
        msg = f"มอบหมายงาน {job_id} เรียบร้อยแล้ว"
        if due_date:
            msg += f" · กำหนดเสร็จ {_date_display(due_date)}"
        flash(msg, "info")
    except (PermissionError, ValueError) as e:
        flash(str(e), "error")
    return _safe_redirect("incident_tree")


from pbc_routes import create_pbc_blueprint

# ลงทะเบียนก่อนบล็อก __main__ — เดิมอยู่หลัง app.run() ทำให้ตอนรัน python app.py
# ในเครื่อง หน้า /pbc ไม่ถูกลงทะเบียน (บน Render ใช้ gunicorn จึงไม่เจอปัญหานี้)
app.register_blueprint(create_pbc_blueprint(
    #login_required=login_required,                    # decorator ของแอปเดิม
    current_user_fn=lambda: session.get("username", ""),
    branch_scope_fn=lambda: None,                     # None = เห็นทุกสาขา
    user_fn=get_optional_user,                        # ให้แถบเมนูรู้ว่า login อยู่
    # แผนงานบนกราฟ + เปิดงานสั่งการในระบบ Job ใช้ผู้ใช้ที่ login ระบบ Job
    job_user_fn=get_optional_user,
    job_branch_ids_fn=lambda u: [b.get("BranchID") for b in _branches_visible_to(u)],
))


if __name__ == "__main__":
    # รันแบบนี้ตอนพัฒนาในเครื่องเท่านั้น (python app.py)
    # ตอน deploy จริงบน Render จะใช้ gunicorn เรียก app:app โดยตรง ไม่ผ่านส่วนนี้เลย
    app.run(debug=True, host="127.0.0.1", port=5000)
