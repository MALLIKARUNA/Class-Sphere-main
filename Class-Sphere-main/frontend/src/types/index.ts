export type Role = 'STUDENT' | 'FACULTY' | 'HOD' | 'ADMIN';

export interface User {
  id: string | number;
  email: string;
  institutional_id: string;
  full_name: string;
  role: Role;
  roles?: Role[];
  institution_id?: string;
  department_id?: string;
  department?: string;
  section?: string;
  phone_number?: string;
  is_active: boolean;
  is_phone_verified: boolean;
  avatar_url?: string;
  is_demo?: boolean;
}

export interface AuthResponse {
  access_token: string;
  refresh_token: string;
  token_type: string;
  expires_in?: number;
  user: User;
}

export interface ClassSessionItem {
  id: number;
  subject_name: string;
  subject_code: string;
  section_name?: string;
  room_number: string;
  scheduled_time: string;
  duration?: string;
  actual_start?: string;
  status: 'SCHEDULED' | 'ACTIVE' | 'COMPLETED' | 'CANCELLED';
  attendance_taken: boolean;
  present_count: number;
  late_count: number;
  unverified_count: number;
  total_enrolled: number;
  faculty_name?: string;
}

export interface ClassCompanionData {
  active: boolean;
  session_id?: number;
  subject_name?: string;
  subject_code?: string;
  room_number?: string;
  scheduled_time?: string;
  duration?: string;
  attendance_taken?: boolean;
  my_attendance_status?: 'PRESENT' | 'ABSENT' | 'LATE' | 'UNVERIFIED';
  topic?: string;
}

export interface SubjectAttendance {
  subject_id: number;
  subject_code: string;
  subject_name: string;
  faculty_name: string;
  credits: number;
  classes_conducted: number;
  classes_attended: number;
  classes_missed: number;
  attendance_percentage: number;
  status: 'ON_TRACK' | 'AT_RISK' | 'CRITICAL';
}

export interface AttendanceRecordItem {
  id: number;
  student_id: number;
  student_name: string;
  roll_number: string;
  status: 'PRESENT' | 'ABSENT' | 'LATE' | 'PENDING_VERIFICATION' | 'MANUAL_REVIEW';
  similarity_score?: number;
  verified_by_photo: boolean;
  manual_override: boolean;
  override_reason?: string;
  face_registered_ready?: boolean | null;
  marked_at: string;
}

export interface AttendanceSessionData {
  id: number;
  class_session_id: number;
  status: 'ACTIVE' | 'CLOSED' | 'FINALIZED';
  started_at: string;
  closed_at?: string;
  classroom_photo_url?: string;
  detected_faces_count: number | null;
  verified_matches_count: number;
  pending_reviews_count: number;
  records: AttendanceRecordItem[];
}

export interface ActivityEventItem {
  id: number;
  class_session_id: number;
  student_id?: number;
  student_name?: string;
  roll_number?: string;
  event_type: 'PHONE_USAGE' | 'TALKING';
  timestamp: string;
  review_status: 'UNREVIEWED' | 'VERIFIED' | 'DISMISSED';
}

export interface StudentActivitySummary {
  student_id: number;
  student_name: string;
  roll_number: string;
  phone_event_count: number;
  talking_event_count: number;
  total_recorded_events: number;
}

export interface ActivityComparisonData {
  period_label: string;
  current_week_phone: number;
  previous_week_phone: number;
  current_week_talking: number;
  previous_week_talking: number;
  phone_status: 'DECREASED' | 'INCREASED' | 'UNCHANGED';
  talking_status: 'DECREASED' | 'INCREASED' | 'UNCHANGED';
}

export interface IncidentRecordItem {
  id: number;
  class_session_id?: number;
  room_number: string;
  subject_name?: string;
  incident_type: 'SAFETY_ALERT' | 'FALL_DETECTED' | 'EMERGENCY_SOS';
  timestamp: string;
  status: 'PENDING_VERIFICATION' | 'ACKNOWLEDGED' | 'ESCALATED_TO_HOD' | 'RESOLVED';
  reported_by?: string;
  notes?: string;
}

export interface NotificationItem {
  id: number;
  recipient_user_id: number;
  role_target?: string;
  title: string;
  message: string;
  category: 'ATTENDANCE' | 'INCIDENT' | 'SYSTEM' | 'TIMETABLE';
  is_read: boolean;
  created_at: string;
}


export interface StudentProfileSummary {
  id: string;
  full_name: string;
  email: string;
  roll_number: string;
  enrollment_number: string;
  section_name: string;
  department_name: string;
  academic_status: string;
}

export interface CurrentClassSession {
  subject_code: string;
  subject_name: string;
  timing: string;
  duration: string;
  room: string;
  faculty_name: string;
  attendance_taken: boolean;
  status: string;
  topic?: string | null;
}

export interface SubjectAttendanceSummary {
  subject_id: string;
  code: string;
  name: string;
  total_sessions: number;
  attended_sessions: number;
  percentage: number;
  is_low_attendance: boolean;
}

export interface OverallAttendance {
  total_sessions: number;
  attended_sessions: number;
  present_count: number;
  late_count: number;
  absent_count: number;
  percentage: number;
  is_low_attendance: boolean;
}

export interface WeeklyActivityEventMetric {
  this_week: number;
  last_week: number;
  trend: 'DECREASED' | 'INCREASED' | 'STABLE' | string;
}

