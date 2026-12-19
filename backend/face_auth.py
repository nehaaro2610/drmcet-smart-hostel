"""
Dr.MCET Smart Hostel Attendance & Management System
OpenCV Face Authentication & Biometric Consent Module (backend/face_auth.py)

Implements:
- Explicit student biometric consent & revocation
- OpenCV Haar Cascade face detection
- Multi-frame anti-spoofing / liveness heuristics (motion delta, sharpness, exposure check)
- Privacy-preserving facial feature descriptor extraction (hashed template + normalized vector)
- Identity verification against enrolled student template (never marks attendance on detection alone)
- Manual verification fallback & Warden audit review workflow
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import os
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from flask import Blueprint, g, jsonify, request

from authentication import log_activity, login_required, roles_required
from database import BASE_DIR, get_db_connection, row_to_dict, rows_to_list
from notifications import notify_student_and_parent, notify_wardens_for_hostel

face_bp = Blueprint("face", __name__, url_prefix="/api/face")

try:
    import cv2  # type: ignore
    import numpy as np  # type: ignore
    OPENCV_AVAILABLE = True
except ImportError:
    cv2 = None  # type: ignore
    np = None  # type: ignore
    OPENCV_AVAILABLE = False

_CASCADE_CACHE = None


def _get_face_cascade():
    global _CASCADE_CACHE
    if not OPENCV_AVAILABLE:
        return None
    if _CASCADE_CACHE is None:
        cascade_path = os.path.join(cv2.data.haarcascades, "haarcascade_frontalface_default.xml")
        _CASCADE_CACHE = cv2.CascadeClassifier(cascade_path)
    return _CASCADE_CACHE


def _decode_base64_image(data_url: str):
    if not OPENCV_AVAILABLE:
        return None
    if not data_url or not isinstance(data_url, str):
        return None
    payload = data_url.split(",", 1)[1] if "," in data_url else data_url
    try:
        raw = base64.b64decode(payload, validate=True)
        if len(raw) > 4 * 1024 * 1024:
            return None
        arr = np.frombuffer(raw, dtype=np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        return img
    except Exception:
        return None


def _extract_face_descriptor(gray_face) -> List[float]:
    """
    Extract a normalized 64-dimensional structural + regional intensity/gradient descriptor
    from a 96x96 aligned grayscale face ROI.
    """
    resized = cv2.resize(gray_face, (96, 96), interpolation=cv2.INTER_AREA)
    equalized = cv2.equalizeHist(resized)

    # 4x4 spatial grid: mean, std, horizontal gradient, vertical gradient = 16 * 4 = 64 features
    gx = cv2.Sobel(equalized, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(equalized, cv2.CV_32F, 0, 1, ksize=3)

    features: List[float] = []
    cell = 24
    for r in range(4):
        for c in range(4):
            patch = equalized[r * cell:(r + 1) * cell, c * cell:(c + 1) * cell].astype(np.float32) / 255.0
            pgx = np.abs(gx[r * cell:(r + 1) * cell, c * cell:(c + 1) * cell]) / 255.0
            pgy = np.abs(gy[r * cell:(r + 1) * cell, c * cell:(c + 1) * cell]) / 255.0
            features.extend([
                float(np.mean(patch)),
                float(np.std(patch)),
                float(np.mean(pgx)),
                float(np.mean(pgy)),
            ])

    norm = math.sqrt(sum(v * v for v in features)) or 1.0
    return [round(v / norm, 5) for v in features]


def _cosine_similarity(v1: List[float], v2: List[float]) -> float:
    if not v1 or not v2 or len(v1) != len(v2):
        return 0.0
    dot = sum(a * b for a, b in zip(v1, v2))
    n1 = math.sqrt(sum(a * a for a in v1)) or 1.0
    n2 = math.sqrt(sum(b * b for b in v2)) or 1.0
    return round(max(-1.0, min(1.0, dot / (n1 * n2))), 4)


def _analyze_frames(frames_b64: List[str]) -> Dict[str, Any]:
    """
    Detect faces across 1..3 captured frames and compute anti-spoofing liveness metrics.
    """
    if not OPENCV_AVAILABLE:
        return {
            "ok": False,
            "error": "OpenCV (cv2) is not available on the server. Use manual warden verification fallback.",
            "opencv_available": False,
        }
    if not frames_b64:
        return {"ok": False, "error": "No camera frames received."}

    cascade = _get_face_cascade()
    decoded_imgs = []
    face_rois = []
    face_boxes = []
    sharpness_scores = []

    for b64 in frames_b64[:3]:
        img = _decode_base64_image(b64)
        if img is None:
            continue
        decoded_imgs.append(img)
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        faces = cascade.detectMultiScale(gray, scaleFactor=1.15, minNeighbors=5, minSize=(70, 70))
        if len(faces) == 0:
            continue
        # Pick largest detected face
        x, y, w, h = max(faces, key=lambda rect: rect[2] * rect[3])
        roi = gray[y:y + h, x:x + w]
        lap_var = float(cv2.Laplacian(roi, cv2.CV_64F).var())
        sharpness_scores.append(lap_var)
        face_rois.append(roi)
        face_boxes.append((int(x), int(y), int(w), int(h), img.shape[1], img.shape[0]))

    if not face_rois:
        return {
            "ok": False,
            "face_detected": False,
            "error": "No clear frontal face detected. Ensure good lighting and face the camera directly.",
        }

    # Anti-spoofing / Liveness checks
    avg_sharpness = sum(sharpness_scores) / len(sharpness_scores)
    sharpness_ok = avg_sharpness >= 18.0

    # Check frame-to-frame micro-motion if >= 2 frames were submitted
    motion_delta = 0.0
    multi_frame_ok = False
    if len(decoded_imgs) >= 2:
        g1 = cv2.resize(cv2.cvtColor(decoded_imgs[0], cv2.COLOR_BGR2GRAY), (160, 120))
        g2 = cv2.resize(cv2.cvtColor(decoded_imgs[-1], cv2.COLOR_BGR2GRAY), (160, 120))
        diff = cv2.absdiff(g1, g2)
        motion_delta = float(np.mean(diff))
        # Reject completely static identical frames (0.0) or extreme camera shake (> 45)
        multi_frame_ok = 0.25 <= motion_delta <= 45.0

    # Face proportion check
    x, y, w, h, iw, ih = face_boxes[-1]
    area_ratio = (w * h) / float(max(1, iw * ih))
    face_centered = 0.04 <= area_ratio <= 0.72

    # Average descriptors across detected frames for stability
    descriptors = [_extract_face_descriptor(roi) for roi in face_rois]
    dim = len(descriptors[0])
    avg_vec = [sum(d[i] for d in descriptors) / len(descriptors) for i in range(dim)]
    norm = math.sqrt(sum(v * v for v in avg_vec)) or 1.0
    avg_vec = [round(v / norm, 5) for v in avg_vec]

    liveness_passed = bool(sharpness_ok and face_centered and (multi_frame_ok if len(frames_b64) >= 2 else True))
    return {
        "ok": True,
        "opencv_available": True,
        "face_detected": True,
        "descriptor": avg_vec,
        "liveness_passed": liveness_passed,
        "liveness_checks": {
            "multi_frame_submitted": len(frames_b64) >= 2,
            "multi_frame_motion_ok": multi_frame_ok,
            "motion_delta": round(motion_delta, 3),
            "sharpness_ok": sharpness_ok,
            "laplacian_sharpness": round(avg_sharpness, 2),
            "face_centered": face_centered,
            "face_area_ratio": round(area_ratio, 4),
        },
    }


@face_bp.route("/status", methods=["GET"])
@roles_required("student")
def face_status():
    """Return student's biometric consent state, enrollment status, and recent face auth attempts."""
    student = g.current_user["student"]
    conn = get_db_connection()
    try:
        latest_reg = row_to_dict(
            conn.execute(
                """
                SELECT id, template_hash, descriptor_json, liveness_checks_json, status, captured_at, review_notes
                FROM face_auth_records
                WHERE student_id = ? AND action_type = 'REGISTRATION' AND status = 'Success'
                ORDER BY id DESC LIMIT 1
                """,
                (student["id"],),
            ).fetchone()
        )
        is_demo_baseline = False
        if latest_reg and latest_reg.get("descriptor_json"):
            try:
                is_demo_baseline = bool(json.loads(latest_reg["descriptor_json"]).get("is_demo_baseline"))
            except Exception:
                pass

        history = rows_to_list(
            conn.execute(
                """
                SELECT id, action_type, confidence_score, liveness_passed, status, failure_reason, review_notes, captured_at
                FROM face_auth_records
                WHERE student_id = ?
                ORDER BY id DESC LIMIT 12
                """,
                (student["id"],),
            ).fetchall()
        )
        return jsonify({
            "opencv_available": OPENCV_AVAILABLE,
            "biometric_consent": bool(student["biometric_consent"]),
            "biometric_consent_at": student["biometric_consent_at"],
            "is_enrolled": latest_reg is not None,
            "is_demo_baseline": is_demo_baseline,
            "enrolled_at": latest_reg["captured_at"] if latest_reg else None,
            "recent_records": history,
        })
    finally:
        conn.close()


