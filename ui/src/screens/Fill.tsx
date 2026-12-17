import { useEffect, useMemo, useState } from "react";
import { api, FillSettings, fmtInt, pct, Stats, thumb, useDebounced } from "../api";
import { NextButton, ScreenProps, StepHeader } from "../App";
import { Stat } from "./Scan";

type Row = {
  id: string; file: string; device: string; time: string; src: string; label: string; conf: string; reason: string;
  lat: number | null; lon: number | null; stop: number | null; rejected: boolean;
};
type Resp = { stats: Stats; filled: Record<string, number>; photos: Row[] };

const STRATS: { key: string; label: string; conf: string }[] = [
  { key: "track", label: "GPX track", conf: "high" },
  { key: "interp", label: "Same device, between its own GPS fixes", conf: "high" },
  { key: "xdev", label: "Nearest GPS fix from another device", conf: "high <5 min · medium <20 min" },
  { key: "stop", label: "Taken during a stop", conf: "medium" },
];

export default function Fill({ project, save, go }: ScreenProps) {
  const [f, setF] = useState<FillSettings>(project.settings.fill);
  useEffect(() => setF(project.settings.fill), [project.settings.fill]);
  const [filter, setFilter] = useState({ src: "", conf: "", show: "all" as "all" | "used" | "rejected" });
  const [track, setTrack] = useState("");
  const { value: data, error, loading } = useDebounced<Resp>(() => api<Resp>("/fill/preview", "POST", { fill: f }), [JSON.stringify(f)]);
  const dirty = JSON.stringify(f) !== JSON.stringify(project.settings.fill);
  const upd = (patch: Partial<FillSettings>) => setF((x) => ({ ...x, ...patch }));
  const rejects = new Set(f.rejects);
  const toggle = (ids: string[], reject: boolean) => {
    const s = new Set(f.rejects);
    ids.forEach((id) => (reject ? s.add(id) : s.delete(id)));
    upd({ rejects: [...s] });
  };

  const rows = useMemo(
    () =>
      (data?.photos || []).filter(
        (r) =>
          (!filter.src || r.src === filter.src) &&
          (!filter.conf || r.conf === filter.conf) &&
          (filter.show === "all" || (filter.show === "rejected") === rejects.has(r.id)),
      ),
    [data, filter, f.rejects],
  );
  const st = data?.stats;

  return (
    <section className="screen">
      <StepHeader
        title="Fill gaps"
        sub="Proposes a location for photos without GPS. Every proposal records how it was made; untick any you don't trust."
      >
        {dirty ? (
          <>
            <button className="btn" onClick={() => setF(project.settings.fill)}>
              Discard
            </button>
            <button className="btn primary" onClick={() => save({ fill: f })}>
              Save
            </button>
          </>
        ) : (
          <NextButton to="itinerary" go={go} />
        )}
      </StepHeader>

      {st && (
        <div className={`stats ${loading ? "loading" : ""}`}>
          <Stat n={st.gps} label="own GPS" sub={`${pct(st.gps, st.photos)}% of ${fmtInt(st.photos)}`} tone="good" />
          <Stat n={st.filled} label="filled in" sub={Object.entries(data!.filled).map(([k, v]) => `${k} ${v}`).join(" · ") || "none"} />
          <Stat n={st.unlocated} label="still unknown" tone={st.unlocated ? "warn" : undefined} sub={`${pct(st.located, st.photos)}% located`} />
        </div>
      )}

      <div className="card">
        <label className="check">
          <input type="checkbox" checked={f.enabled} onChange={(e) => upd({ enabled: e.target.checked })} />
          <span>Fill in missing locations</span>
        </label>
        <div className={`strats ${f.enabled ? "" : "off"}`}>
          {STRATS.map((s) => (
            <div key={s.key} className="strat">
              <label className="check">
                <input
                  type="checkbox"
                  disabled={s.key === "track" ? !f.track.length : false}
                  checked={s.key === "track" ? f.track.length > 0 : (f as any)[s.key]}
                  onChange={(e) => s.key !== "track" && upd({ [s.key]: e.target.checked } as any)}
                />
                <span>
                  {s.label} <small className="muted">confidence: {s.conf}</small>
                </span>
              </label>
              {s.key === "interp" && (
                <span className="inline">
                  within <NumIn v={f.interp_window} on={(v) => upd({ interp_window: v })} /> min, refuse above{" "}
                  <NumIn v={f.max_speed} on={(v) => upd({ max_speed: v })} /> km/h
                </span>
              )}
              {s.key === "xdev" && (
                <span className="inline">
                  within <NumIn v={f.xdev_window} on={(v) => upd({ xdev_window: v })} /> min
                </span>
              )}
              {s.key === "track" && (
                <span className="inline">
                  {f.track.map((t) => (
                    <span className="tag" key={t} title={t}>
                      {t.split("/").pop()}{" "}
                      <button className="link" onClick={() => upd({ track: f.track.filter((x) => x !== t) })}>
                        ×
                      </button>
                    </span>
                  ))}
                  <input className="mini wide" placeholder="/path/to/track.gpx" value={track} onChange={(e) => setTrack(e.target.value)} />
                  <button
                    className="btn small"
                    disabled={!track.trim().toLowerCase().endsWith(".gpx")}
                    onClick={() => {
                      upd({ track: [...f.track, track.trim()] });
                      setTrack("");
                    }}
                  >
                    Add GPX
                  </button>
                </span>
              )}
            </div>
          ))}
        </div>
      </div>

      <div className="card">
        <div className="card-head">
          <h3>Proposed locations {data && <span className="muted">· {fmtInt(rows.length)} shown</span>}</h3>
          <div className="row tight">
            <select value={filter.src} onChange={(e) => setFilter({ ...filter, src: e.target.value })}>
              <option value="">All methods</option>
              {STRATS.map((s) => (
                <option key={s.key} value={s.key}>
                  {s.label}
                </option>
              ))}
            </select>
            <select value={filter.conf} onChange={(e) => setFilter({ ...filter, conf: e.target.value })}>
              <option value="">Any confidence</option>
              <option value="high">High</option>
              <option value="medium">Medium</option>
              <option value="low">Low</option>
            </select>
            <select value={filter.show} onChange={(e) => setFilter({ ...filter, show: e.target.value as any })}>
              <option value="all">Used and unticked</option>
              <option value="used">Used only</option>
              <option value="rejected">Unticked only</option>
            </select>
            <button className="btn small" onClick={() => toggle(rows.map((r) => r.id), false)}>
              Tick all shown
            </button>
            <button className="btn small" onClick={() => toggle(rows.map((r) => r.id), true)}>
              Untick all shown
            </button>
          </div>
        </div>
        <div className="scroll">
          <table className="table fill">
            <thead>
              <tr>
                <th>Use</th>
                <th />
                <th>Photo</th>
                <th>Taken</th>
                <th>Method</th>
                <th>Why</th>
              </tr>
            </thead>
            <tbody>
              {rows.slice(0, 600).map((r) => (
                <tr key={r.id} className={rejects.has(r.id) ? "rejected" : ""}>
                  <td>
                    <input type="checkbox" checked={!rejects.has(r.id)} onChange={(e) => toggle([r.id], !e.target.checked)} />
                  </td>
                  <td>
                    <img className="thumb-sm" loading="lazy" src={thumb(r.id, 160)} alt="" />
                  </td>
                  <td>
                    {r.file}
                    <div className="small muted">{r.device}</div>
                  </td>
                  <td className="nowrap">{r.time}</td>
                  <td>
                    {rejects.has(r.id) ? (
                      <span className="tag">not used</span>
                    ) : (
                      <>
                        <span className={`conf ${r.conf}`}>{r.conf}</span> {r.label}
                      </>
                    )}
                  </td>
                  <td className="small">{r.reason}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {rows.length > 600 && <p className="muted">Showing the first 600; narrow the filters to see more.</p>}
        </div>
      </div>
      {error && <p className="error">{error}</p>}
    </section>
  );
}

export function NumIn({ v, on, step = 1 }: { v: number; on: (v: number) => void; step?: number }) {
  return <input className="mini num" type="number" step={step} value={v} onChange={(e) => on(+e.target.value)} />;
}
