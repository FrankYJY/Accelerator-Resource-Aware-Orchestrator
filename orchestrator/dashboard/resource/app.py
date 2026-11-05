from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from ...utils import read_json, tail_jsonl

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
async function refresh(){
  try {
    const [ov, hist] = await Promise.all([
      fetch('/api/overview', {cache:'no-store'}),
      fetch('/api/system?limit=300', {cache:'no-store'})
    ]);
    const d = await ov.json();
    const h = await hist.json();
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