@face_bp.route("/consent", methods=["POST"])
@roles_required("student")
def update_biometric_consent():
    data = request.get_json(silent=True) or {}
    consent = bool(data.get("consent"))
    student = g.current_user["student"]
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S") if consent else None

    conn = get_db_connection()
    try:
        conn.execute(
            "UPDATE students SET biometric_consent = ?, biometric_consent_at = ? WHERE id = ?",
            (1 if consent else 0, now_str, student["id"]),
        )
        if not consent:
            # If student revokes consent, remove stored facial descriptor vectors for privacy compliance
            conn.execute(
                "UPDATE face_auth_records SET descriptor_json = NULL WHERE student_id = ?",
                (student["id"],),
            )
        log_activity(
            conn,
            g.current_user,
            "BIOMETRIC_CONSENT_UPDATED",
            "students",
            str(student["id"]),
            f"Biometric consent set to {consent}",
        )
        conn.commit()
        return jsonify({
            "message": "Biometric consent granted." if consent else "Biometric consent revoked and stored descriptors cleared.",
            "biometric_consent": consent,
            "biometric_consent_at": now_str,
        })
    finally:
        conn.close()


@face_bp.route("/register", methods=["POST"])
@roles_required("student")
def register_face():
    """Enroll student's facial feature descriptor after explicit consent and OpenCV multi-frame check."""
    student = g.current_user["student"]
    data = request.get_json(silent=True) or {}
    consent_confirmed = bool(data.get("consent_confirmed"))
    frames = data.get("frames") or []
    if not frames and data.get("image"):
        frames = [data["image"]]

    if not consent_confirmed and not student["biometric_consent"]:
        return jsonify({"error": "Explicit biometric consent is required before face registration."}), 400

    analysis = _analyze_frames(frames)
    if not analysis.get("ok"):
        return jsonify({
            "error": analysis.get("error", "Face registration failed."),
            "face_detected": analysis.get("face_detected", False),
            "stage_messages": ["Authentication failed."],
        }), 400

    if not analysis.get("liveness_passed"):
        return jsonify({
            "error": "Anti-spoofing liveness check failed. Please capture multiple live webcam frames in good lighting.",
            "liveness_checks": analysis.get("liveness_checks"),
            "stage_messages": ["Face detected.", "Authentication failed."],
        }), 400

    descriptor = analysis["descriptor"]
    template_hash = hashlib.sha256(
        (student["register_number"] + ":" + json.dumps(descriptor)).encode("utf-8")
    ).hexdigest()

    conn = get_db_connection()
    try:
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        conn.execute(
            "UPDATE students SET biometric_consent = 1, biometric_consent_at = COALESCE(biometric_consent_at, ?) WHERE id = ?",
            (now_str, student["id"]),
        )
        conn.execute(
            """
            INSERT INTO face_auth_records (
                student_id, action_type, consent_given, template_hash, descriptor_json,
                confidence_score, liveness_passed, liveness_checks_json, status, review_notes
            ) VALUES (?, 'REGISTRATION', 1, ?, ?, 1.0, 1, ?, 'Success', 'Enrolled via live OpenCV multi-frame capture')
            """,
            (
                student["id"],
                template_hash,
                json.dumps({"version": "opencv-hist-lbp-v1", "is_demo_baseline": False, "vector": descriptor}),
                json.dumps(analysis["liveness_checks"]),
            ),
        )
        log_activity(conn, g.current_user, "FACE_REGISTERED", "face_auth_records", str(student["id"]), "Live OpenCV template enrolled")
        conn.commit()
        return jsonify({
            "message": "Face registered securely with biometric consent.",
            "template_hash": template_hash[:16] + "...",
            "liveness_checks": analysis["liveness_checks"],
            "stage_messages": ["Face detected.", "Biometric template registered securely."],
        }), 201
    finally:
        conn.close()


