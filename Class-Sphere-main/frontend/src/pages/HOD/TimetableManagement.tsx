import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  AlertCircle,
  AlertTriangle,
  Archive,
  Calendar,
  CheckCircle2,
  Clock,
  Copy,
  Edit3,
  Lock,
  Plus,
  RefreshCw,
  Send,
  ShieldCheck,
  Trash2,
  X,
} from 'lucide-react';
import { PageHeader } from '../../components/ui/PageHeader';
import { SurfacePanel } from '../../components/ui/SurfacePanel';
import { StatusPill, StatusVariant } from '../../components/ui/StatusPill';
import { Button } from '../../components/ui/Button';
import { LoadingState } from '../../components/ui/LoadingState';
import { ErrorState } from '../../components/ui/ErrorState';
import { EmptyState } from '../../components/ui/EmptyState';
import { hodApi } from '../../services/api';
import {
  HodTimetableWorkspaceResponse,
  TimetableDayOfWeek,
  TimetableSlotConflictItem,
  TimetableSlotItem,
  TimetableTargetStatus,
} from '../../types';

const DAYS: TimetableDayOfWeek[] = [
  'MONDAY',
  'TUESDAY',
  'WEDNESDAY',
  'THURSDAY',
  'FRIDAY',
  'SATURDAY',
];

const versionStatusVariant = (status: string): StatusVariant => {
  if (status === 'PUBLISHED') return 'present';
  if (status === 'SUBMITTED') return 'info';
  if (status === 'REJECTED') return 'danger';
  if (status === 'DRAFT') return 'warning';
  return 'neutral';
};

const hhmmToMinutes = (hhmm: string): number => {
  const parts = hhmm.split(':');
  if (parts.length !== 2) return -1;
  const h = Number(parts[0]);
  const m = Number(parts[1]);
  if (Number.isNaN(h) || Number.isNaN(m)) return -1;
  return h * 60 + m;
};

