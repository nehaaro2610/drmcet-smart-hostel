"""
Dr.MCET Smart Hostel Attendance & Management System
Attendance Management, GPS Geofence & C-Module Integration (backend/attendance.py)
"""

from __future__ import annotations

import csv
import io
import json
import math
import os
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from flask import Blueprint, Response, g, jsonify, request

from authentication import log_activity, login_required, roles_required
from database import (
    BASE_DIR,
    DRMCET_GEOFENCE_RADIUS_M,
    DRMCET_LATITUDE,
    DRMCET_LONGITUDE,
    get_db_connection,
    row_to_dict,
    rows_to_list,
)
from notifications import notify_student_and_parent

attendance_bp = Blueprint("attendance", __name__, url_prefix="/api/attendance")


def _find_c_command(mode_flag: str) -> Optional[List[str]]:
    c_dir = BASE_DIR / "c_modules"
    exe_p = c_dir / "attendance_processor.exe"
    if exe_p.exists() and exe_p.is_file():
        return [str(exe_p), mode_flag]
    elf_p = c_dir / "attendance_processor"
    if elf_p.exists() and elf_p.is_file():
        if os.name != "nt":
            return [str(elf_p), mode_flag]
        # On Windows, run compiled ELF via WSL if available
        drive = elf_p.drive.rstrip(":").lower()
        rest = elf_p.as_posix().split(":", 1)[-1]
        wsl_path = f"/mnt/{drive}{rest}" if drive else elf_p.as_posix()
        return ["wsl", wsl_path, mode_flag]
    return None


def _status_to_code(status: str) -> str:
    s = (status or "").strip().lower()
    if s == "present":
        return "P"
    if s == "late":
        return "T"
    if s == "on leave":
        return "L"
    return "A"


