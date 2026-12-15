import React from 'react';
import { Briefcase, RefreshCw, X } from 'lucide-react';
import { FacultyProfileDetailResponse } from '../../services/api';

interface FacultyProfileModalProps {
  open: boolean;
  loading: boolean;
  profile: FacultyProfileDetailResponse | null;
  fallbackName?: string | null;
  fallbackEmail?: string | null;
  onClose: () => void;
}

export const FacultyProfileModal: React.FC<FacultyProfileModalProps> = ({
  open,
  loading,
  profile,
  fallbackName,
  fallbackEmail,
  onClose,
}) => {
  if (!open) return null;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/60 backdrop-blur-sm animate-in fade-in duration-150"
      role="dialog"
      aria-modal="true"
      aria-labelledby="faculty-profile-dialog-title"
    >
      <div className="w-full max-w-lg max-h-[90vh] overflow-y-auto rounded-2xl bg-surface-deep border border-glass-border shadow-2xl p-6 space-y-5 animate-in zoom-in-95 duration-150">
        <div className="flex items-center justify-between pb-3 border-b border-glass-border">
          <div className="flex items-center gap-2.5">
            <div className="w-9 h-9 rounded-xl bg-teal/15 text-teal flex items-center justify-center border border-teal/30">
              <Briefcase className="w-5 h-5" />
            </div>
            <div>
              <h3 id="faculty-profile-dialog-title" className="text-sm font-bold text-text-primary">
                Faculty Profile
              </h3>
              <p className="text-[11px] text-text-muted">Verified institutional faculty record</p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="p-1 rounded-lg text-text-muted hover:text-text-primary hover:bg-surface-raised transition-colors focus-ring cursor-pointer"
            aria-label="Close faculty profile dialog"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        {loading ? (
          <div className="py-8 text-center text-teal animate-spin flex justify-center">
            <RefreshCw className="w-6 h-6" />
          </div>
        ) : profile ? (
          <div className="space-y-4">
            <div className="p-4 rounded-xl bg-surface-raised border border-glass-border space-y-2">
              <p className="text-base font-bold text-text-primary">{profile.full_name}</p>
              <p className="text-xs text-text-secondary font-mono">{profile.email}</p>
              <div className="flex flex-wrap items-center gap-2 pt-1">
                <span className="px-2 py-0.5 rounded text-[10px] font-mono uppercase bg-teal/10 text-teal border border-teal/25">
                  {profile.designation}
                </span>
                <span className="px-2 py-0.5 rounded text-[10px] font-mono text-text-muted bg-surface-deep border border-glass-border">
                  ID: {profile.employee_code}
                </span>
                <span
                  className={`px-2 py-0.5 rounded text-[10px] font-mono uppercase border ${
                    profile.is_active
                      ? 'bg-emerald-500/10 text-emerald-700 border-emerald-500/25'
                      : 'bg-rose-500/10 text-rose-700 border-rose-500/25'
                  }`}
                >
                  {profile.is_active ? 'Active' : 'Inactive'}
                </span>
              </div>
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs">
              <div className="p-3 rounded-xl bg-surface-raised border border-glass-border">
                <span className="text-[10px] text-text-muted uppercase font-mono block">Department</span>
                <span className="font-semibold text-text-primary">
                  {profile.department_name} ({profile.department_code})
                </span>
              </div>
              <div className="p-3 rounded-xl bg-surface-raised border border-glass-border">
                <span className="text-[10px] text-text-muted uppercase font-mono block">Max Weekly Load</span>
                <span className="font-semibold text-text-primary font-mono">{profile.max_weekly_hours} hrs</span>
              </div>
            </div>

            <div className="space-y-2">
              <span className="text-[10px] text-text-muted uppercase font-mono block">
                Allocated Subjects ({profile.allocated_subjects.length})
              </span>
              {profile.allocated_subjects.length === 0 ? (
                <div className="p-3 rounded-xl bg-surface-raised border border-glass-border text-xs text-text-muted">
                  No active subject allocations recorded.
                </div>
              ) : (
                <div className="space-y-2 max-h-48 overflow-y-auto pr-1">
                  {profile.allocated_subjects.map((sub) => (
                    <div
                      key={`${sub.subject_id}-${sub.section_id}-${sub.academic_term}`}
                      className="p-3 rounded-xl bg-surface-raised border border-glass-border flex items-center justify-between gap-2 text-xs"
                    >
                      <div className="min-w-0">
                        <span className="font-semibold text-text-primary block truncate">
                          {sub.subject_code} · {sub.subject_name}
                        </span>
                        <span className="text-[11px] text-text-muted">
                          Section {sub.section_name} · {sub.academic_term}
                        </span>
                      </div>
                      <span className="text-[10px] font-mono px-2 py-0.5 rounded bg-surface-deep border border-glass-border text-teal shrink-0">
                        {sub.credits} cr
                      </span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        ) : (
          <div className="p-4 rounded-xl bg-surface-raised border border-glass-border text-center text-xs text-text-muted">
            {fallbackName} · {fallbackEmail}
          </div>
        )}
      </div>
    </div>
  );
};
