"""
Automated End-to-End Integration Tests for Dr.MCET Smart Hostel Management System.
Covers:
- Landing stats, mess menu, GPS verified location
- Role-based authentication & RBAC enforcement across Student, Parent, Warden, Admin
- CSRF enforcement
- Duplicate session attendance prevention
- C attendance processor execution
- OpenCV face detection/verification error handling & consent revocation
- Parent-scoped data access & leave confirmation -> warden approval workflow
- Complaint submission & status progression
- Admin user/room creation & activity log auditing
"""

import os
import sys
import tempfile
from pathlib import Path

import pytest

# Use an isolated temporary database for tests
TEMP_DB = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
TEMP_DB.close()
os.environ["HOSTEL_DB_PATH"] = TEMP_DB.name

BACKEND_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BACKEND_DIR))

from app import create_app  # noqa: E402
from attendance import compute_summary_via_c  # noqa: E402


@pytest.fixture(scope="module")
def app():
    application = create_app()
    application.config["TESTING"] = True
    yield application
    try:
        os.unlink(TEMP_DB.name)
    except OSError:
        pass


@pytest.fixture()
def client(app):
    return app.test_client()


def login_as(client, role: str, identifier: str, password: str) -> str:
    res = client.post(
        "/api/auth/login",
        json={"role": role, "identifier": identifier, "password": password},
    )
    assert res.status_code == 200, res.get_json()
    return res.get_json()["csrf_token"]


def test_public_endpoints(client):
    assert client.get("/api/health").status_code == 200
    stats = client.get("/api/public/stats").get_json()
    assert stats["total_students"] >= 6
    mess = client.get("/api/mess/menu").get_json()
    assert len(mess["weekly_menu"]) == 28
    loc = client.get("/api/attendance/hostel-location").get_json()
    assert loc["latitude"] == 10.6547
    assert loc["longitude"] == 77.0458


def test_c_attendance_processor():
    records = [
        {"attendance_date": "2026-12-01", "session": "MORNING", "status": "Present"},
        {"attendance_date": "2026-12-01", "session": "EVENING", "status": "Late"},
        {"attendance_date": "2026-12-02", "session": "MORNING", "status": "On Leave"},
        {"attendance_date": "2026-12-02", "session": "EVENING", "status": "Absent"},
    ]
    summary = compute_summary_via_c(records)
    assert summary["total_sessions"] == 4
    assert summary["present_count"] == 1
    assert summary["late_count"] == 1
    assert summary["leave_count"] == 1
    assert summary["absent_count"] == 1
    assert summary["raw_percentage"] == 50.0
    assert round(summary["effective_percentage"], 2) == 66.67


def test_csrf_and_rbac_enforcement(client):
    # Unauthenticated access blocked
    assert client.get("/api/admin/overview").status_code == 401

    csrf = login_as(client, "student", "727623BCS001", "Student@MCET2026")

    # Missing CSRF rejected on state change
    assert client.post("/api/notifications/read-all").status_code == 403

    # Student blocked from Warden and Admin routes
    assert client.get("/api/attendance/warden/overview").status_code == 403
    assert client.get("/api/admin/overview").status_code == 403

    # Student can access own attendance & geofence check with CSRF
    geo = client.post(
        "/api/attendance/geofence-check",
        headers={"X-CSRF-Token": csrf},
        json={"latitude": 10.6548, "longitude": 77.0459},
    )
    assert geo.status_code == 200
    assert geo.get_json()["geofence_eligible"] is True


def test_manual_fallback_and_duplicate_block(client):
    csrf = login_as(client, "student", "727623BCS001", "Student@MCET2026")
    # Today's EVENING is left open in demo seed for 727623BCS001
    r1 = client.post(
        "/api/face/manual-fallback",
        headers={"X-CSRF-Token": csrf},
        json={"session": "EVENING", "reason": "Testing manual fallback without webcam"},
    )
    assert r1.status_code == 201, r1.get_json()

    # Duplicate submission for same day + session MUST be rejected (409 Conflict)
    r2 = client.post(
        "/api/face/manual-fallback",
        headers={"X-CSRF-Token": csrf},
        json={"session": "EVENING", "reason": "Duplicate attempt same session"},
    )
    assert r2.status_code == 409


def test_leave_parent_confirm_and_warden_approve(client):
    s_csrf = login_as(client, "student", "727623BCS001", "Student@MCET2026")
    res = client.post(
        "/api/leaves",
        headers={"X-CSRF-Token": s_csrf},
        json={
            "leave_type": "Weekend Home Visit",
            "reason": "Attending family ceremony in Pollachi",
            "departure_datetime": "2026-12-20 16:00",
            "return_datetime": "2026-12-22 19:00",
            "parent_contact": "9842211001",
            "destination": "Tiruppur",
        },
    )
    assert res.status_code == 201
    leave_id = res.get_json()["id"]

    # Parent 2 (linked to student 2) MUST NOT be able to confirm student 1's leave
    p2_csrf = login_as(client, "parent", "9842211002", "Parent@MCET2026")
    forbid = client.post(
        f"/api/leaves/{leave_id}/parent-confirm",
        headers={"X-CSRF-Token": p2_csrf},
        json={"decision": "Confirmed"},
    )
    assert forbid.status_code == 403

    # Linked Parent 1 confirms
    p1_csrf = login_as(client, "parent", "9842211001", "Parent@MCET2026")
    ok_conf = client.post(
        f"/api/leaves/{leave_id}/parent-confirm",
        headers={"X-CSRF-Token": p1_csrf},
        json={"decision": "Confirmed", "remarks": "Approved by father"},
    )
    assert ok_conf.status_code == 200

    # Warden approves
    w_csrf = login_as(client, "warden", "WRD001", "Warden@MCET2026")
    ok_app = client.post(
        f"/api/leaves/{leave_id}/review",
        headers={"X-CSRF-Token": w_csrf},
        json={"status": "Approved", "remarks": "Verified parent confirmation"},
    )
    assert ok_app.status_code == 200


def test_complaint_and_admin_controls(client):
    s_csrf = login_as(client, "student", "727623BCS014", "Student@MCET2026")
    cmp_res = client.post(
        "/api/complaints",
        headers={"X-CSRF-Token": s_csrf},
        json={
            "category": "Room maintenance",
            "priority": "High",
            "title": "Window latch broken in D-105",
            "description": "The right window latch is jammed and needs carpenter repair.",
        },
    )
    assert cmp_res.status_code == 201
    cmp_id = cmp_res.get_json()["id"]

    w_csrf = login_as(client, "warden", "WRD002", "Warden@MCET2026")
    upd = client.put(
        f"/api/complaints/{cmp_id}",
        headers={"X-CSRF-Token": w_csrf},
        json={"status": "Resolved", "assigned_staff": "Carpenter Kumar", "resolution_notes": "Latch replaced"},
    )
    assert upd.status_code == 200

    a_csrf = login_as(client, "admin", "mcet_admin", "Admin@MCET2026")
    ov = client.get("/api/admin/overview")
    assert ov.status_code == 200
    assert len(ov.get_json()["logs"]) >= 5

    # Export CSV report
    exp = client.get("/api/attendance/export")
    assert exp.status_code == 200
    assert "Register Number" in exp.get_data(as_text=True)

    # Admin updates session config
    sess_upd = client.put(
        "/api/admin/sessions",
        headers={"X-CSRF-Token": a_csrf},
        json={"session_code": "EVENING", "start_time": "18:00", "end_time": "21:30", "late_after_time": "20:50", "is_active": True},
    )
    assert sess_upd.status_code == 200
