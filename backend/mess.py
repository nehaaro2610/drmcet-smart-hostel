"""
Dr.MCET Smart Hostel Attendance & Management System
Weekly Mess Menu Module (backend/mess.py)
"""

from __future__ import annotations

from datetime import datetime
from flask import Blueprint, g, jsonify, request

from authentication import log_activity, login_required, roles_required
from database import get_db_connection, row_to_dict, rows_to_list

mess_bp = Blueprint("mess", __name__, url_prefix="/api/mess")

DAY_ORDER = {
    "Monday": 1,
    "Tuesday": 2,
    "Wednesday": 3,
    "Thursday": 4,
    "Friday": 5,
    "Saturday": 6,
    "Sunday": 7,
}
MEAL_TYPES = ("Breakfast", "Lunch", "Evening Snacks", "Dinner")


@mess_bp.route("/menu", methods=["GET"])
def get_weekly_menu():
    """Public/authenticated endpoint to inspect today's menu, upcoming meal, and weekly schedule."""
    conn = get_db_connection()
    try:
        rows = rows_to_list(
            conn.execute(
                """
                SELECT id, day_of_week, day_order, meal_type, meal_time, items, is_special, updated_at
                FROM mess_menu
                ORDER BY day_order ASC,
                         CASE meal_type
                           WHEN 'Breakfast' THEN 1
                           WHEN 'Lunch' THEN 2
                           WHEN 'Evening Snacks' THEN 3
                           WHEN 'Dinner' THEN 4
                           ELSE 5
                         END ASC
                """
            ).fetchall()
        )
        now = datetime.now()
        today_name = now.strftime("%A")
        todays_meals = [r for r in rows if r["day_of_week"] == today_name]

        hour = now.hour + now.minute / 60.0
        if hour < 9.0:
            upcoming_type = "Breakfast"
        elif hour < 14.0:
            upcoming_type = "Lunch"
        elif hour < 18.0:
            upcoming_type = "Evening Snacks"
        elif hour < 21.5:
            upcoming_type = "Dinner"
        else:
            upcoming_type = "Breakfast (Tomorrow)"

        upcoming_meal = next((m for m in todays_meals if m["meal_type"] == upcoming_type), None)
        if not upcoming_meal and todays_meals:
            upcoming_meal = todays_meals[0]

        return jsonify({
            "today": today_name,
            "todays_meals": todays_meals,
            "upcoming_meal": upcoming_meal,
            "weekly_menu": rows,
            "mess_info": {
                "diet_type": "Pure Vegetarian",
                "billing_system": "Dividing System (Monthly Shared Expense)",
                "dining_halls": "Separate Dining Halls for Men's & Women's Hostels",
            },
        })
    finally:
        conn.close()


@mess_bp.route("/menu", methods=["POST"])
@roles_required("warden", "admin")
def add_or_upsert_menu_item():
    data = request.get_json(silent=True) or {}
    day_of_week = (data.get("day_of_week") or "").strip()
    meal_type = (data.get("meal_type") or "").strip()
    meal_time = (data.get("meal_time") or "").strip()
    items = (data.get("items") or "").strip()
    is_special = 1 if data.get("is_special") else 0

    if day_of_week not in DAY_ORDER:
        return jsonify({"error": "Invalid day_of_week"}), 400
    if meal_type not in MEAL_TYPES:
        return jsonify({"error": "Invalid meal_type"}), 400
    if not meal_time or not items:
        return jsonify({"error": "meal_time and items are required"}), 400

    conn = get_db_connection()
    try:
        existing = row_to_dict(
            conn.execute(
                "SELECT id FROM mess_menu WHERE day_of_week = ? AND meal_type = ?",
                (day_of_week, meal_type),
            ).fetchone()
        )
        if existing:
            conn.execute(
                """
                UPDATE mess_menu
                SET meal_time = ?, items = ?, is_special = ?, updated_by = ?, updated_at = datetime('now', 'localtime')
                WHERE id = ?
                """,
                (meal_time, items, is_special, g.current_user["id"], existing["id"]),
            )
            item_id = existing["id"]
            action = "MESS_MENU_UPDATED"
        else:
            cur = conn.execute(
                """
                INSERT INTO mess_menu (day_of_week, day_order, meal_type, meal_time, items, is_special, updated_by)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (day_of_week, DAY_ORDER[day_of_week], meal_type, meal_time, items, is_special, g.current_user["id"]),
            )
            item_id = cur.lastrowid
            action = "MESS_MENU_ADDED"

        log_activity(conn, g.current_user, action, "mess_menu", str(item_id), f"{day_of_week} {meal_type}")
        conn.commit()
        return jsonify({"message": f"{day_of_week} {meal_type} menu saved.", "id": item_id}), 201
    finally:
        conn.close()


@mess_bp.route("/menu/<int:menu_id>", methods=["PUT"])
@roles_required("warden", "admin")
def update_menu_item(menu_id: int):
    data = request.get_json(silent=True) or {}
    meal_time = (data.get("meal_time") or "").strip()
    items = (data.get("items") or "").strip()
    is_special = 1 if data.get("is_special") else 0
    if not meal_time or not items:
        return jsonify({"error": "meal_time and items are required"}), 400

    conn = get_db_connection()
    try:
        cur = conn.execute(
            """
            UPDATE mess_menu
            SET meal_time = ?, items = ?, is_special = ?, updated_by = ?, updated_at = datetime('now', 'localtime')
            WHERE id = ?
            """,
            (meal_time, items, is_special, g.current_user["id"], menu_id),
        )
        if cur.rowcount == 0:
            return jsonify({"error": "Menu item not found"}), 404
        log_activity(conn, g.current_user, "MESS_MENU_UPDATED", "mess_menu", str(menu_id), f"Updated menu #{menu_id}")
        conn.commit()
        return jsonify({"message": "Mess menu updated successfully."})
    finally:
        conn.close()


@mess_bp.route("/menu/<int:menu_id>", methods=["DELETE"])
@roles_required("warden", "admin")
def delete_menu_item(menu_id: int):
    conn = get_db_connection()
    try:
        cur = conn.execute("DELETE FROM mess_menu WHERE id = ?", (menu_id,))
        if cur.rowcount == 0:
            return jsonify({"error": "Menu item not found"}), 404
        log_activity(conn, g.current_user, "MESS_MENU_DELETED", "mess_menu", str(menu_id), f"Deleted menu #{menu_id}")
        conn.commit()
        return jsonify({"message": "Mess menu entry deleted."})
    finally:
        conn.close()
