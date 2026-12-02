/**
 * Standard Visual Wing Builder for RapidWing Studio (Tab 1).
 * Controls every StudyConfig wing parameter in intuitive mm & deg units,
 * supports adding/deleting elements, 3D stations, keep-out boxes, and custom .dat airfoils,
 * and stays synchronized with Tab 2 Design Space Bounds and the Study JSON Editor.
 */

const WB_COLORS = ['#38bdf8', '#34d399', '#f472b6', '#fbbf24', '#a78bfa'];

function cloneJson(obj) {
  return JSON.parse(JSON.stringify(obj));
}

function roundTo(val, digits = 4) {
  const f = Math.pow(10, digits);
  return Math.round(val * f) / f;
}

/**
 * Normalize a loaded study JSON into a complete editable draftConfig
 * where every element has explicit chord, aoa_deg, slot_gap, slot_overlap,
 * and endplate/footplate/constraints/keepout_boxes/stations always exist.
 */
function normalizeDraftConfig(rawConfig) {
  const cfg = cloneJson(rawConfig || {});
  const ds = cfg.design_space || {};
  const mid = (k, fallback) => {
    const b = ds[k];
    return Array.isArray(b) && b.length === 2 ? 0.5 * (Number(b[0]) + Number(b[1])) : fallback;
  };

  cfg.wing_type = cfg.wing_type || 'rear';
  cfg.half_span = Number(cfg.half_span ?? 0.48);
  cfg.anchor_mode = cfg.anchor_mode || (cfg.wing_type === 'front' ? 'ride_height' : 'auto_pack');
  cfg.anchor_z = Number(cfg.anchor_z ?? (cfg.wing_type === 'front' ? 0.45 : 0.15));
  cfg.anchor_y = Number(cfg.anchor_y ?? (cfg.wing_type === 'front' ? 0.045 : 0.65));
  cfg.ride_height_m = cfg.ride_height_m != null
    ? Number(cfg.ride_height_m)
    : (ds['ride_height_m'] ? mid('ride_height_m', 0.035) : 0.035);

  cfg.endplate = {
    enabled: true,
    mode: 'auto_envelope',
    thickness_m: 0.006,
    junction_mode: 'embed',
    embed_m: 0.002,
    le_radius_m: 0.003,
    margin_m: 0.020,
    ...(cfg.endplate || {}),
  };

  cfg.footplate = {
    enabled: false,
    width_m: 0.045,
    thickness_m: 0.005,
    inboard_fraction: 0.7,
    z_margin_m: 0.0,
    ...(cfg.footplate || {}),
  };

  cfg.constraints = {
    min_slot_gap_m: 0.008,
    min_element_clearance_m: 0.006,
    min_te_thickness_mm: 1.5,
    min_le_radius_mm: 0.0,
    min_spar_thickness_mm: 10.0,
    gurney_min_height_mm: 3.0,
    gurney_thickness_mm: 1.5,
    min_monotone_aoa_deg: 5.0,
    min_endplate_le_radius_m: 0.003,
    box_margin_m: 0.002,
    ...(cfg.constraints || {}),
  };

  cfg.rules_box = cfg.rules_box || { min: [0.0, 0.5, -0.5], max: [0.5, 1.2, 0.3] };
  cfg.keepout_boxes = Array.isArray(cfg.keepout_boxes) ? cfg.keepout_boxes : [];
  cfg.stations = Array.isArray(cfg.stations) ? cfg.stations : [];
  cfg.design_space = ds;

  cfg.cfd = {
    explore_fidelity: 'fast',
    verify_fidelity: 'standard',
    verify_top_k: 5,
    velocity: 20.0,
    ground_mode: cfg.wing_type === 'front' ? 'moving' : 'slip',
    turbulence_intensity: 0.005,
    force_refs: { Aref: 1.0, lRef: 1.0, CofR: 'auto' },
    domain_box: 'auto',
    base_cell_size: 'auto',
    mesh_params: { auto_gap: true, auto_size: true, auto_feature_angle: true, max_surface_level: 6 },
    snap: { multiRegionFeatureSnap: true },
    layers: { n_layers: 4, expansion_ratio: 1.15, y_plus_target: 30 },
    n_procs: 16,
    ...(cfg.cfd || {}),
  };
  cfg.cfd.force_refs = { Aref: 1.0, lRef: 1.0, CofR: 'auto', ...(cfg.cfd.force_refs || {}) };
  if (cfg.cfd.domain_box === undefined || cfg.cfd.domain_box === null) cfg.cfd.domain_box = 'auto';
  if (cfg.cfd.base_cell_size === undefined || cfg.cfd.base_cell_size === null) cfg.cfd.base_cell_size = 'auto';
  cfg.cfd.mesh_params = { auto_gap: true, auto_size: true, auto_feature_angle: true, max_surface_level: 6, ...(cfg.cfd.mesh_params || {}) };

  cfg.optimization = {
    sampler: 'qlognehvi',
    dispatch: 'async',
    max_concurrent: 4,
    warmup_sobol_trials: 16,
    n_trials: 48,
    min_downforce_N: 80.0,
    lap_time_drag_weight_k: 2.0,
    max_accept_drift_pct: 1.5,
    max_accept_std_pct: 5.0,
    ...(cfg.optimization || {}),
  };

  const elems = Array.isArray(cfg.elements) && cfg.elements.length ? cfg.elements : [
    { name: 'mainplane', airfoil: 's1223', chord: 0.30, aoa_deg: 8.0, te_thickness_mm: 1.8, min_spar_thickness_mm: 18.0 },
  ];

  const mainChord = Number(elems[0].chord ?? 0.30);
  cfg.elements = elems.map((el, idx) => {
    const pfx = `${el.name}.`;
    const fallbackChord = el.chord != null
      ? Number(el.chord)
      : (el.chord_ratio != null ? Number(el.chord_ratio) * mainChord : 0.18);
    const out = {
      ...el,
      name: String(el.name || (idx === 0 ? 'mainplane' : `flap${idx}`)),
      airfoil: typeof el.airfoil === 'string' ? el.airfoil : (el.airfoil?.name || 's1223'),
      chord: roundTo(el.chord != null ? Number(el.chord) : mid(`${pfx}chord`, fallbackChord), 5),
      aoa_deg: roundTo(el.aoa_deg != null ? Number(el.aoa_deg) : mid(`${pfx}aoa_deg`, idx * 18.0 + 8.0), 3),
      te_thickness_mm: Number(el.te_thickness_mm ?? 1.5),
      min_spar_thickness_mm: Number(el.min_spar_thickness_mm ?? (idx === 0 ? 18.0 : 8.0)),
    };
    if (idx > 0) {
      out.slot_gap = roundTo(el.slot_gap != null ? Number(el.slot_gap) : mid(`${pfx}slot_gap`, 0.012), 5);
      out.slot_overlap = roundTo(el.slot_overlap != null ? Number(el.slot_overlap) : mid(`${pfx}slot_overlap`, 0.008), 5);
    } else {
      delete out.slot_gap;
      delete out.slot_overlap;
    }
    return out;
  });

  const gurneyDefault = ds['gurney.height_mm'] ? mid('gurney.height_mm', 0.0) : Number(cfg.gurney_height_mm ?? 0.0);
  return { cfg, gurneyHeightMm: roundTo(gurneyDefault, 2) };
}

/**
 * Extract explicit live parameter dict from draftConfig so StudyConfig.build_design()
 * renders the exact visual state regardless of design_space midpoints.
 */
