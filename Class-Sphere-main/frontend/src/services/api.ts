import axios from 'axios';
import {
  AdminAttendanceOverridesResponse,
  AdminAuditEventsResponse,
  AdminAuditLedgersResponse,
  AdminAuditVerifyRequest,
  AdminAuditVerifyResponse,
  AdminDepartmentCreatePayload,
  AdminDepartmentDetailResponse,
  AdminDepartmentListResponse,
  AdminDepartmentMutationResponse,
  AdminDepartmentUpdatePayload,
  AdminDashboardResponse,
  AdminInstitutionProfile,
  AuditScopeFilter,
  PaginationDirection,
  AdminUserCreatePayload,
  AdminUserDetailResponse,
  AdminUserListResponse,
  AdminUserMutationResponse,
  AdminUserPasswordResetPayload,
  AdminUserRolesUpdatePayload,
  AdminUserUpdatePayload,
  AdminAcademicBatchCreatePayload,
  AdminAcademicBatchListResponse,
  AdminAcademicBatchMutationResponse,
  AdminAcademicBatchUpdatePayload,
  AdminSectionCreatePayload,
  AdminSectionListResponse,
  AdminSectionMutationResponse,
  AdminSectionUpdatePayload,
  AdminSubjectCreatePayload,
  AdminSubjectListResponse,
  AdminSubjectMutationResponse,
  AdminSubjectUpdatePayload,
  AdminUnprovisionedUsersResponse,
  AdminFacultyProfileCreatePayload,
  AdminFacultyProfileListResponse,
  AdminFacultyProfileMutationResponse,
  AdminFacultyProfileUpdatePayload,
  AdminStudentProfileCreatePayload,
  AdminStudentProfileListResponse,
  AdminStudentProfileMutationResponse,
  AdminStudentProfileUpdatePayload,
  AcademicStatus,
  ApplyBiometricIdentificationsResponse,
  AuthResponse,
  BiometricApplyCandidateItem,
  ClassroomFaceDetectionResponse,
  ClassroomFaceIdentificationResponse,
  DisputeReviewPayload,
  DisputeReviewResponse,
  DisputeStatus,
  FaceRegistrationDeleteResponse,
  FaceRegistrationStatusResponse,
  FacultyWeeklyTimetableResponse,
  HodTimetableWorkspaceResponse,
  IdentificationStatusResponse,
  NotificationListResponse,
  PublishTimetableResponse,
  Role,
  StaffDisputeDetailResponse,
  StaffDisputeListResponse,
  StartableTimetableSlot,
  StartAttendanceSessionResponse,
  StudentActivityComparisonResponse,
  TimetableSlotItem,
  TimetableSlotWritePayload,
  TimetableTargetStatus,
  TimetableVersionSummary,
  StudentActivityDetailResponse,
  StudentAttendanceHistoryFilters,
  StudentAttendanceHistoryResponse,
  StudentClassCompanionResponse,
  StudentDashboardResponse,
  StudentDisputeCreateRequest,
  StudentDisputeResponse,
  StudentProfileDetailResponse,
  StudentSOSCreateRequest,
  StudentSOSIncidentResponse,
  StudentSubjectAttendance,
  User,
} from '../types';

export const CLASSSPHERE_KEYS = {
  ACCESS_TOKEN: 'classsphere_access_token',
  REFRESH_TOKEN: 'classsphere_refresh_token',
  USER: 'classsphere_user',
  STORAGE_MODE: 'classsphere_storage_mode',
} as const;

export function getStoredAccessToken(): string | null {
  return localStorage.getItem(CLASSSPHERE_KEYS.ACCESS_TOKEN) || sessionStorage.getItem(CLASSSPHERE_KEYS.ACCESS_TOKEN);
}

export function getStoredRefreshToken(): string | null {
  return localStorage.getItem(CLASSSPHERE_KEYS.REFRESH_TOKEN) || sessionStorage.getItem(CLASSSPHERE_KEYS.REFRESH_TOKEN);
}

function getActiveStorage(): Storage {
  const localMode = localStorage.getItem(CLASSSPHERE_KEYS.STORAGE_MODE);
  if (localMode === 'local' || localStorage.getItem(CLASSSPHERE_KEYS.REFRESH_TOKEN) || localStorage.getItem(CLASSSPHERE_KEYS.ACCESS_TOKEN)) {
    return localStorage;
  }
  return sessionStorage;
}

export function getStoredUser(): User | null {
  const raw = localStorage.getItem(CLASSSPHERE_KEYS.USER) || sessionStorage.getItem(CLASSSPHERE_KEYS.USER);
  if (!raw) return null;
  try {
    return JSON.parse(raw);
  } catch {
    return null;
  }
}

export function storeAuthData(
  accessToken: string,
  refreshToken: string,
  user: User,
  rememberMe: boolean = false
): void {
  const target = rememberMe ? localStorage : sessionStorage;
  const other = rememberMe ? sessionStorage : localStorage;

  other.removeItem(CLASSSPHERE_KEYS.ACCESS_TOKEN);
  other.removeItem(CLASSSPHERE_KEYS.REFRESH_TOKEN);
  other.removeItem(CLASSSPHERE_KEYS.USER);
  other.removeItem(CLASSSPHERE_KEYS.STORAGE_MODE);

  target.setItem(CLASSSPHERE_KEYS.ACCESS_TOKEN, accessToken);
  target.setItem(CLASSSPHERE_KEYS.REFRESH_TOKEN, refreshToken);
  target.setItem(CLASSSPHERE_KEYS.USER, JSON.stringify(user));
  target.setItem(CLASSSPHERE_KEYS.STORAGE_MODE, rememberMe ? 'local' : 'session');
}

export function storeRotatedTokens(
  accessToken: string,
  refreshToken: string,
  user?: User
): void {
  const target = getActiveStorage();
  const isLocal = target === localStorage;
  target.setItem(CLASSSPHERE_KEYS.ACCESS_TOKEN, accessToken);
  target.setItem(CLASSSPHERE_KEYS.REFRESH_TOKEN, refreshToken);
  target.setItem(CLASSSPHERE_KEYS.STORAGE_MODE, isLocal ? 'local' : 'session');
  if (user) {
    target.setItem(CLASSSPHERE_KEYS.USER, JSON.stringify(user));
  }
}

