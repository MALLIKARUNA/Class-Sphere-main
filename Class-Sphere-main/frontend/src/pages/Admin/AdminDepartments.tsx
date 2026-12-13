import React, { useCallback, useEffect, useState } from 'react';
import {
  AlertTriangle,
  Building,
  CheckCircle2,
  Eye,
  Link2,
  Pencil,
  Plus,
  Power,
  RefreshCw,
  Search,
  ShieldCheck,
  Users,
  X,
} from 'lucide-react';
import { adminApi } from '../../services/api';
import { useApiQuery } from '../../hooks/useApiQuery';
import {
  AdminDepartmentDetailResponse,
  AdminDepartmentSummary,
} from '../../types';
import { PageHeader } from '../../components/ui/PageHeader';
import { SurfacePanel } from '../../components/ui/SurfacePanel';
import { StatusPill } from '../../components/ui/StatusPill';
import { Button } from '../../components/ui/Button';
import { Input } from '../../components/ui/Input';
import { LoadingState } from '../../components/ui/LoadingState';
import { ErrorState } from '../../components/ui/ErrorState';
import { EmptyState } from '../../components/ui/EmptyState';

type StatusFilter = 'all' | 'active' | 'inactive';

function extractApiError(err: unknown, fallback: string): string {
  const axiosErr = err as {
    response?: {
      data?: {
        error?: { message?: string; code?: string };
        detail?: string | Array<{ msg?: string }>;
      };
    };
    message?: string;
  };
  const apiMessage = axiosErr?.response?.data?.error?.message;
  if (apiMessage) return apiMessage;
  const detail = axiosErr?.response?.data?.detail;
  if (typeof detail === 'string') return detail;
  if (Array.isArray(detail) && detail.length > 0 && detail[0]?.msg) {
    return detail[0].msg;
  }
  return axiosErr?.message || fallback;
}