function buildLiveParamsFromDraft(cfg, gurneyHeightMm = 0.0) {
  const params = {};
  (cfg.elements || []).forEach((el, idx) => {
    params[`${el.name}.chord`] = Number(el.chord);
    params[`${el.name}.aoa_deg`] = Number(el.aoa_deg);
    if (idx > 0) {
      if (el.slot_gap != null) params[`${el.name}.slot_gap`] = Number(el.slot_gap);
      if (el.slot_overlap != null) params[`${el.name}.slot_overlap`] = Number(el.slot_overlap);
    }
  });
  params['gurney.height_mm'] = Number(gurneyHeightMm || 0.0);
  if (cfg.ride_height_m != null) params['ride_height_m'] = Number(cfg.ride_height_m);
  if (cfg.anchor_z != null) params['anchor_z'] = Number(cfg.anchor_z);
  if (cfg.anchor_y != null) params['anchor_y'] = Number(cfg.anchor_y);
  (cfg.stations || []).forEach((st, idx) => {
    params[`station${idx}.chord_scale`] = Number(st.chord_scale ?? 1.0);
    params[`station${idx}.aoa_offset_deg`] = Number(st.aoa_offset_deg ?? 0.0);
    params[`station${idx}.z_offset_m`] = Number(st.z_offset_m ?? 0.0);
    params[`station${idx}.y_offset_m`] = Number(st.y_offset_m ?? 0.0);
  });
  return params;
}

/**
 * Apply a trial's params dict (e.g. from Tab 3 "Load in Designer") into draftConfig.
 */
function applyParamsToDraftConfig(cfg, params) {
  if (!cfg || !params) return;
  let gurney = null;
  for (const [k, rawV] of Object.entries(params)) {
    const v = Number(rawV);
    if (!Number.isFinite(v)) continue;
    if (k === 'gurney.height_mm') { gurney = v; continue; }
    if (k === 'ride_height_m') { cfg.ride_height_m = v; continue; }
    if (k === 'anchor_z') { cfg.anchor_z = v; continue; }
    if (k === 'anchor_y') { cfg.anchor_y = v; continue; }
    const dot = k.indexOf('.');
    if (dot > 0) {
      const target = k.slice(0, dot);
      const field = k.slice(dot + 1);
      const elem = (cfg.elements || []).find(e => e.name === target);
      if (elem && ['chord', 'aoa_deg', 'slot_gap', 'slot_overlap'].includes(field)) {
        elem[field] = v;
      } else if (target.startsWith('station')) {
        const idx = Number(target.slice(7));
        if (cfg.stations && cfg.stations[idx] && ['chord_scale', 'aoa_offset_deg', 'z_offset_m', 'y_offset_m'].includes(field)) {
          cfg.stations[idx][field] = v;
        }
      }
    }
  }
  return gurney;
}

/**
 * Sync draftConfig.design_space before saving so removed elements are cleaned up,
 * new flaps get sensible bounds, and existing bounds enclose the edited nominal wing.
 */
function syncDesignSpaceWithDraft(cfg, gurneyHeightMm = 0.0) {
  const ds = { ...(cfg.design_space || {}) };
  const elemNames = new Set((cfg.elements || []).map(e => e.name));

  // Drop keys referencing deleted elements or stations
  for (const k of Object.keys(ds)) {
    const dot = k.indexOf('.');
    if (dot > 0) {
      const prefix = k.slice(0, dot);
      if (prefix === 'gurney') continue;
      if (prefix.startsWith('station')) {
        const idx = Number(prefix.slice(7));
        if (!cfg.stations || idx >= cfg.stations.length) delete ds[k];
      } else if (!elemNames.has(prefix)) {
        delete ds[k];
      }
    }
  }

  // Ensure every element has at least AoA (and gap/overlap for flaps) enclosed in bounds
  (cfg.elements || []).forEach((el, idx) => {
    const aoaKey = `${el.name}.aoa_deg`;
    if (!ds[aoaKey]) {
      ds[aoaKey] = [roundTo(el.aoa_deg - 8.0, 2), roundTo(el.aoa_deg + 8.0, 2)];
    } else {
      ds[aoaKey] = [Math.min(ds[aoaKey][0], el.aoa_deg), Math.max(ds[aoaKey][1], el.aoa_deg)];
    }
    if (idx > 0) {
      const gapKey = `${el.name}.slot_gap`;
      const ovKey = `${el.name}.slot_overlap`;
      const g = Number(el.slot_gap ?? 0.012);
      const ov = Number(el.slot_overlap ?? 0.008);
      if (!ds[gapKey]) {
        ds[gapKey] = [roundTo(Math.max(0.008, g - 0.005), 4), roundTo(g + 0.008, 4)];
      } else {
        ds[gapKey] = [Math.min(ds[gapKey][0], g), Math.max(ds[gapKey][1], g)];
      }
      if (!ds[ovKey]) {
        ds[ovKey] = [roundTo(ov - 0.008, 4), roundTo(ov + 0.010, 4)];
      } else {
        ds[ovKey] = [Math.min(ds[ovKey][0], ov), Math.max(ds[ovKey][1], ov)];
      }
    }
    const chordKey = `${el.name}.chord`;
    if (ds[chordKey]) {
      ds[chordKey] = [Math.min(ds[chordKey][0], el.chord), Math.max(ds[chordKey][1], el.chord)];
    }
  });

  if (ds['gurney.height_mm']) {
    ds['gurney.height_mm'] = [
      Math.min(ds['gurney.height_mm'][0], gurneyHeightMm),
      Math.max(ds['gurney.height_mm'][1], gurneyHeightMm),
    ];
  }
  if (ds['ride_height_m'] && cfg.ride_height_m != null) {
    ds['ride_height_m'] = [
      Math.min(ds['ride_height_m'][0], cfg.ride_height_m),
      Math.max(ds['ride_height_m'][1], cfg.ride_height_m),
    ];
  }

  cfg.design_space = ds;
  return cfg;
}

/**
 * List all candidate parameter names that can be added to Tab 2 Design Space Bounds.
 */
function listAvailableOptimizationVars(cfg) {
  const vars = [];
  (cfg.elements || []).forEach((el, idx) => {
    vars.push({ key: `${el.name}.aoa_deg`, def: [roundTo(el.aoa_deg - 8, 1), roundTo(el.aoa_deg + 8, 1)], label: `${el.name} AoA (deg)` });
    vars.push({ key: `${el.name}.chord`, def: [roundTo(Math.max(0.06, el.chord * 0.8), 3), roundTo(el.chord * 1.2, 3)], label: `${el.name} Chord (m)` });
    if (idx > 0) {
      const g = Number(el.slot_gap ?? 0.012);
      const ov = Number(el.slot_overlap ?? 0.008);
      vars.push({ key: `${el.name}.slot_gap`, def: [roundTo(Math.max(0.008, g - 0.004), 4), roundTo(g + 0.008, 4)], label: `${el.name} Slot Gap (m)` });
      vars.push({ key: `${el.name}.slot_overlap`, def: [roundTo(ov - 0.008, 4), roundTo(ov + 0.010, 4)], label: `${el.name} Slot Overlap (m)` });
    }
  });
  vars.push({ key: 'gurney.height_mm', def: [0.0, 12.0], label: 'Gurney Height (mm)' });
  if (cfg.anchor_mode === 'ride_height' || cfg.wing_type === 'front') {
    const rh = Number(cfg.ride_height_m ?? 0.035);
    vars.push({ key: 'ride_height_m', def: [roundTo(Math.max(0.02, rh - 0.01), 3), roundTo(rh + 0.02, 3)], label: 'Ride Height (m)' });
  }
  (cfg.stations || []).forEach((st, idx) => {
    vars.push({ key: `station${idx}.aoa_offset_deg`, def: [roundTo((st.aoa_offset_deg || 0) - 4, 1), roundTo((st.aoa_offset_deg || 0) + 4, 1)], label: `Station ${idx} Twist Offset (deg)` });
    vars.push({ key: `station${idx}.chord_scale`, def: [roundTo(Math.max(0.6, (st.chord_scale || 1) - 0.15), 2), roundTo((st.chord_scale || 1) + 0.15, 2)], label: `Station ${idx} Chord Scale` });
  });
  return vars;
}

