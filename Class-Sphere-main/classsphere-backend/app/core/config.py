"""
ClassSphere Centralized Configuration Module.
Loads environment variables safely using Pydantic Settings v2.
"""
import os
from typing import List, Optional
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field, model_validator
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives import serialization

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=os.path.join(BASE_DIR, ".env"),
        env_file_encoding="utf-8",
        extra="ignore"
    )

    ENVIRONMENT: str = "development"
    LOG_LEVEL: str = "INFO"
    PROJECT_NAME: str = "ClassSphere Core API"
    API_V1_PREFIX: str = "/api/v1"

    # PostgreSQL Connection Configuration
    POSTGRES_SERVER: str = "127.0.0.1"
    POSTGRES_PORT: int = 5434
    POSTGRES_DB: str = "classsphere"
    POSTGRES_USER: str = "postgres"
    POSTGRES_PASSWORD: str = "postgres_dev_password"

    # Dedicated Database Roles
    MIGRATOR_USER: str = "classsphere_migrator"
    MIGRATOR_PASSWORD: str = "migrator_secure_pass_2026"

    APP_DB_USER: str = "classsphere_app"
    APP_DB_PASSWORD: str = "app_secure_pass_2026"

    DATABASE_URL: str = Field(
        default="postgresql+asyncpg://classsphere_app:app_secure_pass_2026@127.0.0.1:5434/classsphere"
    )
    MIGRATION_DATABASE_URL: str = Field(
        default="postgresql+psycopg://classsphere_migrator:migrator_secure_pass_2026@127.0.0.1:5434/classsphere"
    )
    ADMIN_DATABASE_URL: str = Field(
        default="postgresql+psycopg://postgres:postgres_dev_password@127.0.0.1:5434/classsphere"
    )

    DB_POOL_SIZE: int = 10
    DB_MAX_OVERFLOW: int = 20
    DB_POOL_TIMEOUT: int = 30
    DB_POOL_RECYCLE: int = 1800

    # JWT RS256 Settings
    JWT_ALGORITHM: str = "RS256"
    JWT_PRIVATE_KEY: Optional[str] = None
    JWT_PUBLIC_KEY: Optional[str] = None
    JWT_PRIVATE_KEY_PATH: Optional[str] = ".keys/jwt_rsa_private.pem"
    JWT_PUBLIC_KEY_PATH: Optional[str] = ".keys/jwt_rsa_public.pem"
    JWT_ACCESS_TOKEN_EXPIRE_MINUTES: int = 15
    JWT_REFRESH_TOKEN_EXPIRE_DAYS: int = 7
    JWT_ISSUER: str = "classsphere-auth"
    JWT_AUDIENCE: str = "classsphere-api"

    # CORS Configuration
    CORS_ORIGINS: List[str] = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:4173",
        "http://127.0.0.1:4173",
    ]

    # Biometric Face Registration (Phase 1)
    BIOMETRIC_ENCRYPTION_KEY: Optional[str] = None
    BIOMETRIC_ENCRYPTION_KEY_ID: str = "dev-aes256-v1"
    BIOMETRIC_MODEL_DIR: str = ".models"
    ARCFACE_MODEL_PATH: str = ".models/w600k_r50.onnx"
    ARCFACE_MODEL_NAME: str = "arcface-w600k-r50-onnx"
    BIOMETRIC_CONSENT_VERSION: str = "2026-phase1-v1"
    BIOMETRIC_MAX_IMAGE_BYTES: int = 5 * 1024 * 1024

    # Classroom Group Photo Face Detection (Phase 2)
    # Academic project usage only: lindevs/yolov8-face weights are trained on WIDER FACE
    # using Ultralytics YOLOv8 (AGPL-3.0); see yolo_face_detector.py for licensing details.
    YOLO_FACE_MODEL_PATH: str = ".models/yolov8n-face-lindevs.onnx"
    YOLO_FACE_MODEL_NAME: str = "yolov8n-face-lindevs-onnx"
    YOLO_FACE_INPUT_SIZE: int = 640
    YOLO_FACE_CONF_THRESHOLD: float = Field(default=0.45, ge=0.25, le=0.90)
    YOLO_FACE_IOU_THRESHOLD: float = Field(default=0.45, ge=0.20, le=0.70)
    CLASSROOM_MAX_IMAGE_BYTES: int = 10 * 1024 * 1024

    # Classroom Student Identification (Phase 3B)
    BIOMETRIC_IDENTIFICATION_ENABLED: bool = False
    BIOMETRIC_THRESHOLDS_CALIBRATED: bool = False
    BIOMETRIC_MATCH_THRESHOLD: float = Field(default=0.45, ge=0.20, le=0.95)
    BIOMETRIC_UNCERTAIN_THRESHOLD: float = Field(default=0.30, ge=0.10, le=0.90)
    BIOMETRIC_AMBIGUITY_MARGIN: float = Field(default=0.08, ge=0.0, le=0.50)
    BIOMETRIC_COLUMN_COMPETITION_MARGIN: float = Field(default=0.08, ge=0.0, le=0.50)
    BIOMETRIC_MIN_FACE_PX: int = Field(default=28, ge=16, le=128)
    BIOMETRIC_MAX_ROI_DIM: int = Field(default=640, ge=320, le=1280)
    BIOMETRIC_YUNET_CLASSROOM_SCORE_THRESHOLD: float = Field(default=0.45, ge=0.20, le=0.90)
    BIOMETRIC_CLASSROOM_MIN_SHARPNESS: float = Field(default=8.0, ge=0.0, le=200.0)

    @model_validator(mode="after")
    def _validate_biometric_thresholds(self) -> "Settings":
        if self.BIOMETRIC_UNCERTAIN_THRESHOLD > self.BIOMETRIC_MATCH_THRESHOLD:
            raise ValueError("BIOMETRIC_UNCERTAIN_THRESHOLD cannot exceed BIOMETRIC_MATCH_THRESHOLD.")
        return self

    def get_jwt_private_key(self) -> str:
        """Returns the RSA private key in PEM format."""
        if self.JWT_PRIVATE_KEY:
            return self.JWT_PRIVATE_KEY
        if self.JWT_PRIVATE_KEY_PATH:
            path = self.JWT_PRIVATE_KEY_PATH
            if not os.path.isabs(path):
                path = os.path.join(BASE_DIR, path)
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8") as f:
                    return f.read()
        if self.ENVIRONMENT == "production":
            raise RuntimeError("JWT_PRIVATE_KEY or JWT_PRIVATE_KEY_PATH must be configured in production!")
        return _get_or_create_dev_keypair()[0]

    def get_jwt_public_key(self) -> str:
        """Returns the RSA public key in PEM format."""
        if self.JWT_PUBLIC_KEY:
            return self.JWT_PUBLIC_KEY
        if self.JWT_PUBLIC_KEY_PATH:
            path = self.JWT_PUBLIC_KEY_PATH
            if not os.path.isabs(path):
                path = os.path.join(BASE_DIR, path)
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8") as f:
                    return f.read()
        if self.ENVIRONMENT == "production":
            raise RuntimeError("JWT_PUBLIC_KEY or JWT_PUBLIC_KEY_PATH must be configured in production!")
        return _get_or_create_dev_keypair()[1]

_cached_dev_keypair = None

def _get_or_create_dev_keypair():
    global _cached_dev_keypair
    if _cached_dev_keypair is None:
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        priv_pem = key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption()
        ).decode("utf-8")
        pub_pem = key.public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo
        ).decode("utf-8")
        _cached_dev_keypair = (priv_pem, pub_pem)
    return _cached_dev_keypair

settings = Settings()
