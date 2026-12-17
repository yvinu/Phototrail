import { useCallback, useEffect, useState } from "react";
import { api, ProjectState, Settings, Step } from "./api";
import Home from "./screens/Home";
import Sources from "./screens/Sources";
import Scan from "./screens/Scan";
import Devices from "./screens/Devices";
import Fill from "./screens/Fill";
import ItineraryScreen from "./screens/Itinerary";
import Export from "./screens/Export";

export const STEPS: { key: Step; label: string; hint: string }[] = [
  { key: "sources", label: "Sources", hint: "Folders to scan" },
  { key: "scan", label: "Scan", hint: "Read photo metadata" },
  { key: "devices", label: "Devices & clocks", hint: "Check camera times" },
  { key: "fill", label: "Fill gaps", hint: "Place photos without GPS" },
  { key: "itinerary", label: "Itinerary", hint: "Map, timeline, stops" },
  { key: "export", label: "Export", hint: "Trip page and files" },
];

export type ScreenProps = {
  project: ProjectState;
  save: (patch: Partial<Settings> | Record<string, unknown>) => Promise<ProjectState>;
  go: (s: Step) => void;
  refresh: () => Promise<void>;
};

export default function App() {
  const [project, setProject] = useState<ProjectState | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [step, setStep] = useState<Step>("sources");
  const [error, setError] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    const p = await api<ProjectState>("/project");
    setProject(p.open ? p : null);
    setLoaded(true);
    return p;
  }, []);

  useEffect(() => {
    refresh().then((p) => p.open && setStep(p.settings.step || "sources")).catch((e) => setError(String(e.message)));
  }, [refresh]);

  const save = useCallback(async (patch: Record<string, unknown>) => {
    const p = await api<ProjectState>("/settings", "PATCH", patch);
    setProject(p);
    return p;
  }, []);

  const go = useCallback(
    (s: Step) => {
      setStep(s);
      if (project) api("/settings", "PATCH", { step: s }).catch(() => {});
    },
    [project],
  );

  const opened = (p: ProjectState) => {
    setProject(p);
    setStep(p.settings.step || "sources");
  };

  if (!loaded) return <div className="splash">{error ? `Can't reach the Phototrail server: ${error}` : "Loading…"}</div>;
  if (!project) return <Home onOpen={opened} />;

  const props: ScreenProps = { project, save, go, refresh: async () => void (await refresh()) };
  const idx = STEPS.findIndex((s) => s.key === step);
  const ready = (k: Step) => k === "sources" || k === "scan" || project.scanned;

  return (
    <div className="shell">
      <aside className="side">
        <div className="brand">
          <span className="logo">◎</span> Phototrail
        </div>
        <button className="project-name" title={project.path} onClick={() => setProject(null)}>
          <span>{project.settings.title || "Untitled trip"}</span>
          <small>Switch project</small>
        </button>
        <nav className="steps">
          {STEPS.map((s, i) => (
            <button
              key={s.key}
              className={`step ${s.key === step ? "active" : ""} ${i < idx ? "past" : ""}`}
              disabled={!ready(s.key)}
              onClick={() => go(s.key)}
            >
              <span className="num">{i + 1}</span>
              <span className="txt">
                {s.label}
                <small>{s.hint}</small>
              </span>
            </button>
          ))}
        </nav>
        <div className="side-foot">
          {project.settings.online ? (
            <span className="pill online" title="Place names and map tiles come from OpenStreetMap; only coordinates are sent">
              Online lookups on
            </span>
          ) : (
            <span className="pill" title="Nothing leaves this computer">Offline</span>
          )}
        </div>
      </aside>
      <main className="main">
        {step === "sources" && <Sources {...props} />}
        {step === "scan" && <Scan {...props} />}
        {step === "devices" && <Devices {...props} />}
        {step === "fill" && <Fill {...props} />}
        {step === "itinerary" && <ItineraryScreen {...props} />}
        {step === "export" && <Export {...props} />}
      </main>
    </div>
  );
}

export function StepHeader({ title, sub, children }: { title: string; sub?: string; children?: React.ReactNode }) {
  return (
    <header className="step-head">
      <div>
        <h1>{title}</h1>
        {sub && <p className="muted">{sub}</p>}
      </div>
      <div className="head-actions">{children}</div>
    </header>
  );
}

export function NextButton({ to, label, disabled, go }: { to: Step; label?: string; disabled?: boolean; go: (s: Step) => void }) {
  const s = STEPS.find((x) => x.key === to)!;
  return (
    <button className="btn primary" disabled={disabled} onClick={() => go(to)}>
      {label || `Next: ${s.label}`} →
    </button>
  );
}
