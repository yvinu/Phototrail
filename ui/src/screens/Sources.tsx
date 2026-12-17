import { useEffect, useState } from "react";
import { api, fmtInt } from "../api";
import { NextButton, ScreenProps, StepHeader } from "../App";

type Row = { folder: string; exists: boolean; total: number; kinds: Record<string, number> };

export default function Sources({ project, save, go }: ScreenProps) {
  const s = project.settings;
  const [rows, setRows] = useState<Row[] | null>(null);
  const [typed, setTyped] = useState("");
  const [title, setTitle] = useState(s.title);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const count = () => {
    setRows(null);
    api<{ folders: Row[] }>("/sources").then((r) => setRows(r.folders), (e) => setError(e.message));
  };
  useEffect(count, [s.folders.join("|"), s.include_video]);

  const add = async (folder: string) => {
    folder = folder.trim().replace(/\/+$/, "");
    if (!folder || s.folders.includes(folder)) return;
    await save({ folders: [...s.folders, folder] });
    setTyped("");
  };
  const browse = async () => {
    setBusy(true);
    try {
      const r = await api<{ path: string | null }>("/pick-folder", "POST", { prompt: "Add a photo folder" });
      if (r.path) await add(r.path);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  };
  const total = rows?.reduce((a, r) => a + r.total, 0) ?? 0;
  const byKind = (k: string) => rows?.reduce((a, r) => a + (r.kinds[k] || 0), 0) ?? 0;

  return (
    <section className="screen">
      <StepHeader title="Sources" sub="Pick the folders that hold the trip's photos. Sub-folders are included; originals are never changed.">
        <NextButton to="scan" go={go} disabled={!s.folders.length} />
      </StepHeader>

      <div className="card">
        <label className="field">
          <span>Trip name</span>
          <input value={title} onChange={(e) => setTitle(e.target.value)} onBlur={() => title !== s.title && save({ title })} />
        </label>
      </div>

      <div className="card">
        <div className="card-head">
          <h3>Folders</h3>
          <button className="btn" onClick={browse} disabled={busy}>
            {busy ? "Choosing…" : "Add folder…"}
          </button>
        </div>
        {s.folders.length === 0 ? (
          <p className="muted empty">No folders yet. Add one with the button above, or paste a path below.</p>
        ) : (
          <table className="table">
            <thead>
              <tr>
                <th>Folder</th>
                <th className="num">Photos</th>
                <th className="num">RAW</th>
                {s.include_video && <th className="num">Videos</th>}
                <th />
              </tr>
            </thead>
            <tbody>
              {s.folders.map((f) => {
                const r = rows?.find((x) => x.folder === f);
                return (
                  <tr key={f}>
                    <td className="path" title={f}>
                      {f}
                      {r && !r.exists && <span className="tag warn">not found (drive unplugged?)</span>}
                    </td>
                    <td className="num">{r ? fmtInt(r.kinds.image || 0) : "…"}</td>
                    <td className="num">{r ? fmtInt(r.kinds.raw || 0) : "…"}</td>
                    {s.include_video && <td className="num">{r ? fmtInt(r.kinds.video || 0) : "…"}</td>}
                    <td className="num">
                      <button className="link" onClick={() => save({ folders: s.folders.filter((x) => x !== f) })}>
                        Remove
                      </button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
            {s.folders.length > 1 && (
              <tfoot>
                <tr>
                  <td>Total {rows ? `· ${fmtInt(total)} files` : ""}</td>
                  <td className="num">{fmtInt(byKind("image"))}</td>
                  <td className="num">{fmtInt(byKind("raw"))}</td>
                  {s.include_video && <td className="num">{fmtInt(byKind("video"))}</td>}
                  <td />
                </tr>
              </tfoot>
            )}
          </table>
        )}
        <form
          className="row"
          onSubmit={(e) => {
            e.preventDefault();
            add(typed);
          }}
        >
          <input placeholder="…or paste a folder path, e.g. /Volumes/Photos/2025/2025-05-27" value={typed} onChange={(e) => setTyped(e.target.value)} />
          <button className="btn" disabled={!typed.trim()}>
            Add
          </button>
        </form>
      </div>

      <div className="card">
        <h3>Options</h3>
        <label className="check">
          <input type="checkbox" checked={s.include_video} onChange={(e) => save({ include_video: e.target.checked })} />
          <span>
            Include videos <small className="muted">(.mov, .mp4)</small>
          </span>
        </label>
        <label className="check">
          <input type="checkbox" checked={s.online} onChange={(e) => save({ online: e.target.checked })} />
          <span>
            Online place names and map
            <small className="muted">
              Looks up landmark and street names, and shows map tiles, from OpenStreetMap. Only coordinates are sent, one request
              every 3 seconds. Off: everything stays on this computer, and stops are numbered.
            </small>
          </span>
        </label>
      </div>
      {error && <p className="error">{error}</p>}
    </section>
  );
}
