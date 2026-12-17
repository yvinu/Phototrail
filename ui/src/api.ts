// Thin client for the local Phototrail server (phototrail/server.py).
import { useEffect, useRef, useState } from "react";

export class ApiError extends Error {}

export async function api<T = any>(path: string, method = "GET", body?: unknown): Promise<T> {
  const r = await fetch("/api" + path, {
    method,
    headers: { "X-Phototrail": "1", ...(body !== undefined ? { "Content-Type": "application/json" } : {}) },
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new ApiError(data.error || `${r.status} ${r.statusText}`);
  return data as T;
}

export const thumb = (id: string, size = 400) => `/api/thumb/${id}?s=${size}`;

// ---------- shapes returned by the server
export type Settings = {
  title: string;
  folders: string[];
  include_video: boolean;
  online: boolean;
  lang: string;
  clocks: Record<string, { offset: string; shift: string }>;
  default_offset: string;
  fill: FillSettings;
  cluster: ClusterSettings;
  export: { out: string; outputs: string[]; thumbs: number };
  step: Step;
};
export type FillSettings = {
  enabled: boolean; track: string[]; track_window: number; interp: boolean; interp_window: number;
  max_speed: number; xdev: boolean; xdev_window: number; stop: boolean; rejects: string[];
};
export type ClusterSettings = { dist_km: number; gap_min: number; hop_km: number; hop_min: number };
export type Edit = { id: number; op: "split" | "merge" | "rename"; at?: string; a?: string; b?: string; photo?: string; name?: string; label?: string };
export type ProjectState = { open: boolean; path: string; settings: Settings; scanned: boolean; edits: Edit[] };
export type Step = "sources" | "scan" | "devices" | "fill" | "itinerary" | "export";

export type Job = {
  id: string; kind: string; status: "running" | "done" | "error"; lines: string[];
  progress: { done: number; total: number; cached: number } | null; result: any; error: string | null; elapsed: number;
};

export type Stats = { photos: number; devices: number; gps: number; located: number; filled: number; unlocated: number; duplicates: number; km: number };

export type StopPhoto = { id: string; file: string; path: string; time: string; src: string; device: string };
export type StopT = {
  id: number; name: string; status: string; kind: string; locality: string; region: string; highlights: string[];
  lat: number; lon: number; radius: number; start: string; end: string; day: number; startMin: number; endMin: number;
  photos: StopPhoto[]; gps: number; devices: Record<string, number>;
};
export type Day = { label: string; date: string; color: string; stops: number[] };
export type Itinerary = {
  stops: StopT[]; points: [number, number, number, number][]; stats: Stats; route: string[]; days: Day[];
  edits: Edit[]; stale: number[]; lookups_missing: number; online: boolean;
};

// ---------- hooks
/** Poll a background job until it finishes. */
export function useJob(onDone?: (j: Job) => void) {
  const [job, setJob] = useState<Job | null>(null);
  const done = useRef(onDone);
  done.current = onDone;
  useEffect(() => {
    if (!job || job.status !== "running") return;
    const t = setTimeout(async () => {
      try {
        const j = await api<Job>(`/jobs/${job.id}`);
        setJob(j);
        if (j.status !== "running") done.current?.(j);
      } catch {
        /* server restarting: keep polling */
        setJob({ ...job });
      }
    }, 600);
    return () => clearTimeout(t);
  }, [job]);
  return [job, setJob] as const;
}

/** Re-run `fn` when `deps` settle for `ms` (live previews while dragging sliders). */
export function useDebounced<T>(fn: () => Promise<T>, deps: unknown[], ms = 250) {
  const [value, setValue] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const seq = useRef(0);
  useEffect(() => {
    const n = ++seq.current;
    setLoading(true);
    const t = setTimeout(() => {
      fn().then(
        (v) => { if (n === seq.current) { setValue(v); setError(null); setLoading(false); } },
        (e) => { if (n === seq.current) { setError(String(e.message || e)); setLoading(false); } },
      );
    }, ms);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
  return { value, error, loading, setValue };
}

export const fmtInt = (n: number) => n.toLocaleString("en-US");
export const pct = (a: number, b: number) => (b ? Math.round((100 * a) / b) : 0);