@face_bp.route("/verify-and-mark", methods=["POST"])
@roles_required("student")
def verify_face_and_mark_attendance():
    """
    Verify student identity using OpenCV against their enrolled template + anti-spoofing liveness,
    check session rules & GPS geofence, and record attendance (preventing duplicate session entries).
    """
    from attendance import check_geofence_and_session, record_student_attendance

    student = g.current_user["student"]
    data = request.get_json(silent=True) or {}
    frames = data.get("frames") or []
    if not frames and data.get("image"):
        frames = [data["image"]]
    session_code = (data.get("session") or "").strip().upper()
    lat = data.get("latitude")
    lng = data.get("longitude")

    if not student["biometric_consent"]:
        return jsonify({
            "error": "Biometric consent is disabled. Enable consent and register your face, or request Manual Verification Fallback.",
            "stage_messages": ["Authentication failed."],
        }), 403

    conn = get_db_connection()
    try:
        enrolled = row_to_dict(
            conn.execute(
                """
                SELECT id, descriptor_json FROM face_auth_records
                WHERE student_id = ? AND action_type = 'REGISTRATION' AND status = 'Success' AND descriptor_json IS NOT NULL
                ORDER BY id DESC LIMIT 1
                """,
                (student["id"],),
            ).fetchone()
        )
        if not enrolled:
            return jsonify({
                "error": "No enrolled face template found. Please register your face first or use Manual Verification Fallback.",
                "stage_messages": ["Authentication failed."],
            }), 400

        enrolled_data = json.loads(enrolled["descriptor_json"])
        if enrolled_data.get("is_demo_baseline"):
            return jsonify({
                "error": "Only a synthetic demo placeholder exists for this account. Please click 'Register / Re-Enroll Face' with your live camera first, or use Manual Verification Fallback.",
                "requires_live_enrollment": True,
                "stage_messages": ["Authentication failed."],
            }), 400

        analysis = _analyze_frames(frames)
        if not analysis.get("ok"):
            conn.execute(
                """
                INSERT INTO face_auth_records (
                    student_id, action_type, consent_given, confidence_score, liveness_passed, status, failure_reason
                ) VALUES (?, 'VERIFICATION', 1, 0.0, 0, 'Failed', ?)
                """,
                (student["id"], analysis.get("error", "No face detected")),
            )
            conn.commit()
            return jsonify({
                "error": analysis.get("error", "Face detection failed."),
                "stage_messages": ["Authentication failed."],
            }), 400

        # Anti-spoofing gate: multi-frame motion + sharpness + face centering
        liveness_checks = analysis["liveness_checks"]
        if len(frames) < 2 or not analysis["liveness_passed"]:
            conn.execute(
                """
                INSERT INTO face_auth_records (
                    student_id, action_type, consent_given, confidence_score, liveness_passed,
                    liveness_checks_json, status, failure_reason
                ) VALUES (?, 'VERIFICATION', 1, 0.0, 0, ?, 'Failed', 'Anti-spoofing liveness check failed')
                """,
                (student["id"], json.dumps(liveness_checks)),
            )
            conn.commit()
            return jsonify({
                "error": "Anti-spoofing verification failed (static/blurry frame or insufficient live motion). Retry or request manual warden verification.",
                "liveness_checks": liveness_checks,
                "stage_messages": ["Face detected.", "Verifying identity.", "Authentication failed."],
            }), 400

        similarity = _cosine_similarity(enrolled_data["vector"], analysis["descriptor"])
        threshold = 0.80
        if similarity < threshold:
            conn.execute(
                """
                INSERT INTO face_auth_records (
                    student_id, action_type, consent_given, confidence_score, liveness_passed,
                    liveness_checks_json, status, failure_reason
                ) VALUES (?, 'VERIFICATION', 1, ?, 1, ?, 'Failed', ?)
                """,
                (
                    student["id"],
                    similarity,
                    json.dumps(liveness_checks),
                    f"Identity similarity {similarity:.2f} below threshold {threshold:.2f}",
                ),
            )
            log_activity(conn, g.current_user, "FACE_VERIFY_FAILED", "face_auth_records", str(student["id"]), f"Score={similarity:.2f}", status="FAILURE")
            conn.commit()
            return jsonify({
                "error": f"Face identity mismatch (confidence {similarity * 100:.1f}%, required >= {threshold * 100:.0f}%). Try better lighting or request manual fallback.",
                "confidence_score": similarity,
                "liveness_checks": liveness_checks,
                "stage_messages": ["Face detected.", "Verifying identity.", "Authentication failed."],
            }), 401

        # Identity verified! Now validate session & GPS eligibility
        geo_session = check_geofence_and_session(conn, student, session_code, lat, lng)
        if not geo_session["ok"]:
            return jsonify({
                "error": geo_session["error"],
                "confidence_score": similarity,
                "stage_messages": ["Face detected.", "Verifying identity.", "Authentication successful.", geo_session["error"]],
            }), geo_session.get("http_status", 400)

        # Record attendance (duplicate session guard enforced inside)
        att_res = record_student_attendance(
            conn=conn,
            student=student,
            session_code=geo_session["session_code"],
            verification_method="Face+GPS" if geo_session["gps_provided"] else "Face",
            lat=geo_session["lat"],
            lng=geo_session["lng"],
            distance_m=geo_session["distance_meters"],
            geofence_eligible=geo_session["geofence_eligible"],
            is_late=geo_session["is_late"],
            late_minutes=geo_session["late_minutes"],
            verification_status="Verified" if geo_session["geofence_eligible"] else "Pending Review",
            remarks=f"OpenCV Face Verified (score={similarity:.2f}); " + (
                "Inside Dr.MCET geofence" if geo_session["geofence_eligible"] else "Outside geofence / GPS unavailable - flagged for warden review"
            ),
        )
        if not att_res["ok"]:
            return jsonify({
                "error": att_res["error"],
                "stage_messages": ["Face detected.", "Verifying identity.", "Authentication successful.", att_res["error"]],
            }), 409

        conn.execute(
            """
            INSERT INTO face_auth_records (
                student_id, action_type, consent_given, confidence_score, liveness_passed,
                liveness_checks_json, status, review_notes
            ) VALUES (?, 'VERIFICATION', 1, ?, 1, ?, 'Success', ?)
            """,
            (
                student["id"],
                similarity,
                json.dumps(liveness_checks),
                f"Session {geo_session['session_code']} marked ({att_res['status']})",
            ),
        )
        notify_student_and_parent(
            conn,
            student["id"],
            f"Attendance Marked ({geo_session['session_code']})",
            f"{student['full_name']} ({student['register_number']}) marked {att_res['status']} via Face Authentication.",
            "Attendance",
            "attendance",
            att_res["attendance_id"],
        )
        log_activity(
            conn,
            g.current_user,
            "FACE_ATTENDANCE_MARKED",
            "attendance",
            str(att_res["attendance_id"]),
            f"Session={geo_session['session_code']}, Score={similarity:.2f}, Geofence={geo_session['geofence_eligible']}",
        )
        conn.commit()
        return jsonify({
            "message": "Attendance marked successfully.",
            "confidence_score": similarity,
            "liveness_checks": liveness_checks,
            "attendance": att_res,
            "geofence": {
                "distance_meters": geo_session["distance_meters"],
                "geofence_eligible": geo_session["geofence_eligible"],
                "requires_warden_review": not geo_session["geofence_eligible"],
            },
            "stage_messages": [
                "Face detected.",
                "Verifying identity.",
                "Authentication successful.",
                "Attendance marked successfully.",
            ],
        }), 201
    finally:
        conn.close()


