"""
Test Suite 31: Task 4, Stage 1 — Admin Backend Foundation.

Covers:
1. RBAC & auth boundaries on `/api/v1/admin/institution` (401 unauth, 403 STUDENT/FACULTY/HOD,
   200 ADMIN with NULL department_id; inactive/unscoped admin rejection).
2. GET & PATCH `/api/v1/admin/institution` payload normalization/validation (422 empty,
   invalid timezone, invalid domain) and eager commit visibility before returning HTTP responses.
3. Cross-tenant isolation: tenant-scoped ADMIN cannot read/modify foreign institutions;
   verified_department_rls_scope rejects foreign department IDs without mutating GUCs.
4. Savepoint-protected `23505` domain uniqueness conflict mapped to `INSTITUTION_DOMAIN_EXISTS`
   strictly when constraint_name == `institutions_domain_key`, leaving the AsyncSession and
   outer PostgreSQL transaction un-aborted and immediately reusable.
5. `verified_department_rls_scope` GUC lifecycle & savepoint recovery under normal exit, nested
   scopes, AppException, and genuine PostgreSQL `IntegrityError` failures, plus NULL-dept
   biometric isolation preservation (`facial_embeddings` == 0 rows).
6. Shared `audit_ledger_service` hash-chain construction, key-order invariance, and tamper detection.
7. Strict isolated `INST-DEV` + foreign tenant teardown and `INST-DEMO` untouched invariants.
"""
from __future__ import annotations

import hashlib
import uuid
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.core.database import AsyncSessionLocal, set_tenant_context
from app.core.dependencies import AuthenticatedUser
from app.core.exceptions import ConflictError, NotFoundError, PermissionDeniedError
from app.core.security import get_password_hash
from app.schemas.admin import AdminInstitutionUpdateRequest
from app.services import admin_service, audit_ledger_service
from app.services.auth_service import DEV_INSTITUTION_ID
from tests.conftest import purge_institution_records


async def _login(async_client, institution_id: uuid.UUID, email: str, password: str) -> str:
    res = await async_client.post(
        "/api/v1/auth/login",
        json={
            "email": email,
            "password": password,
            "institution_id": str(institution_id),
        },
    )
    assert res.status_code == 200, f"Login failed for {email}: {res.text}"
    return res.json()["access_token"]


