"""
incident_service.py
เปิดงานสั่งการ + เปิดงานจากงานสั่งการ (1 Incident -> หลาย Job อิสระต่อกัน)
"""

import datetime

import sheets_client as sc
import org_service
from auth_service import role_level
from constants import (
    CONVERSION_NOT_CONVERTED, CONVERSION_PARTIAL, CONVERSION_FULL,
    STATUS_PENDING_ASSIGNMENT, ROLE_LEVELS, ROLE_SECTION_CHIEF,
    ROLE_ADMIN, INCIDENT_EDIT_ROLES, INCIDENT_STATUS_NEW, INCIDENT_STATUS_CLOSED,
    ENABLED_JOB_TYPE_IDS,
)


def _now():
    return datetime.datetime.now().isoformat(timespec="seconds")


def create_incident(incident_type: str, description: str, severity: str, reported_by: str,
                     source: str = "Manual", rtu_id: str = "",
                     zone_id: str = "", branch_id: str = "") -> str:
    """เปิดงานสั่งการใหม่

    สองแบบการใช้งาน:
    1. มาจาก RTU (เช่น MNF alert): ส่ง rtu_id มา -> ระบบ resolve ZoneID/BranchID
       ให้อัตโนมัติจากตาราง RTUs โดยไม่ต้องระบุ zone_id/branch_id เอง
       (ถ้าส่ง zone_id/branch_id มาด้วยพร้อมกัน จะถูก "เขียนทับ" ด้วยค่าจริงจาก RTU เสมอ
       เพราะ RTU ถือเป็นแหล่งข้อมูลที่ถูกต้องที่สุด - single source of truth)
    2. แจ้งงานสั่งการเอง (Manual): ไม่มี rtu_id -> ต้องระบุ zone_id และ branch_id เอง
    """
    if rtu_id:
        rtu = sc.find_one("RTUs", "RTUID", rtu_id)
        if not rtu and zone_id and branch_id:
            # RTU ยังไม่มีในชีต RTUs แต่ผู้เรียกหา DMA/สาขาให้แล้ว (เช่น ถอดจากรหัส DM-xx-xx-xx-nn) — ใช้ค่านั้น
            rtu = {"ZoneID": zone_id, "BranchID": branch_id}
        if not rtu:
            raise ValueError(f"ไม่พบ RTU รหัส {rtu_id} ในระบบ")
        zone_id = rtu["ZoneID"]
        branch_id = rtu["BranchID"]
    elif not branch_id:
        raise ValueError("ต้องระบุ rtu_id หรือ branch_id อย่างน้อยหนึ่งอย่าง (zone_id ไม่บังคับ)")

    incident_id = sc.next_id("Incidents", "IncidentID", "INC-")
    sc.append_row("Incidents", {
        "IncidentID": incident_id,
        "Source": source,
        "RTUID": rtu_id,
        "IncidentType": incident_type,
        "ZoneID": zone_id,
        "BranchID": branch_id,
        "Description": description,
        "Severity": severity,
        "Status": INCIDENT_STATUS_NEW,
        "ReportedBy": reported_by,
        "ReportedAt": _now(),
        "ConversionStatus": CONVERSION_NOT_CONVERTED,
        "ConvertedBy": "",
        "ConvertedByRoleLevel": "",
        "ConvertedAt": "",
        "DueDate": "",
        "DueDateUpdatedAt": "",
        "ClosedBy": "",
        "ClosedAt": "",
    })
    return incident_id


def get_enabled_job_types():
    """ประเภทงานที่เปิดให้เลือกตอนเปิดงาน ตาม ENABLED_JOB_TYPE_IDS (เรียงตามลำดับใน list นั้น)
    คืน (job_types, missing_ids) — missing_ids = ID ที่ตั้งไว้แต่ยังไม่มีแถวใน sheet JobTypes
    ENABLED_JOB_TYPE_IDS ว่าง = เปิดทุกประเภทเหมือนเดิม"""
    all_types = sc.get_all_records("JobTypes")
    if not ENABLED_JOB_TYPE_IDS:
        return all_types, []
    by_id = {str(jt.get("JobTypeID")): jt for jt in all_types}
    job_types = [by_id[i] for i in ENABLED_JOB_TYPE_IDS if i in by_id]
    missing = [i for i in ENABLED_JOB_TYPE_IDS if i not in by_id]
    return job_types, missing


def is_job_type_enabled(job_type_id: str) -> bool:
    return not ENABLED_JOB_TYPE_IDS or str(job_type_id) in ENABLED_JOB_TYPE_IDS


