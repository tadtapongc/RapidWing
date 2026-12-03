/**
 * Tab 3: RapidFOAM-Style Scrollable Telemetry Dashboard.
 * Simultaneously renders full-size charts for:
 *   1. Pareto Frontier / 1D Sweep Curves (Hero)
 *   2. Per-Element Downforce Split (Stall Diagnostic)
 *   3. Parameter Sensitivity / 2D Hypervolume Convergence
 *   4. Selected Trial — Iteration Force History (Downforce & Drag)
 *   5. Selected Trial — Log-Scale Equation Residuals (Ux, Uy, Uz, p, k, omega)
 * Plus Run Progress Bar, 6-KPI Strip, and Full-Width Filterable/Sortable Trials Table.
 */

class ParetoExplorer {
  constructor(onSelectTrial) {
    this.onSelectTrial = onSelectTrial;
    this.mainChart = null;
    this.partsChart = null;
    this.analysisChart = null;
    this.forcesChart = null;
    this.residualsChart = null;

    this.runData = null;
    this.viewMode = 'pareto';         // 'pareto' | 'sweep'
    this.analysisMode = 'tornado';    // 'tornado' | 'sensitivity' | 'hv'
    this.sensParam = null;
    this.sensMetric = 'lap_time_J';   // 'lap_time_J' | 'downforce_N' | 'drag_N' | 'ld_ratio'
    this.pcpBrushes = {};             // { axisKey: [minVal, maxVal] }
    this.trialTelemetry = null;
    this.trialTelemetryStatus = null;
    this.selectedTrialId = null;
    this.trialFilter = 'all';         // 'all' | 'pareto' | 'feasible' | 'verify' | 'failed'
    this.sortCol = 'trial_id';
    this.sortDir = 'asc';
    this.lapK = 2.0;
    this._bindControls();
  }

  _chartPalette() {
    const isLight = document.body.classList.contains('light-theme');
    return {
      text: isLight ? '#334155' : '#cbd5e1',
      tick: isLight ? '#475569' : '#94a3b8',
      grid: isLight ? 'rgba(15,23,42,0.08)' : 'rgba(148,163,184,0.1)',
    };
  }

  _metricValue(t, metricKey) {
    if (metricKey === 'lap_time_J') {
      return (t.downforce_N != null && t.drag_N != null) ? (t.downforce_N - this.lapK * t.drag_N) : null;
    }
    return t[metricKey] != null ? Number(t[metricKey]) : null;
  }

  _passesPcpBrushes(t) {
    const keys = Object.keys(this.pcpBrushes);
    if (!keys.length) return true;
    for (const key of keys) {
      const [lo, hi] = this.pcpBrushes[key];
      const v = this._pcpAxisVal(t, key);
      if (v == null || v < lo - 1e-9 || v > hi + 1e-9) return false;
    }
    return true;
  }

  _pcpAxisVal(t, key) {
    if (key === '__DF__') return t.downforce_N != null ? Number(t.downforce_N) : null;
    if (key === '__DR__') return t.drag_N != null ? Number(t.drag_N) : null;
    if (key === '__LD__') return t.ld_ratio != null ? Number(t.ld_ratio) : (t.drag_N > 0 ? t.downforce_N / t.drag_N : null);
    if (key === '__J__') return (t.downforce_N != null && t.drag_N != null) ? (t.downforce_N - this.lapK * t.drag_N) : null;
    const pv = t.params && t.params[key];
    return pv != null && Number.isFinite(Number(pv)) ? Number(pv) : null;
  }

  _bindControls() {
    document.querySelectorAll('#analysis-mode-group .seg-btn').forEach(btn => {
      btn.addEventListener('click', () => {
        this.analysisMode = btn.dataset.amode;
        this._syncAnalysisControls();
        this._renderAnalysisChart();
      });
    });
    document.getElementById('sens-param-select')?.addEventListener('change', (e) => {
      this.sensParam = e.target.value;
      this._renderAnalysisChart();
    });
    document.querySelectorAll('#sens-metric-group .seg-btn').forEach(btn => {
      btn.addEventListener('click', () => {
        this.sensMetric = btn.dataset.smetric;
        document.querySelectorAll('#sens-metric-group .seg-btn').forEach(b => b.classList.toggle('active', b === btn));
        this._renderAnalysisChart();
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
          this.sortDir = (col === 'trial_id' || col === 'drag_N' || col === 'downforce_drift_pct') ? 'asc' : 'desc';
        }
        this._syncSortHeaders();
        this.render();
      });
    });

