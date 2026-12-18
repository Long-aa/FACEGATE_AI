"use client";

/**
 * Polyphonic Web Audio API Siren & PACS Sound Synthesizer for FaceGate AI.
 * Supports independent parallel alarm buses so simultaneous door alarms
 * (e.g. Forced Entry continuous siren + Door Held Open continuous "tít tít tít" on another door)
 * mix cleanly and can be started/stopped per door or globally.
 */

export type SoundProfile =
  | "P1"
  | "P1_LOOP"
  | "P2"
  | "P2_LOOP"
  | "P3"
  | "P4"
  | "GRANTED"
  | "DENIED";

const STORAGE_KEY_ENABLED = "facegate_alert_sound_enabled";
const STORAGE_KEY_VOLUME = "facegate_alert_sound_volume";

type Listener = (state: { enabled: boolean; isSirenPlaying: boolean; volume: number }) => void;

class FaceGateSoundEngine {
  private ctx: AudioContext | null = null;
  private enabled = true;
  private volume = 0.75;
  private singleSirenPlaying = false;
  private stopTimeout: ReturnType<typeof setTimeout> | null = null;

  // Dual independent continuous alarm buses
  private sirenSources = new Set<string>();
  private sirenTimer: ReturnType<typeof setInterval> | null = null;
  private sirenNodes: AudioNode[] = [];

  private beepSources = new Set<string>();
  private beepTimer: ReturnType<typeof setInterval> | null = null;
  private beepNodes: AudioNode[] = [];

  private transientNodes: AudioNode[] = [];
  private listeners = new Set<Listener>();
  private initialized = false;
  private recentDedupKeys = new Map<string, number>();

  private ensureInit() {
    if (this.initialized || typeof window === "undefined") return;
    this.initialized = true;
    try {
      const saved = window.localStorage.getItem(STORAGE_KEY_ENABLED);
      if (saved !== null) {
        this.enabled = saved === "true";
      }
      const savedVol = window.localStorage.getItem(STORAGE_KEY_VOLUME);
      if (savedVol !== null) {
        const parsed = parseFloat(savedVol);
        if (!Number.isNaN(parsed) && parsed >= 0 && parsed <= 1) {
          this.volume = parsed;
        }
      }
    } catch {}
  }

  private getContext(): AudioContext | null {
    if (typeof window === "undefined") return null;
    const AudioCtx = window.AudioContext || (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!AudioCtx) return null;
    if (!this.ctx || this.ctx.state === "closed") {
      this.ctx = new AudioCtx();
    }
    if (this.ctx.state === "suspended") {
      this.ctx.resume().catch(() => {});
    }
    return this.ctx;
  }

  private isAnyLoopPlaying(): boolean {
    return this.sirenTimer !== null || this.beepTimer !== null || this.singleSirenPlaying;
  }

  private emit() {
    const snapshot = this.getState();
    this.listeners.forEach((fn) => {
      try {
        fn(snapshot);
      } catch {}
    });
  }

  public getState() {
    this.ensureInit();
    return {
      enabled: this.enabled,
      isSirenPlaying: this.isAnyLoopPlaying(),
      volume: this.volume,
    };
  }

  public subscribe(listener: Listener): () => void {
    this.ensureInit();
    this.listeners.add(listener);
    listener(this.getState());
    return () => {
      this.listeners.delete(listener);
    };
  }

  public setEnabled(next: boolean) {
    this.ensureInit();
    this.enabled = next;
    try {
      window.localStorage.setItem(STORAGE_KEY_ENABLED, next ? "true" : "false");
    } catch {}
    if (!next) {
      this.stop();
    } else {
      this.emit();
    }
  }

  public setVolume(next: number) {
    this.ensureInit();
    this.volume = Math.max(0, Math.min(1, next));
    try {
      window.localStorage.setItem(STORAGE_KEY_VOLUME, String(this.volume));
    } catch {}
    this.emit();
  }

  private disposeNodeList(nodes: AudioNode[]) {
    for (const node of nodes) {
      try {
        if ("stop" in node && typeof (node as OscillatorNode).stop === "function") {
          (node as OscillatorNode).stop();
        }
        node.disconnect();
      } catch {}
    }
    nodes.length = 0;
  }

