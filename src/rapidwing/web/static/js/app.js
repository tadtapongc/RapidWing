/**
 * Main controller for RapidWing Studio (tabs, study state, cluster connection, live SLURM queue).
 */

const state = {
  studies: [],
  airfoils: [],
  currentStudy: null,
  draftConfig: null,
  gurneyHeightMm: 0.0,
  draftDirty: false,
  params: {},
  airfoilOverrides: {},
  attitude: 'nominal',
  stationIndex: 0,
  view3D: false,
  lastPreview: null,
  sshConnected: false,
  runs: [],
  selectedTrial: null,
  compareList: [],
  panZoom2d: null,
  viewer3d: null,
  pareto: null,
  wingBuilder: null,
  cfdSetup: null,
  liveSyncTimer: null,
  // Bumped on every study switch. Async results carry the value they started with and are
  // dropped if it changed, so a slow reply for the old study never draws over the new one.
  studyGen: 0,
  // Same idea for the Pareto & Sweeps run menu: bumped when a different run is chosen.
  runGen: 0,
  shownRunKey: null,
};

function toast(msg, kind = 'info') {
  const box = document.getElementById('toast-container');
  const el = document.createElement('div');
  el.className = `toast ${kind}`;
  el.textContent = msg;
  box.appendChild(el);
  setTimeout(() => el.remove(), 4200);
}

async function api(url, opts = {}) {
  const res = await fetch(url, {
    headers: { 'Content-Type': 'application/json', ...(opts.headers || {}) },
    ...opts,
  });
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`;
    try {
      const j = await res.json();
      detail = j.detail || detail;
    } catch (_) {}
    throw new Error(detail);
  }
  return res.json();
}

function debounce(fn, ms) {
  let timer = null;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), ms);
  };
}

// ==================== TAB NAVIGATION ====================
function switchTab(tabId) {
  document.querySelectorAll('.nav-tab').forEach(b => b.classList.toggle('active', b.dataset.tab === tabId));
  document.querySelectorAll('.tab-pane').forEach(p => p.classList.toggle('active', p.id === tabId));
  if (tabId === 'tab-designer') {
    if (!document.querySelector('#tab-designer .builder-subtab.active')) {
      document.querySelector('#tab-designer .builder-subtab')?.classList.add('active');
      document.getElementById('bpane-elements')?.classList.add('active');
    }
  } else if (tabId === 'tab-cfd') {
    if (state.cfdSetup) state.cfdSetup.onTabActivated();
  } else if (tabId === 'tab-pareto') {
    refreshRunsList();
    refreshSlurmQueue();
  } else if (tabId === 'tab-cluster') {
    onClusterTabActivated();
  } else if (tabId === 'tab-compare') {
    refreshArchiveDashboard();
    if (typeof archiveState !== 'undefined' && archiveState.activePane === 'arch-pane-compare') {
      refreshCompareView();
    }
  } else if (tabId === 'tab-launcher') {
    if (state.cfdSetup) state.cfdSetup.updateLauncherSummaryPill();
    refreshStudioJobs();
  }
}

// ==================== DESIGNER (TAB 1) ====================

/** Clear everything on screen that belongs to the study being left. */
function clearStudyView() {
  state.lastPreview = null;
  const svg = document.getElementById('svg-2d-canvas');
  if (svg) svg.innerHTML = '';
  if (state.viewer3d) state.viewer3d.clearModel();
  const chipsBar = document.getElementById('part-chips-bar');
  if (chipsBar) chipsBar.style.display = 'none';
  const chips = document.getElementById('part-chip-list');
  if (chips) chips.innerHTML = '';
  document.getElementById('designer-timing-badge').textContent = '-- ms';
  document.getElementById('designer-hash-badge').textContent = '#--------';
  const badge = document.getElementById('rules-status-badge');
  badge.className = 'badge';
  badge.textContent = 'Loading…';
  document.getElementById('rules-metrics-text').textContent = '';
  document.getElementById('rules-violations-box').innerHTML = '';
  document.getElementById('designer-station-select').style.display = 'none';
  const feas = document.getElementById('feasibility-result-bar');
  if (feas) { feas.style.display = 'none'; feas.innerHTML = ''; }
  const samplerStatus = document.getElementById('opt-sampler-status');
  if (samplerStatus) samplerStatus.textContent = '';
  if (state.cfdSetup) state.cfdSetup.clearForStudySwitch();
}

function setStudyLoading(on, label = '') {
  let overlay = document.getElementById('study-loading-overlay');
  if (!overlay) {
    overlay = document.createElement('div');
    overlay.id = 'study-loading-overlay';
    overlay.setAttribute('role', 'status');
    overlay.innerHTML = '<div class="study-loading-card"><div class="study-loading-spinner"></div><span></span></div>';
    document.body.appendChild(overlay);
  }
  overlay.querySelector('span').textContent = label ? `Loading ${label}…` : 'Loading study…';
  overlay.classList.toggle('visible', on);
  document.getElementById('study-preset-select').disabled = on;
}

/**
 * Switch to another study: wipe the old one, re-read the chosen study from disk, and keep the
 * page covered until its preview (and 3D view / CFD plan, if open) has loaded.
 * Returns true if the switch completed and is still the current one.
 */
async function switchStudy(studyFile) {
  const sel = document.getElementById('study-preset-select');
  const prev = state.currentStudy;
  if (prev && prev.file !== studyFile && state.draftDirty) {
    if (!await showConfirmDialog('Discard unsaved changes?',
      `"${prev.study_name}" has edits that are not saved. Switching to another study loses them.`, 'Discard and switch')) {
      sel.value = prev.file;
      return false;
    }
  }
  const gen = ++state.studyGen;
  const label = (state.studies.find(s => s.file === studyFile) || {}).study_name || studyFile;
  clearStudyView();
  setStudyLoading(true, label);
  try {
    const init = await api('/api/studies');  // fresh from disk, not the list cached at page load
    if (gen !== state.studyGen) return false;
    state.studies = init.studies || [];
    state.airfoils = init.airfoils || [];
    renderStudyOptions();
    if (!state.studies.some(s => s.file === studyFile)) throw new Error(`studies/${studyFile} no longer exists`);
    sel.value = studyFile;
    await loadStudyPreset(studyFile);
    return gen === state.studyGen;
  } catch (err) {
    if (gen === state.studyGen) toast(`Could not load study: ${err.message}`, 'err');
    return false;
  } finally {
    if (gen === state.studyGen) setStudyLoading(false);
  }
}

function loadStudyPreset(studyFile) {
  const found = state.studies.find(s => s.file === studyFile) || state.studies[0];
  if (!found) return;
  state.currentStudy = found;
  const norm = normalizeDraftConfig(found.config);
  state.draftConfig = norm.cfg;
  state.gurneyHeightMm = norm.gurneyHeightMm;
  state.airfoilOverrides = {};
  state.attitude = 'nominal';
  state.stationIndex = 0;
  state.params = buildLiveParamsFromDraft(state.draftConfig, state.gurneyHeightMm);

  document.getElementById('export-case-name').value = `${found.study_name}_studio`;
  document.getElementById('opt-out-name').value = `${found.study_name}_opt`;
  document.getElementById('sweep-out-name').value = `sweep_${found.study_name}`;

  if (state.wingBuilder) {
    state.wingBuilder.markDirty(false);
    state.wingBuilder.renderAll();
  }
  const pending = [];
  if (state.cfdSetup) {
    state.cfdSetup.renderFromDraft();
    if (state.cfdSetup.isTabActive()) pending.push(state.cfdSetup.refreshPlan(true));
  }
  renderBoundsTable();
  renderSweepParamSelect();
  syncDraftToJsonDrawer(true);
  syncAttitudeButtons();
  pending.push(requestPreview());
  return Promise.all(pending);
}

async function saveDraftStudy(filename) {
  if (!state.draftConfig) return null;
  const cleanName = (filename || (state.currentStudy ? state.currentStudy.file : 'custom_wing.json')).trim();
  syncDesignSpaceWithDraft(state.draftConfig, state.gurneyHeightMm);
  try {
    const res = await api('/api/studies/save', {
      method: 'POST',
      body: JSON.stringify({
        filename: cleanName,
        raw_json: JSON.stringify(state.draftConfig, null, 2),
        overwrite: true,
      }),
    });
    await reloadStudiesList(res.file);
    toast(`Saved wing study: studies/${res.file}`, 'ok');
    return res;
  } catch (err) {
    toast(`Save failed: ${err.message}`, 'err');
    return null;
  }
}

function syncAttitudeButtons() {
  document.querySelectorAll('#attitude-group .seg-btn').forEach(b => {
    b.classList.toggle('active', b.dataset.attitude === state.attitude);
  });
}

async function requestPreview() {
  if (!state.currentStudy || !state.draftConfig) return;
  const gen = state.studyGen;
  try {
    state.params = buildLiveParamsFromDraft(state.draftConfig, state.gurneyHeightMm);
    const data = await api('/api/design/preview', {
      method: 'POST',
      body: JSON.stringify({
        study_file: state.currentStudy.file,
        study_config: state.draftConfig,
        params: state.params,
        attitude: state.attitude,
        station_index: state.stationIndex,
        airfoil_overrides: state.airfoilOverrides,
      }),
    });
    if (gen !== state.studyGen) return;  // the study changed while this was in flight
    state.lastPreview = data;
    renderWing2DSVG(document.getElementById('svg-2d-canvas'), data);
    if (state.wingBuilder) state.wingBuilder.renderRulesChecklist(data);

    // Update station dropdown for multi-station wings
    const stSel = document.getElementById('designer-station-select');
    if (data.station_count > 2 || (state.draftConfig.stations && state.draftConfig.stations.length >= 2)) {
      stSel.style.display = 'inline-block';
      stSel.innerHTML = (data.station_xs || []).map((x, i) => `<option value="${i}" ${i === data.station_index ? 'selected' : ''}>Station ${i} (x=${(x * 1000).toFixed(0)}mm)</option>`).join('');
    } else {
      stSel.style.display = 'none';
    }

    document.getElementById('designer-timing-badge').textContent = `${data.elapsed_ms} ms`;
    document.getElementById('designer-hash-badge').textContent = `#${(data.design_hash || '').slice(0, 8)}`;

    const badge = document.getElementById('rules-status-badge');
    badge.className = `badge ${data.valid ? 'badge-valid' : 'badge-invalid'}`;
    badge.textContent = data.valid ? 'Valid' : `Invalid (${(data.violations || []).length})`;

    const m = data.metrics || {};
    document.getElementById('rules-metrics-text').textContent =
      `Smallest gap ${m.min_slot_gap_mm != null ? m.min_slot_gap_mm.toFixed(1) : '--'} mm · clearance ${m.min_element_clearance_mm != null ? m.min_element_clearance_mm.toFixed(1) : '--'} mm`;

    const vBox = document.getElementById('rules-violations-box');
    vBox.innerHTML = (data.violations || []).slice(0, 3).map(v => `<span class="badge badge-invalid" title="${esc(v.message)}">${esc(v.code)}</span>`).join('');

    if (state.view3D) await refresh3DView();
  } catch (err) {
    if (gen === state.studyGen) toast(`Preview failed: ${err.message}`, 'err');
  }
}

