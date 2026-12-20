"use client";

import { useEffect, useSyncExternalStore } from "react";
import { usePathname, useRouter } from "next/navigation";
import {
  getAllowedRoutes,
  getDefaultRouteForRole,
  getSession,
  normalizeRole,
} from "@/lib/auth";

const emptySubscribe = () => () => {};
const PUBLIC_PATHS = new Set(["/", "/login"]);

export function AuthGuard({ children }: { children: React.ReactNode }) {
  const pathname = usePathname() || "/";
  const router = useRouter();
  const isClient = useSyncExternalStore(emptySubscribe, () => true, () => false);

  const isPublic = PUBLIC_PATHS.has(pathname);
  const session = isClient && !isPublic ? getSession() : null;
  const role = session ? normalizeRole(session.user.role) : null;
  const isAllowed =
    isPublic ||
    Boolean(
      session &&
        role &&
        getAllowedRoutes(role).some((r) => pathname === r || pathname.startsWith(r + "/"))
    );

  useEffect(() => {
    if (!isClient || isPublic) return;
    if (!session || !role) {
      router.replace("/login");
      return;
    }
    if (!isAllowed) {
      router.replace(getDefaultRouteForRole(role));
    }
  }, [isClient, isPublic, session, role, isAllowed, router]);

  if (isPublic) {
    return <>{children}</>;
  }

  if (!isClient || !isAllowed) {
    return (
      <div
        style={{
          display: "flex",
          height: "100vh",
          alignItems: "center",
          justifyContent: "center",
          background: "var(--bg-primary)",
        }}
      >
        <div style={{ textAlign: "center" }}>
          <div
            style={{
              width: 40,
              height: 40,
              borderRadius: "50%",
              border: "2px solid rgba(0,212,170,0.2)",
              borderTopColor: "var(--accent-teal)",
              margin: "0 auto 12px",
              animation: "spin 0.7s linear infinite",
            }}
          />
          <style>{`@keyframes spin { to { transform: rotate(360deg); } }`}</style>
          <p style={{ color: "var(--text-muted)", fontSize: 13 }}>Đang kiểm tra phiên đăng nhập...</p>
        </div>
      </div>
    );
  }

  return <>{children}</>;
}