@pytest.fixture
def admin_dev_fixture(migrator_conn, demo_institution_id, demo_department_id):
    suffix = uuid.uuid4().hex[:8].upper()
    pwd = "AdminStage1Pass!2026"
    pwd_hash = get_password_hash(pwd)

    dev_code = "INST-DEV"
    dev_inst_id = DEV_INSTITUTION_ID
    dev_domain = f"dev.{suffix.lower()}.classsphere.edu"
    dev_dept_a = uuid.uuid4()
    dev_dept_b = uuid.uuid4()

    admin_uid = uuid.uuid4()
    hod_uid = uuid.uuid4()
    fac_uid = uuid.uuid4()
    stu_uid = uuid.uuid4()

    foreign_code = f"INST-ADM-F-{suffix[:6]}"
    foreign_inst_id = uuid.uuid4()
    foreign_domain = f"foreign.{suffix.lower()}.classsphere.edu"
    foreign_dept_id = uuid.uuid4()
    foreign_admin_uid = uuid.uuid4()

    with migrator_conn.cursor() as cur:
        cur.execute("SELECT id FROM institutions WHERE code = %s;", (dev_code,))
        assert cur.fetchone() is None, "INST-DEV unexpectedly pre-exists before Stage 1 test."

        cur.execute(
            "SELECT name, domain, timezone, is_active FROM institutions WHERE id = %s;",
            (demo_institution_id,),
        )
        demo_inst_baseline = cur.fetchone()
        cur.execute(
            "SELECT COUNT(*) AS cnt FROM users WHERE institution_id = %s;",
            (demo_institution_id,),
        )
        demo_user_baseline = cur.fetchone()["cnt"]
        cur.execute(
            "SELECT COUNT(*) AS cnt FROM timetable_slots WHERE department_id = %s;",
            (demo_department_id,),
        )
        demo_slot_baseline = cur.fetchone()["cnt"]

    try:
        with migrator_conn.cursor() as cur:
            # Isolated INST-DEV tenant
            cur.execute(
                """
                INSERT INTO institutions (id, code, name, domain, timezone, is_active)
                VALUES (%s, %s, 'ClassSphere Dev Institution', %s, 'Asia/Kolkata', true);
                """,
                (dev_inst_id, dev_code, dev_domain),
            )
            cur.execute(
                """
                INSERT INTO departments (id, institution_id, code, name, is_active)
                VALUES (%s, %s, 'CSE', 'Computer Science & Eng', true),
                       (%s, %s, 'ECE', 'Electronics & Comm', true);
                """,
                (dev_dept_a, dev_inst_id, dev_dept_b, dev_inst_id),
            )

            # ADMIN user intentionally has NULL department_id (institution-wide)
            cur.execute(
                """
                INSERT INTO users (id, institution_id, department_id, email, full_name, password_hash, is_active, is_demo_fixture)
                VALUES (%s, %s, NULL, %s, 'Dev Institution Admin', %s, true, false);
                """,
                (admin_uid, dev_inst_id, f"admin.{suffix.lower()}@dev.edu", pwd_hash),
            )
            cur.execute("INSERT INTO user_roles (user_id, role) VALUES (%s, 'ADMIN');", (admin_uid,))

            for uid, email, name, role in [
                (hod_uid, f"hod.{suffix.lower()}@dev.edu", "Dev HOD", "HOD"),
                (fac_uid, f"fac.{suffix.lower()}@dev.edu", "Dev Faculty", "FACULTY"),
                (stu_uid, f"stu.{suffix.lower()}@dev.edu", "Dev Student", "STUDENT"),
            ]:
                cur.execute(
                    """
                    INSERT INTO users (id, institution_id, department_id, email, full_name, password_hash, is_active, is_demo_fixture)
                    VALUES (%s, %s, %s, %s, %s, %s, true, false);
                    """,
                    (uid, dev_inst_id, dev_dept_a, email, name, pwd_hash),
                )
                cur.execute("INSERT INTO user_roles (user_id, role) VALUES (%s, %s);", (uid, role))

            # Foreign tenant for cross-tenant isolation & domain collision checks
            cur.execute(
                """
                INSERT INTO institutions (id, code, name, domain, timezone, is_active)
                VALUES (%s, %s, 'Foreign Alpha University', %s, 'America/New_York', true);
                """,
                (foreign_inst_id, foreign_code, foreign_domain),
            )
            cur.execute(
                """
                INSERT INTO departments (id, institution_id, code, name, is_active)
                VALUES (%s, %s, 'MECH', 'Mechanical Engineering', true);
                """,
                (foreign_dept_id, foreign_inst_id),
            )
            cur.execute(
                """
                INSERT INTO users (id, institution_id, department_id, email, full_name, password_hash, is_active, is_demo_fixture)
                VALUES (%s, %s, NULL, %s, 'Foreign Admin', %s, true, false);
                """,
                (foreign_admin_uid, foreign_inst_id, f"admin.{suffix.lower()}@foreign.edu", pwd_hash),
            )
            cur.execute(
                "INSERT INTO user_roles (user_id, role) VALUES (%s, 'ADMIN');",
                (foreign_admin_uid,),
            )

        yield {
            "password": pwd,
            "dev": {
                "inst_id": dev_inst_id,
                "code": dev_code,
                "domain": dev_domain,
                "dept_a": dev_dept_a,
                "dept_b": dev_dept_b,
                "admin_uid": admin_uid,
                "admin_email": f"admin.{suffix.lower()}@dev.edu",
                "hod_email": f"hod.{suffix.lower()}@dev.edu",
                "fac_email": f"fac.{suffix.lower()}@dev.edu",
                "stu_email": f"stu.{suffix.lower()}@dev.edu",
            },
            "foreign": {
                "inst_id": foreign_inst_id,
                "code": foreign_code,
                "domain": foreign_domain,
                "dept_id": foreign_dept_id,
                "admin_uid": foreign_admin_uid,
                "admin_email": f"admin.{suffix.lower()}@foreign.edu",
            },
        }
    finally:
        with migrator_conn.cursor() as cur:
            purge_institution_records(cur, dev_code)
            purge_institution_records(cur, foreign_code)

            cur.execute(
                "SELECT name, domain, timezone, is_active FROM institutions WHERE id = %s;",
                (demo_institution_id,),
            )
            assert cur.fetchone() == demo_inst_baseline
            cur.execute(
                "SELECT COUNT(*) AS cnt FROM users WHERE institution_id = %s;",
                (demo_institution_id,),
            )
            assert cur.fetchone()["cnt"] == demo_user_baseline
            cur.execute(
                "SELECT COUNT(*) AS cnt FROM timetable_slots WHERE department_id = %s;",
                (demo_department_id,),
            )
            assert cur.fetchone()["cnt"] == demo_slot_baseline


