/* ---- 20-charts.js ---- */
/* ============================================================
   SVG 图表（无外部依赖）
   ============================================================ */

function barChart(hourly, opts = {}) {
  const data = Array.isArray(hourly) && hourly.length === 24 ? hourly : new Array(24).fill(0);
  const W = opts.width || 720, H = opts.height || 186;
  const x0 = 30, x1 = W - 10, y0 = 14, y1 = H - 38;
  const max = Math.max.apply(null, data.concat([1]));
  const slot = (x1 - x0) / 24;
  const bw = Math.max(6, slot - 8);
  const curHour = new Date().getHours();

  let bars = '';
  data.forEach((v, i) => {
    const h = v ? Math.max(2, (v / max) * (y1 - y0)) : 0;
    const x = x0 + i * slot + (slot - bw) / 2;
    const y = y1 - h;
    const cls = i === curHour ? 'bar now' : (v ? 'bar' : 'bar dim');
    bars += '<rect class="' + cls + '" x="' + x.toFixed(1) + '" y="' + y.toFixed(1) + '" width="' + bw.toFixed(1) + '" height="' + Math.max(h, 1).toFixed(1) + '"><title>' +
      pad2(i) + ':00 · ' + v + ' 单</title></rect>';
  });

  let ticks = '';
  for (let i = 0; i < 24; i += 3) {
    ticks += '<text class="tick" x="' + (x0 + i * slot + slot / 2).toFixed(1) + '" y="' + (y1 + 18) + '" text-anchor="middle">' + pad2(i) + '</text>';
  }

  const grid = [0, 0.5, 1].map(p => {
    const y = y1 - p * (y1 - y0);
    return '<line class="axis" x1="' + x0 + '" y1="' + y.toFixed(1) + '" x2="' + x1 + '" y2="' + y.toFixed(1) + '"/>' +
      '<text class="tick" x="' + (x0 - 8) + '" y="' + (y + 3).toFixed(1) + '" text-anchor="end">' + Math.round(max * p) + '</text>';
  }).join('');

  return '<svg class="chart" viewBox="0 0 ' + W + ' ' + H + '" role="img" aria-label="' + esc(opts.label || '24 小时事件分布') + '">' +
    grid + bars + ticks +
    '<text class="tick" x="' + x0 + '" y="' + (H - 6) + '">小时</text>' +
    '<text class="tick" x="' + x1 + '" y="' + (H - 6) + '" text-anchor="end">单位：单</text>' +
    '</svg>';
}

function lineChart(series, opts = {}) {
  const list = Array.isArray(series) ? series : [];
  const W = 720, H = 210;
  const x0 = 34, x1 = W - 12, y0 = 16, y1 = 168;
  const n = list.reduce((m, s) => Math.max(m, (s.samples || []).length), 0) || 1;

  let grid = '';
  [0, 0.25, 0.5, 0.75, 1].forEach(p => {
    const y = y1 - p * (y1 - y0);
    grid += '<line class="axis" x1="' + x0 + '" y1="' + y.toFixed(1) + '" x2="' + x1 + '" y2="' + y.toFixed(1) + '"/>' +
      '<text class="tick" x="' + (x0 - 8) + '" y="' + (y + 3).toFixed(1) + '" text-anchor="end">' + Math.round(p * 100) + '%</text>';
  });

  const th = opts.threshold;
  if (typeof th === 'number') {
    const y = y1 - th * (y1 - y0);
    grid += '<line class="axis" x1="' + x0 + '" y1="' + y.toFixed(1) + '" x2="' + x1 + '" y2="' + y.toFixed(1) + '" stroke-dasharray="3 3"/>' +
      '<text class="tick" x="' + (x0 + 4) + '" y="' + (y - 6).toFixed(1) + '">阈值 ' + Math.round(th * 100) + '%</text>';
  }

  let lines = '';
  list.forEach((s, si) => {
    const samples = s.samples || [];
    const pts = samples.map((p, i) => {
      const x = x0 + (n === 1 ? 0 : (i / (n - 1)) * (x1 - x0));
      const v = Math.max(0, Math.min(1, p.v));
      const y = y1 - v * (y1 - y0);
      return x.toFixed(1) + ',' + y.toFixed(1);
    }).join(' ');
    lines += '<polyline class="line line-' + (si % 6) + '" points="' + pts + '"/>';
    const last = samples[samples.length - 1];
    if (last) {
      const x = x1, y = y1 - Math.max(0, Math.min(1, last.v)) * (y1 - y0);
      lines += '<circle class="dot line-' + (si % 6) + '" cx="' + x + '" cy="' + y.toFixed(1) + '" r="2.6"/>';
    }
  });

  const first = list[0] && list[0].samples && list[0].samples[0];
  const lastS = list[0] && list[0].samples && list[0].samples[list[0].samples.length - 1];
  const xl = first && lastS
    ? '<text class="tick" x="' + x0 + '" y="' + (y1 + 18) + '">' + hm(first.t) + '</text><text class="tick" x="' + x1 + '" y="' + (y1 + 18) + '" text-anchor="end">' + hm(lastS.t) + '</text>'
    : '';

  return '<svg class="chart" viewBox="0 0 ' + W + ' ' + H + '" role="img" aria-label="' + esc(opts.label || '站点负荷时序') + '">' +
    grid + lines + xl + '</svg>';
}

