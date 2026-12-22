/**
 * Interactive 2D SVG Cross-Section Renderer with Scroll-to-Zoom & Drag-to-Pan.
 * Displays airflow left -> right (+z on left, -z on right, +y up).
 */

const ELEMENT_COLORS = SERIES_COLORS.slice(0, 5).map(c => ({ fill: `${c}40`, stroke: c }));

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

/** Grid label in metres, without a "-0.00". */
function axisLabel(v) {
  return `${(Math.abs(v) < 0.005 ? 0 : v).toFixed(2)} m`;
}

function renderWing2DSVG(svgEl, preview) {
  const W = 900, H = 540, pad = 54;
  if (!preview || !preview.rules_box) {
    svgEl.innerHTML = `<text x="${W/2}" y="${H/2}" text-anchor="middle" fill="${themeColor('--text-tertiary')}" font-family="Inter, sans-serif" font-size="13">Select a wing study to preview geometry</text>`;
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


  const gridStroke = themeColor('--border-subtle');
  const labelColor = themeColor('--text-tertiary');
  const inkColor = themeColor('--text-secondary');
  const dangerColor = themeColor('--accent-danger');

  const parts = [];
  parts.push(`<defs>
    <pattern id="keepout-hatch" width="8" height="8" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
      <line x1="0" y1="0" x2="0" y2="8" stroke="${dangerColor}" stroke-width="2"/>
    </pattern>
    <marker id="arrow-flow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto">
      <path d="M 0 1 L 10 5 L 0 9 z" fill="${inkColor}"/>
    </marker>
  </defs>`);

  const step = 0.10;
  for (let z = Math.floor(viewZMin / step) * step; z <= viewZMax + 1e-6; z += step) {
    const gx = sx(z);
    if (gx >= pad * 0.4 && gx <= W - pad * 0.4) {
      parts.push(`<line x1="${gx.toFixed(1)}" y1="${pad*0.5}" x2="${gx.toFixed(1)}" y2="${H-pad*0.5}" stroke="${gridStroke}" stroke-width="1"/>`);
      parts.push(`<text x="${gx.toFixed(1)}" y="${H-14}" text-anchor="middle" fill="${labelColor}" font-family="Inter, sans-serif" font-size="10.5">${axisLabel(z)}</text>`);
    }
  }
  for (let y = Math.floor(viewYMin / step) * step; y <= viewYMax + 1e-6; y += step) {
    const gy = sy(y);
    if (gy >= pad * 0.4 && gy <= H - pad * 0.4) {
      parts.push(`<line x1="${pad*0.5}" y1="${gy.toFixed(1)}" x2="${W-pad*0.5}" y2="${gy.toFixed(1)}" stroke="${gridStroke}" stroke-width="1"/>`);
      parts.push(`<text x="10" y="${(gy+3).toFixed(1)}" fill="${labelColor}" font-family="Inter, sans-serif" font-size="10.5">${axisLabel(y)}</text>`);
    }
  }

  if (preview.wing_type === 'front') {
    const gy0 = sy(0.0);
    parts.push(`<line x1="${pad*0.5}" y1="${gy0.toFixed(1)}" x2="${W-pad*0.5}" y2="${gy0.toFixed(1)}" stroke="${inkColor}" stroke-width="2"/>`);
    parts.push(`<text x="${W-pad}" y="${(gy0+16).toFixed(1)}" text-anchor="end" fill="${inkColor}" font-family="Inter, sans-serif" font-size="10.5">Moving ground (y = 0)</text>`);
  }

  if (preview.endplate_zy && preview.endplate_zy.length >= 3) {
    const epPts = preview.endplate_zy.map(([z, y]) => `${sx(z).toFixed(1)},${sy(y).toFixed(1)}`).join(' ');
    parts.push(`<polygon points="${epPts}" fill="${PART_COLORS.endplate}14" stroke="${PART_COLORS.endplate}80" stroke-width="1.2"/>`);
  }

  const rx = sx(rb.max[2]), ry = sy(rb.max[1]);
  const rw = sx(rb.min[2]) - rx, rh = sy(rb.min[1]) - ry;
  parts.push(`<rect x="${rx.toFixed(1)}" y="${ry.toFixed(1)}" width="${rw.toFixed(1)}" height="${rh.toFixed(1)}" fill="none" stroke="${labelColor}" stroke-dasharray="6,4" stroke-width="1.4"/>`);
  parts.push(`<text x="${(rx+6).toFixed(1)}" y="${(ry-6).toFixed(1)}" fill="${inkColor}" font-family="Inter, sans-serif" font-size="10.5">Rules box (${((rb.max[2]-rb.min[2])*1000).toFixed(0)} × ${((rb.max[1]-rb.min[1])*1000).toFixed(0)} mm)</text>`);

  (preview.keepout_boxes || []).forEach((kb, idx) => {
    const kx = sx(kb.max[2]), ky = sy(kb.max[1]);
    const kw = sx(kb.min[2]) - kx, kh = sy(kb.min[1]) - ky;
    parts.push(`<rect x="${kx.toFixed(1)}" y="${ky.toFixed(1)}" width="${kw.toFixed(1)}" height="${kh.toFixed(1)}" fill="url(#keepout-hatch)" stroke="${dangerColor}" stroke-width="1.2"/>`);
    parts.push(`<text x="${kx.toFixed(1)}" y="${(ky-6).toFixed(1)}" fill="${dangerColor}" font-family="Inter, sans-serif" font-size="10.5">Keep-out ${idx+1}</text>`);
  });

  const violatedText = (preview.violations || []).map(v => v.message).join(' ');

  (preview.elements || []).forEach((el, idx) => {
    const col = ELEMENT_COLORS[idx % ELEMENT_COLORS.length];
    const isBad = violatedText.includes(el.name);
    const fill = isBad ? `${dangerColor}40` : col.fill;
    const stroke = isBad ? dangerColor : col.stroke;

    const polyPts = el.contour_zy.map(([z, y]) => `${sx(z).toFixed(1)},${sy(y).toFixed(1)}`).join(' ');
    parts.push(`<polygon points="${polyPts}" fill="${fill}" stroke="${stroke}" stroke-width="2"/>`);
    parts.push(`<line x1="${sx(el.le_zy[0]).toFixed(1)}" y1="${sy(el.le_zy[1]).toFixed(1)}" x2="${sx(el.te_zy[0]).toFixed(1)}" y2="${sy(el.te_zy[1]).toFixed(1)}" stroke="${stroke}" stroke-opacity="0.45" stroke-dasharray="3,3" stroke-width="1"/>`);

    const mz = 0.5 * (el.le_zy[0] + el.te_zy[0]);
    const my = 0.5 * (el.le_zy[1] + el.te_zy[1]);
    const chordMm = (el.chord * 1000).toFixed(0);
    const labelOffset = idx === 1 ? 26 : 16;
    const labelY = Math.min(sy(el.le_zy[1]), sy(el.te_zy[1]), sy(my)) - labelOffset;
    const labelX = sx(mz) + (idx === 1 ? -28 : 0);
    parts.push(`<text x="${labelX.toFixed(1)}" y="${labelY.toFixed(1)}" text-anchor="middle" fill="${isBad ? dangerColor : themeColor('--text-primary')}" font-family="Inter, sans-serif" font-size="10.5" font-weight="600">${esc(el.name)} · ${chordMm} mm · ${el.aoa_deg.toFixed(1)}°</text>`);

    if (el.slot_arrow) {
      const a = el.slot_arrow.from_zy, b = el.slot_arrow.to_zy;
      const ax = sx(a[0]), ay = sy(a[1]), bx = sx(b[0]), by = sy(b[1]);
      parts.push(`<line x1="${ax.toFixed(1)}" y1="${ay.toFixed(1)}" x2="${bx.toFixed(1)}" y2="${by.toFixed(1)}" stroke="${inkColor}" stroke-width="1.8"/>`);
      parts.push(`<circle cx="${ax.toFixed(1)}" cy="${ay.toFixed(1)}" r="2.5" fill="${inkColor}"/>`);
      parts.push(`<circle cx="${bx.toFixed(1)}" cy="${by.toFixed(1)}" r="2.5" fill="${inkColor}"/>`);
      const ovTxt = el.slot_overlap_mm != null ? ` / ov ${el.slot_overlap_mm.toFixed(1)}` : '';
      const gapTextY = Math.max(ay, by) + 15;
      parts.push(`<text x="${((ax+bx)/2 + 4).toFixed(1)}" y="${gapTextY.toFixed(1)}" fill="${inkColor}" font-family="Inter, sans-serif" font-size="10.5">gap ${el.slot_arrow.gap_mm.toFixed(1)}${ovTxt} mm</text>`);
    }

    if (el.overlap_seg && Math.abs(el.overlap_seg.overlap_mm) >= 0.5) {
      const ox1 = sx(el.overlap_seg.up_te_z);
      const ox2 = sx(el.overlap_seg.le_z);
      const oy = sy(el.overlap_seg.y_ref);
      parts.push(`<line x1="${ox1.toFixed(1)}" y1="${oy.toFixed(1)}" x2="${ox2.toFixed(1)}" y2="${oy.toFixed(1)}" stroke="${labelColor}" stroke-dasharray="2,2" stroke-width="1.2"/>`);
      parts.push(`<line x1="${ox1.toFixed(1)}" y1="${(oy-4).toFixed(1)}" x2="${ox1.toFixed(1)}" y2="${(oy+4).toFixed(1)}" stroke="${labelColor}" stroke-width="1.2"/>`);
      parts.push(`<line x1="${ox2.toFixed(1)}" y1="${(oy-4).toFixed(1)}" x2="${ox2.toFixed(1)}" y2="${(oy+4).toFixed(1)}" stroke="${labelColor}" stroke-width="1.2"/>`);
    }
  });

  parts.push(`<line x1="65" y1="54" x2="145" y2="54" stroke="${inkColor}" stroke-width="2" marker-end="url(#arrow-flow)"/>`);
  parts.push(`<text x="153" y="58" fill="${inkColor}" font-family="Inter, sans-serif" font-size="11">Flow (−z)</text>`);

  svgEl.innerHTML = parts.join('\n');
}