export function updateStoredUser(user: User): void {
  if (localStorage.getItem(CLASSSPHERE_KEYS.ACCESS_TOKEN) || localStorage.getItem(CLASSSPHERE_KEYS.REFRESH_TOKEN)) {
    localStorage.setItem(CLASSSPHERE_KEYS.USER, JSON.stringify(user));
  } else if (sessionStorage.getItem(CLASSSPHERE_KEYS.ACCESS_TOKEN) || sessionStorage.getItem(CLASSSPHERE_KEYS.REFRESH_TOKEN)) {
    sessionStorage.setItem(CLASSSPHERE_KEYS.USER, JSON.stringify(user));
  }
}

export function clearAuthStorage(): void {
  // STRICT SAFEGUARD: only wipes ClassSphere auth keys, never storage.clear()
  localStorage.removeItem(CLASSSPHERE_KEYS.ACCESS_TOKEN);
  localStorage.removeItem(CLASSSPHERE_KEYS.REFRESH_TOKEN);
  localStorage.removeItem(CLASSSPHERE_KEYS.USER);
  localStorage.removeItem(CLASSSPHERE_KEYS.STORAGE_MODE);

  sessionStorage.removeItem(CLASSSPHERE_KEYS.ACCESS_TOKEN);
  sessionStorage.removeItem(CLASSSPHERE_KEYS.REFRESH_TOKEN);
  sessionStorage.removeItem(CLASSSPHERE_KEYS.USER);
  sessionStorage.removeItem(CLASSSPHERE_KEYS.STORAGE_MODE);

  if (typeof window !== 'undefined') {
    window.dispatchEvent(new CustomEvent('classsphere:auth-cleared'));
  }
}

export const api = axios.create({
  baseURL: (import.meta as any).env?.VITE_API_BASE_URL || '/api/v1',
  headers: {
    'Content-Type': 'application/json',
  },
});

let refreshInFlight: Promise<AuthResponse> | null = null;

export async function refreshSessionTokens(): Promise<AuthResponse> {
  if (refreshInFlight) {
    return refreshInFlight;
  }

  const refreshToken = getStoredRefreshToken();
  if (!refreshToken) {
    clearAuthStorage();
    return Promise.reject(new Error('No refresh token available'));
  }

  refreshInFlight = axios
    .post<AuthResponse>(`${api.defaults.baseURL}/auth/refresh`, {
      refresh_token: refreshToken,
    })
    .then((res) => {
      storeRotatedTokens(res.data.access_token, res.data.refresh_token, res.data.user);
      return res.data;
    })
    .catch((err) => {
      clearAuthStorage();
      throw err;
    })
    .finally(() => {
      refreshInFlight = null;
    });

  return refreshInFlight;
}

api.interceptors.request.use((config) => {
  const token = getStoredAccessToken();
  if (token && config.headers) {
    config.headers.Authorization = `Bearer ${token}`;
  }
  return config;
});

api.interceptors.response.use(
  (response) => response,
  async (error) => {
    const originalRequest = error.config;
    const requestUrl: string = originalRequest?.url || '';
    const isAuthAttempt =
      requestUrl.includes('/auth/login') || requestUrl.includes('/auth/refresh');

    if (error.response?.status === 401 && originalRequest && !originalRequest._retry && !isAuthAttempt) {
      originalRequest._retry = true;
      const refreshToken = getStoredRefreshToken();
      if (refreshToken) {
        try {
          const refreshed = await refreshSessionTokens();
          if (originalRequest.headers) {
            originalRequest.headers.Authorization = `Bearer ${refreshed.access_token}`;
          }
          return api(originalRequest);
        } catch (refreshError) {
          clearAuthStorage();
          if (typeof window !== 'undefined' && window.location.pathname !== '/login') {
            window.location.href = '/login';
          }
          return Promise.reject(refreshError);
        }
      } else {
        clearAuthStorage();
      }
    }
    return Promise.reject(error);
  }
);

/* ------------------------------------------------------------------------- */
/* Response types (mirror backend/app/schemas/portal.py)                      */
/* ------------------------------------------------------------------------- */

export type AttendanceStatus = 'PRESENT' | 'LATE' | 'UNVERIFIED' | 'ABSENT';
export type AttendanceRisk = 'ON_TRACK' | 'AT_RISK' | 'CRITICAL' | 'NO_DATA';

export interface ScheduleItem {
  id: string;
  session_id: string;
  subject_code: string;
  subject_name: string;
  section_name: string | null;
  room_number: string | null;
  faculty_name: string | null;
  scheduled_time: string | null;
  scheduled_end: string | null;
  day_of_week: string | null;
  session_date: string;
  status: 'SCHEDULED' | 'IN_PROGRESS' | 'COMPLETED' | 'CANCELLED';
  attendance_taken: boolean;
  is_finalized?: boolean;
  present_count: number;
  late_count: number;
  unverified_count: number;
  absent_count: number;
  total_enrolled: number;
  activity_event_count: number;
  my_attendance_status?: AttendanceStatus | null;
}

export interface AttendanceRecordItem {
  id: string;
  student_id: string;
  student_name: string;
  roll_number: string;
  status: AttendanceStatus;
  confidence_score: number | null;
  verified_by_photo: boolean;
  manual_override: boolean;
  face_registered_ready?: boolean | null;
  marked_at: string;
}

export interface AttendanceSessionData {
  id: string;
  class_session_id: string;
  subject_name: string;
  subject_code: string;
  section_name: string | null;
  room_number: string | null;
  status: 'ACTIVE' | 'CLOSED' | 'FINALIZED';
  started_at: string | null;
  closed_at: string | null;
  detected_faces_count: number | null;
  verified_matches_count: number;
  pending_reviews_count: number;
  present_count: number;
  late_count: number;
  unverified_count: number;
  absent_count: number;
  total_enrolled: number;
  is_finalized: boolean;
  records: AttendanceRecordItem[];
}

