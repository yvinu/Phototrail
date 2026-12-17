"""Output writers: CSV, Markdown, GPX and a self-contained HTML trip page."""
from __future__ import annotations

import base64
import csv
import html
import json
import os
import re
import shutil
import subprocess
from collections import Counter, OrderedDict

from .geo import haversine_km
from .models import fmt_offset

DAY_COLORS = ["#2563eb", "#d97706", "#059669", "#dc2626", "#7c3aed", "#0891b2", "#db2777", "#65a30d",
              "#9333ea", "#ea580c"]
SRC_LABEL = {"gps": "EXIF GPS", "track": "GPX track", "interp": "interpolated (same device)",
             "xdev": "nearest fix (other device)", "stop": "stop time window", "": ""}


def _f(x, n=6):
    return "" if x is None else f"{x:.{n}f}"


def write_photos_csv(path, photos, clock):
    with open(path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["file", "device", "local_time", "utc_offset", "utc", "camera_clock", "camera_offset",
                    "lat", "lon", "location_source", "confidence", "reason", "stop", "duplicate_of"])
        for p in sorted(photos, key=lambda p: (p.t_utc is None, p.t_utc or 0, p.path)):
            lt = clock.local(p.t_utc) if p.t_utc else None
            w.writerow([p.path, p.device, lt.strftime("%Y-%m-%d %H:%M:%S") if lt else "",
                        fmt_offset(lt.utcoffset()) if lt else "",
                        p.t_utc.strftime("%Y-%m-%dT%H:%M:%SZ") if p.t_utc else "",
                        p.t_local.strftime("%Y-%m-%d %H:%M:%S") if p.t_local else "",
                        f"{fmt_offset(p.offset)} ({p.offset_src})" if p.offset is not None else "",
                        _f(p.lat), _f(p.lon), SRC_LABEL.get(p.loc_src, p.loc_src), p.loc_conf, p.loc_reason,
                        p.stop_id or "", p.dup_of or ""])


def write_distinct_csv(path, photos, clock):
    """Distinct EXIF-GPS points: rounded to ~11 m and to the minute."""
    seen = OrderedDict()
    for p in sorted((p for p in photos if p.has_gps and p.t_utc and p.dup_of is None), key=lambda p: p.t_utc):
        lt = clock.local(p.t_utc)
        k = (lt.strftime("%Y-%m-%d %H:%M"), round(p.lat, 4), round(p.lon, 4))
        seen.setdefault(k, []).append(p)
    with open(path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["local_time", "lat", "lon", "photos", "devices", "stop"])
        for (t, la, lo), ps in seen.items():
            w.writerow([t, la, lo, len(ps), "; ".join(sorted({p.device for p in ps})), ps[0].stop_id or ""])
    return len(seen)


def write_stops_csv(path, stops, clock):
    with open(path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["stop", "kind", "name", "name_status", "locality", "region", "start_local", "end_local", "lat", "lon",
                    "radius_km", "photos", "gps_photos", "filled_photos", "devices", "highlights", "address"])
        for s in stops:
            w.writerow([s.id, s.kind, s.name, s.name_status, s.locality, s.region,
                        clock.local(s.start).strftime("%Y-%m-%d %H:%M"), clock.local(s.end).strftime("%Y-%m-%d %H:%M"),
                        _f(s.lat, 5), _f(s.lon, 5), f"{s.radius_km:.2f}", len(s.photos), s.n_gps,
                        len(s.photos) - s.n_gps, "; ".join(f"{d}: {n}" for d, n in Counter(p.device for p in s.photos).most_common()),
                        "; ".join(s.highlights), s.address])


