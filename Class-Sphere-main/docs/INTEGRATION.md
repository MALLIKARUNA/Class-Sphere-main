# ClassSphere — Frontend ↔ Backend Integration & API Reference

This document maps the verified ClassSphere FastAPI backend (`/api/v1`), PostgreSQL schema migrations (`0001` through `0014`), four-role web console (`frontend/`), and MCP tooling (`mcp-server/`). All paths, methods, and portal routes below reflect the live implementation.

> **Setup Note:** Environment setup, database role initialization (`scripts/init_db_roles.py` / `init_db_roles.sql`), and test commands are consolidated in the root [`README.md`](../README.md) (there is no separate `classsphere-backend/README.md`).

---

## 1. Platform Stack & Database Schema (`0001` – `0014`)

| Layer | Details |
| --- | --- |
| **API** | FastAPI + async SQLAlchemy 2 + Alembic (`0001` → `0014`), PostgreSQL 14+ (verified on 16 & 19.0), RS256 JWT, Argon2id |
| **Web Console** | React 18 + Vite 5 + TypeScript (`tsconfig.active.json`) + Tailwind CSS |
| **MCP Server** | `@modelcontextprotocol/server` v2, stdio transport, 21 tools (`mcp-server/README.md`) |

### Alembic Migration Overview

- `0001_install_extensions`: Installs `uuid-ossp` and `pgcrypto`.
- `0002_create_tenancy_and_identity`: Institutions, departments, users, multi-role assignments (`user_roles`), refresh tokens, audit hooks.
- `0003_create_academic_cohorts`: Academic batches, sections, student/faculty profiles.
- `0004_create_infrastructure_curriculum`: Classrooms, subjects, curriculum structures.
- `0005_create_timetable_engine`: Timetable versions and collision-guarded weekly slots.
- `0006_create_classroom_operations`: Class sessions, attendance sessions/records, disputes, verification audits.
- `0007_create_telemetry_safety`: Activity events, notifications, alerts, SOS incidents, escalation history.
- `0008_create_governance_infrastructure`: Department `administrative_audit_ledger` and append-only ledger controls.
- `0009_fix_demo_fixture_guard` & `0012_repair_demo_fixture_guard`: Enforces trigger immutability on `is_demo_fixture` records.
- `0010_add_student_face_registrations` & `0011_add_faculty_face_reg_session_read_rls`: Encrypted student biometric templates, consent audit log table, and session-scoped faculty RLS read policy.
- `0013_add_academic_lifecycle_columns`: Soft-deactivation and timestamp columns plus `end_year >= start_year` batch constraint.
- `0014_add_institution_audit_ledger`: Adds Mode B `institution_audit_ledger` (`ON DELETE RESTRICT`, `FORCE ROW LEVEL SECURITY`, append-only runtime grants, and safe non-empty-table downgrade guard).

Every domain table enforces PostgreSQL `ENABLE ROW LEVEL SECURITY` and `FORCE ROW LEVEL SECURITY` for the runtime database user `classsphere_app`.

---

## 2. Role Workflows Summary

1. **Student (`/student/*`)**:
   - Views current/upcoming class schedule (`class-companion`), overall and subject-wise attendance, 7-day activity comparison (`activity`, `activity/comparison`), and notifications.
   - Files attendance disputes on completed finalized records (`POST /api/v1/students/attendance/disputes`).
   - Triggers Emergency SOS alerts (`POST /api/v1/students/sos`) and tracks active escalation state (`GET /api/v1/students/sos/active`).
   - Optionally registers or deletes an encrypted 512-D ArcFace template with explicit consent (`GET/POST/DELETE /api/v1/students/face-registration`).
2. **Faculty (`/faculty/*`)**:
   - Inspects today's classes, weekly timetable (`GET /api/v1/faculty/timetable`), class logs, class activity telemetry, and attendance sessions.
   - Starts or resumes an attendance session (`POST /api/v1/faculty/attendance/start`) from a published timetable slot for today or a `SCHEDULED`/`IN_PROGRESS` `class_session`, initializing active enrolled students as `UNVERIFIED` (never `ABSENT`).
   - Performs audited manual attendance overrides (`POST /api/v1/faculty/attendance/{session_id}/override`) and applies faculty-reviewed biometric candidate confirmations (`POST /api/v1/faculty/attendance/{session_id}/apply-identifications`) before session finalization (`POST /api/v1/faculty/attendance/{session_id}/finalize`; post-finalization overrides/applies return `409`).
   - Reviews session attendance disputes, manages alerts and SOS incidents (`acknowledge`, `escalate` to HOD, `resolve`), runs Phase 2 classroom face detection (`POST /api/v1/faculty/face-detection`), and inspects/executes Phase 3B identification (`GET /api/v1/faculty/face-identification/status`, `POST /api/v1/faculty/attendance/{session_id}/identify` when `BIOMETRIC_IDENTIFICATION_ENABLED=true`).
