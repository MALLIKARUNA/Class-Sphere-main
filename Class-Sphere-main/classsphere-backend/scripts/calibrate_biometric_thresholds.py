"""
Offline Biometric Threshold Calibration Harness (Phase 3B Governance).

Evaluates cosine similarity score distributions and FAR/FRR/accuracy metrics across a
labeled folder of enrollment and probe photographs using the exact production YuNet +
ArcFace (w600k_r50.onnx) pipeline.

Usage::

    python scripts/calibrate_biometric_thresholds.py --dataset-dir /path/to/labeled_faces [--probe-mode classroom|portrait]
    python scripts/calibrate_biometric_thresholds.py --dataset-dir /path/to/labeled_faces --group-annotations group_annotations.json

Expected dataset layout::

    labeled_faces/
      enrolled/<student_key>/*.jpg|png|webp   # 1+ reference portraits per enrolled student
      probes/<student_key>/*.jpg|png|webp     # 1+ single-face probes per known student (optional 'unknown/' folder for impostors)

Optional ``--group-annotations`` JSON schema (for multi-face classroom group photographs)::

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

- ``image``: path to classroom photo (absolute, or relative to ``--dataset-dir`` or annotation file directory).
- ``student_key``: must match an ``enrolled/<student_key>`` folder for known students, or an unenrolled label (e.g. ``"unknown"``) for impostors.
- ``bbox``: ``[x, y, w, h]`` in original image pixels (matched by IoU >= 0.20; takes precedence if both ``bbox`` and ``point`` are supplied).
- ``point``: ``[x, y]`` interior face pixel coordinate (matched to containing YOLO box closest to center).

This script is strictly an offline diagnostic tool. It NEVER auto-modifies runtime
configuration flags (`BIOMETRIC_THRESHOLDS_CALIBRATED` / `BIOMETRIC_IDENTIFICATION_ENABLED`)
and NEVER generates synthetic accuracy claims.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app.core.config import settings
from app.services.biometric_pipeline import biometric_pipeline
from app.services.classroom_identification_service import (
    AuthorizedGalleryStudent,
    _compute_bbox_iou,
    _zero_array,
    classify_assigned_faces,
    classroom_identification_service,
    solve_rectangular_hungarian,
)
from app.services.yolo_face_detector import YoloFaceDetector, yolo_face_detector

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}


@dataclass(frozen=True)
class ThresholdEvaluation:
    threshold: float
    true_accepts: int
    false_rejects: int
    false_accepts: int
    true_rejects: int
    tar: float
    frr: float
    far: float


def compute_cosine_similarity_metrics(
    gallery_embeddings: Dict[str, np.ndarray],
    probe_samples: Sequence[Tuple[str, np.ndarray]],
    thresholds: Sequence[float] = (0.25, 0.30, 0.35, 0.40, 0.45, 0.50, 0.55, 0.60),
) -> Dict[str, object]:
    """
    Evaluate 1:N identification TAR/FRR/FAR across threshold candidates from normalized embeddings.

    `gallery_embeddings`: mapping of canonical student_key -> unit L2-normalized (512,) vector.
    `probe_samples`: sequence of (true_student_key, unit L2-normalized (512,) vector). Any
    `true_student_key` absent from `gallery_embeddings` is treated as an unknown/impostor probe.
    """
    if not gallery_embeddings:
        raise ValueError("gallery_embeddings must contain at least one enrolled identity.")
    if not probe_samples:
        raise ValueError("probe_samples must contain at least one probe vector.")

    keys = sorted(gallery_embeddings.keys())
    g_mat = np.stack([gallery_embeddings[k].astype(np.float64) for k in keys], axis=0)

    genuine_scores: List[float] = []
    impostor_scores: List[float] = []
    genuine_margins: List[float] = []

    top1_records: List[Tuple[str, Optional[str], float, float]] = []

    for true_key, raw_probe in probe_samples:
        probe = np.asarray(raw_probe, dtype=np.float64).reshape(-1)
        norm = float(np.linalg.norm(probe))
        if norm <= 1e-8:
            continue
        probe = probe / norm
        sims = np.clip(np.matmul(g_mat, probe), -1.0, 1.0)
        order = np.argsort(-sims)
        best_idx = int(order[0])
        best_key = keys[best_idx]
        best_score = float(sims[best_idx])
        second_score = float(sims[int(order[1])]) if len(order) > 1 else -1.0

        top1_records.append((true_key, best_key, best_score, second_score))
        for idx, g_key in enumerate(keys):
            sc = float(sims[idx])
            if g_key == true_key:
                genuine_scores.append(sc)
                if len(keys) >= 2:
                    other_best = max(float(sims[j]) for j in range(len(keys)) if j != idx)
                    genuine_margins.append(sc - other_best)
            else:
                impostor_scores.append(sc)

    sweep: List[Dict[str, object]] = []
    known_probes = [r for r in top1_records if r[0] in gallery_embeddings]
    unknown_probes = [r for r in top1_records if r[0] not in gallery_embeddings]

    for thr in thresholds:
        t = float(thr)
        ta = sum(1 for tk, bk, bs, _ in known_probes if bs >= t and bk == tk)
        fr = sum(1 for tk, bk, bs, _ in known_probes if bs < t)
        fa_misid = sum(1 for tk, bk, bs, _ in known_probes if bs >= t and bk != tk)
        fa_unknown = sum(1 for _, _, bs, _ in unknown_probes if bs >= t)
        tr = sum(1 for _, _, bs, _ in unknown_probes if bs < t)

        fa = fa_misid + fa_unknown
        known_total = len(known_probes)
        impostor_trials = len(known_probes) + len(unknown_probes)

        eval_row = ThresholdEvaluation(
            threshold=round(t, 4),
            true_accepts=ta,
            false_rejects=fr,
            false_accepts=fa,
            true_rejects=tr,
            tar=round(ta / known_total, 4) if known_total else 0.0,
            frr=round(fr / known_total, 4) if known_total else 0.0,
            far=round(fa / impostor_trials, 4) if impostor_trials else 0.0,
        )
        sweep.append(eval_row.__dict__)

    return {
        "calibration_status": "UNVALIDATED_OFFLINE_REPORT",
        "gallery_identities": len(keys),
        "probe_count": len(top1_records),
        "known_probes": len(known_probes),
        "unknown_probes": len(unknown_probes),
        "genuine_similarity_summary": {
            "count": len(genuine_scores),
            "min": round(float(min(genuine_scores)), 4) if genuine_scores else None,
            "mean": round(float(np.mean(genuine_scores)), 4) if genuine_scores else None,
            "p10": round(float(np.percentile(genuine_scores, 10)), 4) if genuine_scores else None,
            "max": round(float(max(genuine_scores)), 4) if genuine_scores else None,
        },
        "impostor_similarity_summary": {
            "count": len(impostor_scores),
            "min": round(float(min(impostor_scores)), 4) if impostor_scores else None,
            "mean": round(float(np.mean(impostor_scores)), 4) if impostor_scores else None,
            "p95": round(float(np.percentile(impostor_scores, 95)), 4) if impostor_scores else None,
            "max": round(float(max(impostor_scores)), 4) if impostor_scores else None,
        },
        "genuine_margin_p10": round(float(np.percentile(genuine_margins, 10)), 4) if genuine_margins else None,
        "threshold_sweep": sweep,
    }


def extract_classroom_probe_embedding(image_bytes: bytes) -> np.ndarray:
    """
    Extract a 512-D L2-normalized ArcFace embedding using the exact Phase 3B classroom path:
    YOLO face detection -> padded ROI alignment -> classroom YuNet landmarks -> ArcFace embedding.
    """
    bgr_image: Optional[np.ndarray] = None
    letterbox_tensor: Optional[np.ndarray] = None
    try:
        ort_session, input_name, output_name = yolo_face_detector._ensure_session()
        yunet, embedder = classroom_identification_service._ensure_recognition_models()

        bgr_image = YoloFaceDetector.decode_and_validate_image(image_bytes)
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
            conf_threshold=settings.YOLO_FACE_CONF_THRESHOLD,
            iou_threshold=settings.YOLO_FACE_IOU_THRESHOLD,
        )
        if not raw_boxes:
            raise ValueError("NO_YOLO_FACE_DETECTED")

        raw_boxes.sort(key=lambda b: (-b[4], b[0], b[1], b[2], b[3]))
        failure_reasons: List[str] = []
        for x, y, w, h, _conf in raw_boxes:
            res = classroom_identification_service._align_and_embed_yolo_face(
                bgr_image=bgr_image,
                bbox=(x, y, w, h),
                yunet=yunet,
                embedder=embedder,
            )
            if res.alignment_status == "ALIGNED" and res.embedding is not None:
                return res.embedding
            failure_reasons.append(res.alignment_status)

        raise ValueError(f"CLASSROOM_PROBE_UNALIGNED ({', '.join(failure_reasons)})")
    finally:
        _zero_array(letterbox_tensor)
        _zero_array(bgr_image)
        del letterbox_tensor, bgr_image


def _collect_embeddings_by_identity(
    folder: str,
    *,
    extractor_mode: str = "portrait",
) -> Tuple[Dict[str, List[np.ndarray]], List[str]]:
    by_id: Dict[str, List[np.ndarray]] = {}
    errors: List[str] = []
    if not os.path.isdir(folder):
        raise FileNotFoundError(f"Directory does not exist: {folder}")

    for entry in sorted(os.listdir(folder)):
        sub = os.path.join(folder, entry)
        if not os.path.isdir(sub):
            continue
        for fname in sorted(os.listdir(sub)):
            ext = os.path.splitext(fname)[1].lower()
            if ext not in IMAGE_EXTS:
                continue
            fpath = os.path.join(sub, fname)
            try:
                with open(fpath, "rb") as fh:
                    raw_bytes = fh.read()
                if extractor_mode == "classroom":
                    vec = extract_classroom_probe_embedding(raw_bytes)
                else:
                    vec = biometric_pipeline.extract_embedding(raw_bytes).embedding
                by_id.setdefault(entry, []).append(vec)
            except Exception as exc:
                errors.append(f"{fpath}: {exc}")
    return by_id, errors


def _match_annotation_to_yolo_box(
    annotation: Dict[str, object],
    raw_boxes: Sequence[Tuple[int, int, int, int, float]],
    used_indices: set[int],
    *,
    min_iou: float = 0.20,
) -> Optional[int]:
    """Match a labelled ground-truth bbox or interior point to an unused YOLO detection box."""
    bbox = annotation.get("bbox")
    point = annotation.get("point")

    if isinstance(bbox, (list, tuple)) and len(bbox) == 4:
        gt_box = (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))
        best_idx: Optional[int] = None
        best_iou = -1.0
        for idx, (x, y, w, h, _conf) in enumerate(raw_boxes):
            if idx in used_indices:
                continue
            iou = _compute_bbox_iou((float(x), float(y), float(w), float(h)), gt_box)
            if iou >= min_iou and iou > best_iou:
                best_iou = iou
                best_idx = idx
        return best_idx

    if isinstance(point, (list, tuple)) and len(point) == 2:
        px, py = float(point[0]), float(point[1])
        best_idx = None
        best_dist = float("inf")
        for idx, (x, y, w, h, _conf) in enumerate(raw_boxes):
            if idx in used_indices:
                continue
            if x <= px <= x + w and y <= py <= y + h:
                cx = x + w / 2.0
                cy = y + h / 2.0
                dist = (cx - px) ** 2 + (cy - py) ** 2
                if dist < best_dist:
                    best_dist = dist
                    best_idx = idx
        return best_idx

    raise ValueError("Each face annotation must specify either 'bbox': [x,y,w,h] or 'point': [x,y].")


def run_group_annotation_calibration(
    dataset_dir: str,
    group_annotations_path: str,
) -> Dict[str, object]:
    """
    Evaluate enrolled portrait gallery against multi-face classroom group photographs using
    YOLO detection -> padded ROI alignment -> classroom YuNet -> ArcFace + 1:1 Hungarian assignment.
    """
    enrolled_dir = os.path.join(dataset_dir, "enrolled")
    enrolled_raw, enrolled_errors = _collect_embeddings_by_identity(
        enrolled_dir, extractor_mode="portrait"
    )

    gallery: Dict[str, np.ndarray] = {}
    for ident, vecs in enrolled_raw.items():
        centroid = np.mean(np.stack(vecs, axis=0), axis=0)
        norm = float(np.linalg.norm(centroid))
        if norm > 1e-8:
            gallery[ident] = (centroid / norm).astype(np.float32)

    if not gallery:
        raise ValueError("No valid enrolled student embeddings found in enrolled/ directory.")

    ann_file = (
        group_annotations_path
        if os.path.isabs(group_annotations_path)
        else os.path.join(dataset_dir, group_annotations_path)
    )
    with open(ann_file, "r", encoding="utf-8") as fh:
        ann_payload = json.load(fh)

    photos = ann_payload.get("photos")
    if not isinstance(photos, list) or not photos:
        raise ValueError("group_annotations JSON must define a non-empty 'photos' list.")

    keys = sorted(gallery.keys())
    gallery_students = [
        AuthorizedGalleryStudent(
            student_id=uuid_placeholder,
            full_name=k,
            roll_number=k,
            enrollment_number=k,
        )
        for uuid_placeholder, k in ((_deterministic_key_uuid(k), k) for k in keys)
    ]
    g_mat = np.stack([gallery[k].astype(np.float64) for k in keys], axis=0)

    ort_session, input_name, output_name = yolo_face_detector._ensure_session()
    yunet, embedder = classroom_identification_service._ensure_recognition_models()

    probe_samples: List[Tuple[str, np.ndarray]] = []
    errors: List[str] = list(enrolled_errors)
    total_annotated_faces = 0
    missed_yolo_detections = 0
    alignment_failures: Dict[str, int] = {}

    hungarian_correct = 0
    hungarian_misidentified = 0
    hungarian_uncertain = 0
    hungarian_unknown_rejected = 0
    hungarian_unknown_uncertain = 0
    hungarian_unknown_false_accept = 0
    duplicate_assignments = 0

    for photo in photos:
        rel_img = str(photo["image"])
        img_path = rel_img if os.path.isabs(rel_img) else os.path.join(dataset_dir, rel_img)
        if not os.path.isfile(img_path):
            alt_path = os.path.join(os.path.dirname(ann_file), rel_img)
            if os.path.isfile(alt_path):
                img_path = alt_path
            else:
                errors.append(f"{img_path}: File not found")
                continue

        bgr_image: Optional[np.ndarray] = None
        letterbox_tensor: Optional[np.ndarray] = None
        probe_mat: Optional[np.ndarray] = None
        score_mat: Optional[np.ndarray] = None
        photo_vectors: List[np.ndarray] = []
        photo_truth_keys: List[str] = []

        try:
            with open(img_path, "rb") as img_fh:
                bgr_image = YoloFaceDetector.decode_and_validate_image(img_fh.read())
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
                conf_threshold=settings.YOLO_FACE_CONF_THRESHOLD,
                iou_threshold=settings.YOLO_FACE_IOU_THRESHOLD,
            )
            raw_boxes.sort(key=lambda b: (-b[4], b[0], b[1], b[2], b[3]))

            used_yolo_indices: set[int] = set()
            for face_ann in photo.get("faces", []):
                total_annotated_faces += 1
                student_key = str(face_ann["student_key"]).strip()
                det_idx = _match_annotation_to_yolo_box(face_ann, raw_boxes, used_yolo_indices)
                if det_idx is None:
                    missed_yolo_detections += 1
                    errors.append(f"{img_path} [{student_key}]: MISSED_YOLO_DETECTION")
                    continue

                used_yolo_indices.add(det_idx)
                x, y, w, h, _conf = raw_boxes[det_idx]
                res = classroom_identification_service._align_and_embed_yolo_face(
                    bgr_image=bgr_image,
                    bbox=(x, y, w, h),
                    yunet=yunet,
                    embedder=embedder,
                )
                if res.alignment_status != "ALIGNED" or res.embedding is None:
                    alignment_failures[res.alignment_status] = alignment_failures.get(res.alignment_status, 0) + 1
                    errors.append(f"{img_path} [{student_key}]: {res.alignment_status}")
                    continue

                probe_samples.append((student_key, res.embedding))
                photo_vectors.append(res.embedding)
                photo_truth_keys.append(student_key)

            if photo_vectors:
                probe_mat = np.stack([v.astype(np.float64) for v in photo_vectors], axis=0)
                score_mat = np.clip(np.matmul(probe_mat, g_mat.T), -1.0, 1.0)
                assignment = solve_rectangular_hungarian(score_mat, settings.BIOMETRIC_UNCERTAIN_THRESHOLD)
                if len(set(assignment.values())) != len(assignment):
                    duplicate_assignments += len(assignment) - len(set(assignment.values()))

                cls_map = classify_assigned_faces(
                    score_mat,
                    gallery_students,
                    match_threshold=settings.BIOMETRIC_MATCH_THRESHOLD,
                    uncertain_threshold=settings.BIOMETRIC_UNCERTAIN_THRESHOLD,
                    ambiguity_margin=settings.BIOMETRIC_AMBIGUITY_MARGIN,
                    column_competition_margin=settings.BIOMETRIC_COLUMN_COMPETITION_MARGIN,
                    thresholds_calibrated=True,  # Offline diagnostic evaluation of configured threshold boundaries
                )
                for pos, truth_key in enumerate(photo_truth_keys):
                    cls_res = cls_map[pos]
                    is_known = truth_key in gallery
                    if cls_res.outcome == "MATCHED" and cls_res.matched_student is not None:
                        pred_key = cls_res.matched_student.roll_number
                        if is_known and pred_key == truth_key:
                            hungarian_correct += 1
                        elif is_known:
                            hungarian_misidentified += 1
                        else:
                            hungarian_unknown_false_accept += 1
                    elif cls_res.outcome == "UNCERTAIN":
                        if is_known:
                            hungarian_uncertain += 1
                        else:
                            hungarian_unknown_uncertain += 1
                    else:
                        if not is_known:
                            hungarian_unknown_rejected += 1
                        else:
                            hungarian_uncertain += 1
        except Exception as exc:
            errors.append(f"{img_path}: {exc}")
        finally:
            _zero_array(score_mat)
            _zero_array(probe_mat)
            _zero_array(letterbox_tensor)
            _zero_array(bgr_image)
            del score_mat, probe_mat, letterbox_tensor, bgr_image

    if probe_samples:
        report = compute_cosine_similarity_metrics(gallery, probe_samples)
    else:
        report = {
            "calibration_status": "UNVALIDATED_OFFLINE_REPORT",
            "gallery_identities": len(keys),
            "probe_count": 0,
            "known_probes": 0,
            "unknown_probes": 0,
            "genuine_similarity_summary": {"count": 0, "min": None, "mean": None, "p10": None, "max": None},
            "impostor_similarity_summary": {"count": 0, "min": None, "mean": None, "p95": None, "max": None},
            "genuine_margin_p10": None,
            "threshold_sweep": [],
        }

    report["probe_mode"] = "group_annotations"
    report["group_photos_evaluated"] = len(photos)
    report["total_annotated_faces"] = total_annotated_faces
    report["missed_yolo_detections"] = missed_yolo_detections
    report["alignment_failures"] = alignment_failures
    report["aligned_probes_count"] = len(probe_samples)
    report["hungarian_1to1_summary"] = {
        "correct_matches": hungarian_correct,
        "misidentifications": hungarian_misidentified,
        "uncertain_or_missed_known": hungarian_uncertain,
        "unknown_rejected": hungarian_unknown_rejected,
        "unknown_uncertain": hungarian_unknown_uncertain,
        "unknown_false_accepts": hungarian_unknown_false_accept,
        "duplicate_student_assignments": duplicate_assignments,
    }
    report["extraction_errors"] = errors
    return report


def _deterministic_key_uuid(student_key: str):
    import uuid

    return uuid.uuid5(uuid.NAMESPACE_DNS, f"classsphere-calibration:{student_key}")


def run_dataset_calibration(
    dataset_dir: str,
    *,
    probe_mode: str = "classroom",
    group_annotations_path: Optional[str] = None,
) -> Dict[str, object]:
    if group_annotations_path:
        return run_group_annotation_calibration(dataset_dir, group_annotations_path)

    if probe_mode not in {"classroom", "portrait"}:
        raise ValueError("probe_mode must be 'classroom' or 'portrait'.")

    enrolled_dir = os.path.join(dataset_dir, "enrolled")
    probes_dir = os.path.join(dataset_dir, "probes")

    enrolled_raw, enrolled_errors = _collect_embeddings_by_identity(
        enrolled_dir, extractor_mode="portrait"
    )
    probes_raw, probe_errors = _collect_embeddings_by_identity(
        probes_dir, extractor_mode=probe_mode
    )

    gallery: Dict[str, np.ndarray] = {}
    for ident, vecs in enrolled_raw.items():
        centroid = np.mean(np.stack(vecs, axis=0), axis=0)
        norm = float(np.linalg.norm(centroid))
        if norm > 1e-8:
            gallery[ident] = (centroid / norm).astype(np.float32)

    probe_samples: List[Tuple[str, np.ndarray]] = [
        (ident, vec)
        for ident, vecs in probes_raw.items()
        for vec in vecs
    ]

    report = compute_cosine_similarity_metrics(gallery, probe_samples)
    report["probe_mode"] = probe_mode
    report["extraction_errors"] = enrolled_errors + probe_errors
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="ClassSphere Offline Biometric Threshold Calibration Harness")
    parser.add_argument("--dataset-dir", required=True, help="Root folder containing enrolled/ and probes/ (or group photos)")
    parser.add_argument(
        "--probe-mode",
        choices=("classroom", "portrait"),
        default="classroom",
        help="Single-student probe extraction pipeline ('classroom' uses YOLO + classroom YuNet + ArcFace; 'portrait' uses Phase 1 extractor)",
    )
    parser.add_argument(
        "--group-annotations",
        default=None,
        help="Optional JSON file mapping multi-face classroom photographs and annotated faces (bbox/point + student_key)",
    )
    args = parser.parse_args()

    result = run_dataset_calibration(
        args.dataset_dir,
        probe_mode=args.probe_mode,
        group_annotations_path=args.group_annotations,
    )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