def write_gpx(path, stops, clock):
    def esc(x):
        return html.escape(x or "", quote=True)
    lines = ['<?xml version="1.0" encoding="UTF-8"?>',
             '<gpx version="1.1" creator="phototrail" xmlns="http://www.topografix.com/GPX/1/1">']
    for s in stops:
        lines.append(f'<wpt lat="{s.lat:.6f}" lon="{s.lon:.6f}"><time>{s.start.strftime("%Y-%m-%dT%H:%M:%SZ")}</time>'
                     f'<name>{s.id}. {esc(s.name)}</name><desc>{esc(s.locality)}</desc></wpt>')
    lines.append("<trk><name>Trip route</name><trkseg>")
    for s in stops:
        lines.append(f'<trkpt lat="{s.lat:.6f}" lon="{s.lon:.6f}"><time>{s.start.strftime("%Y-%m-%dT%H:%M:%SZ")}</time></trkpt>')
    lines.append("</trkseg></trk></gpx>")
    open(path, "w").write("\n".join(lines))


def group_days(stops, clock):
    days = OrderedDict()
    for s in stops:
        days.setdefault(clock.local(s.start).date(), []).append(s)
    return days


def _span(s, clock):
    a, b = clock.local(s.start), clock.local(s.end)
    if a.date() != b.date():
        return f"{a:%a %d %b %H:%M} – {b:%a %d %b %H:%M}"
    return f"{a:%H:%M}" if a.strftime("%H:%M") == b.strftime("%H:%M") else f"{a:%H:%M}–{b:%H:%M}"


_GENERIC = re.compile(
    r"^(?:the\s+)?(?:archaeological\s+(?:site|museum|park)|ancient\s+(?:agora|theat(?:er|re)|site|city)|"
    r"(?:holy\s+)?monastery|sanctuary|church|museum|castle|fortress|ruins|theat(?:er|re)|"
    r"acropolis|stadium)\s+of\s+", re.I)


def short_name(name: str) -> str:
    """'Archaeological site of Sanctuary of Asclepius, Epidaurus' -> 'Epidaurus';
    'Ancient Agora of Athens' -> 'Athens'; 'Krimpas, Aliartou' -> 'Aliartou'."""
    n = re.sub(r"\s*\((?:lodging)\)$", "", name or "").strip()
    if "," in n:
        n = n.rsplit(",", 1)[-1].strip()
    prev = None
    while prev != n:
        prev, n = n, _GENERIC.sub("", n).strip()
    return n or name


def _same(a: str, b: str) -> bool:
    """Same place spelled differently (Nikopolis / Nicopolis)?"""
    k = lambda x: re.sub(r"[^a-z]", "", x.lower().replace("c", "k"))
    return k(a) == k(b)


def route_names(stops, max_len: int = 32) -> list:
    """Short stop names in order, skipping pass-throughs and repeats.

    Combined names use their landmark part. The town is used instead when the stop is lodging,
    is named after a street (or only has a street/area fallback name), or its landmark name is
    still long after shortening.
    """
    out = []
    for s in stops:
        if s.kind == "pass-through":
            continue
        combined = " · " in s.name
        n = short_name(s.name.split(" · ")[0])          # "Triumphal Arch · Passeig ..." -> the landmark
        town = s.locality.split(", ")[-1].strip() if s.locality else ""
        plain_street = s.name_feature == "street" and not combined
        if town and (s.name.endswith("(lodging)") or s.name_status in ("fallback", "pending")
                     or plain_street or len(n) > max_len):
            n = town
        if not out or not _same(out[-1], n):
            out.append(n)
    return out


