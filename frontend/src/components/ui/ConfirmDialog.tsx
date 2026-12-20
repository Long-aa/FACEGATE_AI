"use client";

import React, { useState, useEffect, useCallback } from "react";

export type ConfirmTone = "danger" | "warning" | "info";

export interface ConfirmOptions {
  title: string;
  message: string;
  detail?: string;
  tone?: ConfirmTone;
  icon?: string;
  confirmText?: string;
  cancelText?: string;
}

interface PendingConfirm extends ConfirmOptions {
  resolve: (accepted: boolean) => void;
}

type ConfirmListener = (req: PendingConfirm | null) => void;
const listeners = new Set<ConfirmListener>();

export function confirmAction(options: ConfirmOptions): Promise<boolean> {
  if (typeof window === "undefined") {
    return Promise.resolve(false);
  }
  return new Promise<boolean>((resolve) => {
    const payload: PendingConfirm = { ...options, resolve };
    listeners.forEach((fn) => fn(payload));
  });
}

const TONE_THEME: Record<
  ConfirmTone,
  {
    accent: string;
    border: string;
    glow: string;
    iconBg: string;
    buttonBg: string;
    buttonHoverBg: string;
    buttonShadow: string;
  }
> = {
  danger: {
    accent: "#EF4444",
    border: "rgba(239, 68, 68, 0.45)",
    glow: "0 24px 64px rgba(0, 0, 0, 0.75), 0 0 36px rgba(239, 68, 68, 0.22)",
    iconBg: "linear-gradient(135deg, rgba(239, 68, 68, 0.25), rgba(185, 28, 28, 0.12))",
    buttonBg: "linear-gradient(135deg, #EF4444, #DC2626)",
    buttonHoverBg: "linear-gradient(135deg, #F87171, #EF4444)",
    buttonShadow: "0 6px 20px rgba(239, 68, 68, 0.4)",
  },
  warning: {
    accent: "#F59E0B",
    border: "rgba(245, 158, 11, 0.45)",
    glow: "0 24px 64px rgba(0, 0, 0, 0.75), 0 0 36px rgba(245, 158, 11, 0.2)",
    iconBg: "linear-gradient(135deg, rgba(245, 158, 11, 0.25), rgba(168, 85, 247, 0.14))",
    buttonBg: "linear-gradient(135deg, #F59E0B, #D97706)",
    buttonHoverBg: "linear-gradient(135deg, #FBBF24, #F59E0B)",
    buttonShadow: "0 6px 20px rgba(245, 158, 11, 0.35)",
  },
  info: {
    accent: "#00D4AA",
    border: "rgba(0, 212, 170, 0.4)",
    glow: "0 24px 64px rgba(0, 0, 0, 0.75), 0 0 32px rgba(0, 212, 170, 0.18)",
    iconBg: "linear-gradient(135deg, rgba(0, 212, 170, 0.25), rgba(59, 130, 246, 0.12))",
    buttonBg: "linear-gradient(135deg, #00D4AA, #3B82F6)",
    buttonHoverBg: "linear-gradient(135deg, #2DD4BF, #60A5FA)",
    buttonShadow: "0 6px 20px rgba(0, 212, 170, 0.35)",
  },
};

