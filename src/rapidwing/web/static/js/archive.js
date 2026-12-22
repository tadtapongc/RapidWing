/**
 * Archive & Compare Controller (Runs Archive + Study Presets + Pinned Bookmarks).
 */

const archiveState = {
  runs: [],
  summary: null,
  bookmarks: [],
  filter: 'all',
  searchRuns: '',
  searchStudies: '',
  activePane: 'arch-pane-runs',
};

function fmtTimeAgo(ts) {
  if (!ts) return '—';
  const diff = Math.max(0, Math.floor(Date.now() / 1000 - ts));
  if (diff < 60) return `${diff}s ago`;
  if (diff < 3600) return `${Math.floor(diff / 60)}m ago`;
  if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`;
  return new Date(ts * 1000).toLocaleDateString();
}

function switchArchivePane(paneId) {
  archiveState.activePane = paneId;
  document.querySelectorAll('#archive-view-switcher .seg-btn').forEach(b => {
    b.classList.toggle('active', b.dataset.apane === paneId);
  });
  document.querySelectorAll('.archive-pane').forEach(p => {
    p.classList.toggle('active', p.id === paneId);
  });
  if (paneId === 'arch-pane-compare') {
    refreshCompareView();
  } else if (paneId === 'arch-pane-studies') {
    renderStudiesArchiveTable();
  }
}

function updateComparePaneBadge() {
  const btn = document.getElementById('btn-switch-compare-pane');
  if (btn) btn.textContent = `Compare overlay (${state.compareList.length}/4)`;
}

async function refreshArchiveDashboard() {
  try {
    const [arch, bmRes] = await Promise.all([
      api('/api/runs/archive'),
      api('/api/runs/bookmarks'),
    ]);
    archiveState.runs = arch.runs || [];
    archiveState.summary = arch.summary || {};
    archiveState.bookmarks = bmRes.bookmarks || [];

    renderArchiveKPIs();
    renderRunsArchiveTable();
    renderStudiesArchiveTable();
    renderBookmarksStrip();
    updateComparePaneBadge();
  } catch (err) {
    toast(`Archive refresh failed: ${err.message}`, 'err');
  }
}

function renderArchiveKPIs() {
  const s = archiveState.summary || {};
  document.getElementById('arch-kpi-runs').textContent = String(s.total_runs ?? 0);
  document.getElementById('arch-kpi-runs-sub').textContent =
    `${s.local_runs ?? 0} local · ${s.hpc_runs ?? 0} on the cluster`;
  document.getElementById('arch-kpi-trials').textContent = String(s.total_trials ?? 0);

  const dfEl = document.getElementById('arch-kpi-df');
  const dfSub = document.getElementById('arch-kpi-df-sub');
  if (s.best_downforce_N != null) {
    dfEl.innerHTML = `${Number(s.best_downforce_N).toFixed(1)} <span class="kpi-unit">N</span>`;
    dfSub.textContent = s.best_downforce_run || 'Archive peak';
  } else {
    dfEl.innerHTML = `-- <span class="kpi-unit">N</span>`;
    dfSub.textContent = 'No completed runs yet';
  }

  const ldEl = document.getElementById('arch-kpi-ld');
  const ldSub = document.getElementById('arch-kpi-ld-sub');
  if (s.best_ld_ratio != null) {
    ldEl.textContent = Number(s.best_ld_ratio).toFixed(2);
    ldSub.textContent = s.best_ld_run || 'Peak L/D';
  } else {
    ldEl.textContent = '--';
    ldSub.textContent = 'Peak lift-to-drag ratio';
  }
}

function renderRunsArchiveTable() {
  const tbody = document.getElementById('archive-runs-tbody');
  if (!tbody) return;
  const q = archiveState.searchRuns.trim().toLowerCase();
  const f = archiveState.filter;

  const filtered = archiveState.runs.filter(r => {
    if (f === 'study' && r.kind !== 'study') return false;
    if (f === 'sweep' && r.kind !== 'sweep') return false;
    if (f === 'case' && r.kind !== 'case') return false;
    if (f === 'local' && r.source !== 'local') return false;
    if (f === 'hpc' && r.source !== 'hpc') return false;
    if (q) {
      const hay = `${r.name} ${r.study_name || ''} ${r.kind} ${r.source} ${r.status || ''}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  const badge = document.getElementById('archive-count-badge');
  if (badge) badge.textContent = `${filtered.length} run${filtered.length === 1 ? '' : 's'}`;

  if (!filtered.length) {
    tbody.innerHTML = `<tr><td colspan="7" class="empty-cell">No runs to show. Start one on the Optimization page, or connect to the cluster to see its runs.</td></tr>`;
    return;
  }

  const kindLabel = k => (k === 'study' ? 'Optimization' : (k === 'sweep' ? 'Sweep' : 'Single case'));
  const statusBadge = st => {
    if (st === 'completed') return '<span class="badge badge-valid">Completed</span>';
    if (st === 'solving') return '<span class="badge badge-run">Solving</span>';
    if (st === 'remote') return '<span class="badge">On cluster</span>';
    if (st === 'failed') return '<span class="badge badge-invalid">Failed</span>';
    return '<span class="badge">Generated</span>';
  };

  tbody.innerHTML = '';
  filtered.forEach(r => {
    const tr = document.createElement('tr');
    const trialsTxt = r.total_trials != null
      ? `<strong>${r.feasible_trials ?? 0} of ${r.total_trials}</strong>${r.pareto_count ? `<div class="muted">${r.pareto_count} on Pareto front</div>` : ''}`
      : '<span class="muted">Open or download to see</span>';
    const aeroTxt = r.best_downforce_N != null
      ? `<div class="spec-chips">
          <span class="spec-chip">Downforce <b>${r.best_downforce_N.toFixed(1)} N</b></span>
          <span class="spec-chip">Drag <b>${r.min_drag_N != null ? `${r.min_drag_N.toFixed(1)} N` : '—'}</b></span>
          <span class="spec-chip">L/D <b>${r.best_ld_ratio != null ? r.best_ld_ratio.toFixed(2) : '—'}</b></span>
        </div>`
      : '<span class="muted">—</span>';

    tr.innerHTML = `
      <td>
        <div class="cell-stack">
          <span class="cell-title">${esc(r.name)}</span>
          <div class="spec-chips"><span class="spec-chip">${kindLabel(r.kind)}</span></div>
        </div>
      </td>
      <td>${r.source === 'hpc' ? 'Cluster' : 'Local'}</td>
      <td>${statusBadge(r.status)}</td>
      <td>${trialsTxt}</td>
      <td>${aeroTxt}</td>
      <td class="muted">${fmtTimeAgo(r.modified_at)}</td>
      <td>
        <div class="toolbar-row" style="gap:4px; flex-wrap:nowrap;">
          ${r.kind !== 'case' ? `<button class="btn btn-xs" data-act="open" title="Open in Pareto & sweeps">Open</button>` : ''}
          ${r.winner ? `<button class="btn btn-xs" data-act="compare" title="Add winning wing to Compare Overlay">Compare</button>` : ''}
          ${r.winner ? `<button class="btn btn-xs" data-act="load" title="Load the best wing into the wing designer">Load best</button>` : ''}
          ${r.source === 'hpc' ? `<button class="btn btn-xs" data-act="pull" title="Download results to local runs/ for offline browsing">Download</button>` : ''}
          ${r.source === 'local' ? `<button class="btn btn-xs btn-danger" data-act="delete" title="Delete the local run folder">Delete</button>` : ''}
        </div>
      </td>
    `;

    tr.querySelector('[data-act="open"]')?.addEventListener('click', async () => {
      switchTab('tab-pareto');
      await refreshRunsList();
      const idx = state.runs.findIndex(x => x.name === r.name && x.source === r.source);
      if (idx >= 0) {
        document.getElementById('run-selector').value = String(idx);
        loadSelectedRun();
      }
    });

    tr.querySelector('[data-act="compare"]')?.addEventListener('click', () => {
      if (!r.winner) return;
      addToCompare(`${r.name} Best`, r.winner.params || {}, {
        study_file: state.currentStudy ? state.currentStudy.file : 'rear_wing_3elem.json',
        downforce_N: r.winner.downforce_N,
        drag_N: r.winner.drag_N,
        cop_z: r.winner.cop_z,
        parts: r.winner.parts || {},
      });
      updateComparePaneBadge();
    });

    tr.querySelector('[data-act="load"]')?.addEventListener('click', () => {
      if (!r.winner || !state.draftConfig) return;
      const g = applyParamsToDraftConfig(state.draftConfig, r.winner.params || {});
      if (g != null) state.gurneyHeightMm = g;
      if (state.wingBuilder) {
        state.wingBuilder.renderAll();
        state.wingBuilder.markDirty(true);
      }
      syncDraftToJsonDrawer();
      requestPreview();
      switchTab('tab-designer');
      toast(`Loaded winner from "${r.name}" into the wing designer`, 'ok');
    });

    tr.querySelector('[data-act="pull"]')?.addEventListener('click', async (e) => {
      const btn = e.currentTarget;
      btn.disabled = true;
      btn.textContent = 'Downloading…';
      try {
        await api('/api/runs/pull-remote', {
          method: 'POST',
          body: JSON.stringify({ name: r.name, kind: r.kind }),
        });
        toast(`Pulled "${r.name}" to local runs/ for offline viewing`, 'ok');
        await refreshArchiveDashboard();
      } catch (err) {
        toast(`Pull failed: ${err.message}`, 'err');
      } finally {
        btn.disabled = false;
        btn.textContent = 'Download';
      }
    });

    tr.querySelector('[data-act="delete"]')?.addEventListener('click', async () => {
      if (!await showConfirmDialog('Delete run?', `The folder runs/${r.name} and all its results are deleted from this computer. This cannot be undone.`, 'Delete')) return;
      try {
        await api(`/api/runs/local/${encodeURIComponent(r.name)}`, { method: 'DELETE' });
        toast(`Deleted local run "${r.name}"`, 'ok');
        await refreshArchiveDashboard();
      } catch (err) {
        toast(`Delete failed: ${err.message}`, 'err');
      }
    });

    tbody.appendChild(tr);
  });
}