export interface WeeklyActivitySummary {
  phone: WeeklyActivityEventMetric;
  talking: WeeklyActivityEventMetric;
}

export interface TimetableAgendaItem {
  slot_id: string;
  time_display: string;
  start_time: string;
  end_time: string;
  subject_code: string;
  subject_name: string;
  room: string;
  faculty_name: string;
  status: string;
  is_current: boolean;
}

export interface RecentAttendanceItem {
  record_id: string;
  subject_code: string;
  subject_name: string;
  session_date: string;
  status: string;
  room: string;
  faculty_name: string;
}

export interface StudentDashboardResponse {
  student: StudentProfileSummary;
  current_class?: CurrentClassSession | null;
  overall_attendance: OverallAttendance;
  subject_attendance: SubjectAttendanceSummary[];
  weekly_activity: WeeklyActivitySummary;
  today_schedule: TimetableAgendaItem[];
  recent_activity: RecentAttendanceItem[];
}


export interface CompanionClassDetails {
  slot_id: string;
  class_session_id?: string | null;
  subject_code: string;
  subject_name: string;
  faculty_name: string;
  room_number: string;
  building: string;
  timing: string;
  start_time: string;
  end_time: string;
  duration: string;
  session_date: string;
  topic?: string | null;
  attendance_taken: boolean;
  my_attendance_status?: 'PRESENT' | 'ABSENT' | 'LATE' | 'UNVERIFIED' | null;
}

export interface StudentClassCompanionResponse {
  class_state: 'ONGOING' | 'UPCOMING' | 'NO_CURRENT_CLASS';
  current_time_display: string;
  class_details?: CompanionClassDetails | null;
  section_name: string;
  department_name: string;
  institution_timezone: string;
}

export interface StudentSubjectAttendance {
  subject_id: string;
  subject_code: string;
  subject_name: string;
  total_sessions: number;
  attended_sessions: number;
  absent_sessions: number;
  pending_sessions: number;
  attendance_percentage: number;
  is_low_attendance: boolean;
}

export type SOSIncidentType = 'FELL' | 'SOMETHING';

export interface StudentSOSCreateRequest {
  incident_type: SOSIncidentType;
  room_id?: string | null;
  location_description: string;
  notes?: string | null;
}

export interface StudentSOSIncidentResponse {
  id: string;
  incident_code: string;
  incident_type: 'FELL' | 'SOMETHING' | string;
  severity: 'CRITICAL' | 'HIGH' | string;
  status:
    | 'REPORTED'
    | 'ACKNOWLEDGED'
    | 'ESCALATION_REQUESTED'
    | 'EXTERNAL_HANDOFF_PENDING'
    | 'EXTERNAL_HANDOFF_CONFIRMED'
    | 'CAMPUS_RESOLVED'
    | string;
  room_id?: string | null;
  location_description?: string | null;
  notes?: string | null;
  reported_at: string;
}

export type AttendanceRecordStatus = 'PRESENT' | 'LATE' | 'ABSENT' | 'UNVERIFIED';

export interface StudentAttendanceHistoryFilters {
  subject_id?: string;
  start_date?: string;
  end_date?: string;
  status?: AttendanceRecordStatus;
  page?: number;
  limit?: number;
}

export interface StudentAttendanceHistoryItem {
  record_id: string;
  session_id: string;
  session_date: string;
  subject_id?: string | null;
  subject_code?: string | null;
  subject_name?: string | null;
  faculty_name?: string | null;
  room_number?: string | null;
  start_time?: string | null;
  end_time?: string | null;
  status: AttendanceRecordStatus;
  confidence_score?: number | null;
  manual_override: boolean;
  can_dispute: boolean;
  dispute_id?: string | null;
  dispute_status?: string | null;
}

export interface StudentAttendanceHistoryResponse {
  total_records: number;
  page: number;
  limit: number;
  records: StudentAttendanceHistoryItem[];
}

export interface StudentDisputeCreateRequest {
  attendance_record_id: string;
  student_reason: string;
  evidence_metadata?: Record<string, any> | null;
}

export interface StudentDisputeResponse {
  id: string;
  department_id: string;
  attendance_record_id: string;
  student_id: string;
  reviewed_by_faculty_id?: string | null;
  reviewed_by_name?: string | null;
  status: 'SUBMITTED' | 'UNDER_REVIEW' | 'ACCEPTED' | 'REJECTED' | string;
  student_reason: string;
  resolution_notes?: string | null;
  dispute_evidence_metadata?: Record<string, any> | null;
  created_at: string;
  resolved_at?: string | null;
  session_date?: string | null;
  subject_code?: string | null;
  subject_name?: string | null;
  original_status?: string | null;
}

export type DisputeStatus = 'SUBMITTED' | 'UNDER_REVIEW' | 'ACCEPTED' | 'REJECTED';
export type DisputeDecision = 'UNDER_REVIEW' | 'ACCEPTED' | 'REJECTED';
export type DisputeAcceptedAttendanceStatus = 'PRESENT' | 'LATE';

export interface DisputeSummaryCounts {
  submitted: number;
  under_review: number;
  accepted: number;
  rejected: number;
  total: number;
}

export interface DisputeAuditEntry {
  id: string;
  actor_user_id: string;
  actor_name?: string | null;
  old_status: string;
  new_status: string;
  reason: string;
  created_at: string;
}

