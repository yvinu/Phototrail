import { Day, StopT } from "../api";
import { useWidth } from "./useWidth";

/** One row per day, 05:00–29:00 (so late evenings and overnights fit), a block per stop. */
export default function DayTimeline({ stops, days, selected, onSelect }: { stops: StopT[]; days: Day[]; selected: number | null; onSelect: (id: number) => void }) {
  const [ref, width] = useWidth<HTMLDivElement>();
  const LEFT = 92, ROW = 26, TOP = 18, H0 = 5 * 60, H1 = 29 * 60;
  const x = (m: number) => LEFT + ((Math.max(H0, Math.min(H1, m)) - H0) / (H1 - H0)) * (width - LEFT - 6);
  const byId = new Map(stops.map((s) => [s.id, s]));
  const h = TOP + days.length * ROW + 4;
  return (
    <div ref={ref} className="timeline">
      <svg width={width} height={h}>
        {[6, 9, 12, 15, 18, 21, 24, 27].map((hr) => (
          <g key={hr}>
            <line x1={x(hr * 60)} x2={x(hr * 60)} y1={TOP - 4} y2={h} className="grid" />
            <text x={x(hr * 60)} y={11} className="axis" textAnchor="middle">
              {String(hr % 24).padStart(2, "0")}:00
            </text>
          </g>
        ))}
        {days.map((d, i) => {
          const y = TOP + i * ROW;
          return (
            <g key={d.date}>
              <text x={6} y={y + ROW / 2 + 4} className="lane-label" fill={d.color}>
                {d.label}
              </text>
              {d.stops.map((id) => {
                const s = byId.get(id);
                if (!s) return null;
                const a = x(s.startMin), b = Math.max(x(s.endMin), a + 4);
                return (
                  <g key={id} className={`blk ${id === selected ? "sel" : ""}`} onClick={() => onSelect(id)}>
                    <title>{`${s.id}. ${s.name} · ${s.start.slice(11, 16)}–${s.end.slice(11, 16)}`}</title>
                    <rect x={a} y={y + 4} width={b - a} height={ROW - 8} rx={4} fill={d.color} opacity={s.kind === "pass-through" ? 0.35 : 0.85} />
                    {b - a > 22 && (
                      <text x={a + 4} y={y + ROW / 2 + 4} className="blk-label">
                        {s.id}
                      </text>
                    )}
                  </g>
                );
              })}
            </g>
          );
        })}
      </svg>
    </div>
  );
}