export const AdminDepartments: React.FC = () => {
  const [searchInput, setSearchInput] = useState('');
  const [debouncedSearch, setDebouncedSearch] = useState('');
  const [statusFilter, setStatusFilter] = useState<StatusFilter>('all');

  const [banner, setBanner] = useState<{
    type: 'success' | 'info' | 'error';
    text: string;
  } | null>(null);

  // Create modal state
  const [showCreateModal, setShowCreateModal] = useState(false);
  const [createCode, setCreateCode] = useState('');
  const [createName, setCreateName] = useState('');
  const [createSubmitting, setCreateSubmitting] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);

  // Edit modal state
  const [editTarget, setEditTarget] = useState<AdminDepartmentSummary | null>(null);
  const [editCode, setEditCode] = useState('');
  const [editName, setEditName] = useState('');
  const [editSubmitting, setEditSubmitting] = useState(false);
  const [editError, setEditError] = useState<string | null>(null);

  // Detail modal state
  const [detailTargetId, setDetailTargetId] = useState<string | null>(null);
  const [detailData, setDetailData] = useState<AdminDepartmentDetailResponse | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);

  // Deactivation confirmation modal state (fails safely if active user count check fails)
  const [deactivateTarget, setDeactivateTarget] = useState<AdminDepartmentSummary | null>(null);
  const [deactivateDetail, setDeactivateDetail] = useState<AdminDepartmentDetailResponse | null>(
    null
  );
  const [deactivateCountLoading, setDeactivateCountLoading] = useState(false);
  const [deactivateCountError, setDeactivateCountError] = useState<string | null>(null);
  const [deactivateSubmitting, setDeactivateSubmitting] = useState(false);
  const [deactivateSubmitError, setDeactivateSubmitError] = useState<string | null>(null);

  // Reactivate busy tracker
  const [activatingId, setActivatingId] = useState<string | null>(null);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedSearch(searchInput.trim());
    }, 200);
    return () => window.clearTimeout(timer);
  }, [searchInput]);

  const { data, loading, error, refetch } = useApiQuery(
    () =>
      adminApi.listDepartments({
        search: debouncedSearch || undefined,
        is_active:
          statusFilter === 'all' ? undefined : statusFilter === 'active',
      }),
    [debouncedSearch, statusFilter]
  );

  const loadDepartmentDetail = useCallback(async (deptId: string) => {
    setDetailTargetId(deptId);
    setDetailData(null);
    setDetailError(null);
    setDetailLoading(true);
    try {
      const res = await adminApi.getDepartment(deptId);
      setDetailData(res);
    } catch (err) {
      setDetailError(extractApiError(err, 'Unable to load department details.'));
    } finally {
      setDetailLoading(false);
    }
  }, []);

  const loadDeactivateCountCheck = useCallback(async (dept: AdminDepartmentSummary) => {
    setDeactivateTarget(dept);
    setDeactivateDetail(null);
    setDeactivateCountError(null);
    setDeactivateSubmitError(null);
    setDeactivateCountLoading(true);
    try {
      const res = await adminApi.getDepartment(dept.id);
      if (typeof res.active_users_count !== 'number' || Number.isNaN(res.active_users_count)) {
        throw new Error('Verified active user count was not present in API response.');
      }
      setDeactivateDetail(res);
    } catch (err) {
      setDeactivateCountError(
        extractApiError(
          err,
          'Could not retrieve verified active user count for this department.'
        )
      );
    } finally {
      setDeactivateCountLoading(false);
    }
  }, []);

  const openCreateModal = () => {
    setCreateCode('');
    setCreateName('');
    setCreateError(null);
    setShowCreateModal(true);
  };

  const handleCreateSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setCreateError(null);
    setCreateSubmitting(true);
    try {
      const created = await adminApi.createDepartment({
        code: createCode.trim().toUpperCase(),
        name: createName.trim(),
        is_active: true,
      });
      setShowCreateModal(false);
      setBanner({
        type: 'success',
        text: `Department ${created.code} (${created.name}) created with genesis audit block #${created.audit_block_index ?? 1}.`,
      });
      refetch();
    } catch (err) {
      setCreateError(extractApiError(err, 'Unable to create department.'));
    } finally {
      setCreateSubmitting(false);
    }
  };

  const openEditModal = (dept: AdminDepartmentSummary) => {
    setEditTarget(dept);
    setEditCode(dept.code);
    setEditName(dept.name);
    setEditError(null);
  };

  const handleEditSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!editTarget) return;
    setEditError(null);
    setEditSubmitting(true);
    try {
      const updated = await adminApi.updateDepartment(editTarget.id, {
        code: editCode.trim().toUpperCase(),
        name: editName.trim(),
      });
      setEditTarget(null);
      setBanner({
        type: updated.audit_block_index ? 'success' : 'info',
        text: updated.audit_block_index
          ? `Department ${updated.code} updated (audit block #${updated.audit_block_index}).`
          : `No changes detected for ${updated.code}.`,
      });
      refetch();
      if (detailTargetId === updated.id) {
        loadDepartmentDetail(updated.id);
      }
    } catch (err) {
      setEditError(extractApiError(err, 'Unable to update department.'));
    } finally {
      setEditSubmitting(false);
    }
  };

  const handleConfirmDeactivate = async () => {
    if (!deactivateTarget || !deactivateDetail || deactivateCountError) return;
    setDeactivateSubmitError(null);
    setDeactivateSubmitting(true);
    try {
      const updated = await adminApi.updateDepartment(deactivateTarget.id, {
        is_active: false,
      });
      setDeactivateTarget(null);
      setDeactivateDetail(null);
      setBanner({
        type: 'success',
        text: `Department ${updated.code} has been deactivated (audit block #${updated.audit_block_index ?? '-'}).`,
      });
      refetch();
      if (detailTargetId === updated.id) {
        loadDepartmentDetail(updated.id);
      }
    } catch (err) {
      setDeactivateSubmitError(extractApiError(err, 'Unable to deactivate department.'));
    } finally {
      setDeactivateSubmitting(false);
    }
  };

  const handleActivate = async (dept: AdminDepartmentSummary) => {
    setActivatingId(dept.id);
    try {
      const updated = await adminApi.updateDepartment(dept.id, { is_active: true });
      setBanner({
        type: 'success',
        text: `Department ${updated.code} activated (audit block #${updated.audit_block_index ?? '-'}).`,
      });
      refetch();
      if (detailTargetId === updated.id) {
        loadDepartmentDetail(updated.id);
      }
    } catch (err) {
      setBanner({
        type: 'error',
        text: extractApiError(err, `Unable to activate department ${dept.code}.`),
      });
    } finally {
      setActivatingId(null);
    }
  };

  const departments = data?.departments ?? [];
  const totalCount = data?.total_count ?? 0;
  const activeCount = data?.active_count ?? 0;
  const inactiveCount = data?.inactive_count ?? 0;

  return (
    <div className="space-y-8 animate-in fade-in duration-200">
      <PageHeader
        eyebrow="Institution Administration · Organization"
        title="Departments"
        description="Create, edit, inspect RLS-scoped resource metrics, and safely govern department active status across your institution."
        badge={<StatusPill variant="info" label="Institution Scope" />}
        actions={
          <Button
            variant="primary"
            size="md"
            onClick={openCreateModal}
            leftIcon={<Plus className="w-4 h-4" />}
          >
            Create Department
          </Button>
        }
      />

      {banner && (
        <div
          role="status"
          className={`p-3.5 rounded-xl border text-xs flex items-center justify-between gap-3 ${
            banner.type === 'success'
              ? 'bg-emerald-50 border-emerald-200 text-emerald-800'
              : banner.type === 'error'
              ? 'bg-rose-500/10 border-rose-500/25 text-rose-700'
              : 'bg-sky-500/10 border-sky-500/25 text-sky-800'
          }`}
        >
          <div className="flex items-center gap-2 min-w-0">
            <CheckCircle2 className="w-4 h-4 shrink-0" />
            <span>{banner.text}</span>
          </div>
          <button
            type="button"
            onClick={() => setBanner(null)}
            className="p-1 rounded-lg hover:bg-black/5 focus-ring shrink-0"
            aria-label="Dismiss notification"
          >
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      )}

      {/* KPI Overview */}
      <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
        <SurfacePanel variant="deep" className="p-5 space-y-1">
          <span className="text-[11px] font-semibold text-text-muted uppercase tracking-wider block">
            Total Departments
          </span>
          <span className="text-2xl font-bold font-mono text-text-primary block">
            {totalCount}
          </span>
          <span className="text-[11px] text-text-secondary block">
            Registered in this institution
          </span>
        </SurfacePanel>
        <SurfacePanel variant="deep" className="p-5 space-y-1">
          <span className="text-[11px] font-semibold text-text-muted uppercase tracking-wider block">
            Active
          </span>
          <span className="text-2xl font-bold font-mono text-emerald-700 block">
            {activeCount}
          </span>
          <span className="text-[11px] text-text-secondary block">
            Operational departments
          </span>
        </SurfacePanel>
        <SurfacePanel variant="deep" className="p-5 space-y-1">
          <span className="text-[11px] font-semibold text-text-muted uppercase tracking-wider block">
            Inactive
          </span>
          <span className="text-2xl font-bold font-mono text-text-secondary block">
            {inactiveCount}
          </span>
          <span className="text-[11px] text-text-secondary block">
            Soft-deactivated records preserved
          </span>
        </SurfacePanel>
      </div>

      {/* Filter Toolbar */}
      <SurfacePanel variant="deep" className="p-4">
        <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
          <div className="w-full md:max-w-sm">
            <Input
              aria-label="Search departments"
              placeholder="Search by code or name..."
              value={searchInput}
              onChange={(e) => setSearchInput(e.target.value)}
              leftIcon={<Search className="w-4 h-4" />}
              rightIcon={
                searchInput ? (
                  <button
                    type="button"
                    onClick={() => setSearchInput('')}
                    className="p-1 rounded hover:text-text-primary focus-ring"
                    aria-label="Clear search"
                  >
                    <X className="w-3.5 h-3.5" />
                  </button>
                ) : undefined
              }
            />
          </div>

          <div
            className="flex flex-wrap sm:flex-nowrap items-center gap-1.5 p-1 rounded-xl bg-surface-raised border border-glass-border w-full sm:w-fit max-w-full"
            role="group"
            aria-label="Filter departments by status"
          >
            {(
              [
                { key: 'all', label: `All (${totalCount})` },
                { key: 'active', label: `Active (${activeCount})` },
                { key: 'inactive', label: `Inactive (${inactiveCount})` },
              ] as const
            ).map((opt) => (
              <button
                key={opt.key}
                type="button"
                onClick={() => setStatusFilter(opt.key)}
                className={`px-3.5 py-2 rounded-lg text-xs font-medium transition-colors focus-ring ${
                  statusFilter === opt.key
                    ? 'bg-teal text-white font-semibold shadow-sm'
                    : 'text-text-secondary hover:text-text-primary'
                }`}
              >
                {opt.label}
              </button>
            ))}
          </div>
        </div>
      </SurfacePanel>

      {/* Main Content */}
      {loading && !data && <LoadingState label="Loading departments..." />}

      {!loading && error && (
        <ErrorState
          title="Unable to Load Departments"
          message={error}
          onRetry={refetch}
        />
      )}

      {!error && data && departments.length === 0 && (
        <EmptyState
          icon={<Building className="w-6 h-6" />}
          title="No matching departments"
          description={
            debouncedSearch || statusFilter !== 'all'
              ? 'Adjust your search term or status filter to view departments.'
              : 'Create your first department to organize academic cohorts, faculty, and classrooms.'
          }
          actionLabel={
            debouncedSearch || statusFilter !== 'all'
              ? 'Reset Filters'
              : 'Create Department'
          }
          onAction={() => {
            if (debouncedSearch || statusFilter !== 'all') {
              setSearchInput('');
              setStatusFilter('all');
            } else {
              openCreateModal();
            }
          }}
        />
      )}

      {!error && departments.length > 0 && (
        <div className="space-y-3">
          {/* Desktop Table View */}
          <SurfacePanel variant="deep" className="hidden md:block overflow-hidden">
            <div className="overflow-x-auto">
              <table className="w-full text-left border-collapse">
                <thead>
                  <tr className="border-b border-glass-border bg-surface-raised/60 text-[11px] font-mono uppercase tracking-wider text-text-muted">
                    <th className="py-3.5 px-5">Code</th>
                    <th className="py-3.5 px-4">Department Name</th>
                    <th className="py-3.5 px-4">Status</th>
                    <th className="py-3.5 px-4">Users</th>
                    <th className="py-3.5 px-5 text-right">Actions</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-glass-border text-sm">
                  {departments.map((dept) => (
                    <tr
                      key={dept.id}
                      className="hover:bg-surface-raised/40 transition-colors"
                    >
                      <td className="py-4 px-5">
                        <span className="inline-flex items-center px-2.5 py-1 rounded-lg bg-teal/10 border border-teal/20 font-mono text-xs font-semibold text-teal">
                          {dept.code}
                        </span>
                      </td>
                      <td className="py-4 px-4">
                        <p className="font-semibold text-text-primary">{dept.name}</p>
                        <p className="text-[11px] font-mono text-text-muted mt-0.5">
                          HOD {dept.hod_count} · Faculty {dept.faculty_count} · Students{' '}
                          {dept.student_count}
                        </p>
                      </td>
                      <td className="py-4 px-4">
                        <StatusPill
                          variant={dept.is_active ? 'present' : 'absent'}
                          label={dept.is_active ? 'Active' : 'Inactive'}
                        />
                      </td>
                      <td className="py-4 px-4">
                        <div className="font-mono text-xs text-text-primary">
                          {dept.active_users_count} active
                        </div>
                        <div className="font-mono text-[11px] text-text-muted">
                          {dept.users_count} total
                        </div>
                      </td>
                      <td className="py-4 px-5">
                        <div className="flex items-center justify-end gap-2">
                          <Button
                            variant="ghost"
                            size="sm"
                            onClick={() => loadDepartmentDetail(dept.id)}
                            leftIcon={<Eye className="w-3.5 h-3.5" />}
                          >
                            Details
                          </Button>
                          <Button
                            variant="secondary"
                            size="sm"
                            onClick={() => openEditModal(dept)}
                            leftIcon={<Pencil className="w-3.5 h-3.5" />}
                          >
                            Edit
                          </Button>
                          {dept.is_active ? (
                            <Button
                              variant="danger"
                              size="sm"
                              onClick={() => loadDeactivateCountCheck(dept)}
                              leftIcon={<Power className="w-3.5 h-3.5" />}
                            >
                              Deactivate
                            </Button>
                          ) : (
                            <Button
                              variant="primary"
                              size="sm"
                              isLoading={activatingId === dept.id}
                              onClick={() => handleActivate(dept)}
                              leftIcon={<Power className="w-3.5 h-3.5" />}
                            >
                              Activate
                            </Button>
                          )}
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </SurfacePanel>

          {/* Mobile Card View (< md) */}
          <div className="grid grid-cols-1 gap-3 md:hidden">
            {departments.map((dept) => (
              <SurfacePanel key={dept.id} variant="deep" className="p-4 space-y-3">
                <div className="flex items-start justify-between gap-2">
                  <div>
                    <span className="inline-flex items-center px-2 py-0.5 rounded bg-teal/10 border border-teal/20 font-mono text-xs font-semibold text-teal">
                      {dept.code}
                    </span>
                    <h3 className="text-sm font-semibold text-text-primary mt-1.5">
                      {dept.name}
                    </h3>
                  </div>
                  <StatusPill
                    variant={dept.is_active ? 'present' : 'absent'}
                    label={dept.is_active ? 'Active' : 'Inactive'}
                  />
                </div>

                <div className="p-2.5 rounded-xl bg-surface-raised border border-glass-border text-[11px] font-mono text-text-secondary flex items-center justify-between">
                  <span>
                    {dept.active_users_count} active / {dept.users_count} users
                  </span>
                  <span>
                    H {dept.hod_count} · F {dept.faculty_count} · S {dept.student_count}
                  </span>
                </div>

                <div className="flex flex-wrap items-center gap-2 pt-1">
                  <Button
                    variant="ghost"
                    size="sm"
                    className="flex-1"
                    onClick={() => loadDepartmentDetail(dept.id)}
                    leftIcon={<Eye className="w-3.5 h-3.5" />}
                  >
                    Details
                  </Button>
                  <Button
                    variant="secondary"
                    size="sm"
                    className="flex-1"
                    onClick={() => openEditModal(dept)}
                    leftIcon={<Pencil className="w-3.5 h-3.5" />}
                  >
                    Edit
                  </Button>
                  {dept.is_active ? (
                    <Button
                      variant="danger"
                      size="sm"
                      className="w-full"
                      onClick={() => loadDeactivateCountCheck(dept)}
                      leftIcon={<Power className="w-3.5 h-3.5" />}
                    >
                      Deactivate
                    </Button>
                  ) : (
                    <Button
                      variant="primary"
                      size="sm"
                      className="w-full"
                      isLoading={activatingId === dept.id}
                      onClick={() => handleActivate(dept)}
                      leftIcon={<Power className="w-3.5 h-3.5" />}
                    >
                      Activate
                    </Button>
                  )}
                </div>
              </SurfacePanel>
            ))}
          </div>
        </div>
      )}

      {/* Create Department Modal */}
      {showCreateModal && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-slate-900/50 backdrop-blur-sm animate-in fade-in duration-150"
          role="dialog"
          aria-modal="true"
          aria-labelledby="create-dept-title"
        >
          <SurfacePanel
            variant="deep"
            rounded="2xl"
            className="w-full max-w-md p-6 shadow-glass-dropdown space-y-5"
          >
            <div className="flex items-center justify-between pb-3 border-b border-glass-border">
              <div>
                <span className="text-[11px] font-mono uppercase text-teal block">
                  New Department
                </span>
                <h2 id="create-dept-title" className="text-base font-bold text-text-primary">
                  Create Department
                </h2>
              </div>
              <button
                type="button"
                onClick={() => setShowCreateModal(false)}
                className="p-1.5 rounded-lg text-text-muted hover:text-text-primary hover:bg-surface-raised focus-ring"
                aria-label="Close create dialog"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            {createError && (
              <div
                role="alert"
                className="p-3 rounded-xl bg-rose-500/10 border border-rose-500/25 text-rose-700 text-xs flex items-start gap-2"
              >
                <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
                <span>{createError}</span>
              </div>
            )}

            <form onSubmit={handleCreateSubmit} className="space-y-4">
              <Input
                label="Department Code"
                placeholder="e.g. MECH or AI-ML"
                value={createCode}
                onChange={(e) => setCreateCode(e.target.value.toUpperCase())}
                helperText="2–32 characters; letters, numbers, hyphens, or underscores."
                required
              />
              <Input
                label="Department Name"
                placeholder="e.g. Mechanical Engineering"
                value={createName}
                onChange={(e) => setCreateName(e.target.value)}
                required
              />
              <div className="flex items-center justify-end gap-2 pt-2">
                <Button
                  type="button"
                  variant="secondary"
                  size="sm"
                  onClick={() => setShowCreateModal(false)}
                >
                  Cancel
                </Button>
                <Button
                  type="submit"
                  variant="primary"
                  size="sm"
                  isLoading={createSubmitting}
                >
                  Create Department
                </Button>
              </div>
            </form>
          </SurfacePanel>
        </div>
      )}

      {/* Edit Department Modal */}
      {editTarget && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-slate-900/50 backdrop-blur-sm animate-in fade-in duration-150"
          role="dialog"
          aria-modal="true"
          aria-labelledby="edit-dept-title"
        >
          <SurfacePanel
            variant="deep"
            rounded="2xl"
            className="w-full max-w-md p-6 shadow-glass-dropdown space-y-5"
          >
            <div className="flex items-center justify-between pb-3 border-b border-glass-border">
              <div>
                <span className="text-[11px] font-mono uppercase text-teal block">
                  Edit Department · {editTarget.code}
                </span>
                <h2 id="edit-dept-title" className="text-base font-bold text-text-primary">
                  Update Code or Name
                </h2>
              </div>
              <button
                type="button"
                onClick={() => setEditTarget(null)}
                className="p-1.5 rounded-lg text-text-muted hover:text-text-primary hover:bg-surface-raised focus-ring"
                aria-label="Close edit dialog"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            {editError && (
              <div
                role="alert"
                className="p-3 rounded-xl bg-rose-500/10 border border-rose-500/25 text-rose-700 text-xs flex items-start gap-2"
              >
                <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
                <span>{editError}</span>
              </div>
            )}

            <form onSubmit={handleEditSubmit} className="space-y-4">
              <Input
                label="Department Code"
                value={editCode}
                onChange={(e) => setEditCode(e.target.value.toUpperCase())}
                required
              />
              <Input
                label="Department Name"
                value={editName}
                onChange={(e) => setEditName(e.target.value)}
                required
              />
              <div className="flex items-center justify-end gap-2 pt-2">
                <Button
                  type="button"
                  variant="secondary"
                  size="sm"
                  onClick={() => setEditTarget(null)}
                >
                  Cancel
                </Button>
                <Button
                  type="submit"
                  variant="primary"
                  size="sm"
                  isLoading={editSubmitting}
                >
                  Save Changes
                </Button>
              </div>
            </form>
          </SurfacePanel>
        </div>
      )}

      {/* Deactivation Confirmation Modal (Fails Safely When Live Active Count Fails) */}
      {deactivateTarget && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-slate-900/50 backdrop-blur-sm animate-in fade-in duration-150"
          role="dialog"
          aria-modal="true"
          aria-labelledby="deactivate-dept-title"
        >
          <SurfacePanel
            variant="deep"
            rounded="2xl"
            className="w-full max-w-md p-6 shadow-glass-dropdown space-y-5"
          >
            <div className="flex items-center justify-between pb-3 border-b border-glass-border">
              <div className="flex items-center gap-2.5">
                <div className="w-9 h-9 rounded-xl bg-rose-500/10 border border-rose-500/20 text-rose-700 flex items-center justify-center">
                  <AlertTriangle className="w-5 h-5" />
                </div>
                <div>
                  <span className="text-[11px] font-mono uppercase text-rose-700 block">
                    Confirm Deactivation
                  </span>
                  <h2
                    id="deactivate-dept-title"
                    className="text-base font-bold text-text-primary"
                  >
                    Deactivate {deactivateTarget.code}
                  </h2>
                </div>
              </div>
              <button
                type="button"
                onClick={() => setDeactivateTarget(null)}
                className="p-1.5 rounded-lg text-text-muted hover:text-text-primary hover:bg-surface-raised focus-ring"
                aria-label="Close deactivation dialog"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            {deactivateCountLoading && (
              <div className="py-6 flex flex-col items-center justify-center gap-2 text-xs text-text-secondary">
                <div className="w-5 h-5 border-2 border-teal border-t-transparent rounded-full animate-spin" />
                <span>Checking live active user count under department RLS...</span>
              </div>
            )}

            {!deactivateCountLoading && deactivateCountError && (
              <div
                role="alert"
                className="p-4 rounded-xl bg-rose-500/10 border border-rose-500/25 space-y-3"
              >
                <p className="text-xs font-semibold text-rose-700">
                  Active user count could not be verified — deactivation blocked for safety.
                </p>
                <p className="text-xs text-rose-700/90">{deactivateCountError}</p>
                <Button
                  type="button"
                  variant="secondary"
                  size="sm"
                  onClick={() => loadDeactivateCountCheck(deactivateTarget)}
                  leftIcon={<RefreshCw className="w-3.5 h-3.5" />}
                >
                  Retry Count Check
                </Button>
              </div>
            )}

            {!deactivateCountLoading && !deactivateCountError && deactivateDetail && (
              <div className="space-y-3">
                <div className="p-4 rounded-xl bg-surface-raised border border-glass-border space-y-2">
                  <div className="flex items-center justify-between">
                    <span className="text-xs font-medium text-text-secondary flex items-center gap-1.5">
                      <Users className="w-4 h-4 text-teal" />
                      <span>Active users assigned</span>
                    </span>
                    <span className="text-lg font-bold font-mono text-text-primary">
                      {deactivateDetail.active_users_count}
                    </span>
                  </div>
                  <p className="text-[11px] font-mono text-text-muted">
                    Total users: {deactivateDetail.users_count} (HOD:{' '}
                    {deactivateDetail.hod_count} · Faculty:{' '}
                    {deactivateDetail.faculty_count} · Students:{' '}
                    {deactivateDetail.student_count})
                  </p>
                </div>

                <p className="text-xs text-text-secondary leading-relaxed">
                  {deactivateDetail.active_users_count > 0
                    ? `${deactivateDetail.active_users_count} active user(s) are currently assigned to ${deactivateDetail.code} (${deactivateDetail.name}). Deactivating marks the department inactive while preserving all historical attendance and audit ledger records.`
                    : `No active users are currently assigned to ${deactivateDetail.code} (${deactivateDetail.name}). You can safely reactivate this department later at any time.`}
                </p>
              </div>
            )}

            {deactivateSubmitError && (
              <div
                role="alert"
                className="p-3 rounded-xl bg-rose-500/10 border border-rose-500/25 text-rose-700 text-xs"
              >
                {deactivateSubmitError}
              </div>
            )}

            <div className="flex items-center justify-end gap-2 pt-2 border-t border-glass-border">
              <Button
                type="button"
                variant="secondary"
                size="sm"
                onClick={() => setDeactivateTarget(null)}
              >
                Cancel
              </Button>
              <Button
                type="button"
                variant="danger"
                size="sm"
                disabled={
                  deactivateCountLoading ||
                  Boolean(deactivateCountError) ||
                  !deactivateDetail
                }
                isLoading={deactivateSubmitting}
                onClick={handleConfirmDeactivate}
              >
                Confirm Deactivate
              </Button>
            </div>
          </SurfacePanel>
        </div>
      )}

      {/* Department Detail & Audit Ledger Modal */}
      {detailTargetId && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-slate-900/50 backdrop-blur-sm animate-in fade-in duration-150"
          role="dialog"
          aria-modal="true"
          aria-labelledby="detail-dept-title"
        >
          <SurfacePanel
            variant="deep"
            rounded="2xl"
            className="w-full max-w-2xl max-h-[85vh] overflow-y-auto p-6 shadow-glass-dropdown space-y-5"
          >
            <div className="flex items-center justify-between pb-3 border-b border-glass-border">
              <div className="flex items-center gap-2.5">
                <div className="w-9 h-9 rounded-xl bg-teal/10 border border-teal/20 text-teal flex items-center justify-center">
                  <ShieldCheck className="w-5 h-5" />
                </div>
                <div>
                  <span className="text-[11px] font-mono uppercase text-teal block">
                    RLS-Verified Department Detail
                  </span>
                  <h2 id="detail-dept-title" className="text-base font-bold text-text-primary">
                    {detailData ? `${detailData.code} · ${detailData.name}` : 'Department Detail'}
                  </h2>
                </div>
              </div>
              <button
                type="button"
                onClick={() => setDetailTargetId(null)}
                className="p-1.5 rounded-lg text-text-muted hover:text-text-primary hover:bg-surface-raised focus-ring"
                aria-label="Close detail dialog"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            {detailLoading && <LoadingState label="Loading department counts and ledger..." />}

            {!detailLoading && detailError && (
              <ErrorState
                message={detailError}
                onRetry={() => loadDepartmentDetail(detailTargetId)}
              />
            )}

            {!detailLoading && !detailError && detailData && (
              <div className="space-y-5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <StatusPill
                      variant={detailData.is_active ? 'present' : 'absent'}
                      label={detailData.is_active ? 'Active Department' : 'Inactive'}
                    />
                    <StatusPill
                      variant={
                        !detailData.audit_chain_valid
                          ? 'danger'
                          : detailData.audit_modern_status === 'LEGACY_ONLY'
                          ? 'info'
                          : detailData.audit_modern_status === 'EMPTY'
                          ? 'neutral'
                          : 'present'
                      }
                      label={
                        !detailData.audit_chain_valid
                          ? 'Audit Chain Anomaly'
                          : detailData.audit_modern_status === 'LEGACY_ONLY'
                          ? `Legacy Seed Preserved (${detailData.audit_legacy_seed_blocks} blocks)`
                          : detailData.audit_modern_status === 'EMPTY'
                          ? 'Audit Ledger Empty'
                          : `Audit Chain Valid (${detailData.audit_blocks_count} blocks)`
                      }
                    />
                  </div>
                </div>

                {/* User & Role Counts */}
                <div className="grid grid-cols-2 sm:grid-cols-5 gap-2.5">
                  {[
                    { label: 'Active Users', val: detailData.active_users_count },
                    { label: 'Total Users', val: detailData.users_count },
                    { label: 'HOD', val: detailData.hod_count },
                    { label: 'Faculty', val: detailData.faculty_count },
                    { label: 'Students', val: detailData.student_count },
                  ].map((item) => (
                    <div
                      key={item.label}
                      className="p-3 rounded-xl bg-surface-raised border border-glass-border"
                    >
                      <span className="text-[10px] font-mono uppercase text-text-muted block">
                        {item.label}
                      </span>
                      <span className="text-lg font-bold font-mono text-text-primary">
                        {item.val}
                      </span>
                    </div>
                  ))}
                </div>

                {/* RLS-Scoped Child Resource Counts */}
                <div className="space-y-2">
                  <h3 className="text-xs font-semibold uppercase tracking-wider text-text-muted">
                    Academic & Infrastructure Assets
                  </h3>
                  <div className="grid grid-cols-2 sm:grid-cols-3 gap-2.5">
                    {[
                      { label: 'Batches', val: detailData.batches_count },
                      { label: 'Sections', val: detailData.sections_count },
                      { label: 'Subjects', val: detailData.subjects_count },
                      { label: 'Classrooms', val: detailData.classrooms_count },
                      { label: 'Faculty Profiles', val: detailData.faculty_profiles_count },
                      { label: 'Student Profiles', val: detailData.student_profiles_count },
                    ].map((item) => (
                      <div
                        key={item.label}
                        className="p-3 rounded-xl bg-surface-raised border border-glass-border flex items-center justify-between"
                      >
                        <span className="text-xs text-text-secondary">{item.label}</span>
                        <span className="text-sm font-bold font-mono text-text-primary">
                          {item.val}
                        </span>
                      </div>
                    ))}
                  </div>
                </div>

                {/* Recent Cryptographic Audit Ledger Blocks */}
                <div className="space-y-2">
                  <h3 className="text-xs font-semibold uppercase tracking-wider text-text-muted">
                    Recent Audit Ledger Entries
                  </h3>
                  {detailData.recent_audits.length === 0 ? (
                    <p className="text-xs text-text-muted p-3 rounded-xl bg-surface-raised border border-glass-border">
                      No administrative audit blocks recorded yet for this department.
                    </p>
                  ) : (
                    <div className="space-y-2">
                      {detailData.recent_audits.map((block) => (
                        <div
                          key={block.block_index}
                          className="p-3 rounded-xl bg-surface-raised border border-glass-border text-[11px] font-mono space-y-1"
                        >
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <span className="font-bold text-text-primary">
                              Block #{block.block_index}{' '}
                              {block.event ? `· ${block.event}` : ''}
                            </span>
                            <span className="text-text-muted">
                              {new Date(block.created_at).toLocaleString()}
                            </span>
                          </div>
                          <div className="flex items-center gap-1.5 text-text-muted">
                            <Link2 className="w-3 h-3 shrink-0 text-teal" />
                            <span className="truncate">{block.ledger_hash}</span>
                          </div>
                          <div className="text-text-secondary">
                            Endorsed by {block.endorsed_by}
                          </div>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              </div>
            )}
          </SurfacePanel>
        </div>
      )}
    </div>
  );
};
