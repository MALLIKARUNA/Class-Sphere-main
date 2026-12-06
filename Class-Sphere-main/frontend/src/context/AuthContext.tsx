import React, { createContext, useContext, useState, useEffect } from 'react';
import { User, Role } from '../types';
import {
  authApi,
  getStoredAccessToken,
  getStoredRefreshToken,
  refreshSessionTokens,
  storeAuthData,
  updateStoredUser,
  clearAuthStorage,
} from '../services/api';

export const DEMO_PERSONA_PASSWORD = 'ClassSphere@2026';

export const DEMO_PERSONAS: Record<'student' | 'faculty' | 'hod', User> = {
  student: {
    id: 101,
    email: 'student@classsphere.edu',
    institutional_id: '24CS-A01',
    full_name: 'Rahul Sharma',
    role: 'STUDENT',
    department: 'Computer Science & Engineering',
    section: 'CSE-A',
    is_active: true,
    is_phone_verified: false,
    is_demo: true,
  },
  faculty: {
    id: '4d572411-b29d-485c-affb-dae98ba79be9',
    email: 'faculty@classsphere.edu',
    institutional_id: 'FAC-CSE-019',
    full_name: 'Dr. S. Kumar',
    role: 'FACULTY',
    department: 'Computer Science & Engineering',
    is_active: true,
    is_phone_verified: false,
    is_demo: true,
  },
  hod: {
    id: 'a0a80123-0000-0000-0000-000000000001',
    email: 'hod@classsphere.edu',
    institutional_id: 'hod@classsphere.edu',
    full_name: 'Dr. Suresh Nair',
    role: 'HOD',
    department: 'Computer Science & Engineering',
    is_active: true,
    is_phone_verified: false,
    is_demo: true,
  },
};

interface AuthContextType {
  user: User | null;
  role: Role | null;
  isAuthenticated: boolean;
  loading: boolean;
  loginWithCredentials: (
    email_or_id: string,
    password: string,
    remember_me?: boolean,
    institution_code?: string,
    selected_role?: string
  ) => Promise<User>;
  loginAsDemoPersona: (personaKey: 'student' | 'faculty' | 'hod') => Promise<User>;
  logout: () => Promise<void>;
}

const AuthContext = createContext<AuthContextType | undefined>(undefined);

export const AuthProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const [user, setUser] = useState<User | null>(null);
  const [sessionValidated, setSessionValidated] = useState<boolean>(false);
  const [loading, setLoading] = useState<boolean>(true);

  useEffect(() => {
    let isMounted = true;

    const handleAuthCleared = () => {
      if (!isMounted) return;
      setUser(null);
      setSessionValidated(false);
    };
    window.addEventListener('classsphere:auth-cleared', handleAuthCleared);

    const initSession = async () => {
      const accessToken = getStoredAccessToken();
      const refreshToken = getStoredRefreshToken();

      if (!accessToken && !refreshToken) {
        clearAuthStorage();
        if (isMounted) {
          setUser(null);
          setSessionValidated(false);
          setLoading(false);
        }
        return;
      }

      try {
        // Refresh-token-first when access token is missing while a refresh token exists
        if (!accessToken && refreshToken) {
          await refreshSessionTokens();
        }

        const userData = await authApi.getMe();
        if (isMounted) {
          setUser(userData);
          updateStoredUser(userData);
          setSessionValidated(true);
        }
      } catch {
        clearAuthStorage();
        if (isMounted) {
          setUser(null);
          setSessionValidated(false);
        }
      } finally {
        if (isMounted) {
          setLoading(false);
        }
      }
    };

    initSession();

    return () => {
      isMounted = false;
      window.removeEventListener('classsphere:auth-cleared', handleAuthCleared);
    };
  }, []);

  const loginWithCredentials = async (
    email_or_id: string,
    password: string,
    remember_me = false,
    institution_code = 'INST-DEMO',
    selected_role?: string
  ): Promise<User> => {
    const data = await authApi.login(
      email_or_id,
      password,
      remember_me,
      institution_code,
      selected_role
    );
    storeAuthData(data.access_token, data.refresh_token, data.user, remember_me);
    setUser(data.user);
    setSessionValidated(true);
    return data.user;
  };

  const loginAsDemoPersona = async (personaKey: 'student' | 'faculty' | 'hod'): Promise<User> => {
    const persona = DEMO_PERSONAS[personaKey];
    try {
      const data = await authApi.login(persona.email, DEMO_PERSONA_PASSWORD, false, 'INST-DEMO');
      storeAuthData(data.access_token, data.refresh_token, data.user, false);
      setUser(data.user);
      setSessionValidated(true);
      return data.user;
    } catch (error) {
      clearAuthStorage();
      setUser(null);
      setSessionValidated(false);
      throw error;
    }
  };

  const logout = async () => {
    try {
      await authApi.logout();
    } catch {
      // Ignore offline error
    } finally {
      clearAuthStorage();
      setUser(null);
      setSessionValidated(false);
    }
  };

  const hasAccessToken = Boolean(getStoredAccessToken());

  return (
    <AuthContext.Provider
      value={{
        user,
        role: user?.role ?? null,
        isAuthenticated: Boolean(user && sessionValidated && hasAccessToken),
        loading,
        loginWithCredentials,
        loginAsDemoPersona,
        logout,
      }}
    >
      {children}
    </AuthContext.Provider>
  );
};

export const useAuth = (): AuthContextType => {
  const context = useContext(AuthContext);
  if (!context) {
    throw new Error('useAuth must be used within an AuthProvider');
  }
  return context;
};
