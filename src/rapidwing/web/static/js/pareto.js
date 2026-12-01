/**
 * Tab 3: Interactive Pareto Frontier, 1D Sweep Curves, 4-Mode Secondary Telemetry
 * (Per-Element Split, Hypervolume, Param Sensitivity, Trial CFD Forces & Residuals),
 * Live Run Progress Bar, and Filterable/Sortable Trials Table.
 */

class ParetoExplorer {
  constructor(onSelectTrial) {
    this.onSelectTrial = onSelectTrial;
    this.mainChart = null;
    this.secondaryChart = null;
    this.runData = null;
    this.viewMode = 'pareto';       // 'pareto' | 'sweep'
    this.secondaryMode = 'parts';   // 'parts' | 'hv' | 'sensitivity' | 'cfd'
    this.sensParam = null;
    this.sensMetric = 'downforce_N'; // 'downforce_N' | 'ld_ratio'
    this.cfdSubMode = 'forces';     // 'forces' | 'residuals'
    this.trialTelemetry = null;     // per-iteration telemetry for clicked trial
    this.selectedTrialId = null;
    this.trialFilter = 'all';       // 'all' | 'pareto' | 'feasible' | 'verify' | 'failed'
    this.sortCol = 'trial_id';
    this.sortDir = 'asc';
    this.lapK = 2.0;
    this._bindControls();
  }

  _bindControls() {
    document.querySelectorAll('#secondary-mode-group .seg-btn').forEach(btn => {
      btn.addEventListener('click', () => this.setSecondaryMode(btn.dataset.smode));
    });
    document.getElementById('sens-param-select')?.addEventListener('change', (e) => {
      this.sensParam = e.target.value;
      this._renderSecondary();
    });
    document.querySelectorAll('#sens-metric-group .seg-btn').forEach(btn => {
      btn.addEventListener('click', () => {
        this.sensMetric = btn.dataset.smetric;
        document.querySelectorAll('#sens-metric-group .seg-btn').forEach(b => b.classList.toggle('active', b === btn));
        this._renderSecondary();
      });
    });
    document.querySelectorAll('#cfd-submode-group .seg-btn').forEach(btn => {
      btn.addEventListener('click', () => {
        this.cfdSubMode = btn.dataset.cfdmode;
        document.querySelectorAll('#cfd-submode-group .seg-btn').forEach(b => b.classList.toggle('active', b === btn));
        this._renderSecondary();
      });
    });
    document.querySelectorAll('#trials-filter-group .filter-pill').forEach(pill => {
      pill.addEventListener('click', () => {
        this.trialFilter = pill.dataset.tfilter;
        document.querySelectorAll('#trials-filter-group .filter-pill').forEach(p => p.classList.toggle('active', p === pill));
        this.render();
      });
    });
    document.querySelectorAll('#tab-pareto .sortable-th').forEach(th => {
      th.addEventListener('click', () => {
        const col = th.dataset.sort;
        if (this.sortCol === col) {
          this.sortDir = this.sortDir === 'desc' ? 'asc' : 'desc';
        } else {
          this.sortCol = col;
          this.sortDir = col === 'trial_id' || col === 'drag_N' || col === 'downforce_drift_pct' ? 'asc' : 'desc';
        }
        this._syncSortHeaders();
        this.render();
      });
    });
  }

  _syncSortHeaders() {
    document.querySelectorAll('#tab-pareto .sortable-th').forEach(th => {
      th.classList.remove('sort-asc', 'sort-desc');
      if (th.dataset.sort === this.sortCol) {
        th.classList.add(this.sortDir === 'asc' ? 'sort-asc' : 'sort-desc');
      }
    });
  }

