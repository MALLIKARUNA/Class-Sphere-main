"""
YOLO Face Classroom Group Photo Detector (Phase 2).

Model & Licensing Notice (Academic College Project Use Only):
- Model: yolov8n-face-lindevs.onnx
- Source: https://github.com/lindevs/yolov8-face/releases/latest/download/yolov8n-face-lindevs.onnx
- Training Framework: Ultralytics YOLOv8 (AGPL-3.0 upstream framework; lindevs repo lists MIT).
- Training Dataset: WIDER FACE (non-commercial / academic research dataset restrictions apply).
- Not cleared for proprietary commercial distribution without upstream licensing clearance.

Pipeline:
  Classroom Image bytes
    -> In-memory OpenCV decode & validation (no disk persistence)
    -> Letterbox resize to 640x640 RGB float32 [0, 1]
    -> ONNX Runtime inference (CPUExecutionProvider)
    -> Confidence filtering & OpenCV NMS (cv2.dnn.NMSBoxes)
    -> Coordinate rescaling to original image dimensions
    -> OpenCV face crop extraction (ephemeral base64 JPEG previews)
"""
import base64
from dataclasses import dataclass
import os
from threading import Lock
import time
from typing import List, Tuple

import cv2
import numpy as np
import onnxruntime as ort
from fastapi import status

from app.core.config import BASE_DIR, settings
from app.core.exceptions import AppException
from app.schemas.face_detection import (
    BoundingBox,
    ClassroomFaceDetectionResponse,
    DetectedClassroomFace,
    NormalizedBoundingBox,
)


class FaceDetectionError(AppException):
    """Domain error raised when a classroom group image cannot be decoded or fails validation."""

    def __init__(self, message: str, code: str = "FACE_DETECTION_ERROR", status_code: int = status.HTTP_422_UNPROCESSABLE_ENTITY):
        super().__init__(message=message, code=code, status_code=status_code)


@dataclass(frozen=True)
class LetterboxMeta:
    scale: float
    pad_left: int
    pad_top: int
    input_size: int


def _resolve_backend_path(rel_or_abs: str) -> str:
    if os.path.isabs(rel_or_abs):
        return rel_or_abs
    return os.path.join(BASE_DIR, rel_or_abs)