const debouncedPreview = debounce(requestPreview, 55);

async function refresh3DView() {
  if (!state.currentStudy || !state.draftConfig) return;
  const gen = state.studyGen;
  try {
    state.params = buildLiveParamsFromDraft(state.draftConfig, state.gurneyHeightMm);
    const bundle = await api('/api/design/stl-bundle', {
      method: 'POST',
      body: JSON.stringify({
        study_file: state.currentStudy.file,
        study_config: state.draftConfig,
        params: state.params,
        attitude: state.attitude,
        airfoil_overrides: state.airfoilOverrides,
      }),
    });
    if (gen !== state.studyGen) return;
    state.viewer3d.loadSTLBundle(bundle);
    renderPartChips(bundle);
  } catch (err) {
    if (gen === state.studyGen) toast(`3D STL failed: ${err.message}`, 'err');
  }
}

function renderPartChips(bundle) {
  const bar = document.getElementById('part-chips-bar');
  const list = document.getElementById('part-chip-list');
  if (!bar || !list) return;
  const parts = bundle.parts || {};
  bar.style.display = Object.keys(parts).length ? 'block' : 'none';
  list.innerHTML = '';
  for (const [name, p] of Object.entries(parts)) {
    const hex = partColor(name);
    const chip = document.createElement('div');
    chip.className = 'stl-chip';
    chip.title = `Click to highlight ${name} (${p.triangles} tris, ${p.volume_cm3} cm³, open=${p.open_edges})`;
    chip.innerHTML = `
      <span class="stl-chip-dot" style="background:${hex};"></span>
      <span>${esc(name)}</span>
      <button class="stl-chip-eye" title="Show or hide" aria-label="Show or hide ${esc(name)}">
        <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><circle cx="12" cy="12" r="3"/></svg>
      </button>
    `;
    chip.addEventListener('click', (e) => {
      if (e.target.classList.contains('stl-chip-eye')) {
        const vis = state.viewer3d.togglePartVisibility(name);
        chip.classList.toggle('hidden-part', !vis);
      } else {
        state.viewer3d.highlightPart(name);
      }
    });
    list.appendChild(chip);
  }
}

