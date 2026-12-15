"""
OpenCV + ArcFace Biometric Face Registration Pipeline (Phase 1).

Architecture:
  1. Image decoding & validation (in-memory only, no disk writes)
  2. Face detection & 5-landmark localization (OpenCV YuNet; swappable for YOLO Face in Phase 2)
  3. Quality validation (single face, size, brightness, sharpness)
  4. 5-point similarity-transform face alignment to 112x112 canonical crop (OpenCV)
  5. 512-dimensional L2-normalized embedding extraction (ArcFace ONNX Runtime)
"""
from dataclasses import dataclass
import os
from threading import Lock
from typing import Protocol, Tuple

import cv2
import numpy as np
import onnxruntime as ort
from fastapi import status

from app.core.config import BASE_DIR, settings
from app.core.exceptions import AppException

# Canonical 5-point ArcFace reference landmarks for a 112x112 aligned crop:
# [right_eye, left_eye, nose_tip, right_mouth_corner, left_mouth_corner]
ARCFACE_DST_POINTS = np.array(
    [
        [38.2946, 51.6963],
        [73.5318, 51.5014],
        [56.0252, 71.7366],
        [41.5493, 92.3655],
        [70.7299, 92.2041],
    ],
    dtype=np.float32,
)


class BiometricValidationError(AppException):
    """Domain error raised when an uploaded face image fails validation or extraction."""

    def __init__(self, message: str, code: str = "BIOMETRIC_VALIDATION_ERROR"):
        super().__init__(
            message=message,
            code=code,
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        )


@dataclass(frozen=True)
class DetectedFace:
    bbox: Tuple[int, int, int, int]  # x, y, w, h
    confidence: float
    landmarks_5pt: np.ndarray  # shape (5, 2), float32


@dataclass(frozen=True)
class BiometricExtractionResult:
    embedding: np.ndarray  # shape (512,), float32, L2-normalized
    quality_score: float
    model_name: str


@dataclass(frozen=True)
class BiometricEngineStatus:
    biometric_engine_ready: bool
    yunet_detector_ready: bool
    arcface_embedder_ready: bool
    execution_provider: str
    status_message: str


class FaceDetector(Protocol):
    """Protocol allowing OpenCV YuNet to be swapped for YOLO Face in Phase 2."""

    def detect(self, bgr_image: np.ndarray) -> list[DetectedFace]:
        ...