export interface FacultyAllocatedSubject {
  subject_id: string;
  subject_code: string;
  subject_name: string;
  credits: number;
  section_id: string;
  section_name: string;
  academic_term: string;
}

export interface FacultyProfileDetailResponse {
  id: string;
  full_name: string;
  email: string;
  employee_code: string;
  designation: string;
  max_weekly_hours: number;
  is_active: boolean;
  department_id: string;
  department_name: string;
  department_code: string;
  allocated_subjects: FacultyAllocatedSubject[];
}

export interface FacultyRosterStudentItem {
  student_id: string;
  full_name: string;
  roll_number: string;
  enrollment_number: string;
  academic_status: string;
}

export interface FacultyAssignedClassRoster {
  subject_id: string;
  subject_code: string;
  subject_name: string;
  section_id: string;
  section_name: string;
  total_enrolled: number;
  students: FacultyRosterStudentItem[];
}

export interface FacultyAssignedRosterResponse {
  faculty_id: string;
  classes: FacultyAssignedClassRoster[];
}

export interface FacultyOverviewData {
  today: string;
  faculty: { id: string; full_name: string; employee_code: string; designation: string };
  kpis: {
    classes_today: number;
    classes_completed: number;
    attendance_rate_today: number;
    pending_reviews: number;
    activity_events_7d: number;
  };
  classes: ScheduleItem[];
  attendance_trend: {
    session_id: string;
    session_date: string;
    subject_code: string;
    subject_name: string;
    section_name: string | null;
    present: number;
    late: number;
    unverified: number;
    absent: number;
    total_enrolled: number;
    attendance_percentage: number;
  }[];
  alerts: IncidentItem[];
}

export interface IncidentItem {
  id: string;
  source: 'ALERT' | 'SOS';
  incident_code?: string | null;
  class_session_id?: string | null;
  room_number: string | null;
  subject_name: string | null;
  incident_type: string;
  severity: string;
  title: string;
  description: string | null;
  status: string;
  reported_by?: string | null;
  notes?: string | null;
  timestamp: string;
}

export interface HodDashboardData {
  department: { id: string; code: string; name: string };
  institution: { name: string; code: string; timezone: string };
  today: string;
  kpis: {
    students: number;
    faculty: number;
    sections: number;
    subjects: number;
    sessions_today: number;
    attendance_records: number;
    today_attendance_percentage: number;
    at_risk_students: number;
  };
  sessions_today: ScheduleItem[];
  subject_attendance: {
    subject_code: string;
    subject_name: string;
    records: number;
    present: number;
    attendance_percentage: number;
  }[];
  faculty: {
    id: string;
    full_name: string;
    employee_code: string;
    designation: string;
    max_weekly_hours: number;
    sessions_conducted: number;
    weekly_slots: number;
  }[];
  at_risk_students: {
    student_id: string;
    roll_number: string;
    full_name: string;
    section_name: string;
    classes_conducted: number;
    classes_attended: number;
    classes_missed: number;
    classes_unverified: number;
    attendance_percentage: number;
    status: AttendanceRisk;
  }[];
  recent_alerts: IncidentItem[];
}

export interface HodStudentItem {
  student_id: string;
  roll_number: string;
  full_name: string;
  section_name: string;
  classes_conducted: number;
  classes_attended: number;
  classes_missed: number;
  classes_unverified: number;
  attendance_percentage: number;
  status: AttendanceRisk;
}

export interface NotificationItem {
  id: string;
  recipient_user_id: string;
  role_target: string | null;
  title: string;
  message: string;
  category: 'ATTENDANCE' | 'INCIDENT' | 'SYSTEM' | 'TIMETABLE';
  is_read: boolean;
  created_at: string;
}

/* ------------------------------------------------------------------------- */
/* Auth                                                                       */
/* ------------------------------------------------------------------------- */

export interface LoginPayload {
  email_or_id: string;
  password: string;
  remember_me?: boolean;
  institution_code?: string;
  institution_id?: string;
  selected_role?: string;
}

export const authApi = {
  login: async (
    email_or_id: string,
    password: string,
    remember_me = false,
    institution_code = 'INST-DEMO',
    selected_role?: string
  ) => {
    const payload: LoginPayload = {
      email_or_id,
      password,
      remember_me,
      institution_code: institution_code?.trim() || 'INST-DEMO',
      selected_role,
    };
    const res = await api.post<AuthResponse>('/auth/login', payload);
    return res.data;
  },
  getMe: async () => {
    const res = await api.get<User>('/auth/me');
    return res.data;
  },
  refreshToken: async (refresh_token: string) => {
    const res = await api.post<AuthResponse>('/auth/refresh', { refresh_token });
    return res.data;
  },
  logout: async () => {
    try {
      await api.post('/auth/logout');
    } catch {
      // Ignore network errors on logout
    } finally {
      clearAuthStorage();
    }
  },
};

/* ------------------------------------------------------------------------- */
/* Student console                                                            */
/* ------------------------------------------------------------------------- */

