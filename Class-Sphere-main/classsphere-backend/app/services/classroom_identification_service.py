"""
Classroom Student Identification Service (Phase 3B).

Provides session-scoped, human-review 1:N student face identification from classroom group photos:
1. Gated behind default-disabled BIOMETRIC_IDENTIFICATION_ENABLED feature flag.
2. Enforces FACULTY-only ownership on an IN_PROGRESS, non-finalized class session before pinning
   session RLS context (app.current_class_session_id).
3. Uses server-controlled YOLO thresholds -> aspect-preserving ROI resize -> YuNet landmarks ->
   lossless full-image ArcFace 112x112 alignment -> unit-normalized 512-D embeddings.
4. Decrypts only REGISTERED + CONSENTED templates for ACTIVE enrolled students in the session's
   server-resolved section inside the single existing authenticated DB transaction.
5. Runs duplicate-safe rectangular Kuhn-Munkres (Hungarian) 1:1 assignment with deterministic
   tie handling, row-margin checks, and column-competition winner/loser checks.
6. Enforces BIOMETRIC_THRESHOLDS_CALIBRATED guard so MATCHED results are NEVER emitted while
   thresholds are provisional/unvalidated.
7. Performs best-effort zeroing of explicitly managed writable NumPy buffers in finally blocks
   (without claiming guaranteed physical erasure of Python bytes or allocator pages).
8. Never creates, modifies, or deletes attendance records.
"""
from __future__ import annotations

import math
import os
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple
from uuid import UUID

import cv2
import numpy as np
from cryptography.exceptions import InvalidTag
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import BASE_DIR, settings
from app.core.database import set_class_session_context, validate_uuid_input
from app.core.dependencies import AuthenticatedUser
from app.core.exceptions import (
    AppException,
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
)
from app.core.logging import logger
from app.schemas.face_detection import BoundingBox, NormalizedBoundingBox
from app.schemas.face_identification import (
    AlignmentStatus,
    CalibrationStatus,
    ClassroomFaceIdentificationResponse,
    IdentificationCandidate,
    IdentificationOutcome,
    IdentificationStatusResponse,
    IdentificationSummary,
    IdentificationThresholds,
    IdentifiedClassroomFace,
    MatchedStudentResult,
)
from app.services.biometric_crypto import decrypt_embedding
from app.services.biometric_pipeline import (
    ARCFACE_DST_POINTS,
    ArcFaceEmbedder,
    DetectedFace,
    OpenCVYuNetDetector,
    biometric_pipeline,
)
from app.services.yolo_face_detector import YoloFaceDetector, yolo_face_detector


_MAX_COST_INF = 1e12
_FORBIDDEN_EDGE_SCORE = -1e6
_ALIGN_PAD_RATIO = 0.35
_MIN_ROI_DIM = 160
_MIN_LANDMARK_IOU = 0.30
_MIN_INTER_OCULAR_PX = 5.0
_DETECTION_TIE_EPS = 1e-12


@dataclass(frozen=True)
class AuthorizedGalleryStudent:
    student_id: UUID
    full_name: str
    roll_number: str
    enrollment_number: str


@dataclass(frozen=True)
class FaceAlignmentResult:
    alignment_status: AlignmentStatus
    face_quality_score: Optional[float]
    embedding: Optional[np.ndarray]


@dataclass(frozen=True)
class FaceMatchClassification:
    outcome: IdentificationOutcome
    reason_code: str
    matched_student: Optional[MatchedStudentResult]
    candidates: List[IdentificationCandidate]


def _zero_array(arr: Optional[np.ndarray]) -> None:
    """Best-effort in-place zeroing for explicitly managed writable NumPy arrays."""
    if arr is not None and isinstance(arr, np.ndarray) and arr.flags.writeable:
        arr.fill(0)


def compute_roi_resize_dimensions(
    roi_w: int,
    roi_h: int,
    min_dim: int = _MIN_ROI_DIM,
    max_dim: int = settings.BIOMETRIC_MAX_ROI_DIM,
) -> Tuple[int, int, float]:
    """
    Compute aspect-preserving resize dimensions for a padded face ROI.

    Upscales small crops so min(w, h) >= min_dim whenever possible without
    letting max(w, h) exceed max_dim (which caps extreme aspect ratios cleanly).
    """
    if roi_w <= 0 or roi_h <= 0:
        raise ValueError("ROI dimensions must be positive integers.")
    if min_dim <= 0 or max_dim <= 0:
        raise ValueError("min_dim and max_dim must be positive.")

    short_side = min(roi_w, roi_h)
    long_side = max(roi_w, roi_h)

    scale = 1.0
    if short_side < min_dim:
        scale = min_dim / float(short_side)
    if long_side * scale > max_dim:
        scale = max_dim / float(long_side)

    if abs(scale - 1.0) < 1e-6:
        return roi_w, roi_h, 1.0

    new_w = max(1, min(max_dim, int(round(roi_w * scale))))
    new_h = max(1, min(max_dim, int(round(roi_h * scale))))
    effective_scale = min(new_w / float(roi_w), new_h / float(roi_h))
    return new_w, new_h, effective_scale