@pytest.mark.asyncio
async def test_admin_institution_auth_rbac_and_null_dept_isolation(async_client, admin_dev_fixture):
    dev = admin_dev_fixture["dev"]
    pwd = admin_dev_fixture["password"]

    # Unauthenticated requests rejected with 401
    unauth_get = await async_client.get("/api/v1/admin/institution")
    assert unauth_get.status_code == 401
    unauth_patch = await async_client.patch(
        "/api/v1/admin/institution",
        json={"name": "Unauthorized Change"},
    )
    assert unauth_patch.status_code == 401

    # Non-ADMIN roles rejected with 403
    for role_email in [dev["stu_email"], dev["fac_email"], dev["hod_email"]]:
        tok = await _login(async_client, dev["inst_id"], role_email, pwd)
        r_get = await async_client.get(
            "/api/v1/admin/institution",
            headers={"Authorization": f"Bearer {tok}"},
        )
        assert r_get.status_code == 403
        assert r_get.json()["error"]["code"] == "INSUFFICIENT_ROLE_PERMISSIONS"

        r_patch = await async_client.patch(
            "/api/v1/admin/institution",
            headers={"Authorization": f"Bearer {tok}"},
            json={"name": "Role Escalation Attempt"},
        )
        assert r_patch.status_code == 403
        assert r_patch.json()["error"]["code"] == "INSUFFICIENT_ROLE_PERMISSIONS"

    # Active ADMIN with NULL department_id succeeds
    admin_tok = await _login(async_client, dev["inst_id"], dev["admin_email"], pwd)
    ok_get = await async_client.get(
        "/api/v1/admin/institution",
        headers={"Authorization": f"Bearer {admin_tok}"},
    )
    assert ok_get.status_code == 200
    body = ok_get.json()
    assert body["id"] == str(dev["inst_id"])
    assert body["code"] == "INST-DEV"
    assert body["name"] == "ClassSphere Dev Institution"
    assert body["domain"] == dev["domain"]
    assert body["timezone"] == "Asia/Kolkata"
    assert body["is_active"] is True

    # Preserve NULL-department biometric isolation guarantee
    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(
                session,
                dev["inst_id"],
                department_id=None,
                user_id=dev["admin_uid"],
                user_role="ADMIN",
            )
            bio_res = await session.execute(text("SELECT COUNT(*) FROM student_face_registrations"))
            assert bio_res.scalar_one() == 0

    # Defense-in-depth service check rejects inactive admin or missing tenant scope
    inactive_admin = AuthenticatedUser(
        id=dev["admin_uid"],
        email=dev["admin_email"],
        full_name="Inactive Admin",
        role="ADMIN",
        institution_id=dev["inst_id"],
        department_id=None,
        is_active=False,
    )
    with pytest.raises(PermissionDeniedError):
        admin_service._ensure_admin_context(inactive_admin)