export const studentApi = {
  getDashboard: async (): Promise<StudentDashboardResponse> => {
    const res = await api.get<StudentDashboardResponse>('/students/dashboard');
    return res.data;
  },
  getClassCompanion: async (): Promise<StudentClassCompanionResponse> => {
    const res = await api.get<StudentClassCompanionResponse>('/students/class-companion');
    return res.data;
  },
  getSubjectWiseAttendance: async (): Promise<StudentSubjectAttendance[]> => {
    const res = await api.get<StudentSubjectAttendance[]>('/students/attendance/subject-wise');
    return res.data;
  },
  getAttendanceHistory: async (
    filters?: StudentAttendanceHistoryFilters
  ): Promise<StudentAttendanceHistoryResponse> => {
    const cleanedParams: Record<string, any> = {};
    if (filters?.subject_id) cleanedParams.subject_id = filters.subject_id;
    if (filters?.start_date) cleanedParams.start_date = filters.start_date;
    if (filters?.end_date) cleanedParams.end_date = filters.end_date;
    if (filters?.status) cleanedParams.status = filters.status;
    if (filters?.page !== undefined && filters?.page !== null) cleanedParams.page = filters.page;
    if (filters?.limit !== undefined && filters?.limit !== null) cleanedParams.limit = filters.limit;

    const res = await api.get<StudentAttendanceHistoryResponse>('/students/attendance/history', {
      params: cleanedParams,
    });
    return res.data;
  },
  getMyActivity: async (): Promise<StudentActivityDetailResponse> => {
    const res = await api.get<StudentActivityDetailResponse>('/students/activity');
    return res.data;
  },
  getActivityComparison: async (): Promise<StudentActivityComparisonResponse> => {
    const res = await api.get<StudentActivityComparisonResponse>('/students/activity/comparison');
    return res.data;
  },
  createSOSIncident: async (data: StudentSOSCreateRequest): Promise<StudentSOSIncidentResponse> => {
    const res = await api.post<StudentSOSIncidentResponse>('/students/sos', data);
    return res.data;
  },
  getActiveSOSIncidents: async (limit = 20): Promise<StudentSOSIncidentResponse[]> => {
    const res = await api.get<StudentSOSIncidentResponse[]>('/students/sos/active', {
      params: { limit },
    });
    return res.data;
  },
  createDispute: async (data: StudentDisputeCreateRequest): Promise<StudentDisputeResponse> => {
    const res = await api.post<StudentDisputeResponse>('/students/attendance/disputes', data);
    return res.data;
  },
  getDisputes: async (limit = 50): Promise<StudentDisputeResponse[]> => {
    const res = await api.get<StudentDisputeResponse[]>('/students/attendance/disputes', {
      params: { limit },
    });
    return res.data;
  },
  getProfile: async (): Promise<StudentProfileDetailResponse> => {
    const res = await api.get<StudentProfileDetailResponse>('/students/profile');
    return res.data;
  },
};

/* ------------------------------------------------------------------------- */
/* Faculty console                                                            */
/* ------------------------------------------------------------------------- */

export const facultyApi = {
  getTodayClasses: async () => {
    const res = await api.get<{
      today: string;
      faculty: { id: string; full_name: string; employee_code: string };
      classes: ScheduleItem[];
      startable_slots?: StartableTimetableSlot[];
      summary: { scheduled: number; completed: number; attendance_rate: number; total_enrolled: number };
    }>('/faculty/today-classes');
    return res.data;
  },
  getWeeklyTimetable: async (): Promise<FacultyWeeklyTimetableResponse> => {
    const res = await api.get<FacultyWeeklyTimetableResponse>('/faculty/timetable');
    return res.data;
  },
  getDashboard: async () => {
    const res = await api.get<FacultyOverviewData>('/faculty/dashboard');
    return res.data;
  },
  getProfile: async (): Promise<FacultyProfileDetailResponse> => {
    const res = await api.get<FacultyProfileDetailResponse>('/faculty/profile');
    return res.data;
  },
  getRoster: async (): Promise<FacultyAssignedRosterResponse> => {
    const res = await api.get<FacultyAssignedRosterResponse>('/faculty/roster');
    return res.data;
  },
  getDailyOverview: async () => {
    const res = await api.get<{ today: string; classes: (ScheduleItem & { activity_breakdown: Record<string, number> })[] }>(
      '/faculty/daily-overview'
    );
    return res.data;
  },
  getAlerts: async () => {
    const res = await api.get<{ faculty_id: string; alerts: IncidentItem[]; incidents: IncidentItem[] }>('/faculty/alerts');
    return res.data;
  },
  getClassLog: async (sessionId: string) => {
    const res = await api.get<{
      session: ScheduleItem;
      attendance_breakdown: Record<string, number>;
      activity_breakdown: Record<string, { total: number; desks: number }>;
      attendance_rate: number;
    }>(`/faculty/class-log/${sessionId}`);
    return res.data;
  },
  getCompleteClassDashboard: async (sessionId: string) => {
    const res = await api.get<{
      attendance: AttendanceSessionData;
      log: any;
      activity: { class_session_id: string; students: any[]; total_events: number; covered_desks: number };
    }>(`/faculty/class-dashboard/${sessionId}`);
    return res.data;
  },
  detectClassroomFaces: async (
    imageBlob: Blob,
    confidenceThreshold: number,
    iouThreshold: number,
    sessionId: string
  ): Promise<ClassroomFaceDetectionResponse> => {
    const formData = new FormData();
    formData.append('image', imageBlob, 'classroom_photo.jpg');
    formData.append('confidence_threshold', String(confidenceThreshold));
    formData.append('iou_threshold', String(iouThreshold));
    formData.append('session_id', sessionId);
    const res = await api.post<ClassroomFaceDetectionResponse>('/faculty/face-detection', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
    });
    return res.data;
  },

  getFaceIdentificationStatus: async (): Promise<IdentificationStatusResponse> => {
    const res = await api.get<IdentificationStatusResponse>('/faculty/face-identification/status');
    return res.data;
  },

  identifyClassroomStudents: async (
    sessionId: string,
    imageBlob: Blob
  ): Promise<ClassroomFaceIdentificationResponse> => {
    const formData = new FormData();
    formData.append('image', imageBlob, 'classroom_photo.jpg');
    const res = await api.post<ClassroomFaceIdentificationResponse>(
      `/faculty/attendance/${sessionId}/identify`,
      formData,
      { headers: { 'Content-Type': 'multipart/form-data' } }
    );
    return res.data;
  },

  getDisputes: async (params?: {
    status?: DisputeStatus;
    session_id?: string;
    limit?: number;
    offset?: number;
  }): Promise<StaffDisputeListResponse> => {
    const res = await api.get<StaffDisputeListResponse>('/faculty/attendance/disputes', { params });
    return res.data;
  },

  getDisputeDetail: async (disputeId: string): Promise<StaffDisputeDetailResponse> => {
    const res = await api.get<StaffDisputeDetailResponse>(`/faculty/attendance/disputes/${disputeId}`);
    return res.data;
  },

  reviewDispute: async (
    disputeId: string,
    payload: DisputeReviewPayload
  ): Promise<DisputeReviewResponse> => {
    const res = await api.post<DisputeReviewResponse>(
      `/faculty/attendance/disputes/${disputeId}/review`,
      payload
    );
    return res.data;
  },
};

