# ClassSphere

ClassSphere is a privacy-preserving campus operations, attendance governance, academic management, and safety response platform. It separates objective classroom telemetry, audited attendance workflows, and multi-tenant PostgreSQL governance from personality profiling or automated biometric punitive scoring.

---

## Architecture & Modules

| Module | Stack | Location | Purpose |
| --- | --- | --- | --- |
| **Backend API** | Python, FastAPI, SQLAlchemy 2 (async), Alembic, PostgreSQL, Argon2id, RS256 JWT | `classsphere-backend/` | REST API (`/api/v1`), multi-tenant RLS transaction context, Mode B dual-ledger audit engine, and gated biometric pipelines |
| **Web Console** | React 18, TypeScript, Vite 5, Tailwind CSS, Axios, React Router v6 | `frontend/` | Responsive light-theme portals for `STUDENT`, `FACULTY`, `HOD`, and `ADMIN` roles |
| **MCP Server** | TypeScript SDK v2 (`@modelcontextprotocol/server`), Zod v4, stdio | `mcp-server/` | Authenticated MCP tool wrapper exposing read/write console workflows to MCP hosts |

---

## Institutional Roles & Portals

ClassSphere supports four core roles plus multi-role accounts (with login-time role selection and refresh-token role preservation):

- **`STUDENT` (`/student/*`)**: View class companion schedule, overall/subject-wise attendance, 7-day classroom activity comparison, submit attendance disputes, manage optional face registration/consent, and trigger Emergency SOS incidents.
- **`FACULTY` (`/faculty/*`)**: Start scheduled/published attendance sessions (`POST /api/v1/faculty/attendance/start`), review attendance rosters, submit audited manual attendance overrides, apply manually reviewed biometric candidates (`POST /api/v1/faculty/attendance/{session_id}/apply-identifications` when enabled), finalize attendance sessions, review classroom activity/alerts, acknowledge/escalate/resolve safety incidents, and run Phase 2 classroom face detection (with Phase 3B identification gated by `BIOMETRIC_IDENTIFICATION_ENABLED`).
- **`HOD` (`/hod/*`)**: Department governance overview, student/faculty/class oversight, draft-validate-publish timetable workflow, attendance dispute review (`ACCEPT` / `REJECT`), safety alert & SOS resolution (`CAMPUS_RESOLVED`), and department SHA-256 ledger review (`/hod/admin-review`).
- **`ADMIN` (`/admin/*`)**: Institution-scoped command dashboard (`/admin/dashboard`), department lifecycle & audit metrics (`/admin/departments`), user/role lifecycle & password resets (`/admin/users`), academic batches/sections/subjects/profile provisioning (`/admin/academics`), and Mode B dual-ledger governance & deep verification (`/admin/audit`).

---

## Prerequisites

- **Python** 3.12+ (virtual environment in `classsphere-backend/.venv`)
- **Node.js** `>=20.3` and **`pnpm`** (or `npm`)
- **PostgreSQL** `14+` (tested on PostgreSQL `16` and `19.0`) with `pgcrypto` and `uuid-ossp` extensions
- **Biometric ONNX models** (optional for core portals; required if running face enrollment/detection tests) in `classsphere-backend/.models/`:
  - `face_detection_yunet_2023mar.onnx`
  - `w600k_r50.onnx`
  - `yolov8n-face-lindevs.onnx`

---

## PostgreSQL & Environment Configuration

### 1. Database Roles & Extensions

ClassSphere separates database migration privileges from application runtime privileges:

- `classsphere_migrator`: schema migrations and DDL (`BYPASSRLS`)
- `classsphere_app`: application runtime DML (strictly **non-superuser**, **no `BYPASSRLS`**, constrained by `FORCE ROW LEVEL SECURITY`)

Initialize roles and extensions with `classsphere-backend/scripts/init_db_roles.py` (reads `POSTGRES_SERVER`, `POSTGRES_PORT`, `POSTGRES_DB`, `POSTGRES_USER`) or `classsphere-backend/scripts/init_db_roles.sql`:

```bash
cd classsphere-backend
python scripts/init_db_roles.py
```

If using Docker for PostgreSQL:

```bash
cd classsphere-backend
docker compose up -d db
```

> **Port configuration note:** `docker-compose.yml` exposes PostgreSQL on port `5432`, `.env.example` defaults to `5433`, and `app/core/config.py` falls back to `5434` if no `.env` or environment override is provided. Align `POSTGRES_PORT`, `DATABASE_URL`, `MIGRATION_DATABASE_URL`, and `ADMIN_DATABASE_URL` in `classsphere-backend/.env` to match your active Postgres instance.

### 2. Environment Variables (`classsphere-backend/.env`)

Copy `classsphere-backend/.env.example` to `classsphere-backend/.env` and update values for your environment. Before switching `ENVIRONMENT=production`:

