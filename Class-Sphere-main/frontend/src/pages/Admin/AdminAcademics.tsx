import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import {
  AlertTriangle,
  ArrowRight,
  BookOpen,
  CalendarRange,
  CheckCircle2,
  GraduationCap,
  Layers,
  Pencil,
  Plus,
  Power,
  Search,
  UserCheck,
  Users,
  X,
} from 'lucide-react';
import { adminApi } from '../../services/api';
import { useApiQuery } from '../../hooks/useApiQuery';
import {
  AcademicStatus,
  AdminAcademicBatchSummary,
  AdminFacultyProfileSummary,
  AdminSectionSummary,
  AdminStudentProfileSummary,
  AdminSubjectSummary,
  AdminUnprovisionedUserItem,
} from '../../types';
import { PageHeader } from '../../components/ui/PageHeader';
import { SurfacePanel } from '../../components/ui/SurfacePanel';
import { StatusPill } from '../../components/ui/StatusPill';
import { Button } from '../../components/ui/Button';
import { Input } from '../../components/ui/Input';
import { LoadingState } from '../../components/ui/LoadingState';
import { ErrorState } from '../../components/ui/ErrorState';
import { EmptyState } from '../../components/ui/EmptyState';

type AcademicTab = 'batches' | 'sections' | 'subjects' | 'faculty' | 'students';
type BinaryStatusFilter = 'all' | 'active' | 'inactive';
type StudentStatusFilter = 'all' | AcademicStatus;

interface ParsedApiError {
  code: string | null;
  message: string;
  details: Array<Record<string, unknown>>;
}

function parseApiError(err: unknown, fallback: string): ParsedApiError {
  const axiosErr = err as {
    response?: {
      data?: {
        error?: {
          code?: string;
          message?: string;
          details?: Array<Record<string, unknown>>;
        };
        detail?: string | Array<{ msg?: string }>;
      };
    };
    message?: string;
  };
  const apiErr = axiosErr?.response?.data?.error;
  if (apiErr?.message) {
    return {
      code: apiErr.code || null,
      message: apiErr.message,
      details: Array.isArray(apiErr.details) ? apiErr.details : [],
    };
  }
  const detail = axiosErr?.response?.data?.detail;
  if (typeof detail === 'string') {
    return { code: null, message: detail, details: [] };
  }
  if (Array.isArray(detail) && detail.length > 0 && detail[0]?.msg) {
    return { code: null, message: detail[0].msg, details: [] };
  }
  return { code: null, message: axiosErr?.message || fallback, details: [] };
}

const TAB_ITEMS: Array<{ key: AcademicTab; label: string; icon: React.ComponentType<{ className?: string }> }> = [
  { key: 'batches', label: 'Batches', icon: CalendarRange },
  { key: 'sections', label: 'Sections', icon: Layers },
  { key: 'subjects', label: 'Subjects', icon: BookOpen },
  { key: 'faculty', label: 'Faculty Profiles', icon: UserCheck },
  { key: 'students', label: 'Student Profiles', icon: GraduationCap },
];