export const attendanceApi = {
  startSession: async (payload: { class_session_id?: string; timetable_slot_id?: string }) => {
    const res = await api.post<StartAttendanceSessionResponse>('/faculty/attendance/start', payload);
    return res.data;
  },
  getSession: async (sessionId: string) => {
    const res = await api.get<AttendanceSessionData>(`/faculty/attendance/${sessionId}`);
    return res.data;
  },
  applyIdentifications: async (sessionId: string, detections: BiometricApplyCandidateItem[]) => {
    const res = await api.post<ApplyBiometricIdentificationsResponse>(
      `/faculty/attendance/${sessionId}/apply-identifications`,
      { detections }
    );
    return res.data;
  },
  overrideRecord: async (sessionId: string, recordId: string, status: AttendanceStatus, reason: string) => {
    const res = await api.post(`/faculty/attendance/${sessionId}/override`, {
      record_id: recordId,
      status,
      reason,
    });
    return res.data;
  },
  finalizeSession: async (sessionId: string) => {
    const res = await api.post(`/faculty/attendance/${sessionId}/finalize`);
    return res.data;
  },
  /**
   * Biometric frames stay on campus devices. The API stores verification
   * outcomes only, so the client submits the session for review instead of a
   * raw classroom photo.
   */
  uploadPhoto: async (sessionId: string, _file: File) => {
    const res = await api.get<AttendanceSessionData>(`/faculty/attendance/${sessionId}`);
    return {
      ...res.data,
      message: 'Frames stay on the classroom device. Verification outcomes are already recorded server-side.',
    };
  },
};

export const eventApi = {
  getIndividualSummary: async (classSessionId: string) => {
    const res = await api.get<{
      class_session_id: string;
      students: {
        student_id: string;
        student_name: string;
        roll_number: string;
        desk_marker: string;
        phone_event_count: number;
        talking_event_count: number;
        other_event_count: number;
        total_recorded_events: number;
      }[];
      total_events: number;
      covered_desks: number;
    }>(`/faculty/activity/${classSessionId}`);
    return res.data;
  },
};

/* ------------------------------------------------------------------------- */
/* HOD console                                                                */
/* ------------------------------------------------------------------------- */

export const hodApi = {
  getDashboard: async () => {
    const res = await api.get<HodDashboardData>('/hod/dashboard');
    return res.data;
  },
  getFacultyOverview: async () => {
    const res = await api.get<{
      faculty: {
        id: string;
        full_name: string;
        email: string;
        employee_code: string;
        designation: string;
        max_weekly_hours: number;
        weekly_slots: number;
        sessions_conducted: number;
        subject_codes: string[];
        attendance_percentage: number;
      }[];
      total: number;
    }>('/hod/faculty-overview');
    return res.data;
  },
  getStudentOverview: async () => {
    const res = await api.get<{ students: HodStudentItem[]; total: number }>('/hod/student-overview');
    return res.data;
  },
  getClassOverview: async () => {
    const res = await api.get<{
      classes: {
        id: string;
        section_name: string;
        batch_name: string;
        enrolled: number;
        sessions: number;
        attendance_percentage: number;
      }[];
      total: number;
    }>('/hod/class-overview');
    return res.data;
  },
  getActivityOverview: async () => {
    const res = await api.get<{
      sessions: {
        session_id: string;
        session_date: string;
        subject_code: string | null;
        subject_name: string | null;
        section_name: string | null;
        faculty_name: string | null;
        total_events: number;
        phone_events: number;
        talking_events: number;
        out_of_seat_events: number;
      }[];
      totals: { phone: number; talking: number; out_of_seat: number; total: number };
    }>('/hod/activity-overview');
    return res.data;
  },
  getAuditLogs: async () => {
    const res = await api.get<{
      ledger: {
        block_index: number;
        ledger_hash: string;
        previous_hash: string;
        payload_hash: string;
        endorsed_by: string;
        report_metadata: Record<string, unknown>;
        created_at: string;
      }[];
      attendance_audits: {
        id: string;
        actor_name: string;
        roll_number: string;
        old_status: string;
        new_status: string;
        reason: string;
        created_at: string;
      }[];
      chain_valid: boolean;
    }>('/hod/audit-logs');
    return res.data;
  },
  getAdministrativeReview: async () => {
    const res = await api.get('/hod/admin-review');
    return res.data;
  },
  getTimetable: async () => {
    const res = await api.get<{
      versions: { id: string; version_number: number; academic_term: string; approval_status: string; published_at: string | null }[];
      published_slots: {
        id: string;
        day_of_week: string;
        day_index: number;
        start_time: string;
        end_time: string;
        subject_code: string;
        subject_name: string;
        section_name: string;
        room_number: string;
        faculty_name: string;
      }[];
      slot_count: number;
    }>('/hod/timetable');
    return res.data;
  },
  getTimetableWorkspace: async (versionId?: string): Promise<HodTimetableWorkspaceResponse> => {
    const res = await api.get<HodTimetableWorkspaceResponse>('/hod/timetable/workspace', {
      params: versionId ? { version_id: versionId } : undefined,
    });
    return res.data;
  },
  createTimetableVersion: async (payload: {
    academic_term: string;
    clone_from_version_id?: string | null;
  }): Promise<TimetableVersionSummary> => {
    const res = await api.post<TimetableVersionSummary>('/hod/timetable/versions', payload);
    return res.data;
  },
  transitionTimetableVersionStatus: async (
    versionId: string,
    status: TimetableTargetStatus,
    notes?: string
  ): Promise<TimetableVersionSummary> => {
    const res = await api.post<TimetableVersionSummary>(
      `/hod/timetable/versions/${versionId}/status`,
      { status, notes: notes || null }
    );
    return res.data;
  },
  publishTimetableVersion: async (
    versionId: string,
    notes?: string
  ): Promise<PublishTimetableResponse> => {
    const res = await api.post<PublishTimetableResponse>(
      `/hod/timetable/versions/${versionId}/publish`,
      { notes: notes || null }
    );
    return res.data;
  },
  createTimetableSlot: async (
    versionId: string,
    payload: TimetableSlotWritePayload
  ): Promise<TimetableSlotItem> => {
    const res = await api.post<TimetableSlotItem>(
      `/hod/timetable/versions/${versionId}/slots`,
      payload
    );
    return res.data;
  },
  updateTimetableSlot: async (
    versionId: string,
    slotId: string,
    payload: TimetableSlotWritePayload
  ): Promise<TimetableSlotItem> => {
    const res = await api.put<TimetableSlotItem>(
      `/hod/timetable/versions/${versionId}/slots/${slotId}`,
      payload
    );
    return res.data;
  },
  deleteTimetableSlot: async (
    versionId: string,
    slotId: string
  ): Promise<{ deleted: boolean; slot_id: string; version_id: string }> => {
    const res = await api.delete<{ deleted: boolean; slot_id: string; version_id: string }>(
      `/hod/timetable/versions/${versionId}/slots/${slotId}`
    );
    return res.data;
  },
  getDisputes: async (params?: {
    status?: DisputeStatus;
    session_id?: string;
    limit?: number;
    offset?: number;
  }): Promise<StaffDisputeListResponse> => {
    const res = await api.get<StaffDisputeListResponse>('/hod/attendance/disputes', { params });
    return res.data;
  },
  getDisputeDetail: async (disputeId: string): Promise<StaffDisputeDetailResponse> => {
    const res = await api.get<StaffDisputeDetailResponse>(`/hod/attendance/disputes/${disputeId}`);
    return res.data;
  },
  reviewDispute: async (
    disputeId: string,
    payload: DisputeReviewPayload
  ): Promise<DisputeReviewResponse> => {
    const res = await api.post<DisputeReviewResponse>(
      `/hod/attendance/disputes/${disputeId}/review`,
      payload
    );
    return res.data;
  },
};

