"""
Dr.MCET Smart Hostel Attendance & Management System
Digital Leave Request & Approval Module (backend/leave.py)
"""

from __future__ import annotations

import os
import secrets
from datetime import datetime
from pathlib import Path
from typing import Any, Dict

from flask import Blueprint, g, jsonify, request
from werkzeug.utils import secure_filename

from authentication import log_activity, login_required, roles_required
from database import BASE_DIR, get_db_connection, row_to_dict, rows_to_list
from notifications import notify_student_and_parent, notify_wardens_for_hostel

leave_bp = Blueprint("leave", __name__, url_prefix="/api/leaves")

LEAVE_UPLOAD_DIR = BASE_DIR / "uploads" / "leaves"
ALLOWED_DOC_EXT = {"png", "jpg", "jpeg", "pdf"}


def _save_optional_document(file_storage) -> Dict[str, Any]:
    if not file_storage or not file_storage.filename:
        return {"ok": True, "path": None}
    fname = secure_filename(file_storage.filename)
    ext = fname.rsplit(".", 1)[-1].lower() if "." in fname else ""
    if ext not in ALLOWED_DOC_EXT:
        return {"ok": False, "error": "Unsupported document format. Allowed: PNG, JPG, JPEG, PDF."}
    raw = file_storage.read()
    if len(raw) > 5 * 1024 * 1024:
        return {"ok": False, "error": "Document exceeds 5 MB limit."}
    LEAVE_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    unique_name = f"{datetime.now().strftime('%Y%m%d%H%M%S')}_{secrets.token_hex(4)}_{fname}"
    target = LEAVE_UPLOAD_DIR / unique_name
    target.write_bytes(raw)
    return {"ok": True, "path": f"/uploads/leaves/{unique_name}"}


@leave_bp.route("", methods=["GET"])
@login_required
def list_leaves():
    role = g.current_user["role"]
    status_filter = (request.args.get("status") or "").strip()

    conn = get_db_connection()
    try:
        base_sql = """
            SELECT l.*, s.register_number, s.full_name AS student_name, s.department,
                   s.year_of_study, s.block_name, s.room_number, w.full_name AS warden_name
            FROM leave_requests l
            JOIN students s ON l.student_id = s.id
            LEFT JOIN wardens w ON l.warden_id = w.id
            WHERE 1=1
        """
        params = []
        if role == "student":
            base_sql += " AND l.student_id = ?"
            params.append(g.current_user["student"]["id"])
        elif role == "parent":
            base_sql += " AND l.student_id = ?"
            params.append(g.current_user["parent"]["student_id"])

        if status_filter:
            base_sql += " AND l.status = ?"
            params.append(status_filter)

        base_sql += " ORDER BY l.id DESC"
        rows = rows_to_list(conn.execute(base_sql, params).fetchall())
        return jsonify({"leaves": rows})
    finally:
        conn.close()


@leave_bp.route("", methods=["POST"])
@roles_required("student")
def apply_leave():
    student = g.current_user["student"]
    if request.content_type and "multipart/form-data" in request.content_type:
        form = request.form
        doc_res = _save_optional_document(request.files.get("document"))
    else:
        form = request.get_json(silent=True) or {}
        doc_res = {"ok": True, "path": None}

    if not doc_res["ok"]:
        return jsonify({"error": doc_res["error"]}), 400

    leave_type = (form.get("leave_type") or "").strip()
    reason = (form.get("reason") or "").strip()
    departure_dt = (form.get("departure_datetime") or "").strip()
    return_dt = (form.get("return_datetime") or "").strip()
    parent_contact = (form.get("parent_contact") or "").strip()
    destination = (form.get("destination") or "").strip()

    if not all([leave_type, reason, departure_dt, return_dt, parent_contact, destination]):
        return jsonify({"error": "All required leave fields must be filled."}), 400
    if len(reason) < 8:
        return jsonify({"error": "Please provide a clear reason (>= 8 characters)."}), 400
    if return_dt <= departure_dt:
        return jsonify({"error": "Expected return date/time must be after departure date/time."}), 400

    conn = get_db_connection()
    try:
        count = conn.execute("SELECT COUNT(*) FROM leave_requests").fetchone()[0] + 101
        leave_code = f"LV-{datetime.now().strftime('%Y')}-{count:03d}"
        cur = conn.execute(
            """
            INSERT INTO leave_requests (
                leave_code, student_id, leave_type, reason, departure_datetime, return_datetime,
                parent_contact, destination, document_path, parent_confirmation, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'Pending', 'Pending')
            """,
            (
                leave_code, student["id"], leave_type, reason, departure_dt, return_dt,
                parent_contact, destination, doc_res["path"],
            ),
        )
        leave_id = cur.lastrowid
        notify_student_and_parent(
            conn,
            student["id"],
            f"Leave Application Submitted ({leave_code})",
            f"{student['full_name']} applied for {leave_type} to {destination} ({departure_dt} to {return_dt}). Parent confirmation requested.",
            "Leave",
            "leave_requests",
            leave_id,
        )
        notify_wardens_for_hostel(
            conn,
            student.get("hostel_id"),
            f"New Leave Request: {leave_code}",
            f"{student['full_name']} ({student['register_number']}) requested {leave_type} to {destination}.",
            "Leave",
            "leave_requests",
            leave_id,
        )
        log_activity(conn, g.current_user, "LEAVE_SUBMITTED", "leave_requests", leave_code, f"{leave_type} -> {destination}")
        conn.commit()
        return jsonify({"message": f"Leave request {leave_code} submitted successfully.", "leave_code": leave_code, "id": leave_id}), 201
    finally:
        conn.close()