export const AdminAcademics: React.FC = () => {
  const [searchParams, setSearchParams] = useSearchParams();
  const initialTabParam = searchParams.get('tab');
  const initialTab: AcademicTab =
    initialTabParam === 'sections' ||
    initialTabParam === 'subjects' ||
    initialTabParam === 'faculty' ||
    initialTabParam === 'students'
      ? initialTabParam
      : 'batches';

  const [activeTab, setActiveTab] = useState<AcademicTab>(initialTab);
  const [deptFilter, setDeptFilter] = useState<string>(searchParams.get('departmentId') || '');
  const [searchInput, setSearchInput] = useState('');
  const [debouncedSearch, setDebouncedSearch] = useState('');
  const [binaryStatusFilter, setBinaryStatusFilter] = useState<BinaryStatusFilter>('all');
  const [studentStatusFilter, setStudentStatusFilter] = useState<StudentStatusFilter>('all');

  const [banner, setBanner] = useState<{ type: 'success' | 'info' | 'error'; text: string } | null>(null);

  useEffect(() => {
    const t = setTimeout(() => setDebouncedSearch(searchInput), 220);
    return () => clearTimeout(t);
  }, [searchInput]);

  // Departments baseline (for active dept selectors)
  const { data: deptListData } = useApiQuery(() => adminApi.listDepartments(), []);
  const allDepartments = deptListData?.departments ?? [];
  const activeDepartments = useMemo(
    () => allDepartments.filter((d) => d.is_active),
    [allDepartments]
  );

  const isActiveParam =
    binaryStatusFilter === 'all' ? undefined : binaryStatusFilter === 'active';

  // Tab Queries
  const batchesQuery = useApiQuery(
    () =>
      adminApi.listBatches({
        department_id: deptFilter || undefined,
        is_active: isActiveParam,
        search: debouncedSearch || undefined,
      }),
    [deptFilter, isActiveParam, debouncedSearch]
  );

  const sectionsQuery = useApiQuery(
    () =>
      adminApi.listSections({
        department_id: deptFilter || undefined,
        is_active: isActiveParam,
        search: debouncedSearch || undefined,
      }),
    [deptFilter, isActiveParam, debouncedSearch]
  );

  const subjectsQuery = useApiQuery(
    () =>
      adminApi.listSubjects({
        department_id: deptFilter || undefined,
        is_active: isActiveParam,
        search: debouncedSearch || undefined,
      }),
    [deptFilter, isActiveParam, debouncedSearch]
  );

  const facultyQuery = useApiQuery(
    () =>
      adminApi.listFacultyProfiles({
        department_id: deptFilter || undefined,
        is_active: isActiveParam,
        search: debouncedSearch || undefined,
      }),
    [deptFilter, isActiveParam, debouncedSearch]
  );

  const studentsQuery = useApiQuery(
    () =>
      adminApi.listStudentProfiles({
        department_id: deptFilter || undefined,
        academic_status: studentStatusFilter === 'all' ? undefined : studentStatusFilter,
        search: debouncedSearch || undefined,
      }),
    [deptFilter, studentStatusFilter, debouncedSearch]
  );

  const refetchAll = useCallback(() => {
    batchesQuery.refetch();
    sectionsQuery.refetch();
    subjectsQuery.refetch();
    facultyQuery.refetch();
    studentsQuery.refetch();
  }, [batchesQuery, sectionsQuery, subjectsQuery, facultyQuery, studentsQuery]);

  // -------------------------------------------------------------------------
  // Modal states
  // -------------------------------------------------------------------------

  // Batch Create / Edit
  const [batchModalMode, setBatchModalMode] = useState<'create' | 'edit' | null>(null);
  const [editingBatch, setEditingBatch] = useState<AdminAcademicBatchSummary | null>(null);
  const [batchDeptId, setBatchDeptId] = useState('');
  const [batchName, setBatchName] = useState('');
  const [batchStartYear, setBatchStartYear] = useState(2026);
  const [batchEndYear, setBatchEndYear] = useState(2030);
  const [batchError, setBatchError] = useState<string | null>(null);
  const [batchSubmitting, setBatchSubmitting] = useState(false);

  // Section Create / Edit
  const [sectionModalMode, setSectionModalMode] = useState<'create' | 'edit' | null>(null);
  const [editingSection, setEditingSection] = useState<AdminSectionSummary | null>(null);
  const [secDeptId, setSecDeptId] = useState('');
  const [secBatchId, setSecBatchId] = useState('');
  const [secName, setSecName] = useState('');
  const [secError, setSecError] = useState<string | null>(null);
  const [secSubmitting, setSecSubmitting] = useState(false);

  // Subject Create / Edit
  const [subjectModalMode, setSubjectModalMode] = useState<'create' | 'edit' | null>(null);
  const [editingSubject, setEditingSubject] = useState<AdminSubjectSummary | null>(null);
  const [subjDeptId, setSubjDeptId] = useState('');
  const [subjCode, setSubjCode] = useState('');
  const [subjName, setSubjName] = useState('');
  const [subjCredits, setSubjCredits] = useState(4);
  const [subjSyllabus, setSubjSyllabus] = useState('2026-V1');
  const [subjError, setSubjError] = useState<string | null>(null);
  const [subjSubmitting, setSubjSubmitting] = useState(false);

  // Status Toggle Confirmation Modal (Batch / Section / Subject / Faculty)
  const [statusConfirmTarget, setStatusConfirmTarget] = useState<{
    kind: 'batch' | 'section' | 'subject' | 'faculty';
    id: string;
    label: string;
    nextActive: boolean;
    warningNote: string;
  } | null>(null);
  const [statusConfirmError, setStatusConfirmError] = useState<string | null>(null);
  const [statusConfirmSubmitting, setStatusConfirmSubmitting] = useState(false);

  // Faculty Provision / Edit
  const [facultyModalMode, setFacultyModalMode] = useState<'create' | 'edit' | null>(null);
  const [editingFaculty, setEditingFaculty] = useState<AdminFacultyProfileSummary | null>(null);
  const [facDeptId, setFacDeptId] = useState('');
  const [facUserId, setFacUserId] = useState('');
  const [facEmpCode, setFacEmpCode] = useState('');
  const [facDesignation, setFacDesignation] = useState('');
  const [facMaxHours, setFacMaxHours] = useState(16);
  const [facError, setFacError] = useState<string | null>(null);
  const [facSubmitting, setFacSubmitting] = useState(false);
  const [unprovFacultyUsers, setUnprovFacultyUsers] = useState<AdminUnprovisionedUserItem[]>([]);

  // Student Provision / Edit & Safeguarded Transfer
  const [studentModalMode, setStudentModalMode] = useState<'create' | 'edit' | null>(null);
  const [editingStudent, setEditingStudent] = useState<AdminStudentProfileSummary | null>(null);
  const [stuDeptId, setStuDeptId] = useState('');
  const [stuUserId, setStuUserId] = useState('');
  const [stuSectionId, setStuSectionId] = useState('');
  const [stuRollNo, setStuRollNo] = useState('');
  const [stuEnrollNo, setStuEnrollNo] = useState('');
  const [stuAcademicStatus, setStuAcademicStatus] = useState<AcademicStatus>('ACTIVE');
  const [stuError, setStuError] = useState<string | null>(null);
  const [stuSubmitting, setStuSubmitting] = useState(false);
  const [unprovStudentUsers, setUnprovStudentUsers] = useState<AdminUnprovisionedUserItem[]>([]);
  const [pendingConfirmation, setPendingConfirmation] = useState<{
    kind: 'transfer' | 'roll';
    message: string;
    consequences: string[];
  } | null>(null);

  const loadUnprovisionedForDept = useCallback(
    async (deptId: string, role: 'FACULTY' | 'STUDENT', preferredUid?: string) => {
      if (!deptId) return;
      try {
        const res = await adminApi.listUnprovisionedUsers({
          department_id: deptId,
          role,
        });
        if (role === 'FACULTY') {
          setUnprovFacultyUsers(res.users);
          if (preferredUid && res.users.some((u) => u.user_id === preferredUid)) {
            setFacUserId(preferredUid);
          } else {
            setFacUserId(res.users[0]?.user_id ?? '');
          }
        } else {
          setUnprovStudentUsers(res.users);
          if (preferredUid && res.users.some((u) => u.user_id === preferredUid)) {
            setStuUserId(preferredUid);
          } else {
            setStuUserId(res.users[0]?.user_id ?? '');
          }
        }
      } catch {
        if (role === 'FACULTY') setUnprovFacultyUsers([]);
        else setUnprovStudentUsers([]);
      }
    },
    []
  );

  // Auto-open provisioning modal if deep-linked from /admin/users (?tab=faculty|students&departmentId=...&userId=...)
  useEffect(() => {
    const deepTab = searchParams.get('tab');
    const deepDept = searchParams.get('departmentId') || '';
    const deepUser = searchParams.get('userId') || '';
    if (!deepUser || !deepDept || allDepartments.length === 0) return;

    if (deepTab === 'faculty') {
      setActiveTab('faculty');
      setDeptFilter(deepDept);
      setFacultyModalMode('create');
      setEditingFaculty(null);
      setFacDeptId(deepDept);
      setFacEmpCode('');
      setFacDesignation('Assistant Professor');
      setFacMaxHours(16);
      setFacError(null);
      void loadUnprovisionedForDept(deepDept, 'FACULTY', deepUser);
      setSearchParams({ tab: 'faculty', departmentId: deepDept }, { replace: true });
    } else if (deepTab === 'students') {
      setActiveTab('students');
      setDeptFilter(deepDept);
      setStudentModalMode('create');
      setEditingStudent(null);
      setStuDeptId(deepDept);
      setStuRollNo('');
      setStuEnrollNo('');
      setStuAcademicStatus('ACTIVE');
      setPendingConfirmation(null);
      setStuError(null);
      void loadUnprovisionedForDept(deepDept, 'STUDENT', deepUser);
      setSearchParams({ tab: 'students', departmentId: deepDept }, { replace: true });
    }
  }, [searchParams, allDepartments.length, loadUnprovisionedForDept, setSearchParams]);

  const activeSectionsForStuDept = useMemo(() => {
    const list = sectionsQuery.data?.sections ?? [];
    const targetDept = studentModalMode === 'edit' && editingStudent ? editingStudent.department_id : stuDeptId;
    return list.filter((s) => s.department_id === targetDept && s.is_active && s.batch_is_active);
  }, [sectionsQuery.data, stuDeptId, studentModalMode, editingStudent]);

  useEffect(() => {
    if (studentModalMode === 'create' && stuDeptId && !stuSectionId) {
      const firstActive = (sectionsQuery.data?.sections ?? []).find(
        (s) => s.department_id === stuDeptId && s.is_active && s.batch_is_active
      );
      if (firstActive) setStuSectionId(firstActive.id);
    }
  }, [studentModalMode, stuDeptId, stuSectionId, sectionsQuery.data]);

  const activeBatchesForSecDept = useMemo(() => {
    return (batchesQuery.data?.batches ?? []).filter(
      (b) => b.department_id === secDeptId && b.is_active
    );
  }, [batchesQuery.data, secDeptId]);

  const handleTabChange = (tab: AcademicTab) => {
    setActiveTab(tab);
    setBanner(null);
  };

  // -------------------------------------------------------------------------
  // Handlers: Batches, Sections, Subjects
  // -------------------------------------------------------------------------

  const openCreateBatch = () => {
    const defaultDept = deptFilter || activeDepartments[0]?.id || '';
    setBatchModalMode('create');
    setEditingBatch(null);
    setBatchDeptId(defaultDept);
    setBatchName('');
    setBatchStartYear(2026);
    setBatchEndYear(2030);
    setBatchError(null);
  };

  const openEditBatch = (batch: AdminAcademicBatchSummary) => {
    setBatchModalMode('edit');
    setEditingBatch(batch);
    setBatchDeptId(batch.department_id);
    setBatchName(batch.name);
    setBatchStartYear(batch.start_year);
    setBatchEndYear(batch.end_year);
    setBatchError(null);
  };

  const handleBatchSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBatchError(null);
    if (batchEndYear < batchStartYear) {
      setBatchError('End year must be greater than or equal to start year.');
      return;
    }
    setBatchSubmitting(true);
    try {
      if (batchModalMode === 'create') {
        const res = await adminApi.createBatch({
          department_id: batchDeptId,
          name: batchName.trim(),
          start_year: batchStartYear,
          end_year: batchEndYear,
          is_active: true,
        });
        setBatchModalMode(null);
        setBanner({
          type: 'success',
          text: `Batch "${res.name}" (${res.department_code}) created (audit block #${res.audit_block_index ?? '-'}).`,
        });
      } else if (editingBatch) {
        const res = await adminApi.updateBatch(editingBatch.id, {
          name: batchName.trim(),
          start_year: batchStartYear,
          end_year: batchEndYear,
        });
        setBatchModalMode(null);
        setBanner({
          type: res.audit_recorded ? 'success' : 'info',
          text: res.audit_recorded
            ? `Batch "${res.name}" updated (audit block #${res.audit_block_index ?? '-'}).`
            : `No changes detected for batch "${res.name}".`,
        });
      }
      refetchAll();
    } catch (err) {
      setBatchError(parseApiError(err, 'Unable to save batch.').message);
    } finally {
      setBatchSubmitting(false);
    }
  };

  const openCreateSection = () => {
    const defaultDept = deptFilter || activeDepartments[0]?.id || '';
    const firstBatch = (batchesQuery.data?.batches ?? []).find(
      (b) => b.department_id === defaultDept && b.is_active
    );
    setSectionModalMode('create');
    setEditingSection(null);
    setSecDeptId(defaultDept);
    setSecBatchId(firstBatch?.id || '');
    setSecName('');
    setSecError(null);
  };

  const openEditSection = (sec: AdminSectionSummary) => {
    setSectionModalMode('edit');
    setEditingSection(sec);
    setSecDeptId(sec.department_id);
    setSecBatchId(sec.batch_id);
    setSecName(sec.name);
    setSecError(null);
  };

  const handleSectionSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setSecError(null);
    setSecSubmitting(true);
    try {
      if (sectionModalMode === 'create') {
        const res = await adminApi.createSection({
          department_id: secDeptId,
          batch_id: secBatchId,
          name: secName.trim(),
          is_active: true,
        });
        setSectionModalMode(null);
        setBanner({
          type: 'success',
          text: `Section "${res.name}" created under ${res.batch_name} (audit block #${res.audit_block_index ?? '-'}).`,
        });
      } else if (editingSection) {
        const res = await adminApi.updateSection(editingSection.id, {
          name: secName.trim(),
        });
        setSectionModalMode(null);
        setBanner({
          type: res.audit_recorded ? 'success' : 'info',
          text: res.audit_recorded
            ? `Section "${res.name}" updated (audit block #${res.audit_block_index ?? '-'}).`
            : `No changes detected for section "${res.name}".`,
        });
      }
      refetchAll();
    } catch (err) {
      setSecError(parseApiError(err, 'Unable to save section.').message);
    } finally {
      setSecSubmitting(false);
    }
  };

  const openCreateSubject = () => {
    const defaultDept = deptFilter || activeDepartments[0]?.id || '';
    setSubjectModalMode('create');
    setEditingSubject(null);
    setSubjDeptId(defaultDept);
    setSubjCode('');
    setSubjName('');
    setSubjCredits(4);
    setSubjSyllabus('2026-V1');
    setSubjError(null);
  };

  const openEditSubject = (sub: AdminSubjectSummary) => {
    setSubjectModalMode('edit');
    setEditingSubject(sub);
    setSubjDeptId(sub.department_id);
    setSubjCode(sub.code);
    setSubjName(sub.name);
    setSubjCredits(sub.credits);
    setSubjSyllabus(sub.syllabus_version);
    setSubjError(null);
  };

  const handleSubjectSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setSubjError(null);
    setSubjSubmitting(true);
    try {
      if (subjectModalMode === 'create') {
        const res = await adminApi.createSubject({
          department_id: subjDeptId,
          code: subjCode.trim().toUpperCase(),
          name: subjName.trim(),
          credits: subjCredits,
          syllabus_version: subjSyllabus.trim(),
          is_active: true,
        });
        setSubjectModalMode(null);
        setBanner({
          type: 'success',
          text: `Subject "${res.code} · ${res.name}" created (audit block #${res.audit_block_index ?? '-'}).`,
        });
      } else if (editingSubject) {
        const res = await adminApi.updateSubject(editingSubject.id, {
          code: subjCode.trim().toUpperCase(),
          name: subjName.trim(),
          credits: subjCredits,
          syllabus_version: subjSyllabus.trim(),
        });
        setSubjectModalMode(null);
        setBanner({
          type: res.audit_recorded ? 'success' : 'info',
          text: res.audit_recorded
            ? `Subject "${res.code}" updated (audit block #${res.audit_block_index ?? '-'}).`
            : `No changes detected for subject "${res.code}".`,
        });
      }
      refetchAll();
    } catch (err) {
      setSubjError(parseApiError(err, 'Unable to save subject.').message);
    } finally {
      setSubjSubmitting(false);
    }
  };

  // Status Toggle Handler
  const handleStatusConfirm = async () => {
    if (!statusConfirmTarget) return;
    setStatusConfirmError(null);
    setStatusConfirmSubmitting(true);
    try {
      const { kind, id, nextActive } = statusConfirmTarget;
      let blockIdx: number | null = null;
      if (kind === 'batch') {
        const res = await adminApi.updateBatch(id, { is_active: nextActive });
        blockIdx = res.audit_block_index;
      } else if (kind === 'section') {
        const res = await adminApi.updateSection(id, { is_active: nextActive });
        blockIdx = res.audit_block_index;
      } else if (kind === 'subject') {
        const res = await adminApi.updateSubject(id, { is_active: nextActive });
        blockIdx = res.audit_block_index;
      } else {
        const res = await adminApi.updateFacultyProfile(id, { is_active: nextActive });
        blockIdx = res.audit_block_index;
      }
      setStatusConfirmTarget(null);
      setBanner({
        type: 'success',
        text: `${statusConfirmTarget.label} ${nextActive ? 'activated' : 'deactivated'} (audit block #${blockIdx ?? '-'}).`,
      });
      refetchAll();
    } catch (err) {
      setStatusConfirmError(parseApiError(err, 'Status update blocked by dependency checks.').message);
    } finally {
      setStatusConfirmSubmitting(false);
    }
  };

  // -------------------------------------------------------------------------
  // Handlers: Faculty & Student Provisioning
  // -------------------------------------------------------------------------

  const openCreateFaculty = () => {
    const defaultDept = deptFilter || activeDepartments[0]?.id || '';
    setFacultyModalMode('create');
    setEditingFaculty(null);
    setFacDeptId(defaultDept);
    setFacUserId('');
    setFacEmpCode('');
    setFacDesignation('Assistant Professor');
    setFacMaxHours(16);
    setFacError(null);
    if (defaultDept) void loadUnprovisionedForDept(defaultDept, 'FACULTY');
  };

  const openEditFaculty = (fac: AdminFacultyProfileSummary) => {
    setFacultyModalMode('edit');
    setEditingFaculty(fac);
    setFacDeptId(fac.department_id);
    setFacUserId(fac.user_id);
    setFacEmpCode(fac.employee_code);
    setFacDesignation(fac.designation);
    setFacMaxHours(fac.max_weekly_hours);
    setFacError(null);
  };

  const handleFacultySubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setFacError(null);
    setFacSubmitting(true);
    try {
      if (facultyModalMode === 'create') {
        const res = await adminApi.createFacultyProfile({
          department_id: facDeptId,
          user_id: facUserId,
          employee_code: facEmpCode.trim().toUpperCase(),
          designation: facDesignation.trim(),
          max_weekly_hours: facMaxHours,
          is_active: true,
        });
        setFacultyModalMode(null);
        setBanner({
          type: 'success',
          text: `Faculty profile provisioned for ${res.full_name} (${res.employee_code}, audit block #${res.audit_block_index ?? '-'}).`,
        });
      } else if (editingFaculty) {
        const res = await adminApi.updateFacultyProfile(editingFaculty.id, {
          employee_code: facEmpCode.trim().toUpperCase(),
          designation: facDesignation.trim(),
          max_weekly_hours: facMaxHours,
        });
        setFacultyModalMode(null);
        setBanner({
          type: res.audit_recorded ? 'success' : 'info',
          text: res.audit_recorded
            ? `Faculty profile for ${res.full_name} updated (audit block #${res.audit_block_index ?? '-'}).`
            : `No changes detected for ${res.full_name}.`,
        });
      }
      refetchAll();
    } catch (err) {
      setFacError(parseApiError(err, 'Unable to save faculty profile.').message);
    } finally {
      setFacSubmitting(false);
    }
  };

  const openCreateStudent = () => {
    const defaultDept = deptFilter || activeDepartments[0]?.id || '';
    const defaultSec = (sectionsQuery.data?.sections ?? []).find(
      (s) => s.department_id === defaultDept && s.is_active && s.batch_is_active
    );
    setStudentModalMode('create');
    setEditingStudent(null);
    setStuDeptId(defaultDept);
    setStuUserId('');
    setStuSectionId(defaultSec?.id || '');
    setStuRollNo('');
    setStuEnrollNo('');
    setStuAcademicStatus('ACTIVE');
    setPendingConfirmation(null);
    setStuError(null);
    if (defaultDept) void loadUnprovisionedForDept(defaultDept, 'STUDENT');
  };

  const openEditStudent = (stu: AdminStudentProfileSummary) => {
    setStudentModalMode('edit');
    setEditingStudent(stu);
    setStuDeptId(stu.department_id);
    setStuUserId(stu.user_id);
    setStuSectionId(stu.section_id);
    setStuRollNo(stu.roll_number);
    setStuEnrollNo(stu.enrollment_number);
    setStuAcademicStatus(stu.academic_status);
    setPendingConfirmation(null);
    setStuError(null);
  };

  const submitStudentEdit = async (confirmTransfer = false, confirmRoll = false) => {
    if (!editingStudent) return;
    setStuError(null);
    setStuSubmitting(true);
    try {
      const res = await adminApi.updateStudentProfile(editingStudent.id, {
        section_id: stuSectionId,
        roll_number: stuRollNo.trim().toUpperCase(),
        enrollment_number: stuEnrollNo.trim().toUpperCase(),
        academic_status: stuAcademicStatus,
        confirm_section_transfer: confirmTransfer,
        confirm_roll_number_change: confirmRoll,
      });
      setStudentModalMode(null);
      setPendingConfirmation(null);
      setBanner({
        type: res.audit_recorded ? 'success' : 'info',
        text: res.audit_recorded
          ? `Student profile for ${res.full_name} updated (${res.section_name} · ${res.roll_number}, audit block #${res.audit_block_index ?? '-'}).`
          : `No changes detected for ${res.full_name}.`,
      });
      refetchAll();
    } catch (err) {
      const parsed = parseApiError(err, 'Unable to update student profile.');
      if (parsed.code === 'SECTION_TRANSFER_CONFIRMATION_REQUIRED') {
        const d = parsed.details[0] || {};
        const cons = Array.isArray(d.consequences)
          ? (d.consequences as string[])
          : [
              'Historical attendance records and disputes remain preserved.',
              'Class Companion and schedule switch to the target section immediately.',
              'Seat-marker ordering recalculates in source and target sections.',
            ];
        setPendingConfirmation({
          kind: 'transfer',
          message: parsed.message,
          consequences: cons,
        });
      } else if (parsed.code === 'ROLL_NUMBER_TELEMETRY_CONFIRMATION_REQUIRED') {
        const d = parsed.details[0] || {};
        setPendingConfirmation({
          kind: 'roll',
          message: parsed.message,
          consequences: [
            `Activity telemetry events in section: ${String(d.activity_events_count ?? 'unknown')}`,
            `Alphabetical seat index shift: ${String(d.old_seat_index ?? '?')} -> ${String(d.new_seat_index ?? '?')}`,
            'Historical desk telemetry attribution recalculates when roll numbers change.',
          ],
        });
      } else {
        setStuError(parsed.message);
      }
    } finally {
      setStuSubmitting(false);
    }
  };

  const handleStudentSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (studentModalMode === 'edit') {
      await submitStudentEdit(false, false);
      return;
    }
    setStuError(null);
    setStuSubmitting(true);
    try {
      const res = await adminApi.createStudentProfile({
        department_id: stuDeptId,
        user_id: stuUserId,
        section_id: stuSectionId,
        roll_number: stuRollNo.trim().toUpperCase(),
        enrollment_number: stuEnrollNo.trim().toUpperCase(),
        academic_status: stuAcademicStatus,
      });
      setStudentModalMode(null);
      setBanner({
        type: 'success',
        text: `Student profile provisioned for ${res.full_name} in ${res.section_name} (audit block #${res.audit_block_index ?? '-'}).`,
      });
      refetchAll();
    } catch (err) {
      setStuError(parseApiError(err, 'Unable to provision student profile.').message);
    } finally {
      setStuSubmitting(false);
    }
  };

  // -------------------------------------------------------------------------
  // Render Helpers
  // -------------------------------------------------------------------------

  const primaryCta = () => {
    if (activeTab === 'batches') return { label: 'New Batch', onClick: openCreateBatch };
    if (activeTab === 'sections') return { label: 'New Section', onClick: openCreateSection };
    if (activeTab === 'subjects') return { label: 'New Subject', onClick: openCreateSubject };
    if (activeTab === 'faculty') return { label: 'Provision Faculty', onClick: openCreateFaculty };
    return { label: 'Provision Student', onClick: openCreateStudent };
  };

  const cta = primaryCta();

  return (
    <div className="space-y-6 animate-in fade-in duration-200">
      <PageHeader
        eyebrow="Institution Administration · Academics"
        title="Academic Management"
        description="Configure academic batches, student sections, subjects, and linked student/faculty profiles across departments."
        badge={<StatusPill variant="info" label="RLS Scoped" />}
        actions={
          <Button
            variant="primary"
            size="sm"
            leftIcon={<Plus className="w-4 h-4" />}
            onClick={cta.onClick}
          >
            {cta.label}
          </Button>
        }
      />

      {/* Decoupled Layer Callout */}
      <SurfacePanel variant="deep" className="p-4 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
        <div className="flex items-start gap-3">
          <div className="w-8 h-8 rounded-lg bg-teal/10 border border-teal/20 text-teal flex items-center justify-center shrink-0 mt-0.5">
            <Users className="w-4 h-4" />
          </div>
          <div className="text-xs text-text-secondary space-y-0.5">
            <p className="font-semibold text-text-primary">
              Account Identities vs. Academic Profiles
            </p>
            <p>
              Core user accounts &amp; RBAC roles are created in{' '}
              <Link to="/admin/users" className="font-semibold text-teal hover:underline">
                Users &amp; Roles
              </Link>
              . Provision Faculty and Student profiles here to bind them to cohorts, roll numbers, and live portal workflows (HODs manage timetable slots separately).
            </p>
          </div>
        </div>
        <Link
          to="/admin/users"
          className="inline-flex items-center gap-1.5 text-xs font-semibold text-teal hover:underline shrink-0"
        >
          <span>Open Users &amp; Roles</span>
          <ArrowRight className="w-3.5 h-3.5" />
        </Link>
      </SurfacePanel>

      {banner && (
        <div
          role="status"
          className={`flex items-center justify-between gap-3 p-3.5 rounded-xl border text-xs ${
            banner.type === 'success'
              ? 'bg-emerald-500/10 border-emerald-500/30 text-emerald-800'
              : banner.type === 'error'
              ? 'bg-rose-500/10 border-rose-500/30 text-rose-800'
              : 'bg-teal/10 border-teal/30 text-text-primary'
          }`}
        >
          <div className="flex items-center gap-2">
            <CheckCircle2 className="w-4 h-4 shrink-0" />
            <span>{banner.text}</span>
          </div>
          <button
            type="button"
            onClick={() => setBanner(null)}
            className="p-1 rounded hover:bg-black/5 focus-ring"
            aria-label="Dismiss notification"
          >
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      )}

      {/* KPI Strip */}
      <div className="grid grid-cols-2 sm:grid-cols-5 gap-3">
        <SurfacePanel variant="deep" className="p-4">
          <span className="text-[11px] font-mono uppercase text-text-muted block">Batches</span>
          <span className="text-xl font-bold font-mono text-text-primary mt-1 block">
            {batchesQuery.data?.active_count ?? 0}{' '}
            <span className="text-xs font-normal text-text-muted">/ {batchesQuery.data?.total_count ?? 0}</span>
          </span>
        </SurfacePanel>
        <SurfacePanel variant="deep" className="p-4">
          <span className="text-[11px] font-mono uppercase text-text-muted block">Sections</span>
          <span className="text-xl font-bold font-mono text-text-primary mt-1 block">
            {sectionsQuery.data?.active_count ?? 0}{' '}
            <span className="text-xs font-normal text-text-muted">/ {sectionsQuery.data?.total_count ?? 0}</span>
          </span>
        </SurfacePanel>
        <SurfacePanel variant="deep" className="p-4">
          <span className="text-[11px] font-mono uppercase text-text-muted block">Subjects</span>
          <span className="text-xl font-bold font-mono text-text-primary mt-1 block">
            {subjectsQuery.data?.active_count ?? 0}{' '}
            <span className="text-xs font-normal text-text-muted">/ {subjectsQuery.data?.total_count ?? 0}</span>
          </span>
        </SurfacePanel>
        <SurfacePanel variant="deep" className="p-4">
          <span className="text-[11px] font-mono uppercase text-text-muted block">Faculty Profiles</span>
          <span className="text-xl font-bold font-mono text-text-primary mt-1 block">
            {facultyQuery.data?.active_count ?? 0}{' '}
            <span className="text-xs font-normal text-text-muted">/ {facultyQuery.data?.total_count ?? 0}</span>
          </span>
        </SurfacePanel>
        <SurfacePanel variant="deep" className="p-4 col-span-2 sm:col-span-1">
          <span className="text-[11px] font-mono uppercase text-text-muted block">Student Profiles</span>
          <span className="text-xl font-bold font-mono text-text-primary mt-1 block">
            {studentsQuery.data?.active_count ?? 0}{' '}
            <span className="text-xs font-normal text-text-muted">/ {studentsQuery.data?.total_count ?? 0}</span>
          </span>
        </SurfacePanel>
      </div>

      {/* Navigation Tabs */}
      <div
        role="tablist"
        aria-label="Academic management sections"
        className="flex flex-wrap gap-2 p-1.5 rounded-2xl bg-surface-deep border border-glass-border"
      >
        {TAB_ITEMS.map(({ key, label, icon: Icon }) => {
          const active = activeTab === key;
          return (
            <button
              key={key}
              type="button"
              role="tab"
              aria-selected={active}
              onClick={() => handleTabChange(key)}
              className={`flex items-center gap-2 px-4 py-2.5 rounded-xl text-xs font-semibold transition-all focus-ring ${
                active
                  ? 'bg-teal text-white shadow-sm'
                  : 'text-text-secondary hover:text-text-primary hover:bg-surface-raised'
              }`}
            >
              <Icon className="w-4 h-4" />
              <span>{label}</span>
            </button>
          );
        })}
      </div>

      {/* Filter Toolbar */}
      <SurfacePanel variant="deep" className="p-4">
        <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-3">
          <div className="flex flex-col sm:flex-row gap-3 flex-1">
            <div className="w-full sm:max-w-xs">
              <Input
                aria-label="Search academic records"
                placeholder="Search by name, code, email, or roll #..."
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

            <select
              aria-label="Filter by department"
              value={deptFilter}
              onChange={(e) => setDeptFilter(e.target.value)}
              className="h-11 min-h-[44px] bg-surface-raised text-text-primary text-xs rounded-xl border border-input-border px-3 focus-ring"
            >
              <option value="">All Departments</option>
              {allDepartments.map((d) => (
                <option key={d.id} value={d.id}>
                  {d.code} — {d.name}
                  {!d.is_active ? ' (Inactive)' : ''}
                </option>
              ))}
            </select>
          </div>

          {activeTab === 'students' ? (
            <div
              className="flex flex-wrap sm:flex-nowrap items-center gap-1 p-1 rounded-xl bg-surface-raised border border-glass-border w-full sm:w-fit max-w-full"
              role="group"
              aria-label="Filter students by academic status"
            >
              {(
                [
                  { key: 'all', label: `All (${studentsQuery.data?.total_count ?? 0})` },
                  { key: 'ACTIVE', label: `Active (${studentsQuery.data?.active_count ?? 0})` },
                  { key: 'SUSPENDED', label: `Suspended (${studentsQuery.data?.suspended_count ?? 0})` },
                  { key: 'ALUMNI', label: `Alumni (${studentsQuery.data?.alumni_count ?? 0})` },
                ] as const
              ).map((opt) => (
                <button
                  key={opt.key}
                  type="button"
                  onClick={() => setStudentStatusFilter(opt.key)}
                  className={`px-3 py-2 rounded-lg text-xs font-medium transition-colors focus-ring ${
                    studentStatusFilter === opt.key
                      ? 'bg-teal text-white font-semibold'
                      : 'text-text-secondary hover:text-text-primary'
                  }`}
                >
                  {opt.label}
                </button>
              ))}
            </div>
          ) : (
            <div
              className="flex flex-wrap sm:flex-nowrap items-center gap-1 p-1 rounded-xl bg-surface-raised border border-glass-border w-full sm:w-fit max-w-full"
              role="group"
              aria-label="Filter by active status"
            >
              {(
                [
                  { key: 'all', label: 'All' },
                  { key: 'active', label: 'Active' },
                  { key: 'inactive', label: 'Inactive' },
                ] as const
              ).map((opt) => (
                <button
                  key={opt.key}
                  type="button"
                  onClick={() => setBinaryStatusFilter(opt.key)}
                  className={`px-3.5 py-2 rounded-lg text-xs font-medium transition-colors focus-ring ${
                    binaryStatusFilter === opt.key
                      ? 'bg-teal text-white font-semibold'
                      : 'text-text-secondary hover:text-text-primary'
                  }`}
                >
                  {opt.label}
                </button>
              ))}
            </div>
          )}
        </div>
      </SurfacePanel>

      {/* ===================================================================== */}
      {/* TAB 1: BATCHES                                                        */}
      {/* ===================================================================== */}
      {activeTab === 'batches' && (
        <>
          {batchesQuery.loading && !batchesQuery.data && <LoadingState label="Loading academic batches..." />}
          {!batchesQuery.loading && batchesQuery.error && (
            <ErrorState message={batchesQuery.error} onRetry={batchesQuery.refetch} />
          )}
          {!batchesQuery.error && batchesQuery.data && batchesQuery.data.batches.length === 0 && (
            <EmptyState
              icon={<CalendarRange className="w-6 h-6" />}
              title="No matching batches"
              description="Create an academic batch for a department before creating sections."
              actionLabel="New Batch"
              onAction={openCreateBatch}
            />
          )}
          {!batchesQuery.error && (batchesQuery.data?.batches.length ?? 0) > 0 && (
            <div className="space-y-3">
              <SurfacePanel variant="deep" className="hidden md:block overflow-hidden">
                <div className="overflow-x-auto">
                  <table className="w-full text-left border-collapse">
                    <thead>
                      <tr className="border-b border-glass-border bg-surface-raised/60 text-[11px] font-mono uppercase tracking-wider text-text-muted">
                        <th className="py-3.5 px-5">Department</th>
                        <th className="py-3.5 px-4">Batch Name</th>
                        <th className="py-3.5 px-4">Years</th>
                        <th className="py-3.5 px-4">Sections</th>
                        <th className="py-3.5 px-4">Active Students</th>
                        <th className="py-3.5 px-4">Status</th>
                        <th className="py-3.5 px-5 text-right">Actions</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-glass-border text-xs">
                      {batchesQuery.data!.batches.map((b) => (
                        <tr key={b.id} className="hover:bg-surface-raised/50">
                          <td className="py-3.5 px-5 font-mono font-semibold text-teal">
                            {b.department_code}
                          </td>
                          <td className="py-3.5 px-4 font-semibold text-text-primary">{b.name}</td>
                          <td className="py-3.5 px-4 font-mono text-text-secondary">
                            {b.start_year}–{b.end_year}
                          </td>
                          <td className="py-3.5 px-4 font-mono">
                            {b.active_sections_count} / {b.sections_count}
                          </td>
                          <td className="py-3.5 px-4 font-mono">
                            {b.active_students_count} / {b.students_count}
                          </td>
                          <td className="py-3.5 px-4">
                            <StatusPill
                              variant={b.is_active ? 'present' : 'absent'}
                              label={b.is_active ? 'Active' : 'Inactive'}
                            />
                          </td>
                          <td className="py-3.5 px-5 text-right space-x-2">
                            <Button
                              variant="secondary"
                              size="sm"
                              leftIcon={<Pencil className="w-3.5 h-3.5" />}
                              onClick={() => openEditBatch(b)}
                            >
                              Edit
                            </Button>
                            <Button
                              variant={b.is_active ? 'danger' : 'primary'}
                              size="sm"
                              leftIcon={<Power className="w-3.5 h-3.5" />}
                              onClick={() => {
                                setStatusConfirmError(null);
                                setStatusConfirmTarget({
                                  kind: 'batch',
                                  id: b.id,
                                  label: `Batch "${b.name}"`,
                                  nextActive: !b.is_active,
                                  warningNote: b.is_active
                                    ? `Deactivation requires zero active sections (${b.active_sections_count} active) and zero active students (${b.active_students_count} active).`
                                    : 'Reactivating allows new sections inside this batch.',
                                });
                              }}
                            >
                              {b.is_active ? 'Deactivate' : 'Activate'}
                            </Button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </SurfacePanel>

              <div className="md:hidden space-y-3">
                {batchesQuery.data!.batches.map((b) => (
                  <SurfacePanel key={b.id} variant="deep" className="p-4 space-y-3">
                    <div className="flex items-start justify-between gap-2">
                      <div>
                        <span className="text-[11px] font-mono font-semibold text-teal">{b.department_code}</span>
                        <h3 className="text-sm font-bold text-text-primary">{b.name}</h3>
                        <p className="text-xs font-mono text-text-muted">{b.start_year}–{b.end_year}</p>
                      </div>
                      <StatusPill
                        variant={b.is_active ? 'present' : 'absent'}
                        label={b.is_active ? 'Active' : 'Inactive'}
                      />
                    </div>
                    <div className="text-xs text-text-secondary font-mono flex gap-4">
                      <span>Sections: {b.active_sections_count}/{b.sections_count}</span>
                      <span>Students: {b.active_students_count}/{b.students_count}</span>
                    </div>
                    <div className="flex gap-2">
                      <Button variant="secondary" size="sm" className="flex-1" onClick={() => openEditBatch(b)}>
                        Edit
                      </Button>
                      <Button
                        variant={b.is_active ? 'danger' : 'primary'}
                        size="sm"
                        className="flex-1"
                        onClick={() => {
                          setStatusConfirmError(null);
                          setStatusConfirmTarget({
                            kind: 'batch',
                            id: b.id,
                            label: `Batch "${b.name}"`,
                            nextActive: !b.is_active,
                            warningNote: b.is_active
                              ? `Active sections: ${b.active_sections_count}, Active students: ${b.active_students_count}.`
                              : 'Reactivating allows new sections inside this batch.',
                          });
                        }}
                      >
                        {b.is_active ? 'Deactivate' : 'Activate'}
                      </Button>
                    </div>
                  </SurfacePanel>
                ))}
              </div>
            </div>
          )}
        </>
      )}

      {/* ===================================================================== */}
      {/* TAB 2: SECTIONS                                                       */}
      {/* ===================================================================== */}
      {activeTab === 'sections' && (
        <>
          {sectionsQuery.loading && !sectionsQuery.data && <LoadingState label="Loading sections..." />}
          {!sectionsQuery.loading && sectionsQuery.error && (
            <ErrorState message={sectionsQuery.error} onRetry={sectionsQuery.refetch} />
          )}
          {!sectionsQuery.error && sectionsQuery.data && sectionsQuery.data.sections.length === 0 && (
            <EmptyState
              icon={<Layers className="w-6 h-6" />}
              title="No matching sections"
              description="Create sections inside an active batch to enroll students and schedule classes."
              actionLabel="New Section"
              onAction={openCreateSection}
            />
          )}
          {!sectionsQuery.error && (sectionsQuery.data?.sections.length ?? 0) > 0 && (
            <div className="space-y-3">
              <SurfacePanel variant="deep" className="hidden md:block overflow-hidden">
                <div className="overflow-x-auto">
                  <table className="w-full text-left border-collapse">
                    <thead>
                      <tr className="border-b border-glass-border bg-surface-raised/60 text-[11px] font-mono uppercase tracking-wider text-text-muted">
                        <th className="py-3.5 px-5">Department</th>
                        <th className="py-3.5 px-4">Batch</th>
                        <th className="py-3.5 px-4">Section</th>
                        <th className="py-3.5 px-4">Active Students</th>
                        <th className="py-3.5 px-4">Live Sessions</th>
                        <th className="py-3.5 px-4">Status</th>
                        <th className="py-3.5 px-5 text-right">Actions</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-glass-border text-xs">
                      {sectionsQuery.data!.sections.map((s) => (
                        <tr key={s.id} className="hover:bg-surface-raised/50">
                          <td className="py-3.5 px-5 font-mono font-semibold text-teal">{s.department_code}</td>
                          <td className="py-3.5 px-4 text-text-secondary">{s.batch_name}</td>
                          <td className="py-3.5 px-4 font-semibold text-text-primary">{s.name}</td>
                          <td className="py-3.5 px-4 font-mono">
                            {s.active_students_count} / {s.students_count}
                          </td>
                          <td className="py-3.5 px-4 font-mono">{s.in_progress_sessions_count}</td>
                          <td className="py-3.5 px-4">
                            <StatusPill
                              variant={s.is_active ? 'present' : 'absent'}
                              label={s.is_active ? 'Active' : 'Inactive'}
                            />
                          </td>
                          <td className="py-3.5 px-5 text-right space-x-2">
                            <Button
                              variant="secondary"
                              size="sm"
                              leftIcon={<Pencil className="w-3.5 h-3.5" />}
                              onClick={() => openEditSection(s)}
                            >
                              Rename
                            </Button>
                            <Button
                              variant={s.is_active ? 'danger' : 'primary'}
                              size="sm"
                              leftIcon={<Power className="w-3.5 h-3.5" />}
                              onClick={() => {
                                setStatusConfirmError(null);
                                setStatusConfirmTarget({
                                  kind: 'section',
                                  id: s.id,
                                  label: `Section "${s.name}"`,
                                  nextActive: !s.is_active,
                                  warningNote: s.is_active
                                    ? `Deactivation blocks new draft timetable slots while preserving published/historical attendance. Requires 0 active students (${s.active_students_count}) and 0 IN_PROGRESS sessions (${s.in_progress_sessions_count}).`
                                    : 'Reactivating allows student enrollment and HOD draft timetable assignment.',
                                });
                              }}
                            >
                              {s.is_active ? 'Deactivate' : 'Activate'}
                            </Button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </SurfacePanel>

              <div className="md:hidden space-y-3">
                {sectionsQuery.data!.sections.map((s) => (
                  <SurfacePanel key={s.id} variant="deep" className="p-4 space-y-3">
                    <div className="flex items-start justify-between gap-2">
                      <div>
                        <span className="text-[11px] font-mono font-semibold text-teal">
                          {s.department_code} · {s.batch_name}
                        </span>
                        <h3 className="text-sm font-bold text-text-primary">{s.name}</h3>
                      </div>
                      <StatusPill
                        variant={s.is_active ? 'present' : 'absent'}
                        label={s.is_active ? 'Active' : 'Inactive'}
                      />
                    </div>
                    <div className="text-xs font-mono text-text-secondary flex gap-4">
                      <span>Students: {s.active_students_count}/{s.students_count}</span>
                      <span>Live: {s.in_progress_sessions_count}</span>
                    </div>
                    <div className="flex gap-2">
                      <Button variant="secondary" size="sm" className="flex-1" onClick={() => openEditSection(s)}>
                        Rename
                      </Button>
                      <Button
                        variant={s.is_active ? 'danger' : 'primary'}
                        size="sm"
                        className="flex-1"
                        onClick={() => {
                          setStatusConfirmError(null);
                          setStatusConfirmTarget({
                            kind: 'section',
                            id: s.id,
                            label: `Section "${s.name}"`,
                            nextActive: !s.is_active,
                            warningNote: s.is_active
                              ? `Active students: ${s.active_students_count}, Live sessions: ${s.in_progress_sessions_count}.`
                              : 'Reactivating restores draft scheduling & enrollment availability.',
                          });
                        }}
                      >
                        {s.is_active ? 'Deactivate' : 'Activate'}
                      </Button>
                    </div>
                  </SurfacePanel>
                ))}
              </div>
            </div>
          )}
        </>
      )}

      {/* ===================================================================== */}
      {/* TAB 3: SUBJECTS                                                       */}
      {/* ===================================================================== */}
      {activeTab === 'subjects' && (
        <>
          {subjectsQuery.loading && !subjectsQuery.data && <LoadingState label="Loading subjects..." />}
          {!subjectsQuery.loading && subjectsQuery.error && (
            <ErrorState message={subjectsQuery.error} onRetry={subjectsQuery.refetch} />
          )}
          {!subjectsQuery.error && subjectsQuery.data && subjectsQuery.data.subjects.length === 0 && (
            <EmptyState
              icon={<BookOpen className="w-6 h-6" />}
              title="No matching subjects"
              description="Add subjects to make them available in HOD timetable management."
              actionLabel="New Subject"
              onAction={openCreateSubject}
            />
          )}
          {!subjectsQuery.error && (subjectsQuery.data?.subjects.length ?? 0) > 0 && (
            <div className="space-y-3">
              <SurfacePanel variant="deep" className="hidden md:block overflow-hidden">
                <div className="overflow-x-auto">
                  <table className="w-full text-left border-collapse">
                    <thead>
                      <tr className="border-b border-glass-border bg-surface-raised/60 text-[11px] font-mono uppercase tracking-wider text-text-muted">
                        <th className="py-3.5 px-5">Department</th>
                        <th className="py-3.5 px-4">Code</th>
                        <th className="py-3.5 px-4">Subject Name</th>
                        <th className="py-3.5 px-4">Credits</th>
                        <th className="py-3.5 px-4">Syllabus</th>
                        <th className="py-3.5 px-4">Published Slots</th>
                        <th className="py-3.5 px-4">Status</th>
                        <th className="py-3.5 px-5 text-right">Actions</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-glass-border text-xs">
                      {subjectsQuery.data!.subjects.map((sub) => (
                        <tr key={sub.id} className="hover:bg-surface-raised/50">
                          <td className="py-3.5 px-5 font-mono font-semibold text-teal">{sub.department_code}</td>
                          <td className="py-3.5 px-4 font-mono font-semibold text-text-primary">{sub.code}</td>
                          <td className="py-3.5 px-4 text-text-primary">{sub.name}</td>
                          <td className="py-3.5 px-4 font-mono">{sub.credits}</td>
                          <td className="py-3.5 px-4 font-mono text-text-secondary">{sub.syllabus_version}</td>
                          <td className="py-3.5 px-4 font-mono">{sub.published_slots_count}</td>
                          <td className="py-3.5 px-4">
                            <StatusPill
                              variant={sub.is_active ? 'present' : 'absent'}
                              label={sub.is_active ? 'Active' : 'Inactive'}
                            />
                          </td>
                          <td className="py-3.5 px-5 text-right space-x-2">
                            <Button
                              variant="secondary"
                              size="sm"
                              leftIcon={<Pencil className="w-3.5 h-3.5" />}
                              onClick={() => openEditSubject(sub)}
                            >
                              Edit
                            </Button>
                            <Button
                              variant={sub.is_active ? 'danger' : 'primary'}
                              size="sm"
                              leftIcon={<Power className="w-3.5 h-3.5" />}
                              onClick={() => {
                                setStatusConfirmError(null);
                                setStatusConfirmTarget({
                                  kind: 'subject',
                                  id: sub.id,
                                  label: `Subject "${sub.code}"`,
                                  nextActive: !sub.is_active,
                                  warningNote: sub.is_active
                                    ? `Deactivating preserves existing published slots (${sub.published_slots_count}) and attendance logs while blocking new draft timetable slots.`
                                    : 'Reactivating allows new timetable slots to reference this subject.',
                                });
                              }}
                            >
                              {sub.is_active ? 'Deactivate' : 'Activate'}
                            </Button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </SurfacePanel>

              <div className="md:hidden space-y-3">
                {subjectsQuery.data!.subjects.map((sub) => (
                  <SurfacePanel key={sub.id} variant="deep" className="p-4 space-y-3">
                    <div className="flex items-start justify-between gap-2">
                      <div>
                        <span className="text-[11px] font-mono font-semibold text-teal">
                          {sub.department_code} · {sub.code}
                        </span>
                        <h3 className="text-sm font-bold text-text-primary">{sub.name}</h3>
                        <p className="text-xs font-mono text-text-muted">
                          {sub.credits} credits · {sub.syllabus_version}
                        </p>
                      </div>
                      <StatusPill
                        variant={sub.is_active ? 'present' : 'absent'}
                        label={sub.is_active ? 'Active' : 'Inactive'}
                      />
                    </div>
                    <div className="flex gap-2">
                      <Button variant="secondary" size="sm" className="flex-1" onClick={() => openEditSubject(sub)}>
                        Edit
                      </Button>
                      <Button
                        variant={sub.is_active ? 'danger' : 'primary'}
                        size="sm"
                        className="flex-1"
                        onClick={() => {
                          setStatusConfirmError(null);
                          setStatusConfirmTarget({
                            kind: 'subject',
                            id: sub.id,
                            label: `Subject "${sub.code}"`,
                            nextActive: !sub.is_active,
                            warningNote: sub.is_active
                              ? 'Published timetable slots remain intact; new draft slots will reject this subject.'
                              : 'Reactivating allows new timetable assignments.',
                          });
                        }}
                      >
                        {sub.is_active ? 'Deactivate' : 'Activate'}
                      </Button>
                    </div>
                  </SurfacePanel>
                ))}
              </div>
            </div>
          )}
        </>
      )}

      {/* ===================================================================== */}
      {/* TAB 4: FACULTY PROFILES                                               */}
      {/* ===================================================================== */}
      {activeTab === 'faculty' && (
        <>
          {facultyQuery.loading && !facultyQuery.data && <LoadingState label="Loading faculty profiles..." />}
          {!facultyQuery.loading && facultyQuery.error && (
            <ErrorState message={facultyQuery.error} onRetry={facultyQuery.refetch} />
          )}
          {!facultyQuery.error && facultyQuery.data && facultyQuery.data.faculty_profiles.length === 0 && (
            <EmptyState
              icon={<UserCheck className="w-6 h-6" />}
              title="No matching faculty profiles"
              description="Link FACULTY or HOD user accounts to employee codes, designations, and weekly hour caps."
              actionLabel="Provision Faculty"
              onAction={openCreateFaculty}
            />
          )}
          {!facultyQuery.error && (facultyQuery.data?.faculty_profiles.length ?? 0) > 0 && (
            <div className="space-y-3">
              <SurfacePanel variant="deep" className="hidden md:block overflow-hidden">
                <div className="overflow-x-auto">
                  <table className="w-full text-left border-collapse">
                    <thead>
                      <tr className="border-b border-glass-border bg-surface-raised/60 text-[11px] font-mono uppercase tracking-wider text-text-muted">
                        <th className="py-3.5 px-5">Faculty</th>
                        <th className="py-3.5 px-4">Department</th>
                        <th className="py-3.5 px-4">Employee Code</th>
                        <th className="py-3.5 px-4">Designation</th>
                        <th className="py-3.5 px-4">Max Hours/Wk</th>
                        <th className="py-3.5 px-4">Published Slots</th>
                        <th className="py-3.5 px-4">Status</th>
                        <th className="py-3.5 px-5 text-right">Actions</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-glass-border text-xs">
                      {facultyQuery.data!.faculty_profiles.map((fp) => (
                        <tr key={fp.id} className="hover:bg-surface-raised/50">
                          <td className="py-3.5 px-5">
                            <p className="font-semibold text-text-primary">{fp.full_name}</p>
                            <p className="font-mono text-[11px] text-text-muted">{fp.email}</p>
                          </td>
                          <td className="py-3.5 px-4 font-mono font-semibold text-teal">{fp.department_code}</td>
                          <td className="py-3.5 px-4 font-mono font-semibold text-text-primary">{fp.employee_code}</td>
                          <td className="py-3.5 px-4 text-text-secondary">{fp.designation}</td>
                          <td className="py-3.5 px-4 font-mono">{fp.max_weekly_hours}h</td>
                          <td className="py-3.5 px-4 font-mono">{fp.published_slots_count}</td>
                          <td className="py-3.5 px-4">
                            <StatusPill
                              variant={fp.is_active ? 'present' : 'absent'}
                              label={fp.is_active ? 'Active' : 'Inactive'}
                            />
                          </td>
                          <td className="py-3.5 px-5 text-right space-x-2">
                            <Button
                              variant="secondary"
                              size="sm"
                              leftIcon={<Pencil className="w-3.5 h-3.5" />}
                              onClick={() => openEditFaculty(fp)}
                            >
                              Edit
                            </Button>
                            <Button
                              variant={fp.is_active ? 'danger' : 'primary'}
                              size="sm"
                              leftIcon={<Power className="w-3.5 h-3.5" />}
                              onClick={() => {
                                setStatusConfirmError(null);
                                setStatusConfirmTarget({
                                  kind: 'faculty',
                                  id: fp.id,
                                  label: `Faculty "${fp.full_name}"`,
                                  nextActive: !fp.is_active,
                                  warningNote: fp.is_active
                                    ? `Deactivation fails if assigned to an IN_PROGRESS session (${fp.in_progress_sessions_count} active). Historical timetable versions stay intact while new draft slot assignments are blocked.`
                                    : 'Reactivating allows scheduling and live session attendance.',
                                });
                              }}
                            >
                              {fp.is_active ? 'Deactivate' : 'Activate'}
                            </Button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </SurfacePanel>

              <div className="md:hidden space-y-3">
                {facultyQuery.data!.faculty_profiles.map((fp) => (
                  <SurfacePanel key={fp.id} variant="deep" className="p-4 space-y-3">
                    <div className="flex items-start justify-between gap-2">
                      <div>
                        <span className="text-[11px] font-mono font-semibold text-teal">
                          {fp.department_code} · {fp.employee_code}
                        </span>
                        <h3 className="text-sm font-bold text-text-primary">{fp.full_name}</h3>
                        <p className="text-xs text-text-secondary">
                          {fp.designation} · {fp.max_weekly_hours}h/wk
                        </p>
                      </div>
                      <StatusPill
                        variant={fp.is_active ? 'present' : 'absent'}
                        label={fp.is_active ? 'Active' : 'Inactive'}
                      />
                    </div>
                    <div className="flex gap-2">
                      <Button variant="secondary" size="sm" className="flex-1" onClick={() => openEditFaculty(fp)}>
                        Edit
                      </Button>
                      <Button
                        variant={fp.is_active ? 'danger' : 'primary'}
                        size="sm"
                        className="flex-1"
                        onClick={() => {
                          setStatusConfirmError(null);
                          setStatusConfirmTarget({
                            kind: 'faculty',
                            id: fp.id,
                            label: `Faculty "${fp.full_name}"`,
                            nextActive: !fp.is_active,
                            warningNote: fp.is_active
                              ? `In-progress sessions: ${fp.in_progress_sessions_count}.`
                              : 'Reactivating restores timetable & live class eligibility.',
                          });
                        }}
                      >
                        {fp.is_active ? 'Deactivate' : 'Activate'}
                      </Button>
                    </div>
                  </SurfacePanel>
                ))}
              </div>
            </div>
          )}
        </>
      )}

      {/* ===================================================================== */}
      {/* TAB 5: STUDENT PROFILES                                               */}
      {/* ===================================================================== */}
      {activeTab === 'students' && (
        <>
          {studentsQuery.loading && !studentsQuery.data && <LoadingState label="Loading student profiles..." />}
          {!studentsQuery.loading && studentsQuery.error && (
            <ErrorState message={studentsQuery.error} onRetry={studentsQuery.refetch} />
          )}
          {!studentsQuery.error && studentsQuery.data && studentsQuery.data.student_profiles.length === 0 && (
            <EmptyState
              icon={<GraduationCap className="w-6 h-6" />}
              title="No matching student profiles"
              description="Enroll active STUDENT accounts into department sections to unlock their Student Dashboard."
              actionLabel="Provision Student"
              onAction={openCreateStudent}
            />
          )}
          {!studentsQuery.error && (studentsQuery.data?.student_profiles.length ?? 0) > 0 && (
            <div className="space-y-3">
              <SurfacePanel variant="deep" className="hidden md:block overflow-hidden">
                <div className="overflow-x-auto">
                  <table className="w-full text-left border-collapse">
                    <thead>
                      <tr className="border-b border-glass-border bg-surface-raised/60 text-[11px] font-mono uppercase tracking-wider text-text-muted">
                        <th className="py-3.5 px-5">Student</th>
                        <th className="py-3.5 px-4">Department &amp; Section</th>
                        <th className="py-3.5 px-4">Roll #</th>
                        <th className="py-3.5 px-4">Enrollment #</th>
                        <th className="py-3.5 px-4">History</th>
                        <th className="py-3.5 px-4">Status</th>
                        <th className="py-3.5 px-5 text-right">Actions</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-glass-border text-xs">
                      {studentsQuery.data!.student_profiles.map((st) => (
                        <tr key={st.id} className="hover:bg-surface-raised/50">
                          <td className="py-3.5 px-5">
                            <p className="font-semibold text-text-primary">{st.full_name}</p>
                            <p className="font-mono text-[11px] text-text-muted">{st.email}</p>
                          </td>
                          <td className="py-3.5 px-4">
                            <span className="font-mono font-semibold text-teal">{st.department_code}</span>
                            <span className="block text-text-primary font-medium">
                              {st.section_name} · {st.batch_name}
                            </span>
                          </td>
                          <td className="py-3.5 px-4 font-mono font-semibold text-text-primary">{st.roll_number}</td>
                          <td className="py-3.5 px-4 font-mono text-text-secondary">{st.enrollment_number}</td>
                          <td className="py-3.5 px-4 font-mono text-[11px] text-text-muted">
                            {st.attendance_records_count} att · {st.disputes_count} disp
                          </td>
                          <td className="py-3.5 px-4">
                            <StatusPill
                              variant={
                                st.academic_status === 'ACTIVE'
                                  ? 'present'
                                  : st.academic_status === 'SUSPENDED'
                                  ? 'danger'
                                  : 'neutral'
                              }
                              label={st.academic_status}
                            />
                          </td>
                          <td className="py-3.5 px-5 text-right">
                            <Button
                              variant="secondary"
                              size="sm"
                              leftIcon={<Pencil className="w-3.5 h-3.5" />}
                              onClick={() => openEditStudent(st)}
                            >
                              Edit / Transfer
                            </Button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </SurfacePanel>

              <div className="md:hidden space-y-3">
                {studentsQuery.data!.student_profiles.map((st) => (
                  <SurfacePanel key={st.id} variant="deep" className="p-4 space-y-3">
                    <div className="flex items-start justify-between gap-2">
                      <div>
                        <span className="text-[11px] font-mono font-semibold text-teal">
                          {st.department_code} · {st.section_name} · {st.roll_number}
                        </span>
                        <h3 className="text-sm font-bold text-text-primary">{st.full_name}</h3>
                        <p className="text-xs font-mono text-text-muted">{st.enrollment_number}</p>
                      </div>
                      <StatusPill
                        variant={
                          st.academic_status === 'ACTIVE'
                            ? 'present'
                            : st.academic_status === 'SUSPENDED'
                            ? 'danger'
                            : 'neutral'
                        }
                        label={st.academic_status}
                      />
                    </div>
                    <div className="flex items-center justify-between">
                      <span className="text-[11px] font-mono text-text-muted">
                        {st.attendance_records_count} att · {st.disputes_count} disp
                      </span>
                      <Button variant="secondary" size="sm" onClick={() => openEditStudent(st)}>
                        Edit / Transfer
                      </Button>
                    </div>
                  </SurfacePanel>
                ))}
              </div>
            </div>
          )}
        </>
      )}

      {/* ===================================================================== */}
      {/* MODAL: BATCH CREATE / EDIT                                            */}
      {/* ===================================================================== */}
      {batchModalMode && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-slate-900/50 backdrop-blur-sm"
          role="dialog"
          aria-modal="true"
          aria-labelledby="batch-modal-title"
        >
          <SurfacePanel variant="deep" rounded="2xl" className="w-full max-w-md p-6 space-y-5 shadow-glass-dropdown">
            <div className="flex items-center justify-between pb-3 border-b border-glass-border">
              <h2 id="batch-modal-title" className="text-base font-bold text-text-primary">
                {batchModalMode === 'create' ? 'Create Academic Batch' : 'Edit Academic Batch'}
              </h2>
              <button
                type="button"
                onClick={() => setBatchModalMode(null)}
                className="p-1.5 rounded-lg text-text-muted hover:text-text-primary focus-ring"
                aria-label="Close batch dialog"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            {batchError && (
              <div role="alert" className="p-3 rounded-xl bg-rose-500/10 border border-rose-500/25 text-rose-700 text-xs flex gap-2">
                <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
                <span>{batchError}</span>
              </div>
            )}

            <form onSubmit={handleBatchSubmit} className="space-y-4">
              {batchModalMode === 'create' && (
                <div>
                  <label htmlFor="batch-dept" className="block text-xs font-medium text-text-secondary mb-1.5">
                    Active Department
                  </label>
                  <select
                    id="batch-dept"
                    value={batchDeptId}
                    onChange={(e) => setBatchDeptId(e.target.value)}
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

              <Input
                label="Batch Name"
                placeholder="e.g. Batch 2026-2030"
                value={batchName}
                onChange={(e) => setBatchName(e.target.value)}
                required
                minLength={2}
                maxLength={64}
              />

              <div className="grid grid-cols-2 gap-3">
                <Input
                  label="Start Year"
                  type="number"
                  min={1950}
                  max={2100}
                  value={String(batchStartYear)}
                  onChange={(e) => setBatchStartYear(Number(e.target.value))}
                  required
                />
                <Input
                  label="End Year"
                  type="number"
                  min={1950}
                  max={2100}
                  value={String(batchEndYear)}
                  onChange={(e) => setBatchEndYear(Number(e.target.value))}
                  required
                />
              </div>

              <div className="flex justify-end gap-2 pt-2 border-t border-glass-border">
                <Button type="button" variant="secondary" size="sm" onClick={() => setBatchModalMode(null)}>
                  Cancel
                </Button>
                <Button type="submit" variant="primary" size="sm" isLoading={batchSubmitting}>
                  {batchModalMode === 'create' ? 'Create Batch' : 'Save Batch'}
                </Button>
              </div>
            </form>
          </SurfacePanel>
        </div>
      )}

      {/* ===================================================================== */}
      {/* MODAL: SECTION CREATE / EDIT                                          */}
      {/* ===================================================================== */}
      {sectionModalMode && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-slate-900/50 backdrop-blur-sm"
          role="dialog"
          aria-modal="true"
          aria-labelledby="section-modal-title"
        >
          <SurfacePanel variant="deep" rounded="2xl" className="w-full max-w-md p-6 space-y-5 shadow-glass-dropdown">
            <div className="flex items-center justify-between pb-3 border-b border-glass-border">
              <h2 id="section-modal-title" className="text-base font-bold text-text-primary">
                {sectionModalMode === 'create' ? 'Create Section' : 'Rename Section'}
              </h2>
              <button
                type="button"
                onClick={() => setSectionModalMode(null)}
                className="p-1.5 rounded-lg text-text-muted hover:text-text-primary focus-ring"
                aria-label="Close section dialog"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            {secError && (
              <div role="alert" className="p-3 rounded-xl bg-rose-500/10 border border-rose-500/25 text-rose-700 text-xs flex gap-2">
                <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
                <span>{secError}</span>
              </div>
            )}

            <form onSubmit={handleSectionSubmit} className="space-y-4">
              {sectionModalMode === 'create' && (
                <>
                  <div>
                    <label htmlFor="sec-dept" className="block text-xs font-medium text-text-secondary mb-1.5">
                      Active Department
                    </label>
                    <select
                      id="sec-dept"
                      value={secDeptId}
                      onChange={(e) => {
                        const dept = e.target.value;
                        setSecDeptId(dept);
                        const b = (batchesQuery.data?.batches ?? []).find(
                          (item) => item.department_id === dept && item.is_active
                        );
                        setSecBatchId(b?.id || '');
                      }}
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

                  <div>
                    <label htmlFor="sec-batch" className="block text-xs font-medium text-text-secondary mb-1.5">
                      Active Academic Batch
                    </label>
                    <select
                      id="sec-batch"
                      value={secBatchId}
                      onChange={(e) => setSecBatchId(e.target.value)}
                      className="w-full h-11 min-h-[44px] bg-surface-deep text-text-primary text-sm rounded-xl border border-input-border px-3.5 focus-ring"
                      required
                    >
                      {activeBatchesForSecDept.length === 0 && (
                        <option value="">No active batches in selected department</option>
                      )}
                      {activeBatchesForSecDept.map((b) => (
                        <option key={b.id} value={b.id}>
                          {b.name} ({b.start_year}–{b.end_year})
                        </option>
                      ))}
                    </select>
                  </div>
                </>
              )}

              <Input
                label="Section Name"
                placeholder="e.g. CSE-A"
                value={secName}
                onChange={(e) => setSecName(e.target.value)}
                required
                minLength={1}
                maxLength={32}
              />

              <div className="flex justify-end gap-2 pt-2 border-t border-glass-border">
                <Button type="button" variant="secondary" size="sm" onClick={() => setSectionModalMode(null)}>
                  Cancel
                </Button>
                <Button type="submit" variant="primary" size="sm" isLoading={secSubmitting}>
                  {sectionModalMode === 'create' ? 'Create Section' : 'Save Section'}
                </Button>
              </div>
            </form>
          </SurfacePanel>
        </div>
      )}

      {/* ===================================================================== */}
      {/* MODAL: SUBJECT CREATE / EDIT                                          */}
      {/* ===================================================================== */}
      {subjectModalMode && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-slate-900/50 backdrop-blur-sm"
          role="dialog"
          aria-modal="true"
          aria-labelledby="subject-modal-title"
        >
          <SurfacePanel variant="deep" rounded="2xl" className="w-full max-w-md p-6 space-y-5 shadow-glass-dropdown">
            <div className="flex items-center justify-between pb-3 border-b border-glass-border">
              <h2 id="subject-modal-title" className="text-base font-bold text-text-primary">
                {subjectModalMode === 'create' ? 'Create Subject' : 'Edit Subject'}
              </h2>
              <button
                type="button"
                onClick={() => setSubjectModalMode(null)}
                className="p-1.5 rounded-lg text-text-muted hover:text-text-primary focus-ring"
                aria-label="Close subject dialog"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            {subjError && (
              <div role="alert" className="p-3 rounded-xl bg-rose-500/10 border border-rose-500/25 text-rose-700 text-xs flex gap-2">
                <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
                <span>{subjError}</span>
              </div>
            )}

            <form onSubmit={handleSubjectSubmit} className="space-y-4">
              {subjectModalMode === 'create' && (
                <div>
                  <label htmlFor="subj-dept" className="block text-xs font-medium text-text-secondary mb-1.5">
                    Active Department
                  </label>
                  <select
                    id="subj-dept"
                    value={subjDeptId}
                    onChange={(e) => setSubjDeptId(e.target.value)}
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

              <Input
                label="Subject Code"
                placeholder="e.g. CS501"
                value={subjCode}
                onChange={(e) => setSubjCode(e.target.value.toUpperCase())}
                required
                minLength={2}
                maxLength={32}
              />

              <Input
                label="Subject Name"
                placeholder="e.g. Operating Systems"
                value={subjName}
                onChange={(e) => setSubjName(e.target.value)}
                required
                minLength={2}
                maxLength={255}
              />

              <div className="grid grid-cols-2 gap-3">
                <Input
                  label="Credits (1–12)"
                  type="number"
                  min={1}
                  max={12}
                  value={String(subjCredits)}
                  onChange={(e) => setSubjCredits(Number(e.target.value))}
                  required
                />
                <Input
                  label="Syllabus Version"
                  placeholder="2026-V1"
                  value={subjSyllabus}
                  onChange={(e) => setSubjSyllabus(e.target.value)}
                  required
                  minLength={2}
                  maxLength={32}
                />
              </div>

              <div className="flex justify-end gap-2 pt-2 border-t border-glass-border">
                <Button type="button" variant="secondary" size="sm" onClick={() => setSubjectModalMode(null)}>
                  Cancel
                </Button>
                <Button type="submit" variant="primary" size="sm" isLoading={subjSubmitting}>
                  {subjectModalMode === 'create' ? 'Create Subject' : 'Save Subject'}
                </Button>
              </div>
            </form>
          </SurfacePanel>
        </div>
      )}

      {/* ===================================================================== */}
      {/* MODAL: FACULTY PROVISION / EDIT                                       */}
      {/* ===================================================================== */}
      {facultyModalMode && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-slate-900/50 backdrop-blur-sm"
          role="dialog"
          aria-modal="true"
          aria-labelledby="faculty-modal-title"
        >
          <SurfacePanel variant="deep" rounded="2xl" className="w-full max-w-md p-6 space-y-5 shadow-glass-dropdown">
            <div className="flex items-center justify-between pb-3 border-b border-glass-border">
              <h2 id="faculty-modal-title" className="text-base font-bold text-text-primary">
                {facultyModalMode === 'create'
                  ? 'Provision Faculty Profile'
                  : `Edit Faculty · ${editingFaculty?.full_name}`}
              </h2>
              <button
                type="button"
                onClick={() => setFacultyModalMode(null)}
                className="p-1.5 rounded-lg text-text-muted hover:text-text-primary focus-ring"
                aria-label="Close faculty dialog"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            {facError && (
              <div role="alert" className="p-3 rounded-xl bg-rose-500/10 border border-rose-500/25 text-rose-700 text-xs flex gap-2">
                <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
                <span>{facError}</span>
              </div>
            )}

            <form onSubmit={handleFacultySubmit} className="space-y-4">
              {facultyModalMode === 'create' && (
                <>
                  <div>
                    <label htmlFor="fac-dept" className="block text-xs font-medium text-text-secondary mb-1.5">
                      Department
                    </label>
                    <select
                      id="fac-dept"
                      value={facDeptId}
                      onChange={(e) => {
                        const dept = e.target.value;
                        setFacDeptId(dept);
                        void loadUnprovisionedForDept(dept, 'FACULTY');
                      }}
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

                  <div>
                    <label htmlFor="fac-user" className="block text-xs font-medium text-text-secondary mb-1.5">
                      Unprovisioned FACULTY / HOD Account
                    </label>
                    <select
                      id="fac-user"
                      value={facUserId}
                      onChange={(e) => setFacUserId(e.target.value)}
                      className="w-full h-11 min-h-[44px] bg-surface-deep text-text-primary text-sm rounded-xl border border-input-border px-3.5 focus-ring"
                      required
                    >
                      {unprovFacultyUsers.length === 0 && (
                        <option value="">No unprovisioned FACULTY/HOD accounts in this department</option>
                      )}
                      {unprovFacultyUsers.map((u) => (
                        <option key={u.user_id} value={u.user_id}>
                          {u.full_name} ({u.email}) · [{u.roles.join('+')}]
                        </option>
                      ))}
                    </select>
                  </div>
                </>
              )}

              <Input
                label="Employee Code"
                placeholder="e.g. FAC-104"
                value={facEmpCode}
                onChange={(e) => setFacEmpCode(e.target.value.toUpperCase())}
                required
                minLength={2}
                maxLength={64}
              />

              <Input
                label="Designation"
                placeholder="e.g. Assistant Professor"
                value={facDesignation}
                onChange={(e) => setFacDesignation(e.target.value)}
                required
                minLength={2}
                maxLength={64}
              />

              <Input
                label="Max Weekly Hours (1–40)"
                type="number"
                min={1}
                max={40}
                value={String(facMaxHours)}
                onChange={(e) => setFacMaxHours(Number(e.target.value))}
                required
              />

              <div className="flex justify-end gap-2 pt-2 border-t border-glass-border">
                <Button type="button" variant="secondary" size="sm" onClick={() => setFacultyModalMode(null)}>
                  Cancel
                </Button>
                <Button type="submit" variant="primary" size="sm" isLoading={facSubmitting}>
                  {facultyModalMode === 'create' ? 'Provision Faculty' : 'Save Faculty'}
                </Button>
              </div>
            </form>
          </SurfacePanel>
        </div>
      )}

      {/* ===================================================================== */}
      {/* MODAL: STUDENT PROVISION / EDIT / TRANSFER + CONFIRMATION             */}
      {/* ===================================================================== */}
      {studentModalMode && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-slate-900/50 backdrop-blur-sm"
          role="dialog"
          aria-modal="true"
          aria-labelledby="student-modal-title"
        >
          <SurfacePanel
            variant="deep"
            rounded="2xl"
            className="w-full max-w-lg max-h-[90vh] overflow-y-auto p-6 space-y-5 shadow-glass-dropdown"
          >
            <div className="flex items-center justify-between pb-3 border-b border-glass-border">
              <h2 id="student-modal-title" className="text-base font-bold text-text-primary">
                {studentModalMode === 'create'
                  ? 'Provision Student Profile'
                  : `Manage Student · ${editingStudent?.full_name}`}
              </h2>
              <button
                type="button"
                onClick={() => {
                  setStudentModalMode(null);
                  setPendingConfirmation(null);
                }}
                className="p-1.5 rounded-lg text-text-muted hover:text-text-primary focus-ring"
                aria-label="Close student dialog"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            {stuError && (
              <div role="alert" className="p-3 rounded-xl bg-rose-500/10 border border-rose-500/25 text-rose-700 text-xs flex gap-2">
                <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
                <span>{stuError}</span>
              </div>
            )}

            {pendingConfirmation && (
              <div
                role="alert"
                className="p-4 rounded-xl bg-amber-500/10 border border-amber-500/40 text-amber-900 text-xs space-y-2.5"
              >
                <div className="flex items-start gap-2 font-semibold">
                  <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5 text-amber-700" />
                  <span>{pendingConfirmation.message}</span>
                </div>
                <ul className="list-disc pl-5 space-y-1 text-amber-800">
                  {pendingConfirmation.consequences.map((c, idx) => (
                    <li key={idx}>{c}</li>
                  ))}
                </ul>
                <div className="flex justify-end gap-2 pt-1">
                  <Button
                    type="button"
                    variant="secondary"
                    size="sm"
                    onClick={() => setPendingConfirmation(null)}
                  >
                    Revise Changes
                  </Button>
                  <Button
                    type="button"
                    variant="danger"
                    size="sm"
                    isLoading={stuSubmitting}
                    onClick={() =>
                      void submitStudentEdit(
                        pendingConfirmation.kind === 'transfer',
                        pendingConfirmation.kind === 'roll'
                      )
                    }
                  >
                    Acknowledge &amp; Confirm Change
                  </Button>
                </div>
              </div>
            )}

            <form onSubmit={handleStudentSubmit} className="space-y-4">
              {studentModalMode === 'create' && (
                <>
                  <div>
                    <label htmlFor="stu-dept" className="block text-xs font-medium text-text-secondary mb-1.5">
                      Department
                    </label>
                    <select
                      id="stu-dept"
                      value={stuDeptId}
                      onChange={(e) => {
                        const dept = e.target.value;
                        setStuDeptId(dept);
                        setStuSectionId('');
                        void loadUnprovisionedForDept(dept, 'STUDENT');
                      }}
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

                  <div>
                    <label htmlFor="stu-user" className="block text-xs font-medium text-text-secondary mb-1.5">
                      Unprovisioned STUDENT Account
                    </label>
                    <select
                      id="stu-user"
                      value={stuUserId}
                      onChange={(e) => setStuUserId(e.target.value)}
                      className="w-full h-11 min-h-[44px] bg-surface-deep text-text-primary text-sm rounded-xl border border-input-border px-3.5 focus-ring"
                      required
                    >
                      {unprovStudentUsers.length === 0 && (
                        <option value="">No unprovisioned STUDENT accounts in this department</option>
                      )}
                      {unprovStudentUsers.map((u) => (
                        <option key={u.user_id} value={u.user_id}>
                          {u.full_name} ({u.email})
                        </option>
                      ))}
                    </select>
                  </div>
                </>
              )}

              <div>
                <label htmlFor="stu-section" className="block text-xs font-medium text-text-secondary mb-1.5">
                  Section (Same Department Only)
                </label>
                <select
                  id="stu-section"
                  value={stuSectionId}
                  onChange={(e) => {
                    setStuSectionId(e.target.value);
                    setPendingConfirmation(null);
                  }}
                  className="w-full h-11 min-h-[44px] bg-surface-deep text-text-primary text-sm rounded-xl border border-input-border px-3.5 focus-ring"
                  required
                >
                  {activeSectionsForStuDept.length === 0 && (
                    <option value="">No active sections available in this department</option>
                  )}
                  {activeSectionsForStuDept.map((sec) => (
                    <option key={sec.id} value={sec.id}>
                      {sec.name} ({sec.batch_name})
                    </option>
                  ))}
                </select>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <Input
                  label="Roll Number"
                  placeholder="e.g. R-001"
                  value={stuRollNo}
                  onChange={(e) => {
                    setStuRollNo(e.target.value.toUpperCase());
                    setPendingConfirmation(null);
                  }}
                  required
                  minLength={1}
                  maxLength={64}
                />
                <Input
                  label="Enrollment Number"
                  placeholder="e.g. ENR2026001"
                  value={stuEnrollNo}
                  onChange={(e) => setStuEnrollNo(e.target.value.toUpperCase())}
                  required
                  minLength={2}
                  maxLength={64}
                />
              </div>

              <div>
                <label htmlFor="stu-status" className="block text-xs font-medium text-text-secondary mb-1.5">
                  Academic Status
                </label>
                <select
                  id="stu-status"
                  value={stuAcademicStatus}
                  onChange={(e) => setStuAcademicStatus(e.target.value as AcademicStatus)}
                  className="w-full h-11 min-h-[44px] bg-surface-deep text-text-primary text-sm rounded-xl border border-input-border px-3.5 focus-ring"
                >
                  <option value="ACTIVE">ACTIVE</option>
                  <option value="SUSPENDED">SUSPENDED</option>
                  <option value="ALUMNI">ALUMNI</option>
                </select>
              </div>

              <div className="flex justify-end gap-2 pt-2 border-t border-glass-border">
                <Button
                  type="button"
                  variant="secondary"
                  size="sm"
                  onClick={() => {
                    setStudentModalMode(null);
                    setPendingConfirmation(null);
                  }}
                >
                  Cancel
                </Button>
                <Button type="submit" variant="primary" size="sm" isLoading={stuSubmitting}>
                  {studentModalMode === 'create' ? 'Provision Student' : 'Save Changes'}
                </Button>
              </div>
            </form>
          </SurfacePanel>
        </div>
      )}

      {/* ===================================================================== */}
      {/* MODAL: STATUS TOGGLE CONFIRMATION                                     */}
      {/* ===================================================================== */}
      {statusConfirmTarget && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-slate-900/50 backdrop-blur-sm"
          role="dialog"
          aria-modal="true"
          aria-labelledby="status-confirm-title"
        >
          <SurfacePanel variant="deep" rounded="2xl" className="w-full max-w-md p-6 space-y-4 shadow-glass-dropdown">
            <div className="flex items-center justify-between pb-3 border-b border-glass-border">
              <h2 id="status-confirm-title" className="text-base font-bold text-text-primary">
                Confirm {statusConfirmTarget.nextActive ? 'Activation' : 'Deactivation'}
              </h2>
              <button
                type="button"
                onClick={() => setStatusConfirmTarget(null)}
                className="p-1.5 rounded-lg text-text-muted hover:text-text-primary focus-ring"
                aria-label="Close confirmation dialog"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            <p className="text-xs text-text-secondary">
              You are about to {statusConfirmTarget.nextActive ? 'activate' : 'deactivate'}{' '}
              <span className="font-semibold text-text-primary">{statusConfirmTarget.label}</span>.
            </p>

            <div className="p-3 rounded-xl bg-amber-500/10 border border-amber-500/30 text-amber-900 text-xs">
              {statusConfirmTarget.warningNote}
            </div>

            {statusConfirmError && (
              <div role="alert" className="p-3 rounded-xl bg-rose-500/10 border border-rose-500/25 text-rose-700 text-xs flex gap-2">
                <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
                <span>{statusConfirmError}</span>
              </div>
            )}

            <div className="flex justify-end gap-2 pt-2 border-t border-glass-border">
              <Button type="button" variant="secondary" size="sm" onClick={() => setStatusConfirmTarget(null)}>
                Cancel
              </Button>
              <Button
                type="button"
                variant={statusConfirmTarget.nextActive ? 'primary' : 'danger'}
                size="sm"
                isLoading={statusConfirmSubmitting}
                onClick={handleStatusConfirm}
              >
                Confirm
              </Button>
            </div>
          </SurfacePanel>
        </div>
      )}
    </div>
  );
};
