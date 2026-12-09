"use client";

import { useEffect, useRef } from "react";
import { getSession } from "@/lib/auth";

export interface RealtimeEventData {
  id?: string;
  door_id?: string | null;
  door_name?: string | null;
  door_code?: string | null;
  lock_status?: string;
  state?: string;
  action?: string;
  duration?: number;
  countdown_seconds?: number;
  alarm_active?: boolean;
  alarm_message?: string | null;
  contact_sensor?: string;
  lock_bolt?: string;
  last_event?: string;
  last_updated?: string;
  user_id?: string | null;
  employee_id?: string | null;
  user_name?: string | null;
  full_name?: string | null;
  department?: string | null;
  result?: string;
  confidence?: number;
  liveness_passed?: boolean;
  camera_id?: string | null;
  camera_name?: string | null;
  log_id?: string | null;
  time?: string;
  timestamp?: string;
  created_at?: string;
  title?: string;
  alert_type?: string;
  priority?: string;
  severity?: string;
  status?: string;
  escalation_level?: number;
  message?: string;
  description?: string;
  location?: string;
  alert?: RealtimeEventData;
  [key: string]: unknown;
}

export interface RealtimeEventPayload {
  type:
    | "RECOGNITION_EVENT"
    | "DOOR_UPDATE"
    | "VIRTUAL_DOOR_STATE_CHANGE"
    | "ALERT_NEW"
    | "ALERT_UPDATED"
    | "ALERT_ESCALATED"
    | "ALERT_ACKNOWLEDGED_ALL"
    | "KPI_UPDATE"
    | "USER_DELETED"
    | "USER_CREATED"
    | "USER_UPDATED"
    | (string & {});
  data: RealtimeEventData;
}

function resolveWebSocketUrl(): string {
  const session = getSession();
  const tokenQuery = session?.token ? `?token=${encodeURIComponent(session.token)}` : "";

  const configuredWs = process.env.NEXT_PUBLIC_WS_URL;
  if (configuredWs && configuredWs.trim()) {
    return `${configuredWs.replace(/\/+$/, "")}/ws/events${tokenQuery}`;
  }

  const configuredApi = process.env.NEXT_PUBLIC_API_URL;
  if (configuredApi && configuredApi.trim()) {
    const wsBase = configuredApi
      .replace(/^https:\/\//i, "wss://")
      .replace(/^http:\/\//i, "ws://")
      .replace(/\/+$/, "");
    return `${wsBase}/ws/events${tokenQuery}`;
  }

  const host = typeof window !== "undefined" ? window.location.hostname || "localhost" : "localhost";
  const proto = typeof window !== "undefined" && window.location.protocol === "https:" ? "wss:" : "ws:";
  return `${proto}//${host}:8000/ws/events${tokenQuery}`;
}

type EventListener = (event: RealtimeEventPayload) => void;

/**
 * Shared WebSocket singleton EventBus so multiple mounted widgets share one
 * authenticated connection instead of opening duplicate sockets per component.
 */
class RealtimeEventBus {
  private ws: WebSocket | null = null;
  private listeners = new Set<EventListener>();
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private pingTimer: ReturnType<typeof setInterval> | null = null;
  private retryDelayMs = 1500;

  subscribe(listener: EventListener): () => void {
    this.listeners.add(listener);
    if (this.listeners.size === 1) {
      this.start();
    }
    return () => {
      this.listeners.delete(listener);
      if (this.listeners.size === 0) {
        this.stop();
      }
    };
  }

  private start(): void {
    if (typeof window === "undefined" || this.listeners.size === 0) return;
    if (!getSession()) return;
    this.connect();
    if (!this.pingTimer) {
      this.pingTimer = setInterval(() => {
        if (this.ws && this.ws.readyState === WebSocket.OPEN) {
          try {
            this.ws.send("ping");
          } catch {}
        }
      }, 25000);
    }
  }

  private stop(): void {
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    if (this.pingTimer) {
      clearInterval(this.pingTimer);
      this.pingTimer = null;
    }
    if (this.ws) {
      const sock = this.ws;
      this.ws = null;
      sock.onopen = null;
      sock.onmessage = null;
      sock.onerror = null;
      sock.onclose = null;
      if (sock.readyState === WebSocket.OPEN) {
        try {
          sock.close(1000, "No active listeners");
        } catch {}
      }
    }
    this.retryDelayMs = 1500;
  }

  private scheduleReconnect(): void {
    if (this.listeners.size === 0 || this.reconnectTimer) return;
    const delay = this.retryDelayMs;
    this.retryDelayMs = Math.min(30000, Math.round(this.retryDelayMs * 1.7));
    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null;
      this.connect();
    }, delay);
  }

  private connect(): void {
    if (typeof window === "undefined" || this.listeners.size === 0) return;
    if (this.ws && (this.ws.readyState === WebSocket.OPEN || this.ws.readyState === WebSocket.CONNECTING)) {
      return;
    }

    const session = getSession();
    if (!session) return;

    try {
      const sock = new WebSocket(resolveWebSocketUrl());
      this.ws = sock;

      sock.onopen = () => {
        this.retryDelayMs = 1500;
        if (this.listeners.size === 0) {
          this.stop();
          return;
        }
        try {
          sock.send("ping");
        } catch {}
      };

      sock.onmessage = (e) => {
        if (e.data === "pong") return;
        try {
          const payload: RealtimeEventPayload = JSON.parse(e.data);
          this.listeners.forEach((cb) => {
            try {
              cb(payload);
            } catch {}
          });
        } catch {}
      };

      sock.onclose = () => {
        if (this.ws === sock) {
          this.ws = null;
        }
        this.scheduleReconnect();
      };

      sock.onerror = () => {
        if (sock.readyState === WebSocket.OPEN) {
          try {
            sock.close();
          } catch {}
        }
      };
    } catch {
      this.scheduleReconnect();
    }
  }
}

const realtimeBus = new RealtimeEventBus();

export function useRealtimeEvents(onEvent?: (event: RealtimeEventPayload) => void) {
  const onEventRef = useRef(onEvent);

  useEffect(() => {
    onEventRef.current = onEvent;
  }, [onEvent]);

  useEffect(() => {
    const handler: EventListener = (payload) => {
      onEventRef.current?.(payload);
    };
    return realtimeBus.subscribe(handler);
  }, []);
}
