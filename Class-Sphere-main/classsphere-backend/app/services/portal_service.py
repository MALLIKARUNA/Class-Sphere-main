"""
Portal service: operational queries for the ClassSphere consoles.

All reads/writes execute inside the RLS-scoped session supplied by
``app.core.dependencies.get_authenticated_db_session`` (transaction-local
``app.current_*`` settings). Aggregations are expressed in SQL so that
PostgreSQL RLS policies - not application filtering - remain the security
boundary.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import set_class_session_context, validate_uuid_input
from app.core.dependencies import AuthenticatedUser
from app.core.exceptions import AppException, ConflictError, NotFoundError, PermissionDeniedError
from app.services import audit_ledger_service

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

STUDENT_CTX_SQL = text(
    """
    SELECT sp.id, sp.department_id, sp.section_id, sp.roll_number,
           sp.enrollment_number, s.name AS section_name, u.full_name
    FROM student_profiles sp
    JOIN sections s ON s.id = sp.section_id
    JOIN users u ON u.id = sp.user_id
    WHERE sp.user_id = :uid
    """
)

FACULTY_CTX_SQL = text(
    """
    SELECT fp.id, fp.department_id, fp.employee_code, fp.designation, u.full_name
    FROM faculty_profiles fp
    JOIN users u ON u.id = fp.user_id
    WHERE fp.user_id = :uid
    """
)

# Sessions of the day, enriched with timetable-subject/room/section/faculty data.
SESSION_SELECT = """
    SELECT cs.id, cs.status, cs.started_at, cs.ended_at, cs.session_date,
           ts.day_of_week,
           lower(ts.slot_minutes) AS start_minute,
           upper(ts.slot_minutes) AS end_minute,
           subj.id AS subject_id, subj.code AS subject_code, subj.name AS subject_name,
           sec.id AS section_id, sec.name AS section_name,
           room.room_number, room.building,
           fu.full_name AS faculty_name, fp.id AS faculty_profile_id,
           att.id AS attendance_session_id, att.present_count, att.late_count,
           att.unverified_count, att.total_enrolled, att.is_finalized, att.finalized_at,
           (SELECT COUNT(*) FROM activity_events ae WHERE ae.class_session_id = cs.id) AS activity_event_count
    FROM class_sessions cs
    LEFT JOIN timetable_slots ts ON ts.id = cs.timetable_slot_id
    LEFT JOIN subjects subj ON subj.id = ts.subject_id
    LEFT JOIN sections sec ON sec.id = ts.section_id
    LEFT JOIN classrooms room ON room.id = cs.actual_room_id
    LEFT JOIN faculty_profiles fp ON fp.id = cs.actual_faculty_id
    LEFT JOIN users fu ON fu.id = fp.user_id
    LEFT JOIN attendance_sessions att ON att.class_session_id = cs.id
"""

SUBJECT_ATTENDANCE_SQL = """
    SELECT subj.id AS subject_id, subj.code AS subject_code, subj.name AS subject_name,
           subj.credits,
           COALESCE(MAX(fu.full_name), 'Unassigned') AS faculty_name,
           COUNT(ar.id) AS classes_conducted,
           COUNT(*) FILTER (WHERE ar.status IN ('PRESENT', 'LATE')) AS classes_attended,
           COUNT(*) FILTER (WHERE ar.status = 'ABSENT') AS classes_missed,
           COUNT(*) FILTER (WHERE ar.status = 'UNVERIFIED') AS classes_unverified
    FROM attendance_records ar
    JOIN attendance_sessions att ON att.id = ar.attendance_session_id
    JOIN class_sessions cs ON cs.id = att.class_session_id
    JOIN timetable_slots ts ON ts.id = cs.timetable_slot_id
    JOIN subjects subj ON subj.id = ts.subject_id
    LEFT JOIN faculty_profiles fp ON fp.id = ts.faculty_id
    LEFT JOIN users fu ON fu.id = fp.user_id
    WHERE ar.student_id = :student_profile_id
    GROUP BY subj.id, subj.code, subj.name, subj.credits
    ORDER BY subj.code
"""

SEAT_INDEX_SQL = """
    SELECT t.idx
    FROM (
        SELECT id, ROW_NUMBER() OVER (ORDER BY roll_number) - 1 AS idx
        FROM student_profiles
        WHERE section_id = :section_id
    ) t
    WHERE t.id = :student_profile_id
"""


def _f(value: Any) -> float:
    if value is None:
        return 0.0
    if isinstance(value, Decimal):
        return float(value)
    return float(value)


def _i(value: Any) -> int:
    return int(value) if value is not None else 0


def _iso(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _hhmm(minutes: Any) -> Optional[str]:
    if minutes is None:
        return None
    total = int(minutes)
    return f"{(total // 60):02d}:{(total % 60):02d}"


def seat_marker(idx: int) -> str:
    """Deterministic desk marker for a student seat index within a section."""
    return f"Desk-R{idx // 5 + 1}-C{idx % 5 + 1}"


def _attendance_status(pct: float) -> str:
    if pct >= 85:
        return "ON_TRACK"
    if pct >= 75:
        return "AT_RISK"
    return "CRITICAL"


async def _scalar(session: AsyncSession, sql: str, params: Dict[str, Any]) -> Any:
    result = await session.execute(text(sql), params)
    return result.scalar()


async def _rows(session: AsyncSession, sql: str, params: Dict[str, Any]) -> List[Dict[str, Any]]:
    result = await session.execute(text(sql), params)
    return [dict(row) for row in result.mappings().all()]


async def bind_student_context(session: AsyncSession, user: AuthenticatedUser) -> Dict[str, Any]:
    """Resolves the caller's student profile and injects RLS self-scope."""
    result = await session.execute(STUDENT_CTX_SQL, {"uid": str(user.id)})
    row = result.mappings().first()
    if not row:
        raise NotFoundError("No student profile is linked to this account", code="STUDENT_PROFILE_MISSING")
    student = dict(row)
    await session.execute(
        text("SELECT set_config('app.current_student_profile_id', :val, true)"),
        {"val": str(student["id"])},
    )
    return student


async def resolve_faculty(session: AsyncSession, user: AuthenticatedUser) -> Dict[str, Any]:
    result = await session.execute(FACULTY_CTX_SQL, {"uid": str(user.id)})
    row = result.mappings().first()
    if not row:
        raise NotFoundError("No faculty profile is linked to this account", code="FACULTY_PROFILE_MISSING")
    return dict(row)


async def _authorize_session_staff_access(
    session: AsyncSession,
    user: AuthenticatedUser,
    session_id: str,
) -> Dict[str, Any]:
    """
    Verifies that a class session exists inside the caller's PostgreSQL RLS scope
    and enforces FACULTY assignment ownership (`cs.actual_faculty_id`).
    HOD and ADMIN retain department/institution-scoped access via RLS.
    """
    try:
        normalized_session_id = str(validate_uuid_input(session_id, "session_id"))
    except ValueError as exc:
        raise AppException(
            "Invalid class session identifier",
            code="INVALID_SESSION_ID",
            status_code=422,
        ) from exc

    if user.role not in {"FACULTY", "HOD", "ADMIN"}:
        raise PermissionDeniedError("Staff access is required for this session", code="FORBIDDEN")

    faculty: Optional[Dict[str, Any]] = None
    if user.role == "FACULTY":
        faculty = await resolve_faculty(session, user)

    cs_rows = await _rows(
        session,
        """
        SELECT cs.id, cs.department_id, cs.actual_faculty_id, cs.status
        FROM class_sessions cs
        WHERE cs.id = :session_id
        """,
        {"session_id": normalized_session_id},
    )
    if not cs_rows:
        raise NotFoundError(
            "Class session not found in your permitted scope",
            code="SESSION_NOT_FOUND",
        )

    cs_row = cs_rows[0]
    if faculty is not None and str(cs_row["actual_faculty_id"]) != str(faculty["id"]):
        raise PermissionDeniedError(
            "You are not the assigned faculty for this class session",
            code="SESSION_NOT_ASSIGNED_TO_FACULTY",
        )
    return cs_row


async def authorize_active_face_detection_session(
    session: AsyncSession,
    user: AuthenticatedUser,
    session_id: str,
) -> Dict[str, Any]:
    """
    Verifies staff ownership/RLS scope and enforces that the target session is
    currently IN_PROGRESS and not finalized before Phase 2 face detection runs.
    """
    cs_row = await _authorize_session_staff_access(session, user, session_id)
    is_finalized = bool(
        await _scalar(
            session,
            """
            SELECT COALESCE(BOOL_OR(is_finalized), FALSE)
            FROM attendance_sessions
            WHERE class_session_id = :session_id
            """,
            {"session_id": str(cs_row["id"])},
        )
    )
    if is_finalized:
        raise ConflictError(
            "Attendance is already finalized for this class session.",
            code="ATTENDANCE_ALREADY_FINALIZED",
        )
    if cs_row["status"] != "IN_PROGRESS":
        raise ConflictError(
            "Classroom face detection is permitted only while the class session is IN_PROGRESS.",
            code="SESSION_NOT_IN_PROGRESS",
        )
    return cs_row


async def student_seat(session: AsyncSession, student: Dict[str, Any]) -> str:
    idx = await _scalar(
        session,
        SEAT_INDEX_SQL,
        {"section_id": str(student["section_id"]), "student_profile_id": str(student["id"])},
    )
    return seat_marker(int(idx or 0))


async def recompute_attendance_counts(session: AsyncSession, attendance_session_id: str) -> None:
    await session.execute(
        text(
            """
            UPDATE attendance_sessions att
            SET present_count = COALESCE(c.present, 0),
                late_count = COALESCE(c.late, 0),
                unverified_count = COALESCE(c.unverified, 0)
            FROM (
                SELECT COUNT(*) FILTER (WHERE status = 'PRESENT') AS present,
                       COUNT(*) FILTER (WHERE status = 'LATE') AS late,
                       COUNT(*) FILTER (WHERE status = 'UNVERIFIED') AS unverified
                FROM attendance_records
                WHERE attendance_session_id = :att_id
            ) c
            WHERE att.id = :att_id
            """
        ),
        {"att_id": attendance_session_id},
    )


def _session_item(row: Dict[str, Any]) -> Dict[str, Any]:
    total_enrolled = _i(row.get("total_enrolled"))
    present = _i(row.get("present_count"))
    late = _i(row.get("late_count"))
    unverified = _i(row.get("unverified_count"))
    return {
        "id": str(row["id"]),
        "session_id": str(row["id"]),
        "subject_id": str(row["subject_id"]) if row.get("subject_id") else None,
        "subject_code": row.get("subject_code") or "—",
        "subject_name": row.get("subject_name") or "Unscheduled session",
        "section_name": row.get("section_name"),
        "room_number": row.get("room_number"),
        "building": row.get("building"),
        "faculty_name": row.get("faculty_name"),
        "scheduled_time": _hhmm(row.get("start_minute")),
        "scheduled_end": _hhmm(row.get("end_minute")),
        "day_of_week": row.get("day_of_week"),
        "session_date": _iso(row.get("session_date")),
        "status": row.get("status"),
        "attendance_taken": row.get("attendance_session_id") is not None,
        "is_finalized": bool(row.get("is_finalized")),
        "present_count": present,
        "late_count": late,
        "unverified_count": unverified,
        "absent_count": max(total_enrolled - present - late - unverified, 0),
        "total_enrolled": total_enrolled,
        "activity_event_count": _i(row.get("activity_event_count")),
    }


