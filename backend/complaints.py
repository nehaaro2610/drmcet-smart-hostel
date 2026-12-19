"""
Dr.MCET Smart Hostel Attendance & Management System
Hostel Grievance & Complaint Management Module (backend/complaints.py)
"""

from __future__ import annotations

import secrets
from datetime import datetime
from typing import Any, Dict

from flask import Blueprint, g, jsonify, request
from werkzeug.utils import secure_filename

from authentication import log_activity, login_required, roles_required
from database import BASE_DIR, get_db_connection, row_to_dict, rows_to_list
from notifications import notify_student_and_parent, notify_wardens_for_hostel

complaints_bp = Blueprint("complaints", __name__, url_prefix="/api/complaints")

COMPLAINT_UPLOAD_DIR = BASE_DIR / "uploads" / "complaints"
ALLOWED_IMG_EXT = {"png", "jpg", "jpeg"}
CATEGORIES = (
    "Food quality",
    "Water supply",
    "Electricity",
    "Room maintenance",
    "Cleaning",
    "Internet/Wi-Fi",
    "Security",
    "Other issues",
)
STATUSES = ("Submitted", "Under Review", "In Progress", "Resolved")


def _save_optional_photo(file_storage) -> Dict[str, Any]:
    if not file_storage or not file_storage.filename:
        return {"ok": True, "path": None}
    fname = secure_filename(file_storage.filename)
    ext = fname.rsplit(".", 1)[-1].lower() if "." in fname else ""
    if ext not in ALLOWED_IMG_EXT:
        return {"ok": False, "error": "Only PNG, JPG, and JPEG photographs are allowed."}
    raw = file_storage.read()
    if len(raw) > 5 * 1024 * 1024:
        return {"ok": False, "error": "Photograph exceeds 5 MB size limit."}
    COMPLAINT_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    unique_name = f"{datetime.now().strftime('%Y%m%d%H%M%S')}_{secrets.token_hex(4)}_{fname}"
    target = COMPLAINT_UPLOAD_DIR / unique_name
    target.write_bytes(raw)
    return {"ok": True, "path": f"/uploads/complaints/{unique_name}"}


@complaints_bp.route("", methods=["GET"])
@login_required
def list_complaints():
    role = g.current_user["role"]
    status_filter = (request.args.get("status") or "").strip()
    cat_filter = (request.args.get("category") or "").strip()

    conn = get_db_connection()
    try:
        sql = """
            SELECT c.*, s.register_number, s.full_name AS student_name, s.block_name, s.room_number
            FROM complaints c
            JOIN students s ON c.student_id = s.id
            WHERE 1=1
        """
        params = []
        if role == "student":
            sql += " AND c.student_id = ?"
            params.append(g.current_user["student"]["id"])
        elif role == "parent":
            sql += " AND c.student_id = ?"
            params.append(g.current_user["parent"]["student_id"])

        if status_filter:
            sql += " AND c.status = ?"
            params.append(status_filter)
        if cat_filter:
            sql += " AND c.category = ?"
            params.append(cat_filter)

        sql += " ORDER BY c.id DESC"
        rows = rows_to_list(conn.execute(sql, params).fetchall())
        return jsonify({"complaints": rows, "categories": list(CATEGORIES), "statuses": list(STATUSES)})
    finally:
        conn.close()


@complaints_bp.route("", methods=["POST"])
@roles_required("student")
def submit_complaint():
    student = g.current_user["student"]
    if request.content_type and "multipart/form-data" in request.content_type:
        form = request.form
        photo_res = _save_optional_photo(request.files.get("photo"))
    else:
        form = request.get_json(silent=True) or {}
        photo_res = {"ok": True, "path": None}

    if not photo_res["ok"]:
        return jsonify({"error": photo_res["error"]}), 400

    category = (form.get("category") or "").strip()
    title = (form.get("title") or "").strip()
    description = (form.get("description") or "").strip()
    priority = (form.get("priority") or "Medium").strip()

    if category not in CATEGORIES:
        return jsonify({"error": "Invalid complaint category."}), 400
    if len(title) < 4 or len(description) < 10:
        return jsonify({"error": "Title (>=4 chars) and detailed description (>=10 chars) are required."}), 400
    if priority not in ("Low", "Medium", "High", "Urgent"):
        priority = "Medium"

    conn = get_db_connection()
    try:
        count = conn.execute("SELECT COUNT(*) FROM complaints").fetchone()[0] + 201
        code = f"CMP-{datetime.now().strftime('%Y')}-{count:03d}"
        cur = conn.execute(
            """
            INSERT INTO complaints (
                complaint_code, student_id, category, title, description, photo_path, priority, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'Submitted')
            """,
            (code, student["id"], category, title, description, photo_res["path"], priority),
        )
        cmp_id = cur.lastrowid
        notify_student_and_parent(
            conn,
            student["id"],
            f"Complaint Submitted ({code})",
            f"Your complaint '{title}' ({category}) has been registered with status Submitted.",
            "Complaint",
            "complaints",
            cmp_id,
        )
        notify_wardens_for_hostel(
            conn,
            student.get("hostel_id"),
            f"New {priority} Complaint: {code}",
            f"[{category}] {title} — Room {student['room_number']} ({student['register_number']}).",
            "Complaint",
            "complaints",
            cmp_id,
        )
        log_activity(conn, g.current_user, "COMPLAINT_SUBMITTED", "complaints", code, f"{category}: {title}")
        conn.commit()
        return jsonify({"message": f"Complaint {code} submitted successfully.", "complaint_code": code, "id": cmp_id}), 201
    finally:
        conn.close()


@complaints_bp.route("/<int:complaint_id>", methods=["PUT"])
@roles_required("warden", "admin")
def update_complaint(complaint_id: int):
    data = request.get_json(silent=True) or {}
    status = (data.get("status") or "").strip()
    assigned_staff = (data.get("assigned_staff") or "").strip()
    resolution_notes = (data.get("resolution_notes") or "").strip()

    if status not in STATUSES:
        return jsonify({"error": "Invalid complaint status."}), 400

    conn = get_db_connection()
    try:
        cmp_row = row_to_dict(conn.execute("SELECT * FROM complaints WHERE id = ?", (complaint_id,)).fetchone())
        if not cmp_row:
            return jsonify({"error": "Complaint not found."}), 404

        resolved_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S") if status == "Resolved" else cmp_row["resolved_at"]
        conn.execute(
            """
            UPDATE complaints
            SET status = ?, assigned_staff = COALESCE(NULLIF(?, ''), assigned_staff),
                resolution_notes = COALESCE(NULLIF(?, ''), resolution_notes),
                resolved_at = ?, updated_at = datetime('now', 'localtime')
            WHERE id = ?
            """,
            (status, assigned_staff, resolution_notes, resolved_at, complaint_id),
        )
        notify_student_and_parent(
            conn,
            cmp_row["student_id"],
            f"Complaint {cmp_row['complaint_code']} Updated: {status}",
            f"'{cmp_row['title']}' is now {status}. Assigned: {assigned_staff or cmp_row['assigned_staff'] or 'Hostel Maintenance'}. {resolution_notes}",
            "Complaint",
            "complaints",
            complaint_id,
        )
        log_activity(conn, g.current_user, "COMPLAINT_UPDATED", "complaints", cmp_row["complaint_code"], f"Status -> {status}")
        conn.commit()
        return jsonify({"message": f"Complaint {cmp_row['complaint_code']} updated to {status}."})
    finally:
        conn.close()