  setRunData(data) {
    this.runData = data;
    this.trialTelemetry = null;
    this.viewMode = data && data.kind === 'sweep' ? 'sweep' : 'pareto';
    if (this.secondaryMode !== 'cfd') {
      this.secondaryMode = (data && data.kind === 'sweep')
        ? 'parts'
        : (data && data.hv_trace && data.hv_trace.length >= 2 ? 'hv' : 'parts');
    }
    this._populateSensitivityParams();
    this._syncToggleButtons();
    this._syncSecondaryButtons();
    this._syncSortHeaders();
    this.render();
  }

  setViewMode(mode) {
    this.viewMode = mode;
    this._syncToggleButtons();
    this.render();
  }

  setSecondaryMode(mode) {
    this.secondaryMode = mode;
    this._syncSecondaryButtons();
    if (mode === 'cfd' && !this.trialTelemetry && this.runData && (this.runData.trials || []).length) {
      const trials = this.runData.trials;
      const pick = trials.find(t => t.trial_id === this.selectedTrialId)
        || trials.find(t => t.feasible && t.case_dir)
        || trials.find(t => t.case_dir)
        || trials[0];
      if (pick && this.onSelectTrial) {
        this.selectedTrialId = pick.trial_id;
        this.onSelectTrial(pick);
      }
    }
    this._renderSecondary();
  }

  setTrialTelemetry(trialId, telemetry, statusMessage = null) {
    this.selectedTrialId = trialId;
    this.trialTelemetry = telemetry;
    this.trialTelemetryStatus = statusMessage;
    if (this.secondaryMode === 'cfd') {
      this._renderSecondary();
    }
  }

  setLapK(k) {
    this.lapK = k;
    this.render();
  }

  _populateSensitivityParams() {
    const sel = document.getElementById('sens-param-select');
    if (!sel || !this.runData) return;
    const keys = [...new Set((this.runData.trials || []).flatMap(t => Object.keys(t.params || {})))].sort();
    sel.innerHTML = keys.length
      ? keys.map(k => `<option value="${k}">${k}</option>`).join('')
      : '<option value="">No params</option>';
    if (keys.length && (!this.sensParam || !keys.includes(this.sensParam))) {
      this.sensParam = keys[0];
    }
    if (this.sensParam) sel.value = this.sensParam;
  }

  _syncToggleButtons() {
    const bP = document.getElementById('btn-chart-pareto');
    const bS = document.getElementById('btn-chart-sweep');
    if (bP && bS) {
      bP.classList.toggle('active', this.viewMode === 'pareto');
      bS.classList.toggle('active', this.viewMode === 'sweep');
    }
  }

  _syncSecondaryButtons() {
    document.querySelectorAll('#secondary-mode-group .seg-btn').forEach(b => {
      b.classList.toggle('active', b.dataset.smode === this.secondaryMode);
    });
    const isSens = this.secondaryMode === 'sensitivity';
    const isCfd = this.secondaryMode === 'cfd';
    const sp = document.getElementById('sens-param-select');
    const sm = document.getElementById('sens-metric-group');
    const cm = document.getElementById('cfd-submode-group');
    if (sp) sp.style.display = isSens ? 'inline-block' : 'none';
    if (sm) sm.style.display = isSens ? 'inline-flex' : 'none';
    if (cm) cm.style.display = isCfd ? 'inline-flex' : 'none';
  }