3. **HOD (`/hod/*`)**:
   - Reviews department KPIs, faculty/student/class cohorts, and activity telemetry.
   - Manages draft timetable versions, slots, validation, and publication (`POST /api/v1/hod/timetable/versions/{version_id}/publish`).
   - Accepts or rejects pending student attendance disputes (`POST /api/v1/hod/attendance/disputes/{dispute_id}/review`), automatically updating attendance records and writing department audit logs.
   - Resolves escalated SOS incidents (`CAMPUS_RESOLVED`) or external handoffs with custody metadata, and inspects the verified SHA-256 chain on `/hod/admin-review` (`GET /api/v1/hod/admin-review` & `/audit-logs`).
4. **Admin (`/admin/*`, Stages 1–7)**:
   - **Dashboard (`/admin/dashboard`)**: Institution-wide and department-filtered KPIs (accounts, academic provisioning coverage, attendance capture vs rates, aggregate biometric readiness without exposing embeddings/keys, safety watchlist, and recent audit activity).
   - **Departments (`/admin/departments`)**: Create, rename/re-code, soft-activate/deactivate departments with atomic genesis/lifecycle `administrative_audit_ledger` blocks and no-op suppression.
   - **Users & Roles (`/admin/users`)**: Create users, update account metadata/status, replace compatible role sets (`ADMIN`, `HOD`, `FACULTY`, `STUDENT`), and reset passwords with Argon2id hashing, token revocation, self-protection, and serialized last-active-Admin protection.
   - **Academics (`/admin/academics`)**: Manage batches, sections, subjects, and Student/Faculty academic profile provisioning & safe section transfers with timetable/session safeguards.
   - **Governance & Audit (`/admin/audit`)**: Mode B dual-ledger viewer uniting `institution_audit_ledger` and verified department `administrative_audit_ledger` feeds with cursor pagination, legacy-aware full-chain deep verification (`POST /api/v1/admin/audit/verify`), DB RLS/privilege posture diagnostics, and attendance override history (excluding `biometric_consent_audit_logs`).

---

## 3. Verified Backend API Surface (`/api/v1`)

### System, Health & Diagnostics
- `GET /` (root service metadata)
- `GET /api/v1/health/live`, `GET /api/v1/health/ready`
- `GET /api/v1/roles/student`, `GET /api/v1/roles/faculty`, `GET /api/v1/roles/hod`, `GET /api/v1/roles/staff`

### Authentication & Notifications
- `POST /api/v1/auth/login` (supports multi-role `401 ROLE_SELECTION_REQUIRED` challenge with `selected_role` follow-up)
- `POST /api/v1/auth/refresh` (preserves active multi-role claim or reconciles/revokes on role changes)
- `POST /api/v1/auth/logout`, `GET /api/v1/auth/me`
- `GET /api/v1/notifications`, `PATCH /api/v1/notifications/{notification_id}/read`, `POST /api/v1/notifications/read-all`

### Student Endpoints (`/api/v1/students/*`)
- `GET /api/v1/students/dashboard`
- `GET /api/v1/students/class-companion`
- `GET /api/v1/students/attendance/subject-wise`
- `GET /api/v1/students/attendance/history`
- `GET /api/v1/students/attendance/disputes`, `POST /api/v1/students/attendance/disputes`
- `GET /api/v1/students/activity`, `GET /api/v1/students/activity/comparison`
- `POST /api/v1/students/sos`, `GET /api/v1/students/sos/active`
- `GET /api/v1/students/notifications`, `PATCH /api/v1/students/notifications/{notification_id}/read`
- `GET /api/v1/students/profile`
- `GET /api/v1/students/face-registration`, `POST /api/v1/students/face-registration`, `DELETE /api/v1/students/face-registration`