class YoloFaceDetector:
    """Thread-safe lazy ONNX Runtime wrapper for yolov8n-face-lindevs.onnx on CPUExecutionProvider."""

    def __init__(
        self,
        model_path: str | None = None,
        model_name: str | None = None,
        input_size: int | None = None,
    ) -> None:
        self._model_path = _resolve_backend_path(model_path or settings.YOLO_FACE_MODEL_PATH)
        self._model_name = model_name or settings.YOLO_FACE_MODEL_NAME
        self._input_size = int(input_size or settings.YOLO_FACE_INPUT_SIZE)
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
                    message=(
                        "YOLO Face model weights (yolov8n-face-lindevs.onnx) are not installed on the server. "
                        "Place the verified ONNX file at classsphere-backend/.models/yolov8n-face-lindevs.onnx."
                    ),
                    code="YOLO_MODEL_MISSING",
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                )

            sess = ort.InferenceSession(self._model_path, providers=["CPUExecutionProvider"])
            self._input_name = sess.get_inputs()[0].name
            self._output_name = sess.get_outputs()[0].name
            self._session = sess
            return self._session, self._input_name, self._output_name

    @staticmethod
    def decode_and_validate_image(image_bytes: bytes, content_type: str | None = None) -> np.ndarray:
        if content_type:
            normalized_ct = content_type.split(";")[0].strip().lower()
            if normalized_ct not in {"image/jpeg", "image/jpg", "image/png", "image/webp"}:
                raise FaceDetectionError(
                    "Unsupported image type. Please upload or capture a JPEG, PNG, or WebP photograph.",
                    code="UNSUPPORTED_IMAGE_TYPE",
                )

        if not image_bytes:
            raise FaceDetectionError("Uploaded classroom image is empty.", code="EMPTY_IMAGE")

        if len(image_bytes) > settings.CLASSROOM_MAX_IMAGE_BYTES:
            max_mb = settings.CLASSROOM_MAX_IMAGE_BYTES // (1024 * 1024)
            raise FaceDetectionError(
                f"Classroom image exceeds maximum allowed size of {max_mb} MB.",
                code="IMAGE_TOO_LARGE",
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            )

        arr = np.frombuffer(image_bytes, dtype=np.uint8)
        bgr = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if bgr is None or bgr.size == 0:
            raise FaceDetectionError(
                "Invalid or corrupted image file. Please provide a valid JPEG or PNG photograph.",
                code="INVALID_IMAGE_FORMAT",
            )

        height, width = bgr.shape[:2]
        if width < 160 or height < 160:
            raise FaceDetectionError(
                "Image resolution is too low (minimum 160x160 pixels required).",
                code="IMAGE_RESOLUTION_TOO_LOW",
            )
        return bgr

    @staticmethod
    def preprocess_letterbox(bgr_image: np.ndarray, input_size: int = 640) -> Tuple[np.ndarray, LetterboxMeta]:
        orig_h, orig_w = bgr_image.shape[:2]
        scale = min(input_size / orig_w, input_size / orig_h)
        new_w = max(1, int(round(orig_w * scale)))
        new_h = max(1, int(round(orig_h * scale)))

        resized = cv2.resize(bgr_image, (new_w, new_h), interpolation=cv2.INTER_LINEAR)
        pad_left = (input_size - new_w) // 2
        pad_top = (input_size - new_h) // 2

        canvas = np.full((input_size, input_size, 3), 114, dtype=np.uint8)
        canvas[pad_top : pad_top + new_h, pad_left : pad_left + new_w] = resized

        rgb = cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
        blob = np.transpose(rgb, (2, 0, 1))[np.newaxis, ...]  # (1, 3, input_size, input_size)
        return blob, LetterboxMeta(scale=scale, pad_left=pad_left, pad_top=pad_top, input_size=input_size)

    @staticmethod
    def postprocess_detections(
        raw_output: np.ndarray,
        meta: LetterboxMeta,
        orig_width: int,
        orig_height: int,
        conf_threshold: float,
        iou_threshold: float,
    ) -> List[Tuple[int, int, int, int, float]]:
        preds = np.asarray(raw_output, dtype=np.float32)
        if preds.ndim == 3:
            preds = preds[0]
        if preds.ndim != 2:
            raise FaceDetectionError(
                "Unexpected YOLO output tensor rank.",
                code="YOLO_INVALID_OUTPUT",
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        # YOLOv8-face exports [5, 8400] (channels-first); normalize to [N, C]
        if preds.shape[0] < preds.shape[1] and preds.shape[0] <= 32:
            preds = preds.T

        if preds.shape[1] < 5:
            raise FaceDetectionError(
                "Unexpected YOLO output attribute count.",
                code="YOLO_INVALID_OUTPUT",
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        scores = preds[:, 4] if preds.shape[1] == 5 else np.max(preds[:, 4:], axis=1)
        keep_mask = scores >= conf_threshold
        if not np.any(keep_mask):
            return []

        filtered = preds[keep_mask]
        filtered_scores = scores[keep_mask]

        cx = filtered[:, 0]
        cy = filtered[:, 1]
        bw = filtered[:, 2]
        bh = filtered[:, 3]
        x1 = cx - (bw / 2.0)
        y1 = cy - (bh / 2.0)

        boxes_xywh = [[float(x1[i]), float(y1[i]), float(bw[i]), float(bh[i])] for i in range(len(filtered))]
        scores_list = [float(s) for s in filtered_scores]

        indices = cv2.dnn.NMSBoxes(boxes_xywh, scores_list, conf_threshold, iou_threshold)
        if indices is None or len(indices) == 0:
            return []

        flat_indices = [int(i) for i in np.array(indices).reshape(-1)]
        results: List[Tuple[int, int, int, int, float]] = []
        for idx in flat_indices:
            bx, by, b_w, b_h = boxes_xywh[idx]
            conf = float(scores_list[idx])

            ox1 = (bx - meta.pad_left) / meta.scale
            oy1 = (by - meta.pad_top) / meta.scale
            ox2 = (bx + b_w - meta.pad_left) / meta.scale
            oy2 = (by + b_h - meta.pad_top) / meta.scale

            ix1 = max(0, min(orig_width - 1, int(round(ox1))))
            iy1 = max(0, min(orig_height - 1, int(round(oy1))))
            ix2 = max(0, min(orig_width, int(round(ox2))))
            iy2 = max(0, min(orig_height, int(round(oy2))))

            w = ix2 - ix1
            h = iy2 - iy1
            if w < 8 or h < 8:
                continue
            results.append((ix1, iy1, w, h, round(min(1.0, max(0.0, conf)), 4)))

        results.sort(key=lambda item: item[4], reverse=True)
        return results

    @staticmethod
    def extract_face_crops(
        bgr_image: np.ndarray,
        boxes: List[Tuple[int, int, int, int, float]],
        margin_ratio: float = 0.12,
    ) -> List[DetectedClassroomFace]:
        orig_h, orig_w = bgr_image.shape[:2]
        detections: List[DetectedClassroomFace] = []

        for idx, (x, y, w, h, conf) in enumerate(boxes, start=1):
            pad_x = int(round(w * margin_ratio))
            pad_y = int(round(h * margin_ratio))
            cx1 = max(0, x - pad_x)
            cy1 = max(0, y - pad_y)
            cx2 = min(orig_w, x + w + pad_x)
            cy2 = min(orig_h, y + h + pad_y)

            crop = bgr_image[cy1:cy2, cx1:cx2]
            if crop.size == 0:
                continue

            ok, encoded = cv2.imencode(".jpg", crop, [cv2.IMWRITE_JPEG_QUALITY, 90])
            if not ok:
                continue

            crop_b64 = base64.b64encode(encoded.tobytes()).decode("ascii")
            crop_h, crop_w = crop.shape[:2]

            detections.append(
                DetectedClassroomFace(
                    detection_id=f"face-{idx:02d}",
                    bbox=BoundingBox(x=x, y=y, width=w, height=h),
                    normalized_bbox=NormalizedBoundingBox(
                        x=round(x / orig_w, 6),
                        y=round(y / orig_h, 6),
                        width=round(min(1.0, w / orig_w), 6),
                        height=round(min(1.0, h / orig_h), 6),
                    ),
                    confidence=conf,
                    crop_ref=f"crop-{idx:02d}",
                    crop_data_url=f"data:image/jpeg;base64,{crop_b64}",
                    crop_width=crop_w,
                    crop_height=crop_h,
                )
            )
        return detections

    def detect_classroom_faces(
        self,
        image_bytes: bytes,
        *,
        content_type: str | None = None,
        conf_threshold: float | None = None,
        iou_threshold: float | None = None,
    ) -> ClassroomFaceDetectionResponse:
        start = time.perf_counter()
        bgr = self.decode_and_validate_image(image_bytes, content_type=content_type)
        orig_h, orig_w = bgr.shape[:2]

        conf = float(settings.YOLO_FACE_CONF_THRESHOLD if conf_threshold is None else conf_threshold)
        iou = float(settings.YOLO_FACE_IOU_THRESHOLD if iou_threshold is None else iou_threshold)
        conf = max(0.1, min(0.95, conf))
        iou = max(0.1, min(0.9, iou))

        session, input_name, output_name = self._ensure_session()
        blob, meta = self.preprocess_letterbox(bgr, self._input_size)
        raw_output = session.run([output_name], {input_name: blob})[0]

        boxes = self.postprocess_detections(
            raw_output=raw_output,
            meta=meta,
            orig_width=orig_w,
            orig_height=orig_h,
            conf_threshold=conf,
            iou_threshold=iou,
        )
        detections = self.extract_face_crops(bgr, boxes)
        elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)

        return ClassroomFaceDetectionResponse(
            model_name=self._model_name,
            execution_provider="CPUExecutionProvider",
            image_width=orig_w,
            image_height=orig_h,
            detected_faces_count=len(detections),
            processing_time_ms=elapsed_ms,
            detections=detections,
        )


yolo_face_detector = YoloFaceDetector()
