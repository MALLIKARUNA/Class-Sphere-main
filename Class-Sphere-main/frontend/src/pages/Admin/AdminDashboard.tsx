import React, { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  Activity,
  AlertTriangle,
  ArrowRight,
  BarChart3,
  BookOpen,
  Building2,
  CalendarClock,
  Camera,
  CheckCircle2,
  FileWarning,
  Globe,
  GraduationCap,
  Layers,
  Link2,
  RefreshCw,
  ScanFace,
  ShieldCheck,
  UserCheck,
  Users,
} from 'lucide-react';
import { useAuth } from '../../context/AuthContext';
import { useApiQuery } from '../../hooks/useApiQuery';
import { adminApi } from '../../services/api';
import {
  AdminDashboardAuditItem,
  AdminDashboardDepartmentComparison,
  AdminDashboardTrendPoint,
  AdminDashboardWatchItem,
  ModernLedgerStatus,
} from '../../types';
import { PageHeader } from '../../components/ui/PageHeader';
import { SurfacePanel } from '../../components/ui/SurfacePanel';
import { StatusPill, StatusVariant } from '../../components/ui/StatusPill';
import { LoadingState } from '../../components/ui/LoadingState';
import { ErrorState } from '../../components/ui/ErrorState';
import { EmptyState } from '../../components/ui/EmptyState';
import { Button } from '../../components/ui/Button';

const pctWidth = (count: number, total: number): string => {
  if (total <= 0 || count <= 0) return '0%';
  return `${Math.min(100, Math.max(0, (count / total) * 100)).toFixed(1)}%`;
};

const formatShortDate = (isoDate: string): string => {
  const parts = isoDate.split('-');
  if (parts.length !== 3) return isoDate;
  const [, month, day] = parts;
  const monthNames = [
    'Jan',
    'Feb',
    'Mar',
    'Apr',
    'May',
    'Jun',
    'Jul',
    'Aug',
    'Sep',
    'Oct',
    'Nov',
    'Dec',
  ];
  const mIdx = Number(month) - 1;
  return `${day} ${monthNames[mIdx] || month}`;
};

const ledgerStatusBadge = (
  status: ModernLedgerStatus,
  modernCount: number,
  legacyCount: number
): { variant: StatusVariant; label: string } => {
  switch (status) {
    case 'VERIFIED':
      return {
        variant: 'present',
        label: `Modern Verified (${modernCount} sampled)`,
      };
    case 'LEGACY_ONLY':
      return {
        variant: 'info',
        label: `Legacy Seed Preserved (${legacyCount})`,
      };
    case 'ANOMALY_DETECTED':
      return {
        variant: 'danger',
        label: 'Modern Chain Anomaly',
      };
    default:
      return {
        variant: 'neutral',
        label: 'No Ledger Blocks',
      };
  }
};

const watchSeverityVariant = (item: AdminDashboardWatchItem): StatusVariant => {
  if (item.source === 'SOS' || item.severity === 'CRITICAL' || item.severity === 'HIGH') {
    return 'danger';
  }
  if (item.source === 'ALERT' || item.source === 'DISPUTE' || item.severity === 'MEDIUM') {
    return 'warning';
  }
  return 'info';
};

const auditBlockBadge = (
  item: AdminDashboardAuditItem
): { variant: StatusVariant; label: string } => {
  if (item.block_format === 'MODERN') {
    return { variant: 'present', label: 'Modern SHA-256' };
  }
  if (item.block_format === 'LEGACY_SEED') {
    return { variant: 'info', label: 'Legacy Seed' };
  }
  return { variant: 'danger', label: 'Check Needed' };
};