function chartLegend(series) {
  return '<div class="chart-legend">' + (series || []).map((s, i) =>
    '<span><i class="line-' + (i % 6) + '"></i>' + esc(s.station_name || s.station_id) + '</span>'
  ).join('') + '</div>';
}

function siteMap(stations) {
  const list = Array.isArray(stations) ? stations : [];
  const W = 680, H = 400;
  const pad = 56;
  const lat = list.map(s => Number(s.lat)).filter(v => isFinite(v));
  const lng = list.map(s => Number(s.lng)).filter(v => isFinite(v));
  const useGeo = lat.length === list.length && lng.length === list.length && list.length > 1;
  const minLat = Math.min.apply(null, lat) || 0, maxLat = Math.max.apply(null, lat) || 1;
  const minLng = Math.min.apply(null, lng) || 0, maxLng = Math.max.apply(null, lng) || 1;

  let body = '';
  list.forEach((s, i) => {
    const flipY = i % 2 === 1;
    let x, y;
    if (useGeo) {
      x = pad + ((Number(s.lng) - minLng) / (maxLng - minLng || 1)) * (W - pad * 2);
      y = pad + (1 - (Number(s.lat) - minLat) / (maxLat - minLat || 1)) * (H - pad * 2);
    } else {
      const cols = Math.ceil(Math.sqrt(list.length));
      x = pad + (i % cols) * ((W - pad * 2) / Math.max(cols - 1, 1));
      y = pad + Math.floor(i / cols) * ((H - pad * 2) / Math.max(Math.ceil(list.length / cols) - 1, 1));
    }
    const hot = Number(s.fill_ratio) >= 0.85;
    const off = s.online === false;
    const cls = 'site' + (off ? ' off' : '') + (hot ? ' hot' : '');
    const flip = x > W - 130;
    const lx = flip ? x - 18 : x + 18;
    const anchor = flip ? 'end' : 'start';
    body += '<g class="' + cls + '" data-act="open-station" data-id="' + esc(s.id) + '" role="button" tabindex="0" aria-label="' + esc(s.name) + '">' +
      '<circle class="ring" cx="' + x.toFixed(1) + '" cy="' + y.toFixed(1) + '" r="14"/>' +
      '<circle class="core" cx="' + x.toFixed(1) + '" cy="' + y.toFixed(1) + '" r="3.4"/>' +
      '<text x="' + lx.toFixed(1) + '" y="' + (flipY ? y + 22 : y - 4).toFixed(1) + '" text-anchor="' + anchor + '">' + esc(s.name) + '</text>' +
      '<text class="code" x="' + lx.toFixed(1) + '" y="' + (flipY ? y + 36 : y + 10).toFixed(1) + '" text-anchor="' + anchor + '">' + esc(s.code || s.id) + ' · ' + pct(Number(s.fill_ratio)) + (off ? ' · 离线' : '') + '</text>' +
      (s.open_cases ? '<text class="alert" x="' + (x + 11).toFixed(1) + '" y="' + (y - 10).toFixed(1) + '" text-anchor="middle">' + s.open_cases + '</text>' : '') +
      '</g>';
  });

  return '<svg class="map" viewBox="0 0 ' + W + ' ' + H + '" role="img" aria-label="站点分布示意（坐标为演示数据）">' +
    '<rect x="0.5" y="0.5" width="' + (W - 1) + '" height="' + (H - 1) + '" fill="none" stroke="none"/>' +
    body + '</svg>';
}

function fillBar(ratio, hot) {
  const v = typeof ratio === 'number' ? Math.max(0, Math.min(1, ratio)) : 0;
  return '<div class="fill' + (hot || v >= 0.85 ? ' hot' : '') + '">' +
    '<div class="track"><i style="width:' + (v * 100).toFixed(0) + '%"></i></div>' +
    '<span class="v">' + pct(v) + '</span></div>';
}

function rankRows(rows) {
  const max = rows.reduce((m, r) => Math.max(m, r.value), 1);
  return '<div class="rank">' + rows.map(r =>
    '<div class="rank-row"><span class="name">' + esc(r.name) + '</span>' +
    '<span class="bar-track"><i style="width:' + ((r.value / max) * 100).toFixed(0) + '%"></i></span>' +
    '<span class="n">' + esc(r.label || r.value) + '</span></div>'
  ).join('') + '</div>';
}