  private haltSirenBus() {
    if (this.sirenTimer) {
      clearInterval(this.sirenTimer);
      this.sirenTimer = null;
    }
    this.disposeNodeList(this.sirenNodes);
  }

  private haltBeepBus() {
    if (this.beepTimer) {
      clearInterval(this.beepTimer);
      this.beepTimer = null;
    }
    this.disposeNodeList(this.beepNodes);
  }

  public stopSource(sourceKey: string) {
    if (!sourceKey) return;
    let changed = false;
    if (this.sirenSources.delete(sourceKey) && this.sirenSources.size === 0) {
      this.haltSirenBus();
      changed = true;
    }
    if (this.beepSources.delete(sourceKey) && this.beepSources.size === 0) {
      this.haltBeepBus();
      changed = true;
    }
    if (changed) {
      this.emit();
    }
  }

  public stop() {
    this.sirenSources.clear();
    this.beepSources.clear();
    this.haltSirenBus();
    this.haltBeepBus();
    if (this.stopTimeout) {
      clearTimeout(this.stopTimeout);
      this.stopTimeout = null;
    }
    this.disposeNodeList(this.transientNodes);
    this.singleSirenPlaying = false;
    this.emit();
  }

  private scheduleTone(
    ctx: AudioContext,
    bucket: AudioNode[],
    options: {
      type: OscillatorType;
      freqStart: number;
      freqEnd?: number;
      startOffset: number;
      duration: number;
      gainPeak: number;
    }
  ) {
    const start = ctx.currentTime + options.startOffset;
    const end = start + options.duration;
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();

    osc.type = options.type;
    osc.frequency.setValueAtTime(options.freqStart, start);
    if (options.freqEnd !== undefined) {
      osc.frequency.linearRampToValueAtTime(options.freqEnd, end);
    }

    const scaledGain = Math.max(0.005, options.gainPeak * this.volume);
    gain.gain.setValueAtTime(0.001, start);
    gain.gain.linearRampToValueAtTime(scaledGain, start + Math.min(0.02, options.duration * 0.2));
    gain.gain.setValueAtTime(scaledGain, Math.max(start + 0.02, end - 0.03));
    gain.gain.exponentialRampToValueAtTime(0.0008, end);

    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.start(start);
    osc.stop(end + 0.02);

    bucket.push(osc, gain);
    osc.onended = () => {
      try {
        osc.disconnect();
        gain.disconnect();
      } catch {}
    };
  }

  private playSirenCycle(ctx: AudioContext, bucket: AudioNode[]) {
    // Low/mid-band security siren sweep (680-1280Hz) leaving upper register clear for P2 beeps
    this.scheduleTone(ctx, bucket, { type: "sawtooth", freqStart: 680, freqEnd: 1260, startOffset: 0.0, duration: 0.48, gainPeak: 0.20 });
    this.scheduleTone(ctx, bucket, { type: "sawtooth", freqStart: 1260, freqEnd: 680, startOffset: 0.48, duration: 0.48, gainPeak: 0.20 });
    this.scheduleTone(ctx, bucket, { type: "sawtooth", freqStart: 680, freqEnd: 1300, startOffset: 0.96, duration: 0.48, gainPeak: 0.21 });
    this.scheduleTone(ctx, bucket, { type: "sawtooth", freqStart: 1300, freqEnd: 660, startOffset: 1.44, duration: 0.48, gainPeak: 0.20 });
  }

  private playBeepLoopCycle(ctx: AudioContext, bucket: AudioNode[]) {
    // High-pitched crisp "tít tít tít" (2250Hz) designed to cut cleanly even alongside active sirens
    [0.0, 0.14, 0.28].forEach((offset) => {
      this.scheduleTone(ctx, bucket, { type: "triangle", freqStart: 2250, freqEnd: 2200, startOffset: offset, duration: 0.085, gainPeak: 0.20 });
      this.scheduleTone(ctx, bucket, { type: "square", freqStart: 2250, startOffset: offset, duration: 0.08, gainPeak: 0.07 });
    });
  }