class WingBuilderUI {
  constructor(appState, callbacks) {
    this.state = appState;
    this.cb = callbacks; // { onChange(immediate), onSave(filename), onAirfoilUploaded(airfoils) }
    this._bindStaticControls();
  }

  markDirty(isDirty = true) {
    this.state.draftDirty = isDirty;
    const pill = document.getElementById('unsaved-pill');
    if (pill) pill.classList.toggle('visible', Boolean(isDirty));
    if (isDirty && typeof syncDraftToJsonDrawer === 'function') {
      syncDraftToJsonDrawer();
    }
  }

  emitChange(immediate = false) {
    this.markDirty(true);
    this.state.params = buildLiveParamsFromDraft(this.state.draftConfig, this.state.gurneyHeightMm);
    this.cb.onChange(immediate);
  }

  renderAll() {
    if (!this.state.draftConfig) return;
    this.renderElements();
    this.renderGurney();
    this.renderSpanAndStations();
    this.renderEndplateAndFootplate();
    this.renderRulesInputs();
    this.renderExportFields();
    this.renderCfdAndOptSettings();
  }

  // -------------------- TAB 2: CFD & OPTIMIZATION SETTINGS --------------------
  renderCfdAndOptSettings() {
    const cfg = this.state.draftConfig;
    if (!cfg || !document.getElementById('cfd-velocity')) return;
    const cfd = cfg.cfd;
    const opt = cfg.optimization;
    const isDomAuto = !cfd.domain_box || cfd.domain_box === 'auto' || typeof cfd.domain_box !== 'object';
    const dom = isDomAuto ? null : cfd.domain_box;
    const isCofrAuto = !Array.isArray(cfd.force_refs?.CofR);
    const cofr = isCofrAuto ? null : cfd.force_refs.CofR;

    document.getElementById('cfd-velocity').value = Number(cfd.velocity ?? 20.0);
    document.getElementById('cfd-ground-mode').value = cfd.ground_mode === 'moving' ? 'moving' : 'slip';
    document.getElementById('cfd-nprocs').value = Number(cfd.n_procs ?? 16);
    document.getElementById('cfd-base-cell').value = (cfd.base_cell_size === 'auto' || cfd.base_cell_size == null) ? '' : Number(cfd.base_cell_size);
    document.getElementById('cfd-max-level').value = Number(cfd.mesh_params?.max_surface_level ?? 6);
    document.getElementById('cfd-verify-topk').value = Number(cfd.verify_top_k ?? 5);

    const domChk = document.getElementById('cfd-domain-auto');
    if (domChk) domChk.checked = isDomAuto;
    const domIds = ['cfd-dom-xmin', 'cfd-dom-ymin', 'cfd-dom-zmin', 'cfd-dom-xmax', 'cfd-dom-ymax', 'cfd-dom-zmax'];
    domIds.forEach((id, i) => {
      const inp = document.getElementById(id);
      if (!inp) return;
      inp.disabled = isDomAuto;
      inp.value = dom ? Number(i < 3 ? dom.min[i] : dom.max[i - 3]) : '';
    });

    document.getElementById('cfd-cofr-x').value = cofr ? Number(cofr[0]) : '';
    document.getElementById('cfd-cofr-y').value = cofr ? Number(cofr[1]) : '';
    document.getElementById('cfd-cofr-z').value = cofr ? Number(cofr[2]) : '';

    document.getElementById('opt-min-df').value = opt.min_downforce_N != null ? Number(opt.min_downforce_N) : 0;
    document.getElementById('opt-max-drift').value = Number(opt.max_accept_drift_pct ?? 1.5);
    document.getElementById('opt-max-std').value = Number(opt.max_accept_std_pct ?? 5.0);
  }