def _subject_items(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    for row in rows:
        conducted = _i(row["classes_conducted"])
        attended = _i(row["classes_attended"])
        pct = round((attended / conducted) * 100, 1) if conducted else 0.0
        items.append(
            {
                "subject_id": str(row["subject_id"]),
                "subject_code": row["subject_code"],
                "subject_name": row["subject_name"],
                "faculty_name": row["faculty_name"],
                "credits": _i(row["credits"]),
                "classes_conducted": conducted,
                "classes_attended": attended,
                "classes_missed": _i(row["classes_missed"]),
                "classes_unverified": _i(row["classes_unverified"]),
                "attendance_percentage": pct,
                "status": _attendance_status(pct),
            }
        )
    return items


async def _weekly_activity(session: AsyncSession, department_id: str, marker: str) -> Dict[str, Any]:
    rows = await _rows(
        session,
        """
        SELECT event_code,
               COUNT(*) FILTER (WHERE event_timestamp >= now() - INTERVAL '7 days') AS current_week,
               COUNT(*) FILTER (WHERE event_timestamp >= now() - INTERVAL '14 days'
                                  AND event_timestamp < now() - INTERVAL '7 days') AS previous_week
        FROM activity_events
        WHERE department_id = :dept_id
          AND location_marker = :marker
        GROUP BY event_code
        """,
        {"dept_id": department_id, "marker": marker},
    )
    current = {"PHONE": 0, "TALKING": 0, "OUT_OF_SEAT": 0, "HEAD_DOWN": 0, "NOTE_PASSING": 0}
    previous = dict(current)
    for row in rows:
        code = row["event_code"]
        current[code] = _i(row["current_week"])
        previous[code] = _i(row["previous_week"])

    def trend(cur: int, prev: int) -> str:
        if cur > prev:
            return "INCREASED"
        if cur < prev:
            return "DECREASED"
        return "UNCHANGED"

    return {
        "desk_marker": marker,
        "phone": {"last_week": previous["PHONE"], "this_week": current["PHONE"], "trend": trend(current["PHONE"], previous["PHONE"])},
        "talking": {"last_week": previous["TALKING"], "this_week": current["TALKING"], "trend": trend(current["TALKING"], previous["TALKING"])},
        "out_of_seat": {"last_week": previous["OUT_OF_SEAT"], "this_week": current["OUT_OF_SEAT"]},
    }


# ---------------------------------------------------------------------------
# Student console
# ---------------------------------------------------------------------------


async def student_dashboard(session: AsyncSession, user: AuthenticatedUser) -> Dict[str, Any]:
    student = await bind_student_context(session, user)
    today = date.today()
    marker = await student_seat(session, student)

    schedule_rows = await _rows(
        session,
        SESSION_SELECT
        + """
        WHERE cs.session_date = :today AND ts.section_id = :section_id
        ORDER BY lower(ts.slot_minutes), cs.created_at
        """,
        {"today": today, "section_id": str(student["section_id"])},
    )
    schedule = [_session_item(row) for row in schedule_rows]

    attendance_rows = await _rows(
        session, SUBJECT_ATTENDANCE_SQL, {"student_profile_id": str(student["id"])}
    )
    subjects = _subject_items(attendance_rows)

    conducted = sum(s["classes_conducted"] for s in subjects)
    attended = sum(s["classes_attended"] for s in subjects)
    overall_pct = round((attended / conducted) * 100, 1) if conducted else 0.0

    my_status_rows = await _rows(
        session,
        """
        SELECT att.class_session_id, ar.status
        FROM attendance_records ar
        JOIN attendance_sessions att ON att.id = ar.attendance_session_id
        WHERE ar.student_id = :student_profile_id
        """,
        {"student_profile_id": str(student["id"])},
    )
    status_by_session = {str(r["class_session_id"]): r["status"] for r in my_status_rows}

    current = None
    for item in schedule:
        item["my_attendance_status"] = status_by_session.get(item["id"])
    for item in schedule:
        if item["status"] == "IN_PROGRESS":
            current = item
            break
    if current is None:
        upcoming = [i for i in schedule if i["status"] == "SCHEDULED"]
        current = upcoming[0] if upcoming else (schedule[-1] if schedule else None)

    unread = await _scalar(
        session,
        "SELECT COUNT(*) FROM notifications WHERE recipient_user_id = :uid AND is_read = false",
        {"uid": str(user.id)},
    )

    alerts = await list_incidents(session, limit=5)

    return {
        "student": {
            "id": str(student["id"]),
            "user_id": str(user.id),
            "full_name": student["full_name"],
            "roll_number": student["roll_number"],
            "enrollment_number": student["enrollment_number"],
            "section": student["section_name"],
            "department_id": str(student["department_id"]),
            "desk_marker": marker,
        },
        "today": today,
        "current_class": current,
        "schedule": schedule,
        "subject_attendance": subjects,
        "overall_attendance": {
            "classes_conducted": conducted,
            "classes_attended": attended,
            "classes_missed": conducted - attended,
            "attendance_percentage": overall_pct,
            "status": _attendance_status(overall_pct),
        },
        "weekly_activity": await _weekly_activity(session, str(student["department_id"]), marker),
        "notifications_unread": _i(unread),
        "alerts": alerts,
    }


async def student_class_companion(session: AsyncSession, user: AuthenticatedUser) -> Dict[str, Any]:
    student = await bind_student_context(session, user)
    today = date.today()
    rows = await _rows(
        session,
        SESSION_SELECT
        + """
        WHERE cs.session_date = :today AND ts.section_id = :section_id
        ORDER BY lower(ts.slot_minutes), cs.created_at
        """,
        {"today": today, "section_id": str(student["section_id"])},
    )
    if not rows:
        return {"active": False, "today": today, "message": "No lecture is scheduled for your section today."}

    active = next((r for r in rows if r["status"] == "IN_PROGRESS"), None) or next(
        (r for r in rows if r["status"] == "SCHEDULED"), rows[-1]
    )
    item = _session_item(active)

    record = await _rows(
        session,
        """
        SELECT ar.status, ar.confidence_score, ar.manual_override, ar.created_at
        FROM attendance_records ar
        JOIN attendance_sessions att ON att.id = ar.attendance_session_id
        WHERE att.class_session_id = :session_id AND ar.student_id = :student_profile_id
        """,
        {"session_id": item["id"], "student_profile_id": str(student["id"])},
    )
    my = record[0] if record else None
    return {
        "active": item["status"] == "IN_PROGRESS",
        "today": today,
        "session_id": item["id"],
        "subject_name": item["subject_name"],
        "subject_code": item["subject_code"],
        "room_number": item["room_number"],
        "scheduled_time": item["scheduled_time"],
        "scheduled_end": item["scheduled_end"],
        "faculty_name": item["faculty_name"],
        "status": item["status"],
        "attendance_taken": item["attendance_taken"],
        "present_count": item["present_count"],
        "total_enrolled": item["total_enrolled"],
        "my_attendance_status": (my["status"] if my else None),
        "my_confidence_score": _f(my["confidence_score"]) if my and my["confidence_score"] is not None else None,
        "my_marked_at": _iso(my["created_at"]) if my else None,
        "schedule": [_session_item(r) for r in rows],
    }


async def student_subject_attendance(session: AsyncSession, user: AuthenticatedUser) -> List[Dict[str, Any]]:
    student = await bind_student_context(session, user)
    rows = await _rows(session, SUBJECT_ATTENDANCE_SQL, {"student_profile_id": str(student["id"])})
    return _subject_items(rows)


async def student_attendance_history(
    session: AsyncSession, user: AuthenticatedUser, limit: int = 60
) -> Dict[str, Any]:
    student = await bind_student_context(session, user)
    rows = await _rows(
        session,
        """
        SELECT ar.id, ar.status, ar.confidence_score, ar.manual_override, ar.created_at,
               cs.session_date, cs.id AS class_session_id,
               subj.code AS subject_code, subj.name AS subject_name,
               lower(ts.slot_minutes) AS start_minute,
               room.room_number, fu.full_name AS faculty_name,
               d.status AS dispute_status
        FROM attendance_records ar
        JOIN attendance_sessions att ON att.id = ar.attendance_session_id
        JOIN class_sessions cs ON cs.id = att.class_session_id
        LEFT JOIN timetable_slots ts ON ts.id = cs.timetable_slot_id
        LEFT JOIN subjects subj ON subj.id = ts.subject_id
        LEFT JOIN classrooms room ON room.id = cs.actual_room_id
        LEFT JOIN faculty_profiles fp ON fp.id = cs.actual_faculty_id
        LEFT JOIN users fu ON fu.id = fp.user_id
        LEFT JOIN attendance_disputes d ON d.attendance_record_id = ar.id
        WHERE ar.student_id = :student_profile_id
        ORDER BY cs.session_date DESC, lower(ts.slot_minutes) DESC
        LIMIT :limit
        """,
        {"student_profile_id": str(student["id"]), "limit": limit},
    )
    records = []
    for row in rows:
        records.append(
            {
                "id": str(row["id"]),
                "class_session_id": str(row["class_session_id"]),
                "session_date": _iso(row["session_date"]),
                "subject_code": row["subject_code"],
                "subject_name": row["subject_name"],
                "scheduled_time": _hhmm(row["start_minute"]),
                "room_number": row["room_number"],
                "faculty_name": row["faculty_name"],
                "status": row["status"],
                "confidence_score": _f(row["confidence_score"]) if row["confidence_score"] is not None else None,
                "manual_override": bool(row["manual_override"]),
                "dispute_status": row["dispute_status"],
                "marked_at": _iso(row["created_at"]),
            }
        )
    return {"total": len(records), "records": records}


async def student_activity(session: AsyncSession, user: AuthenticatedUser) -> Dict[str, Any]:
    student = await bind_student_context(session, user)
    marker = await student_seat(session, student)
    rows = await _rows(
        session,
        """
        SELECT ae.id, ae.class_session_id, ae.event_code, ae.event_timestamp, ae.location_marker,
               subj.name AS subject_name
        FROM activity_events ae
        LEFT JOIN class_sessions cs ON cs.id = ae.class_session_id
        LEFT JOIN timetable_slots ts ON ts.id = cs.timetable_slot_id
        LEFT JOIN subjects subj ON subj.id = ts.subject_id
        WHERE ae.location_marker = :marker
        ORDER BY ae.event_timestamp DESC
        LIMIT 100
        """,
        {"marker": marker},
    )
    counts = {"PHONE": 0, "TALKING": 0, "OUT_OF_SEAT": 0, "HEAD_DOWN": 0, "NOTE_PASSING": 0}
    events = []
    for row in rows:
        counts[row["event_code"]] = counts.get(row["event_code"], 0) + 1
        events.append(
            {
                "id": str(row["id"]),
                "class_session_id": str(row["class_session_id"]),
                "event_code": row["event_code"],
                "event_type": row["event_code"],
                "timestamp": _iso(row["event_timestamp"]),
                "location_marker": row["location_marker"],
                "subject_name": row["subject_name"],
                "review_status": "UNREVIEWED",
            }
        )
    return {
        "desk_marker": marker,
        "counts": counts,
        "total_recorded_events": len(events),
        "events": events,
        "weekly": await _weekly_activity(session, str(student["department_id"]), marker),
    }


async def student_activity_comparison(session: AsyncSession, user: AuthenticatedUser) -> Dict[str, Any]:
    student = await bind_student_context(session, user)
    marker = await student_seat(session, student)
    weekly = await _weekly_activity(session, str(student["department_id"]), marker)
    return {
        "period_label": "Last 7 days vs prior 7 days",
        "current_week_phone": weekly["phone"]["this_week"],
        "previous_week_phone": weekly["phone"]["last_week"],
        "current_week_talking": weekly["talking"]["this_week"],
        "previous_week_talking": weekly["talking"]["last_week"],
        "phone_status": weekly["phone"]["trend"],
        "talking_status": weekly["talking"]["trend"],
        "desk_marker": marker,
        "scope_note": (
            "Counts are anonymous classroom event observations attributed to the student's "
            "desk marker. No behavioural score, grade or personality label is produced."
        ),
    }


async def create_student_sos(
    session: AsyncSession,
    user: AuthenticatedUser,
    room_number: Optional[str] = None,
    notes: Optional[str] = None,
) -> Dict[str, Any]:
    student = await bind_student_context(session, user)
    room_id = None
    if room_number:
        room_id = await _scalar(
            session,
            "SELECT id FROM classrooms WHERE department_id = :dept AND room_number ILIKE :room LIMIT 1",
            {"dept": str(student["department_id"]), "room": room_number},
        )

    incident_code = f"SOS-{datetime.now(timezone.utc):%Y%m%d}-{uuid.uuid4().hex[:6].upper()}"
    row = await _rows(
        session,
        """
        INSERT INTO sos_incidents (
            institution_id, department_id, room_id, reported_by_user_id,
            incident_code, severity, status, location_description, notes
        ) VALUES (
            :institution_id, :department_id, :room_id, :reported_by,
            :code, 'CRITICAL', 'REPORTED', :location, :notes
        )
        RETURNING id, incident_code, status, severity, created_at
        """,
        {
            "institution_id": str(user.institution_id),
            "department_id": str(student["department_id"]),
            "room_id": str(room_id) if room_id else None,
            "reported_by": str(user.id),
            "code": incident_code,
            "location": room_number or f"Section {student['section_name']}",
            "notes": notes,
        },
    )
    incident = row[0]
    await session.execute(
        text(
            """
            INSERT INTO sos_escalation_history (sos_incident_id, actor_user_id, stage, action_taken)
            VALUES (:incident_id, :actor, 'REPORTED', :action)
            """
        ),
        {
            "incident_id": str(incident["id"]),
            "actor": str(user.id),
            "action": notes or "Emergency SOS raised from the student console.",
        },
    )
    return {
        "incident_id": str(incident["id"]),
        "incident_code": incident["incident_code"],
        "status": incident["status"],
        "severity": incident["severity"],
        "reported_at": _iso(incident["created_at"]),
        "message": "Emergency incident recorded. Campus security and the department head have been alerted.",
    }


async def list_student_sos(session: AsyncSession, user: AuthenticatedUser) -> List[Dict[str, Any]]:
    rows = await _rows(
        session,
        """
        SELECT s.id, s.incident_code, s.status, s.severity, s.notes, s.created_at,
               room.room_number,
               (SELECT h.created_at FROM sos_escalation_history h
                 WHERE h.sos_incident_id = s.id ORDER BY h.created_at DESC LIMIT 1) AS last_update
        FROM sos_incidents s
        LEFT JOIN classrooms room ON room.id = s.room_id
        WHERE s.reported_by_user_id = :uid
        ORDER BY s.created_at DESC
        LIMIT 25
        """,
        {"uid": str(user.id)},
    )
    return [
        {
            "id": str(r["id"]),
            "incident_code": r["incident_code"],
            "status": r["status"],
            "severity": r["severity"],
            "room_number": r["room_number"],
            "notes": r["notes"],
            "reported_at": _iso(r["created_at"]),
            "last_update": _iso(r["last_update"]),
        }
        for r in rows
    ]


# ---------------------------------------------------------------------------
# Faculty console
# ---------------------------------------------------------------------------


async def _session_rows(
    session: AsyncSession,
    where: str,
    params: Dict[str, Any],
    order: str = "ORDER BY lower(ts.slot_minutes), cs.created_at",
) -> List[Dict[str, Any]]:
    return await _rows(
        session,
        SESSION_SELECT
        + f"""
        WHERE {where} {order}
        """,
        params,
    )


async def faculty_today_classes(session: AsyncSession, user: AuthenticatedUser) -> Dict[str, Any]:
    faculty = await resolve_faculty(session, user)
    today = date.today()
    today_weekday = [
        "MONDAY",
        "TUESDAY",
        "WEDNESDAY",
        "THURSDAY",
        "FRIDAY",
        "SATURDAY",
        "SUNDAY",
    ][today.weekday()]
    rows = await _session_rows(
        session,
        "cs.session_date = :today AND cs.actual_faculty_id = :faculty_id",
        {"today": today, "faculty_id": str(faculty["id"])},
    )
    items = [_session_item(r) for r in rows]

    startable_rows = await _rows(
        session,
        """
        SELECT ts.id AS timetable_slot_id,
               ts.day_of_week,
               lower(ts.slot_minutes) AS start_minute,
               upper(ts.slot_minutes) AS end_minute,
               subj.id AS subject_id, subj.code AS subject_code, subj.name AS subject_name,
               sec.id AS section_id, sec.name AS section_name,
               rm.id AS room_id, rm.room_number, rm.building,
               (
                   SELECT COUNT(*)
                   FROM student_profiles sp
                   JOIN users su ON su.id = sp.user_id
                   WHERE sp.section_id = ts.section_id
                     AND sp.department_id = ts.department_id
                     AND sp.academic_status = 'ACTIVE'
                     AND su.is_active IS TRUE
               ) AS total_enrolled
        FROM timetable_slots ts
        JOIN timetable_versions tv ON tv.id = ts.timetable_version_id
        JOIN subjects subj ON subj.id = ts.subject_id
        JOIN sections sec ON sec.id = ts.section_id
        JOIN classrooms rm ON rm.id = ts.room_id
        WHERE ts.faculty_id = :faculty_id
          AND ts.department_id = :department_id
          AND ts.day_of_week = :weekday
          AND tv.approval_status = 'PUBLISHED'
          AND subj.is_active IS TRUE
          AND sec.is_active IS TRUE
          AND rm.is_active IS TRUE
          AND NOT EXISTS (
              SELECT 1 FROM class_sessions cs
              WHERE cs.timetable_slot_id = ts.id
                AND cs.session_date = :today
          )
        ORDER BY lower(ts.slot_minutes), subj.code
        """,
        {
            "faculty_id": str(faculty["id"]),
            "department_id": str(faculty["department_id"]),
            "weekday": today_weekday,
            "today": today,
        },
    )
    startable_slots = [
        {
            "timetable_slot_id": str(r["timetable_slot_id"]),
            "subject_id": str(r["subject_id"]),
            "subject_code": r["subject_code"],
            "subject_name": r["subject_name"],
            "section_id": str(r["section_id"]),
            "section_name": r["section_name"],
            "room_number": r["room_number"],
            "building": r["building"],
            "scheduled_time": _hhmm(r["start_minute"]),
            "scheduled_end": _hhmm(r["end_minute"]),
            "day_of_week": r["day_of_week"],
            "total_enrolled": _i(r["total_enrolled"]),
        }
        for r in startable_rows
    ]

    completed = [i for i in items if i["status"] == "COMPLETED"]
    present = sum(i["present_count"] + i["late_count"] for i in completed)
    enrolled = sum(i["total_enrolled"] for i in completed)
    return {
        "today": today,
        "faculty": {"id": str(faculty["id"]), "full_name": faculty["full_name"], "employee_code": faculty["employee_code"]},
        "classes": items,
        "startable_slots": startable_slots,
        "summary": {
            "scheduled": len(items),
            "completed": len(completed),
            "attendance_rate": round((present / enrolled) * 100, 1) if enrolled else 0.0,
            "total_enrolled": enrolled,
        },
    }


async def faculty_dashboard(session: AsyncSession, user: AuthenticatedUser) -> Dict[str, Any]:
    faculty = await resolve_faculty(session, user)
    today = date.today()
    today_rows = await _session_rows(
        session,
        "cs.session_date = :today AND cs.actual_faculty_id = :faculty_id",
        {"today": today, "faculty_id": str(faculty["id"])},
    )
    classes = [_session_item(r) for r in today_rows]

    trend_rows = await _rows(
        session,
        """
        SELECT cs.id, cs.session_date, subj.code AS subject_code, subj.name AS subject_name,
               sec.name AS section_name,
               att.present_count, att.late_count, att.unverified_count,
               att.total_enrolled
        FROM class_sessions cs
        JOIN attendance_sessions att ON att.class_session_id = cs.id
        LEFT JOIN timetable_slots ts ON ts.id = cs.timetable_slot_id
        LEFT JOIN subjects subj ON subj.id = ts.subject_id
        LEFT JOIN sections sec ON sec.id = ts.section_id
        WHERE cs.actual_faculty_id = :faculty_id
          AND cs.status != 'CANCELLED'
        ORDER BY cs.session_date DESC, lower(ts.slot_minutes) DESC
        LIMIT 8
        """,
        {"faculty_id": str(faculty["id"])},
    )
    trend = []
    for r in trend_rows:
        enrolled = _i(r["total_enrolled"])
        present = _i(r["present_count"]) + _i(r["late_count"])
        trend.append(
            {
                "session_id": str(r["id"]),
                "session_date": _iso(r["session_date"]),
                "subject_code": r["subject_code"],
                "subject_name": r["subject_name"],
                "section_name": r["section_name"],
                "present": _i(r["present_count"]),
                "late": _i(r["late_count"]),
                "unverified": _i(r["unverified_count"]),
                "absent": max(enrolled - _i(r["present_count"]) - _i(r["late_count"]) - _i(r["unverified_count"]), 0),
                "total_enrolled": enrolled,
                "attendance_percentage": round((present / enrolled) * 100, 1) if enrolled else 0.0,
            }
        )

    pending_reviews = await _scalar(
        session,
        """
        SELECT COUNT(*) FROM attendance_records ar
        JOIN attendance_sessions att ON att.id = ar.attendance_session_id
        JOIN class_sessions cs ON cs.id = att.class_session_id
        WHERE cs.actual_faculty_id = :faculty_id
          AND ar.status = 'UNVERIFIED'
          AND att.is_finalized IS FALSE
          AND cs.status != 'CANCELLED'
        """,
        {"faculty_id": str(faculty["id"])},
    )
    events_total = await _scalar(
        session,
        """
        SELECT COUNT(*) FROM activity_events ae
        JOIN class_sessions cs ON cs.id = ae.class_session_id
        WHERE cs.actual_faculty_id = :faculty_id
          AND ae.event_timestamp >= now() - INTERVAL '7 days'
        """,
        {"faculty_id": str(faculty["id"])},
    )

    completed = [c for c in classes if c["status"] == "COMPLETED"]
    present = sum(c["present_count"] + c["late_count"] for c in completed)
    enrolled = sum(c["total_enrolled"] for c in completed)

    return {
        "today": today,
        "faculty": {
            "id": str(faculty["id"]),
            "full_name": faculty["full_name"],
            "employee_code": faculty["employee_code"],
            "designation": faculty["designation"],
        },
        "kpis": {
            "classes_today": len(classes),
            "classes_completed": len(completed),
            "attendance_rate_today": round((present / enrolled) * 100, 1) if enrolled else 0.0,
            "pending_reviews": _i(pending_reviews),
            "activity_events_7d": _i(events_total),
        },
        "classes": classes,
        "attendance_trend": trend,
        "alerts": await list_incidents(session, limit=6, user=user),
    }


async def faculty_daily_overview(session: AsyncSession, user: AuthenticatedUser) -> Dict[str, Any]:
    faculty = await resolve_faculty(session, user)
    today = date.today()
    rows = await _session_rows(
        session,
        "cs.session_date = :today AND cs.actual_faculty_id = :faculty_id",
        {"today": today, "faculty_id": str(faculty["id"])},
    )
    classes = []
    for row in rows:
        item = _session_item(row)
        breakdown = await _rows(
            session,
            """
            SELECT ae.event_code, COUNT(*) AS total
            FROM activity_events ae
            WHERE ae.class_session_id = :session_id
            GROUP BY ae.event_code
            """,
            {"session_id": item["id"]},
        )
        item["activity_breakdown"] = {r["event_code"]: _i(r["total"]) for r in breakdown}
        classes.append(item)
    return {"today": today, "classes": classes, "summary": {"sessions": len(classes)}}


async def get_faculty_profile(session: AsyncSession, user: AuthenticatedUser) -> Dict[str, Any]:
    """Returns verified profile details and allocated subjects for the authenticated faculty user."""
    profile_rows = await _rows(
        session,
        """
        SELECT fp.id, fp.employee_code, fp.designation, fp.max_weekly_hours, fp.is_active,
               fp.department_id, d.name AS department_name, d.code AS department_code,
               u.full_name, u.email
        FROM faculty_profiles fp
        JOIN users u ON u.id = fp.user_id
        JOIN departments d ON d.id = fp.department_id
        WHERE fp.user_id = :uid
        """,
        {"uid": str(user.id)},
    )
    if not profile_rows:
        raise NotFoundError("No faculty profile is linked to this account", code="FACULTY_PROFILE_MISSING")
    profile = profile_rows[0]

    allocations = await _rows(
        session,
        """
        SELECT subj.id AS subject_id, subj.code AS subject_code, subj.name AS subject_name,
               subj.credits, sec.id AS section_id, sec.name AS section_name, fsa.academic_term
        FROM faculty_subject_allocations fsa
        JOIN subjects subj ON subj.id = fsa.subject_id
        JOIN sections sec ON sec.id = fsa.section_id
        WHERE fsa.faculty_id = :faculty_id
          AND fsa.department_id = :department_id
          AND subj.is_active IS TRUE
          AND sec.is_active IS TRUE
        ORDER BY fsa.academic_term DESC, subj.code, sec.name
        """,
        {"faculty_id": str(profile["id"]), "department_id": str(profile["department_id"])},
    )
    return {
        "id": str(profile["id"]),
        "full_name": profile["full_name"],
        "email": profile["email"],
        "employee_code": profile["employee_code"],
        "designation": profile["designation"],
        "max_weekly_hours": _i(profile["max_weekly_hours"]),
        "is_active": bool(profile["is_active"]),
        "department_id": str(profile["department_id"]),
        "department_name": profile["department_name"],
        "department_code": profile["department_code"],
        "allocated_subjects": [
            {
                "subject_id": str(a["subject_id"]),
                "subject_code": a["subject_code"],
                "subject_name": a["subject_name"],
                "credits": _i(a["credits"]),
                "section_id": str(a["section_id"]),
                "section_name": a["section_name"],
                "academic_term": a["academic_term"],
            }
            for a in allocations
        ],
    }


async def get_faculty_assigned_roster(session: AsyncSession, user: AuthenticatedUser) -> Dict[str, Any]:
    """
    Returns read-only student rosters strictly scoped to subjects and sections assigned
    to the authenticated faculty member (via published timetable slots or active allocations).
    Excludes private user contact fields and biometric registration records.
    """
    faculty = await resolve_faculty(session, user)
    params = {
        "faculty_id": str(faculty["id"]),
        "department_id": str(faculty["department_id"]),
    }
    assignments = await _rows(
        session,
        """
        SELECT DISTINCT subj.id AS subject_id, subj.code AS subject_code, subj.name AS subject_name,
               sec.id AS section_id, sec.name AS section_name
        FROM (
            SELECT ts.subject_id, ts.section_id
            FROM timetable_slots ts
            JOIN timetable_versions tv ON tv.id = ts.timetable_version_id
            WHERE ts.faculty_id = :faculty_id
              AND ts.department_id = :department_id
              AND tv.approval_status = 'PUBLISHED'
            UNION
            SELECT fsa.subject_id, fsa.section_id
            FROM faculty_subject_allocations fsa
            WHERE fsa.faculty_id = :faculty_id
              AND fsa.department_id = :department_id
        ) assigned
        JOIN subjects subj ON subj.id = assigned.subject_id
        JOIN sections sec ON sec.id = assigned.section_id
        WHERE subj.is_active IS TRUE
          AND sec.is_active IS TRUE
        ORDER BY subj.code, sec.name
        """,
        params,
    )
    if not assignments:
        return {
            "faculty_id": str(faculty["id"]),
            "classes": [],
        }

    student_rows = await _rows(
        session,
        """
        SELECT sp.id AS student_id, sp.section_id, sp.roll_number, sp.enrollment_number,
               sp.academic_status, u.full_name
        FROM student_profiles sp
        JOIN users u ON u.id = sp.user_id
        WHERE sp.department_id = :department_id
          AND sp.academic_status = 'ACTIVE'
          AND u.is_active IS TRUE
          AND sp.section_id IN (
              SELECT ts.section_id
              FROM timetable_slots ts
              JOIN timetable_versions tv ON tv.id = ts.timetable_version_id
              WHERE ts.faculty_id = :faculty_id
                AND ts.department_id = :department_id
                AND tv.approval_status = 'PUBLISHED'
              UNION
              SELECT fsa.section_id
              FROM faculty_subject_allocations fsa
              WHERE fsa.faculty_id = :faculty_id
                AND fsa.department_id = :department_id
          )
        ORDER BY sp.roll_number
        """,
        params,
    )
    students_by_section: Dict[str, List[Dict[str, Any]]] = {}
    for row in student_rows:
        sec_key = str(row["section_id"])
        students_by_section.setdefault(sec_key, []).append(
            {
                "student_id": str(row["student_id"]),
                "full_name": row["full_name"],
                "roll_number": row["roll_number"],
                "enrollment_number": row["enrollment_number"],
                "academic_status": row["academic_status"],
            }
        )

    classes = []
    for item in assignments:
        sec_key = str(item["section_id"])
        sec_students = students_by_section.get(sec_key, [])
        classes.append(
            {
                "subject_id": str(item["subject_id"]),
                "subject_code": item["subject_code"],
                "subject_name": item["subject_name"],
                "section_id": sec_key,
                "section_name": item["section_name"],
                "total_enrolled": len(sec_students),
                "students": sec_students,
            }
        )
    return {
        "faculty_id": str(faculty["id"]),
        "classes": classes,
    }


async def faculty_alerts(session: AsyncSession, user: AuthenticatedUser) -> Dict[str, Any]:
    faculty = await resolve_faculty(session, user)
    rows = await _rows(
        session,
        """
        SELECT a.id, a.alert_code, a.severity, a.status, a.title, a.description, a.created_at,
               cs.id AS class_session_id, room.room_number,
               subj.name AS subject_name
        FROM alerts a
        LEFT JOIN class_sessions cs ON cs.id = a.class_session_id
        LEFT JOIN classrooms room ON room.id = cs.actual_room_id
        LEFT JOIN timetable_slots ts ON ts.id = cs.timetable_slot_id
        LEFT JOIN subjects subj ON subj.id = ts.subject_id
        WHERE a.status IN ('ACTIVE', 'ACKNOWLEDGED')
          AND (a.class_session_id IS NULL OR cs.actual_faculty_id = :faculty_id)
        ORDER BY a.created_at DESC
        LIMIT 25
        """,
        {"faculty_id": str(faculty["id"])},
    )
    alerts = [
        {
            "id": str(r["id"]),
            "source": "ALERT",
            "incident_code": r["alert_code"],
            "class_session_id": str(r["class_session_id"]) if r["class_session_id"] else None,
            "room_number": r["room_number"],
            "subject_name": r["subject_name"],
            "incident_type": "ACTIVITY_ALERT",
            "severity": r["severity"],
            "title": r["title"],
            "description": r["description"],
            "status": r["status"],
            "timestamp": _iso(r["created_at"]),
        }
        for r in rows
    ]
    return {"faculty_id": str(faculty["id"]), "alerts": alerts, "incidents": await list_incidents(session, limit=25, user=user)}


async def class_log(session: AsyncSession, user: AuthenticatedUser, session_id: str) -> Dict[str, Any]:
    await _authorize_session_staff_access(session, user, session_id)
    rows = await _session_rows(session, "cs.id = :session_id", {"session_id": session_id})
    if not rows:
        raise NotFoundError("Class session not found in your permitted scope", code="SESSION_NOT_FOUND")
    item = _session_item(rows[0])

    breakdown = await _rows(
        session,
        "SELECT status, COUNT(*) AS total FROM attendance_records ar "
        "JOIN attendance_sessions att ON att.id = ar.attendance_session_id "
        "WHERE att.class_session_id = :session_id GROUP BY status",
        {"session_id": session_id},
    )
    events = await _rows(
        session,
        """
        SELECT event_code, COUNT(*) AS total,
               COUNT(DISTINCT location_marker) AS desks
        FROM activity_events WHERE class_session_id = :session_id
        GROUP BY event_code
        """,
        {"session_id": session_id},
    )
    return {
        "session": item,
        "attendance_breakdown": {r["status"]: _i(r["total"]) for r in breakdown},
        "activity_breakdown": {r["event_code"]: {"total": _i(r["total"]), "desks": _i(r["desks"])} for r in events},
        "attendance_rate": round(
            ((item["present_count"] + item["late_count"]) / item["total_enrolled"]) * 100, 1
        )
        if item["total_enrolled"]
        else 0.0,
    }


async def attendance_session_detail(
    session: AsyncSession, user: AuthenticatedUser, session_id: str
) -> Dict[str, Any]:
    await _authorize_session_staff_access(session, user, session_id)
    header = await _rows(
        session,
        SESSION_SELECT + " WHERE cs.id = :session_id",
        {"session_id": session_id},
    )
    if not header:
        raise NotFoundError("Class session not found in your permitted scope", code="SESSION_NOT_FOUND")
    item = _session_item(header[0])
    att_id = header[0]["attendance_session_id"]
    if not att_id:
        raise NotFoundError("Attendance has not been started for this session", code="ATTENDANCE_NOT_STARTED")

    records = await _rows(
        session,
        """
        SELECT ar.id, ar.status, ar.confidence_score, ar.manual_override, ar.created_at,
               sp.id AS student_id, sp.roll_number, u.full_name
        FROM attendance_records ar
        JOIN student_profiles sp ON sp.id = ar.student_id
        JOIN users u ON u.id = sp.user_id
        WHERE ar.attendance_session_id = :att_id
        ORDER BY sp.roll_number
        """,
        {"att_id": str(att_id)},
    )
    live_unfinalized = item["status"] == "IN_PROGRESS" and not bool(header[0]["is_finalized"])
    ready_student_ids: Optional[set[str]] = None
    if live_unfinalized:
        if user.role == "FACULTY":
            await set_class_session_context(session, session_id)
        ready_rows = await _rows(
            session,
            """
            SELECT sfr.student_id
            FROM student_face_registrations sfr
            JOIN attendance_records ar ON ar.student_id = sfr.student_id
            WHERE ar.attendance_session_id = :att_id
              AND sfr.status = 'REGISTERED'
              AND sfr.consent_granted IS TRUE
            """,
            {"att_id": str(att_id)},
        )
        ready_student_ids = {str(reg["student_id"]) for reg in ready_rows}

    return {
        "id": str(att_id),
        "class_session_id": item["id"],
        "subject_name": item["subject_name"],
        "subject_code": item["subject_code"],
        "section_name": item["section_name"],
        "room_number": item["room_number"],
        "status": "FINALIZED" if header[0]["is_finalized"] else ("ACTIVE" if item["status"] == "IN_PROGRESS" else "CLOSED"),
        "started_at": _iso(header[0]["started_at"]),
        "closed_at": _iso(header[0]["ended_at"] or header[0]["finalized_at"]),
        "detected_faces_count": None,
        "verified_matches_count": item["present_count"] + item["late_count"],
        "pending_reviews_count": 0 if header[0]["is_finalized"] else item["unverified_count"],
        "present_count": item["present_count"],
        "late_count": item["late_count"],
        "unverified_count": item["unverified_count"],
        "absent_count": item["absent_count"],
        "total_enrolled": item["total_enrolled"],
        "is_finalized": bool(header[0]["is_finalized"]),
        "records": [
            {
                "id": str(r["id"]),
                "student_id": str(r["student_id"]),
                "student_name": r["full_name"],
                "roll_number": r["roll_number"],
                "status": r["status"],
                "confidence_score": _f(r["confidence_score"]) if r["confidence_score"] is not None else None,
                "verified_by_photo": r["confidence_score"] is not None,
                "manual_override": bool(r["manual_override"]),
                "face_registered_ready": (
                    str(r["student_id"]) in ready_student_ids
                    if ready_student_ids is not None
                    else None
                ),
                "marked_at": _iso(r["created_at"]),
            }
            for r in records
        ],
    }


async def override_attendance_record(
    session: AsyncSession,
    user: AuthenticatedUser,
    session_id: str,
    record_id: str,
    new_status: str,
    reason: str,
) -> Dict[str, Any]:
    await _authorize_session_staff_access(session, user, session_id)
    if new_status not in {"PRESENT", "LATE", "UNVERIFIED", "ABSENT"}:
        raise ConflictError("Unsupported attendance status", code="INVALID_STATUS")
    if not reason or len(reason.strip()) < 5:
        raise ConflictError("A written justification of at least 5 characters is required", code="REASON_REQUIRED")

    row = await _rows(
        session,
        """
        SELECT ar.id, ar.status, ar.attendance_session_id, att.class_session_id, att.is_finalized
        FROM attendance_records ar
        JOIN attendance_sessions att ON att.id = ar.attendance_session_id
        JOIN class_sessions cs ON cs.id = att.class_session_id
        WHERE ar.id = :record_id AND cs.id = :session_id
        """,
        {"record_id": record_id, "session_id": session_id},
    )
    if not row:
        raise NotFoundError("Attendance record not found for this session", code="RECORD_NOT_FOUND")
    record = row[0]
    if record["is_finalized"]:
        raise ConflictError("Attendance session is finalized and can no longer be edited", code="SESSION_FINALIZED")

    await session.execute(
        text(
            """
            UPDATE attendance_records
            SET status = :status, manual_override = true
            WHERE id = :record_id
            """
        ),
        {"status": new_status, "record_id": record_id},
    )
    await session.execute(
        text(
            """
            INSERT INTO attendance_verification_audits
                (attendance_record_id, actor_user_id, old_status, new_status, reason)
            VALUES (:record_id, :actor, :old_status, :new_status, :reason)
            """
        ),
        {
            "record_id": record_id,
            "actor": str(user.id),
            "old_status": record["status"],
            "new_status": new_status,
            "reason": reason.strip(),
        },
    )
    await recompute_attendance_counts(session, str(record["attendance_session_id"]))
    return {
        "record_id": record_id,
        "old_status": record["status"],
        "new_status": new_status,
        "manual_override": True,
        "audited": True,
    }


async def finalize_attendance_session(
    session: AsyncSession, user: AuthenticatedUser, session_id: str
) -> Dict[str, Any]:
    await _authorize_session_staff_access(session, user, session_id)
    row = await _rows(
        session,
        """
        SELECT att.id, att.is_finalized, cs.status AS class_status, cs.ended_at
        FROM attendance_sessions att
        JOIN class_sessions cs
          ON cs.id = att.class_session_id
         AND cs.department_id = att.department_id
        WHERE cs.id = :session_id
        FOR UPDATE OF att, cs
        """,
        {"session_id": session_id},
    )
    if not row:
        raise NotFoundError("Attendance session not found", code="ATTENDANCE_NOT_FOUND")
    if row[0]["class_status"] == "CANCELLED":
        raise ConflictError(
            "Cancelled class sessions cannot be finalized",
            code="SESSION_CANCELLED",
        )
    if row[0]["is_finalized"]:
        raise ConflictError("Attendance session is already finalized", code="ALREADY_FINALIZED")

    att_id = str(row[0]["id"])
    await recompute_attendance_counts(session, att_id)
    await session.execute(
        text(
            """
            UPDATE attendance_sessions
            SET is_finalized = true,
                finalized_at = COALESCE(finalized_at, CURRENT_TIMESTAMP)
            WHERE id = :att_id
            """
        ),
        {"att_id": att_id},
    )
    await session.execute(
        text(
            """
            UPDATE class_sessions
            SET status = 'COMPLETED',
                ended_at = COALESCE(ended_at, CURRENT_TIMESTAMP)
            WHERE id = :session_id
              AND status IN ('SCHEDULED', 'IN_PROGRESS')
            """
        ),
        {"session_id": session_id},
    )
    return {
        "session_id": session_id,
        "attendance_session_id": att_id,
        "is_finalized": True,
        "class_session_status": "COMPLETED",
    }


async def start_attendance_session(
    session: AsyncSession,
    user: AuthenticatedUser,
    *,
    class_session_id: Optional[uuid.UUID] = None,
    timetable_slot_id: Optional[uuid.UUID] = None,
) -> Dict[str, Any]:
    """
    Start/open an IN_PROGRESS class session and initialize UNVERIFIED attendance records
    for every active student enrolled in the session's section.
    Never creates ABSENT rows or touches unrelated sessions.
    """
    if (class_session_id is None) == (timetable_slot_id is None):
        raise ConflictError("Provide exactly one of class_session_id or timetable_slot_id", code="INVALID_START_TARGET")

    faculty = await resolve_faculty(session, user)
    faculty_id = str(faculty["id"])
    dept_id = str(faculty["department_id"])
    today = date.today()
    today_weekday = [
        "MONDAY",
        "TUESDAY",
        "WEDNESDAY",
        "THURSDAY",
        "FRIDAY",
        "SATURDAY",
        "SUNDAY",
    ][today.weekday()]

    lock_key = (
        f"att_start:cs:{class_session_id}"
        if class_session_id is not None
        else f"att_start:slot:{timetable_slot_id}:{today.isoformat()}"
    )
    await session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:lk))"), {"lk": lock_key})

    resolved_slot_id: Optional[uuid.UUID] = timetable_slot_id
    section_id: Optional[str] = None
    cs_id: Optional[str] = None

    if class_session_id is not None:
        cs_rows = await _rows(
            session,
            """
            SELECT cs.id, cs.department_id, cs.timetable_slot_id, cs.actual_faculty_id,
                   cs.status, ts.section_id
            FROM class_sessions cs
            LEFT JOIN timetable_slots ts ON ts.id = cs.timetable_slot_id AND ts.department_id = cs.department_id
            WHERE cs.id = :cs_id AND cs.department_id = :dept_id
            FOR UPDATE OF cs
            """,
            {"cs_id": str(class_session_id), "dept_id": dept_id},
        )
        if not cs_rows:
            raise NotFoundError("Class session not found in authorized department", code="SESSION_NOT_FOUND")
        cs_row = cs_rows[0]
        if str(cs_row["actual_faculty_id"]) != faculty_id:
            raise PermissionDeniedError(
                "You are not the assigned faculty for this class session",
                code="SESSION_NOT_ASSIGNED_TO_FACULTY",
            )
        if cs_row["status"] in {"COMPLETED", "CANCELLED"}:
            raise ConflictError(
                "Completed or cancelled class sessions cannot start attendance",
                code="SESSION_CLOSED",
            )
        if not cs_row["timetable_slot_id"] or not cs_row["section_id"]:
            raise ConflictError("Class session has no linked timetable section", code="SESSION_SECTION_UNAVAILABLE")

        cs_id = str(cs_row["id"])
        resolved_slot_id = cs_row["timetable_slot_id"]
        section_id = str(cs_row["section_id"])
        if cs_row["status"] == "SCHEDULED":
            await session.execute(
                text(
                    """
                    UPDATE class_sessions
                    SET status = 'IN_PROGRESS', started_at = COALESCE(started_at, CURRENT_TIMESTAMP)
                    WHERE id = :cs_id
                    """
                ),
                {"cs_id": cs_id},
            )
    else:
        slot_rows = await _rows(
            session,
            """
            SELECT ts.id AS slot_id, ts.department_id, ts.faculty_id, ts.section_id, ts.room_id,
                   ts.day_of_week, tv.approval_status,
                   sec.is_active AS section_active, sub.is_active AS subject_active, rm.is_active AS room_active
            FROM timetable_slots ts
            JOIN timetable_versions tv ON tv.id = ts.timetable_version_id
            JOIN sections sec ON sec.id = ts.section_id
            JOIN subjects sub ON sub.id = ts.subject_id
            JOIN classrooms rm ON rm.id = ts.room_id
            WHERE ts.id = :slot_id AND ts.department_id = :dept_id
            """,
            {"slot_id": str(timetable_slot_id), "dept_id": dept_id},
        )
        if not slot_rows:
            raise NotFoundError("Timetable slot not found in authorized department", code="TIMETABLE_SLOT_NOT_FOUND")
        slot = slot_rows[0]
        if str(slot["faculty_id"]) != faculty_id:
            raise PermissionDeniedError(
                "You are not the assigned faculty for this timetable slot",
                code="SLOT_NOT_ASSIGNED_TO_FACULTY",
            )
        if slot["approval_status"] != "PUBLISHED":
            raise ConflictError("Only published timetable slots can start attendance", code="TIMETABLE_NOT_PUBLISHED")
        if slot["day_of_week"] != today_weekday:
            raise ConflictError(
                f"Slot is scheduled for {slot['day_of_week']}, not {today_weekday}",
                code="SLOT_NOT_SCHEDULED_TODAY",
            )
        if not (slot["section_active"] and slot["subject_active"] and slot["room_active"]):
            raise ConflictError("Cannot start attendance for an inactive section, subject, or room", code="ACADEMIC_ENTITY_INACTIVE")

        section_id = str(slot["section_id"])
        existing_cs = await _rows(
            session,
            """
            SELECT id, status, actual_faculty_id
            FROM class_sessions
            WHERE timetable_slot_id = :slot_id
              AND session_date = :today
              AND department_id = :dept_id
            FOR UPDATE
            """,
            {"slot_id": str(timetable_slot_id), "today": today, "dept_id": dept_id},
        )
        if existing_cs:
            cs_row = existing_cs[0]
            if str(cs_row["actual_faculty_id"]) != faculty_id:
                raise PermissionDeniedError(
                    "Today's session for this slot is assigned to another faculty member",
                    code="SESSION_NOT_ASSIGNED_TO_FACULTY",
                )
            if cs_row["status"] in {"COMPLETED", "CANCELLED"}:
                raise ConflictError("Today's session for this slot is already closed", code="SESSION_CLOSED")
            cs_id = str(cs_row["id"])
            if cs_row["status"] == "SCHEDULED":
                await session.execute(
                    text(
                        """
                        UPDATE class_sessions
                        SET status = 'IN_PROGRESS', started_at = COALESCE(started_at, CURRENT_TIMESTAMP)
                        WHERE id = :cs_id
                        """
                    ),
                    {"cs_id": cs_id},
                )
        else:
            new_cs_id = uuid.uuid4()
            await session.execute(
                text(
                    """
                    INSERT INTO class_sessions
                        (id, department_id, timetable_slot_id, actual_faculty_id, actual_room_id,
                         session_date, status, is_demo_fixture, started_at)
                    VALUES
                        (:cs_id, :dept_id, :slot_id, :fac_id, :room_id,
                         :session_date, 'IN_PROGRESS', false, CURRENT_TIMESTAMP)
                    """
                ),
                {
                    "cs_id": str(new_cs_id),
                    "dept_id": dept_id,
                    "slot_id": str(timetable_slot_id),
                    "fac_id": faculty_id,
                    "room_id": str(slot["room_id"]),
                    "session_date": today,
                },
            )
            cs_id = str(new_cs_id)

    active_students = await _rows(
        session,
        """
        SELECT sp.id AS student_id
        FROM student_profiles sp
        JOIN users u ON u.id = sp.user_id
        WHERE sp.section_id = :section_id
          AND sp.department_id = :dept_id
          AND sp.academic_status = 'ACTIVE'
          AND u.is_active IS TRUE
        ORDER BY sp.roll_number ASC
        """,
        {"section_id": section_id, "dept_id": dept_id},
    )

    att_rows = await _rows(
        session,
        """
        SELECT id, is_finalized, total_enrolled
        FROM attendance_sessions
        WHERE class_session_id = :cs_id AND department_id = :dept_id
        FOR UPDATE
        """,
        {"cs_id": cs_id, "dept_id": dept_id},
    )

    already_started = False
    initialized_count = 0
    if att_rows:
        att_row = att_rows[0]
        if att_row["is_finalized"]:
            raise ConflictError("Attendance session is already finalized", code="SESSION_FINALIZED")
        att_id = str(att_row["id"])
        already_started = True
    else:
        new_att_id = uuid.uuid4()
        att_id = str(new_att_id)
        await session.execute(
            text(
                """
                INSERT INTO attendance_sessions
                    (id, department_id, class_session_id, present_count, late_count,
                     unverified_count, total_enrolled, is_finalized)
                VALUES
                    (:att_id, :dept_id, :cs_id, 0, 0, :enrolled, :enrolled, false)
                """
            ),
            {
                "att_id": att_id,
                "dept_id": dept_id,
                "cs_id": cs_id,
                "enrolled": len(active_students),
            },
        )

    for stu in active_students:
        ins = await session.execute(
            text(
                """
                INSERT INTO attendance_records
                    (attendance_session_id, student_id, status, confidence_score, manual_override)
                VALUES
                    (:att_id, :student_id, 'UNVERIFIED', NULL, false)
                ON CONFLICT (attendance_session_id, student_id) DO NOTHING
                RETURNING id
                """
            ),
            {"att_id": att_id, "student_id": str(stu["student_id"])},
        )
        if ins.scalar_one_or_none() is not None:
            initialized_count += 1

    await recompute_attendance_counts(session, att_id)
    total_records = await _scalar(
        session,
        "SELECT COUNT(*) FROM attendance_records WHERE attendance_session_id = :att_id",
        {"att_id": att_id},
    )
    await session.execute(
        text("UPDATE attendance_sessions SET total_enrolled = GREATEST(total_enrolled, :cnt) WHERE id = :att_id"),
        {"cnt": _i(total_records), "att_id": att_id},
    )

    return {
        "class_session_id": uuid.UUID(cs_id),
        "attendance_session_id": uuid.UUID(att_id),
        "timetable_slot_id": resolved_slot_id,
        "session_status": "IN_PROGRESS",
        "already_started": already_started,
        "total_enrolled": max(len(active_students), _i(total_records)),
        "initialized_unverified_count": initialized_count,
    }