  public startLoop(profile: "P1_LOOP" | "P2_LOOP", sourceKey = "global", force = false): boolean {
    this.ensureInit();
    if (!force && !this.enabled) return false;

    const ctx = this.getContext();
    if (!ctx) return false;

    if (profile === "P1_LOOP") {
      // Only clear held-open beep if THIS SAME door escalated into forced-entry
      if (sourceKey.startsWith("door:") && this.beepSources.delete(sourceKey) && this.beepSources.size === 0) {
        this.haltBeepBus();
      }
      this.sirenSources.add(sourceKey);
      if (!this.sirenTimer) {
        this.playSirenCycle(ctx, this.sirenNodes);
        this.sirenTimer = setInterval(() => {
          const loopCtx = this.getContext();
          if (loopCtx) {
            this.playSirenCycle(loopCtx, this.sirenNodes);
          }
        }, 1950);
      }
      this.emit();
      return true;
    }

    if (profile === "P2_LOOP") {
      if (sourceKey.startsWith("door:") && this.sirenSources.delete(sourceKey) && this.sirenSources.size === 0) {
        this.haltSirenBus();
      }
      this.beepSources.add(sourceKey);
      if (!this.beepTimer) {
        this.playBeepLoopCycle(ctx, this.beepNodes);
        this.beepTimer = setInterval(() => {
          const loopCtx = this.getContext();
          if (loopCtx) {
            this.playBeepLoopCycle(loopCtx, this.beepNodes);
          }
        }, 900);
      }
      this.emit();
      return true;
    }

    return false;
  }

  /**
   * Play a sound profile. Pass `force=true` when triggered from a manual button
   * so the user hears feedback immediately even if background auto-alerts are muted.
   */
  public play(profile: SoundProfile, force = false, sourceKey = "global"): boolean {
    this.ensureInit();
    if (!force && !this.enabled) return false;

    if (profile === "P1_LOOP" || profile === "P2_LOOP") {
      return this.startLoop(profile, sourceKey, force);
    }

    const ctx = this.getContext();
    if (!ctx) return false;

    if (profile === "P1") {
      if (this.sirenTimer) return true; // Continuous forced siren already active
      if (this.stopTimeout) clearTimeout(this.stopTimeout);
      this.singleSirenPlaying = true;
      this.playSirenCycle(ctx, this.transientNodes);
      this.emit();
      this.stopTimeout = setTimeout(() => {
        this.singleSirenPlaying = false;
        this.emit();
      }, 2000);
      return true;
    }

    if (profile === "P2") {
      if (this.beepTimer) return true; // Continuous held-open beep already active
      this.playBeepLoopCycle(ctx, this.transientNodes);
      return true;
    }

    if (profile === "P3") {
      this.scheduleTone(ctx, this.transientNodes, { type: "triangle", freqStart: 740, startOffset: 0.0, duration: 0.13, gainPeak: 0.16 });
      this.scheduleTone(ctx, this.transientNodes, { type: "triangle", freqStart: 560, startOffset: 0.16, duration: 0.18, gainPeak: 0.15 });
      return true;
    }

    if (profile === "P4") {
      this.scheduleTone(ctx, this.transientNodes, { type: "sine", freqStart: 587.33, startOffset: 0.0, duration: 0.18, gainPeak: 0.12 });
      return true;
    }

    if (profile === "GRANTED") {
      this.scheduleTone(ctx, this.transientNodes, { type: "sine", freqStart: 1046.5, startOffset: 0.0, duration: 0.09, gainPeak: 0.14 });
      this.scheduleTone(ctx, this.transientNodes, { type: "sine", freqStart: 1318.5, startOffset: 0.1, duration: 0.16, gainPeak: 0.15 });
      return true;
    }

    if (profile === "DENIED") {
      this.scheduleTone(ctx, this.transientNodes, { type: "sawtooth", freqStart: 220, freqEnd: 180, startOffset: 0.0, duration: 0.15, gainPeak: 0.15 });
      this.scheduleTone(ctx, this.transientNodes, { type: "sawtooth", freqStart: 196, freqEnd: 155, startOffset: 0.19, duration: 0.22, gainPeak: 0.16 });
      return true;
    }

    return false;
  }