async function downloadDesignZip(studyFile, params, attitude = 'nominal', airfoilOverrides = {}, studyConfig = null) {
  try {
    const payload = { study_file: studyFile, params, attitude, airfoil_overrides: airfoilOverrides };
    if (studyConfig) payload.study_config = studyConfig;
    const res = await fetch('/api/design/download-zip', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `rapidwing_${Date.now()}.zip`;
    a.click();
    URL.revokeObjectURL(url);
    toast('Downloaded CAD bundle (.zip)', 'ok');
  } catch (err) {
    toast(`Download failed: ${err.message}`, 'err');
  }
}

// ==================== STUDY & LAUNCHER (TAB 2) ====================
function renderBoundsTable() {
  const cfg = state.draftConfig || (state.currentStudy ? state.currentStudy.config : null);
  if (!cfg) return;
  const tbody = document.getElementById('bounds-table-body');
  const ds = cfg.design_space || {};
  tbody.innerHTML = '';

  for (const [k, [lo, hi]] of Object.entries(ds)) {
    const tr = document.createElement('tr');
    tr.innerHTML = `
      <td>${esc(k)}</td>
      <td><input type="number" step="any" data-bound-key="${k}" data-bound-side="lo" value="${lo}" style="width:92px;"></td>
      <td><input type="number" step="any" data-bound-key="${k}" data-bound-side="hi" value="${hi}" style="width:92px;"></td>
      <td><button class="btn btn-danger btn-xs" data-bound-del="${k}" title="Remove variable from optimization">&times;</button></td>
    `;
    tr.querySelectorAll('input').forEach(inp => {
      inp.addEventListener('change', () => {
        const v = parseFloat(inp.value);
        if (!Number.isFinite(v)) return;
        ds[k][inp.dataset.boundSide === 'lo' ? 0 : 1] = v;
        if (state.wingBuilder) state.wingBuilder.markDirty(true);
        syncDraftToJsonDrawer();
      });
    });
    tr.querySelector('[data-bound-del]').addEventListener('click', () => {
      delete ds[k];
      if (state.wingBuilder) state.wingBuilder.markDirty(true);
      renderBoundsTable();
      renderSweepParamSelect();
      syncDraftToJsonDrawer();
    });
    tbody.appendChild(tr);
  }

  // Populate "+ Add Variable" dropdown with unused wing parameters
  const addSel = document.getElementById('bounds-add-var-select');
  if (addSel) {
    const candidates = listAvailableOptimizationVars(cfg).filter(v => !(v.key in ds));
    addSel.innerHTML = candidates.length
      ? candidates.map(v => `<option value="${v.key}">${v.label} (${v.key})</option>`).join('')
      : '<option value="">All wing variables added</option>';
  }
}

function readDesignSpaceFromBoundsTable() {
  const ds = {};
  document.querySelectorAll('#bounds-table-body input').forEach(inp => {
    const k = inp.dataset.boundKey;
    if (!ds[k]) ds[k] = [0, 0];
    ds[k][inp.dataset.boundSide === 'lo' ? 0 : 1] = parseFloat(inp.value);
  });
  return ds;
}

function renderSweepParamSelect() {
  const cfg = state.draftConfig || (state.currentStudy ? state.currentStudy.config : null);
  if (!cfg) return;
  const sel = document.getElementById('sweep-param-select');
  const keys = Object.keys(cfg.design_space || {});
  sel.innerHTML = keys.map(k => `<option value="${k}" ${k === 'flap2.aoa_deg' ? 'selected' : ''}>${k}</option>`).join('');
}

async function runFeasibilityCheck() {
  const btn = document.getElementById('btn-check-feasibility');
  btn.disabled = true;
  const gen = state.studyGen;
  try {
    const res = await api('/api/runs/feasibility-check', {
      method: 'POST',
      body: JSON.stringify({
        study_file: state.currentStudy.file,
        design_space: readDesignSpaceFromBoundsTable(),
        n_samples: 128,
      }),
    });
    if (gen !== state.studyGen) return;  // result is for the study we left
    const bar = document.getElementById('feasibility-result-bar');
    bar.style.display = 'block';
    const cls = res.valid_pct >= 70 ? 'badge-valid' : (res.valid_pct >= 40 ? 'badge-warn' : 'badge-invalid');
    const breakdown = Object.entries(res.violation_breakdown || {}).map(([k, v]) => `${k}: ${v}`).join(' · ');
    bar.innerHTML = `
      <div class="toolbar-row" style="justify-content:space-between;">
        <span class="badge ${cls}">${res.valid_pct}% valid (${res.valid_count} of ${res.n_samples} samples)</span>
        <span class="muted">${esc(breakdown) || 'No violations in the sampled range'}</span>
      </div>
    `;
  } catch (err) {
    toast(`Check failed: ${err.message}`, 'err');
  } finally {
    btn.disabled = false;
  }
}

async function refreshStudioJobs() {
  try {
    const data = await api('/api/runs/jobs');
    const box = document.getElementById('studio-jobs-list');
    const jobs = data.jobs || [];
    if (!jobs.length) {
      box.innerHTML = '<span class="muted">No jobs launched this session.</span>';
      return;
    }
    box.innerHTML = jobs.slice().reverse().map(j => `
      <div class="check-item">
        <div class="cell-stack">
          <strong>${esc(j.job_id)}</strong>
          <span class="muted">${esc(j.message || j.out_dir)}</span>
        </div>
        <div class="toolbar-row" style="flex-wrap:nowrap;">
          ${j.remote_log ? `<button class="btn btn-xs" data-log="${esc(j.remote_log)}">View log</button>` : ''}
          <span class="badge ${j.status === 'completed' ? 'badge-valid' : (j.status === 'failed' ? 'badge-invalid' : 'badge-run')}">${esc(stateLabel(j.status))}</span>
        </div>
      </div>
    `).join('');
    box.querySelectorAll('[data-log]').forEach(b => b.addEventListener('click', () => openRemoteLog(b.dataset.log)));
  } catch (_) {}
}

// ==================== PARETO & SWEEPS (TAB 3) ====================
async function refreshRunsList() {
  try {
    const data = await api('/api/runs/list');
    state.runs = data.runs || [];
    const sel = document.getElementById('run-selector');
    const prev = sel.value;
    if (!state.runs.length) {
      sel.innerHTML = '<option value="">No local or remote runs found</option>';
      return;
    }
    sel.innerHTML = state.runs.map((r, i) =>
      `<option value="${i}">${esc(r.name)} (${r.source === 'hpc' ? 'cluster' : 'local'} ${esc(r.kind)})</option>`
    ).join('');
    if (prev && state.runs[Number(prev)]) sel.value = prev;
    loadSelectedRun();
  } catch (err) {
    toast(`Failed to list runs: ${err.message}`, 'err');
  }
}

function setRunLoading(on, label = '') {
  const pane = document.getElementById('tab-pareto');
  let overlay = document.getElementById('run-loading-overlay');
  if (!overlay) {
    overlay = document.createElement('div');
    overlay.id = 'run-loading-overlay';
    overlay.setAttribute('role', 'status');
    overlay.innerHTML = '<div class="study-loading-card"><div class="study-loading-spinner"></div><span></span></div>';
    pane.appendChild(overlay);  // inside the tab, so it hides with it
  }
  overlay.querySelector('span').textContent = label ? `Loading ${label}…` : 'Loading run…';
  overlay.classList.toggle('visible', on);
}

/** Wipe what the Pareto tab and trial inspector show for the run being left. */
function clearRunView(kind) {
  state.selectedTrial = null;
  state.pareto.clearForRunSwitch(kind);
  document.getElementById('inspector-title').textContent = 'Trial';
  document.getElementById('inspector-detail-slot').innerHTML = '';
  ['btn-inspect-load-designer', 'btn-inspect-add-compare', 'btn-inspect-cad-zip', 'btn-inspect-pin'].forEach(id => {
    const b = document.getElementById(id);
    if (b) b.disabled = true;
  });
}

/**
 * Load the run chosen in the Pareto & Sweeps menu. Choosing a different run wipes the old one
 * and covers the tab until the new one has loaded (a cluster run takes several seconds); the
 * menu stays usable and the last choice wins. The Live refresh reloads the same run in place.
 */
async function loadSelectedRun() {
  const sel = document.getElementById('run-selector');
  const run = state.runs[Number(sel.value)];
  if (!run) return;
  const key = `${run.source}/${run.kind}/${run.name}`;
  const switching = key !== state.shownRunKey;
  if (switching) {
    state.runGen += 1;
    state.shownRunKey = key;
    clearRunView(run.kind);
    setRunLoading(true, run.name);
  }
  const gen = state.runGen;
  state.activeRunSource = run.source || 'local';
  try {
    const q = new URLSearchParams({ name: run.name, kind: run.kind, source: run.source });
    const data = await api(`/api/runs/detail?${q.toString()}`);
    if (gen !== state.runGen) return;  // another run was chosen while this one loaded
    state.pareto.setRunData(data);
    if (typeof studioUX !== 'undefined') {
      studioUX.updateHpcTicker({ runData: data, slurmJobs: state.lastSlurmJobs });
    }
  } catch (err) {
    if (gen !== state.runGen) return;
    if (switching) state.shownRunKey = null;  // nothing shown: let the next attempt load it afresh
    toast(`Failed to load run: ${err.message}`, 'err');
  } finally {
    if (gen === state.runGen && switching) setRunLoading(false);
  }
}

function renderMiniTrialSVG(svgEl, preview, copZ) {
  if (!svgEl || !preview || !(preview.elements || []).length) return;
  const W = 420, H = 112, pad = 16;
  let zMin = Infinity, zMax = -Infinity, yMin = Infinity, yMax = -Infinity;
  preview.elements.forEach(el => {
    (el.contour_zy || []).forEach(([z, y]) => {
      zMin = Math.min(zMin, z); zMax = Math.max(zMax, z);
      yMin = Math.min(yMin, y); yMax = Math.max(yMax, y);
    });
  });
  if (!Number.isFinite(zMin)) return;
  const zSpan = Math.max(zMax - zMin, 0.12), ySpan = Math.max(yMax - yMin, 0.08);
  const vz0 = zMin - zSpan * 0.14, vz1 = zMax + zSpan * 0.14;
  const vy0 = yMin - ySpan * 0.25, vy1 = yMax + ySpan * 0.28;
  const scale = Math.min((W - 2 * pad) / (vz1 - vz0), (H - 2 * pad) / (vy1 - vy0));
  const offX = (W - (vz1 - vz0) * scale) * 0.5;
  const offY = (H - (vy1 - vy0) * scale) * 0.5;
  const sx = z => offX + (vz1 - z) * scale;
  const sy = y => offY + (vy1 - y) * scale;

  const ink = themeColor('--text-primary');
  const parts = [`<defs><marker id="cop-arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto"><path d="M 0 1 L 10 5 L 0 9 z" fill="${ink}"/></marker></defs>`];

  preview.elements.forEach((el, idx) => {
    const col = SERIES_COLORS[idx % SERIES_COLORS.length];
    const pts = el.contour_zy.map(([z, y]) => `${sx(z).toFixed(1)},${sy(y).toFixed(1)}`).join(' ');
    parts.push(`<polygon points="${pts}" fill="${col}" fill-opacity="0.28" stroke="${col}" stroke-width="1.6"/>`);
  });

  if (copZ != null && Number.isFinite(Number(copZ))) {
    const cx = sx(Number(copZ));
    if (cx >= 12 && cx <= W - 12) {
      parts.push(`<line x1="${cx.toFixed(1)}" y1="14" x2="${cx.toFixed(1)}" y2="${(H - 18).toFixed(1)}" stroke="${ink}" stroke-width="1.8" stroke-dasharray="3,2" marker-end="url(#cop-arrow)"/>`);
      parts.push(`<text x="${(cx + 5).toFixed(1)}" y="22" fill="${ink}" font-family="Inter, sans-serif" font-size="9.5">CoP z = ${Number(copZ).toFixed(3)} m</text>`);
    }
  }
  svgEl.innerHTML = parts.join('\n');
}

window.openTrialLogModal = async (caseDir, logName, source) => {
  const modal = document.getElementById('log-modal');
  document.getElementById('log-modal-title').textContent = `${logName} (${caseDir})`;
  document.getElementById('log-modal-content').textContent = 'Loading solver log...';
  modal.classList.add('open');
  try {
    const q = new URLSearchParams({ case_dir: caseDir, log_name: logName, source, lines: '180' });
    const data = await api(`/api/runs/trial-log?${q.toString()}`);
    document.getElementById('log-modal-content').textContent = data.content || '(empty log)';
  } catch (err) {
    document.getElementById('log-modal-content').textContent = `Error: ${err.message}`;
  }
};

// ---- Trial inspector: can this result be trusted? ----
function _pct(v, d = 2) {
  return v != null && Number.isFinite(Number(v)) ? Number(v).toFixed(d) : null;
}

function varSuffix(v) {
  const p = _pct(v);
  return p == null ? '' : ` · ±${p}%`;
}

/** State and text of the "Run outcome" check. */
function runOutcome(conv) {
  const it = conv.iterations || 0;
  const end = conv.end_time != null ? Math.round(conv.end_time) : null;
  const prog = end ? `${it} of ${end} iterations` : `${it} iterations`;
  const mon = conv.monitor && typeof conv.monitor === 'object' ? conv.monitor : null;
  const thr = _pct(conv.threshold_pct, 1);
  const rule = thr ? `±${thr}% over ${conv.window} iterations` : 'the monitor limit';
  if (mon && mon.status === 'converged') return ['ok', `converged at iteration ${mon.iteration ?? it} of ${end ?? '?'} (${rule})`];
  if (mon && mon.status === 'diverged') return ['fail', `diverged at iteration ${mon.iteration ?? it}`];
  switch (conv.status) {
    case 'converged': return ['ok', `converged within ${rule}, ${prog}`];
    case 'completed': return ['warn', `reached the iteration limit without meeting ${rule}, ${prog}`];
    case 'incomplete': return ['info', `running or stopped early, ${prog}`];
    case 'no_data': return ['info', 'no force data yet (meshing or queued)'];
    default: return ['info', `${conv.status || 'unknown'}, ${prog}`];
  }
}

/**
 * The "Can I trust this result?" checks for one trial: [state, name, detail] rows.
 * Display only. Whether a trial counts is decided by the optimizer's own gate (trial.feasible).
 */
function trustChecks(trial, conv, mesh) {
  const rows = [];
  if (conv) rows.push([runOutcome(conv)[0], 'Run outcome', runOutcome(conv)[1]]);
  const average = (name, key) => {
    const src = conv || trial;
    const drift = _pct(src[`${key}_drift_pct`]);
    const std = _pct(src[`${key}_std_pct`]);
    if (drift == null && std == null) return;
    const vary = conv ? _pct(conv[`${key}_variation_pct`]) : null;
    const over = vary != null && conv.threshold_pct != null && Number(vary) > conv.threshold_pct;
    rows.push([over ? 'warn' : 'ok', name, `drift ${drift ?? '—'}%, spread ${std ?? '—'}%${vary != null ? `, variation ±${vary}%` : ''}`]);
  };
  average('Downforce', 'downforce');
  average('Drag', 'drag');
  if (mesh && (mesh.max_non_ortho != null || mesh.max_skewness != null)) {
    // checkMesh's own default limits: 70 degrees non-orthogonality, skewness 4.
    const bad = Number(mesh.max_non_ortho) > 70 || Number(mesh.max_skewness) > 4;
    rows.push([bad ? 'warn' : 'ok', 'Mesh',
      `non-orthogonality ${_pct(mesh.max_non_ortho, 1) ?? '—'}° (limit 70°), skewness ${_pct(mesh.max_skewness) ?? '—'} (limit 4)`]);
  }
  const yMean = _pct(trial.yplus_mean, 1);
  if (yMean != null) rows.push(['info', 'Wall y+', `mean ${yMean}${mesh && mesh.yplus_max != null ? `, max ${_pct(mesh.yplus_max, 1)}` : ''}`]);
  if (trial.infeasible_reason) rows.push(['fail', 'Optimizer gate', trial.infeasible_reason]);
  else if (trial.feasible) rows.push(['ok', 'Optimizer gate', 'accepted']);
  return rows;
}

function renderTrust(trial, conv = null, mesh = null) {
  const list = document.getElementById('trust-checks');
  const verdict = document.getElementById('trust-verdict');
  if (!list || !verdict) return;
  const rows = trustChecks(trial, conv, mesh);
  const has = st => rows.some(r => r[0] === st);
  let result = ['Usable', 'badge-valid'];
  if (isActiveState(trial.state)) result = ['Still running', 'badge-run'];
  else if (has('fail') || !trial.feasible) result = ['Not usable', 'badge-invalid'];
  else if (has('warn')) result = ['Usable, with warnings', 'badge-warn'];
  // Only the stored verdict is known: say so instead of vouching for the numbers.
  else if (rows.every(r => r[1] === 'Optimizer gate')) result = ['Accepted, not checked', ''];
  verdict.className = `badge ${result[1]}`;
  verdict.textContent = result[0];
  const label = { ok: 'OK', info: 'Info', warn: 'Warn', fail: 'Fail' };
  list.innerHTML = rows.map(([st, name, detail]) => `
    <li class="trust-check"><span class="trust-check-state trust-state-${st}">${label[st]}</span>
      <span class="trust-check-name">${name}</span><span>${esc(detail)}</span></li>`).join('');
}

function renderPartVariation(conv) {
  const parts = (conv && conv.parts) || {};
  document.querySelectorAll('#inspector-detail-slot .part-var').forEach(el => {
    const p = parts[el.dataset.part];
    if (!p) return;
    el.textContent = varSuffix(p.downforce_variation_pct);
    el.title = `Over the last ${conv.window} iterations: downforce ±${_pct(p.downforce_variation_pct) ?? '—'}%, drag ±${_pct(p.drag_variation_pct) ?? '—'}%`;
  });
}

function showTrialInspector(trial) {
  state.selectedTrial = trial;
  document.getElementById('inspector-title').textContent = `Trial #${trial.trial_id}${trial.name ? ` · ${trial.name}` : ''}`;
  document.getElementById('btn-inspect-load-designer').disabled = false;
  document.getElementById('btn-inspect-add-compare').disabled = false;
  document.getElementById('btn-inspect-cad-zip').disabled = false;
  document.getElementById('btn-inspect-pin').disabled = false;

  const fmt = (v, d = 2) => (v != null && Number.isFinite(Number(v)) ? Number(v).toFixed(d) : '—');
  const parts = trial.parts || {};
  const totalPartDf = Object.values(parts).reduce((s, p) => s + Math.max(0, Number(p.downforce_N || 0)), 0) || 1;

  const partBars = Object.entries(parts).map(([k, v]) => {
    const pct = Math.max(0, Math.min(100, (100 * Math.max(0, Number(v.downforce_N || 0))) / totalPartDf));
    return `
      <div class="part-bar-row">
        <span>${esc(k)}</span>
        <div class="part-bar-track"><div class="part-bar-fill" style="width:${pct.toFixed(0)}%; background:${partColor(k)};"></div></div>
        <span>${fmt(v.downforce_N, 1)} N · ${pct.toFixed(0)}%<span class="part-var" data-part="${esc(k)}">${varSuffix(v.downforce_variation_pct)}</span></span>
      </div>
    `;
  }).join('');

  const slot = document.getElementById('inspector-detail-slot');
  slot.innerHTML = `
    <div class="trial-mini-stage">
      <svg id="svg-trial-mini" viewBox="0 0 420 112" preserveAspectRatio="xMidYMid meet"></svg>
    </div>
    <div class="kpi-grid-3">
      <div class="kpi-box"><div class="k-label">Downforce</div><div class="k-val">${fmt(trial.downforce_N, 1)} N</div></div>
      <div class="kpi-box"><div class="k-label">Drag</div><div class="k-val">${fmt(trial.drag_N, 1)} N</div></div>
      <div class="kpi-box"><div class="k-label">L/D</div><div class="k-val">${fmt(trial.ld_ratio, 2)}</div></div>
      <div class="kpi-box"><div class="k-label">Centre of pressure z</div><div class="k-val">${fmt(trial.cop_z, 3)} m</div></div>
      <div class="kpi-box"><div class="k-label">Pitching moment Cm</div><div class="k-val">${fmt(trial.cm, 3)}</div></div>
      <div class="kpi-box"><div class="k-label">Mesh cells</div><div class="k-val">${trial.cell_count ? (trial.cell_count / 1e6).toFixed(2) + ' M' : '—'}</div></div>
    </div>
    <div class="trust-head"><span>Can I trust this result?</span><span class="badge" id="trust-verdict"></span></div>
    <ul class="trust-checks" id="trust-checks"></ul>
    <div id="trial-telemetry-slot" class="toolbar-row muted">${trial.case_dir ? 'Loading the solver history…' : 'No CFD case is linked to this trial.'}</div>
    ${partBars ? `<div class="part-bars">${partBars}</div>` : ''}
  `;

  renderTrust(trial);

  // 1. Async render Mini 2D wing section + CoP arrow (<15 ms)
  if (state.currentStudy) {
    api('/api/design/preview', {
      method: 'POST',
      body: JSON.stringify({
        study_file: state.currentStudy.file,
        params: trial.params || {},
        attitude: 'nominal',
      }),
    }).then(prev => {
      if (state.selectedTrial && state.selectedTrial.trial_id === trial.trial_id) {
        renderMiniTrialSVG(document.getElementById('svg-trial-mini'), prev, trial.cop_z);
      }
    }).catch(() => {});
  }

  // 2. Async load per-iteration Force History, Residuals & Mesh Health
  if (trial.case_dir) {
    const src = state.activeRunSource || 'local';
    state.pareto.setTrialTelemetry(trial.trial_id, null, `Loading trial #${trial.trial_id}…`);
    const q = new URLSearchParams({ case_dir: trial.case_dir, source: src, max_points: '220' });
    const runGen = state.runGen;
    api(`/api/runs/trial-telemetry?${q.toString()}`).then(tel => {
      if (runGen !== state.runGen) return;
      if (!state.selectedTrial || state.selectedTrial.trial_id !== trial.trial_id) return;
      state.pareto.setTrialTelemetry(trial.trial_id, tel, null);
      renderTrust(trial, tel.convergence, tel.mesh);
      renderPartVariation(tel.convergence);
      const slotEl = document.getElementById('trial-telemetry-slot');
      if (!slotEl) return;
      const logs = tel.available_logs || [];
      const mainLog = logs.includes('log.simpleFoam') ? 'log.simpleFoam' : (logs[0] || '');
      slotEl.innerHTML = `
        <button class="btn btn-xs" id="btn-show-trial-cfd">Show force history</button>
        ${mainLog ? '<button class="btn btn-xs" id="btn-view-trial-log">View log</button>' : ''}
      `;
      document.getElementById('btn-show-trial-cfd')?.addEventListener('click', () => {
        document.getElementById('chart-trial-forces')?.scrollIntoView({ behavior: 'smooth', block: 'center' });
      });
      document.getElementById('btn-view-trial-log')?.addEventListener('click', () => {
        openTrialLogModal(trial.case_dir, mainLog, src);
      });
    }).catch(err => {
      if (runGen !== state.runGen) return;
      state.pareto.setTrialTelemetry(trial.trial_id, null, `Solver history unavailable: ${err.message}`);
      const slotEl = document.getElementById('trial-telemetry-slot');
      if (slotEl) slotEl.textContent = `Solver history unavailable: ${err.message}`;
    });
  } else {
    state.pareto.setTrialTelemetry(trial.trial_id, null, 'No CFD case directory linked to this trial');
  }
}

window.openRemoteLog = async (remotePath) => {
  const modal = document.getElementById('log-modal');
  document.getElementById('log-modal-title').textContent = remotePath;
  document.getElementById('log-modal-content').textContent = 'Loading remote log...';
  modal.classList.add('open');
  try {
    const data = await api(`/api/cluster/tail-log?path=${encodeURIComponent(remotePath)}&lines=120`);
    document.getElementById('log-modal-content').textContent = data.content || '(empty log)';
  } catch (err) {
    document.getElementById('log-modal-content').textContent = `Error: ${err.message}`;
  }
};

// ==================== COMPARE (TAB 4) ====================
function addToCompare(label, params, metrics = {}) {
  if (state.compareList.length >= 4) {
    toast('Max 4 designs in comparison; remove one first.', 'err');
    return;
  }
  state.compareList.push({
    label,
    study_file: metrics.study_file || (state.currentStudy ? state.currentStudy.file : 'rear_wing_3elem.json'),
    study_config: metrics.study_config || null,
    params: { ...params },
    ...metrics,
  });
  toast(`Added "${label}" to Compare (${state.compareList.length}/4)`, 'ok');
  renderCompareChips();
  if (typeof updateComparePaneBadge === 'function') updateComparePaneBadge();
}

function renderCompareChips() {
  const box = document.getElementById('compare-chips');
  if (!box) return;
  box.innerHTML = state.compareList.map((c, i) => `
    <span class="chip">${esc(c.label)} <button data-idx="${i}" aria-label="Remove">&times;</button></span>
  `).join('');
  box.querySelectorAll('button').forEach(b => {
    b.addEventListener('click', () => {
      state.compareList.splice(Number(b.dataset.idx), 1);
      if (typeof updateComparePaneBadge === 'function') updateComparePaneBadge();
      refreshCompareView();
    });
  });
}

async function refreshCompareView() {
  renderCompareChips();
  if (typeof updateComparePaneBadge === 'function') updateComparePaneBadge();
  if (!state.currentStudy) return;
  try {
    const data = await api('/api/runs/compare', {
      method: 'POST',
      body: JSON.stringify({
        study_file: state.currentStudy.file,
        candidates: state.compareList,
      }),
    });
    renderCompareOverlaySVG(document.getElementById('svg-compare-canvas'), data);
    renderCompareTable(
      document.getElementById('compare-table-body'),
      data,
      (cand) => {
        const orig = state.compareList.find(x => x.label === cand.label) || cand;
        downloadDesignZip(orig.study_file || state.currentStudy.file, cand.params, 'nominal', {}, orig.study_config || null);
      },
      (cand) => {
        const orig = state.compareList.find(x => x.label === cand.label) || cand;
        if (typeof pinWingBookmark === 'function') {
          pinWingBookmark({ ...cand, study_config: orig.study_config || null });
        }
      },
    );
  } catch (err) {
    toast(`Compare failed: ${err.message}`, 'err');
  }
}

// ==================== STUDY JSON EDITOR MODAL ====================
const PROTECTED_STUDIES = new Set(['rear_wing_3elem.json', 'front_wing_ground.json']);

async function reloadStudiesList(selectFile = null) {
  const init = await api('/api/studies');
  state.studies = init.studies || [];
  state.airfoils = init.airfoils || [];
  const sel = renderStudyOptions();
  if (init.capabilities && init.capabilities.build123d) {
    const note = document.getElementById('step-capability-note');
    if (note) {
      note.textContent = 'build123d detected: CAD .zip includes smooth NURBS SolidWorks .step + watertight STLs.';
    }
  }
  const target = (selectFile && state.studies.some(s => s.file === selectFile))
    ? selectFile
    : (state.studies[0] ? state.studies[0].file : null);
  if (target) {
    sel.value = target;
    state.studyGen += 1;  // a reload is a switch too: drop replies for what was shown before
    await loadStudyPreset(target);
  }
}

function renderStudyOptions() {
  const sel = document.getElementById('study-preset-select');
  sel.innerHTML = state.studies
    .map(s => `<option value="${esc(s.file)}">${esc(s.study_name)} (${esc(s.wing_type)})</option>`)
    .join('');
  if (state.currentStudy && state.studies.some(s => s.file === state.currentStudy.file)) {
    sel.value = state.currentStudy.file;
  }
  return sel;
}

function setJsonStatus(badgeClass, badgeText, msgText, countsText = null) {
  const bar = document.getElementById('json-status-bar');
  const badge = document.getElementById('json-schema-badge');
  if (bar) {
    bar.classList.remove('ok', 'warn', 'error');
    if (badgeClass === 'badge-valid') bar.classList.add('ok');
    else if (badgeClass === 'badge-invalid') bar.classList.add('error');
    else bar.classList.add('warn');
  }
  if (badge) {
    badge.className = `badge ${badgeClass}`;
    badge.textContent = badgeText;
  }
  const msgEl = document.getElementById('json-status-msg');
  if (msgEl) msgEl.textContent = msgText;
  if (countsText !== null) {
    const cntEl = document.getElementById('json-summary-counts');
    if (cntEl) cntEl.textContent = countsText;
  }
}

/**
 * RapidFOAM-style Visual -> JSON real-time sync.
 * Skips overwriting textarea while the user is actively typing in it (unless force=true).
 */
function syncDraftToJsonDrawer(force = false) {
  const ta = document.getElementById('json-editor-textarea');
  if (!ta || !state.draftConfig) return;
  if (state.isSyncingFromJson && !force) return;

  const fname = state.currentStudy ? state.currentStudy.file : 'custom_wing.json';

  const fnInp = document.getElementById('json-save-filename');
  if (fnInp && (force || document.activeElement !== fnInp)) fnInp.value = fname;

  const delBtn = document.getElementById('btn-json-delete');
  if (delBtn) {
    const isProtected = PROTECTED_STUDIES.has(fname);
    delBtn.style.display = isProtected ? 'none' : 'inline-flex';
    delBtn.disabled = isProtected;
  }

  const syncBtn = document.getElementById('btn-json-sync-hpc');
  if (syncBtn) {
    syncBtn.disabled = !state.sshConnected;
    syncBtn.title = state.sshConnected
      ? 'Save & upload study JSON to connected the cluster'
      : 'Connect to the cluster first to sync the study';
  }

  if (force || document.activeElement !== ta) {
    ta.value = JSON.stringify(state.draftConfig, null, 2) + '\n';
    const nEl = (state.draftConfig.elements || []).length;
    const nVars = Object.keys(state.draftConfig.design_space || {}).length;
    setJsonStatus('badge-valid', 'Synced', 'Matches the form', `${state.draftConfig.wing_type || 'rear'} · ${nEl} elem · ${nVars} vars`);
  }
}

function toggleJsonDrawer(forceState = null) {
  const drawer = document.getElementById('json-drawer');
  if (!drawer) return;
  const shouldOpen = forceState !== null ? Boolean(forceState) : !drawer.classList.contains('open');
  drawer.classList.toggle('open', shouldOpen);
  if (shouldOpen) {
    syncDraftToJsonDrawer(true);
  }
}

/**
 * RapidFOAM-style JSON -> Visual + 2D/3D Viewport real-time auto-sync.
 */
function applyJsonFromDrawerLive(showToast = false) {
  const ta = document.getElementById('json-editor-textarea');
  if (!ta) return false;
  try {
    const parsed = JSON.parse(ta.value);
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      throw new Error('Root must be a JSON object {...}');
    }
    if (!Array.isArray(parsed.elements) || parsed.elements.length === 0) {
      throw new Error('"elements" must be a non-empty array');
    }
    for (let i = 1; i < parsed.elements.length; i++) {
      const el = parsed.elements[i];
      const ds = parsed.design_space || {};
      const hasGap = el.slot_gap != null || `${el.name}.slot_gap` in ds;
      const hasOv = el.slot_overlap != null || `${el.name}.slot_overlap` in ds;
      if (!hasGap || !hasOv) {
        throw new Error(`Flap "${el.name}" needs slot_gap & slot_overlap`);
      }
    }

    state.isSyncingFromJson = true;
    const norm = normalizeDraftConfig(parsed);
    state.draftConfig = norm.cfg;
    state.gurneyHeightMm = norm.gurneyHeightMm;
    state.params = buildLiveParamsFromDraft(state.draftConfig, state.gurneyHeightMm);

    if (state.wingBuilder) {
      state.wingBuilder.renderAll();
      state.wingBuilder.markDirty(true);
    }
    if (state.cfdSetup) {
      state.cfdSetup.renderFromDraft();
      if (state.cfdSetup.isTabActive()) state.cfdSetup.refreshPlan(false);
    }
    renderBoundsTable();
    renderSweepParamSelect();
    requestPreview();

    const nEl = state.draftConfig.elements.length;
    const nVars = Object.keys(state.draftConfig.design_space || {}).length;
    setJsonStatus('badge-valid', 'Synced', 'Matches the form', `${state.draftConfig.wing_type || 'rear'} · ${nEl} elem · ${nVars} vars`);
    if (showToast) toast('JSON synced to form and viewport', 'ok');
    return true;
  } catch (err) {
    setJsonStatus('badge-invalid', 'Error', err.message, '');
    if (showToast) toast(`JSON error: ${err.message}`, 'err');
    return false;
  } finally {
    state.isSyncingFromJson = false;
  }
}