function renderStudiesArchiveTable() {
  const tbody = document.getElementById('archive-studies-tbody');
  if (!tbody) return;
  const q = archiveState.searchStudies.trim().toLowerCase();
  const list = (state.studies || []).filter(s => {
    if (!q) return true;
    return `${s.study_name} ${s.file} ${s.wing_type}`.toLowerCase().includes(q);
  });

  if (!list.length) {
    tbody.innerHTML = `<tr><td colspan="7" class="empty-cell">No studies found.</td></tr>`;
    return;
  }

  tbody.innerHTML = '';
  list.forEach(s => {
    const cfg = s.config || {};
    const elems = cfg.elements || [];
    const nVars = Object.keys(cfg.design_space || {}).length;
    const spanMm = Math.round(Number(cfg.half_span || 0.48) * 2000);
    const cfd = cfg.cfd || {};
    const isProtected = PROTECTED_STUDIES.has(s.file);

    // Match linked runs by study_name or filename stem
    const stem = s.file.replace(/\.json$/i, '').toLowerCase();
    const sname = String(s.study_name || '').toLowerCase();
    const linked = archiveState.runs.filter(r => {
      const rn = `${r.name} ${r.study_name || ''}`.toLowerCase();
      return (sname && rn.includes(sname)) || (stem && rn.includes(stem));
    });
    const bestDf = linked.reduce((acc, r) => (r.best_downforce_N != null && (acc == null || r.best_downforce_N > acc) ? r.best_downforce_N : acc), null);
    const linkedTxt = linked.length
      ? `${linked.length} run${linked.length > 1 ? 's' : ''}${bestDf != null ? `<div class="muted">best ${bestDf.toFixed(0)} N</div>` : ''}`
      : '<span class="muted">No runs yet</span>';

    const tr = document.createElement('tr');
    tr.innerHTML = `
      <td>
        <div class="cell-stack"><span class="cell-title">${esc(s.study_name)}</span><span class="muted">${esc(s.file)}</span></div>
      </td>
      <td>
        <div class="cell-stack">
          <span>${s.wing_type === 'front' ? 'Front wing' : 'Rear wing'}, ${elems.length} element${elems.length === 1 ? '' : 's'}</span>
          <div class="spec-chips">${elems.map(e => `<span class="spec-chip">${esc(typeof e.airfoil === 'string' ? e.airfoil : (e.airfoil?.name || ''))}</span>`).join('')}</div>
        </div>
      </td>
      <td>${spanMm} mm · ${cfg.anchor_mode || 'auto_pack'}</td>
      <td>${nVars}</td>
      <td>${cfd.velocity ?? 20} m/s · ${cfd.explore_fidelity || 'fast'} &rarr; ${cfd.verify_fidelity || 'standard'}</td>
      <td>${linkedTxt}</td>
      <td>
        <div class="toolbar-row" style="gap:4px; flex-wrap:nowrap;">
          <button class="btn btn-xs" data-act="open">Open</button>
          <button class="btn btn-xs" data-act="dup" title="Duplicate into a new custom study preset">Duplicate</button>
          <button class="btn btn-xs" data-act="sync" ${state.sshConnected ? '' : 'disabled'} title="Upload study JSON to the cluster">Send to cluster</button>
          <button class="btn btn-xs" data-act="dl" title="Download the study file">Download</button>
          ${!isProtected ? `<button class="btn btn-xs btn-danger" data-act="del" title="Delete this study file">Delete</button>` : ''}
        </div>
      </td>
    `;

    tr.querySelector('[data-act="open"]').addEventListener('click', async () => {
      switchTab('tab-designer');
      if (await switchStudy(s.file)) toast(`Loaded study "${s.study_name}"`, 'ok');
    });

    tr.querySelector('[data-act="dup"]').addEventListener('click', async () => {
      const defName = s.file.replace(/\.json$/i, '_copy.json');
      const newFile = await showPromptDialog('Duplicate study', 'File name for the copy, saved under studies/.', defName, 'Duplicate');
      if (!newFile) return;
      const cloned = cloneJson(cfg);
      cloned.study_name = newFile.replace(/\.json$/i, '');
      try {
        const res = await api('/api/studies/save', {
          method: 'POST',
          body: JSON.stringify({ filename: newFile, raw_json: JSON.stringify(cloned, null, 2), overwrite: false }),
        });
        await reloadStudiesList(res.file);
        renderStudiesArchiveTable();
        toast(`Duplicated study to studies/${res.file}`, 'ok');
      } catch (err) {
        toast(`Duplicate failed: ${err.message}`, 'err');
      }
    });

    tr.querySelector('[data-act="sync"]').addEventListener('click', async () => {
      try {
        const res = await api('/api/studies/sync-hpc', {
          method: 'POST',
          body: JSON.stringify({ filename: s.file }),
        });
        toast(`Sent to the cluster: ${res.remote}`, 'ok');
      } catch (err) {
        toast(`Sending to the cluster failed: ${err.message}`, 'err');
      }
    });

    tr.querySelector('[data-act="dl"]').addEventListener('click', () => {
      const blob = new Blob([JSON.stringify(cfg, null, 2) + '\n'], { type: 'application/json;charset=utf-8;' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = s.file;
      a.click();
      URL.revokeObjectURL(url);
    });

    tr.querySelector('[data-act="del"]')?.addEventListener('click', async () => {
      if (!await showConfirmDialog('Delete study?', `studies/${s.file} is deleted from disk. This cannot be undone.`, 'Delete')) return;
      try {
        await api(`/api/studies/${encodeURIComponent(s.file)}`, { method: 'DELETE' });
        await reloadStudiesList();
        renderStudiesArchiveTable();
        toast(`Deleted study "${s.file}"`, 'ok');
      } catch (err) {
        toast(`Delete failed: ${err.message}`, 'err');
      }
    });

    tbody.appendChild(tr);
  });
}

function renderBookmarksStrip() {
  const box = document.getElementById('bookmarks-chips');
  if (!box) return;
  const list = archiveState.bookmarks || [];
  if (!list.length) {
    box.innerHTML = '<span class="muted">None pinned yet — use "Pin current wing", or Pin on a compared design.</span>';
    return;
  }
  box.innerHTML = '';
  list.forEach(bm => {
    const chip = document.createElement('span');
    chip.className = 'bookmark-chip';
    const dfPart = bm.downforce_N != null ? ` (${Number(bm.downforce_N).toFixed(0)}N)` : '';
    chip.innerHTML = `
      <span>${esc(bm.label)}${dfPart}</span>
      <button data-act="add" title="Add to Compare Overlay">+</button>
      <button class="bm-del" data-act="del" title="Remove bookmark">&times;</button>
    `;
    chip.querySelector('[data-act="add"]').addEventListener('click', () => {
      addToCompare(bm.label, bm.params || {}, {
        study_file: bm.study_file,
        study_config: bm.study_config,
        downforce_N: bm.downforce_N,
        drag_N: bm.drag_N,
        cop_z: bm.cop_z,
        parts: bm.parts || {},
      });
      refreshCompareView();
    });
    chip.querySelector('[data-act="del"]').addEventListener('click', async () => {
      try {
        const res = await api(`/api/runs/bookmarks/${encodeURIComponent(bm.id)}`, { method: 'DELETE' });
        archiveState.bookmarks = res.bookmarks || [];
        renderBookmarksStrip();
        toast(`Removed bookmark "${bm.label}"`, 'ok');
      } catch (err) {
        toast(`Failed to remove bookmark: ${err.message}`, 'err');
      }
    });
    box.appendChild(chip);
  });
}

async function pinWingBookmark(cand) {
  const label = await showPromptDialog('Pin baseline', 'Name for this wing, for example 2026_Baseline_RW.', cand.label || 'Baseline wing', 'Pin');
  if (!label) return;
  try {
    const res = await api('/api/runs/bookmarks', {
      method: 'POST',
      body: JSON.stringify({
        label,
        study_file: cand.study_file || (state.currentStudy ? state.currentStudy.file : 'rear_wing_3elem.json'),
        study_config: cand.study_config || null,
        params: cand.params || {},
        downforce_N: cand.downforce_N ?? null,
        drag_N: cand.drag_N ?? null,
        cop_z: cand.cop_z ?? null,
        parts: cand.parts || {},
      }),
    });
    archiveState.bookmarks = res.bookmarks || [];
    renderBookmarksStrip();
    toast(`Pinned baseline bookmark "${label}"`, 'ok');
  } catch (err) {
    toast(`Bookmark failed: ${err.message}`, 'err');
  }
}

function bindArchiveControls() {
  document.querySelectorAll('#archive-view-switcher .seg-btn').forEach(btn => {
    btn.addEventListener('click', () => switchArchivePane(btn.dataset.apane));
  });

  document.getElementById('btn-refresh-archive')?.addEventListener('click', refreshArchiveDashboard);
  document.getElementById('btn-archive-open-json')?.addEventListener('click', () => toggleJsonDrawer(true));

  document.getElementById('archive-search-input')?.addEventListener('input', (e) => {
    archiveState.searchRuns = e.target.value;
    renderRunsArchiveTable();
  });

  document.getElementById('studies-search-input')?.addEventListener('input', (e) => {
    archiveState.searchStudies = e.target.value;
    renderStudiesArchiveTable();
  });

  document.querySelectorAll('#archive-filter-group .filter-pill').forEach(pill => {
    pill.addEventListener('click', () => {
      archiveState.filter = pill.dataset.filter;
      document.querySelectorAll('#archive-filter-group .filter-pill').forEach(p => p.classList.toggle('active', p === pill));
      renderRunsArchiveTable();
    });
  });

  document.getElementById('btn-pin-designer-bookmark')?.addEventListener('click', () => {
    if (!state.currentStudy || !state.draftConfig) return;
    pinWingBookmark({
      label: `${state.draftConfig.study_name || 'Wing'} (${state.attitude})`,
      study_file: state.currentStudy.file,
      study_config: cloneJson(state.draftConfig),
      params: buildLiveParamsFromDraft(state.draftConfig, state.gurneyHeightMm),
    });
  });
}