def convert_incident_to_jobs(incident_id: str, job_type_ids: list, user: dict,
                             check_role: bool = True) -> list:
    """เปิดงานจากงานสั่งการ - เลือกได้หลาย JobType พร้อมกัน สร้าง 1 Job ต่อ 1 JobType
    สิทธิ์: หัวหน้า (ส่วน) ขึ้นไป (RoleLevel <= ROLE_SECTION_CHIEF's level)
    check_role=False: ข้ามการเช็คระดับ — ใช้กับปุ่ม "เปิดงาน" บนหน้ากราฟ ที่ให้ทุกคนที่ login เปิดงานได้
    รับเฉพาะประเภทงานที่เปิดใช้ (ENABLED_JOB_TYPE_IDS) — เช็คทั้งหมดก่อนสร้าง กันสร้างไปครึ่งเดียว
    คืน list ของ JobID ที่สร้าง"""
    if check_role and role_level(user.get("Role")) > ROLE_LEVELS[ROLE_SECTION_CHIEF]:
        raise PermissionError("ไม่มีสิทธิ์เปิดงานจากงานสั่งการ (ต้องระดับหัวหน้าส่วนขึ้นไป)")
    not_enabled = [j for j in job_type_ids if not is_job_type_enabled(j)]
    if not_enabled:
        raise ValueError(f"ประเภทงาน {', '.join(not_enabled)} ยังไม่เปิดให้ใช้")

    incident = sc.find_one("Incidents", "IncidentID", incident_id)
    if not incident:
        raise ValueError("ไม่พบงานสั่งการนี้")

    branch_id = incident["BranchID"]
    # หาส่วนงานรับผิดชอบให้ครบทุกประเภทก่อน แล้วค่อยเขียน — ถ้าขาดตัวไหนจะไม่สร้างงานค้างไว้ครึ่งเดียว
    sections = {}
    for job_type_id in job_type_ids:
        section = org_service.find_section_for_job(branch_id, job_type_id)
        if section is None:
            raise ValueError(
                f"สาขา {branch_id} ยังไม่มีส่วนงานรองรับ JobType={job_type_id} "
                f"(ตรวจสอบ SectionTypes/Divisions/Sections ให้ครบตามแม่แบบ)"
            )
        sections[job_type_id] = section
    created_job_ids = []

    for job_type_id in job_type_ids:
        section = sections[job_type_id]
        job_id = sc.next_id("Jobs", "JobID", "JOB-")
        sc.append_row("Jobs", {
            "JobID": job_id,
            "IncidentID": incident_id,
            "SiblingJobGroup": incident_id,
            "JobType": job_type_id,
            "Description": incident.get("Description", ""),
            "ZoneID": incident.get("ZoneID", ""),
            "BranchID": branch_id,
            "DivisionID": section["DivisionID"],
            "SectionID": section["SectionID"],
            "Priority": incident.get("Severity", ""),
            "Status": STATUS_PENDING_ASSIGNMENT,
            "CurrentAssigneeUserID": "",
            "CurrentAssigneeRole": "",
            "AssignmentType": "",
            "TransferScope": "",
            "DueDate": "",
            "DueDateSetBy": "",
            "DueDateSetAt": "",
            "IsSlowestInGroup": False,
            "CreatedBy": user["UserID"],
            "CreatedAt": _now(),
            "ClosedBy": "", "ClosedAt": "",
            "CancelledBy": "", "CancelledAt": "", "CancelReason": "",
            "Remarks": "",
        })
        created_job_ids.append(job_id)

    _update_converted_by(incident_id, user)
    sc.update_row("Incidents", "IncidentID", incident_id, {
        "ConversionStatus": CONVERSION_PARTIAL,  # อัปเดตเป็น FULL ทีหลังถ้าจะเช็คครบทุก JobType ที่ควรมี
    })
    return created_job_ids


def _update_converted_by(incident_id: str, user: dict):
    """เขียนทับ ConvertedBy เฉพาะเมื่อผู้แปลงรอบนี้มีตำแหน่งสูงกว่าคนเดิม (เลข RoleLevel น้อยกว่า)"""
    incident = sc.find_one("Incidents", "IncidentID", incident_id)
    new_level = role_level(user.get("Role"))
    current_level = incident.get("ConvertedByRoleLevel")

    should_overwrite = (current_level in ("", None)) or (new_level < int(current_level))
    if should_overwrite:
        sc.update_row("Incidents", "IncidentID", incident_id, {
            "ConvertedBy": user["UserID"],
            "ConvertedByRoleLevel": new_level,
            "ConvertedAt": _now(),
        })


