import React, { useEffect, useRef, useState } from 'react';
import {
  AlertCircle,
  AlertTriangle,
  Camera,
  CheckCircle2,
  HelpCircle,
  RotateCcw,
  ScanFace,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Upload,
  Users,
} from 'lucide-react';
import { SurfacePanel } from '../ui/SurfacePanel';
import { StatusPill } from '../ui/StatusPill';
import { Button } from '../ui/Button';
import { CameraCapture } from './CameraCapture';
import { attendanceApi, facultyApi } from '../../services/api';
import {
  ApplyBiometricIdentificationsResponse,
  BiometricApplyCandidateItem,
  BoundingBox,
  ClassroomFaceDetectionResponse,
  ClassroomFaceIdentificationResponse,
  IdentificationOutcome,
  IdentificationStatusResponse,
  IdentifiedClassroomFace,
} from '../../types';

async function dataUrlToBlob(dataUrl: string): Promise<Blob> {
  const res = await fetch(dataUrl);
  return await res.blob();
}

export interface ClassroomFaceDetectionPanelProps {
  sessionId?: string;
  sessionStatus?: string;
  isFinalized?: boolean;
  sectionName?: string;
  subjectCode?: string;
  rosterRecords?: Array<{
    student_id: string;
    student_name: string;
    roll_number: string;
    status: string;
  }>;
  onRosterApplied?: () => void;
}

interface FaceCropPreviewProps {
  imageUrl: string | null;
  bbox: BoundingBox;
  alt: string;
}

const FaceCropPreview: React.FC<FaceCropPreviewProps> = ({ imageUrl, bbox, alt }) => {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas || !imageUrl) return;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;

    let cancelled = false;
    const img = new Image();
    img.onload = () => {
      if (cancelled) return;
      const sx = Math.max(0, bbox.x);
      const sy = Math.max(0, bbox.y);
      const sw = Math.max(1, Math.min(bbox.width, img.naturalWidth - sx));
      const sh = Math.max(1, Math.min(bbox.height, img.naturalHeight - sy));

      canvas.width = 96;
      canvas.height = 96;
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      ctx.drawImage(img, sx, sy, sw, sh, 0, 0, canvas.width, canvas.height);
    };
    img.src = imageUrl;

    return () => {
      cancelled = true;
    };
  }, [imageUrl, bbox.x, bbox.y, bbox.width, bbox.height]);

  return (
    <canvas
      ref={canvasRef}
      aria-label={alt}
      className="w-16 h-16 rounded-lg object-cover border border-glass-border bg-canvas-bg shrink-0"
    />
  );
};

function outcomeBoxStyle(outcome: IdentificationOutcome, isActive: boolean): string {
  if (outcome === 'MATCHED') {
    return isActive
      ? 'border-emerald-400 bg-emerald-500/20 z-20 ring-2 ring-emerald-300/60'
      : 'border-emerald-400/90 bg-emerald-500/10 z-10';
  }
  if (outcome === 'UNCERTAIN') {
    return isActive
      ? 'border-amber-400 bg-amber-400/20 z-20 ring-2 ring-amber-300/60'
      : 'border-amber-400/90 bg-amber-400/10 z-10';
  }
  return isActive
    ? 'border-slate-300 bg-slate-400/20 z-20 ring-2 ring-slate-200/50'
    : 'border-slate-400/80 bg-slate-500/10 z-10';
}

function outcomePillVariant(outcome: IdentificationOutcome): 'success' | 'warning' | 'neutral' {
  if (outcome === 'MATCHED') return 'success';
  if (outcome === 'UNCERTAIN') return 'warning';
  return 'neutral';
}

