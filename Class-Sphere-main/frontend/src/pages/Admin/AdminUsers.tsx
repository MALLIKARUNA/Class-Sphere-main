import React, { useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  AlertTriangle,
  ArrowRight,
  BookOpen,
  CheckCircle2,
  Eye,
  EyeOff,
  GraduationCap,
  Info,
  KeyRound,
  Lock,
  Pencil,
  Plus,
  Power,
  Search,
  Shield,
  ShieldCheck,
  UserCheck,
  Users,
  X,
} from 'lucide-react';
import { useAuth } from '../../context/AuthContext';
import { adminApi } from '../../services/api';
import { useApiQuery } from '../../hooks/useApiQuery';
import {
  AdminUserDetailResponse,
  AdminUserMutationResponse,
  AdminUserSummary,
  Role,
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

const ALL_ROLES: Role[] = ['ADMIN', 'HOD', 'FACULTY', 'STUDENT'];

const ROLE_STYLES: Record<Role, string> = {
  ADMIN: 'text-rose-700 border-rose-400/30 bg-rose-500/10',
  HOD: 'text-amber-800 border-amber-400/30 bg-amber-500/10',
  FACULTY: 'text-sky-700 border-sky-400/30 bg-sky-500/10',
  STUDENT: 'text-teal border-teal/30 bg-teal/10',
};

function extractApiError(err: unknown, fallback: string): string {
  const axiosErr = err as {
    response?: {
      data?: {
        error?: { message?: string };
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

function toggleRoleSelection(current: Role[], clicked: Role): Role[] {
  if (clicked === 'ADMIN') {
    return ['ADMIN'];
  }
  if (clicked === 'STUDENT') {
    return ['STUDENT'];
  }
  // HOD or FACULTY: staff roles may be assigned individually or together
  const staffOnly = current.filter((r) => r === 'HOD' || r === 'FACULTY');
  if (staffOnly.includes(clicked)) {
    const remaining = staffOnly.filter((r) => r !== clicked);
    return remaining.length > 0 ? remaining : staffOnly;
  }
  return [...staffOnly, clicked];
}

function formatMutationBanner(
  res: AdminUserMutationResponse,
  actionLabel: string
): { type: 'success' | 'info'; text: string } {
  if (res.institution_audit_recorded && res.institution_audit_block_index) {
    return {
      type: 'success',
      text: `${actionLabel} for ${res.email} (institution audit block #${res.institution_audit_block_index}).`,
    };
  }
  if (res.audit_recorded && res.audit_block_index) {
    return {
      type: 'success',
      text: `${actionLabel} for ${res.email} (audit block #${res.audit_block_index}).`,
    };
  }
  if (res.audit_note) {
    return {
      type: 'success',
      text: `${actionLabel} for ${res.email}. Note: ${res.audit_note}`,
    };
  }
  return {
    type: 'info',
    text: `${actionLabel} for ${res.email} completed with no changes.`,
  };
}

export const AdminUsers: React.FC = () => {
  const { user: currentUser } = useAuth();

  const [searchInput, setSearchInput] = useState('');
  const [debouncedSearch, setDebouncedSearch] = useState('');
  const [roleFilter, setRoleFilter] = useState<Role | 'ALL'>('ALL');
  const [deptFilter, setDeptFilter] = useState<string>('ALL');
  const [statusFilter, setStatusFilter] = useState<StatusFilter>('all');

  const [banner, setBanner] = useState<{
    type: 'success' | 'info' | 'error';
    text: string;
  } | null>(null);

  // Create modal
  const [showCreateModal, setShowCreateModal] = useState(false);
  const [createFullName, setCreateFullName] = useState('');
  const [createEmail, setCreateEmail] = useState('');
  const [createPassword, setCreatePassword] = useState('');
  const [showCreatePassword, setShowCreatePassword] = useState(false);
  const [createRoles, setCreateRoles] = useState<Role[]>(['FACULTY']);
  const [createDeptId, setCreateDeptId] = useState('');
  const [createSubmitting, setCreateSubmitting] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);

  // Detail modal
  const [detailUserId, setDetailUserId] = useState<string | null>(null);
  const [detailData, setDetailData] = useState<AdminUserDetailResponse | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);

  // Edit metadata modal
  const [editTarget, setEditTarget] = useState<AdminUserSummary | null>(null);
  const [editFullName, setEditFullName] = useState('');
  const [editEmail, setEditEmail] = useState('');
  const [editDeptId, setEditDeptId] = useState<string>('');
  const [editSubmitting, setEditSubmitting] = useState(false);
  const [editError, setEditError] = useState<string | null>(null);

  // Manage roles modal
  const [rolesTarget, setRolesTarget] = useState<AdminUserSummary | null>(null);
  const [nextRoles, setNextRoles] = useState<Role[]>([]);
  const [rolesDeptId, setRolesDeptId] = useState<string>('');
  const [rolesSubmitting, setRolesSubmitting] = useState(false);
  const [rolesError, setRolesError] = useState<string | null>(null);

  // Reset password modal
  const [resetTarget, setResetTarget] = useState<AdminUserSummary | null>(null);
  const [resetPasswordValue, setResetPasswordValue] = useState('');
  const [showResetPassword, setShowResetPassword] = useState(false);
  const [resetSubmitting, setResetSubmitting] = useState(false);
  const [resetError, setResetError] = useState<string | null>(null);

  // Deactivate / Activate modal
  const [statusTarget, setStatusTarget] = useState<AdminUserSummary | null>(null);
  const [statusSubmitting, setStatusSubmitting] = useState(false);
  const [statusError, setStatusError] = useState<string | null>(null);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedSearch(searchInput.trim());
    }, 200);
    return () => window.clearTimeout(timer);
  }, [searchInput]);

  const { data: deptListData } = useApiQuery(() => adminApi.listDepartments(), []);
  const departments = deptListData?.departments ?? [];
  const activeDepartments = departments.filter((d) => d.is_active);

  const { data, loading, error, refetch } = useApiQuery(
    () =>
      adminApi.listUsers({
        search: debouncedSearch || undefined,
        role: roleFilter === 'ALL' ? undefined : roleFilter,
        department_id: deptFilter === 'ALL' ? undefined : deptFilter,
        is_active: statusFilter === 'all' ? undefined : statusFilter === 'active',
      }),
    [debouncedSearch, roleFilter, deptFilter, statusFilter]
  );

  const loadUserDetail = useCallback(async (uid: string) => {
    setDetailUserId(uid);
    setDetailData(null);
    setDetailError(null);
    setDetailLoading(true);
    try {
      const res = await adminApi.getUser(uid);
      setDetailData(res);
    } catch (err) {
      setDetailError(extractApiError(err, 'Unable to load user details.'));
    } finally {
      setDetailLoading(false);
    }
  }, []);

  const openCreateModal = () => {
    setCreateFullName('');
    setCreateEmail('');
    setCreatePassword('');
    setShowCreatePassword(false);
    setCreateRoles(['FACULTY']);
    setCreateDeptId(activeDepartments[0]?.id ?? '');
    setCreateError(null);
    setShowCreateModal(true);
  };

  const handleCreateSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setCreateError(null);
    const isAdminAccount = createRoles.includes('ADMIN');
    if (!isAdminAccount && !createDeptId) {
      setCreateError('Please select an active department for department-scoped roles.');
      return;
    }
    setCreateSubmitting(true);
    try {
      const created = await adminApi.createUser({
        full_name: createFullName.trim(),
        email: createEmail.trim().toLowerCase(),
        password: createPassword,
        roles: createRoles,
        department_id: isAdminAccount ? null : createDeptId,
        is_active: true,
      });
      setShowCreateModal(false);
      setCreatePassword('');
      setBanner(formatMutationBanner(created, 'Account created'));
      refetch();
    } catch (err) {
      setCreateError(extractApiError(err, 'Unable to create user account.'));
    } finally {
      setCreateSubmitting(false);
    }
  };

  const openEditModal = (u: AdminUserSummary) => {
    setEditTarget(u);
    setEditFullName(u.full_name);
    setEditEmail(u.email);
    setEditDeptId(u.department_id ?? '');
    setEditError(null);
  };

  const handleEditSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!editTarget) return;
    setEditError(null);

    const payload: {
      full_name?: string;
      email?: string;
      department_id?: string | null;
    } = {};

    const cleanedName = editFullName.trim();
    const cleanedEmail = editEmail.trim().toLowerCase();
    if (cleanedName !== editTarget.full_name) {
      payload.full_name = cleanedName;
    }
    if (cleanedEmail !== editTarget.email) {
      payload.email = cleanedEmail;
    }
    const isDeptScoped = !editTarget.roles.includes('ADMIN');
    if (isDeptScoped && editDeptId && editDeptId !== (editTarget.department_id ?? '')) {
      payload.department_id = editDeptId;
    }

    if (Object.keys(payload).length === 0) {
      setEditTarget(null);
      setBanner({ type: 'info', text: `No changes detected for ${editTarget.email}.` });
      return;
    }

    setEditSubmitting(true);
    try {
      const updated = await adminApi.updateUser(editTarget.id, payload);
      setEditTarget(null);
      setBanner(formatMutationBanner(updated, 'Account updated'));
      refetch();
      if (detailUserId === updated.id) {
        loadUserDetail(updated.id);
      }
    } catch (err) {
      setEditError(extractApiError(err, 'Unable to update user account.'));
    } finally {
      setEditSubmitting(false);
    }
  };

  const openRolesModal = (u: AdminUserSummary) => {
    setRolesTarget(u);
    setNextRoles(u.roles);
    setRolesDeptId(u.department_id ?? activeDepartments[0]?.id ?? '');
    setRolesError(null);
  };

  const handleRolesSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!rolesTarget) return;
    setRolesError(null);

    const isTargetAdmin = nextRoles.includes('ADMIN');
    if (!isTargetAdmin && !rolesDeptId) {
      setRolesError('An active department must be selected for department-scoped roles.');
      return;
    }

    setRolesSubmitting(true);
    try {
      const updated = await adminApi.updateUserRoles(rolesTarget.id, {
        roles: nextRoles,
        department_id: isTargetAdmin ? null : rolesDeptId,
      });
      setRolesTarget(null);
      setBanner(formatMutationBanner(updated, 'Roles updated'));
      refetch();
      if (detailUserId === updated.id) {
        loadUserDetail(updated.id);
      }
    } catch (err) {
      setRolesError(extractApiError(err, 'Unable to update user roles.'));
    } finally {
      setRolesSubmitting(false);
    }
  };

  const openResetModal = (u: AdminUserSummary) => {
    setResetTarget(u);
    setResetPasswordValue('');
    setShowResetPassword(false);
    setResetError(null);
  };

  const handleResetSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!resetTarget) return;
    setResetError(null);
    setResetSubmitting(true);
    try {
      const updated = await adminApi.resetUserPassword(resetTarget.id, {
        new_password: resetPasswordValue,
      });
      setResetTarget(null);
      setResetPasswordValue('');
      setBanner(formatMutationBanner(updated, 'Password reset'));
    } catch (err) {
      setResetError(extractApiError(err, 'Unable to reset user password.'));
    } finally {
      setResetSubmitting(false);
    }
  };

  const handleStatusConfirm = async () => {
    if (!statusTarget) return;
    setStatusError(null);
    setStatusSubmitting(true);
    try {
      const nextActive = !statusTarget.is_active;
      const updated = await adminApi.updateUser(statusTarget.id, {
        is_active: nextActive,
      });
      setStatusTarget(null);
      setBanner(
        formatMutationBanner(
          updated,
          nextActive ? 'Account activated' : 'Account deactivated'
        )
      );
      refetch();
      if (detailUserId === updated.id) {
        loadUserDetail(updated.id);
      }
    } catch (err) {
      setStatusError(extractApiError(err, 'Unable to change account status.'));
    } finally {
      setStatusSubmitting(false);
    }
  };

  const users = data?.users ?? [];
  const totalCount = data?.total_count ?? 0;
  const activeCount = data?.active_count ?? 0;
  const inactiveCount = data?.inactive_count ?? 0;

  return (
    <div className="space-y-8 animate-in fade-in duration-200">
      <PageHeader
        eyebrow="Institution Administration · Identity"
        title="Users & Roles"
        description="Provision core accounts, manage role assignments, reset passwords, and govern access status. Student and faculty academic cohort profiles are managed separately in Academic Management."
        badge={<StatusPill variant="info" label="Account & Role Layer" />}
        actions={
          <Button
            variant="primary"
            size="md"
            onClick={openCreateModal}
            leftIcon={<Plus className="w-4 h-4" />}
          >
            Create User
          </Button>
        }
      />

      {/* Explicit Architectural Separation Notice (Account vs Academic Profile Provisioning) */}
      <SurfacePanel variant="raised" className="p-4 flex items-start gap-3">
        <Info className="w-4 h-4 text-teal shrink-0 mt-0.5" />
        <div className="text-xs text-text-secondary leading-relaxed space-y-1">
          <p className="font-semibold text-text-primary">
            Account Identity vs. Academic Profile Provisioning
          </p>
          <p>
            Accounts created here grant authentication and RBAC authorization immediately across{' '}
            <code className="font-mono text-text-primary">ADMIN</code>,{' '}
            <code className="font-mono text-text-primary">HOD</code>,{' '}
            <code className="font-mono text-text-primary">FACULTY</code>, and{' '}
            <code className="font-mono text-text-primary">STUDENT</code> roles. Linking{' '}
            <code className="font-mono text-text-primary">student_profiles</code> (batches/sections) and{' '}
            <code className="font-mono text-text-primary">faculty_profiles</code> happens separately in{' '}
            <Link to="/admin/academics" className="font-semibold text-teal hover:underline">
              Academic Management
            </Link>
            .
          </p>
        </div>
      </SurfacePanel>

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

      {/* KPIs */}
      <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
        <SurfacePanel variant="deep" className="p-5 space-y-1">
          <span className="text-[11px] font-semibold text-text-muted uppercase tracking-wider block">
            Total Accounts
          </span>
          <span className="text-2xl font-bold font-mono text-text-primary block">
            {totalCount}
          </span>
          <span className="text-[11px] text-text-secondary block">
            Tenant-scoped identities
          </span>
        </SurfacePanel>
        <SurfacePanel variant="deep" className="p-5 space-y-1">
          <span className="text-[11px] font-semibold text-text-muted uppercase tracking-wider block">
            Active Accounts
          </span>
          <span className="text-2xl font-bold font-mono text-emerald-700 block">
            {activeCount}
          </span>
          <span className="text-[11px] text-text-secondary block">
            Permitted to authenticate
          </span>
        </SurfacePanel>
        <SurfacePanel variant="deep" className="p-5 space-y-1">
          <span className="text-[11px] font-semibold text-text-muted uppercase tracking-wider block">
            Inactive Accounts
          </span>
          <span className="text-2xl font-bold font-mono text-text-secondary block">
            {inactiveCount}
          </span>
          <span className="text-[11px] text-text-secondary block">
            Revoked access (tokens blocked)
          </span>
        </SurfacePanel>
      </div>

      {/* Filters Toolbar */}
      <SurfacePanel variant="deep" className="p-4 space-y-3">
        <div className="grid grid-cols-1 md:grid-cols-12 gap-3 items-center">
          <div className="md:col-span-5">
            <Input
              aria-label="Search users"
              placeholder="Search by full name or email..."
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

          <div className="md:col-span-3">
            <select
              aria-label="Filter by role"
              value={roleFilter}
              onChange={(e) => setRoleFilter(e.target.value as Role | 'ALL')}
              className="w-full h-11 min-h-[44px] bg-surface-deep text-text-primary text-sm rounded-xl border border-input-border px-3.5 focus-ring"
            >
              <option value="ALL">All Roles</option>
              {ALL_ROLES.map((r) => (
                <option key={r} value={r}>
                  Role: {r}
                </option>
              ))}
            </select>
          </div>

          <div className="md:col-span-4">
            <select
              aria-label="Filter by department"
              value={deptFilter}
              onChange={(e) => setDeptFilter(e.target.value)}
              className="w-full h-11 min-h-[44px] bg-surface-deep text-text-primary text-sm rounded-xl border border-input-border px-3.5 focus-ring"
            >
              <option value="ALL">All Departments</option>
              {departments.map((d) => (
                <option key={d.id} value={d.id}>
                  {d.code} — {d.name}
                  {d.is_active ? '' : ' (Inactive)'}
                </option>
              ))}
            </select>
          </div>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
          <div
            className="flex flex-wrap sm:flex-nowrap items-center gap-1.5 p-1 rounded-xl bg-surface-raised border border-glass-border w-full sm:w-fit max-w-full"
            role="group"
            aria-label="Filter users by status"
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
                className={`px-3.5 py-1.5 rounded-lg text-xs font-medium transition-colors focus-ring ${
                  statusFilter === opt.key
                    ? 'bg-teal text-white font-semibold shadow-sm'
                    : 'text-text-secondary hover:text-text-primary'
                }`}
              >
                {opt.label}
              </button>
            ))}
          </div>

          {(debouncedSearch || roleFilter !== 'ALL' || deptFilter !== 'ALL' || statusFilter !== 'all') && (
            <button
              type="button"
              onClick={() => {
                setSearchInput('');
                setRoleFilter('ALL');
                setDeptFilter('ALL');
                setStatusFilter('all');
              }}
              className="text-xs font-medium text-teal hover:underline focus-ring rounded px-2 py-1"
            >
              Reset Filters
            </button>
          )}
        </div>
      </SurfacePanel>

      {/* Main List */}
      {loading && !data && <LoadingState label="Loading institutional users..." />}

      {!loading && error && (
        <ErrorState title="Unable to Load Users" message={error} onRetry={refetch} />
      )}

      {!error && data && users.length === 0 && (
        <EmptyState
          icon={<Users className="w-6 h-6" />}
          title="No matching user accounts"
          description="No users matched your current search or filter criteria."
          actionLabel="Create User"
          onAction={openCreateModal}
        />
      )}

      {!error && users.length > 0 && (
        <div className="space-y-3">
          {/* Desktop Table View */}
          <SurfacePanel variant="deep" className="hidden lg:block overflow-hidden">
            <div className="overflow-x-auto">
              <table className="w-full text-left border-collapse">
                <thead>
                  <tr className="border-b border-glass-border bg-surface-raised/60 text-[11px] font-mono uppercase tracking-wider text-text-muted">
                    <th className="py-3.5 px-5">User Identity</th>
                    <th className="py-3.5 px-4">Roles</th>
                    <th className="py-3.5 px-4">Department & Profile Layer</th>
                    <th className="py-3.5 px-4">Status</th>
                    <th className="py-3.5 px-5 text-right">Actions</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-glass-border text-sm">
                  {users.map((u) => {
                    const isSelf = currentUser?.id === u.id;
                    return (
                      <tr key={u.id} className="hover:bg-surface-raised/40 transition-colors">
                        <td className="py-4 px-5">
                          <div className="flex items-center gap-2">
                            <span className="font-semibold text-text-primary">{u.full_name}</span>
                            {isSelf && (
                              <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-teal/10 text-teal border border-teal/25">
                                You
                              </span>
                            )}
                            {u.is_demo_fixture && (
                              <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-amber-500/10 text-amber-800 border border-amber-500/25">
                                Demo Locked
                              </span>
                            )}
                          </div>
                          <p className="text-xs font-mono text-text-muted mt-0.5">{u.email}</p>
                        </td>
                        <td className="py-4 px-4">
                          <div className="flex flex-wrap gap-1.5">
                            {u.roles.map((r) => (
                              <span
                                key={r}
                                className={`text-[11px] font-mono font-semibold px-2 py-0.5 rounded-full border ${ROLE_STYLES[r]}`}
                              >
                                {r}
                              </span>
                            ))}
                          </div>
                        </td>
                        <td className="py-4 px-4">
                          <p className="text-xs font-medium text-text-primary">
                            {u.department_code
                              ? `${u.department_code} · ${u.department_name}`
                              : 'Institution-Wide (Unscoped)'}
                          </p>
                          <p className="text-[11px] font-mono text-text-muted mt-0.5">
                            {u.academic_profile_mode === 'NOT_APPLICABLE'
                              ? 'No academic profile required'
                              : 'Academic profile managed separately'}
                          </p>
                        </td>
                        <td className="py-4 px-4">
                          <StatusPill
                            variant={u.is_active ? 'present' : 'absent'}
                            label={u.is_active ? 'Active' : 'Inactive'}
                          />
                        </td>
                        <td className="py-4 px-5">
                          <div className="flex items-center justify-end gap-1.5">
                            <Button
                              variant="ghost"
                              size="sm"
                              onClick={() => loadUserDetail(u.id)}
                              leftIcon={<Eye className="w-3.5 h-3.5" />}
                            >
                              Details
                            </Button>
                            <Button
                              variant="secondary"
                              size="sm"
                              disabled={u.is_demo_fixture}
                              onClick={() => openEditModal(u)}
                              leftIcon={<Pencil className="w-3.5 h-3.5" />}
                            >
                              Edit
                            </Button>
                            <Button
                              variant="secondary"
                              size="sm"
                              disabled={u.is_demo_fixture}
                              onClick={() => openRolesModal(u)}
                              leftIcon={<Shield className="w-3.5 h-3.5" />}
                            >
                              Roles
                            </Button>
                            <Button
                              variant="ghost"
                              size="sm"
                              disabled={u.is_demo_fixture}
                              onClick={() => openResetModal(u)}
                              leftIcon={<KeyRound className="w-3.5 h-3.5" />}
                            >
                              Reset PW
                            </Button>
                            <Button
                              variant={u.is_active ? 'danger' : 'primary'}
                              size="sm"
                              disabled={u.is_demo_fixture || (isSelf && u.is_active)}
                              title={
                                isSelf && u.is_active
                                  ? 'Cannot deactivate your own active ADMIN account'
                                  : undefined
                              }
                              onClick={() => {
                                setStatusError(null);
                                setStatusTarget(u);
                              }}
                              leftIcon={<Power className="w-3.5 h-3.5" />}
                            >
                              {u.is_active ? 'Deactivate' : 'Activate'}
                            </Button>
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </SurfacePanel>

          {/* Mobile & Tablet Card View (< lg) */}
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:hidden gap-3">
            {users.map((u) => {
              const isSelf = currentUser?.id === u.id;
              return (
                <SurfacePanel key={u.id} variant="deep" className="p-4 space-y-3">
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <h3 className="text-sm font-semibold text-text-primary truncate">
                          {u.full_name}
                        </h3>
                        {isSelf && (
                          <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-teal/10 text-teal border border-teal/25">
                            You
                          </span>
                        )}
                      </div>
                      <p className="text-[11px] font-mono text-text-muted truncate mt-0.5">
                        {u.email}
                      </p>
                    </div>
                    <StatusPill
                      variant={u.is_active ? 'present' : 'absent'}
                      label={u.is_active ? 'Active' : 'Inactive'}
                    />
                  </div>

                  <div className="flex flex-wrap gap-1.5">
                    {u.roles.map((r) => (
                      <span
                        key={r}
                        className={`text-[10px] font-mono font-semibold px-2 py-0.5 rounded-full border ${ROLE_STYLES[r]}`}
                      >
                        {r}
                      </span>
                    ))}
                  </div>

                  <div className="p-2.5 rounded-xl bg-surface-raised border border-glass-border text-[11px] space-y-0.5">
                    <p className="font-medium text-text-primary">
                      {u.department_code
                        ? `${u.department_code} · ${u.department_name}`
                        : 'Institution-Wide (Unscoped)'}
                    </p>
                    <p className="font-mono text-text-muted">
                      {u.academic_profile_mode === 'NOT_APPLICABLE'
                        ? 'Admin Scope (No Academic Profile)'
                        : 'Account Only (Academic Profiles Separate)'}
                    </p>
                  </div>

                  <div className="grid grid-cols-2 gap-2 pt-1">
                    <Button
                      variant="ghost"
                      size="sm"
                      onClick={() => loadUserDetail(u.id)}
                      leftIcon={<Eye className="w-3.5 h-3.5" />}
                    >
                      Details
                    </Button>
                    <Button
                      variant="secondary"
                      size="sm"
                      disabled={u.is_demo_fixture}
                      onClick={() => openEditModal(u)}
                      leftIcon={<Pencil className="w-3.5 h-3.5" />}
                    >
                      Edit
                    </Button>
                    <Button
                      variant="secondary"
                      size="sm"
                      disabled={u.is_demo_fixture}
                      onClick={() => openRolesModal(u)}
                      leftIcon={<Shield className="w-3.5 h-3.5" />}
                    >
                      Roles
                    </Button>
                    <Button
                      variant="ghost"
                      size="sm"
                      disabled={u.is_demo_fixture}
                      onClick={() => openResetModal(u)}
                      leftIcon={<KeyRound className="w-3.5 h-3.5" />}
                    >
                      Reset PW
                    </Button>
                    <Button
                      variant={u.is_active ? 'danger' : 'primary'}
                      size="sm"
                      className="col-span-2"
                      disabled={u.is_demo_fixture || (isSelf && u.is_active)}
                      onClick={() => {
                        setStatusError(null);
                        setStatusTarget(u);
                      }}
                      leftIcon={<Power className="w-3.5 h-3.5" />}
                    >
                      {isSelf && u.is_active
                        ? 'Signed-In Admin (Protected)'
                        : u.is_active
                        ? 'Deactivate Account'
                        : 'Activate Account'}
                    </Button>
                  </div>
                </SurfacePanel>
              );
            })}
          </div>
        </div>
      )}

      {/* Create User Modal */}
      {showCreateModal && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-slate-900/50 backdrop-blur-sm animate-in fade-in duration-150"
          role="dialog"
          aria-modal="true"
          aria-labelledby="create-user-title"
        >
          <SurfacePanel
            variant="deep"
            rounded="2xl"
            className="w-full max-w-lg max-h-[90vh] overflow-y-auto p-6 shadow-glass-dropdown space-y-5"
          >
            <div className="flex items-center justify-between pb-3 border-b border-glass-border">
              <div>
                <span className="text-[11px] font-mono uppercase text-teal block">
                  New Institutional Account
                </span>
                <h2 id="create-user-title" className="text-base font-bold text-text-primary">
                  Create User & Assign Roles
                </h2>
              </div>
              <button
                type="button"
                onClick={() => setShowCreateModal(false)}
                className="p-1.5 rounded-lg text-text-muted hover:text-text-primary hover:bg-surface-raised focus-ring"
                aria-label="Close create user dialog"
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
                label="Full Name"
                placeholder="e.g. Dr. Priya Nair"
                value={createFullName}
                onChange={(e) => setCreateFullName(e.target.value)}
                required
              />

              <Input
                label="Institutional Email"
                type="email"
                placeholder="e.g. priya.nair@institution.edu"
                value={createEmail}
                onChange={(e) => setCreateEmail(e.target.value)}
                required
              />

              <Input
                label="Initial Password"
                type={showCreatePassword ? 'text' : 'password'}
                placeholder="At least 10 characters"
                value={createPassword}
                onChange={(e) => setCreatePassword(e.target.value)}
                helperText="Minimum 10 characters with uppercase, lowercase, digit, and special character."
                leftIcon={<Lock className="w-4 h-4" />}
                rightIcon={
                  <button
                    type="button"
                    onClick={() => setShowCreatePassword((v) => !v)}
                    className="p-1 rounded hover:text-text-primary focus-ring"
                    aria-label={showCreatePassword ? 'Hide password' : 'Show password'}
                  >
                    {showCreatePassword ? (
                      <EyeOff className="w-4 h-4" />
                    ) : (
                      <Eye className="w-4 h-4" />
                    )}
                  </button>
                }
                required
              />

              <div className="space-y-2">
                <span className="text-xs font-medium text-text-secondary block">
                  Assigned Role(s)
                </span>
                <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
                  {ALL_ROLES.map((r) => {
                    const active = createRoles.includes(r);
                    return (
                      <button
                        key={r}
                        type="button"
                        onClick={() => setCreateRoles((prev) => toggleRoleSelection(prev, r))}
                        className={`px-3 py-2 rounded-xl border text-xs font-mono font-semibold transition-colors focus-ring ${
                          active
                            ? 'bg-teal text-white border-teal shadow-sm'
                            : 'bg-surface-raised text-text-secondary border-glass-border hover:text-text-primary'
                        }`}
                      >
                        {r}
                      </button>
                    );
                  })}
                </div>
                <p className="text-[11px] text-text-muted">
                  HOD and FACULTY can be combined; ADMIN and STUDENT roles are standalone.
                </p>
              </div>

              {createRoles.includes('ADMIN') ? (
                <div className="p-3 rounded-xl bg-surface-raised border border-glass-border text-xs text-text-secondary">
                  Institution-wide <span className="font-mono font-semibold">ADMIN</span> accounts are unscoped (<code className="font-mono">department_id = null</code>).
                </div>
              ) : (
                <div className="flex flex-col gap-1.5">
                  <label
                    htmlFor="create-user-dept"
                    className="text-xs font-medium text-text-secondary"
                  >
                    Active Department
                  </label>
                  <select
                    id="create-user-dept"
                    value={createDeptId}
                    onChange={(e) => setCreateDeptId(e.target.value)}
                    className="w-full h-11 min-h-[44px] bg-surface-deep text-text-primary text-sm rounded-xl border border-input-border px-3.5 focus-ring"
                    required
                  >
                    {activeDepartments.length === 0 && (
                      <option value="">No active departments available</option>
                    )}
                    {activeDepartments.map((d) => (
                      <option key={d.id} value={d.id}>
                        {d.code} — {d.name}
                      </option>
                    ))}
                  </select>
                </div>
              )}

              <div className="flex items-center justify-end gap-2 pt-2 border-t border-glass-border">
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
                  Create Account
                </Button>
              </div>
            </form>
          </SurfacePanel>
        </div>
      )}

      {/* Edit Account Metadata Modal */}
      {editTarget && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-slate-900/50 backdrop-blur-sm animate-in fade-in duration-150"
          role="dialog"
          aria-modal="true"
          aria-labelledby="edit-user-title"
        >
          <SurfacePanel
            variant="deep"
            rounded="2xl"
            className="w-full max-w-md p-6 shadow-glass-dropdown space-y-5"
          >
            <div className="flex items-center justify-between pb-3 border-b border-glass-border">
              <div>
                <span className="text-[11px] font-mono uppercase text-teal block">
                  Edit User Identity
                </span>
                <h2 id="edit-user-title" className="text-base font-bold text-text-primary">
                  {editTarget.full_name}
                </h2>
              </div>
              <button
                type="button"
                onClick={() => setEditTarget(null)}
                className="p-1.5 rounded-lg text-text-muted hover:text-text-primary hover:bg-surface-raised focus-ring"
                aria-label="Close edit user dialog"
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
                label="Full Name"
                value={editFullName}
                onChange={(e) => setEditFullName(e.target.value)}
                required
              />
              <Input
                label="Institutional Email"
                type="email"
                value={editEmail}
                onChange={(e) => setEditEmail(e.target.value)}
                required
              />

              {!editTarget.roles.includes('ADMIN') && (
                <div className="flex flex-col gap-1.5">
                  <label
                    htmlFor="edit-user-dept"
                    className="text-xs font-medium text-text-secondary"
                  >
                    Assigned Department
                  </label>
                  <select
                    id="edit-user-dept"
                    value={editDeptId}
                    onChange={(e) => setEditDeptId(e.target.value)}
                    className="w-full h-11 min-h-[44px] bg-surface-deep text-text-primary text-sm rounded-xl border border-input-border px-3.5 focus-ring"
                    required
                  >
                    {departments
                      .filter((d) => d.is_active || d.id === editTarget.department_id)
                      .map((d) => (
                        <option key={d.id} value={d.id}>
                          {d.code} — {d.name}
                          {d.is_active ? '' : ' (Inactive)'}
                        </option>
                      ))}
                  </select>
                  <p className="text-[11px] text-text-muted">
                    Department transfer is blocked automatically if a student or faculty profile is bound to the current department.
                  </p>
                </div>
              )}

              <div className="flex items-center justify-end gap-2 pt-2 border-t border-glass-border">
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

      {/* Manage Roles Modal */}
      {rolesTarget && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-slate-900/50 backdrop-blur-sm animate-in fade-in duration-150"
          role="dialog"
          aria-modal="true"
          aria-labelledby="roles-user-title"
        >
          <SurfacePanel
            variant="deep"
            rounded="2xl"
            className="w-full max-w-md p-6 shadow-glass-dropdown space-y-5"
          >
            <div className="flex items-center justify-between pb-3 border-b border-glass-border">
              <div>
                <span className="text-[11px] font-mono uppercase text-teal block">
                  Role Assignment · {rolesTarget.email}
                </span>
                <h2 id="roles-user-title" className="text-base font-bold text-text-primary">
                  Manage Institutional Roles
                </h2>
              </div>
              <button
                type="button"
                onClick={() => setRolesTarget(null)}
                className="p-1.5 rounded-lg text-text-muted hover:text-text-primary hover:bg-surface-raised focus-ring"
                aria-label="Close manage roles dialog"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            {rolesError && (
              <div
                role="alert"
                className="p-3 rounded-xl bg-rose-500/10 border border-rose-500/25 text-rose-700 text-xs flex items-start gap-2"
              >
                <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
                <span>{rolesError}</span>
              </div>
            )}

            <form onSubmit={handleRolesSubmit} className="space-y-4">
              {currentUser?.id === rolesTarget.id && rolesTarget.roles.includes('ADMIN') && (
                <div className="p-3 rounded-xl bg-amber-500/10 border border-amber-500/25 text-amber-900 text-xs">
                  Self-demotion guard active: you cannot remove your own active <code className="font-mono font-semibold">ADMIN</code> role.
                </div>
              )}

              <div className="grid grid-cols-2 gap-2">
                {ALL_ROLES.map((r) => {
                  const active = nextRoles.includes(r);
                  const isSelfAdminLock =
                    currentUser?.id === rolesTarget.id && rolesTarget.roles.includes('ADMIN');
                  return (
                    <button
                      key={r}
                      type="button"
                      disabled={isSelfAdminLock && r !== 'ADMIN'}
                      onClick={() => {
                        if (isSelfAdminLock) return;
                        setNextRoles((prev) => toggleRoleSelection(prev, r));
                      }}
                      className={`px-3 py-2.5 rounded-xl border text-xs font-mono font-semibold transition-colors focus-ring disabled:opacity-50 disabled:cursor-not-allowed ${
                        active
                          ? 'bg-teal text-white border-teal shadow-sm'
                          : 'bg-surface-raised text-text-secondary border-glass-border hover:text-text-primary'
                      }`}
                    >
                      {r}
                    </button>
                  );
                })}
              </div>

              {!nextRoles.includes('ADMIN') && (
                <div className="flex flex-col gap-1.5">
                  <label
                    htmlFor="roles-dept-select"
                    className="text-xs font-medium text-text-secondary"
                  >
                    Department Scope
                  </label>
                  <select
                    id="roles-dept-select"
                    value={rolesDeptId}
                    onChange={(e) => setRolesDeptId(e.target.value)}
                    className="w-full h-11 min-h-[44px] bg-surface-deep text-text-primary text-sm rounded-xl border border-input-border px-3.5 focus-ring"
                    required
                  >
                    {activeDepartments.map((d) => (
                      <option key={d.id} value={d.id}>
                        {d.code} — {d.name}
                      </option>
                    ))}
                  </select>
                </div>
              )}

              <div className="flex items-center justify-end gap-2 pt-2 border-t border-glass-border">
                <Button
                  type="button"
                  variant="secondary"
                  size="sm"
                  onClick={() => setRolesTarget(null)}
                >
                  Cancel
                </Button>
                <Button
                  type="submit"
                  variant="primary"
                  size="sm"
                  disabled={
                    currentUser?.id === rolesTarget.id &&
                    rolesTarget.roles.includes('ADMIN')
                  }
                  isLoading={rolesSubmitting}
                >
                  Update Roles
                </Button>
              </div>
            </form>
          </SurfacePanel>
        </div>
      )}

      {/* Reset Password Modal */}
      {resetTarget && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-slate-900/50 backdrop-blur-sm animate-in fade-in duration-150"
          role="dialog"
          aria-modal="true"
          aria-labelledby="reset-pw-title"
        >
          <SurfacePanel
            variant="deep"
            rounded="2xl"
            className="w-full max-w-md p-6 shadow-glass-dropdown space-y-5"
          >
            <div className="flex items-center justify-between pb-3 border-b border-glass-border">
              <div>
                <span className="text-[11px] font-mono uppercase text-teal block">
                  Argon2id Password Reset
                </span>
                <h2 id="reset-pw-title" className="text-base font-bold text-text-primary">
                  Reset Password · {resetTarget.full_name}
                </h2>
              </div>
              <button
                type="button"
                onClick={() => setResetTarget(null)}
                className="p-1.5 rounded-lg text-text-muted hover:text-text-primary hover:bg-surface-raised focus-ring"
                aria-label="Close reset password dialog"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            {resetError && (
              <div
                role="alert"
                className="p-3 rounded-xl bg-rose-500/10 border border-rose-500/25 text-rose-700 text-xs flex items-start gap-2"
              >
                <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
                <span>{resetError}</span>
              </div>
            )}

            <form onSubmit={handleResetSubmit} className="space-y-4">
              <p className="text-xs text-text-secondary leading-relaxed">
                Sets a new password for <span className="font-mono text-text-primary">{resetTarget.email}</span>. Future logins require the new password immediately.
              </p>

              <Input
                label="New Temporary Password"
                type={showResetPassword ? 'text' : 'password'}
                placeholder="At least 10 characters"
                value={resetPasswordValue}
                onChange={(e) => setResetPasswordValue(e.target.value)}
                helperText="Minimum 10 characters with uppercase, lowercase, digit, and special character."
                leftIcon={<Lock className="w-4 h-4" />}
                rightIcon={
                  <button
                    type="button"
                    onClick={() => setShowResetPassword((v) => !v)}
                    className="p-1 rounded hover:text-text-primary focus-ring"
                    aria-label={showResetPassword ? 'Hide password' : 'Show password'}
                  >
                    {showResetPassword ? (
                      <EyeOff className="w-4 h-4" />
                    ) : (
                      <Eye className="w-4 h-4" />
                    )}
                  </button>
                }
                required
              />

              <div className="flex items-center justify-end gap-2 pt-2 border-t border-glass-border">
                <Button
                  type="button"
                  variant="secondary"
                  size="sm"
                  onClick={() => setResetTarget(null)}
                >
                  Cancel
                </Button>
                <Button
                  type="submit"
                  variant="primary"
                  size="sm"
                  isLoading={resetSubmitting}
                >
                  Reset Password
                </Button>
              </div>
            </form>
          </SurfacePanel>
        </div>
      )}

      {/* Deactivate / Activate Confirmation Modal */}
      {statusTarget && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-slate-900/50 backdrop-blur-sm animate-in fade-in duration-150"
          role="dialog"
          aria-modal="true"
          aria-labelledby="status-user-title"
        >
          <SurfacePanel
            variant="deep"
            rounded="2xl"
            className="w-full max-w-md p-6 shadow-glass-dropdown space-y-5"
          >
            <div className="flex items-center justify-between pb-3 border-b border-glass-border">
              <div className="flex items-center gap-2.5">
                <div
                  className={`w-9 h-9 rounded-xl flex items-center justify-center border ${
                    statusTarget.is_active
                      ? 'bg-rose-500/10 border-rose-500/20 text-rose-700'
                      : 'bg-teal/10 border-teal/20 text-teal'
                  }`}
                >
                  <Power className="w-5 h-5" />
                </div>
                <div>
                  <span className="text-[11px] font-mono uppercase text-text-muted block">
                    Confirm Account Status Change
                  </span>
                  <h2 id="status-user-title" className="text-base font-bold text-text-primary">
                    {statusTarget.is_active ? 'Deactivate' : 'Activate'} {statusTarget.full_name}
                  </h2>
                </div>
              </div>
              <button
                type="button"
                onClick={() => setStatusTarget(null)}
                className="p-1.5 rounded-lg text-text-muted hover:text-text-primary hover:bg-surface-raised focus-ring"
                aria-label="Close status dialog"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            {statusError && (
              <div
                role="alert"
                className="p-3 rounded-xl bg-rose-500/10 border border-rose-500/25 text-rose-700 text-xs"
              >
                {statusError}
              </div>
            )}

            <p className="text-xs text-text-secondary leading-relaxed">
              {statusTarget.is_active
                ? `Deactivating ${statusTarget.email} immediately revokes API access and token refresh privileges while preserving all academic and audit history.`
                : `Activating ${statusTarget.email} restores sign-in and session access according to assigned roles.`}
            </p>

            <div className="flex items-center justify-end gap-2 pt-2 border-t border-glass-border">
              <Button
                type="button"
                variant="secondary"
                size="sm"
                onClick={() => setStatusTarget(null)}
              >
                Cancel
              </Button>
              <Button
                type="button"
                variant={statusTarget.is_active ? 'danger' : 'primary'}
                size="sm"
                isLoading={statusSubmitting}
                onClick={handleStatusConfirm}
              >
                {statusTarget.is_active ? 'Confirm Deactivate' : 'Confirm Activate'}
              </Button>
            </div>
          </SurfacePanel>
        </div>
      )}

      {/* User Detail Modal (Explicit Account vs Academic Profile Provisioning Status) */}
      {detailUserId && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-slate-900/50 backdrop-blur-sm animate-in fade-in duration-150"
          role="dialog"
          aria-modal="true"
          aria-labelledby="detail-user-title"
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
                    Identity & RLS-Verified Profile Inspection
                  </span>
                  <h2 id="detail-user-title" className="text-base font-bold text-text-primary">
                    {detailData ? detailData.full_name : 'User Account Detail'}
                  </h2>
                </div>
              </div>
              <button
                type="button"
                onClick={() => setDetailUserId(null)}
                className="p-1.5 rounded-lg text-text-muted hover:text-text-primary hover:bg-surface-raised focus-ring"
                aria-label="Close detail dialog"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            {detailLoading && <LoadingState label="Inspecting user identity and RLS profile status..." />}

            {!detailLoading && detailError && (
              <ErrorState
                message={detailError}
                onRetry={() => loadUserDetail(detailUserId)}
              />
            )}

            {!detailLoading && !detailError && detailData && (
              <div className="space-y-5">
                {/* Identity Summary */}
                <div className="p-4 rounded-xl bg-surface-raised border border-glass-border space-y-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div>
                      <p className="text-sm font-bold text-text-primary">{detailData.full_name}</p>
                      <p className="text-xs font-mono text-text-secondary">{detailData.email}</p>
                    </div>
                    <StatusPill
                      variant={detailData.is_active ? 'present' : 'absent'}
                      label={detailData.is_active ? 'Active Account' : 'Inactive Account'}
                    />
                  </div>

                  <div className="flex flex-wrap items-center gap-1.5">
                    {detailData.roles.map((r) => (
                      <span
                        key={r}
                        className={`text-[11px] font-mono font-semibold px-2 py-0.5 rounded-full border ${ROLE_STYLES[r]}`}
                      >
                        {r}
                      </span>
                    ))}
                  </div>

                  <p className="text-xs text-text-secondary">
                    Department:{' '}
                    <span className="font-mono font-semibold text-text-primary">
                      {detailData.department_code
                        ? `${detailData.department_code} · ${detailData.department_name}`
                        : 'Institution-Wide (Unscoped)'}
                    </span>
                  </p>
                </div>

                {/* Explicit Academic Profile Provisioning Layer Separation */}
                <div className="space-y-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <h3 className="text-xs font-semibold uppercase tracking-wider text-text-muted">
                      Academic Profile Status
                    </h3>
                    <StatusPill
                      variant={
                        detailData.profile_provisioning_status === 'PROVISIONED'
                          ? 'present'
                          : detailData.profile_provisioning_status === 'NOT_APPLICABLE_ADMIN'
                          ? 'neutral'
                          : 'warning'
                      }
                      label={
                        detailData.profile_provisioning_status === 'PROVISIONED'
                          ? 'Profile Provisioned'
                          : detailData.profile_provisioning_status === 'NOT_APPLICABLE_ADMIN'
                          ? 'Not Applicable (ADMIN)'
                          : 'Account Only (Not Provisioned)'
                      }
                    />
                  </div>

                  {detailData.faculty_profile && (
                    <div className="p-4 rounded-xl bg-sky-50 border border-sky-200 space-y-2">
                      <div className="flex items-center gap-2 text-xs font-semibold text-sky-900">
                        <BookOpen className="w-4 h-4 text-sky-700" />
                        <span>Faculty Profile Linked</span>
                      </div>
                      <div className="grid grid-cols-2 sm:grid-cols-3 gap-2 text-xs font-mono">
                        <div>
                          <span className="text-[10px] text-sky-700 block">Employee Code</span>
                          <span className="text-sky-950 font-semibold">
                            {detailData.faculty_profile.employee_code}
                          </span>
                        </div>
                        <div>
                          <span className="text-[10px] text-sky-700 block">Designation</span>
                          <span className="text-sky-950 font-semibold">
                            {detailData.faculty_profile.designation}
                          </span>
                        </div>
                        <div>
                          <span className="text-[10px] text-sky-700 block">Weekly Hours Cap</span>
                          <span className="text-sky-950 font-semibold">
                            {detailData.faculty_profile.max_weekly_hours}h
                          </span>
                        </div>
                      </div>
                    </div>
                  )}

                  {detailData.student_profile && (
                    <div className="p-4 rounded-xl bg-teal/5 border border-teal/25 space-y-2">
                      <div className="flex items-center gap-2 text-xs font-semibold text-text-primary">
                        <GraduationCap className="w-4 h-4 text-teal" />
                        <span>Student Enrollment Profile Linked</span>
                      </div>
                      <div className="grid grid-cols-2 sm:grid-cols-3 gap-2 text-xs font-mono">
                        <div>
                          <span className="text-[10px] text-text-muted block">Roll Number</span>
                          <span className="text-text-primary font-semibold">
                            {detailData.student_profile.roll_number}
                          </span>
                        </div>
                        <div>
                          <span className="text-[10px] text-text-muted block">Section</span>
                          <span className="text-text-primary font-semibold">
                            {detailData.student_profile.section_name || detailData.student_profile.section_id}
                          </span>
                        </div>
                        <div>
                          <span className="text-[10px] text-text-muted block">Batch</span>
                          <span className="text-text-primary font-semibold">
                            {detailData.student_profile.batch_name || '—'}
                          </span>
                        </div>
                        <div>
                          <span className="text-[10px] text-text-muted block">Enrollment #</span>
                          <span className="text-text-primary font-semibold">
                            {detailData.student_profile.enrollment_number}
                          </span>
                        </div>
                        <div>
                          <span className="text-[10px] text-text-muted block">Status</span>
                          <span className="text-text-primary font-semibold">
                            {detailData.student_profile.academic_status}
                          </span>
                        </div>
                      </div>
                    </div>
                  )}

                  {detailData.profile_provisioning_status === 'NOT_PROVISIONED_STAGE5' && (
                    <div className="p-4 rounded-xl bg-surface-raised border border-glass-border text-xs text-text-secondary space-y-2">
                      <div className="flex items-center gap-1.5 font-semibold text-text-primary">
                        <UserCheck className="w-4 h-4 text-teal" />
                        <span>Identity Ready · No Linked Academic Profile Yet</span>
                      </div>
                      <p>
                        This account can sign in immediately. Provision a linked Student or Faculty academic profile in Academic Management to enable cohort and timetable workflows.
                      </p>
                      {detailData.department_id && (
                        <Link
                          to={`/admin/academics?tab=${
                            detailData.roles.includes('STUDENT') ? 'students' : 'faculty'
                          }&departmentId=${detailData.department_id}&userId=${detailData.id}`}
                          className="inline-flex items-center gap-1.5 font-semibold text-teal hover:underline"
                        >
                          <span>
                            {detailData.roles.includes('STUDENT')
                              ? 'Provision Student Profile'
                              : 'Provision Faculty Profile'}
                          </span>
                          <ArrowRight className="w-3.5 h-3.5" />
                        </Link>
                      )}
                    </div>
                  )}

                  {detailData.profile_provisioning_status === 'NOT_APPLICABLE_ADMIN' && (
                    <div className="p-4 rounded-xl bg-surface-raised border border-glass-border text-xs text-text-secondary">
                      Institution-wide ADMIN accounts do not carry department-scoped student or faculty profiles.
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
