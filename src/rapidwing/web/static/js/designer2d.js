/**
 * Interactive 2D SVG Cross-Section Renderer with Scroll-to-Zoom & Drag-to-Pan.
 * Displays airflow left -> right (+z on left, -z on right, +y up).
 */

const ELEMENT_COLORS = [
  { fill: 'rgba(56, 189, 248, 0.28)', stroke: '#38bdf8' },  // mainplane (sky cyan)
  { fill: 'rgba(52, 211, 153, 0.28)', stroke: '#34d399' },  // flap1 (emerald)
  { fill: 'rgba(244, 114, 182, 0.28)', stroke: '#f472b6' }, // flap2 (rose)
  { fill: 'rgba(251, 191, 36, 0.28)', stroke: '#fbbf24' },  // flap3 (amber)
  { fill: 'rgba(167, 139, 250, 0.28)', stroke: '#a78bfa' }, // flap4 (violet)
];

class Wing2DPanZoom {
  constructor(svgEl) {
    this.svg = svgEl;
    this.vb = { x: 0, y: 0, w: 900, h: 540 };
    this.dragging = false;
    this.lastPt = null;
    this._bind();
  }

  reset() {
    this.vb = { x: 0, y: 0, w: 900, h: 540 };
    this._apply();
  }

  _apply() {
    this.svg.setAttribute('viewBox', `${this.vb.x.toFixed(1)} ${this.vb.y.toFixed(1)} ${this.vb.w.toFixed(1)} ${this.vb.h.toFixed(1)}`);
  }

  _bind() {
    this.svg.addEventListener('wheel', (e) => {
      e.preventDefault();
      const rect = this.svg.getBoundingClientRect();
      if (!rect.width || !rect.height) return;
      const mx = (e.clientX - rect.left) / rect.width;
      const my = (e.clientY - rect.top) / rect.height;
      const factor = e.deltaY < 0 ? 0.85 : 1.18;
      const nw = Math.max(90, Math.min(2200, this.vb.w * factor));
      const nh = nw * (540 / 900);
      this.vb.x += (this.vb.w - nw) * mx;
      this.vb.y += (this.vb.h - nh) * my;
      this.vb.w = nw;
      this.vb.h = nh;
      this._apply();
    }, { passive: false });

    this.svg.addEventListener('mousedown', (e) => {
      if (e.button !== 0) return;
      this.dragging = true;
      this.lastPt = { x: e.clientX, y: e.clientY };
      this.svg.classList.add('panning');
    });

    window.addEventListener('mousemove', (e) => {
      if (!this.dragging || !this.lastPt) return;
      const rect = this.svg.getBoundingClientRect();
      if (!rect.width || !rect.height) return;
      const dx = (e.clientX - this.lastPt.x) * (this.vb.w / rect.width);
      const dy = (e.clientY - this.lastPt.y) * (this.vb.h / rect.height);
      this.vb.x -= dx;
      this.vb.y -= dy;
      this.lastPt = { x: e.clientX, y: e.clientY };
      this._apply();
    });

    window.addEventListener('mouseup', () => {
      if (!this.dragging) return;
      this.dragging = false;
      this.lastPt = null;
      this.svg.classList.remove('panning');
    });

    this.svg.addEventListener('dblclick', () => this.reset());
  }
}