/* ------------------------------------------------------------------------- */
/* Safety incidents                                                           */
/* ------------------------------------------------------------------------- */

export const incidentApi = {
  getIncidentHistory: async () => {
    const res = await api.get<IncidentItem[]>('/incidents');
    return res.data;
  },
  getHistory: async (incidentId: string, source: 'ALERT' | 'SOS') => {
    const res = await api.get<{
      incident_id: string;
      source: string;
      history: { timestamp: string; stage: string; action: string; actor: string }[];
    }>(`/incidents/${incidentId}/history`, { params: { source } });
    return res.data;
  },
  acknowledge: async (incidentId: string, notes?: string, source: 'ALERT' | 'SOS' = 'ALERT') => {
    const res = await api.post(`/incidents/${incidentId}/acknowledge`, { source, notes });
    return res.data;
  },
  escalate: async (incidentId: string, notes?: string, source: 'ALERT' | 'SOS' = 'ALERT') => {
    const res = await api.post(`/incidents/${incidentId}/escalate`, { source, notes });
    return res.data;
  },
  dismiss: async (incidentId: string, notes?: string, source: 'ALERT' | 'SOS' = 'ALERT') => {
    const res = await api.post(`/incidents/${incidentId}/resolve`, { source, notes });
    return res.data;
  },
  resolveHOD: async (incidentId: string, notes: string, status?: string, source: 'ALERT' | 'SOS' = 'ALERT') => {
    const res = await api.post(`/incidents/${incidentId}/resolve`, { source, notes, status });
    return res.data;
  },
};

/* ------------------------------------------------------------------------- */
/* Notifications                                                              */
/* ------------------------------------------------------------------------- */

export const notificationApi = {
  getNotifications: async (limit = 50): Promise<NotificationListResponse> => {
    const res = await api.get<NotificationListResponse>('/notifications', { params: { limit } });
    return res.data;
  },
  markAsRead: async (id: string) => {
    const res = await api.patch(`/notifications/${id}/read`);
    return res.data;
  },
  markAllAsRead: async () => {
    const res = await api.post('/notifications/read-all');
    return res.data;
  },
};

/* ------------------------------------------------------------------------- */
/* Student Face Registration (Phase 1 Biometric Enrollment)                   */
/* ------------------------------------------------------------------------- */

export const faceRegistrationApi = {
  getStatus: async (): Promise<FaceRegistrationStatusResponse> => {
    const res = await api.get<FaceRegistrationStatusResponse>('/students/face-registration');
    return res.data;
  },
  registerFace: async (
    imageBlob: Blob,
    consentAccepted: boolean,
    consentVersion: string
  ): Promise<FaceRegistrationStatusResponse> => {
    const formData = new FormData();
    formData.append('image', imageBlob, 'face_capture.jpg');
    formData.append('consent_accepted', String(consentAccepted));
    formData.append('consent_version', consentVersion);
    const res = await api.post<FaceRegistrationStatusResponse>('/students/face-registration', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
    });
    return res.data;
  },
  deleteRegistration: async (): Promise<FaceRegistrationDeleteResponse> => {
    const res = await api.delete<FaceRegistrationDeleteResponse>('/students/face-registration');
    return res.data;
  },
};

/* ------------------------------------------------------------------------- */
/* Institution Admin (Stage 1 foundation & Stage 3 Department Management)     */
/* ------------------------------------------------------------------------- */

