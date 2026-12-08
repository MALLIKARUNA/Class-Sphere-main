import { Role } from '../types';

const ROLE_DEFAULT_ROUTES: Record<Role, string> = {
  STUDENT: '/student/overview',
  FACULTY: '/faculty/overview',
  HOD: '/hod/overview',
  ADMIN: '/admin/dashboard',
};

/**
 * Resolve the canonical authenticated landing route for a given session role.
 */
export function getDashboardRouteForRole(role?: Role | null): string {
  if (!role) return '/login';
  return ROLE_DEFAULT_ROUTES[role] ?? '/login';
}
