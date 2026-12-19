"""
Dr.MCET Smart Hostel Attendance & Management System
Main Flask Application & Admin/Portal Routes (backend/app.py)
"""

from __future__ import annotations

import csv
import io
import os
import secrets
from datetime import datetime
from pathlib import Path
from typing import Any, Dict

from flask import Flask, Response, g, jsonify, request, send_from_directory, session
from werkzeug.security import generate_password_hash
from werkzeug.utils import secure_filename

from attendance import attendance_bp, compute_batch_via_c
from authentication import auth_bp, ensure_csrf_token, log_activity, login_required, roles_required
from complaints import complaints_bp
from database import BASE_DIR, DATABASE_DIR, get_db_connection, init_db, row_to_dict, rows_to_list
from face_auth import face_bp
from leave import leave_bp
from mess import mess_bp
from notifications import notifications_bp

FRONTEND_DIR = BASE_DIR / "frontend"
UPLOADS_DIR = BASE_DIR / "uploads"


def _load_or_create_secret_key() -> str:
    env_key = os.environ.get("SECRET_KEY")
    if env_key:
        return env_key
    DATABASE_DIR.mkdir(parents=True, exist_ok=True)
    key_file = DATABASE_DIR / ".flask_secret"
    if key_file.exists():
        return key_file.read_text(encoding="utf-8").strip()
    new_key = secrets.token_hex(32)
    key_file.write_text(new_key, encoding="utf-8")
    return new_key