  public playForAlert(priority?: string, severity?: string, alertType?: string, doorId?: string) {
    const prio = (priority || "").toUpperCase();
    const sev = (severity || "").toUpperCase();
    const t = (alertType || "").toUpperCase();
    if (t.includes("LOCKDOWN") || t.includes("PHONG TỎA") || t.includes("EVACUATE") || t.includes("SƠ TÁN")) {
      return this.play("P1_LOOP", false, "emergency");
    }
    const sourceKey = doorId ? `door:${doorId}` : "alert:global";
    if (t.includes("FORCED") || t.includes("PHÁ KHÓA") || t.includes("CẠY CỬA")) {
      return this.play("P1_LOOP", false, sourceKey);
    }
    if (t.includes("HELD") || t.includes("GIỮ CỬA")) {
      return this.play("P2_LOOP", false, sourceKey);
    }
    if (prio === "P1" || sev === "CRITICAL") {
      return this.play("P1");
    }
    if (prio === "P2") {
      return this.play("P2");
    }
    if (prio === "P4" || sev === "INFO") {
      return this.play("P4");
    }
    return this.play("P3");
  }

  public playOnce(
    dedupKey: string,
    profile: SoundProfile,
    windowMs = 1500,
    force = false,
    sourceKey = "global"
  ): boolean {
    const now = Date.now();
    const last = this.recentDedupKeys.get(dedupKey);
    if (last !== undefined && now - last < windowMs) {
      return false;
    }
    this.recentDedupKeys.set(dedupKey, now);
    if (this.recentDedupKeys.size > 100) {
      for (const [k, ts] of this.recentDedupKeys.entries()) {
        if (now - ts > 10000) this.recentDedupKeys.delete(k);
      }
    }
    return this.play(profile, force, sourceKey);
  }

  public playForRecognition(result?: string, message?: string, dedupKey?: string): boolean {
    const res = (result || "").toUpperCase();
    const msg = (message || "").toLowerCase();
    let profile: SoundProfile = "DENIED";
    if (msg.includes("spoof") || msg.includes("giả mạo") || res === "SPOOF_ATTEMPT" || res === "SPOOF_DETECTED" || res === "LIVENESS_FAILED") {
      profile = "P1";
    } else if (res === "GRANTED" || res === "AUTHORIZED") {
      profile = "GRANTED";
    } else if (res === "UNAUTHORIZED" || res === "ACCESS_DENIED" || res === "INACTIVE_USER") {
      profile = "P2";
    } else if (res === "UNKNOWN" || res === "MULTIPLE_FACES" || res === "LOW_CONFIDENCE") {
      profile = "P3";
    }
    if (dedupKey) {
      return this.playOnce(dedupKey, profile, 1800);
    }
    return this.play(profile);
  }

  public playForDoorState(state?: string, dedupKey?: string, doorId?: string, lastEvent?: string): boolean {
    const st = (state || "").toUpperCase();
    const doorSource = doorId ? `door:${doorId}` : "door:global";

    if (st === "LOCKED" || st === "CLOSED") {
      if (doorId) {
        this.stopSource(doorSource);
      }
      if (lastEvent && lastEvent.toUpperCase().includes("EMERGENCY_RESET")) {
        this.stopSource("emergency");
      }
      return false;
    }

    let profile: SoundProfile | null = null;
    let sourceKey = doorSource;
    if (st === "FORCED_OPEN_ALARM") {
      profile = "P1_LOOP";
    } else if (st === "EMERGENCY_UNLOCKED" || st === "EMERGENCY_LOCKED") {
      profile = "P1_LOOP";
      sourceKey = "emergency";
    } else if (st === "HELD_OPEN_WARNING") {
      profile = "P2_LOOP";
    }
    if (!profile) return false;
    if (dedupKey) {
      return this.playOnce(dedupKey, profile, 1200, false, sourceKey);
    }
    return this.play(profile, false, sourceKey);
  }
}

export const soundEngine = new FaceGateSoundEngine();