async def apply_biometric_identifications(
    session: AsyncSession,
    user: AuthenticatedUser,
    session_id: str,
    detections: List[Any],
    *,
    ip_address: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Transactionally apply faculty-reviewed biometric candidate confirmations as PRESENT.

    Safeguards:
    - Rejects automated MATCHED/UNCERTAIN proposals when BIOMETRIC_IDENTIFICATION_ENABLED=false.
    - Enforces FACULTY assignment on an active IN_PROGRESS non-finalized session.
    - Rejects duplicate student_ids within a single batch and rejects students outside session roster.
    - Forces manual_override=true whenever BIOMETRIC_THRESHOLDS_CALIBRATED=false or faculty picked manually.
    - NEVER marks any student ABSENT; unclassified students stay UNVERIFIED until explicit faculty action.
    """
    if not settings.BIOMETRIC_IDENTIFICATION_ENABLED and any(
        d.outcome in ("MATCHED", "UNCERTAIN") for d in detections
    ):
        raise AppException(
            message="Biometric candidate confirmation is disabled while BIOMETRIC_IDENTIFICATION_ENABLED=false.",
            code="BIOMETRIC_IDENTIFICATION_DISABLED",
            status_code=503,
        )

    try:
        cs_uuid = validate_uuid_input(session_id, "class_session_id")
    except ValueError as exc:
        raise AppException(message=str(exc), code="INVALID_SESSION_ID", status_code=422) from exc

    faculty = await resolve_faculty(session, user)
    faculty_id = str(faculty["id"])
    dept_id = str(faculty["department_id"])

    seen_ids = set()
    for item in detections:
        if item.student_id in seen_ids:
            raise ConflictError(
                f"Duplicate student_id {item.student_id} in biometric confirmation batch.",
                code="DUPLICATE_STUDENT_IN_BATCH",
            )
        seen_ids.add(item.student_id)

    sess_rows = await _rows(
        session,
        """
        SELECT cs.id AS cs_id, cs.status AS cs_status, cs.actual_faculty_id,
               att.id AS att_id, att.is_finalized, att.total_enrolled
        FROM class_sessions cs
        LEFT JOIN attendance_sessions att
          ON att.class_session_id = cs.id AND att.department_id = cs.department_id
        WHERE cs.id = :cs_id AND cs.department_id = :dept_id
        FOR UPDATE OF cs
        """,
        {"cs_id": str(cs_uuid), "dept_id": dept_id},
    )
    if not sess_rows:
        raise NotFoundError("Class session not found in authorized department", code="SESSION_NOT_FOUND")
    sess = sess_rows[0]
    if str(sess["actual_faculty_id"]) != faculty_id:
        raise PermissionDeniedError(
            "You are not the assigned faculty for this class session",
            code="SESSION_NOT_ASSIGNED_TO_FACULTY",
        )
    if not sess["att_id"]:
        raise NotFoundError("Attendance session has not been started yet", code="ATTENDANCE_NOT_STARTED")

    att_id = str(sess["att_id"])
    att_lock = await _rows(
        session,
        "SELECT id, is_finalized FROM attendance_sessions WHERE id = :att_id FOR UPDATE",
        {"att_id": att_id},
    )
    if att_lock and att_lock[0]["is_finalized"]:
        raise ConflictError("Attendance session is finalized and can no longer be edited", code="SESSION_FINALIZED")
    if sess["cs_status"] != "IN_PROGRESS":
        raise ConflictError(
            "Biometric confirmations apply only while the class session is IN_PROGRESS",
            code="SESSION_NOT_IN_PROGRESS",
        )

    roster_rows = await _rows(
        session,
        """
        SELECT ar.id AS record_id, ar.student_id, ar.status, ar.confidence_score, ar.manual_override,
               sp.roll_number, sp.academic_status, u.full_name, u.is_active AS user_active
        FROM attendance_records ar
        JOIN student_profiles sp ON sp.id = ar.student_id
        JOIN users u ON u.id = sp.user_id
        WHERE ar.attendance_session_id = :att_id
        FOR UPDATE OF ar
        """,
        {"att_id": att_id},
    )
    by_student: Dict[uuid.UUID, Dict[str, Any]] = {
        (r["student_id"] if isinstance(r["student_id"], uuid.UUID) else uuid.UUID(str(r["student_id"]))): r
        for r in roster_rows
    }

    for item in detections:
        rec = by_student.get(item.student_id)
        if rec is None:
            raise AppException(
                message=f"Student {item.student_id} is not enrolled in this attendance session roster.",
                code="STUDENT_NOT_IN_SESSION_ROSTER",
                status_code=422,
            )
        if rec["academic_status"] != "ACTIVE" or not rec["user_active"]:
            raise ConflictError(
                f"Student {rec['roll_number']} is not active and cannot be marked via biometric review.",
                code="STUDENT_INACTIVE",
            )

    thresholds_calibrated = bool(settings.BIOMETRIC_THRESHOLDS_CALIBRATED)
    applied_count = 0
    unchanged_present_count = 0
    results: List[Dict[str, Any]] = []

    for item in detections:
        rec = by_student[item.student_id]
        old_status = rec["status"]

        # Uncalibrated provisional thresholds MUST remain human-confirmed overrides.
        is_manual = (not thresholds_calibrated) or item.selected_manually or (item.outcome != "MATCHED")
        score_decimal = (
            Decimal(str(round(item.confidence_score, 4)))
            if item.confidence_score is not None
            else None
        )

        if item.outcome == "MATCHED" and thresholds_calibrated and not item.selected_manually:
            tag = "BIOMETRIC_MATCH_CONFIRMED"
        elif item.outcome == "MATCHED":
            tag = "BIOMETRIC_PROVISIONAL_CONFIRMED"
        elif item.outcome == "UNCERTAIN":
            tag = "BIOMETRIC_UNCERTAIN_RESOLVED"
        else:
            tag = "BIOMETRIC_MANUAL_CONFIRM"

        det_part = f" det={item.detection_id}" if item.detection_id else ""
        score_part = f" score={float(score_decimal):.4f}" if score_decimal is not None else ""
        note_part = f" · {item.note.strip()}" if item.note and item.note.strip() else ""
        audit_reason = f"{tag}{det_part}{score_part}{note_part}"

        changed = (
            old_status != "PRESENT"
            or rec["confidence_score"] != score_decimal
            or bool(rec["manual_override"]) != is_manual
        )
        audit_recorded = False

        if changed:
            await session.execute(
                text(
                    """
                    UPDATE attendance_records
                    SET status = 'PRESENT',
                        confidence_score = :conf,
                        manual_override = :manual
                    WHERE id = :rec_id
                    """
                ),
                {
                    "conf": score_decimal,
                    "manual": is_manual,
                    "rec_id": str(rec["record_id"]),
                },
            )
            await session.execute(
                text(
                    """
                    INSERT INTO attendance_verification_audits
                        (attendance_record_id, actor_user_id, old_status, new_status, reason, ip_address)
                    VALUES
                        (:rec_id, :actor, :old_status, 'PRESENT', :reason, :ip_addr)
                    """
                ),
                {
                    "rec_id": str(rec["record_id"]),
                    "actor": str(user.id),
                    "old_status": old_status,
                    "reason": audit_reason,
                    "ip_addr": ip_address,
                },
            )
            applied_count += 1
            audit_recorded = True
        else:
            unchanged_present_count += 1

        results.append(
            {
                "record_id": uuid.UUID(str(rec["record_id"])),
                "student_id": item.student_id,
                "roll_number": rec["roll_number"],
                "student_name": rec["full_name"],
                "old_status": old_status,
                "new_status": "PRESENT",
                "confidence_score": float(score_decimal) if score_decimal is not None else None,
                "manual_override": is_manual,
                "audit_recorded": audit_recorded,
            }
        )

    await recompute_attendance_counts(session, att_id)
    summary_rows = await _rows(
        session,
        """
        SELECT present_count, late_count, unverified_count, total_enrolled
        FROM attendance_sessions
        WHERE id = :att_id
        """,
        {"att_id": att_id},
    )
    summary = summary_rows[0]
    p_cnt = _i(summary["present_count"])
    l_cnt = _i(summary["late_count"])
    u_cnt = _i(summary["unverified_count"])
    tot_cnt = _i(summary["total_enrolled"])

    calibration_status = "CALIBRATED" if thresholds_calibrated else "PROVISIONAL_UNVALIDATED"
    return {
        "class_session_id": cs_uuid,
        "attendance_session_id": uuid.UUID(att_id),
        "calibration_status": calibration_status,
        "applied_count": applied_count,
        "unchanged_present_count": unchanged_present_count,
        "remaining_unverified_count": u_cnt,
        "present_count": p_cnt,
        "late_count": l_cnt,
        "unverified_count": u_cnt,
        "absent_count": max(tot_cnt - p_cnt - l_cnt - u_cnt, 0),
        "total_enrolled": tot_cnt,
        "absent_auto_marked": False,
        "results": results,
        "note": (
            "Reviewed student matches applied as PRESENT. Unmatched students remain UNVERIFIED and "
            "are never automatically marked ABSENT."
        ),
    }


async def session_activity_summary(
    session: AsyncSession, user: AuthenticatedUser, session_id: str
) -> Dict[str, Any]:
    await _authorize_session_staff_access(session, user, session_id)
    rows = await _rows(
        session,
        """
        SELECT ae.event_code, ae.location_marker, COUNT(*) AS total
        FROM activity_events ae
        WHERE ae.class_session_id = :session_id
        GROUP BY ae.event_code, ae.location_marker
        """,
        {"session_id": session_id},
    )
    if not rows:
        return {"class_session_id": session_id, "students": [], "total_events": 0}

    markers = sorted({r["location_marker"] for r in rows if r["location_marker"]})
    students = await _rows(
        session,
        """
        SELECT sp.id, sp.roll_number, u.full_name,
               ROW_NUMBER() OVER (ORDER BY sp.roll_number) - 1 AS idx,
               sp.section_id
        FROM student_profiles sp
        JOIN users u ON u.id = sp.user_id
        JOIN class_sessions cs ON cs.id = :session_id
        JOIN timetable_slots ts ON ts.id = cs.timetable_slot_id
        WHERE sp.section_id = ts.section_id
        """,
        {"session_id": session_id},
    )
    by_marker: Dict[str, Dict[str, int]] = {}
    for r in rows:
        if not r["location_marker"]:
            continue
        bucket = by_marker.setdefault(r["location_marker"], {})
        bucket[r["event_code"]] = bucket.get(r["event_code"], 0) + _i(r["total"])

    summary = []
    for s in students:
        marker = seat_marker(int(s["idx"]))
        counts = by_marker.get(marker, {})
        summary.append(
            {
                "student_id": str(s["id"]),
                "student_name": s["full_name"],
                "roll_number": s["roll_number"],
                "desk_marker": marker,
                "phone_event_count": counts.get("PHONE", 0),
                "talking_event_count": counts.get("TALKING", 0),
                "other_event_count": sum(v for k, v in counts.items() if k not in ("PHONE", "TALKING")),
                "total_recorded_events": sum(counts.values()),
            }
        )
    summary.sort(key=lambda x: x["total_recorded_events"], reverse=True)
    return {
        "class_session_id": session_id,
        "students": summary,
        "total_events": sum(_i(r["total"]) for r in rows),
        "covered_desks": len(markers),
    }


# ---------------------------------------------------------------------------
# HOD console
# ---------------------------------------------------------------------------


async def hod_dashboard(session: AsyncSession, user: AuthenticatedUser) -> Dict[str, Any]:
    if not user.department_id:
        raise NotFoundError("Department scope is not assigned to this account", code="DEPARTMENT_MISSING")
    today = date.today()
    dept = await _rows(
        session,
        """
        SELECT d.id, d.code, d.name, i.name AS institution_name, i.code AS institution_code,
               i.timezone
        FROM departments d JOIN institutions i ON i.id = d.institution_id
        WHERE d.id = :dept_id
        """,
        {"dept_id": str(user.department_id)},
    )
    if not dept:
        raise NotFoundError("Department scope is not assigned to this account", code="DEPARTMENT_MISSING")
    department = dept[0]

    sessions_rows = await _session_rows(
        session, "cs.session_date = :today", {"today": today}
    )
    sessions_today = [_session_item(r) for r in sessions_rows]

    counts = await _rows(
        session,
        """
        SELECT
          (SELECT COUNT(*)
           FROM student_profiles sp
           JOIN users u ON u.id = sp.user_id
           JOIN sections s ON s.id = sp.section_id
           WHERE u.is_active IS TRUE AND sp.academic_status = 'ACTIVE' AND s.is_active IS TRUE) AS students,
          (SELECT COUNT(*)
           FROM faculty_profiles fp
           JOIN users u ON u.id = fp.user_id
           WHERE fp.is_active IS TRUE AND u.is_active IS TRUE) AS faculty,
          (SELECT COUNT(*) FROM sections WHERE is_active IS TRUE) AS sections,
          (SELECT COUNT(*) FROM subjects WHERE is_active IS TRUE) AS subjects,
          (SELECT COUNT(*)
           FROM attendance_records ar
           JOIN attendance_sessions att ON att.id = ar.attendance_session_id
           JOIN class_sessions cs ON cs.id = att.class_session_id
           WHERE cs.status = 'COMPLETED' AND att.is_finalized IS TRUE) AS attendance_records
        """,
        {},
    )
    base = counts[0]

    today_att = await _rows(
        session,
        """
        SELECT COUNT(*) FILTER (WHERE ar.status IN ('PRESENT','LATE')) AS present,
               COUNT(*) AS total
        FROM attendance_records ar
        JOIN attendance_sessions att ON att.id = ar.attendance_session_id
        JOIN class_sessions cs ON cs.id = att.class_session_id
        WHERE cs.session_date = :today
          AND cs.status = 'COMPLETED'
          AND att.is_finalized IS TRUE
        """,
        {"today": today},
    )
    present = _i(today_att[0]["present"])
    total_records = _i(today_att[0]["total"])

    subject_rows = await _rows(
        session,
        """
        SELECT subj.code AS subject_code, subj.name AS subject_name,
               COUNT(ar.id) FILTER (WHERE cs.status = 'COMPLETED' AND att.is_finalized IS TRUE) AS total,
               COUNT(*) FILTER (WHERE cs.status = 'COMPLETED' AND att.is_finalized IS TRUE AND ar.status IN ('PRESENT','LATE')) AS present
        FROM subjects subj
        LEFT JOIN timetable_slots ts ON ts.subject_id = subj.id
        LEFT JOIN class_sessions cs ON cs.timetable_slot_id = ts.id
        LEFT JOIN attendance_sessions att ON att.class_session_id = cs.id
        LEFT JOIN attendance_records ar ON ar.attendance_session_id = att.id
        WHERE subj.is_active IS TRUE
        GROUP BY subj.id, subj.code, subj.name
        ORDER BY subj.code
        """,
        {},
    )
    subject_attendance = [
        {
            "subject_code": r["subject_code"],
            "subject_name": r["subject_name"],
            "records": _i(r["total"]),
            "present": _i(r["present"]),
            "attendance_percentage": round((_i(r["present"]) / _i(r["total"])) * 100, 1) if _i(r["total"]) else 0.0,
        }
        for r in subject_rows
    ]

    faculty_rows = await _rows(
        session,
        """
        SELECT fp.id, u.full_name, fp.employee_code, fp.designation, fp.max_weekly_hours,
               COUNT(DISTINCT cs.id) FILTER (WHERE cs.status = 'COMPLETED') AS sessions_conducted,
               COUNT(DISTINCT ts.id) AS weekly_slots
        FROM faculty_profiles fp
        JOIN users u ON u.id = fp.user_id
        LEFT JOIN timetable_slots ts ON ts.faculty_id = fp.id AND EXISTS (
            SELECT 1 FROM timetable_versions tv
            WHERE tv.id = ts.timetable_version_id AND tv.approval_status = 'PUBLISHED'
        )
        LEFT JOIN class_sessions cs ON cs.actual_faculty_id = fp.id
        WHERE fp.is_active IS TRUE AND u.is_active IS TRUE
        GROUP BY fp.id, u.full_name, fp.employee_code, fp.designation, fp.max_weekly_hours
        ORDER BY u.full_name
        """,
        {},
    )
    faculty = [
        {
            "id": str(r["id"]),
            "full_name": r["full_name"],
            "employee_code": r["employee_code"],
            "designation": r["designation"],
            "max_weekly_hours": _i(r["max_weekly_hours"]),
            "sessions_conducted": _i(r["sessions_conducted"]),
            "weekly_slots": _i(r["weekly_slots"]),
        }
        for r in faculty_rows
    ]

    at_risk, at_risk_total = await _student_attendance_rows_with_total(
        session, threshold=75.0, limit=10
    )

    return {
        "department": {
            "id": str(department["id"]),
            "code": department["code"],
            "name": department["name"],
        },
        "institution": {
            "name": department["institution_name"],
            "code": department["institution_code"],
            "timezone": department["timezone"],
        },
        "today": today,
        "kpis": {
            "students": _i(base["students"]),
            "faculty": _i(base["faculty"]),
            "sections": _i(base["sections"]),
            "subjects": _i(base["subjects"]),
            "sessions_today": len(sessions_today),
            "attendance_records": _i(base["attendance_records"]),
            "today_attendance_percentage": round((present / total_records) * 100, 1) if total_records else 0.0,
            "at_risk_students": at_risk_total,
        },
        "sessions_today": sessions_today,
        "subject_attendance": subject_attendance,
        "faculty": faculty,
        "at_risk_students": at_risk,
        "recent_alerts": await list_incidents(session, limit=8),
    }


async def _student_attendance_rows_with_total(
    session: AsyncSession, threshold: float = 75.0, limit: int = 100
) -> tuple[List[Dict[str, Any]], int]:
    apply_threshold = bool(threshold and threshold > 0)
    rows = await _rows(
        session,
        """
        WITH stats AS (
            SELECT sp.id, sp.roll_number, u.full_name, sec.name AS section_name,
                   COUNT(ar.id) FILTER (
                       WHERE cs.status = 'COMPLETED' AND att.is_finalized IS TRUE
                   ) AS conducted,
                   COUNT(*) FILTER (
                       WHERE cs.status = 'COMPLETED' AND att.is_finalized IS TRUE
                         AND ar.status IN ('PRESENT','LATE')
                   ) AS attended,
                   COUNT(*) FILTER (
                       WHERE cs.status = 'COMPLETED' AND att.is_finalized IS TRUE
                         AND ar.status = 'ABSENT'
                   ) AS missed,
                   COUNT(*) FILTER (
                       WHERE cs.status = 'COMPLETED' AND att.is_finalized IS TRUE
                         AND ar.status = 'UNVERIFIED'
                   ) AS unverified
            FROM student_profiles sp
            JOIN users u ON u.id = sp.user_id
            JOIN sections sec ON sec.id = sp.section_id
            LEFT JOIN attendance_records ar ON ar.student_id = sp.id
            LEFT JOIN attendance_sessions att ON att.id = ar.attendance_session_id
            LEFT JOIN class_sessions cs ON cs.id = att.class_session_id
            WHERE u.is_active IS TRUE
              AND sp.academic_status = 'ACTIVE'
              AND sec.is_active IS TRUE
            GROUP BY sp.id, sp.roll_number, u.full_name, sec.name
        ),
        scored AS (
            SELECT id, roll_number, full_name, section_name,
                   conducted, attended, missed, unverified,
                   CASE
                       WHEN conducted > 0 THEN ROUND((attended::numeric * 100.0) / conducted, 1)::float
                       ELSE 0.0
                   END AS pct
            FROM stats
        )
        SELECT id, roll_number, full_name, section_name,
               conducted, attended, missed, unverified, pct,
               COUNT(*) OVER () AS total_matching
        FROM scored
        WHERE (:apply_threshold IS FALSE) OR (conducted > 0 AND pct < :threshold)
        ORDER BY CASE WHEN conducted > 0 THEN 0 ELSE 1 END, pct ASC, roll_number ASC
        LIMIT :limit
        """,
        {"apply_threshold": apply_threshold, "threshold": float(threshold or 0.0), "limit": limit},
    )
    items: List[Dict[str, Any]] = []
    total_matching = _i(rows[0]["total_matching"]) if rows else 0
    for r in rows:
        conducted = _i(r["conducted"])
        attended = _i(r["attended"])
        pct = round((attended / conducted) * 100, 1) if conducted else 0.0
        items.append(
            {
                "student_id": str(r["id"]),
                "roll_number": r["roll_number"],
                "full_name": r["full_name"],
                "section_name": r["section_name"],
                "classes_conducted": conducted,
                "classes_attended": attended,
                "classes_missed": _i(r["missed"]),
                "classes_unverified": _i(r["unverified"]),
                "attendance_percentage": pct,
                "status": "NO_DATA" if conducted == 0 else _attendance_status(pct),
            }
        )
    return items, total_matching


async def _student_attendance_rows(
    session: AsyncSession, threshold: float = 75.0, limit: int = 100
) -> List[Dict[str, Any]]:
    items, _ = await _student_attendance_rows_with_total(session, threshold=threshold, limit=limit)
    return items


async def hod_faculty_overview(session: AsyncSession, user: AuthenticatedUser) -> Dict[str, Any]:
    rows = await _rows(
        session,
        """
        SELECT fp.id, u.full_name, u.email, fp.employee_code, fp.designation, fp.max_weekly_hours,
               COUNT(DISTINCT ts.id) AS weekly_slots,
               COUNT(DISTINCT cs.id) FILTER (WHERE cs.status = 'COMPLETED') AS sessions_conducted,
               COUNT(DISTINCT ar.id) FILTER (WHERE cs.status = 'COMPLETED' AND att.is_finalized IS TRUE) AS attendance_records,
               COUNT(DISTINCT ar.id) FILTER (WHERE cs.status = 'COMPLETED' AND att.is_finalized IS TRUE AND ar.status IN ('PRESENT','LATE')) AS present_records,
               array_agg(DISTINCT subj.code) FILTER (WHERE subj.is_active IS TRUE) AS subject_codes
        FROM faculty_profiles fp
        JOIN users u ON u.id = fp.user_id
        LEFT JOIN timetable_slots ts ON ts.faculty_id = fp.id AND EXISTS (
            SELECT 1 FROM timetable_versions tv
            WHERE tv.id = ts.timetable_version_id AND tv.approval_status = 'PUBLISHED'
        )
        LEFT JOIN subjects subj ON subj.id = ts.subject_id
        LEFT JOIN class_sessions cs ON cs.actual_faculty_id = fp.id
        LEFT JOIN attendance_sessions att ON att.class_session_id = cs.id
        LEFT JOIN attendance_records ar ON ar.attendance_session_id = att.id
        WHERE fp.is_active IS TRUE AND u.is_active IS TRUE
        GROUP BY fp.id, u.full_name, u.email, fp.employee_code, fp.designation, fp.max_weekly_hours
        ORDER BY u.full_name
        """,
        {},
    )
    faculty = []
    for r in rows:
        records = _i(r["attendance_records"])
        faculty.append(
            {
                "id": str(r["id"]),
                "full_name": r["full_name"],
                "email": r["email"],
                "employee_code": r["employee_code"],
                "designation": r["designation"],
                "max_weekly_hours": _i(r["max_weekly_hours"]),
                "weekly_slots": _i(r["weekly_slots"]),
                "sessions_conducted": _i(r["sessions_conducted"]),
                "subject_codes": sorted([c for c in (r["subject_codes"] or []) if c]),
                "attendance_percentage": round((_i(r["present_records"]) / records) * 100, 1) if records else 0.0,
            }
        )
    return {"faculty": faculty, "total": len(faculty)}


async def hod_student_overview(session: AsyncSession, user: AuthenticatedUser) -> Dict[str, Any]:
    students = await _student_attendance_rows(session, threshold=0.0, limit=500)
    return {"students": students, "total": len(students)}


async def hod_class_overview(session: AsyncSession, user: AuthenticatedUser) -> Dict[str, Any]:
    rows = await _rows(
        session,
        """
        SELECT sec.id, sec.name AS section_name, b.name AS batch_name,
               COUNT(DISTINCT sp.id) FILTER (WHERE sp.academic_status = 'ACTIVE' AND u.is_active IS TRUE) AS enrolled,
               COUNT(DISTINCT cs.id) FILTER (WHERE cs.status = 'COMPLETED') AS sessions,
               COUNT(DISTINCT ar.id) FILTER (WHERE cs.status = 'COMPLETED' AND att.is_finalized IS TRUE) AS records,
               COUNT(DISTINCT ar.id) FILTER (WHERE cs.status = 'COMPLETED' AND att.is_finalized IS TRUE AND ar.status IN ('PRESENT','LATE')) AS present
        FROM sections sec
        JOIN academic_batches b ON b.id = sec.batch_id
        LEFT JOIN student_profiles sp ON sp.section_id = sec.id
        LEFT JOIN users u ON u.id = sp.user_id
        LEFT JOIN timetable_slots ts ON ts.section_id = sec.id
        LEFT JOIN class_sessions cs ON cs.timetable_slot_id = ts.id
        LEFT JOIN attendance_sessions att ON att.class_session_id = cs.id
        LEFT JOIN attendance_records ar ON ar.attendance_session_id = att.id
        WHERE sec.is_active IS TRUE
        GROUP BY sec.id, sec.name, b.name
        ORDER BY sec.name
        """,
        {},
    )
    classes = [
        {
            "id": str(r["id"]),
            "section_name": r["section_name"],
            "batch_name": r["batch_name"],
            "enrolled": _i(r["enrolled"]),
            "sessions": _i(r["sessions"]),
            "attendance_percentage": round((_i(r["present"]) / _i(r["records"])) * 100, 1) if _i(r["records"]) else 0.0,
        }
        for r in rows
    ]
    return {"classes": classes, "total": len(classes)}


async def hod_activity_overview(session: AsyncSession, user: AuthenticatedUser) -> Dict[str, Any]:
    rows = await _rows(
        session,
        """
        SELECT cs.id, cs.session_date, subj.code AS subject_code, subj.name AS subject_name,
               sec.name AS section_name, fu.full_name AS faculty_name,
               COUNT(ae.id) AS total_events,
               COUNT(*) FILTER (WHERE ae.event_code = 'PHONE') AS phone_events,
               COUNT(*) FILTER (WHERE ae.event_code = 'TALKING') AS talking_events,
               COUNT(*) FILTER (WHERE ae.event_code = 'OUT_OF_SEAT') AS out_of_seat_events
        FROM class_sessions cs
        LEFT JOIN timetable_slots ts ON ts.id = cs.timetable_slot_id
        LEFT JOIN subjects subj ON subj.id = ts.subject_id
        LEFT JOIN sections sec ON sec.id = ts.section_id
        LEFT JOIN faculty_profiles fp ON fp.id = cs.actual_faculty_id
        LEFT JOIN users fu ON fu.id = fp.user_id
        LEFT JOIN activity_events ae ON ae.class_session_id = cs.id
        GROUP BY cs.id, cs.session_date, subj.code, subj.name, sec.name, fu.full_name
        ORDER BY cs.session_date DESC, cs.created_at DESC
        LIMIT 40
        """,
        {},
    )
    sessions = [
        {
            "session_id": str(r["id"]),
            "session_date": _iso(r["session_date"]),
            "subject_code": r["subject_code"],
            "subject_name": r["subject_name"],
            "section_name": r["section_name"],
            "faculty_name": r["faculty_name"],
            "total_events": _i(r["total_events"]),
            "phone_events": _i(r["phone_events"]),
            "talking_events": _i(r["talking_events"]),
            "out_of_seat_events": _i(r["out_of_seat_events"]),
        }
        for r in rows
    ]
    totals = {
        "phone": sum(s["phone_events"] for s in sessions),
        "talking": sum(s["talking_events"] for s in sessions),
        "out_of_seat": sum(s["out_of_seat_events"] for s in sessions),
        "total": sum(s["total_events"] for s in sessions),
    }
    return {"sessions": sessions, "totals": totals}


async def hod_audit_logs(session: AsyncSession, user: AuthenticatedUser) -> Dict[str, Any]:
    ledger = await _rows(
        session,
        """
        SELECT l.block_index, l.ledger_hash, l.previous_hash, l.payload_hash,
               l.report_metadata, l.created_at, u.full_name AS endorsed_by
        FROM administrative_audit_ledger l
        JOIN users u ON u.id = l.endorsed_by_user_id
        ORDER BY l.block_index
        """,
        {},
    )
    audits = await _rows(
        session,
        """
        SELECT ava.id, ava.old_status, ava.new_status, ava.reason, ava.created_at,
               actor.full_name AS actor_name,
               sp.roll_number
        FROM attendance_verification_audits ava
        JOIN users actor ON actor.id = ava.actor_user_id
        JOIN attendance_records ar ON ar.id = ava.attendance_record_id
        JOIN student_profiles sp ON sp.id = ar.student_id
        ORDER BY ava.created_at DESC
        LIMIT 50
        """,
        {},
    )
    analysis = audit_ledger_service.analyze_ledger_chain(
        ledger,
        allow_legacy_seed=True,
        check_genesis=True,
        verify_metadata=True,
    )
    return {
        "ledger": [
            {
                "block_index": _i(r["block_index"]),
                "ledger_hash": r["ledger_hash"],
                "previous_hash": r["previous_hash"],
                "payload_hash": r["payload_hash"],
                "endorsed_by": r["endorsed_by"],
                "report_metadata": r["report_metadata"],
                "created_at": _iso(r["created_at"]),
            }
            for r in ledger
        ],
        "attendance_audits": [
            {
                "id": str(r["id"]),
                "actor_name": r["actor_name"],
                "roll_number": r["roll_number"],
                "old_status": r["old_status"],
                "new_status": r["new_status"],
                "reason": r["reason"],
                "created_at": _iso(r["created_at"]),
            }
            for r in audits
        ],
        "chain_valid": analysis.is_integrity_ok,
        "audit_status": analysis.overall_status,
        "legacy_seed_blocks": analysis.legacy_seed_blocks,
        "modern_verified_blocks": analysis.modern_verified_blocks,
    }


async def hod_timetable(session: AsyncSession, user: AuthenticatedUser) -> Dict[str, Any]:
    versions = await _rows(
        session,
        """
        SELECT id, version_number, academic_term, approval_status, published_at, created_at
        FROM timetable_versions
        ORDER BY version_number DESC, created_at DESC
        """,
        {},
    )
    slots = await _rows(
        session,
        """
        SELECT ts.id, ts.day_of_week, lower(ts.slot_minutes) AS start_minute,
               upper(ts.slot_minutes) AS end_minute,
               subj.code AS subject_code, subj.name AS subject_name,
               sec.name AS section_name, room.room_number, fu.full_name AS faculty_name
        FROM timetable_slots ts
        JOIN subjects subj ON subj.id = ts.subject_id
        JOIN sections sec ON sec.id = ts.section_id
        JOIN classrooms room ON room.id = ts.room_id
        JOIN faculty_profiles fp ON fp.id = ts.faculty_id
        JOIN users fu ON fu.id = fp.user_id
        JOIN timetable_versions tv ON tv.id = ts.timetable_version_id
        WHERE tv.approval_status = 'PUBLISHED'
        ORDER BY ts.day_of_week, lower(ts.slot_minutes)
        """,
        {},
    )
    days = ["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY"]
    return {
        "versions": [
            {
                "id": str(v["id"]),
                "version_number": _i(v["version_number"]),
                "academic_term": v["academic_term"],
                "approval_status": v["approval_status"],
                "published_at": _iso(v["published_at"]),
            }
            for v in versions
        ],
        "published_slots": [
            {
                "id": str(s["id"]),
                "day_of_week": s["day_of_week"],
                "day_index": days.index(s["day_of_week"]) if s["day_of_week"] in days else 0,
                "start_time": _hhmm(s["start_minute"]),
                "end_time": _hhmm(s["end_minute"]),
                "subject_code": s["subject_code"],
                "subject_name": s["subject_name"],
                "section_name": s["section_name"],
                "room_number": s["room_number"],
                "faculty_name": s["faculty_name"],
            }
            for s in slots
        ],
        "slot_count": len(slots),
    }


# ---------------------------------------------------------------------------
# Notifications
# ---------------------------------------------------------------------------


async def list_notifications(
    session: AsyncSession, user: AuthenticatedUser, limit: int = 50
) -> Dict[str, Any]:
    rows = await _rows(
        session,
        """
        SELECT id, recipient_user_id, role_target, title, message, category, is_read, created_at
        FROM notifications
        WHERE recipient_user_id = :uid
        ORDER BY created_at DESC
        LIMIT :limit
        """,
        {"uid": str(user.id), "limit": limit},
    )
    items = [
        {
            "id": str(r["id"]),
            "recipient_user_id": str(r["recipient_user_id"]),
            "role_target": r["role_target"],
            "title": r["title"],
            "message": r["message"],
            "category": r["category"],
            "is_read": bool(r["is_read"]),
            "created_at": _iso(r["created_at"]),
        }
        for r in rows
    ]
    return {
        "unread_count": sum(1 for item in items if not item["is_read"]),
        "total_count": len(items),
        "notifications": items,
    }


async def mark_notification_read(session: AsyncSession, user: AuthenticatedUser, notification_id: str) -> Dict[str, Any]:
    rows = await _rows(
        session,
        """
        UPDATE notifications SET is_read = true
        WHERE id = :notif_id AND recipient_user_id = :uid
        RETURNING id, is_read
        """,
        {"notif_id": notification_id, "uid": str(user.id)},
    )
    if not rows:
        raise NotFoundError("Notification not found for the current user", code="NOTIFICATION_NOT_FOUND")
    return {"id": str(rows[0]["id"]), "is_read": True}


async def mark_all_notifications_read(session: AsyncSession, user: AuthenticatedUser) -> Dict[str, Any]:
    result = await session.execute(
        text("UPDATE notifications SET is_read = true WHERE recipient_user_id = :uid AND is_read = false"),
        {"uid": str(user.id)},
    )
    return {"marked_read": result.rowcount or 0}


# ---------------------------------------------------------------------------
# Incidents (alerts + SOS)
# ---------------------------------------------------------------------------


async def list_incidents(
    session: AsyncSession,
    limit: int = 50,
    user: Optional[AuthenticatedUser] = None,
) -> List[Dict[str, Any]]:
    alert_where = ""
    alert_params: Dict[str, Any] = {"limit": limit}
    if user is not None and user.role == "FACULTY":
        faculty = await resolve_faculty(session, user)
        alert_where = "WHERE (a.class_session_id IS NULL OR cs.actual_faculty_id = :faculty_id)"
        alert_params["faculty_id"] = str(faculty["id"])

    alerts = await _rows(
        session,
        f"""
        SELECT a.id, a.alert_code, a.severity, a.status, a.title, a.description, a.created_at,
               a.class_session_id, room.room_number, subj.name AS subject_name
        FROM alerts a
        LEFT JOIN class_sessions cs ON cs.id = a.class_session_id
        LEFT JOIN classrooms room ON room.id = cs.actual_room_id
        LEFT JOIN timetable_slots ts ON ts.id = cs.timetable_slot_id
        LEFT JOIN subjects subj ON subj.id = ts.subject_id
        {alert_where}
        ORDER BY a.created_at DESC
        LIMIT :limit
        """,
        alert_params,
    )
    sos = await _rows(
        session,
        """
        SELECT s.id, s.incident_code, s.severity, s.status, s.notes, s.created_at,
               s.location_description, room.room_number, u.full_name AS reported_by
        FROM sos_incidents s
        LEFT JOIN classrooms room ON room.id = s.room_id
        LEFT JOIN users u ON u.id = s.reported_by_user_id
        ORDER BY s.created_at DESC
        LIMIT :limit
        """,
        {"limit": limit},
    )
    incidents = [
        {
            "id": str(r["id"]),
            "source": "ALERT",
            "incident_code": r["alert_code"],
            "class_session_id": str(r["class_session_id"]) if r["class_session_id"] else None,
            "room_number": r["room_number"],
            "subject_name": r["subject_name"],
            "incident_type": "ACTIVITY_ALERT",
            "severity": r["severity"],
            "title": r["title"],
            "description": r["description"],
            "status": r["status"],
            "notes": None,
            "timestamp": _iso(r["created_at"]),
        }
        for r in alerts
    ]
    incidents += [
        {
            "id": str(r["id"]),
            "source": "SOS",
            "incident_code": r["incident_code"],
            "class_session_id": None,
            "room_number": r["room_number"],
            "subject_name": None,
            "incident_type": "EMERGENCY_SOS",
            "severity": r["severity"],
            "title": f"Emergency SOS · {r['incident_code']}",
            "description": r["notes"] or r["location_description"],
            "status": r["status"],
            "reported_by": r["reported_by"],
            "notes": r["notes"],
            "timestamp": _iso(r["created_at"]),
        }
        for r in sos
    ]
    incidents.sort(key=lambda x: x["timestamp"] or "", reverse=True)
    return incidents[:limit]


ALLOWED_INCIDENT_TRANSITIONS = {
    "ALERT": {
        "ACKNOWLEDGED": {"ACTIVE"},
        "RESOLVED": {"ACTIVE", "ACKNOWLEDGED"},
    },
    "SOS": {
        "ACKNOWLEDGED": {"REPORTED"},
        "ESCALATION_REQUESTED": {"REPORTED", "ACKNOWLEDGED"},
        "EXTERNAL_HANDOFF_PENDING": {"ESCALATION_REQUESTED"},
        "EXTERNAL_HANDOFF_CONFIRMED": {"EXTERNAL_HANDOFF_PENDING"},
        "CAMPUS_RESOLVED": {
            "REPORTED",
            "ACKNOWLEDGED",
            "ESCALATION_REQUESTED",
            "EXTERNAL_HANDOFF_PENDING",
            "EXTERNAL_HANDOFF_CONFIRMED",
        },
    },
}


_FACULTY_RESTRICTED_SOS_TARGETS = {
    "EXTERNAL_HANDOFF_PENDING",
    "EXTERNAL_HANDOFF_CONFIRMED",
    "CAMPUS_RESOLVED",
}


async def transition_incident(
    session: AsyncSession,
    user: AuthenticatedUser,
    incident_id: str,
    source: str,
    target_status: str,
    notes: str,
    *,
    external_agency_name: Optional[str] = None,
    external_dispatch_ref: Optional[str] = None,
    external_officer_name: Optional[str] = None,
    external_handoff_at: Optional[datetime] = None,
) -> Dict[str, Any]:
    source = source.strip().upper()
    if source not in ALLOWED_INCIDENT_TRANSITIONS:
        raise ConflictError("Unknown incident source", code="INVALID_SOURCE")
    if user.role not in {"FACULTY", "HOD", "ADMIN"}:
        raise PermissionDeniedError("Only faculty, HOD or admin accounts may action incidents")

    normalized_target = (target_status or "").strip().upper()
    source_transitions = ALLOWED_INCIDENT_TRANSITIONS[source]
    if normalized_target not in source_transitions:
        raise ConflictError(
            f"Unsupported target status '{normalized_target}' for {source} incident.",
            code="INVALID_INCIDENT_STATUS",
        )
    if user.role == "FACULTY" and source == "SOS" and normalized_target in _FACULTY_RESTRICTED_SOS_TARGETS:
        raise PermissionDeniedError(
            "Faculty cannot perform HOD or Admin SOS governance transitions such as external handoff or campus resolution.",
            code="FACULTY_SOS_GOVERNANCE_RESTRICTED",
        )
    allowed_previous = source_transitions[normalized_target]

    if source == "ALERT":
        rows = await _rows(
            session,
            """
            SELECT a.id, a.status, a.alert_code, a.class_session_id, cs.actual_faculty_id
            FROM alerts a
            LEFT JOIN class_sessions cs ON cs.id = a.class_session_id
            WHERE a.id = :id
            FOR UPDATE OF a
            """,
            {"id": incident_id},
        )
        if not rows:
            raise NotFoundError("Alert not found", code="ALERT_NOT_FOUND")
        if user.role == "FACULTY" and rows[0]["class_session_id"] is not None:
            faculty = await resolve_faculty(session, user)
            if str(rows[0]["actual_faculty_id"]) != str(faculty["id"]):
                raise PermissionDeniedError(
                    "Faculty may only action alerts belonging to their own class sessions.",
                    code="ALERT_SESSION_NOT_OWNED",
                )
        current = str(rows[0]["status"]).upper()
        if current not in allowed_previous:
            raise ConflictError(
                f"Cannot transition ALERT incident from '{current}' to '{normalized_target}'.",
                code="INVALID_INCIDENT_TRANSITION",
            )
        await session.execute(
            text("UPDATE alerts SET status = :status, updated_at = CURRENT_TIMESTAMP WHERE id = :id"),
            {"status": normalized_target, "id": incident_id},
        )
        await session.execute(
            text(
                """
                INSERT INTO alert_transition_history (alert_id, actor_user_id, old_status, new_status, notes)
                VALUES (:alert_id, :actor, :old, :new, :notes)
                """
            ),
            {
                "alert_id": incident_id,
                "actor": str(user.id),
                "old": current,
                "new": normalized_target,
                "notes": notes,
            },
        )
        return {"id": incident_id, "source": "ALERT", "old_status": current, "status": normalized_target}

    rows = await _rows(
        session,
        "SELECT id, status, incident_code FROM sos_incidents WHERE id = :id FOR UPDATE",
        {"id": incident_id},
    )
    if not rows:
        raise NotFoundError("SOS incident not found", code="SOS_NOT_FOUND")
    current = str(rows[0]["status"]).upper()
    if current not in allowed_previous:
        raise ConflictError(
            f"Cannot transition SOS incident from '{current}' to '{normalized_target}'.",
            code="INVALID_INCIDENT_TRANSITION",
        )

    cleaned_agency = external_agency_name.strip() if external_agency_name else None
    cleaned_ref = external_dispatch_ref.strip() if external_dispatch_ref else None
    cleaned_officer = external_officer_name.strip() if external_officer_name else None
    handoff_ts = external_handoff_at

    if normalized_target == "EXTERNAL_HANDOFF_CONFIRMED":
        if (
            not cleaned_agency
            or len(cleaned_agency) < 2
            or not cleaned_ref
            or len(cleaned_ref) < 2
            or not cleaned_officer
            or len(cleaned_officer) < 2
        ):
            raise ConflictError(
                "External custody confirmation requires agency name, dispatch reference, and receiving officer name.",
                code="CUSTODY_METADATA_REQUIRED",
            )
        if handoff_ts is None:
            handoff_ts = datetime.now(timezone.utc)
        await session.execute(
            text(
                """
                UPDATE sos_incidents
                SET status = :status,
                    external_agency_name = :agency,
                    external_dispatch_ref = :dispatch_ref,
                    external_officer_name = :officer,
                    external_handoff_at = :handoff_at,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = :id
                """
            ),
            {
                "status": normalized_target,
                "agency": cleaned_agency,
                "dispatch_ref": cleaned_ref,
                "officer": cleaned_officer,
                "handoff_at": handoff_ts,
                "id": incident_id,
            },
        )
    else:
        await session.execute(
            text("UPDATE sos_incidents SET status = :status, updated_at = CURRENT_TIMESTAMP WHERE id = :id"),
            {"status": normalized_target, "id": incident_id},
        )

    await session.execute(
        text(
            """
            INSERT INTO sos_escalation_history (sos_incident_id, actor_user_id, stage, action_taken, external_reference)
            VALUES (:sos_id, :actor, :stage, :action, :ext_ref)
            """
        ),
        {
            "sos_id": incident_id,
            "actor": str(user.id),
            "stage": normalized_target,
            "action": notes or f"Status changed to {normalized_target}",
            "ext_ref": cleaned_ref,
        },
    )
    return {
        "id": incident_id,
        "source": "SOS",
        "old_status": current,
        "status": normalized_target,
        "external_dispatch_ref": cleaned_ref,
    }


async def get_incident_history(
    session: AsyncSession, user: AuthenticatedUser, incident_id: str, source: str
) -> Dict[str, Any]:
    try:
        normalized_id = str(validate_uuid_input(incident_id, "incident_id"))
    except ValueError as exc:
        raise AppException(
            "Invalid incident identifier",
            code="INVALID_INCIDENT_ID",
            status_code=422,
        ) from exc

    if user.role not in {"FACULTY", "HOD", "ADMIN"}:
        raise PermissionDeniedError("Only faculty, HOD or admin accounts may inspect incident history")

    normalized_source = (source or "").strip().upper()
    if normalized_source not in ALLOWED_INCIDENT_TRANSITIONS:
        raise ConflictError("Unknown incident source", code="INVALID_SOURCE")

    if normalized_source == "SOS":
        parent = await _rows(
            session,
            "SELECT id FROM sos_incidents WHERE id = :id",
            {"id": normalized_id},
        )
        if not parent:
            raise NotFoundError("SOS incident not found", code="SOS_NOT_FOUND")
        rows = await _rows(
            session,
            """
            SELECT h.created_at, h.stage, h.action_taken, u.full_name AS actor_name
            FROM sos_escalation_history h
            JOIN users u ON u.id = h.actor_user_id
            WHERE h.sos_incident_id = :id
            ORDER BY h.created_at
            """,
            {"id": normalized_id},
        )
    else:
        parent = await _rows(
            session,
            """
            SELECT a.id, a.class_session_id, cs.actual_faculty_id
            FROM alerts a
            LEFT JOIN class_sessions cs ON cs.id = a.class_session_id
            WHERE a.id = :id
            """,
            {"id": normalized_id},
        )
        if not parent:
            raise NotFoundError("Alert not found", code="ALERT_NOT_FOUND")
        if user.role == "FACULTY" and parent[0]["class_session_id"] is not None:
            faculty = await resolve_faculty(session, user)
            if str(parent[0]["actual_faculty_id"]) != str(faculty["id"]):
                raise PermissionDeniedError(
                    "Faculty may only view history for alerts belonging to their own class sessions.",
                    code="ALERT_SESSION_NOT_OWNED",
                )
        rows = await _rows(
            session,
            """
            SELECT h.created_at, h.new_status AS stage, h.notes AS action_taken, u.full_name AS actor_name
            FROM alert_transition_history h
            JOIN users u ON u.id = h.actor_user_id
            WHERE h.alert_id = :id
            ORDER BY h.created_at
            """,
            {"id": normalized_id},
        )
    return {
        "incident_id": normalized_id,
        "source": normalized_source,
        "history": [
            {
                "timestamp": _iso(r["created_at"]),
                "stage": r["stage"],
                "action": r["action_taken"],
                "actor": r["actor_name"],
            }
            for r in rows
        ],
    }
