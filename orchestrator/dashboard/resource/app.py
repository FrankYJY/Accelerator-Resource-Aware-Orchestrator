from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from ...utils import read_json, read_jsonl, tail_jsonl
from .throughput import compute_throughput

try:
    from fastapi import FastAPI
    from fastapi.responses import HTMLResponse, JSONResponse
except ImportError as exc:  # pragma: no cover - optional dependency
    raise RuntimeError("FastAPI is required for the resource dashboard: pip install fastapi uvicorn") from exc


def _find_task_row(index_path: Path, task_id: str) -> dict[str, Any] | None:
    rows = tail_jsonl(index_path, limit=2000)
    for row in reversed(rows):
        if str(row.get("task_id")) == task_id:
            return row
    return None


def create_app(experiment_root: str | Path, interval_ms: int = 2000) -> FastAPI:
    root = Path(experiment_root).resolve()
    app = FastAPI(title="Accelerator Resource Panel")
    html = INDEX_HTML.replace("const INTERVAL = 2000;", f"const INTERVAL = {max(200, int(interval_ms))};")
    index_path = root / "resource_monitor" / "index.jsonl"
    index_cache: dict[str, Any] = {"key": None, "rows": []}

    def _index_rows() -> list[dict[str, Any]]:
        try:
            stat = index_path.stat()
        except OSError:
            return []
        key = (stat.st_mtime_ns, stat.st_size)
        if index_cache["key"] != key:
            index_cache["rows"] = read_jsonl(index_path)
            index_cache["key"] = key
        return index_cache["rows"]

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return html

    @app.get("/api/overview")
    def overview() -> JSONResponse:
        state = read_json(root / "orchestrator" / "state.json", None)
        system_rows = tail_jsonl(root / "resource_monitor" / "system.jsonl", limit=1)
        tasks = tail_jsonl(root / "resource_monitor" / "index.jsonl", limit=100)
        return JSONResponse(
            {
                "state": state,
                "system": system_rows[-1] if system_rows else None,
                "tasks": tasks,
            }
        )

    @app.get("/api/system")
    def system(limit: int = 500) -> JSONResponse:
        return JSONResponse({"rows": tail_jsonl(root / "resource_monitor" / "system.jsonl", limit=limit)})

    @app.get("/api/tasks")
    def tasks(limit: int = 500) -> JSONResponse:
        return JSONResponse({"rows": tail_jsonl(root / "resource_monitor" / "index.jsonl", limit=limit)})

    @app.get("/api/throughput")
    def throughput(window_s: int = 3600, max_points: int = 600) -> JSONResponse:
        return JSONResponse(
            compute_throughput(
                _index_rows(),
                state=read_json(root / "orchestrator" / "state.json", None),
                window_s=window_s,
                max_points=max_points,
            )
        )

    @app.get("/api/task/{task_id}")
    def task_detail(task_id: str) -> JSONResponse:
        row = _find_task_row(root / "resource_monitor" / "index.jsonl", task_id)
        if row is None:
            return JSONResponse({"error": "task not found"}, status_code=404)
        summary = None
        meta = None
        samples: list[dict[str, Any]] = []
        workdir = row.get("workdir")
        if workdir:
            mon = Path(workdir) / "resource_monitor"
            summary = read_json(mon / "summary.json", None)
            meta = read_json(mon / "meta.json", None)
            samples = tail_jsonl(mon / "samples.jsonl", limit=300)
        return JSONResponse(
            {"row": row, "summary": summary, "meta": meta, "samples": samples}
        )

    return app


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only resource dashboard")
    parser.add_argument("--root", required=True, help="experiment root directory")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8010)
    parser.add_argument("--interval-ms", type=int, default=2000)
    args = parser.parse_args(argv)
    app = create_app(args.root, interval_ms=args.interval_ms)
    try:
        import uvicorn
    except ImportError as exc:  # pragma: no cover
        raise SystemExit("uvicorn is required: pip install uvicorn") from exc
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