@pytest.mark.asyncio
async def test_admin_institution_validation_and_eager_commit(async_client, admin_dev_fixture):
    dev = admin_dev_fixture["dev"]
    admin_tok = await _login(async_client, dev["inst_id"], dev["admin_email"], admin_dev_fixture["password"])
    headers = {"Authorization": f"Bearer {admin_tok}"}

    # Empty update rejected (422)
    empty_res = await async_client.patch("/api/v1/admin/institution", headers=headers, json={})
    assert empty_res.status_code == 422

    # Invalid IANA timezone rejected (422)
    bad_tz = await async_client.patch(
        "/api/v1/admin/institution",
        headers=headers,
        json={"timezone": "Mars/Olympus_Mons"},
    )
    assert bad_tz.status_code == 422

    # Invalid domain syntax rejected (422)
    bad_dom = await async_client.patch(
        "/api/v1/admin/institution",
        headers=headers,
        json={"domain": "not valid domain"},
    )
    assert bad_dom.status_code == 422

    # Valid normalized PATCH commits eagerly and is visible on immediate sequential GET
    updated_domain = f"updated.{dev['domain']}"
    patch_res = await async_client.patch(
        "/api/v1/admin/institution",
        headers=headers,
        json={
            "name": "  ClassSphere Dev Campus Updated  ",
            "domain": f"  {updated_domain.upper()}  ",
            "timezone": "  UTC  ",
        },
    )
    assert patch_res.status_code == 200
    patch_body = patch_res.json()
    assert patch_body["name"] == "ClassSphere Dev Campus Updated"
    assert patch_body["domain"] == updated_domain
    assert patch_body["timezone"] == "UTC"

    fresh_get = await async_client.get("/api/v1/admin/institution", headers=headers)
    assert fresh_get.status_code == 200
    assert fresh_get.json()["name"] == "ClassSphere Dev Campus Updated"
    assert fresh_get.json()["domain"] == updated_domain
    assert fresh_get.json()["timezone"] == "UTC"


@pytest.mark.asyncio
async def test_admin_cross_tenant_rls_isolation(async_client, admin_dev_fixture, migrator_conn):
    dev = admin_dev_fixture["dev"]
    foreign = admin_dev_fixture["foreign"]
    pwd = admin_dev_fixture["password"]

    dev_tok = await _login(async_client, dev["inst_id"], dev["admin_email"], pwd)
    foreign_tok = await _login(async_client, foreign["inst_id"], foreign["admin_email"], pwd)

    dev_res = await async_client.get(
        "/api/v1/admin/institution",
        headers={"Authorization": f"Bearer {dev_tok}"},
    )
    foreign_res = await async_client.get(
        "/api/v1/admin/institution",
        headers={"Authorization": f"Bearer {foreign_tok}"},
    )
    assert dev_res.status_code == 200
    assert foreign_res.status_code == 200
    assert dev_res.json()["id"] == str(dev["inst_id"])
    assert foreign_res.json()["id"] == str(foreign["inst_id"])

    # Updating INST-DEV never touches foreign institution
    await async_client.patch(
        "/api/v1/admin/institution",
        headers={"Authorization": f"Bearer {dev_tok}"},
        json={"name": "Dev Only Renamed"},
    )
    with migrator_conn.cursor() as cur:
        cur.execute("SELECT name, domain FROM institutions WHERE id = %s;", (foreign["inst_id"],))
        f_row = cur.fetchone()
        assert f_row["name"] == "Foreign Alpha University"
        assert f_row["domain"] == foreign["domain"]

    # PostgreSQL tenant RLS on institutions table restricts rows strictly to active tenant
    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, dev["inst_id"], department_id=None)
            visible_ids = (await session.execute(text("SELECT id FROM institutions"))).scalars().all()
            assert visible_ids == [dev["inst_id"]]

            # Foreign department rejected before touching GUC
            with pytest.raises(NotFoundError) as exc_info:
                async with admin_service.verified_department_rls_scope(
                    session, dev["inst_id"], foreign["dept_id"]
                ):
                    pytest.fail("Should not enter verified scope for foreign department.")
            assert exc_info.value.code == "DEPARTMENT_NOT_FOUND"
            guc = (
                await session.execute(
                    text("SELECT COALESCE(current_setting('app.current_department_id', true), '')")
                )
            ).scalar_one()
            assert guc == ""


