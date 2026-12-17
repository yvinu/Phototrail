import { useEffect, useMemo, useState } from "react";
import { api, fmtInt, useDebounced } from "../api";
import { NextButton, ScreenProps, StepHeader } from "../App";
import { offMin, useWidth } from "../components/useWidth";

type Dev = {
  device: string; photos: number; with_gps: number; phone: boolean; first: string | null; last: string | null;
  offsets: { src: string; offset: string; n: number }[]; trip_offset: string; gps_clock_diff_min: number | null;
  setting: { offset: string; shift: string }; suggestions: { kind: string; text: string; value?: string }[];
  lane: [number, number][];
};
type Resp = { devices: Dev[]; zones: [number, string][]; days: string[] };
type Clocks = Record<string, { offset: string; shift: string }>;

const OFF_RE = /^[+-]\d{1,2}:?\d{2}$/;
const SHIFT_RE = /^[+-]?(\d+h)?(\d+m)?(\d+s)?$/;
const valid = (c: { offset: string; shift: string }) =>
  (!c.offset || OFF_RE.test(c.offset)) && (!c.shift || (SHIFT_RE.test(c.shift) && /\d/.test(c.shift)) || OFF_RE.test(c.shift));

export default function Devices({ project, save, go }: ScreenProps) {
  const [draft, setDraft] = useState<Clocks>(project.settings.clocks);
  useEffect(() => setDraft(project.settings.clocks), [project.settings.clocks]);
  const ok = Object.values(draft).every(valid);
  const { value: data, error, loading } = useDebounced<Resp>(
    () => (ok ? api<Resp>("/devices/preview", "POST", { clocks: draft }) : Promise.reject(new Error("Fix the highlighted value"))),
    [JSON.stringify(draft)],
  );
  const dirty = JSON.stringify(clean(draft)) !== JSON.stringify(clean(project.settings.clocks));
  const set = (dev: string, k: "offset" | "shift", v: string) =>
    setDraft((d) => ({ ...d, [dev]: { ...(d[dev] || { offset: "", shift: "" }), [k]: v.trim() } }));

  return (
    <section className="screen">
      <StepHeader
        title="Devices & clocks"
        sub="Each row is one camera or phone on a shared timeline. A camera whose clock was wrong shows up shifted against the others."
      >
        {dirty && (
          <>
            <button className="btn" onClick={() => setDraft(project.settings.clocks)}>
              Discard
            </button>
            <button className="btn primary" disabled={!ok} onClick={() => save({ clocks: draft })}>
              Save clock changes
            </button>
          </>
        )}
        {!dirty && <NextButton to="fill" go={go} />}
      </StepHeader>

      <div className={`card ${loading ? "loading" : ""}`}>
        {data ? <Lanes data={data} /> : <p className="muted">Loading…</p>}
        <p className="legend">
          <i className="dot gps" /> has GPS <i className="dot nogps" /> no GPS · days are in the trip's local time
        </p>
      </div>

      <div className="card">
        <table className="table devices">
          <thead>
            <tr>
              <th>Device</th>
              <th className="num">Photos</th>
              <th className="num">GPS</th>
              <th>Recorded time zone</th>
              <th title="The camera's clock showed local time of this zone (replaces what it recorded)">Clock was on UTC…</th>
              <th title="The clock was simply wrong by this much, e.g. -1h or +12m">Shift by</th>
            </tr>
          </thead>
          <tbody>
            {data?.devices.map((d) => {
              const c = draft[d.device] || { offset: "", shift: "" };
              return (
                <tr key={d.device}>
                  <td>
                    <b>{d.device}</b>
                    {d.phone && <span className="tag">phone</span>}
                    {d.suggestions.map((s, i) => (
                      <div key={i} className={`hint ${s.kind}`}>
                        {s.text}
                        {s.kind === "shift" && s.value && (
                          <button className="link" onClick={() => set(d.device, "shift", s.value!)}>
                            Apply
                          </button>
                        )}
                      </div>
                    ))}
                  </td>
                  <td className="num">{fmtInt(d.photos)}</td>
                  <td className="num">{fmtInt(d.with_gps)}</td>
                  <td>
                    {d.offsets.map((o) => (
                      <div key={o.src + o.offset} className="small">
                        UTC{o.offset} <span className="muted">{o.src === "inferred" ? "assumed from phones" : o.src === "override" ? "set here" : "recorded"} · {fmtInt(o.n)}</span>
                      </div>
                    ))}
                  </td>
                  <td>
                    <input
                      className={`mini ${c.offset && !OFF_RE.test(c.offset) ? "bad" : ""}`}
                      placeholder={d.trip_offset ? `e.g. ${d.trip_offset}` : "+03:00"}
                      value={c.offset}
                      onChange={(e) => set(d.device, "offset", e.target.value)}
                    />
                  </td>
                  <td>
                    <input
                      className={`mini ${c.shift && !valid({ offset: "", shift: c.shift }) ? "bad" : ""}`}
                      placeholder="e.g. -1h, +12m"
                      value={c.shift}
                      onChange={(e) => set(d.device, "shift", e.target.value)}
                    />
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {error && <p className="error">{error}</p>}
    </section>
  );
}

const clean = (c: Clocks) =>
  Object.fromEntries(Object.entries(c).filter(([, v]) => v.offset || v.shift).sort(([a], [b]) => a.localeCompare(b)));

function Lanes({ data }: { data: Resp }) {
  const [ref, width] = useWidth<HTMLDivElement>();
  const LEFT = 150, ROW = 30, TOP = 22;
  const all = data.devices.flatMap((d) => d.lane.map((x) => x[0]));
  const t0 = Math.min(...all), t1 = Math.max(...all);
  const pad = Math.max((t1 - t0) * 0.01, 60_000);
  const lo = t0 - pad, hi = t1 + pad;
  const x = (t: number) => LEFT + ((t - lo) / (hi - lo)) * (width - LEFT - 8);
  const zoneAt = (t: number) => {
    let z = data.zones[0]?.[1] || "+00:00";
    for (const [zt, o] of data.zones) if (zt <= t) z = o;
    return offMin(z);
  };
  // local midnights
  const days = useMemo(
    () =>
      data.days.map((d) => {
        const guess = Date.parse(d + "T00:00:00Z");
        return { d, t: guess - zoneAt(guess) * 60_000 };
      }),
    [data],
  );
  const h = TOP + data.devices.length * ROW + 6;
  if (!all.length) return <p className="muted">No dated photos.</p>;
  return (
    <div ref={ref} className="lanes">
      <svg width={width} height={h}>
        {days.map(({ d, t }, i) => {
          const next = days[i + 1]?.t ?? hi;
          const xa = Math.max(x(t), LEFT), xb = Math.min(x(next), width - 8);
          return (
            <g key={d}>
              <rect x={xa} y={TOP - 4} width={Math.max(0, xb - xa)} height={h - TOP} className={i % 2 ? "band odd" : "band"} />
              {xb - xa > 50 && (
                <text x={xa + 4} y={13} className="axis">
                  {new Date(d + "T12:00:00Z").toLocaleDateString("en-GB", { weekday: "short", day: "numeric", month: "short", timeZone: "UTC" })}
                </text>
              )}
            </g>
          );
        })}
        {data.devices.map((d, i) => {
          const y = TOP + i * ROW + ROW / 2;
          return (
            <g key={d.device}>
              <text x={8} y={y + 4} className="lane-label">
                {d.device.length > 20 ? d.device.slice(0, 19) + "…" : d.device}
              </text>
              <line x1={LEFT} x2={width - 8} y1={y} y2={y} className="lane-line" />
              {d.lane.map(([t, g], k) => (
                <circle key={k} cx={x(t)} cy={y} r={2.6} className={g ? "pt gps" : "pt nogps"} />
              ))}
            </g>
          );
        })}
      </svg>
    </div>
  );
}