  render() {
    if (!this.runData) return;
    const trials = this.runData.trials || [];
    const feasible = trials.filter(t => t.feasible && t.downforce_N != null && t.drag_N != null);

    // Live lap-time winner J = DF - k * Drag
    const winnerBadge = document.getElementById('lap-winner-badge');
    let bestJTrial = null;
    let bestJ = -Infinity;
    for (const t of feasible) {
      const j = t.downforce_N - this.lapK * t.drag_N;
      if (j > bestJ) {
        bestJ = j;
        bestJTrial = t;
      }
    }
    if (winnerBadge) {
      winnerBadge.textContent = bestJTrial
        ? `Best J: #${bestJTrial.trial_id} (${bestJ.toFixed(1)} | DF ${bestJTrial.downforce_N.toFixed(1)}N)`
        : 'Best J: --';
    }

    this._updateProgressStrip(trials, feasible);
    this._updateKPIStrip(trials, feasible, bestJTrial, bestJ);

    const corr = this.runData.fidelity_correlation || {};
    const corrEl = document.getElementById('fidelity-corr-text');
    if (corrEl) {
      if (corr.n_pairs >= 2 && corr.spearman_downforce != null) {
        corrEl.textContent = `Stage 1→2 (${corr.n_pairs} pairs): ρ_DF=${corr.spearman_downforce.toFixed(3)}, bias=${(corr.mean_df_bias_pct || 0).toFixed(1)}%`;
      } else {
        corrEl.textContent = `${feasible.length} feasible / ${trials.length} total`;
      }
    }

    if (this.viewMode === 'sweep') {
      this._renderSweepMain(trials);
    } else {
      this._renderParetoMain(trials, bestJTrial);
    }
    this._renderSecondary();
    this._renderTrialsTable(trials, bestJTrial ? bestJTrial.trial_id : null);
  }

  _updateProgressStrip(trials, feasible) {
    const strip = document.getElementById('run-progress-strip');
    if (!strip) return;
    if (!trials.length) {
      strip.style.display = 'none';
      return;
    }
    strip.style.display = 'block';
    const total = trials.length;
    const nOk = feasible.length;
    const nRun = trials.filter(t => ['RUNNING', 'SUBMITTED', 'PENDING'].includes(String(t.state || '').toUpperCase())).length;
    const nFail = Math.max(0, total - nOk - nRun);

    document.getElementById('prog-seg-ok').style.width = `${(100 * nOk / total).toFixed(1)}%`;
    document.getElementById('prog-seg-run').style.width = `${(100 * nRun / total).toFixed(1)}%`;
    document.getElementById('prog-seg-fail').style.width = `${(100 * nFail / total).toFixed(1)}%`;
    document.getElementById('run-progress-label').textContent =
      `${nOk} feasible · ${nRun} running · ${nFail} rejected / ${total} trials (${Math.round(100 * (nOk + nFail) / total)}%)`;

    // Summarize failure reasons
    const reasons = {};
    for (const t of trials) {
      if (!t.feasible && !['RUNNING', 'SUBMITTED', 'PENDING'].includes(String(t.state || '').toUpperCase())) {
        const key = String(t.infeasible_reason || t.state || 'failed').split(':')[0].slice(0, 26);
        reasons[key] = (reasons[key] || 0) + 1;
      }
    }
    const rTxt = Object.entries(reasons).slice(0, 3).map(([k, v]) => `${k}: ${v}`).join(' · ');
    document.getElementById('run-failure-summary').textContent = rTxt || 'All completed trials converged';
  }

  _updateKPIStrip(trials, feasible, bestJTrial, bestJ) {
    const set = (id, html) => {
      const el = document.getElementById(id);
      if (el) el.innerHTML = html;
    };
    const paretoCount = (this.runData.pareto_ids || []).length;
    set('run-kpi-feas', `${feasible.length} / ${trials.length}`);
    set('run-kpi-pareto-sub', `Pareto front: ${paretoCount}`);

    if (!feasible.length) {
      set('run-kpi-df', '-- <span class="kpi-unit">N</span>');
      set('run-kpi-df-sub', 'Awaiting completed trials');
      set('run-kpi-drag', '-- <span class="kpi-unit">N</span>');
      set('run-kpi-ld', '--');
      set('run-kpi-j', '--');
      return;
    }

    const bestDF = feasible.reduce((a, b) => (b.downforce_N > a.downforce_N ? b : a));
    const minDr = feasible.reduce((a, b) => (b.drag_N < a.drag_N ? b : a));
    const bestLD = feasible.reduce((a, b) => ((b.ld_ratio || 0) > (a.ld_ratio || 0) ? b : a));

    set('run-kpi-df', `${bestDF.downforce_N.toFixed(1)} <span class="kpi-unit">N</span>`);
    set('run-kpi-df-sub', `Trial #${bestDF.trial_id}${bestDF.sweep_value != null ? ` (${bestDF.sweep_value})` : ''}`);
    set('run-kpi-drag', `${minDr.drag_N.toFixed(1)} <span class="kpi-unit">N</span>`);
    set('run-kpi-drag-sub', `Trial #${minDr.trial_id} (lowest drag)`);
    set('run-kpi-ld', `${(bestLD.ld_ratio || 0).toFixed(2)}`);
    set('run-kpi-ld-sub', `Trial #${bestLD.trial_id} (DF ${bestLD.downforce_N.toFixed(1)}N)`);
    if (bestJTrial) {
      set('run-kpi-j', `${bestJ.toFixed(1)}`);
      set('run-kpi-j-sub', `#${bestJTrial.trial_id} at k=${this.lapK.toFixed(1)}`);
    }
  }