@pytest.mark.asyncio
async def test_admin_domain_conflict_409_constraint_and_session_usability(async_client, admin_dev_fixture):
    dev = admin_dev_fixture["dev"]
    foreign = admin_dev_fixture["foreign"]
    pwd = admin_dev_fixture["password"]

    dev_tok = await _login(async_client, dev["inst_id"], dev["admin_email"], pwd)
    headers = {"Authorization": f"Bearer {dev_tok}"}

    # HTTP 409 on domain collision (case-insensitive normalization)
    conflict_res = await async_client.patch(
        "/api/v1/admin/institution",
        headers=headers,
        json={"domain": foreign["domain"].upper()},
    )
    assert conflict_res.status_code == 409
    assert conflict_res.json()["error"]["code"] == "INSTITUTION_DOMAIN_EXISTS"

    # Original domain stays intact
    check_res = await async_client.get("/api/v1/admin/institution", headers=headers)
    assert check_res.status_code == 200
    assert check_res.json()["domain"] == dev["domain"]

    # Same-AsyncSession & same-transaction usability after 409 ConflictError
    admin_user = AuthenticatedUser(
        id=dev["admin_uid"],
        email=dev["admin_email"],
        full_name="Dev Institution Admin",
        role="ADMIN",
        institution_id=dev["inst_id"],
        department_id=None,
        is_active=True,
    )
    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(
                session,
                dev["inst_id"],
                department_id=None,
                user_id=dev["admin_uid"],
                user_role="ADMIN",
            )

            with pytest.raises(ConflictError) as conflict_exc:
                await admin_service.update_institution_profile(
                    session,
                    admin_user,
                    AdminInstitutionUpdateRequest(domain=foreign["domain"]),
                )
            assert conflict_exc.value.code == "INSTITUTION_DOMAIN_EXISTS"

            # Outer transaction must NOT be aborted (no 25P02); subsequent queries and updates succeed
            post_409_name = (
                await session.execute(text("SELECT name FROM institutions WHERE id = :id"), {"id": str(dev["inst_id"])})
            ).scalar_one()
            assert post_409_name == "ClassSphere Dev Institution"

            updated = await admin_service.update_institution_profile(
                session,
                admin_user,
                AdminInstitutionUpdateRequest(name="Post-409 Healthy Session Name"),
            )
            assert updated.name == "Post-409 Healthy Session Name"
            await session.rollback()

    # Non-domain 23505 unique violations must NOT be misclassified as INSTITUTION_DOMAIN_EXISTS
    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(
                session,
                dev["inst_id"],
                department_id=None,
                user_id=dev["admin_uid"],
                user_role="ADMIN",
            )
            orig_execute = session.execute
            async def _fake_execute(stmt, *args, **kwargs):
                if getattr(stmt, "is_update", False):
                    driver_exc = SimpleNamespace(sqlstate="23505", constraint_name="institutions_code_key")
                    orig_err = SimpleNamespace(sqlstate="23505", pgcode="23505", driver_exception=driver_exc)
                    raise IntegrityError("UPDATE institutions ...", {}, orig_err)
                return await orig_execute(stmt, *args, **kwargs)

            with patch.object(session, "execute", side_effect=_fake_execute):
                with pytest.raises(IntegrityError):
                    await admin_service.update_institution_profile(
                        session,
                        admin_user,
                        AdminInstitutionUpdateRequest(name="Other Constraint Violation"),
                    )