def solve_rectangular_hungarian(
    score_matrix: np.ndarray,
    uncertain_threshold: float,
) -> Dict[int, int]:
    """
    Exact rectangular 1:1 maximum-weight bipartite assignment using Kuhn-Munkres.

    Each row i (aligned face, ordered deterministically) may be matched to at most
    one column j < G (gallery student, ordered deterministically) with weight
    S[i, j] when S[i, j] >= uncertain_threshold, OR left unassigned via dummy
    column G + i with weight 0.0. Below-threshold pairs receive a large negative
    weight (-1e6) so dummy assignment is strictly optimal.

    Deterministic tie handling adds a tiny descending index epsilon (_DETECTION_TIE_EPS)
    strictly inside the internal cost matrix without altering returned/compared
    raw scores.
    """
    if score_matrix.ndim != 2:
        raise ValueError("score_matrix must be 2-dimensional.")
    num_faces, num_gallery = score_matrix.shape
    if num_faces == 0 or num_gallery == 0:
        return {}

    total_cols = num_gallery + num_faces
    # Minimize cost == maximize score.
    cost = np.full((num_faces, total_cols), _MAX_COST_INF, dtype=np.float64)

    for i in range(num_faces):
        tie_row = i * _DETECTION_TIE_EPS
        for j in range(num_gallery):
            raw_score = float(score_matrix[i, j])
            if raw_score >= uncertain_threshold:
                tie_col = j * (_DETECTION_TIE_EPS * 1e-3)
                cost[i, j] = -raw_score + tie_row + tie_col
            else:
                cost[i, j] = -_FORBIDDEN_EDGE_SCORE + tie_row
        # Every face always has its own dummy unassigned column at zero reward (worse
        # than any valid edge >= uncertain_threshold, better than forbidden edges).
        # Keeping dummy cost at 0.0 (without tie_row) ensures earlier rows strictly win ties.
        cost[i, num_gallery + i] = 0.0

    # Classic 1-indexed O(F^2 * (F + G)) Hungarian potential algorithm.
    u = [0.0] * (num_faces + 1)
    v = [0.0] * (total_cols + 1)
    p = [0] * (total_cols + 1)
    way = [0] * (total_cols + 1)

    for i in range(1, num_faces + 1):
        p[0] = i
        j0 = 0
        minv = [_MAX_COST_INF] * (total_cols + 1)
        used = [False] * (total_cols + 1)
        row_offset = i - 1

        while True:
            used[j0] = True
            i0 = p[j0]
            delta = _MAX_COST_INF
            j1 = 0
            cost_row = cost[i0 - 1]
            u_i0 = u[i0]

            for j in range(1, total_cols + 1):
                if not used[j]:
                    cur = float(cost_row[j - 1]) - u_i0 - v[j]
                    if cur < minv[j]:
                        minv[j] = cur
                        way[j] = j0
                    if minv[j] < delta:
                        delta = minv[j]
                        j1 = j

            for j in range(total_cols + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta

            j0 = j1
            if p[j0] == 0:
                break

        while True:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
            if j0 == 0:
                break

        # Guard for unused variable linters / clarity of iteration.
        _ = row_offset

    assignment: Dict[int, int] = {}
    for j in range(1, num_gallery + 1):
        face_idx_1b = p[j]
        if face_idx_1b > 0:
            face_idx = face_idx_1b - 1
            if float(score_matrix[face_idx, j - 1]) >= uncertain_threshold:
                assignment[face_idx] = j - 1

    _zero_array(cost)
    del cost
    return assignment


def classify_assigned_faces(
    score_matrix: np.ndarray,
    gallery_students: Sequence[AuthorizedGalleryStudent],
    *,
    match_threshold: float,
    uncertain_threshold: float,
    ambiguity_margin: float,
    column_competition_margin: float,
    thresholds_calibrated: bool,
) -> Dict[int, FaceMatchClassification]:
    """
    Apply rectangular Hungarian matching plus row/column ambiguity rules and
    provisional calibration gating to all aligned faces.
    """
    num_faces, num_gallery = score_matrix.shape
    results: Dict[int, FaceMatchClassification] = {}
    if num_faces == 0:
        return results

    if num_gallery == 0:
        for i in range(num_faces):
            results[i] = FaceMatchClassification(
                outcome="UNKNOWN",
                reason_code="EMPTY_GALLERY",
                matched_student=None,
                candidates=[],
            )
        return results

    assignment = solve_rectangular_hungarian(score_matrix, uncertain_threshold)

    # Precompute column second-best scores cleanly so competition is symmetric.
    col_sorted_scores: Dict[int, List[Tuple[float, int]]] = {}
    for j in range(num_gallery):
        col_scores = sorted(
            ((float(score_matrix[r, j]), -r) for r in range(num_faces)),
            reverse=True,
        )
        col_sorted_scores[j] = [(sc, -neg_r) for sc, neg_r in col_scores]

    for i in range(num_faces):
        row_scores = [
            (float(score_matrix[i, j]), j)
            for j in range(num_gallery)
        ]
        # Highest similarity first, then deterministic student index.
        row_scores.sort(key=lambda item: (-item[0], item[1]))

        candidates = [
            IdentificationCandidate(
                student_id=gallery_students[j].student_id,
                full_name=gallery_students[j].full_name,
                roll_number=gallery_students[j].roll_number,
                similarity_score=round(sc, 4),
            )
            for sc, j in row_scores[:3]
            if sc >= uncertain_threshold
        ]

        best_raw_score, best_j = row_scores[0]
        if best_raw_score < uncertain_threshold:
            results[i] = FaceMatchClassification(
                outcome="UNKNOWN",
                reason_code="BELOW_UNCERTAIN_THRESHOLD",
                matched_student=None,
                candidates=[],
            )
            continue

        assigned_j = assignment.get(i)
        if assigned_j is None or assigned_j != best_j:
            results[i] = FaceMatchClassification(
                outcome="UNCERTAIN",
                reason_code="BIPARTITE_COMPETITION",
                matched_student=None,
                candidates=candidates,
            )
            continue

        assigned_score = float(score_matrix[i, assigned_j])
        margin_row: Optional[float] = None
        if num_gallery >= 2:
            second_score = row_scores[1][0]
            margin_row = assigned_score - second_score
            if margin_row < ambiguity_margin:
                results[i] = FaceMatchClassification(
                    outcome="UNCERTAIN",
                    reason_code="AMBIGUOUS_MARGIN",
                    matched_student=None,
                    candidates=candidates,
                )
                continue

        # Column competition check: if another aligned face scored close enough on
        # this exact student above uncertain_threshold, force winner to UNCERTAIN too.
        competitors = [
            sc for sc, r_idx in col_sorted_scores[assigned_j] if r_idx != i
        ]
        if competitors:
            s2_col = competitors[0]
            if s2_col >= uncertain_threshold and (assigned_score - s2_col) < column_competition_margin:
                results[i] = FaceMatchClassification(
                    outcome="UNCERTAIN",
                    reason_code="COLUMN_COMPETITION_AMBIGUOUS",
                    matched_student=None,
                    candidates=candidates,
                )
                continue

        if assigned_score < match_threshold:
            results[i] = FaceMatchClassification(
                outcome="UNCERTAIN",
                reason_code="BELOW_MATCH_THRESHOLD",
                matched_student=None,
                candidates=candidates,
            )
            continue

        # Non-negotiable safeguard: NEVER emit MATCHED while thresholds are provisional.
        if not thresholds_calibrated:
            results[i] = FaceMatchClassification(
                outcome="UNCERTAIN",
                reason_code="PROVISIONAL_CALIBRATION_ONLY",
                matched_student=None,
                candidates=candidates,
            )
            continue

        matched_st = gallery_students[assigned_j]
        results[i] = FaceMatchClassification(
            outcome="MATCHED",
            reason_code="MATCH_CONFIRMED",
            matched_student=MatchedStudentResult(
                student_id=matched_st.student_id,
                full_name=matched_st.full_name,
                roll_number=matched_st.roll_number,
                enrollment_number=matched_st.enrollment_number,
                similarity_score=round(assigned_score, 4),
                margin_to_second=round(margin_row, 4) if margin_row is not None else None,
            ),
            candidates=candidates,
        )

    return results


def _compute_bbox_iou(
    box_a: Tuple[float, float, float, float],
    box_b: Tuple[float, float, float, float],
) -> float:
    ax, ay, aw, ah = box_a
    bx, by, bw, bh = box_b
    ax2, ay2 = ax + aw, ay + ah
    bx2, by2 = bx + bw, by + bh

    ix1 = max(ax, bx)
    iy1 = max(ay, by)
    ix2 = min(ax2, bx2)
    iy2 = min(ay2, by2)
    if ix2 <= ix1 or iy2 <= iy1:
        return 0.0

    inter = (ix2 - ix1) * (iy2 - iy1)
    area_a = max(0.0, aw) * max(0.0, ah)
    area_b = max(0.0, bw) * max(0.0, bh)
    union = area_a + area_b - inter
    if union <= 0.0:
        return 0.0
    return float(inter / union)


class ClassroomIdentificationService:
    """Orchestrates classroom YOLO detection, YuNet alignment, ArcFace embedding, and 1:N matching."""

    def __init__(self) -> None:
        self._classroom_yunet: Optional[OpenCVYuNetDetector] = None
        self._embedder: Optional[ArcFaceEmbedder] = None

    def _resolve_model_path(self, configured_path: str) -> str:
        if os.path.isabs(configured_path):
            return configured_path
        return os.path.join(BASE_DIR, configured_path)

    def _ensure_recognition_models(self) -> Tuple[OpenCVYuNetDetector, ArcFaceEmbedder]:
        if self._classroom_yunet is None:
            yunet_path = self._resolve_model_path(
                os.path.join(settings.BIOMETRIC_MODEL_DIR, "face_detection_yunet_2023mar.onnx")
            )
            self._classroom_yunet = OpenCVYuNetDetector(
                model_path=yunet_path,
                score_threshold=settings.BIOMETRIC_YUNET_CLASSROOM_SCORE_THRESHOLD,
            )

        if self._embedder is None:
            arcface_path = self._resolve_model_path(settings.ARCFACE_MODEL_PATH)
            self._embedder = ArcFaceEmbedder(
                model_path=arcface_path,
                model_name=settings.ARCFACE_MODEL_NAME,
            )

        return self._classroom_yunet, self._embedder

    def get_identification_status(self) -> IdentificationStatusResponse:
        thresholds_calibrated = settings.BIOMETRIC_THRESHOLDS_CALIBRATED
        calibration_status: CalibrationStatus = (
            "CALIBRATED" if thresholds_calibrated else "PROVISIONAL_UNVALIDATED"
        )

        yolo_ready = False
        try:
            yolo_face_detector._ensure_session()
            yolo_ready = True
        except Exception:
            yolo_ready = False

        biometric_status = biometric_pipeline.get_engine_status()

        if not settings.BIOMETRIC_IDENTIFICATION_ENABLED:
            status_message = (
                "Phase 3B student identification is disabled by configuration flag "
                "(BIOMETRIC_IDENTIFICATION_ENABLED=false). Phase 2 face detection remains available."
            )
        elif not thresholds_calibrated:
            status_message = (
                "Phase 3B identification is enabled in provisional calibration mode "
                "(PROVISIONAL_UNVALIDATED). Thresholds have not been calibrated on classroom data; "
                "all detected faces stay UNCERTAIN or UNKNOWN for manual faculty review."
            )
        else:
            status_message = (
                "Phase 3B identification is enabled with calibrated thresholds. "
                "Manual faculty review remains required and attendance records are never auto-mutated."
            )

        return IdentificationStatusResponse(
            identification_enabled=settings.BIOMETRIC_IDENTIFICATION_ENABLED,
            thresholds_calibrated=thresholds_calibrated,
            calibration_status=calibration_status,
            yolo_detector_ready=yolo_ready,
            yunet_detector_ready=biometric_status.yunet_detector_ready,
            arcface_embedder_ready=biometric_status.arcface_embedder_ready,
            execution_provider=biometric_status.execution_provider,
            status_message=status_message,
        )

    def _align_and_embed_yolo_face(
        self,
        bgr_image: np.ndarray,
        bbox: Tuple[int, int, int, int],
        yunet: OpenCVYuNetDetector,
        embedder: ArcFaceEmbedder,
    ) -> FaceAlignmentResult:
        img_h, img_w = bgr_image.shape[:2]
        x, y, w, h = bbox

        x1 = max(0, int(x))
        y1 = max(0, int(y))
        x2 = min(img_w, int(x + w))
        y2 = min(img_h, int(y + h))
        clamped_w = x2 - x1
        clamped_h = y2 - y1

        if clamped_w <= 0 or clamped_h <= 0:
            return FaceAlignmentResult("INVALID_FACE_GEOMETRY", None, None)

        if min(clamped_w, clamped_h) < settings.BIOMETRIC_MIN_FACE_PX:
            return FaceAlignmentResult("FACE_TOO_SMALL", None, None)

        pad_x = int(math.ceil(clamped_w * _ALIGN_PAD_RATIO))
        pad_y = int(math.ceil(clamped_h * _ALIGN_PAD_RATIO))
        rx1 = max(0, x1 - pad_x)
        ry1 = max(0, y1 - pad_y)
        rx2 = min(img_w, x2 + pad_x)
        ry2 = min(img_h, y2 + pad_y)

        roi_w = rx2 - rx1
        roi_h = ry2 - ry1
        if roi_w <= 0 or roi_h <= 0:
            return FaceAlignmentResult("INVALID_FACE_GEOMETRY", None, None)

        roi = bgr_image[ry1:ry2, rx1:rx2]
        resized_w, resized_h, _ = compute_roi_resize_dimensions(
            roi_w=roi_w,
            roi_h=roi_h,
            min_dim=_MIN_ROI_DIM,
            max_dim=settings.BIOMETRIC_MAX_ROI_DIM,
        )

        roi_for_yunet: Optional[np.ndarray] = None
        aligned_face: Optional[np.ndarray] = None
        gray_aligned: Optional[np.ndarray] = None
        try:
            if resized_w != roi_w or resized_h != roi_h:
                interp = cv2.INTER_CUBIC if (resized_w > roi_w or resized_h > roi_h) else cv2.INTER_AREA
                roi_for_yunet = cv2.resize(roi, (resized_w, resized_h), interpolation=interp)
            else:
                roi_for_yunet = roi.copy()

            scale_x = resized_w / float(roi_w)
            scale_y = resized_h / float(roi_h)

            detected_faces: List[DetectedFace] = yunet.detect(roi_for_yunet)
            if not detected_faces:
                return FaceAlignmentResult("LANDMARKS_UNAVAILABLE", None, None)

            yolo_box_f = (float(x1), float(y1), float(clamped_w), float(clamped_h))
            best_target: Optional[DetectedFace] = None
            best_key = (-1.0, -1.0)
            best_orig_landmarks: Optional[np.ndarray] = None

            for candidate in detected_faces:
                cx, cy, cw, ch = candidate.bbox
                orig_box = (
                    rx1 + (cx / scale_x),
                    ry1 + (cy / scale_y),
                    cw / scale_x,
                    ch / scale_y,
                )
                iou = _compute_bbox_iou(orig_box, yolo_box_f)
                if iou < _MIN_LANDMARK_IOU:
                    continue

                cand_key = (iou, float(candidate.confidence))
                if cand_key > best_key:
                    lm = np.asarray(candidate.landmarks_5pt, dtype=np.float32).copy()
                    lm[:, 0] = rx1 + (lm[:, 0] / scale_x)
                    lm[:, 1] = ry1 + (lm[:, 1] / scale_y)
                    best_key = cand_key
                    best_target = candidate
                    best_orig_landmarks = lm

            if best_target is None or best_orig_landmarks is None:
                return FaceAlignmentResult("LANDMARKS_UNAVAILABLE", None, None)

            if not np.all(np.isfinite(best_orig_landmarks)):
                return FaceAlignmentResult("INVALID_FACE_GEOMETRY", None, None)

            eye_dist = float(np.linalg.norm(best_orig_landmarks[0] - best_orig_landmarks[1]))
            if eye_dist < _MIN_INTER_OCULAR_PX:
                return FaceAlignmentResult("INVALID_FACE_GEOMETRY", None, None)

            in_roi = (
                np.all(best_orig_landmarks[:, 0] >= max(0.0, float(rx1) - 2.0))
                and np.all(best_orig_landmarks[:, 0] <= min(float(img_w), float(rx2) + 2.0))
                and np.all(best_orig_landmarks[:, 1] >= max(0.0, float(ry1) - 2.0))
                and np.all(best_orig_landmarks[:, 1] <= min(float(img_h), float(ry2) + 2.0))
            )
            if not in_roi:
                return FaceAlignmentResult("INVALID_FACE_GEOMETRY", None, None)

            # Lossless full-image warp directly from unresized bgr_image to ArcFace (112, 112).
            affine_m, _ = cv2.estimateAffinePartial2D(
                best_orig_landmarks,
                ARCFACE_DST_POINTS,
                method=cv2.LMEDS,
            )
            if affine_m is None or not np.all(np.isfinite(affine_m)):
                return FaceAlignmentResult("ALIGNMENT_FAILED", None, None)

            aligned_face = cv2.warpAffine(
                bgr_image,
                affine_m,
                (112, 112),
                flags=cv2.INTER_LINEAR,
                borderMode=cv2.BORDER_CONSTANT,
                borderValue=(0, 0, 0),
            )
            gray_aligned = cv2.cvtColor(aligned_face, cv2.COLOR_BGR2GRAY)
            sharpness = float(cv2.Laplacian(gray_aligned, cv2.CV_64F).var())

            if sharpness < settings.BIOMETRIC_CLASSROOM_MIN_SHARPNESS:
                return FaceAlignmentResult("IMAGE_TOO_BLURRY", round(sharpness, 2), None)

            emb = embedder.embed_aligned_face(aligned_face)
            emb_arr = np.asarray(emb, dtype=np.float32).reshape(-1).copy()
            norm = float(np.linalg.norm(emb_arr))
            if emb_arr.shape != (512,) or not np.all(np.isfinite(emb_arr)) or norm <= 1e-6:
                _zero_array(emb_arr)
                return FaceAlignmentResult("ALIGNMENT_FAILED", round(sharpness, 2), None)
            emb_arr /= norm
            return FaceAlignmentResult("ALIGNED", round(sharpness, 2), emb_arr)
        finally:
            _zero_array(roi_for_yunet)
            _zero_array(aligned_face)
            _zero_array(gray_aligned)
            del roi_for_yunet, aligned_face, gray_aligned

    def _run_vision_and_matching(
        self,
        *,
        image_bytes: bytes,
        content_type: Optional[str],
        gallery_students: Sequence[AuthorizedGalleryStudent],
        gallery_vectors: List[np.ndarray],
        conf_threshold: float,
        iou_threshold: float,
    ) -> Tuple[int, int, List[IdentifiedClassroomFace], int, str]:
        """
        CPU-bound vision + similarity + matching stage executed in threadpool.
        Cleans up explicitly managed probe, gallery, and score NumPy buffers on exit.
        """
        bgr_image: Optional[np.ndarray] = None
        letterbox_tensor: Optional[np.ndarray] = None
        probe_matrix: Optional[np.ndarray] = None
        gallery_matrix: Optional[np.ndarray] = None
        score_matrix: Optional[np.ndarray] = None
        probe_vectors: List[np.ndarray] = []

        try:
            ort_session, input_name, output_name = yolo_face_detector._ensure_session()
            yunet, embedder = self._ensure_recognition_models()
            exec_provider = str(ort_session.get_providers()[0]) if ort_session.get_providers() else "CPUExecutionProvider"

            bgr_image = YoloFaceDetector.decode_and_validate_image(image_bytes, content_type=content_type)
            orig_h, orig_w = bgr_image.shape[:2]

            letterbox_tensor, meta = YoloFaceDetector.preprocess_letterbox(
                bgr_image, input_size=settings.YOLO_FACE_INPUT_SIZE
            )
            raw_outputs = ort_session.run([output_name], {input_name: letterbox_tensor})
            raw_boxes = YoloFaceDetector.postprocess_detections(
                raw_output=raw_outputs[0],
                meta=meta,
                orig_width=orig_w,
                orig_height=orig_h,
                conf_threshold=conf_threshold,
                iou_threshold=iou_threshold,
            )

            # Deterministic ordering independent of non-deterministic float edge-ties.
            raw_boxes.sort(key=lambda b: (-b[4], b[0], b[1], b[2], b[3]))

            aligned_indices: List[int] = []
            alignment_results: List[FaceAlignmentResult] = []
            for idx, (x, y, w, h, _conf) in enumerate(raw_boxes):
                res = self._align_and_embed_yolo_face(
                    bgr_image=bgr_image,
                    bbox=(x, y, w, h),
                    yunet=yunet,
                    embedder=embedder,
                )
                alignment_results.append(res)
                if res.alignment_status == "ALIGNED" and res.embedding is not None:
                    aligned_indices.append(idx)
                    probe_vectors.append(res.embedding)

            classification_by_aligned_pos: Dict[int, FaceMatchClassification] = {}
            if probe_vectors:
                probe_matrix = np.stack(probe_vectors, axis=0).astype(np.float32, copy=False)
                if gallery_vectors:
                    gallery_matrix = np.stack(gallery_vectors, axis=0).astype(np.float32, copy=False)
                    score_matrix = np.clip(
                        np.matmul(probe_matrix.astype(np.float64), gallery_matrix.astype(np.float64).T),
                        -1.0,
                        1.0,
                    )
                else:
                    score_matrix = np.empty((len(probe_vectors), 0), dtype=np.float64)

                classification_by_aligned_pos = classify_assigned_faces(
                    score_matrix,
                    gallery_students,
                    match_threshold=settings.BIOMETRIC_MATCH_THRESHOLD,
                    uncertain_threshold=settings.BIOMETRIC_UNCERTAIN_THRESHOLD,
                    ambiguity_margin=settings.BIOMETRIC_AMBIGUITY_MARGIN,
                    column_competition_margin=settings.BIOMETRIC_COLUMN_COMPETITION_MARGIN,
                    thresholds_calibrated=settings.BIOMETRIC_THRESHOLDS_CALIBRATED,
                )

            aligned_pos_by_det_idx = {det_idx: pos for pos, det_idx in enumerate(aligned_indices)}
            detections: List[IdentifiedClassroomFace] = []
            for idx, (x, y, w, h, conf) in enumerate(raw_boxes):
                align_res = alignment_results[idx]
                if idx in aligned_pos_by_det_idx:
                    cls_res = classification_by_aligned_pos[aligned_pos_by_det_idx[idx]]
                    outcome = cls_res.outcome
                    reason_code = cls_res.reason_code
                    matched_student = cls_res.matched_student
                    candidates = cls_res.candidates
                else:
                    outcome = "UNKNOWN"
                    reason_code = align_res.alignment_status
                    matched_student = None
                    candidates = []

                detections.append(
                    IdentifiedClassroomFace(
                        detection_id=f"face-{idx + 1}",
                        bbox=BoundingBox(x=x, y=y, width=w, height=h),
                        normalized_bbox=NormalizedBoundingBox(
                            x=round(x / orig_w, 6),
                            y=round(y / orig_h, 6),
                            width=round(w / orig_w, 6),
                            height=round(h / orig_h, 6),
                        ),
                        detection_confidence=round(float(conf), 4),
                        alignment_status=align_res.alignment_status,
                        face_quality_score=align_res.face_quality_score,
                        outcome=outcome,
                        reason_code=reason_code,
                        matched_student=matched_student,
                        candidates=candidates,
                    )
                )

            return orig_w, orig_h, detections, len(aligned_indices), exec_provider
        finally:
            for vec in probe_vectors:
                _zero_array(vec)
            for buf in (probe_matrix, gallery_matrix, score_matrix, letterbox_tensor, bgr_image):
                _zero_array(buf)
            probe_vectors.clear()
            del probe_matrix, gallery_matrix, score_matrix, letterbox_tensor, bgr_image

    async def identify_session_faces(
        self,
        *,
        session: AsyncSession,
        current_user: AuthenticatedUser,
        session_id: str,
        image_bytes: bytes,
        content_type: Optional[str] = None,
        ip_address: Optional[str] = None,
    ) -> ClassroomFaceIdentificationResponse:
        started_perf = time.perf_counter()

        # Guard 1: Default-disabled Phase 3B flag must reject before DB gallery queries or model runs.
        if not settings.BIOMETRIC_IDENTIFICATION_ENABLED:
            raise AppException(
                message="Classroom student identification is currently disabled by configuration flag.",
                code="BIOMETRIC_IDENTIFICATION_DISABLED",
                status_code=503,
            )

        # Guard 2: Strictly FACULTY-only (matches Migration 0011 RLS & server ownership model).
        if current_user.role != "FACULTY":
            raise PermissionDeniedError(
                message="Classroom student identification is restricted to FACULTY accounts.",
                code="FACULTY_ROLE_REQUIRED",
            )

        try:
            class_session_uuid = validate_uuid_input(session_id, "class_session_id")
        except ValueError as exc:
            raise AppException(
                message=str(exc),
                code="INVALID_SESSION_ID",
                status_code=422,
            ) from exc

        # Reuse the existing request-scoped authenticated transaction (NO nested begin/commit).
        fac_res = await session.execute(
            text(
                """
                SELECT fp.id AS faculty_profile_id
                FROM faculty_profiles fp
                JOIN users u ON u.id = fp.user_id
                WHERE fp.user_id = :user_id
                  AND fp.department_id = :department_id
                  AND fp.is_active IS TRUE
                  AND u.is_active IS TRUE
                LIMIT 1
                """
            ),
            {
                "user_id": current_user.id,
                "department_id": current_user.department_id,
            },
        )
        fac_row = fac_res.mappings().first()
        if fac_row is None:
            raise PermissionDeniedError(
                message="Active faculty profile not found in authorized department.",
                code="FACULTY_PROFILE_REQUIRED",
            )
        faculty_profile_id = fac_row["faculty_profile_id"]

        sess_res = await session.execute(
            text(
                """
                SELECT
                    cs.id AS class_session_id,
                    cs.department_id,
                    cs.timetable_slot_id,
                    cs.actual_faculty_id,
                    cs.status AS session_status,
                    ts.section_id,
                    sec.name AS section_name,
                    sub.code AS subject_code,
                    sub.name AS subject_name,
                    COALESCE(att.is_finalized, FALSE) AS is_finalized
                FROM class_sessions cs
                LEFT JOIN timetable_slots ts
                  ON ts.id = cs.timetable_slot_id
                 AND ts.department_id = cs.department_id
                LEFT JOIN sections sec
                  ON sec.id = ts.section_id
                 AND sec.department_id = ts.department_id
                LEFT JOIN subjects sub
                  ON sub.id = ts.subject_id
                 AND sub.department_id = ts.department_id
                LEFT JOIN attendance_sessions att
                  ON att.class_session_id = cs.id
                 AND att.department_id = cs.department_id
                WHERE cs.id = :class_session_id
                  AND cs.department_id = :department_id
                LIMIT 1
                """
            ),
            {
                "class_session_id": class_session_uuid,
                "department_id": current_user.department_id,
            },
        )
        sess_row = sess_res.mappings().first()
        if sess_row is None:
            raise NotFoundError(
                message="Class session not found in authorized department.",
                code="CLASS_SESSION_NOT_FOUND",
            )

        # Do NOT call set_class_session_context if any authorization or lifecycle guard fails.
        if sess_row["actual_faculty_id"] != faculty_profile_id:
            raise PermissionDeniedError(
                message="You are not the assigned faculty for this class session.",
                code="SESSION_NOT_ASSIGNED_TO_FACULTY",
            )

        if sess_row["timetable_slot_id"] is None or sess_row["section_id"] is None:
            raise ConflictError(
                message="Class session has no linked timetable section.",
                code="SESSION_SECTION_UNAVAILABLE",
            )

        if bool(sess_row["is_finalized"]):
            raise ConflictError(
                message="Attendance is already finalized for this class session.",
                code="ATTENDANCE_ALREADY_FINALIZED",
            )

        if sess_row["session_status"] != "IN_PROGRESS":
            raise ConflictError(
                message="Student identification is permitted only while the class session is IN_PROGRESS.",
                code="SESSION_NOT_IN_PROGRESS",
            )

        # Authorization succeeded: bind session-scoped RLS parameter for student_face_registrations.
        await set_class_session_context(session, class_session_uuid)

        section_id = sess_row["section_id"]
        enrolled_res = await session.execute(
            text(
                """
                SELECT COUNT(*) AS total_enrolled
                FROM student_profiles sp
                JOIN users u ON u.id = sp.user_id
                WHERE sp.department_id = :department_id
                  AND sp.section_id = :section_id
                  AND sp.academic_status = 'ACTIVE'
                  AND u.is_active IS TRUE
                """
            ),
            {
                "department_id": current_user.department_id,
                "section_id": section_id,
            },
        )
        total_enrolled = int(enrolled_res.scalar_one() or 0)

        gallery_res = await session.execute(
            text(
                """
                SELECT
                    sp.id AS student_id,
                    u.full_name,
                    sp.roll_number,
                    sp.enrollment_number,
                    sfr.institution_id,
                    sfr.model_name,
                    sfr.embedding_ciphertext,
                    sfr.encryption_nonce
                FROM student_face_registrations sfr
                JOIN student_profiles sp
                  ON sp.id = sfr.student_id
                 AND sp.department_id = sfr.department_id
                JOIN users u
                  ON u.id = sp.user_id
                 AND u.institution_id = sfr.institution_id
                WHERE sfr.institution_id = :institution_id
                  AND sfr.department_id = :department_id
                  AND sp.section_id = :section_id
                  AND sp.academic_status = 'ACTIVE'
                  AND u.is_active IS TRUE
                  AND sfr.consent_granted IS TRUE
                  AND sfr.status = 'REGISTERED'
                  AND sfr.model_name = :model_name
                ORDER BY sp.id ASC
                """
            ),
            {
                "institution_id": current_user.institution_id,
                "department_id": current_user.department_id,
                "section_id": section_id,
                "model_name": settings.ARCFACE_MODEL_NAME,
            },
        )
        gallery_rows = gallery_res.mappings().all()

        gallery_students: List[AuthorizedGalleryStudent] = []
        gallery_vectors: List[np.ndarray] = []

        try:
            for row in gallery_rows:
                try:
                    raw_vec = decrypt_embedding(
                        bytes(row["embedding_ciphertext"]),
                        bytes(row["encryption_nonce"]),
                        institution_id=row["institution_id"],
                        student_id=row["student_id"],
                        model_name=row["model_name"],
                    )
                    vec = np.asarray(raw_vec, dtype=np.float32).reshape(-1).copy()
                    _zero_array(raw_vec)
                    norm = float(np.linalg.norm(vec))
                    if vec.shape != (512,) or not np.all(np.isfinite(vec)) or norm <= 1e-6:
                        _zero_array(vec)
                        logger.warning(
                            "Skipping invalid biometric vector shape/norm during session identification",
                            extra={"student_id": str(row["student_id"])},
                        )
                        continue
                    vec /= norm
                    gallery_students.append(
                        AuthorizedGalleryStudent(
                            student_id=row["student_id"],
                            full_name=row["full_name"],
                            roll_number=row["roll_number"],
                            enrollment_number=row["enrollment_number"],
                        )
                    )
                    gallery_vectors.append(vec)
                except (InvalidTag, ValueError) as exc:
                    logger.warning(
                        "Skipping undecryptable/tampered student biometric template during session identification",
                        extra={"student_id": str(row["student_id"]), "error": type(exc).__name__},
                    )
                    continue

            yolo_conf = float(settings.YOLO_FACE_CONF_THRESHOLD)
            yolo_iou = float(settings.YOLO_FACE_IOU_THRESHOLD)

            orig_w, orig_h, detections, aligned_count, exec_provider = await run_in_threadpool(
                self._run_vision_and_matching,
                image_bytes=image_bytes,
                content_type=content_type,
                gallery_students=gallery_students,
                gallery_vectors=gallery_vectors,
                conf_threshold=yolo_conf,
                iou_threshold=yolo_iou,
            )
        finally:
            # Best-effort zeroing of decrypted NumPy gallery templates held in RAM.
            for vec in gallery_vectors:
                _zero_array(vec)
            gallery_vectors.clear()

        matched_count = sum(1 for d in detections if d.outcome == "MATCHED")
        uncertain_count = sum(1 for d in detections if d.outcome == "UNCERTAIN")
        unknown_count = sum(1 for d in detections if d.outcome == "UNKNOWN")

        calibration_status: CalibrationStatus = (
            "CALIBRATED" if settings.BIOMETRIC_THRESHOLDS_CALIBRATED else "PROVISIONAL_UNVALIDATED"
        )
        attendance_modified = False
        auto_applied_count = 0
        auto_applied_student_ids: List[UUID] = []

        if settings.BIOMETRIC_IDENTIFICATION_ENABLED and settings.BIOMETRIC_THRESHOLDS_CALIBRATED:
            from app.schemas.face_identification import BiometricApplyCandidateItem
            from app.services.portal_service import apply_biometric_identifications

            matched_payload = [
                BiometricApplyCandidateItem(
                    student_id=det.matched_student.student_id,
                    detection_id=det.detection_id,
                    outcome="MATCHED",
                    confidence_score=det.matched_student.similarity_score,
                    selected_manually=False,
                )
                for det in detections
                if det.outcome == "MATCHED" and det.matched_student is not None
            ]
            if matched_payload:
                applied = await apply_biometric_identifications(
                    session,
                    current_user,
                    str(sess_row["class_session_id"]),
                    matched_payload,
                    ip_address=ip_address,
                )
                auto_applied_count = int(applied["applied_count"])
                attendance_modified = auto_applied_count > 0
                auto_applied_student_ids = [r["student_id"] for r in applied["results"]]

        if calibration_status == "PROVISIONAL_UNVALIDATED":
            note = (
                "Phase 3B provisional identification: thresholds are uncalibrated for live classrooms; "
                "all candidate matches require manual faculty review. No attendance records were modified."
            )
        elif auto_applied_count > 0:
            note = (
                f"Phase 3B calibrated identification automatically marked {auto_applied_count} confidently "
                "matched student(s) PRESENT (BIOMETRIC_MATCH_CONFIRMED). Uncertain, unknown, and undetected "
                "students remain UNVERIFIED and are never auto-marked ABSENT."
            )
        elif matched_count > 0:
            note = (
                f"Phase 3B calibrated identification verified {matched_count} matched student(s) already "
                "marked PRESENT without duplicate writes. Uncertain, unknown, and undetected students remain "
                "UNVERIFIED and are never auto-marked ABSENT."
            )
        else:
            note = (
                "Phase 3B calibrated identification: no confident matches above calibrated thresholds. "
                "Uncertain, unknown, and undetected students remain UNVERIFIED and are never auto-marked ABSENT."
            )

        elapsed_ms = round((time.perf_counter() - started_perf) * 1000.0, 2)

        return ClassroomFaceIdentificationResponse(
            class_session_id=sess_row["class_session_id"],
            subject_code=sess_row["subject_code"] or "SUBJ",
            subject_name=sess_row["subject_name"] or "Authorized Session",
            section_name=sess_row["section_name"] or "Authorized Section",
            session_status=sess_row["session_status"],
            identification_enabled=True,
            calibration_status=calibration_status,
            attendance_modified=attendance_modified,
            auto_applied_count=auto_applied_count,
            auto_applied_student_ids=auto_applied_student_ids,
            detector_model=settings.YOLO_FACE_MODEL_NAME,
            alignment_model="yunet-2023mar-onnx",
            recognition_model=settings.ARCFACE_MODEL_NAME,
            execution_provider=exec_provider,
            image_width=orig_w,
            image_height=orig_h,
            processing_time_ms=elapsed_ms,
            thresholds=IdentificationThresholds(
                yolo_confidence_threshold=yolo_conf,
                yolo_iou_threshold=yolo_iou,
                match_threshold=float(settings.BIOMETRIC_MATCH_THRESHOLD),
                uncertain_threshold=float(settings.BIOMETRIC_UNCERTAIN_THRESHOLD),
                ambiguity_margin=float(settings.BIOMETRIC_AMBIGUITY_MARGIN),
                column_competition_margin=float(settings.BIOMETRIC_COLUMN_COMPETITION_MARGIN),
            ),
            summary=IdentificationSummary(
                total_enrolled=total_enrolled,
                registered_consented_count=len(gallery_students),
                detected_faces_count=len(detections),
                aligned_faces_count=aligned_count,
                matched_count=matched_count,
                uncertain_count=uncertain_count,
                unknown_count=unknown_count,
            ),
            detections=detections,
            note=note,
        )


classroom_identification_service = ClassroomIdentificationService()
