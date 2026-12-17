import { useEffect, useRef } from "react";
import L from "leaflet";
import { Day, StopT } from "../api";

type Props = {
  stops: StopT[];
  days: Day[];
  points: [number, number, number, number][];
  selected: number | null;
  onSelect: (id: number) => void;
  online: boolean;
};

/** Route map: numbered stop pins sized by photo count, day-coloured route, photo dots. */
export default function TripMap({ stops, days, points, selected, onSelect, online }: Props) {
  const el = useRef<HTMLDivElement>(null);
  const map = useRef<L.Map | null>(null);
  const layer = useRef<L.LayerGroup | null>(null);
  const pins = useRef<Map<number, L.Marker>>(new Map());
  const fitted = useRef(false);

  useEffect(() => {
    const m = L.map(el.current!, { zoomControl: true, attributionControl: true, preferCanvas: true });
    if (online)
      L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
        maxZoom: 19,
        attribution: "© OpenStreetMap contributors",
      }).addTo(m);
    m.setView([0, 0], 2);
    map.current = m;
    layer.current = L.layerGroup().addTo(m);
    return () => {
      m.remove();
      map.current = null;
      fitted.current = false;
    };
  }, [online]);

  useEffect(() => {
    const m = map.current, g = layer.current;
    if (!m || !g) return;
    g.clearLayers();
    pins.current.clear();
    const color = (s: StopT) => days[s.day]?.color || "#2563eb";
    for (const [la, lo, gps] of points)
      L.circleMarker([la, lo], {
        radius: 2.5, weight: gps ? 0 : 1, color: "#64748b", fillColor: "#64748b", fillOpacity: gps ? 0.45 : 0, interactive: false,
      }).addTo(g);
    for (let i = 1; i < stops.length; i++) {
      const a = stops[i - 1], b = stops[i];
      L.polyline([[a.lat, a.lon], [b.lat, b.lon]], { color: color(b), weight: 3, opacity: 0.75, interactive: false }).addTo(g);
    }
    for (const s of stops) {
      const n = s.photos.length;
      const size = s.kind === "pass-through" ? 18 : Math.round(22 + Math.min(14, Math.sqrt(n) * 1.3));
      const icon = L.divIcon({
        className: "",
        html: `<div class="pin ${s.kind}" style="--c:${color(s)};width:${size}px;height:${size}px;line-height:${size}px">${s.id}</div>`,
        iconSize: [size, size],
        iconAnchor: [size / 2, size / 2],
      });
      const mk = L.marker([s.lat, s.lon], { icon, title: s.name, riseOnHover: true }).addTo(g);
      mk.on("click", () => onSelect(s.id));
      pins.current.set(s.id, mk);
    }
    if (!fitted.current && stops.length) {
      m.fitBounds(L.latLngBounds(stops.map((s) => [s.lat, s.lon] as [number, number])).pad(0.08));
      fitted.current = true;
    }
  }, [stops, days, points, onSelect, online]);

  useEffect(() => {
    pins.current.forEach((mk, id) => {
      const e = mk.getElement()?.firstElementChild;
      e?.classList.toggle("sel", id === selected);
      if (id === selected) mk.setZIndexOffset(1000);
      else mk.setZIndexOffset(0);
    });
    const s = stops.find((x) => x.id === selected);
    if (s && map.current) {
      const m = map.current;
      if (!m.getBounds().pad(-0.1).contains([s.lat, s.lon])) m.panTo([s.lat, s.lon]);
    }
  }, [selected, stops]);

  return (
    <div className="map-wrap">
      <div ref={el} className="map" />
      {!online && <div className="map-note">Map background is off (offline). Turn on online lookups in Sources to see streets.</div>}
    </div>
  );
}