async function validateJsonInEditor(formatOnSuccess = false) {
  const ta = document.getElementById('json-editor-textarea');
  try {
    const res = await api('/api/studies/validate', {
      method: 'POST',
      body: JSON.stringify({ raw_json: ta.value }),
    });
    if (formatOnSuccess && res.formatted_json) {
      ta.value = res.formatted_json;
    }
    const counts = `${res.wing_type} · ${res.n_elements} elem · ${res.n_design_vars} vars`;
    if (res.geometry_valid) {
      const m = res.metrics || {};
      const gapTxt = m.min_slot_gap_mm != null ? `min gap ${m.min_slot_gap_mm} mm` : 'midpoint OK';
      setJsonStatus('badge-valid', 'Valid', `Schema and geometry are valid (${gapTxt})`, counts);
    } else {
      const firstV = (res.violations && res.violations[0])
        ? `${res.violations[0].code}: ${res.violations[0].message}`
        : 'Midpoint geometry violates rules gate';
      setJsonStatus('badge-warn', 'Geometry', firstV, counts);
    }
    return res;
  } catch (err) {
    setJsonStatus('badge-invalid', 'Invalid', err.message, '');
    return null;
  }
}

async function saveJsonFromEditor({ closeAfter = false } = {}) {
  const ta = document.getElementById('json-editor-textarea');
  const rawName = document.getElementById('json-save-filename').value.trim();
  if (!rawName) {
    toast('Enter a filename (e.g. my_rear_wing.json)', 'err');
    return null;
  }
  try {
    const res = await api('/api/studies/save', {
      method: 'POST',
      body: JSON.stringify({
        filename: rawName,
        raw_json: ta.value,
        overwrite: true,
      }),
    });
    if (res.formatted_json) ta.value = res.formatted_json;
    document.getElementById('json-save-filename').value = res.file;
    await reloadStudiesList(res.file);
    toast(`Saved study: studies/${res.file}`, 'ok');
    if (closeAfter) {
      toggleJsonDrawer(false);
    }
    return res;
  } catch (err) {
    setJsonStatus('badge-invalid', 'Save failed', err.message, '');
    toast(`Save failed: ${err.message}`, 'err');
    return null;
  }
}

