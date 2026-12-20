"use client";

import { useEffect, useSyncExternalStore } from "react";
import { useRouter, usePathname } from "next/navigation";
import { getSession, normalizeRole, getAllowedRoutes, getDefaultRouteForRole } from "@/lib/auth";
import { Sidebar } from "@/components/navigation/Sidebar";
import { TopBar } from "@/components/layout/TopBar";

const emptySubscribe = () => () => {};

export default function DashboardLayout({ children }: { children: React.ReactNode }) {
  const router = useRouter();
  const pathname = usePathname();
  const isClient = useSyncExternalStore(emptySubscribe, () => true, () => false);

  const session = isClient ? getSession() : null;
  const role = session ? normalizeRole(session.user.role) : null;
  const isAllowed = Boolean(
    session &&
      role &&
      getAllowedRoutes(role).some((r) => pathname === r || pathname.startsWith(r + "/"))
  );

  useEffect(() => {
    if (!isClient) return;
    if (!session || !role) {
      router.replace("/login");
      return;
    }
    if (!isAllowed) {
      router.replace(getDefaultRouteForRole(role));
    }
  }, [isClient, session, role, isAllowed, router]);

  if (!isClient || !isAllowed) {
    return (
      <div style={{ display: "flex", height: "100vh", alignItems: "center", justifyContent: "center", background: "var(--bg-primary)" }}>
        <div style={{ textAlign: "center" }}>
          <div style={{
            width: 40, height: 40, borderRadius: "50%",
            border: "2px solid rgba(0,212,170,0.2)",
            borderTopColor: "var(--accent-teal)",
            margin: "0 auto 12px",
            animation: "spin 0.7s linear infinite",
          }} />
          <style>{`@keyframes spin { to { transform: rotate(360deg); } }`}</style>
          <p style={{ color: "var(--text-muted)", fontSize: 13 }}>Đang kiểm tra phiên đăng nhập...</p>
        </div>
      </div>
    );
  }

  return (
    <div style={{ display: "flex", height: "100vh", background: "var(--bg-primary)", overflow: "hidden" }}>
      <Sidebar />
      <div style={{ flex: 1, display: "flex", flexDirection: "column", overflow: "hidden" }}>
        <TopBar />
        <main style={{ flex: 1, overflowY: "auto" }}>
          {children}
        </main>
      </div>
    </div>
  );
}
