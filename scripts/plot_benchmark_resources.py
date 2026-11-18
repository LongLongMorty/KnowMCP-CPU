"""Create dependency-free SVG and interactive HTML resource plots."""
from __future__ import annotations

import argparse
import html
import json
import math
from pathlib import Path


def svg(rows, title):
    end = rows[-1]["seconds"] or 1
    maximum = math.ceil(max(r["tree_rss_bytes"] for r in rows) / 1e9 * 10) / 10 or 1
    parts = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1080 620" '
             'role="img" aria-label="Memory and system CPU over time">',
             '<rect width="1080" height="620" fill="#f8fafc"/>',
             '<g font-family="Segoe UI, sans-serif" fill="#172033">',
             f'<text x="80" y="35" font-size="22">{html.escape(title)}</text>',
             '<text x="80" y="62" font-size="13">Memory: process tree RSS (GB). CPU: whole system (%).</text>']
    for y, height, limit, field, scale, label, color in (
        (110, 170, maximum, "tree_rss_bytes", 1e9, "Process-tree memory (GB)", "#0f766e"),
        (370, 170, 100, "system_cpu_percent", 1, "System CPU (%)", "#c2410c"),
    ):
        parts.append(f'<text x="80" y="{y-18}" font-size="15">{label}</text>')
        for i in range(5):
            gy = y + height * i / 4
            value = limit * (1 - i / 4)
            parts.extend([f'<path d="M80 {gy}H1000" stroke="#dbe2ea"/>',
                          f'<text x="68" y="{gy+5}" text-anchor="end" font-size="12">{value:.1f}</text>'])
        points = " ".join(f'{80+920*r["seconds"]/end:.2f},{y+height-height*r[field]/scale/limit:.2f}'
                          for r in rows)
        parts.append(f'<polyline points="{points}" fill="none" stroke="{color}" stroke-width="1.6"/>')
        for i in range(6):
            x = 80 + 920 * i / 5
            parts.append(f'<text x="{x}" y="{y+height+24}" text-anchor="middle" font-size="12">{end*i/5:.0f}s</text>')
        previous = None
        for position, row in enumerate(rows):
            if row["phase"] != previous:
                x = 80 + 920 * row["seconds"] / end
                parts.append(f'<path d="M{x} {y}V{y+height}" stroke="#64748b" stroke-dasharray="4 4"/>')
                phase_end = next((r["seconds"] for r in rows[position + 1:]
                                  if r["phase"] != row["phase"]), end)
                if y == 110 and phase_end - row["seconds"] >= end * 0.03:
                    parts.append(f'<text x="{x+3}" y="{y+14}" font-size="11">{html.escape(row["phase"])}</text>')
                previous = row["phase"]
    parts.append('<text x="80" y="600" font-size="12">Sample target: 0.2s; actual intervals vary. Model loading is measured separately.</text></g></svg>')
    return "".join(parts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report_dir", type=Path)
    args = parser.parse_args()
    datasets = {}
    charts = {}
    for name in ("index", "warm", "query", "query-source"):
        path = args.report_dir / f"{name}_resources.json"
        if not path.exists():
            continue
        datasets[name] = json.loads(path.read_text(encoding="utf-8"))
        charts[name] = svg(datasets[name], name)
        (args.report_dir / f"{name}_resources.svg").write_text(charts[name], encoding="utf-8")
    if not datasets:
        raise SystemExit("No resource samples found")
    page = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Lenovo 报告测试 · 硬件消耗</title>
<style>body{font:16px system-ui,sans-serif;max-width:1080px;margin:28px auto;padding:0 20px;color:#172033;background:#f8fafc}
select{padding:8px;font:inherit}svg{width:100%;display:block}#chart{position:relative}#marker{position:absolute;top:14%;height:74%;width:1px;background:#334155;pointer-events:none;display:none}output{display:block;min-height:3em;padding:12px;background:#e2e8f0;border-radius:8px}p{line-height:1.6}</style>
<h1>Lenovo 报告测试：内存与 CPU</h1>
<p>内存为测试主进程及解析子进程的 RSS 合计；CPU 为整机占用。图中含模型加载阶段，不能将其与单独的建库计时混用。</p>
<label>选择阶段 <select id="dataset"><option value="index">首次建库（空 OCR / 嵌入缓存）</option><option value="warm">缓存命中后的重建</option><option value="query">混搜与路径过滤</option><option value="query-source">来源精确过滤</option></select></label>
<div id="chart"><div id="plot"></div><div id="marker"></div></div><output id="reading">在曲线上移动鼠标，查看时间点和阶段。</output>
<p>模型 bge-small；480/166 字符分块；8 推理线程、4 解析进程。样本目标间隔 0.2 秒，负载下实际间隔可能延长。</p>
<script>
const data=__DATA__,charts=__CHARTS__;
const select=document.getElementById('dataset'),plot=document.getElementById('plot'),box=document.getElementById('chart'),marker=document.getElementById('marker'),reading=document.getElementById('reading');
for(const option of [...select.options])if(!data[option.value])option.remove();
function render(){plot.innerHTML=charts[select.value];marker.style.display='none';reading.textContent='在曲线上移动鼠标，查看时间点和阶段。';}
select.addEventListener('change',render);render();
box.addEventListener('mousemove',event=>{const bounds=box.getBoundingClientRect();const fraction=((event.clientX-bounds.left)/bounds.width*1080-80)/920;
if(fraction<0||fraction>1){marker.style.display='none';return;}
const rows=data[select.value],time=fraction*rows[rows.length-1].seconds;
const row=rows.reduce((best,r)=>Math.abs(r.seconds-time)<Math.abs(best.seconds-time)?r:best,rows[0]);
marker.style.display='block';marker.style.left=(80+920*fraction)/1080*100+'%';
reading.textContent=`${row.seconds.toFixed(2)} 秒 | 阶段 ${row.phase} | 进程树内存 ${(row.tree_rss_bytes/1e9).toFixed(3)} GB | 整机 CPU ${row.system_cpu_percent.toFixed(1)}% | 解析子进程 ${row.children}`;});
box.addEventListener('mouseleave',()=>marker.style.display='none');
</script></html>"""
    page = page.replace("__DATA__", json.dumps(datasets)).replace("__CHARTS__", json.dumps(charts))
    target = args.report_dir / "resources.html"
    target.write_text(page, encoding="utf-8")
    print(target)


if __name__ == "__main__":
    main()