  exportCSV() {
    if (!this.runData || !this.runData.trials || !this.runData.trials.length) return null;
    const trials = this.runData.trials;
    const paramKeys = [...new Set(trials.flatMap(t => Object.keys(t.params || {})))].sort();
    const headers = [
      'trial_id', 'name', 'stage', 'state', 'feasible',
      'downforce_N', 'drag_N', 'ld_ratio', 'lap_time_J',
      'cm', 'cop_z', 'downforce_drift_pct', 'downforce_sem_N',
      'cell_count', 'yplus_mean',
      ...paramKeys.map(k => `param.${k}`),
    ];
    const lines = [headers.join(',')];
    for (const t of trials) {
      const j = (t.downforce_N != null && t.drag_N != null) ? (t.downforce_N - this.lapK * t.drag_N).toFixed(3) : '';
      const row = [
        t.trial_id, t.name || '', t.stage || '', t.state || '', t.feasible ? '1' : '0',
        t.downforce_N ?? '', t.drag_N ?? '', t.ld_ratio ?? '', j,
        t.cm ?? '', t.cop_z ?? '', t.downforce_drift_pct ?? '', t.downforce_sem_N ?? '',
        t.cell_count ?? '', t.yplus_mean ?? '',
        ...paramKeys.map(k => (t.params && t.params[k] != null ? t.params[k] : '')),
      ];
      lines.push(row.join(','));
    }
    return { filename: `${this.runData.name || 'rapidwing'}_results.csv`, csv: lines.join('\n') };
  }

