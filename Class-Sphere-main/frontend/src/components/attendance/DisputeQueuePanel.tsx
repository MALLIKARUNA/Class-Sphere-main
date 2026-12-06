import React, { useCallback, useEffect, useState } from 'react';
import {
  AlertCircle,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Clock,
  Eye,
  FileText,
  History,
  Lock,
  RefreshCw,
  ShieldCheck,
  UserCheck,
  XCircle,
} from 'lucide-react';
import { SurfacePanel } from '../ui/SurfacePanel';
import { StatusPill, StatusVariant } from '../ui/StatusPill';
import { Button } from '../ui/Button';
import { LoadingState } from '../ui/LoadingState';
import { ErrorState } from '../ui/ErrorState';
import { EmptyState } from '../ui/EmptyState';
import { facultyApi, hodApi } from '../../services/api';
import {
  DisputeAcceptedAttendanceStatus,
  DisputeReviewResponse,
  DisputeStatus,
  DisputeSummaryCounts,
  StaffDisputeDetailResponse,
  StaffDisputeItem,
} from '../../types';

interface DisputeQueuePanelProps {
  scope: 'faculty' | 'hod';
  activeSessionId?: string;
  onDisputeResolved?: (result: DisputeReviewResponse) => void;
  onCountsChange?: (counts: DisputeSummaryCounts) => void;
}

const disputeVariant = (status: string): StatusVariant => {
  if (status === 'ACCEPTED') return 'present';
  if (status === 'REJECTED') return 'danger';
  if (status === 'UNDER_REVIEW') return 'info';
  return 'warning';
};

const attendanceVariant = (status: string): StatusVariant => {
  if (status === 'PRESENT') return 'present';
  if (status === 'LATE') return 'late';
  if (status === 'ABSENT') return 'absent';
  return 'unverified';
};

const formatMetadataEntries = (metadata?: Record<string, any> | null): [string, string][] => {
  if (!metadata || typeof metadata !== 'object') return [];
  return Object.entries(metadata).map(([k, v]) => [
    k,
    typeof v === 'string' ? v : JSON.stringify(v),
  ]);
};