export const ClassroomFaceDetectionPanel: React.FC<ClassroomFaceDetectionPanelProps> = ({
  sessionId,
  sessionStatus,
  isFinalized = false,
  sectionName,
  subjectCode,
  rosterRecords = [],
  onRosterApplied,
}) => {
  const [sourceMode, setSourceMode] = useState<'upload' | 'camera'>('upload');
  const [previewUrl, setPreviewUrl] = useState<string | null>(null);
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [capturedDataUrl, setCapturedDataUrl] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const [confidenceThreshold, setConfidenceThreshold] = useState<number>(0.45);
  const [isDetecting, setIsDetecting] = useState<boolean>(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [result, setResult] = useState<ClassroomFaceDetectionResponse | null>(null);
  const [activeDetectionId, setActiveDetectionId] = useState<string | null>(null);

  // Phase 3B Classroom Identification Review State
  const [idStatus, setIdStatus] = useState<IdentificationStatusResponse | null>(null);
  const [idStatusLoading, setIdStatusLoading] = useState<boolean>(true);
  const [isIdentifying, setIsIdentifying] = useState<boolean>(false);
  const [idError, setIdError] = useState<string | null>(null);
  const [idResult, setIdResult] = useState<ClassroomFaceIdentificationResponse | null>(null);
  const [outcomeFilter, setOutcomeFilter] = useState<'ALL' | IdentificationOutcome>('ALL');
  const [confirmedByDetId, setConfirmedByDetId] = useState<Record<string, BiometricApplyCandidateItem>>({});
  const [ignoredByDetId, setIgnoredByDetId] = useState<Record<string, boolean>>({});
  const [isApplying, setIsApplying] = useState<boolean>(false);
  const [applyError, setApplyError] = useState<string | null>(null);
  const [applyResult, setApplyResult] = useState<ApplyBiometricIdentificationsResponse | null>(null);

  useEffect(() => {
    return () => {
      if (previewUrl && previewUrl.startsWith('blob:')) {
        URL.revokeObjectURL(previewUrl);
      }
    };
  }, [previewUrl]);

  useEffect(() => {
    let active = true;
    setIdStatusLoading(true);
    facultyApi
      .getFaceIdentificationStatus()
      .then((res) => {
        if (active) setIdStatus(res);
      })
      .catch(() => {
        if (active) setIdStatus(null);
      })
      .finally(() => {
        if (active) setIdStatusLoading(false);
      });
    return () => {
      active = false;
    };
  }, []);

  // Reset session-scoped identification proposals when faculty switches session.
  useEffect(() => {
    setIdResult(null);
    setIdError(null);
    setConfirmedByDetId({});
    setIgnoredByDetId({});
    setApplyError(null);
    setApplyResult(null);
    setActiveDetectionId(null);
  }, [sessionId]);

  const resetReviewState = () => {
    setResult(null);
    setIdResult(null);
    setErrorMessage(null);
    setIdError(null);
    setActiveDetectionId(null);
    setConfirmedByDetId({});
    setIgnoredByDetId({});
    setApplyError(null);
    setApplyResult(null);
  };

  const handleFileChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    if (previewUrl && previewUrl.startsWith('blob:')) {
      URL.revokeObjectURL(previewUrl);
    }
    const nextUrl = URL.createObjectURL(file);
    setSelectedFile(file);
    setCapturedDataUrl(null);
    setPreviewUrl(nextUrl);
    resetReviewState();
  };

  const handleCameraCapture = (dataUrl: string) => {
    if (previewUrl && previewUrl.startsWith('blob:')) {
      URL.revokeObjectURL(previewUrl);
    }
    setCapturedDataUrl(dataUrl);
    setSelectedFile(null);
    setPreviewUrl(dataUrl);
    resetReviewState();
  };

  const handleClear = () => {
    if (previewUrl && previewUrl.startsWith('blob:')) {
      URL.revokeObjectURL(previewUrl);
    }
    setSelectedFile(null);
    setCapturedDataUrl(null);
    setPreviewUrl(null);
    resetReviewState();
    if (fileInputRef.current) {
      fileInputRef.current.value = '';
    }
  };

  const getCurrentImageBlob = async (): Promise<Blob> => {
    if (selectedFile) return selectedFile;
    if (capturedDataUrl) return await dataUrlToBlob(capturedDataUrl);
    throw new Error('Select or capture a classroom photograph first.');
  };

  const handleRunDetection = async () => {
    if (!sessionId || !sessionLiveAndUnfinalized) {
      setErrorMessage('Face detection is available only during your active, unfinalized attendance session.');
      return;
    }
    setErrorMessage(null);
    setIsDetecting(true);
    setActiveDetectionId(null);
    try {
      const blob = await getCurrentImageBlob();
      const response = await facultyApi.detectClassroomFaces(blob, confidenceThreshold, 0.45, sessionId);
      setResult(response);
      if (response.detections.length > 0) {
        setActiveDetectionId(response.detections[0].detection_id);
      }
    } catch (err: any) {
      const serverMsg =
        err?.response?.data?.error?.message ||
        err?.response?.data?.detail ||
        err?.message ||
        'Classroom face detection failed.';
      setErrorMessage(String(serverMsg));
      setResult(null);
    } finally {
      setIsDetecting(false);
    }
  };

  const handleRunIdentification = async () => {
    if (!sessionId) {
      setIdError('Select an active class session before running student identification.');
      return;
    }
    setIdError(null);
    setApplyError(null);
    setApplyResult(null);
    setIsIdentifying(true);
    setActiveDetectionId(null);
    try {
      const blob = await getCurrentImageBlob();
      const response = await facultyApi.identifyClassroomStudents(sessionId, blob);
      setIdResult(response);
      setOutcomeFilter('ALL');
      setIgnoredByDetId({});

      const autoAppliedIds = new Set(response.auto_applied_student_ids ?? []);
      if (response.attendance_modified || (response.auto_applied_count ?? 0) > 0) {
        onRosterApplied?.();
      }

      // Stage un-applied calibrated MATCHED faces if not already auto-marked PRESENT; provisional/uncertain stay unconfirmed.
      const preConfirmed: Record<string, BiometricApplyCandidateItem> = {};
      if (response.calibration_status === 'CALIBRATED') {
        const usedStudents = new Set<string>();
        for (const det of response.detections) {
          if (
            det.outcome === 'MATCHED' &&
            det.matched_student &&
            !autoAppliedIds.has(det.matched_student.student_id) &&
            !usedStudents.has(det.matched_student.student_id)
          ) {
            usedStudents.add(det.matched_student.student_id);
            preConfirmed[det.detection_id] = {
              student_id: det.matched_student.student_id,
              detection_id: det.detection_id,
              outcome: 'MATCHED',
              confidence_score: det.matched_student.similarity_score,
              selected_manually: false,
            };
          }
        }
      }
      setConfirmedByDetId(preConfirmed);
      if (response.detections.length > 0) {
        setActiveDetectionId(response.detections[0].detection_id);
      }
    } catch (err: any) {
      const serverMsg =
        err?.response?.data?.error?.message ||
        err?.response?.data?.detail ||
        err?.message ||
        'Classroom student identification failed.';
      setIdError(String(serverMsg));
      setIdResult(null);
    } finally {
      setIsIdentifying(false);
    }
  };

  const handleSelectCandidate = (
    det: IdentifiedClassroomFace,
    studentId: string,
    score: number | null,
    selectedManually: boolean
  ) => {
    setApplyError(null);
    setApplyResult(null);
    setIgnoredByDetId((prev) => {
      const next = { ...prev };
      delete next[det.detection_id];
      return next;
    });
    setConfirmedByDetId((prev) => ({
      ...prev,
      [det.detection_id]: {
        student_id: studentId,
        detection_id: det.detection_id,
        outcome: det.outcome,
        confidence_score: score,
        selected_manually: selectedManually,
      },
    }));
  };

  const handleClearDetectionChoice = (detId: string, markIgnored = false) => {
    setApplyError(null);
    setApplyResult(null);
    setConfirmedByDetId((prev) => {
      const next = { ...prev };
      delete next[detId];
      return next;
    });
    setIgnoredByDetId((prev) => {
      const next = { ...prev };
      if (markIgnored) next[detId] = true;
      else delete next[detId];
      return next;
    });
  };

  const confirmedEntries = Object.values(confirmedByDetId);
  const confirmedStudentOwners = new Map<string, string>();
  for (const [detId, item] of Object.entries(confirmedByDetId)) {
    if (!confirmedStudentOwners.has(item.student_id)) {
      confirmedStudentOwners.set(item.student_id, detId);
    }
  }
  const presentRosterIds = new Set(
    rosterRecords.filter((rec) => rec.status === 'PRESENT').map((rec) => rec.student_id)
  );

  const handleApplyToRoster = async () => {
    if (!sessionId || isFinalized || confirmedEntries.length === 0) return;
    setApplyError(null);
    setApplyResult(null);
    setIsApplying(true);
    try {
      const res = await attendanceApi.applyIdentifications(sessionId, confirmedEntries);
      setApplyResult(res);
      setConfirmedByDetId({});
      setIgnoredByDetId({});
      onRosterApplied?.();
    } catch (err: any) {
      const serverMsg =
        err?.response?.data?.error?.message ||
        err?.response?.data?.detail ||
        err?.message ||
        'Could not apply confirmed biometric matches to the roster.';
      setApplyError(String(serverMsg));
    } finally {
      setIsApplying(false);
    }
  };

  const sessionLiveAndUnfinalized = Boolean(sessionId) && sessionStatus === 'IN_PROGRESS' && !isFinalized;
  const hasPhoto = Boolean(selectedFile || capturedDataUrl);
  const canRunDetection =
    hasPhoto &&
    !isDetecting &&
    !isIdentifying &&
    sessionLiveAndUnfinalized;
  const canRunIdentification =
    hasPhoto &&
    !isDetecting &&
    !isIdentifying &&
    sessionLiveAndUnfinalized &&
    Boolean(idStatus?.identification_enabled);

  const filteredIdDetections: IdentifiedClassroomFace[] = idResult
    ? idResult.detections.filter((d) => outcomeFilter === 'ALL' || d.outcome === outcomeFilter)
    : [];

  return (
    <SurfacePanel variant="deep" className="p-6 space-y-5 border border-glass-border">
      {/* Header */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 pb-4 border-b border-glass-border">
        <div className="flex items-start gap-3">
          <div className="w-9 h-9 rounded-xl bg-teal/15 text-teal border border-teal/30 flex items-center justify-center shrink-0">
            <Users className="w-4.5 h-4.5" />
          </div>
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="text-base font-bold text-text-primary">Classroom Face Detection &amp; Identification Review</h2>
              <StatusPill variant="info" label="PHASE 2 · YOLO FACE" />
              {idStatusLoading ? (
                <StatusPill variant="neutral" label="PHASE 3B · CHECKING" />
              ) : idStatus?.identification_enabled ? (
                idStatus.calibration_status === 'CALIBRATED' ? (
                  <StatusPill variant="success" label="PHASE 3B · CALIBRATED REVIEW" />
                ) : (
                  <StatusPill variant="warning" label="PHASE 3B · PROVISIONAL REVIEW" />
                )
              ) : (
                <StatusPill variant="warning" label="PHASE 3B · DISABLED BY FLAG" />
              )}
            </div>
            <p className="text-xs text-text-muted mt-0.5">
              Detect classroom faces (Phase 2) and, when enabled on live sessions, inspect 1:N student proposals (Phase 3B) without modifying attendance automatically.
            </p>
          </div>
        </div>

        <div className="flex items-center gap-2 shrink-0">
          <Button
            variant={sourceMode === 'upload' ? 'primary' : 'secondary'}
            size="sm"
            leftIcon={<Upload className="w-3.5 h-3.5" />}
            onClick={() => setSourceMode('upload')}
            disabled={isDetecting || isIdentifying}
          >
            Upload Photo
          </Button>
          <Button
            variant={sourceMode === 'camera' ? 'primary' : 'secondary'}
            size="sm"
            leftIcon={<Camera className="w-3.5 h-3.5" />}
            onClick={() => setSourceMode('camera')}
            disabled={isDetecting || isIdentifying}
          >
            Camera Snapshot
          </Button>
        </div>
      </div>

      {/* Phase 3B Readiness & Authorization Status Banner */}
      <div
        className={`p-3.5 rounded-xl border text-xs flex flex-col sm:flex-row sm:items-center justify-between gap-2 ${
          idStatus?.identification_enabled
            ? 'bg-teal/10 border-teal/25 text-text-primary'
            : 'bg-amber-500/10 border-amber-500/25 text-text-primary'
        }`}
      >
        <div className="flex items-start gap-2.5">
          {idStatus?.identification_enabled ? (
            <ShieldCheck className="w-4 h-4 text-teal shrink-0 mt-0.5" />
          ) : (
            <ShieldAlert className="w-4 h-4 text-amber-800 shrink-0 mt-0.5" />
          )}
          <div className="space-y-0.5">
            <p className="font-semibold">
              {idStatusLoading
                ? 'Checking classroom student identification engine...'
                : idStatus?.status_message ??
                  'Phase 3B identification status unavailable; Phase 2 face detection remains operational.'}
            </p>
            <p className="text-[11px] text-text-muted">
              {sessionId ? (
                <>
                  Target session: <span className="font-semibold text-text-primary">{subjectCode ?? 'Selected class'}</span> · Section{' '}
                  <span className="font-semibold text-text-primary">{sectionName ?? '—'}</span> · State{' '}
                  <span className="font-semibold text-text-primary">
                    {isFinalized ? 'FINALIZED (Locked)' : sessionStatus ?? 'UNKNOWN'}
                  </span>
                </>
              ) : (
                'No class session selected above. Select an active IN_PROGRESS session to associate Phase 3B review.'
              )}
            </p>
          </div>
        </div>
        {idStatus && (
          <div className="flex items-center gap-2 text-[11px] font-mono text-text-muted shrink-0">
            <span>YOLO:{idStatus.yolo_detector_ready ? 'OK' : 'OFF'}</span>
            <span>·</span>
            <span>YuNet:{idStatus.yunet_detector_ready ? 'OK' : 'OFF'}</span>
            <span>·</span>
            <span>ArcFace:{idStatus.arcface_embedder_ready ? 'OK' : 'OFF'}</span>
          </div>
        )}
      </div>

      {/* Input Controls */}
      {sourceMode === 'upload' ? (
        <div className="flex flex-col md:flex-row md:items-center justify-between gap-4 p-4 rounded-xl bg-surface-raised border border-glass-border">
          <div className="space-y-1">
            <label htmlFor="classroom-photo-input" className="text-xs font-semibold text-text-primary block">
              Select Classroom Group Photograph (JPEG, PNG, or WebP · Max 10 MB)
            </label>
            <input
              ref={fileInputRef}
              id="classroom-photo-input"
              type="file"
              accept="image/jpeg,image/png,image/webp"
              onChange={handleFileChange}
              disabled={isDetecting || isIdentifying}
              className="text-xs text-text-secondary file:mr-3 file:py-1.5 file:px-3 file:rounded-lg file:border file:border-glass-border file:text-xs file:font-semibold file:bg-teal/15 file:text-teal hover:file:bg-teal/25 cursor-pointer"
            />
          </div>

          <div className="flex items-center gap-3 shrink-0">
            <div className="text-xs text-text-muted">
              <span className="block text-[11px]">YOLO Confidence Threshold: {Math.round(confidenceThreshold * 100)}%</span>
              <input
                type="range"
                min={0.25}
                max={0.85}
                step={0.05}
                value={confidenceThreshold}
                onChange={(e) => setConfidenceThreshold(Number(e.target.value))}
                disabled={isDetecting || isIdentifying}
                className="w-36 accent-teal cursor-pointer"
              />
            </div>
          </div>
        </div>
      ) : (
        <div className="rounded-xl overflow-hidden border border-glass-border">
          <CameraCapture
            mode="preview"
            title="Classroom Snapshot Capture"
            description="Capture a live snapshot of the classroom. No attendance record is mutated automatically."
            onCapture={handleCameraCapture}
            onClearCapture={handleClear}
            initialImage={capturedDataUrl}
          />
        </div>
      )}

      {/* Action Buttons Row */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2 text-xs text-text-muted">
          <Sparkles className="w-3.5 h-3.5 text-teal" />
          <span>
            Phase 2 runs standalone YOLO face localization. Phase 3B uses server-pinned thresholds on live active sessions.
          </span>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {(previewUrl || result || idResult) && (
            <Button
              variant="secondary"
              size="sm"
              leftIcon={<RotateCcw className="w-3.5 h-3.5" />}
              onClick={handleClear}
              disabled={isDetecting || isIdentifying}
            >
              Clear Photo
            </Button>
          )}
          <Button
            variant="secondary"
            size="sm"
            leftIcon={<ScanFace className="w-4 h-4" />}
            isLoading={isDetecting}
            disabled={!canRunDetection}
            onClick={handleRunDetection}
          >
            {isDetecting ? 'Detecting Faces...' : 'Detect Faces (Phase 2)'}
          </Button>
          <Button
            variant="primary"
            size="sm"
            leftIcon={<Users className="w-4 h-4" />}
            isLoading={isIdentifying}
            disabled={!canRunIdentification}
            onClick={handleRunIdentification}
          >
            {isIdentifying ? 'Identifying...' : 'Identify Enrolled Students (Phase 3B)'}
          </Button>
        </div>
      </div>

      {/* Inline Eligibility Hints */}
      {!sessionLiveAndUnfinalized && (
        <p className="text-[11px] text-amber-800">
          Face detection is available only during your active, unfinalized attendance session.
        </p>
      )}
      {hasPhoto && sessionLiveAndUnfinalized && !canRunIdentification && !isIdentifying && !idStatus?.identification_enabled && (
        <p className="text-[11px] text-text-muted">
          Identify button is locked while BIOMETRIC_IDENTIFICATION_ENABLED=false on the server.
        </p>
      )}

      {/* Error Banners */}
      {errorMessage && (
        <div className="p-3.5 rounded-xl bg-rose-500/10 border border-rose-500/25 text-rose-800 text-xs flex items-center gap-2.5">
          <AlertCircle className="w-4 h-4 shrink-0" />
          <span>{errorMessage}</span>
        </div>
      )}
      {idError && (
        <div className="p-3.5 rounded-xl bg-rose-500/10 border border-rose-500/25 text-rose-800 text-xs flex items-center gap-2.5">
          <AlertCircle className="w-4 h-4 shrink-0" />
          <span>{idError}</span>
        </div>
      )}

      {/* Phase 3B Calibration Warning Banner + Summary */}
      {idResult && (
        <div className="space-y-4">
          <div
            className={`p-3.5 rounded-xl border text-xs flex items-start gap-2.5 ${
              idResult.calibration_status === 'PROVISIONAL_UNVALIDATED'
                ? 'bg-amber-500/10 border-amber-500/30 text-amber-900'
                : 'bg-emerald-500/10 border-emerald-500/30 text-emerald-900'
            }`}
          >
            {idResult.calibration_status === 'PROVISIONAL_UNVALIDATED' ? (
              <AlertTriangle className="w-4 h-4 text-amber-800 shrink-0 mt-0.5" />
            ) : (
              <CheckCircle2 className="w-4 h-4 text-emerald-700 shrink-0 mt-0.5" />
            )}
            <div className="space-y-0.5">
              <p className="font-semibold">
                Calibration Mode: {idResult.calibration_status} · Attendance Modified: {String(idResult.attendance_modified)}
              </p>
              <p className="opacity-95">{idResult.note}</p>
            </div>
          </div>

          <div className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-8 gap-2.5">
            {[
              { label: 'Enrolled', value: idResult.summary.total_enrolled },
              { label: 'Consented', value: idResult.summary.registered_consented_count },
              { label: 'Detected', value: idResult.summary.detected_faces_count },
              { label: 'Aligned', value: idResult.summary.aligned_faces_count },
              { label: 'Matched', value: idResult.summary.matched_count, tone: 'text-emerald-700' },
              { label: 'Uncertain', value: idResult.summary.uncertain_count, tone: 'text-amber-800' },
              { label: 'Unknown', value: idResult.summary.unknown_count, tone: 'text-text-muted' },
              { label: 'Latency', value: `${idResult.processing_time_ms.toFixed(0)} ms` },
            ].map((kpi) => (
              <div key={kpi.label} className="p-3 rounded-xl bg-surface-raised border border-glass-border">
                <span className="text-[10px] uppercase tracking-wider text-text-muted block">{kpi.label}</span>
                <span className={`text-lg font-extrabold mt-0.5 block ${kpi.tone ?? 'text-text-primary'}`}>
                  {kpi.value}
                </span>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Phase 2 Standalone Summary Bar (shown when idResult isn't overriding) */}
      {result && !idResult && (
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
          <div className="p-3 rounded-xl bg-surface-raised border border-glass-border">
            <span className="text-[11px] text-text-muted block">Detected Faces</span>
            <span className="text-xl font-extrabold text-teal mt-0.5 block">
              {result.detected_faces_count}
            </span>
          </div>
          <div className="p-3 rounded-xl bg-surface-raised border border-glass-border">
            <span className="text-[11px] text-text-muted block">Inference Time</span>
            <span className="text-xl font-extrabold text-text-primary mt-0.5 block">
              {result.processing_time_ms.toFixed(1)} ms
            </span>
          </div>
          <div className="p-3 rounded-xl bg-surface-raised border border-glass-border">
            <span className="text-[11px] text-text-muted block">Detector Model</span>
            <span className="text-xs font-bold text-text-primary mt-1 block truncate" title={result.model_name}>
              {result.model_name}
            </span>
          </div>
          <div className="p-3 rounded-xl bg-surface-raised border border-glass-border">
            <span className="text-[11px] text-text-muted block">Resolution</span>
            <span className="text-sm font-bold text-text-primary mt-1 block">
              {result.image_width} × {result.image_height} px
            </span>
          </div>
        </div>
      )}

      {/* Annotated Image + Phase 3B / Phase 2 Inspection Grid */}
      {previewUrl && (
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
          {/* Original Image with Normalized Bounding Box Overlays */}
          <div className="lg:col-span-7 space-y-2">
            <div className="flex items-center justify-between text-xs text-text-muted">
              <span>
                {idResult
                  ? 'Identification Review Overlay'
                  : result
                  ? 'Annotated Classroom Frame'
                  : 'Selected Classroom Photograph Preview'}
              </span>
              {idResult ? (
                <span className="font-mono text-[11px]">{idResult.detections.length} faces evaluated</span>
              ) : result ? (
                <span className="font-mono text-[11px]">{result.detections.length} bounding boxes</span>
              ) : null}
            </div>

            <div className="relative w-full rounded-xl overflow-hidden border border-glass-border bg-canvas-bg">
              <img
                src={previewUrl}
                alt="Classroom group preview"
                className="w-full h-auto block select-none"
              />

              {/* Render Phase 3B overlay boxes when idResult exists */}
              {idResult &&
                idResult.detections.map((det) => {
                  const isActive = activeDetectionId === det.detection_id;
                  return (
                    <div
                      key={det.detection_id}
                      onMouseEnter={() => setActiveDetectionId(det.detection_id)}
                      onClick={() => setActiveDetectionId(det.detection_id)}
                      style={{
                        left: `${det.normalized_bbox.x * 100}%`,
                        top: `${det.normalized_bbox.y * 100}%`,
                        width: `${det.normalized_bbox.width * 100}%`,
                        height: `${det.normalized_bbox.height * 100}%`,
                      }}
                      className={`absolute border-2 rounded transition-all cursor-pointer pointer-events-auto ${outcomeBoxStyle(
                        det.outcome,
                        isActive
                      )}`}
                    >
                      <span
                        className={`absolute -top-5 left-0 px-1.5 py-0.5 rounded text-[10px] font-bold whitespace-nowrap shadow ${
                          det.outcome === 'MATCHED'
                            ? 'bg-emerald-500 text-slate-950'
                            : det.outcome === 'UNCERTAIN'
                            ? 'bg-amber-400 text-slate-950'
                            : 'bg-slate-600 text-white'
                        }`}
                      >
                        {det.matched_student
                          ? `${det.matched_student.roll_number} · ${(det.matched_student.similarity_score * 100).toFixed(0)}%`
                          : `${det.detection_id} · ${det.outcome}`}
                      </span>
                    </div>
                  );
                })}

              {/* Otherwise render Phase 2 overlay boxes */}
              {!idResult &&
                result &&
                result.detections.map((det) => {
                  const isActive = activeDetectionId === det.detection_id;
                  return (
                    <div
                      key={det.detection_id}
                      onMouseEnter={() => setActiveDetectionId(det.detection_id)}
                      style={{
                        left: `${det.normalized_bbox.x * 100}%`,
                        top: `${det.normalized_bbox.y * 100}%`,
                        width: `${det.normalized_bbox.width * 100}%`,
                        height: `${det.normalized_bbox.height * 100}%`,
                      }}
                      className={`absolute border-2 rounded transition-all pointer-events-auto ${
                        isActive ? 'border-amber-400 bg-amber-400/15 z-20' : 'border-teal bg-teal/5 z-10'
                      }`}
                    >
                      <span
                        className={`absolute -top-5 left-0 px-1.5 py-0.5 rounded text-[10px] font-bold whitespace-nowrap shadow ${
                          isActive ? 'bg-amber-400 text-slate-950' : 'bg-teal text-slate-950'
                        }`}
                      >
                        {det.detection_id} · {(det.confidence * 100).toFixed(0)}%
                      </span>
                    </div>
                  );
                })}
            </div>
          </div>

          {/* Right Column: Phase 3B Human-Review Candidate Panel OR Phase 2 Face Crops */}
          <div className="lg:col-span-5 space-y-3">
            {idResult ? (
              <>
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="text-xs font-semibold text-text-primary">
                    Manual Review Proposals ({filteredIdDetections.length})
                  </span>
                  <div className="flex flex-wrap gap-1">
                    {(['ALL', 'MATCHED', 'UNCERTAIN', 'UNKNOWN'] as const).map((tab) => (
                      <button
                        key={tab}
                        type="button"
                        onClick={() => setOutcomeFilter(tab)}
                        className={`px-2 py-0.5 rounded-md text-[10px] font-bold border transition-colors ${
                          outcomeFilter === tab
                            ? 'bg-teal/20 border-teal text-teal'
                            : 'bg-surface-raised border-glass-border text-text-muted hover:text-text-primary'
                        }`}
                      >
                        {tab}
                      </button>
                    ))}
                  </div>
                </div>

                <div className="grid grid-cols-1 gap-2.5 max-h-[520px] overflow-y-auto pr-1">
                  {filteredIdDetections.map((det) => {
                    const isActive = activeDetectionId === det.detection_id;
                    const confirmed = confirmedByDetId[det.detection_id];
                    const isAutoMarked =
                      idResult?.calibration_status === 'CALIBRATED' &&
                      det.outcome === 'MATCHED' &&
                      Boolean(det.matched_student) &&
                      (idResult.auto_applied_student_ids ?? []).includes(det.matched_student!.student_id);
                    const isIgnored = Boolean(ignoredByDetId[det.detection_id]);

                    return (
                      <div
                        key={det.detection_id}
                        onMouseEnter={() => setActiveDetectionId(det.detection_id)}
                        onClick={() => setActiveDetectionId(det.detection_id)}
                        className={`p-3 rounded-xl border transition-all space-y-2.5 cursor-pointer ${
                          isActive
                            ? 'border-amber-400 bg-amber-400/10'
                            : 'border-glass-border bg-surface-raised hover:border-teal/40'
                        }`}
                      >
                        <div className="flex items-start gap-3">
                          <FaceCropPreview
                            imageUrl={previewUrl}
                            bbox={det.bbox}
                            alt={`Cropped face ${det.detection_id}`}
                          />
                          <div className="flex-1 min-w-0 space-y-1">
                            <div className="flex flex-wrap items-center justify-between gap-1.5">
                              <span className="text-xs font-bold text-text-primary">{det.detection_id}</span>
                              <div className="flex items-center gap-1.5">
                                {isAutoMarked && <StatusPill variant="present" label="AUTO-MARKED PRESENT" />}
                                {!isAutoMarked && confirmed && <StatusPill variant="present" label="STAGED PRESENT" />}
                                {isIgnored && !confirmed && <StatusPill variant="neutral" label="UNCLASSIFIED" />}
                                <StatusPill variant={outcomePillVariant(det.outcome)} label={det.outcome} />
                              </div>
                            </div>
                            <div className="text-[11px] font-mono text-text-muted flex flex-wrap gap-x-2 gap-y-0.5">
                              <span>Det {(det.detection_confidence * 100).toFixed(0)}%</span>
                              <span>·</span>
                              <span>{det.alignment_status}</span>
                              {det.face_quality_score !== null && det.face_quality_score !== undefined && (
                                <>
                                  <span>·</span>
                                  <span>Sharpness var {det.face_quality_score.toFixed(1)}</span>
                                </>
                              )}
                            </div>
                            <p className="text-[11px] text-text-muted">
                              {det.outcome === 'MATCHED'
                                ? 'Verified match · '
                                : det.outcome === 'UNCERTAIN'
                                ? 'Provisional / needs review (stays UNVERIFIED unless confirmed) · '
                                : 'Unclassified face (stays UNVERIFIED, never auto-ABSENT) · '}
                              <span className="font-mono text-text-secondary">{det.reason_code}</span>
                            </p>
                          </div>
                        </div>

                        {det.matched_student && (
                          <div className="p-2.5 rounded-lg bg-emerald-500/10 border border-emerald-500/25 text-xs space-y-2">
                            <div className="flex items-center justify-between gap-2">
                              <span className="font-bold text-emerald-800">{det.matched_student.full_name}</span>
                              <span className="font-mono text-emerald-800">
                                {(det.matched_student.similarity_score * 100).toFixed(1)}%
                              </span>
                            </div>
                            <p className="text-[11px] text-text-secondary">
                              Roll {det.matched_student.roll_number} · {det.matched_student.enrollment_number}
                              {det.matched_student.margin_to_second !== null &&
                              det.matched_student.margin_to_second !== undefined
                                ? ` · Margin +${det.matched_student.margin_to_second.toFixed(3)}`
                                : ''}
                            </p>
                            <div className="flex flex-wrap gap-1.5">
                              {isAutoMarked ? (
                                <span className="inline-flex items-center gap-1 text-[11px] font-semibold text-emerald-800">
                                  <CheckCircle2 className="w-3.5 h-3.5" />
                                  Automatically marked PRESENT in roster
                                </span>
                              ) : (
                                <>
                                  <Button
                                    variant={confirmed?.student_id === det.matched_student.student_id ? 'primary' : 'secondary'}
                                    size="sm"
                                    onClick={(e) => {
                                      e.stopPropagation();
                                      const ms = det.matched_student!;
                                      const owner = confirmedStudentOwners.get(ms.student_id);
                                      if (isFinalized || presentRosterIds.has(ms.student_id) || (owner && owner !== det.detection_id)) return;
                                      handleSelectCandidate(det, ms.student_id, ms.similarity_score, false);
                                    }}
                                    disabled={
                                      isFinalized ||
                                      presentRosterIds.has(det.matched_student.student_id) ||
                                      (Boolean(confirmedStudentOwners.get(det.matched_student.student_id)) &&
                                        confirmedStudentOwners.get(det.matched_student.student_id) !== det.detection_id)
                                    }
                                  >
                                    {presentRosterIds.has(det.matched_student.student_id)
                                      ? 'Already PRESENT ✓'
                                      : confirmed?.student_id === det.matched_student.student_id
                                      ? 'Confirmed PRESENT ✓'
                                      : 'Confirm Match (PRESENT)'}
                                  </Button>
                                  {confirmed?.student_id === det.matched_student.student_id && (
                                    <Button
                                      variant="ghost"
                                      size="sm"
                                      onClick={(e) => {
                                        e.stopPropagation();
                                        handleClearDetectionChoice(det.detection_id, true);
                                      }}
                                    >
                                      Leave Unclassified
                                    </Button>
                                  )}
                                </>
                              )}
                            </div>
                          </div>
                        )}

                        {det.candidates.length > 0 && (
                          <div className="space-y-1">
                            <span className="text-[10px] uppercase tracking-wider text-text-muted block">
                              Consented Candidates (Select to confirm PRESENT)
                            </span>
                            {det.candidates.map((cand) => {
                              const picked = confirmed?.student_id === cand.student_id;
                              const otherOwner = confirmedStudentOwners.get(cand.student_id);
                              const takenElsewhere = Boolean(otherOwner && otherOwner !== det.detection_id);
                              const alreadyPresent = presentRosterIds.has(cand.student_id);
                              return (
                                <button
                                  key={cand.student_id}
                                  type="button"
                                  disabled={isFinalized || takenElsewhere || alreadyPresent}
                                  onClick={(e) => {
                                    e.stopPropagation();
                                    if (isFinalized || alreadyPresent) return;
                                    if (picked) {
                                      handleClearDetectionChoice(det.detection_id, true);
                                    } else {
                                      handleSelectCandidate(
                                        det,
                                        cand.student_id,
                                        cand.similarity_score,
                                        det.matched_student?.student_id !== cand.student_id
                                      );
                                    }
                                  }}
                                  className={`w-full text-left px-2.5 py-1.5 rounded-lg border text-[11px] flex items-center justify-between transition-colors disabled:opacity-50 disabled:cursor-not-allowed ${
                                    picked
                                      ? 'border-teal bg-teal/15 text-text-primary font-semibold'
                                      : 'border-glass-border bg-canvas-bg/40 text-text-secondary hover:border-teal/40'
                                  }`}
                                >
                                  <span className="truncate">
                                    {cand.full_name} ({cand.roll_number})
                                    {alreadyPresent
                                      ? ' · Already PRESENT'
                                      : takenElsewhere
                                      ? ` · picked on ${otherOwner}`
                                      : ''}
                                  </span>
                                  <span className="font-mono ml-2 shrink-0">
                                    {(cand.similarity_score * 100).toFixed(1)}%
                                  </span>
                                </button>
                              );
                            })}
                          </div>
                        )}

                        {det.candidates.length === 0 && (
                          <div className="space-y-1.5">
                            <div className="flex items-center gap-1.5 text-[11px] text-text-muted">
                              <HelpCircle className="w-3.5 h-3.5 shrink-0" />
                              <span>Unclassified face — unmatched students stay UNVERIFIED unless assigned.</span>
                            </div>
                            {rosterRecords.length > 0 && (
                              <div onClick={(e) => e.stopPropagation()} className="flex items-center gap-2">
                                <select
                                  aria-label={`Assign roster student for ${det.detection_id}`}
                                  value={confirmed?.student_id ?? ''}
                                  disabled={isFinalized}
                                  onChange={(e) => {
                                    const sid = e.target.value;
                                    if (!sid) {
                                      handleClearDetectionChoice(det.detection_id, true);
                                    } else {
                                      handleSelectCandidate(det, sid, null, true);
                                    }
                                  }}
                                  className="flex-1 h-8 bg-surface-deep text-text-primary text-[11px] rounded-lg border border-input-border px-2 focus-ring disabled:opacity-50"
                                >
                                  <option value="">Leave Unclassified (do not mark ABSENT)</option>
                                  {rosterRecords.map((rec) => {
                                    const otherOwner = confirmedStudentOwners.get(rec.student_id);
                                    const taken = Boolean(otherOwner && otherOwner !== det.detection_id);
                                    const alreadyPresent = rec.status === 'PRESENT';
                                    return (
                                      <option key={rec.student_id} value={rec.student_id} disabled={taken || alreadyPresent}>
                                        {rec.roll_number} · {rec.student_name} ({rec.status})
                                      </option>
                                    );
                                  })}
                                </select>
                              </div>
                            )}
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>

                {/* Review Summary & Apply Action Bar */}
                <div className="p-3.5 rounded-xl bg-surface-raised border border-glass-border space-y-2.5 text-xs">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="font-semibold text-text-primary">
                      Staged for PRESENT: {confirmedEntries.length} student{confirmedEntries.length === 1 ? '' : 's'}
                    </span>
                    <span className="text-[11px] text-text-muted">
                      Unmatched students remain UNVERIFIED · Never auto-marked ABSENT
                    </span>
                  </div>

                  {applyError && (
                    <div role="alert" className="p-2.5 rounded-lg bg-rose-500/10 border border-rose-500/25 text-rose-800 text-[11px]">
                      {applyError}
                    </div>
                  )}

                  {applyResult && (
                    <div className="p-2.5 rounded-lg bg-emerald-500/10 border border-emerald-500/25 text-emerald-900 text-[11px] space-y-0.5">
                      <p className="font-semibold">
                        Applied {applyResult.applied_count} confirmed record{applyResult.applied_count === 1 ? '' : 's'} as PRESENT ({applyResult.unchanged_present_count} unchanged).
                      </p>
                      <p>
                        Roster now: {applyResult.present_count} PRESENT · {applyResult.remaining_unverified_count} UNVERIFIED · Auto-ABSENT: {String(applyResult.absent_auto_marked)}
                      </p>
                    </div>
                  )}

                  <Button
                    variant="primary"
                    size="sm"
                    isLoading={isApplying}
                    disabled={!sessionId || isFinalized || confirmedEntries.length === 0 || isApplying}
                    onClick={handleApplyToRoster}
                    leftIcon={<CheckCircle2 className="w-4 h-4" />}
                    className="w-full justify-center"
                  >
                    {isApplying
                      ? 'Applying to Roster...'
                      : `Apply Reviewed Matches to Roster (${confirmedEntries.length})`}
                  </Button>
                </div>
              </>
            ) : (
              <>
                <div className="flex items-center justify-between text-xs text-text-muted">
                  <span>Cropped Face Previews (Phase 2)</span>
                  {result && <span>{result.detections.length} crops</span>}
                </div>

                {!result ? (
                  <div className="p-6 rounded-xl border border-dashed border-glass-border bg-surface-raised text-center text-xs text-text-muted">
                    Click <strong>Detect Faces (Phase 2)</strong> to localize faces, or{' '}
                    <strong>Identify Enrolled Students (Phase 3B)</strong> when enabled on a live session.
                  </div>
                ) : result.detections.length === 0 ? (
                  <div className="p-6 rounded-xl border border-amber-500/25 bg-amber-500/10 text-center text-xs text-amber-900">
                    No faces exceeded {Math.round(confidenceThreshold * 100)}% confidence. Try lowering the threshold or using a clearer classroom photo.
                  </div>
                ) : (
                  <div className="grid grid-cols-2 sm:grid-cols-3 gap-2.5 max-h-[420px] overflow-y-auto pr-1">
                    {result.detections.map((det) => {
                      const isActive = activeDetectionId === det.detection_id;
                      return (
                        <div
                          key={det.crop_ref}
                          onMouseEnter={() => setActiveDetectionId(det.detection_id)}
                          className={`p-2 rounded-xl border transition-all cursor-pointer ${
                            isActive
                              ? 'border-amber-400 bg-amber-400/10'
                              : 'border-glass-border bg-surface-raised hover:border-teal/40'
                          }`}
                        >
                          <img
                            src={det.crop_data_url}
                            alt={det.detection_id}
                            className="w-full aspect-square object-cover rounded-lg border border-glass-border mb-1.5"
                          />
                          <div className="flex items-center justify-between text-[11px]">
                            <span className="font-semibold text-text-primary">{det.detection_id}</span>
                            <span className="text-teal font-bold">{(det.confidence * 100).toFixed(0)}%</span>
                          </div>
                          <span className="text-[10px] text-text-muted block">
                            {det.crop_width}×{det.crop_height}px
                          </span>
                        </div>
                      );
                    })}
                  </div>
                )}
              </>
            )}
          </div>
        </div>
      )}
    </SurfacePanel>
  );
};
