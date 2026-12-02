/**
 * Pro Studio UX enhancements (Phase A + Report Export):
 *  - Dark / Light ("Design Report") theme toggle persisted in localStorage
 *  - Draggable split-pane resizers + 1-click inspector collapse/restore
 *  - Live HPC Activity Ticker pill in the top navbar
 *  - Ctrl+K / Cmd+K Command Palette (tabs, studies, trials, actions)
 *  - 1-Click Printable FSAE Aero Design Report exporter (HTML / Print-to-PDF)
 */

const studioUX = {
  theme: 'dark',
  cmdkActiveIdx: 0,
  cmdkFiltered: [],

  init() {
    this._initTheme();
    this._initSplitResizers();
    this._initCommandPalette();
    document.getElementById('nav-hpc-ticker')?.addEventListener('click', () => {
      if (typeof switchTab === 'function') switchTab('tab-pareto');
    });
    document.getElementById('btn-export-aero-report')?.addEventListener('click', () => {
      if (typeof state !== 'undefined' && state.pareto) {
        exportAeroDesignReport(state.pareto);
      }
    });
  },

  // -------------------- DARK / LIGHT REPORT THEME --------------------
  _initTheme() {
    const saved = localStorage.getItem('rapidwing_theme') || 'dark';
    this.applyTheme(saved, false);
    document.getElementById('btn-theme-toggle')?.addEventListener('click', () => {
      this.applyTheme(this.theme === 'dark' ? 'light' : 'dark', true);
    });
  },

  applyTheme(mode, notify = false) {
    this.theme = mode === 'light' ? 'light' : 'dark';
    const isLight = this.theme === 'light';
    document.body.classList.toggle('light-theme', isLight);
    document.body.classList.toggle('dark-theme', !isLight);
    localStorage.setItem('rapidwing_theme', this.theme);

    const sun = document.getElementById('icon-theme-sun');
    const moon = document.getElementById('icon-theme-moon');
    if (sun) sun.style.display = isLight ? 'none' : '';
    if (moon) moon.style.display = isLight ? '' : 'none';

    // Sync Three.js viewers & charts
    if (typeof state !== 'undefined') {
      if (state.viewer3d && state.viewer3d.setTheme) state.viewer3d.setTheme(isLight);
      if (state.cfdSetup && state.cfdSetup.viewer && state.cfdSetup.viewer.setTheme) {
        state.cfdSetup.viewer.setTheme(isLight);
      }
      if (state.pareto && state.pareto.runData) {
        state.pareto.render();
      }
      if (state.lastPreview && typeof renderWing2DSVG === 'function') {
        renderWing2DSVG(document.getElementById('svg-2d-canvas'), state.lastPreview);
      }
    }
    if (notify && typeof toast === 'function') {
      toast(isLight ? 'Switched to Light Report Theme' : 'Switched to Dark Aero Theme', 'ok');
    }
  },

  // -------------------- DRAGGABLE SPLIT PANES & COLLAPSE --------------------
  _initSplitResizers() {
    document.querySelectorAll('.split-resizer').forEach(handle => {
      const splitId = handle.dataset.split;
      const splitEl = document.getElementById(splitId);
      if (!splitEl) return;

      const savedPct = localStorage.getItem(`rapidwing_split_${splitId}`);
      if (savedPct) splitEl.style.setProperty('--split-left', savedPct);

      let dragging = false;
      const onMove = (e) => {
        if (!dragging) return;
        const rect = splitEl.getBoundingClientRect();
        const x = e.clientX - rect.left;
        const pct = Math.min(78, Math.max(32, (x / rect.width) * 100));
        splitEl.style.setProperty('--split-left', `${pct.toFixed(1)}%`);
        this._resizeViewers();
      };
      const onUp = () => {
        if (!dragging) return;
        dragging = false;
        handle.classList.remove('dragging');
        document.body.style.cursor = '';
        const cur = splitEl.style.getPropertyValue('--split-left');
        if (cur) localStorage.setItem(`rapidwing_split_${splitId}`, cur);
        this._resizeViewers();
      };

      handle.addEventListener('mousedown', (e) => {
        e.preventDefault();
        dragging = true;
        handle.classList.add('dragging');
        document.body.style.cursor = 'col-resize';
      });
      handle.addEventListener('dblclick', () => {
        splitEl.style.setProperty('--split-left', '58%');
        localStorage.removeItem(`rapidwing_split_${splitId}`);
        this._resizeViewers();
      });
      window.addEventListener('mousemove', onMove);
      window.addEventListener('mouseup', onUp);
    });

    document.querySelectorAll('[data-collapse-split]').forEach(btn => {
      btn.addEventListener('click', () => {
        const splitEl = document.getElementById(btn.dataset.collapseSplit);
        if (splitEl) {
          splitEl.classList.add('inspector-collapsed');
          setTimeout(() => this._resizeViewers(), 40);
        }
      });
    });

    document.querySelectorAll('[data-restore-split]').forEach(btn => {
      btn.addEventListener('click', () => {
        const splitEl = document.getElementById(btn.dataset.restoreSplit);
        if (splitEl) {
          splitEl.classList.remove('inspector-collapsed');
          setTimeout(() => this._resizeViewers(), 40);
        }
      });
    });
  },

  _resizeViewers() {
    if (typeof state === 'undefined') return;
    if (state.viewer3d && state.viewer3d.resize) state.viewer3d.resize();
    if (state.cfdSetup && state.cfdSetup.viewer && state.cfdSetup.viewer.resize) {
      state.cfdSetup.viewer.resize();
    }
  },

  // -------------------- LIVE NAVBAR HPC TICKER --------------------
  updateHpcTicker({ runData, slurmJobs } = {}) {
    const btn = document.getElementById('nav-hpc-ticker');
    const txt = document.getElementById('nav-hpc-ticker-text');
    if (!btn || !txt) return;

    const activeJobs = Array.isArray(slurmJobs) ? slurmJobs.length : 0;
    const trials = (runData && Array.isArray(runData.trials)) ? runData.trials : [];
    const feas = trials.filter(t => t.feasible && t.downforce_N != null);
    const runningTrials = trials.filter(t => t.state === 'RUNNING').length;
    const k = (typeof state !== 'undefined' && state.pareto) ? state.pareto.lapK : 2.0;

    let bestJ = null;
    for (const t of feas) {
      const j = t.downforce_N - k * t.drag_N;
      if (bestJ === null || j > bestJ) bestJ = j;
    }

    if (activeJobs > 0 || runningTrials > 0) {
      const nRun = Math.max(activeJobs, runningTrials);
      const prog = trials.length ? ` · ${feas.length}/${trials.length}` : '';
      const jStr = bestJ !== null ? ` · Best J ${bestJ.toFixed(1)}` : '';
      txt.textContent = `${nRun} running`;
      btn.title = `HPC Active: ${nRun} running${prog}${jStr} — click to inspect`;
      btn.classList.add('visible');
    } else if (feas.length > 0 && bestJ !== null) {
      txt.textContent = `J ${bestJ.toFixed(1)}`;
      btn.title = `${feas.length} feasible trials · Best J ${bestJ.toFixed(1)} — click to inspect`;
      btn.classList.add('visible');
    } else {
      btn.classList.remove('visible');
    }
  },

  // -------------------- CTRL+K COMMAND PALETTE --------------------
  _initCommandPalette() {
    const modal = document.getElementById('cmdk-modal');
    const input = document.getElementById('cmdk-input');
    if (!modal || !input) return;

    const open = () => {
      modal.classList.add('open');
      input.value = '';
      this.cmdkActiveIdx = 0;
      this._renderCmdk('');
      setTimeout(() => input.focus(), 10);
    };
    const close = () => modal.classList.remove('open');

    document.getElementById('btn-open-cmdk')?.addEventListener('click', open);
    modal.addEventListener('click', (e) => { if (e.target === modal) close(); });

    document.addEventListener('keydown', (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        if (modal.classList.contains('open')) close();
        else open();
      } else if (e.key === 'Escape' && modal.classList.contains('open')) {
        close();
      }
    });

    input.addEventListener('input', () => {
      this.cmdkActiveIdx = 0;
      this._renderCmdk(input.value.trim());
    });

    input.addEventListener('keydown', (e) => {
      if (e.key === 'ArrowDown') {
        e.preventDefault();
        this.cmdkActiveIdx = Math.min(this.cmdkFiltered.length - 1, this.cmdkActiveIdx + 1);
        this._syncCmdkActive();
      } else if (e.key === 'ArrowUp') {
        e.preventDefault();
        this.cmdkActiveIdx = Math.max(0, this.cmdkActiveIdx - 1);
        this._syncCmdkActive();
      } else if (e.key === 'Enter') {
        e.preventDefault();
        const item = this.cmdkFiltered[this.cmdkActiveIdx];
        if (item) {
          close();
          item.run();
        }
      }
    });
  },

  _buildCmdkItems() {
    const items = [
      { label: 'Go to Wing Designer', cat: 'Tab', run: () => switchTab('tab-designer') },
      { label: 'Go to CFD Setup (RapidFOAM)', cat: 'Tab', run: () => switchTab('tab-cfd') },
      { label: 'Go to Optimization & Launcher', cat: 'Tab', run: () => switchTab('tab-launcher') },
      { label: 'Go to Pareto & Sweeps Explorer', cat: 'Tab', run: () => switchTab('tab-pareto') },
      { label: 'Go to Archive & Compare', cat: 'Tab', run: () => switchTab('tab-compare') },
      { label: 'Toggle Dark / Light Report Theme', cat: 'Action', run: () => this.applyTheme(this.theme === 'dark' ? 'light' : 'dark', true) },
      { label: 'Open Realtime Study JSON Drawer', cat: 'Action', run: () => toggleJsonDrawer() },
      { label: 'Save Active Study Preset', cat: 'Action', run: () => saveDraftStudy() },
      { label: 'Refresh RapidFOAM Mesh & Layer Plan', cat: 'CFD', run: () => { switchTab('tab-cfd'); state.cfdSetup?.refreshPlan(true); } },
      { label: 'Export FSAE Aero Design Report (HTML/PDF)', cat: 'Report', run: () => state.pareto && exportAeroDesignReport(state.pareto) },
      { label: 'Check Design Space Bounds (128 Sobol)', cat: 'Optimize', run: () => { switchTab('tab-launcher'); document.getElementById('btn-check-feasibility')?.click(); } },
      { label: 'Open Cluster SSH Connection Dialog', cat: 'HPC', run: () => document.getElementById('btn-open-ssh')?.click() },
    ];

    if (typeof state !== 'undefined' && Array.isArray(state.studies)) {
      for (const s of state.studies) {
        items.push({
          label: `Load Study: ${s.study_name} (${s.file})`,
          cat: 'Study',
          run: () => {
            const sel = document.getElementById('study-preset-select');
            if (sel) sel.value = s.file;
            loadStudyPreset(s.file);
            toast(`Loaded ${s.study_name}`, 'ok');
          },
        });
      }
    }

    const trials = (typeof state !== 'undefined' && state.pareto?.runData?.trials) || [];
    for (const t of trials.slice(0, 80)) {
      const dfStr = t.downforce_N != null ? `${t.downforce_N.toFixed(1)} N / ${t.drag_N.toFixed(1)} N` : t.state;
      items.push({
        label: `Inspect Trial #${t.trial_id} (${dfStr})`,
        cat: 'Trial',
        run: () => {
          switchTab('tab-pareto');
          state.pareto?.selectTrialById(t.trial_id);
        },
      });
    }
    return items;
  },

  _renderCmdk(query) {
    const list = document.getElementById('cmdk-list');
    if (!list) return;
    const q = query.toLowerCase();
    const all = this._buildCmdkItems();
    this.cmdkFiltered = q
      ? all.filter(it => it.label.toLowerCase().includes(q) || it.cat.toLowerCase().includes(q))
      : all.slice(0, 14);

    if (!this.cmdkFiltered.length) {
      list.innerHTML = '<div class="muted" style="padding:14px; text-align:center;">No matching commands or trials</div>';
      return;
    }

    list.innerHTML = '';
    this.cmdkFiltered.slice(0, 20).forEach((item, idx) => {
      const row = document.createElement('div');
      row.className = `cmdk-item${idx === this.cmdkActiveIdx ? ' active' : ''}`;
      row.innerHTML = `<span>${item.label}</span><span class="cmdk-item-cat">${item.cat}</span>`;
      row.addEventListener('click', () => {
        document.getElementById('cmdk-modal')?.classList.remove('open');
        item.run();
      });
      list.appendChild(row);
    });
  },

  _syncCmdkActive() {
    document.querySelectorAll('#cmdk-list .cmdk-item').forEach((el, idx) => {
      el.classList.toggle('active', idx === this.cmdkActiveIdx);
      if (idx === this.cmdkActiveIdx) el.scrollIntoView({ block: 'nearest' });
    });
  },
};