export const AdminDashboard: React.FC = () => {
  const { user } = useAuth();
  const [selectedDepartmentId, setSelectedDepartmentId] = useState<string>('');
  const [activeTrendIndex, setActiveTrendIndex] = useState<number | null>(null);

  const { data, loading, error, refetch } = useApiQuery(
    () =>
      adminApi.getDashboard(
        selectedDepartmentId ? { department_id: selectedDepartmentId } : undefined
      ),
    [selectedDepartmentId]
  );

  useEffect(() => {
    if (data && data.attendance_trend.length > 0) {
      setActiveTrendIndex(data.attendance_trend.length - 1);
    } else {
      setActiveTrendIndex(null);
    }
  }, [data]);

  const kpis = data?.kpis;
  const activeTrendPoint: AdminDashboardTrendPoint | null =
    data &&
    activeTrendIndex !== null &&
    activeTrendIndex >= 0 &&
    activeTrendIndex < data.attendance_trend.length
      ? data.attendance_trend[activeTrendIndex]
      : null;

  const institution = data?.institution;
  const ledgerBadge = kpis
    ? ledgerStatusBadge(
        kpis.modern_ledger_status,
        kpis.modern_blocks_in_sample,
        kpis.legacy_seed_blocks_in_sample
      )
    : null;

  return (
    <div className="space-y-6 animate-in fade-in duration-200">
      <PageHeader
        eyebrow="Institution Administration"
        title="Admin Dashboard"
        description="Tenant-isolated operational intelligence across departments, accounts, academic provisioning, attendance capture, safety watchlists, and governance activity."
        badge={
          <StatusPill
            variant={data?.scope_mode === 'DEPARTMENT' ? 'present' : 'info'}
            label={
              data?.scope_mode === 'DEPARTMENT' && data.selected_department_code
                ? `Department Scope · ${data.selected_department_code}`
                : 'Institution Scope'
            }
          />
        }
        actions={
          <div className="flex flex-wrap items-center gap-2.5 w-full sm:w-auto">
            {data && (
              <div className="flex items-center gap-2 min-w-0 flex-1 sm:flex-initial">
                <label htmlFor="admin-dashboard-dept-scope" className="sr-only">
                  Filter by verified department
                </label>
                <select
                  id="admin-dashboard-dept-scope"
                  aria-label="Filter by department"
                  value={selectedDepartmentId}
                  onChange={(e) => setSelectedDepartmentId(e.target.value)}
                  className="w-full sm:w-56 px-3 py-2 rounded-xl bg-surface-deep border border-input-border text-xs font-medium text-text-primary focus:outline-none focus:ring-2 focus:ring-teal/30"
                >
                  <option value="">All Institution Departments</option>
                  {data.departments.map((dept) => (
                    <option key={dept.id} value={dept.id}>
                      {dept.code} · {dept.name}
                      {!dept.is_active ? ' (Inactive)' : ''}
                    </option>
                  ))}
                </select>
              </div>
            )}
            <Button
              type="button"
              variant="secondary"
              size="sm"
              onClick={refetch}
              isLoading={loading}
              leftIcon={<RefreshCw className="w-3.5 h-3.5" />}
            >
              Refresh
            </Button>
          </div>
        }
      />

      {loading && <LoadingState label="Aggregating tenant and verified department metrics..." />}

      {!loading && error && (
        <ErrorState
          title="Unable to Load Admin Dashboard"
          message={error}
          onRetry={refetch}
        />
      )}

      {!loading && !error && data && institution && kpis && (
        <div className="space-y-6">
          {/* Tenant Profile & Operator Strip */}
          <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
            <SurfacePanel variant="deep" className="lg:col-span-2 p-5 space-y-4">
              <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 pb-3 border-b border-glass-border">
                <div className="flex items-center gap-3 min-w-0">
                  <div className="w-10 h-10 rounded-xl bg-teal/10 border border-teal/20 text-teal flex items-center justify-center shrink-0">
                    <Building2 className="w-5 h-5" />
                  </div>
                  <div className="min-w-0">
                    <span className="text-[11px] font-mono uppercase tracking-wider text-teal block">
                      Authenticated Tenant Profile
                    </span>
                    <h2 className="text-base sm:text-lg font-semibold text-text-primary truncate">
                      {institution.name}
                    </h2>
                  </div>
                </div>
                <div className="flex flex-wrap items-center gap-2 shrink-0">
                  <StatusPill
                    variant={institution.is_active ? 'present' : 'danger'}
                    label={institution.is_active ? 'Active Institution' : 'Inactive'}
                  />
                  {selectedDepartmentId && (
                    <button
                      type="button"
                      onClick={() => setSelectedDepartmentId('')}
                      className="px-2.5 py-1 rounded-full text-[11px] font-medium bg-surface-raised border border-glass-border text-text-secondary hover:text-teal hover:border-teal/40 transition-colors"
                    >
                      Clear Dept Filter
                    </button>
                  )}
                </div>
              </div>

              <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
                <div className="p-3 rounded-xl bg-surface-raised border border-glass-border">
                  <span className="text-[10px] font-mono uppercase text-text-muted block">
                    Tenant Code
                  </span>
                  <span className="text-xs sm:text-sm font-semibold font-mono text-text-primary mt-0.5 block truncate">
                    {institution.code}
                  </span>
                </div>
                <div className="p-3 rounded-xl bg-surface-raised border border-glass-border">
                  <span className="text-[10px] font-mono uppercase text-text-muted flex items-center gap-1">
                    <Globe className="w-3 h-3 text-teal" />
                    <span>Domain</span>
                  </span>
                  <span className="text-xs sm:text-sm font-semibold font-mono text-text-primary mt-0.5 block truncate">
                    {institution.domain || 'Not configured'}
                  </span>
                </div>
                <div className="p-3 rounded-xl bg-surface-raised border border-glass-border">
                  <span className="text-[10px] font-mono uppercase text-text-muted block">
                    Timezone
                  </span>
                  <span className="text-xs sm:text-sm font-semibold font-mono text-text-primary mt-0.5 block truncate">
                    {institution.timezone}
                  </span>
                </div>
                <div className="p-3 rounded-xl bg-surface-raised border border-glass-border">
                  <span className="text-[10px] font-mono uppercase text-text-muted block">
                    Campus Date
                  </span>
                  <span className="text-xs sm:text-sm font-semibold font-mono text-text-primary mt-0.5 block">
                    {formatShortDate(data.campus_date)}
                  </span>
                </div>
              </div>
            </SurfacePanel>

            <SurfacePanel variant="deep" className="p-5 space-y-3">
              <div className="flex items-center gap-3 pb-3 border-b border-glass-border">
                <div className="w-10 h-10 rounded-xl bg-rose-500/10 border border-rose-500/20 text-rose-700 flex items-center justify-center shrink-0">
                  <UserCheck className="w-5 h-5" />
                </div>
                <div className="min-w-0">
                  <span className="text-[11px] font-mono uppercase tracking-wider text-text-muted block">
                    Signed-In Operator
                  </span>
                  <h2 className="text-sm font-semibold text-text-primary truncate">
                    {user?.full_name || 'System Administrator'}
                  </h2>
                </div>
              </div>

              <div className="space-y-2 text-xs">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-text-muted">Role</span>
                  <span className="font-mono font-semibold text-rose-700">{user?.role}</span>
                </div>
                <div className="flex items-center justify-between gap-2">
                  <span className="text-text-muted">Email</span>
                  <span className="font-mono text-text-primary truncate max-w-[180px]">
                    {user?.email}
                  </span>
                </div>
                <div className="flex items-center justify-between gap-2">
                  <span className="text-text-muted">Active Scope</span>
                  <span className="font-mono text-text-secondary truncate max-w-[180px]">
                    {data.scope_mode === 'DEPARTMENT' && data.selected_department_code
                      ? `${data.selected_department_code} (RLS Verified)`
                      : 'Institution-Wide'}
                  </span>
                </div>
              </div>
            </SurfacePanel>
          </div>

          {/* Primary KPI Row (4 High-Signal Cards) */}
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
            <SurfacePanel variant="deep" className="p-5 space-y-2">
              <div className="flex items-center justify-between">
                <div className="w-9 h-9 rounded-xl bg-teal/10 border border-teal/20 text-teal flex items-center justify-center">
                  <Layers className="w-4 h-4" />
                </div>
                <StatusPill
                  variant={kpis.departments_without_hod > 0 ? 'warning' : 'present'}
                  label={
                    kpis.departments_without_hod > 0
                      ? `${kpis.departments_without_hod} Missing HOD`
                      : 'HOD Coverage OK'
                  }
                />
              </div>
              <span className="text-[11px] font-semibold uppercase tracking-wider text-text-muted block">
                Departments
              </span>
              <div className="flex items-baseline gap-2">
                <span className="text-3xl font-bold font-mono text-text-primary">
                  {kpis.active_departments}
                </span>
                <span className="text-xs font-mono text-text-muted">
                  / {kpis.total_departments} total
                </span>
              </div>
              <p className="text-[11px] text-text-secondary">
                {kpis.departments_with_published_timetable} published timetable
                {kpis.departments_with_published_timetable === 1 ? '' : 's'}
                {kpis.inactive_departments > 0
                  ? ` · ${kpis.inactive_departments} inactive`
                  : ''}
              </p>
            </SurfacePanel>

            <SurfacePanel variant="deep" className="p-5 space-y-2">
              <div className="flex items-center justify-between">
                <div className="w-9 h-9 rounded-xl bg-sky-500/10 border border-sky-500/20 text-sky-700 flex items-center justify-center">
                  <Users className="w-4 h-4" />
                </div>
                <StatusPill
                  variant={kpis.unprovisioned_total > 0 ? 'warning' : 'present'}
                  label={
                    kpis.unprovisioned_total > 0
                      ? `${kpis.unprovisioned_total} Unprovisioned`
                      : 'Profiles Synced'
                  }
                />
              </div>
              <span className="text-[11px] font-semibold uppercase tracking-wider text-text-muted block">
                Distinct User Accounts
              </span>
              <div className="flex items-baseline gap-2">
                <span className="text-3xl font-bold font-mono text-text-primary">
                  {kpis.active_users}
                </span>
                <span className="text-xs font-mono text-text-muted">
                  / {kpis.total_users} total
                </span>
              </div>
              <p className="text-[11px] text-text-secondary">
                {kpis.inactive_users} inactive accounts · {kpis.multi_role_users} multi-role
              </p>
            </SurfacePanel>

            <SurfacePanel variant="deep" className="p-5 space-y-2">
              <div className="flex items-center justify-between">
                <div className="w-9 h-9 rounded-xl bg-indigo-500/10 border border-indigo-500/20 text-indigo-700 flex items-center justify-center">
                  <GraduationCap className="w-4 h-4" />
                </div>
                <span className="text-[11px] font-mono text-text-muted flex items-center gap-1">
                  <Camera className="w-3.5 h-3.5 text-teal" />
                  {kpis.camera_classrooms}/{kpis.active_classrooms} cams
                </span>
              </div>
              <span className="text-[11px] font-semibold uppercase tracking-wider text-text-muted block">
                Active Academic Profiles
              </span>
              <div className="flex items-baseline gap-2">
                <span className="text-3xl font-bold font-mono text-text-primary">
                  {kpis.active_student_profiles}
                </span>
                <span className="text-xs font-mono text-text-muted">
                  students · {kpis.active_faculty_profiles} faculty
                </span>
              </div>
              <p className="text-[11px] text-text-secondary">
                {kpis.active_batches} batches · {kpis.active_sections} sections ·{' '}
                {kpis.active_subjects} subjects
              </p>
            </SurfacePanel>

            <SurfacePanel variant="deep" className="p-5 space-y-2">
              <div className="flex items-center justify-between">
                <div className="w-9 h-9 rounded-xl bg-emerald-500/10 border border-emerald-500/20 text-emerald-700 flex items-center justify-center">
                  <Activity className="w-4 h-4" />
                </div>
                <StatusPill
                  variant={
                    kpis.open_sos_incidents > 0 || kpis.open_department_alerts > 0
                      ? 'danger'
                      : kpis.live_sessions_now > 0
                      ? 'present'
                      : 'neutral'
                  }
                  pulse={kpis.live_sessions_now > 0 || kpis.open_sos_incidents > 0}
                  label={
                    kpis.open_sos_incidents > 0
                      ? `${kpis.open_sos_incidents} Open SOS`
                      : kpis.live_sessions_now > 0
                      ? `${kpis.live_sessions_now} Live Session`
                      : `${kpis.conducted_sessions} Conducted`
                  }
                />
              </div>
              <span className="text-[11px] font-semibold uppercase tracking-wider text-text-muted block">
                Attendance &amp; Safety
              </span>
              <div className="flex items-baseline gap-2">
                <span className="text-3xl font-bold font-mono text-text-primary">
                  {kpis.student_attendance_percentage.toFixed(1)}%
                </span>
                <span className="text-xs font-mono text-teal font-medium">
                  {kpis.attendance_capture_rate.toFixed(1)}% capture
                </span>
              </div>
              <p className="text-[11px] text-text-secondary">
                {kpis.open_department_alerts} alerts · {kpis.pending_attendance_disputes} pending disputes
              </p>
            </SurfacePanel>
          </div>

          {/* Analytics Row: Attendance Trend Chart + Identity/Profile/Readiness */}
          <div className="grid grid-cols-1 lg:grid-cols-3 gap-6 items-start">
            {/* Session Attendance Trend & Distribution (2 columns wide) */}
            <SurfacePanel variant="deep" className="lg:col-span-2 p-5 sm:p-6 space-y-5">
              <div className="flex flex-col sm:flex-row sm:items-start sm:justify-between gap-3 pb-4 border-b border-glass-border">
                <div>
                  <div className="flex items-center gap-2">
                    <BarChart3 className="w-4 h-4 text-teal" />
                    <h3 className="text-base font-semibold text-text-primary">
                      Attendance Capture vs Student Attendance
                    </h3>
                  </div>
                  <p className="text-xs text-text-secondary mt-1">
                    <strong>Session Capture Rate</strong> measures conducted lectures with captured
                    attendance ({kpis.sessions_with_attendance}/{kpis.conducted_sessions} ={' '}
                    {kpis.attendance_capture_rate.toFixed(1)}%).{' '}
                    <strong>Student Attendance %</strong> reflects Present + Late marks across{' '}
                    {kpis.total_attendance_records.toLocaleString()} captured operational records
                    (active &amp; completed sessions, {kpis.finalized_sessions} finalized;{' '}
                    {kpis.student_attendance_percentage.toFixed(1)}%).
                  </p>
                </div>
                <div className="flex flex-wrap items-center gap-2 shrink-0">
                  <StatusPill
                    variant={kpis.sessions_today > 0 ? 'present' : 'info'}
                    label={
                      kpis.sessions_today > 0
                        ? `Today: ${kpis.sessions_today_captured}/${kpis.sessions_today} captured (${kpis.today_student_attendance_percentage.toFixed(1)}% att)`
                        : kpis.latest_session_date
                        ? `0 sessions today · Latest ${formatShortDate(kpis.latest_session_date)}`
                        : 'No conducted sessions'
                    }
                  />
                </div>
              </div>

              {/* Overall Status Distribution Bar */}
              <div className="space-y-2.5">
                <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                  <span className="font-medium text-text-primary">
                    Record Distribution ({kpis.total_attendance_records.toLocaleString()} total records ·{' '}
                    {kpis.finalized_sessions} finalized sessions)
                  </span>
                  <div className="flex flex-wrap items-center gap-3 text-[11px] font-mono">
                    <span className="flex items-center gap-1.5 text-emerald-700">
                      <span className="w-2 h-2 rounded-full bg-emerald-500" />
                      Present {kpis.present_records} (
                      {pctWidth(kpis.present_records, kpis.total_attendance_records)})
                    </span>
                    <span className="flex items-center gap-1.5 text-amber-800">
                      <span className="w-2 h-2 rounded-full bg-amber-400" />
                      Late {kpis.late_records} (
                      {pctWidth(kpis.late_records, kpis.total_attendance_records)})
                    </span>
                    <span className="flex items-center gap-1.5 text-slate-600">
                      <span className="w-2 h-2 rounded-full bg-slate-400" />
                      Unverified {kpis.unverified_records} (
                      {pctWidth(kpis.unverified_records, kpis.total_attendance_records)})
                    </span>
                    <span className="flex items-center gap-1.5 text-rose-700">
                      <span className="w-2 h-2 rounded-full bg-rose-500" />
                      Absent {kpis.absent_records} (
                      {pctWidth(kpis.absent_records, kpis.total_attendance_records)})
                    </span>
                  </div>
                </div>

                <div
                  className="w-full h-3 rounded-full bg-surface-raised border border-glass-border overflow-hidden flex"
                  role="img"
                  aria-label={`Present ${kpis.present_records}, Late ${kpis.late_records}, Unverified ${kpis.unverified_records}, Absent ${kpis.absent_records}`}
                >
                  {kpis.total_attendance_records > 0 ? (
                    <>
                      <div
                        className="bg-emerald-500 h-full transition-all duration-300"
                        style={{
                          width: pctWidth(kpis.present_records, kpis.total_attendance_records),
                        }}
                      />
                      <div
                        className="bg-amber-400 h-full transition-all duration-300"
                        style={{
                          width: pctWidth(kpis.late_records, kpis.total_attendance_records),
                        }}
                      />
                      <div
                        className="bg-slate-400 h-full transition-all duration-300"
                        style={{
                          width: pctWidth(kpis.unverified_records, kpis.total_attendance_records),
                        }}
                      />
                      <div
                        className="bg-rose-500 h-full transition-all duration-300"
                        style={{
                          width: pctWidth(kpis.absent_records, kpis.total_attendance_records),
                        }}
                      />
                    </>
                  ) : (
                    <div className="w-full h-full bg-surface-raised" />
                  )}
                </div>
              </div>

              {/* Recent Session Trend Columns */}
              {data.attendance_trend.length === 0 ? (
                <EmptyState
                  icon={<CalendarClock className="w-6 h-6 text-text-muted" />}
                  title="No Conducted Sessions Yet"
                  description="Attendance trends will populate automatically as faculty conduct scheduled sessions across departments."
                />
              ) : (
                <div className="space-y-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="text-xs font-semibold uppercase tracking-wider text-text-muted">
                      Recent Session Dates ({data.attendance_trend.length} active days shown)
                    </span>
                    {activeTrendPoint && (
                      <span className="text-xs font-mono text-text-primary bg-surface-raised px-2.5 py-1 rounded-lg border border-glass-border">
                        {formatShortDate(activeTrendPoint.session_date)}: Att{' '}
                        {activeTrendPoint.student_attendance_percentage.toFixed(1)}% · Capture{' '}
                        {activeTrendPoint.captured_sessions}/{activeTrendPoint.total_sessions} (
                        {activeTrendPoint.attendance_capture_rate.toFixed(0)}%)
                      </span>
                    )}
                  </div>

                  <div className="overflow-x-auto pb-1">
                    <div className="flex items-end gap-2 min-w-[440px] h-44 px-3 pt-4 pb-2 rounded-xl bg-surface-raised border border-glass-border">
                      {data.attendance_trend.map((pt, idx) => {
                        const isSelected = activeTrendIndex === idx;
                        const recTotal = Math.max(1, pt.total_records);
                        return (
                          <button
                            key={pt.session_date}
                            type="button"
                            onClick={() => setActiveTrendIndex(idx)}
                            onMouseEnter={() => setActiveTrendIndex(idx)}
                            className={`flex-1 min-w-[34px] flex flex-col items-center gap-1.5 group focus-ring rounded-lg p-1 transition-colors ${
                              isSelected ? 'bg-surface-deep shadow-sm ring-1 ring-teal/30' : 'hover:bg-surface-deep/60'
                            }`}
                            aria-label={`${pt.session_date}: Student attendance ${pt.student_attendance_percentage}%, capture ${pt.captured_sessions} of ${pt.total_sessions}`}
                          >
                            <span className="text-[10px] font-mono font-semibold text-text-primary">
                              {pt.total_records > 0
                                ? `${pt.student_attendance_percentage.toFixed(0)}%`
                                : '—'}
                            </span>
                            <div className="w-full max-w-[26px] h-24 rounded-md bg-surface-deep border border-glass-border overflow-hidden flex flex-col justify-end">
                              {pt.total_records > 0 ? (
                                <>
                                  <div
                                    className="w-full bg-rose-500"
                                    style={{ height: pctWidth(pt.absent_count, recTotal) }}
                                  />
                                  <div
                                    className="w-full bg-slate-400"
                                    style={{ height: pctWidth(pt.unverified_count, recTotal) }}
                                  />
                                  <div
                                    className="w-full bg-amber-400"
                                    style={{ height: pctWidth(pt.late_count, recTotal) }}
                                  />
                                  <div
                                    className="w-full bg-emerald-500"
                                    style={{ height: pctWidth(pt.present_count, recTotal) }}
                                  />
                                </>
                              ) : (
                                <div className="w-full h-1 bg-slate-300" />
                              )}
                            </div>
                            <span className="text-[10px] font-mono text-text-muted leading-none">
                              {formatShortDate(pt.session_date)}
                            </span>
                            <span className="text-[9px] font-mono text-teal leading-none">
                              {pt.captured_sessions}/{pt.total_sessions}
                            </span>
                          </button>
                        );
                      })}
                    </div>
                  </div>

                  {activeTrendPoint && (
                    <div className="grid grid-cols-2 sm:grid-cols-5 gap-2 text-[11px] font-mono">
                      <div className="p-2 rounded-lg bg-surface-raised border border-glass-border">
                        <span className="text-text-muted block">Date</span>
                        <span className="font-semibold text-text-primary">
                          {activeTrendPoint.session_date}
                        </span>
                      </div>
                      <div className="p-2 rounded-lg bg-surface-raised border border-glass-border">
                        <span className="text-emerald-700 block">Present</span>
                        <span className="font-semibold text-text-primary">
                          {activeTrendPoint.present_count}
                        </span>
                      </div>
                      <div className="p-2 rounded-lg bg-surface-raised border border-glass-border">
                        <span className="text-amber-800 block">Late</span>
                        <span className="font-semibold text-text-primary">
                          {activeTrendPoint.late_count}
                        </span>
                      </div>
                      <div className="p-2 rounded-lg bg-surface-raised border border-glass-border">
                        <span className="text-slate-600 block">Unverified</span>
                        <span className="font-semibold text-text-primary">
                          {activeTrendPoint.unverified_count}
                        </span>
                      </div>
                      <div className="p-2 rounded-lg bg-surface-raised border border-glass-border">
                        <span className="text-rose-700 block">Absent</span>
                        <span className="font-semibold text-text-primary">
                          {activeTrendPoint.absent_count}
                        </span>
                      </div>
                    </div>
                  )}
                </div>
              )}
            </SurfacePanel>

            {/* Identity Mix, Profile Separation & Readiness Column */}
            <div className="space-y-4">
              <SurfacePanel variant="deep" className="p-5 space-y-4">
                <div className="flex items-center justify-between pb-3 border-b border-glass-border">
                  <div>
                    <h3 className="text-sm font-semibold text-text-primary">
                      Identity &amp; Academic Profiles
                    </h3>
                    <p className="text-[11px] text-text-muted">
                      Distinct users vs overlapping role memberships &amp; profile lifecycle
                    </p>
                  </div>
                  <Link
                    to="/admin/academics"
                    className="text-xs font-medium text-teal hover:underline shrink-0"
                  >
                    Provision →
                  </Link>
                </div>

                {/* Role distribution bars (overlapping roles clearly labeled) */}
                <div className="space-y-2">
                  {[
                    {
                      label: 'Students (Role)',
                      active: kpis.active_student_role_users,
                      total: kpis.student_role_users,
                      tone: 'bg-teal',
                    },
                    {
                      label: 'Faculty (Role)',
                      active: kpis.active_faculty_role_users,
                      total: kpis.faculty_role_users,
                      tone: 'bg-sky-500',
                    },
                    {
                      label: 'HOD (Role)',
                      active: kpis.active_hod_role_users,
                      total: kpis.hod_role_users,
                      tone: 'bg-indigo-500',
                    },
                    {
                      label: 'Admin (Role)',
                      active: kpis.active_admin_role_users,
                      total: kpis.admin_role_users,
                      tone: 'bg-rose-500',
                    },
                  ].map((r) => (
                    <div key={r.label} className="space-y-1">
                      <div className="flex items-center justify-between text-[11px]">
                        <span className="text-text-secondary">{r.label}</span>
                        <span className="font-mono font-semibold text-text-primary">
                          {r.active} active / {r.total}
                        </span>
                      </div>
                      <div className="w-full h-1.5 rounded-full bg-surface-raised border border-glass-border overflow-hidden">
                        <div
                          className={`h-full rounded-full ${r.tone}`}
                          style={{
                            width: pctWidth(r.total, Math.max(1, kpis.total_users)),
                          }}
                        />
                      </div>
                    </div>
                  ))}
                  {kpis.unassigned_department_users > 0 && (
                    <p className="text-[11px] text-text-muted pt-1">
                      Institution-scoped accounts without department:{' '}
                      <span className="font-mono font-semibold text-text-primary">
                        {kpis.unassigned_department_users}
                      </span>
                      {kpis.non_admin_unassigned_users > 0 &&
                        ` (${kpis.non_admin_unassigned_users} non-Admin awaiting dept)`}
                    </p>
                  )}
                </div>

                {/* Profile Statuses separated cleanly */}
                <div className="pt-3 border-t border-glass-border grid grid-cols-2 gap-2 text-[11px]">
                  <div className="p-2.5 rounded-xl bg-surface-raised border border-glass-border">
                    <span className="text-text-muted block">Student Profiles</span>
                    <span className="font-mono font-semibold text-text-primary block mt-0.5">
                      {kpis.active_student_profiles} ACTIVE
                    </span>
                    <span className="font-mono text-text-muted block">
                      {kpis.suspended_student_profiles} SUSP · {kpis.alumni_student_profiles} ALUM
                    </span>
                  </div>
                  <div className="p-2.5 rounded-xl bg-surface-raised border border-glass-border">
                    <span className="text-text-muted block">Faculty Profiles</span>
                    <span className="font-mono font-semibold text-text-primary block mt-0.5">
                      {kpis.active_faculty_profiles} ACTIVE
                    </span>
                    <span className="font-mono text-text-muted block">
                      {kpis.inactive_faculty_profiles} INACTIVE
                    </span>
                  </div>
                </div>

                <div className="p-3 rounded-xl bg-surface-raised border border-glass-border flex items-center justify-between gap-2 text-xs">
                  <div>
                    <span className="font-medium text-text-primary block">
                      Unprovisioned Dept Accounts
                    </span>
                    <span className="text-[11px] text-text-muted font-mono">
                      {kpis.unprovisioned_students} students · {kpis.unprovisioned_faculty} faculty/HOD
                    </span>
                  </div>
                  <StatusPill
                    variant={kpis.unprovisioned_total > 0 ? 'warning' : 'present'}
                    label={String(kpis.unprovisioned_total)}
                  />
                </div>
              </SurfacePanel>

              {/* Aggregate Biometric & Operational Readiness (NO PII/keys) */}
              <SurfacePanel variant="deep" className="p-5 space-y-3">
                <div className="flex items-center justify-between pb-2 border-b border-glass-border">
                  <div className="flex items-center gap-2">
                    <ScanFace className="w-4 h-4 text-teal" />
                    <h3 className="text-sm font-semibold text-text-primary">
                      Infrastructure &amp; Biometric Readiness
                    </h3>
                  </div>
                  <span className="text-[10px] font-mono uppercase text-text-muted">
                    Aggregate Only
                  </span>
                </div>

                {[
                  {
                    label: 'Camera-Enabled Classrooms',
                    value: `${kpis.camera_classrooms}/${kpis.active_classrooms}`,
                    width: pctWidth(kpis.camera_classrooms, kpis.active_classrooms),
                    barClass: 'bg-teal',
                  },
                  {
                    label: 'Face Registration Coverage (Active Students)',
                    value: `${kpis.biometric_coverage_percentage.toFixed(1)}% (${kpis.biometric_registered_students} reg)`,
                    width: `${Math.min(100, kpis.biometric_coverage_percentage).toFixed(1)}%`,
                    barClass: 'bg-sky-500',
                  },
                  {
                    label: 'Published Timetables (Active Depts)',
                    value: `${kpis.departments_with_published_timetable}/${kpis.active_departments}`,
                    width: pctWidth(
                      kpis.departments_with_published_timetable,
                      kpis.active_departments
                    ),
                    barClass: 'bg-indigo-500',
                  },
                ].map((metric) => (
                  <div key={metric.label} className="space-y-1">
                    <div className="flex items-center justify-between text-[11px] gap-2">
                      <span className="text-text-secondary truncate">{metric.label}</span>
                      <span className="font-mono font-semibold text-text-primary shrink-0">
                        {metric.value}
                      </span>
                    </div>
                    <div className="w-full h-1.5 rounded-full bg-surface-raised border border-glass-border overflow-hidden">
                      <div
                        className={`h-full rounded-full ${metric.barClass}`}
                        style={{ width: metric.width }}
                      />
                    </div>
                  </div>
                ))}

                <p className="text-[10px] text-text-muted leading-relaxed">
                  Biometric metrics report anonymized aggregate enrollment readiness only (
                  {kpis.biometric_revoked_students} revoked). Embeddings and consent logs are never
                  exposed on Admin views.
                </p>
              </SurfacePanel>
            </div>
          </div>

          {/* Department Comparison Panel */}
          <SurfacePanel variant="deep" className="p-5 sm:p-6 space-y-4">
            <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 pb-3 border-b border-glass-border">
              <div>
                <h3 className="text-base font-semibold text-text-primary">
                  Verified Department Comparison
                </h3>
                <p className="text-xs text-text-secondary">
                  Each department row is aggregated exclusively through verified tenant and department RLS scope.
                </p>
              </div>
              <Link
                to="/admin/departments"
                className="text-xs font-medium text-teal hover:underline shrink-0"
              >
                Manage Departments →
              </Link>
            </div>

            {data.department_breakdown.length === 0 ? (
              <EmptyState
                title="No Departments Configured"
                description="Create your first department in Departments Management to begin onboarding cohorts."
              />
            ) : (
              <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-4">
                {data.department_breakdown.map((dept: AdminDashboardDepartmentComparison) => {
                  const deptBadge = ledgerStatusBadge(
                    dept.audit_modern_status,
                    dept.audit_modern_blocks_in_sample,
                    dept.audit_legacy_seed_blocks_in_sample
                  );
                  const isFocused = selectedDepartmentId === dept.id;
                  return (
                    <div
                      key={dept.id}
                      className={`p-4 rounded-xl bg-surface-raised border transition-colors space-y-3 ${
                        isFocused ? 'border-teal/50 ring-1 ring-teal/20' : 'border-glass-border'
                      }`}
                    >
                      <div className="flex items-start justify-between gap-2">
                        <div className="min-w-0">
                          <div className="flex items-center gap-2">
                            <span className="text-xs font-mono font-bold text-teal">
                              {dept.code}
                            </span>
                            <StatusPill
                              variant={dept.is_active ? 'present' : 'absent'}
                              label={dept.is_active ? 'Active' : 'Inactive'}
                            />
                          </div>
                          <h4 className="text-sm font-semibold text-text-primary truncate mt-1">
                            {dept.name}
                          </h4>
                        </div>
                        <button
                          type="button"
                          onClick={() =>
                            setSelectedDepartmentId((curr) => (curr === dept.id ? '' : dept.id))
                          }
                          className="px-2.5 py-1 rounded-lg bg-surface-deep border border-glass-border text-[11px] font-medium text-text-secondary hover:text-teal hover:border-teal/40 transition-colors shrink-0"
                        >
                          {isFocused ? 'Show All' : 'Inspect'}
                        </button>
                      </div>

                      <div className="grid grid-cols-3 gap-2 text-[11px] font-mono">
                        <div className="p-2 rounded-lg bg-surface-deep border border-glass-border">
                          <span className="text-text-muted block">Profiles</span>
                          <span className="font-semibold text-text-primary">
                            {dept.active_student_profiles}S / {dept.active_faculty_profiles}F
                          </span>
                        </div>
                        <div className="p-2 rounded-lg bg-surface-deep border border-glass-border">
                          <span className="text-text-muted block">Capture</span>
                          <span className="font-semibold text-text-primary">
                            {dept.attendance_capture_rate.toFixed(1)}%
                          </span>
                        </div>
                        <div className="p-2 rounded-lg bg-surface-deep border border-glass-border">
                          <span className="text-text-muted block">Attendance</span>
                          <span className="font-semibold text-text-primary">
                            {dept.student_attendance_percentage.toFixed(1)}%
                          </span>
                        </div>
                      </div>

                      <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-text-secondary">
                        <span>
                          {dept.batches_count} batches · {dept.sections_count} sec ·{' '}
                          {dept.camera_classrooms_count}/{dept.classrooms_count} cam rooms
                        </span>
                        <span className="font-mono">
                          {dept.has_published_timetable
                            ? `TT: ${dept.published_academic_term || 'Published'}`
                            : 'TT: Unpublished'}
                        </span>
                      </div>

                      <div className="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-glass-border">
                        <StatusPill variant={deptBadge.variant} label={deptBadge.label} />
                        <span className="text-[10px] font-mono text-text-muted">
                          {dept.open_sos_count} SOS · {dept.open_alerts_count} alerts ·{' '}
                          {dept.pending_disputes_count} disputes
                        </span>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </SurfacePanel>

          {/* Bottom Split: Attention Queue + Department Audit Activity */}
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-6 items-start">
            {/* Institutional Attention Queue */}
            <SurfacePanel variant="deep" className="p-5 sm:p-6 space-y-4">
              <div className="flex items-center justify-between pb-3 border-b border-glass-border">
                <div className="flex items-center gap-2">
                  <AlertTriangle className="w-4 h-4 text-amber-700" />
                  <div>
                    <h3 className="text-base font-semibold text-text-primary">
                      Safety, Disputes &amp; Governance Queue
                    </h3>
                    <p className="text-xs text-text-muted">
                      Active SOS incidents, department alerts, pending attendance disputes, and
                      missing operational prerequisites
                    </p>
                  </div>
                </div>
                <span className="text-xs font-mono px-2.5 py-0.5 rounded-full bg-surface-raised border border-glass-border text-text-primary shrink-0">
                  {data.attention_queue.length}
                </span>
              </div>

              {data.attention_queue.length === 0 ? (
                <EmptyState
                  icon={<CheckCircle2 className="w-6 h-6 text-emerald-700" />}
                  title="All Monitored Queues Clear"
                  description="No open SOS emergencies, unresolved department alerts, pending attendance disputes, or missing HOD assignments in this scope."
                />
              ) : (
                <div className="space-y-2.5">
                  {data.attention_queue.map((item) => (
                    <div
                      key={`${item.source}-${item.id}`}
                      className="p-3 rounded-xl bg-surface-raised border border-glass-border space-y-1"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex items-center gap-2 min-w-0">
                          <StatusPill
                            variant={watchSeverityVariant(item)}
                            label={item.source}
                          />
                          {item.department_code && (
                            <span className="text-[11px] font-mono font-semibold text-teal">
                              {item.department_code}
                            </span>
                          )}
                          <span className="text-xs font-semibold text-text-primary truncate">
                            {item.title}
                          </span>
                        </div>
                        <span className="text-[10px] font-mono text-text-muted">
                          {item.status}
                        </span>
                      </div>
                      {item.detail && (
                        <p className="text-xs text-text-secondary line-clamp-2">{item.detail}</p>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </SurfacePanel>

            {/* Recent Department Audit Ledger Feed (Legacy vs Modern cleanly separated) */}
            <SurfacePanel variant="deep" className="p-5 sm:p-6 space-y-4">
              <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 pb-3 border-b border-glass-border">
                <div className="flex items-center gap-2">
                  <ShieldCheck className="w-4 h-4 text-teal" />
                  <div>
                    <h3 className="text-base font-semibold text-text-primary">
                      Recent Department Audit Activity
                    </h3>
                    <p className="text-xs text-text-muted">
                      {kpis.total_audit_blocks} total blocks ({kpis.sampled_audit_blocks} sampled ·{' '}
                      {kpis.modern_blocks_in_sample} modern, {kpis.legacy_seed_blocks_in_sample}{' '}
                      legacy seed)
                    </p>
                  </div>
                </div>
                {ledgerBadge && (
                  <StatusPill variant={ledgerBadge.variant} label={ledgerBadge.label} />
                )}
              </div>

              <div className="p-3 rounded-xl bg-surface-raised border border-glass-border text-[11px] text-text-secondary flex items-start gap-2">
                <FileWarning className="w-4 h-4 text-teal shrink-0 mt-0.5" />
                <div className="space-y-1">
                  <p>{data.audit_governance_note}</p>
                  <Link
                    to="/admin/audit"
                    className="inline-flex items-center gap-1 font-medium text-teal hover:underline"
                  >
                    <span>Open Governance &amp; Audit</span>
                    <ArrowRight className="w-3 h-3" />
                  </Link>
                </div>
              </div>

              {data.recent_audits.length === 0 ? (
                <EmptyState
                  title="No Audit Blocks Recorded Yet"
                  description="Department administrative mutations and HOD endorsements will appear here once recorded."
                />
              ) : (
                <div className="space-y-2.5">
                  {data.recent_audits.map((entry) => {
                    const fmtBadge = auditBlockBadge(entry);
                    return (
                      <div
                        key={`${entry.department_id}-${entry.block_index}`}
                        className="p-3 rounded-xl bg-surface-raised border border-glass-border text-xs space-y-1"
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="flex items-center gap-2 min-w-0">
                            <span className="font-mono font-bold text-teal">
                              {entry.department_code}
                            </span>
                            <span className="font-mono font-semibold text-text-primary">
                              Block #{entry.block_index}
                            </span>
                            {entry.event && (
                              <span className="text-text-secondary truncate">{entry.event}</span>
                            )}
                          </div>
                          <StatusPill variant={fmtBadge.variant} label={fmtBadge.label} />
                        </div>
                        <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] font-mono text-text-muted">
                          <span className="inline-flex items-center gap-1">
                            <Link2 className="w-3 h-3 text-teal" />
                            {entry.ledger_hash_preview}... · {entry.endorsed_by}
                          </span>
                          <span>{new Date(entry.created_at).toLocaleString()}</span>
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </SurfacePanel>
          </div>

          {/* Administrative Module Quick Navigation */}
          <div className="space-y-3">
            <div>
              <h2 className="text-base font-semibold text-text-primary">
                Administrative Consoles
              </h2>
              <p className="text-xs text-text-secondary">
                Navigate directly to protected <code className="font-mono text-text-primary">/admin/*</code> workflows.
              </p>
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
              {[
                {
                  to: '/admin/departments',
                  title: 'Departments',
                  eyebrow: 'Organizational Scope',
                  stat: `${kpis.active_departments} active / ${kpis.total_departments}`,
                  description:
                    'Create, edit, activate/deactivate departments and inspect per-department audit blocks.',
                  icon: Layers,
                },
                {
                  to: '/admin/users',
                  title: 'Users & Roles',
                  eyebrow: 'Identity Governance',
                  stat: `${kpis.active_users} active / ${kpis.total_users}`,
                  description:
                    'Manage ADMIN, HOD, FACULTY, and STUDENT accounts, roles, and password resets.',
                  icon: Users,
                },
                {
                  to: '/admin/academics',
                  title: 'Academics',
                  eyebrow: 'Academic Catalog',
                  stat: `${kpis.unprovisioned_total} pending profiles`,
                  description:
                    'Manage batches, sections, subjects, and Student/Faculty academic profile provisioning.',
                  icon: BookOpen,
                },
                {
                  to: '/admin/audit',
                  title: 'Governance & Audit',
                  eyebrow: 'Audit & Compliance',
                  stat: `${kpis.total_audit_blocks} ledger blocks`,
                  description:
                    'Full multi-department cryptographic chain verification and unscoped institution audit logs.',
                  icon: ShieldCheck,
                },
              ].map((card) => {
                const Icon = card.icon;
                return (
                  <Link
                    key={card.to}
                    to={card.to}
                    className="group block focus-ring rounded-xl"
                  >
                    <SurfacePanel
                      variant="deep"
                      className="p-5 h-full flex flex-col justify-between gap-4 hover:border-teal/40 transition-colors"
                    >
                      <div className="space-y-2.5">
                        <div className="flex items-center justify-between gap-2">
                          <div className="w-9 h-9 rounded-lg bg-teal/10 border border-teal/20 text-teal flex items-center justify-center">
                            <Icon className="w-4 h-4" />
                          </div>
                          <span className="text-[10px] font-mono uppercase text-text-muted">
                            {card.eyebrow}
                          </span>
                        </div>
                        <div>
                          <div className="flex items-center justify-between gap-2">
                            <h3 className="text-sm font-semibold text-text-primary group-hover:text-teal transition-colors">
                              {card.title}
                            </h3>
                            <span className="text-[10px] font-mono px-2 py-0.5 rounded bg-surface-raised border border-glass-border text-text-secondary">
                              {card.stat}
                            </span>
                          </div>
                          <p className="text-xs text-text-secondary mt-1.5 leading-relaxed">
                            {card.description}
                          </p>
                        </div>
                      </div>
                      <div className="flex items-center gap-1.5 text-xs font-medium text-teal pt-2 border-t border-glass-border">
                        <span>Open Module</span>
                        <ArrowRight className="w-3.5 h-3.5 group-hover:translate-x-0.5 transition-transform" />
                      </div>
                    </SurfacePanel>
                  </Link>
                );
              })}
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