export interface StaffDisputeItem {
  id: string;
  department_id: string;
  attendance_record_id: string;
  student_id: string;
  student_name: string;
  roll_number: string;
  class_session_id: string;
  attendance_session_id: string;
  session_date: string;
  scheduled_time?: string | null;
  subject_code?: string | null;
  subject_name?: string | null;
  section_name?: string | null;
  room_number?: string | null;
  assigned_faculty_id?: string | null;
  assigned_faculty_name?: string | null;
  status: DisputeStatus | string;
  student_reason: string;
  resolution_notes?: string | null;
  dispute_evidence_metadata?: Record<string, any> | null;
  reviewed_by_faculty_id?: string | null;
  reviewed_by_name?: string | null;
  attendance_status: string;
  confidence_score?: number | null;
  manual_override: boolean;
  is_finalized: boolean;
  created_at: string;
  updated_at: string;
  resolved_at?: string | null;
}

export interface StaffDisputeDetailResponse extends StaffDisputeItem {
  audit_trail: DisputeAuditEntry[];
}

export interface StaffDisputeListResponse {
  items: StaffDisputeItem[];
  counts: DisputeSummaryCounts;
}

export interface DisputeReviewPayload {
  decision: DisputeDecision;
  resolution_notes?: string | null;
  attendance_status?: DisputeAcceptedAttendanceStatus | null;
}

export interface DisputeReviewResponse {
  dispute: StaffDisputeDetailResponse;
  old_attendance_status: string;
  new_attendance_status: string;
  attendance_counts: {
    present_count: number;
    late_count: number;
    unverified_count: number;
    absent_count: number;
    total_enrolled: number;
  };
  audit_recorded: boolean;
}

export type TimetableDayOfWeek =
  | 'MONDAY'
  | 'TUESDAY'
  | 'WEDNESDAY'
  | 'THURSDAY'
  | 'FRIDAY'
  | 'SATURDAY';

export type TimetableApprovalStatus =
  | 'DRAFT'
  | 'SUBMITTED'
  | 'REJECTED'
  | 'PUBLISHED'
  | 'ARCHIVED';

export type TimetableTargetStatus =
  | 'DRAFT'
  | 'SUBMITTED'
  | 'REJECTED'
  | 'ARCHIVED';

export interface TimetableVersionSummary {
  id: string;
  version_number: number;
  academic_term: string;
  approval_status: TimetableApprovalStatus | string;
  published_at?: string | null;
  created_at: string;
  updated_at: string;
  created_by_user_id?: string | null;
  created_by_name?: string | null;
  slot_count: number;
  is_editable: boolean;
}

export interface TimetableSlotItem {
  id: string;
  timetable_version_id: string;
  day_of_week: TimetableDayOfWeek | string;
  day_index: number;
  start_minute: number;
  end_minute: number;
  start_time: string;
  end_time: string;
  subject_id: string;
  subject_code: string;
  subject_name: string;
  section_id: string;
  section_name: string;
  room_id: string;
  room_number: string;
  building: string;
  faculty_id: string;
  faculty_name: string;
  employee_code: string;
}

export interface CatalogFacultyItem {
  id: string;
  full_name: string;
  employee_code: string;
  designation: string;
  max_weekly_hours: number;
  is_active: boolean;
}

export interface CatalogClassroomItem {
  id: string;
  room_number: string;
  building: string;
  floor: number;
  desk_capacity: number;
  has_camera: boolean;
  is_active: boolean;
}

export interface CatalogSubjectItem {
  id: string;
  code: string;
  name: string;
  credits: number;
  is_active?: boolean;
}

export interface CatalogSectionItem {
  id: string;
  name: string;
  batch_name: string;
  is_active?: boolean;
}

export interface TimetableCatalog {
  faculty: CatalogFacultyItem[];
  classrooms: CatalogClassroomItem[];
  subjects: CatalogSubjectItem[];
  sections: CatalogSectionItem[];
}

export interface HodTimetableWorkspaceResponse {
  versions: TimetableVersionSummary[];
  selected_version?: TimetableVersionSummary | null;
  slots: TimetableSlotItem[];
  catalog: TimetableCatalog;
}

export interface TimetableSlotWritePayload {
  faculty_id: string;
  room_id: string;
  subject_id: string;
  section_id: string;
  day_of_week: TimetableDayOfWeek;
  start_minute: number;
  end_minute: number;
}

export interface TimetableSlotConflictItem {
  conflict_type: 'FACULTY' | 'ROOM' | 'SECTION' | string;
  conflicting_slot_id: string;
  day_of_week: string;
  start_minute: number;
  end_minute: number;
  start_time: string;
  end_time: string;
  subject_code: string;
  subject_name: string;
  section_name: string;
  room_number: string;
  faculty_name: string;
}

export interface PublishTimetableResponse {
  published_version: TimetableVersionSummary;
  archived_prior_version_id?: string | null;
  audit_block_index: number;
  audit_ledger_hash: string;
}

export interface FacultyWeeklyTimetableResponse {
  faculty: CatalogFacultyItem;
  published_version?: TimetableVersionSummary | null;
  slots: TimetableSlotItem[];
  slot_count: number;
  total_weekly_minutes: number;
}

export interface StudentActivityTelemetryItem {
  event_code: 'PHONE' | 'TALKING' | 'HEAD_DOWN' | 'NOTE_PASSING' | 'OUT_OF_SEAT' | string;
  event_timestamp: string;
  location_marker?: string | null;
}