- Provide strong non-default database credentials for `classsphere_migrator` and `classsphere_app`.
- Configure RS256 signing keys via `JWT_PRIVATE_KEY` / `JWT_PUBLIC_KEY` (or `JWT_PRIVATE_KEY_PATH` / `JWT_PUBLIC_KEY_PATH`); development mode generates an ephemeral in-memory keypair if keys are absent, whereas production fails closed.
- Configure a 32-byte AES-256-GCM key in `BIOMETRIC_ENCRYPTION_KEY` (production fails closed if omitted; non-production caches a dev key in `.keys/biometric_aes256.key`).
- Restrict `CORS_ORIGINS` to trusted production origins.

---

## Backend & Frontend Setup

### 1. Backend Installation & Migrations

```bash
cd classsphere-backend
python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
# Linux/macOS:        source .venv/bin/activate
pip install -r requirements.txt

# Apply all database migrations (0001 through 0014)
alembic upgrade head
```

**Migration notes:**
- Migrations `0001` through `0014` install PostgreSQL extensions, tenancy/identity tables, cohorts, infrastructure/curriculum, timetable engine, classroom operations, telemetry/safety, department audit ledger, demo fixture guards (`0009`/`0012`), biometric face registration & RLS (`0010`/`0011`), academic lifecycle fields (`0013`), and Mode B institution audit ledger (`0014`).
- `alembic downgrade 0014:0013` intentionally aborts if `institution_audit_ledger` contains any records, preventing accidental destruction of governance history.

### 2. Optional Demo Sandbox Seeding (`INST-DEMO`)

To populate the deterministic `INST-DEMO` demonstration tenant (Student, Faculty, HOD, 2 departments, 93 students, timetable, historical sessions, and legacy department audit blocks):

```bash
cd classsphere-backend
python -m scripts.seed_portal_demo
```

Seeded login password for `INST-DEMO` demo personas (`student@classsphere.edu`, `faculty@classsphere.edu`, `hod@classsphere.edu`): `ClassSphere@2026`. (`INST-DEMO` does not include a seeded `ADMIN` user by design, and the repository does not provide a standalone Admin bootstrap CLI script or public Admin signup endpoint; `POST /api/v1/admin/users` requires an authenticated `ADMIN` principal, while automated suites `test_31`–`test_37` provision temporary `ADMIN` rows under `classsphere_migrator`.)

### 3. Run Backend API

```bash
cd classsphere-backend
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Interactive OpenAPI docs are served at `http://127.0.0.1:8000/docs` when `ENVIRONMENT != "production"`.

### 4. Run Frontend Console

```bash
cd frontend
pnpm install      # or: npm install
pnpm dev          # runs Vite on http://127.0.0.1:5173 and proxies /api/v1 -> :8000
```

When serving behind a non-localhost preview hostname, pass `PREVIEW_ALLOWED_HOST=<hostname>` to Vite.

### 5. MCP Server (Optional)

See [`mcp-server/README.md`](mcp-server/README.md) for configuring the stdio MCP server against a running backend instance.

---

## Test & Verification Commands

### Backend Regression Suite (`test_01` – `test_38`)

```bash
cd classsphere-backend
# Windows PowerShell:
.\.venv\Scripts\pytest.exe -v
# Linux/macOS:
.venv/bin/pytest -v
```

Covers schema/extensions, timetable collisions, multi-tenant RLS, demo-fixture immutability, attendance disputes, idempotency, SOS lifecycle, cryptographic ledger integrity, security privileges, auth/JWT/RBAC, Student/Faculty/HOD workflows, Biometric Phases 1/2/3B, Admin Stages 2–7 modules (`test_31`–`test_37`), full-system integration (`test_37`), and Phase 3B face attendance end-to-end (`test_38`).

> **Test isolation note (`INST-DEV` vs `INST-TEST`):** Suites `test_01`–`test_30` and `test_38` use `INST-TEST` or ephemeral `INST-P3B-TEST` tenants. Suites `test_31`–`test_37` expect no pre-existing `INST-DEV` institution (and `test_36`/`test_37` purge `INST-DEV`), so running the full suite requires `INST-DEV` not to hold manual QA data.

### Offline Biometric Calibration Harness (Non-Mutating)

```bash
cd classsphere-backend
.\.venv\Scripts\python.exe scripts/calibrate_biometric_thresholds.py --dataset-dir /path/to/labeled_faces
.\.venv\Scripts\python.exe scripts/calibrate_biometric_thresholds.py --dataset-dir /path/to/labeled_faces --group-annotations group_annotations.json
```

