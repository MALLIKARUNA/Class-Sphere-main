import React from 'react';
import { FacultyOverviewData, ScheduleItem } from '../../services/api';

export type RecentSessionItem = FacultyOverviewData['attendance_trend'][number];

interface FacultySessionSelectorProps {
  id: string;
  sessionId: string;
  todayClasses: ScheduleItem[];
  recentSessions: RecentSessionItem[];
  onChange: (nextSessionId: string) => void;
}

/**
 * Shared Faculty class session picker combining today's classes with recent
 * faculty-owned sessions when today's timetable has no sessions or multiple options.
 */
export const FacultySessionSelector: React.FC<FacultySessionSelectorProps> = ({
  id,
  sessionId,
  todayClasses,
  recentSessions,
  onChange,
}) => {
  if (todayClasses.length === 0 && recentSessions.length === 0) {
    return null;
  }

  return (
    <div className="flex flex-col sm:flex-row sm:items-center gap-2">
      <label className="text-xs text-text-secondary shrink-0" htmlFor={id}>
        {todayClasses.length > 0 ? 'Session' : 'Recent Sessions'}
      </label>
      <select
        id={id}
        value={sessionId}
        onChange={(e) => onChange(e.target.value)}
        className="w-full h-10 bg-surface-deep text-text-primary text-xs rounded-xl border border-input-border px-3 focus-ring"
      >
        <option value="">
          {todayClasses.length > 0
            ? 'Select a lecture session...'
            : 'Select a recent lecture session...'}
        </option>
        {todayClasses.length > 0 && (
          <optgroup label="Today's Lectures">
            {todayClasses.map((c) => (
              <option key={c.id} value={c.session_id ?? c.id}>
                {c.scheduled_time} · {c.subject_code} · {c.section_name ?? '—'} · {c.status}
              </option>
            ))}
          </optgroup>
        )}
        {recentSessions.length > 0 && (
          <optgroup label="Recent Sessions">
            {recentSessions.map((t) => (
              <option key={t.session_id} value={t.session_id}>
                {t.session_date} · {t.subject_code} · {t.section_name ?? '—'} · {t.present + t.late}/
                {t.total_enrolled} recorded
              </option>
            ))}
          </optgroup>
        )}
      </select>
    </div>
  );
};