export interface StudentActivityDetailResponse {
  student_name: string;
  student_id: string;
  session_context: string;
  phone_count: number;
  talking_count: number;
  head_down_count: number;
  out_of_seat_count: number;
  total_events: number;
  class_totals: Record<string, number>;
  recent_events: StudentActivityTelemetryItem[];
}

export interface ComparisonMetricItem {
  last_week: number;
  this_week: number;
  status: 'DECREASED' | 'INCREASED' | 'STABLE' | string;
}

export interface StudentActivityComparisonResponse {
  phone: ComparisonMetricItem;
  talking: ComparisonMetricItem;
  head_down: ComparisonMetricItem;
  out_of_seat: ComparisonMetricItem;
  last_week_period: string;
  this_week_period: string;
}

export interface StudentNotificationItem {
  id: string;
  recipient_user_id: string;
  category: 'ATTENDANCE' | 'INCIDENT' | 'SYSTEM' | 'TIMETABLE' | string;
  title: string;
  message: string;
  is_read: boolean;
  created_at: string;
}

export interface NotificationListResponse {
  unread_count: number;
  total_count: number;
  notifications: StudentNotificationItem[];
}

export interface StudentProfileDetailResponse {
  student_id: string;
  user_id: string;
  full_name: string;
  email: string;
  roll_number: string;
  enrollment_number: string;
  batch_name: string;
  section_name: string;
  department_name: string;
  academic_status: string;
  total_attendance_percentage: number;
}

export interface FaceRegistrationStatusResponse {
  student_id: string;
  roll_number: string;
  enrollment_number: string;
  full_name: string;
  section_name: string;
  is_registered: boolean;
  status: 'NOT_REGISTERED' | 'REGISTERED' | string;
  consent_granted: boolean;
  consent_version: string;
  consented_at?: string | null;
  model_name?: string | null;
  embedding_dim?: number | null;
  face_quality_score?: number | null;
  registered_at?: string | null;
  updated_at?: string | null;
  biometric_engine_ready?: boolean;
  yunet_detector_ready?: boolean;
  arcface_embedder_ready?: boolean;
  execution_provider?: string;
  engine_status_message?: string;
  official_attendance_connected?: boolean;
  manual_attendance_available: boolean;
  privacy_notice: string;
}

export interface FaceRegistrationDeleteResponse {
  deleted: boolean;
  is_registered: boolean;
  status: string;
  message: string;
  manual_attendance_available: boolean;
}

