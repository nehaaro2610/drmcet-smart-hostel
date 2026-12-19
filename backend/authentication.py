"""
Dr.MCET Smart Hostel Attendance & Management System
Authentication, RBAC, CSRF Protection & Audit Logging (backend/authentication.py)
"""

from __future__ import annotations

import os
import secrets
from datetime import datetime
from functools import wraps
from typing import Any, Dict, Optional

from flask import Blueprint, g, jsonify, request, session
from werkzeug.security import check_password_hash, generate_password_hash

from database import get_db_connection, row_to_dict

auth_bp = Blueprint("auth", __name__, url_prefix="/api/auth")

# Store temporary demo reset tokens in-memory for local development reset workflow
_RESET_TOKENS: Dict[str, Dict[str, Any]] = {}


def ensure_csrf_token() -> str:
    token = session.get("csrf_token")
    if not token:
        token = secrets.token_hex(32)
        session["csrf_token"] = token
    return token


def log_activity(
    conn,
    user: Optional[Dict[str, Any]],
    action: str,
    target_type: Optional[str] = None,
    target_id: Optional[str] = None,
    details: str = "",
    status: str = "SUCCESS",
    username_override: Optional[str] = None,
    role_override: Optional[str] = None,
) -> None:
    uid = user["id"] if user else None
    uname = username_override or (user["username"] if user else "anonymous")
    role = role_override or (user["role"] if user else "guest")
    ip_addr = request.headers.get("X-Forwarded-For", request.remote_addr or "127.0.0.1")[:45]
    ua = (request.headers.get("User-Agent") or "")[:250]
    conn.execute(
        """
        INSERT INTO activity_logs (user_id, username, role, action, target_type, target_id, details, ip_address, user_agent, status)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (uid, uname, role, action, target_type, target_id, details, ip_addr, ua, status),
    )


def load_user_profile(conn, user_row: Dict[str, Any]) -> Dict[str, Any]:
    """Attach role-specific entity profile without exposing sensitive password hashes."""
    profile: Dict[str, Any] = {
        "id": user_row["id"],
        "username": user_row["username"],
        "email": user_row["email"],
        "phone": user_row["phone"],
        "role": user_row["role"],
        "last_login": user_row["last_login"],
    }
    role = user_row["role"]
    if role == "student":
        st = row_to_dict(
            conn.execute(
                """
                SELECT s.*, h.name AS hostel_name, h.code AS hostel_code, h.latitude AS hostel_lat,
                       h.longitude AS hostel_lng, h.geofence_radius_m
                FROM students s
                LEFT JOIN hostels h ON s.hostel_id = h.id
                WHERE s.user_id = ?
                """,
                (user_row["id"],),
            ).fetchone()
        )
        profile["student"] = st
    elif role == "parent":
        pr = row_to_dict(
            conn.execute(
                """
                SELECT p.*, s.register_number, s.full_name AS student_name, s.department,
                       s.year_of_study, s.block_name, s.room_number, s.status AS student_status,
                       s.photo_path AS student_photo, h.name AS hostel_name
                FROM parents p
                JOIN students s ON p.student_id = s.id
                LEFT JOIN hostels h ON s.hostel_id = h.id
                WHERE p.user_id = ?
                """,
                (user_row["id"],),
            ).fetchone()
        )
        profile["parent"] = pr
    elif role == "warden":
        wr = row_to_dict(
            conn.execute(
                """
                SELECT w.*, h.name AS hostel_name, h.code AS hostel_code
                FROM wardens w
                LEFT JOIN hostels h ON w.assigned_hostel_id = h.id
                WHERE w.user_id = ?
                """,
                (user_row["id"],),
            ).fetchone()
        )
        profile["warden"] = wr
    elif role == "admin":
        ad = row_to_dict(conn.execute("SELECT * FROM admins WHERE user_id = ?", (user_row["id"],)).fetchone())
        profile["admin"] = ad
    return profile


def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        uid = session.get("user_id")
        role = session.get("role")
        if not uid or not role:
            return jsonify({"error": "Authentication required. Please log in."}), 401
        conn = get_db_connection()
        try:
            user = row_to_dict(conn.execute("SELECT * FROM users WHERE id = ? AND is_active = 1", (uid,)).fetchone())
            if not user or user["role"] != role:
                session.clear()
                return jsonify({"error": "Session expired or account disabled."}), 401
            g.current_user = load_user_profile(conn, user)
        finally:
            conn.close()
        return fn(*args, **kwargs)

    return wrapper


def roles_required(*allowed_roles: str):
    def decorator(fn):
        @wraps(fn)
        @login_required
        def wrapper(*args, **kwargs):
            if g.current_user["role"] not in allowed_roles:
                conn = get_db_connection()
                try:
                    log_activity(
                        conn,
                        g.current_user,
                        "UNAUTHORIZED_ACCESS_ATTEMPT",
                        "endpoint",
                        request.path,
                        f"Role '{g.current_user['role']}' attempted to access {request.path}",
                        status="DENIED",
                    )
                    conn.commit()
                finally:
                    conn.close()
                return jsonify({"error": "Forbidden: You do not have permission for this resource."}), 403
            return fn(*args, **kwargs)

        return wrapper

    return decorator


@auth_bp.route("/csrf", methods=["GET"])
def get_csrf():
    return jsonify({"csrf_token": ensure_csrf_token()})


@auth_bp.route("/session", methods=["GET"])
def get_session():
    csrf = ensure_csrf_token()
    uid = session.get("user_id")
    if not uid:
        return jsonify({"authenticated": False, "csrf_token": csrf})
    conn = get_db_connection()
    try:
        user = row_to_dict(conn.execute("SELECT * FROM users WHERE id = ? AND is_active = 1", (uid,)).fetchone())
        if not user:
            session.clear()
            return jsonify({"authenticated": False, "csrf_token": csrf})
        profile = load_user_profile(conn, user)
        return jsonify({"authenticated": True, "user": profile, "csrf_token": csrf})
    finally:
        conn.close()


@auth_bp.route("/login", methods=["POST"])
def login():
    data = request.get_json(silent=True) or {}
    role = (data.get("role") or "").strip().lower()
    identifier = (data.get("identifier") or "").strip()
    password = data.get("password") or ""

    if role not in ("student", "parent", "warden", "admin"):
        return jsonify({"error": "Please select a valid login portal role."}), 400
    if not identifier or not password:
        return jsonify({"error": "Identifier and password are required."}), 400

    conn = get_db_connection()
    try:
        user = None
        if role == "student":
            user = row_to_dict(
                conn.execute(
                    """
                    SELECT u.* FROM users u
                    JOIN students s ON s.user_id = u.id
                    WHERE u.role = 'student' AND (LOWER(u.username) = LOWER(?) OR LOWER(s.register_number) = LOWER(?))
                    """,
                    (identifier, identifier),
                ).fetchone()
            )
        elif role == "parent":
            user = row_to_dict(
                conn.execute(
                    """
                    SELECT u.* FROM users u
                    JOIN parents p ON p.user_id = u.id
                    WHERE u.role = 'parent' AND (LOWER(u.username) = LOWER(?) OR p.mobile_number = ? OR LOWER(p.parent_code) = LOWER(?))
                    """,
                    (identifier, identifier, identifier),
                ).fetchone()
            )
        elif role == "warden":
            user = row_to_dict(
                conn.execute(
                    """
                    SELECT u.* FROM users u
                    JOIN wardens w ON w.user_id = u.id
                    WHERE u.role = 'warden' AND (LOWER(u.username) = LOWER(?) OR LOWER(w.warden_code) = LOWER(?))
                    """,
                    (identifier, identifier),
                ).fetchone()
            )
        elif role == "admin":
            user = row_to_dict(
                conn.execute(
                    """
                    SELECT u.* FROM users u
                    LEFT JOIN admins a ON a.user_id = u.id
                    WHERE u.role = 'admin' AND (LOWER(u.username) = LOWER(?) OR LOWER(a.admin_code) = LOWER(?))
                    """,
                    (identifier, identifier),
                ).fetchone()
            )

        if not user or not user["is_active"] or not check_password_hash(user["password_hash"], password):
            log_activity(
                conn,
                None,
                "LOGIN_FAILED",
                "auth",
                role,
                f"Failed {role} login attempt for identifier '{identifier}'",
                status="FAILURE",
                username_override=identifier[:60],
                role_override=role,
            )
            conn.commit()
            return jsonify({"error": "Invalid credentials or unauthorized portal for this account."}), 401

        # Regenerate session state safely on login
        csrf_token = secrets.token_hex(32)
        session.clear()
        session["user_id"] = user["id"]
        session["role"] = user["role"]
        session["csrf_token"] = csrf_token
        session.permanent = True

        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        conn.execute("UPDATE users SET last_login = ? WHERE id = ?", (now_str, user["id"]))
        profile = load_user_profile(conn, {**user, "last_login": now_str})
        log_activity(conn, profile, "LOGIN_SUCCESS", "auth", role, f"Authenticated via {role} portal")
        conn.commit()

        return jsonify({
            "message": "Login successful",
            "user": profile,
            "csrf_token": csrf_token,
            "redirect": f"/{role}.html",
        })
    finally:
        conn.close()


@auth_bp.route("/logout", methods=["POST"])
def logout():
    uid = session.get("user_id")
    role = session.get("role")
    if uid:
        conn = get_db_connection()
        try:
            u = row_to_dict(conn.execute("SELECT id, username, role FROM users WHERE id = ?", (uid,)).fetchone())
            if u:
                log_activity(conn, u, "LOGOUT", "auth", role or "unknown", "User logged out")
                conn.commit()
        finally:
            conn.close()
    session.clear()
    new_csrf = ensure_csrf_token()
    return jsonify({"message": "Logged out safely.", "csrf_token": new_csrf})


@auth_bp.route("/forgot-password/request", methods=["POST"])
def request_password_reset():
    """Initiate a safe password reset flow (demo OTP returned only in dev/demo mode)."""
    data = request.get_json(silent=True) or {}
    role = (data.get("role") or "").strip().lower()
    identifier = (data.get("identifier") or "").strip()

    if role not in ("student", "parent", "warden") or not identifier:
        return jsonify({"error": "Valid role (student/parent/warden) and ID are required."}), 400

    conn = get_db_connection()
    try:
        user = row_to_dict(
            conn.execute(
                "SELECT id, username, email, phone, role FROM users WHERE role = ? AND (LOWER(username) = LOWER(?) OR phone = ?)",
                (role, identifier, identifier),
            ).fetchone()
        )
        if not user:
            return jsonify({"error": "No matching account found for the specified role and ID."}), 404

        otp = f"{secrets.randbelow(900000) + 100000}"
        _RESET_TOKENS[f"{role}:{user['username'].lower()}"] = {
            "user_id": user["id"],
            "otp": otp,
            "expires_at": datetime.now().timestamp() + 600,
        }
        log_activity(conn, user, "PASSWORD_RESET_REQUESTED", "users", str(user["id"]), "Generated verification OTP")
        conn.commit()

        resp: Dict[str, Any] = {
            "message": "Verification OTP generated. Enter the OTP and your new password to reset.",
            "masked_contact": (user["email"] or user["phone"] or "registered contact"),
        }
        if os.environ.get("FLASK_ENV", "development") != "production":
            resp["demo_otp"] = otp
            resp["demo_note"] = "Shown only in local development mode."
        return jsonify(resp)
    finally:
        conn.close()


@auth_bp.route("/forgot-password/confirm", methods=["POST"])
def confirm_password_reset():
    data = request.get_json(silent=True) or {}
    role = (data.get("role") or "").strip().lower()
    identifier = (data.get("identifier") or "").strip()
    otp = (data.get("otp") or "").strip()
    new_password = data.get("new_password") or ""

    if len(new_password) < 8:
        return jsonify({"error": "New password must be at least 8 characters long."}), 400

    conn = get_db_connection()
    try:
        user = row_to_dict(
            conn.execute(
                "SELECT id, username, role FROM users WHERE role = ? AND (LOWER(username) = LOWER(?) OR phone = ?)",
                (role, identifier, identifier),
            ).fetchone()
        )
        if not user:
            return jsonify({"error": "Account not found."}), 404

        key = f"{role}:{user['username'].lower()}"
        entry = _RESET_TOKENS.get(key)
        if not entry or entry["otp"] != otp or datetime.now().timestamp() > entry["expires_at"]:
            return jsonify({"error": "Invalid or expired verification OTP."}), 400

        pw_hash = generate_password_hash(new_password, method="pbkdf2:sha256", salt_length=16)
        conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (pw_hash, user["id"]))
        log_activity(conn, user, "PASSWORD_RESET_COMPLETED", "users", str(user["id"]), "Password updated via OTP")
        conn.commit()
        _RESET_TOKENS.pop(key, None)
        return jsonify({"message": "Password updated successfully. You may now log in."})
    finally:
        conn.close()


@auth_bp.route("/change-password", methods=["POST"])
@login_required
def change_password():
    data = request.get_json(silent=True) or {}
    current_pw = data.get("current_password") or ""
    new_pw = data.get("new_password") or ""
    if len(new_pw) < 8:
        return jsonify({"error": "New password must be at least 8 characters."}), 400

    conn = get_db_connection()
    try:
        user = row_to_dict(conn.execute("SELECT * FROM users WHERE id = ?", (g.current_user["id"],)).fetchone())
        if not user or not check_password_hash(user["password_hash"], current_pw):
            return jsonify({"error": "Current password is incorrect."}), 400
        pw_hash = generate_password_hash(new_pw, method="pbkdf2:sha256", salt_length=16)
        conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (pw_hash, user["id"]))
        log_activity(conn, g.current_user, "PASSWORD_CHANGED", "users", str(user["id"]), "Self-service password update")
        conn.commit()
        return jsonify({"message": "Password changed successfully."})
    finally:
        conn.close()
