import React from 'react';
import { Link, useLocation } from 'react-router-dom';
import { ArrowLeft, CheckCircle2, Shield } from 'lucide-react';
import { useAuth } from '../../context/AuthContext';
import { PageHeader } from '../../components/ui/PageHeader';
import { SurfacePanel } from '../../components/ui/SurfacePanel';
import { StatusPill } from '../../components/ui/StatusPill';

interface AdminSectionShellProps {
  title: string;
  eyebrow: string;
  description: string;
  plannedStage: string;
  plannedScope: string[];
}

export const AdminSectionShell: React.FC<AdminSectionShellProps> = ({
  title,
  eyebrow,
  description,
  plannedStage,
  plannedScope,
}) => {
  const { user } = useAuth();
  const location = useLocation();

  return (
    <div className="space-y-8 animate-in fade-in duration-200">
      <PageHeader
        eyebrow={eyebrow}
        title={title}
        description={description}
        badge={<StatusPill variant="info" label={plannedStage} />}
        actions={
          <Link
            to="/admin/dashboard"
            className="inline-flex items-center gap-2 px-3.5 py-2 rounded-xl bg-surface-deep border border-glass-border text-xs font-medium text-text-primary hover:border-teal/40 hover:text-teal transition-colors focus-ring"
          >
            <ArrowLeft className="w-3.5 h-3.5" />
            <span>Back to Dashboard</span>
          </Link>
        }
      />

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        <SurfacePanel variant="deep" className="lg:col-span-2 p-6 space-y-4">
          <div className="flex items-center gap-3 pb-3 border-b border-glass-border">
            <div className="w-9 h-9 rounded-xl bg-teal/10 border border-teal/20 text-teal flex items-center justify-center">
              <Shield className="w-4 h-4" />
            </div>
            <div>
              <h2 className="text-sm font-semibold text-text-primary">
                Protected Route Foundation Active
              </h2>
              <p className="text-xs font-mono text-text-muted">
                Route: {location.pathname}
              </p>
            </div>
          </div>

          <p className="text-xs text-text-secondary leading-relaxed">
            Access to this module is restricted to authenticated <span className="font-mono text-text-primary">ADMIN</span> sessions within the current institutional tenant boundary. Detailed CRUD controls and API workflows will be enabled in {plannedStage}.
          </p>

          <ul className="space-y-2 pt-1">
            {plannedScope.map((item) => (
              <li
                key={item}
                className="flex items-start gap-2.5 text-xs text-text-secondary"
              >
                <CheckCircle2 className="w-4 h-4 text-teal shrink-0 mt-0.5" />
                <span>{item}</span>
              </li>
            ))}
          </ul>
        </SurfacePanel>

        <SurfacePanel variant="deep" className="p-6 space-y-3">
          <span className="text-[11px] font-mono uppercase tracking-wider text-text-muted block">
            Active Admin Session
          </span>
          <div className="p-3.5 rounded-xl bg-surface-raised border border-glass-border space-y-1">
            <p className="text-xs font-semibold text-text-primary">
              {user?.full_name || 'System Administrator'}
            </p>
            <p className="text-[11px] font-mono text-text-secondary truncate">
              {user?.email}
            </p>
            <p className="text-[10px] font-mono text-teal pt-1">
              Role: {user?.role}
            </p>
          </div>
        </SurfacePanel>
      </div>
    </div>
  );
};