  // -------------------- SUB-TAB 1: ELEMENTS --------------------
  renderElements() {
    const cfg = this.state.draftConfig;
    const container = document.getElementById('elements-cards-container');
    if (!container) return;
    container.innerHTML = '';

    const elems = cfg.elements || [];
    const sum = document.getElementById('elements-summary-label');
    if (sum) sum.textContent = `${elems.length} element${elems.length > 1 ? 's' : ''} · Chord (mm), AoA (°), Gap & Overlap (mm)`;

    elems.forEach((el, idx) => {
      const color = WB_COLORS[idx % WB_COLORS.length];
      const afName = typeof el.airfoil === 'string' ? el.airfoil : (el.airfoil?.name || 's1223');
      const card = document.createElement('div');
      card.className = 'elem-card';
      card.style.borderLeftColor = color;

      const chordMm = roundTo(el.chord * 1000, 1);
      const aoaDeg = roundTo(el.aoa_deg, 1);
      const gapMm = el.slot_gap != null ? roundTo(el.slot_gap * 1000, 1) : 12.0;
      const ovMm = el.slot_overlap != null ? roundTo(el.slot_overlap * 1000, 1) : 8.0;

      const airfoils = this.state.airfoils || ['s1223', 'e423'];
      const afOptions = airfoils.map(a => `<option value="${a}" ${a === afName ? 'selected' : ''}>${a}</option>`).join('');

      card.innerHTML = `
        <div class="elem-card-header">
          <div class="toolbar-row" style="gap:5px; flex-wrap:nowrap; min-width:0; flex:1;">
            <span style="width:8px; height:8px; border-radius:2px; background:${color}; display:inline-block; flex-shrink:0;"></span>
            <input type="text" class="elem-name-input" data-role="name" value="${el.name}" title="Element name">
            <span class="badge badge-info" style="flex-shrink:0;">${idx === 0 ? 'MAIN' : `F${idx}`}</span>
          </div>
          <div class="toolbar-row" style="gap:4px; flex-wrap:nowrap; flex-shrink:0;">
            <select data-role="airfoil" style="width:94px; padding:3px 5px; font-size:11px;" title="Airfoil profile">
              ${afOptions}
            </select>
            ${elems.length > 1 ? `<button class="btn btn-danger btn-xs" data-role="delete" title="Delete ${el.name}">&times;</button>` : ''}
          </div>
        </div>

        <div class="param-slider-row">
          <span class="param-label" title="Airfoil chord length in millimeters">Chord</span>
          <input type="range" data-role="chord-s" min="60" max="450" step="1" value="${Math.max(60, Math.min(450, chordMm))}">
          <input type="number" class="slider-num" data-role="chord-n" min="20" max="1000" step="1" value="${chordMm}">
          <span class="param-unit">mm</span>
        </div>

        <div class="param-slider-row">
          <span class="param-label" title="Angle of attack relative to freestream (positive = more downforce)">Angle (AoA)</span>
          <input type="range" data-role="aoa-s" min="-10" max="78" step="0.5" value="${Math.max(-10, Math.min(78, aoaDeg))}">
          <input type="number" class="slider-num" data-role="aoa-n" min="-30" max="85" step="0.5" value="${aoaDeg}">
          <span class="param-unit">deg</span>
        </div>

        ${idx > 0 ? `
          <div class="param-slider-row">
            <span class="param-label" title="Minimum Euclidean distance from upstream TE to this flap">Slot Gap</span>
            <input type="range" data-role="gap-s" min="5" max="35" step="0.5" value="${Math.max(5, Math.min(35, gapMm))}">
            <input type="number" class="slider-num" data-role="gap-n" min="2" max="120" step="0.5" value="${gapMm}">
            <span class="param-unit">mm</span>
          </div>
          <div class="param-slider-row">
            <span class="param-label" title="Horizontal streamwise overlap between upstream TE and this flap LE (+ = overlap, - = setback)">Slot Overlap</span>
            <input type="range" data-role="ov-s" min="-20" max="35" step="0.5" value="${Math.max(-20, Math.min(35, ovMm))}">
            <input type="number" class="slider-num" data-role="ov-n" min="-80" max="100" step="0.5" value="${ovMm}">
            <span class="param-unit">mm</span>
          </div>
        ` : ''}

        <div class="mini-grid-2" style="margin-top:5px; padding-top:5px; border-top:1px solid rgba(255,255,255,0.04);">
          <div class="toolbar-row" style="justify-content:space-between;">
            <span class="muted" style="font-size:10.5px;">TE Thick (mm)</span>
            <input type="number" data-role="te" min="0.5" max="10" step="0.1" value="${el.te_thickness_mm ?? 1.5}" style="width:62px; padding:2px 5px; font-size:11px;">
          </div>
          <div class="toolbar-row" style="justify-content:space-between;">
            <span class="muted" style="font-size:10.5px;">Min Spar (mm)</span>
            <input type="number" data-role="spar" min="2" max="50" step="0.5" value="${el.min_spar_thickness_mm ?? 10.0}" style="width:62px; padding:2px 5px; font-size:11px;">
          </div>
        </div>
      `;

      // Bind slider + number pairs
      const bindPair = (sRole, nRole, setter) => {
        const s = card.querySelector(`[data-role="${sRole}"]`);
        const n = card.querySelector(`[data-role="${nRole}"]`);
        if (!s || !n) return;
        s.addEventListener('input', () => {
          const v = parseFloat(s.value);
          n.value = v;
          setter(v);
          this.emitChange(false);
        });
        n.addEventListener('change', () => {
          const v = parseFloat(n.value);
          if (!Number.isFinite(v)) return;
          s.value = Math.max(Number(s.min), Math.min(Number(s.max), v));
          setter(v);
          this.emitChange(true);
        });
      };

      bindPair('chord-s', 'chord-n', (mm) => { el.chord = roundTo(Math.max(0.02, mm / 1000.0), 5); });
      bindPair('aoa-s', 'aoa-n', (deg) => { el.aoa_deg = roundTo(deg, 3); });
      if (idx > 0) {
        bindPair('gap-s', 'gap-n', (mm) => { el.slot_gap = roundTo(Math.max(0.002, mm / 1000.0), 5); });
        bindPair('ov-s', 'ov-n', (mm) => { el.slot_overlap = roundTo(mm / 1000.0, 5); });
      }

      card.querySelector('[data-role="airfoil"]').addEventListener('change', (e) => {
        el.airfoil = e.target.value;
        this.emitChange(true);
      });

      card.querySelector('[data-role="name"]').addEventListener('change', (e) => {
        const oldName = el.name;
        const clean = e.target.value.trim().replace(/[^a-zA-Z0-9_]/g, '_') || oldName;
        e.target.value = clean;
        if (clean === oldName) return;
        el.name = clean;
        // Rename matching design_space keys so bounds follow the element
        const ds = cfg.design_space || {};
        for (const k of Object.keys(ds)) {
          if (k.startsWith(`${oldName}.`)) {
            ds[`${clean}${k.slice(oldName.length)}`] = ds[k];
            delete ds[k];
          }
        }
        this.emitChange(true);
      });

      card.querySelector('[data-role="te"]').addEventListener('change', (e) => {
        const v = parseFloat(e.target.value);
        if (Number.isFinite(v) && v > 0) { el.te_thickness_mm = v; this.emitChange(true); }
      });

      card.querySelector('[data-role="spar"]').addEventListener('change', (e) => {
        const v = parseFloat(e.target.value);
        if (Number.isFinite(v) && v >= 0) { el.min_spar_thickness_mm = v; this.emitChange(true); }
      });

      const delBtn = card.querySelector('[data-role="delete"]');
      if (delBtn) {
        delBtn.addEventListener('click', () => {
          if (cfg.elements.length <= 1) return;
          cfg.elements.splice(idx, 1);
          // Ensure first element has no slot_gap / slot_overlap
          delete cfg.elements[0].slot_gap;
          delete cfg.elements[0].slot_overlap;
          syncDesignSpaceWithDraft(cfg, this.state.gurneyHeightMm);
          this.renderElements();
          this.emitChange(true);
          toast(`Removed element "${el.name}"`, 'ok');
        });
      }

      container.appendChild(card);
    });
  }

  renderGurney() {
    const cfg = this.state.draftConfig;
    const h = Number(this.state.gurneyHeightMm || 0);
    const minH = Number(cfg.constraints?.gurney_min_height_mm ?? 3.0);
    document.getElementById('wb-gurney-height-slider').value = Math.min(20, Math.max(0, h));
    document.getElementById('wb-gurney-height-num').value = h;
    document.getElementById('wb-gurney-thick').value = Number(cfg.constraints?.gurney_thickness_mm ?? 1.5);
    document.getElementById('wb-gurney-min').value = minH;
    const lbl = document.getElementById('gurney-status-label');
    if (lbl) lbl.textContent = h >= minH ? `Active (${h.toFixed(1)} mm)` : 'Off (0 mm)';
  }

  // -------------------- SUB-TAB 2: SPAN & 3D STATIONS --------------------
  renderSpanAndStations() {
    const cfg = this.state.draftConfig;
    document.getElementById('wb-wing-type').value = cfg.wing_type || 'rear';
    document.getElementById('wb-anchor-mode').value = cfg.anchor_mode || 'auto_pack';
    const halfMm = roundTo(cfg.half_span * 1000, 1);
    document.getElementById('wb-half-span').value = halfMm;
    document.getElementById('wb-full-span').value = roundTo(halfMm * 2, 1);

    const rhMm = roundTo((cfg.ride_height_m ?? 0.035) * 1000, 1);
    document.getElementById('wb-ride-height-slider').value = Math.max(15, Math.min(150, rhMm));
    document.getElementById('wb-ride-height-num').value = rhMm;
    document.getElementById('wb-anchor-z').value = roundTo((cfg.anchor_z ?? 0.15) * 1000, 1);
    document.getElementById('wb-anchor-y').value = roundTo((cfg.anchor_y ?? 0.65) * 1000, 1);

    document.getElementById('wb-ride-height-group').style.display = cfg.anchor_mode === 'ride_height' ? 'block' : 'none';
    document.getElementById('wb-fixed-anchor-group').style.display = cfg.anchor_mode === 'fixed' ? 'grid' : 'none';

    this.renderStationsTable();
  }