export const adminApi = {
  getDashboard: async (params?: {
    department_id?: string;
  }): Promise<AdminDashboardResponse> => {
    const cleaned: Record<string, string> = {};
    if (params?.department_id) {
      cleaned.department_id = params.department_id;
    }
    const res = await api.get<AdminDashboardResponse>('/admin/dashboard', {
      params: cleaned,
    });
    return res.data;
  },
  getInstitution: async (): Promise<AdminInstitutionProfile> => {
    const res = await api.get<AdminInstitutionProfile>('/admin/institution');
    return res.data;
  },
  listDepartments: async (params?: {
    search?: string;
    is_active?: boolean;
  }): Promise<AdminDepartmentListResponse> => {
    const cleanedParams: Record<string, string | boolean> = {};
    if (params?.search?.trim()) {
      cleanedParams.search = params.search.trim();
    }
    if (typeof params?.is_active === 'boolean') {
      cleanedParams.is_active = params.is_active;
    }
    const res = await api.get<AdminDepartmentListResponse>('/admin/departments', {
      params: cleanedParams,
    });
    return res.data;
  },
  getDepartment: async (departmentId: string): Promise<AdminDepartmentDetailResponse> => {
    const res = await api.get<AdminDepartmentDetailResponse>(`/admin/departments/${departmentId}`);
    return res.data;
  },
  createDepartment: async (
    payload: AdminDepartmentCreatePayload
  ): Promise<AdminDepartmentMutationResponse> => {
    const res = await api.post<AdminDepartmentMutationResponse>('/admin/departments', payload);
    return res.data;
  },
  updateDepartment: async (
    departmentId: string,
    payload: AdminDepartmentUpdatePayload
  ): Promise<AdminDepartmentMutationResponse> => {
    const res = await api.patch<AdminDepartmentMutationResponse>(
      `/admin/departments/${departmentId}`,
      payload
    );
    return res.data;
  },
  listUsers: async (params?: {
    search?: string;
    role?: Role;
    department_id?: string;
    is_active?: boolean;
  }): Promise<AdminUserListResponse> => {
    const cleanedParams: Record<string, string | boolean> = {};
    if (params?.search?.trim()) {
      cleanedParams.search = params.search.trim();
    }
    if (params?.role) {
      cleanedParams.role = params.role;
    }
    if (params?.department_id) {
      cleanedParams.department_id = params.department_id;
    }
    if (typeof params?.is_active === 'boolean') {
      cleanedParams.is_active = params.is_active;
    }
    const res = await api.get<AdminUserListResponse>('/admin/users', {
      params: cleanedParams,
    });
    return res.data;
  },
  getUser: async (userId: string): Promise<AdminUserDetailResponse> => {
    const res = await api.get<AdminUserDetailResponse>(`/admin/users/${userId}`);
    return res.data;
  },
  createUser: async (payload: AdminUserCreatePayload): Promise<AdminUserMutationResponse> => {
    const res = await api.post<AdminUserMutationResponse>('/admin/users', payload);
    return res.data;
  },
  updateUser: async (
    userId: string,
    payload: AdminUserUpdatePayload
  ): Promise<AdminUserMutationResponse> => {
    const res = await api.patch<AdminUserMutationResponse>(`/admin/users/${userId}`, payload);
    return res.data;
  },
  updateUserRoles: async (
    userId: string,
    payload: AdminUserRolesUpdatePayload
  ): Promise<AdminUserMutationResponse> => {
    const res = await api.put<AdminUserMutationResponse>(
      `/admin/users/${userId}/roles`,
      payload
    );
    return res.data;
  },
  resetUserPassword: async (
    userId: string,
    payload: AdminUserPasswordResetPayload
  ): Promise<AdminUserMutationResponse> => {
    const res = await api.post<AdminUserMutationResponse>(
      `/admin/users/${userId}/reset-password`,
      payload
    );
    return res.data;
  },
  listBatches: async (params?: {
    department_id?: string;
    is_active?: boolean;
    search?: string;
  }): Promise<AdminAcademicBatchListResponse> => {
    const cleaned: Record<string, string | boolean> = {};
    if (params?.department_id) cleaned.department_id = params.department_id;
    if (typeof params?.is_active === 'boolean') cleaned.is_active = params.is_active;
    if (params?.search?.trim()) cleaned.search = params.search.trim();
    const res = await api.get<AdminAcademicBatchListResponse>('/admin/academics/batches', {
      params: cleaned,
    });
    return res.data;
  },
  createBatch: async (
    payload: AdminAcademicBatchCreatePayload
  ): Promise<AdminAcademicBatchMutationResponse> => {
    const res = await api.post<AdminAcademicBatchMutationResponse>(
      '/admin/academics/batches',
      payload
    );
    return res.data;
  },
  updateBatch: async (
    batchId: string,
    payload: AdminAcademicBatchUpdatePayload
  ): Promise<AdminAcademicBatchMutationResponse> => {
    const res = await api.patch<AdminAcademicBatchMutationResponse>(
      `/admin/academics/batches/${batchId}`,
      payload
    );
    return res.data;
  },
  listSections: async (params?: {
    department_id?: string;
    batch_id?: string;
    is_active?: boolean;
    search?: string;
  }): Promise<AdminSectionListResponse> => {
    const cleaned: Record<string, string | boolean> = {};
    if (params?.department_id) cleaned.department_id = params.department_id;
    if (params?.batch_id) cleaned.batch_id = params.batch_id;
    if (typeof params?.is_active === 'boolean') cleaned.is_active = params.is_active;
    if (params?.search?.trim()) cleaned.search = params.search.trim();
    const res = await api.get<AdminSectionListResponse>('/admin/academics/sections', {
      params: cleaned,
    });
    return res.data;
  },
  createSection: async (
    payload: AdminSectionCreatePayload
  ): Promise<AdminSectionMutationResponse> => {
    const res = await api.post<AdminSectionMutationResponse>(
      '/admin/academics/sections',
      payload
    );
    return res.data;
  },
  updateSection: async (
    sectionId: string,
    payload: AdminSectionUpdatePayload
  ): Promise<AdminSectionMutationResponse> => {
    const res = await api.patch<AdminSectionMutationResponse>(
      `/admin/academics/sections/${sectionId}`,
      payload
    );
    return res.data;
  },
  listSubjects: async (params?: {
    department_id?: string;
    is_active?: boolean;
    search?: string;
  }): Promise<AdminSubjectListResponse> => {
    const cleaned: Record<string, string | boolean> = {};
    if (params?.department_id) cleaned.department_id = params.department_id;
    if (typeof params?.is_active === 'boolean') cleaned.is_active = params.is_active;
    if (params?.search?.trim()) cleaned.search = params.search.trim();
    const res = await api.get<AdminSubjectListResponse>('/admin/academics/subjects', {
      params: cleaned,
    });
    return res.data;
  },
  createSubject: async (
    payload: AdminSubjectCreatePayload
  ): Promise<AdminSubjectMutationResponse> => {
    const res = await api.post<AdminSubjectMutationResponse>(
      '/admin/academics/subjects',
      payload
    );
    return res.data;
  },
  updateSubject: async (
    subjectId: string,
    payload: AdminSubjectUpdatePayload
  ): Promise<AdminSubjectMutationResponse> => {
    const res = await api.patch<AdminSubjectMutationResponse>(
      `/admin/academics/subjects/${subjectId}`,
      payload
    );
    return res.data;
  },
  listUnprovisionedUsers: async (params?: {
    department_id?: string;
    role?: 'STUDENT' | 'FACULTY' | 'ALL';
  }): Promise<AdminUnprovisionedUsersResponse> => {
    const cleaned: Record<string, string> = {};
    if (params?.department_id) cleaned.department_id = params.department_id;
    if (params?.role) cleaned.role = params.role;
    const res = await api.get<AdminUnprovisionedUsersResponse>(
      '/admin/academics/unprovisioned-users',
      { params: cleaned }
    );
    return res.data;
  },
  listFacultyProfiles: async (params?: {
    department_id?: string;
    is_active?: boolean;
    search?: string;
  }): Promise<AdminFacultyProfileListResponse> => {
    const cleaned: Record<string, string | boolean> = {};
    if (params?.department_id) cleaned.department_id = params.department_id;
    if (typeof params?.is_active === 'boolean') cleaned.is_active = params.is_active;
    if (params?.search?.trim()) cleaned.search = params.search.trim();
    const res = await api.get<AdminFacultyProfileListResponse>('/admin/academics/faculty', {
      params: cleaned,
    });
    return res.data;
  },
  createFacultyProfile: async (
    payload: AdminFacultyProfileCreatePayload
  ): Promise<AdminFacultyProfileMutationResponse> => {
    const res = await api.post<AdminFacultyProfileMutationResponse>(
      '/admin/academics/faculty',
      payload
    );
    return res.data;
  },
  updateFacultyProfile: async (
    profileId: string,
    payload: AdminFacultyProfileUpdatePayload
  ): Promise<AdminFacultyProfileMutationResponse> => {
    const res = await api.patch<AdminFacultyProfileMutationResponse>(
      `/admin/academics/faculty/${profileId}`,
      payload
    );
    return res.data;
  },
  listStudentProfiles: async (params?: {
    department_id?: string;
    section_id?: string;
    academic_status?: AcademicStatus;
    search?: string;
  }): Promise<AdminStudentProfileListResponse> => {
    const cleaned: Record<string, string> = {};
    if (params?.department_id) cleaned.department_id = params.department_id;
    if (params?.section_id) cleaned.section_id = params.section_id;
    if (params?.academic_status) cleaned.academic_status = params.academic_status;
    if (params?.search?.trim()) cleaned.search = params.search.trim();
    const res = await api.get<AdminStudentProfileListResponse>('/admin/academics/students', {
      params: cleaned,
    });
    return res.data;
  },
  createStudentProfile: async (
    payload: AdminStudentProfileCreatePayload
  ): Promise<AdminStudentProfileMutationResponse> => {
    const res = await api.post<AdminStudentProfileMutationResponse>(
      '/admin/academics/students',
      payload
    );
    return res.data;
  },
  updateStudentProfile: async (
    profileId: string,
    payload: AdminStudentProfileUpdatePayload
  ): Promise<AdminStudentProfileMutationResponse> => {
    const res = await api.patch<AdminStudentProfileMutationResponse>(
      `/admin/academics/students/${profileId}`,
      payload
    );
    return res.data;
  },
  listAuditEvents: async (params?: {
    scope?: AuditScopeFilter;
    department_id?: string;
    event_type?: string;
    actor_search?: string;
    date_from?: string;
    date_to?: string;
    limit?: number;
    offset?: number;
    cursor?: string;
    direction?: PaginationDirection;
  }): Promise<AdminAuditEventsResponse> => {
    const cleaned: Record<string, string | number> = {};
    if (params?.scope) cleaned.scope = params.scope;
    if (params?.department_id) cleaned.department_id = params.department_id;
    if (params?.event_type?.trim()) cleaned.event_type = params.event_type.trim();
    if (params?.actor_search?.trim()) cleaned.actor_search = params.actor_search.trim();
    if (params?.date_from?.trim()) cleaned.date_from = params.date_from.trim();
    if (params?.date_to?.trim()) cleaned.date_to = params.date_to.trim();
    if (typeof params?.limit === 'number') cleaned.limit = params.limit;
    if (typeof params?.offset === 'number' && params.offset > 0) cleaned.offset = params.offset;
    if (params?.cursor) cleaned.cursor = params.cursor;
    if (params?.direction) cleaned.direction = params.direction;
    const res = await api.get<AdminAuditEventsResponse>('/admin/audit/events', { params: cleaned });
    return res.data;
  },
  getAuditLedgers: async (): Promise<AdminAuditLedgersResponse> => {
    const res = await api.get<AdminAuditLedgersResponse>('/admin/audit/ledgers');
    return res.data;
  },
  verifyAuditLedgers: async (
    payload: AdminAuditVerifyRequest
  ): Promise<AdminAuditVerifyResponse> => {
    const res = await api.post<AdminAuditVerifyResponse>('/admin/audit/verify', payload);
    return res.data;
  },
  listAttendanceOverrides: async (params?: {
    department_id?: string;
    actor_search?: string;
    date_from?: string;
    date_to?: string;
    limit?: number;
    cursor?: string;
    direction?: PaginationDirection;
  }): Promise<AdminAttendanceOverridesResponse> => {
    const cleaned: Record<string, string | number> = {};
    if (params?.department_id) cleaned.department_id = params.department_id;
    if (params?.actor_search?.trim()) cleaned.actor_search = params.actor_search.trim();
    if (params?.date_from?.trim()) cleaned.date_from = params.date_from.trim();
    if (params?.date_to?.trim()) cleaned.date_to = params.date_to.trim();
    if (typeof params?.limit === 'number') cleaned.limit = params.limit;
    if (params?.cursor) cleaned.cursor = params.cursor;
    if (params?.direction) cleaned.direction = params.direction;
    const res = await api.get<AdminAttendanceOverridesResponse>(
      '/admin/audit/attendance-overrides',
      { params: cleaned }
    );
    return res.data;
  },
};
