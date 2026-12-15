import React, { useEffect, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { Camera, CheckCircle2, AlertCircle, Clock, FileText, Lock, Play, RotateCcw, ShieldCheck } from 'lucide-react';
import { PageHeader } from '../../components/ui/PageHeader';
import { SurfacePanel } from '../../components/ui/SurfacePanel';
import { StatusPill, StatusVariant } from '../../components/ui/StatusPill';
import { Button } from '../../components/ui/Button';
import { LoadingState } from '../../components/ui/LoadingState';
import { ErrorState } from '../../components/ui/ErrorState';
import { EmptyState } from '../../components/ui/EmptyState';
import { CameraCapture } from '../../components/camera/CameraCapture';
import { ClassroomFaceDetectionPanel } from '../../components/camera/ClassroomFaceDetectionPanel';
import { DisputeQueuePanel } from '../../components/attendance/DisputeQueuePanel';
import { attendanceApi, facultyApi, AttendanceStatus } from '../../services/api';
import { DisputeSummaryCounts } from '../../types';
import { useApiQuery } from '../../hooks/useApiQuery';

const statusVariant = (status: string): StatusVariant => {
  if (status === 'PRESENT') return 'present';
  if (status === 'LATE') return 'late';
  if (status === 'ABSENT') return 'absent';
  return 'unverified';
};

export const FacultyAttendance: React.FC = () => {
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const { data: today, refetch: refetchToday } = useApiQuery(() => facultyApi.getTodayClasses(), []);
  const { data: dashboard, refetch: refetchDashboard } = useApiQuery(() => facultyApi.getDashboard(), []);
  const { data: initialDisputes, refetch: refetchDisputeSummary } = useApiQuery(
    () => facultyApi.getDisputes({ limit: 1 }),
    []
  );
  const [activeView, setActiveView] = useState<'session' | 'disputes'>('session');
  const [disputeCounts, setDisputeCounts] = useState<DisputeSummaryCounts | null>(null);
  const [sessionId, setSessionId] = useState<string>(() => searchParams.get('sessionId') ?? '');
  const [showCamera, setShowCamera] = useState<boolean>(false);
  const [overridingId, setOverridingId] = useState<string | null>(null);
  const [overrideStatus, setOverrideStatus] = useState<AttendanceStatus>('PRESENT');
  const [reason, setReason] = useState<string>('');
  const [actionError, setActionError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState<boolean>(false);
  const [startingKey, setStartingKey] = useState<string | null>(null);
  const [confirmFinalize, setConfirmFinalize] = useState<boolean>(false);

  const effectiveCounts = disputeCounts ?? initialDisputes?.counts ?? null;
  const openDisputesCount = effectiveCounts
    ? effectiveCounts.submitted + effectiveCounts.under_review
    : 0;

  const todayClasses = today?.classes ?? [];
  const startedTodayClasses = todayClasses.filter(
    (c) => c.attendance_taken || c.status === 'IN_PROGRESS' || c.status === 'COMPLETED'
  );
  const todaySessionIds = new Set(todayClasses.map((c) => c.session_id ?? c.id));
  const recentSessions = (dashboard?.attendance_trend ?? []).filter(
    (item) => !todaySessionIds.has(item.session_id)
  );

  useEffect(() => {
    const paramId = searchParams.get('sessionId');
    if (paramId && paramId !== sessionId) {
      setSessionId(paramId);
    } else if (!sessionId && startedTodayClasses.length > 0) {
      const live =
        startedTodayClasses.find((c) => c.status === 'IN_PROGRESS') ?? startedTodayClasses[0];
      setSessionId(live.session_id ?? live.id);
    }
  }, [today, sessionId, searchParams]);

  const withSession = (path: string) =>
    sessionId ? `${path}?sessionId=${encodeURIComponent(sessionId)}` : path;

  const startableSlots = today?.startable_slots ?? [];
  const unstartedClasses = todayClasses.filter(
    (c) => !c.attendance_taken && c.status !== 'COMPLETED' && c.status !== 'CANCELLED'
  );

  const selectedClass = todayClasses.find((c) => (c.session_id ?? c.id) === sessionId) ?? null;
  const selectedIsUnstartedScheduled = Boolean(
    selectedClass &&
      !selectedClass.attendance_taken &&
      selectedClass.status !== 'COMPLETED' &&
      selectedClass.status !== 'CANCELLED'
  );

  const handleStartSession = async (
    key: string,
    payload: { class_session_id?: string; timetable_slot_id?: string }
  ) => {
    setStartingKey(key);
    setActionError(null);
    try {
      const opened = await attendanceApi.startSession(payload);
      await Promise.all([refetchToday(), refetchDashboard()]);
      setSessionId(opened.class_session_id);
      setSearchParams({ sessionId: opened.class_session_id }, { replace: true });
    } catch (err: any) {
      setActionError(err?.response?.data?.error?.message ?? 'Could not start attendance session.');
    } finally {
      setStartingKey(null);
    }
  };

  const { data, loading, error, refetch } = useApiQuery(
    () => attendanceApi.getSession(sessionId),
    [sessionId],
    { enabled: Boolean(sessionId) && !selectedIsUnstartedScheduled }
  );

  const session =
    selectedIsUnstartedScheduled ||
    !sessionId ||
    Boolean(error) ||
    data?.class_session_id !== sessionId
      ? null
      : data;
  const finalized = Boolean(
    session?.status === 'FINALIZED' ||
      session?.is_finalized ||
      selectedClass?.status === 'COMPLETED'
  );
  const rawSessionStatus =
    selectedClass?.status ??
    (session?.status === 'ACTIVE' ? 'IN_PROGRESS' : session?.status);
  const records = session?.records ?? [];

  const submitOverride = async (recordId: string) => {
    if (!session || !reason.trim()) return;
    setSubmitting(true);
    setActionError(null);
    try {
      await attendanceApi.overrideRecord(session.class_session_id, recordId, overrideStatus, reason.trim());
      setOverridingId(null);
      setReason('');
      refetch();
    } catch (err: any) {
      setActionError(
        err?.response?.data?.error?.message ??
          'The correction was rejected. Finalized sessions can no longer be corrected.'
      );
    } finally {
      setSubmitting(false);
    }
  };

  const finalize = async () => {
    if (!session) return;
    setSubmitting(true);
    setActionError(null);
    try {
      await attendanceApi.finalizeSession(session.class_session_id);
      setConfirmFinalize(false);
      await Promise.all([refetch(), refetchToday(), refetchDashboard()]);
    } catch (err: any) {
      setActionError(err?.response?.data?.error?.message ?? 'The session could not be finalized.');
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="space-y-8 animate-in fade-in duration-200">
      <PageHeader
        eyebrow="Faculty Console · Attendance"
        title="Attendance Console"
        description="The verified roster for one session. Corrections require a reason and are written to the audit ledger."
        actions={
          <div className="flex items-center gap-2">
            <StatusPill variant="present" label="LIVE TENANT DATA" pulse />
            <Button variant="secondary" size="sm" onClick={() => navigate(withSession('/faculty/class-log'))}>
              Class log →
            </Button>
          </div>
        }
      />

      <div className="flex flex-wrap sm:flex-nowrap items-center gap-2 p-1 rounded-xl bg-surface-deep border border-glass-border w-full sm:w-fit max-w-full">
        <button
          type="button"
          onClick={() => setActiveView('session')}
          className={`flex items-center gap-2 px-4 py-2 rounded-lg text-xs font-medium transition-colors focus-ring min-h-[36px] ${
            activeView === 'session'
              ? 'bg-teal text-white font-semibold shadow-sm'
              : 'text-text-secondary hover:text-text-primary'
          }`}
        >
          <ShieldCheck className="w-4 h-4" />
          <span>Attendance Session</span>
        </button>
        <button
          type="button"
          onClick={() => setActiveView('disputes')}
          className={`flex items-center gap-2 px-4 py-2 rounded-lg text-xs font-medium transition-colors focus-ring min-h-[36px] ${
            activeView === 'disputes'
              ? 'bg-teal text-white font-semibold shadow-sm'
              : 'text-text-secondary hover:text-text-primary'
          }`}
        >
          <FileText className="w-4 h-4" />
          <span>
            Disputes {effectiveCounts ? `(${openDisputesCount} open)` : ''}
          </span>
        </button>
      </div>

      {activeView === 'disputes' && (
        <DisputeQueuePanel
          scope="faculty"
          activeSessionId={sessionId || undefined}
          onCountsChange={setDisputeCounts}
          onDisputeResolved={(res) => {
            refetchDisputeSummary();
            if (sessionId && res.dispute.class_session_id === sessionId) {
              refetch();
            }
          }}
        />
      )}

      {activeView === 'session' && (unstartedClasses.length > 0 || startableSlots.length > 0) && (
        <SurfacePanel variant="deep" className="p-4 border border-teal/25 bg-teal/5 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h3 className="text-xs font-bold uppercase tracking-wider text-teal">
                Scheduled Sessions Ready to Open Attendance
              </h3>
              <p className="text-[11px] text-text-secondary mt-0.5">
                Starting a session initializes all active enrolled students as UNVERIFIED (never pre-marked ABSENT).
              </p>
            </div>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">
            {unstartedClasses.map((item) => (
              <div
                key={item.id}
                className="p-3 rounded-xl bg-surface-raised border border-glass-border flex items-center justify-between gap-3 text-xs"
              >
                <div className="min-w-0">
                  <div className="font-semibold text-text-primary truncate">
                    {item.subject_code} · {item.section_name ?? '—'}
                  </div>
                  <div className="text-[11px] text-text-muted">
                    {item.scheduled_time} – {item.scheduled_end} · {item.room_number ?? 'Room TBA'}
                  </div>
                </div>
                <Button
                  variant="primary"
                  size="sm"
                  isLoading={startingKey === item.id}
                  onClick={() => handleStartSession(item.id, { class_session_id: item.session_id ?? item.id })}
                  leftIcon={<Play className="w-3.5 h-3.5" />}
                >
                  Start Session
                </Button>
              </div>
            ))}
            {startableSlots.map((slot) => (
              <div
                key={slot.timetable_slot_id}
                className="p-3 rounded-xl bg-surface-raised border border-glass-border flex items-center justify-between gap-3 text-xs"
              >
                <div className="min-w-0">
                  <div className="font-semibold text-text-primary truncate">
                    {slot.subject_code} · {slot.section_name} ({slot.total_enrolled} enrolled)
                  </div>
                  <div className="text-[11px] text-text-muted">
                    {slot.scheduled_time} – {slot.scheduled_end} · {slot.room_number}
                  </div>
                </div>
                <Button
                  variant="primary"
                  size="sm"
                  isLoading={startingKey === slot.timetable_slot_id}
                  onClick={() => handleStartSession(slot.timetable_slot_id, { timetable_slot_id: slot.timetable_slot_id })}
                  leftIcon={<Play className="w-3.5 h-3.5" />}
                >
                  Start Session
                </Button>
              </div>
            ))}
          </div>
        </SurfacePanel>
      )}

      {activeView === 'session' && (todayClasses.length > 0 || recentSessions.length > 0) && (
        <div className="flex flex-col sm:flex-row sm:items-center gap-2">
          <label className="text-xs text-text-secondary shrink-0" htmlFor="session-select">
            {todayClasses.length > 0 ? 'Session' : 'Recent Sessions (Read-Only When Finalized)'}
          </label>
          <select
            id="session-select"
            value={sessionId}
            onChange={(e) => {
              const nextId = e.target.value;
              setSessionId(nextId);
              setSearchParams(nextId ? { sessionId: nextId } : {}, { replace: true });
              setOverridingId(null);
              setActionError(null);
            }}
            className="w-full h-10 bg-surface-deep text-text-primary text-xs rounded-xl border border-input-border px-3 focus-ring"
          >
            <option value="">
              {todayClasses.length > 0
                ? 'Select a lecture session...'
                : 'Select a recent historical session to inspect...'}
            </option>
            {todayClasses.length > 0 && (
              <optgroup label="Today's Lectures">
                {todayClasses.map((c) => (
                  <option key={c.id} value={c.session_id ?? c.id}>
                    {c.scheduled_time} · {c.subject_code} · {c.section_name} · {c.status}
                    {!c.attendance_taken && c.status !== 'COMPLETED' && c.status !== 'CANCELLED'
                      ? ' (Not Started)'
                      : ''}
                  </option>
                ))}
              </optgroup>
            )}
            {recentSessions.length > 0 && (
              <optgroup label="Recent Sessions (Historical / Read-Only When Finalized)">
                {recentSessions.map((t) => (
                  <option key={t.session_id} value={t.session_id}>
                    {t.session_date} · {t.subject_code} · {t.section_name ?? '—'} ·{' '}
                    {t.present + t.late}/{t.total_enrolled} recorded
                  </option>
                ))}
              </optgroup>
            )}
          </select>
        </div>
      )}

      {activeView === 'session' && (
        <>
          <div className="p-4 rounded-2xl bg-surface-deep border border-amber-500/20 flex flex-col sm:flex-row sm:items-center justify-between gap-3 text-xs">
        <div className="flex items-center gap-3">
          <div className="w-8 h-8 rounded-xl bg-amber-500/10 border border-amber-500/20 text-amber-800 flex items-center justify-center shrink-0">
            <Camera className="w-4 h-4" />
          </div>
          <div>
            <h4 className="font-bold text-text-primary uppercase tracking-wide">Camera frames stay on the device</h4>
            <p className="text-[11px] text-text-secondary mt-0.5 leading-relaxed">
              Verification runs on the classroom device; this console reads and corrects the outcomes it produced. A
              browser capture here is a camera test and never marks anyone present.
            </p>
          </div>
        </div>
        <Button variant="secondary" size="sm" onClick={() => setShowCamera((value) => !value)}>
          {showCamera ? 'Hide camera test' : 'Open camera test'}
        </Button>
      </div>

      {showCamera && (
        <CameraCapture
          title="Browser camera capture"
          description="Local WebRTC only. Nothing is uploaded from this page."
        />
      )}

      <ClassroomFaceDetectionPanel
        sessionId={sessionId || undefined}
        sessionStatus={rawSessionStatus ?? undefined}
        isFinalized={Boolean(finalized)}
        sectionName={(selectedClass?.section_name ?? session?.section_name) ?? undefined}
        subjectCode={(selectedClass?.subject_code ?? session?.subject_code) ?? undefined}
        rosterRecords={records.map((r) => ({
          student_id: r.student_id,
          student_name: r.student_name,
          roll_number: r.roll_number,
          status: r.status,
        }))}
        onRosterApplied={() => {
          refetch();
          refetchToday();
          refetchDashboard();
        }}
      />

      {actionError && (
        <p role="alert" className="text-xs text-rose-700 bg-rose-500/10 border border-rose-500/25 rounded-xl p-3">
          {actionError}
        </p>
      )}

      {selectedIsUnstartedScheduled && selectedClass && (
        <SurfacePanel variant="deep" className="p-6 border border-teal/30 bg-teal/5 space-y-3">
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
            <div className="space-y-1">
              <div className="flex items-center gap-2">
                <StatusPill variant="warning" label="SCHEDULED · NOT STARTED" />
                <span className="text-xs font-mono text-text-muted">
                  {selectedClass.scheduled_time} – {selectedClass.scheduled_end}
                </span>
              </div>
              <h3 className="text-base font-bold text-text-primary">
                {selectedClass.subject_name} ({selectedClass.subject_code}) · Section{' '}
                {selectedClass.section_name ?? '—'}
              </h3>
              <p className="text-xs text-text-secondary">
                Attendance has not been opened for this scheduled class yet. Start the session to initialize the
                UNVERIFIED roster before running review.
              </p>
            </div>
            <Button
              variant="primary"
              size="md"
              isLoading={startingKey === selectedClass.id}
              onClick={() =>
                handleStartSession(selectedClass.id, {
                  class_session_id: selectedClass.session_id ?? selectedClass.id,
                })
              }
              leftIcon={<Play className="w-4 h-4" />}
              className="shrink-0"
            >
              Start Session
            </Button>
          </div>
        </SurfacePanel>
      )}

      {!selectedIsUnstartedScheduled && loading && <LoadingState label="Loading session roster..." />}
      {!selectedIsUnstartedScheduled && !loading && error && (
        <ErrorState message={error} onRetry={refetch} />
      )}
      {!selectedIsUnstartedScheduled && !loading && !error && !session && (
        todayClasses.length === 0 && recentSessions.length > 0 ? (
          <SurfacePanel variant="deep" className="p-6 border border-glass-border space-y-4">
            <div className="space-y-1">
              <h3 className="text-sm font-bold text-text-primary">
                No lectures scheduled today — Recent Sessions Available
              </h3>
              <p className="text-xs text-text-secondary">
                Select a recent session from the dropdown above or below to inspect its roster and metrics.
                Finalized sessions remain read-only.
              </p>
            </div>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">
              {recentSessions.slice(0, 6).map((t) => (
                <button
                  key={t.session_id}
                  type="button"
                  onClick={() => {
                    setSessionId(t.session_id);
                    setSearchParams({ sessionId: t.session_id }, { replace: true });
                    setOverridingId(null);
                    setActionError(null);
                  }}
                  className="p-3 rounded-xl bg-surface-raised border border-glass-border hover:border-teal/40 text-left transition-colors flex items-center justify-between gap-3 text-xs"
                >
                  <div className="min-w-0">
                    <div className="font-semibold text-text-primary truncate">
                      {t.subject_code} · {t.subject_name} ({t.section_name ?? '—'})
                    </div>
                    <div className="text-[11px] text-text-muted font-mono mt-0.5">
                      {t.session_date} · {t.present + t.late}/{t.total_enrolled} recorded ({t.attendance_percentage}%)
                    </div>
                  </div>
                  <span className="text-[11px] font-semibold text-teal shrink-0">Inspect →</span>
                </button>
              ))}
            </div>
          </SurfacePanel>
        ) : (
          <EmptyState
            title="No session selected"
            description="Choose one of today's lectures or start an available session to see its roster."
          />
        )
      )}

      {!loading && !error && session && (
        <>
          <SurfacePanel variant="deep" className="p-6 space-y-4 border border-glass-border">
            <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 pb-3 border-b border-glass-border">
              <div>
                <h2 className="text-xl font-bold text-text-primary">
                  {session.subject_name}{' '}
                  <span className="font-mono text-sm text-text-muted font-normal">({session.subject_code})</span>
                </h2>
                <p className="text-xs text-text-secondary mt-0.5">
                  Section {session.section_name ?? '—'} · {session.room_number ?? 'Room TBA'} ·{' '}
                  {session.total_enrolled} enrolled
                </p>
              </div>
              <div className="flex items-center gap-2">
                <StatusPill
                  variant={finalized ? 'present' : session.status === 'ACTIVE' ? 'info' : 'neutral'}
                  label={session.status}
                  pulse={session.status === 'ACTIVE'}
                />
                {finalized ? (
                  <span className="text-[11px] font-mono text-emerald-700 flex items-center gap-1">
                    <Lock className="w-3 h-3" /> locked
                  </span>
                ) : (
                  <Button variant="primary" size="sm" onClick={() => setConfirmFinalize(true)} disabled={submitting}>
                    Finalize attendance
                  </Button>
                )}
              </div>
            </div>

            <div className="grid grid-cols-2 sm:grid-cols-5 gap-3 text-center">
              {[
                { label: 'Present', value: session.present_count, tone: 'text-emerald-700' },
                { label: 'Late', value: session.late_count, tone: 'text-amber-800' },
                { label: 'Unverified', value: session.unverified_count, tone: 'text-rose-700' },
                { label: 'Absent', value: session.absent_count, tone: 'text-text-muted' },
                { label: 'Enrolled roster', value: session.total_enrolled, tone: 'text-teal' },
              ].map((item) => (
                <div key={item.label} className="p-3 rounded-xl bg-surface-raised border border-glass-border">
                  <span className={`text-2xl font-bold font-mono block ${item.tone}`}>{item.value}</span>
                  <span className="text-[10px] uppercase text-text-muted block mt-0.5">{item.label}</span>
                </div>
              ))}
            </div>

            <div className="flex flex-wrap items-center gap-3 text-[11px] font-mono text-text-muted">
              <span>verified matches: {session.verified_matches_count}</span>
              <span>pending review: {session.pending_reviews_count}</span>
              {session.started_at && <span className="flex items-center gap-1"><Clock className="w-3 h-3" /> started {new Date(session.started_at).toLocaleTimeString()}</span>}
              {session.closed_at && <span>closed {new Date(session.closed_at).toLocaleTimeString()}</span>}
            </div>
          </SurfacePanel>

          <SurfacePanel variant="deep" className="p-6 space-y-4">
            <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 pb-3 border-b border-glass-border">
              <div>
                <h3 className="text-base font-semibold text-text-primary">Roster</h3>
                <p className="text-xs text-text-secondary mt-0.5">
                  {records.length} record{records.length === 1 ? '' : 's'} · correction requires a reason
                </p>
              </div>
              <span className="text-[11px] font-mono text-text-muted flex items-center gap-1">
                <ShieldCheck className="w-3 h-3 text-teal" /> every change is audited
              </span>
            </div>

            {records.length === 0 ? (
              <EmptyState
                title="No attendance records"
                description="This session has no verified roster yet. Attendance is captured on the classroom device."
              />
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead>
                    <tr className="border-b border-glass-border text-text-muted font-mono uppercase text-[11px]">
                      <th className="py-3 px-3 font-semibold">Student</th>
                      <th className="py-3 px-3 font-semibold">Roll</th>
                      <th className="py-3 px-3 font-semibold">Face Readiness</th>
                      <th className="py-3 px-3 font-semibold">Status</th>
                      <th className="py-3 px-3 font-semibold">Match</th>
                      <th className="py-3 px-3 font-semibold text-right">Correct</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-glass-border">
                    {records.map((record) => (
                      <React.Fragment key={record.id}>
                        <tr className="hover:bg-surface-raised/40 text-text-secondary">
                          <td className="py-3 px-3 font-semibold text-text-primary">{record.student_name}</td>
                          <td className="py-3 px-3 font-mono text-text-muted">{record.roll_number}</td>
                          <td className="py-3 px-3 font-mono">
                            {record.face_registered_ready === true ? (
                              <span className="inline-flex items-center px-2 py-0.5 rounded text-[10px] font-semibold bg-emerald-500/10 text-emerald-700 border border-emerald-500/25">
                                Face Ready
                              </span>
                            ) : record.face_registered_ready === false ? (
                              <span className="inline-flex items-center px-2 py-0.5 rounded text-[10px] font-semibold bg-surface-raised text-text-muted border border-glass-border">
                                Not Registered
                              </span>
                            ) : (
                              <span className="text-[11px] text-text-muted">—</span>
                            )}
                          </td>
                          <td className="py-3 px-3">
                            <div className="flex items-center gap-2">
                              <StatusPill variant={statusVariant(record.status)} label={record.status} />
                              {record.manual_override && (
                                <span className="text-[10px] font-mono text-amber-800">manual</span>
                              )}
                            </div>
                          </td>
                          <td className="py-3 px-3 font-mono">
                            {record.confidence_score != null
                              ? `${(record.confidence_score * 100).toFixed(1)}%`
                              : record.verified_by_photo
                              ? 'photo'
                              : '—'}
                          </td>
                          <td className="py-3 px-3 text-right">
                            {finalized ? (
                              <span className="text-[11px] text-text-muted flex items-center justify-end gap-1">
                                <Lock className="w-3 h-3" /> locked
                              </span>
                            ) : (
                              <Button
                                variant="ghost"
                                size="sm"
                                onClick={() => {
                                  setOverridingId(overridingId === record.id ? null : record.id);
                                  setOverrideStatus(record.status === 'UNVERIFIED' ? 'PRESENT' : record.status);
                                  setReason('');
                                  setActionError(null);
                                }}
                              >
                                {overridingId === record.id ? 'Cancel' : 'Correct'}
                              </Button>
                            )}
                          </td>
                        </tr>

                        {overridingId === record.id && !finalized && (
                          <tr className="bg-surface-raised/60">
                            <td colSpan={6} className="px-3 py-3">
                              <div className="flex flex-col sm:flex-row sm:items-end gap-2">
                                <div>
                                  <label className="text-[10px] font-mono uppercase text-text-muted block mb-1">New status</label>
                                  <select
                                    value={overrideStatus}
                                    onChange={(e) => setOverrideStatus(e.target.value as AttendanceStatus)}
                                    className="h-9 bg-surface-deep text-text-primary text-xs rounded-lg border border-input-border px-2 focus-ring"
                                  >
                                    {(['PRESENT', 'LATE', 'ABSENT', 'UNVERIFIED'] as AttendanceStatus[]).map((status) => (
                                      <option key={status} value={status}>
                                        {status}
                                      </option>
                                    ))}
                                  </select>
                                </div>
                                <div className="flex-1">
                                  <label className="text-[10px] font-mono uppercase text-text-muted block mb-1">
                                    Reason (stored in the ledger)
                                  </label>
                                  <input
                                    value={reason}
                                    onChange={(e) => setReason(e.target.value)}
                                    placeholder="e.g. student was present but seated out of frame"
                                    className="w-full h-9 bg-surface-deep text-text-primary text-xs rounded-lg border border-input-border px-2.5 focus-ring placeholder:text-text-muted"
                                  />
                                </div>
                                <Button
                                  variant="primary"
                                  size="sm"
                                  disabled={!reason.trim() || submitting}
                                  onClick={() => submitOverride(record.id)}
                                  leftIcon={<CheckCircle2 className="w-3.5 h-3.5" />}
                                >
                                  {submitting ? 'Saving…' : 'Save correction'}
                                </Button>
                              </div>
                            </td>
                          </tr>
                        )}
                      </React.Fragment>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </SurfacePanel>

          {confirmFinalize && (
            <SurfacePanel variant="deep" className="p-6 border border-rose-500/30 bg-rose-500/5 space-y-3">
              <div className="flex items-center gap-2">
                <AlertCircle className="w-4 h-4 text-rose-700" />
                <h4 className="text-sm font-bold text-text-primary">Finalize this session?</h4>
              </div>
              <p className="text-xs text-text-secondary">
                Finalizing locks the roster. Further corrections are rejected by the API, and the session leaves your
                open queue.
                {session.unverified_count > 0 && (
                  <span className="block mt-1 font-medium text-amber-900">
                    Note: {session.unverified_count} student{session.unverified_count === 1 ? '' : 's'} remain UNVERIFIED and are not automatically marked ABSENT. Mark any explicit absences in the roster before finalizing if required.
                  </span>
                )}
              </p>
              <div className="flex items-center gap-2">
                <Button variant="danger" size="sm" onClick={finalize} disabled={submitting}>
                  {submitting ? 'Finalizing…' : 'Yes, finalize'}
                </Button>
                <Button variant="ghost" size="sm" onClick={() => setConfirmFinalize(false)} leftIcon={<RotateCcw className="w-3.5 h-3.5" />}>
                  Cancel
                </Button>
              </div>
            </SurfacePanel>
          )}
        </>
      )}
        </>
      )}
    </div>
  );
};