def _python_fallback_summary(records: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Backup analytics only if C binary is not yet compiled."""
    total = len(records)
    present = sum(1 for r in records if r["status"] == "Present")
    late = sum(1 for r in records if r["status"] == "Late")
    on_leave = sum(1 for r in records if r["status"] == "On Leave")
    absent = sum(1 for r in records if r["status"] == "Absent")
    attended = present + late
    raw_pct = round((attended * 100.0 / total), 2) if total else 0.0
    work = total - on_leave
    eff_pct = round((attended * 100.0 / work), 2) if work > 0 else (100.0 if total else 0.0)
    months: Dict[str, Dict[str, Any]] = {}
    for r in sorted(records, key=lambda x: (x["attendance_date"], x["session"])):
        ym = (r["attendance_date"] or "0000-00")[:7]
        m = months.setdefault(ym, {"month": ym, "total": 0, "present": 0, "late": 0, "on_leave": 0, "absent": 0})
        m["total"] += 1
        st = r["status"]
        if st == "Present":
            m["present"] += 1
        elif st == "Late":
            m["late"] += 1
        elif st == "On Leave":
            m["on_leave"] += 1
        else:
            m["absent"] += 1
    monthly_stats = []
    for ym in sorted(months.keys()):
        m = months[ym]
        att = m["present"] + m["late"]
        mw = m["total"] - m["on_leave"]
        m["percentage"] = round(att * 100.0 / m["total"], 2) if m["total"] else 0.0
        m["effective_percentage"] = round(att * 100.0 / mw, 2) if mw > 0 else 100.0
        monthly_stats.append(m)
    return {
        "engine": "Python-Fallback (C binary not compiled)",
        "total_sessions": total,
        "present_count": present,
        "late_count": late,
        "leave_count": on_leave,
        "absent_count": absent,
        "attended_sessions": attended,
        "raw_percentage": raw_pct,
        "effective_percentage": eff_pct,
        "eligibility_status": "Regular (>=75%)" if eff_pct >= 75 else ("Condonation Warning (65-74.9%)" if eff_pct >= 65 else "Attendance Shortage (<65%)"),
        "current_streak": 0,
        "best_streak": 0,
        "monthly_stats": monthly_stats,
    }


def compute_summary_via_c(records: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Execute compiled C attendance_processor safely via subprocess (no shell=True)."""
    cmd = _find_c_command("--mode=summary")
    if not cmd:
        return _python_fallback_summary(records)

    lines = [
        f"{r['attendance_date']}|{r['session']}|{_status_to_code(r['status'])}"
        for r in records
    ]
    payload = "\n".join(lines) + ("\n" if lines else "")
    try:
        proc = subprocess.run(
            cmd,
            input=payload,
            capture_output=True,
            text=True,
            timeout=5,
            shell=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return json.loads(proc.stdout.strip())
    except Exception:
        pass
    return _python_fallback_summary(records)


def compute_batch_via_c(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    cmd = _find_c_command("--mode=batch")
    if not cmd:
        # Group in Python fallback
        grouped: Dict[int, List[Dict[str, Any]]] = {}
        reg_map: Dict[int, str] = {}
        for r in rows:
            sid = r["student_id"]
            reg_map[sid] = r["register_number"]
            grouped.setdefault(sid, []).append(r)
        students = [
            {"student_id": sid, "register_number": reg_map[sid], "summary": _python_fallback_summary(recs)}
            for sid, recs in grouped.items()
        ]
        avg_eff = round(sum(s["summary"]["effective_percentage"] for s in students) / len(students), 2) if students else 0.0
        return {
            "engine": "Python-Fallback (C binary not compiled)",
            "students": students,
            "hostel_totals": {
                "student_count": len(students),
                "average_effective_percentage": avg_eff,
                "regular_count": sum(1 for s in students if s["summary"]["effective_percentage"] >= 75.0),
                "warning_count": sum(1 for s in students if 65.0 <= s["summary"]["effective_percentage"] < 75.0),
                "shortage_count": sum(1 for s in students if s["summary"]["effective_percentage"] < 65.0),
            },
        }

    lines = [
        f"{r['student_id']}|{r['register_number']}|{r['attendance_date']}|{r['session']}|{_status_to_code(r['status'])}"
        for r in rows
    ]
    payload = "\n".join(lines) + ("\n" if lines else "")
    try:
        proc = subprocess.run(
            cmd,
            input=payload,
            capture_output=True,
            text=True,
            timeout=8,
            shell=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return json.loads(proc.stdout.strip())
    except Exception:
        pass
    return compute_batch_via_c_fallback(rows)


def compute_batch_via_c_fallback(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    grouped: Dict[int, List[Dict[str, Any]]] = {}
    reg_map: Dict[int, str] = {}
    for r in rows:
        sid = r["student_id"]
        reg_map[sid] = r["register_number"]
        grouped.setdefault(sid, []).append(r)
    students = [
        {"student_id": sid, "register_number": reg_map[sid], "summary": _python_fallback_summary(recs)}
        for sid, recs in grouped.items()
    ]
    return {"engine": "Python-Fallback", "students": students, "hostel_totals": {"student_count": len(students)}}


def haversine_meters(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return round(2.0 * r * math.atan2(math.sqrt(a), math.sqrt(1.0 - a)), 2)


def _infer_active_session(conn) -> str:
    now_hm = datetime.now().strftime("%H:%M")
    sessions = rows_to_list(conn.execute("SELECT * FROM attendance_sessions WHERE is_active = 1").fetchall())
    for s in sessions:
        if s["start_time"] <= now_hm <= s["end_time"]:
            return s["session_code"]
    return "MORNING" if datetime.now().hour < 13 else "EVENING"


def check_geofence_and_session(
    conn,
    student: Dict[str, Any],
    requested_session: str,
    lat: Any,
    lng: Any,
) -> Dict[str, Any]:
    session_code = requested_session if requested_session in ("MORNING", "EVENING") else _infer_active_session(conn)
    sess_cfg = row_to_dict(
        conn.execute("SELECT * FROM attendance_sessions WHERE session_code = ?", (session_code,)).fetchone()
    )
    if not sess_cfg or not sess_cfg["is_active"]:
        return {"ok": False, "error": f"Attendance session '{session_code}' is currently disabled by Admin.", "http_status": 400}

    now_hm = datetime.now().strftime("%H:%M")
    is_late = 1 if now_hm > sess_cfg["late_after_time"] else 0
    late_minutes = 0
    if is_late:
        t_now = datetime.strptime(now_hm, "%H:%M")
        t_late = datetime.strptime(sess_cfg["late_after_time"], "%H:%M")
        late_minutes = max(1, int((t_now - t_late).total_seconds() // 60))

    target_lat = student.get("hostel_lat") or DRMCET_LATITUDE
    target_lng = student.get("hostel_lng") or DRMCET_LONGITUDE
    radius_m = student.get("geofence_radius_m") or DRMCET_GEOFENCE_RADIUS_M

    gps_provided = lat is not None and lng is not None
    parsed_lat, parsed_lng, dist_m, eligible = None, None, None, 0
    if gps_provided:
        try:
            parsed_lat = float(lat)
            parsed_lng = float(lng)
            if not (-90 <= parsed_lat <= 90 and -180 <= parsed_lng <= 180):
                return {"ok": False, "error": "Invalid GPS coordinates.", "http_status": 400}
            dist_m = haversine_meters(parsed_lat, parsed_lng, float(target_lat), float(target_lng))
            eligible = 1 if dist_m <= float(radius_m) else 0
        except (TypeError, ValueError):
            gps_provided = False

    return {
        "ok": True,
        "session_code": session_code,
        "is_late": is_late,
        "late_minutes": late_minutes,
        "gps_provided": gps_provided,
        "lat": parsed_lat,
        "lng": parsed_lng,
        "distance_meters": dist_m,
        "geofence_eligible": bool(eligible),
        "radius_meters": radius_m,
    }


def record_student_attendance(
    conn,
    student: Dict[str, Any],
    session_code: str,
    verification_method: str,
    lat: Optional[float],
    lng: Optional[float],
    distance_m: Optional[float],
    geofence_eligible: bool,
    is_late: int,
    late_minutes: int,
    verification_status: str,
    remarks: str,
    explicit_status: Optional[str] = None,
    warden_id: Optional[int] = None,
    attendance_date: Optional[str] = None,
) -> Dict[str, Any]:
    att_date = attendance_date or datetime.now().strftime("%Y-%m-%d")
    dup = conn.execute(
        "SELECT id, status FROM attendance WHERE student_id = ? AND attendance_date = ? AND session = ?",
        (student["id"], att_date, session_code),
    ).fetchone()
    if dup:
        return {
            "ok": False,
            "error": f"Duplicate attendance blocked: {session_code} attendance for {att_date} is already recorded as '{dup['status']}'.",
        }

    final_status = explicit_status or ("Late" if is_late else "Present")
    marked_time = datetime.now().strftime("%H:%M:%S")
    cur = conn.execute(
        """
        INSERT INTO attendance (
            student_id, attendance_date, session, status, marked_time, verification_method,
            is_late, late_minutes, latitude, longitude, distance_meters, geofence_eligible,
            verified_by_warden_id, verification_status, remarks
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            student["id"], att_date, session_code, final_status, marked_time, verification_method,
            is_late, late_minutes, lat, lng, distance_m, 1 if geofence_eligible else 0,
            warden_id, verification_status, remarks,
        ),
    )
    return {
        "ok": True,
        "attendance_id": cur.lastrowid,
        "attendance_date": att_date,
        "session": session_code,
        "status": final_status,
        "marked_time": marked_time,
        "verification_status": verification_status,
    }


@attendance_bp.route("/geofence-check", methods=["POST"])
@login_required
def geofence_check():
    """Evaluate distance from Dr.MCET hostel marker without marking attendance by itself."""
    data = request.get_json(silent=True) or {}
    try:
        lat = float(data.get("latitude"))
        lng = float(data.get("longitude"))
    except (TypeError, ValueError):
        return jsonify({"error": "Valid latitude and longitude are required."}), 400
    if not (-90 <= lat <= 90 and -180 <= lng <= 180):
        return jsonify({"error": "Coordinates out of geographic range."}), 400

    dist = haversine_meters(lat, lng, DRMCET_LATITUDE, DRMCET_LONGITUDE)
    eligible = dist <= DRMCET_GEOFENCE_RADIUS_M
    return jsonify({
        "hostel_latitude": DRMCET_LATITUDE,
        "hostel_longitude": DRMCET_LONGITUDE,
        "geofence_radius_m": DRMCET_GEOFENCE_RADIUS_M,
        "distance_meters": dist,
        "geofence_eligible": eligible,
        "policy_note": "GPS proximity confirms geofence eligibility only; Face Authentication or Warden verification is required to mark attendance.",
    })


@attendance_bp.route("/hostel-location", methods=["GET"])
def hostel_location():
    """Public verified Dr.MCET Pollachi hostel coordinates & geofence details."""
    conn = get_db_connection()
    try:
        hostels = rows_to_list(conn.execute("SELECT * FROM hostels ORDER BY id ASC").fetchall())
        return jsonify({
            "institution": "Dr. Mahalingam College of Engineering and Technology (Dr.MCET)",
            "address": "Udumalai Road, Mackkinaickenpatti (Post), Pollachi - 642003, Coimbatore District, Tamil Nadu",
            "latitude": DRMCET_LATITUDE,
            "longitude": DRMCET_LONGITUDE,
            "geofence_radius_m": DRMCET_GEOFENCE_RADIUS_M,
            "google_maps_url": f"https://www.google.com/maps/dir/?api=1&destination={DRMCET_LATITUDE},{DRMCET_LONGITUDE}",
            "openstreetmap_url": f"https://www.openstreetmap.org/?mlat={DRMCET_LATITUDE}&mlon={DRMCET_LONGITUDE}#map=17/{DRMCET_LATITUDE}/{DRMCET_LONGITUDE}",
            "hostels": hostels,
        })
    finally:
        conn.close()


@attendance_bp.route("/sessions", methods=["GET"])
@login_required
def get_sessions():
    conn = get_db_connection()
    try:
        sessions = rows_to_list(conn.execute("SELECT * FROM attendance_sessions ORDER BY id ASC").fetchall())
        return jsonify({"sessions": sessions, "active_session_guess": _infer_active_session(conn)})
    finally:
        conn.close()


@attendance_bp.route("/my", methods=["GET"])
@roles_required("student", "parent")
def my_attendance():
    """Return attendance history and C-computed analytics for logged-in student or parent's linked student."""
    if g.current_user["role"] == "student":
        student_id = g.current_user["student"]["id"]
    else:
        student_id = g.current_user["parent"]["student_id"]

    month_filter = (request.args.get("month") or "").strip()
    date_filter = (request.args.get("date") or "").strip()

    conn = get_db_connection()
    try:
        all_records = rows_to_list(
            conn.execute(
                """
                SELECT a.*, w.full_name AS verified_by_name
                FROM attendance a
                LEFT JOIN wardens w ON a.verified_by_warden_id = w.id
                WHERE a.student_id = ?
                ORDER BY a.attendance_date DESC,
                         CASE a.session WHEN 'EVENING' THEN 1 ELSE 2 END ASC
                """,
                (student_id,),
            ).fetchall()
        )
        c_summary = compute_summary_via_c(all_records)

        filtered = all_records
        if month_filter:
            filtered = [r for r in filtered if r["attendance_date"].startswith(month_filter)]
        if date_filter:
            filtered = [r for r in filtered if r["attendance_date"] == date_filter]

        today_str = datetime.now().strftime("%Y-%m-%d")
        today_records = [r for r in all_records if r["attendance_date"] == today_str]

        return jsonify({
            "today_date": today_str,
            "today_records": today_records,
            "records": filtered,
            "analytics": c_summary,
        })
    finally:
        conn.close()


@attendance_bp.route("/warden/overview", methods=["GET"])
@roles_required("warden", "admin")
def warden_overview():
    """Return hostel-wide attendance dashboard metrics, date report, room-wise breakdown, and C batch analytics."""
    target_date = (request.args.get("date") or datetime.now().strftime("%Y-%m-%d")).strip()
    session_filter = (request.args.get("session") or "").strip().upper()
    block_filter = (request.args.get("block") or "").strip()

    conn = get_db_connection()
    try:
        students = rows_to_list(
            conn.execute(
                """
                SELECT s.id, s.register_number, s.full_name, s.department, s.year_of_study,
                       s.block_name, s.room_number, s.hostel_id, s.status AS student_status,
                       h.name AS hostel_name
                FROM students s
                LEFT JOIN hostels h ON s.hostel_id = h.id
                ORDER BY s.block_name ASC, s.room_number ASC, s.register_number ASC
                """
            ).fetchall()
        )
        if block_filter:
            students = [s for s in students if s["block_name"] == block_filter]

        query = """
            SELECT a.*, s.register_number, s.full_name, s.block_name, s.room_number, s.department
            FROM attendance a
            JOIN students s ON a.student_id = s.id
            WHERE a.attendance_date = ?
        """
        params: List[Any] = [target_date]
        if session_filter in ("MORNING", "EVENING"):
            query += " AND a.session = ?"
            params.append(session_filter)
        if block_filter:
            query += " AND s.block_name = ?"
            params.append(block_filter)
        query += " ORDER BY a.id DESC"
        day_records = rows_to_list(conn.execute(query, params).fetchall())

        # Compute summary counts for target date (distinct students by latest/worst or session)
        present_ids = {r["student_id"] for r in day_records if r["status"] in ("Present", "Late")}
        absent_ids = {r["student_id"] for r in day_records if r["status"] == "Absent"}
        leave_ids = {r["student_id"] for r in day_records if r["status"] == "On Leave"}
        late_records = [r for r in day_records if r["status"] == "Late" or r["is_late"] == 1]
        pending_reviews = rows_to_list(
            conn.execute(
                """
                SELECT a.*, s.register_number, s.full_name, s.block_name, s.room_number
                FROM attendance a
                JOIN students s ON a.student_id = s.id
                WHERE a.verification_status = 'Pending Review'
                ORDER BY a.attendance_date DESC, a.id DESC
                """
            ).fetchall()
        )

        # Room-wise attendance summary for target_date
        room_map: Dict[str, Dict[str, Any]] = {}
        for st in students:
            key = f"{st['block_name']} | {st['room_number']}"
            rm = room_map.setdefault(key, {
                "block_name": st["block_name"],
                "room_number": st["room_number"],
                "total_students": 0,
                "present": 0,
                "absent": 0,
                "on_leave": 0,
                "unmarked": 0,
            })
            rm["total_students"] += 1
            if st["id"] in present_ids:
                rm["present"] += 1
            elif st["id"] in leave_ids:
                rm["on_leave"] += 1
            elif st["id"] in absent_ids:
                rm["absent"] += 1
            else:
                rm["unmarked"] += 1

        # C-module batch calculation across all history
        all_att = rows_to_list(
            conn.execute(
                """
                SELECT a.student_id, s.register_number, a.attendance_date, a.session, a.status
                FROM attendance a
                JOIN students s ON a.student_id = s.id
                ORDER BY a.attendance_date ASC
                """
            ).fetchall()
        )
        c_batch = compute_batch_via_c(all_att)

        return jsonify({
            "date": target_date,
            "session": session_filter or "ALL",
            "kpis": {
                "total_students": len(students),
                "present_students": len(present_ids),
                "absent_students": len(absent_ids),
                "on_leave_students": len(leave_ids),
                "late_entries_today": len(late_records),
                "pending_verifications": len(pending_reviews),
            },
            "day_records": day_records,
            "pending_reviews": pending_reviews,
            "room_wise": list(room_map.values()),
            "c_batch_analytics": c_batch,
            "students": students,
        })
    finally:
        conn.close()


@attendance_bp.route("/warden/mark", methods=["POST"])
@roles_required("warden", "admin")
def warden_mark_attendance():
    """Allow Warden or Admin to mark or update attendance for a student session (prevents duplicates on create)."""
    data = request.get_json(silent=True) or {}
    student_id = data.get("student_id")
    att_date = (data.get("attendance_date") or datetime.now().strftime("%Y-%m-%d")).strip()
    session_code = (data.get("session") or "").strip().upper()
    status = (data.get("status") or "").strip()
    remarks = (data.get("remarks") or "Marked by Warden").strip()

    if not student_id or session_code not in ("MORNING", "EVENING"):
        return jsonify({"error": "student_id and valid session (MORNING/EVENING) are required."}), 400
    if status not in ("Present", "Absent", "On Leave", "Late"):
        return jsonify({"error": "Invalid attendance status."}), 400

    conn = get_db_connection()
    try:
        student = row_to_dict(conn.execute("SELECT * FROM students WHERE id = ?", (student_id,)).fetchone())
        if not student:
            return jsonify({"error": "Student not found."}), 404

        warden = g.current_user.get("warden")
        warden_id = warden["id"] if warden else None

        res = record_student_attendance(
            conn=conn,
            student=student,
            session_code=session_code,
            verification_method="Manual-Warden",
            lat=None,
            lng=None,
            distance_m=None,
            geofence_eligible=True,
            is_late=1 if status == "Late" else 0,
            late_minutes=15 if status == "Late" else 0,
            verification_status="Verified",
            remarks=remarks,
            explicit_status=status,
            warden_id=warden_id,
            attendance_date=att_date,
        )
        if not res["ok"]:
            return jsonify({"error": res["error"]}), 409

        if status == "Absent":
            notify_student_and_parent(
                conn,
                student["id"],
                f"Absence Alert ({att_date} {session_code})",
                f"{student['full_name']} ({student['register_number']}) was marked Absent for {session_code} roll call on {att_date}.",
                "Attendance",
                "attendance",
                res["attendance_id"],
            )
        else:
            notify_student_and_parent(
                conn,
                student["id"],
                f"Attendance Recorded ({att_date} {session_code})",
                f"{student['full_name']} marked {status} by Hostel Office.",
                "Attendance",
                "attendance",
                res["attendance_id"],
            )
        log_activity(conn, g.current_user, "WARDEN_MARK_ATTENDANCE", "attendance", str(res["attendance_id"]), f"{student['register_number']} -> {status}")
        conn.commit()
        return jsonify({"message": f"Marked {student['register_number']} as {status}.", "attendance": res}), 201
    finally:
        conn.close()


@attendance_bp.route("/warden/verify/<int:att_id>", methods=["POST"])
@roles_required("warden", "admin")
def verify_pending_attendance(att_id: int):
    """Approve or flag a pending attendance verification (manual fallback or out-of-geofence)."""
    data = request.get_json(silent=True) or {}
    decision = (data.get("decision") or "").strip()
    notes = (data.get("notes") or "").strip()

    if decision not in ("Verified", "Flagged"):
        return jsonify({"error": "Decision must be 'Verified' or 'Flagged'."}), 400

    conn = get_db_connection()
    try:
        att = row_to_dict(conn.execute("SELECT * FROM attendance WHERE id = ?", (att_id,)).fetchone())
        if not att:
            return jsonify({"error": "Attendance record not found."}), 404

        warden = g.current_user.get("warden")
        warden_id = warden["id"] if warden else None
        new_status = att["status"] if decision == "Verified" else "Absent"

        conn.execute(
            """
            UPDATE attendance
            SET verification_status = ?, status = ?, verified_by_warden_id = ?,
                remarks = COALESCE(remarks, '') || ?
            WHERE id = ?
            """,
            (decision, new_status, warden_id, f" | Warden {decision}: {notes}" if notes else f" | Warden {decision}", att_id),
        )
        conn.execute(
            """
            UPDATE face_auth_records
            SET status = ?, reviewed_by_warden_id = ?, review_notes = ?
            WHERE student_id = ? AND status = 'Pending Manual Review'
            """,
            ("Fallback Manual" if decision == "Verified" else "Failed", warden_id, notes or decision, att["student_id"]),
        )
        notify_student_and_parent(
            conn,
            att["student_id"],
            f"Attendance Verification {decision}",
            f"Your {att['session']} attendance on {att['attendance_date']} was marked '{decision}' by the Warden.",
            "Attendance",
            "attendance",
            att_id,
        )
        log_activity(conn, g.current_user, "ATTENDANCE_VERIFICATION_REVIEW", "attendance", str(att_id), f"{decision}: {notes}")
        conn.commit()
        return jsonify({"message": f"Attendance #{att_id} updated to {decision}."})
    finally:
        conn.close()


@attendance_bp.route("/export", methods=["GET"])
@roles_required("warden", "admin")
def export_attendance_csv():
    """Downloadable CSV report processed with verified attendance records."""
    date_from = (request.args.get("from") or "").strip()
    date_to = (request.args.get("to") or "").strip()
    conn = get_db_connection()
    try:
        query = """
            SELECT a.attendance_date, a.session, s.register_number, s.full_name, s.department,
                   s.block_name, s.room_number, a.status, a.marked_time, a.verification_method,
                   a.verification_status, a.distance_meters, a.remarks
            FROM attendance a
            JOIN students s ON a.student_id = s.id
            WHERE 1=1
        """
        params: List[Any] = []
        if date_from:
            query += " AND a.attendance_date >= ?"
            params.append(date_from)
        if date_to:
            query += " AND a.attendance_date <= ?"
            params.append(date_to)
        query += " ORDER BY a.attendance_date DESC, s.register_number ASC"
        rows = rows_to_list(conn.execute(query, params).fetchall())

        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow([
            "Date", "Session", "Register Number", "Student Name", "Department",
            "Block", "Room", "Status", "Marked Time", "Method",
            "Verification Status", "Distance (m)", "Remarks",
        ])
        for r in rows:
            writer.writerow([
                r["attendance_date"], r["session"], r["register_number"], r["full_name"],
                r["department"], r["block_name"], r["room_number"], r["status"],
                r["marked_time"], r["verification_method"], r["verification_status"],
                r["distance_meters"] if r["distance_meters"] is not None else "", r["remarks"] or "",
            ])
        csv_data = output.getvalue()
        return Response(
            csv_data,
            mimetype="text/csv",
            headers={"Content-Disposition": "attachment; filename=drmcet_hostel_attendance_report.csv"},
        )
    finally:
        conn.close()
