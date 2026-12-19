"""
Dr.MCET Smart Hostel Attendance & Management System
Notification & Announcement Module (backend/notifications.py)

Provides in-app notifications with an extensible dispatch architecture
prepared for future SMTP Email / SMS gateway integration.
"""

from __future__ import annotations

from typing import Optional
from flask import Blueprint, g, jsonify, request

from authentication import login_required, log_activity, roles_required
from database import get_db_connection, rows_to_list

notifications_bp = Blueprint("notifications", __name__, url_prefix="/api/notifications")


def create_notification(
    conn,
    user_id: int,
    role_target: str,
    title: str,
    message: str,
    category: str,
    related_entity_type: Optional[str] = None,
    related_entity_id: Optional[int] = None,
    channel: str = "in_app",
) -> int:
    """Insert an in-app notification (and optionally queue email/SMS dispatch)."""
    cur = conn.execute(
        """
        INSERT INTO notifications (
            user_id, role_target, title, message, category, channel,
            is_read, related_entity_type, related_entity_id
        ) VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?)
        """,
        (user_id, role_target, title, message, category, channel, related_entity_type, related_entity_id),
    )
    return cur.lastrowid


def notify_student_and_parent(
    conn,
    student_id: int,
    title: str,
    message: str,
    category: str,
    related_entity_type: Optional[str] = None,
    related_entity_id: Optional[int] = None,
) -> None:
    """Send an in-app notification to a student and any linked parent account."""
    st = conn.execute("SELECT user_id FROM students WHERE id = ?", (student_id,)).fetchone()
    if st:
        create_notification(
            conn, st["user_id"], "student", title, message, category, related_entity_type, related_entity_id
        )
    parents = conn.execute("SELECT user_id FROM parents WHERE student_id = ?", (student_id,)).fetchall()
    for p in parents:
        create_notification(
            conn, p["user_id"], "parent", title, message, category, related_entity_type, related_entity_id
        )


def notify_wardens_for_hostel(
    conn,
    hostel_id: Optional[int],
    title: str,
    message: str,
    category: str,
    related_entity_type: Optional[str] = None,
    related_entity_id: Optional[int] = None,
) -> None:
    """Notify wardens assigned to a hostel (or all wardens if hostel_id is None)."""
    if hostel_id:
        rows = conn.execute(
            "SELECT user_id FROM wardens WHERE assigned_hostel_id = ? OR assigned_hostel_id IS NULL",
            (hostel_id,),
        ).fetchall()
    else:
        rows = conn.execute("SELECT user_id FROM wardens").fetchall()
    for r in rows:
        create_notification(
            conn, r["user_id"], "warden", title, message, category, related_entity_type, related_entity_id
        )


@notifications_bp.route("", methods=["GET"])
@login_required
def list_notifications():
    """Return notifications for the logged-in user plus active role-targeted announcements."""
    conn = get_db_connection()
    try:
        items = rows_to_list(
            conn.execute(
                """
                SELECT id, title, message, category, channel, is_read, related_entity_type, related_entity_id, created_at
                FROM notifications
                WHERE user_id = ?
                ORDER BY id DESC
                LIMIT 60
                """,
                (g.current_user["id"],),
            ).fetchall()
        )
        unread_count = conn.execute(
            "SELECT COUNT(*) FROM notifications WHERE user_id = ? AND is_read = 0",
            (g.current_user["id"],),
        ).fetchone()[0]

        announcements = rows_to_list(
            conn.execute(
                """
                SELECT a.id, a.title, a.body, a.priority, a.target_role, a.created_at,
                       u.username AS posted_by
                FROM announcements a
                LEFT JOIN users u ON a.created_by_user_id = u.id
                WHERE a.is_active = 1 AND (a.target_role = 'all' OR a.target_role = ?)
                ORDER BY a.id DESC
                LIMIT 20
                """,
                (g.current_user["role"],),
            ).fetchall()
        )
        return jsonify({
            "notifications": items,
            "unread_count": unread_count,
            "announcements": announcements,
            "channels_supported": ["in_app", "email_queued (adapter ready)", "sms_queued (adapter ready)"],
        })
    finally:
        conn.close()


@notifications_bp.route("/<int:notif_id>/read", methods=["POST"])
@login_required
def mark_read(notif_id: int):
    conn = get_db_connection()
    try:
        cur = conn.execute(
            "UPDATE notifications SET is_read = 1 WHERE id = ? AND user_id = ?",
            (notif_id, g.current_user["id"]),
        )
        conn.commit()
        if cur.rowcount == 0:
            return jsonify({"error": "Notification not found"}), 404
        return jsonify({"message": "Notification marked as read"})
    finally:
        conn.close()


@notifications_bp.route("/read-all", methods=["POST"])
@login_required
def mark_all_read():
    conn = get_db_connection()
    try:
        conn.execute("UPDATE notifications SET is_read = 1 WHERE user_id = ?", (g.current_user["id"],))
        conn.commit()
        return jsonify({"message": "All notifications marked as read"})
    finally:
        conn.close()


@notifications_bp.route("/announcements", methods=["GET"])
def public_announcements():
    """Public landing-page announcements (non-sensitive institutional notices only)."""
    conn = get_db_connection()
    try:
        rows = rows_to_list(
            conn.execute(
                """
                SELECT id, title, body, priority, created_at
                FROM announcements
                WHERE is_active = 1 AND target_role = 'all'
                ORDER BY id DESC
                LIMIT 5
                """
            ).fetchall()
        )
        return jsonify({"announcements": rows})
    finally:
        conn.close()


@notifications_bp.route("/announcements", methods=["POST"])
@roles_required("warden", "admin")
def create_announcement():
    data = request.get_json(silent=True) or {}
    title = (data.get("title") or "").strip()
    body = (data.get("body") or "").strip()
    priority = data.get("priority") or "Normal"
    target_role = data.get("target_role") or "all"

    if not title or len(title) < 4 or not body or len(body) < 8:
        return jsonify({"error": "Title (>=4 chars) and message body (>=8 chars) are required."}), 400
    if priority not in ("Normal", "Important", "Urgent"):
        return jsonify({"error": "Invalid priority"}), 400
    if target_role not in ("all", "student", "parent", "warden"):
        return jsonify({"error": "Invalid target_role"}), 400

    conn = get_db_connection()
    try:
        cur = conn.execute(
            """
            INSERT INTO announcements (title, body, priority, target_role, created_by_user_id, is_active)
            VALUES (?, ?, ?, ?, ?, 1)
            """,
            (title, body, priority, target_role, g.current_user["id"]),
        )
        ann_id = cur.lastrowid

        # Broadcast in-app notification to targeted active users
        if target_role == "all":
            users = conn.execute("SELECT id, role FROM users WHERE is_active = 1 AND id != ?", (g.current_user["id"],)).fetchall()
        else:
            users = conn.execute("SELECT id, role FROM users WHERE is_active = 1 AND role = ?", (target_role,)).fetchall()

        for u in users:
            create_notification(
                conn, u["id"], u["role"], f"[{priority}] {title}", body, "Announcement", "announcements", ann_id
            )

        log_activity(conn, g.current_user, "CREATE_ANNOUNCEMENT", "announcements", str(ann_id), f"Broadcasted to {target_role}")
        conn.commit()
        return jsonify({"message": "Announcement published and notifications dispatched.", "id": ann_id}), 201
    finally:
        conn.close()