INDEX_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>Resource Panel</title>
<style>
  :root { color-scheme: dark; }
  body { margin: 0; padding: 16px; font: 13px/1.45 ui-monospace, Consolas, monospace; background:#11151c; color:#d8e0ea; }
  h1 { font-size: 18px; margin: 0 0 12px; }
  .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: 12px; }
  .card { background:#18202b; border:1px solid #2a3545; border-radius:8px; padding:12px; }
  .card h2 { font-size: 13px; margin:0 0 8px; color:#9fb3c8; font-weight:600; }
  .big { font-size: 20px; }
  .muted { color:#7d8fa3; }
  .bar { height: 8px; background:#0c1016; border-radius:4px; overflow:hidden; margin:4px 0 8px; }
  .bar > div { height:100%; background:#3b82f6; }
  .bar.warn > div { background:#f59e0b; }
  .bar.bad > div { background:#ef4444; }
  table { width:100%; border-collapse: collapse; }
  th, td { text-align:left; padding:4px 6px; border-bottom:1px solid #222c39; white-space:nowrap; }
  th { color:#9fb3c8; font-weight:600; }
  .pill { display:inline-block; padding:1px 6px; border-radius:9px; background:#263243; }
  .running { color:#60a5fa; } .succeeded { color:#34d399; } .failed, .timeout, .host_oom_guard { color:#f87171; }
  .queued { color:#fbbf24; }
  .scroll { max-height: 320px; overflow:auto; }
  .row { display:flex; justify-content:space-between; gap:8px; }
  .chart-toolbar { display:flex; align-items:center; gap:6px; }
  .chart-toolbar button { background:#223044; color:#d8e0ea; border:1px solid #34445a; border-radius:5px; padding:2px 8px; font:inherit; cursor:pointer; }
  .chart-toolbar button:hover { background:#2c3d55; }
  #throughput { display:block; width:100%; height:260px; cursor:crosshair; }
  #status { margin-bottom:10px; color:#9fb3c8; }
</style>
</head>
<body>
<h1>Accelerator Resource Panel</h1>
<div id="status">loading…</div>
<div class="grid">
  <div class="card"><h2>Host memory</h2><div id="host"></div></div>
  <div class="card"><h2>Run counts</h2><div id="counts"></div></div>
  <div class="card"><h2>Watchdog</h2><div id="watchdog"></div></div>
</div>
<div class="card" style="margin-top:12px"><h2>Devices</h2><div id="devices"></div></div>
<div class="card" style="margin-top:12px"><h2>Resource history (relative %)</h2><canvas id="chart" width="1200" height="180" style="width:100%;height:180px"></canvas><div id="legend" class="muted"></div></div>
<div class="card" style="margin-top:12px">
  <div class="row"><h2>Study throughput</h2><div class="chart-toolbar"><button data-trange="all">全部</button><button data-trange="1h">最近 1h</button></div></div>
  <canvas id="throughput" height="260"></canvas>
  <div id="throughput-legend" class="muted"></div>
  <div class="muted">滚轮缩放 · 拖动平移 · Shift+拖动框选 · 双击重置</div>
</div>
<div class="grid" style="margin-top:12px">
  <div class="card"><h2>Queue</h2><div class="scroll"><table id="queue"></table></div></div>
  <div class="card"><h2>Running</h2><div class="scroll"><table id="running"></table></div></div>
</div>
<div class="card" style="margin-top:12px"><h2>Recent tasks</h2><div class="scroll"><table id="tasks"></table></div></div>
<script>
const INTERVAL = 2000;
function esc(v){ return String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }
function bytes(n){ if(n===null||n===undefined) return '-'; n=Number(n); const u=['B','KiB','MiB','GiB','TiB']; let i=0; while(Math.abs(n)>=1024 && i<u.length-1){n/=1024;i++;} return n.toFixed(1)+' '+u[i]; }
function pct(a,b){ if(!b) return '-'; return (100*Number(a)/Number(b)).toFixed(1)+'%'; }
function bar(used,total,cls){ const p=total?Math.min(100,100*used/total):0; return `<div class="bar ${cls||''}"><div style="width:${p}%"></div></div>`; }
function table(el, headers, rows){ el.innerHTML = '<tr>'+headers.map(h=>`<th>${esc(h)}</th>`).join('')+'</tr>' + rows.map(r=>'<tr>'+r.map(c=>`<td>${c}</td>`).join('')+'</tr>').join(''); }
const COLORS = ['#60a5fa','#34d399','#fbbf24','#f87171','#a78bfa','#22d3ee','#fb7185','#a3e635'];
function drawHistory(rows){
  const c = document.getElementById('chart'), ctx = c.getContext('2d');
  const W = c.width, H = c.height, pad = 32;
  ctx.clearRect(0,0,W,H);
  if (!rows || rows.length < 2) { document.getElementById('legend').textContent = 'waiting for history…'; return; }
  const t0 = rows[0].ts, t1 = rows[rows.length-1].ts || t0 + 1;
  const x = t => pad + (t1>t0 ? (t-t0)/(t1-t0) : 0) * (W-2*pad);
  const y = p => H-pad - Math.max(0,Math.min(100,p))/100 * (H-2*pad);
  ctx.strokeStyle = '#2a3545'; ctx.lineWidth = 1;
  for (const p of [0,25,50,75,100]) { ctx.beginPath(); ctx.moveTo(pad,y(p)); ctx.lineTo(W-pad,y(p)); ctx.stroke(); }
  ctx.fillStyle = '#7d8fa3'; ctx.font = '11px monospace';
  ctx.fillText('100%', 2, y(100)+4); ctx.fillText('0%', 10, y(0)+4);
  const series = [];
  series.push({name:'host free', color:COLORS[0], get:r => (r.host_total_bytes ? 100*r.host_available_bytes/r.host_total_bytes : null)});
  const ids = (rows[rows.length-1].devices || []).map(d => d.device_id);
  ids.forEach((id, i) => series.push({name:String(id), color:COLORS[(i+1)%COLORS.length], get:r => {
    const d = (r.devices || []).find(x => String(x.device_id) === String(id));
    return d && d.total_vram_bytes ? 100*d.used_vram_bytes/d.total_vram_bytes : null;
  }}));
  for (const ser of series) {
    ctx.strokeStyle = ser.color; ctx.lineWidth = 1.5; ctx.beginPath(); let started=false;
    for (const r of rows) { const v = ser.get(r); if (v===null||v===undefined) continue; const px=x(r.ts), py=y(v); if(!started){ctx.moveTo(px,py);started=true;} else ctx.lineTo(px,py); }
    if (started) ctx.stroke();
  }
  document.getElementById('legend').textContent = series.map((s,i)=>`${i?'  ·  ':''}${s.name}`).join('');
}
const tCanvas = document.getElementById('throughput');
const tCtx = tCanvas.getContext('2d');
const TPAD = {l:54, r:58, t:18, b:30};
const TCOL = {completed:'#60a5fa', rate:'#34d399'};
const tState = {payload:null, mode:'all', view:null, hover:null, drag:null, w:1000, h:260};
function tDataRange(){
  const pts = tState.payload?.points || [];
  if (!pts.length) return null;
  return [Number(pts[0].ts), Number(pts[pts.length-1].ts)];
}
function tView(){ return tState.view || tDataRange() || [0,1]; }
function tClampView(a,b){
  const r = tDataRange(); if (!r) return [a,b];
  const s=r[0], e=r[1]; let span=Math.max(1,b-a);
  if (e-s <= span) return [s,e];
  if (a < s) { a=s; b=s+span; }
  if (b > e) { b=e; a=e-span; }
  return [Math.max(s,a), Math.min(e,b)];
}
function tNiceMax(v){
  if (!isFinite(v) || v <= 0) return 1;
  const exp = Math.floor(Math.log10(v)), base = Math.pow(10,exp), x = v/base;
  const m = x <= 1 ? 1 : x <= 2 ? 2 : x <= 5 ? 5 : 10;
  return m*base;
}
function tFmt(ts, span){
  const d = new Date(ts*1000), hh=String(d.getHours()).padStart(2,'0'), mm=String(d.getMinutes()).padStart(2,'0');
  if (span > 86400*2) return `${d.getMonth()+1}/${d.getDate()}`;
  if (span > 86400) return `${d.getMonth()+1}/${d.getDate()} ${hh}:${mm}`;
  return `${hh}:${mm}`;
}
function tTimeAt(x, w){
  const [a,b]=tView(), p=TPAD.l, q=w-TPAD.r;
  return a + (Math.max(p,Math.min(q,x))-p)/Math.max(1,q-p)*(b-a);
}
function tX(ts, w){
  const [a,b]=tView();
  return TPAD.l + (b>a ? (ts-a)/(b-a) : 0)*(w-TPAD.l-TPAD.r);
}
function tPointAt(t){
  const pts=tState.payload?.points||[];
  if (!pts.length) return null;
  let lo=0, hi=pts.length-1;
  while (lo<hi) { const mid=(lo+hi)>>1; if (Number(pts[mid].ts) < t) lo=mid+1; else hi=mid; }
  let best=pts[lo];
  if (lo>0 && Math.abs(Number(pts[lo-1].ts)-t) < Math.abs(Number(best.ts)-t)) best=pts[lo-1];
  return best;
}
function tMouse(e){ const r=tCanvas.getBoundingClientRect(); return {x:e.clientX-r.left, y:e.clientY-r.top}; }
function drawThroughput(){
  const ctx=tCtx, W=tState.w, H=tState.h;
  ctx.clearRect(0,0,W,H);
  const pts=tState.payload?.points||[];
  const legend=document.getElementById('throughput-legend');
  if (!pts.length) {
    legend.textContent='waiting for completed trials…';
    ctx.fillStyle='#7d8fa3'; ctx.font='12px monospace';
    ctx.fillText('waiting for completed trials…', TPAD.l, H/2);
    return;
  }
  const [v0,v1]=tView(), plotW=W-TPAD.l-TPAD.r, plotH=H-TPAD.t-TPAD.b;
  if (plotW<=10 || plotH<=10) return;
  let maxC=1, maxR=1;
  for (const p of pts) {
    const ts=Number(p.ts);
    // Cumulative completed is non-decreasing; use the value at the right
    // edge even when the zoomed window has no sample point inside it.
    if (ts <= v1) maxC=Math.max(maxC, Number(p.completed)||0);
    if (ts >= v0 && ts <= v1) maxR=Math.max(maxR, Number(p.throughput_per_hour)||0);
  }
  maxC=tNiceMax(maxC); maxR=tNiceMax(maxR);
  const x=ts=>tX(ts,W), yl=v=>TPAD.t+plotH-(v/maxC)*plotH, yr=v=>TPAD.t+plotH-(v/maxR)*plotH;
  ctx.strokeStyle='#2a3545'; ctx.lineWidth=1; ctx.font='11px monospace';
  for (let i=0;i<=4;i++){
    const yy=TPAD.t+plotH*i/4;
    ctx.beginPath(); ctx.moveTo(TPAD.l,yy); ctx.lineTo(W-TPAD.r,yy); ctx.stroke();
    ctx.fillStyle='#7d8fa3'; ctx.textAlign='right'; ctx.fillText(String(Math.round(maxC*(4-i)/4)), TPAD.l-6, yy+4);
    ctx.textAlign='left'; ctx.fillText((maxR*(4-i)/4).toFixed(maxR<10?1:0), W-TPAD.r+6, yy+4);
  }
  ctx.textAlign='center';
  for (let i=0;i<=5;i++){ const ts=v0+(v1-v0)*i/5; ctx.fillText(tFmt(ts, v1-v0), x(ts), H-TPAD.b+18); }
  ctx.textAlign='left'; ctx.fillStyle=TCOL.completed; ctx.fillText('completed', TPAD.l, 12);
  ctx.textAlign='right'; ctx.fillStyle=TCOL.rate; ctx.fillText('trials/hour', W-TPAD.r, 12);
  ctx.save(); ctx.beginPath(); ctx.rect(TPAD.l,TPAD.t,plotW,plotH); ctx.clip();
  let before=null;
  for (const p of pts) { if (Number(p.ts)<=v0) before=p; else break; }
  let prevC=before ? Number(before.completed)||0 : 0;
  ctx.strokeStyle=TCOL.completed; ctx.lineWidth=1.8; ctx.beginPath(); ctx.moveTo(TPAD.l, yl(prevC));
  for (const p of pts) {
    const ts=Number(p.ts), c=Number(p.completed)||0;
    if (ts < v0) { prevC=c; continue; }
    if (ts > v1) break;
    const xx=x(ts); ctx.lineTo(xx, yl(prevC)); ctx.lineTo(xx, yl(c)); prevC=c;
  }
  ctx.lineTo(TPAD.l+plotW, yl(prevC)); ctx.stroke();
  ctx.strokeStyle=TCOL.rate; ctx.lineWidth=1.6; ctx.beginPath();
  let started=false;
  for (const p of pts) {
    const ts=Number(p.ts), r=Number(p.throughput_per_hour)||0;
    if (ts < v0) continue;
    if (ts > v1) break;
    const xx=x(ts), yy=yr(r);
    if (!started) { ctx.moveTo(xx,yy); started=true; } else ctx.lineTo(xx,yy);
  }
  if (started) ctx.stroke();
  ctx.restore();
  if (tState.drag?.type==='select') {
    const a=Math.min(tState.drag.x0,tState.drag.x1), b=Math.max(tState.drag.x0,tState.drag.x1);
    ctx.fillStyle='rgba(96,165,250,0.18)'; ctx.fillRect(a,TPAD.t,b-a,plotH);
    ctx.strokeStyle='#60a5fa'; ctx.strokeRect(a,TPAD.t,b-a,plotH);
  }
  if (tState.hover) {
    const p=tPointAt(tTimeAt(tState.hover.x,W));
    if (p) {
      const xx=x(Number(p.ts));
      ctx.strokeStyle='#7d8fa3'; ctx.setLineDash([4,4]); ctx.beginPath(); ctx.moveTo(xx,TPAD.t); ctx.lineTo(xx,TPAD.t+plotH); ctx.stroke(); ctx.setLineDash([]);
      ctx.fillStyle=TCOL.completed; ctx.beginPath(); ctx.arc(xx,yl(Number(p.completed)||0),3,0,Math.PI*2); ctx.fill();
      ctx.fillStyle=TCOL.rate; ctx.beginPath(); ctx.arc(xx,yr(Number(p.throughput_per_hour)||0),3,0,Math.PI*2); ctx.fill();
      const lines=[new Date(Number(p.ts)*1000).toLocaleString(), `completed: ${p.completed}`, `throughput: ${Number(p.throughput_per_hour).toFixed(2)} /h`, `in window: ${p.completed_in_window}`];
      ctx.font='11px monospace'; const bw=Math.max(...lines.map(s=>ctx.measureText(s).width))+16, bh=lines.length*16+8;
      let bx=xx+10; if (bx+bw>W-4) bx=xx-bw-10;
      let by=TPAD.t+6; if (by+bh>H-4) by=H-bh-4;
      ctx.fillStyle='rgba(12,16,22,0.94)'; ctx.strokeStyle='#34445a'; ctx.fillRect(bx,by,bw,bh); ctx.strokeRect(bx,by,bw,bh);
      ctx.fillStyle='#d8e0ea'; ctx.textAlign='left'; lines.forEach((s,i)=>ctx.fillText(s,bx+8,by+16+i*16));
    }
  }
  legend.innerHTML=`<span style="color:${TCOL.completed}">■</span> 累计完成 · <span style="color:${TCOL.rate}">■</span> 吞吐量（1h 滚动, trials/hour）`;
}
function tFit(){
  const dpr=window.devicePixelRatio||1, w=Math.max(320,Math.floor(tCanvas.clientWidth||tCanvas.parentElement.clientWidth-24||1000)), h=260;
  tCanvas.width=Math.floor(w*dpr); tCanvas.height=Math.floor(h*dpr); tCanvas.style.height=h+'px';
  tCtx.setTransform(dpr,0,0,dpr,0,0); tState.w=w; tState.h=h; drawThroughput();
}
function tSetData(payload){
  tState.payload=payload||{points:[]};
  const r=tDataRange();
  if (!r) { tState.view=null; drawThroughput(); return; }
  const s=r[0], e=r[1];
  if (tState.mode==='all' || !tState.view) tState.view=[s,e];
  else if (tState.mode==='1h') tState.view=[Math.max(s,e-3600),e];
  else tState.view=tClampView(tState.view[0],tState.view[1]);
  drawThroughput();
}
document.querySelectorAll('[data-trange]').forEach(btn=>btn.addEventListener('click',()=>{ tState.mode=btn.dataset.trange; tState.view=null; tSetData(tState.payload); }));
tCanvas.addEventListener('wheel', e=>{
  if (!tDataRange()) return;
  e.preventDefault();
  const {x}=tMouse(e), ts=tTimeAt(x,tState.w), [a,b]=tView(), span=b-a, factor=e.deltaY>0?1.2:1/1.2;
  let na=ts-(ts-a)*factor, nb=ts+(b-ts)*factor;
  if (nb-na<60) { const mid=(na+nb)/2; na=mid-30; nb=mid+30; }
  tState.view=tClampView(na,nb); tState.mode='manual'; drawThroughput();
}, {passive:false});
tCanvas.addEventListener('mousedown', e=>{
  if (!tDataRange()) return;
  const {x}=tMouse(e);
  tState.drag = e.shiftKey ? {type:'select', x0:x, x1:x} : {type:'pan', x0:x, view:[...tView()]};
  tState.hover=null; e.preventDefault();
});
tCanvas.addEventListener('mousemove', e=>{
  const {x,y}=tMouse(e);
  if (tState.drag?.type==='select') { tState.drag.x1=x; drawThroughput(); return; }
  if (tState.drag?.type==='pan') {
    const [a,b]=tState.drag.view, span=b-a;
    const dt=-(x-tState.drag.x0)/Math.max(1,tState.w-TPAD.l-TPAD.r)*span;
    tState.view=tClampView(a+dt,b+dt); tState.mode='manual'; drawThroughput(); return;
  }
  if (x < TPAD.l || x > tState.w-TPAD.r || y < TPAD.t || y > tState.h-TPAD.b) {
    tState.hover=null; drawThroughput(); return;
  }
  tState.hover={x}; drawThroughput();
});
tCanvas.addEventListener('mouseup', ()=>{
  const d=tState.drag;
  if (d?.type==='select') {
    const a=Math.min(d.x0,d.x1), b=Math.max(d.x0,d.x1);
    if (b-a>5) { const ta=tTimeAt(a,tState.w), tb=tTimeAt(b,tState.w); tState.view=tClampView(Math.min(ta,tb),Math.max(ta,tb)); tState.mode='manual'; }
  }
  tState.drag=null; drawThroughput();
});
tCanvas.addEventListener('mouseleave', ()=>{ tState.hover=null; tState.drag=null; drawThroughput(); });
tCanvas.addEventListener('dblclick', ()=>{ tState.mode='all'; tState.view=null; tSetData(tState.payload); });
window.addEventListener('resize', tFit);
if (window.ResizeObserver) new ResizeObserver(()=>tFit()).observe(tCanvas.parentElement);
requestAnimationFrame(tFit);

async function refresh(){
  try {
    const [ov, hist, throughput] = await Promise.all([
      fetch('/api/overview', {cache:'no-store'}),
      fetch('/api/system?limit=300', {cache:'no-store'}),
      fetch('/api/throughput?window_s=3600&max_points=600', {cache:'no-store'})
    ]);
    const d = await ov.json();
    const h = await hist.json();
    const tp = await throughput.json();
    const s = d.state;
    const sys = d.system || {};
    document.getElementById('status').textContent = s ? `mode=${s.mode}  updated=${new Date((s.ts||0)*1000).toLocaleTimeString()}  root=${window.location.origin}` : 'waiting for orchestrator state…';
    if (s) {
      const h = s.system || {};
      const avail=h.host_available_bytes||0, total=h.host_total_bytes||0;
      document.getElementById('host').innerHTML = `<div class="row"><span class="big">${bytes(avail)}</span><span class="muted">free / ${bytes(total)}</span></div>${bar(total-avail,total, avail < (s.watchdog?.reserve_bytes||0) ? 'warn':'')}<div class="muted">reserve ${bytes(s.watchdog?.reserve_bytes)}  hard ${bytes(s.watchdog?.hard_bytes)}</div>`;
      const c = s.counts || {};
      document.getElementById('counts').innerHTML = `<div class="row"><span>completed</span><b>${c.completed||0}</b></div><div class="row"><span>running</span><b>${c.running||0}</b></div><div class="row"><span>queued</span><b>${c.queued||0}</b></div><div class="row"><span>failed</span><b>${c.failed||0}</b></div><div class="row"><span>skipped</span><b>${c.skipped||0}</b></div><div class="row"><span>asked</span><b>${c.asked||0}</b></div>`;
      document.getElementById('watchdog').innerHTML = `<div class="row"><span>below hard</span><b>${s.watchdog?.below_hard||0}</b></div><div class="row"><span>cold start</span><b>${s.cold_start?.active?'yes':'no'} (${s.cold_start?.remaining||0})</b></div>`;
      const devs = h.devices || [];
      document.getElementById('devices').innerHTML = devs.length ? devs.map(x => {
        const used=Number(x.used_vram_bytes||0), tot=Number(x.total_vram_bytes||0);
        return `<div style="margin-bottom:10px"><div class="row"><b>${esc(x.name||x.device_id)}</b><span class="muted">${esc(x.kind)} ${esc(x.device_id)}</span></div>${bar(used,tot)}<div class="muted">${bytes(used)} / ${bytes(tot)}  external ${bytes(x.external_vram_bytes)}  free ${bytes(x.free_vram_bytes)}  util ${x.utilization ?? '-'}%</div></div>`;
      }).join('') : '<div class="muted">no devices</div>';
      table(document.getElementById('queue'), ['task','trial','estimate vram','estimate host'], (s.queue||[]).map(q => [esc(q.task_id), esc(q.trial_id), bytes(q.estimate?.demand?.vram_bytes), bytes(q.estimate?.demand?.host_mem_bytes)]));
      table(document.getElementById('running'), ['task','trial','device','pid','started','estimate host'], (s.running||[]).map(q => [esc(q.task_id), esc(q.trial_id), esc(q.device_id), esc(q.pid), q.started_at?new Date(q.started_at*1000).toLocaleTimeString():'-', bytes(q.estimate?.demand?.host_mem_bytes)]));
    }
    const rows = (d.tasks||[]).slice().reverse();
    table(document.getElementById('tasks'), ['task','status','objective','device','duration','vram peak','host peak'], rows.map(t => [esc(t.task_id), `<span class="${esc(t.status)}">${esc(t.status)}</span>`, esc((t.objectives||[]).join(', ')), esc(t.device_id), t.duration_s?Number(t.duration_s).toFixed(1)+'s':'-', bytes(t.peaks?.vram_bytes), bytes(t.peaks?.host_mem_bytes ?? t.peaks?.host_rss_bytes)]));
    drawHistory(h.rows || []);
    tSetData(tp);
  } catch(e) {
    document.getElementById('status').textContent = 'panel error: '+e;
  }
}
refresh(); setInterval(refresh, INTERVAL);
</script>
</body>
</html>
"""


if __name__ == "__main__":
    raise SystemExit(main())