### Faculty Endpoints (`/api/v1/faculty/*`)
- `GET /api/v1/faculty/today-classes`, `GET /api/v1/faculty/timetable`
- `GET /api/v1/faculty/dashboard`, `GET /api/v1/faculty/daily-overview`, `GET /api/v1/faculty/alerts`
- `GET /api/v1/faculty/class-log/{session_id}`, `GET /api/v1/faculty/class-dashboard/{session_id}`
- `GET /api/v1/faculty/attendance/{session_id}`
- `POST /api/v1/faculty/attendance/start` (opens `IN_PROGRESS` session + initializes `UNVERIFIED` roster)
- `POST /api/v1/faculty/attendance/{session_id}/override`, `POST /api/v1/faculty/attendance/{session_id}/finalize`
- `GET /api/v1/faculty/activity/{session_id}`
- `GET /api/v1/faculty/attendance/disputes`, `GET /api/v1/faculty/attendance/disputes/{dispute_id}`, `POST /api/v1/faculty/attendance/disputes/{dispute_id}/review`
- `POST /api/v1/faculty/face-detection` (Phase 2 YOLOv8n face localization)
- `GET /api/v1/faculty/face-identification/status`, `POST /api/v1/faculty/attendance/{session_id}/identify`, `POST /api/v1/faculty/attendance/{session_id}/apply-identifications` (Phase 3B; default-disabled `BIOMETRIC_IDENTIFICATION_ENABLED=false`, `BIOMETRIC_THRESHOLDS_CALIBRATED=false`)

### HOD Endpoints (`/api/v1/hod/*`)
- `GET /api/v1/hod/dashboard`, `GET /api/v1/hod/review`
- `GET /api/v1/hod/faculty-overview`, `GET /api/v1/hod/student-overview`, `GET /api/v1/hod/class-overview`, `GET /api/v1/hod/activity-overview`
- `GET /api/v1/hod/audit-logs`, `GET /api/v1/hod/admin-review`
- `GET /api/v1/hod/timetable`, `GET /api/v1/hod/timetable/workspace`
- `POST /api/v1/hod/timetable/versions`, `POST /api/v1/hod/timetable/versions/{version_id}/status`, `POST /api/v1/hod/timetable/versions/{version_id}/publish`
- `POST /api/v1/hod/timetable/versions/{version_id}/slots`, `PUT /api/v1/hod/timetable/versions/{version_id}/slots/{slot_id}`, `DELETE /api/v1/hod/timetable/versions/{version_id}/slots/{slot_id}`
- `GET /api/v1/hod/attendance/disputes`, `GET /api/v1/hod/attendance/disputes/{dispute_id}`, `POST /api/v1/hod/attendance/disputes/{dispute_id}/review`

### Safety Incidents Endpoints (`/api/v1/incidents/*`)
- `GET /api/v1/incidents`, `GET /api/v1/incidents/{incident_id}/history`
- `POST /api/v1/incidents/{incident_id}/acknowledge`
- `POST /api/v1/incidents/{incident_id}/escalate`
- `POST /api/v1/incidents/{incident_id}/resolve` (enforces `ALLOWED_INCIDENT_TRANSITIONS`, `CAMPUS_RESOLVED` / `RESOLVED`, and mandatory custody fields for `EXTERNAL_HANDOFF_CONFIRMED`)

### Admin Endpoints (`/api/v1/admin/*`)
- `GET /api/v1/admin/institution`, `PATCH /api/v1/admin/institution`
- `GET /api/v1/admin/dashboard` (optional verified `department_id` query filter)
- `GET /api/v1/admin/departments`, `POST /api/v1/admin/departments`, `GET /api/v1/admin/departments/{department_id}`, `PATCH /api/v1/admin/departments/{department_id}`
- `GET /api/v1/admin/users`, `POST /api/v1/admin/users`, `GET /api/v1/admin/users/{user_id}`, `PATCH /api/v1/admin/users/{user_id}`, `PUT /api/v1/admin/users/{user_id}/roles`, `POST /api/v1/admin/users/{user_id}/reset-password`
- `GET /api/v1/admin/academics/batches`, `POST /api/v1/admin/academics/batches`, `PATCH /api/v1/admin/academics/batches/{batch_id}`
- `GET /api/v1/admin/academics/sections`, `POST /api/v1/admin/academics/sections`, `PATCH /api/v1/admin/academics/sections/{section_id}`
- `GET /api/v1/admin/academics/subjects`, `POST /api/v1/admin/academics/subjects`, `PATCH /api/v1/admin/academics/subjects/{subject_id}`
- `GET /api/v1/admin/academics/unprovisioned-users`
- `GET /api/v1/admin/academics/faculty`, `POST /api/v1/admin/academics/faculty`, `PATCH /api/v1/admin/academics/faculty/{profile_id}`
- `GET /api/v1/admin/academics/students`, `POST /api/v1/admin/academics/students`, `PATCH /api/v1/admin/academics/students/{profile_id}`
- `GET /api/v1/admin/audit/events` (Mode B cursor-paginated feed), `GET /api/v1/admin/audit/ledgers`, `POST /api/v1/admin/audit/verify`, `GET /api/v1/admin/audit/attendance-overrides`