export const DisputeQueuePanel: React.FC<DisputeQueuePanelProps> = ({
  scope,
  activeSessionId,
  onDisputeResolved,
  onCountsChange,
}) => {
  const client = scope === 'hod' ? hodApi : facultyApi;

  const [statusFilter, setStatusFilter] = useState<'ALL' | DisputeStatus>('ALL');
  const [onlySelectedSession, setOnlySelectedSession] = useState<boolean>(false);
  const [items, setItems] = useState<StaffDisputeItem[]>([]);
  const [counts, setCounts] = useState<DisputeSummaryCounts>({
    submitted: 0,
    under_review: 0,
    accepted: 0,
    rejected: 0,
    total: 0,
  });
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);

  // Active review form state
  const [reviewingId, setReviewingId] = useState<string | null>(null);
  const [decisionMode, setDecisionMode] = useState<'ACCEPTED' | 'REJECTED'>('ACCEPTED');
  const [targetAttendanceStatus, setTargetAttendanceStatus] =
    useState<DisputeAcceptedAttendanceStatus>('PRESENT');
  const [resolutionNotes, setResolutionNotes] = useState<string>('');
  const [submittingId, setSubmittingId] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [actionSuccess, setActionSuccess] = useState<string | null>(null);

  // Expanded detail / audit trail drawer per row
  const [detailById, setDetailById] = useState<Record<string, StaffDisputeDetailResponse>>({});
  const [expandedDetailId, setExpandedDetailId] = useState<string | null>(null);
  const [loadingDetailId, setLoadingDetailId] = useState<string | null>(null);

  const loadDisputes = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await client.getDisputes({
        status: statusFilter === 'ALL' ? undefined : statusFilter,
        session_id:
          scope === 'faculty' && onlySelectedSession && activeSessionId
            ? activeSessionId
            : undefined,
        limit: 100,
      });
      setItems(res.items);
      setCounts(res.counts);
      onCountsChange?.(res.counts);
    } catch (err: any) {
      setError(
        err?.response?.data?.error?.message ||
          err?.message ||
          'Unable to load attendance disputes.'
      );
    } finally {
      setLoading(false);
    }
  }, [scope, statusFilter, onlySelectedSession, activeSessionId, onCountsChange]);

  useEffect(() => {
    loadDisputes();
  }, [loadDisputes]);

  const handleToggleDetail = async (disputeId: string) => {
    if (expandedDetailId === disputeId) {
      setExpandedDetailId(null);
      return;
    }
    setExpandedDetailId(disputeId);
    setLoadingDetailId(disputeId);
    try {
      const detail = await client.getDisputeDetail(disputeId);
      setDetailById((prev) => ({ ...prev, [disputeId]: detail }));
    } catch {
      // Non-fatal: row already carries core metadata
    } finally {
      setLoadingDetailId(null);
    }
  };

  const handleMarkUnderReview = async (dispute: StaffDisputeItem) => {
    setSubmittingId(dispute.id);
    setActionError(null);
    setActionSuccess(null);
    try {
      const res = await client.reviewDispute(dispute.id, { decision: 'UNDER_REVIEW' });
      setDetailById((prev) => ({ ...prev, [dispute.id]: res.dispute }));
      setActionSuccess(
        `Dispute for ${dispute.student_name} (${dispute.roll_number}) moved to UNDER_REVIEW.`
      );
      await loadDisputes();
      onDisputeResolved?.(res);
    } catch (err: any) {
      setActionError(
        err?.response?.data?.error?.message ||
          err?.message ||
          'Could not transition dispute to UNDER_REVIEW.'
      );
    } finally {
      setSubmittingId(null);
    }
  };

  const handleOpenReviewForm = (dispute: StaffDisputeItem) => {
    if (reviewingId === dispute.id) {
      setReviewingId(null);
      setResolutionNotes('');
      setActionError(null);
      return;
    }
    setReviewingId(dispute.id);
    setDecisionMode('ACCEPTED');
    setTargetAttendanceStatus('PRESENT');
    setResolutionNotes('');
    setActionError(null);
  };

  const handleSubmitDecision = async (e: React.FormEvent, dispute: StaffDisputeItem) => {
    e.preventDefault();
    const cleaned = resolutionNotes.trim();
    if (cleaned.length < 5) {
      setActionError('Resolution notes must be at least 5 characters.');
      return;
    }
    setSubmittingId(dispute.id);
    setActionError(null);
    setActionSuccess(null);
    try {
      const res = await client.reviewDispute(dispute.id, {
        decision: decisionMode,
        resolution_notes: cleaned,
        attendance_status: decisionMode === 'ACCEPTED' ? targetAttendanceStatus : undefined,
      });
      setDetailById((prev) => ({ ...prev, [dispute.id]: res.dispute }));
      setReviewingId(null);
      setResolutionNotes('');
      setActionSuccess(
        decisionMode === 'ACCEPTED'
          ? `Accepted dispute for ${dispute.student_name}: ${res.old_attendance_status} -> ${res.new_attendance_status} (audited & session totals recalculated).`
          : `Rejected dispute for ${dispute.student_name}; attendance record remained ${res.old_attendance_status}.`
      );
      await loadDisputes();
      onDisputeResolved?.(res);
    } catch (err: any) {
      setActionError(
        err?.response?.data?.error?.message ||
          err?.message ||
          'Failed to submit dispute decision.'
      );
    } finally {
      setSubmittingId(null);
    }
  };

  const filterTabs: { key: 'ALL' | DisputeStatus; label: string; count: number }[] = [
    { key: 'ALL', label: 'All', count: counts.total },
    { key: 'SUBMITTED', label: 'Submitted', count: counts.submitted },
    { key: 'UNDER_REVIEW', label: 'Under Review', count: counts.under_review },
    { key: 'ACCEPTED', label: 'Accepted', count: counts.accepted },
    { key: 'REJECTED', label: 'Rejected', count: counts.rejected },
  ];

  return (
    <SurfacePanel variant="deep" className="p-6 space-y-5 border border-glass-border">
      <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-3 pb-4 border-b border-glass-border">
        <div>
          <h3 className="text-base font-semibold text-text-primary flex items-center gap-2">
            <FileText className="w-4 h-4 text-teal" />
            <span>
              {scope === 'hod'
                ? 'Department Attendance Disputes Queue'
                : 'Assigned Class Attendance Disputes'}
            </span>
          </h3>
          <p className="text-xs text-text-secondary mt-0.5">
            {scope === 'hod'
              ? 'Department-wide dispute oversight. Accepted disputes atomically update finalized records, write immutable audits, and recalculate session counts.'
              : 'Review student disputes for your assigned sessions. Accepting a dispute audits the finalized record correction and recalculates counts.'}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {scope === 'faculty' && activeSessionId && (
            <button
              type="button"
              onClick={() => setOnlySelectedSession((v) => !v)}
              className={`px-3 py-1.5 rounded-lg text-xs font-medium border transition-colors focus-ring ${
                onlySelectedSession
                  ? 'bg-teal/15 text-teal border-teal/35'
                  : 'bg-surface-raised text-text-secondary border-glass-border hover:text-text-primary'
              }`}
            >
              {onlySelectedSession ? 'Showing: Selected Session' : 'Showing: All My Sessions'}
            </button>
          )}
          <Button
            variant="secondary"
            size="sm"
            onClick={loadDisputes}
            disabled={loading}
            leftIcon={<RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />}
          >
            Refresh
          </Button>
        </div>
      </div>

      {/* Filter Pills */}
      <div className="flex flex-wrap items-center gap-2">
        {filterTabs.map((tab) => (
          <button
            key={tab.key}
            type="button"
            onClick={() => setStatusFilter(tab.key)}
            className={`px-3 py-1.5 rounded-lg text-xs font-medium border transition-colors focus-ring ${
              statusFilter === tab.key
                ? 'bg-teal text-white border-teal font-semibold shadow-sm'
                : 'bg-surface-raised text-text-secondary border-glass-border hover:text-text-primary'
            }`}
          >
            {tab.label} ({tab.count})
          </button>
        ))}
      </div>

      {actionSuccess && (
        <div
          role="status"
          className="p-3.5 rounded-xl bg-emerald-500/10 border border-emerald-500/25 text-xs text-emerald-700 flex items-center gap-2"
        >
          <CheckCircle2 className="w-4 h-4 shrink-0" />
          <span>{actionSuccess}</span>
        </div>
      )}

      {actionError && (
        <div
          role="alert"
          className="p-3.5 rounded-xl bg-rose-500/10 border border-rose-500/25 text-xs text-rose-700 flex items-center gap-2"
        >
          <AlertCircle className="w-4 h-4 shrink-0" />
          <span>{actionError}</span>
        </div>
      )}

      {loading && <LoadingState label="Loading attendance disputes..." />}
      {!loading && error && <ErrorState message={error} onRetry={loadDisputes} />}
      {!loading && !error && items.length === 0 && (
        <EmptyState
          title="No disputes in this view"
          description={
            statusFilter === 'ALL'
              ? 'No student attendance disputes are currently recorded in your permitted scope.'
              : `No disputes currently match status ${statusFilter}.`
          }
        />
      )}

      {!loading && !error && items.length > 0 && (
        <div className="space-y-3">
          {items.map((dispute) => {
            const metadataEntries = formatMetadataEntries(dispute.dispute_evidence_metadata);
            const isTerminal = dispute.status === 'ACCEPTED' || dispute.status === 'REJECTED';
            const isReviewing = reviewingId === dispute.id;
            const isExpanded = expandedDetailId === dispute.id;
            const detail = detailById[dispute.id];

            return (
              <div
                key={dispute.id}
                className="p-4 rounded-xl bg-surface-raised border border-glass-border space-y-3"
              >
                <div className="flex flex-col md:flex-row md:items-start justify-between gap-3">
                  <div className="space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-sm font-semibold text-text-primary">
                        {dispute.student_name}
                      </span>
                      <span className="text-xs font-mono text-text-muted">
                        ({dispute.roll_number})
                      </span>
                      <StatusPill variant={disputeVariant(dispute.status)} label={dispute.status} />
                      <StatusPill
                        variant={attendanceVariant(dispute.attendance_status)}
                        label={`Record: ${dispute.attendance_status}`}
                      />
                      {dispute.manual_override && (
                        <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-blue-500/10 text-blue-700 border border-blue-500/25">
                          Manual Override
                        </span>
                      )}
                      {dispute.is_finalized && (
                        <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-surface-deep text-text-muted border border-glass-border inline-flex items-center gap-1">
                          <Lock className="w-3 h-3" /> Finalized Session
                        </span>
                      )}
                    </div>

                    <p className="text-xs text-text-secondary">
                      <span className="font-mono font-semibold text-text-primary">
                        {dispute.subject_code || 'SESSION'}
                      </span>{' '}
                      · {dispute.subject_name || 'Class Session'} ·{' '}
                      {dispute.section_name ? `Sec ${dispute.section_name} · ` : ''}
                      <span className="font-mono">{dispute.session_date}</span>
                      {dispute.scheduled_time ? ` · ${dispute.scheduled_time}` : ''}
                      {dispute.room_number ? ` · Room ${dispute.room_number}` : ''}
                      {scope === 'hod' && dispute.assigned_faculty_name
                        ? ` · Faculty: ${dispute.assigned_faculty_name}`
                        : ''}
                    </p>
                  </div>

                  <div className="flex flex-wrap items-center gap-2 shrink-0">
                    {dispute.confidence_score != null && (
                      <span className="text-[11px] font-mono px-2 py-1 rounded bg-surface-deep border border-glass-border text-text-secondary">
                        Match {(dispute.confidence_score * 100).toFixed(1)}%
                      </span>
                    )}
                    <Button
                      variant="ghost"
                      size="sm"
                      onClick={() => handleToggleDetail(dispute.id)}
                      leftIcon={<History className="w-3.5 h-3.5" />}
                      rightIcon={
                        isExpanded ? (
                          <ChevronUp className="w-3.5 h-3.5" />
                        ) : (
                          <ChevronDown className="w-3.5 h-3.5" />
                        )
                      }
                    >
                      Details
                    </Button>

                    {!isTerminal && dispute.status === 'SUBMITTED' && (
                      <Button
                        variant="secondary"
                        size="sm"
                        disabled={submittingId === dispute.id}
                        onClick={() => handleMarkUnderReview(dispute)}
                        leftIcon={<Eye className="w-3.5 h-3.5" />}
                      >
                        Mark Under Review
                      </Button>
                    )}

                    {!isTerminal && (
                      <Button
                        variant={isReviewing ? 'ghost' : 'primary'}
                        size="sm"
                        disabled={submittingId === dispute.id}
                        onClick={() => handleOpenReviewForm(dispute)}
                        leftIcon={<UserCheck className="w-3.5 h-3.5" />}
                      >
                        {isReviewing ? 'Cancel Review' : 'Review & Resolve'}
                      </Button>
                    )}
                  </div>
                </div>

                {/* Student Reason & Evidence Metadata */}
                <div className="p-3 rounded-lg bg-surface-deep border border-glass-border space-y-2 text-xs">
                  <div>
                    <span className="text-[10px] font-mono uppercase text-text-muted block">
                      Student Reason
                    </span>
                    <p className="text-text-primary mt-0.5 leading-relaxed">
                      {dispute.student_reason}
                    </p>
                  </div>

                  {metadataEntries.length > 0 && (
                    <div className="flex flex-wrap items-center gap-1.5 pt-1">
                      <span className="text-[10px] font-mono uppercase text-text-muted mr-1">
                        Evidence:
                      </span>
                      {metadataEntries.map(([k, v]) => (
                        <span
                          key={k}
                          className="text-[11px] font-mono px-2 py-0.5 rounded bg-surface-raised border border-glass-border text-text-secondary"
                        >
                          {k}: {v}
                        </span>
                      ))}
                    </div>
                  )}
                </div>

                {/* Resolved Summary */}
                {isTerminal && (
                  <div
                    className={`p-3 rounded-lg border text-xs space-y-1 ${
                      dispute.status === 'ACCEPTED'
                        ? 'bg-emerald-500/5 border-emerald-500/20'
                        : 'bg-rose-500/5 border-rose-500/20'
                    }`}
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="font-semibold text-text-primary flex items-center gap-1.5">
                        {dispute.status === 'ACCEPTED' ? (
                          <CheckCircle2 className="w-3.5 h-3.5 text-emerald-700" />
                        ) : (
                          <XCircle className="w-3.5 h-3.5 text-rose-700" />
                        )}
                        <span>
                          {dispute.status === 'ACCEPTED' ? 'Resolution Accepted' : 'Resolution Rejected'}
                        </span>
                      </span>
                      <span className="text-[11px] font-mono text-text-muted">
                        Reviewer:{' '}
                        {dispute.reviewed_by_name ?? 'Department Governance'}
                        {dispute.resolved_at
                          ? ` · ${new Date(dispute.resolved_at).toLocaleString()}`
                          : ''}
                      </span>
                    </div>
                    {dispute.resolution_notes && (
                      <p className="text-text-secondary leading-relaxed">
                        {dispute.resolution_notes}
                      </p>
                    )}
                  </div>
                )}

                {/* Inline Accept / Reject Resolution Form */}
                {isReviewing && !isTerminal && (
                  <form
                    onSubmit={(e) => handleSubmitDecision(e, dispute)}
                    className="p-4 rounded-xl bg-surface-deep border border-teal/30 space-y-3"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="text-xs font-semibold text-text-primary">
                        Resolve Dispute ({dispute.roll_number})
                      </span>
                      <div className="flex items-center gap-2">
                        <button
                          type="button"
                          onClick={() => setDecisionMode('ACCEPTED')}
                          className={`px-3 py-1.5 rounded-lg text-xs font-medium border transition-colors focus-ring ${
                            decisionMode === 'ACCEPTED'
                              ? 'bg-emerald-600 text-white border-emerald-600'
                              : 'bg-surface-raised text-text-secondary border-glass-border'
                          }`}
                        >
                          Accept Dispute
                        </button>
                        <button
                          type="button"
                          onClick={() => setDecisionMode('REJECTED')}
                          className={`px-3 py-1.5 rounded-lg text-xs font-medium border transition-colors focus-ring ${
                            decisionMode === 'REJECTED'
                              ? 'bg-rose-600 text-white border-rose-600'
                              : 'bg-surface-raised text-text-secondary border-glass-border'
                          }`}
                        >
                          Reject Dispute
                        </button>
                      </div>
                    </div>

                    {decisionMode === 'ACCEPTED' && (
                      <div className="space-y-1">
                        <label
                          htmlFor={`target-status-${dispute.id}`}
                          className="text-[11px] font-mono uppercase text-text-muted block"
                        >
                          Corrected Attendance Status
                        </label>
                        <select
                          id={`target-status-${dispute.id}`}
                          value={targetAttendanceStatus}
                          onChange={(e) =>
                            setTargetAttendanceStatus(
                              e.target.value as DisputeAcceptedAttendanceStatus
                            )
                          }
                          className="h-9 bg-surface-raised text-text-primary text-xs rounded-lg border border-input-border px-2.5 focus-ring"
                        >
                          <option value="PRESENT">PRESENT</option>
                          <option value="LATE">LATE</option>
                        </select>
                      </div>
                    )}

                    <div className="space-y-1">
                      <label
                        htmlFor={`resolution-notes-${dispute.id}`}
                        className="text-[11px] font-mono uppercase text-text-muted block"
                      >
                        Resolution Notes (Required · min 5 chars)
                      </label>
                      <textarea
                        id={`resolution-notes-${dispute.id}`}
                        rows={3}
                        value={resolutionNotes}
                        onChange={(e) => setResolutionNotes(e.target.value)}
                        placeholder={
                          decisionMode === 'ACCEPTED'
                            ? 'Explain evidence verified to approve attendance correction...'
                            : 'Explain reason for rejecting the attendance dispute...'
                        }
                        maxLength={1000}
                        className="w-full bg-surface-raised text-text-primary text-xs rounded-lg border border-input-border p-2.5 focus-ring placeholder:text-text-muted resize-y"
                        disabled={submittingId === dispute.id}
                      />
                    </div>

                    <div className="flex items-center justify-between gap-2">
                      <span className="text-[11px] font-mono text-text-muted">
                        {decisionMode === 'ACCEPTED'
                          ? 'Writes immutable audit trail and recalculates session counts.'
                          : 'Attendance record remains unchanged.'}
                      </span>
                      <Button
                        type="submit"
                        variant={decisionMode === 'ACCEPTED' ? 'primary' : 'danger'}
                        size="sm"
                        isLoading={submittingId === dispute.id}
                        disabled={resolutionNotes.trim().length < 5 || submittingId === dispute.id}
                      >
                        {decisionMode === 'ACCEPTED' ? 'Confirm Accept' : 'Confirm Reject'}
                      </Button>
                    </div>
                  </form>
                )}

                {/* Expanded Detail + Audit Trail */}
                {isExpanded && (
                  <div className="p-3 rounded-lg bg-surface-deep/70 border border-glass-border space-y-2 text-xs">
                    <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] font-mono text-text-muted">
                      <span className="flex items-center gap-1">
                        <Clock className="w-3 h-3" />
                        Filed: {new Date(dispute.created_at).toLocaleString()}
                      </span>
                      <span>Dispute ID: {dispute.id}</span>
                    </div>

                    <div className="pt-1">
                      <span className="text-[11px] font-mono uppercase text-text-muted flex items-center gap-1">
                        <ShieldCheck className="w-3 h-3 text-teal" />
                        Record Verification Audit Trail
                      </span>

                      {loadingDetailId === dispute.id ? (
                        <p className="text-[11px] text-text-muted mt-1">Loading audit history...</p>
                      ) : detail && detail.audit_trail.length > 0 ? (
                        <div className="mt-1.5 space-y-1.5">
                          {detail.audit_trail.map((audit) => (
                            <div
                              key={audit.id}
                              className="p-2 rounded bg-surface-raised border border-glass-border flex flex-col sm:flex-row sm:items-center justify-between gap-1 text-[11px]"
                            >
                              <div>
                                <span className="font-semibold text-text-primary">
                                  {audit.old_status} → {audit.new_status}
                                </span>{' '}
                                <span className="text-text-secondary">· {audit.reason}</span>
                              </div>
                              <span className="font-mono text-text-muted shrink-0">
                                by {audit.actor_name || 'Staff'} ·{' '}
                                {new Date(audit.created_at).toLocaleString()}
                              </span>
                            </div>
                          ))}
                        </div>
                      ) : (
                        <p className="text-[11px] text-text-muted mt-1">
                          No verification audit mutations recorded for this attendance record.
                        </p>
                      )}
                    </div>
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}
    </SurfacePanel>
  );
};