@leave_bp.route("/<int:leave_id>/parent-confirm", methods=["POST"])
@roles_required("parent")
def parent_confirm_leave(leave_id: int):
    """Allow linked parent to confirm or decline their ward's leave request."""
    parent = g.current_user["parent"]
    data = request.get_json(silent=True) or {}
    decision = (data.get("decision") or "").strip()
    remarks = (data.get("remarks") or "").strip()

    if decision not in ("Confirmed", "Declined"):
        return jsonify({"error": "Decision must be 'Confirmed' or 'Declined'."}), 400

    conn = get_db_connection()
    try:
        leave = row_to_dict(conn.execute("SELECT * FROM leave_requests WHERE id = ?", (leave_id,)).fetchone())
        if not leave:
            return jsonify({"error": "Leave request not found."}), 404
        if leave["student_id"] != parent["student_id"]:
            return jsonify({"error": "Forbidden: You can only confirm leave requests for your linked student."}), 403
        if leave["status"] in ("Rejected", "Completed"):
            return jsonify({"error": f"Cannot update parent confirmation for a {leave['status']} request."}), 400

        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        conn.execute(
            """
            UPDATE leave_requests
            SET parent_confirmation = ?, parent_confirmed_at = ?, parent_remarks = ?
            WHERE id = ?
            """,
            (decision, now_str, remarks or f"{decision} by {parent['full_name']}", leave_id),
        )
        student = row_to_dict(conn.execute("SELECT * FROM students WHERE id = ?", (leave["student_id"],)).fetchone())
        if student:
            notify_wardens_for_hostel(
                conn,
                student.get("hostel_id"),
                f"Parent {decision} Leave {leave['leave_code']}",
                f"Parent {parent['full_name']} {decision.lower()} leave request {leave['leave_code']} for {student['full_name']}.",
                "Leave",
                "leave_requests",
                leave_id,
            )
            notify_student_and_parent(
                conn,
                student["id"],
                f"Parent Confirmation: {leave['leave_code']} {decision}",
                f"Parent confirmation recorded as '{decision}'.",
                "Leave",
                "leave_requests",
                leave_id,
            )
        log_activity(conn, g.current_user, "PARENT_LEAVE_CONFIRMATION", "leave_requests", leave["leave_code"], decision)
        conn.commit()
        return jsonify({"message": f"Leave {leave['leave_code']} marked as parent {decision}."})
    finally:
        conn.close()


@leave_bp.route("/<int:leave_id>/review", methods=["POST"])
@roles_required("warden", "admin")
def warden_review_leave(leave_id: int):
    """Institutional approval/rejection/completion workflow by Warden or Admin."""
    data = request.get_json(silent=True) or {}
    new_status = (data.get("status") or "").strip()
    remarks = (data.get("remarks") or "").strip()

    if new_status not in ("Approved", "Rejected", "Completed"):
        return jsonify({"error": "Status must be Approved, Rejected, or Completed."}), 400

    conn = get_db_connection()
    try:
        leave = row_to_dict(conn.execute("SELECT * FROM leave_requests WHERE id = ?", (leave_id,)).fetchone())
        if not leave:
            return jsonify({"error": "Leave request not found."}), 404

        if new_status == "Approved" and leave["parent_confirmation"] == "Declined":
            return jsonify({"error": "Cannot approve leave declined by parent without override documentation."}), 400

        warden = g.current_user.get("warden")
        warden_id = warden["id"] if warden else None
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        conn.execute(
            """
            UPDATE leave_requests
            SET status = ?, warden_id = COALESCE(?, warden_id), warden_remarks = ?, reviewed_at = ?
            WHERE id = ?
            """,
            (new_status, warden_id, remarks or f"{new_status} by Hostel Office", now_str, leave_id),
        )
        if new_status == "Approved":
            conn.execute("UPDATE students SET status = 'On Leave' WHERE id = ?", (leave["student_id"],))
        elif new_status == "Completed":
            conn.execute("UPDATE students SET status = 'Active' WHERE id = ?", (leave["student_id"],))

        notify_student_and_parent(
            conn,
            leave["student_id"],
            f"Leave {leave['leave_code']} {new_status}",
            f"Leave request {leave['leave_code']} ({leave['leave_type']}) has been {new_status}. Remarks: {remarks or 'N/A'}",
            "Leave",
            "leave_requests",
            leave_id,
        )
        log_activity(conn, g.current_user, "LEAVE_REVIEWED", "leave_requests", leave["leave_code"], f"Status -> {new_status}")
        conn.commit()
        return jsonify({"message": f"Leave {leave['leave_code']} updated to {new_status}."})
    finally:
        conn.close()
