"""
Stage 6 — Institution Admin Dashboard Service.

Provides aggregated institution-wide and verified department-scoped operational KPIs,
session attendance capture vs student attendance trends, safety watch items, aggregate
biometric coverage, and bounded recent-window administrative audit ledger status.

Security & RLS guarantees:
- Enforces active ADMIN authorization (`_ensure_admin_context`).
- Queries tenant-wide tables (`institutions`, `departments`, `users`, `user_roles`,
  `sos_incidents`) strictly under `app.current_tenant_id`.
- Wraps every query on department-scoped tables strictly inside
  `verified_department_rls_scope(session, inst_id, dept_id)`.
- Never reads biometric embeddings, ciphertexts, nonces, encryption keys, or
  user-private notification/telemetry scores.
- Preserves legacy pre-seeded `administrative_audit_ledger` rows separately from
  modern SHA-256 verification and keeps ledger inspection bounded for performance.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any, Dict, List, Mapping, Optional, Tuple
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import validate_uuid_input
from app.core.dependencies import AuthenticatedUser
from app.core.exceptions import NotFoundError
from app.schemas.admin import AdminInstitutionResponse
from app.schemas.admin_dashboard import (
    AdminDashboardAuditItem,
    AdminDashboardDepartmentComparison,
    AdminDashboardDepartmentOption,
    AdminDashboardKpis,
    AdminDashboardResponse,
    AdminDashboardTrendPoint,
    AdminDashboardWatchItem,
    AuditBlockFormatLiteral,
    ModernLedgerStatusLiteral,
)
from app.services import audit_ledger_service
from app.services.admin_service import (
    _ensure_admin_context,
    get_institution_profile,
    verified_department_rls_scope,
)

_LEDGER_SAMPLE_LIMIT = 20
_TREND_DATES_LIMIT = 14
_RECENT_AUDITS_LIMIT = 12
_MAX_WATCH_ITEMS = 12
_AUDIT_GOVERNANCE_NOTE = (
    "Recent department audit ledger entries are verified within a bounded sample window "
    f"(latest {_LEDGER_SAMPLE_LIMIT} blocks per department). Legacy pre-seeded blocks "
    "are preserved separately; open Governance & Audit (/admin/audit) for institution-wide "
    "audit logs and full cryptographic chain verification."
)


def _pct(numerator: int, denominator: int) -> float:
    if denominator <= 0:
        return 0.0
    return round((numerator / denominator) * 100.0, 1)


def _resolve_campus_date(timezone_name: Optional[str]) -> date:
    if timezone_name:
        try:
            return datetime.now(ZoneInfo(timezone_name)).date()
        except (ZoneInfoNotFoundError, KeyError, ValueError):
            pass
    return date.today()


def _inspect_ledger_sample(
    desc_rows: List[Mapping[str, Any]],
    total_blocks: int,
) -> Tuple[int, int, int, int, ModernLedgerStatusLiteral, List[Tuple[Mapping[str, Any], AuditBlockFormatLiteral]]]:
    """
    Classify bounded recent ledger rows without full-history scanning or modifying rows,
    delegating digest/metadata/legacy analysis to shared ``audit_ledger_service.analyze_ledger_chain``.
    """
    if total_blocks == 0 or not desc_rows:
        return 0, 0, 0, 0, "EMPTY", []

    rows_asc = list(reversed(desc_rows))
    analysis = audit_ledger_service.analyze_ledger_chain(
        rows_asc,
        allow_legacy_seed=True,
        check_genesis=(total_blocks <= len(rows_asc)),
        verify_metadata=True,
    )
    classified_desc = list(reversed(list(zip(rows_asc, analysis.block_formats))))
    return (
        analysis.legacy_seed_blocks,
        analysis.modern_blocks,
        analysis.modern_verified_blocks,
        analysis.anomaly_blocks,
        analysis.overall_status,  # type: ignore[return-value]
        classified_desc,
    )


async def _fetch_tenant_departments(
    session: AsyncSession,
    inst_id: UUID,
) -> List[Dict[str, Any]]:
    rows = (
        await session.execute(
            text(
                """
                SELECT id, code, name, is_active
                FROM departments
                WHERE institution_id = :inst_id
                ORDER BY is_active DESC, code ASC
                """
            ),
            {"inst_id": str(inst_id)},
        )
    ).mappings().all()
    return [dict(r) for r in rows]


async def _fetch_tenant_user_aggregates(
    session: AsyncSession,
    inst_id: UUID,
) -> Dict[Optional[UUID], Dict[str, int]]:
    """
    Aggregate tenant accounts cleanly using ``COUNT(DISTINCT user.id)`` semantics
    inside a grouped CTE so multi-role accounts are never double-counted.
    """
    rows = (
        await session.execute(
            text(
                """
                WITH user_role_flags AS (
                    SELECT
                        u.id,
                        u.department_id,
                        u.is_active,
                        COUNT(DISTINCT ur.role) AS role_count,
                        BOOL_OR(ur.role = 'ADMIN') AS is_admin,
                        BOOL_OR(ur.role = 'HOD') AS is_hod,
                        BOOL_OR(ur.role = 'FACULTY') AS is_faculty,
                        BOOL_OR(ur.role = 'STUDENT') AS is_student
                    FROM users u
                    LEFT JOIN user_roles ur ON ur.user_id = u.id
                    WHERE u.institution_id = :inst_id
                    GROUP BY u.id, u.department_id, u.is_active
                )
                SELECT
                    department_id,
                    COUNT(*) AS total_users,
                    COUNT(*) FILTER (WHERE is_active) AS active_users,
                    COUNT(*) FILTER (WHERE NOT is_active) AS inactive_users,
                    COUNT(*) FILTER (WHERE role_count > 1) AS multi_role_users,
                    COUNT(*) FILTER (WHERE is_admin) AS admin_role_users,
                    COUNT(*) FILTER (WHERE is_hod) AS hod_role_users,
                    COUNT(*) FILTER (WHERE is_faculty) AS faculty_role_users,
                    COUNT(*) FILTER (WHERE is_student) AS student_role_users,
                    COUNT(*) FILTER (WHERE is_active AND is_admin) AS active_admin_role_users,
                    COUNT(*) FILTER (WHERE is_active AND is_hod) AS active_hod_role_users,
                    COUNT(*) FILTER (WHERE is_active AND is_faculty) AS active_faculty_role_users,
                    COUNT(*) FILTER (WHERE is_active AND is_student) AS active_student_role_users,
                    COUNT(*) FILTER (WHERE is_hod OR is_faculty OR is_student) AS non_admin_role_users
                FROM user_role_flags
                GROUP BY department_id
                """
            ),
            {"inst_id": str(inst_id)},
        )
    ).mappings().all()

    out: Dict[Optional[UUID], Dict[str, int]] = {}
    for row in rows:
        did = row["department_id"]
        out[did] = {
            "total_users": int(row["total_users"] or 0),
            "active_users": int(row["active_users"] or 0),
            "inactive_users": int(row["inactive_users"] or 0),
            "multi_role_users": int(row["multi_role_users"] or 0),
            "admin_role_users": int(row["admin_role_users"] or 0),
            "hod_role_users": int(row["hod_role_users"] or 0),
            "faculty_role_users": int(row["faculty_role_users"] or 0),
            "student_role_users": int(row["student_role_users"] or 0),
            "active_admin_role_users": int(row["active_admin_role_users"] or 0),
            "active_hod_role_users": int(row["active_hod_role_users"] or 0),
            "active_faculty_role_users": int(row["active_faculty_role_users"] or 0),
            "active_student_role_users": int(row["active_student_role_users"] or 0),
            "non_admin_role_users": int(row["non_admin_role_users"] or 0),
        }
    return out


async def _fetch_tenant_sos_aggregates(
    session: AsyncSession,
    inst_id: UUID,
    selected_dept_id: Optional[UUID],
) -> Tuple[Dict[UUID, Tuple[int, int]], List[AdminDashboardWatchItem]]:
    """Query institution-scoped SOS incident counts and open items under tenant RLS."""
    counts_rows = (
        await session.execute(
            text(
                """
                SELECT
                    department_id,
                    COUNT(*) AS total_sos,
                    COUNT(*) FILTER (WHERE status != 'CAMPUS_RESOLVED') AS open_sos
                FROM sos_incidents
                WHERE institution_id = :inst_id
                GROUP BY department_id
                """
            ),
            {"inst_id": str(inst_id)},
        )
    ).mappings().all()
    sos_by_dept: Dict[UUID, Tuple[int, int]] = {
        row["department_id"]: (int(row["open_sos"] or 0), int(row["total_sos"] or 0))
        for row in counts_rows
    }

    dept_filter_sql = "AND s.department_id = :dept_id" if selected_dept_id is not None else ""
    params: Dict[str, Any] = {"inst_id": str(inst_id), "limit": 8}
    if selected_dept_id is not None:
        params["dept_id"] = str(selected_dept_id)

    open_rows = (
        await session.execute(
            text(
                f"""
                SELECT
                    s.id, s.department_id, d.code AS department_code,
                    s.incident_code, s.severity, s.status,
                    s.location_description, s.notes, s.created_at
                FROM sos_incidents s
                JOIN departments d ON d.id = s.department_id
                WHERE s.institution_id = :inst_id
                  AND s.status != 'CAMPUS_RESOLVED'
                  {dept_filter_sql}
                ORDER BY s.created_at DESC
                LIMIT :limit
                """
            ),
            params,
        )
    ).mappings().all()

    open_sos_items = [
        AdminDashboardWatchItem(
            id=str(row["id"]),
            source="SOS",
            department_id=row["department_id"],
            department_code=str(row["department_code"]),
            code=str(row["incident_code"]),
            severity=str(row["severity"]),
            status=str(row["status"]),
            title=f"Emergency SOS · {row['incident_code']}",
            detail=str(row["notes"] or row["location_description"] or "Emergency response active"),
            created_at=row["created_at"],
        )
        for row in open_rows
    ]
    return sos_by_dept, open_sos_items


async def _fetch_scoped_department_snapshot(
    session: AsyncSession,
    inst_id: UUID,
    dept_id: UUID,
    campus_date: date,
) -> Tuple[
    Dict[str, Any],
    List[Mapping[str, Any]],
    List[Mapping[str, Any]],
    List[Mapping[str, Any]],
    List[Mapping[str, Any]],
]:
    """
    Execute consolidated department-scoped queries strictly inside an active
    ``verified_department_rls_scope`` block to prevent N+1 loops and preserve RLS.
    """
    summary = (
        await session.execute(
            text(
                """
                WITH dept_active_users AS (
                    SELECT
                        u.id,
                        BOOL_OR(ur.role = 'STUDENT') AS has_student_role,
                        BOOL_OR(ur.role IN ('FACULTY', 'HOD')) AS has_faculty_role
                    FROM users u
                    JOIN user_roles ur ON ur.user_id = u.id
                    WHERE u.institution_id = :inst_id
                      AND u.department_id = :dept_id
                      AND u.is_active IS TRUE
                      AND u.is_demo_fixture IS FALSE
                    GROUP BY u.id
                ),
                unprov AS (
                    SELECT
                        COUNT(*) FILTER (
                            WHERE dau.has_student_role
                              AND NOT EXISTS (SELECT 1 FROM student_profiles sp WHERE sp.user_id = dau.id)
                        ) AS unprovisioned_students,
                        COUNT(*) FILTER (
                            WHERE dau.has_faculty_role
                              AND NOT EXISTS (SELECT 1 FROM faculty_profiles fp WHERE fp.user_id = dau.id)
                        ) AS unprovisioned_faculty,
                        COUNT(*) FILTER (
                            WHERE (dau.has_student_role AND NOT EXISTS (SELECT 1 FROM student_profiles sp WHERE sp.user_id = dau.id))
                               OR (dau.has_faculty_role AND NOT EXISTS (SELECT 1 FROM faculty_profiles fp WHERE fp.user_id = dau.id))
                        ) AS unprovisioned_total
                    FROM dept_active_users dau
                ),
                sess_stats AS (
                    SELECT
                        COUNT(*) AS sessions_total,
                        COUNT(*) FILTER (WHERE cs.status IN ('IN_PROGRESS', 'COMPLETED')) AS conducted_sessions,
                        COUNT(*) FILTER (WHERE cs.status = 'IN_PROGRESS') AS live_sessions_now,
                        COUNT(*) FILTER (
                            WHERE cs.status IN ('IN_PROGRESS', 'COMPLETED') AND att.id IS NOT NULL
                        ) AS sessions_with_attendance,
                        COUNT(*) FILTER (
                            WHERE cs.status IN ('IN_PROGRESS', 'COMPLETED') AND att.is_finalized IS TRUE
                        ) AS finalized_sessions,
                        COUNT(*) FILTER (
                            WHERE cs.session_date = :campus_date AND cs.status != 'CANCELLED'
                        ) AS sessions_today,
                        COUNT(*) FILTER (
                            WHERE cs.session_date = :campus_date
                              AND cs.status IN ('IN_PROGRESS', 'COMPLETED')
                              AND att.id IS NOT NULL
                        ) AS sessions_today_captured,
                        MAX(cs.session_date) FILTER (
                            WHERE cs.status IN ('IN_PROGRESS', 'COMPLETED')
                        ) AS latest_session_date
                    FROM class_sessions cs
                    LEFT JOIN attendance_sessions att ON att.class_session_id = cs.id
                ),
                att_stats AS (
                    SELECT
                        COUNT(ar.id) FILTER (WHERE ar.status = 'PRESENT') AS present_records,
                        COUNT(ar.id) FILTER (WHERE ar.status = 'LATE') AS late_records,
                        COUNT(ar.id) FILTER (WHERE ar.status = 'UNVERIFIED') AS unverified_records,
                        COUNT(ar.id) FILTER (WHERE ar.status = 'ABSENT') AS absent_records,
                        COUNT(ar.id) FILTER (WHERE cs.session_date = :campus_date AND ar.status = 'PRESENT') AS today_present,
                        COUNT(ar.id) FILTER (WHERE cs.session_date = :campus_date AND ar.status = 'LATE') AS today_late,
                        COUNT(ar.id) FILTER (WHERE cs.session_date = :campus_date AND ar.status = 'UNVERIFIED') AS today_unverified,
                        COUNT(ar.id) FILTER (WHERE cs.session_date = :campus_date AND ar.status = 'ABSENT') AS today_absent
                    FROM attendance_records ar
                    JOIN attendance_sessions att ON att.id = ar.attendance_session_id
                    JOIN class_sessions cs ON cs.id = att.class_session_id
                )
                SELECT
                    (SELECT COUNT(*) FROM academic_batches) AS total_batches,
                    (SELECT COUNT(*) FROM academic_batches WHERE is_active IS TRUE) AS active_batches,
                    (SELECT COUNT(*) FROM sections) AS total_sections,
                    (SELECT COUNT(*) FROM sections WHERE is_active IS TRUE) AS active_sections,
                    (SELECT COUNT(*) FROM subjects) AS total_subjects,
                    (SELECT COUNT(*) FROM subjects WHERE is_active IS TRUE) AS active_subjects,
                    (SELECT COUNT(*) FROM classrooms) AS total_classrooms,
                    (SELECT COUNT(*) FROM classrooms WHERE is_active IS TRUE) AS active_classrooms,
                    (SELECT COUNT(*) FROM classrooms WHERE is_active IS TRUE AND has_camera IS TRUE) AS camera_classrooms,
                    (SELECT COUNT(*) FROM faculty_profiles) AS total_faculty_profiles,
                    (SELECT COUNT(*) FROM faculty_profiles WHERE is_active IS TRUE) AS active_faculty_profiles,
                    (SELECT COUNT(*) FROM faculty_profiles WHERE is_active IS FALSE) AS inactive_faculty_profiles,
                    (SELECT COUNT(*) FROM student_profiles) AS total_student_profiles,
                    (SELECT COUNT(*) FROM student_profiles WHERE academic_status = 'ACTIVE') AS active_student_profiles,
                    (SELECT COUNT(*) FROM student_profiles WHERE academic_status = 'SUSPENDED') AS suspended_student_profiles,
                    (SELECT COUNT(*) FROM student_profiles WHERE academic_status = 'ALUMNI') AS alumni_student_profiles,
                    (SELECT COUNT(*) FROM timetable_versions WHERE approval_status = 'PUBLISHED') AS published_timetable_count,
                    (
                        SELECT academic_term
                        FROM timetable_versions
                        WHERE approval_status = 'PUBLISHED'
                        ORDER BY published_at DESC NULLS LAST, created_at DESC
                        LIMIT 1
                    ) AS published_academic_term,
                    (SELECT COUNT(*) FROM alerts WHERE status != 'RESOLVED') AS open_department_alerts,
                    (SELECT COUNT(*) FROM alerts) AS total_department_alerts,
                    (SELECT COUNT(*) FROM attendance_disputes WHERE status IN ('SUBMITTED', 'UNDER_REVIEW')) AS pending_attendance_disputes,
                    (SELECT COUNT(*) FROM attendance_disputes) AS total_attendance_disputes,
                    (SELECT COUNT(*) FROM student_face_registrations WHERE status = 'REGISTERED') AS biometric_registered_students,
                    (
                        SELECT COUNT(*)
                        FROM student_face_registrations sfr
                        JOIN student_profiles sp ON sp.id = sfr.student_id
                        WHERE sfr.status = 'REGISTERED' AND sp.academic_status = 'ACTIVE'
                    ) AS biometric_active_registered_students,
                    (SELECT COUNT(*) FROM student_face_registrations WHERE status = 'REVOKED') AS biometric_revoked_students,
                    (SELECT COUNT(*) FROM administrative_audit_ledger) AS total_audit_blocks,
                    unprov.*,
                    sess_stats.*,
                    att_stats.*
                FROM unprov, sess_stats, att_stats
                """
            ),
            {
                "inst_id": str(inst_id),
                "dept_id": str(dept_id),
                "campus_date": campus_date,
            },
        )
    ).mappings().one()

    trend_rows = (
        await session.execute(
            text(
                """
                SELECT
                    cs.session_date,
                    COUNT(DISTINCT cs.id) AS total_sessions,
                    COUNT(DISTINCT cs.id) FILTER (WHERE att.id IS NOT NULL) AS captured_sessions,
                    COUNT(ar.id) FILTER (WHERE ar.status = 'PRESENT') AS present_count,
                    COUNT(ar.id) FILTER (WHERE ar.status = 'LATE') AS late_count,
                    COUNT(ar.id) FILTER (WHERE ar.status = 'UNVERIFIED') AS unverified_count,
                    COUNT(ar.id) FILTER (WHERE ar.status = 'ABSENT') AS absent_count
                FROM class_sessions cs
                LEFT JOIN attendance_sessions att ON att.class_session_id = cs.id
                LEFT JOIN attendance_records ar ON ar.attendance_session_id = att.id
                WHERE cs.status IN ('IN_PROGRESS', 'COMPLETED')
                GROUP BY cs.session_date
                ORDER BY cs.session_date DESC
                LIMIT :limit
                """
            ),
            {"limit": _TREND_DATES_LIMIT},
        )
    ).mappings().all()

    ledger_rows: List[Mapping[str, Any]] = []
    if int(summary["total_audit_blocks"] or 0) > 0:
        ledger_rows = (
            await session.execute(
                text(
                    """
                    SELECT
                        l.block_index, l.previous_hash, l.payload_hash, l.ledger_hash,
                        l.report_metadata, l.created_at,
                        COALESCE(u.full_name, 'Unknown') AS endorsed_by
                    FROM administrative_audit_ledger l
                    LEFT JOIN users u ON u.id = l.endorsed_by_user_id
                    ORDER BY l.block_index DESC
                    LIMIT :limit
                    """
                ),
                {"limit": _LEDGER_SAMPLE_LIMIT},
            )
        ).mappings().all()

    open_alert_rows: List[Mapping[str, Any]] = []
    if int(summary["open_department_alerts"] or 0) > 0:
        open_alert_rows = (
            await session.execute(
                text(
                    """
                    SELECT id, alert_code, severity, status, title, description, created_at
                    FROM alerts
                    WHERE status != 'RESOLVED'
                    ORDER BY created_at DESC
                    LIMIT 5
                    """
                )
            )
        ).mappings().all()

    open_dispute_rows: List[Mapping[str, Any]] = []
    if int(summary["pending_attendance_disputes"] or 0) > 0:
        open_dispute_rows = (
            await session.execute(
                text(
                    """
                    SELECT ad.id, ad.status, ad.student_reason, ad.created_at, sp.roll_number
                    FROM attendance_disputes ad
                    JOIN student_profiles sp ON sp.id = ad.student_id
                    WHERE ad.status IN ('SUBMITTED', 'UNDER_REVIEW')
                    ORDER BY ad.created_at DESC
                    LIMIT 5
                    """
                )
            )
        ).mappings().all()

    return dict(summary), trend_rows, ledger_rows, open_alert_rows, open_dispute_rows


async def get_admin_dashboard(
    session: AsyncSession,
    current_user: AuthenticatedUser,
    department_id: Optional[UUID | str] = None,
) -> AdminDashboardResponse:
    """
    Build the institution (or verified single-department) Admin Dashboard response.

    Uses single-pass grouped queries for tenant tables and consolidated queries inside
    ``verified_department_rls_scope`` for every department-scoped table.
    """
    inst_id = _ensure_admin_context(current_user)
    institution: AdminInstitutionResponse = await get_institution_profile(
        session=session, current_user=current_user
    )
    campus_date = _resolve_campus_date(institution.timezone)

    all_depts = await _fetch_tenant_departments(session, inst_id)
    department_options = [
        AdminDashboardDepartmentOption(
            id=d["id"],
            code=str(d["code"]),
            name=str(d["name"]),
            is_active=bool(d["is_active"]),
        )
        for d in all_depts
    ]

    selected_dept: Optional[Dict[str, Any]] = None
    if department_id is not None:
        selected_dept_uuid = validate_uuid_input(department_id, "department_id")
        selected_dept = next(
            (d for d in all_depts if d["id"] == selected_dept_uuid),
            None,
        )
        if selected_dept is None:
            raise NotFoundError(
                "Department not found in your institution.",
                code="DEPARTMENT_NOT_FOUND",
            )
        target_depts = [selected_dept]
        scope_mode = "DEPARTMENT"
    else:
        target_depts = all_depts
        scope_mode = "INSTITUTION"

    users_by_dept = await _fetch_tenant_user_aggregates(session, inst_id)
    sos_by_dept, watch_items = await _fetch_tenant_sos_aggregates(
        session,
        inst_id,
        selected_dept["id"] if selected_dept else None,
    )

    kpis = AdminDashboardKpis()
    kpis.total_departments = len(target_depts)
    kpis.active_departments = sum(1 for d in target_depts if bool(d["is_active"]))
    kpis.inactive_departments = kpis.total_departments - kpis.active_departments

    # Accumulate user/role metrics exclusively from matching scope buckets
    relevant_user_buckets: List[Dict[str, int]] = []
    if selected_dept is not None:
        if selected_dept["id"] in users_by_dept:
            relevant_user_buckets.append(users_by_dept[selected_dept["id"]])
    else:
        for bucket in users_by_dept.values():
            relevant_user_buckets.append(bucket)
        null_bucket = users_by_dept.get(None)
        if null_bucket:
            kpis.unassigned_department_users = null_bucket["total_users"]
            kpis.non_admin_unassigned_users = null_bucket["non_admin_role_users"]

    for b in relevant_user_buckets:
        kpis.total_users += b["total_users"]
        kpis.active_users += b["active_users"]
        kpis.inactive_users += b["inactive_users"]
        kpis.multi_role_users += b["multi_role_users"]
        kpis.admin_role_users += b["admin_role_users"]
        kpis.hod_role_users += b["hod_role_users"]
        kpis.faculty_role_users += b["faculty_role_users"]
        kpis.student_role_users += b["student_role_users"]
        kpis.active_admin_role_users += b["active_admin_role_users"]
        kpis.active_hod_role_users += b["active_hod_role_users"]
        kpis.active_faculty_role_users += b["active_faculty_role_users"]
        kpis.active_student_role_users += b["active_student_role_users"]

    if selected_dept is not None:
        open_sos, total_sos = sos_by_dept.get(selected_dept["id"], (0, 0))
        kpis.open_sos_incidents = open_sos
        kpis.total_sos_incidents = total_sos
    else:
        kpis.open_sos_incidents = sum(v[0] for v in sos_by_dept.values())
        kpis.total_sos_incidents = sum(v[1] for v in sos_by_dept.values())

    trend_buckets: Dict[date, Dict[str, int]] = {}
    department_breakdown: List[AdminDashboardDepartmentComparison] = []
    all_audit_items: List[AdminDashboardAuditItem] = []
    governance_watch_items: List[AdminDashboardWatchItem] = []
    dept_ledger_statuses: List[ModernLedgerStatusLiteral] = []

    for dept in target_depts:
        dept_id: UUID = dept["id"]
        dept_code = str(dept["code"])
        dept_name = str(dept["name"])
        dept_active = bool(dept["is_active"])
        dept_users = users_by_dept.get(dept_id, {})

        async with verified_department_rls_scope(session, inst_id, dept_id):
            summary, trend_rows, ledger_rows, open_alert_rows, open_dispute_rows = (
                await _fetch_scoped_department_snapshot(session, inst_id, dept_id, campus_date)
            )

        # Accumulate academic / infrastructure totals
        kpis.total_batches += int(summary["total_batches"] or 0)
        kpis.active_batches += int(summary["active_batches"] or 0)
        kpis.total_sections += int(summary["total_sections"] or 0)
        kpis.active_sections += int(summary["active_sections"] or 0)
        kpis.total_subjects += int(summary["total_subjects"] or 0)
        kpis.active_subjects += int(summary["active_subjects"] or 0)
        kpis.total_classrooms += int(summary["total_classrooms"] or 0)
        kpis.active_classrooms += int(summary["active_classrooms"] or 0)
        kpis.camera_classrooms += int(summary["camera_classrooms"] or 0)

        kpis.total_faculty_profiles += int(summary["total_faculty_profiles"] or 0)
        kpis.active_faculty_profiles += int(summary["active_faculty_profiles"] or 0)
        kpis.inactive_faculty_profiles += int(summary["inactive_faculty_profiles"] or 0)
        kpis.total_student_profiles += int(summary["total_student_profiles"] or 0)
        kpis.active_student_profiles += int(summary["active_student_profiles"] or 0)
        kpis.suspended_student_profiles += int(summary["suspended_student_profiles"] or 0)
        kpis.alumni_student_profiles += int(summary["alumni_student_profiles"] or 0)

        kpis.unprovisioned_students += int(summary["unprovisioned_students"] or 0)
        kpis.unprovisioned_faculty += int(summary["unprovisioned_faculty"] or 0)
        kpis.unprovisioned_total += int(summary["unprovisioned_total"] or 0)

        has_published = int(summary["published_timetable_count"] or 0) > 0
        if has_published:
            kpis.departments_with_published_timetable += 1
        dept_hod_count = int(dept_users.get("active_hod_role_users", 0))
        if dept_active and dept_hod_count == 0:
            kpis.departments_without_hod += 1

        dept_conducted = int(summary["conducted_sessions"] or 0)
        dept_captured = int(summary["sessions_with_attendance"] or 0)
        kpis.total_class_sessions += int(summary["sessions_total"] or 0)
        kpis.conducted_sessions += dept_conducted
        kpis.live_sessions_now += int(summary["live_sessions_now"] or 0)
        kpis.sessions_with_attendance += dept_captured
        kpis.finalized_sessions += int(summary["finalized_sessions"] or 0)
        kpis.sessions_today += int(summary["sessions_today"] or 0)
        kpis.sessions_today_captured += int(summary["sessions_today_captured"] or 0)

        dept_latest = summary["latest_session_date"]
        if dept_latest and (kpis.latest_session_date is None or dept_latest > kpis.latest_session_date):
            kpis.latest_session_date = dept_latest

        dept_present = int(summary["present_records"] or 0)
        dept_late = int(summary["late_records"] or 0)
        dept_unverified = int(summary["unverified_records"] or 0)
        dept_absent = int(summary["absent_records"] or 0)
        dept_records = dept_present + dept_late + dept_unverified + dept_absent

        kpis.present_records += dept_present
        kpis.late_records += dept_late
        kpis.unverified_records += dept_unverified
        kpis.absent_records += dept_absent
        kpis.total_attendance_records += dept_records

        today_p = int(summary["today_present"] or 0)
        today_l = int(summary["today_late"] or 0)
        today_u = int(summary["today_unverified"] or 0)
        today_a = int(summary["today_absent"] or 0)
        kpis.today_attendance_records += today_p + today_l + today_u + today_a
        kpis._today_attended = getattr(kpis, "_today_attended", 0) + today_p + today_l  # type: ignore[attr-defined]

        dept_open_alerts = int(summary["open_department_alerts"] or 0)
        dept_pending_disputes = int(summary["pending_attendance_disputes"] or 0)
        kpis.open_department_alerts += dept_open_alerts
        kpis.total_department_alerts += int(summary["total_department_alerts"] or 0)
        kpis.pending_attendance_disputes += dept_pending_disputes
        kpis.total_attendance_disputes += int(summary["total_attendance_disputes"] or 0)

        dept_bio_reg = int(summary["biometric_registered_students"] or 0)
        dept_bio_active_reg = int(summary["biometric_active_registered_students"] or 0)
        kpis.biometric_registered_students += dept_bio_reg
        kpis._biometric_active_registered = (  # type: ignore[attr-defined]
            getattr(kpis, "_biometric_active_registered", 0) + dept_bio_active_reg
        )
        kpis.biometric_revoked_students += int(summary["biometric_revoked_students"] or 0)

        # Merge bounded daily trend buckets
        for tr in trend_rows:
            sdate: date = tr["session_date"]
            bucket = trend_buckets.setdefault(
                sdate,
                {
                    "total_sessions": 0,
                    "captured_sessions": 0,
                    "present": 0,
                    "late": 0,
                    "unverified": 0,
                    "absent": 0,
                },
            )
            bucket["total_sessions"] += int(tr["total_sessions"] or 0)
            bucket["captured_sessions"] += int(tr["captured_sessions"] or 0)
            bucket["present"] += int(tr["present_count"] or 0)
            bucket["late"] += int(tr["late_count"] or 0)
            bucket["unverified"] += int(tr["unverified_count"] or 0)
            bucket["absent"] += int(tr["absent_count"] or 0)

        # Bounded recent-window audit ledger inspection
        dept_audit_total = int(summary["total_audit_blocks"] or 0)
        (
            legacy_cnt,
            modern_cnt,
            modern_verified_cnt,
            anomaly_cnt,
            dept_ledger_status,
            classified_desc,
        ) = _inspect_ledger_sample(ledger_rows, dept_audit_total)

        kpis.total_audit_blocks += dept_audit_total
        kpis.sampled_audit_blocks += len(ledger_rows)
        kpis.legacy_seed_blocks_in_sample += legacy_cnt
        kpis.modern_blocks_in_sample += modern_cnt
        kpis.modern_verified_blocks_in_sample += modern_verified_cnt
        kpis.modern_anomaly_blocks_in_sample += anomaly_cnt
        dept_ledger_statuses.append(dept_ledger_status)

        for row, blk_fmt in classified_desc:
            meta = row["report_metadata"] if isinstance(row["report_metadata"], dict) else {}
            ev_name = meta.get("event")
            if not ev_name and "term" in meta:
                ev_name = f"SEED_BLOCK ({meta['term']})"
            all_audit_items.append(
                AdminDashboardAuditItem(
                    department_id=dept_id,
                    department_code=dept_code,
                    block_index=int(row["block_index"]),
                    event=str(ev_name) if ev_name else None,
                    endorsed_by=str(row["endorsed_by"]),
                    ledger_hash_preview=str(row["ledger_hash"])[:12],
                    block_format=blk_fmt,
                    created_at=row["created_at"],
                )
            )

        # Attention items: department alerts, disputes, and readiness gaps
        for ar in open_alert_rows:
            watch_items.append(
                AdminDashboardWatchItem(
                    id=str(ar["id"]),
                    source="ALERT",
                    department_id=dept_id,
                    department_code=dept_code,
                    code=str(ar["alert_code"]),
                    severity=str(ar["severity"]),
                    status=str(ar["status"]),
                    title=str(ar["title"]),
                    detail=str(ar["description"]),
                    created_at=ar["created_at"],
                )
            )
        for dr in open_dispute_rows:
            watch_items.append(
                AdminDashboardWatchItem(
                    id=str(dr["id"]),
                    source="DISPUTE",
                    department_id=dept_id,
                    department_code=dept_code,
                    code=str(dr["roll_number"]),
                    severity="MEDIUM",
                    status=str(dr["status"]),
                    title=f"Attendance Dispute · {dr['roll_number']}",
                    detail=str(dr["student_reason"]),
                    created_at=dr["created_at"],
                )
            )
        if dept_active and dept_hod_count == 0:
            governance_watch_items.append(
                AdminDashboardWatchItem(
                    id=f"gov-hod-{dept_id}",
                    source="GOVERNANCE",
                    department_id=dept_id,
                    department_code=dept_code,
                    severity="MEDIUM",
                    status="ACTION_NEEDED",
                    title=f"{dept_code} has no active HOD assigned",
                    detail="Assign an active HOD role account in Users & Roles.",
                )
            )
        if dept_active and not has_published:
            governance_watch_items.append(
                AdminDashboardWatchItem(
                    id=f"gov-tt-{dept_id}",
                    source="GOVERNANCE",
                    department_id=dept_id,
                    department_code=dept_code,
                    severity="LOW",
                    status="UNPUBLISHED",
                    title=f"{dept_code} has no published timetable",
                    detail="Department HOD has not yet published an active academic timetable.",
                )
            )

        dept_open_sos, _ = sos_by_dept.get(dept_id, (0, 0))
        department_breakdown.append(
            AdminDashboardDepartmentComparison(
                id=dept_id,
                code=dept_code,
                name=dept_name,
                is_active=dept_active,
                total_users=int(dept_users.get("total_users", 0)),
                active_users=int(dept_users.get("active_users", 0)),
                hod_count=dept_hod_count,
                faculty_count=int(dept_users.get("faculty_role_users", 0)),
                student_count=int(dept_users.get("student_role_users", 0)),
                active_faculty_profiles=int(summary["active_faculty_profiles"] or 0),
                active_student_profiles=int(summary["active_student_profiles"] or 0),
                unprovisioned_users=int(summary["unprovisioned_total"] or 0),
                batches_count=int(summary["active_batches"] or 0),
                sections_count=int(summary["active_sections"] or 0),
                subjects_count=int(summary["active_subjects"] or 0),
                classrooms_count=int(summary["active_classrooms"] or 0),
                camera_classrooms_count=int(summary["camera_classrooms"] or 0),
                has_published_timetable=has_published,
                published_academic_term=summary["published_academic_term"],
                conducted_sessions=dept_conducted,
                sessions_with_attendance=dept_captured,
                attendance_capture_rate=_pct(dept_captured, dept_conducted),
                student_attendance_percentage=_pct(dept_present + dept_late, dept_records),
                open_alerts_count=dept_open_alerts,
                pending_disputes_count=dept_pending_disputes,
                open_sos_count=dept_open_sos,
                biometric_registered_count=dept_bio_reg,
                audit_blocks_total=dept_audit_total,
                audit_legacy_seed_blocks_in_sample=legacy_cnt,
                audit_modern_blocks_in_sample=modern_cnt,
                audit_modern_status=dept_ledger_status,
            )
        )

    # Finalize computed rates
    today_attended = int(getattr(kpis, "_today_attended", 0))
    if hasattr(kpis, "_today_attended"):
        delattr(kpis, "_today_attended")
    bio_active_registered = int(getattr(kpis, "_biometric_active_registered", 0))
    if hasattr(kpis, "_biometric_active_registered"):
        delattr(kpis, "_biometric_active_registered")

    kpis.attendance_capture_rate = _pct(kpis.sessions_with_attendance, kpis.conducted_sessions)
    kpis.today_attendance_capture_rate = _pct(kpis.sessions_today_captured, kpis.sessions_today)
    kpis.student_attendance_percentage = _pct(
        kpis.present_records + kpis.late_records, kpis.total_attendance_records
    )
    kpis.today_student_attendance_percentage = _pct(today_attended, kpis.today_attendance_records)
    kpis.biometric_coverage_percentage = _pct(
        bio_active_registered, kpis.active_student_profiles
    )

    if any(st == "ANOMALY_DETECTED" for st in dept_ledger_statuses):
        kpis.modern_ledger_status = "ANOMALY_DETECTED"
    elif any(st == "VERIFIED" for st in dept_ledger_statuses):
        kpis.modern_ledger_status = "VERIFIED"
    elif any(st == "LEGACY_ONLY" for st in dept_ledger_statuses):
        kpis.modern_ledger_status = "LEGACY_ONLY"
    else:
        kpis.modern_ledger_status = "EMPTY"

    # Build chronological attendance trend (latest 12 active session dates)
    latest_dates_desc = sorted(trend_buckets.keys(), reverse=True)[:12]
    attendance_trend: List[AdminDashboardTrendPoint] = []
    for sdate in sorted(latest_dates_desc):
        b = trend_buckets[sdate]
        total_rec = b["present"] + b["late"] + b["unverified"] + b["absent"]
        attendance_trend.append(
            AdminDashboardTrendPoint(
                session_date=sdate,
                total_sessions=b["total_sessions"],
                captured_sessions=b["captured_sessions"],
                attendance_capture_rate=_pct(b["captured_sessions"], b["total_sessions"]),
                present_count=b["present"],
                late_count=b["late"],
                unverified_count=b["unverified"],
                absent_count=b["absent"],
                total_records=total_rec,
                student_attendance_percentage=_pct(b["present"] + b["late"], total_rec),
            )
        )

    # Order watch queue: SOS -> ALERT -> DISPUTE -> GOVERNANCE, newest first within type
    source_rank = {"SOS": 0, "ALERT": 1, "DISPUTE": 2, "GOVERNANCE": 3}
    watch_items.extend(governance_watch_items)
    watch_items.sort(
        key=lambda item: (
            source_rank.get(item.source, 9),
            -(item.created_at.timestamp() if item.created_at else 0.0),
        )
    )
    watch_items = watch_items[:_MAX_WATCH_ITEMS]

    all_audit_items.sort(key=lambda item: (item.created_at, item.block_index), reverse=True)
    recent_audits = all_audit_items[:_RECENT_AUDITS_LIMIT]

    return AdminDashboardResponse(
        institution=institution,
        scope_mode=scope_mode,
        selected_department_id=selected_dept["id"] if selected_dept else None,
        selected_department_code=str(selected_dept["code"]) if selected_dept else None,
        selected_department_name=str(selected_dept["name"]) if selected_dept else None,
        campus_date=campus_date,
        departments=department_options,
        kpis=kpis,
        attendance_trend=attendance_trend,
        department_breakdown=department_breakdown,
        attention_queue=watch_items,
        recent_audits=recent_audits,
        audit_governance_note=_AUDIT_GOVERNANCE_NOTE,
    )