---

## 4. Mode B Governance & Biometric Boundaries

- **Strict Unscoped-Actor Rule (`Mode B`)**: Unscoped Admin mutations (`/admin/institution`, `/admin/users*`, `/admin/users/*/roles`, `/admin/users/*/reset-password`) write exclusively to `institution_audit_ledger` (`audit_recorded=false`, `institution_audit_recorded=true`, `audit_scope="INSTITUTION"`). Department lifecycle, academic catalog/profile provisioning, and HOD/Faculty attendance operations write atomically to `administrative_audit_ledger` with zero cross-ledger duplication.
- **Legacy Compatibility**: `LEGACY_SEED` blocks in `administrative_audit_ledger` are evaluated cleanly alongside `MODERN` SHA-256 blocks without triggering false tampering alarms.
- **Biometric Safeguards**: `biometric_consent_audit_logs` are never included in Admin Governance feeds, raw face photos are discarded in memory after embedding extraction, and Phase 3B identification cannot run until `BIOMETRIC_IDENTIFICATION_ENABLED=true` is intentionally configured. While `BIOMETRIC_THRESHOLDS_CALIBRATED=false`, `/identify` returns only `UNCERTAIN` (`PROVISIONAL_CALIBRATION_ONLY`) or `UNKNOWN` proposals, `/apply-identifications` enforces duplicate-student rejection (`409 DUPLICATE_STUDENT_IN_BATCH`), finalized-session locking (`409`), and `manual_override=true` with tagged `attendance_verification_audits` entries, and unmatched students remain `UNVERIFIED` (never auto-`ABSENT`). Offline threshold calibration evaluation is available via `classsphere-backend/scripts/calibrate_biometric_thresholds.py --dataset-dir <path/to/labeled_faces>` (requiring `enrolled/<student_key>/` and `probes/<student_key>/` subfolders).

---

## 5. Frontend Routing & Tooling

Every routed screen in `frontend/src/App.tsx` communicates with `/api/v1` via typed clients in `frontend/src/services/api.ts`:

| Role | Routed Paths | Notes |
| --- | --- | --- |
| **Public / Fallback** | `/login`, `/` (`RootRedirect`), `*` (`NotFoundPage`) | Offline demo buttons attempt real `POST /api/v1/auth/login` against `INST-DEMO` |
| **Student** | `/student/overview`, `/student/companion`, `/student/attendance`, `/student/attendance/history`, `/student/attendance/subject-wise`, `/student/activity`, `/student/activity/comparison`, `/student/sos`, `/student/face-registration` | Unauthenticated/unauthorized access redirects cleanly to `/login` or user's own role home |
| **Faculty** | `/faculty/overview`, `/faculty/today-classes`, `/faculty/attendance`, `/faculty/class-log`, `/faculty/activity`, `/faculty/class-dashboard`, `/faculty/dashboard`, `/faculty/daily-overview`, `/faculty/alerts`, `/faculty/sos` | Session consoles default to active lecture via `GET /api/v1/faculty/today-classes` |
| **HOD** | `/hod/overview`, `/hod/review`, `/hod/dashboard`, `/hod/timetable`, `/hod/students`, `/hod/faculty`, `/hod/classes`, `/hod/attendance`, `/hod/activity`, `/hod/alerts`, `/hod/sos`, `/hod/admin-review` | Also supports legacy aliases `/hod/student-view`, `/hod/faculty-view`, `/hod/class-view`, `/hod/attendance-review`, `/hod/activity-review`, `/hod/alerts-sos` |
| **Admin** | `/admin` → `/admin/dashboard`, `/admin/departments`, `/admin/users`, `/admin/academics`, `/admin/audit`, `/admin/*` | All routes wrapped in `ProtectedRoute` enforcing `['ADMIN']` |

**Build & Typecheck Scope**: `frontend/tsconfig.active.json` defines the active production surface used by `npm run typecheck` and `npm run build` (`vite.config.ts` supports `PREVIEW_ALLOWED_HOST=<host>` when running behind a proxy/preview hostname).