def create_app() -> Flask:
    app = Flask(__name__, static_folder=None)
    app.config["SECRET_KEY"] = _load_or_create_secret_key()
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["SESSION_COOKIE_SECURE"] = os.environ.get("SESSION_COOKIE_SECURE", "0") == "1"
    app.config["MAX_CONTENT_LENGTH"] = 6 * 1024 * 1024  # 6 MB max request size

    init_db()

    # Register modular blueprints
    app.register_blueprint(auth_bp)
    app.register_blueprint(attendance_bp)
    app.register_blueprint(face_bp)
    app.register_blueprint(leave_bp)
    app.register_blueprint(complaints_bp)
    app.register_blueprint(mess_bp)
    app.register_blueprint(notifications_bp)

    # CSRF Protection Middleware for state-changing API requests
    CSRF_EXEMPT = {"/api/auth/login", "/api/auth/forgot-password/request", "/api/auth/forgot-password/confirm"}

    @app.before_request
    def verify_csrf():
        if request.path.startswith("/api/") and request.method in ("POST", "PUT", "PATCH", "DELETE"):
            if request.path in CSRF_EXEMPT:
                return None
            sess_token = session.get("csrf_token")
            req_token = request.headers.get("X-CSRF-Token")
            if not sess_token or not req_token or not secrets.compare_digest(sess_token, req_token):
                return jsonify({"error": "Invalid or missing CSRF token. Refresh the page and retry."}), 403
        return None

    # Security response headers
    @app.after_request
    def add_security_headers(resp: Response) -> Response:
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "SAMEORIGIN"
        resp.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        return resp

    # ---------------- PUBLIC OVERVIEW & STATS ----------------
    @app.route("/api/health", methods=["GET"])
    def health():
        return jsonify({"status": "ok", "system": "Dr.MCET Smart Hostel Management System"})

    @app.route("/api/public/stats", methods=["GET"])
    def public_stats():
        conn = get_db_connection()
        try:
            students_cnt = conn.execute("SELECT COUNT(*) FROM students").fetchone()[0]
            hostels_cnt = conn.execute("SELECT COUNT(*) FROM hostels").fetchone()[0]
            rooms_cnt = conn.execute("SELECT COUNT(*) FROM rooms").fetchone()[0]
            att_cnt = conn.execute("SELECT COUNT(*) FROM attendance").fetchone()[0]
            return jsonify({
                "total_students": students_cnt,
                "total_hostels": hostels_cnt,
                "total_rooms": rooms_cnt,
                "attendance_records": att_cnt,
            })
        finally:
            conn.close()

    # ---------------- STUDENT PROFILE ----------------
    @app.route("/api/student/profile", methods=["GET", "PUT"])
    @roles_required("student")
    def student_profile():
        student = g.current_user["student"]
        if request.method == "GET":
            return jsonify({"student": student, "user": g.current_user})

        data = request.get_json(silent=True) or {}
        phone = (data.get("phone") or "").strip()
        email = (data.get("email") or "").strip()
        address = (data.get("address") or "").strip()
        guardian_phone = (data.get("guardian_phone") or "").strip()

        if phone and len(phone) < 10:
            return jsonify({"error": "Invalid mobile number."}), 400

        conn = get_db_connection()
        try:
            conn.execute(
                """
                UPDATE students
                SET phone = COALESCE(NULLIF(?, ''), phone),
                    email = COALESCE(NULLIF(?, ''), email),
                    address = COALESCE(NULLIF(?, ''), address),
                    guardian_phone = COALESCE(NULLIF(?, ''), guardian_phone)
                WHERE id = ?
                """,
                (phone, email, address, guardian_phone, student["id"]),
            )
            if phone or email:
                conn.execute(
                    "UPDATE users SET phone = COALESCE(NULLIF(?, ''), phone), email = COALESCE(NULLIF(?, ''), email) WHERE id = ?",
                    (phone, email, g.current_user["id"]),
                )
            log_activity(conn, g.current_user, "STUDENT_PROFILE_UPDATED", "students", str(student["id"]), "Updated contact details")
            conn.commit()
            return jsonify({"message": "Profile updated successfully."})
        finally:
            conn.close()

    @app.route("/api/student/photo", methods=["POST"])
    @roles_required("student")
    def upload_student_photo():
        student = g.current_user["student"]
        file_obj = request.files.get("photo")
        if not file_obj or not file_obj.filename:
            return jsonify({"error": "Please select an image file."}), 400
        fname = secure_filename(file_obj.filename)
        ext = fname.rsplit(".", 1)[-1].lower() if "." in fname else ""
        if ext not in ("png", "jpg", "jpeg"):
            return jsonify({"error": "Only PNG, JPG, JPEG files are permitted."}), 400
        raw = file_obj.read()
        if len(raw) > 3 * 1024 * 1024:
            return jsonify({"error": "Image size must be under 3 MB."}), 400

        dest_dir = UPLOADS_DIR / "profiles"
        dest_dir.mkdir(parents=True, exist_ok=True)
        unique_name = f"{student['register_number']}_{secrets.token_hex(4)}.{ext}"
        (dest_dir / unique_name).write_bytes(raw)
        rel_path = f"/uploads/profiles/{unique_name}"

        conn = get_db_connection()
        try:
            conn.execute("UPDATE students SET photo_path = ? WHERE id = ?", (rel_path, student["id"]))
            log_activity(conn, g.current_user, "PROFILE_PHOTO_UPDATED", "students", str(student["id"]), rel_path)
            conn.commit()
            return jsonify({"message": "Profile photograph updated.", "photo_path": rel_path})
        finally:
            conn.close()

    # ---------------- PARENT DASHBOARD ----------------
    @app.route("/api/parent/overview", methods=["GET"])
    @roles_required("parent")
    def parent_overview():
        parent = g.current_user["parent"]
        sid = parent["student_id"]
        conn = get_db_connection()
        try:
            student = row_to_dict(
                conn.execute(
                    """
                    SELECT s.*, h.name AS hostel_name, h.address AS hostel_address,
                           h.contact_phone AS hostel_phone, h.latitude AS hostel_lat, h.longitude AS hostel_lng
                    FROM students s
                    LEFT JOIN hostels h ON s.hostel_id = h.id
                    WHERE s.id = ?
                    """,
                    (sid,),
                ).fetchone()
            )
            leaves = rows_to_list(
                conn.execute("SELECT * FROM leave_requests WHERE student_id = ? ORDER BY id DESC", (sid,)).fetchall()
            )
            complaints = rows_to_list(
                conn.execute("SELECT * FROM complaints WHERE student_id = ? ORDER BY id DESC", (sid,)).fetchall()
            )
            return jsonify({
                "parent": parent,
                "linked_student": student,
                "leaves": leaves,
                "complaints": complaints,
            })
        finally:
            conn.close()

    # ---------------- ADMIN DASHBOARD & CRUD ----------------
    @app.route("/api/admin/overview", methods=["GET"])
    @roles_required("admin")
    def admin_overview():
        conn = get_db_connection()
        try:
            hostels = rows_to_list(conn.execute("SELECT * FROM hostels ORDER BY id ASC").fetchall())
            rooms = rows_to_list(
                conn.execute(
                    """
                    SELECT r.*, h.name AS hostel_name, h.code AS hostel_code
                    FROM rooms r JOIN hostels h ON r.hostel_id = h.id
                    ORDER BY h.id ASC, r.block_name ASC, r.room_number ASC
                    """
                ).fetchall()
            )
            students = rows_to_list(
                conn.execute(
                    """
                    SELECT s.*, u.username, u.is_active, h.name AS hostel_name
                    FROM students s
                    JOIN users u ON s.user_id = u.id
                    LEFT JOIN hostels h ON s.hostel_id = h.id
                    ORDER BY s.id DESC
                    """
                ).fetchall()
            )
            parents = rows_to_list(
                conn.execute(
                    """
                    SELECT p.*, u.username, u.is_active, s.register_number, s.full_name AS student_name
                    FROM parents p
                    JOIN users u ON p.user_id = u.id
                    JOIN students s ON p.student_id = s.id
                    ORDER BY p.id DESC
                    """
                ).fetchall()
            )
            wardens = rows_to_list(
                conn.execute(
                    """
                    SELECT w.*, u.username, u.is_active, h.name AS hostel_name
                    FROM wardens w
                    JOIN users u ON w.user_id = u.id
                    LEFT JOIN hostels h ON w.assigned_hostel_id = h.id
                    ORDER BY w.id DESC
                    """
                ).fetchall()
            )
            sessions = rows_to_list(conn.execute("SELECT * FROM attendance_sessions ORDER BY id ASC").fetchall())
            logs = rows_to_list(conn.execute("SELECT * FROM activity_logs ORDER BY id DESC LIMIT 80").fetchall())

            all_att = rows_to_list(
                conn.execute(
                    """
                    SELECT a.student_id, s.register_number, a.attendance_date, a.session, a.status
                    FROM attendance a JOIN students s ON a.student_id = s.id
                    """
                ).fetchall()
            )
            c_analytics = compute_batch_via_c(all_att)

            pending_leaves = conn.execute("SELECT COUNT(*) FROM leave_requests WHERE status = 'Pending'").fetchone()[0]
            open_complaints = conn.execute("SELECT COUNT(*) FROM complaints WHERE status != 'Resolved'").fetchone()[0]

            return jsonify({
                "kpis": {
                    "students": len(students),
                    "parents": len(parents),
                    "wardens": len(wardens),
                    "hostels": len(hostels),
                    "rooms": len(rooms),
                    "pending_leaves": pending_leaves,
                    "open_complaints": open_complaints,
                    "avg_attendance_pct": c_analytics["hostel_totals"].get("average_effective_percentage", 0),
                },
                "hostels": hostels,
                "rooms": rooms,
                "students": students,
                "parents": parents,
                "wardens": wardens,
                "sessions": sessions,
                "logs": logs,
                "c_analytics": c_analytics,
            })
        finally:
            conn.close()

    @app.route("/api/admin/students", methods=["POST"])
    @roles_required("admin")
    def admin_create_student():
        data = request.get_json(silent=True) or {}
        reg_no = (data.get("register_number") or "").strip().upper()
        full_name = (data.get("full_name") or "").strip()
        department = (data.get("department") or "").strip()
        year_of_study = (data.get("year_of_study") or "I Year").strip()
        phone = (data.get("phone") or "").strip()
        email = (data.get("email") or "").strip()
        password = data.get("password") or ""
        room_id = data.get("room_id")
        guardian_name = (data.get("guardian_name") or "").strip()
        guardian_phone = (data.get("guardian_phone") or "").strip()

        if not reg_no or not full_name or not department or len(password) < 8:
            return jsonify({"error": "Register number, name, department, and password (>=8 chars) are required."}), 400

        conn = get_db_connection()
        try:
            dup = conn.execute("SELECT id FROM users WHERE LOWER(username) = LOWER(?)", (reg_no,)).fetchone()
            if dup:
                return jsonify({"error": f"Account for {reg_no} already exists."}), 409

            hostel_id, block_name, room_number = None, None, None
            if room_id:
                rm = row_to_dict(conn.execute("SELECT * FROM rooms WHERE id = ?", (room_id,)).fetchone())
                if not rm:
                    return jsonify({"error": "Selected room does not exist."}), 404
                if rm["occupied_count"] >= rm["capacity"]:
                    return jsonify({"error": f"Room {rm['room_number']} is already at full capacity."}), 400
                hostel_id = rm["hostel_id"]
                block_name = rm["block_name"]
                room_number = rm["room_number"]

            pw_hash = generate_password_hash(password, method="pbkdf2:sha256", salt_length=16)
            u_cur = conn.execute(
                "INSERT INTO users (username, email, phone, password_hash, role) VALUES (?, ?, ?, ?, 'student')",
                (reg_no, email or None, phone or None, pw_hash),
            )
            s_cur = conn.execute(
                """
                INSERT INTO students (
                    user_id, register_number, full_name, department, year_of_study,
                    hostel_id, room_id, block_name, room_number, phone, email,
                    guardian_name, guardian_phone, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Active')
                """,
                (
                    u_cur.lastrowid, reg_no, full_name, department, year_of_study,
                    hostel_id, room_id or None, block_name, room_number, phone, email,
                    guardian_name, guardian_phone,
                ),
            )
            if room_id:
                conn.execute(
                    """
                    UPDATE rooms
                    SET occupied_count = occupied_count + 1,
                        status = CASE WHEN occupied_count + 1 >= capacity THEN 'Full' ELSE 'Available' END
                    WHERE id = ?
                    """,
                    (room_id,),
                )
            log_activity(conn, g.current_user, "ADMIN_CREATE_STUDENT", "students", reg_no, f"Created student {full_name}")
            conn.commit()
            return jsonify({"message": f"Student {reg_no} created successfully.", "id": s_cur.lastrowid}), 201
        finally:
            conn.close()

    @app.route("/api/admin/students/<int:student_id>", methods=["PUT", "DELETE"])
    @roles_required("admin")
    def admin_modify_student(student_id: int):
        conn = get_db_connection()
        try:
            st = row_to_dict(conn.execute("SELECT * FROM students WHERE id = ?", (student_id,)).fetchone())
            if not st:
                return jsonify({"error": "Student not found."}), 404

            if request.method == "DELETE":
                if st["room_id"]:
                    conn.execute(
                        """
                        UPDATE rooms
                        SET occupied_count = MAX(0, occupied_count - 1), status = 'Available'
                        WHERE id = ?
                        """,
                        (st["room_id"],),
                    )
                conn.execute("DELETE FROM users WHERE id = ?", (st["user_id"],))
                log_activity(conn, g.current_user, "ADMIN_DELETE_STUDENT", "students", st["register_number"], f"Removed student {st['full_name']}")
                conn.commit()
                return jsonify({"message": f"Student {st['register_number']} deleted."})

            data = request.get_json(silent=True) or {}
            full_name = (data.get("full_name") or st["full_name"]).strip()
            department = (data.get("department") or st["department"]).strip()
            year_of_study = (data.get("year_of_study") or st["year_of_study"]).strip()
            status = (data.get("status") or st["status"]).strip()
            new_room_id = data.get("room_id", st["room_id"])

            hostel_id, block_name, room_number = st["hostel_id"], st["block_name"], st["room_number"]
            if new_room_id != st["room_id"]:
                if st["room_id"]:
                    conn.execute(
                        "UPDATE rooms SET occupied_count = MAX(0, occupied_count - 1), status = 'Available' WHERE id = ?",
                        (st["room_id"],),
                    )
                if new_room_id:
                    rm = row_to_dict(conn.execute("SELECT * FROM rooms WHERE id = ?", (new_room_id,)).fetchone())
                    if not rm:
                        return jsonify({"error": "Target room not found."}), 404
                    if rm["occupied_count"] >= rm["capacity"]:
                        return jsonify({"error": f"Room {rm['room_number']} is full."}), 400
                    hostel_id, block_name, room_number = rm["hostel_id"], rm["block_name"], rm["room_number"]
                    conn.execute(
                        """
                        UPDATE rooms
                        SET occupied_count = occupied_count + 1,
                            status = CASE WHEN occupied_count + 1 >= capacity THEN 'Full' ELSE 'Available' END
                        WHERE id = ?
                        """,
                        (new_room_id,),
                    )
                else:
                    hostel_id, block_name, room_number = None, None, None

            conn.execute(
                """
                UPDATE students
                SET full_name = ?, department = ?, year_of_study = ?, status = ?,
                    hostel_id = ?, room_id = ?, block_name = ?, room_number = ?
                WHERE id = ?
                """,
                (full_name, department, year_of_study, status, hostel_id, new_room_id, block_name, room_number, student_id),
            )
            log_activity(conn, g.current_user, "ADMIN_UPDATE_STUDENT", "students", st["register_number"], f"Updated room/status")
            conn.commit()
            return jsonify({"message": f"Student {st['register_number']} updated."})
        finally:
            conn.close()

    @app.route("/api/admin/wardens", methods=["POST"])
    @roles_required("admin")
    def admin_create_warden():
        data = request.get_json(silent=True) or {}
        code = (data.get("warden_code") or "").strip().upper()
        full_name = (data.get("full_name") or "").strip()
        designation = (data.get("designation") or "Hostel Warden").strip()
        hostel_id = data.get("assigned_hostel_id")
        block = (data.get("assigned_block") or "").strip()
        phone = (data.get("phone") or "").strip()
        email = (data.get("email") or "").strip()
        password = data.get("password") or ""

        if not code or not full_name or len(password) < 8:
            return jsonify({"error": "Warden code, full name, and password (>=8 chars) are required."}), 400

        conn = get_db_connection()
        try:
            if conn.execute("SELECT id FROM users WHERE LOWER(username) = LOWER(?)", (code,)).fetchone():
                return jsonify({"error": f"Warden ID {code} already exists."}), 409
            pw_hash = generate_password_hash(password, method="pbkdf2:sha256", salt_length=16)
            u_cur = conn.execute(
                "INSERT INTO users (username, email, phone, password_hash, role) VALUES (?, ?, ?, ?, 'warden')",
                (code, email or None, phone or None, pw_hash),
            )
            w_cur = conn.execute(
                """
                INSERT INTO wardens (user_id, warden_code, full_name, designation, assigned_hostel_id, assigned_block, phone, email)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (u_cur.lastrowid, code, full_name, designation, hostel_id or None, block, phone, email),
            )
            log_activity(conn, g.current_user, "ADMIN_CREATE_WARDEN", "wardens", code, full_name)
            conn.commit()
            return jsonify({"message": f"Warden {code} created.", "id": w_cur.lastrowid}), 201
        finally:
            conn.close()

    @app.route("/api/admin/wardens/<int:warden_id>", methods=["DELETE"])
    @roles_required("admin")
    def admin_delete_warden(warden_id: int):
        conn = get_db_connection()
        try:
            wr = row_to_dict(conn.execute("SELECT * FROM wardens WHERE id = ?", (warden_id,)).fetchone())
            if not wr:
                return jsonify({"error": "Warden not found."}), 404
            conn.execute("DELETE FROM users WHERE id = ?", (wr["user_id"],))
            log_activity(conn, g.current_user, "ADMIN_DELETE_WARDEN", "wardens", wr["warden_code"], wr["full_name"])
            conn.commit()
            return jsonify({"message": f"Warden {wr['warden_code']} removed."})
        finally:
            conn.close()

    @app.route("/api/admin/parents", methods=["POST"])
    @roles_required("admin")
    def admin_create_parent():
        data = request.get_json(silent=True) or {}
        code = (data.get("parent_code") or "").strip().upper()
        full_name = (data.get("full_name") or "").strip()
        mobile = (data.get("mobile_number") or "").strip()
        student_id = data.get("student_id")
        relationship = (data.get("relationship") or "Parent").strip()
        email = (data.get("email") or "").strip()
        password = data.get("password") or ""

        if not code or not full_name or not mobile or not student_id or len(password) < 8:
            return jsonify({"error": "Parent code, name, mobile, linked student, and password (>=8 chars) are required."}), 400

        conn = get_db_connection()
        try:
            if conn.execute("SELECT id FROM users WHERE LOWER(username) = LOWER(?)", (code,)).fetchone():
                return jsonify({"error": f"Parent {code} already exists."}), 409
            pw_hash = generate_password_hash(password, method="pbkdf2:sha256", salt_length=16)
            u_cur = conn.execute(
                "INSERT INTO users (username, email, phone, password_hash, role) VALUES (?, ?, ?, ?, 'parent')",
                (code, email or None, mobile, pw_hash),
            )
            p_cur = conn.execute(
                """
                INSERT INTO parents (user_id, parent_code, full_name, relationship, mobile_number, email, student_id)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (u_cur.lastrowid, code, full_name, relationship, mobile, email, student_id),
            )
            log_activity(conn, g.current_user, "ADMIN_CREATE_PARENT", "parents", code, f"Linked to student #{student_id}")
            conn.commit()
            return jsonify({"message": f"Parent account {code} created.", "id": p_cur.lastrowid}), 201
        finally:
            conn.close()

    @app.route("/api/admin/hostels", methods=["POST"])
    @roles_required("admin")
    def admin_create_hostel():
        data = request.get_json(silent=True) or {}
        code = (data.get("code") or "").strip().upper()
        name = (data.get("name") or "").strip()
        htype = (data.get("hostel_type") or "Boys").strip()
        blocks = (data.get("blocks_summary") or "").strip()
        address = (data.get("address") or "Udumalai Road, Mackkinaickenpatti, Pollachi - 642003").strip()
        if not code or not name:
            return jsonify({"error": "Hostel code and name are required."}), 400
        conn = get_db_connection()
        try:
            cur = conn.execute(
                """
                INSERT INTO hostels (code, name, hostel_type, blocks_summary, address, latitude, longitude, geofence_radius_m)
                VALUES (?, ?, ?, ?, ?, 10.6547, 77.0458, 450)
                """,
                (code, name, htype, blocks, address),
            )
            log_activity(conn, g.current_user, "ADMIN_CREATE_HOSTEL", "hostels", code, name)
            conn.commit()
            return jsonify({"message": f"Hostel block {name} added.", "id": cur.lastrowid}), 201
        finally:
            conn.close()

    @app.route("/api/admin/rooms", methods=["POST"])
    @roles_required("admin")
    def admin_create_room():
        data = request.get_json(silent=True) or {}
        hostel_id = data.get("hostel_id")
        block_name = (data.get("block_name") or "").strip()
        room_number = (data.get("room_number") or "").strip().upper()
        room_type = (data.get("room_type") or "4-Sharing").strip()
        capacity = int(data.get("capacity") or 4)
        floor_num = int(data.get("floor_number") or 1)
        if not hostel_id or not block_name or not room_number:
            return jsonify({"error": "Hostel, block name, and room number are required."}), 400
        conn = get_db_connection()
        try:
            cur = conn.execute(
                """
                INSERT INTO rooms (hostel_id, block_name, floor_number, room_number, room_type, capacity, occupied_count, status)
                VALUES (?, ?, ?, ?, ?, ?, 0, 'Available')
                """,
                (hostel_id, block_name, floor_num, room_number, room_type, capacity),
            )
            log_activity(conn, g.current_user, "ADMIN_CREATE_ROOM", "rooms", room_number, f"{block_name} ({room_type})")
            conn.commit()
            return jsonify({"message": f"Room {room_number} created.", "id": cur.lastrowid}), 201
        finally:
            conn.close()

    @app.route("/api/admin/sessions", methods=["PUT"])
    @roles_required("admin")
    def admin_update_sessions():
        data = request.get_json(silent=True) or {}
        session_code = (data.get("session_code") or "").strip().upper()
        start_time = (data.get("start_time") or "").strip()
        end_time = (data.get("end_time") or "").strip()
        late_after = (data.get("late_after_time") or "").strip()
        is_active = 1 if data.get("is_active", True) else 0

        if session_code not in ("MORNING", "EVENING") or not start_time or not end_time or not late_after:
            return jsonify({"error": "Valid session_code and HH:MM times are required."}), 400

        conn = get_db_connection()
        try:
            conn.execute(
                """
                UPDATE attendance_sessions
                SET start_time = ?, end_time = ?, late_after_time = ?, is_active = ?, updated_at = datetime('now', 'localtime')
                WHERE session_code = ?
                """,
                (start_time, end_time, late_after, is_active, session_code),
            )
            log_activity(conn, g.current_user, "ADMIN_UPDATE_SESSION", "attendance_sessions", session_code, f"{start_time}-{end_time} (late {late_after})")
            conn.commit()
            return jsonify({"message": f"{session_code} session configuration updated."})
        finally:
            conn.close()

    @app.route("/api/admin/logs/export", methods=["GET"])
    @roles_required("admin")
    def export_logs_csv():
        conn = get_db_connection()
        try:
            rows = rows_to_list(conn.execute("SELECT * FROM activity_logs ORDER BY id DESC LIMIT 500").fetchall())
            out = io.StringIO()
            w = csv.writer(out)
            w.writerow(["ID", "Timestamp", "Username", "Role", "Action", "Target", "Details", "IP", "Status"])
            for r in rows:
                w.writerow([r["id"], r["created_at"], r["username"], r["role"], r["action"], f"{r['target_type']}:{r['target_id']}", r["details"], r["ip_address"], r["status"]])
            return Response(
                out.getvalue(),
                mimetype="text/csv",
                headers={"Content-Disposition": "attachment; filename=drmcet_hostel_audit_logs.csv"},
            )
        finally:
            conn.close()

    # ---------------- STATIC FRONTEND & SAFE UPLOADS ----------------
    @app.route("/")
    def index():
        return send_from_directory(str(FRONTEND_DIR), "index.html")

    @app.route("/<path:filename>")
    def serve_frontend(filename: str):
        if filename.startswith("api/") or filename.startswith("backend/"):
            return jsonify({"error": "Not found"}), 404
        target = FRONTEND_DIR / filename
        if target.exists() and target.is_file():
            return send_from_directory(str(FRONTEND_DIR), filename)
        return jsonify({"error": "Page not found"}), 404

    @app.route("/uploads/<path:subpath>")
    @login_required
    def serve_upload(subpath: str):
        role = g.current_user["role"]
        norm_path = f"/uploads/{subpath.replace(chr(92), '/')}"
        if role in ("student", "parent") and norm_path.startswith("/uploads/leaves/"):
            sid = g.current_user["student"]["id"] if role == "student" else g.current_user["parent"]["student_id"]
            conn = get_db_connection()
            try:
                owned = conn.execute(
                    "SELECT id FROM leave_requests WHERE student_id = ? AND document_path = ?",
                    (sid, norm_path),
                ).fetchone()
            finally:
                conn.close()
            if not owned:
                return jsonify({"error": "Forbidden"}), 403
        return send_from_directory(str(UPLOADS_DIR), subpath)

    return app


app = create_app()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    debug_mode = os.environ.get("FLASK_DEBUG", "0") == "1"
    app.run(host="127.0.0.1", port=port, debug=debug_mode)
