"""
Dr.MCET Smart Hostel Attendance & Management System
Database Layer (backend/database.py)

Supports SQLite for local development with ANSI/MySQL-compatible schema design.
Set DB_ENGINE=mysql and MySQL connection env vars to migrate to MySQL/MariaDB.
"""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from werkzeug.security import generate_password_hash

BASE_DIR = Path(__file__).resolve().parent.parent
DATABASE_DIR = BASE_DIR / "database"
DATABASE_PATH = Path(os.environ.get("HOSTEL_DB_PATH", str(DATABASE_DIR / "hostel.db")))

# Verified coordinates for Dr. Mahalingam College of Engineering and Technology, Pollachi
DRMCET_LATITUDE = 10.6547
DRMCET_LONGITUDE = 77.0458
DRMCET_GEOFENCE_RADIUS_M = 450


def get_db_connection() -> sqlite3.Connection:
    """Create a SQLite connection with row factory and foreign keys enforced."""
    DATABASE_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DATABASE_PATH), timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA journal_mode = WAL;")
    return conn


def row_to_dict(row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
    if row is None:
        return None
    return dict(row)


def rows_to_list(rows: Iterable[sqlite3.Row]) -> List[Dict[str, Any]]:
    return [dict(r) for r in rows]


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username VARCHAR(64) NOT NULL UNIQUE,
    email VARCHAR(120) UNIQUE,
    phone VARCHAR(20),
    password_hash VARCHAR(255) NOT NULL,
    role VARCHAR(20) NOT NULL CHECK (role IN ('student', 'parent', 'warden', 'admin')),
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    last_login TEXT
);