def get_incident_permissions(incident: dict, user: dict) -> dict:
    """เช็คว่า user คนนี้แก้ไข/ปิด/จ่ายงาน Incident นี้ได้ไหม ณ ตอนนี้
    - แก้ไข/ปิด: ผู้จัดการ (สาขา) + ผู้อำนวยการ (กอง) + Admin เท่านั้น
    - จ่ายงาน (แปลงเป็นงาน): หัวหน้าส่วนขึ้นไป + Admin (สิทธิ์เดียวกับ convert_incident_to_jobs)
    Guard: ทำอะไรก็ตามได้ก็ต่อเมื่อ Status ยังไม่ใช่ 'ปิดแล้ว'"""
    role = user.get("Role")
    is_admin = role == ROLE_ADMIN
    is_authorized = is_admin or role in INCIDENT_EDIT_ROLES
    not_closed = incident.get("Status") != INCIDENT_STATUS_CLOSED

    can_edit = is_authorized and not_closed
    can_close = is_authorized and not_closed
    can_dispatch = (
        not_closed
        and incident.get("ConversionStatus") != CONVERSION_FULL
        and (is_admin or role_level(role) <= ROLE_LEVELS[ROLE_SECTION_CHIEF])
    )
    return {
        "can_edit": can_edit,
        "can_close": can_close,
        "can_dispatch": can_dispatch,
        "any": can_edit or can_close or can_dispatch,
    }


def update_incident_details(incident_id: str, user: dict, description: str = None,
                             severity: str = None, zone_id: str = None,
                             due_date: str = None):
    """แก้ไขรายละเอียดงานสั่งการ - ส่งเฉพาะฟิลด์ที่จะแก้มา (None = ไม่แตะฟิลด์นั้น)
    Guard DueDate: ค่าใหม่ต้องไม่น้อยกว่าค่าปัจจุบัน (เลื่อนออกไปได้อย่างเดียว ห้ามร่นเข้ามา)"""
    incident = sc.find_one("Incidents", "IncidentID", incident_id)
    if not incident:
        raise ValueError("ไม่พบงานสั่งการนี้")

    perms = get_incident_permissions(incident, user)
    if not perms["can_edit"]:
        raise PermissionError("ไม่มีสิทธิ์แก้ไขงานสั่งการนี้ (ต้องเป็นผู้จัดการ/ผู้อำนวยการ หรืองานสั่งการถูกปิดไปแล้ว)")

    updates = {}
    if description is not None:
        updates["Description"] = description
    if severity is not None:
        updates["Severity"] = severity
    if zone_id is not None:
        updates["ZoneID"] = zone_id
    if due_date is not None and due_date != "":
        current_due_date = incident.get("DueDate") or ""
        if current_due_date and due_date < current_due_date:
            raise ValueError(
                f"กำหนดเสร็จใหม่ ({due_date}) ต้องไม่น้อยกว่าค่าปัจจุบัน ({current_due_date})"
            )
        updates["DueDate"] = due_date
        updates["DueDateUpdatedAt"] = _now()

    if updates:
        sc.update_row("Incidents", "IncidentID", incident_id, updates)


def close_incident(incident_id: str, user: dict):
    """ปิดงานสั่งการ - ปิดได้ทันทีไม่ต้องรองานลูกปิดครบก่อน
    Job ลูกที่ยังไม่ปิด (Status ไม่ใช่ 'ปิดงาน'/'ยกเลิกงาน') จะถูก 'บังคับปิดงานทันที' ไปด้วย
    (ข้ามขั้นตอน workflow ปกติ เช่น ส่งงาน/ตรวจสอบ) พร้อมบันทึก Remarks ว่าใครเป็นคนปิดงานสั่งการ"""
    incident = sc.find_one("Incidents", "IncidentID", incident_id)
    if not incident:
        raise ValueError("ไม่พบงานสั่งการนี้")

    perms = get_incident_permissions(incident, user)
    if not perms["can_close"]:
        raise PermissionError("ไม่มีสิทธิ์ปิดงานสั่งการนี้ (ต้องเป็นผู้จัดการ/ผู้อำนวยการ หรืองานสั่งการถูกปิดไปแล้ว)")

    sc.update_row("Incidents", "IncidentID", incident_id, {
        "Status": INCIDENT_STATUS_CLOSED,
        "ClosedBy": user["UserID"],
        "ClosedAt": _now(),
    })

    closer_name = user.get("Name") or user.get("UserID", "")
    sibling_jobs = sc.find_many("Jobs", "SiblingJobGroup", incident_id)
    for job in sibling_jobs:
        if job.get("Status") in ("ปิดงาน", "ยกเลิกงาน"):
            continue  # ปิด/ยกเลิกไปแล้ว ไม่ต้องแตะซ้ำ
        sc.update_row("Jobs", "JobID", job["JobID"], {
            "Status": "ปิดงาน",
            "Remarks": f"งานสั่งการปิดแล้วโดย {closer_name}",
            "ClosedBy": user["UserID"],
            "ClosedAt": _now(),
        })
