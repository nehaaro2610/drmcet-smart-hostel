# Smart Hostel Attendance & Management System — Dr. MCET

**Institution:** Dr. Mahalingam College of Engineering and Technology (Dr.MCET), Pollachi - 642003, Coimbatore District, Tamil Nadu  
**Campus Coordinates (Verified):** `10.6547° N, 77.0458° E` (Udumalai Road, Mackkinaickenpatti Post)

A full-stack, role-based, responsive web application that digitizes hostel operations across **Students**, **Parents**, **Wardens**, and **Administrators**, integrating **Python (Flask)**, **OpenCV Face Authentication**, **HTML5 Geolocation + OpenStreetMap**, **SQLite** (MySQL-ready), and a **compiled C attendance-processing engine**.

---

## Key Features Implemented

1. **Institutional Home Page & 4-Portal Login Dropdown (`frontend/index.html`, `frontend/login.html`)**
   - Dr.MCET crest, hostel building hero section, live animated database stats, campus circulars, facilities, pure-vegetarian mess preview, verified Pollachi GPS map, and contact details.
   - Popup/dropdown login selector for **Student**, **Parent**, **Warden**, and **Admin** portals, plus Forgot Password OTP recovery flow.

2. **Role-Based Dashboards & Strict RBAC**
   - **Student Dashboard (`student.html`):** Profile & photo upload, attendance analytics, OpenCV face registration/verification + manual fallback, weekly mess menu, GPS geofence check, leave application (with document upload), complaint submission (with photo upload), and notifications.
   - **Parent Dashboard (`parent.html`):** Scoped strictly to their linked student's attendance, leave tracking with **Parent Confirm / Decline** workflow, complaint updates, mess menu, and notifications.
   - **Warden Control Panel (`warden.html`):** KPI cards, charts, daily roll call & manual marking, late-entry tracking, pending manual/geofence verification queue, face auth audit logs, room-wise attendance, leave approvals, complaint assignment & resolution, mess menu CRUD, announcements, and CSV report export.
   - **Admin Dashboard (`admin.html`):** Full CRUD for Students, Parents, Wardens, Hostel Blocks, Rooms, Attendance Session time/threshold configuration, Mess Menu, Leaves/Complaints oversight, C-Engine batch analytics, and System Security Activity Logs export.

3. **OpenCV Face Authentication (`backend/face_auth.py`)**
   - Explicit student biometric consent toggle & revocation (clearing stored descriptors when revoked).
   - Haar Cascade face detection + normalized 64-dim structural intensity/gradient descriptor + cosine similarity threshold (`>= 0.80`).
   - Multi-frame anti-spoofing liveness verification (micro-motion delta, Laplacian sharpness, face centering).
   - Never marks attendance from face detection alone; enforces identity match + duplicate-session guard + manual warden verification fallback.

4. **C Programming Integration (`c_modules/attendance.c`)**
   - Native C99 executable (`attendance_processor.exe` / `attendance_processor`) invoked securely from Python via `subprocess.run(..., shell=False)`.
   - Computes raw & leave-adjusted attendance percentages, institutional eligibility (`>=75% Regular`, `65-74.9% Condonation Warning`, `<65% Shortage`), attendance streaks, monthly breakdowns, and batch hostel analytics.

5. **Security Controls**
   - PBKDF2-SHA256 salted password hashing (`werkzeug.security`).
   - Cryptographic `X-CSRF-Token` validation on all state-changing API requests.
   - `HttpOnly`, `SameSite=Lax` session cookies and dynamic server secret key.
   - Parameterized SQL queries, HTML escaping against XSS, validated file uploads, and full `activity_logs` auditing.

---

## Project Structure

```text
smart-hostel-management/
├── frontend/
│   ├── index.html
│   ├── login.html
│   ├── student.html
│   ├── parent.html
│   ├── warden.html
│   ├── admin.html
│   ├── css/style.css
│   ├── js/script.js
│   └── assets/
├── backend/
│   ├── app.py
│   ├── database.py
│   ├── authentication.py
│   ├── attendance.py
│   ├── face_auth.py
│   ├── leave.py
│   ├── complaints.py
│   ├── mess.py
│   ├── notifications.py
│   └── test_portal.py
├── c_modules/
│   ├── attendance.c
│   └── attendance_processor.exe
├── database/
│   └── hostel.db
├── uploads/
├── requirements.txt
└── README.md
```

---

## Setup & Execution Instructions

### 1. Compile the C Attendance Module
Windows (MinGW-w64 / GCC):
```powershell
cd c_modules
gcc -O2 -std=c99 -Wall -Wextra -o attendance_processor.exe attendance.c
```
Linux / macOS / WSL:
```bash
cd c_modules
gcc -O2 -std=c99 -Wall -Wextra -o attendance_processor attendance.c
```

### 2. Create Python Virtual Environment & Install Dependencies
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 3. Run the Application Server
```powershell
python backend/app.py
```
Open your browser to: **http://127.0.0.1:5000**

### 4. Run Automated Verification Tests
```powershell
pytest backend/test_portal.py -v
```

---

## Local Development Demo Credentials

> **Note:** These accounts are seeded strictly for local development and college project demonstration (`backend/database.py`). Do not use demo credentials in production deployments.

| Role | Login Identifier | Password | Notes |
|---|---|---|---|
| **Student** | `727623BCS001` | `Student@MCET2026` | Arjun Kumar M (III CSE, Room A-204) |
| **Student** | `727623BCS014` | `Student@MCET2026` | Kavya Shree R (III CSE, Room D-105) |
| **Parent** | `9842211001` (or `PAR001`) | `Parent@MCET2026` | Linked to `727623BCS001` |
| **Warden** | `WRD001` | `Warden@MCET2026` | Dr. S. Karthikeyan (Men's Hostel) |
| **Admin** | `mcet_admin` | `Admin@MCET2026` | Full system control |

---

## MySQL Migration Notes

`backend/database.py` uses ANSI/MySQL-compatible column types (`VARCHAR`, `INTEGER`, `REAL`, `TEXT`), explicit `FOREIGN KEY` constraints, and indexed lookups. To migrate to MySQL:
1. Create a MySQL database (`CREATE DATABASE drmcet_hostel;`).
2. Replace `AUTOINCREMENT` with `AUTO_INCREMENT` and `datetime('now', 'localtime')` with `CURRENT_TIMESTAMP`.
3. Update `get_db_connection()` in `backend/database.py` to return a `pymysql.connect(..., cursorclass=pymysql.cursors.DictCursor)` connection using `MYSQL_HOST`, `MYSQL_USER`, `MYSQL_PASSWORD`, and `MYSQL_DB` environment variables.
