import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Activity,
  AlertTriangle,
  Building2,
  CheckCircle2,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ChevronUp,
  Database,
  FileSearch,
  Filter,
  Globe,
  History,
  Lock,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  UserCheck,
} from 'lucide-react';
import { adminApi } from '../../services/api';
import {
  ActorSnapshotStatus,
  AdminAttendanceOverrideItem,
  AdminAttendanceOverridesResponse,
  AdminAuditEventItem,
  AdminAuditEventsResponse,
  AdminAuditLedgerInventoryItem,
  AdminAuditLedgersResponse,
  AdminAuditVerifyResponse,
  AuditBlockFormat,
  AuditScopeFilter,
  LedgerVerifyTarget,
  PaginationDirection,
} from '../../types';
import { PageHeader } from '../../components/ui/PageHeader';
import { SurfacePanel } from '../../components/ui/SurfacePanel';
import { StatusPill, StatusVariant } from '../../components/ui/StatusPill';
import { LoadingState } from '../../components/ui/LoadingState';
import { ErrorState } from '../../components/ui/ErrorState';
import { EmptyState } from '../../components/ui/EmptyState';
import { Button } from '../../components/ui/Button';

type AuditTab = 'events' | 'ledgers' | 'overrides';

function formatTimestamp(iso?: string | null): string {
  if (!iso) return '—';
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) return iso;
  return dt.toLocaleString(undefined, {
    year: 'numeric',
    month: 'short',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  });
}

function ledgerStatusBadge(status: string): { variant: StatusVariant; label: string } {
  switch (status) {
    case 'VERIFIED':
      return { variant: 'success', label: 'Verified' };
    case 'LEGACY_ONLY':
      return { variant: 'info', label: 'Legacy Seed Preserved' };
    case 'EMPTY':
      return { variant: 'neutral', label: 'Empty' };
    case 'ANOMALY_DETECTED':
      return { variant: 'danger', label: 'Anomaly Detected' };
    default:
      return { variant: 'neutral', label: status };
  }
}

function blockFormatBadge(fmt: AuditBlockFormat): { variant: StatusVariant; label: string } {
  switch (fmt) {
    case 'MODERN':
      return { variant: 'success', label: 'Modern SHA-256' };
    case 'LEGACY_SEED':
      return { variant: 'info', label: 'Legacy Seed' };
    case 'ANOMALY':
      return { variant: 'danger', label: 'Tamper / Anomaly' };
  }
}

function snapshotStatusBadge(status: ActorSnapshotStatus): {
  variant: StatusVariant;
  label: string;
} {
  switch (status) {
    case 'IMMUTABLE_SNAPSHOT':
      return { variant: 'success', label: 'Immutable Snapshot' };
    case 'PARTIAL_LEGACY_SNAPSHOT':
      return { variant: 'info', label: 'Partial Legacy Snapshot' };
    case 'NO_HISTORICAL_SNAPSHOT':
      return { variant: 'warning', label: 'No Historical Snapshot' };
  }
}

