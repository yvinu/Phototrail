import { useEffect, useState } from "react";
import { api, fmtInt, Job, pct, useJob } from "../api";
import { NextButton, ScreenProps, StepHeader } from "../App";

type Summary = {
  files: number; read: number; missing: number; unique: number; duplicates: number; with_gps: number;
  without_gps: number; undated: number; devices: { device: string; photos: number; gps: number }[]; scanned_at: number | null;
};

export default function Scan({ project, go, refresh }: ScreenProps) {
  const [summary, setSummary] = useState<Summary | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [job, setJob] = useJob((j) => {
    if (j.status === "done") {
      setSummary(j.result);
      refresh();
    } else setError(j.error);
  });

  useEffect(() => {
    if (project.scanned) api<Summary>("/scan").then(setSummary, (e) => setError(e.message));
  }, [project.scanned]);

  const start = async () => {
    setError(null);
    try {
      setJob(await api<Job>("/scan", "POST"));
    } catch (e: any) {
      setError(e.message);
    }
  };

  const running = job?.status === "running";
  const p = job?.progress;
  return (
    <section className="screen">
      <StepHeader
        title="Scan"
        sub="Reads date, time zone, camera and GPS from every file with ExifTool. Results are kept in the project, so a re-scan only reads new or changed files."
      >
        <button className="btn" onClick={start} disabled={running || !project.settings.folders.length}>
          {project.scanned ? "Re-scan" : "Start scan"}
        </button>
        <NextButton to="devices" go={go} disabled={!summary || running} />
      </StepHeader>

      {running && (
        <div className="card">
          <div className="progress">
            <div style={{ width: `${p && p.total ? pct(p.done, p.total) : 2}%` }} />
          </div>
          <p className="muted">
            {!p
              ? "Finding files…"
              : p.total === 0
                ? `All ${fmtInt(p.cached)} files already read — nothing new`
                : `${fmtInt(p.done)} of ${fmtInt(p.total)} files read${p.cached ? ` (${fmtInt(p.cached)} more were already in the project)` : ""}`}
            {" · "}
            {Math.round(job!.elapsed)} s
          </p>
          <pre className="log">{job!.lines.slice(-6).join("\n")}</pre>
        </div>
      )}

      {!running && !summary && !error && project.scanned && <p className="muted">Loading the last scan…</p>}
      {!running && !summary && !error && !project.scanned && (
        <div className="card empty">
          <p>
            {project.settings.folders.length} folder(s) ready. A first scan reads about 5 files a second from an external drive.
          </p>
          <button className="btn primary" onClick={start}>
            Start scan
          </button>
        </div>
      )}

      {summary && !running && (
        <>
          <div className="stats">
            <Stat n={summary.unique} label="photos" sub={`${fmtInt(summary.duplicates)} duplicate copies paired`} />
            <Stat n={summary.with_gps} label="with GPS" sub={`${pct(summary.with_gps, summary.unique)}%`} tone="good" />
            <Stat n={summary.without_gps} label="without GPS" sub="can be filled in step 4" tone={summary.without_gps ? "warn" : undefined} />
            <Stat n={summary.devices.length} label="devices" sub={summary.undated ? `${summary.undated} photos have no date` : "all dated"} />
          </div>
          <div className="card">
            <h3>By device</h3>
            <table className="table">
              <thead>
                <tr>
                  <th>Device</th>
                  <th className="num">Photos</th>
                  <th className="num">With GPS</th>
                  <th style={{ width: "40%" }} />
                </tr>
              </thead>
              <tbody>
                {summary.devices.map((d) => (
                  <tr key={d.device}>
                    <td>{d.device}</td>
                    <td className="num">{fmtInt(d.photos)}</td>
                    <td className="num">{fmtInt(d.gps)}</td>
                    <td>
                      <div className="bar">
                        <div style={{ width: `${pct(d.gps, d.photos)}%` }} />
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            {summary.missing > 0 && (
              <p className="warn-text">{summary.missing} files couldn't be read (moved, or the drive is unplugged). Re-scan to retry.</p>
            )}
          </div>
        </>
      )}
      {error && <p className="error">{error}</p>}
    </section>
  );
}

export function Stat({ n, label, sub, tone }: { n: number | string; label: string; sub?: string; tone?: "good" | "warn" }) {
  return (
    <div className={`stat ${tone || ""}`}>
      <b>{typeof n === "number" ? fmtInt(n) : n}</b>
      <span>{label}</span>
      {sub && <small>{sub}</small>}
    </div>
  );
}
