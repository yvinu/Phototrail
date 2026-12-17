import { useState } from "react";
import { api, Job, useJob } from "../api";
import { ScreenProps, StepHeader } from "../App";
import { NumIn } from "./Fill";

const OUTPUTS: { key: string; file: string; label: string }[] = [
  { key: "html", file: "trip.html", label: "Trip page: map, timeline and stop cards in one file you can open anywhere" },
  { key: "markdown", file: "itinerary.md", label: "Itinerary as a Markdown table" },
  { key: "stops", file: "stops.csv", label: "Stops (CSV)" },
  { key: "photos", file: "photos.csv", label: "Every photo with time, location and how it was placed (CSV)" },
  { key: "distinct", file: "distinct_locations.csv", label: "Distinct locations (CSV)" },
  { key: "gpx", file: "route.gpx", label: "Route for GPS apps and Google Earth (GPX)" },
];

export default function Export({ project, save, refresh }: ScreenProps) {
  const e = project.settings.export;
  const [out, setOut] = useState(e.out);
  const [err, setErr] = useState<string | null>(null);
  const [job, setJob] = useJob((j) => {
    if (j.status === "error") setErr(j.error);
    else {
      setOut(j.result.out);
      refresh();
    }
  });
  const sel = new Set(e.outputs);
  const toggle = (k: string) => {
    sel.has(k) ? sel.delete(k) : sel.add(k);
    save({ export: { ...e, outputs: OUTPUTS.map((o) => o.key).filter((x) => sel.has(x)) } });
  };
  const browse = async () => {
    const r = await api<{ path: string | null }>("/pick-folder", "POST", { prompt: "Where should the report go?" });
    if (r.path) {
      setOut(r.path);
      save({ export: { ...e, out: r.path } });
    }
  };
  const run = async () => {
    setErr(null);
    try {
      setJob(await api<Job>("/export", "POST", { out: out || undefined, outputs: e.outputs }));
    } catch (x: any) {
      setErr(x.message);
    }
  };
  const openOut = (file?: string) => api("/open-output", "POST", { file }).catch((x) => setErr(x.message));
  const running = job?.status === "running";
  const done = job?.status === "done" ? job.result : null;

  return (
    <section className="screen">
      <StepHeader title="Export" sub="Writes the itinerary to a folder. Exporting again overwrites the files there; your photos are never touched.">
        <button className="btn primary" disabled={running || !e.outputs.length} onClick={run}>
          {running ? "Exporting…" : "Export"}
        </button>
      </StepHeader>

      <div className="card">
        <label className="field">
          <span>Folder</span>
          <div className="row tight">
            <input
              placeholder={`Default: next to the project file, named “${project.settings.title || "trip"}”`}
              value={out}
              onChange={(x) => setOut(x.target.value)}
              onBlur={() => out !== e.out && save({ export: { ...e, out } })}
            />
            <button className="btn" onClick={browse}>
              Choose…
            </button>
          </div>
        </label>
        <p className="small muted">
          The folder gets its own .gitignore, so trip locations aren't committed by accident if it's inside a code repository.
        </p>
      </div>

      <div className="card">
        <h3>Files</h3>
        {OUTPUTS.map((o) => (
          <label key={o.key} className="check">
            <input type="checkbox" checked={sel.has(o.key)} onChange={() => toggle(o.key)} />
            <span>
              <code>{o.file}</code> <small className="muted">{o.label}</small>
            </span>
          </label>
        ))}
        {sel.has("html") && (
          <p className="inline">
            Photos per stop on the trip page <NumIn v={e.thumbs} on={(v) => save({ export: { ...e, thumbs: Math.max(0, Math.min(12, v)) } })} />
          </p>
        )}
      </div>

      {(running || done) && (
        <div className="card">
          {running && <pre className="log">{job!.lines.slice(-8).join("\n") || "Starting…"}</pre>}
          {done && (
            <>
              <h3>Done</h3>
              <p className="path">{done.out}</p>
              <div className="row tight">
                {done.files.includes("trip.html") && (
                  <button className="btn primary" onClick={() => openOut("trip.html")}>
                    Open trip page
                  </button>
                )}
                <button className="btn" onClick={() => openOut()}>
                  Show folder
                </button>
              </div>
              <p className="small muted">{done.files.join(" · ")}</p>
            </>
          )}
        </div>
      )}
      {err && <p className="error">{err}</p>}
    </section>
  );
}