  renderStationsTable() {
    const cfg = this.state.draftConfig;
    const wrap = document.getElementById('stations-table-wrap');
    const hint = document.getElementById('stations-mode-hint');
    const stations = cfg.stations || [];

    if (!stations.length) {
      hint.textContent = 'Uniform 2D extrusion (identical profile from centerline to endplate). Click "+ Add Station" or "3D Preset" for taper, twist, sweep, or dihedral.';
      wrap.innerHTML = '';
      return;
    }

    hint.textContent = `${stations.length} spanwise stations (click a row to slice it in 2D). Sorted from centerline (X=0) to endplate.`;
    const table = document.createElement('table');
    table.className = 'compact-table';
    table.innerHTML = `
      <thead>
        <tr>
          <th>X (mm)</th>
          <th>Chord ×</th>
          <th>Twist (°)</th>
          <th>Sweep Z (mm)</th>
          <th>Height Y (mm)</th>
          <th style="width:26px;"></th>
        </tr>
      </thead>
      <tbody></tbody>
    `;
    const tbody = table.querySelector('tbody');

    stations.forEach((st, idx) => {
      const tr = document.createElement('tr');
      if (idx === this.state.stationIndex) tr.classList.add('active-station');
      tr.innerHTML = `
        <td><input type="number" data-f="x" step="10" min="0" value="${roundTo(st.x * 1000, 1)}"></td>
        <td><input type="number" data-f="chord_scale" step="0.05" min="0.3" max="2.0" value="${roundTo(st.chord_scale ?? 1.0, 2)}"></td>
        <td><input type="number" data-f="aoa_offset_deg" step="0.5" value="${roundTo(st.aoa_offset_deg ?? 0, 1)}"></td>
        <td><input type="number" data-f="z_offset_m" step="5" value="${roundTo((st.z_offset_m ?? 0) * 1000, 1)}"></td>
        <td><input type="number" data-f="y_offset_m" step="5" value="${roundTo((st.y_offset_m ?? 0) * 1000, 1)}"></td>
        <td><button class="btn btn-danger btn-xs" data-f="del" title="Delete station">&times;</button></td>
      `;

      tr.addEventListener('click', (e) => {
        if (e.target.dataset.f === 'del') return;
        this.state.stationIndex = idx;
        tbody.querySelectorAll('tr').forEach((r, i) => r.classList.toggle('active-station', i === idx));
        this.cb.onChange(true);
      });

      tr.querySelectorAll('input').forEach(inp => {
        inp.addEventListener('change', () => {
          const v = parseFloat(inp.value);
          if (!Number.isFinite(v)) return;
          const f = inp.dataset.f;
          if (f === 'x') st.x = roundTo(Math.max(0, v / 1000.0), 4);
          else if (f === 'chord_scale') st.chord_scale = Math.max(0.2, v);
          else if (f === 'aoa_offset_deg') st.aoa_offset_deg = v;
          else if (f === 'z_offset_m') st.z_offset_m = roundTo(v / 1000.0, 4);
          else if (f === 'y_offset_m') st.y_offset_m = roundTo(v / 1000.0, 4);
          cfg.stations.sort((a, b) => a.x - b.x);
          this.renderStationsTable();
          this.emitChange(true);
        });
      });

      tr.querySelector('[data-f="del"]').addEventListener('click', () => {
        cfg.stations.splice(idx, 1);
        if (cfg.stations.length < 2) cfg.stations = [];
        this.state.stationIndex = 0;
        this.renderStationsTable();
        this.emitChange(true);
      });

      tbody.appendChild(tr);
    });

    wrap.innerHTML = '';
    wrap.appendChild(table);
  }

  // -------------------- SUB-TAB 3: ENDPLATE & FOOTPLATE --------------------
  renderEndplateAndFootplate() {
    const cfg = this.state.draftConfig;
    const ep = cfg.endplate;
    document.getElementById('wb-ep-enabled').checked = Boolean(ep.enabled);
    document.getElementById('wb-ep-fields').style.display = ep.enabled ? 'block' : 'none';
    document.getElementById('wb-ep-mode').value = ep.mode || 'auto_envelope';
    document.getElementById('wb-ep-junction').value = ep.junction_mode || 'embed';
    document.getElementById('wb-ep-thick').value = roundTo((ep.thickness_m ?? 0.006) * 1000, 2);
    document.getElementById('wb-ep-radius').value = roundTo((ep.le_radius_m ?? 0.003) * 1000, 2);
    document.getElementById('wb-ep-margin').value = roundTo((ep.margin_m ?? 0.020) * 1000, 1);
    document.getElementById('wb-ep-embed').value = roundTo((ep.embed_m ?? 0.002) * 1000, 2);

    const fp = cfg.footplate;
    document.getElementById('wb-fp-enabled').checked = Boolean(fp.enabled);
    document.getElementById('wb-fp-fields').style.display = fp.enabled ? 'block' : 'none';
    document.getElementById('wb-fp-width').value = roundTo((fp.width_m ?? 0.045) * 1000, 1);
    document.getElementById('wb-fp-thick').value = roundTo((fp.thickness_m ?? 0.005) * 1000, 2);
    document.getElementById('wb-fp-inboard').value = roundTo((fp.inboard_fraction ?? 0.7) * 100, 0);
    document.getElementById('wb-fp-zmargin').value = roundTo((fp.z_margin_m ?? 0.0) * 1000, 1);
  }

  // -------------------- SUB-TAB 4: RULES, KEEP-OUTS & CHECKLIST --------------------
  renderRulesInputs() {
    const cfg = this.state.draftConfig;
    const rb = cfg.rules_box;
    document.getElementById('wb-rb-xmin').value = roundTo(rb.min[0] * 1000, 1);
    document.getElementById('wb-rb-ymin').value = roundTo(rb.min[1] * 1000, 1);
    document.getElementById('wb-rb-zmin').value = roundTo(rb.min[2] * 1000, 1);
    document.getElementById('wb-rb-xmax').value = roundTo(rb.max[0] * 1000, 1);
    document.getElementById('wb-rb-ymax').value = roundTo(rb.max[1] * 1000, 1);
    document.getElementById('wb-rb-zmax').value = roundTo(rb.max[2] * 1000, 1);

    const c = cfg.constraints;
    document.getElementById('wb-con-gap').value = roundTo((c.min_slot_gap_m ?? 0.008) * 1000, 1);
    document.getElementById('wb-con-clr').value = roundTo((c.min_element_clearance_m ?? 0.006) * 1000, 1);
    document.getElementById('wb-con-te').value = roundTo(c.min_te_thickness_mm ?? 1.5, 2);
    document.getElementById('wb-con-aoa').value = roundTo(c.min_monotone_aoa_deg ?? 5.0, 1);
    document.getElementById('wb-con-spar').value = roundTo(c.min_spar_thickness_mm ?? 10.0, 1);
    document.getElementById('wb-con-boxm').value = roundTo((c.box_margin_m ?? 0.002) * 1000, 1);

    this.renderKeepoutBoxes();
  }