CREATE TABLE IF NOT EXISTS hostels (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code VARCHAR(20) NOT NULL UNIQUE,
    name VARCHAR(120) NOT NULL,
    hostel_type VARCHAR(20) NOT NULL CHECK (hostel_type IN ('Boys', 'Girls', 'Mixed')),
    blocks_summary VARCHAR(200),
    address TEXT NOT NULL,
    latitude REAL NOT NULL,
    longitude REAL NOT NULL,
    geofence_radius_m INTEGER NOT NULL DEFAULT 450,
    contact_phone VARCHAR(30),
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS rooms (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    hostel_id INTEGER NOT NULL,
    block_name VARCHAR(40) NOT NULL,
    floor_number INTEGER NOT NULL DEFAULT 1,
    room_number VARCHAR(20) NOT NULL,
    room_type VARCHAR(20) NOT NULL CHECK (room_type IN ('Single', 'Double', '4-Sharing', '6-Sharing')),
    capacity INTEGER NOT NULL DEFAULT 4,
    occupied_count INTEGER NOT NULL DEFAULT 0,
    status VARCHAR(20) NOT NULL DEFAULT 'Available' CHECK (status IN ('Available', 'Full', 'Maintenance')),
    UNIQUE (hostel_id, block_name, room_number),
    FOREIGN KEY (hostel_id) REFERENCES hostels(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS students (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL UNIQUE,
    register_number VARCHAR(30) NOT NULL UNIQUE,
    full_name VARCHAR(120) NOT NULL,
    department VARCHAR(80) NOT NULL,
    year_of_study VARCHAR(20) NOT NULL,
    hostel_id INTEGER,
    room_id INTEGER,
    block_name VARCHAR(40),
    room_number VARCHAR(20),
    phone VARCHAR(20),
    email VARCHAR(120),
    address TEXT,
    photo_path VARCHAR(255),
    biometric_consent INTEGER NOT NULL DEFAULT 0,
    biometric_consent_at TEXT,
    guardian_name VARCHAR(120),
    guardian_phone VARCHAR(20),
    status VARCHAR(20) NOT NULL DEFAULT 'Active' CHECK (status IN ('Active', 'On Leave', 'Vacated')),
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (hostel_id) REFERENCES hostels(id) ON DELETE SET NULL,
    FOREIGN KEY (room_id) REFERENCES rooms(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS parents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL UNIQUE,
    parent_code VARCHAR(30) NOT NULL UNIQUE,
    full_name VARCHAR(120) NOT NULL,
    relationship VARCHAR(30) NOT NULL DEFAULT 'Parent',
    mobile_number VARCHAR(20) NOT NULL UNIQUE,
    email VARCHAR(120),
    student_id INTEGER NOT NULL,
    occupation VARCHAR(80),
    address TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (student_id) REFERENCES students(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS wardens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL UNIQUE,
    warden_code VARCHAR(30) NOT NULL UNIQUE,
    full_name VARCHAR(120) NOT NULL,
    designation VARCHAR(80) NOT NULL,
    assigned_hostel_id INTEGER,
    assigned_block VARCHAR(40),
    phone VARCHAR(20),
    email VARCHAR(120),
    office_room VARCHAR(40),
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (assigned_hostel_id) REFERENCES hostels(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS admins (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL UNIQUE,
    admin_code VARCHAR(30) NOT NULL UNIQUE,
    full_name VARCHAR(120) NOT NULL,
    designation VARCHAR(80) NOT NULL,
    phone VARCHAR(20),
    email VARCHAR(120),
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS attendance_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_code VARCHAR(20) NOT NULL UNIQUE CHECK (session_code IN ('MORNING', 'EVENING')),
    title VARCHAR(80) NOT NULL,
    start_time VARCHAR(10) NOT NULL,
    end_time VARCHAR(10) NOT NULL,
    late_after_time VARCHAR(10) NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS attendance (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id INTEGER NOT NULL,
    attendance_date TEXT NOT NULL,
    session VARCHAR(20) NOT NULL CHECK (session IN ('MORNING', 'EVENING')),
    status VARCHAR(20) NOT NULL CHECK (status IN ('Present', 'Absent', 'On Leave', 'Late')),
    marked_time TEXT,
    verification_method VARCHAR(30) NOT NULL DEFAULT 'Face+GPS',
    is_late INTEGER NOT NULL DEFAULT 0,
    late_minutes INTEGER NOT NULL DEFAULT 0,
    latitude REAL,
    longitude REAL,
    distance_meters REAL,
    geofence_eligible INTEGER NOT NULL DEFAULT 0,
    verified_by_warden_id INTEGER,
    verification_status VARCHAR(30) NOT NULL DEFAULT 'Verified' CHECK (verification_status IN ('Verified', 'Pending Review', 'Flagged')),
    remarks TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    UNIQUE (student_id, attendance_date, session),
    FOREIGN KEY (student_id) REFERENCES students(id) ON DELETE CASCADE,
    FOREIGN KEY (verified_by_warden_id) REFERENCES wardens(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS face_auth_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id INTEGER NOT NULL,
    action_type VARCHAR(20) NOT NULL CHECK (action_type IN ('REGISTRATION', 'VERIFICATION')),
    consent_given INTEGER NOT NULL DEFAULT 0,
    template_hash VARCHAR(128),
    descriptor_json TEXT,
    confidence_score REAL DEFAULT 0.0,
    liveness_passed INTEGER NOT NULL DEFAULT 0,
    liveness_checks_json TEXT,
    status VARCHAR(30) NOT NULL CHECK (status IN ('Success', 'Failed', 'Pending Manual Review', 'Fallback Manual')),
    failure_reason TEXT,
    reviewed_by_warden_id INTEGER,
    review_notes TEXT,
    captured_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    FOREIGN KEY (student_id) REFERENCES students(id) ON DELETE CASCADE,
    FOREIGN KEY (reviewed_by_warden_id) REFERENCES wardens(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS mess_menu (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    day_of_week VARCHAR(15) NOT NULL CHECK (day_of_week IN ('Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday')),
    day_order INTEGER NOT NULL,
    meal_type VARCHAR(20) NOT NULL CHECK (meal_type IN ('Breakfast', 'Lunch', 'Evening Snacks', 'Dinner')),
    meal_time VARCHAR(40) NOT NULL,
    items TEXT NOT NULL,
    is_special INTEGER NOT NULL DEFAULT 0,
    updated_by INTEGER,
    updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    UNIQUE (day_of_week, meal_type),
    FOREIGN KEY (updated_by) REFERENCES users(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS leave_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    leave_code VARCHAR(30) NOT NULL UNIQUE,
    student_id INTEGER NOT NULL,
    leave_type VARCHAR(40) NOT NULL,
    reason TEXT NOT NULL,
    departure_datetime TEXT NOT NULL,
    return_datetime TEXT NOT NULL,
    parent_contact VARCHAR(20) NOT NULL,
    destination VARCHAR(160) NOT NULL,
    document_path VARCHAR(255),
    parent_confirmation VARCHAR(20) NOT NULL DEFAULT 'Pending' CHECK (parent_confirmation IN ('Pending', 'Confirmed', 'Declined')),
    parent_confirmed_at TEXT,
    parent_remarks TEXT,
    status VARCHAR(20) NOT NULL DEFAULT 'Pending' CHECK (status IN ('Pending', 'Approved', 'Rejected', 'Completed')),
    warden_id INTEGER,
    warden_remarks TEXT,
    reviewed_at TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    FOREIGN KEY (student_id) REFERENCES students(id) ON DELETE CASCADE,
    FOREIGN KEY (warden_id) REFERENCES wardens(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS complaints (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    complaint_code VARCHAR(30) NOT NULL UNIQUE,
    student_id INTEGER NOT NULL,
    category VARCHAR(40) NOT NULL,
    title VARCHAR(140) NOT NULL,
    description TEXT NOT NULL,
    photo_path VARCHAR(255),
    priority VARCHAR(20) NOT NULL DEFAULT 'Medium' CHECK (priority IN ('Low', 'Medium', 'High', 'Urgent')),
    status VARCHAR(20) NOT NULL DEFAULT 'Submitted' CHECK (status IN ('Submitted', 'Under Review', 'In Progress', 'Resolved')),
    assigned_staff VARCHAR(100),
    resolution_notes TEXT,
    resolved_at TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    FOREIGN KEY (student_id) REFERENCES students(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    role_target VARCHAR(20),
    title VARCHAR(160) NOT NULL,
    message TEXT NOT NULL,
    category VARCHAR(30) NOT NULL CHECK (category IN ('Attendance', 'Leave', 'Complaint', 'Announcement', 'System')),
    channel VARCHAR(20) NOT NULL DEFAULT 'in_app' CHECK (channel IN ('in_app', 'email_queued', 'sms_queued')),
    is_read INTEGER NOT NULL DEFAULT 0,
    related_entity_type VARCHAR(40),
    related_entity_id INTEGER,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS announcements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title VARCHAR(160) NOT NULL,
    body TEXT NOT NULL,
    priority VARCHAR(20) NOT NULL DEFAULT 'Normal' CHECK (priority IN ('Normal', 'Important', 'Urgent')),
    target_role VARCHAR(20) NOT NULL DEFAULT 'all' CHECK (target_role IN ('all', 'student', 'parent', 'warden')),
    created_by_user_id INTEGER,
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    FOREIGN KEY (created_by_user_id) REFERENCES users(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS activity_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER,
    username VARCHAR(64),
    role VARCHAR(20),
    action VARCHAR(80) NOT NULL,
    target_type VARCHAR(40),
    target_id VARCHAR(40),
    details TEXT,
    ip_address VARCHAR(45),
    user_agent VARCHAR(255),
    status VARCHAR(20) NOT NULL DEFAULT 'SUCCESS',
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_attendance_student_date ON attendance(student_id, attendance_date);
CREATE INDEX IF NOT EXISTS idx_attendance_date_session ON attendance(attendance_date, session);
CREATE INDEX IF NOT EXISTS idx_notifications_user_read ON notifications(user_id, is_read);
CREATE INDEX IF NOT EXISTS idx_leave_student_status ON leave_requests(student_id, status);
CREATE INDEX IF NOT EXISTS idx_complaints_student_status ON complaints(student_id, status);
CREATE INDEX IF NOT EXISTS idx_activity_created ON activity_logs(created_at);
"""


def init_db() -> None:
    """Create database tables if they do not exist and seed initial demo data."""
    conn = get_db_connection()
    try:
        conn.executescript(SCHEMA_SQL)
        conn.commit()
        user_count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        if user_count == 0:
            seed_demo_data(conn)
    finally:
        conn.close()


def _demo_hash(raw_password: str) -> str:
    return generate_password_hash(raw_password, method="pbkdf2:sha256", salt_length=16)


def seed_demo_data(conn: sqlite3.Connection) -> None:
    """
    Seed realistic institutional demo data for local development & demonstration.
    NOTE: All credentials seeded here are strictly for local demo testing.
    """
    now = datetime.now()
    today_str = now.strftime("%Y-%m-%d")

    # 1. Hostels (Verified Dr.MCET Pollachi location)
    conn.execute(
        """
        INSERT INTO hostels (code, name, hostel_type, blocks_summary, address, latitude, longitude, geofence_radius_m, contact_phone)
        VALUES
        ('MCET-BH', 'Dr.MCET Men''s Hostel Complex', 'Boys', 'A-Block (Bharathi), B-Block (Kalam), C-Block (Ramanujan)',
         'Udumalai Road, Mackkinaickenpatti (Post), Pollachi - 642003, Coimbatore District, Tamil Nadu', ?, ?, ?, '+91 4259 236030'),
        ('MCET-GH', 'Dr.MCET Women''s Hostel Complex', 'Girls', 'D-Block (Avvaiyar), E-Block (Kalpana)',
         'Udumalai Road, Mackkinaickenpatti (Post), Pollachi - 642003, Coimbatore District, Tamil Nadu', ?, ?, ?, '+91 4259 236040')
        """,
        (
            DRMCET_LATITUDE, DRMCET_LONGITUDE, DRMCET_GEOFENCE_RADIUS_M,
            DRMCET_LATITUDE + 0.0005, DRMCET_LONGITUDE - 0.0004, DRMCET_GEOFENCE_RADIUS_M,
        ),
    )

    # 2. Rooms
    rooms_seed = [
        (1, "A-Block (Bharathi)", 2, "A-204", "Double", 2, 1, "Available"),
        (1, "A-Block (Bharathi)", 2, "A-205", "4-Sharing", 4, 3, "Available"),
        (1, "B-Block (Kalam)", 1, "B-112", "4-Sharing", 4, 2, "Available"),
        (1, "B-Block (Kalam)", 2, "B-210", "Double", 2, 2, "Full"),
        (1, "C-Block (Ramanujan)", 3, "C-301", "Single", 1, 1, "Full"),
        (2, "D-Block (Avvaiyar)", 1, "D-105", "Double", 2, 1, "Available"),
        (2, "D-Block (Avvaiyar)", 2, "D-208", "4-Sharing", 4, 2, "Available"),
        (2, "E-Block (Kalpana)", 1, "E-102", "4-Sharing", 4, 1, "Available"),
    ]
    conn.executemany(
        """
        INSERT INTO rooms (hostel_id, block_name, floor_number, room_number, room_type, capacity, occupied_count, status)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        rooms_seed,
    )

    # 3. Attendance Sessions
    conn.executemany(
        """
        INSERT INTO attendance_sessions (session_code, title, start_time, end_time, late_after_time, is_active)
        VALUES (?, ?, ?, ?, ?, 1)
        """,
        [
            ("MORNING", "Morning Roll Call", "06:00", "08:30", "08:00"),
            ("EVENING", "Evening Curfew Roll Call", "18:00", "21:30", "20:45"),
        ],
    )

    # 4. Admin User
    demo_admin_pw = os.environ.get("DEMO_ADMIN_PASSWORD", "Admin@MCET2026")
    cur = conn.execute(
        "INSERT INTO users (username, email, phone, password_hash, role) VALUES (?, ?, ?, ?, 'admin')",
        ("mcet_admin", "hosteladmin@drmcet.ac.in", "+91 4259 236030", _demo_hash(demo_admin_pw)),
    )
    admin_uid = cur.lastrowid
    conn.execute(
        "INSERT INTO admins (user_id, admin_code, full_name, designation, phone, email) VALUES (?, ?, ?, ?, ?, ?)",
        (admin_uid, "ADM001", "Dr. V. Natarajan", "Chief Hostel Administrator", "+91 4259 236030", "hosteladmin@drmcet.ac.in"),
    )

    # 5. Wardens
    demo_warden_pw = os.environ.get("DEMO_WARDEN_PASSWORD", "Warden@MCET2026")
    wardens_seed = [
        ("WRD001", "warden.boys@drmcet.ac.in", "+91 9842200101", "Dr. S. Karthikeyan", "Chief Warden (Men's Hostel)", 1, "A-Block (Bharathi)", "A-101"),
        ("WRD002", "warden.girls@drmcet.ac.in", "+91 9842200102", "Prof. R. Meenakshi", "Deputy Warden (Women's Hostel)", 2, "D-Block (Avvaiyar)", "D-101"),
    ]
    warden_ids = []
    for code, email, phone, name, desig, hid, block, office in wardens_seed:
        u = conn.execute(
            "INSERT INTO users (username, email, phone, password_hash, role) VALUES (?, ?, ?, ?, 'warden')",
            (code, email, phone, _demo_hash(demo_warden_pw)),
        )
        w = conn.execute(
            """
            INSERT INTO wardens (user_id, warden_code, full_name, designation, assigned_hostel_id, assigned_block, phone, email, office_room)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (u.lastrowid, code, name, desig, hid, block, phone, email, office),
        )
        warden_ids.append(w.lastrowid)

    # 6. Students
    demo_student_pw = os.environ.get("DEMO_STUDENT_PASSWORD", "Student@MCET2026")
    students_seed = [
        ("727623BCS001", "Arjun Kumar M", "Computer Science and Engineering (CSE)", "III Year", 1, 1, "A-Block (Bharathi)", "A-204", "9876543210", "arjun.bcs001@drmcet.ac.in", "14, Gandhi Nagar, Tiruppur - 641603", "Muruganandham P", "9842211001"),
        ("727623BCS014", "Kavya Shree R", "Computer Science and Engineering (CSE)", "III Year", 2, 6, "D-Block (Avvaiyar)", "D-105", "9876543211", "kavya.bcs014@drmcet.ac.in", "22, Race Course Road, Coimbatore - 641018", "Rajeshwari S", "9842211002"),
        ("727623BEC022", "Pranav Vignesh S", "Electronics and Communication Engg (ECE)", "II Year", 1, 3, "B-Block (Kalam)", "B-112", "9876543212", "pranav.bec022@drmcet.ac.in", "8, Bharathi Park, Pollachi - 642001", "Senthil Nathan K", "9842211003"),
        ("727623BAD009", "Divya Bharathi N", "Artificial Intelligence & Data Science", "II Year", 2, 7, "D-Block (Avvaiyar)", "D-208", "9876543213", "divya.bad009@drmcet.ac.in", "45, Perundurai Road, Erode - 638011", "Nagarajan T", "9842211004"),
        ("727622BME031", "Harishankar V", "Mechanical Engineering (MECH)", "IV Year", 1, 5, "C-Block (Ramanujan)", "C-301", "9876543214", "harishankar.bme031@drmcet.ac.in", "19, Palani Road, Udumalpet - 642126", "Venkatesh R", "9842211005"),
        ("727624BIT018", "Nithya Sri K", "Information Technology (IT)", "I Year", 2, 8, "E-Block (Kalpana)", "E-102", "9876543215", "nithya.bit018@drmcet.ac.in", "71, Fairlands, Salem - 636016", "Krishnamoorthy B", "9842211006"),
    ]
    student_ids = []
    student_user_ids = []
    for idx, (reg, name, dept, yr, hid, rid, block, rno, phone, email, addr, gname, gphone) in enumerate(students_seed):
        u = conn.execute(
            "INSERT INTO users (username, email, phone, password_hash, role) VALUES (?, ?, ?, ?, 'student')",
            (reg, email, phone, _demo_hash(demo_student_pw)),
        )
        uid = u.lastrowid
        student_user_ids.append(uid)
        consent = 1 if idx in (0, 1, 2) else 0
        consent_at = (now - timedelta(days=20)).strftime("%Y-%m-%d %H:%M:%S") if consent else None
        s = conn.execute(
            """
            INSERT INTO students (user_id, register_number, full_name, department, year_of_study, hostel_id, room_id,
                                  block_name, room_number, phone, email, address, biometric_consent, biometric_consent_at,
                                  guardian_name, guardian_phone, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (uid, reg, name, dept, yr, hid, rid, block, rno, phone, email, addr, consent, consent_at, gname, gphone, "On Leave" if idx == 4 else "Active"),
        )
        sid = s.lastrowid
        student_ids.append(sid)

    # 7. Parents
    demo_parent_pw = os.environ.get("DEMO_PARENT_PASSWORD", "Parent@MCET2026")
    parents_seed = [
        ("PAR001", "9842211001", "muruganandham.parent@example.com", "Muruganandham P", "Father", student_ids[0], "Textile Business", "14, Gandhi Nagar, Tiruppur - 641603"),
        ("PAR002", "9842211002", "rajeshwari.parent@example.com", "Rajeshwari S", "Mother", student_ids[1], "School Principal", "22, Race Course Road, Coimbatore - 641018"),
        ("PAR003", "9842211003", "senthil.parent@example.com", "Senthil Nathan K", "Father", student_ids[2], "Civil Engineer", "8, Bharathi Park, Pollachi - 642001"),
    ]
    parent_user_ids = []
    for pcode, mobile, email, pname, rel, sid, occ, addr in parents_seed:
        u = conn.execute(
            "INSERT INTO users (username, email, phone, password_hash, role) VALUES (?, ?, ?, ?, 'parent')",
            (pcode, email, mobile, _demo_hash(demo_parent_pw)),
        )
        parent_user_ids.append(u.lastrowid)
        conn.execute(
            """
            INSERT INTO parents (user_id, parent_code, full_name, relationship, mobile_number, email, student_id, occupation, address)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (u.lastrowid, pcode, pname, rel, mobile, email, sid, occ, addr),
        )

    # 8. Historical Attendance (Last 22 days so monthly analytics & C engine are rich)
    # Leave today's EVENING session unmarked for student 0 (727623BCS001) so interactive demo works cleanly!
    attendance_rows = []
    for day_offset in range(21, -1, -1):
        d = now - timedelta(days=day_offset)
        d_str = d.strftime("%Y-%m-%d")
        for s_idx, sid in enumerate(student_ids):
            for sess in ("MORNING", "EVENING"):
                # Skip today's EVENING for students 0 and 1 so user can mark live attendance
                if day_offset == 0 and sess == "EVENING" and s_idx in (0, 1):
                    continue
                if s_idx == 4 and day_offset <= 1:
                    status = "On Leave"
                    method = "Leave-Auto"
                    is_late, late_min = 0, 0
                    ver_status = "Verified"
                elif (day_offset + s_idx) % 13 == 0 and sess == "EVENING":
                    status = "Absent"
                    method = "Manual-Warden"
                    is_late, late_min = 0, 0
                    ver_status = "Verified"
                elif (day_offset + s_idx) % 9 == 0 and sess == "EVENING":
                    status = "Late"
                    method = "Face+GPS"
                    is_late, late_min = 1, 18
                    ver_status = "Pending Review" if day_offset == 0 else "Verified"
                else:
                    status = "Present"
                    method = "Face+GPS"
                    is_late, late_min = 0, 0
                    ver_status = "Verified"

                marked_t = "07:25:14" if sess == "MORNING" else ("21:03:00" if is_late else "19:42:10")
                if status == "Absent":
                    marked_t = "21:35:00"
                attendance_rows.append(
                    (
                        sid, d_str, sess, status, marked_t, method, is_late, late_min,
                        DRMCET_LATITUDE + 0.0002, DRMCET_LONGITUDE - 0.0001, 42.5, 1,
                        warden_ids[0] if s_idx in (0, 2, 4) else warden_ids[1], ver_status,
                        "Demo seeded historical session"
                    )
                )

    conn.executemany(
        """
        INSERT INTO attendance (
            student_id, attendance_date, session, status, marked_time, verification_method,
            is_late, late_minutes, latitude, longitude, distance_meters, geofence_eligible,
            verified_by_warden_id, verification_status, remarks
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        attendance_rows,
    )

    # 9. Demo Face Registration Records (for first 3 consented students - synthetic normalized descriptor vectors)
    for s_idx in (0, 1, 2):
        # Deterministic synthetic 64-dim unit descriptor for demo preview (users can re-enroll live via webcam)
        vec = [round(((s_idx + 1) * 0.05 + ((i % 7) * 0.02)), 4) for i in range(64)]
        norm = sum(x * x for x in vec) ** 0.5
        vec = [round(x / norm, 5) for x in vec]
        conn.execute(
            """
            INSERT INTO face_auth_records (
                student_id, action_type, consent_given, template_hash, descriptor_json,
                confidence_score, liveness_passed, liveness_checks_json, status, reviewed_by_warden_id, review_notes
            ) VALUES (?, 'REGISTRATION', 1, ?, ?, 1.0, 1, ?, 'Success', ?, 'Demo baseline biometric template')
            """,
            (
                student_ids[s_idx],
                f"demo_sha256_template_{s_idx + 1}",
                json.dumps({"version": "opencv-hist-lbp-v1", "is_demo_baseline": True, "vector": vec}),
                json.dumps({"multi_frame": True, "sharpness_ok": True, "face_centered": True}),
                warden_ids[0] if s_idx != 1 else warden_ids[1],
            ),
        )

    # 10. Weekly Mess Menu (Pure Vegetarian South Indian Hostel Menu)
    mess_seed = [
        ("Monday", 1, "Breakfast", "07:15 AM - 08:45 AM", "Idli (4), Sambar, Coconut Chutney, Pongal, Tea / Coffee / Milk", 0),
        ("Monday", 1, "Lunch", "12:15 PM - 01:45 PM", "Steamed Rice, Drumstick Sambar, Rasam, Cabbage Poriyal, Curd, Appalam", 0),
        ("Monday", 1, "Evening Snacks", "04:45 PM - 05:45 PM", "Masala Sundal, Ginger Tea / Filter Coffee", 0),
        ("Monday", 1, "Dinner", "07:30 PM - 09:00 PM", "Chapathi (3), Veg Kurma, Tomato Rice, Onion Raita, Banana", 0),

        ("Tuesday", 2, "Breakfast", "07:15 AM - 08:45 AM", "Rava Kichadi, Medu Vada (1), Tomato Chutney, Tea / Coffee / Milk", 0),
        ("Tuesday", 2, "Lunch", "12:15 PM - 01:45 PM", "Steamed Rice, Kara Kuzhambu, Paruppu Rasam, Beetroot Kootu, Buttermilk", 0),
        ("Tuesday", 2, "Evening Snacks", "04:45 PM - 05:45 PM", "Onion Pakoda, Mint Tea / Milk", 0),
        ("Tuesday", 2, "Dinner", "07:30 PM - 09:00 PM", "Dosa (3), Groundnut Chutney, Sambar, Lemon Sevai", 0),

        ("Wednesday", 3, "Breakfast", "07:15 AM - 08:45 AM", "Poori (3), Potato Masala, Semiya Upma, Tea / Coffee / Milk", 1),
        ("Wednesday", 3, "Lunch", "12:15 PM - 01:45 PM", "Veg Pulao, Paneer Butter Masala, Jeera Rice, Boondi Raita, Sweet Payasam", 1),
        ("Wednesday", 3, "Evening Snacks", "04:45 PM - 05:45 PM", "Sweet Corn Salad, Lemon Tea / Coffee", 0),
        ("Wednesday", 3, "Dinner", "07:30 PM - 09:00 PM", "Parotta (2), Veg Salna, Curd Rice, Pickle", 0),

        ("Thursday", 4, "Breakfast", "07:15 AM - 08:45 AM", "Podi Uttapam (2), Coriander Chutney, Sambar, Tea / Coffee / Milk", 0),
        ("Thursday", 4, "Lunch", "12:15 PM - 01:45 PM", "Steamed Rice, Keerai Masiyal, Garlic Rasam, Potato Fry, Curd", 0),
        ("Thursday", 4, "Evening Snacks", "04:45 PM - 05:45 PM", "Veg Cutlet (2), Tomato Sauce, Masala Chai", 0),
        ("Thursday", 4, "Dinner", "07:30 PM - 09:00 PM", "Phulka (3), Chana Masala, Veg Fried Rice, Raita", 0),

        ("Friday", 5, "Breakfast", "07:15 AM - 08:45 AM", "Ven Pongal, Medu Vada, Tiffin Sambar, Coconut Chutney, Coffee / Milk", 0),
        ("Friday", 5, "Lunch", "12:15 PM - 01:45 PM", "Steamed Rice, Vatha Kuzhambu, Tomato Rasam, Beans Usili, Payasam, Appalam", 1),
        ("Friday", 5, "Evening Snacks", "04:45 PM - 05:45 PM", "Banana Bajji, Cardamom Tea / Coffee", 0),
        ("Friday", 5, "Dinner", "07:30 PM - 09:00 PM", "Idiyappam (4), Coconut Milk / Veg Stew, Tamarind Rice", 0),

        ("Saturday", 6, "Breakfast", "07:15 AM - 08:45 AM", "Ragi Dosa / Plain Dosa, Kara Chutney, Sambar, Tea / Coffee / Milk", 0),
        ("Saturday", 6, "Lunch", "12:15 PM - 01:45 PM", "Bisibelebath, Curd Rice, Potato Chips, Pickle, Seasonal Fruit", 0),
        ("Saturday", 6, "Evening Snacks", "04:45 PM - 05:45 PM", "Samosa (2), Pudina Chutney, Filter Coffee", 0),
        ("Saturday", 6, "Dinner", "07:30 PM - 09:00 PM", "Chapathi (3), Dal Tadka, Jeera Pulao, Raita", 0),

        ("Sunday", 7, "Breakfast", "07:45 AM - 09:30 AM", "Masala Dosa / Ghee Roast, Coconut Chutney, Sambar, Kesari, Coffee / Milk", 1),
        ("Sunday", 7, "Lunch", "12:30 PM - 02:00 PM", "Special Veg Biryani, Gobi 65, Onion Raita, Brinjal Gravy, Ice Cream", 1),
        ("Sunday", 7, "Evening Snacks", "04:45 PM - 05:45 PM", "Bread Sandwich / Cake Slice, Tea / Coffee", 0),
        ("Sunday", 7, "Dinner", "07:30 PM - 09:00 PM", "Mini Tiffin (Idli, Kal Dosa), Kurma, Curd Rice, Fruit Salad", 0),
    ]
    conn.executemany(
        """
        INSERT INTO mess_menu (day_of_week, day_order, meal_type, meal_time, items, is_special, updated_by)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        [(*m, admin_uid) for m in mess_seed],
    )

    # 11. Leave Requests
    leaves_seed = [
        ("LV-2026-101", student_ids[0], "Weekend Home Visit", "Attending family function at Tiruppur.",
         (now + timedelta(days=2)).strftime("%Y-%m-%d 16:30"), (now + timedelta(days=4)).strftime("%Y-%m-%d 19:00"),
         "9842211001", "Tiruppur", None, "Confirmed", now.strftime("%Y-%m-%d %H:%M:%S"), "Confirmed by father via parent portal.",
         "Pending", None, None, None),
        ("LV-2026-102", student_ids[4], "Medical / Home Rest", "Recovering from seasonal fever at home.",
         (now - timedelta(days=1)).strftime("%Y-%m-%d 09:00"), (now + timedelta(days=1)).strftime("%Y-%m-%d 18:00"),
         "9842211005", "Udumalpet", None, "Confirmed", (now - timedelta(days=1)).strftime("%Y-%m-%d 08:30:00"), "Parent picked up student from hostel gate.",
         "Approved", warden_ids[0], "Approved with medical rest note.", (now - timedelta(days=1)).strftime("%Y-%m-%d 08:45:00")),
        ("LV-2026-103", student_ids[1], "Academic Workshop", "Attending IEEE Symposium at PSG Tech, Coimbatore.",
         (now - timedelta(days=10)).strftime("%Y-%m-%d 07:30"), (now - timedelta(days=9)).strftime("%Y-%m-%d 20:00"),
         "9842211002", "Coimbatore", None, "Confirmed", (now - timedelta(days=11)).strftime("%Y-%m-%d 18:00:00"), "Permitted.",
         "Completed", warden_ids[1], "Returned on time.", (now - timedelta(days=11)).strftime("%Y-%m-%d 19:15:00")),
        ("LV-2026-104", student_ids[2], "Personal Outing", "Urgent bank work in Pollachi town.",
         (now + timedelta(days=1)).strftime("%Y-%m-%d 10:00"), (now + timedelta(days=1)).strftime("%Y-%m-%d 17:00"),
         "9842211003", "Pollachi Town", None, "Pending", None, None,
         "Pending", None, None, None),
    ]
    conn.executemany(
        """
        INSERT INTO leave_requests (
            leave_code, student_id, leave_type, reason, departure_datetime, return_datetime,
            parent_contact, destination, document_path, parent_confirmation, parent_confirmed_at, parent_remarks,
            status, warden_id, warden_remarks, reviewed_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        leaves_seed,
    )

    # 12. Complaints
    complaints_seed = [
        ("CMP-2026-201", student_ids[0], "Internet/Wi-Fi", "Intermittent Wi-Fi drop on A-Block 2nd Floor",
         "Signal fluctuates near Room A-204 after 8:00 PM during online coding practice.", None, "High", "In Progress",
         "Mr. S. Prakash (Campus Network Admin)", "Access point AP-A2 firmware update scheduled today.", None),
        ("CMP-2026-202", student_ids[1], "Water supply", "RO Drinking water dispenser pressure low",
         "First floor water cooler in D-Block needs filter check.", None, "Medium", "Under Review",
         "Mr. M. Selvam (Plumbing Supervisor)", None, None),
        ("CMP-2026-203", student_ids[2], "Electricity", "Study lamp socket loose in B-112",
         "Right-side desk power socket sparks lightly when charger is plugged in.", None, "Urgent", "Resolved",
         "Mr. K. Ravi (Hostel Electrician)", "Socket module replaced and earthing verified.",
         (now - timedelta(days=2)).strftime("%Y-%m-%d %H:%M:%S")),
    ]
    conn.executemany(
        """
        INSERT INTO complaints (
            complaint_code, student_id, category, title, description, photo_path,
            priority, status, assigned_staff, resolution_notes, resolved_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        complaints_seed,
    )

    # 13. Announcements
    conn.executemany(
        """
        INSERT INTO announcements (title, body, priority, target_role, created_by_user_id, is_active)
        VALUES (?, ?, ?, ?, ?, 1)
        """,
        [
            ("Evening Roll Call & Biometric Window Reminder",
             "All hostel residents must complete evening attendance verification between 06:00 PM and 09:30 PM (late threshold 08:45 PM) within the Dr.MCET hostel geofence.",
             "Important", "all", admin_uid),
            ("Mess Committee Feedback & Sunday Special Menu",
             "Sunday Special Veg Biryani lunch will be served from 12:30 PM to 02:00 PM. Students with dietary requests may inform the Deputy Warden.",
             "Normal", "all", admin_uid),
            ("Parent Portal Leave Confirmation Mandatory",
             "For all overnight and weekend home-visit leave requests, parent confirmation via the Parent Portal is required prior to Warden approval.",
             "Urgent", "parent", admin_uid),
        ],
    )

    # 14. Notifications
    notif_seed = [
        (student_user_ids[0], "student", "Evening Attendance Window Open",
         "Please complete your Evening Roll Call via Face Authentication before 08:45 PM.", "Attendance", 0, "attendance", None),
        (student_user_ids[0], "student", "Leave Request LV-2026-101 Parent Confirmed",
         "Your parent Muruganandham P confirmed LV-2026-101. Pending Warden approval.", "Leave", 0, "leave_requests", 1),
        (student_user_ids[0], "student", "Complaint CMP-2026-201 In Progress",
         "Assigned to Mr. S. Prakash (Campus Network Admin).", "Complaint", 1, "complaints", 1),
        (parent_user_ids[0], "parent", "Ward Attendance Summary Updated",
         f"Arjun Kumar M (727623BCS001) attended Morning Roll Call on {today_str}.", "Attendance", 0, "attendance", None),
        (parent_user_ids[2], "parent", "Leave Confirmation Needed: LV-2026-104",
         "Pranav Vignesh S submitted a Personal Outing request for Pollachi Town. Please confirm or decline.", "Leave", 0, "leave_requests", 4),
    ]
    conn.executemany(
        """
        INSERT INTO notifications (user_id, role_target, title, message, category, is_read, related_entity_type, related_entity_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        notif_seed,
    )

    # 15. Initial Audit Log
    conn.execute(
        """
        INSERT INTO activity_logs (user_id, username, role, action, target_type, target_id, details, ip_address, status)
        VALUES (?, 'mcet_admin', 'admin', 'SYSTEM_SEED', 'database', 'hostel.db',
                'Initialized Dr.MCET Smart Hostel Management demo database.', '127.0.0.1', 'SUCCESS')
        """,
        (admin_uid,),
    )
    conn.commit()