export interface BoundingBox {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface NormalizedBoundingBox {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface DetectedClassroomFace {
  detection_id: string;
  bbox: BoundingBox;
  normalized_bbox: NormalizedBoundingBox;
  confidence: number;
  crop_ref: string;
  crop_data_url: string;
  crop_width: number;
  crop_height: number;
}

export interface ClassroomFaceDetectionResponse {
  model_name: string;
  execution_provider: string;
  image_width: number;
  image_height: number;
  detected_faces_count: number;
  processing_time_ms: number;
  detections: DetectedClassroomFace[];
  note: string;
}

export type IdentificationOutcome = 'MATCHED' | 'UNCERTAIN' | 'UNKNOWN';
export type CalibrationStatus = 'PROVISIONAL_UNVALIDATED' | 'CALIBRATED';
export type AlignmentStatus =
  | 'ALIGNED'
  | 'FACE_TOO_SMALL'
  | 'INVALID_FACE_GEOMETRY'
  | 'LANDMARKS_UNAVAILABLE'
  | 'IMAGE_TOO_BLURRY'
  | 'ALIGNMENT_FAILED';

export interface IdentificationStatusResponse {
  identification_enabled: boolean;
  thresholds_calibrated: boolean;
  calibration_status: CalibrationStatus;
  yolo_detector_ready: boolean;
  yunet_detector_ready: boolean;
  arcface_embedder_ready: boolean;
  execution_provider: string;
  status_message: string;
}

export interface IdentificationThresholds {
  yolo_confidence_threshold: number;
  yolo_iou_threshold: number;
  match_threshold: number;
  uncertain_threshold: number;
  ambiguity_margin: number;
  column_competition_margin: number;
}

export interface IdentificationCandidate {
  student_id: string;
  full_name: string;
  roll_number: string;
  similarity_score: number;
}

export interface MatchedStudentResult {
  student_id: string;
  full_name: string;
  roll_number: string;
  enrollment_number: string;
  similarity_score: number;
  margin_to_second?: number | null;
}

export interface IdentifiedClassroomFace {
  detection_id: string;
  bbox: BoundingBox;
  normalized_bbox: NormalizedBoundingBox;
  detection_confidence: number;
  alignment_status: AlignmentStatus;
  face_quality_score?: number | null;
  outcome: IdentificationOutcome;
  reason_code: string;
  matched_student?: MatchedStudentResult | null;
  candidates: IdentificationCandidate[];
}

export interface IdentificationSummary {
  total_enrolled: number;
  registered_consented_count: number;
  detected_faces_count: number;
  aligned_faces_count: number;
  matched_count: number;
  uncertain_count: number;
  unknown_count: number;
}

export interface ClassroomFaceIdentificationResponse {
  class_session_id: string;
  subject_code: string;
  subject_name: string;
  section_name: string;
  session_status: string;
  identification_enabled: boolean;
  calibration_status: CalibrationStatus;
  attendance_modified: boolean;
  auto_applied_count?: number;
  auto_applied_student_ids?: string[];
  detector_model: string;
  alignment_model: string;
  recognition_model: string;
  execution_provider: string;
  image_width: number;
  image_height: number;
  processing_time_ms: number;
  thresholds: IdentificationThresholds;
  summary: IdentificationSummary;
  detections: IdentifiedClassroomFace[];
  note: string;
}

export interface StartableTimetableSlot {
  timetable_slot_id: string;
  subject_id: string;
  subject_code: string;
  subject_name: string;
  section_id: string;
  section_name: string;
  room_number: string;
  building: string;
  scheduled_time: string | null;
  scheduled_end: string | null;
  day_of_week: string;
  total_enrolled: number;
}

export interface StartAttendanceSessionResponse {
  class_session_id: string;
  attendance_session_id: string;
  timetable_slot_id?: string | null;
  session_status: string;
  already_started: boolean;
  total_enrolled: number;
  initialized_unverified_count: number;
}

export interface BiometricApplyCandidateItem {
  student_id: string;
  detection_id?: string;
  outcome: IdentificationOutcome;
  confidence_score?: number | null;
  selected_manually: boolean;
  note?: string;
}

export interface AppliedAttendanceRecordResult {
  record_id: string;
  student_id: string;
  roll_number: string;
  student_name: string;
  old_status: string;
  new_status: 'PRESENT';
  confidence_score?: number | null;
  manual_override: boolean;
  audit_recorded: boolean;
}

export interface ApplyBiometricIdentificationsResponse {
  class_session_id: string;
  attendance_session_id: string;
  calibration_status: CalibrationStatus;
  applied_count: number;
  unchanged_present_count: number;
  remaining_unverified_count: number;
  present_count: number;
  late_count: number;
  unverified_count: number;
  absent_count: number;
  total_enrolled: number;
  absent_auto_marked: boolean;
  results: AppliedAttendanceRecordResult[];
  note: string;
}

export interface AdminInstitutionProfile {
  id: string;
  code: string;
  name: string;
  domain: string | null;
  timezone: string;
  is_active: boolean;
  created_at: string;
  updated_at: string | null;
}

export interface AdminDepartmentSummary {
  id: string;
  institution_id: string;
  code: string;
  name: string;
  is_active: boolean;
  users_count: number;
  active_users_count: number;
  hod_count: number;
  faculty_count: number;
  student_count: number;
  created_at: string;
  updated_at: string | null;
}

export interface AdminDepartmentListResponse {
  departments: AdminDepartmentSummary[];
  total_count: number;
  active_count: number;
  inactive_count: number;
}

export interface AdminDepartmentAuditSummary {
  block_index: number;
  payload_hash: string;
  ledger_hash: string;
  previous_hash: string;
  endorsed_by: string;
  event: string | null;
  report_metadata: Record<string, unknown>;
  created_at: string;
}

export interface AdminDepartmentDetailResponse extends AdminDepartmentSummary {
  batches_count: number;
  sections_count: number;
  subjects_count: number;
  classrooms_count: number;
  faculty_profiles_count: number;
  student_profiles_count: number;
  audit_blocks_count: number;
  audit_chain_valid: boolean;
  audit_modern_status: ModernLedgerStatus;
  audit_legacy_seed_blocks: number;
  audit_modern_blocks: number;
  recent_audits: AdminDepartmentAuditSummary[];
}

export interface AdminDepartmentMutationResponse extends AdminDepartmentSummary {
  audit_block_index: number | null;
  audit_ledger_hash: string | null;
}

export interface AdminDepartmentCreatePayload {
  code: string;
  name: string;
  is_active?: boolean;
}

export interface AdminDepartmentUpdatePayload {
  code?: string;
  name?: string;
  is_active?: boolean;
}

export interface AdminUserFacultyProfileSummary {
  id: string;
  department_id: string;
  employee_code: string;
  designation: string;
  max_weekly_hours: number;
  is_active: boolean;
}

export interface AdminUserStudentProfileSummary {
  id: string;
  department_id: string;
  section_id: string;
  section_name: string | null;
  batch_name: string | null;
  roll_number: string;
  enrollment_number: string;
  academic_status: string;
}

export interface AdminUserSummary {
  id: string;
  institution_id: string;
  department_id: string | null;
  department_code: string | null;
  department_name: string | null;
  email: string;
  full_name: string;
  roles: Role[];
  is_active: boolean;
  is_demo_fixture: boolean;
  academic_profile_mode: 'NOT_APPLICABLE' | 'DEFERRED_TO_STAGE5';
  created_at: string;
  updated_at: string | null;
}

export interface AdminUserListResponse {
  users: AdminUserSummary[];
  total_count: number;
  active_count: number;
  inactive_count: number;
}

export interface AdminUserDetailResponse extends AdminUserSummary {
  faculty_profile: AdminUserFacultyProfileSummary | null;
  student_profile: AdminUserStudentProfileSummary | null;
  profile_provisioning_status:
    | 'NOT_APPLICABLE_ADMIN'
    | 'PROVISIONED'
    | 'NOT_PROVISIONED_STAGE5';
}

export interface AdminUserMutationResponse extends AdminUserSummary {
  audit_block_index: number | null;
  audit_ledger_hash: string | null;
  audit_recorded: boolean;
  audit_note: string | null;
  institution_audit_block_index: number | null;
  institution_audit_ledger_hash: string | null;
  institution_audit_recorded: boolean;
  audit_scope: 'DEPARTMENT' | 'INSTITUTION' | 'NONE';
}

export interface AdminUserCreatePayload {
  email: string;
  full_name: string;
  password: string;
  roles: Role[];
  department_id?: string | null;
  is_active?: boolean;
}

export interface AdminUserUpdatePayload {
  email?: string;
  full_name?: string;
  department_id?: string | null;
  is_active?: boolean;
}

export interface AdminUserRolesUpdatePayload {
  roles: Role[];
  department_id?: string | null;
}

export interface AdminUserPasswordResetPayload {
  new_password: string;
}

// Stage 5: Academic Management Types
export type AcademicStatus = 'ACTIVE' | 'SUSPENDED' | 'ALUMNI';

export interface Stage5AuditMetadata {
  audit_block_index: number | null;
  audit_ledger_hash: string | null;
  audit_recorded: boolean;
}

export interface AdminAcademicBatchSummary {
  id: string;
  department_id: string;
  department_code: string;
  department_name: string;
  name: string;
  start_year: number;
  end_year: number;
  is_active: boolean;
  sections_count: number;
  active_sections_count: number;
  students_count: number;
  active_students_count: number;
  created_at: string;
  updated_at: string;
}

export interface AdminAcademicBatchListResponse {
  batches: AdminAcademicBatchSummary[];
  total_count: number;
  active_count: number;
  inactive_count: number;
}

export type AdminAcademicBatchMutationResponse = AdminAcademicBatchSummary & Stage5AuditMetadata;

export interface AdminAcademicBatchCreatePayload {
  department_id: string;
  name: string;
  start_year: number;
  end_year: number;
  is_active?: boolean;
}

export interface AdminAcademicBatchUpdatePayload {
  name?: string;
  start_year?: number;
  end_year?: number;
  is_active?: boolean;
}

export interface AdminSectionSummary {
  id: string;
  department_id: string;
  department_code: string;
  department_name: string;
  batch_id: string;
  batch_name: string;
  batch_is_active: boolean;
  name: string;
  is_active: boolean;
  students_count: number;
  active_students_count: number;
  in_progress_sessions_count: number;
  created_at: string;
  updated_at: string;
}

export interface AdminSectionListResponse {
  sections: AdminSectionSummary[];
  total_count: number;
  active_count: number;
  inactive_count: number;
}

export type AdminSectionMutationResponse = AdminSectionSummary & Stage5AuditMetadata;

export interface AdminSectionCreatePayload {
  department_id: string;
  batch_id: string;
  name: string;
  is_active?: boolean;
}

export interface AdminSectionUpdatePayload {
  name?: string;
  is_active?: boolean;
}

export interface AdminSubjectSummary {
  id: string;
  department_id: string;
  department_code: string;
  department_name: string;
  code: string;
  name: string;
  credits: number;
  syllabus_version: string;
  is_active: boolean;
  published_slots_count: number;
  created_at: string;
  updated_at: string;
}

export interface AdminSubjectListResponse {
  subjects: AdminSubjectSummary[];
  total_count: number;
  active_count: number;
  inactive_count: number;
}

export type AdminSubjectMutationResponse = AdminSubjectSummary & Stage5AuditMetadata;

export interface AdminSubjectCreatePayload {
  department_id: string;
  code: string;
  name: string;
  credits: number;
  syllabus_version?: string;
  is_active?: boolean;
}

export interface AdminSubjectUpdatePayload {
  code?: string;
  name?: string;
  credits?: number;
  syllabus_version?: string;
  is_active?: boolean;
}

export interface AdminUnprovisionedUserItem {
  user_id: string;
  email: string;
  full_name: string;
  department_id: string;
  department_code: string;
  department_name: string;
  roles: Role[];
  is_active: boolean;
}

export interface AdminUnprovisionedUsersResponse {
  users: AdminUnprovisionedUserItem[];
  total_count: number;
}

export interface AdminFacultyProfileSummary {
  id: string;
  user_id: string;
  email: string;
  full_name: string;
  user_is_active: boolean;
  is_demo_fixture: boolean;
  department_id: string;
  department_code: string;
  department_name: string;
  employee_code: string;
  designation: string;
  max_weekly_hours: number;
  is_active: boolean;
  published_slots_count: number;
  in_progress_sessions_count: number;
  created_at: string;
  updated_at: string;
}

export interface AdminFacultyProfileListResponse {
  faculty_profiles: AdminFacultyProfileSummary[];
  total_count: number;
  active_count: number;
  inactive_count: number;
}

export type AdminFacultyProfileMutationResponse = AdminFacultyProfileSummary & Stage5AuditMetadata;

export interface AdminFacultyProfileCreatePayload {
  department_id: string;
  user_id: string;
  employee_code: string;
  designation: string;
  max_weekly_hours: number;
  is_active?: boolean;
}

export interface AdminFacultyProfileUpdatePayload {
  employee_code?: string;
  designation?: string;
  max_weekly_hours?: number;
  is_active?: boolean;
}

export interface AdminStudentProfileSummary {
  id: string;
  user_id: string;
  email: string;
  full_name: string;
  user_is_active: boolean;
  is_demo_fixture: boolean;
  department_id: string;
  department_code: string;
  department_name: string;
  batch_id: string;
  batch_name: string;
  section_id: string;
  section_name: string;
  section_is_active: boolean;
  roll_number: string;
  enrollment_number: string;
  academic_status: AcademicStatus;
  attendance_records_count: number;
  disputes_count: number;
  created_at: string;
  updated_at: string;
}

export interface AdminStudentProfileListResponse {
  student_profiles: AdminStudentProfileSummary[];
  total_count: number;
  active_count: number;
  suspended_count: number;
  alumni_count: number;
}

export interface AdminStudentProfileMutationResponse
  extends AdminStudentProfileSummary,
    Stage5AuditMetadata {
  impact_warnings: string[];
}

export interface AdminStudentProfileCreatePayload {
  department_id: string;
  user_id: string;
  section_id: string;
  roll_number: string;
  enrollment_number: string;
  academic_status?: AcademicStatus;
}

export interface AdminStudentProfileUpdatePayload {
  section_id?: string;
  roll_number?: string;
  enrollment_number?: string;
  academic_status?: AcademicStatus;
  confirm_section_transfer?: boolean;
  confirm_roll_number_change?: boolean;
}

/* ------------------------------------------------------------------------- */
/* Stage 6: Institution Admin Dashboard Types                                */
/* ------------------------------------------------------------------------- */

export type ModernLedgerStatus = 'VERIFIED' | 'LEGACY_ONLY' | 'ANOMALY_DETECTED' | 'EMPTY';
export type AuditBlockFormat = 'MODERN' | 'LEGACY_SEED' | 'ANOMALY';

export interface AdminDashboardDepartmentOption {
  id: string;
  code: string;
  name: string;
  is_active: boolean;
}

export interface AdminDashboardKpis {
  total_departments: number;
  active_departments: number;
  inactive_departments: number;
  departments_with_published_timetable: number;
  departments_without_hod: number;