Expected dataset layout under `--dataset-dir`:
- `enrolled/<student_key>/*.jpg|png|webp` — one or more reference portraits per enrolled student (centroid-averaged per `<student_key>`).
- `probes/<student_key>/*.jpg|png|webp` — one or more probe photos per known student (optional `probes/unknown/` folder for impostor probes; defaults to `--probe-mode classroom`, or pass `--probe-mode portrait`).
- Optional `--group-annotations <file.json>` — evaluates multi-face classroom group photographs via YOLO -> ROI YuNet -> ArcFace + 1:1 Hungarian assignment using the JSON schema:

```json
{
  "photos": [
    {
      "image": "group_photos/room1.jpg",
      "faces": [
        { "student_key": "stu_01", "bbox": [120, 80, 96, 96] },
        { "student_key": "stu_02", "point": [340, 130] },
        { "student_key": "unknown", "bbox": [520, 90, 90, 90] }
      ]
    }
  ]
}
```

- `image`: path to the group photograph (absolute, or relative to `--dataset-dir` or the annotation file's directory).
- `student_key`: matches an `enrolled/<student_key>` directory for enrolled students, or any unenrolled label (such as `"unknown"`) for impostors.
- `bbox` (`[x, y, w, h]`) or `point` (`[x, y]`): pixel coordinates in the original image matching a detected face (`bbox` uses IoU >= 0.20 and takes precedence if both are provided; `point` matches a containing YOLO box closest to center).

Reports TAR/FRR/FAR distributions cleanly labeled `UNVALIDATED_OFFLINE_REPORT` without modifying runtime flags (`BIOMETRIC_IDENTIFICATION_ENABLED` or `BIOMETRIC_THRESHOLDS_CALIBRATED`) or database records.

### Frontend Typecheck & Production Build

`frontend/tsconfig.active.json` defines the routed production surface used by CI/builds:

```bash
cd frontend
npm run typecheck    # runs tsc -p tsconfig.active.json --noEmit
npm run build        # runs tsc -p tsconfig.active.json && vite build
```

### MCP Server Build & Smoke Check

```bash
cd mcp-server
pnpm build
pnpm smoke
```

*(Note: `mcp-server` build and smoke checks were not re-executed during the final closing regression pass.)*

---

## Security & Tenant-Isolation Overview

- **Multi-Tenant PostgreSQL RLS**: Every runtime API query runs inside a transaction under `classsphere_app` with PostgreSQL session context (`app.current_institution_id`, `app.current_department_id`, student/class-session bindings) enforced by `ENABLE` + `FORCE ROW LEVEL SECURITY` across all `29` domain tables.
- **Role & Session Enforcement**: RS256 access/refresh JWTs encode active role and token/password rotation timestamps (`token_version` / password reset invalidates stale refresh tokens). Admin self-deactivation, self-demotion, last-active-Admin removal, and `is_demo_fixture` edits are blocked at both service and DB trigger levels.
- **Mode B Dual-Ledger Governance**:
  - Department lifecycle, academic catalog, academic profile provisioning, attendance overrides, and HOD dispute reviews write atomically to `administrative_audit_ledger` (department-scoped SHA-256 hash chain).
  - Unscoped Admin identity/role/institution operations (`POST/PATCH /admin/users`, `PUT /admin/users/{id}/roles`, `POST /admin/users/{id}/reset-password`, cross-department transfers, and institution updates) write exclusively to `institution_audit_ledger` without duplicating entries into department ledgers.
  - Both ledger tables restrict `classsphere_app` to `SELECT` and `INSERT` only (`0` `PUBLIC` grants, no `UPDATE`/`DELETE`), and verification preserves compatibility with historical `LEGACY_SEED` blocks while detecting modern payload/metadata tampering.

---

## Biometric Feature Status & Limitations

1. **Phase 1 — Student Face Registration (`Active`)**:
   - Students explicitly opt in under consent version `2026-phase1-v1` (`/student/face-registration`).
   - OpenCV YuNet + ArcFace (`w600k_r50.onnx`) extracts a 512-dimensional float32 vector in memory and discards the raw photograph immediately without disk storage.
   - Embeddings are encrypted with AES-256-GCM bound to `(institution_id, student_id, model_name)` via Authenticated Associated Data (AAD), and actions are recorded in `biometric_consent_audit_logs`.
   - Biometric consent logs (`biometric_consent_audit_logs`) are intentionally excluded from Admin governance/audit feeds.
2. **Phase 2 — Classroom Face Detection (`Active`)**:
   - `POST /api/v1/faculty/face-detection` runs `yolov8n-face-lindevs.onnx` to localize faces and return bounding boxes plus ephemeral crops for review without storing images or modifying attendance.
3. **Phase 3B — Classroom 1:N Student Identification & Roster Application (`Gated by Default`)**:
   - `POST /api/v1/faculty/attendance/start` opens an `IN_PROGRESS` session and initializes active enrolled students as `UNVERIFIED` (never pre-marked `ABSENT`).
   - `GET /api/v1/faculty/face-identification/status`, `POST /api/v1/faculty/attendance/{session_id}/identify`, and `POST /api/v1/faculty/attendance/{session_id}/apply-identifications` implement session-scoped Hungarian 1:1 matching, duplicate-student rejection (`409 DUPLICATE_STUDENT_IN_BATCH`), finalized-session locks (`409`), and audited `PRESENT` confirmation (`attendance_verification_audits`).
   - By default, **`BIOMETRIC_IDENTIFICATION_ENABLED=false`** (returning `503 BIOMETRIC_IDENTIFICATION_DISABLED` on `/identify` and provisional/matched apply requests) and **`BIOMETRIC_THRESHOLDS_CALIBRATED=false`**.
   - While `BIOMETRIC_THRESHOLDS_CALIBRATED=false`, `/identify` never emits `MATCHED`; candidates remain `UNCERTAIN` (`PROVISIONAL_CALIBRATION_ONLY`), requiring manual faculty selection, and confirmed records set `manual_override=true`. Unmatched students always stay `UNVERIFIED` and are never automatically marked `ABSENT`.

---

## Final Handover Verification Evidence & Known Limitations

- **Frontend Checks (`frontend/`)**:
  - `npm.cmd run typecheck` (`tsc -p tsconfig.active.json --noEmit`): **PASS** (`0` errors).
  - `npm.cmd run build` (`tsc -p tsconfig.active.json && vite build`): **PASS** (`1601` modules transformed).
- **Backend Non-Destructive Subset (`test_01`–`test_30`, `test_38`)**:
  - Executed with `--ignore` on `test_31`–`test_37` to preserve active Stage 11 `INST-DEV` QA data: **`221 passed, 3 failed, 13 warnings in 59.31s`**.
  - The `3` failures (`test_04_demo_fixtures_immutability.py` ×2 and `test_09_fixture_and_audit_regression.py` ×1) stem solely from `1` non-demo `IN_PROGRESS` session (`class_sessions.id = a7c16ec4-1f88-4c6b-81b2-0736a3b32007`, `47` `UNVERIFIED` `attendance_records`) started on `2026-12-11` inside `INST-DEMO` (`92` sessions vs expected `91` demo sessions).
  - The `42` tests across `test_31`–`test_37` (Admin Stages 2–7 and full-system integration) were excluded in the final run because they assert `INST-DEV` absence or purge `INST-DEV`.
- **Browser & RBAC Verification (`INST-DEV`)**:
  - Read-only CDP browser verification passed across `STUDENT`, `FACULTY`, and `HOD` portals (`15` routes on desktop `1280×840` and mobile `390×844`, cross-role route isolation, `216` API requests with `0` `4xx`/`5xx`, `0` console errors, `0` JS exceptions).
  - Live Admin API RBAC checks passed (`401` unauthenticated; `403 INSUFFICIENT_ROLE_PERMISSIONS` for `STUDENT`, `FACULTY`, and `HOD`). Authenticated `/admin/*` browser verification was **not** executed in the final pass because no `ADMIN` account exists in the preserved database (`INST-DEMO` has no Admin by design; Stage 11 `INST-DEV` seeded Student/Faculty/HOD only).
- **Stage 11 Biometric Verification (`INST-DEV`)**:
  - Negative upload checks (`422 NO_FACE_DETECTED`, `422 INVALID_IMAGE_FORMAT`), positive single-face Phase 1 enrollment (`200`, `512`-D AES-256-GCM + `CONSENT_AND_REGISTER` audit), positive Phase 2 detection (`200`, `1` face at `91%`), and controlled provisional Phase 3B tests (`TC-01`–`TC-08`) passed with `BIOMETRIC_THRESHOLDS_CALIBRATED=false` throughout and `BIOMETRIC_IDENTIFICATION_ENABLED` restored to `false`.
- **Key Known Limitations**:
  - **Biometric threshold calibration**: `BIOMETRIC_THRESHOLDS_CALIBRATED` remains `false`; no labeled multi-person classroom validation dataset has been collected yet, and live UI positive checks used a single-face photo (`team_photo.jpg`). Multi-face competition relies on synthetic vector unit/E2E tests (`test_28`, `test_38`), not accuracy benchmarks.
  - **Scope**: Local academic platform configuration only; production hardening (TLS termination, persistent RS256/AES key management, refresh-token revocation ledger, production deployment) is out of scope.

---

## Additional Documentation

- [`docs/INTEGRATION.md`](docs/INTEGRATION.md) — Verified `/api/v1` endpoint reference, frontend route map, migration `0001`–`0014` overview, and workflow notes.
- [`mcp-server/README.md`](mcp-server/README.md) — MCP stdio server setup, environment variables, and tool catalog.