function renderWing2DSVG(svgEl, preview) {
  const W = 900, H = 540, pad = 54;
  if (!preview || !preview.rules_box) {
    svgEl.innerHTML = `<text x="${W/2}" y="${H/2}" text-anchor="middle" fill="#64748b" font-family="Inter, sans-serif" font-size="14">Select a wing study to preview geometry</text>`;
    return;
  }

  const rb = preview.rules_box;
  let zMin = rb.min[2], zMax = rb.max[2];
  let yMin = rb.min[1], yMax = rb.max[1];

  (preview.elements || []).forEach(el => {
    (el.contour_zy || []).forEach(([z, y]) => {
      zMin = Math.min(zMin, z);
      zMax = Math.max(zMax, z);
      yMin = Math.min(yMin, y);
      yMax = Math.max(yMax, y);
    });
  });
  (preview.keepout_boxes || []).forEach(kb => {
    zMin = Math.min(zMin, kb.min[2]);
    zMax = Math.max(zMax, kb.max[2]);
    yMin = Math.min(yMin, kb.min[1]);
    yMax = Math.max(yMax, kb.max[1]);
  });
  if (preview.wing_type === 'front') yMin = Math.min(yMin, 0.0);

  const zSpan = Math.max(zMax - zMin, 0.2);
  const ySpan = Math.max(yMax - yMin, 0.2);
  const zPad = zSpan * 0.14;
  const yPad = ySpan * 0.16;
  const viewZMin = zMin - zPad, viewZMax = zMax + zPad;
  const viewYMin = yMin - yPad, viewYMax = yMax + yPad;

  const scale = Math.min((W - 2 * pad) / (viewZMax - viewZMin), (H - 2 * pad) / (viewYMax - viewYMin));
  const usedW = (viewZMax - viewZMin) * scale;
  const usedH = (viewYMax - viewYMin) * scale;
  const offX = (W - usedW) * 0.5;
  const offY = (H - usedH) * 0.5;

  const sx = (z) => offX + (viewZMax - z) * scale;
  const sy = (y) => offY + (viewYMax - y) * scale;

  const parts = [];
  parts.push(`<defs>
    <pattern id="keepout-hatch" width="8" height="8" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
      <line x1="0" y1="0" x2="0" y2="8" stroke="rgba(239,68,68,0.45)" stroke-width="2"/>
    </pattern>
    <marker id="arrow-flow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto">
      <path d="M 0 1 L 10 5 L 0 9 z" fill="#38bdf8"/>
    </marker>
  </defs>`);

  const isLight = document.body.classList.contains('light-theme');
  const gridStroke = isLight ? 'rgba(15,23,42,0.08)' : 'rgba(148,163,184,0.08)';
  const rulesTextColor = isLight ? '#b45309' : '#fbbf24';
  const keepoutTextColor = isLight ? '#b91c1c' : '#fca5a5';
  const gapColor = isLight ? '#b45309' : '#fde047';

  const step = 0.10;
  for (let z = Math.floor(viewZMin / step) * step; z <= viewZMax + 1e-6; z += step) {
    const gx = sx(z);
    if (gx >= pad * 0.4 && gx <= W - pad * 0.4) {
      parts.push(`<line x1="${gx.toFixed(1)}" y1="${pad*0.5}" x2="${gx.toFixed(1)}" y2="${H-pad*0.5}" stroke="${gridStroke}" stroke-width="1"/>`);
      parts.push(`<text x="${gx.toFixed(1)}" y="${H-14}" text-anchor="middle" fill="#64748b" font-family="JetBrains Mono, monospace" font-size="10">${z.toFixed(2)}m</text>`);
    }
  }
  for (let y = Math.floor(viewYMin / step) * step; y <= viewYMax + 1e-6; y += step) {
    const gy = sy(y);
    if (gy >= pad * 0.4 && gy <= H - pad * 0.4) {
      parts.push(`<line x1="${pad*0.5}" y1="${gy.toFixed(1)}" x2="${W-pad*0.5}" y2="${gy.toFixed(1)}" stroke="${gridStroke}" stroke-width="1"/>`);
      parts.push(`<text x="10" y="${(gy+3).toFixed(1)}" fill="#64748b" font-family="JetBrains Mono, monospace" font-size="10">${y.toFixed(2)}m</text>`);
    }
  }

  if (preview.wing_type === 'front') {
    const gy0 = sy(0.0);
    parts.push(`<line x1="${pad*0.5}" y1="${gy0.toFixed(1)}" x2="${W-pad*0.5}" y2="${gy0.toFixed(1)}" stroke="#10b981" stroke-width="2"/>`);
    parts.push(`<text x="${W-pad}" y="${(gy0-6).toFixed(1)}" text-anchor="end" fill="#059669" font-family="JetBrains Mono, monospace" font-size="10">MOVING GROUND (y = 0.000 m)</text>`);
  }

  if (preview.endplate_zy && preview.endplate_zy.length >= 3) {
    const epPts = preview.endplate_zy.map(([z, y]) => `${sx(z).toFixed(1)},${sy(y).toFixed(1)}`).join(' ');
    parts.push(`<polygon points="${epPts}" fill="rgba(167, 139, 250, 0.08)" stroke="rgba(167, 139, 250, 0.45)" stroke-width="1.2"/>`);
  }

  const rx = sx(rb.max[2]), ry = sy(rb.max[1]);
  const rw = sx(rb.min[2]) - rx, rh = sy(rb.min[1]) - ry;
  parts.push(`<rect x="${rx.toFixed(1)}" y="${ry.toFixed(1)}" width="${rw.toFixed(1)}" height="${rh.toFixed(1)}" fill="none" stroke="#d97706" stroke-dasharray="6,4" stroke-width="1.4"/>`);
  parts.push(`<text x="${(rx+6).toFixed(1)}" y="${(ry-6).toFixed(1)}" fill="${rulesTextColor}" font-family="JetBrains Mono, monospace" font-size="10">FSAE RULES BOX (${((rb.max[2]-rb.min[2])*1000).toFixed(0)} × ${((rb.max[1]-rb.min[1])*1000).toFixed(0)} mm)</text>`);

  (preview.keepout_boxes || []).forEach((kb, idx) => {
    const kx = sx(kb.max[2]), ky = sy(kb.max[1]);
    const kw = sx(kb.min[2]) - kx, kh = sy(kb.min[1]) - ky;
    parts.push(`<rect x="${kx.toFixed(1)}" y="${ky.toFixed(1)}" width="${kw.toFixed(1)}" height="${kh.toFixed(1)}" fill="url(#keepout-hatch)" stroke="#ef4444" stroke-width="1.2"/>`);
    parts.push(`<text x="${(kx+4).toFixed(1)}" y="${(ky+13).toFixed(1)}" fill="${keepoutTextColor}" font-family="JetBrains Mono, monospace" font-size="9.5">KEEP-OUT ${idx+1}</text>`);
  });

  const violatedText = (preview.violations || []).map(v => v.message).join(' ');

  (preview.elements || []).forEach((el, idx) => {
    const col = ELEMENT_COLORS[idx % ELEMENT_COLORS.length];
    const isBad = violatedText.includes(el.name);
    const fill = isBad ? 'rgba(239, 68, 68, 0.35)' : col.fill;
    const stroke = isBad ? '#ef4444' : col.stroke;

    const polyPts = el.contour_zy.map(([z, y]) => `${sx(z).toFixed(1)},${sy(y).toFixed(1)}`).join(' ');
    parts.push(`<polygon points="${polyPts}" fill="${fill}" stroke="${stroke}" stroke-width="2"/>`);
    parts.push(`<line x1="${sx(el.le_zy[0]).toFixed(1)}" y1="${sy(el.le_zy[1]).toFixed(1)}" x2="${sx(el.te_zy[0]).toFixed(1)}" y2="${sy(el.te_zy[1]).toFixed(1)}" stroke="${stroke}" stroke-opacity="0.45" stroke-dasharray="3,3" stroke-width="1"/>`);

    const mz = 0.5 * (el.le_zy[0] + el.te_zy[0]);
    const my = 0.5 * (el.le_zy[1] + el.te_zy[1]);
    const chordMm = (el.chord * 1000).toFixed(0);
    const labelOffset = idx === 1 ? 26 : 16;
    const labelY = Math.min(sy(el.le_zy[1]), sy(el.te_zy[1]), sy(my)) - labelOffset;
    const labelX = sx(mz) + (idx === 1 ? -28 : 0);
    parts.push(`<text x="${labelX.toFixed(1)}" y="${labelY.toFixed(1)}" text-anchor="middle" fill="${stroke}" font-family="JetBrains Mono, monospace" font-size="10" font-weight="600">${el.name} · ${chordMm}mm · ${el.aoa_deg.toFixed(1)}°</text>`);

    if (el.slot_arrow) {
      const a = el.slot_arrow.from_zy, b = el.slot_arrow.to_zy;
      const ax = sx(a[0]), ay = sy(a[1]), bx = sx(b[0]), by = sy(b[1]);
      parts.push(`<line x1="${ax.toFixed(1)}" y1="${ay.toFixed(1)}" x2="${bx.toFixed(1)}" y2="${by.toFixed(1)}" stroke="${gapColor}" stroke-width="1.8"/>`);
      parts.push(`<circle cx="${ax.toFixed(1)}" cy="${ay.toFixed(1)}" r="2.5" fill="${gapColor}"/>`);
      parts.push(`<circle cx="${bx.toFixed(1)}" cy="${by.toFixed(1)}" r="2.5" fill="${gapColor}"/>`);
      const ovTxt = el.slot_overlap_mm != null ? ` / ov ${el.slot_overlap_mm.toFixed(1)}` : '';
      const gapTextY = Math.max(ay, by) + 15;
      parts.push(`<text x="${((ax+bx)/2 + 4).toFixed(1)}" y="${gapTextY.toFixed(1)}" fill="${gapColor}" font-family="JetBrains Mono, monospace" font-size="9.5">gap ${el.slot_arrow.gap_mm.toFixed(1)}${ovTxt}mm</text>`);
    }

    if (el.overlap_seg && Math.abs(el.overlap_seg.overlap_mm) >= 0.5) {
      const ox1 = sx(el.overlap_seg.up_te_z);
      const ox2 = sx(el.overlap_seg.le_z);
      const oy = sy(el.overlap_seg.y_ref);
      parts.push(`<line x1="${ox1.toFixed(1)}" y1="${oy.toFixed(1)}" x2="${ox2.toFixed(1)}" y2="${oy.toFixed(1)}" stroke="rgba(148,163,184,0.65)" stroke-dasharray="2,2" stroke-width="1.2"/>`);
      parts.push(`<line x1="${ox1.toFixed(1)}" y1="${(oy-4).toFixed(1)}" x2="${ox1.toFixed(1)}" y2="${(oy+4).toFixed(1)}" stroke="rgba(148,163,184,0.65)" stroke-width="1.2"/>`);
      parts.push(`<line x1="${ox2.toFixed(1)}" y1="${(oy-4).toFixed(1)}" x2="${ox2.toFixed(1)}" y2="${(oy+4).toFixed(1)}" stroke="rgba(148,163,184,0.65)" stroke-width="1.2"/>`);
    }
  });

  parts.push(`<line x1="65" y1="54" x2="145" y2="54" stroke="#38bdf8" stroke-width="2" marker-end="url(#arrow-flow)"/>`);
  parts.push(`<text x="153" y="58" fill="#38bdf8" font-family="JetBrains Mono, monospace" font-size="11">U∞ (-z)</text>`);

  svgEl.innerHTML = parts.join('\n');
}