  total_users: number;
  active_users: number;
  inactive_users: number;
  multi_role_users: number;
  unassigned_department_users: number;
  non_admin_unassigned_users: number;

  admin_role_users: number;
  hod_role_users: number;
  faculty_role_users: number;
  student_role_users: number;
  active_admin_role_users: number;
  active_hod_role_users: number;
  active_faculty_role_users: number;
  active_student_role_users: number;

  total_faculty_profiles: number;
  active_faculty_profiles: number;
  inactive_faculty_profiles: number;
  total_student_profiles: number;
  active_student_profiles: number;
  suspended_student_profiles: number;
  alumni_student_profiles: number;

  unprovisioned_students: number;
  unprovisioned_faculty: number;
  unprovisioned_total: number;

  total_batches: number;
  active_batches: number;
  total_sections: number;
  active_sections: number;
  total_subjects: number;
  active_subjects: number;
  total_classrooms: number;
  active_classrooms: number;
  camera_classrooms: number;

  total_class_sessions: number;
  conducted_sessions: number;
  live_sessions_now: number;
  sessions_with_attendance: number;
  finalized_sessions: number;
  attendance_capture_rate: number;

  sessions_today: number;
  sessions_today_captured: number;
  today_attendance_capture_rate: number;
  today_attendance_records: number;
  today_student_attendance_percentage: number;