  renderKeepoutBoxes() {
    const cfg = this.state.draftConfig;
    const box = document.getElementById('keepouts-container');
    if (!box) return;
    const kbs = cfg.keepout_boxes || [];
    if (!kbs.length) {
      box.innerHTML = '<span class="muted">No keep-out zones defined. Click "+ Add Keep-Out" for tire, suspension, or chassis clearance envelopes.</span>';
      return;
    }
    box.innerHTML = '';
    kbs.forEach((kb, idx) => {
      const card = document.createElement('div');
      card.style.cssText = 'padding:7px; border:1px solid var(--border-subtle); border-radius:6px; background:var(--bg-input);';
      card.innerHTML = `
        <div class="toolbar-row" style="justify-content:space-between; margin-bottom:5px;">
          <span class="mono" style="font-size:11px; color:#fca5a5;">Keep-Out #${idx + 1} (mm)</span>
          <button class="btn btn-danger btn-xs" data-del="1">&times;</button>
        </div>
        <div class="mini-grid-3">
          <div class="form-field"><label>X Min</label><input type="number" data-side="min" data-ax="0" step="10" value="${roundTo(kb.min[0] * 1000, 1)}"></div>
          <div class="form-field"><label>Y Min</label><input type="number" data-side="min" data-ax="1" step="10" value="${roundTo(kb.min[1] * 1000, 1)}"></div>
          <div class="form-field"><label>Z Min</label><input type="number" data-side="min" data-ax="2" step="10" value="${roundTo(kb.min[2] * 1000, 1)}"></div>
          <div class="form-field"><label>X Max</label><input type="number" data-side="max" data-ax="0" step="10" value="${roundTo(kb.max[0] * 1000, 1)}"></div>
          <div class="form-field"><label>Y Max</label><input type="number" data-side="max" data-ax="1" step="10" value="${roundTo(kb.max[1] * 1000, 1)}"></div>
          <div class="form-field"><label>Z Max</label><input type="number" data-side="max" data-ax="2" step="10" value="${roundTo(kb.max[2] * 1000, 1)}"></div>
        </div>
      `;
      card.querySelectorAll('input').forEach(inp => {
        inp.addEventListener('change', () => {
          const v = parseFloat(inp.value);
          if (!Number.isFinite(v)) return;
          kb[inp.dataset.side][Number(inp.dataset.ax)] = roundTo(v / 1000.0, 4);
          this.emitChange(true);
        });
      });
      card.querySelector('[data-del="1"]').addEventListener('click', () => {
        cfg.keepout_boxes.splice(idx, 1);
        this.renderKeepoutBoxes();
        this.emitChange(true);
      });
      box.appendChild(card);
    });
  }

  renderRulesChecklist(preview) {
    const list = document.getElementById('wb-rules-checklist');
    if (!list || !preview) return;
    const violations = preview.violations || [];
    const m = preview.metrics || {};
    const c = preview.constraints || (this.state.draftConfig ? this.state.draftConfig.constraints : {});
    const items = [];

    if (violations.length) {
      violations.forEach(v => {
        items.push({ pass: false, title: v.code.replace(/_/g, ' '), detail: v.message });
      });
    } else {
      items.push({ pass: true, title: 'FSAE Rules Box & Keep-Outs', detail: 'All elements & endplate cleanly inside envelope' });
      if (m.min_slot_gap_mm != null) {
        items.push({
          pass: true,
          title: 'Slot Gap Clearance',
          detail: `Min ${m.min_slot_gap_mm.toFixed(1)} mm (limit ≥ ${((c.min_slot_gap_m ?? 0.008) * 1000).toFixed(1)} mm)`,
        });
      }
      if (m.min_element_clearance_mm != null) {
        items.push({
          pass: true,
          title: 'Non-Intersection Clearance',
          detail: `Min ${m.min_element_clearance_mm.toFixed(1)} mm (limit ≥ ${((c.min_element_clearance_m ?? 0.006) * 1000).toFixed(1)} mm)`,
        });
      }
      items.push({
        pass: true,
        title: 'Trailing Edge & Spar Thickness',
        detail: `TE ≥ ${(m.min_te_required_mm ?? 1.5).toFixed(1)} mm · Spar & AoA progression OK`,
      });
    }

    list.innerHTML = items.map(it => `
      <div class="check-item ${it.pass ? 'pass' : 'fail'}">
        <div>
          <span class="check-icon">${it.pass ? '✓' : '✗'}</span>
          <strong>${it.title}</strong>
          <div class="muted" style="margin-top:2px;">${it.detail}</div>
        </div>
      </div>
    `).join('');
  }

  // -------------------- SUB-TAB 5: EXPORT FIELDS --------------------
  renderExportFields() {
    const cfg = this.state.draftConfig;
    const sn = document.getElementById('wb-study-name');
    const sf = document.getElementById('wb-save-filename');
    if (sn) sn.value = cfg.study_name || 'custom_wing';
    if (sf && this.state.currentStudy) sf.value = this.state.currentStudy.file;
  }

