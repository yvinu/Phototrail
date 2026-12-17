import { useCallback, useEffect, useRef, useState } from "react";
import { api, ClusterSettings, Edit, fmtInt, Itinerary, Job, StopT, thumb, useDebounced, useJob } from "../api";
import { NextButton, ScreenProps, StepHeader } from "../App";
import TripMap from "../components/TripMap";
import DayTimeline from "../components/DayTimeline";

export default function ItineraryScreen({ project, save, go, refresh }: ScreenProps) {
  const [c, setC] = useState<ClusterSettings>(project.settings.cluster);
  useEffect(() => setC(project.settings.cluster), [project.settings.cluster]);
  const [version, setVersion] = useState(0);
  const [selected, setSelected] = useState<number | null>(null);
  const [showSettings, setShowSettings] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const { value: it, error, loading } = useDebounced<Itinerary>(
    () => api<Itinerary>("/itinerary/preview", "POST", { cluster: c }),
    [JSON.stringify(c), version],
  );
  const dirty = JSON.stringify(c) !== JSON.stringify(project.settings.cluster);
  const reload = () => setVersion((v) => v + 1);
  const [job, setJob] = useJob((j) => (j.status === "done" ? reload() : setErr(j.error)));

  const edit = async (e: Omit<Edit, "id">) => {
    setErr(null);
    try {
      await api("/edits", "POST", e);
      await refresh();
      reload();
    } catch (x: any) {
      setErr(x.message);
    }
  };
  const undo = async (id: number) => {
    await api(`/edits/${id}`, "DELETE");
    await refresh();
    reload();
  };
  const lookup = async () => {
    setErr(null);
    try {
      setJob(await api<Job>("/lookup", "POST", { patient: false }));
    } catch (x: any) {
      setErr(x.message);
    }
  };
  const select = useCallback((id: number) => setSelected(id), []);

  const stops = it?.stops || [];
  const unnamed = it ? (it.online ? it.lookups_missing : 0) : 0;
  const looking = job?.status === "running";

  return (
    <section className="screen wide">
      <StepHeader
        title="Itinerary"
        sub={
          it
            ? `${stops.length} stops over ${it.days.length} days · ${fmtInt(it.stats.located)} of ${fmtInt(it.stats.photos)} photos located · ≈${Math.round(it.stats.km)} km`
            : "Building…"
        }
      >
        {it?.online && (
          <button className={`btn ${unnamed ? "primary" : ""}`} onClick={lookup} disabled={looking}>
            {looking ? "Looking up names…" : unnamed ? `Look up ${unnamed} place name${unnamed > 1 ? "s" : ""}` : "Refresh place names"}
          </button>
        )}
        <button className={`btn ${showSettings ? "on" : ""}`} onClick={() => setShowSettings((s) => !s)}>
          Grouping…
        </button>
        <NextButton to="export" go={go} disabled={dirty} />
      </StepHeader>

      {showSettings && (
        <div className="card cluster">
          <Slider label="Spread of a stop" unit="km" v={c.dist_km} min={0.2} max={5} step={0.05} on={(v) => setC({ ...c, dist_km: v })}
            help="A photo further than this from the stop's middle starts a new stop." />
          <Slider label="Idle time" unit="min" v={c.gap_min} min={15} max={360} step={5} on={(v) => setC({ ...c, gap_min: v })}
            help="No photos for this long starts a new stop." />
          <Slider label="Move distance" unit="km" v={c.hop_km} min={0.1} max={3} step={0.05} on={(v) => setC({ ...c, hop_km: v })}
            help="…moving this far from the previous photo…" />
          <Slider label="…after" unit="min" v={c.hop_min} min={5} max={120} step={5} on={(v) => setC({ ...c, hop_min: v })}
            help="…this long after it means you moved on." />
          <div className="row tight">
            <button className="btn" disabled={!dirty} onClick={() => setC(project.settings.cluster)}>
              Reset
            </button>
            <button className="btn primary" disabled={!dirty} onClick={() => save({ cluster: c })}>
              Save grouping
            </button>
            {loading && <span className="muted">updating…</span>}
          </div>
        </div>
      )}

      {looking && <pre className="log">{job!.lines.slice(-4).join("\n") || "Starting…"}</pre>}
      {it && it.route.length > 0 && <p className="route">{it.route.join(" → ")}</p>}

      <div className={`itin ${loading ? "loading" : ""}`}>
        <div className="stoplist">
          {stops.map((s, i) => (
            <StopCard
              key={s.id + ":" + s.photos[0]?.id}
              s={s}
              color={it!.days[s.day]?.color}
              open={s.id === selected}
              onOpen={() => setSelected(s.id === selected ? null : s.id)}
              prev={stops[i - 1]}
              next={stops[i + 1]}
              edit={edit}
            />
          ))}
        </div>
        <div className="viz">
          {it && <TripMap stops={stops} days={it.days} points={it.points} selected={selected} onSelect={select} online={it.online} />}
          {it && <DayTimeline stops={stops} days={it.days} selected={selected} onSelect={select} />}
          {it && project.edits.length > 0 && (
            <div className="card edits">
              <h3>Your changes</h3>
              <ul>
                {project.edits.map((e) => (
                  <li key={e.id} className={it.stale.includes(e.id) ? "stale" : ""}>
                    {e.label || e.op}
                    {it.stale.includes(e.id) && <span className="tag warn" title="Its photos are no longer in any stop">no longer applies</span>}
                    <button className="link" onClick={() => undo(e.id)}>
                      Undo
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      </div>
      {(error || err) && <p className="error">{err || error}</p>}
    </section>
  );
}

function Slider({ label, unit, v, min, max, step, on, help }: { label: string; unit: string; v: number; min: number; max: number; step: number; on: (v: number) => void; help: string }) {
  return (
    <label className="slider" title={help}>
      <span>
        {label} <b>{v} {unit}</b>
      </span>
      <input type="range" min={min} max={max} step={step} value={v} onChange={(e) => on(+e.target.value)} />
      <small className="muted">{help}</small>
    </label>
  );
}

function StopCard({ s, color, open, onOpen, prev, next, edit }: {
  s: StopT; color?: string; open: boolean; onOpen: () => void; prev?: StopT; next?: StopT; edit: (e: Omit<Edit, "id">) => void;
}) {
  const [name, setName] = useState(s.name);
  const [pick, setPick] = useState<number | null>(null);
  useEffect(() => setName(s.name), [s.name]);
  // a split or merge changes this stop's photos: forget the picked split point
  const sig = s.photos.length + ":" + (s.photos[s.photos.length - 1]?.id ?? "");
  useEffect(() => setPick(null), [sig]);
  const picked = pick !== null ? s.photos[pick] : undefined;
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (open) ref.current?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }, [open]);
  const first = s.photos[0];
  const hm = (iso: string) => iso.slice(11, 16);
  const day = new Date(s.start.slice(0, 10) + "T12:00:00Z").toLocaleDateString("en-GB", { weekday: "short", day: "numeric", month: "short", timeZone: "UTC" });
  const status =
    s.status === "pending" ? <span className="tag warn" title="Landmark data couldn't be fetched yet">name pending</span>
    : s.status === "manual" ? <span className="tag">renamed</span>
    : s.status === "fallback" ? <span className="tag" title="No landmark here; named after the street or area">street/area</span> : null;
  return (
    <div ref={ref} className={`stop ${open ? "open" : ""} ${s.kind}`} style={{ ["--c" as any]: color }}>
      <button className="stop-head" onClick={onOpen}>
        <span className="sid">{s.id}</span>
        <span className="sname">
          <b>{s.name}</b>
          <small>
            {day} · {hm(s.start)}–{hm(s.end)} · {s.photos.length} photos{s.kind !== "visit" ? ` · ${s.kind}` : ""}
            {s.locality ? ` · ${s.locality}` : ""}
          </small>
        </span>
        {status}
      </button>
      {open && (
        <div className="stop-body">
          <form
            className="row tight"
            onSubmit={(e) => {
              e.preventDefault();
              if (name.trim() && name !== s.name) edit({ op: "rename", photo: first.path, name: name.trim(), label: `Renamed stop ${s.id} to “${name.trim()}”` });
            }}
          >
            <input value={name} onChange={(e) => setName(e.target.value)} aria-label="Stop name" />
            <button className="btn small" disabled={!name.trim() || name === s.name}>
              Rename
            </button>
          </form>
          {s.highlights.length > 0 && <p className="small muted">Also: {s.highlights.join(" · ")}</p>}
          <div className="row tight">
            <button className="btn small" disabled={!prev} onClick={() => prev && edit({ op: "merge", a: prev.photos[0].path, b: first.path, label: `Merged stops ${prev.id} and ${s.id}` })}>
              ↑ Merge with {prev ? prev.id : "previous"}
            </button>
            <button className="btn small" disabled={!next} onClick={() => next && edit({ op: "merge", a: first.path, b: next.photos[0].path, label: `Merged stops ${s.id} and ${next.id}` })}>
              ↓ Merge with {next ? next.id : "next"}
            </button>
            <button
              className="btn small"
              disabled={!picked || pick === 0}
              title="Pick a photo below: it and everything after it become a new stop"
              onClick={() => picked && edit({ op: "split", at: picked.path, label: `Split stop ${s.id} at ${picked.time}` })}
            >
              ✂ Split {picked && pick ? `at ${picked.time}` : "here…"}
            </button>
          </div>
          <p className="small muted">{pick === null ? "Click a photo to split the stop there." : pick === 0 ? "That's the first photo; pick a later one." : ""}</p>
          <div className="strip">
            {s.photos.map((p, i) => (
              <button key={p.id} className={`ph ${i === pick ? "sel" : ""} ${pick !== null && i > pick ? "after" : ""}`} onClick={() => setPick(i === pick ? null : i)} title={`${p.file} · ${p.time} · ${p.device}${p.src !== "gps" ? " · location " + p.src : ""}`}>
                <img loading="lazy" src={thumb(p.id, 200)} alt="" />
                <span>{p.time}</span>
                {p.src !== "gps" && <i className="inferred" />}
              </button>
            ))}
          </div>
          <p className="small muted">
            {Object.entries(s.devices).map(([d, n]) => `${d}: ${n}`).join(" · ")} · {s.gps} with own GPS · radius {s.radius} km
          </p>
        </div>
      )}
    </div>
  );
}
