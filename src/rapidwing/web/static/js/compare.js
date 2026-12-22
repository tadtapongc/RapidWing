/**
 * Tab 4: Side-by-Side Candidate 2D Overlay & Aerodynamic Delta Table.
 */

const COMPARE_COLORS = SERIES_COLORS.slice(0, 4);

function renderCompareOverlaySVG(svgEl, compareData) {
  const W = 900, H = 540, pad = 54;
  const cands = (compareData && compareData.candidates) || [];
  if (!cands.length) {
    svgEl.innerHTML = `<text x="${W/2}" y="${H/2}" text-anchor="middle" fill="${themeColor('--text-tertiary')}" font-family="Inter, sans-serif" font-size="13">Add 2–4 trials from Pareto & sweeps or Wing designer to overlay them</text>`;
    return;
  }

  const rb = compareData.rules_box;
  let zMin = rb.min[2], zMax = rb.max[2], yMin = rb.min[1], yMax = rb.max[1];
  const zPad = (zMax - zMin) * 0.12, yPad = (yMax - yMin) * 0.14;
  const vz0 = zMin - zPad, vz1 = zMax + zPad, vy0 = yMin - yPad, vy1 = yMax + yPad;
  const scale = Math.min((W - 2 * pad) / (vz1 - vz0), (H - 2 * pad) / (vy1 - vy0));
  const offX = (W - (vz1 - vz0) * scale) * 0.5;
  const offY = (H - (vy1 - vy0) * scale) * 0.5;
  const sx = z => offX + (vz1 - z) * scale;
  const sy = y => offY + (vy1 - y) * scale;

  const parts = [];
  // Rules box
  const rx = sx(rb.max[2]), ry = sy(rb.max[1]);
  parts.push(`<rect x="${rx.toFixed(1)}" y="${ry.toFixed(1)}" width="${(sx(rb.min[2])-rx).toFixed(1)}" height="${(sy(rb.min[1])-ry).toFixed(1)}" fill="none" stroke="${themeColor('--text-tertiary')}" stroke-dasharray="6,4" stroke-width="1.3"/>`);

  cands.forEach((cand, idx) => {
    const col = COMPARE_COLORS[idx % COMPARE_COLORS.length];
    (cand.elements || []).forEach(el => {
      const pts = el.contour_zy.map(([z, y]) => `${sx(z).toFixed(1)},${sy(y).toFixed(1)}`).join(' ');
      parts.push(`<polygon points="${pts}" fill="${col}" fill-opacity="0.12" stroke="${col}" stroke-width="2"/>`);
    });
    // Legend entry top-left
    const ly = 28 + idx * 20;
    parts.push(`<rect x="20" y="${ly - 10}" width="12" height="12" rx="2" fill="${col}"/>`);
    parts.push(`<text x="38" y="${ly}" fill="${themeColor('--text-primary')}" font-family="Inter, sans-serif" font-size="11">${esc(cand.label)}</text>`);
  });

  svgEl.innerHTML = parts.join('\n');
}

function renderCompareTable(containerEl, compareData, onDownloadCandidate, onPinCandidate = null) {
  const cands = (compareData && compareData.candidates) || [];
  if (!cands.length) {
    containerEl.innerHTML = `<p class="muted">Add 1–4 designs from Runs archive, Pareto &amp; sweeps, Pinned baselines or Wing designer to overlay and compare them.</p>`;
    return;
  }

  const base = cands[0];
  const fmt = (v, d = 2) => (v != null && Number.isFinite(v) ? Number(v).toFixed(d) : '—');
  const delta = (v, b, d = 1) => {
    if (v == null || b == null) return '';
    const diff = v - b;
    const sign = diff >= 0 ? '+' : '';
    return ` <span class="muted">(${sign}${diff.toFixed(d)})</span>`;
  };

  const allParamKeys = [...new Set(cands.flatMap(c => Object.keys(c.params || {})))].sort();

  let html = `<table class="data-table"><thead><tr><th>Metric</th>`;
  cands.forEach((c, i) => {
    const col = COMPARE_COLORS[i % COMPARE_COLORS.length];
    html += `<th><span class="stl-chip-dot" style="display:inline-block; margin-right:6px; background:${col};"></span>${esc(c.label)}</th>`;
  });
  html += `</tr></thead><tbody>`;

  const rows = [
    ['Downforce (N)', c => `${fmt(c.downforce_N, 1)}${c !== base ? delta(c.downforce_N, base.downforce_N, 1) : ''}`],
    ['Drag (N)', c => `${fmt(c.drag_N, 1)}${c !== base ? delta(c.drag_N, base.drag_N, 1) : ''}`],
    ['L/D ratio', c => `${fmt(c.ld_ratio, 2)}${c !== base ? delta(c.ld_ratio, base.ld_ratio, 2) : ''}`],
    ['Lap-time J', c => `${fmt(c.lap_time_J, 1)}${c !== base ? delta(c.lap_time_J, base.lap_time_J, 1) : ''}`],
    ['CoP z (m)', c => fmt(c.cop_z, 3)],
  ];
  for (const [label, fn] of rows) {
    html += `<tr><td><strong>${label}</strong></td>${cands.map(c => `<td>${fn(c)}</td>`).join('')}</tr>`;
  }
  for (const pk of allParamKeys) {
    html += `<tr><td class="muted">${esc(pk)}</td>${cands.map(c => `<td>${fmt(c.params[pk], 4)}</td>`).join('')}</tr>`;
  }
  html += `<tr><td><strong>Actions</strong></td>${cands.map((_, i) => `
    <td>
      <div class="toolbar-row" style="gap:4px;">
        <button class="btn btn-xs btn-dl-cand" data-idx="${i}">Download CAD</button>
        ${onPinCandidate ? `<button class="btn btn-xs btn-pin-cand" data-idx="${i}" title="Pin as permanent baseline bookmark">Pin</button>` : ''}
      </div>
    </td>`).join('')}</tr>`;
  html += `</tbody></table>`;

  containerEl.innerHTML = html;
  containerEl.querySelectorAll('.btn-dl-cand').forEach(btn => {
    btn.addEventListener('click', () => onDownloadCandidate(cands[Number(btn.dataset.idx)]));
  });
  if (onPinCandidate) {
    containerEl.querySelectorAll('.btn-pin-cand').forEach(btn => {
      btn.addEventListener('click', () => onPinCandidate(cands[Number(btn.dataset.idx)]));
    });
  }
}