@pytest.mark.asyncio
async def test_verified_department_rls_scope_guc_restoration_and_sql_failure_recovery(admin_dev_fixture):
    dev = admin_dev_fixture["dev"]
    dept_a = dev["dept_a"]
    dept_b = dev["dept_b"]

    # Calling outside an active transaction raises RuntimeError
    async with AsyncSessionLocal() as no_tx_session:
        with pytest.raises(RuntimeError):
            async with admin_service.verified_department_rls_scope(no_tx_session, dev["inst_id"], dept_a):
                pass

    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, dev["inst_id"], department_id=None)

            # Root GUC starts empty
            root_guc = (
                await session.execute(
                    text("SELECT COALESCE(current_setting('app.current_department_id', true), '')")
                )
            ).scalar_one()
            assert root_guc == ""

            # Normal entry/exit & nested scope + SQL failure inside nested scope
            async with admin_service.verified_department_rls_scope(session, dev["inst_id"], dept_a) as scope_a:
                assert scope_a["id"] == dept_a
                assert scope_a["code"] == "CSE"

                await audit_ledger_service.append_ledger_block(
                    session=session,
                    department_id=dept_a,
                    actor_user_id=dev["admin_uid"],
                    report_metadata={"action": "STAGE1_TEST_BLOCK", "seq": 1},
                )
                cnt_a = (
                    await session.execute(text("SELECT COUNT(*) FROM administrative_audit_ledger"))
                ).scalar_one()
                assert cnt_a == 1

                # Nested scope for dept_b isolates RLS to dept_b and survives real PG IntegrityError
                with pytest.raises(IntegrityError):
                    async with admin_service.verified_department_rls_scope(session, dev["inst_id"], dept_b) as scope_b:
                        assert scope_b["id"] == dept_b
                        inner_guc = (
                            await session.execute(text("SELECT current_setting('app.current_department_id', true)"))
                        ).scalar_one()
                        assert inner_guc == str(dept_b)

                        # dept_a ledger row is hidden inside dept_b scope
                        cnt_b = (
                            await session.execute(text("SELECT COUNT(*) FROM administrative_audit_ledger"))
                        ).scalar_one()
                        assert cnt_b == 0

                        # Real PostgreSQL ForeignKeyViolation -> marks PG subtransaction aborted (25P02)
                        await session.execute(
                            text(
                                """
                                INSERT INTO administrative_audit_ledger (
                                    id, department_id, endorsed_by_user_id, block_index,
                                    previous_hash, payload_hash, ledger_hash, report_metadata
                                )
                                VALUES (
                                    :id, :dept_id, :bad_user_id, 1,
                                    :zero_hash, :zero_hash, :zero_hash, '{}'::jsonb
                                )
                                """
                            ),
                            {
                                "id": str(uuid.uuid4()),
                                "dept_id": str(dept_b),
                                "bad_user_id": str(uuid.uuid4()),
                                "zero_hash": "0" * 64,
                            },
                        )

                # After nested PG failure, GUC MUST be restored to dept_a and outer tx MUST remain usable
                restored_to_a = (
                    await session.execute(text("SELECT current_setting('app.current_department_id', true)"))
                ).scalar_one()
                assert restored_to_a == str(dept_a)
                still_visible_a = (
                    await session.execute(text("SELECT COUNT(*) FROM administrative_audit_ledger"))
                ).scalar_one()
                assert still_visible_a == 1

            # After outer scope exits normally, GUC MUST return to '' and RLS returns 0 rows
            restored_to_root = (
                await session.execute(
                    text("SELECT COALESCE(current_setting('app.current_department_id', true), '')")
                )
            ).scalar_one()
            assert restored_to_root == ""
            assert (
                await session.execute(text("SELECT COUNT(*) FROM administrative_audit_ledger"))
            ).scalar_one() == 0

            # Root-level SQL IntegrityError also restores GUC back to '' cleanly
            with pytest.raises(IntegrityError):
                async with admin_service.verified_department_rls_scope(session, dev["inst_id"], dept_a):
                    await session.execute(
                        text(
                            """
                            INSERT INTO administrative_audit_ledger (
                                id, department_id, endorsed_by_user_id, block_index,
                                previous_hash, payload_hash, ledger_hash, report_metadata
                            )
                            VALUES (
                                :id, :dept_id, :bad_user_id, 99,
                                :zero_hash, :zero_hash, :zero_hash, '{}'::jsonb
                            )
                            """
                        ),
                        {
                            "id": str(uuid.uuid4()),
                            "dept_id": str(dept_a),
                            "bad_user_id": str(uuid.uuid4()),
                            "zero_hash": "0" * 64,
                        },
                    )

            after_root_err = (
                await session.execute(
                    text("SELECT COALESCE(current_setting('app.current_department_id', true), '')")
                )
            ).scalar_one()
            assert after_root_err == ""
            assert (await session.execute(text("SELECT 1"))).scalar_one() == 1

            # Python AppException inside scope also restores GUC cleanly
            class _SentinelError(Exception):
                pass

            with pytest.raises(_SentinelError):
                async with admin_service.verified_department_rls_scope(session, dev["inst_id"], dept_b):
                    raise _SentinelError("App exception inside scope")

            after_py_err = (
                await session.execute(
                    text("SELECT COALESCE(current_setting('app.current_department_id', true), '')")
                )
            ).scalar_one()
            assert after_py_err == ""
            await session.rollback()