/**
 * Generate a clean, print-ready FSAE Aero Design Report in a new browser tab.
 */
function exportAeroDesignReport(pareto) {
  const data = pareto && pareto.runData;
  if (!data || !Array.isArray(data.trials) || !data.trials.length) {
    if (typeof toast === 'function') toast('Load a run with completed trials first', 'err');
    return;
  }

  const k = pareto.lapK || 2.0;
  const trials = data.trials;
  const feas = trials.filter(t => t.feasible && t.downforce_N != null && t.drag_N != null);
  if (!feas.length) {
    if (typeof toast === 'function') toast('No feasible CFD trials available for report', 'err');
    return;
  }

  const paretoSet = new Set(data.pareto_ids || []);
  const scored = feas.map(t => ({
    ...t,
    ld: t.drag_N > 0 ? t.downforce_N / t.drag_N : 0,
    j: t.downforce_N - k * t.drag_N,
    isPareto: paretoSet.has(t.trial_id),
  }));

  const maxDf = [...scored].sort((a, b) => b.downforce_N - a.downforce_N)[0];
  const minDr = [...scored].sort((a, b) => a.drag_N - b.drag_N)[0];
  const bestLd = [...scored].sort((a, b) => b.ld - a.ld)[0];
  const bestJ = [...scored].sort((a, b) => b.j - a.j)[0];

  const paretoRows = scored.filter(t => t.isPareto).sort((a, b) => b.downforce_N - a.downforce_N);
  const topRows = paretoRows.length ? paretoRows : [...scored].sort((a, b) => b.j - a.j).slice(0, 10);

  // Build inline Pareto SVG
  const drMin = Math.min(...scored.map(t => t.drag_N)) * 0.95;
  const drMax = Math.max(...scored.map(t => t.drag_N)) * 1.05;
  const dfMin = Math.min(...scored.map(t => t.downforce_N)) * 0.95;
  const dfMax = Math.max(...scored.map(t => t.downforce_N)) * 1.04;
  const W = 720, H = 280, padL = 54, padR = 20, padT = 18, padB = 38;
  const sx = (v) => padL + ((v - drMin) / Math.max(1e-6, drMax - drMin)) * (W - padL - padR);
  const sy = (v) => H - padB - ((v - dfMin) / Math.max(1e-6, dfMax - dfMin)) * (H - padT - padB);

  const pLinePts = paretoRows
    .slice()
    .sort((a, b) => a.drag_N - b.drag_N)
    .map(t => `${sx(t.drag_N).toFixed(1)},${sy(t.downforce_N).toFixed(1)}`)
    .join(' ');

  const svgDots = scored.map(t => {
    const cx = sx(t.drag_N).toFixed(1);
    const cy = sy(t.downforce_N).toFixed(1);
    if (t.trial_id === bestJ.trial_id) {
      return `<circle cx="${cx}" cy="${cy}" r="6" fill="#059669" stroke="#064e3b" stroke-width="1.5"/><text x="${+cx + 8}" y="${+cy - 4}" font-size="10" font-weight="700" fill="#065f46">T${t.trial_id} Best J</text>`;
    }
    if (t.isPareto) {
      return `<circle cx="${cx}" cy="${cy}" r="4.5" fill="#2563eb" stroke="#1e3a8a" stroke-width="1"/>`;
    }
    return `<circle cx="${cx}" cy="${cy}" r="3" fill="#94a3b8" opacity="0.65"/>`;
  }).join('');

  // Signed correlations for report
  const paramKeys = Object.keys(feas[0].params || {}).sort();
  const corrRows = paramKeys.map(pk => {
    const xs = scored.map(t => Number((t.params || {})[pk]));
    const rOf = (ys) => {
      const mx = xs.reduce((a, b) => a + b, 0) / xs.length;
      const my = ys.reduce((a, b) => a + b, 0) / ys.length;
      let num = 0, dx2 = 0, dy2 = 0;
      for (let i = 0; i < xs.length; i++) {
        const dx = xs[i] - mx, dy = ys[i] - my;
        num += dx * dy; dx2 += dx * dx; dy2 += dy * dy;
      }
      return (dx2 > 0 && dy2 > 0) ? num / Math.sqrt(dx2 * dy2) : 0;
    };
    return {
      key: pk,
      rDF: rOf(scored.map(t => t.downforce_N)),
      rDr: rOf(scored.map(t => t.drag_N)),
      rLD: rOf(scored.map(t => t.ld)),
      rJ: rOf(scored.map(t => t.j)),
    };
  }).sort((a, b) => Math.abs(b.rJ) - Math.abs(a.rJ));

  const fmtR = (r) => `<span style="color:${r >= 0.25 ? '#059669' : (r <= -0.25 ? '#dc2626' : '#475569')}; font-weight:${Math.abs(r) >= 0.35 ? '700' : '400'};">${r >= 0 ? '+' : ''}${r.toFixed(2)}</span>`;

  const html = `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>RapidWing Aero Design Report — ${data.name || 'Study'}</title>
<style>
  body { font-family: 'Inter', -apple-system, BlinkMacSystemFont, sans-serif; color: #0f172a; margin: 0; padding: 28px 36px; background: #fff; line-height: 1.45; }
  .header { display: flex; justify-content: space-between; align-items: flex-end; border-bottom: 2px solid #0f172a; padding-bottom: 12px; margin-bottom: 18px; }
  h1 { margin: 0; font-size: 20px; letter-spacing: -0.02em; }
  .sub { color: #475569; font-size: 12px; margin-top: 3px; }
  .btn-print { padding: 7px 14px; background: #2563eb; color: #fff; border: none; border-radius: 5px; font-weight: 600; cursor: pointer; font-size: 12px; }
  .kpi-grid { display: grid; grid-template-columns: repeat(4, 1fr); gap: 10px; margin-bottom: 18px; }
  .kpi { border: 1px solid #cbd5e1; border-radius: 6px; padding: 10px 12px; background: #f8fafc; }
  .kpi-label { font-size: 10px; text-transform: uppercase; letter-spacing: 0.05em; color: #64748b; }
  .kpi-val { font-size: 18px; font-weight: 700; font-family: monospace; margin-top: 2px; }
  .kpi-sub { font-size: 11px; color: #475569; }
  h2 { font-size: 14px; text-transform: uppercase; letter-spacing: 0.04em; color: #1e293b; border-bottom: 1px solid #e2e8f0; padding-bottom: 4px; margin: 20px 0 10px; }
  table { width: 100%; border-collapse: collapse; font-size: 11.5px; margin-bottom: 14px; }
  th, td { border-bottom: 1px solid #e2e8f0; padding: 5px 8px; text-align: left; }
  th { background: #f1f5f9; font-weight: 600; font-size: 10.5px; text-transform: uppercase; color: #334155; }
  td.num, th.num { text-align: right; font-family: monospace; }
  .chart-box { border: 1px solid #e2e8f0; border-radius: 6px; padding: 10px; background: #fafafa; }
  @media print { .btn-print { display: none; } body { padding: 12px; } }
</style>
</head>
<body>
  <div class="header">
    <div>
      <h1>RapidWing Aerodynamic Optimization Report</h1>
      <div class="sub">Run: <strong>${data.name || 'Study'}</strong> · Generated ${new Date().toLocaleString()} · Feasible: ${feas.length} / ${trials.length} · Pareto Front: ${paretoRows.length} · Lap-Time k = ${k.toFixed(1)}</div>
    </div>
    <button class="btn-print" onclick="window.print()">Print / Save PDF</button>
  </div>

  <div class="kpi-grid">
    <div class="kpi"><div class="kpi-label">Peak Downforce</div><div class="kpi-val">${maxDf.downforce_N.toFixed(1)} N</div><div class="kpi-sub">Trial #${maxDf.trial_id} · Drag ${maxDf.drag_N.toFixed(1)} N</div></div>
    <div class="kpi"><div class="kpi-label">Minimum Drag</div><div class="kpi-val">${minDr.drag_N.toFixed(1)} N</div><div class="kpi-sub">Trial #${minDr.trial_id} · DF ${minDr.downforce_N.toFixed(1)} N</div></div>
    <div class="kpi"><div class="kpi-label">Peak Efficiency (L/D)</div><div class="kpi-val">${bestLd.ld.toFixed(2)}</div><div class="kpi-sub">Trial #${bestLd.trial_id} · ${bestLd.downforce_N.toFixed(1)} / ${bestLd.drag_N.toFixed(1)} N</div></div>
    <div class="kpi"><div class="kpi-label">Best Lap-Time J (k=${k.toFixed(1)})</div><div class="kpi-val" style="color:#059669;">${bestJ.j.toFixed(1)}</div><div class="kpi-sub">Trial #${bestJ.trial_id} · ${bestJ.downforce_N.toFixed(1)} N / L/D ${bestJ.ld.toFixed(2)}</div></div>
  </div>

  <h2>Pareto Frontier (Downforce vs. Drag)</h2>
  <div class="chart-box">
    <svg viewBox="0 0 ${W} ${H}" width="100%" height="260">
      <line x1="${padL}" y1="${H - padB}" x2="${W - padR}" y2="${H - padB}" stroke="#94a3b8"/>
      <line x1="${padL}" y1="${padT}" x2="${padL}" y2="${H - padB}" stroke="#94a3b8"/>
      <polyline fill="none" stroke="#2563eb" stroke-width="2" points="${pLinePts}"/>
      ${svgDots}
      <text x="${(padL + W - padR) / 2}" y="${H - 8}" text-anchor="middle" font-size="11" fill="#334155">Drag (N) [${drMin.toFixed(0)} – ${drMax.toFixed(0)} N]</text>
      <text x="16" y="${(padT + H - padB) / 2}" text-anchor="middle" font-size="11" fill="#334155" transform="rotate(-90 16 ${(padT + H - padB) / 2})">Downforce (N) [${dfMin.toFixed(0)} – ${dfMax.toFixed(0)} N]</text>
    </svg>
  </div>

  <h2>Non-Dominated Pareto Designs (${topRows.length})</h2>
  <table>
    <thead><tr><th>Trial</th><th class="num">DF (N)</th><th class="num">Drag (N)</th><th class="num">L/D</th><th class="num">J</th><th class="num">Drift %</th><th>Design Parameters</th></tr></thead>
    <tbody>
      ${topRows.map(t => {
        const ps = Object.entries(t.params || {}).map(([pk, pv]) => `${pk}=${Number(pv).toPrecision(4)}`).join(', ');
        return `<tr><td><strong>#${t.trial_id}</strong></td><td class="num">${t.downforce_N.toFixed(1)}</td><td class="num">${t.drag_N.toFixed(1)}</td><td class="num">${t.ld.toFixed(2)}</td><td class="num"><strong>${t.j.toFixed(1)}</strong></td><td class="num">${t.downforce_drift_pct != null ? t.downforce_drift_pct.toFixed(2) : '—'}</td><td style="font-family:monospace;font-size:10px;">${ps}</td></tr>`;
      }).join('')}
    </tbody>
  </table>

  <h2>Signed Parameter Sensitivity (Pearson r across ${feas.length} feasible trials)</h2>
  <table>
    <thead><tr><th>Parameter</th><th class="num">r(Downforce)</th><th class="num">r(Drag)</th><th class="num">r(L/D)</th><th class="num">r(Lap-Time J)</th></tr></thead>
    <tbody>
      ${corrRows.map(c => `<tr><td style="font-family:monospace;">${c.key}</td><td class="num">${fmtR(c.rDF)}</td><td class="num">${fmtR(c.rDr)}</td><td class="num">${fmtR(c.rLD)}</td><td class="num">${fmtR(c.rJ)}</td></tr>`).join('')}
    </tbody>
  </table>
</body>
</html>`;

  const w = window.open('', '_blank');
  if (w) {
    w.document.open();
    w.document.write(html);
    w.document.close();
  } else {
    // Fallback download if popup blocked
    const blob = new Blob([html], { type: 'text/html;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `${data.name || 'rapidwing'}_aero_report.html`;
    a.click();
    URL.revokeObjectURL(url);
  }
  if (typeof toast === 'function') toast('Aero Design Report generated', 'ok');
}