    // Quick Trial Switcher (Prev / Dropdown / Next / Best J + Arrow keys)
    document.getElementById('trial-quick-select')?.addEventListener('change', (e) => {
      this.selectTrialById(Number(e.target.value));
    });
    document.getElementById('btn-trial-prev')?.addEventListener('click', () => this.stepTrial(-1));
    document.getElementById('btn-trial-next')?.addEventListener('click', () => this.stepTrial(1));
    document.getElementById('btn-trial-best-j')?.addEventListener('click', () => {
      if (this.bestJTrialId != null) this.selectTrialById(this.bestJTrialId);
    });
    document.getElementById('btn-pcp-clear')?.addEventListener('click', () => {
      this.pcpBrushes = {};
      this.render();
    });
    document.addEventListener('keydown', (e) => {
      const tab = document.getElementById('tab-pareto');
      if (!tab || !tab.classList.contains('active')) return;
      const tag = (document.activeElement && document.activeElement.tagName || '').toLowerCase();
      if (tag === 'input' || tag === 'textarea' || tag === 'select') return;
      if (e.key === 'ArrowLeft') { e.preventDefault(); this.stepTrial(-1); }
      else if (e.key === 'ArrowRight') { e.preventDefault(); this.stepTrial(1); }
    });
  }

  selectTrialById(trialId) {
    const trials = (this.runData && this.runData.trials) || [];
    const found = trials.find(t => t.trial_id === trialId);
    if (!found) return;
    this.selectedTrialId = found.trial_id;
    this._syncQuickTrialSelector();
    if (this.onSelectTrial) this.onSelectTrial(found);
    this._renderTrialsTable(trials, this.bestJTrialId);
  }

  stepTrial(delta) {
    const trials = (this.runData && this.runData.trials) || [];
    if (!trials.length) return;
    const curIdx = trials.findIndex(t => t.trial_id === this.selectedTrialId);
    const nextIdx = curIdx < 0 ? 0 : (curIdx + delta + trials.length) % trials.length;
    this.selectTrialById(trials[nextIdx].trial_id);
  }

  _syncQuickTrialSelector() {
    const sel = document.getElementById('trial-quick-select');
    if (!sel || !this.runData) return;
    const trials = this.runData.trials || [];
    const paretoSet = new Set(this.runData.pareto_ids || []);
    if (!trials.length) {
      sel.innerHTML = '<option value="">No trials</option>';
      return;
    }
    sel.innerHTML = trials.map(t => {
      const star = paretoSet.has(t.trial_id) ? '★ ' : '';
      const val = t.sweep_value != null ? ` (${t.sweep_value})` : (t.name ? ` ${t.name}` : '');
      const df = t.downforce_N != null ? ` · ${t.downforce_N.toFixed(0)}N` : ` · ${t.state}`;
      return `<option value="${t.trial_id}">${star}#${t.trial_id}${val}${df}</option>`;
    }).join('');
    if (this.selectedTrialId != null) {
      sel.value = String(this.selectedTrialId);
    }
  }

  _syncSortHeaders() {
    document.querySelectorAll('#tab-pareto .sortable-th').forEach(th => {
      th.classList.remove('sort-asc', 'sort-desc');
      if (th.dataset.sort === this.sortCol) {
        th.classList.add(this.sortDir === 'asc' ? 'sort-asc' : 'sort-desc');
      }
    });
  }

  _syncToggleButtons() {
    const bP = document.getElementById('btn-chart-pareto');
    const bS = document.getElementById('btn-chart-sweep');
    if (bP && bS) {
      bP.classList.toggle('active', this.viewMode === 'pareto');
      bS.classList.toggle('active', this.viewMode === 'sweep');
    }
    const titleEl = document.getElementById('main-chart-title');
    if (titleEl) {
      titleEl.textContent = this.viewMode === 'sweep'
        ? '1D Parameter Sweep Curves (Downforce, Drag & L/D)'
        : 'Pareto Frontier & Iso-Lap-Time Contours';
    }
  }

  _syncAnalysisControls() {
    document.querySelectorAll('#analysis-mode-group .seg-btn').forEach(b => {
      b.classList.toggle('active', b.dataset.amode === this.analysisMode);
    });
    const isSens = this.analysisMode === 'sensitivity';
    const isTornado = this.analysisMode === 'tornado';
    const sp = document.getElementById('sens-param-select');
    const sm = document.getElementById('sens-metric-group');
    if (sp) sp.style.display = isSens ? 'inline-block' : 'none';
    if (sm) sm.style.display = (isSens || isTornado) ? 'inline-flex' : 'none';
  }

  setRunData(data) {
    const isSameRun = Boolean(this.runData && data && this.runData.name === data.name && this.runData.kind === data.kind);
    this.runData = data;
    if (!isSameRun) {
      this.trialTelemetry = null;
      this.trialTelemetryStatus = null;
      this.selectedTrialId = null;
      this.pcpBrushes = {};
      this.viewMode = data && data.kind === 'sweep' ? 'sweep' : 'pareto';
      this.analysisMode = data && data.kind === 'sweep' ? 'sensitivity' : 'tornado';
    }
    this._populateSensitivityParams();
    this._syncToggleButtons();
    this._syncAnalysisControls();
    this._syncSortHeaders();
    this.render();

    const trials = (data && data.trials) || [];
    let pick = null;
    if (isSameRun && this.selectedTrialId != null) {
      pick = trials.find(t => t.trial_id === this.selectedTrialId) || null;
    }
    if (!pick) {
      const feas = trials.filter(t => t.feasible && t.downforce_N != null && t.drag_N != null);
      if (feas.length) {
        pick = feas.reduce((best, t) => ((t.downforce_N - this.lapK * t.drag_N) > (best.downforce_N - this.lapK * best.drag_N) ? t : best));
      } else if (trials.length) {
        pick = trials.find(t => String(t.state || '').toUpperCase() === 'RUNNING') || trials.find(t => t.case_dir) || trials[0];
      }
    }
    if (pick && this.onSelectTrial) {
      this.selectedTrialId = pick.trial_id;
      this._syncQuickTrialSelector();
      this.onSelectTrial(pick);
    }
  }

  /** Wipe the shown run (charts, KPIs, table, trial charts) while another run loads. */
  clearForRunSwitch(kind = 'study') {
    this.runData = null;
    this.setRunData({ name: null, kind, trials: [], pareto_ids: [], hv_trace: [], fidelity_correlation: {} });
    this.setTrialTelemetry(null, null, 'Loading run…');
  }

  setViewMode(mode) {
    this.viewMode = mode;
    this._syncToggleButtons();
    this.render();
  }

  setTrialTelemetry(trialId, telemetry, statusMessage = null) {
    this.selectedTrialId = trialId;
    this.trialTelemetry = telemetry;
    this.trialTelemetryStatus = statusMessage;
    this._renderTrialForcesChart();
    this._renderTrialResidualsChart();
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

  render() {
    if (!this.runData) return;
    const trials = this.runData.trials || [];
    const feasible = trials.filter(t => t.feasible && t.downforce_N != null && t.drag_N != null);

    let bestJTrial = null;
    let bestJ = -Infinity;
    for (const t of feasible) {
      const j = t.downforce_N - this.lapK * t.drag_N;
      if (j > bestJ) { bestJ = j; bestJTrial = t; }
    }
    this.bestJTrialId = bestJTrial ? bestJTrial.trial_id : null;
    this._syncQuickTrialSelector();
    const winnerBadge = document.getElementById('lap-winner-badge');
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

    if (this.viewMode === 'sweep') this._renderSweepMain(trials);
    else this._renderParetoMain(trials, bestJTrial);

    this._renderParallelCoordinates(feasible, bestJTrial ? bestJTrial.trial_id : null);
    this._renderPartsSplitChart(feasible);
    this._renderAnalysisChart();
    this._renderTrialForcesChart();
    this._renderTrialResidualsChart();
    this._renderTrialsTable(trials, bestJTrial ? bestJTrial.trial_id : null);
  }

  _updateProgressStrip(trials, feasible) {
    const strip = document.getElementById('run-progress-strip');
    if (!strip) return;
    if (!trials.length) { strip.style.display = 'none'; return; }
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
    const set = (id, html) => { const el = document.getElementById(id); if (el) el.innerHTML = html; };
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

  // -------------------- HERO CHART: PARETO / SWEEP --------------------
  _renderParetoMain(trials, bestJTrial) {
    const ctx = document.getElementById('main-pareto-chart');
    if (!ctx || typeof Chart === 'undefined') return;
    if (this.mainChart) this.mainChart.destroy();

    const paretoSet = new Set(this.runData.pareto_ids || []);
    const hasBrush = Object.keys(this.pcpBrushes).length > 0;
    const explorePts = [], paretoPts = [], verifyPts = [], dimmedPts = [];
    for (const t of trials) {
      if (!t.feasible || t.downforce_N == null || t.drag_N == null) continue;
      const pt = { x: t.drag_N, y: t.downforce_N, trial: t };
      if (hasBrush && !this._passesPcpBrushes(t)) {
        dimmedPts.push(pt);
        continue;
      }
      if (t.stage === 'verify') verifyPts.push(pt);
      else if (paretoSet.has(t.trial_id)) paretoPts.push(pt);
      else explorePts.push(pt);
    }
    paretoPts.sort((a, b) => a.x - b.x);
    const allFeas = [...explorePts, ...paretoPts, ...verifyPts, ...dimmedPts];
    const datasets = [
      { label: 'Explore Feasible', data: explorePts, backgroundColor: 'rgba(96, 165, 250, 0.78)', borderColor: '#2563eb', pointRadius: 5 },
      { label: 'Pareto Frontier', data: paretoPts, showLine: true, fill: false, borderColor: '#ef4444', backgroundColor: '#ef4444', borderWidth: 2, pointRadius: 6 },
      { label: 'Stage 2 Verified', data: verifyPts, backgroundColor: '#10b981', borderColor: '#065f46', pointStyle: 'rectRot', pointRadius: 7 },
    ];
    if (dimmedPts.length) {
      datasets.unshift({
        label: 'Filtered Out (Brush)',
        data: dimmedPts,
        backgroundColor: 'rgba(148, 163, 184, 0.22)',
        borderColor: 'rgba(148, 163, 184, 0.3)',
        pointRadius: 3.5,
      });
    }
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
          const raw = this.mainChart.data.datasets[elems[0].datasetIndex].data[elems[0].index];
          if (raw && raw.trial) this.selectTrialById(raw.trial.trial_id);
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
          { label: 'Downforce (N)', data: pts.map(t => t.downforce_N), borderColor: '#38bdf8', backgroundColor: '#38bdf8', yAxisID: 'y', tension: 0.2, pointRadius: 4 },
          { label: 'Drag (N)', data: pts.map(t => t.drag_N), borderColor: '#f472b6', backgroundColor: '#f472b6', yAxisID: 'y', tension: 0.2, pointRadius: 4 },
          { label: 'L/D Ratio', data: pts.map(t => t.ld_ratio), borderColor: '#10b981', backgroundColor: '#10b981', borderDash: [5, 3], yAxisID: 'y1', tension: 0.2, pointRadius: 4 },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        onClick: (_evt, elems) => {
          if (elems.length && pts[elems[0].index]) {
            this.selectTrialById(pts[elems[0].index].trial_id);
          }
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

  // -------------------- SECTION 1.5: INTERACTIVE PARALLEL COORDINATES (BRUSHING) --------------------
  _renderParallelCoordinates(feasible, bestId) {
    const panel = document.getElementById('pcp-panel');
    const svg = document.getElementById('pcp-svg');
    const badge = document.getElementById('pcp-match-badge');
    const clearBtn = document.getElementById('btn-pcp-clear');
    if (!panel || !svg) return;

    const paramKeys = [...new Set(feasible.flatMap(t => Object.keys(t.params || {})))].sort();
    if (feasible.length < 2 || !paramKeys.length) {
      panel.style.display = 'none';
      return;
    }
    panel.style.display = '';

    const shortLabel = (k) => k
      .replace(/^mainplane\./, 'main.')
      .replace(/^flap(\d)\./, 'f$1.')
      .replace(/slot_overlap/, 'ovlp')
      .replace(/slot_gap/, 'gap')
      .replace(/aoa_deg/, 'aoa')
      .replace(/height_mm/, 'mm')
      .replace(/^gurney\./, 'gurn.');

    const axes = [
      ...paramKeys.map(k => ({ key: k, label: shortLabel(k), isOutput: false })),
      { key: '__DF__', label: 'DF (N)', isOutput: true },
      { key: '__DR__', label: 'Drag (N)', isOutput: true },
      { key: '__LD__', label: 'L/D', isOutput: true },
      { key: '__J__', label: `J (k=${this.lapK.toFixed(1)})`, isOutput: true },
    ];

    // Compute min/max per axis
    for (const ax of axes) {
      const vals = feasible.map(t => this._pcpAxisVal(t, ax.key)).filter(v => v != null && Number.isFinite(v));
      let mn = vals.length ? Math.min(...vals) : 0;
      let mx = vals.length ? Math.max(...vals) : 1;
      if (Math.abs(mx - mn) < 1e-9) { mn -= 0.5; mx += 0.5; }
      ax.min = mn;
      ax.max = mx;
    }

    const rect = svg.getBoundingClientRect();
    const W = Math.max(760, Math.round(rect.width || 1100));
    const H = 248;
    const padL = 42, padR = 42, padT = 30, padB = 26;
    const plotH = H - padT - padB;
    const stepX = (W - padL - padR) / Math.max(1, axes.length - 1);

    const axX = (i) => padL + i * stepX;
    const valToY = (ax, v) => padT + (1 - (v - ax.min) / (ax.max - ax.min)) * plotH;
    const yToVal = (ax, y) => {
      const frac = Math.min(1, Math.max(0, (y - padT) / plotH));
      return ax.max - frac * (ax.max - ax.min);
    };
    const fmtTick = (v, key) => {
      if (/(slot_gap|slot_overlap|chord|ride_height)/.test(key)) return `${(v * 1000).toFixed(1)}mm`;
      if (Math.abs(v) >= 100) return v.toFixed(0);
      return v.toFixed(2);
    };

    svg.setAttribute('viewBox', `0 0 ${W} ${H}`);
    const ns = 'http://www.w3.org/2000/svg';
    svg.innerHTML = '';

    const paretoSet = new Set((this.runData && this.runData.pareto_ids) || []);
    const hasBrush = Object.keys(this.pcpBrushes).length > 0;
    let matchedCount = 0;

    // Sort draw order: dimmed -> dominated -> pareto -> bestJ -> selected
    const ordered = [...feasible].sort((a, b) => {
      const rank = (t) => {
        if (t.trial_id === this.selectedTrialId) return 4;
        if (t.trial_id === bestId) return 3;
        if (paretoSet.has(t.trial_id)) return 2;
        return this._passesPcpBrushes(t) ? 1 : 0;
      };
      return rank(a) - rank(b);
    });

    const linesG = document.createElementNS(ns, 'g');
    const isLight = document.body.classList.contains('light-theme');
    for (const t of ordered) {
      const match = this._passesPcpBrushes(t);
      if (match) matchedCount++;
      const pts = [];
      let valid = true;
      for (let i = 0; i < axes.length; i++) {
        const v = this._pcpAxisVal(t, axes[i].key);
        if (v == null) { valid = false; break; }
        pts.push(`${axX(i).toFixed(1)},${valToY(axes[i], v).toFixed(1)}`);
      }
      if (!valid) continue;

      const isSel = t.trial_id === this.selectedTrialId;
      const isBest = t.trial_id === bestId;
      const isPar = paretoSet.has(t.trial_id);

      const poly = document.createElementNS(ns, 'polyline');
      poly.setAttribute('class', 'pcp-line');
      poly.setAttribute('points', pts.join(' '));
      if (!match) {
        poly.setAttribute('stroke', isLight ? '#cbd5e1' : '#334155');
        poly.setAttribute('stroke-width', '1');
        poly.setAttribute('opacity', '0.16');
      } else if (isSel) {
        poly.setAttribute('stroke', '#f59e0b');
        poly.setAttribute('stroke-width', '3');
        poly.setAttribute('opacity', '1');
      } else if (isBest) {
        poly.setAttribute('stroke', '#10b981');
        poly.setAttribute('stroke-width', '2.5');
        poly.setAttribute('opacity', '0.96');
      } else if (isPar) {
        poly.setAttribute('stroke', isLight ? '#2563eb' : '#38bdf8');
        poly.setAttribute('stroke-width', '1.9');
        poly.setAttribute('opacity', '0.88');
      } else {
        poly.setAttribute('stroke', isLight ? '#64748b' : '#94a3b8');
        poly.setAttribute('stroke-width', '1.2');
        poly.setAttribute('opacity', hasBrush ? '0.62' : '0.32');
      }

      const titleEl = document.createElementNS(ns, 'title');
      const jv = (t.downforce_N - this.lapK * t.drag_N).toFixed(1);
      titleEl.textContent = `Trial #${t.trial_id}${isPar ? ' ★ Pareto' : ''}: DF=${t.downforce_N.toFixed(1)}N, Drag=${t.drag_N.toFixed(1)}N, L/D=${(t.ld_ratio || 0).toFixed(2)}, J=${jv}`;
      poly.appendChild(titleEl);
      poly.addEventListener('click', () => this.selectTrialById(t.trial_id));
      linesG.appendChild(poly);
    }
    svg.appendChild(linesG);

    if (badge) {
      badge.textContent = hasBrush ? `Brushed: ${matchedCount} / ${feasible.length} trials` : `All ${feasible.length} feasible trials`;
    }
    if (clearBtn) {
      clearBtn.style.display = hasBrush ? 'inline-flex' : 'none';
    }

    // Draw vertical axes & drag-brush hit zones
    const axesG = document.createElementNS(ns, 'g');
    axes.forEach((ax, i) => {
      const x = axX(i);
      const line = document.createElementNS(ns, 'line');
      line.setAttribute('x1', x); line.setAttribute('x2', x);
      line.setAttribute('y1', padT); line.setAttribute('y2', H - padB);
      line.setAttribute('stroke', ax.isOutput ? '#38bdf8' : (isLight ? '#94a3b8' : '#334155'));
      line.setAttribute('stroke-width', ax.isOutput ? '1.8' : '1.2');
      axesG.appendChild(line);

      const lbl = document.createElementNS(ns, 'text');
      lbl.setAttribute('x', x); lbl.setAttribute('y', 14);
      lbl.setAttribute('class', 'pcp-axis-label');
      if (ax.isOutput) lbl.setAttribute('style', 'fill: var(--accent-cyan);');
      lbl.textContent = ax.label;
      axesG.appendChild(lbl);

      const tMax = document.createElementNS(ns, 'text');
      tMax.setAttribute('x', x); tMax.setAttribute('y', padT - 4);
      tMax.setAttribute('class', 'pcp-tick-label');
      tMax.textContent = fmtTick(ax.max, ax.key);
      axesG.appendChild(tMax);

      const tMin = document.createElementNS(ns, 'text');
      tMin.setAttribute('x', x); tMin.setAttribute('y', H - padB + 12);
      tMin.setAttribute('class', 'pcp-tick-label');
      tMin.textContent = fmtTick(ax.min, ax.key);
      axesG.appendChild(tMin);

      // Existing brush rectangle
      const br = this.pcpBrushes[ax.key];
      if (br) {
        const y1 = valToY(ax, br[1]);
        const y2 = valToY(ax, br[0]);
        const bRect = document.createElementNS(ns, 'rect');
        bRect.setAttribute('class', 'pcp-brush-rect');
        bRect.setAttribute('x', x - 8);
        bRect.setAttribute('y', Math.min(y1, y2));
        bRect.setAttribute('width', 16);
        bRect.setAttribute('height', Math.max(4, Math.abs(y2 - y1)));
        axesG.appendChild(bRect);
      }

      // Interactive drag-to-brush overlay
      const hit = document.createElementNS(ns, 'rect');
      hit.setAttribute('class', 'pcp-axis-hit');
      hit.setAttribute('x', x - 14);
      hit.setAttribute('y', padT);
      hit.setAttribute('width', 28);
      hit.setAttribute('height', plotH);
      hit.addEventListener('dblclick', () => {
        delete this.pcpBrushes[ax.key];
        this.render();
      });
      hit.addEventListener('mousedown', (ev) => {
        ev.preventDefault();
        const svgPt = (clientY) => {
          const r = svg.getBoundingClientRect();
          return ((clientY - r.top) / Math.max(1, r.height)) * H;
        };
        const yStart = svgPt(ev.clientY);
        let previewRect = document.createElementNS(ns, 'rect');
        previewRect.setAttribute('class', 'pcp-brush-rect');
        previewRect.setAttribute('x', x - 8);
        previewRect.setAttribute('y', yStart);
        previewRect.setAttribute('width', 16);
        previewRect.setAttribute('height', 2);
        axesG.appendChild(previewRect);

        const onMove = (mv) => {
          const yCur = Math.min(H - padB, Math.max(padT, svgPt(mv.clientY)));
          previewRect.setAttribute('y', Math.min(yStart, yCur));
          previewRect.setAttribute('height', Math.max(2, Math.abs(yCur - yStart)));
        };
        const onUp = (up) => {
          window.removeEventListener('mousemove', onMove);
          window.removeEventListener('mouseup', onUp);
          const yEnd = Math.min(H - padB, Math.max(padT, svgPt(up.clientY)));
          if (Math.abs(yEnd - yStart) < 5) {
            delete this.pcpBrushes[ax.key];
          } else {
            const v1 = yToVal(ax, yStart);
            const v2 = yToVal(ax, yEnd);
            this.pcpBrushes[ax.key] = [Math.min(v1, v2), Math.max(v1, v2)];
          }
          this.render();
        };
        window.addEventListener('mousemove', onMove);
        window.addEventListener('mouseup', onUp);
      });
      axesG.appendChild(hit);
    });
    svg.appendChild(axesG);
  }

  // -------------------- CARD 1: PER-ELEMENT DOWNFORCE SPLIT --------------------
  _renderPartsSplitChart(feasible) {
    const ctx = document.getElementById('chart-parts-split');
    if (!ctx || typeof Chart === 'undefined') return;
    if (this.partsChart) this.partsChart.destroy();

    const labels = feasible.map(t => (t.sweep_value != null ? `${t.sweep_value}` : `#${t.trial_id}`));
    const partNames = [...new Set(feasible.flatMap(t => Object.keys(t.parts || {})))].filter(p =>
      feasible.some(t => t.parts && t.parts[p] && t.parts[p].downforce_N != null)
    );
    const colors = { mainplane: '#38bdf8', flap1: '#34d399', flap2: '#f472b6', flap3: '#fbbf24', endplate: '#a78bfa', footplate: '#fb923c' };

    this.partsChart = new Chart(ctx, {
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
        onClick: (_evt, elems) => {
          if (elems.length && feasible[elems[0].index]) {
            this.selectTrialById(feasible[elems[0].index].trial_id);
          }
        },
        plugins: { legend: { labels: { color: '#cbd5e1', font: { size: 11 } } } },
        scales: {
          x: { stacked: true, ticks: { color: '#94a3b8' }, grid: { display: false } },
          y: { stacked: true, title: { display: true, text: 'Downforce (N)', color: '#94a3b8' }, ticks: { color: '#94a3b8' }, grid: { color: 'rgba(148,163,184,0.08)' } },
        },
      },
    });
  }

  // -------------------- CARD 2: TORNADO / SENSITIVITY / HYPERVOLUME --------------------
  _renderAnalysisChart() {
    const ctx = document.getElementById('chart-analysis');
    if (!ctx || typeof Chart === 'undefined' || !this.runData) return;
    if (this.analysisChart) this.analysisChart.destroy();
    const pal = this._chartPalette();

    if (this.analysisMode === 'hv') {
      const hvTrace = this.runData.hv_trace || [];
      this.analysisChart = new Chart(ctx, {
        type: 'line',
        data: {
          labels: hvTrace.map(p => `#${p.trial_id}`),
          datasets: [{
            label: '2D Hypervolume',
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
            x: { title: { display: true, text: 'Trial', color: pal.tick }, ticks: { color: pal.tick }, grid: { display: false } },
            y: { title: { display: true, text: '2D Hypervolume', color: pal.tick }, ticks: { color: pal.tick }, grid: { color: pal.grid } },
          },
        },
      });
      return;
    }

    const feasible = (this.runData.trials || []).filter(t => t.feasible && t.downforce_N != null && t.drag_N != null);
    const yKey = this.sensMetric;
    const metricLabels = { lap_time_J: `Lap-Time J (k=${this.lapK.toFixed(1)})`, downforce_N: 'Downforce (N)', drag_N: 'Drag (N)', ld_ratio: 'L/D Ratio' };

    if (this.analysisMode === 'tornado') {
      const paramKeys = [...new Set(feasible.flatMap(t => Object.keys(t.params || {})))].sort();
      const corrs = [];
      for (const pk of paramKeys) {
        const pairs = [];
        for (const t of feasible) {
          const xv = t.params && t.params[pk];
          const yv = this._metricValue(t, yKey);
          if (xv != null && yv != null && Number.isFinite(Number(xv)) && Number.isFinite(yv)) {
            pairs.push([Number(xv), yv]);
          }
        }
        if (pairs.length < 3) continue;
        const mx = pairs.reduce((s, p) => s + p[0], 0) / pairs.length;
        const my = pairs.reduce((s, p) => s + p[1], 0) / pairs.length;
        let num = 0, dx2 = 0, dy2 = 0;
        for (const [x, y] of pairs) {
          const dx = x - mx, dy = y - my;
          num += dx * dy; dx2 += dx * dx; dy2 += dy * dy;
        }
        const r = (dx2 > 0 && dy2 > 0) ? num / Math.sqrt(dx2 * dy2) : 0;
        corrs.push({ key: pk, r });
      }
      corrs.sort((a, b) => Math.abs(b.r) - Math.abs(a.r));

      this.analysisChart = new Chart(ctx, {
        type: 'bar',
        data: {
          labels: corrs.map(c => c.key),
          datasets: [{
            label: `Pearson r vs ${metricLabels[yKey] || yKey}`,
            data: corrs.map(c => Number(c.r.toFixed(3))),
            backgroundColor: corrs.map(c => c.r >= 0 ? 'rgba(16, 185, 129, 0.82)' : 'rgba(239, 68, 68, 0.82)'),
            borderColor: corrs.map(c => c.r >= 0 ? '#059669' : '#dc2626'),
            borderWidth: 1,
            borderRadius: 3,
          }],
        },
        options: {
          indexAxis: 'y',
          responsive: true,
          maintainAspectRatio: false,
          onClick: (_evt, elems) => {
            if (!elems.length) return;
            const picked = corrs[elems[0].index];
            if (picked) {
              this.sensParam = picked.key;
              const sel = document.getElementById('sens-param-select');
              if (sel) sel.value = picked.key;
              this.analysisMode = 'sensitivity';
              this._syncAnalysisControls();
              this._renderAnalysisChart();
            }
          },
          plugins: {
            legend: { display: false },
            tooltip: {
              callbacks: {
                label: (c) => `r = ${c.raw >= 0 ? '+' : ''}${Number(c.raw).toFixed(2)} (click for 1D scatter)`,
              },
            },
          },
          scales: {
            x: {
              min: -1, max: 1,
              title: { display: true, text: `Signed Correlation r vs ${metricLabels[yKey] || yKey} (click bar → scatter)`, color: pal.tick },
              ticks: { color: pal.tick },
              grid: { color: pal.grid },
            },
            y: {
              ticks: { color: pal.text, font: { family: 'JetBrains Mono', size: 10.5 } },
              grid: { display: false },
            },
          },
        },
      });
      return;
    }

    const pKey = this.sensParam;
    const paretoSet = new Set(this.runData.pareto_ids || []);
    const pts = [], pPts = [];
    for (const t of feasible) {
      const xv = t.params && t.params[pKey];
      const yv = this._metricValue(t, yKey);
      if (xv == null || yv == null) continue;
      const pt = { x: Number(xv), y: Number(yv), trial: t };
      if (paretoSet.has(t.trial_id)) pPts.push(pt);
      else pts.push(pt);
    }

    this.analysisChart = new Chart(ctx, {
      type: 'scatter',
      data: {
        datasets: [
          { label: 'Feasible', data: pts, backgroundColor: 'rgba(56, 189, 248, 0.78)', pointRadius: 5 },
          { label: 'Pareto', data: pPts, backgroundColor: '#ef4444', pointRadius: 6 },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        onClick: (_evt, elems) => {
          if (!elems.length) return;
          const raw = this.analysisChart.data.datasets[elems[0].datasetIndex].data[elems[0].index];
          if (raw && raw.trial) this.selectTrialById(raw.trial.trial_id);
        },
        plugins: { legend: { labels: { color: pal.text, font: { size: 11 } } } },
        scales: {
          x: { title: { display: true, text: pKey || 'Parameter', color: pal.tick }, ticks: { color: pal.tick }, grid: { color: pal.grid } },
          y: { title: { display: true, text: metricLabels[yKey] || yKey, color: pal.tick }, ticks: { color: pal.tick }, grid: { color: pal.grid } },
        },
      },
    });
  }

  // -------------------- CARD 3: SELECTED TRIAL FORCE HISTORY --------------------
  _renderTrialForcesChart() {
    const ctx = document.getElementById('chart-trial-forces');
    const sub = document.getElementById('trial-forces-subtitle');
    if (!ctx || typeof Chart === 'undefined') return;
    if (this.forcesChart) this.forcesChart.destroy();

    const tel = this.trialTelemetry;
    const hasData = tel && tel.forces && (tel.forces.iterations || []).length > 0;
    if (!hasData) {
      const msg = this.trialTelemetryStatus || (tel ? 'No force.dat iterations recorded yet' : 'Select a trial to view iteration force history');
      if (sub) sub.textContent = msg;
      this.forcesChart = new Chart(ctx, {
        type: 'line',
        data: { labels: [], datasets: [] },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          plugins: { legend: { display: false }, title: { display: true, text: msg, color: '#64748b', font: { size: 11.5 } } },
        },
      });
      return;
    }

    const f = tel.forces;
    if (sub) sub.textContent = `Trial #${this.selectedTrialId} · ${f.iterations.length} samples (×${tel.sym_factor || 1} full model)`;
    this.forcesChart = new Chart(ctx, {
      type: 'line',
      data: {
        labels: f.iterations,
        datasets: [
          { label: 'Downforce (N)', data: f.downforce_N, borderColor: '#38bdf8', borderWidth: 1.8, pointRadius: 0, yAxisID: 'y', tension: 0.1 },
          { label: 'Drag (N)', data: f.drag_N, borderColor: '#f472b6', borderWidth: 1.6, pointRadius: 0, yAxisID: 'y1', tension: 0.1 },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        plugins: { legend: { labels: { color: '#cbd5e1', font: { size: 11 } } } },
        scales: {
          x: { title: { display: true, text: 'Iteration', color: '#94a3b8' }, ticks: { color: '#94a3b8', maxTicksLimit: 10 }, grid: { display: false } },
          y: { position: 'left', title: { display: true, text: 'Downforce (N)', color: '#38bdf8' }, ticks: { color: '#38bdf8' }, grid: { color: 'rgba(148,163,184,0.08)' } },
          y1: { position: 'right', title: { display: true, text: 'Drag (N)', color: '#f472b6' }, ticks: { color: '#f472b6' }, grid: { drawOnChartArea: false } },
        },
      },
    });
  }

  // -------------------- CARD 4: SELECTED TRIAL EQUATION RESIDUALS --------------------
  _renderTrialResidualsChart() {
    const ctx = document.getElementById('chart-trial-residuals');
    const sub = document.getElementById('trial-residuals-subtitle');
    if (!ctx || typeof Chart === 'undefined') return;
    if (this.residualsChart) this.residualsChart.destroy();

    const tel = this.trialTelemetry;
    const series = (tel && tel.residuals && tel.residuals.series) || {};
    const iters = (tel && tel.residuals && tel.residuals.iterations) || [];
    if (!iters.length || !Object.keys(series).length) {
      const msg = this.trialTelemetryStatus || (tel ? 'No solverInfo.dat residuals recorded yet' : 'Select a trial to view log-scale equation residuals');
      if (sub) sub.textContent = msg;
      this.residualsChart = new Chart(ctx, {
        type: 'line',
        data: { labels: [], datasets: [] },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          plugins: { legend: { display: false }, title: { display: true, text: msg, color: '#64748b', font: { size: 11.5 } } },
        },
      });
      return;
    }

    if (sub) sub.textContent = `Trial #${this.selectedTrialId} · ${Object.keys(series).join(' · ')}`;
    const palette = ['#38bdf8', '#34d399', '#f472b6', '#fbbf24', '#a78bfa', '#fb923c', '#94a3b8'];
    const datasets = Object.entries(series).map(([k, vals], idx) => ({
      label: k,
      data: vals,
      borderColor: palette[idx % palette.length],
      borderWidth: 1.5,
      pointRadius: 0,
      tension: 0.1,
    }));

    this.residualsChart = new Chart(ctx, {
      type: 'line',
      data: { labels: iters, datasets },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        plugins: { legend: { labels: { color: '#cbd5e1', font: { size: 10.5 } } } },
        scales: {
          x: { title: { display: true, text: 'Iteration', color: '#94a3b8' }, ticks: { color: '#94a3b8', maxTicksLimit: 10 }, grid: { display: false } },
          y: { type: 'logarithmic', title: { display: true, text: 'Initial Residual', color: '#94a3b8' }, ticks: { color: '#94a3b8' }, grid: { color: 'rgba(148,163,184,0.1)' } },
        },
      },
    });
  }

  // -------------------- FULL-WIDTH FILTERABLE & SORTABLE TRIALS TABLE --------------------
  _renderTrialsTable(trials, bestId) {
    const tbody = document.getElementById('trials-table-body');
    if (!tbody) return;
    const paretoSet = new Set((this.runData && this.runData.pareto_ids) || []);

    const hasBrush = Object.keys(this.pcpBrushes).length > 0;
    let list = trials.filter(t => {
      if (hasBrush && !this._passesPcpBrushes(t)) return false;
      if (this.trialFilter === 'running') return ['RUNNING', 'SUBMITTED', 'PENDING'].includes(String(t.state || '').toUpperCase());
      if (this.trialFilter === 'pareto') return paretoSet.has(t.trial_id);
      if (this.trialFilter === 'feasible') return Boolean(t.feasible);
      if (this.trialFilter === 'verify') return t.stage === 'verify';
      if (this.trialFilter === 'failed') return !t.feasible && !['RUNNING', 'SUBMITTED', 'PENDING'].includes(String(t.state || '').toUpperCase());
      return true;
    });

    const col = this.sortCol;
    const dir = this.sortDir === 'asc' ? 1 : -1;
    list = [...list].sort((a, b) => {
      const av = a[col], bv = b[col];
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
      const fmt = (v, d = 1) => (v != null && Number.isFinite(Number(v)) ? Number(v).toFixed(d) : '—');
      const stageTag = t.stage === 'verify' ? ' <span class="badge badge-info" style="padding:1px 4px; font-size:9px;">S2</span>' : '';
      const pStar = paretoSet.has(t.trial_id) ? '<span style="color:#fbbf24;">★ </span>' : '';
      tr.innerHTML = `
        <td>${pStar}#${t.trial_id}${stageTag}</td>
        <td>${t.name || ''}${t.sweep_value != null ? ` (${t.sweep_value})` : ''}</td>
        <td><span class="badge ${t.feasible ? 'badge-valid' : (t.state === 'RUNNING' ? 'badge-warn' : 'badge-invalid')}">${t.state}</span></td>
        <td style="color:var(--accent-cyan); font-weight:600;">${fmt(t.downforce_N, 1)}</td>
        <td style="color:#f472b6;">${fmt(t.drag_N, 1)}</td>
        <td style="color:var(--accent-success);">${fmt(t.ld_ratio, 2)}</td>
        <td>${fmt(t.cop_z, 3)}</td>
        <td>${fmt(t.downforce_drift_pct, 2)}</td>
        <td>${t.cell_count ? (t.cell_count / 1e6).toFixed(2) + 'M' : '—'}</td>
        <td>${fmt(t.yplus_mean, 1)}</td>
      `;
      tr.addEventListener('click', () => {
        this.selectTrialById(t.trial_id);
      });
      tbody.appendChild(tr);
    }
  }
}