@pytest.mark.asyncio
async def test_shared_audit_ledger_service_chain_and_tamper_detection(admin_dev_fixture):
    dev = admin_dev_fixture["dev"]
    dept_a = dev["dept_a"]

    async with AsyncSessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, dev["inst_id"], department_id=None)
            async with admin_service.verified_department_rls_scope(session, dev["inst_id"], dept_a):
                idx1, hash1 = await audit_ledger_service.append_ledger_block(
                    session=session,
                    department_id=dept_a,
                    actor_user_id=dev["admin_uid"],
                    report_metadata={"z": 2, "a": 1},
                )
                idx2, hash2 = await audit_ledger_service.append_ledger_block(
                    session=session,
                    department_id=dept_a,
                    actor_user_id=dev["admin_uid"],
                    report_metadata={"a": 1, "z": 2},
                )
                assert (idx1, idx2) == (1, 2)
                assert hash1 != hash2

                rows = (
                    await session.execute(
                        text(
                            """
                            SELECT block_index, previous_hash, payload_hash, ledger_hash
                            FROM administrative_audit_ledger
                            WHERE department_id = :dept_id
                            ORDER BY block_index ASC
                            """
                        ),
                        {"dept_id": str(dept_a)},
                    )
                ).mappings().all()

                blocks = [dict(r) for r in rows]
                assert len(blocks) == 2
                # sort_keys=True ensures identical payload_hash regardless of insertion order
                assert blocks[0]["payload_hash"] == blocks[1]["payload_hash"]
                assert blocks[0]["previous_hash"] == audit_ledger_service.GENESIS_PREVIOUS_HASH
                assert blocks[1]["previous_hash"] == blocks[0]["ledger_hash"]
                assert audit_ledger_service.verify_ledger_chain([]) is True
                assert audit_ledger_service.verify_ledger_chain(blocks) is True

                # Tamper checks
                tampered_genesis = [dict(blocks[0], previous_hash="f" * 64), dict(blocks[1])]
                assert audit_ledger_service.verify_ledger_chain(tampered_genesis) is False

                tampered_gap = [dict(blocks[0]), dict(blocks[1], block_index=3)]
                assert audit_ledger_service.verify_ledger_chain(tampered_gap) is False

                tampered_payload = [
                    dict(blocks[0]),
                    dict(blocks[1], payload_hash=hashlib.sha256(b"tampered").hexdigest()),
                ]
                assert audit_ledger_service.verify_ledger_chain(tampered_payload) is False
            await session.rollback()
