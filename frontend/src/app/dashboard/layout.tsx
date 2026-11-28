"use client";

import { useEffect, useState } from "react";
import { useRouter, usePathname } from "next/navigation";
import { getSession, normalizeRole, getAllowedRoutes, getDefaultRouteForRole } from "@/lib/auth";
import { Sidebar } from "@/components/navigation/Sidebar";
import { TopBar } from "@/components/layout/TopBar";

export default function DashboardLayout({ children }: { children: React.ReactNode }) {
  const router = useRouter();
  const pathname = usePathname();
  const [checked, setChecked] = useState(false);

  useEffect(() => {
    const session = getSession();
    if (!session) {
      router.replace("/login");
      return;
    }

    const role = normalizeRole(session.user.role);
    const allowed = getAllowedRoutes(role);

    // Kiểm tra trang hiện tại có được phép không
    const currentAllowed = allowed.some(
      (r) => pathname === r || pathname.startsWith(r + "/")
    );

    if (!currentAllowed) {
      // Redirect về trang mặc định của role
      router.replace(getDefaultRouteForRole(role));
      return;
    }

    setChecked(true);
  }, [router, pathname]);

  if (!checked) {
    return (
      <div style={{ display: "flex", height: "100vh", alignItems: "center", justifyContent: "center", background: "#080C14" }}>
        <div style={{ textAlign: "center" }}>
          <div style={{
            width: 40, height: 40, borderRadius: "50%",
            border: "2px solid rgba(0,212,170,0.2)",
            borderTopColor: "#00D4AA",
            margin: "0 auto 12px",
            animation: "spin 0.7s linear infinite",
          }} />
          <style>{`@keyframes spin { to { transform: rotate(360deg); } }`}</style>
          <p style={{ color: "#475569", fontSize: 13 }}>Đang kiểm tra phiên đăng nhập...</p>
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