class OpenCVYuNetDetector:
    """OpenCV FaceDetectorYN wrapper providing bounding boxes and 5 facial landmarks."""

    def __init__(
        self,
        model_path: str,
        score_threshold: float = 0.65,
        max_detect_dim: int = 640,
    ) -> None:
        if max_detect_dim <= 0:
            raise ValueError("max_detect_dim must be a positive integer.")
        self._model_path = model_path
        self._score_threshold = score_threshold
        self._max_detect_dim = int(max_detect_dim)
        self._lock = Lock()
        self._verified_signature: Tuple[str, float] | None = None

    def check_ready(self) -> bool:
        """Verifies the YuNet ONNX model file exists and initializes in OpenCV."""
        if not os.path.isfile(self._model_path):
            self._verified_signature = None
            return False
        try:
            sig = (self._model_path, os.path.getmtime(self._model_path))
            if self._verified_signature == sig:
                return True
            with self._lock:
                if self._verified_signature == sig:
                    return True
                cv2.FaceDetectorYN.create(
                    self._model_path,
                    "",
                    (320, 320),
                    self._score_threshold,
                    0.3,
                    10,
                )
                self._verified_signature = sig
                return True
        except Exception:
            self._verified_signature = None
            return False

    def detect(self, bgr_image: np.ndarray) -> list[DetectedFace]:
        if not os.path.exists(self._model_path):
            raise AppException(
                message="Face detection model weights are not installed on the server.",
                code="BIOMETRIC_MODEL_MISSING",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        orig_h, orig_w = bgr_image.shape[:2]
        if orig_h <= 0 or orig_w <= 0:
            return []

        max_side = max(orig_w, orig_h)
        det_image = bgr_image
        det_w, det_h = orig_w, orig_h
        resized_buf: np.ndarray | None = None

        try:
            if max_side > self._max_detect_dim:
                scale = self._max_detect_dim / float(max_side)
                det_w = max(1, int(round(orig_w * scale)))
                det_h = max(1, int(round(orig_h * scale)))
                resized_buf = cv2.resize(bgr_image, (det_w, det_h), interpolation=cv2.INTER_AREA)
                det_image = resized_buf

            scale_x = det_w / float(orig_w)
            scale_y = det_h / float(orig_h)

            with self._lock:
                detector = cv2.FaceDetectorYN.create(
                    self._model_path,
                    "",
                    (det_w, det_h),
                    self._score_threshold,
                    0.3,
                    10,
                )
                _, raw_faces = detector.detect(det_image)
        finally:
            if resized_buf is not None:
                if resized_buf.flags.writeable:
                    resized_buf.fill(0)
                del resized_buf

        if raw_faces is None or len(raw_faces) == 0:
            return []

        faces: list[DetectedFace] = []
        for row in raw_faces:
            x = int(round(float(row[0]) / scale_x))
            y = int(round(float(row[1]) / scale_y))
            w = max(1, int(round(float(row[2]) / scale_x)))
            h = max(1, int(round(float(row[3]) / scale_y)))
            landmarks = np.array(
                [
                    [float(row[4]) / scale_x, float(row[5]) / scale_y],   # right eye
                    [float(row[6]) / scale_x, float(row[7]) / scale_y],   # left eye
                    [float(row[8]) / scale_x, float(row[9]) / scale_y],   # nose tip
                    [float(row[10]) / scale_x, float(row[11]) / scale_y], # right mouth
                    [float(row[12]) / scale_x, float(row[13]) / scale_y], # left mouth
                ],
                dtype=np.float32,
            )
            conf = float(row[14])
            faces.append(DetectedFace(bbox=(x, y, w, h), confidence=conf, landmarks_5pt=landmarks))
        return faces


class ArcFaceEmbedder:
    """Thread-safe lazy singleton wrapper around ArcFace ONNX Runtime inference."""

    def __init__(self, model_path: str, model_name: str) -> None:
        self._model_path = model_path
        self._model_name = model_name
        self._lock = Lock()
        self._session: ort.InferenceSession | None = None
        self._input_name: str | None = None
        self._output_name: str | None = None

    def _ensure_session(self) -> Tuple[ort.InferenceSession, str, str]:
        if self._session is not None and self._input_name and self._output_name:
            return self._session, self._input_name, self._output_name

        with self._lock:
            if self._session is not None and self._input_name and self._output_name:
                return self._session, self._input_name, self._output_name

            if not os.path.exists(self._model_path):
                raise AppException(
                    message="ArcFace recognition model weights are not installed on the server.",
                    code="ARCFACE_MODEL_MISSING",
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                )

            sess = ort.InferenceSession(self._model_path, providers=["CPUExecutionProvider"])
            self._input_name = sess.get_inputs()[0].name
            self._output_name = sess.get_outputs()[0].name
            self._session = sess
            return self._session, self._input_name, self._output_name

    def check_ready(self) -> bool:
        """Verifies the ArcFace ONNX model file exists and loads on CPUExecutionProvider."""
        if not os.path.isfile(self._model_path):
            return False
        try:
            self._ensure_session()
            return True
        except Exception:
            return False

    def embed_aligned_face(self, aligned_bgr_112: np.ndarray) -> np.ndarray:
        if aligned_bgr_112.shape != (112, 112, 3):
            raise ValueError("Aligned face crop must have shape (112, 112, 3).")

        session, input_name, output_name = self._ensure_session()
        rgb = cv2.cvtColor(aligned_bgr_112, cv2.COLOR_BGR2RGB).astype(np.float32)
        normalized = (rgb - 127.5) / 127.5
        blob = np.transpose(normalized, (2, 0, 1))[np.newaxis, ...]  # (1, 3, 112, 112)

        raw_out = session.run([output_name], {input_name: blob})[0]
        embedding = np.asarray(raw_out[0], dtype=np.float32).reshape(-1)
        if embedding.shape != (512,) or not np.all(np.isfinite(embedding)):
            raise AppException(
                message="ArcFace model produced an invalid embedding vector.",
                code="ARCFACE_INFERENCE_FAILED",
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        norm = float(np.linalg.norm(embedding))
        if norm <= 1e-8:
            raise BiometricValidationError(
                "Could not extract a stable facial representation. Please retake the photo in clear lighting.",
                code="INVALID_EMBEDDING_NORM",
            )
        return (embedding / norm).astype(np.float32)


def _resolve_backend_path(rel_or_abs: str) -> str:
    if os.path.isabs(rel_or_abs):
        return rel_or_abs
    return os.path.join(BASE_DIR, rel_or_abs)


class BiometricPipeline:
    """Coordinates OpenCV validation/alignment and ArcFace embedding generation."""

    def __init__(self, detector: FaceDetector | None = None, embedder: ArcFaceEmbedder | None = None) -> None:
        yunet_path = os.path.join(_resolve_backend_path(settings.BIOMETRIC_MODEL_DIR), "face_detection_yunet_2023mar.onnx")
        arcface_path = _resolve_backend_path(settings.ARCFACE_MODEL_PATH)
        self._detector: FaceDetector = detector or OpenCVYuNetDetector(yunet_path)
        self._embedder = embedder or ArcFaceEmbedder(arcface_path, settings.ARCFACE_MODEL_NAME)

    @staticmethod
    def decode_and_validate_image(image_bytes: bytes) -> np.ndarray:
        if not image_bytes:
            raise BiometricValidationError("Uploaded image file is empty.", code="EMPTY_IMAGE")
        if len(image_bytes) > settings.BIOMETRIC_MAX_IMAGE_BYTES:
            raise BiometricValidationError(
                f"Image exceeds maximum allowed size of {settings.BIOMETRIC_MAX_IMAGE_BYTES // (1024 * 1024)} MB.",
                code="IMAGE_TOO_LARGE",
            )

        arr = np.frombuffer(image_bytes, dtype=np.uint8)
        bgr = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if bgr is None or bgr.size == 0:
            raise BiometricValidationError(
                "Unsupported or corrupted image file. Please capture or upload a valid JPEG or PNG photograph.",
                code="INVALID_IMAGE_FORMAT",
            )

        height, width = bgr.shape[:2]
        if width < 160 or height < 160:
            raise BiometricValidationError(
                "Image resolution is too low. Please capture a clearer photograph (at least 160x160 pixels).",
                code="IMAGE_RESOLUTION_TOO_LOW",
            )
        return bgr

    @staticmethod
    def validate_and_align_face(bgr: np.ndarray, faces: list[DetectedFace]) -> Tuple[np.ndarray, float]:
        if len(faces) == 0:
            raise BiometricValidationError(
                "No clear face was detected. Center your face inside the frame with good front lighting and try again.",
                code="NO_FACE_DETECTED",
            )
        if len(faces) > 1:
            raise BiometricValidationError(
                "Multiple faces detected in the frame. Ensure only you are visible in the photo and try again.",
                code="MULTIPLE_FACES_DETECTED",
            )

        face = faces[0]
        x, y, w, h = face.bbox
        if w < 64 or h < 64:
            raise BiometricValidationError(
                "Detected face is too far from the camera. Move closer so your face fills the guide oval.",
                code="FACE_TOO_SMALL",
            )

        img_h, img_w = bgr.shape[:2]
        x1 = max(0, x)
        y1 = max(0, y)
        x2 = min(img_w, x + w)
        y2 = min(img_h, y + h)
        crop = bgr[y1:y2, x1:x2]
        if crop.size == 0:
            raise BiometricValidationError(
                "Face is partially outside the frame. Center your face completely inside the frame.",
                code="FACE_OUT_OF_BOUNDS",
            )

        crop_h, crop_w = crop.shape[:2]
        gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        mean_luma = float(np.mean(gray))
        if mean_luma < 30.0:
            raise BiometricValidationError(
                "Image is too dark for reliable biometric capture. Please move to a better lit area.",
                code="IMAGE_TOO_DARK",
            )
        if mean_luma > 240.0:
            raise BiometricValidationError(
                "Image is overexposed. Avoid harsh backlighting or direct glare and try again.",
                code="IMAGE_OVEREXPOSED",
            )

        # Normalize oversized face crops (>224px short side) to a canonical 224px scale
        # before Laplacian variance so crisp high-res close-ups aren't falsely rejected
        # while genuinely blurry portraits still fail the 18.0 threshold.
        sharpness_target_dim = 224
        min_crop_side = min(crop_h, crop_w)
        gray_for_sharpness = gray
        resized_gray: np.ndarray | None = None
        try:
            if min_crop_side > sharpness_target_dim:
                sharp_scale = sharpness_target_dim / float(min_crop_side)
                sharp_w = max(1, int(round(crop_w * sharp_scale)))
                sharp_h = max(1, int(round(crop_h * sharp_scale)))
                resized_gray = cv2.resize(gray, (sharp_w, sharp_h), interpolation=cv2.INTER_AREA)
                gray_for_sharpness = resized_gray
            sharpness = float(cv2.Laplacian(gray_for_sharpness, cv2.CV_64F).var())
        finally:
            if resized_gray is not None:
                if resized_gray.flags.writeable:
                    resized_gray.fill(0)
                del resized_gray

        if sharpness < 18.0:
            raise BiometricValidationError(
                "Captured face appears blurry. Hold steady for a moment and retake the photo.",
                code="IMAGE_TOO_BLURRY",
            )

        # OpenCV 5-point similarity transform alignment into canonical 112x112 ArcFace input
        transform, _ = cv2.estimateAffinePartial2D(
            face.landmarks_5pt,
            ARCFACE_DST_POINTS,
            method=cv2.LMEDS,
        )
        if transform is None:
            raise BiometricValidationError(
                "Unable to align facial landmarks. Look straight toward the camera and try again.",
                code="FACE_ALIGNMENT_FAILED",
            )

        aligned = cv2.warpAffine(bgr, transform, (112, 112), flags=cv2.INTER_LINEAR, borderValue=0.0)

        sharpness_score = min(1.0, sharpness / 150.0)
        lighting_score = 1.0 - min(1.0, abs(mean_luma - 135.0) / 115.0)
        quality_score = round(
            0.5 * min(1.0, face.confidence) + 0.3 * sharpness_score + 0.2 * lighting_score,
            4,
        )
        return aligned, quality_score

    def get_engine_status(self) -> BiometricEngineStatus:
        """Read-only probe checking whether YuNet and ArcFace ONNX models are available and ready."""
        yunet_ready = (
            self._detector.check_ready()
            if isinstance(self._detector, OpenCVYuNetDetector)
            else True
        )
        arcface_ready = self._embedder.check_ready()
        ready = yunet_ready and arcface_ready

        if ready:
            msg = "OpenCV YuNet detector and ArcFace ONNX embedder are loaded and ready (Phase 1)."
        elif not yunet_ready and not arcface_ready:
            msg = "Biometric engine offline: YuNet detector and ArcFace ONNX weights are unavailable."
        elif not yunet_ready:
            msg = "Biometric engine offline: OpenCV YuNet detector weights are unavailable."
        else:
            msg = "Biometric engine offline: ArcFace ONNX model weights are unavailable."

        return BiometricEngineStatus(
            biometric_engine_ready=ready,
            yunet_detector_ready=yunet_ready,
            arcface_embedder_ready=arcface_ready,
            execution_provider="CPUExecutionProvider",
            status_message=msg,
        )

    def extract_embedding(self, image_bytes: bytes) -> BiometricExtractionResult:
        bgr = self.decode_and_validate_image(image_bytes)
        faces = self._detector.detect(bgr)
        aligned_112, quality_score = self.validate_and_align_face(bgr, faces)
        embedding = self._embedder.embed_aligned_face(aligned_112)
        return BiometricExtractionResult(
            embedding=embedding,
            quality_score=quality_score,
            model_name=settings.ARCFACE_MODEL_NAME,
        )


biometric_pipeline = BiometricPipeline()