def write_markdown(path, stops, photos, clock, title, stats, include_pass_through=False):
    days = group_days(stops, clock)
    out = [f"# {title}", "",
           f"{stats['photos']} photos from {stats['devices']} devices · {stats['located']} located "
           f"({stats['gps']} with own GPS, {stats['filled']} filled in) · {len(stops)} stops over {len(days)} days · "
           f"≈{stats['km']:.0f} km between stops.", "",
           "| # | Day | Time | Place | Area | Lat, Lon | Photos |", "|---|---|---|---|---|---|---:|"]
    for d, ss in days.items():
        for s in ss:
            if s.kind == "pass-through" and not include_pass_through:
                continue
            name = f"**{s.name}**" if s.kind != "pass-through" else s.name
            if s.highlights:
                name += " — also " + "; ".join(s.highlights)
            if s.kind == "overnight":
                name += " *(overnight)*"
            if s.name_status == "pending":
                name += " ⚠ *name pending*"
            out.append(f"| {s.id} | {d:%a %d %b} | {_span(s, clock)} | {name} | {s.locality}{', ' + s.region if s.region else ''} "
                       f"| {s.lat:.4f}, {s.lon:.4f} | {len(s.photos)} |")
    route = route_names(stops)
    out += ["", "**Route:** " + " → ".join(route), ""]
    if any(s.name_status == "pending" for s in stops):
        out.append("_⚠ Names marked pending are provisional: the landmark lookup failed. Re-run to fill them in._")
    if not include_pass_through and any(s.kind == "pass-through" for s in stops):
        out.append(f"_{sum(s.kind == 'pass-through' for s in stops)} brief pass-through stops are hidden here; see stops.csv._")
    open(path, "w").write("\n".join(out) + "\n")


# ---------- thumbnails ----------
THUMB_CACHE = os.path.expanduser("~/.cache/phototrail/thumbs")