// ==================== CLUSTER STATUS ====================
async function syncClusterStatus() {
  try {
    const st = await api('/api/cluster/status');
    const wasConnected = state.sshConnected;
    state.sshConnected = Boolean(st.connected);
    state.cluster = st;
    const syncBtn = document.getElementById('btn-json-sync-hpc');
    if (syncBtn) syncBtn.disabled = !state.sshConnected;
    const badge = document.getElementById('btn-open-ssh');
    const show = (kind, label, action, title) => {
      document.getElementById('cluster-dot').className = `status-dot ${kind}`;
      document.getElementById('cluster-label').textContent = label;
      badge.querySelector('.conn-action').textContent = action;
      badge.classList.toggle('is-connected', kind === 'connected');
      badge.title = title;
    };
    if (st.connected) {
      show('connected', `Connected to ${String(st.host).split('.')[0]}`, 'Connect',
        `${st.username}@${st.host}\nRuns go to ${st.remote_workspace}/runs`);
    } else if (wasConnected || state.clusterLost) {
      if (!state.clusterLost) toast('Cluster connection lost — reconnect to continue', 'err');
      state.clusterLost = true;
      show('lost', 'Connection lost', 'Reconnect', 'The cluster session dropped. Click to reconnect.');
      renderClusterSummary();
      return;
    } else {
      show('disconnected', 'Disconnected', 'Connect', 'Connect to the HPC cluster');
    }
    state.clusterLost = false;
    renderClusterSummary();
    if (state.sshConnected !== wasConnected) syncClusterCode();
  } catch (_) {}
}