export const AdminAudit: React.FC = () => {
  const [activeTab, setActiveTab] = useState<AuditTab>('events');

  // Ledgers inventory + PostgreSQL append-only security posture
  const [ledgersData, setLedgersData] = useState<AdminAuditLedgersResponse | null>(null);
  const [ledgersLoading, setLedgersLoading] = useState<boolean>(true);
  const [ledgersError, setLedgersError] = useState<string | null>(null);

  // Explicit on-demand deep cryptographic verification
  const [verifyLoading, setVerifyLoading] = useState<boolean>(false);
  const [verifyError, setVerifyError] = useState<string | null>(null);
  const [verifyResult, setVerifyResult] = useState<AdminAuditVerifyResponse | null>(null);

  // Events tab state & cursor pagination
  const [scopeFilter, setScopeFilter] = useState<AuditScopeFilter>('ALL');
  const [deptFilter, setDeptFilter] = useState<string>('');
  const [eventTypeFilter, setEventTypeFilter] = useState<string>('');
  const [actorSearch, setActorSearch] = useState<string>('');
  const [dateFrom, setDateFrom] = useState<string>('');
  const [dateTo, setDateTo] = useState<string>('');
  const [pageSize, setPageSize] = useState<number>(15);
  const [eventsData, setEventsData] = useState<AdminAuditEventsResponse | null>(null);
  const [eventsLoading, setEventsLoading] = useState<boolean>(true);
  const [eventsError, setEventsError] = useState<string | null>(null);
  const [eventsPageNum, setEventsPageNum] = useState<number>(1);
  const [expandedEventIds, setExpandedEventIds] = useState<Record<string, boolean>>({});

  // Attendance Overrides tab state & cursor pagination
  const [ovDeptFilter, setOvDeptFilter] = useState<string>('');
  const [ovSearch, setOvSearch] = useState<string>('');
  const [ovDateFrom, setOvDateFrom] = useState<string>('');
  const [ovDateTo, setOvDateTo] = useState<string>('');
  const [ovPageSize, setOvPageSize] = useState<number>(15);
  const [overridesData, setOverridesData] = useState<AdminAttendanceOverridesResponse | null>(
    null
  );
  const [overridesLoading, setOverridesLoading] = useState<boolean>(false);
  const [overridesError, setOverridesError] = useState<string | null>(null);
  const [overridesPageNum, setOverridesPageNum] = useState<number>(1);

  const loadLedgers = useCallback(async () => {
    setLedgersLoading(true);
    setLedgersError(null);
    try {
      const data = await adminApi.getAuditLedgers();
      setLedgersData(data);
    } catch (err: unknown) {
      const msg =
        err && typeof err === 'object' && 'message' in err
          ? String((err as { message: unknown }).message)
          : 'Failed to load audit ledger inventory.';
      setLedgersError(msg);
    } finally {
      setLedgersLoading(false);
    }
  }, []);

  const loadEvents = useCallback(
    async (opts?: { cursor?: string; direction?: PaginationDirection; nextPageNum?: number }) => {
      setEventsLoading(true);
      setEventsError(null);
      try {
        const res = await adminApi.listAuditEvents({
          scope: scopeFilter,
          department_id: deptFilter || undefined,
          event_type: eventTypeFilter || undefined,
          actor_search: actorSearch || undefined,
          date_from: dateFrom || undefined,
          date_to: dateTo || undefined,
          limit: pageSize,
          cursor: opts?.cursor,
          direction: opts?.direction,
        });
        setEventsData(res);
        if (typeof opts?.nextPageNum === 'number') {
          setEventsPageNum(opts.nextPageNum);
        } else {
          setEventsPageNum(1);
        }
      } catch (err: unknown) {
        const msg =
          err && typeof err === 'object' && 'message' in err
            ? String((err as { message: unknown }).message)
            : 'Failed to load audit event stream.';
        setEventsError(msg);
      } finally {
        setEventsLoading(false);
      }
    },
    [scopeFilter, deptFilter, eventTypeFilter, actorSearch, dateFrom, dateTo, pageSize]
  );

  const loadOverrides = useCallback(
    async (opts?: { cursor?: string; direction?: PaginationDirection; nextPageNum?: number }) => {
      setOverridesLoading(true);
      setOverridesError(null);
      try {
        const res = await adminApi.listAttendanceOverrides({
          department_id: ovDeptFilter || undefined,
          actor_search: ovSearch || undefined,
          date_from: ovDateFrom || undefined,
          date_to: ovDateTo || undefined,
          limit: ovPageSize,
          cursor: opts?.cursor,
          direction: opts?.direction,
        });
        setOverridesData(res);
        if (typeof opts?.nextPageNum === 'number') {
          setOverridesPageNum(opts.nextPageNum);
        } else {
          setOverridesPageNum(1);
        }
      } catch (err: unknown) {
        const msg =
          err && typeof err === 'object' && 'message' in err
            ? String((err as { message: unknown }).message)
            : 'Failed to load attendance override audit history.';
        setOverridesError(msg);
      } finally {
        setOverridesLoading(false);
      }
    },
    [ovDeptFilter, ovSearch, ovDateFrom, ovDateTo, ovPageSize]
  );

  useEffect(() => {
    void loadLedgers();
    void loadEvents();
    void loadOverrides();
  }, [loadLedgers, loadEvents, loadOverrides]);

  const handleRunDeepVerify = async (
    targetScope: LedgerVerifyTarget = 'ALL',
    departmentId?: string | null
  ) => {
    setVerifyLoading(true);
    setVerifyError(null);
    try {
      const result = await adminApi.verifyAuditLedgers({
        target_scope: targetScope,
        department_id: targetScope === 'DEPARTMENT' ? departmentId || null : null,
      });
      setVerifyResult(result);
      await loadLedgers();
    } catch (err: unknown) {
      const msg =
        err && typeof err === 'object' && 'message' in err
          ? String((err as { message: unknown }).message)
          : 'Cryptographic ledger verification failed.';
      setVerifyError(msg);
    } finally {
      setVerifyLoading(false);
    }
  };

  const handleResetEventFilters = () => {
    setScopeFilter('ALL');
    setDeptFilter('');
    setEventTypeFilter('');
    setActorSearch('');
    setDateFrom('');
    setDateTo('');
    setEventsPageNum(1);
  };

  const handleResetOverrideFilters = () => {
    setOvDeptFilter('');
    setOvSearch('');
    setOvDateFrom('');
    setOvDateTo('');
    setOverridesPageNum(1);
  };

  const departmentOptions = useMemo(() => {
    return ledgersData?.department_ledgers ?? [];
  }, [ledgersData]);

  const appendOnlyCount = useMemo(() => {
    if (!ledgersData) return 0;
    return ledgersData.privilege_posture.filter((p) => p.append_only_verified).length;
  }, [ledgersData]);

  const toggleExpandEvent = (rowId: string) => {
    setExpandedEventIds((prev) => ({ ...prev, [rowId]: !prev[rowId] }));
  };

  const renderLedgerCard = (item: AdminAuditLedgerInventoryItem) => {
    const badge = ledgerStatusBadge(item.recent_status);
    const isInst = item.ledger_scope === 'INSTITUTION';
    return (
      <SurfacePanel
        key={isInst ? 'institution-ledger' : item.department_id || item.department_code}
        className="p-4 flex flex-col justify-between gap-3"
      >
        <div className="flex items-start justify-between gap-3">
          <div className="min-w-0">
            <div className="flex items-center gap-2 flex-wrap">
              {isInst ? (
                <Globe className="w-4 h-4 text-teal shrink-0" />
              ) : (
                <Building2 className="w-4 h-4 text-teal shrink-0" />
              )}
              <span className="text-sm font-semibold text-text-primary truncate">
                {isInst
                  ? 'Institution Audit Ledger'
                  : `${item.department_code} · ${item.department_name}`}
              </span>
            </div>
            <p className="text-xs text-text-muted mt-1">
              {isInst
                ? 'institution_audit_ledger (Mode B unscoped Admin actions)'
                : 'administrative_audit_ledger (Department & Timetable lifecycle)'}
            </p>
          </div>
          <StatusPill variant={badge.variant} label={badge.label} />
        </div>

        <div className="grid grid-cols-3 gap-2 text-center bg-surface-raised border border-glass-border rounded-xl p-2.5">
          <div>
            <span className="block text-[10px] font-mono uppercase text-text-muted">Blocks</span>
            <span className="text-sm font-bold font-mono text-text-primary">
              {item.total_blocks}
            </span>
          </div>
          <div>
            <span className="block text-[10px] font-mono uppercase text-text-muted">
              Legacy Seed
            </span>
            <span className="text-sm font-bold font-mono text-text-secondary">
              {item.legacy_seed_blocks_in_sample}
            </span>
          </div>
          <div>
            <span className="block text-[10px] font-mono uppercase text-text-muted">Modern</span>
            <span className="text-sm font-bold font-mono text-text-primary">
              {item.modern_verified_blocks_in_sample}
            </span>
          </div>
        </div>

        <div className="flex items-center justify-between gap-2 text-xs text-text-muted">
          <div className="min-w-0 truncate font-mono">
            {item.latest_ledger_hash
              ? `#${item.latest_block_index} · ${item.latest_ledger_hash.slice(0, 12)}…`
              : 'No blocks recorded'}
          </div>
          <Button
            size="sm"
            variant="secondary"
            disabled={verifyLoading}
            onClick={() =>
              void handleRunDeepVerify(
                isInst ? 'INSTITUTION' : 'DEPARTMENT',
                isInst ? null : item.department_id
              )
            }
          >
            <ShieldCheck className="w-3.5 h-3.5" />
            Verify
          </Button>
        </div>
      </SurfacePanel>
    );
  };

  return (
    <div className="space-y-6">
      <PageHeader
        eyebrow="Institution Administration · Stage 7 Governance"
        title="Governance & Audit"
        subtitle="Inspect institution-wide and department-scoped SHA-256 hash-chained ledgers, verify metadata integrity, and review attendance override trails."
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <Button
              variant="secondary"
              size="sm"
              onClick={() => {
                void loadLedgers();
                if (activeTab === 'events') void loadEvents();
                if (activeTab === 'overrides') void loadOverrides();
              }}
            >
              <RefreshCw className="w-3.5 h-3.5" />
              Refresh
            </Button>
            <Button
              size="sm"
              disabled={verifyLoading}
              onClick={() => void handleRunDeepVerify('ALL', null)}
            >
              <ShieldCheck className="w-3.5 h-3.5" />
              {verifyLoading ? 'Verifying Chains…' : 'Run Deep Verify'}
            </Button>
          </div>
        }
      />

      {/* Biometric privacy boundary notice */}
      <div className="flex items-start gap-3 px-4 py-3 rounded-2xl bg-sky-50 border border-sky-200 text-sky-900 text-xs sm:text-sm">
        <Lock className="w-4 h-4 text-sky-600 shrink-0 mt-0.5" />
        <div>
          <span className="font-semibold">Biometric Privacy Boundary Active:</span>{' '}
          {eventsData?.biometric_exclusion_note ||
            'Biometric consent audit logs (biometric_consent_audit_logs) are intentionally excluded from Stage 7 governance feeds and APIs.'}
        </div>
      </div>

      {/* Explicit Deep Verify Feedback Banner */}
      {verifyError && (
        <div className="flex items-start gap-2.5 p-4 rounded-2xl bg-rose-50 border border-rose-200 text-rose-800 text-sm">
          <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
          <span>{verifyError}</span>
        </div>
      )}

      {verifyResult && (
        <SurfacePanel
          className={`p-4 border ${
            verifyResult.overall_integrity_ok
              ? 'border-emerald-200 bg-emerald-50/40'
              : 'border-rose-300 bg-rose-50/60'
          }`}
        >
          <div className="flex flex-wrap items-center justify-between gap-3 mb-3">
            <div className="flex items-center gap-2">
              {verifyResult.overall_integrity_ok ? (
                <CheckCircle2 className="w-5 h-5 text-emerald-600" />
              ) : (
                <ShieldAlert className="w-5 h-5 text-rose-600" />
              )}
              <div>
                <h2 className="text-sm font-semibold text-text-primary">
                  {verifyResult.overall_integrity_ok
                    ? 'Full-Chain Cryptographic & Metadata Verification Passed'
                    : 'Cryptographic or Metadata Tampering Detected'}
                </h2>
                <p className="text-xs text-text-muted">
                  Scope: {verifyResult.target_scope} · Checked at{' '}
                  {formatTimestamp(verifyResult.verified_at)}
                </p>
              </div>
            </div>
            <StatusPill
              variant={verifyResult.overall_integrity_ok ? 'success' : 'danger'}
              label={verifyResult.overall_integrity_ok ? 'Chain Healthy' : 'Anomalies Found'}
            />
          </div>

          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-2.5">
            {verifyResult.results.map((res) => {
              const badge = ledgerStatusBadge(res.overall_status);
              return (
                <div
                  key={
                    res.ledger_scope === 'INSTITUTION'
                      ? 'ver-inst'
                      : `ver-${res.department_id || res.department_code}`
                  }
                  className="p-3 rounded-xl bg-surface border border-glass-border space-y-1.5"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-xs font-semibold text-text-primary truncate">
                      {res.ledger_scope === 'INSTITUTION'
                        ? 'Institution Ledger'
                        : `${res.department_code} · ${res.department_name}`}
                    </span>
                    <StatusPill variant={badge.variant} label={badge.label} />
                  </div>
                  <div className="text-[11px] font-mono text-text-secondary flex flex-wrap gap-x-3 gap-y-0.5">
                    <span>Total: {res.total_blocks}</span>
                    <span>Legacy: {res.legacy_seed_blocks}</span>
                    <span>Verified: {res.modern_verified_blocks}</span>
                    <span className={res.anomaly_blocks > 0 ? 'text-rose-600 font-semibold' : ''}>
                      Anomalies: {res.anomaly_blocks}
                    </span>
                  </div>
                  {res.anomalies.length > 0 && (
                    <div className="mt-2 space-y-1">
                      {res.anomalies.slice(0, 3).map((anom, i) => (
                        <div
                          key={`${anom.block_index}-${anom.anomaly_code}-${i}`}
                          className="text-[11px] bg-rose-50 text-rose-800 border border-rose-200 rounded-lg px-2 py-1"
                        >
                          <span className="font-mono font-semibold">
                            Block #{anom.block_index} · {anom.anomaly_code}:
                          </span>{' '}
                          {anom.detail}
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </SurfacePanel>
      )}

      {/* Summary KPI Ribbon */}
      {ledgersData && (
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
          <SurfacePanel className="p-4">
            <div className="flex items-center justify-between text-text-muted text-xs font-mono uppercase">
              <span>Total Audit Blocks</span>
              <History className="w-4 h-4 text-teal" />
            </div>
            <div className="mt-2 text-2xl font-bold font-mono text-text-primary">
              {ledgersData.total_blocks_across_ledgers}
            </div>
            <p className="text-xs text-text-muted mt-1">
              Across {ledgersData.total_ledgers} tenant ledger(s)
            </p>
          </SurfacePanel>

          <SurfacePanel className="p-4">
            <div className="flex items-center justify-between text-text-muted text-xs font-mono uppercase">
              <span>Institution Ledger</span>
              <Globe className="w-4 h-4 text-teal" />
            </div>
            <div className="mt-2 flex items-center justify-between gap-2">
              <span className="text-2xl font-bold font-mono text-text-primary">
                {ledgersData.institution_ledger.total_blocks}
              </span>
              <StatusPill
                variant={ledgerStatusBadge(ledgersData.institution_ledger.recent_status).variant}
                label={ledgerStatusBadge(ledgersData.institution_ledger.recent_status).label}
              />
            </div>
            <p className="text-xs text-text-muted mt-1">Mode B unscoped Admin audit stream</p>
          </SurfacePanel>

          <SurfacePanel className="p-4">
            <div className="flex items-center justify-between text-text-muted text-xs font-mono uppercase">
              <span>Append-Only DB Posture</span>
              <Database className="w-4 h-4 text-teal" />
            </div>
            <div className="mt-2 flex items-center justify-between gap-2">
              <span className="text-2xl font-bold font-mono text-text-primary">
                {appendOnlyCount}/{ledgersData.privilege_posture.length}
              </span>
              <StatusPill
                variant={
                  appendOnlyCount === ledgersData.privilege_posture.length ? 'success' : 'warning'
                }
                label={
                  appendOnlyCount === ledgersData.privilege_posture.length
                    ? 'FORCE RLS Verified'
                    : 'Review ACLs'
                }
              />
            </div>
            <p className="text-xs text-text-muted mt-1">Zero PUBLIC or UPDATE/DELETE grants</p>
          </SurfacePanel>

          <SurfacePanel className="p-4">
            <div className="flex items-center justify-between text-text-muted text-xs font-mono uppercase">
              <span>Attendance Overrides</span>
              <UserCheck className="w-4 h-4 text-teal" />
            </div>
            <div className="mt-2 text-2xl font-bold font-mono text-text-primary">
              {overridesData?.total_count ?? 0}
            </div>
            <p className="text-xs text-text-muted mt-1">
              Verified manual status adjustments
            </p>
          </SurfacePanel>
        </div>
      )}

      {/* Navigation Tabs */}
      <div className="flex flex-wrap gap-2 border-b border-glass-border pb-3">
        {[
          { id: 'events' as const, label: 'Unified Audit Feed', icon: FileSearch },
          { id: 'ledgers' as const, label: 'Ledgers & DB Security', icon: ShieldCheck },
          { id: 'overrides' as const, label: 'Attendance Overrides', icon: Activity },
        ].map((tab) => {
          const Icon = tab.icon;
          const active = activeTab === tab.id;
          return (
            <button
              key={tab.id}
              type="button"
              onClick={() => setActiveTab(tab.id)}
              className={`inline-flex items-center gap-2 px-4 py-2 rounded-xl text-sm font-medium transition-colors ${
                active
                  ? 'bg-teal text-white shadow-sm'
                  : 'bg-surface border border-glass-border text-text-secondary hover:text-text-primary hover:bg-surface-raised'
              }`}
            >
              <Icon className="w-4 h-4" />
              <span>{tab.label}</span>
            </button>
          );
        })}
      </div>

      {/* Tab 1: Unified Audit Event Feed */}
      {activeTab === 'events' && (
        <div className="space-y-4">
          <SurfacePanel className="p-4 space-y-3">
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-2 text-xs font-mono uppercase text-text-muted">
                <Filter className="w-3.5 h-3.5 text-teal" />
                <span>Filter Unified Governance Trail</span>
              </div>
              <button
                type="button"
                onClick={handleResetEventFilters}
                className="text-xs font-medium text-teal hover:underline"
              >
                Reset Filters
              </button>
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-6 gap-3">
              <div>
                <label className="block text-[11px] font-mono text-text-muted mb-1">
                  Ledger Scope
                </label>
                <select
                  aria-label="Ledger Scope"
                  value={scopeFilter}
                  onChange={(e) => {
                    setScopeFilter(e.target.value as AuditScopeFilter);
                    setEventsPageNum(1);
                  }}
                  className="w-full px-3 py-2 rounded-xl bg-surface border border-glass-border text-sm text-text-primary"
                >
                  <option value="ALL">All Scopes</option>
                  <option value="INSTITUTION">Institution Only</option>
                  <option value="DEPARTMENT">Department Only</option>
                </select>
              </div>

              <div>
                <label className="block text-[11px] font-mono text-text-muted mb-1">
                  Department
                </label>
                <select
                  aria-label="Department Filter"
                  value={deptFilter}
                  onChange={(e) => {
                    setDeptFilter(e.target.value);
                    setEventsPageNum(1);
                  }}
                  className="w-full px-3 py-2 rounded-xl bg-surface border border-glass-border text-sm text-text-primary"
                >
                  <option value="">All Departments</option>
                  {departmentOptions.map((d) => (
                    <option key={d.department_id || d.department_code} value={d.department_id || ''}>
                      {d.department_code} · {d.department_name}
                    </option>
                  ))}
                </select>
              </div>

              <div>
                <label className="block text-[11px] font-mono text-text-muted mb-1">
                  Event Type
                </label>
                <input
                  type="text"
                  value={eventTypeFilter}
                  onChange={(e) => {
                    setEventTypeFilter(e.target.value);
                    setEventsPageNum(1);
                  }}
                  placeholder="e.g. USER_CREATED"
                  className="w-full px-3 py-2 rounded-xl bg-surface border border-glass-border text-sm text-text-primary placeholder:text-text-muted"
                />
              </div>

              <div>
                <label className="block text-[11px] font-mono text-text-muted mb-1">
                  Historical Actor
                </label>
                <input
                  type="text"
                  value={actorSearch}
                  onChange={(e) => {
                    setActorSearch(e.target.value);
                    setEventsPageNum(1);
                  }}
                  placeholder="Snapshot name/email/role"
                  className="w-full px-3 py-2 rounded-xl bg-surface border border-glass-border text-sm text-text-primary placeholder:text-text-muted"
                />
              </div>

              <div>
                <label className="block text-[11px] font-mono text-text-muted mb-1">
                  From Date
                </label>
                <input
                  type="date"
                  value={dateFrom}
                  onChange={(e) => {
                    setDateFrom(e.target.value);
                    setEventsPageNum(1);
                  }}
                  className="w-full px-3 py-2 rounded-xl bg-surface border border-glass-border text-sm text-text-primary"
                />
              </div>

              <div>
                <label className="block text-[11px] font-mono text-text-muted mb-1">
                  To Date
                </label>
                <input
                  type="date"
                  value={dateTo}
                  onChange={(e) => {
                    setDateTo(e.target.value);
                    setEventsPageNum(1);
                  }}
                  className="w-full px-3 py-2 rounded-xl bg-surface border border-glass-border text-sm text-text-primary"
                />
              </div>
            </div>
          </SurfacePanel>

          {eventsLoading && <LoadingState label="Loading governance audit events…" />}

          {!eventsLoading && eventsError && (
            <ErrorState message={eventsError} onRetry={() => void loadEvents()} />
          )}

          {!eventsLoading && !eventsError && eventsData && eventsData.events.length === 0 && (
            <EmptyState
              title="No matching audit events"
              description="No immutable ledger records matched the active scope or filter criteria."
            />
          )}

          {!eventsLoading && !eventsError && eventsData && eventsData.events.length > 0 && (
            <>
              <div className="space-y-3">
                {eventsData.events.map((ev: AdminAuditEventItem) => {
                  const fmtBadge = blockFormatBadge(ev.block_format);
                  const snapBadge = snapshotStatusBadge(ev.actor_snapshot_status);
                  const isExpanded = Boolean(expandedEventIds[ev.row_id]);
                  return (
                    <SurfacePanel key={`${ev.ledger_scope}-${ev.row_id}`} className="p-4 space-y-2.5">
                      <div className="flex flex-wrap items-start justify-between gap-2">
                        <div className="flex flex-wrap items-center gap-2">
                          <span
                            className={`inline-flex items-center gap-1 px-2.5 py-0.5 rounded-lg text-xs font-mono font-semibold ${
                              ev.ledger_scope === 'INSTITUTION'
                                ? 'bg-teal-subtle text-teal border border-teal-border'
                                : 'bg-surface-raised text-text-primary border border-glass-border'
                            }`}
                          >
                            {ev.ledger_scope === 'INSTITUTION'
                              ? 'INSTITUTION'
                              : `DEPT · ${ev.department_code || 'UNKNOWN'}`}
                          </span>
                          <span className="text-sm font-semibold text-text-primary font-mono">
                            {ev.event_type}
                          </span>
                          <span className="text-xs font-mono text-text-muted">
                            #{ev.block_index}
                          </span>
                          <StatusPill variant={fmtBadge.variant} label={fmtBadge.label} />
                        </div>

                        <div className="flex items-center gap-2 text-xs text-text-muted font-mono">
                          <span>{formatTimestamp(ev.created_at)}</span>
                          <button
                            type="button"
                            onClick={() => toggleExpandEvent(ev.row_id)}
                            className="inline-flex items-center gap-1 px-2 py-1 rounded-lg bg-surface-raised border border-glass-border hover:bg-canvas text-text-secondary"
                          >
                            <span>{isExpanded ? 'Hide Proof' : 'Inspect Proof'}</span>
                            {isExpanded ? (
                              <ChevronUp className="w-3.5 h-3.5" />
                            ) : (
                              <ChevronDown className="w-3.5 h-3.5" />
                            )}
                          </button>
                        </div>
                      </div>

                      {/* Immutable Historical Actor Snapshot */}
                      <div className="flex flex-wrap items-center justify-between gap-2 text-xs pt-1 border-t border-glass-border/70">
                        <div className="flex flex-wrap items-center gap-2 text-text-secondary">
                          <span className="font-medium text-text-muted">Event-Time Actor:</span>
                          {ev.actor_snapshot_status === 'NO_HISTORICAL_SNAPSHOT' ? (
                            <span className="italic text-amber-700">
                              Historical snapshot absent (mutable user profile not substituted)
                            </span>
                          ) : (
                            <span>
                              <strong className="text-text-primary">
                                {ev.historical_actor_name || 'Name unavailable'}
                              </strong>
                              {ev.historical_actor_email ? ` (${ev.historical_actor_email})` : ''}
                              {ev.historical_actor_role ? ` · Role: ${ev.historical_actor_role}` : ''}
                            </span>
                          )}
                        </div>
                        <StatusPill variant={snapBadge.variant} label={snapBadge.label} />
                      </div>

                      {isExpanded && (
                        <div className="mt-2 p-3 rounded-xl bg-surface-raised border border-glass-border space-y-2 text-xs font-mono">
                          <div className="grid grid-cols-1 lg:grid-cols-3 gap-2">
                            <div className="break-all">
                              <span className="text-text-muted block text-[10px]">
                                PREVIOUS HASH
                              </span>
                              <span className="text-text-secondary">{ev.previous_hash}</span>
                            </div>
                            <div className="break-all">
                              <span className="text-text-muted block text-[10px]">PAYLOAD HASH</span>
                              <span className="text-text-secondary">{ev.payload_hash}</span>
                            </div>
                            <div className="break-all">
                              <span className="text-text-muted block text-[10px]">LEDGER HASH</span>
                              <span className="text-text-primary font-semibold">
                                {ev.ledger_hash}
                              </span>
                            </div>
                          </div>
                          <div>
                            <span className="text-text-muted block text-[10px] mb-1">
                              REPORT METADATA
                            </span>
                            <pre className="p-2 rounded-lg bg-surface border border-glass-border overflow-x-auto text-[11px] text-text-secondary">
                              {JSON.stringify(ev.report_metadata, null, 2)}
                            </pre>
                          </div>
                        </div>
                      )}
                    </SurfacePanel>
                  );
                })}
              </div>

              {/* Bounded Cursor Pagination Controls */}
              <SurfacePanel className="p-3 flex flex-wrap items-center justify-between gap-3">
                <div className="text-xs text-text-muted font-mono">
                  Page {eventsPageNum} · Showing {eventsData.events.length} of{' '}
                  {eventsData.total_count} total event(s)
                </div>

                <div className="flex flex-wrap items-center gap-2">
                  <select
                    aria-label="Events Per Page"
                    value={pageSize}
                    onChange={(e) => {
                      setPageSize(Number(e.target.value));
                      setEventsPageNum(1);
                    }}
                    className="px-2.5 py-1.5 rounded-lg bg-surface border border-glass-border text-xs text-text-primary"
                  >
                    <option value={10}>10 / page</option>
                    <option value={15}>15 / page</option>
                    <option value={25}>25 / page</option>
                    <option value={50}>50 / page</option>
                  </select>

                  <Button
                    size="sm"
                    variant="secondary"
                    disabled={!eventsData.has_prev || !eventsData.prev_cursor}
                    onClick={() => {
                      if (eventsData.prev_cursor) {
                        void loadEvents({
                          cursor: eventsData.prev_cursor,
                          direction: 'prev',
                          nextPageNum: Math.max(1, eventsPageNum - 1),
                        });
                      }
                    }}
                  >
                    <ChevronLeft className="w-3.5 h-3.5" />
                    Previous
                  </Button>

                  <Button
                    size="sm"
                    variant="secondary"
                    disabled={!eventsData.has_more || !eventsData.next_cursor}
                    onClick={() => {
                      if (eventsData.next_cursor) {
                        void loadEvents({
                          cursor: eventsData.next_cursor,
                          direction: 'next',
                          nextPageNum: eventsPageNum + 1,
                        });
                      }
                    }}
                  >
                    Next
                    <ChevronRight className="w-3.5 h-3.5" />
                  </Button>
                </div>
              </SurfacePanel>
            </>
          )}
        </div>
      )}

      {/* Tab 2: Ledgers & PostgreSQL Security Posture */}
      {activeTab === 'ledgers' && (
        <div className="space-y-6">
          {ledgersLoading && <LoadingState label="Inspecting ledgers and database grants…" />}
          {!ledgersLoading && ledgersError && (
            <ErrorState message={ledgersError} onRetry={() => void loadLedgers()} />
          )}

          {!ledgersLoading && !ledgersError && ledgersData && (
            <>
              <div>
                <h2 className="text-sm font-semibold text-text-primary mb-3">
                  Cryptographic Audit Ledgers ({ledgersData.total_ledgers})
                </h2>
                <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
                  {renderLedgerCard(ledgersData.institution_ledger)}
                  {ledgersData.department_ledgers.map((d) => renderLedgerCard(d))}
                </div>
              </div>

              <SurfacePanel className="p-4 space-y-3">
                <div>
                  <h2 className="text-sm font-semibold text-text-primary">
                    Live PostgreSQL Append-Only & Forced-RLS Posture
                  </h2>
                  <p className="text-xs text-text-muted">
                    Inspected dynamically via <code>pg_class</code> and <code>aclexplode()</code>{' '}
                    (confirming <code>grantee = 0</code> PUBLIC revocations,{' '}
                    <code>FORCE ROW LEVEL SECURITY</code>, and zero{' '}
                    <code>UPDATE</code>/<code>DELETE</code>/<code>TRUNCATE</code> grants on{' '}
                    <code>classsphere_app</code>).
                  </p>
                </div>

                <div className="overflow-x-auto">
                  <table className="w-full text-left border-collapse text-xs">
                    <thead>
                      <tr className="border-b border-glass-border text-text-muted font-mono uppercase">
                        <th className="py-2 pr-4">Table</th>
                        <th className="py-2 pr-4">Owner</th>
                        <th className="py-2 pr-4">RLS / Force RLS</th>
                        <th className="py-2 pr-4">PUBLIC Grants</th>
                        <th className="py-2 pr-4">App Role Grants</th>
                        <th className="py-2">Status</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-glass-border">
                      {ledgersData.privilege_posture.map((row) => (
                        <tr key={row.table_name}>
                          <td className="py-2.5 pr-4 font-mono font-semibold text-text-primary">
                            {row.table_name}
                          </td>
                          <td className="py-2.5 pr-4 font-mono text-text-secondary">{row.owner}</td>
                          <td className="py-2.5 pr-4 font-mono">
                            {row.rls_enabled ? 'RLS ON' : 'OFF'} /{' '}
                            {row.rls_forced ? 'FORCED' : 'NOT FORCED'}
                          </td>
                          <td className="py-2.5 pr-4 font-mono">
                            {row.public_grants.length === 0
                              ? 'None (0)'
                              : row.public_grants.join(', ')}
                          </td>
                          <td className="py-2.5 pr-4 font-mono text-text-secondary">
                            {row.app_role_grants.join(', ') || 'None'}
                          </td>
                          <td className="py-2.5">
                            <StatusPill
                              variant={row.append_only_verified ? 'success' : 'danger'}
                              label={row.append_only_verified ? 'Append-Only' : 'Violation'}
                            />
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </SurfacePanel>
            </>
          )}
        </div>
      )}

      {/* Tab 3: Manual Attendance Overrides */}
      {activeTab === 'overrides' && (
        <div className="space-y-4">
          <SurfacePanel className="p-4 space-y-3">
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-2 text-xs font-mono uppercase text-text-muted">
                <Filter className="w-3.5 h-3.5 text-teal" />
                <span>Filter Attendance Verification Overrides</span>
              </div>
              <button
                type="button"
                onClick={handleResetOverrideFilters}
                className="text-xs font-medium text-teal hover:underline"
              >
                Reset Filters
              </button>
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
              <div>
                <label className="block text-[11px] font-mono text-text-muted mb-1">
                  Department
                </label>
                <select
                  aria-label="Override Department Filter"
                  value={ovDeptFilter}
                  onChange={(e) => {
                    setOvDeptFilter(e.target.value);
                    setOverridesPageNum(1);
                  }}
                  className="w-full px-3 py-2 rounded-xl bg-surface border border-glass-border text-sm text-text-primary"
                >
                  <option value="">All Departments</option>
                  {departmentOptions.map((d) => (
                    <option key={d.department_id || d.department_code} value={d.department_id || ''}>
                      {d.department_code} · {d.department_name}
                    </option>
                  ))}
                </select>
              </div>

              <div>
                <label className="block text-[11px] font-mono text-text-muted mb-1">
                  Search Actor / Roll / Reason
                </label>
                <input
                  type="text"
                  value={ovSearch}
                  onChange={(e) => {
                    setOvSearch(e.target.value);
                    setOverridesPageNum(1);
                  }}
                  placeholder="Actor, roll number, or reason…"
                  className="w-full px-3 py-2 rounded-xl bg-surface border border-glass-border text-sm text-text-primary placeholder:text-text-muted"
                />
              </div>

              <div>
                <label className="block text-[11px] font-mono text-text-muted mb-1">
                  From Date
                </label>
                <input
                  type="date"
                  value={ovDateFrom}
                  onChange={(e) => {
                    setOvDateFrom(e.target.value);
                    setOverridesPageNum(1);
                  }}
                  className="w-full px-3 py-2 rounded-xl bg-surface border border-glass-border text-sm text-text-primary"
                />
              </div>

              <div>
                <label className="block text-[11px] font-mono text-text-muted mb-1">
                  To Date
                </label>
                <input
                  type="date"
                  value={ovDateTo}
                  onChange={(e) => {
                    setOvDateTo(e.target.value);
                    setOverridesPageNum(1);
                  }}
                  className="w-full px-3 py-2 rounded-xl bg-surface border border-glass-border text-sm text-text-primary"
                />
              </div>
            </div>
          </SurfacePanel>

          {overridesLoading && <LoadingState label="Loading attendance override audits…" />}
          {!overridesLoading && overridesError && (
            <ErrorState message={overridesError} onRetry={() => void loadOverrides()} />
          )}

          {!overridesLoading &&
            !overridesError &&
            overridesData &&
            overridesData.overrides.length === 0 && (
              <EmptyState
                title="No attendance overrides found"
                description="No manual attendance verification overrides match the current filters."
              />
            )}

          {!overridesLoading &&
            !overridesError &&
            overridesData &&
            overridesData.overrides.length > 0 && (
              <>
                <div className="space-y-3">
                  {overridesData.overrides.map((ov: AdminAttendanceOverrideItem) => (
                    <SurfacePanel key={ov.id} className="p-4 space-y-2">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="px-2.5 py-0.5 rounded-lg text-xs font-mono font-semibold bg-surface-raised border border-glass-border text-text-primary">
                            {ov.department_code}
                          </span>
                          <span className="text-sm font-semibold text-text-primary">
                            {ov.student_name}
                          </span>
                          <span className="text-xs font-mono text-text-muted">
                            ({ov.roll_number})
                          </span>
                          <StatusPill variant="warning" label={`${ov.old_status} → ${ov.new_status}`} />
                        </div>
                        <span className="text-xs font-mono text-text-muted">
                          {formatTimestamp(ov.created_at)}
                        </span>
                      </div>

                      <p className="text-sm text-text-secondary">{ov.reason}</p>
                      <p className="text-xs text-text-muted">
                        Adjusted by: <strong className="text-text-primary">{ov.actor_name || 'Unknown'}</strong>
                        {ov.actor_email ? ` (${ov.actor_email})` : ''}
                      </p>
                    </SurfacePanel>
                  ))}
                </div>

                <SurfacePanel className="p-3 flex flex-wrap items-center justify-between gap-3">
                  <div className="text-xs text-text-muted font-mono">
                    Page {overridesPageNum} · Showing {overridesData.overrides.length} of{' '}
                    {overridesData.total_count} override(s)
                  </div>
                  <div className="flex items-center gap-2">
                    <select
                      aria-label="Overrides Per Page"
                      value={ovPageSize}
                      onChange={(e) => {
                        setOvPageSize(Number(e.target.value));
                        setOverridesPageNum(1);
                      }}
                      className="px-2.5 py-1.5 rounded-lg bg-surface border border-glass-border text-xs text-text-primary"
                    >
                      <option value={10}>10 / page</option>
                      <option value={15}>15 / page</option>
                      <option value={25}>25 / page</option>
                    </select>
                    <Button
                      size="sm"
                      variant="secondary"
                      disabled={!overridesData.has_prev || !overridesData.prev_cursor}
                      onClick={() => {
                        if (overridesData.prev_cursor) {
                          void loadOverrides({
                            cursor: overridesData.prev_cursor,
                            direction: 'prev',
                            nextPageNum: Math.max(1, overridesPageNum - 1),
                          });
                        }
                      }}
                    >
                      <ChevronLeft className="w-3.5 h-3.5" />
                      Previous
                    </Button>
                    <Button
                      size="sm"
                      variant="secondary"
                      disabled={!overridesData.has_more || !overridesData.next_cursor}
                      onClick={() => {
                        if (overridesData.next_cursor) {
                          void loadOverrides({
                            cursor: overridesData.next_cursor,
                            direction: 'next',
                            nextPageNum: overridesPageNum + 1,
                          });
                        }
                      }}
                    >
                      Next
                      <ChevronRight className="w-3.5 h-3.5" />
                    </Button>
                  </div>
                </SurfacePanel>
              </>
            )}
        </div>
      )}
    </div>
  );
};