def make_thumbs(stops, per_stop=4, size=360, log=print, cache_dir=None):
    """Embed `per_stop` photos per stop, spread evenly over the visit (time order).

    Thumbnails go through the shared on-disk cache, so photos already previewed in the app,
    or in an earlier export, are not read from the (possibly slow, external) drive again.
    """
    cache_dir = cache_dir or THUMB_CACHE
    plan = []
    for s in stops:
        cands = [p for p in s.photos if p.dup_of is None and p.ext in (".jpg", ".jpeg", ".heic", ".heif")]
        s.thumbs = []
        if cands:
            step = max(1, len(cands) // per_stop)
            plan += [(s, p) for p in cands[step // 2::step][:per_stop]]
    made = 0
    for i, (s, p) in enumerate(plan, 1):
        out = thumbnail(p.path, cache_dir, size)
        if out:
            s.thumbs.append(dict(src="data:image/jpeg;base64," + base64.b64encode(open(out, "rb").read()).decode(),
                                 file=os.path.basename(p.path), time=p.t_utc.isoformat()))
            made += 1
        if i % 20 == 0 and i < len(plan):
            log(f"  thumbnails {i}/{len(plan)}")
    log(f"  {made} thumbnails embedded")


# ---------- HTML ----------
def write_html(path, stops, photos, clock, title, stats):
    days = group_days(stops, clock)
    day_index = {d: i for i, d in enumerate(days)}
    stop_json = []
    for s in stops:
        ls, le = clock.local(s.start), clock.local(s.end)
        d = ls.date()
        stop_json.append(dict(
            id=s.id, name=s.name, locality=s.locality, region=s.region, kind=s.kind,
            lat=round(s.lat, 6), lon=round(s.lon, 6), radius=round(s.radius_km, 2),
            day=day_index[d], dayLabel=f"{d:%a %d %b}", span=_span(s, clock),
            startMin=ls.hour * 60 + ls.minute,
            endMin=(le.date() - d).days * 1440 + le.hour * 60 + le.minute,
            photos=len(s.photos), gps=s.n_gps, status=s.name_status, highlights=s.highlights, thumbs=s.thumbs,
            devices=[f"{k}: {v}" for k, v in Counter(p.device for p in s.photos).most_common()]))
    pts = [[round(p.lat, 5), round(p.lon, 5), 1 if p.has_gps else 0, p.stop_id or 0]
           for p in photos if p.has_loc and p.dup_of is None]
    day_json = [dict(label=f"{d:%a %d %b}", color=DAY_COLORS[i % len(DAY_COLORS)], stops=[s.id for s in ss])
                for i, (d, ss) in enumerate(days.items())]
    data = dict(title=title, stats=stats, stops=stop_json, days=day_json, points=pts, route=route_names(stops))
    page = _HTML.replace("__TITLE__", html.escape(title)).replace("__DATA__", json.dumps(data).replace("</", "<\\/"))
    open(path, "w").write(page)


_HTML = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>__TITLE__</title>
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css">
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
<style>
:root{--bg:#fafaf9;--card:#fff;--ink:#1c1917;--mute:#78716c;--line:#e7e5e4;--accent:#2563eb}
@media (prefers-color-scheme:dark){:root{--bg:#141414;--card:#1e1e1e;--ink:#f5f5f4;--mute:#a8a29e;--line:#333}}
*{box-sizing:border-box}body{margin:0;font:14px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Inter,sans-serif;background:var(--bg);color:var(--ink)}
header{padding:20px 28px 12px}h1{margin:0 0 6px;font-size:24px;letter-spacing:-.01em}
.stats{display:flex;flex-wrap:wrap;gap:8px}.chip{background:var(--card);border:1px solid var(--line);border-radius:999px;padding:3px 11px;color:var(--mute)}
.chip b{color:var(--ink);font-weight:600}
.route{margin:10px 0 0;color:var(--mute);line-height:1.6}.route b{color:var(--ink);font-weight:600}
main{display:grid;grid-template-columns:minmax(0,1.35fr) minmax(340px,1fr);gap:16px;padding:0 28px 16px}
#map{height:calc(100vh - 330px);min-height:420px;border-radius:12px;border:1px solid var(--line);position:sticky;top:12px}
#list{height:calc(100vh - 330px);min-height:420px;overflow:auto;padding-right:4px}
.day{position:sticky;top:0;background:var(--bg);padding:8px 0 6px;font-weight:600;display:flex;align-items:center;gap:8px;z-index:2}
.sw{width:12px;height:12px;border-radius:3px}
.card{background:var(--card);border:1px solid var(--line);border-left:4px solid var(--c);border-radius:10px;padding:10px 12px;margin:0 0 8px;cursor:pointer;transition:box-shadow .15s,transform .15s}
.card:hover,.card.on{box-shadow:0 4px 14px rgba(0,0,0,.12);transform:translateY(-1px)}
.card.pass{opacity:.7;padding:6px 12px}.card.pass .thumbs{display:none}
.row{display:flex;align-items:baseline;gap:8px}.num{font-weight:700;color:var(--c);min-width:22px}
.nm{font-weight:600}.tm{margin-left:auto;color:var(--mute);font-variant-numeric:tabular-nums;white-space:nowrap}
.tag.warn{color:#b45309;border-color:#f59e0b}
.sub{color:var(--mute);font-size:12.5px;margin:2px 0 0 30px}.tag{font-size:11px;border:1px solid var(--line);border-radius:4px;padding:0 5px;margin-left:4px;color:var(--mute)}
.thumbs{display:flex;gap:6px;margin:8px 0 0 30px;overflow:hidden}.thumbs img{height:74px;border-radius:6px;object-fit:cover;flex:0 0 auto}
#tl{margin:0 28px 28px;background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px 16px}
#tl h2{font-size:14px;margin:0 0 6px}#tl svg{width:100%;display:block}
.blk{cursor:pointer}.blk:hover{stroke:var(--ink);stroke-width:1.5}
.lbl{font-size:11px;fill:var(--mute)}.axis{stroke:var(--line)}
.pin{display:flex;align-items:center;justify-content:center;border-radius:50%;color:#fff;font:700 11px/1 sans-serif;border:2px solid #fff;box-shadow:0 1px 4px rgba(0,0,0,.4)}
.pin.on{outline:3px solid #facc15}
.legend{background:var(--card);color:var(--ink);padding:6px 10px;border-radius:8px;border:1px solid var(--line);font-size:12px;line-height:1.6}
.legend i{display:inline-block;width:10px;height:10px;border-radius:50%;margin-right:6px;vertical-align:-1px}
footer{color:var(--mute);font-size:12px;padding:0 28px 24px}
@media (max-width:900px){main{grid-template-columns:1fr}#map{position:relative;height:55vh}#list{height:auto}}
</style></head><body>
<header><h1 id="t"></h1><div class="stats" id="stats"></div><p class="route" id="route"></p></header>
<main><div id="map"></div><div id="list"></div></main>
<section id="tl"><h2>Day timeline</h2><svg id="svg"></svg></section>
<footer>Generated by phototrail. Map data © OpenStreetMap contributors. Hollow dots are photos whose location was filled in (inferred), filled dots have their own GPS.</footer>
<script>
const D=__DATA__;
document.getElementById('t').textContent=D.title;
document.getElementById('route').innerHTML='Route: '+D.route.map(r=>`<b>${String(r).replace(/[&<>"]/g,'')}</b>`).join(' → ');
const st=D.stats, chips=[[st.photos,'photos'],[st.devices,'devices'],[st.located,'located'],[st.gps,'own GPS'],[st.filled,'filled in'],[D.stops.length,'stops'],[D.days.length,'days'],[Math.round(st.km)+' km','between stops']];
document.getElementById('stats').innerHTML=chips.map(c=>`<span class="chip"><b>${c[0]}</b> ${c[1]}</span>`).join('');
const color=s=>D.days[s.day].color, byId={}; D.stops.forEach(s=>byId[s.id]=s);
const esc=x=>String(x??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));

// map
const map=L.map('map',{scrollWheelZoom:true});
L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png',{maxZoom:19,attribution:'© OpenStreetMap'}).addTo(map);
const ptsGps=L.layerGroup(), ptsInf=L.layerGroup();
D.points.forEach(p=>{const s=byId[p[3]];const c=s?color(s):'#888';
  L.circleMarker([p[0],p[1]],{radius:2.5,weight:1,color:c,fillColor:c,fillOpacity:p[2]?0.8:0,opacity:.7}).addTo(p[2]?ptsGps:ptsInf)});
const routes=L.layerGroup().addTo(map);
let prev=null;
D.stops.forEach(s=>{ if(prev) L.polyline([[prev.lat,prev.lon],[s.lat,s.lon]],{color:color(s),weight:3,opacity:.75,dashArray:prev.day!==s.day?'6 6':null}).addTo(routes); prev=s;});
const markers={}, pins=L.layerGroup().addTo(map);
D.stops.forEach(s=>{const sz=Math.round(16+Math.min(18,Math.sqrt(s.photos)*1.4));
  const icon=L.divIcon({className:'',html:`<div class="pin" id="pin${s.id}" style="width:${sz}px;height:${sz}px;background:${color(s)}">${s.id}</div>`,iconSize:[sz,sz]});
  const m=L.marker([s.lat,s.lon],{icon,riseOnHover:true}).addTo(pins);
  m.bindTooltip(`<b>${s.id}. ${esc(s.name)}</b><br>${esc(s.dayLabel)} · ${esc(s.span)}<br>${s.photos} photos`);
  m.on('click',()=>select(s.id,true)); markers[s.id]=m;});
map.fitBounds(L.latLngBounds(D.stops.map(s=>[s.lat,s.lon])).pad(0.08));
L.control.layers(null,{'Route':routes,'Stops':pins,'Photos with GPS':ptsGps,'Photos filled in':ptsInf},{collapsed:true}).addTo(map);
const lg=L.control({position:'bottomleft'});lg.onAdd=()=>{const d=L.DomUtil.create('div','legend');d.innerHTML=D.days.map(x=>`<div><i style="background:${x.color}"></i>${esc(x.label)}</div>`).join('');return d};lg.addTo(map);

// list
const list=document.getElementById('list');
D.days.forEach((d,i)=>{const h=document.createElement('div');h.className='day';h.innerHTML=`<span class="sw" style="background:${d.color}"></span>${esc(d.label)}`;list.appendChild(h);
  d.stops.forEach(id=>{const s=byId[id];const c=document.createElement('div');c.className='card'+(s.kind==='pass-through'?' pass':'');c.id='card'+id;c.style.setProperty('--c',d.color);
    const tags=(s.kind!=='visit'?`<span class="tag">${s.kind}</span>`:'')+(s.status==='pending'?`<span class="tag warn" title="Landmark lookup failed; re-run to get the real name">name pending</span>`:'');
    c.innerHTML=`<div class="row"><span class="num">${id}</span><span class="nm">${esc(s.name)}</span>${tags}<span class="tm">${esc(s.span)}</span></div>
      <div class="sub">${esc([s.locality,s.region].filter(Boolean).join(' · '))}${s.highlights.length?'<br>Also: '+s.highlights.map(esc).join(' · '):''}<br>${s.photos} photos (${s.gps} GPS, ${s.photos-s.gps} filled) · ${esc(s.devices.join(', '))}</div>
      <div class="thumbs">${s.thumbs.map(t=>`<img loading="lazy" src="${t.src}" title="${esc(t.file)}">`).join('')}</div>`;
    c.onmouseenter=()=>hl(id,true);c.onmouseleave=()=>hl(id,false);c.onclick=()=>select(id,false);list.appendChild(c);});});
function hl(id,on){const p=document.getElementById('pin'+id);if(p)p.classList.toggle('on',on);}
function select(id,fromMap){document.querySelectorAll('.card.on').forEach(e=>e.classList.remove('on'));const c=document.getElementById('card'+id);c.classList.add('on');
  if(fromMap)c.scrollIntoView({behavior:'smooth',block:'center'});else{map.flyTo([byId[id].lat,byId[id].lon],Math.max(map.getZoom(),13),{duration:.8});markers[id].openTooltip();}}

// timeline
const svg=document.getElementById('svg'),W=svg.clientWidth||1000,rowH=30,left=92,right=12;
let lo=Math.min(...D.stops.map(s=>s.startMin)),hi=Math.max(...D.stops.map(s=>Math.min(s.endMin,1440)));
lo=Math.max(0,Math.floor(lo/60)*60-60);hi=Math.min(1440,Math.ceil(hi/60)*60+60);
const x=m=>left+(Math.min(Math.max(m,lo),hi)-lo)/(hi-lo)*(W-left-right);
const H=D.days.length*rowH+24;svg.setAttribute('viewBox',`0 0 ${W} ${H}`);svg.setAttribute('height',H);
let g='';for(let h=lo;h<=hi;h+=120){g+=`<line class="axis" x1="${x(h)}" x2="${x(h)}" y1="0" y2="${H-18}"/><text class="lbl" x="${x(h)}" y="${H-4}" text-anchor="middle">${String(h/60).padStart(2,'0')}:00</text>`;}
D.days.forEach((d,i)=>{const y=i*rowH;g+=`<text class="lbl" x="0" y="${y+19}" style="fill:var(--ink)">${esc(d.label)}</text>`;
  const ss=d.stops.map(id=>byId[id]);if(ss.length>1)g+=`<line x1="${x(ss[0].startMin)}" x2="${x(Math.min(ss[ss.length-1].endMin,1440))}" y1="${y+15}" y2="${y+15}" stroke="${d.color}" stroke-opacity=".35" stroke-width="2"/>`;
  ss.forEach(s=>{const x1=x(s.startMin),x2=Math.max(x(Math.min(s.endMin,1440)),x1+5);
    g+=`<rect class="blk" data-id="${s.id}" x="${x1}" y="${y+6}" width="${x2-x1}" height="18" rx="4" fill="${d.color}" fill-opacity="${s.kind==='pass-through'?.4:.9}"><title>${s.id}. ${esc(s.name)} — ${esc(s.span)}</title></rect>`;
    if(x2-x1>22)g+=`<text x="${x1+4}" y="${y+19}" style="font-size:10px;fill:#fff;pointer-events:none">${s.id}</text>`;
    // overnight stops continue on the following day's row(s)
    for(let k=1;s.endMin>k*1440&&i+k<D.days.length;k++){const yy=(i+k)*rowH,e=Math.min(s.endMin-k*1440,1440);
      g+=`<rect class="blk" data-id="${s.id}" x="${x(lo)}" y="${yy+6}" width="${Math.max(x(e)-x(lo),5)}" height="18" rx="4" fill="${d.color}" fill-opacity=".45"><title>${s.id}. ${esc(s.name)} (continued) — ${esc(s.span)}</title></rect>`;}});});
svg.innerHTML=g;svg.querySelectorAll('.blk').forEach(r=>{r.onclick=()=>{select(+r.dataset.id,true);select(+r.dataset.id,false)};r.onmouseenter=()=>hl(+r.dataset.id,true);r.onmouseleave=()=>hl(+r.dataset.id,false);});
</script></body></html>
"""


def total_km(stops):
    return sum(haversine_km(a.lat, a.lon, b.lat, b.lon) for a, b in zip(stops, stops[1:]))


OUTPUTS = {"html": "trip.html", "markdown": "itinerary.md", "stops": "stops.csv",
           "distinct": "distinct_locations.csv", "photos": "photos.csv", "gpx": "route.gpx"}


def write_report(out, photos, stops, clock, title, stats, outputs=None, thumbs=4, log=print) -> list[str]:
    """Write the chosen outputs (keys of OUTPUTS; default all) into folder `out`. Returns file names."""
    outputs = set(outputs or OUTPUTS)
    os.makedirs(out, exist_ok=True)
    # keep trip reports out of git whatever the folder is called (they hold personal locations)
    gi = os.path.join(out, ".gitignore")
    if not os.path.exists(gi):
        open(gi, "w").write("# phototrail report: personal location data\n*\n")
    if "html" in outputs and thumbs:
        make_thumbs(stops, per_stop=thumbs, log=log)
    j = lambda k: os.path.join(out, OUTPUTS[k])
    if "photos" in outputs:
        write_photos_csv(j("photos"), photos, clock)
    if "distinct" in outputs:
        write_distinct_csv(j("distinct"), photos, clock)
    if "stops" in outputs:
        write_stops_csv(j("stops"), stops, clock)
    if "markdown" in outputs:
        write_markdown(j("markdown"), stops, photos, clock, title, stats)
    if "gpx" in outputs:
        write_gpx(j("gpx"), stops, clock)
    if "html" in outputs:
        write_html(j("html"), stops, photos, clock, title, stats)
    return [OUTPUTS[k] for k in OUTPUTS if k in outputs]


def thumbnail(path: str, cache_dir: str, size: int = 400) -> str | None:
    """Path of a cached JPEG thumbnail for one photo (made with sips, or Pillow), or None."""
    import hashlib
    try:
        st = os.stat(path)
    except OSError:
        return None
    key = hashlib.sha1(f"{path}|{st.st_size}|{st.st_mtime}|{size}".encode()).hexdigest()
    out = os.path.join(cache_dir, key[:2], key + ".jpg")
    if os.path.exists(out):
        return out
    os.makedirs(os.path.dirname(out), exist_ok=True)
    sips = shutil.which("sips")
    if sips:
        r = subprocess.run([sips, "-Z", str(size), "-s", "format", "jpeg", "-s", "formatOptions", "70",
                            path, "--out", out], capture_output=True)
        if r.returncode == 0 and os.path.exists(out):
            return out
    try:
        from PIL import Image, ImageOps
        im = ImageOps.exif_transpose(Image.open(path))
        im.thumbnail((size, size))
        im.convert("RGB").save(out, "JPEG", quality=70)
        return out
    except Exception:
        return None