/** Reload everything that shows cluster runs, after connecting or switching member. */
async function refreshClusterViews() {
  await syncClusterStatus();
  refreshRunsList();
  refreshSlurmQueue();
  if (clusterTabActive()) refreshResources(true).then(refreshNodeSpeeds);
  refreshArchiveDashboard();
}

// ==================== INIT ====================
async function initStudio() {
  state.panZoom2d = new Wing2DPanZoom(document.getElementById('svg-2d-canvas'));
  state.viewer3d = new Wing3DViewer('viewer-3d-canvas');
  state.pareto = new ParetoExplorer(showTrialInspector);
  state.wingBuilder = new WingBuilderUI(state, {
    onChange: (immediate) => {
      syncDraftToJsonDrawer();
      if (state.cfdSetup) state.cfdSetup.updateLauncherSummaryPill();
      if (immediate) {
        renderBoundsTable();
        renderSweepParamSelect();
        requestPreview();
      } else {
        debouncedPreview();
      }
    },
    onSave: (filename) => saveDraftStudy(filename),
  });
  state.cfdSetup = new CfdSetupController(state, {
    onMutate: () => {
      if (state.wingBuilder) state.wingBuilder.markDirty(true);
      syncDraftToJsonDrawer(false);
    },
    onSave: () => saveDraftStudy(),
    onOpenJson: () => toggleJsonDrawer(),
  });
  state.cfdSetup.bind();
  if (typeof studioUX !== 'undefined') studioUX.init();

  // Tab bindings
  document.querySelectorAll('.nav-tab').forEach(btn => {
    btn.addEventListener('click', () => switchTab(btn.dataset.tab));
  });

  // 2D / 3D viewport toggle
  document.getElementById('btn-view-2d').addEventListener('click', () => {
    state.view3D = false;
    document.getElementById('btn-view-2d').classList.add('active');
    document.getElementById('btn-view-3d').classList.remove('active');
    document.getElementById('svg-2d-canvas').style.display = 'block';
    document.getElementById('viewer-3d-canvas').style.display = 'none';
    document.getElementById('tools-2d-left').style.display = 'inline-flex';
    document.getElementById('tools-3d-left').style.display = 'none';
    document.getElementById('tools-3d-right').style.display = 'none';
    document.getElementById('viewer-axes-legend').style.display = 'none';
    document.getElementById('part-chips-bar').style.display = 'none';
  });

  document.getElementById('btn-view-3d').addEventListener('click', () => {
    state.view3D = true;
    document.getElementById('btn-view-3d').classList.add('active');
    document.getElementById('btn-view-2d').classList.remove('active');
    document.getElementById('svg-2d-canvas').style.display = 'none';
    document.getElementById('viewer-3d-canvas').style.display = 'block';
    document.getElementById('tools-2d-left').style.display = 'none';
    document.getElementById('tools-3d-left').style.display = 'inline-flex';
    document.getElementById('tools-3d-right').style.display = 'inline-flex';
    document.getElementById('viewer-axes-legend').style.display = 'flex';
    state.viewer3d.resize();
    refresh3DView();
  });

  // Reset View & Maximize Viewport (RapidFOAM parity)
  document.getElementById('btn-reset-view').addEventListener('click', () => {
    if (state.view3D) state.viewer3d.fitView(state.viewer3d.focusTarget);
    else state.panZoom2d.reset();
  });

  document.getElementById('btn-toggle-expand').addEventListener('click', () => {
    const panel = document.getElementById('designer-viewport-panel');
    const isMax = panel.classList.toggle('maximized');
    document.getElementById('btn-toggle-expand').textContent = isMax ? 'Restore' : 'Expand';
    if (state.view3D) setTimeout(() => state.viewer3d.resize(), 40);
  });

  // 3D Overlay Controls
  const bindChk = (id, key) => {
    document.getElementById(id).addEventListener('change', (e) => {
      state.viewer3d.setOption(key, e.target.checked);
      if (key === 'axes') {
        document.getElementById('viewer-axes-legend').style.display = (state.view3D && e.target.checked) ? 'flex' : 'none';
      }
    });
  };
  bindChk('chk-3d-axes', 'axes');
  bindChk('chk-3d-rules', 'rules');
  bindChk('chk-3d-domain', 'domain');
  bindChk('chk-3d-ground', 'ground');
  bindChk('chk-3d-flow', 'flow');

  document.getElementById('btn-fit-model').addEventListener('click', () => {
    document.getElementById('btn-fit-model').classList.add('active');
    document.getElementById('btn-fit-domain').classList.remove('active');
    state.viewer3d.fitView('model');
  });
  document.getElementById('btn-fit-domain').addEventListener('click', () => {
    document.getElementById('btn-fit-domain').classList.add('active');
    document.getElementById('btn-fit-model').classList.remove('active');
    document.getElementById('chk-3d-domain').checked = true;
    state.viewer3d.setOption('domain', true);
    state.viewer3d.fitView('domain');
  });
  document.querySelectorAll('#tools-3d-right [data-cam]').forEach(b => {
    b.addEventListener('click', () => state.viewer3d.setCamera(b.dataset.cam));
  });

  // Live Sync (5s) polling toggle & CSV Export on Tab 3
  document.getElementById('btn-toggle-live-sync').addEventListener('click', () => {
    const dot = document.getElementById('live-sync-dot');
    const txt = document.getElementById('live-sync-text');
    if (state.liveSyncTimer) {
      clearInterval(state.liveSyncTimer);
      state.liveSyncTimer = null;
      dot.classList.remove('active');
      txt.textContent = 'Live';
    } else {
      dot.classList.add('active');
      txt.textContent = 'Live 5s';
      state.liveSyncTimer = setInterval(() => {
        if (document.getElementById('tab-pareto').classList.contains('active')) {
          loadSelectedRun();
          refreshSlurmQueue();
        }
      }, 5000);
      loadSelectedRun();
      refreshSlurmQueue();
    }
  });

  document.getElementById('btn-export-run-csv').addEventListener('click', () => {
    const out = state.pareto.exportCSV();
    if (!out) { toast('No run data to export', 'err'); return; }
    const blob = new Blob([out.csv], { type: 'text/csv;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = out.filename;
    a.click();
    URL.revokeObjectURL(url);
    toast(`Exported ${out.filename}`, 'ok');
  });

  document.querySelectorAll('#attitude-group .seg-btn').forEach(b => {
    b.addEventListener('click', () => {
      state.attitude = b.dataset.attitude;
      syncAttitudeButtons();
      requestPreview();
    });
  });

  document.getElementById('designer-station-select').addEventListener('change', (e) => {
    state.stationIndex = Number(e.target.value);
    if (state.wingBuilder) state.wingBuilder.renderStationsTable();
    requestPreview();
  });

  document.getElementById('study-preset-select').addEventListener('change', (e) => switchStudy(e.target.value));
  document.getElementById('btn-reset-params').addEventListener('click', async () => {
    if (state.draftDirty && !await showConfirmDialog('Discard unsaved changes?',
      `"${state.currentStudy.study_name}" goes back to the version saved on disk.`, 'Discard changes')) return;
    loadStudyPreset(state.currentStudy.file);
  });
  document.getElementById('btn-download-zip').addEventListener('click', () => {
    downloadDesignZip(state.currentStudy.file, state.params, state.attitude, state.airfoilOverrides, state.draftConfig);
  });
  document.getElementById('btn-add-designer-compare').addEventListener('click', () => {
    addToCompare(`Designer (${state.attitude})`, state.params, {
      study_file: state.currentStudy.file,
      study_config: state.draftConfig ? cloneJson(state.draftConfig) : null,
    });
  });
  document.getElementById('btn-send-to-launcher').addEventListener('click', () => switchTab('tab-launcher'));

  document.getElementById('btn-build-case').addEventListener('click', async () => {
    try {
      const res = await api('/api/design/build-case', {
        method: 'POST',
        body: JSON.stringify({
          study_file: state.currentStudy.file,
          study_config: state.draftConfig,
          params: state.params,
          attitude: state.attitude,
          airfoil_overrides: state.airfoilOverrides,
          out_name: document.getElementById('export-case-name').value,
          fidelity: document.getElementById('export-case-fidelity').value,
          build_case: true,
        }),
      });
      toast(`RapidFOAM case generated: ${res.case_dir}`, 'ok');
    } catch (err) {
      toast(`Build case failed: ${err.message}`, 'err');
    }
  });

  // Tab 2 Launcher bindings
  document.getElementById('btn-check-feasibility').addEventListener('click', runFeasibilityCheck);
  document.getElementById('btn-refresh-jobs').addEventListener('click', refreshStudioJobs);
  document.getElementById('btn-bounds-add-var').addEventListener('click', () => {
    const sel = document.getElementById('bounds-add-var-select');
    const key = sel && sel.value;
    if (!key || !state.draftConfig) return;
    const match = listAvailableOptimizationVars(state.draftConfig).find(v => v.key === key);
    state.draftConfig.design_space[key] = match ? [...match.def] : [0, 1];
    if (state.wingBuilder) state.wingBuilder.markDirty(true);
    renderBoundsTable();
    renderSweepParamSelect();
    syncDraftToJsonDrawer();
    toast(`Added variable "${key}" to the design variables`, 'ok');
  });
  document.getElementById('btn-bounds-save').addEventListener('click', () => {
    if (!state.draftConfig) return;
    state.draftConfig.design_space = readDesignSpaceFromBoundsTable();
    saveDraftStudy(state.currentStudy ? state.currentStudy.file : 'custom_wing.json');
  });

  // Which optimizer method a study would really use where it runs ("auto" may fall back).
  const samplerStatus = document.getElementById('opt-sampler-status');
  const clearSamplerStatus = () => { samplerStatus.textContent = ''; samplerStatus.style.color = ''; };
  document.getElementById('opt-sampler').addEventListener('change', clearSamplerStatus);
  document.getElementById('opt-mode').addEventListener('change', clearSamplerStatus);
  document.getElementById('btn-check-sampler').addEventListener('click', async () => {
    const mode = document.getElementById('opt-mode').value;
    const sampler = document.getElementById('opt-sampler').value;
    samplerStatus.style.color = '';
    samplerStatus.textContent = mode === 'remote_detached'
      ? 'Checking on the cluster (first check can take ~30 s)…' : 'Checking…';
    try {
      const r = await api(`/api/runs/sampler-check?mode=${encodeURIComponent(mode)}&sampler=${encodeURIComponent(sampler)}`);
      samplerStatus.textContent = `On ${r.where}: ${r.label}${r.best ? ' ✓ best available' : ''}${r.hint ? ' — ' + r.hint : ''}`;
      samplerStatus.style.color = r.best ? 'var(--accent-success)' : 'var(--accent-warning)';
    } catch (err) {
      samplerStatus.textContent = `Check failed: ${err.message}`;
      samplerStatus.style.color = 'var(--accent-danger)';
    }
  });

  document.getElementById('btn-start-optimize').addEventListener('click', async () => {
    try {
      const res = await api('/api/runs/start-optimize', {
        method: 'POST',
        body: JSON.stringify({
          study_file: state.currentStudy.file,
          out_name: document.getElementById('opt-out-name').value,
          design_space: readDesignSpaceFromBoundsTable(),
          mode: document.getElementById('opt-mode').value,
          sampler: document.getElementById('opt-sampler').value,
          max_concurrent: Number(document.getElementById('opt-max-conc').value),
          warmup_sobol_trials: Number(document.getElementById('opt-warmup').value),
          n_trials: Number(document.getElementById('opt-n-trials').value),
          verify: document.getElementById('opt-verify').checked,
          multipoint: document.getElementById('opt-multipoint').checked,
        }),
      });
      toast(res.job.message || 'Optimization started', 'ok');
      refreshStudioJobs();
    } catch (err) {
      toast(`Start optimization failed: ${err.message}`, 'err');
    }
  });

  document.getElementById('btn-start-sweep').addEventListener('click', async () => {
    const vals = document.getElementById('sweep-values').value
      .split(',').map(s => parseFloat(s.trim())).filter(Number.isFinite);
    try {
      const res = await api('/api/runs/start-sweep', {
        method: 'POST',
        body: JSON.stringify({
          study_file: state.currentStudy.file,
          out_name: document.getElementById('sweep-out-name').value,
          param: document.getElementById('sweep-param-select').value,
          values: vals,
          base_params: state.params,
          fidelity: document.getElementById('sweep-fidelity').value,
          target: document.getElementById('sweep-target').value,
        }),
      });
      toast(res.job.message || 'Sweep started', 'ok');
      refreshStudioJobs();
    } catch (err) {
      toast(`Sweep failed: ${err.message}`, 'err');
    }
  });

  // Tab 3 Pareto & Sweeps bindings
  document.getElementById('run-selector').addEventListener('change', loadSelectedRun);
  document.getElementById('btn-refresh-runs').addEventListener('click', refreshRunsList);
  bindClusterTab();
  document.getElementById('btn-chart-pareto').addEventListener('click', () => state.pareto.setViewMode('pareto'));
  document.getElementById('btn-chart-sweep').addEventListener('click', () => state.pareto.setViewMode('sweep'));
  document.getElementById('lap-k-slider').addEventListener('input', (e) => {
    const k = parseFloat(e.target.value);
    document.getElementById('lap-k-value').textContent = k.toFixed(1);
    state.pareto.setLapK(k);
  });

  document.getElementById('btn-inspect-load-designer').addEventListener('click', () => {
    if (!state.selectedTrial || !state.draftConfig) return;
    const g = applyParamsToDraftConfig(state.draftConfig, state.selectedTrial.params || {});
    if (g != null) state.gurneyHeightMm = g;
    if (state.wingBuilder) {
      state.wingBuilder.renderAll();
      state.wingBuilder.markDirty(true);
    }
    syncDraftToJsonDrawer();
    requestPreview();
    switchTab('tab-designer');
    toast(`Loaded trial #${state.selectedTrial.trial_id} into the wing designer`, 'ok');
  });

  document.getElementById('btn-inspect-add-compare').addEventListener('click', () => {
    if (!state.selectedTrial) return;
    const t = state.selectedTrial;
    addToCompare(`#${t.trial_id} (${t.sweep_value != null ? t.sweep_value : t.name})`, t.params || {}, {
      downforce_N: t.downforce_N,
      drag_N: t.drag_N,
      cop_z: t.cop_z,
      parts: t.parts,
    });
  });

  document.getElementById('btn-inspect-cad-zip').addEventListener('click', () => {
    if (!state.selectedTrial || !state.currentStudy) return;
    downloadDesignZip(state.currentStudy.file, state.selectedTrial.params || {}, 'nominal', {});
  });

  document.getElementById('btn-inspect-pin').addEventListener('click', () => {
    if (!state.selectedTrial || typeof pinWingBookmark !== 'function') return;
    const t = state.selectedTrial;
    pinWingBookmark({
      label: `Trial #${t.trial_id} (${t.name || ''})`.trim(),
      study_file: state.currentStudy ? state.currentStudy.file : 'rear_wing_3elem.json',
      params: t.params || {},
      downforce_N: t.downforce_N,
      drag_N: t.drag_N,
      cop_z: t.cop_z,
      parts: t.parts || {},
    });
  });

  document.getElementById('btn-compare-clear').addEventListener('click', () => {
    state.compareList = [];
    if (typeof updateComparePaneBadge === 'function') updateComparePaneBadge();
    refreshCompareView();
  });

  if (typeof bindArchiveControls === 'function') bindArchiveControls();

  bindClusterLogin();

  document.getElementById('btn-close-log').addEventListener('click', () => document.getElementById('log-modal').classList.remove('open'));

  // RapidFOAM-style Realtime Slide-Over JSON Drawer bindings
  const jsonDrawer = document.getElementById('json-drawer');
  const jsonTa = document.getElementById('json-editor-textarea');
  document.getElementById('btn-open-json-editor').addEventListener('click', () => toggleJsonDrawer());
  document.getElementById('btn-open-json-editor-2').addEventListener('click', () => toggleJsonDrawer());
  document.getElementById('btn-close-json').addEventListener('click', () => toggleJsonDrawer(false));

  document.getElementById('btn-json-copy').addEventListener('click', () => {
    navigator.clipboard.writeText(jsonTa.value);
    toast('JSON copied to clipboard', 'ok');
  });

  document.getElementById('btn-json-format').addEventListener('click', () => {
    try {
      const parsed = JSON.parse(jsonTa.value);
      jsonTa.value = JSON.stringify(parsed, null, 2) + '\n';
      applyJsonFromDrawerLive(false);
    } catch (err) {
      setJsonStatus('badge-invalid', 'Syntax error', err.message, '');
    }
  });

  document.getElementById('btn-json-validate').addEventListener('click', () => validateJsonInEditor(false));
  document.getElementById('btn-json-save').addEventListener('click', () => saveJsonFromEditor({ closeAfter: false }));

  document.getElementById('btn-json-delete').addEventListener('click', async () => {
    if (!state.currentStudy) return;
    const fname = state.currentStudy.file;
    if (PROTECTED_STUDIES.has(fname)) {
      toast('Built-in presets cannot be deleted', 'err');
      return;
    }
    if (!await showConfirmDialog('Delete study?', `studies/${fname} is deleted from disk. This cannot be undone.`, 'Delete')) return;
    try {
      await api(`/api/studies/${encodeURIComponent(fname)}`, { method: 'DELETE' });
      toggleJsonDrawer(false);
      await reloadStudiesList();
      toast(`Deleted study: ${fname}`, 'ok');
    } catch (err) {
      toast(`Delete failed: ${err.message}`, 'err');
    }
  });

  document.getElementById('btn-json-sync-hpc').addEventListener('click', async () => {
    const saved = await saveJsonFromEditor({ closeAfter: false });
    if (!saved) return;
    try {
      const res = await api('/api/studies/sync-hpc', {
        method: 'POST',
        body: JSON.stringify({ filename: saved.file }),
      });
      toast(`Sent to the cluster: ${res.remote}`, 'ok');
    } catch (err) {
      toast(`Sending to the cluster failed: ${err.message}`, 'err');
    }
  });

  document.getElementById('json-import-file').addEventListener('change', (e) => {
    const file = e.target.files && e.target.files[0];
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => {
      jsonTa.value = String(reader.result || '');
      document.getElementById('json-save-filename').value = file.name;
      applyJsonFromDrawerLive(true);
    };
    reader.readAsText(file);
    e.target.value = '';
  });

  document.getElementById('btn-json-download').addEventListener('click', () => {
    const fname = (document.getElementById('json-save-filename').value.trim() || 'study.json');
    const outName = fname.endsWith('.json') ? fname : `${fname}.json`;
    const blob = new Blob([jsonTa.value], { type: 'application/json;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = outName;
    a.click();
    URL.revokeObjectURL(url);
    toast(`Downloaded ${outName}`, 'ok');
  });

  // Realtime auto-sync while typing (220ms debounce) + instant on blur
  let jsonLiveTimer = null;
  jsonTa.addEventListener('input', () => {
    clearTimeout(jsonLiveTimer);
    jsonLiveTimer = setTimeout(() => applyJsonFromDrawerLive(false), 220);
  });
  jsonTa.addEventListener('blur', () => {
    clearTimeout(jsonLiveTimer);
    applyJsonFromDrawerLive(false);
  });

  // Tab-key 2-space indent & Ctrl/Cmd+S save inside JSON drawer
  jsonTa.addEventListener('keydown', (e) => {
    if (e.key === 'Tab') {
      e.preventDefault();
      const start = jsonTa.selectionStart;
      const end = jsonTa.selectionEnd;
      jsonTa.value = jsonTa.value.substring(0, start) + '  ' + jsonTa.value.substring(end);
      jsonTa.selectionStart = jsonTa.selectionEnd = start + 2;
      clearTimeout(jsonLiveTimer);
      jsonLiveTimer = setTimeout(() => applyJsonFromDrawerLive(false), 220);
    } else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') {
      e.preventDefault();
      saveJsonFromEditor({ closeAfter: false });
    } else if (e.key === 'Escape') {
      e.preventDefault();
      jsonTa.blur();
      jsonDrawer.classList.remove('open');
    }
  });

  window.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      jsonDrawer.classList.remove('open');
      document.getElementById('ssh-modal').classList.remove('open');
      document.getElementById('log-modal').classList.remove('open');
    }
  }, true);

  // Load studies & initial state
  try {
    await reloadStudiesList();
  } catch (err) {
    toast(`Failed to load studies: ${err.message}`, 'err');
  }

  await syncClusterStatus();
  if (!state.sshConnected) {
    // Not awaited: off campus or without VPN this takes a while, and the Studio works meanwhile.
    tryAutoConnectCluster();
  }
}

window.addEventListener('DOMContentLoaded', initStudio);