  _renderParetoMain(trials, bestJTrial) {
    const ctx = document.getElementById('main-pareto-chart');
    if (!ctx || typeof Chart === 'undefined') return;
    if (this.mainChart) this.mainChart.destroy();

    const paretoSet = new Set(this.runData.pareto_ids || []);
    const explorePts = [];
    const paretoPts = [];
    const verifyPts = [];

    for (const t of trials) {
      if (!t.feasible || t.downforce_N == null || t.drag_N == null) continue;
      const pt = { x: t.drag_N, y: t.downforce_N, trial: t };
      if (t.stage === 'verify') verifyPts.push(pt);
      else if (paretoSet.has(t.trial_id)) paretoPts.push(pt);
      else explorePts.push(pt);
    }
    paretoPts.sort((a, b) => a.x - b.x);

    const allFeas = [...explorePts, ...paretoPts, ...verifyPts];
    const datasets = [
      { label: 'Explore Feasible', data: explorePts, backgroundColor: 'rgba(96, 165, 250, 0.72)', borderColor: '#2563eb', pointRadius: 5 },
      { label: 'Pareto Frontier', data: paretoPts, showLine: true, fill: false, borderColor: '#ef4444', backgroundColor: '#ef4444', borderWidth: 2, pointRadius: 6 },
      { label: 'Stage 2 Verified', data: verifyPts, backgroundColor: '#10b981', borderColor: '#065f46', pointStyle: 'rectRot', pointRadius: 7 },
    ];

    if (bestJTrial && allFeas.length >= 2) {
      const drs = allFeas.map(p => p.x);
      const xMin = Math.max(0, Math.min(...drs) * 0.9);
      const xMax = Math.max(...drs) * 1.1;
      const jBest = bestJTrial.downforce_N - this.lapK * bestJTrial.drag_N;
      datasets.push({
        label: `Iso-Lap-Time J=${jBest.toFixed(0)} (k=${this.lapK.toFixed(1)})`,
        data: [{ x: xMin, y: jBest + this.lapK * xMin }, { x: xMax, y: jBest + this.lapK * xMax }],
        showLine: true, fill: false, borderColor: '#fbbf24', borderDash: [6, 4], borderWidth: 1.5, pointRadius: 0,
      });
    }

    this.mainChart = new Chart(ctx, {
      type: 'scatter',
      data: { datasets },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        onClick: (_evt, elems) => {
          if (!elems.length) return;
          const el = elems[0];
          const raw = this.mainChart.data.datasets[el.datasetIndex].data[el.index];
          if (raw && raw.trial && this.onSelectTrial) this.onSelectTrial(raw.trial);
        },
        plugins: {
          legend: { labels: { color: '#cbd5e1', font: { size: 11 } } },
          tooltip: {
            callbacks: {
              label: (c) => {
                const t = c.raw && c.raw.trial;
                if (!t) return c.dataset.label;
                return `#${t.trial_id} (${t.name}): DF=${t.downforce_N.toFixed(1)}N, Drag=${t.drag_N.toFixed(1)}N, L/D=${(t.ld_ratio || 0).toFixed(2)}`;
              },
            },
          },
        },
        scales: {
          x: { title: { display: true, text: 'Drag (N) [minimize]', color: '#94a3b8' }, ticks: { color: '#94a3b8' }, grid: { color: 'rgba(148,163,184,0.1)' } },
          y: { title: { display: true, text: 'Downforce (N) [maximize]', color: '#94a3b8' }, ticks: { color: '#94a3b8' }, grid: { color: 'rgba(148,163,184,0.1)' } },
        },
      },
    });
  }

  _renderSweepMain(trials) {
    const ctx = document.getElementById('main-pareto-chart');
    if (!ctx || typeof Chart === 'undefined') return;
    if (this.mainChart) this.mainChart.destroy();

    const pts = trials.filter(t => t.downforce_N != null && t.drag_N != null);
    const paramLabel = (pts[0] && pts[0].sweep_param) || 'Sweep Value';
    const labels = pts.map(t => (t.sweep_value != null ? String(t.sweep_value) : `#${t.trial_id}`));

    this.mainChart = new Chart(ctx, {
      type: 'line',
      data: {
        labels,
        datasets: [
          { label: 'Downforce (N)', data: pts.map(t => t.downforce_N), borderColor: '#38bdf8', backgroundColor: '#38bdf8', yAxisID: 'y', tension: 0.2 },
          { label: 'Drag (N)', data: pts.map(t => t.drag_N), borderColor: '#f472b6', backgroundColor: '#f472b6', yAxisID: 'y', tension: 0.2 },
          { label: 'L/D Ratio', data: pts.map(t => t.ld_ratio), borderColor: '#10b981', backgroundColor: '#10b981', borderDash: [5, 3], yAxisID: 'y1', tension: 0.2 },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        onClick: (_evt, elems) => {
          if (elems.length && pts[elems[0].index] && this.onSelectTrial) this.onSelectTrial(pts[elems[0].index]);
        },
        plugins: { legend: { labels: { color: '#cbd5e1', font: { size: 11 } } } },
        scales: {
          x: { title: { display: true, text: paramLabel, color: '#94a3b8' }, ticks: { color: '#94a3b8' }, grid: { color: 'rgba(148,163,184,0.1)' } },
          y: { position: 'left', title: { display: true, text: 'Force (N)', color: '#94a3b8' }, ticks: { color: '#94a3b8' }, grid: { color: 'rgba(148,163,184,0.1)' } },
          y1: { position: 'right', title: { display: true, text: 'L/D', color: '#10b981' }, ticks: { color: '#10b981' }, grid: { drawOnChartArea: false } },
        },
      },
    });
  }

  // -------------------- 4-MODE SECONDARY TELEMETRY CHART --------------------
  _renderSecondary() {
    if (!this.runData) return;
    const trials = this.runData.trials || [];
    const feasible = trials.filter(t => t.feasible && t.downforce_N != null && t.drag_N != null);
    if (this.secondaryMode === 'hv') {
      this._renderHVSecondary(this.runData.hv_trace || []);
    } else if (this.secondaryMode === 'sensitivity') {
      this._renderSensitivitySecondary(feasible);
    } else if (this.secondaryMode === 'cfd') {
      this._renderTrialCfdSecondary();
    } else {
      this._renderPerElementSecondary(feasible);
    }
  }

  _renderPerElementSecondary(feasible) {
    const ctx = document.getElementById('secondary-chart');
    if (!ctx || typeof Chart === 'undefined') return;
    if (this.secondaryChart) this.secondaryChart.destroy();

    const labels = feasible.map(t => (t.sweep_value != null ? `${t.sweep_value}` : `#${t.trial_id}`));
    const partNames = [...new Set(feasible.flatMap(t => Object.keys(t.parts || {})))].filter(p =>
      feasible.some(t => t.parts && t.parts[p] && t.parts[p].downforce_N != null)
    );
    const colors = { mainplane: '#38bdf8', flap1: '#34d399', flap2: '#f472b6', flap3: '#fbbf24', endplate: '#a78bfa', footplate: '#fb923c' };

    this.secondaryChart = new Chart(ctx, {
      type: 'bar',
      data: {
        labels,
        datasets: partNames.map(p => ({
          label: p,
          data: feasible.map(t => (t.parts && t.parts[p] ? t.parts[p].downforce_N : 0)),
          backgroundColor: colors[p] || '#60a5fa',
        })),
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        plugins: { legend: { labels: { color: '#cbd5e1', font: { size: 10.5 } } } },
        scales: {
          x: { stacked: true, ticks: { color: '#94a3b8' }, grid: { display: false } },
          y: { stacked: true, title: { display: true, text: 'DF (N)', color: '#94a3b8' }, ticks: { color: '#94a3b8' }, grid: { color: 'rgba(148,163,184,0.08)' } },
        },
      },
    });
  }

  _renderHVSecondary(hvTrace) {
    const ctx = document.getElementById('secondary-chart');
    if (!ctx || typeof Chart === 'undefined') return;
    if (this.secondaryChart) this.secondaryChart.destroy();

    this.secondaryChart = new Chart(ctx, {
      type: 'line',
      data: {
        labels: hvTrace.map(p => `#${p.trial_id}`),
        datasets: [{
          label: 'Hypervolume',
          data: hvTrace.map(p => p.hv),
          borderColor: '#10b981',
          backgroundColor: 'rgba(16,185,129,0.18)',
          fill: true,
          tension: 0.25,
          pointRadius: 3,
        }],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        plugins: { legend: { display: false } },
        scales: {
          x: { ticks: { color: '#94a3b8' }, grid: { display: false } },
          y: { title: { display: true, text: '2D HV', color: '#94a3b8' }, ticks: { color: '#94a3b8' }, grid: { color: 'rgba(148,163,184,0.08)' } },
        },
      },
    });
  }

  _renderSensitivitySecondary(feasible) {
    const ctx = document.getElementById('secondary-chart');
    if (!ctx || typeof Chart === 'undefined') return;
    if (this.secondaryChart) this.secondaryChart.destroy();

    const pKey = this.sensParam;
    const yKey = this.sensMetric;
    const paretoSet = new Set((this.runData && this.runData.pareto_ids) || []);
    const pts = [];
    const pPts = [];
    for (const t of feasible) {
      const xv = t.params && t.params[pKey];
      const yv = t[yKey];
      if (xv == null || yv == null) continue;
      const pt = { x: Number(xv), y: Number(yv), trial: t };
      if (paretoSet.has(t.trial_id)) pPts.push(pt);
      else pts.push(pt);
    }

    this.secondaryChart = new Chart(ctx, {
      type: 'scatter',
      data: {
        datasets: [
          { label: 'Feasible', data: pts, backgroundColor: 'rgba(56, 189, 248, 0.72)', pointRadius: 4.5 },
          { label: 'Pareto', data: pPts, backgroundColor: '#ef4444', pointRadius: 5.5 },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        onClick: (_evt, elems) => {
          if (!elems.length) return;
          const raw = this.secondaryChart.data.datasets[elems[0].datasetIndex].data[elems[0].index];
          if (raw && raw.trial && this.onSelectTrial) this.onSelectTrial(raw.trial);
        },
        plugins: { legend: { labels: { color: '#cbd5e1', font: { size: 10.5 } } } },
        scales: {
          x: { title: { display: true, text: pKey || 'Parameter', color: '#94a3b8' }, ticks: { color: '#94a3b8' }, grid: { color: 'rgba(148,163,184,0.08)' } },
          y: { title: { display: true, text: yKey === 'ld_ratio' ? 'L/D Ratio' : 'Downforce (N)', color: '#94a3b8' }, ticks: { color: '#94a3b8' }, grid: { color: 'rgba(148,163,184,0.08)' } },
        },
      },
    });
  }

  _renderTrialCfdSecondary() {
    const ctx = document.getElementById('secondary-chart');
    if (!ctx || typeof Chart === 'undefined') return;
    if (this.secondaryChart) this.secondaryChart.destroy();

    const tel = this.trialTelemetry;
    if (!tel) {
      const msg = this.trialTelemetryStatus || 'Click a trial to load per-iteration Force History & Residuals';
      this.secondaryChart = new Chart(ctx, {
        type: 'line',
        data: { labels: [], datasets: [] },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          plugins: {
            legend: { display: false },
            title: { display: true, text: msg, color: '#94a3b8', font: { size: 11.5 } },
          },
        },
      });
      return;
    }

    if (this.cfdSubMode === 'residuals') {
      const res = tel.residuals || {};
      const iters = res.iterations || [];
      const series = res.series || {};
      const palette = ['#38bdf8', '#34d399', '#f472b6', '#fbbf24', '#a78bfa', '#fb923c', '#94a3b8'];
      const datasets = Object.entries(series).map(([k, vals], idx) => ({
        label: k,
        data: vals,
        borderColor: palette[idx % palette.length],
        borderWidth: 1.5,
        pointRadius: 0,
        tension: 0.1,
      }));
      this.secondaryChart = new Chart(ctx, {
        type: 'line',
        data: { labels: iters, datasets },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          plugins: { legend: { labels: { color: '#cbd5e1', font: { size: 10 } } } },
          scales: {
            x: { title: { display: true, text: 'Iteration', color: '#94a3b8' }, ticks: { color: '#94a3b8', maxTicksLimit: 8 }, grid: { display: false } },
            y: { type: 'logarithmic', title: { display: true, text: 'Residual', color: '#94a3b8' }, ticks: { color: '#94a3b8' }, grid: { color: 'rgba(148,163,184,0.1)' } },
          },
        },
      });
    } else {
      const f = tel.forces || {};
      this.secondaryChart = new Chart(ctx, {
        type: 'line',
        data: {
          labels: f.iterations || [],
          datasets: [
            { label: 'Downforce (N)', data: f.downforce_N || [], borderColor: '#38bdf8', borderWidth: 1.8, pointRadius: 0, yAxisID: 'y' },
            { label: 'Drag (N)', data: f.drag_N || [], borderColor: '#f472b6', borderWidth: 1.6, pointRadius: 0, yAxisID: 'y1' },
          ],
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          plugins: { legend: { labels: { color: '#cbd5e1', font: { size: 10.5 } } } },
          scales: {
            x: { title: { display: true, text: 'Iteration', color: '#94a3b8' }, ticks: { color: '#94a3b8', maxTicksLimit: 8 }, grid: { display: false } },
            y: { position: 'left', title: { display: true, text: 'DF (N)', color: '#38bdf8' }, ticks: { color: '#38bdf8' }, grid: { color: 'rgba(148,163,184,0.08)' } },
            y1: { position: 'right', title: { display: true, text: 'Drag (N)', color: '#f472b6' }, ticks: { color: '#f472b6' }, grid: { drawOnChartArea: false } },
          },
        },
      });
    }
  }

  // -------------------- FILTERABLE & SORTABLE TRIALS TABLE --------------------
  _renderTrialsTable(trials, bestId) {
    const tbody = document.getElementById('trials-table-body');
    if (!tbody) return;
    const paretoSet = new Set((this.runData && this.runData.pareto_ids) || []);

    let list = trials.filter(t => {
      if (this.trialFilter === 'pareto') return paretoSet.has(t.trial_id);
      if (this.trialFilter === 'feasible') return Boolean(t.feasible);
      if (this.trialFilter === 'verify') return t.stage === 'verify';
      if (this.trialFilter === 'failed') return !t.feasible;
      return true;
    });

    const col = this.sortCol;
    const dir = this.sortDir === 'asc' ? 1 : -1;
    list = [...list].sort((a, b) => {
      const av = a[col];
      const bv = b[col];
      if (av == null && bv == null) return 0;
      if (av == null) return 1;
      if (bv == null) return -1;
      return (Number(av) - Number(bv)) * dir;
    });

    const cnt = document.getElementById('trials-table-count');
    if (cnt) cnt.textContent = `${list.length} / ${trials.length} shown`;

    tbody.innerHTML = '';
    for (const t of list) {
      const tr = document.createElement('tr');
      tr.style.cursor = 'pointer';
      if (t.trial_id === this.selectedTrialId) tr.style.background = 'rgba(59,130,246,0.16)';
      else if (t.trial_id === bestId) tr.style.background = 'rgba(16,185,129,0.10)';
      const fmt = (v, d = 1) => (v != null && Number.isFinite(v) ? Number(v).toFixed(d) : '—');
      const stageTag = t.stage === 'verify' ? ' <span class="badge badge-info" style="padding:1px 4px; font-size:9px;">S2</span>' : '';
      const pStar = paretoSet.has(t.trial_id) ? '<span style="color:#fbbf24;">★ </span>' : '';
      tr.innerHTML = `
        <td>${pStar}#${t.trial_id}${t.sweep_value != null ? ` (${t.sweep_value})` : ''}${stageTag}</td>
        <td><span class="badge ${t.feasible ? 'badge-valid' : (t.state === 'RUNNING' ? 'badge-warn' : 'badge-invalid')}">${t.state}</span></td>
        <td>${fmt(t.downforce_N, 1)}</td>
        <td>${fmt(t.drag_N, 1)}</td>
        <td>${fmt(t.ld_ratio, 2)}</td>
        <td>${fmt(t.downforce_drift_pct, 2)}</td>
      `;
      tr.addEventListener('click', () => {
        this.selectedTrialId = t.trial_id;
        if (this.onSelectTrial) this.onSelectTrial(t);
        this._renderTrialsTable(trials, bestId);
      });
      tbody.appendChild(tr);
    }
  }
}
