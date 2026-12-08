"""
API v1 Router aggregation.
"""
from fastapi import APIRouter
from app.api.v1.endpoints import (
    admin,
    auth,
    face_registration,
    faculty,
    health,
    hod,
    incidents,
    notifications,
    students,
    test_roles,
)

api_v1_router = APIRouter()

api_v1_router.include_router(health.router)
api_v1_router.include_router(auth.router)
api_v1_router.include_router(test_roles.router)

# Student experience
api_v1_router.include_router(students.router)
api_v1_router.include_router(face_registration.router)
api_v1_router.include_router(notifications.router)

# Operational consoles
api_v1_router.include_router(faculty.router)
api_v1_router.include_router(hod.router)
api_v1_router.include_router(incidents.router)

# Administrative management
api_v1_router.include_router(admin.router)