  total_attendance_records: number;
  present_records: number;
  late_records: number;
  unverified_records: number;
  absent_records: number;
  student_attendance_percentage: number;
  latest_session_date?: string | null;

  open_sos_incidents: number;
  total_sos_incidents: number;
  open_department_alerts: number;
  total_department_alerts: number;
  pending_attendance_disputes: number;
  total_attendance_disputes: number;

  biometric_registered_students: number;
  biometric_revoked_students: number;
  biometric_coverage_percentage: number;

  total_audit_blocks: number;
  sampled_audit_blocks: number;
  legacy_seed_blocks_in_sample: number;
  modern_blocks_in_sample: number;
  modern_verified_blocks_in_sample: number;
  modern_anomaly_blocks_in_sample: number;
  modern_ledger_status: ModernLedgerStatus;
}

export interface AdminDashboardTrendPoint {
  session_date: string;
  total_sessions: number;
  captured_sessions: number;
  attendance_capture_rate: number;
  present_count: number;
  late_count: number;
  unverified_count: number;
  absent_count: number;
  total_records: number;
  student_attendance_percentage: number;
}

export interface AdminDashboardDepartmentComparison {
  id: string;
  code: string;
  name: string;
  is_active: boolean;
  total_users: number;
  active_users: number;
  hod_count: number;
  faculty_count: number;
  student_count: number;
  active_faculty_profiles: number;
  active_student_profiles: number;
  unprovisioned_users: number;
  batches_count: number;
  sections_count: number;
  subjects_count: number;
  classrooms_count: number;
  camera_classrooms_count: number;
  has_published_timetable: boolean;
  published_academic_term?: string | null;
  conducted_sessions: number;
  sessions_with_attendance: number;
  attendance_capture_rate: number;
  student_attendance_percentage: number;
  open_alerts_count: number;
  pending_disputes_count: number;
  open_sos_count: number;
  biometric_registered_count: number;
  audit_blocks_total: number;
  audit_legacy_seed_blocks_in_sample: number;
  audit_modern_blocks_in_sample: number;
  audit_modern_status: ModernLedgerStatus;
}

export interface AdminDashboardWatchItem {
  id: string;
  source: 'SOS' | 'ALERT' | 'DISPUTE' | 'GOVERNANCE';
  department_id?: string | null;
  department_code?: string | null;
  code?: string | null;
  severity: string;
  status: string;
  title: string;
  detail?: string | null;
  created_at?: string | null;
}

export interface AdminDashboardAuditItem {
  department_id: string;
  department_code: string;
  block_index: number;
  event?: string | null;
  endorsed_by: string;
  ledger_hash_preview: string;
  block_format: AuditBlockFormat;
  created_at: string;
}

export interface AdminDashboardResponse {
  institution: AdminInstitutionProfile;
  scope_mode: 'INSTITUTION' | 'DEPARTMENT';
  selected_department_id?: string | null;
  selected_department_code?: string | null;
  selected_department_name?: string | null;
  campus_date: string;
  departments: AdminDashboardDepartmentOption[];
  kpis: AdminDashboardKpis;
  attendance_trend: AdminDashboardTrendPoint[];
  department_breakdown: AdminDashboardDepartmentComparison[];
  attention_queue: AdminDashboardWatchItem[];
  recent_audits: AdminDashboardAuditItem[];
  audit_governance_note: string;
}

/* ------------------------------------------------------------------------- */
/* Stage 7: Governance & Audit Types                                         */
/* ------------------------------------------------------------------------- */

export type AuditScopeFilter = 'ALL' | 'INSTITUTION' | 'DEPARTMENT';
export type AuditLedgerScope = 'INSTITUTION' | 'DEPARTMENT';
export type PaginationDirection = 'next' | 'prev';
export type ActorSnapshotStatus =
  | 'IMMUTABLE_SNAPSHOT'
  | 'PARTIAL_LEGACY_SNAPSHOT'
  | 'NO_HISTORICAL_SNAPSHOT';
export type LedgerVerifyTarget = 'ALL' | 'INSTITUTION' | 'DEPARTMENT';

export interface AdminAuditEventItem {
  ledger_scope: AuditLedgerScope;
  row_id: string;
  institution_id: string;
  department_id?: string | null;
  department_code?: string | null;
  department_name?: string | null;
  block_index: number;
  event_type: string;
  historical_actor_name?: string | null;
  historical_actor_email?: string | null;
  historical_actor_role?: string | null;
  actor_snapshot_status: ActorSnapshotStatus;
  actor_user_id?: string | null;
  target_user_id?: string | null;
  target_department_id?: string | null;
  block_format: AuditBlockFormat;
  previous_hash: string;
  payload_hash: string;
  ledger_hash: string;
  report_metadata: Record<string, unknown>;
  created_at: string;
}

export interface AdminAuditEventsResponse {
  scope: AuditScopeFilter;
  events: AdminAuditEventItem[];
  total_count: number;
  limit: number;
  offset_used?: number | null;
  next_cursor?: string | null;
  prev_cursor?: string | null;
  has_more: boolean;
  has_prev: boolean;
  biometric_consent_excluded: boolean;
  biometric_exclusion_note: string;
}

export interface AdminAuditTablePrivilegeReport {
  table_name: string;
  owner: string;
  rls_enabled: boolean;
  rls_forced: boolean;
  public_grants: string[];
  app_role_grants: string[];
  append_only_verified: boolean;
}

export interface AdminAuditLedgerInventoryItem {
  ledger_scope: AuditLedgerScope;
  department_id?: string | null;
  department_code?: string | null;
  department_name?: string | null;
  total_blocks: number;
  latest_block_index?: number | null;
  latest_ledger_hash?: string | null;
  latest_created_at?: string | null;
  recent_status: ModernLedgerStatus | string;
  legacy_seed_blocks_in_sample: number;
  modern_verified_blocks_in_sample: number;
  anomaly_blocks_in_sample: number;
}

export interface AdminAuditLedgersResponse {
  institution_ledger: AdminAuditLedgerInventoryItem;
  department_ledgers: AdminAuditLedgerInventoryItem[];
  privilege_posture: AdminAuditTablePrivilegeReport[];
  total_ledgers: number;
  total_blocks_across_ledgers: number;
  biometric_consent_excluded: boolean;
}

export interface AdminAuditVerifyRequest {
  target_scope: LedgerVerifyTarget;
  department_id?: string | null;
}

export interface AdminAuditVerifyAnomaly {
  block_index: number;
  anomaly_code: string;
  detail: string;
}

export interface AdminAuditVerifyLedgerResult {
  ledger_scope: AuditLedgerScope;
  department_id?: string | null;
  department_code?: string | null;
  department_name?: string | null;
  total_blocks: number;
  legacy_seed_blocks: number;
  modern_blocks: number;
  modern_verified_blocks: number;
  anomaly_blocks: number;
  overall_status: ModernLedgerStatus | string;
  is_integrity_ok: boolean;
  anomalies: AdminAuditVerifyAnomaly[];
}

export interface AdminAuditVerifyResponse {
  verified_at: string;
  target_scope: LedgerVerifyTarget;
  overall_integrity_ok: boolean;
  results: AdminAuditVerifyLedgerResult[];
}

export interface AdminAttendanceOverrideItem {
  id: string;
  department_id: string;
  department_code: string;
  department_name: string;
  attendance_record_id: string;
  student_id: string;
  roll_number: string;
  student_name: string;
  actor_user_id?: string | null;
  actor_name?: string | null;
  actor_email?: string | null;
  old_status: string;
  new_status: string;
  reason: string;
  created_at: string;
}

export interface AdminAttendanceOverridesResponse {
  overrides: AdminAttendanceOverrideItem[];
  total_count: number;
  limit: number;
  next_cursor?: string | null;
  prev_cursor?: string | null;
  has_more: boolean;
  has_prev: boolean;
}