export function ConfirmDialogContainer() {
  const [current, setCurrent] = useState<PendingConfirm | null>(null);
  const [hoveredBtn, setHoveredBtn] = useState<"confirm" | "cancel" | null>(null);

  useEffect(() => {
    const handler: ConfirmListener = (req) => {
      setCurrent(req);
    };
    listeners.add(handler);
    return () => {
      listeners.delete(handler);
    };
  }, []);

  const handleClose = useCallback(
    (accepted: boolean) => {
      if (!current) return;
      const res = current.resolve;
      setCurrent(null);
      res(accepted);
    },
    [current]
  );

  useEffect(() => {
    if (!current) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        handleClose(false);
      } else if (e.key === "Enter") {
        e.preventDefault();
        handleClose(true);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [current, handleClose]);

  if (!current) return null;

  const tone: ConfirmTone = current.tone || "warning";
  const theme = TONE_THEME[tone];
  const defaultIcon = tone === "danger" ? "⛔" : tone === "warning" ? "🚨" : "🛡️";

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="confirm-dialog-title"
      onClick={() => handleClose(false)}
      style={{
        position: "fixed",
        inset: 0,
        zIndex: 99999,
        background: "var(--scrim-bg)",
        backdropFilter: "blur(8px)",
        WebkitBackdropFilter: "blur(8px)",
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        padding: 20,
        animation: "confirmFadeIn 0.18s ease-out",
      }}
    >
      <style jsx global>{`
        @keyframes confirmFadeIn {
          from {
            opacity: 0;
          }
          to {
            opacity: 1;
          }
        }
        @keyframes confirmPopIn {
          from {
            opacity: 0;
            transform: scale(0.92) translateY(8px);
          }
          to {
            opacity: 1;
            transform: scale(1) translateY(0);
          }
        }
      `}</style>

      <div
        className="modal-container"
        onClick={(e) => e.stopPropagation()}
        style={{
          width: "100%",
          maxWidth: 460,
          background: "var(--bg-modal)",
          border: `1px solid ${theme.border}`,
          borderRadius: 18,
          boxShadow: "var(--shadow-modal)",
          overflow: "hidden",
          animation: "confirmPopIn 0.22s cubic-bezier(0.16, 1, 0.3, 1)",
          fontFamily: "'Inter', system-ui, -apple-system, sans-serif",
        }}
      >
        {/* Top Accent Strip */}
        <div
          style={{
            height: 4,
            width: "100%",
            background: theme.buttonBg,
          }}
        />

        <div style={{ padding: "26px 26px 22px", display: "flex", flexDirection: "column", alignItems: "center", textAlign: "center" }}>
          {/* Center Glowing Icon Badge */}
          <div
            style={{
              width: 60,
              height: 60,
              borderRadius: 16,
              background: theme.iconBg,
              border: `1px solid ${theme.border}`,
              display: "flex",
              alignItems: "center",
              justifyContent: "center",
              fontSize: 28,
              marginBottom: 16,
              boxShadow: `0 0 24px ${theme.border}`,
            }}
          >
            {current.icon || defaultIcon}
          </div>

          <div
            style={{
              fontSize: 10.5,
              fontWeight: 800,
              letterSpacing: "0.12em",
              textTransform: "uppercase",
              color: theme.accent,
              marginBottom: 6,
            }}
          >
            CẢNH BÁO XÁC NHẬN AN NINH • FACEGATE AI
          </div>

          <h2
            id="confirm-dialog-title"
            style={{
              fontSize: 18,
              fontWeight: 800,
              color: "var(--text-primary)",
              margin: 0,
              lineHeight: 1.35,
            }}
          >
            {current.title}
          </h2>

          <p
            style={{
              fontSize: 13.5,
              color: "var(--text-secondary)",
              lineHeight: 1.6,
              margin: "12px 0 0",
            }}
          >
            {current.message}
          </p>

          {current.detail && (
            <div
              style={{
                width: "100%",
                marginTop: 14,
                padding: "10px 14px",
                borderRadius: 10,
                background: "var(--surface-subtle)",
                border: "1px solid var(--border)",
                fontSize: 12,
                color: "var(--text-muted)",
                lineHeight: 1.5,
              }}
            >
              {current.detail}
            </div>
          )}

          {/* Action Buttons */}
          <div
            style={{
              display: "grid",
              gridTemplateColumns: "1fr 1fr",
              gap: 12,
              width: "100%",
              marginTop: 24,
            }}
          >
            <button
              type="button"
              onClick={() => handleClose(false)}
              onMouseEnter={() => setHoveredBtn("cancel")}
              onMouseLeave={() => setHoveredBtn(null)}
              style={{
                padding: "11px 16px",
                borderRadius: 11,
                border: "1px solid var(--border-hover)",
                background: hoveredBtn === "cancel" ? "var(--surface-subtle-hover)" : "var(--surface-subtle)",
                color: "var(--text-primary)",
                fontSize: 13.5,
                fontWeight: 600,
                cursor: "pointer",
                transition: "all 0.15s ease",
              }}
            >
              {current.cancelText || "Hủy bỏ"}
            </button>

            <button
              type="button"
              onClick={() => handleClose(true)}
              onMouseEnter={() => setHoveredBtn("confirm")}
              onMouseLeave={() => setHoveredBtn(null)}
              style={{
                padding: "11px 16px",
                borderRadius: 11,
                border: "none",
                background: hoveredBtn === "confirm" ? theme.buttonHoverBg : theme.buttonBg,
                color: "#FFFFFF",
                fontSize: 13.5,
                fontWeight: 700,
                cursor: "pointer",
                boxShadow: theme.buttonShadow,
                transition: "all 0.15s ease",
              }}
            >
              {current.confirmText || "Xác nhận thực hiện"}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
