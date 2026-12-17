import { useEffect, useState } from "react";
import { api, ProjectState } from "../api";

type P = { path: string; title: string; modified: number };

export default function Home({ onOpen }: { onOpen: (p: ProjectState) => void }) {
  const [list, setList] = useState<{ folder: string; projects: P[] } | null>(null);
  const [title, setTitle] = useState("");
  const [path, setPath] = useState("");
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api("/projects").then(setList, (e) => setError(e.message));
  }, []);

  const create = async () => {
    try {
      onOpen(await api<ProjectState>("/projects", "POST", { title }));
    } catch (e: any) {
      setError(e.message);
    }
  };
  const open = async (p: string) => {
    try {
      onOpen(await api<ProjectState>("/open", "POST", { path: p }));
    } catch (e: any) {
      setError(e.message);
    }
  };

  return (
    <div className="home">
      <div className="home-card">
        <div className="brand big">
          <span className="logo">◎</span> Phototrail
        </div>
        <p className="muted">Turn photo folders into a trip itinerary: where you were, when, and what you saw.</p>

        <h3>New trip</h3>
        <form
          className="row"
          onSubmit={(e) => {
            e.preventDefault();
            create();
          }}
        >
          <input autoFocus placeholder="Name, e.g. Greece 2025" value={title} onChange={(e) => setTitle(e.target.value)} />
          <button className="btn primary" disabled={!title.trim()}>
            Create
          </button>
        </form>

        <h3>Recent</h3>
        {list && list.projects.length === 0 && <p className="muted">No projects yet in {list.folder}</p>}
        <ul className="plist">
          {list?.projects.map((p) => (
            <li key={p.path}>
              <button onClick={() => open(p.path)}>
                <b>{p.title}</b>
                <small>
                  {new Date(p.modified * 1000).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" })}
                </small>
              </button>
            </li>
          ))}
        </ul>

        <details>
          <summary>Open a project file elsewhere</summary>
          <div className="row">
            <input placeholder="/path/to/trip.phototrail" value={path} onChange={(e) => setPath(e.target.value)} />
            <button className="btn" disabled={!path} onClick={() => open(path)}>
              Open
            </button>
          </div>
        </details>
        {error && <p className="error">{error}</p>}
      </div>
    </div>
  );
}