@face_bp.route("/manual-fallback", methods=["POST"])
@roles_required("student")
def request_manual_fallback():
    """Fallback manual verification workflow when camera/biometrics cannot verify."""
    from attendance import check_geofence_and_session, record_student_attendance

    student = g.current_user["student"]
    data = request.get_json(silent=True) or {}
    session_code = (data.get("session") or "").strip().upper()
    reason = (data.get("reason") or "").strip()
    lat = data.get("latitude")
    lng = data.get("longitude")

    if len(reason) < 6:
        return jsonify({"error": "Please provide a brief reason (>=6 chars) for manual verification fallback."}), 400

    conn = get_db_connection()
    try:
        geo_session = check_geofence_and_session(conn, student, session_code, lat, lng)
        if not geo_session["ok"]:
            return jsonify({"error": geo_session["error"]}), geo_session.get("http_status", 400)

        att_res = record_student_attendance(
            conn=conn,
            student=student,
            session_code=geo_session["session_code"],
            verification_method="Manual-Fallback",
            lat=geo_session["lat"],
            lng=geo_session["lng"],
            distance_m=geo_session["distance_meters"],
            geofence_eligible=geo_session["geofence_eligible"],
            is_late=geo_session["is_late"],
            late_minutes=geo_session["late_minutes"],
            verification_status="Pending Review",
            remarks=f"Manual fallback requested: {reason}",
        )
        if not att_res["ok"]:
            return jsonify({"error": att_res["error"]}), 409

        conn.execute(
            """
            INSERT INTO face_auth_records (
                student_id, action_type, consent_given, confidence_score, liveness_passed, status, failure_reason
            ) VALUES (?, 'VERIFICATION', ?, 0.0, 0, 'Pending Manual Review', ?)
            """,
            (student["id"], student["biometric_consent"], reason),
        )
        notify_wardens_for_hostel(
            conn,
            student.get("hostel_id"),
            "Manual Attendance Verification Needed",
            f"{student['full_name']} ({student['register_number']}, Room {student['room_number']}) requested manual verification for {geo_session['session_code']}: {reason}",
            "Attendance",
            "attendance",
            att_res["attendance_id"],
        )
        log_activity(conn, g.current_user, "MANUAL_FALLBACK_SUBMITTED", "attendance", str(att_res["attendance_id"]), reason)
        conn.commit()
        return jsonify({
            "message": "Manual verification request submitted and queued for Warden confirmation.",
            "attendance": att_res,
        }), 201
    finally:
        conn.close()


@face_bp.route("/records", methods=["GET"])
@roles_required("warden", "admin")
def list_face_records():
    """Return face verification & manual fallback logs for Warden/Admin audit."""
    conn = get_db_connection()
    try:
        rows = rows_to_list(
            conn.execute(
                """
                SELECT f.id, f.student_id, s.register_number, s.full_name, s.block_name, s.room_number,
                       f.action_type, f.consent_given, f.confidence_score, f.liveness_passed,
                       f.status, f.failure_reason, f.review_notes, f.captured_at
                FROM face_auth_records f
                JOIN students s ON f.student_id = s.id
                ORDER BY f.id DESC
                LIMIT 100
                """
            ).fetchall()
        )
        return jsonify({"records": rows, "opencv_available": OPENCV_AVAILABLE})
    finally:
        conn.close()
