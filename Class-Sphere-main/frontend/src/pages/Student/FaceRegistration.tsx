import React, { useState, useEffect, useCallback, useRef } from 'react';
import {
  Camera,
  CheckCircle2,
  ShieldCheck,
  Trash2,
  Upload,
  AlertCircle,
  Info,
  RefreshCw,
  Lock,
  UserCheck,
} from 'lucide-react';
import { PageHeader } from '../../components/ui/PageHeader';
import { SurfacePanel } from '../../components/ui/SurfacePanel';
import { StatusPill } from '../../components/ui/StatusPill';
import { Button } from '../../components/ui/Button';
import { CameraCapture } from '../../components/camera/CameraCapture';
import { faceRegistrationApi } from '../../services/api';
import { FaceRegistrationStatusResponse } from '../../types';

async function dataUrlToBlob(dataUrl: string): Promise<Blob> {
  const response = await fetch(dataUrl);
  return response.blob();
}

export const FaceRegistration: React.FC = () => {
  const [statusData, setStatusData] = useState<FaceRegistrationStatusResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [loadError, setLoadError] = useState<string | null>(null);

  const [consentAccepted, setConsentAccepted] = useState<boolean>(false);
  const [capturedDataUrl, setCapturedDataUrl] = useState<string | null>(null);
  const [uploadedFile, setUploadedFile] = useState<File | null>(null);
  const [uploadedPreviewUrl, setUploadedPreviewUrl] = useState<string | null>(null);

  const [isSubmitting, setIsSubmitting] = useState<boolean>(false);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [successMessage, setSuccessMessage] = useState<string | null>(null);

  const [confirmDeleteOpen, setConfirmDeleteOpen] = useState<boolean>(false);
  const [isDeleting, setIsDeleting] = useState<boolean>(false);

  const fileInputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    document.title = 'Face Registration · ClassSphere';
  }, []);

  const fetchStatus = useCallback(async () => {
    try {
      setLoading(true);
      setLoadError(null);
      const data = await faceRegistrationApi.getStatus();
      setStatusData(data);
      setConsentAccepted(Boolean(data.consent_granted));
    } catch (err: any) {
      setLoadError(
        err?.response?.data?.error?.message ||
          err?.message ||
          'Unable to load face registration status.'
      );
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    fetchStatus();
  }, [fetchStatus]);

  useEffect(() => {
    return () => {
      if (uploadedPreviewUrl) {
        URL.revokeObjectURL(uploadedPreviewUrl);
      }
    };
  }, [uploadedPreviewUrl]);

  const handleCameraCapture = (dataUrl: string) => {
    if (uploadedPreviewUrl) {
      URL.revokeObjectURL(uploadedPreviewUrl);
      setUploadedPreviewUrl(null);
    }
    setUploadedFile(null);
    setCapturedDataUrl(dataUrl);
    setSubmitError(null);
    setSuccessMessage(null);
  };

  const handleClearCameraCapture = () => {
    setCapturedDataUrl(null);
    setSubmitError(null);
  };

  const handleFileSelect = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    if (uploadedPreviewUrl) {
      URL.revokeObjectURL(uploadedPreviewUrl);
    }
    setCapturedDataUrl(null);
    setUploadedFile(file);
    setUploadedPreviewUrl(URL.createObjectURL(file));
    setSubmitError(null);
    setSuccessMessage(null);
  };

  const clearSelectedImage = () => {
    if (uploadedPreviewUrl) {
      URL.revokeObjectURL(uploadedPreviewUrl);
      setUploadedPreviewUrl(null);
    }
    setUploadedFile(null);
    setCapturedDataUrl(null);
    if (fileInputRef.current) {
      fileInputRef.current.value = '';
    }
  };

  const handleRegisterSubmit = async () => {
    if (isSubmitting) return;
    if (!consentAccepted) {
      setSubmitError('Please review and accept the biometric consent notice before registering.');
      return;
    }
    if (!capturedDataUrl && !uploadedFile) {
      setSubmitError('Please capture a clear face photograph or upload an image first.');
      return;
    }

    try {
      setIsSubmitting(true);
      setSubmitError(null);
      setSuccessMessage(null);

      const imageBlob: Blob = uploadedFile
        ? uploadedFile
        : await dataUrlToBlob(capturedDataUrl as string);

      const consentVersion = statusData?.consent_version || '2026-phase1-v1';
      const updated = await faceRegistrationApi.registerFace(
        imageBlob,
        consentAccepted,
        consentVersion
      );
      setStatusData(updated);
      clearSelectedImage();
      setSuccessMessage(
        'Your facial embedding has been encrypted and linked to your Student ID. The captured photo was processed in memory and discarded.'
      );
    } catch (err: any) {
      setSubmitError(
        err?.response?.data?.error?.message ||
          err?.message ||
          'Face registration failed. Please ensure your face is clearly lit and centered.'
      );
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleDeleteBiometricData = async () => {
    if (isDeleting) return;
    try {
      setIsDeleting(true);
      setSubmitError(null);
      setSuccessMessage(null);
      const res = await faceRegistrationApi.deleteRegistration();
      setConfirmDeleteOpen(false);
      setConsentAccepted(false);
      clearSelectedImage();
      await fetchStatus();
      setSuccessMessage(res.message);
    } catch (err: any) {
      setSubmitError(
        err?.response?.data?.error?.message ||
          err?.message ||
          'Failed to delete stored biometric registration.'
      );
    } finally {
      setIsDeleting(false);
    }
  };

  const hasImageReady = Boolean(capturedDataUrl || uploadedFile);
  const isRegistered = Boolean(statusData?.is_registered);
  const isInitialLoading = loading && !statusData;
  const headerBadgeVariant = isInitialLoading
    ? 'neutral'
    : loadError && !statusData
    ? 'warning'
    : isRegistered
    ? 'present'
    : 'neutral';
  const headerBadgeLabel = isInitialLoading
    ? 'CHECKING STATUS...'
    : loadError && !statusData
    ? 'STATUS UNAVAILABLE'
    : isRegistered
    ? 'FACE REGISTERED'
    : 'NOT REGISTERED';

  return (
    <div className="space-y-6 animate-in fade-in duration-300">
      <PageHeader
        title="Student Face Registration"
        subtitle="Phase 1 Biometric Enrollment · OpenCV Alignment + ArcFace Encrypted Vector"
        badge={
          <StatusPill
            variant={headerBadgeVariant}
            label={headerBadgeLabel}
          />
        }
        actions={
          <Button
            variant="secondary"
            size="sm"
            onClick={fetchStatus}
            disabled={loading}
            leftIcon={<RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />}
          >
            Refresh Status
          </Button>
        }
      />

      {loadError && (
        <SurfacePanel variant="deep" className="p-4 border-rose-500/30 bg-rose-500/5">
          <div className="flex items-start gap-3 text-xs text-rose-700">
            <AlertCircle className="w-4 h-4 shrink-0 mt-0.5" />
            <div className="space-y-1">
              <p className="font-semibold">Unable to load registration record</p>
              <p>{loadError}</p>
            </div>
          </div>
        </SurfacePanel>
      )}

      {successMessage && (
        <div
          role="status"
          className="p-4 rounded-xl bg-emerald-500/10 border border-emerald-500/30 text-emerald-900 text-xs flex items-start gap-3"
        >
          <CheckCircle2 className="w-4 h-4 text-emerald-700 shrink-0 mt-0.5" />
          <span className="leading-relaxed">{successMessage}</span>
        </div>
      )}

      {submitError && (
        <div
          role="alert"
          className="p-4 rounded-xl bg-rose-500/10 border border-rose-500/30 text-rose-800 text-xs flex items-start gap-3"
        >
          <AlertCircle className="w-4 h-4 text-rose-700 shrink-0 mt-0.5" />
          <span className="leading-relaxed">{submitError}</span>
        </div>
      )}

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-6">
        {/* Left Column: Status, Consent & Privacy Controls */}
        <div className="lg:col-span-5 space-y-5">
          {/* Registration Status Card */}
          <SurfacePanel variant="deep" className="p-5 space-y-4">
            <div className="flex items-center justify-between">
              <h3 className="text-sm font-semibold text-text-primary flex items-center gap-2">
                <UserCheck className="w-4 h-4 text-teal" />
                <span>Enrollment Status</span>
              </h3>
              <span
                className={`px-2.5 py-0.5 rounded-full text-[11px] font-mono font-semibold border ${
                  isRegistered
                    ? 'bg-emerald-500/10 text-emerald-800 border-emerald-500/30'
                    : 'bg-surface-raised text-text-secondary border-glass-border'
                }`}
              >
                {statusData?.status || (loading ? 'LOADING...' : 'NOT_REGISTERED')}
              </span>
            </div>

            {statusData && (
              <div className="space-y-2.5 text-xs">
                <div className="flex items-center justify-between py-1.5 border-b border-glass-border">
                  <span className="text-text-muted">Student</span>
                  <span className="font-semibold text-text-primary">{statusData.full_name}</span>
                </div>
                <div className="flex items-center justify-between py-1.5 border-b border-glass-border">
                  <span className="text-text-muted">Roll / Enrollment</span>
                  <span className="font-mono text-text-primary">
                    {statusData.roll_number} · {statusData.enrollment_number}
                  </span>
                </div>
                <div className="flex items-center justify-between py-1.5 border-b border-glass-border">
                  <span className="text-text-muted">Section</span>
                  <span className="font-mono text-text-primary">{statusData.section_name}</span>
                </div>
                <div className="flex items-center justify-between py-1.5 border-b border-glass-border">
                  <span className="text-text-muted">Embedding Status</span>
                  <span className="font-mono text-teal">
                    {isRegistered
                      ? `${statusData.embedding_dim || 512}-dim AES-256-GCM Encrypted`
                      : 'None stored'}
                  </span>
                </div>
                {isRegistered && statusData.face_quality_score !== null && statusData.face_quality_score !== undefined && (
                  <div className="flex items-center justify-between py-1.5 border-b border-glass-border">
                    <span className="text-text-muted">Capture Quality Score</span>
                    <span className="font-mono font-semibold text-text-primary">
                      {(statusData.face_quality_score * 100).toFixed(1)}%
                    </span>
                  </div>
                )}
                {isRegistered && statusData.updated_at && (
                  <div className="flex items-center justify-between py-1.5">
                    <span className="text-text-muted">Last Updated</span>
                    <span className="font-mono text-text-secondary">
                      {new Date(statusData.updated_at).toLocaleString()}
                    </span>
                  </div>
                )}
              </div>
            )}

            {isRegistered && (
              <div className="pt-2 border-t border-glass-border space-y-3">
                {!confirmDeleteOpen ? (
                  <Button
                    variant="secondary"
                    size="sm"
                    className="w-full text-rose-700 border-rose-500/30 hover:bg-rose-500/10"
                    onClick={() => setConfirmDeleteOpen(true)}
                    leftIcon={<Trash2 className="w-3.5 h-3.5" />}
                  >
                    Delete My Biometric Data
                  </Button>
                ) : (
                  <div className="p-3 rounded-xl bg-rose-500/10 border border-rose-500/25 space-y-2.5">
                    <p className="text-[11px] text-rose-900 leading-relaxed">
                      Permanently delete your encrypted facial embedding? You can still mark attendance
                      via manual faculty verification or re-register later.
                    </p>
                    <div className="flex items-center gap-2">
                      <Button
                        variant="ghost"
                        size="sm"
                        onClick={() => setConfirmDeleteOpen(false)}
                        disabled={isDeleting}
                      >
                        Cancel
                      </Button>
                      <Button
                        variant="primary"
                        size="sm"
                        className="bg-rose-700 hover:bg-rose-800 text-white"
                        onClick={handleDeleteBiometricData}
                        isLoading={isDeleting}
                      >
                        Confirm Delete
                      </Button>
                    </div>
                  </div>
                )}
              </div>
            )}
          </SurfacePanel>

          {/* Explicit Biometric Consent & Privacy Notice */}
          <SurfacePanel variant="deep" className="p-5 space-y-4">
            <div className="flex items-start gap-2.5">
              <div className="w-8 h-8 rounded-lg bg-teal/15 text-teal flex items-center justify-center shrink-0">
                <ShieldCheck className="w-4 h-4" />
              </div>
              <div>
                <h3 className="text-sm font-semibold text-text-primary">
                  Biometric Privacy & Consent
                </h3>
                <p className="text-[11px] text-text-muted mt-0.5">
                  Consent version: {statusData?.consent_version || '2026-phase1-v1'}
                </p>
              </div>
            </div>

            <ul className="space-y-2 text-xs text-text-secondary leading-relaxed">
              <li className="flex items-start gap-2">
                <Lock className="w-3.5 h-3.5 text-teal shrink-0 mt-0.5" />
                <span>
                  OpenCV aligns your face in memory and ArcFace computes a 512-dimensional vector,
                  encrypted with AES-256-GCM and linked to your Student ID.
                </span>
              </li>
              <li className="flex items-start gap-2">
                <Info className="w-3.5 h-3.5 text-teal shrink-0 mt-0.5" />
                <span>
                  Raw photographs are discarded immediately after processing and are never saved to
                  disk or returned by student APIs.
                </span>
              </li>
              <li className="flex items-start gap-2">
                <CheckCircle2 className="w-3.5 h-3.5 text-teal shrink-0 mt-0.5" />
                <span>
                  Participation is optional: students who decline or delete biometric data retain full
                  access to manual faculty attendance verification.
                </span>
              </li>
            </ul>

            <label className="flex items-start gap-2.5 p-3 rounded-xl bg-surface-raised border border-glass-border cursor-pointer select-none">
              <input
                type="checkbox"
                checked={consentAccepted}
                onChange={(e) => {
                  setConsentAccepted(e.target.checked);
                  if (e.target.checked) setSubmitError(null);
                }}
                className="mt-0.5 w-4 h-4 rounded border-glass-border text-teal focus-ring"
              />
              <span className="text-xs text-text-primary leading-snug">
                I explicitly consent to biometric face alignment and encrypted ArcFace embedding
                storage for ClassSphere attendance verification.
              </span>
            </label>
          </SurfacePanel>
        </div>

        {/* Right Column: Live Camera Capture & Registration Submission */}
        <div className="lg:col-span-7 space-y-4">
          <CameraCapture
            mode="registration"
            title={isRegistered ? 'Update Facial Registration' : 'Capture Face Photograph'}
            description="Look directly at the camera in even front lighting with only your face in the frame."
            onCapture={handleCameraCapture}
            onClearCapture={handleClearCameraCapture}
          />

          {/* Optional File Upload Fallback + Submit Action */}
          <SurfacePanel variant="deep" className="p-5 space-y-4">
            <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
              <div>
                <h4 className="text-xs font-semibold text-text-primary">
                  {hasImageReady
                    ? 'Face photograph ready for verification'
                    : 'No photograph captured yet'}
                </h4>
                <p className="text-[11px] text-text-muted mt-0.5">
                  {uploadedFile
                    ? `Selected file: ${uploadedFile.name}`
                    : capturedDataUrl
                    ? 'Captured from browser camera. Click Register Face to extract and encrypt your embedding.'
                    : 'Capture via camera above, or select a clear front-facing JPEG/PNG photo.'}
                </p>
              </div>

              <div className="flex items-center gap-2 shrink-0">
                <input
                  ref={fileInputRef}
                  type="file"
                  accept="image/jpeg,image/png"
                  onChange={handleFileSelect}
                  className="hidden"
                  aria-label="Upload front-facing face photograph"
                />
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={() => fileInputRef.current?.click()}
                  disabled={isSubmitting}
                  leftIcon={<Upload className="w-3.5 h-3.5" />}
                >
                  Upload Photo
                </Button>
                <Button
                  variant="primary"
                  size="sm"
                  onClick={handleRegisterSubmit}
                  disabled={!consentAccepted || !hasImageReady || isSubmitting}
                  isLoading={isSubmitting}
                  leftIcon={<Camera className="w-3.5 h-3.5" />}
                >
                  {isRegistered ? 'Re-register Face' : 'Register Face'}
                </Button>
              </div>
            </div>

            {uploadedPreviewUrl && (
              <div className="pt-2 border-t border-glass-border flex items-center justify-between gap-3">
                <div className="flex items-center gap-3">
                  <img
                    src={uploadedPreviewUrl}
                    alt="Selected face preview"
                    className="w-14 h-14 rounded-lg object-cover border border-glass-border"
                  />
                  <div className="text-xs">
                    <p className="font-medium text-text-primary">Uploaded preview (in-memory only)</p>
                    <p className="text-[11px] text-text-muted">Discarded immediately after enrollment</p>
                  </div>
                </div>
                <Button variant="ghost" size="sm" onClick={clearSelectedImage} disabled={isSubmitting}>
                  Clear
                </Button>
              </div>
            )}
          </SurfacePanel>
        </div>
      </div>
    </div>
  );
};