  // -------------------- STATIC EVENT BINDINGS --------------------
  _bindStaticControls() {
    // Sub-tab switcher
    document.querySelectorAll('.builder-subtab').forEach(btn => {
      btn.addEventListener('click', () => {
        const target = btn.dataset.bpane;
        document.querySelectorAll('.builder-subtab').forEach(b => b.classList.toggle('active', b === btn));
        document.querySelectorAll('.builder-pane').forEach(p => p.classList.toggle('active', p.id === target));
      });
    });

    // + Add Flap
    document.getElementById('btn-add-element').addEventListener('click', () => {
      const cfg = this.state.draftConfig;
      if (!cfg) return;
      if (cfg.elements.length >= 5) {
        toast('Maximum 5 wing elements supported in visual builder', 'err');
        return;
      }
      const prev = cfg.elements[cfg.elements.length - 1];
      let nextIdx = cfg.elements.length;
      const existing = new Set(cfg.elements.map(e => e.name));
      let newName = `flap${nextIdx}`;
      while (existing.has(newName)) { nextIdx += 1; newName = `flap${nextIdx}`; }

      const nextChord = roundTo(Math.max(0.08, prev.chord * 0.75), 3);
      const nextAoa = roundTo(Math.min(72, prev.aoa_deg + 16.0), 1);
      cfg.elements.push({
        name: newName,
        airfoil: (this.state.airfoils || []).includes('e423') ? 'e423' : prev.airfoil,
        chord: nextChord,
        aoa_deg: nextAoa,
        slot_gap: 0.012,
        slot_overlap: 0.008,
        te_thickness_mm: 1.5,
        min_spar_thickness_mm: 8.0,
      });
      syncDesignSpaceWithDraft(cfg, this.state.gurneyHeightMm);
      this.renderElements();
      this.emitChange(true);
      toast(`Added ${newName} (${(nextChord * 1000).toFixed(0)} mm chord, ${nextAoa}° AoA)`, 'ok');
    });

    // Upload custom .dat airfoil
    document.getElementById('upload-airfoil-input').addEventListener('change', async (e) => {
      const file = e.target.files && e.target.files[0];
      if (!file) return;
      const reader = new FileReader();
      reader.onload = async () => {
        try {
          const res = await api('/api/airfoils/upload', {
            method: 'POST',
            body: JSON.stringify({ name: file.name, content: String(reader.result || '') }),
          });
          this.state.airfoils = res.airfoils || this.state.airfoils;
          this.renderElements();
          toast(`Uploaded airfoil "${res.name}" (max thickness ${res.max_thickness_pct}%)`, 'ok');
        } catch (err) {
          toast(`Airfoil upload failed: ${err.message}`, 'err');
        }
      };
      reader.readAsText(file);
      e.target.value = '';
    });

    // Gurney controls
    const gSlider = document.getElementById('wb-gurney-height-slider');
    const gNum = document.getElementById('wb-gurney-height-num');
    gSlider.addEventListener('input', () => {
      const v = parseFloat(gSlider.value);
      gNum.value = v;
      this.state.gurneyHeightMm = v;
      this.renderGurney();
      this.emitChange(false);
    });
    gNum.addEventListener('change', () => {
      const v = parseFloat(gNum.value);
      if (!Number.isFinite(v)) return;
      this.state.gurneyHeightMm = Math.max(0, v);
      this.renderGurney();
      this.emitChange(true);
    });
    document.getElementById('wb-gurney-thick').addEventListener('change', (e) => {
      const v = parseFloat(e.target.value);
      if (Number.isFinite(v) && v > 0) { this.state.draftConfig.constraints.gurney_thickness_mm = v; this.emitChange(true); }
    });
    document.getElementById('wb-gurney-min').addEventListener('change', (e) => {
      const v = parseFloat(e.target.value);
      if (Number.isFinite(v) && v >= 0) { this.state.draftConfig.constraints.gurney_min_height_mm = v; this.renderGurney(); this.emitChange(true); }
    });

    // Span & Placement controls
    document.getElementById('wb-wing-type').addEventListener('change', (e) => {
      const cfg = this.state.draftConfig;
      cfg.wing_type = e.target.value;
      if (cfg.cfd) cfg.cfd.ground_mode = cfg.wing_type === 'front' ? 'moving' : 'slip';
      this.renderCfdAndOptSettings();
      this.emitChange(true);
    });

    document.getElementById('wb-anchor-mode').addEventListener('change', (e) => {
      this.state.draftConfig.anchor_mode = e.target.value;
      this.renderSpanAndStations();
      this.emitChange(true);
    });

    const updateHalfSpan = (halfMm) => {
      if (!Number.isFinite(halfMm) || halfMm <= 20) return;
      const cfg = this.state.draftConfig;
      cfg.half_span = roundTo(halfMm / 1000.0, 4);
      document.getElementById('wb-half-span').value = roundTo(halfMm, 1);
      document.getElementById('wb-full-span').value = roundTo(halfMm * 2, 1);
      if (cfg.stations && cfg.stations.length >= 2) {
        cfg.stations[cfg.stations.length - 1].x = cfg.half_span;
        this.renderStationsTable();
      }
      this.emitChange(true);
    };
    document.getElementById('wb-half-span').addEventListener('change', (e) => updateHalfSpan(parseFloat(e.target.value)));
    document.getElementById('wb-full-span').addEventListener('change', (e) => updateHalfSpan(parseFloat(e.target.value) / 2.0));

    const rhS = document.getElementById('wb-ride-height-slider');
    const rhN = document.getElementById('wb-ride-height-num');
    rhS.addEventListener('input', () => {
      const mm = parseFloat(rhS.value);
      rhN.value = mm;
      this.state.draftConfig.ride_height_m = roundTo(mm / 1000.0, 4);
      this.emitChange(false);
    });
    rhN.addEventListener('change', () => {
      const mm = parseFloat(rhN.value);
      if (!Number.isFinite(mm)) return;
      rhS.value = Math.max(15, Math.min(150, mm));
      this.state.draftConfig.ride_height_m = roundTo(mm / 1000.0, 4);
      this.emitChange(true);
    });

    document.getElementById('wb-anchor-z').addEventListener('change', (e) => {
      const mm = parseFloat(e.target.value);
      if (Number.isFinite(mm)) { this.state.draftConfig.anchor_z = roundTo(mm / 1000.0, 4); this.emitChange(true); }
    });
    document.getElementById('wb-anchor-y').addEventListener('change', (e) => {
      const mm = parseFloat(e.target.value);
      if (Number.isFinite(mm)) { this.state.draftConfig.anchor_y = roundTo(mm / 1000.0, 4); this.emitChange(true); }
    });

    // Stations buttons
    document.getElementById('btn-stations-uniform').addEventListener('click', () => {
      this.state.draftConfig.stations = [];
      this.state.stationIndex = 0;
      this.renderStationsTable();
      this.emitChange(true);
      toast('Switched to uniform 2D spanwise extrusion', 'ok');
    });

    document.getElementById('btn-stations-preset-fw').addEventListener('click', () => {
      const hs = this.state.draftConfig.half_span;
      this.state.draftConfig.stations = [
        { x: 0.0, chord_scale: 1.0, aoa_offset_deg: 0.0, z_offset_m: 0.0, y_offset_m: 0.0 },
        { x: roundTo(hs * 0.5, 4), chord_scale: 1.05, aoa_offset_deg: 2.0, z_offset_m: -0.02, y_offset_m: 0.0 },
        { x: roundTo(hs, 4), chord_scale: 0.90, aoa_offset_deg: -2.0, z_offset_m: -0.05, y_offset_m: 0.01 },
      ];
      this.state.stationIndex = 0;
      this.renderStationsTable();
      this.emitChange(true);
      toast('Applied 3-station tapered & washed-out 3D preset', 'ok');
    });

    document.getElementById('btn-add-station').addEventListener('click', () => {
      const cfg = this.state.draftConfig;
      const hs = cfg.half_span;
      if (!cfg.stations || cfg.stations.length === 0) {
        cfg.stations = [
          { x: 0.0, chord_scale: 1.0, aoa_offset_deg: 0.0, z_offset_m: 0.0, y_offset_m: 0.0 },
          { x: roundTo(hs, 4), chord_scale: 0.95, aoa_offset_deg: -1.5, z_offset_m: -0.02, y_offset_m: 0.0 },
        ];
      } else {
        const last = cfg.stations[cfg.stations.length - 1];
        const prev = cfg.stations[cfg.stations.length - 2] || { x: 0 };
        const midX = roundTo(0.5 * (prev.x + last.x), 4);
        cfg.stations.push({ x: midX, chord_scale: 1.0, aoa_offset_deg: 0.0, z_offset_m: 0.0, y_offset_m: 0.0 });
        cfg.stations.sort((a, b) => a.x - b.x);
      }
      this.renderStationsTable();
      this.emitChange(true);
    });

    // Endplate & Footplate
    document.getElementById('wb-ep-enabled').addEventListener('change', (e) => {
      this.state.draftConfig.endplate.enabled = e.target.checked;
      this.renderEndplateAndFootplate();
      this.emitChange(true);
    });
    document.getElementById('wb-ep-mode').addEventListener('change', (e) => {
      this.state.draftConfig.endplate.mode = e.target.value;
      this.emitChange(true);
    });
    document.getElementById('wb-ep-junction').addEventListener('change', (e) => {
      this.state.draftConfig.endplate.junction_mode = e.target.value;
      this.emitChange(true);
    });
    const bindMm = (id, fn) => {
      document.getElementById(id).addEventListener('change', (e) => {
        const v = parseFloat(e.target.value);
        if (Number.isFinite(v)) { fn(v); this.emitChange(true); }
      });
    };
    bindMm('wb-ep-thick', mm => { this.state.draftConfig.endplate.thickness_m = roundTo(mm / 1000, 4); });
    bindMm('wb-ep-radius', mm => { this.state.draftConfig.endplate.le_radius_m = roundTo(mm / 1000, 4); });
    bindMm('wb-ep-margin', mm => { this.state.draftConfig.endplate.margin_m = roundTo(mm / 1000, 4); });
    bindMm('wb-ep-embed', mm => { this.state.draftConfig.endplate.embed_m = roundTo(mm / 1000, 4); });

    document.getElementById('wb-fp-enabled').addEventListener('change', (e) => {
      this.state.draftConfig.footplate.enabled = e.target.checked;
      this.renderEndplateAndFootplate();
      this.emitChange(true);
    });
    bindMm('wb-fp-width', mm => { this.state.draftConfig.footplate.width_m = roundTo(mm / 1000, 4); });
    bindMm('wb-fp-thick', mm => { this.state.draftConfig.footplate.thickness_m = roundTo(mm / 1000, 4); });
    bindMm('wb-fp-inboard', pct => { this.state.draftConfig.footplate.inboard_fraction = Math.max(0, Math.min(1, pct / 100)); });
    bindMm('wb-fp-zmargin', mm => { this.state.draftConfig.footplate.z_margin_m = roundTo(mm / 1000, 4); });

    // Rules box
    const rbBind = (id, side, ax) => {
      bindMm(id, mm => { this.state.draftConfig.rules_box[side][ax] = roundTo(mm / 1000, 4); });
    };
    rbBind('wb-rb-xmin', 'min', 0);
    rbBind('wb-rb-ymin', 'min', 1);
    rbBind('wb-rb-zmin', 'min', 2);
    rbBind('wb-rb-xmax', 'max', 0);
    rbBind('wb-rb-ymax', 'max', 1);
    rbBind('wb-rb-zmax', 'max', 2);

    // Add Keep-Out Box
    document.getElementById('btn-add-keepout').addEventListener('click', () => {
      const rb = this.state.draftConfig.rules_box;
      this.state.draftConfig.keepout_boxes.push({
        min: [roundTo(rb.max[0] * 0.65, 3), roundTo(rb.min[1], 3), roundTo(rb.min[2] - 0.12, 3)],
        max: [roundTo(rb.max[0], 3), roundTo(rb.min[1] + 0.35, 3), roundTo(rb.min[2] - 0.01, 3)],
      });
      this.renderKeepoutBoxes();
      this.emitChange(true);
    });

    // Constraints
    bindMm('wb-con-gap', mm => { this.state.draftConfig.constraints.min_slot_gap_m = roundTo(mm / 1000, 4); });
    bindMm('wb-con-clr', mm => { this.state.draftConfig.constraints.min_element_clearance_m = roundTo(mm / 1000, 4); });
    bindMm('wb-con-te', mm => { this.state.draftConfig.constraints.min_te_thickness_mm = mm; });
    bindMm('wb-con-aoa', deg => { this.state.draftConfig.constraints.min_monotone_aoa_deg = deg; });
    bindMm('wb-con-spar', mm => { this.state.draftConfig.constraints.min_spar_thickness_mm = mm; });
    bindMm('wb-con-boxm', mm => { this.state.draftConfig.constraints.box_margin_m = roundTo(mm / 1000, 4); });

    // Study name & Save buttons
    document.getElementById('wb-study-name').addEventListener('change', (e) => {
      this.state.draftConfig.study_name = e.target.value.trim() || 'custom_wing';
      this.markDirty(true);
    });
    document.getElementById('btn-quick-save-study').addEventListener('click', () => {
      this.cb.onSave(this.state.currentStudy ? this.state.currentStudy.file : 'custom_wing.json');
    });
    document.getElementById('btn-save-study-as').addEventListener('click', () => {
      const fn = document.getElementById('wb-save-filename').value.trim() || 'custom_wing.json';
      this.cb.onSave(fn);
    });

    // Tab 2: CFD, Wind Tunnel & Optimization Quality Settings bindings
    const bindNum = (id, fn, triggerPreview = false) => {
      const el = document.getElementById(id);
      if (!el) return;
      el.addEventListener('change', (e) => {
        const v = parseFloat(e.target.value);
        if (!Number.isFinite(v)) return;
        fn(v);
        if (triggerPreview) this.emitChange(true);
        else this.markDirty(true);
      });
    };
    bindNum('cfd-velocity', v => { this.state.draftConfig.cfd.velocity = Math.max(1, v); });
    bindNum('cfd-nprocs', v => { this.state.draftConfig.cfd.n_procs = Math.max(1, Math.round(v)); });
    document.getElementById('cfd-base-cell')?.addEventListener('change', (e) => {
      const raw = e.target.value.trim();
      if (!raw) {
        this.state.draftConfig.cfd.base_cell_size = 'auto';
      } else {
        const v = parseFloat(raw);
        if (Number.isFinite(v) && v > 0) this.state.draftConfig.cfd.base_cell_size = Math.max(0.005, v);
      }
      this.markDirty(true);
    });
    bindNum('cfd-max-level', v => { this.state.draftConfig.cfd.mesh_params.max_surface_level = Math.max(1, Math.round(v)); });
    bindNum('cfd-verify-topk', v => { this.state.draftConfig.cfd.verify_top_k = Math.max(1, Math.round(v)); });

    const gmEl = document.getElementById('cfd-ground-mode');
    if (gmEl) {
      gmEl.addEventListener('change', (e) => {
        this.state.draftConfig.cfd.ground_mode = e.target.value;
        this.emitChange(true);
      });
    }

    document.getElementById('cfd-domain-auto')?.addEventListener('change', (e) => {
      if (e.target.checked) {
        this.state.draftConfig.cfd.domain_box = 'auto';
      } else {
        const cur = (this.state.lastPreview && this.state.lastPreview.domain_box)
          || { min: [0.0, -0.5, -4.5], max: [2.0, 2.5, 2.0] };
        this.state.draftConfig.cfd.domain_box = cloneJson(cur);
      }
      this.renderCfdAndOptSettings();
      this.emitChange(true);
    });

    const ensureExplicitDom = () => {
      if (!this.state.draftConfig.cfd.domain_box || typeof this.state.draftConfig.cfd.domain_box !== 'object') {
        this.state.draftConfig.cfd.domain_box = { min: [0.0, -0.5, -4.5], max: [2.0, 2.5, 2.0] };
      }
      return this.state.draftConfig.cfd.domain_box;
    };
    bindNum('cfd-dom-xmin', v => { ensureExplicitDom().min[0] = v; }, true);
    bindNum('cfd-dom-ymin', v => { ensureExplicitDom().min[1] = v; }, true);
    bindNum('cfd-dom-zmin', v => { ensureExplicitDom().min[2] = v; }, true);
    bindNum('cfd-dom-xmax', v => { ensureExplicitDom().max[0] = v; }, true);
    bindNum('cfd-dom-ymax', v => { ensureExplicitDom().max[1] = v; }, true);
    bindNum('cfd-dom-zmax', v => { ensureExplicitDom().max[2] = v; }, true);

    const bindCofr = (id, ax) => {
      document.getElementById(id)?.addEventListener('change', () => {
        const xs = ['cfd-cofr-x', 'cfd-cofr-y', 'cfd-cofr-z'].map(i => document.getElementById(i).value.trim());
        if (xs.every(s => s === '')) {
          this.state.draftConfig.cfd.force_refs.CofR = 'auto';
        } else {
          const cur = Array.isArray(this.state.draftConfig.cfd.force_refs.CofR)
            ? [...this.state.draftConfig.cfd.force_refs.CofR]
            : [0.0, 0.5, 0.0];
          const v = parseFloat(xs[ax]);
          if (Number.isFinite(v)) cur[ax] = v;
          this.state.draftConfig.cfd.force_refs.CofR = cur;
        }
        this.markDirty(true);
      });
    };
    bindCofr('cfd-cofr-x', 0);
    bindCofr('cfd-cofr-y', 1);
    bindCofr('cfd-cofr-z', 2);

    bindNum('opt-min-df', v => { this.state.draftConfig.optimization.min_downforce_N = v > 0 ? v : null; });
    bindNum('opt-max-drift', v => { this.state.draftConfig.optimization.max_accept_drift_pct = Math.max(0.1, v); });
    bindNum('opt-max-std', v => { this.state.draftConfig.optimization.max_accept_std_pct = Math.max(0.1, v); });
  }
}
