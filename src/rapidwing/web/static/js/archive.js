/**
 * Tab 4: Archive & Compare Controller (Runs Archive + Study Presets + Pinned Bookmarks).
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
  if (!ts) return 'Remote HPC';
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
  if (btn) btn.textContent = `Compare Overlay (${state.compareList.length}/4)`;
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
    `${s.local_runs ?? 0} Local · ${s.hpc_runs ?? 0} HPC`;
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
    ldSub.textContent = 'Peak Lift-to-Drag ratio';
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
    tbody.innerHTML = `<tr><td colspan="7" class="muted" style="text-align:center; padding:20px;">No runs match this filter. Launch a 1D Sweep or Optimization in Optimization (Tab 3), or connect Cluster SSH to browse HPC runs.</td></tr>`;
    return;
  }

  const kindLabel = k => (k === 'study' ? 'OPT' : (k === 'sweep' ? 'SWEEP' : 'CASE'));
  const statusBadge = st => {
    if (st === 'completed') return '<span class="badge badge-valid">COMPLETED</span>';
    if (st === 'solving') return '<span class="badge badge-warn">SOLVING</span>';
    if (st === 'remote') return '<span class="badge badge-info">HPC REMOTE</span>';
    if (st === 'failed') return '<span class="badge badge-invalid">FAILED</span>';
    return '<span class="badge badge-info">GENERATED</span>';
  };

  tbody.innerHTML = '';
  filtered.forEach(r => {
    const tr = document.createElement('tr');
    const trialsTxt = r.total_trials != null
      ? `${r.feasible_trials ?? 0} / ${r.total_trials} valid${r.pareto_count ? ` (${r.pareto_count} Pareto)` : ''}`
      : 'Open or Pull to inspect';
    const aeroTxt = r.best_downforce_N != null
      ? `<span style="color:var(--accent-cyan);">DF ${r.best_downforce_N.toFixed(1)} N</span> · <span style="color:#f472b6;">D ${r.min_drag_N != null ? r.min_drag_N.toFixed(1) : '--'} N</span> · <span style="color:var(--accent-success);">L/D ${r.best_ld_ratio != null ? r.best_ld_ratio.toFixed(2) : '--'}</span>`
      : '<span class="muted">—</span>';

    tr.innerHTML = `
      <td>
        <strong>${r.name}</strong>
        <span class="badge badge-info" style="margin-left:5px;">${kindLabel(r.kind)}</span>
      </td>
      <td><span class="badge ${r.source === 'hpc' ? 'badge-warn' : 'badge-valid'}">${r.source.toUpperCase()}</span></td>
      <td>${statusBadge(r.status)}</td>
      <td>${trialsTxt}</td>
      <td>${aeroTxt}</td>
      <td class="muted">${fmtTimeAgo(r.modified_at)}</td>
      <td>
        <div class="toolbar-row" style="gap:4px; flex-wrap:nowrap;">
          ${r.kind !== 'case' ? `<button class="btn btn-xs btn-primary" data-act="open" title="Open in Tab 3 Pareto & Sweeps">Open</button>` : ''}
          ${r.winner ? `<button class="btn btn-xs" data-act="compare" title="Add winning wing to Compare Overlay">+ Compare</button>` : ''}
          ${r.winner ? `<button class="btn btn-xs" data-act="load" title="Load winning wing into Tab 1 Wing Builder">Load</button>` : ''}
          ${r.source === 'hpc' ? `<button class="btn btn-xs btn-secondary" data-act="pull" title="Download results to local runs/ for offline browsing">Pull Local</button>` : ''}
          ${r.source === 'local' ? `<button class="btn btn-xs btn-danger" data-act="delete" title="Delete local run directory">&times;</button>` : ''}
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
      toast(`Loaded winner from "${r.name}" into Wing Builder`, 'ok');
    });

    tr.querySelector('[data-act="pull"]')?.addEventListener('click', async (e) => {
      const btn = e.currentTarget;
      btn.disabled = true;
      btn.textContent = 'Pulling...';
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
        btn.textContent = 'Pull Local';
      }
    });

    tr.querySelector('[data-act="delete"]')?.addEventListener('click', async () => {
      if (!window.confirm(`Permanently delete local run folder "runs/${r.name}"?`)) return;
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
    tbody.innerHTML = `<tr><td colspan="7" class="muted" style="text-align:center; padding:18px;">No study presets found.</td></tr>`;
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
      ? `<span class="badge badge-valid">${linked.length} run${linked.length > 1 ? 's' : ''}${bestDf != null ? ` · ${bestDf.toFixed(0)} N` : ''}</span>`
      : '<span class="muted">No runs yet</span>';

    const tr = document.createElement('tr');
    tr.innerHTML = `
      <td>
        <strong>${s.study_name}</strong>
        <div class="muted" style="font-size:10.5px;">${s.file}</div>
      </td>
      <td>
        <span class="badge ${s.wing_type === 'front' ? 'badge-warn' : 'badge-info'}">${String(s.wing_type || 'rear').toUpperCase()}</span>
        <span style="margin-left:5px;">${elems.length} elem (${elems.map(e => typeof e.airfoil === 'string' ? e.airfoil : (e.airfoil?.name || '')).join('/')})</span>
      </td>
      <td>${spanMm} mm · ${cfg.anchor_mode || 'auto_pack'}</td>
      <td>${nVars} vars</td>
      <td>${cfd.velocity ?? 20} m/s · ${cfd.explore_fidelity || 'fast'} &rarr; ${cfd.verify_fidelity || 'standard'}</td>
      <td>${linkedTxt}</td>
      <td>
        <div class="toolbar-row" style="gap:4px; flex-wrap:nowrap;">
          <button class="btn btn-xs btn-primary" data-act="open">Designer</button>
          <button class="btn btn-xs" data-act="dup" title="Duplicate into a new custom study preset">Duplicate</button>
          <button class="btn btn-xs" data-act="sync" ${state.sshConnected ? '' : 'disabled'} title="Upload study JSON to HPC cluster">Sync HPC</button>
          <button class="btn btn-xs" data-act="dl" title="Download study .json">DL</button>
          ${!isProtected ? `<button class="btn btn-xs btn-danger" data-act="del" title="Delete custom study">&times;</button>` : ''}
        </div>
      </td>
    `;

    tr.querySelector('[data-act="open"]').addEventListener('click', () => {
      document.getElementById('study-preset-select').value = s.file;
      loadStudyPreset(s.file);
      switchTab('tab-designer');
      toast(`Loaded study "${s.study_name}"`, 'ok');
    });

    tr.querySelector('[data-act="dup"]').addEventListener('click', async () => {
      const defName = s.file.replace(/\.json$/i, '_copy.json');
      const newFile = window.prompt('Save duplicate study as filename (.json):', defName);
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
        toast(`Duplicated study -> studies/${res.file}`, 'ok');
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
        toast(`Synced to HPC: ${res.remote}`, 'ok');
      } catch (err) {
        toast(`HPC sync failed: ${err.message}`, 'err');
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
      if (!window.confirm(`Delete custom study "${s.file}"?`)) return;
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
    box.innerHTML = '<span class="muted">None pinned yet — click "+ Pin Current Wing" or Pin any compared candidate.</span>';
    return;
  }
  box.innerHTML = '';
  list.forEach(bm => {
    const chip = document.createElement('span');
    chip.className = 'bookmark-chip';
    const dfPart = bm.downforce_N != null ? ` (${Number(bm.downforce_N).toFixed(0)}N)` : '';
    chip.innerHTML = `
      <span>★ ${bm.label}${dfPart}</span>
      <button data-act="add" title="Add to Compare Overlay">+</button>
      <button class="bm-del" data-act="del" title="Remove bookmark">&times;</button>
    `;
    chip.querySelector('[data-act="add"]').addEventListener('click', () => {
      addToCompare(`★ ${bm.label}`, bm.params || {}, {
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
  const label = window.prompt('Bookmark label (e.g. 2026_Baseline_RW):', cand.label || 'Baseline Wing');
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
