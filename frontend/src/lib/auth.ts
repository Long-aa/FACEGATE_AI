import { api } from "./api";

export interface User {
  id: string;
  employee_id: string;
  name: string;
  email?: string;
  role: string;
  avatar: string;
  department: string;
  permissions: string[];
}

export interface Session {
  user: User;
  token: string;
  expiresAt: number;
}

const SESSION_KEY = "facegate_session";

/** Normalize role string to canonical uppercase */
export function normalizeRole(role?: string): string {
  const r = (role || "").trim().toUpperCase();
  if (r === "EMPLOYEE" || r === "STAFF" || r === "USER" || r === "NHÂN VIÊN" || r === "NHAN VIEN") {
    return "STAFF";
  }
  if (r === "GUARD" || r === "OPERATOR") return "SECURITY";
  return r;
}

/**
 * Nav items allowed per role.
 * Returns array of hrefs the role can access.
 */
export function getAllowedRoutes(role?: string): string[] {
  const r = normalizeRole(role);
  if (r === "ADMIN") {
    return [
      "/dashboard",
      "/recognition",
      "/users",
      "/face-registration",
      "/departments",
      "/access-logs",
      "/cameras",
      "/doors",
      "/reports",
      "/alerts",
      "/settings",
    ];
  }
  if (r === "SECURITY") {
    return [
      "/dashboard",
      "/access-logs",
      "/cameras",
      "/doors",
      "/reports",
      "/alerts",
    ];
  }
  // STAFF / nhân viên (cho phép vào /users/enroll khi chuyển tiếp từ /face-registration)
  return ["/my-attendance", "/face-registration", "/users/enroll"];
}

export async function login(usernameOrEmail: string, password: string): Promise<Session> {
  const res = await api.auth.login(usernameOrEmail, password);
  
  const user: User = {
    id: res.user.id,
    employee_id: res.user.employee_id,
    name: res.user.name,
    email: res.user.email,
    role: res.user.role,
    avatar: res.user.name.split(" ").map((n: string) => n[0]).slice(-2).join(""),
    department: res.user.department || "Quản Trị",
    permissions: Array.isArray(res.user.permissions) ? res.user.permissions : [],
  };

  const session: Session = {
    user,
    token: res.access_token,
    expiresAt: res.expires_at * 1000,
  };

  if (typeof window !== "undefined") {
    localStorage.setItem(SESSION_KEY, JSON.stringify(session));
  }

  return session;
}

export async function logout(): Promise<void> {
  try {
    await api.auth.logout();
  } catch {}
  if (typeof window !== "undefined") {
    localStorage.removeItem(SESSION_KEY);
  }
}

export function getSession(): Session | null {
  if (typeof window === "undefined") return null;
  try {
    const raw = localStorage.getItem(SESSION_KEY);
    if (!raw) return null;
    const session: Session = JSON.parse(raw);
    if (session.expiresAt && session.expiresAt < Date.now()) {
      localStorage.removeItem(SESSION_KEY);
      return null;
    }
    return session;
  } catch {
    return null;
  }
}

export function isAuthenticated(): boolean {
  return getSession() !== null;
}

export function getDefaultRouteForRole(role?: string): string {
  const r = normalizeRole(role);
  if (r === "DEVICE") return "/recognition";
  if (r === "ADMIN" || r === "SECURITY") return "/dashboard";
  return "/my-attendance";
}

export function hasPermission(permission: string, session?: Session | null): boolean {
  const activeSession = session ?? getSession();
  if (!activeSession) return false;
  const perms = activeSession.user.permissions || [];
  return perms.includes("*") || perms.includes(permission);
}