export const TimetableManagement: React.FC = () => {
  const [selectedVersionId, setSelectedVersionId] = useState<string | undefined>(undefined);
  const [workspace, setWorkspace] = useState<HodTimetableWorkspaceResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);

  const [viewMode, setViewMode] = useState<'weekly' | 'day'>('weekly');
  const [activeDay, setActiveDay] = useState<TimetableDayOfWeek>('MONDAY');
  const [filterSectionId, setFilterSectionId] = useState<string>('');
  const [filterFacultyId, setFilterFacultyId] = useState<string>('');
  const [filterRoomId, setFilterRoomId] = useState<string>('');

  // Status feedback
  const [mutating, setMutating] = useState<boolean>(false);
  const [bannerSuccess, setBannerSuccess] = useState<string | null>(null);
  const [bannerError, setBannerError] = useState<string | null>(null);

  // Create / Clone Draft Panel
  const [showCreateVersion, setShowCreateVersion] = useState<boolean>(false);
  const [newTerm, setNewTerm] = useState<string>('Fall 2026');
  const [cloneFromId, setCloneFromId] = useState<string>('');

  // Publish confirmation panel
  const [showPublishConfirm, setShowPublishConfirm] = useState<boolean>(false);
  const [publishNotes, setPublishNotes] = useState<string>('');

  // Slot Editor Modal
  const [slotModalOpen, setSlotModalOpen] = useState<boolean>(false);
  const [editingSlot, setEditingSlot] = useState<TimetableSlotItem | null>(null);
  const [slotDay, setSlotDay] = useState<TimetableDayOfWeek>('MONDAY');
  const [slotStartTime, setSlotStartTime] = useState<string>('09:00');
  const [slotEndTime, setSlotEndTime] = useState<string>('10:00');
  const [slotSubjectId, setSlotSubjectId] = useState<string>('');
  const [slotSectionId, setSlotSectionId] = useState<string>('');
  const [slotFacultyId, setSlotFacultyId] = useState<string>('');
  const [slotRoomId, setSlotRoomId] = useState<string>('');
  const [slotFormError, setSlotFormError] = useState<string | null>(null);
  const [slotConflicts, setSlotConflicts] = useState<TimetableSlotConflictItem[]>([]);

  // Inline delete confirm
  const [confirmDeleteSlotId, setConfirmDeleteSlotId] = useState<string | null>(null);

  const loadWorkspace = useCallback(async (versionId?: string) => {
    setLoading(true);
    setError(null);
    try {
      const data = await hodApi.getTimetableWorkspace(versionId);
      setWorkspace(data);
      if (data.selected_version) {
        setSelectedVersionId(data.selected_version.id);
      }
    } catch (err: any) {
      setError(
        err?.response?.data?.error?.message ||
          err?.message ||
          'Unable to load timetable workspace.'
      );
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadWorkspace(selectedVersionId);
  }, [loadWorkspace, selectedVersionId]);

  const selectedVersion = workspace?.selected_version ?? null;
  const catalog = workspace?.catalog;
  const isEditable = Boolean(selectedVersion?.is_editable);

  const activeFaculty = useMemo(
    () => (catalog?.faculty ?? []).filter((f) => f.is_active),
    [catalog]
  );
  const activeClassrooms = useMemo(
    () => (catalog?.classrooms ?? []).filter((r) => r.is_active),
    [catalog]
  );
  const activeSubjects = useMemo(
    () => (catalog?.subjects ?? []).filter((s) => s.is_active !== false),
    [catalog]
  );
  const activeSections = useMemo(
    () => (catalog?.sections ?? []).filter((s) => s.is_active !== false),
    [catalog]
  );

  const filteredSlots = useMemo(() => {
    const base = workspace?.slots ?? [];
    return base.filter((s) => {
      if (filterSectionId && s.section_id !== filterSectionId) return false;
      if (filterFacultyId && s.faculty_id !== filterFacultyId) return false;
      if (filterRoomId && s.room_id !== filterRoomId) return false;
      return true;
    });
  }, [workspace?.slots, filterSectionId, filterFacultyId, filterRoomId]);

  const slotsByDay = useMemo(() => {
    const grouped: Record<TimetableDayOfWeek, TimetableSlotItem[]> = {
      MONDAY: [],
      TUESDAY: [],
      WEDNESDAY: [],
      THURSDAY: [],
      FRIDAY: [],
      SATURDAY: [],
    };
    for (const s of filteredSlots) {
      const d = s.day_of_week.toUpperCase() as TimetableDayOfWeek;
      if (grouped[d]) grouped[d].push(s);
    }
    for (const d of DAYS) {
      grouped[d].sort((a, b) => a.start_minute - b.start_minute || a.section_name.localeCompare(b.section_name));
    }
    return grouped;
  }, [filteredSlots]);

  const clearAlerts = () => {
    setBannerSuccess(null);
    setBannerError(null);
  };

  const openCreateVersionPanel = (cloneSourceId?: string) => {
    clearAlerts();
    setShowPublishConfirm(false);
    setCloneFromId(cloneSourceId || '');
    if (selectedVersion?.academic_term) {
      setNewTerm(selectedVersion.academic_term);
    }
    setShowCreateVersion(true);
  };

  const handleCreateVersion = async (e: React.FormEvent) => {
    e.preventDefault();
    if (newTerm.trim().length < 2) {
      setBannerError('Please provide an academic term (at least 2 characters).');
      return;
    }
    setMutating(true);
    clearAlerts();
    try {
      const created = await hodApi.createTimetableVersion({
        academic_term: newTerm.trim(),
        clone_from_version_id: cloneFromId || null,
      });
      setShowCreateVersion(false);
      setSelectedVersionId(created.id);
      await loadWorkspace(created.id);
      setBannerSuccess(
        cloneFromId
          ? `Created Draft v${created.version_number} (${created.academic_term}) with ${created.slot_count} cloned slot(s).`
          : `Created empty Draft v${created.version_number} (${created.academic_term}).`
      );
    } catch (err: any) {
      setBannerError(err?.response?.data?.error?.message || 'Failed to create draft timetable version.');
    } finally {
      setMutating(false);
    }
  };

  const handleStatusTransition = async (target: TimetableTargetStatus) => {
    if (!selectedVersion) return;
    setMutating(true);
    clearAlerts();
    try {
      const updated = await hodApi.transitionTimetableVersionStatus(selectedVersion.id, target);
      await loadWorkspace(updated.id);
      setBannerSuccess(
        `Version v${updated.version_number} (${updated.academic_term}) transitioned to ${updated.approval_status}.`
      );
    } catch (err: any) {
      setBannerError(err?.response?.data?.error?.message || `Failed to transition status to ${target}.`);
    } finally {
      setMutating(false);
    }
  };

  const handleConfirmPublish = async () => {
    if (!selectedVersion) return;
    setMutating(true);
    clearAlerts();
    try {
      const res = await hodApi.publishTimetableVersion(selectedVersion.id, publishNotes.trim() || undefined);
      setShowPublishConfirm(false);
      setPublishNotes('');
      await loadWorkspace(res.published_version.id);
      setBannerSuccess(
        `Published v${res.published_version.version_number} (${res.published_version.academic_term}). Audit ledger block #${res.audit_block_index} recorded.`
      );
    } catch (err: any) {
      setBannerError(err?.response?.data?.error?.message || 'Unable to publish timetable version.');
    } finally {
      setMutating(false);
    }
  };

  const openAddSlotModal = (presetDay?: TimetableDayOfWeek) => {
    if (!isEditable) return;
    clearAlerts();
    setEditingSlot(null);
    setSlotDay(presetDay ?? activeDay);
    setSlotStartTime('09:00');
    setSlotEndTime('10:00');
    setSlotSubjectId(activeSubjects[0]?.id ?? '');
    setSlotSectionId(activeSections[0]?.id ?? '');
    setSlotFacultyId(activeFaculty[0]?.id ?? '');
    setSlotRoomId(activeClassrooms[0]?.id ?? '');
    setSlotFormError(null);
    setSlotConflicts([]);
    setSlotModalOpen(true);
  };

  const openEditSlotModal = (slot: TimetableSlotItem) => {
    if (!isEditable) return;
    clearAlerts();
    setEditingSlot(slot);
    setSlotDay(slot.day_of_week.toUpperCase() as TimetableDayOfWeek);
    setSlotStartTime(slot.start_time);
    setSlotEndTime(slot.end_time);
    setSlotSubjectId(slot.subject_id);
    setSlotSectionId(slot.section_id);
    setSlotFacultyId(slot.faculty_id);
    setSlotRoomId(slot.room_id);
    setSlotFormError(null);
    setSlotConflicts([]);
    setSlotModalOpen(true);
  };

  const handleSaveSlot = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedVersion) return;
    const startMin = hhmmToMinutes(slotStartTime);
    const endMin = hhmmToMinutes(slotEndTime);
    if (startMin < 0 || endMin <= startMin || endMin - startMin < 15) {
      setSlotFormError('Please select a valid start and end time (at least 15 minutes apart).');
      return;
    }
    if (!slotSubjectId || !slotSectionId || !slotFacultyId || !slotRoomId) {
      setSlotFormError('Subject, section, faculty, and classroom are all required.');
      return;
    }

    setMutating(true);
    setSlotFormError(null);
    setSlotConflicts([]);
    try {
      const payload = {
        day_of_week: slotDay,
        start_minute: startMin,
        end_minute: endMin,
        subject_id: slotSubjectId,
        section_id: slotSectionId,
        faculty_id: slotFacultyId,
        room_id: slotRoomId,
      };
      if (editingSlot) {
        await hodApi.updateTimetableSlot(selectedVersion.id, editingSlot.id, payload);
        setSlotModalOpen(false);
        await loadWorkspace(selectedVersion.id);
        setBannerSuccess(`Updated ${slotDay} (${slotStartTime}–${slotEndTime}) slot.`);
      } else {
        await hodApi.createTimetableSlot(selectedVersion.id, payload);
        setSlotModalOpen(false);
        await loadWorkspace(selectedVersion.id);
        setBannerSuccess(`Added ${slotDay} (${slotStartTime}–${slotEndTime}) slot to Draft v${selectedVersion.version_number}.`);
      }
    } catch (err: any) {
      const apiErr = err?.response?.data?.error;
      setSlotFormError(apiErr?.message || 'Unable to save timetable slot.');
      if (Array.isArray(apiErr?.details)) {
        setSlotConflicts(apiErr.details as TimetableSlotConflictItem[]);
      }
    } finally {
      setMutating(false);
    }
  };

  const handleDeleteSlot = async (slotId: string) => {
    if (!selectedVersion) return;
    setMutating(true);
    clearAlerts();
    try {
      await hodApi.deleteTimetableSlot(selectedVersion.id, slotId);
      setConfirmDeleteSlotId(null);
      await loadWorkspace(selectedVersion.id);
      setBannerSuccess('Removed slot from timetable draft.');
    } catch (err: any) {
      setBannerError(err?.response?.data?.error?.message || 'Unable to remove timetable slot.');
    } finally {
      setMutating(false);
    }
  };

  return (
    <div className="space-y-6 animate-in fade-in duration-200">
      <PageHeader
        eyebrow="Department Governance · Timetable Pipeline"
        title="Timetable Management"
        description="Manage versioned weekly schedules, resolve faculty/room/section collisions, and atomically publish to Student & Faculty portals."
        actions={
          <div className="flex flex-wrap items-center gap-2">
            {selectedVersion && (
              <StatusPill
                variant={versionStatusVariant(selectedVersion.approval_status)}
                label={`v${selectedVersion.version_number} · ${selectedVersion.approval_status}`}
                pulse={selectedVersion.approval_status === 'PUBLISHED'}
              />
            )}
            <Button
              variant="secondary"
              size="sm"
              onClick={() => openCreateVersionPanel(undefined)}
              leftIcon={<Plus className="w-3.5 h-3.5" />}
            >
              New Draft
            </Button>
            {selectedVersion && (
              <Button
                variant="secondary"
                size="sm"
                onClick={() => openCreateVersionPanel(selectedVersion.id)}
                leftIcon={<Copy className="w-3.5 h-3.5" />}
              >
                Clone Version
              </Button>
            )}
            <Button
              variant="ghost"
              size="sm"
              onClick={() => loadWorkspace(selectedVersionId)}
              disabled={loading}
              leftIcon={<RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />}
            >
              Refresh
            </Button>
          </div>
        }
      />

      {bannerSuccess && (
        <div
          role="status"
          className="p-3.5 rounded-xl bg-emerald-500/10 border border-emerald-500/25 text-xs text-emerald-700 flex items-center justify-between gap-2"
        >
          <span className="flex items-center gap-2">
            <CheckCircle2 className="w-4 h-4 shrink-0" />
            <span>{bannerSuccess}</span>
          </span>
          <button
            type="button"
            onClick={() => setBannerSuccess(null)}
            aria-label="Dismiss notification"
            className="p-1 rounded hover:bg-emerald-500/15"
          >
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      )}

      {bannerError && (
        <div
          role="alert"
          className="p-3.5 rounded-xl bg-rose-500/10 border border-rose-500/25 text-xs text-rose-700 flex items-center justify-between gap-2"
        >
          <span className="flex items-center gap-2">
            <AlertCircle className="w-4 h-4 shrink-0" />
            <span>{bannerError}</span>
          </span>
          <button
            type="button"
            onClick={() => setBannerError(null)}
            aria-label="Dismiss error"
            className="p-1 rounded hover:bg-rose-500/15"
          >
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      )}

      {/* Create / Clone Draft Panel */}
      {showCreateVersion && (
        <SurfacePanel variant="deep" className="p-5 border border-teal/35 space-y-4">
          <div className="flex items-center justify-between">
            <h3 className="text-sm font-bold text-text-primary flex items-center gap-2">
              <Copy className="w-4 h-4 text-teal" />
              <span>{cloneFromId ? 'Clone Timetable Version to New Draft' : 'Create Blank Draft Timetable Version'}</span>
            </h3>
            <button
              type="button"
              onClick={() => setShowCreateVersion(false)}
              className="p-1 text-text-muted hover:text-text-primary"
              aria-label="Close new draft form"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
          <form onSubmit={handleCreateVersion} className="grid grid-cols-1 sm:grid-cols-3 gap-3 items-end">
            <div>
              <label htmlFor="tt-term-input" className="text-[11px] font-mono uppercase text-text-muted block mb-1">
                Academic Term
              </label>
              <input
                id="tt-term-input"
                type="text"
                value={newTerm}
                onChange={(e) => setNewTerm(e.target.value)}
                placeholder="e.g. Fall 2026"
                maxLength={32}
                required
                className="w-full h-9 bg-surface-raised text-text-primary text-xs rounded-lg border border-input-border px-2.5 focus-ring"
              />
            </div>
            <div>
              <label htmlFor="tt-clone-select" className="text-[11px] font-mono uppercase text-text-muted block mb-1">
                Clone Slots From (Optional)
              </label>
              <select
                id="tt-clone-select"
                value={cloneFromId}
                onChange={(e) => setCloneFromId(e.target.value)}
                className="w-full h-9 bg-surface-raised text-text-primary text-xs rounded-lg border border-input-border px-2.5 focus-ring"
              >
                <option value="">Start empty (0 slots)</option>
                {(workspace?.versions ?? []).map((v) => (
                  <option key={v.id} value={v.id}>
                    v{v.version_number} · {v.academic_term} ({v.approval_status}, {v.slot_count} slots)
                  </option>
                ))}
              </select>
            </div>
            <div className="flex items-center gap-2">
              <Button type="submit" variant="primary" size="sm" isLoading={mutating}>
                Create Draft
              </Button>
              <Button type="button" variant="ghost" size="sm" onClick={() => setShowCreateVersion(false)}>
                Cancel
              </Button>
            </div>
          </form>
        </SurfacePanel>
      )}

      {loading && !workspace && <LoadingState label="Loading timetable workspace..." />}
      {!loading && error && !workspace && <ErrorState message={error} onRetry={() => loadWorkspace(selectedVersionId)} />}

      {workspace && (
        <>
          {/* Version Selector & Lifecycle Actions */}
          <SurfacePanel variant="deep" className="p-5 border border-glass-border space-y-4">
            <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-4">
              <div className="flex flex-col sm:flex-row sm:items-center gap-3 flex-1 min-w-0">
                <label htmlFor="version-selector" className="text-xs font-semibold text-text-secondary shrink-0">
                  Selected Version:
                </label>
                {workspace.versions.length === 0 ? (
                  <span className="text-xs text-text-muted">No timetable versions created yet. Click New Draft to start.</span>
                ) : (
                  <select
                    id="version-selector"
                    value={selectedVersion?.id ?? ''}
                    onChange={(e) => {
                      setShowPublishConfirm(false);
                      setConfirmDeleteSlotId(null);
                      setSelectedVersionId(e.target.value);
                    }}
                    className="h-9 bg-surface-raised text-text-primary text-xs rounded-lg border border-input-border px-3 focus-ring max-w-md"
                  >
                    {workspace.versions.map((v) => (
                      <option key={v.id} value={v.id}>
                        v{v.version_number} · {v.academic_term} · {v.approval_status} ({v.slot_count} slots)
                      </option>
                    ))}
                  </select>
                )}
              </div>

              {selectedVersion && (
                <div className="flex flex-wrap items-center gap-2">
                  {selectedVersion.is_editable && (
                    <Button
                      variant="primary"
                      size="sm"
                      disabled={mutating}
                      onClick={() => openAddSlotModal()}
                      leftIcon={<Plus className="w-3.5 h-3.5" />}
                    >
                      Add Slot
                    </Button>
                  )}

                  {selectedVersion.approval_status === 'DRAFT' && (
                    <Button
                      variant="secondary"
                      size="sm"
                      disabled={mutating}
                      onClick={() => handleStatusTransition('SUBMITTED')}
                      leftIcon={<Send className="w-3.5 h-3.5" />}
                    >
                      Submit
                    </Button>
                  )}

                  {selectedVersion.approval_status === 'SUBMITTED' && (
                    <>
                      <Button
                        variant="secondary"
                        size="sm"
                        disabled={mutating}
                        onClick={() => handleStatusTransition('DRAFT')}
                      >
                        Reopen Draft
                      </Button>
                      <Button
                        variant="danger"
                        size="sm"
                        disabled={mutating}
                        onClick={() => handleStatusTransition('REJECTED')}
                      >
                        Reject
                      </Button>
                    </>
                  )}

                  {selectedVersion.approval_status === 'REJECTED' && (
                    <Button
                      variant="secondary"
                      size="sm"
                      disabled={mutating}
                      onClick={() => handleStatusTransition('DRAFT')}
                    >
                      Reopen Draft
                    </Button>
                  )}

                  {(selectedVersion.approval_status === 'DRAFT' ||
                    selectedVersion.approval_status === 'SUBMITTED') && (
                    <Button
                      variant="secondary"
                      size="sm"
                      disabled={mutating || selectedVersion.slot_count === 0}
                      title={
                        selectedVersion.slot_count === 0
                          ? 'Add at least one slot before publishing'
                          : 'Publish this version as the active timetable'
                      }
                      onClick={() => setShowPublishConfirm(true)}
                      leftIcon={<ShieldCheck className="w-3.5 h-3.5 text-emerald-700" />}
                    >
                      Publish Version
                    </Button>
                  )}

                  {selectedVersion.approval_status !== 'ARCHIVED' && (
                    <Button
                      variant="ghost"
                      size="sm"
                      disabled={mutating}
                      onClick={() => handleStatusTransition('ARCHIVED')}
                      leftIcon={<Archive className="w-3.5 h-3.5" />}
                    >
                      Archive
                    </Button>
                  )}
                </div>
              )}
            </div>

            {selectedVersion && (
              <div className="flex flex-wrap items-center justify-between gap-2 pt-3 border-t border-glass-border text-[11px] text-text-secondary">
                <div className="flex flex-wrap items-center gap-3 font-mono">
                  <span>{selectedVersion.slot_count} total slot{selectedVersion.slot_count === 1 ? '' : 's'}</span>
                  {selectedVersion.published_at && (
                    <span>Published {new Date(selectedVersion.published_at).toLocaleString()}</span>
                  )}
                  {selectedVersion.created_by_name && (
                    <span>Created by {selectedVersion.created_by_name}</span>
                  )}
                </div>
                {!selectedVersion.is_editable && (
                  <span className="inline-flex items-center gap-1.5 text-text-muted">
                    <Lock className="w-3.5 h-3.5" />
                    <span>
                      Locked ({selectedVersion.approval_status}). Clone into a new Draft to make schedule edits.
                    </span>
                  </span>
                )}
              </div>
            )}

            {/* Publish Confirmation Box */}
            {showPublishConfirm && selectedVersion && (
              <div className="p-4 rounded-xl bg-emerald-500/5 border border-emerald-500/30 space-y-3">
                <div className="flex items-start gap-2.5">
                  <ShieldCheck className="w-4 h-4 text-emerald-700 shrink-0 mt-0.5" />
                  <div className="space-y-1 text-xs">
                    <h4 className="font-bold text-text-primary">
                      Confirm Atomic Publish: v{selectedVersion.version_number} · {selectedVersion.academic_term} ({selectedVersion.slot_count} slots)
                    </h4>
                    <p className="text-text-secondary leading-relaxed">
                      Publishing activates this timetable for Students and Faculty immediately, automatically archives any previously published department version, and records an immutable SHA-256 block in the administrative audit ledger.
                    </p>
                  </div>
                </div>
                <div className="flex flex-col sm:flex-row sm:items-end gap-2">
                  <div className="flex-1">
                    <label htmlFor="publish-notes" className="text-[10px] font-mono uppercase text-text-muted block mb-1">
                      Release / Audit Notes (Optional)
                    </label>
                    <input
                      id="publish-notes"
                      type="text"
                      value={publishNotes}
                      onChange={(e) => setPublishNotes(e.target.value)}
                      placeholder="e.g. Updated CS lab room allocations for Fall 2026"
                      maxLength={500}
                      className="w-full h-9 bg-surface-raised text-text-primary text-xs rounded-lg border border-input-border px-2.5 focus-ring"
                    />
                  </div>
                  <Button variant="primary" size="sm" isLoading={mutating} onClick={handleConfirmPublish}>
                    Confirm Publish
                  </Button>
                  <Button variant="ghost" size="sm" onClick={() => setShowPublishConfirm(false)} disabled={mutating}>
                    Cancel
                  </Button>
                </div>
              </div>
            )}
          </SurfacePanel>

          {/* Filters & View Switch */}
          {selectedVersion && (
            <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-3">
              <div className="flex flex-wrap items-center gap-2">
                <div className="flex items-center gap-1 p-1 rounded-xl bg-surface-deep border border-glass-border">
                  <button
                    type="button"
                    onClick={() => setViewMode('weekly')}
                    className={`px-3 py-1.5 rounded-lg text-xs font-medium transition-colors focus-ring ${
                      viewMode === 'weekly'
                        ? 'bg-teal text-white font-semibold'
                        : 'text-text-secondary hover:text-text-primary'
                    }`}
                  >
                    Weekly Matrix
                  </button>
                  <button
                    type="button"
                    onClick={() => setViewMode('day')}
                    className={`px-3 py-1.5 rounded-lg text-xs font-medium transition-colors focus-ring ${
                      viewMode === 'day'
                        ? 'bg-teal text-white font-semibold'
                        : 'text-text-secondary hover:text-text-primary'
                    }`}
                  >
                    Day View
                  </button>
                </div>

                {viewMode === 'day' && (
                  <div className="flex items-center gap-1 p-1 rounded-xl bg-surface-deep border border-glass-border overflow-x-auto">
                    {DAYS.map((d) => (
                      <button
                        key={d}
                        type="button"
                        onClick={() => setActiveDay(d)}
                        className={`px-2.5 py-1.5 rounded-lg text-[11px] font-medium transition-colors focus-ring whitespace-nowrap ${
                          activeDay === d
                            ? 'bg-teal text-white font-semibold'
                            : 'text-text-secondary hover:text-text-primary'
                        }`}
                      >
                        {d.slice(0, 3)} ({slotsByDay[d].length})
                      </button>
                    ))}
                  </div>
                )}
              </div>

              <div className="flex flex-wrap items-center gap-2 text-xs">
                <select
                  aria-label="Filter by section"
                  value={filterSectionId}
                  onChange={(e) => setFilterSectionId(e.target.value)}
                  className="h-9 bg-surface-deep text-text-primary text-xs rounded-lg border border-glass-border px-2.5 focus-ring"
                >
                  <option value="">All Sections</option>
                  {(catalog?.sections ?? []).map((sec) => (
                    <option key={sec.id} value={sec.id}>
                      Sec {sec.name}
                    </option>
                  ))}
                </select>
                <select
                  aria-label="Filter by faculty"
                  value={filterFacultyId}
                  onChange={(e) => setFilterFacultyId(e.target.value)}
                  className="h-9 bg-surface-deep text-text-primary text-xs rounded-lg border border-glass-border px-2.5 focus-ring"
                >
                  <option value="">All Faculty</option>
                  {(catalog?.faculty ?? []).map((f) => (
                    <option key={f.id} value={f.id}>
                      {f.full_name}
                    </option>
                  ))}
                </select>
                <select
                  aria-label="Filter by classroom"
                  value={filterRoomId}
                  onChange={(e) => setFilterRoomId(e.target.value)}
                  className="h-9 bg-surface-deep text-text-primary text-xs rounded-lg border border-glass-border px-2.5 focus-ring"
                >
                  <option value="">All Rooms</option>
                  {(catalog?.classrooms ?? []).map((r) => (
                    <option key={r.id} value={r.id}>
                      {r.room_number} ({r.building})
                    </option>
                  ))}
                </select>
              </div>
            </div>
          )}

          {/* Weekly Matrix View */}
          {selectedVersion && viewMode === 'weekly' && (
            <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-4">
              {DAYS.map((day) => {
                const items = slotsByDay[day];
                return (
                  <SurfacePanel key={day} variant="deep" className="p-4 border border-glass-border space-y-3">
                    <div className="flex items-center justify-between pb-2 border-b border-glass-border">
                      <span className="text-xs font-bold tracking-wide text-text-primary flex items-center gap-1.5">
                        <Calendar className="w-3.5 h-3.5 text-teal" />
                        <span>{day}</span>
                      </span>
                      <div className="flex items-center gap-2">
                        <span className="text-[10px] font-mono text-text-muted">{items.length} slots</span>
                        {isEditable && (
                          <button
                            type="button"
                            onClick={() => openAddSlotModal(day)}
                            className="p-1 rounded hover:bg-teal/15 text-teal focus-ring"
                            title={`Add slot on ${day}`}
                            aria-label={`Add slot on ${day}`}
                          >
                            <Plus className="w-3.5 h-3.5" />
                          </button>
                        )}
                      </div>
                    </div>

                    {items.length === 0 ? (
                      <p className="text-xs text-text-muted py-4 text-center">No scheduled lectures.</p>
                    ) : (
                      <div className="space-y-2">
                        {items.map((slot) => (
                          <div
                            key={slot.id}
                            className="p-3 rounded-xl bg-surface-raised border border-glass-border space-y-1.5 text-xs"
                          >
                            <div className="flex items-center justify-between gap-2">
                              <span className="font-mono text-[11px] font-semibold text-teal flex items-center gap-1">
                                <Clock className="w-3 h-3" />
                                {slot.start_time}–{slot.end_time}
                              </span>
                              <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-surface-deep border border-glass-border text-text-secondary">
                                Sec {slot.section_name}
                              </span>
                            </div>

                            <div className="font-semibold text-text-primary truncate" title={`${slot.subject_code} · ${slot.subject_name}`}>
                              {slot.subject_code} · {slot.subject_name}
                            </div>

                            <div className="text-[11px] text-text-secondary flex flex-wrap items-center justify-between gap-1">
                              <span>{slot.faculty_name}</span>
                              <span className="font-mono text-text-muted">{slot.room_number}</span>
                            </div>

                            {isEditable && (
                              <div className="pt-1.5 border-t border-glass-border/70 flex items-center justify-end gap-2">
                                <button
                                  type="button"
                                  onClick={() => openEditSlotModal(slot)}
                                  className="inline-flex items-center gap-1 text-[11px] text-text-secondary hover:text-teal focus-ring"
                                >
                                  <Edit3 className="w-3 h-3" /> Edit
                                </button>
                                {confirmDeleteSlotId === slot.id ? (
                                  <span className="inline-flex items-center gap-1">
                                    <button
                                      type="button"
                                      onClick={() => handleDeleteSlot(slot.id)}
                                      disabled={mutating}
                                      className="text-[11px] font-semibold text-rose-700 hover:underline"
                                    >
                                      Confirm Delete
                                    </button>
                                    <button
                                      type="button"
                                      onClick={() => setConfirmDeleteSlotId(null)}
                                      className="text-[11px] text-text-muted"
                                    >
                                      Cancel
                                    </button>
                                  </span>
                                ) : (
                                  <button
                                    type="button"
                                    onClick={() => setConfirmDeleteSlotId(slot.id)}
                                    className="inline-flex items-center gap-1 text-[11px] text-rose-700 hover:text-rose-800 focus-ring"
                                  >
                                    <Trash2 className="w-3 h-3" /> Delete
                                  </button>
                                )}
                              </div>
                            )}
                          </div>
                        ))}
                      </div>
                    )}
                  </SurfacePanel>
                );
              })}
            </div>
          )}

          {/* Day Agenda View */}
          {selectedVersion && viewMode === 'day' && (
            <>
              {slotsByDay[activeDay].length === 0 ? (
                <EmptyState
                  title={`No slots on ${activeDay.toLowerCase()}`}
                  description={
                    isEditable
                      ? 'Click Add Slot to schedule a lecture for this day.'
                      : 'No lectures scheduled for this day in the selected version.'
                  }
                />
              ) : (
                <div className="space-y-2.5">
                  {slotsByDay[activeDay].map((slot) => (
                    <SurfacePanel key={slot.id} variant="deep" className="p-4 border border-glass-border">
                      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 text-xs">
                        <div className="flex items-center gap-3 min-w-0">
                          <span className="font-mono text-[11px] text-teal w-28 shrink-0 flex items-center gap-1">
                            <Clock className="w-3 h-3" />
                            {slot.start_time}–{slot.end_time}
                          </span>
                          <div className="min-w-0">
                            <span className="font-semibold text-text-primary block truncate">
                              {slot.subject_code} · {slot.subject_name}
                            </span>
                            <span className="text-[11px] text-text-muted block">
                              Section {slot.section_name} · {slot.room_number} ({slot.building}) · {slot.faculty_name}
                            </span>
                          </div>
                        </div>

                        <div className="flex items-center gap-2 shrink-0">
                          <StatusPill variant="neutral" label={slot.day_of_week} />
                          {isEditable && (
                            <>
                              <Button variant="ghost" size="sm" onClick={() => openEditSlotModal(slot)}>
                                Edit
                              </Button>
                              {confirmDeleteSlotId === slot.id ? (
                                <Button
                                  variant="danger"
                                  size="sm"
                                  disabled={mutating}
                                  onClick={() => handleDeleteSlot(slot.id)}
                                >
                                  Confirm Delete
                                </Button>
                              ) : (
                                <Button
                                  variant="ghost"
                                  size="sm"
                                  onClick={() => setConfirmDeleteSlotId(slot.id)}
                                >
                                  Delete
                                </Button>
                              )}
                            </>
                          )}
                        </div>
                      </div>
                    </SurfacePanel>
                  ))}
                </div>
              )}
            </>
          )}
        </>
      )}

      {/* Add / Edit Slot Modal */}
      {slotModalOpen && selectedVersion && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/60 backdrop-blur-sm animate-in fade-in duration-150"
          role="dialog"
          aria-modal="true"
          aria-labelledby="slot-editor-title"
        >
          <div className="w-full max-w-lg rounded-2xl bg-surface-deep border border-glass-border shadow-glass-card overflow-hidden">
            <div className="px-6 py-4 border-b border-glass-border flex items-center justify-between">
              <div>
                <h3 id="slot-editor-title" className="text-sm font-bold text-text-primary">
                  {editingSlot ? 'Edit Timetable Slot' : 'Add Timetable Slot'}
                </h3>
                <p className="text-[11px] font-mono text-text-muted mt-0.5">
                  v{selectedVersion.version_number} · {selectedVersion.academic_term} ({selectedVersion.approval_status})
                </p>
              </div>
              <button
                type="button"
                onClick={() => !mutating && setSlotModalOpen(false)}
                className="p-1.5 rounded-lg text-text-muted hover:text-text-primary focus-ring"
                aria-label="Close slot editor"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            <form onSubmit={handleSaveSlot} className="p-6 space-y-4 text-xs">
              {slotFormError && (
                <div role="alert" className="p-3 rounded-xl bg-rose-500/10 border border-rose-500/30 text-rose-700 space-y-2">
                  <div className="flex items-start gap-2 font-medium">
                    <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
                    <span>{slotFormError}</span>
                  </div>
                  {slotConflicts.length > 0 && (
                    <ul className="space-y-1 pl-6 text-[11px]">
                      {slotConflicts.map((c, idx) => (
                        <li key={`${c.conflicting_slot_id}-${idx}`} className="font-mono">
                          [{c.conflict_type} COLLISION] {c.day_of_week} {c.start_time}–{c.end_time} · {c.subject_code} (Sec {c.section_name}, Room {c.room_number}, {c.faculty_name})
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              )}

              <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                <div>
                  <label htmlFor="slot-day" className="text-[11px] font-mono uppercase text-text-muted block mb-1">
                    Day of Week
                  </label>
                  <select
                    id="slot-day"
                    value={slotDay}
                    onChange={(e) => setSlotDay(e.target.value as TimetableDayOfWeek)}
                    className="w-full h-9 bg-surface-raised text-text-primary rounded-lg border border-input-border px-2 focus-ring"
                  >
                    {DAYS.map((d) => (
                      <option key={d} value={d}>
                        {d}
                      </option>
                    ))}
                  </select>
                </div>
                <div>
                  <label htmlFor="slot-start" className="text-[11px] font-mono uppercase text-text-muted block mb-1">
                    Start Time
                  </label>
                  <input
                    id="slot-start"
                    type="time"
                    value={slotStartTime}
                    onChange={(e) => setSlotStartTime(e.target.value)}
                    required
                    className="w-full h-9 bg-surface-raised text-text-primary rounded-lg border border-input-border px-2 focus-ring font-mono"
                  />
                </div>
                <div>
                  <label htmlFor="slot-end" className="text-[11px] font-mono uppercase text-text-muted block mb-1">
                    End Time
                  </label>
                  <input
                    id="slot-end"
                    type="time"
                    value={slotEndTime}
                    onChange={(e) => setSlotEndTime(e.target.value)}
                    required
                    className="w-full h-9 bg-surface-raised text-text-primary rounded-lg border border-input-border px-2 focus-ring font-mono"
                  />
                </div>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div>
                  <label htmlFor="slot-subject" className="text-[11px] font-mono uppercase text-text-muted block mb-1">
                    Subject
                  </label>
                  <select
                    id="slot-subject"
                    value={slotSubjectId}
                    onChange={(e) => setSlotSubjectId(e.target.value)}
                    required
                    className="w-full h-9 bg-surface-raised text-text-primary rounded-lg border border-input-border px-2 focus-ring"
                  >
                    {activeSubjects.map((sub) => (
                      <option key={sub.id} value={sub.id}>
                        {sub.code} · {sub.name}
                      </option>
                    ))}
                  </select>
                </div>
                <div>
                  <label htmlFor="slot-section" className="text-[11px] font-mono uppercase text-text-muted block mb-1">
                    Section
                  </label>
                  <select
                    id="slot-section"
                    value={slotSectionId}
                    onChange={(e) => setSlotSectionId(e.target.value)}
                    required
                    className="w-full h-9 bg-surface-raised text-text-primary rounded-lg border border-input-border px-2 focus-ring"
                  >
                    {activeSections.map((sec) => (
                      <option key={sec.id} value={sec.id}>
                        {sec.name} ({sec.batch_name})
                      </option>
                    ))}
                  </select>
                </div>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div>
                  <label htmlFor="slot-faculty" className="text-[11px] font-mono uppercase text-text-muted block mb-1">
                    Faculty
                  </label>
                  <select
                    id="slot-faculty"
                    value={slotFacultyId}
                    onChange={(e) => setSlotFacultyId(e.target.value)}
                    required
                    className="w-full h-9 bg-surface-raised text-text-primary rounded-lg border border-input-border px-2 focus-ring"
                  >
                    {activeFaculty.map((f) => (
                      <option key={f.id} value={f.id}>
                        {f.full_name} ({f.employee_code})
                      </option>
                    ))}
                  </select>
                </div>
                <div>
                  <label htmlFor="slot-room" className="text-[11px] font-mono uppercase text-text-muted block mb-1">
                    Classroom
                  </label>
                  <select
                    id="slot-room"
                    value={slotRoomId}
                    onChange={(e) => setSlotRoomId(e.target.value)}
                    required
                    className="w-full h-9 bg-surface-raised text-text-primary rounded-lg border border-input-border px-2 focus-ring"
                  >
                    {activeClassrooms.map((r) => (
                      <option key={r.id} value={r.id}>
                        {r.room_number} · {r.building} (Cap {r.desk_capacity})
                      </option>
                    ))}
                  </select>
                </div>
              </div>

              <div className="pt-2 flex items-center justify-end gap-2">
                <Button type="button" variant="ghost" size="sm" disabled={mutating} onClick={() => setSlotModalOpen(false)}>
                  Cancel
                </Button>
                <Button type="submit" variant="primary" size="sm" isLoading={mutating}>
                  {editingSlot ? 'Save Changes' : 'Add Slot'}
                </Button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
};
