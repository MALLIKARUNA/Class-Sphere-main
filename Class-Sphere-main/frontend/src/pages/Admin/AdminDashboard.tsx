import React from 'react';
import { Link } from 'react-router-dom';
import {
  ArrowRight,
  BookOpen,
  Building2,
  Globe,
  Layers,
  ShieldCheck,
  UserCheck,
  Users,
} from 'lucide-react';
import { useAuth } from '../../context/AuthContext';
import { useApiQuery } from '../../hooks/useApiQuery';
import { adminApi } from '../../services/api';
import { PageHeader } from '../../components/ui/PageHeader';
import { SurfacePanel } from '../../components/ui/SurfacePanel';
import { StatusPill } from '../../components/ui/StatusPill';
import { LoadingState } from '../../components/ui/LoadingState';
import { ErrorState } from '../../components/ui/ErrorState';

const ADMIN_SECTION_CARDS = [
  {
    to: '/admin/departments',
    title: 'Departments',
    eyebrow: 'Organizational Scope',
    description: 'Configure academic departments and institutional organizational structure.',
    icon: Layers,
  },
  {
    to: '/admin/users',
    title: 'Users & Roles',
    eyebrow: 'Identity Governance',
    description: 'Manage ADMIN, HOD, faculty, and student accounts with RBAC assignment.',
    icon: Users,
  },
  {
    to: '/admin/academics',
    title: 'Academics',
    eyebrow: 'Academic Catalog',
    description: 'Oversee batches, sections, classrooms, and subjects across departments.',
    icon: BookOpen,
  },
  {
    to: '/admin/audit',
    title: 'Governance & Audit',
    eyebrow: 'Compliance Ledger',
    description: 'Inspect institutional compliance records and tamper-evident audit chains.',
    icon: ShieldCheck,
  },
] as const;

export const AdminDashboard: React.FC = () => {
  const { user } = useAuth();
  const {
    data: institution,
    loading,
    error,
    refetch,
  } = useApiQuery(() => adminApi.getInstitution(), []);

  return (
    <div className="space-y-8 animate-in fade-in duration-200">
      <PageHeader
        eyebrow="Institution Administration"
        title="Admin Dashboard"
        description="Institution-level console foundation, authenticated tenant profile, and protected administrative navigation."
        badge={<StatusPill variant="info" label="Institution Scope" />}
      />

      {loading && <LoadingState label="Loading institution profile..." />}

      {!loading && error && (
        <ErrorState
          title="Unable to Load Institution Profile"
          message={error}
          onRetry={refetch}
        />
      )}

      {!loading && !error && institution && (
        <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
          <SurfacePanel variant="deep" className="lg:col-span-2 p-6 space-y-5">
            <div className="flex flex-col sm:flex-row sm:items-start sm:justify-between gap-3 pb-4 border-b border-glass-border">
              <div className="flex items-start gap-3">
                <div className="w-10 h-10 rounded-xl bg-teal/10 border border-teal/20 text-teal flex items-center justify-center shrink-0">
                  <Building2 className="w-5 h-5" />
                </div>
                <div>
                  <span className="text-[11px] font-mono uppercase tracking-wider text-teal block">
                    Tenant Profile
                  </span>
                  <h2 className="text-lg font-semibold text-text-primary">
                    {institution.name}
                  </h2>
                </div>
              </div>
              <StatusPill
                variant={institution.is_active ? 'present' : 'danger'}
                label={institution.is_active ? 'Active Institution' : 'Inactive'}
              />
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
              <div className="p-3.5 rounded-xl bg-surface-raised border border-glass-border">
                <span className="text-[11px] font-mono uppercase text-text-muted block">
                  Institution Code
                </span>
                <span className="text-sm font-semibold font-mono text-text-primary mt-1 block">
                  {institution.code}
                </span>
              </div>
              <div className="p-3.5 rounded-xl bg-surface-raised border border-glass-border">
                <span className="text-[11px] font-mono uppercase text-text-muted flex items-center gap-1">
                  <Globe className="w-3 h-3 text-teal" />
                  <span>Primary Domain</span>
                </span>
                <span className="text-sm font-semibold font-mono text-text-primary mt-1 block truncate">
                  {institution.domain || 'Not configured'}
                </span>
              </div>
              <div className="p-3.5 rounded-xl bg-surface-raised border border-glass-border">
                <span className="text-[11px] font-mono uppercase text-text-muted block">
                  Timezone
                </span>
                <span className="text-sm font-semibold font-mono text-text-primary mt-1 block">
                  {institution.timezone}
                </span>
              </div>
            </div>
          </SurfacePanel>

          <SurfacePanel variant="deep" className="p-6 space-y-4">
            <div className="flex items-center gap-3 pb-4 border-b border-glass-border">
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

            <div className="space-y-2.5 text-xs">
              <div className="flex items-center justify-between gap-2">
                <span className="text-text-muted">Role</span>
                <span className="font-mono font-semibold text-rose-700">{user?.role}</span>
              </div>
              <div className="flex items-center justify-between gap-2">
                <span className="text-text-muted">Email</span>
                <span className="font-mono text-text-primary truncate max-w-[190px]">
                  {user?.email}
                </span>
              </div>
              <div className="flex items-center justify-between gap-2">
                <span className="text-text-muted">Department Scope</span>
                <span className="font-mono text-text-secondary">
                  {user?.department || 'Institution-Wide'}
                </span>
              </div>
            </div>
          </SurfacePanel>
        </div>
      )}

      <div className="space-y-4">
        <div className="flex items-center justify-between">
          <div>
            <h2 className="text-base font-semibold text-text-primary">
              Administrative Modules
            </h2>
            <p className="text-xs text-text-secondary">
              Protected <code className="font-mono text-text-primary">/admin/*</code> sections accessible exclusively to active{' '}
              <code className="font-mono text-text-primary">ADMIN</code> sessions.
            </p>
          </div>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
          {ADMIN_SECTION_CARDS.map((card) => {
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
                  <div className="space-y-3">
                    <div className="flex items-center justify-between">
                      <div className="w-9 h-9 rounded-lg bg-teal/10 border border-teal/20 text-teal flex items-center justify-center">
                        <Icon className="w-4 h-4" />
                      </div>
                      <span className="text-[10px] font-mono uppercase text-text-muted">
                        {card.eyebrow}
                      </span>
                    </div>
                    <div>
                      <h3 className="text-sm font-semibold text-text-primary group-hover:text-teal transition-colors">
                        {card.title}
                      </h3>
                      <p className="text-xs text-text-secondary mt-1 leading-relaxed">
                        {card.description}
                      </p>
                    </div>
                  </div>
                  <div className="flex items-center gap-1.5 text-xs font-medium text-teal pt-2 border-t border-glass-border">
                    <span>Open Route</span>
                    <ArrowRight className="w-3.5 h-3.5 group-hover:translate-x-0.5 transition-transform" />
                  </div>
                </SurfacePanel>
              </Link>
            );
          })}
        </div>
      </div>
    </div>
  );
};
