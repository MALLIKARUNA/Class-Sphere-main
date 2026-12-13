"""
Offline Biometric Threshold Calibration Harness (Phase 3B Governance).

Evaluates cosine similarity score distributions and FAR/FRR/accuracy metrics across a
labeled folder of enrollment and probe photographs using the exact production YuNet +
ArcFace (w600k_r50.onnx) pipeline.

Usage::

    python scripts/calibrate_biometric_thresholds.py --dataset-dir /path/to/labeled_faces

Expected dataset layout::

    labeled_faces/
      enrolled/<student_key>/*.jpg|png|webp   # 1+ reference portraits per enrolled student
      probes/<student_key>/*.jpg|png|webp     # 1+ test portraits per known student (optional 'unknown/' folder for impostors)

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
    _zero_array,
    classroom_identification_service,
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
                other_best = max(
                    (float(sims[j]) for j in range(len(keys)) if j != idx),
                    default=-1.0,
                )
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


def run_dataset_calibration(
    dataset_dir: str,
    *,
    probe_mode: str = "classroom",
) -> Dict[str, object]:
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
    parser.add_argument("--dataset-dir", required=True, help="Root folder containing enrolled/ and probes/ subdirectories")
    parser.add_argument(
        "--probe-mode",
        choices=("classroom", "portrait"),
        default="classroom",
        help="Probe extraction pipeline ('classroom' uses YOLO + classroom YuNet + ArcFace; 'portrait' uses Phase 1 extractor)",
    )
    args = parser.parse_args()

    result = run_dataset_calibration(args.dataset_dir, probe_mode=args.probe_mode)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
