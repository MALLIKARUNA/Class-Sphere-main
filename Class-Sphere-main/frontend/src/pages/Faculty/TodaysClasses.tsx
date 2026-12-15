import React, { useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Calendar, Camera, Clock, MapPin, Play, Users, Activity } from 'lucide-react';
import { PageHeader } from '../../components/ui/PageHeader';
import { SurfacePanel } from '../../components/ui/SurfacePanel';
import { StatusPill } from '../../components/ui/StatusPill';
import { Button } from '../../components/ui/Button';
import { LoadingState } from '../../components/ui/LoadingState';
import { ErrorState } from '../../components/ui/ErrorState';
import { EmptyState } from '../../components/ui/EmptyState';
import { attendanceApi, facultyApi } from '../../services/api';
import { useApiQuery } from '../../hooks/useApiQuery';
import { TimetableDayOfWeek, TimetableSlotItem } from '../../types';

const DAYS: TimetableDayOfWeek[] = [
  'MONDAY',
  'TUESDAY',
  'WEDNESDAY',
  'THURSDAY',
  'FRIDAY',
  'SATURDAY',
];

export const TodaysClasses: React.FC = () => {
  const navigate = useNavigate();
  const [activeTab, setActiveTab] = useState<'today' | 'weekly' | 'roster'>('today');
  const { data, loading, error, refetch } = useApiQuery(() => facultyApi.getTodayClasses(), []);
  const {
    data: weekly,
    loading: weeklyLoading,
    error: weeklyError,
    refetch: refetchWeekly,
  } = useApiQuery(() => facultyApi.getWeeklyTimetable(), []);
  const {
    data: rosterData,
    loading: rosterLoading,
    error: rosterError,
    refetch: refetchRoster,
  } = useApiQuery(() => facultyApi.getRoster(), [], { enabled: activeTab === 'roster' });
  const classes = data?.classes ?? [];
  const startableSlots = data?.startable_slots ?? [];
  const [startingKey, setStartingKey] = useState<string | null>(null);
  const [startError, setStartError] = useState<string | null>(null);

  const handleStartSession = async (key: string, payload: { class_session_id?: string; timetable_slot_id?: string }) => {
    setStartingKey(key);
    setStartError(null);
    try {
      const opened = await attendanceApi.startSession(payload);
      await refetch();
      navigate(`/faculty/attendance?sessionId=${opened.class_session_id}`);
    } catch (err: any) {
      setStartError(err?.response?.data?.error?.message ?? 'Could not start attendance session.');
    } finally {
      setStartingKey(null);
    }
  };

  const weeklyByDay = useMemo(() => {
    const grouped: Record<TimetableDayOfWeek, TimetableSlotItem[]> = {
      MONDAY: [],
      TUESDAY: [],
      WEDNESDAY: [],
      THURSDAY: [],
      FRIDAY: [],
      SATURDAY: [],
    };
    for (const s of weekly?.slots ?? []) {
      const d = s.day_of_week.toUpperCase() as TimetableDayOfWeek;
      if (grouped[d]) grouped[d].push(s);
    }
    return grouped;
  }, [weekly?.slots]);

  return (
    <div className="space-y-8 animate-in fade-in duration-200">
      <PageHeader
        eyebrow="Faculty Console · Timetable"
        title="Teaching Schedule"
        description={`Lectures assigned to you today and across the active published weekly timetable${data ? ` · ${data.faculty.full_name}` : ''}.`}
        actions={
          <div className="flex items-center gap-2">
            <StatusPill variant="present" label="LIVE TENANT DATA" pulse />
            <Button variant="secondary" size="sm" onClick={() => navigate('/faculty/daily-overview')}>
              Daily overview →
            </Button>
          </div>
        }
      />

      <div className="flex flex-wrap sm:flex-nowrap items-center gap-2 p-1 rounded-xl bg-surface-deep border border-glass-border w-full sm:w-fit max-w-full">
        <button
          type="button"
          onClick={() => setActiveTab('today')}
          className={`flex items-center gap-2 px-4 py-2 rounded-lg text-xs font-medium transition-colors focus-ring min-h-[36px] ${
            activeTab === 'today'
              ? 'bg-teal text-white font-semibold shadow-sm'
              : 'text-text-secondary hover:text-text-primary'
          }`}
        >
          <Clock className="w-4 h-4" />
          <span>Today's Classes ({classes.length})</span>
        </button>
        <button
          type="button"
          onClick={() => setActiveTab('weekly')}
          className={`flex items-center gap-2 px-4 py-2 rounded-lg text-xs font-medium transition-colors focus-ring min-h-[36px] ${
            activeTab === 'weekly'
              ? 'bg-teal text-white font-semibold shadow-sm'
              : 'text-text-secondary hover:text-text-primary'
          }`}
        >
          <Calendar className="w-4 h-4" />
          <span>Weekly Published Timetable{weekly ? ` (${weekly.slot_count})` : ''}</span>
        </button>
        <button
          type="button"
          onClick={() => setActiveTab('roster')}
          className={`flex items-center gap-2 px-4 py-2 rounded-lg text-xs font-medium transition-colors focus-ring min-h-[36px] ${
            activeTab === 'roster'
              ? 'bg-teal text-white font-semibold shadow-sm'
              : 'text-text-secondary hover:text-text-primary'
          }`}
        >
          <Users className="w-4 h-4" />
          <span>Class Rosters</span>
        </button>
      </div>

      {activeTab === 'roster' && (
        <div className="space-y-5">
          {rosterLoading && !rosterData && <LoadingState label="Loading assigned class rosters..." />}
          {!rosterLoading && rosterError && !rosterData && (
            <ErrorState message={rosterError} onRetry={refetchRoster} />
          )}
          {rosterData && rosterData.classes.length === 0 && (
            <EmptyState
              title="No assigned class rosters"
              description="No published timetable slots or active subject allocations are linked to your faculty profile."
            />
          )}
          {rosterData && rosterData.classes.length > 0 && (
            <div className="space-y-4">
              {rosterData.classes.map((cls) => (
                <SurfacePanel
                  key={`${cls.subject_id}-${cls.section_id}`}
                  variant="deep"
                  className="p-6 space-y-4 border border-glass-border"
                >
                  <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 pb-3 border-b border-glass-border">
                    <div>
                      <h3 className="text-lg font-bold text-text-primary">
                        {cls.subject_name}{' '}
                        <span className="font-mono text-xs text-text-muted font-normal">({cls.subject_code})</span>
                      </h3>
                      <p className="text-xs text-text-secondary">
                        Section {cls.section_name} · Read-only enrolled roster
                      </p>
                    </div>
                    <StatusPill variant="present" label={`${cls.total_enrolled} ACTIVE`} />
                  </div>

                  {cls.students.length === 0 ? (
                    <EmptyState
                      title="No active students"
                      description={`No active enrolled students found in section ${cls.section_name}.`}
                    />
                  ) : (
                    <div className="overflow-x-auto">
                      <table className="w-full text-left text-xs">
                        <thead>
                          <tr className="border-b border-glass-border text-text-muted font-mono uppercase text-[11px]">
                            <th className="py-2.5 px-3 font-semibold">Student</th>
                            <th className="py-2.5 px-3 font-semibold">Roll Number</th>
                            <th className="py-2.5 px-3 font-semibold">Enrollment</th>
                            <th className="py-2.5 px-3 font-semibold text-right">Status</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-glass-border">
                          {cls.students.map((stu) => (
                            <tr key={stu.student_id} className="hover:bg-surface-raised/40 text-text-secondary">
                              <td className="py-2.5 px-3 font-semibold text-text-primary">{stu.full_name}</td>
                              <td className="py-2.5 px-3 font-mono text-text-muted">{stu.roll_number}</td>
                              <td className="py-2.5 px-3 font-mono text-text-muted">{stu.enrollment_number}</td>
                              <td className="py-2.5 px-3 text-right">
                                <span className="inline-flex items-center px-2 py-0.5 rounded text-[10px] font-mono uppercase bg-emerald-500/10 text-emerald-700 border border-emerald-500/25">
                                  {stu.academic_status}
                                </span>
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </SurfacePanel>
              ))}
            </div>
          )}
        </div>
      )}

      {activeTab === 'weekly' && (
        <div className="space-y-5">
          {weeklyLoading && !weekly && <LoadingState label="Loading weekly published timetable..." />}
          {!weeklyLoading && weeklyError && !weekly && (
            <ErrorState message={weeklyError} onRetry={refetchWeekly} />
          )}
          {weekly && (
            <>
              <SurfacePanel variant="deep" className="p-4 border border-glass-border flex flex-col sm:flex-row sm:items-center justify-between gap-2 text-xs">
                <div className="flex flex-wrap items-center gap-2">
                  <StatusPill
                    variant={weekly.published_version ? 'present' : 'neutral'}
                    label={
                      weekly.published_version
                        ? `PUBLISHED · v${weekly.published_version.version_number} (${weekly.published_version.academic_term})`
                        : 'NO PUBLISHED VERSION'
                    }
                  />
                  <span className="text-text-secondary">
                    Read-only department schedule for {weekly.faculty.full_name} ({weekly.faculty.employee_code})
                  </span>
                </div>
                <span className="font-mono text-text-muted">
                  {weekly.slot_count} slot{weekly.slot_count === 1 ? '' : 's'} · {(weekly.total_weekly_minutes / 60).toFixed(1)} hrs/week
                </span>
              </SurfacePanel>

              {weekly.slot_count === 0 ? (
                <EmptyState
                  title="No published timetable slots"
                  description="You currently have no lectures assigned in the active published timetable version."
                />
              ) : (
                <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-4">
                  {DAYS.map((day) => {
                    const daySlots = weeklyByDay[day];
                    return (
                      <SurfacePanel key={day} variant="deep" className="p-4 border border-glass-border space-y-3">
                        <div className="flex items-center justify-between pb-2 border-b border-glass-border">
                          <span className="text-xs font-bold tracking-wide text-text-primary flex items-center gap-1.5">
                            <Calendar className="w-3.5 h-3.5 text-teal" />
                            <span>{day}</span>
                          </span>
                          <span className="text-[10px] font-mono text-text-muted">{daySlots.length} slots</span>
                        </div>

                        {daySlots.length === 0 ? (
                          <p className="text-xs text-text-muted py-4 text-center">No lectures scheduled.</p>
                        ) : (
                          <div className="space-y-2">
                            {daySlots.map((slot) => (
                              <div
                                key={slot.id}
                                className="p-3 rounded-xl bg-surface-raised border border-glass-border space-y-1 text-xs"
                              >
                                <div className="flex items-center justify-between gap-2">
                                  <span className="font-mono text-[11px] font-semibold text-teal">
                                    {slot.start_time}–{slot.end_time}
                                  </span>
                                  <span className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-surface-deep border border-glass-border text-text-secondary">
                                    Sec {slot.section_name}
                                  </span>
                                </div>
                                <div className="font-semibold text-text-primary truncate">
                                  {slot.subject_code} · {slot.subject_name}
                                </div>
                                <div className="text-[11px] text-text-muted flex items-center gap-1">
                                  <MapPin className="w-3 h-3" />
                                  <span>{slot.room_number} · {slot.building}</span>
                                </div>
                              </div>
                            ))}
                          </div>
                        )}
                      </SurfacePanel>
                    );
                  })}
                </div>
              )}
            </>
          )}
        </div>
      )}

      {activeTab === 'today' && loading && <LoadingState label="Loading today's classes..." />}
      {activeTab === 'today' && !loading && error && <ErrorState message={error} onRetry={refetch} />}
      {activeTab === 'today' && !loading && !error && classes.length === 0 && startableSlots.length === 0 && (
        <EmptyState title="No classes today" description="Nothing is timetabled for you today." />
      )}

      {activeTab === 'today' && startError && (
        <div role="alert" className="p-3 rounded-xl bg-rose-500/10 border border-rose-500/25 text-xs text-rose-800">
          {startError}
        </div>
      )}

      {activeTab === 'today' && !loading && !error && (classes.length > 0 || startableSlots.length > 0) && (
        <>
          <div className="p-4 rounded-2xl bg-surface-deep border border-glass-border flex flex-col sm:flex-row sm:items-center justify-between gap-3 text-xs">
            <div className="flex items-center gap-3">
              <div className="w-8 h-8 rounded-xl bg-teal/10 border border-teal/20 text-teal flex items-center justify-center shrink-0">
                <Calendar className="w-4 h-4" />
              </div>
              <div>
                <h4 className="font-bold text-text-primary">
                  {data?.summary.scheduled} session{data?.summary.scheduled === 1 ? '' : 's'} scheduled ·{' '}
                  {data?.summary.completed} completed
                </h4>
                <p className="text-[11px] text-text-muted mt-0.5">
                  {data?.today} · {data?.summary.total_enrolled} students across your sections
                </p>
              </div>
            </div>
            <span className="text-[10px] font-mono uppercase px-2.5 py-1 rounded bg-surface-raised border border-glass-border text-teal shrink-0">
              Attendance rate {(data?.summary.attendance_rate ?? 0).toFixed(1)}%
            </span>
          </div>

          <div className="space-y-4">
            {classes.map((item) => (
              <SurfacePanel
                key={item.id}
                variant="deep"
                className={`p-6 sm:p-7 space-y-4 transition-all ${
                  item.status === 'IN_PROGRESS'
                    ? 'border-2 border-teal/40 bg-surface-deep/90 shadow-glass-card'
                    : 'border border-glass-border hover:border-glass-border/80'
                }`}
              >
                <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 pb-3 border-b border-glass-border">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-mono text-sm font-bold text-teal px-2.5 py-1 rounded bg-teal/10 border border-teal/25">
                      {item.scheduled_time} – {item.scheduled_end}
                    </span>
                    <span className="text-xs font-semibold uppercase tracking-wider text-text-muted">
                      Section {item.section_name ?? '—'}
                    </span>
                    <span className="text-xs text-text-muted">·</span>
                    <span className="text-xs text-text-secondary flex items-center gap-1">
                      <MapPin className="w-3.5 h-3.5 text-teal" />
                      <span>{item.room_number ?? 'Room TBA'}</span>
                    </span>
                  </div>

                  <div className="flex items-center gap-2">
                    {!item.attendance_taken && item.status === 'COMPLETED' && (
                      <span className="text-[10px] font-mono px-2 py-0.5 rounded font-bold bg-amber-500/15 text-amber-800 border border-amber-500/30">
                        ATTENDANCE MISSING
                      </span>
                    )}
                    <StatusPill
                      variant={item.status === 'IN_PROGRESS' ? 'present' : item.status === 'COMPLETED' ? 'neutral' : item.status === 'CANCELLED' ? 'absent' : 'info'}
                      label={item.status.replace('_', ' ')}
                      pulse={item.status === 'IN_PROGRESS'}
                    />
                  </div>
                </div>

                <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-4">
                  <div className="space-y-1.5 max-w-xl">
                    <h3 className="text-xl font-bold tracking-tight text-text-primary">
                      {item.subject_name}{' '}
                      <span className="font-mono text-sm text-text-muted font-normal">({item.subject_code})</span>
                    </h3>
                    <p className="text-xs text-text-secondary flex flex-wrap items-center gap-3">
                      <span className="flex items-center gap-1">
                        <Users className="w-3.5 h-3.5" /> {item.total_enrolled} enrolled
                      </span>
                      <span className="flex items-center gap-1">
                        <Camera className="w-3.5 h-3.5" />
                        {item.attendance_taken
                          ? `${item.present_count} present · ${item.late_count} late · ${item.unverified_count} unverified`
                          : 'attendance not taken'}
                      </span>
                      {item.absent_count > 0 && item.attendance_taken && <span>{item.absent_count} absent</span>}
                    </p>
                  </div>

                  <div className="flex items-center gap-3 bg-surface-raised/60 p-3 rounded-xl border border-glass-border shrink-0 text-xs">
                    <div className="text-center px-2">
                      <span className="text-[10px] font-mono text-text-muted block">Events</span>
                      <span className="font-mono font-bold text-teal flex items-center gap-1 justify-center">
                        <Activity className="w-3 h-3" />
                        {item.activity_event_count}
                      </span>
                    </div>
                    <div className="w-px h-6 bg-glass-border" />
                    <div className="text-center px-2">
                      <span className="text-[10px] font-mono text-text-muted block">Attendance</span>
                      <span className="font-mono font-bold text-text-primary">
                        {item.total_enrolled > 0 ? `${((item.present_count / item.total_enrolled) * 100).toFixed(0)}%` : '—'}
                      </span>
                    </div>
                  </div>
                </div>

                <div className="pt-3 border-t border-glass-border flex flex-wrap items-center justify-between gap-2">
                  <span className="text-xs text-text-muted">
                    {item.attendance_taken ? 'Roster already verified for this session' : 'Roster awaiting attendance capture'}
                  </span>
                  <div className="flex flex-wrap items-center gap-2">
                    <Button
                      variant="ghost"
                      size="sm"
                      onClick={() => navigate(`/faculty/class-log?sessionId=${encodeURIComponent(item.session_id ?? item.id)}`)}
                    >
                      Class log
                    </Button>
                    <Button
                      variant="secondary"
                      size="sm"
                      onClick={() => navigate(`/faculty/activity?sessionId=${encodeURIComponent(item.session_id ?? item.id)}`)}
                    >
                      Activity
                    </Button>
                    {!item.attendance_taken && item.status !== 'COMPLETED' && item.status !== 'CANCELLED' ? (
                      <Button
                        variant="primary"
                        size="sm"
                        isLoading={startingKey === item.id}
                        onClick={() => handleStartSession(item.id, { class_session_id: item.session_id ?? item.id })}
                        leftIcon={<Play className="w-3.5 h-3.5" />}
                      >
                        Start Attendance Session
                      </Button>
                    ) : (
                      <Button
                        variant="primary"
                        size="sm"
                        onClick={() => navigate(`/faculty/attendance?sessionId=${item.session_id ?? item.id}`)}
                        leftIcon={<Camera className="w-3.5 h-3.5" />}
                      >
                        Attendance
                      </Button>
                    )}
                  </div>
                </div>
              </SurfacePanel>
            ))}

            {startableSlots.map((slot) => (
              <SurfacePanel
                key={slot.timetable_slot_id}
                variant="deep"
                className="p-6 sm:p-7 space-y-4 border border-glass-border"
              >
                <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 pb-3 border-b border-glass-border">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-mono text-sm font-bold text-teal px-2.5 py-1 rounded bg-teal/10 border border-teal/25">
                      {slot.scheduled_time} – {slot.scheduled_end}
                    </span>
                    <span className="text-xs font-semibold uppercase tracking-wider text-text-muted">
                      Section {slot.section_name}
                    </span>
                    <span className="text-xs text-text-muted">·</span>
                    <span className="text-xs text-text-secondary flex items-center gap-1">
                      <MapPin className="w-3.5 h-3.5 text-teal" />
                      <span>{slot.room_number}</span>
                    </span>
                  </div>
                  <StatusPill variant="info" label="SCHEDULED TIMETABLE SLOT" />
                </div>

                <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-4">
                  <div className="space-y-1.5 max-w-xl">
                    <h3 className="text-xl font-bold tracking-tight text-text-primary">
                      {slot.subject_name}{' '}
                      <span className="font-mono text-sm text-text-muted font-normal">({slot.subject_code})</span>
                    </h3>
                    <p className="text-xs text-text-secondary flex flex-wrap items-center gap-3">
                      <span className="flex items-center gap-1">
                        <Users className="w-3.5 h-3.5" /> {slot.total_enrolled} enrolled
                      </span>
                      <span>Unstarted timetable slot · initializes UNVERIFIED roster on start</span>
                    </p>
                  </div>

                  <Button
                    variant="primary"
                    size="sm"
                    isLoading={startingKey === slot.timetable_slot_id}
                    onClick={() => handleStartSession(slot.timetable_slot_id, { timetable_slot_id: slot.timetable_slot_id })}
                    leftIcon={<Play className="w-3.5 h-3.5" />}
                  >
                    Start Attendance Session
                  </Button>
                </div>
              </SurfacePanel>
            ))}
          </div>
        </>
      )}
    </div>
  );
};
