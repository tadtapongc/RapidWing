/**
 * Tab 2: CFD Setup (RapidFOAM Integration) controller.
 * Manages the 3D wind-tunnel/wake-box viewer, live RapidFOAM mesh plan preview,
 * full 5-sub-tab RapidFOAM configuration controls, per-surface overrides,
 * single-case launch, and 3-mesh Richardson grid study.
 */

class CfdSetupController {
  constructor(stateRef, { onMutate, onSave, onOpenJson } = {}) {
    this.state = stateRef;
    this.onMutate = onMutate || (() => {});
    this.onSave = onSave || (() => {});
    this.onOpenJson = onOpenJson || (() => {});

    this.viewer = new Wing3DViewer('cfd-viewer-3d');
    this.viewer.showDomain = true;
    this.viewer.showWake = true;
    this.viewer.showCofR = true;
    this.viewer.showRules = false;
    this.viewer.focusTarget = 'domain';

    this.lastPlan = null;
    this.lastStlHash = null;
    this.selectedCardMode = 'fast';
    this._debouncedPlan = debounce(() => this.refreshPlan(false), 260);
    this._bound = false;
  }

  _cfd() {
    if (!this.state.draftConfig) return null;
    if (!this.state.draftConfig.cfd) this.state.draftConfig.cfd = {};
    return this.state.draftConfig.cfd;
  }

  _setNested(section, key, val) {
    const cfd = this._cfd();
    if (!cfd) return;
    if (val === undefined || val === null || val === '') {
      if (cfd[section] && key in cfd[section]) {
        delete cfd[section][key];
        if (Object.keys(cfd[section]).length === 0) delete cfd[section];
      }
    } else {
      if (!cfd[section] || typeof cfd[section] !== 'object') cfd[section] = {};
      cfd[section][key] = val;
    }
  }

  _notify(replan = true) {
    this.updateLauncherSummaryPill();
    this.onMutate();
    if (replan && this.isTabActive()) {
      this._debouncedPlan();
    }
  }

  isTabActive() {
    const el = document.getElementById('tab-cfd');
    return !!(el && el.classList.contains('active'));
  }

  bind() {
    if (this._bound) return;
    this._bound = true;

    // Sub-tab switcher
    document.querySelectorAll('#cfd-subtabs .builder-subtab').forEach(btn => {
      btn.addEventListener('click', () => {
        document.querySelectorAll('#cfd-subtabs .builder-subtab').forEach(b => b.classList.remove('active'));
        document.querySelectorAll('#tab-cfd .builder-pane').forEach(p => p.classList.remove('active'));
        btn.classList.add('active');
        document.getElementById(btn.dataset.cfdSub)?.classList.add('active');
      });
    });

    // Header & action buttons
    document.getElementById('btn-cfd-refresh-plan')?.addEventListener('click', () => this.refreshPlan(true));
    document.getElementById('btn-cfd-recenter')?.addEventListener('click', () => this.viewer.fitView(this.viewer.focusTarget));
    document.getElementById('btn-cfd-open-json')?.addEventListener('click', () => this.onOpenJson());
    document.getElementById('btn-cfd-save-study')?.addEventListener('click', () => this.onSave());
    document.getElementById('btn-goto-cfd-setup')?.addEventListener('click', () => {
      if (typeof switchTab === 'function') switchTab('tab-cfd');
    });

    // 3D Viewer overlay toggles & camera buttons
    const bindChk = (id, key) => {
      document.getElementById(id)?.addEventListener('change', (e) => {
        this.viewer.setOption(key, e.target.checked);
      });
    };
    bindChk('cfd-chk-axes', 'axes');
    bindChk('cfd-chk-domain', 'domain');
    bindChk('cfd-chk-wake', 'wake');
    bindChk('cfd-chk-ground', 'ground');
    bindChk('cfd-chk-flow', 'flow');
    bindChk('cfd-chk-cofr', 'cofr');

    document.getElementById('btn-cfd-fit-domain')?.addEventListener('click', () => {
      document.getElementById('btn-cfd-fit-domain')?.classList.add('active');
      document.getElementById('btn-cfd-fit-model')?.classList.remove('active');
      this.viewer.fitView('domain');
    });
    document.getElementById('btn-cfd-fit-model')?.addEventListener('click', () => {
      document.getElementById('btn-cfd-fit-model')?.classList.add('active');
      document.getElementById('btn-cfd-fit-domain')?.classList.remove('active');
      this.viewer.fitView('model');
    });
    document.querySelectorAll('[data-cfd-cam]').forEach(btn => {
      btn.addEventListener('click', () => this.viewer.setCamera(btn.dataset.cfdCam));
    });

    // Sub-tab 1: Fidelity cards & verify settings
    document.querySelectorAll('#cfd-fidelity-cards .fidelity-card').forEach(card => {
      card.addEventListener('click', () => {
        const val = card.dataset.fidelity;
        this.selectedCardMode = val;
        document.querySelectorAll('#cfd-fidelity-cards .fidelity-card').forEach(c => {
          const isSel = c.dataset.fidelity === val;
          c.classList.toggle('selected', isSel);
          const r = c.querySelector('input[type="radio"]');
          if (r) r.checked = isSel;
        });
        if (val !== 'grid') {
          const cfd = this._cfd();
          if (cfd) {
            cfd.explore_fidelity = val;
            this._notify(true);
          }
        }
        const gridCard = document.getElementById('cfd-grid-study-card');
        if (gridCard) gridCard.style.borderColor = (val === 'grid') ? 'var(--accent-primary)' : '';
      });
    });

    document.getElementById('cfd-verify-fidelity')?.addEventListener('change', (e) => {
      const cfd = this._cfd();
      if (!cfd) return;
      cfd.verify_fidelity = e.target.value;
      this._notify(false);
    });
    this._bindNum('cfd-verify-topk', (v) => {
      const cfd = this._cfd();
      if (cfd) cfd.verify_top_k = Math.max(1, Math.round(v));
    }, false);

    // Sub-tab 2: Flow, Ground, Turbulence & Fluid
    const syncVel = (ms) => {
      const cfd = this._cfd();
      if (!cfd || !Number.isFinite(ms) || ms <= 0) return;
      cfd.velocity = Math.round(ms * 100) / 100;
      const elMs = document.getElementById('cfd-velocity');
      const elKmh = document.getElementById('cfd-velocity-kmh');
      const elSl = document.getElementById('cfd-velocity-slider');
      if (elMs && document.activeElement !== elMs) elMs.value = cfd.velocity;
      if (elKmh && document.activeElement !== elKmh) elKmh.value = (cfd.velocity * 3.6).toFixed(1);
      if (elSl) elSl.value = Math.min(45, Math.max(5, cfd.velocity));
      this._notify(true);
    };
    document.getElementById('cfd-velocity')?.addEventListener('change', (e) => syncVel(parseFloat(e.target.value)));
    document.getElementById('cfd-velocity-kmh')?.addEventListener('change', (e) => syncVel(parseFloat(e.target.value) / 3.6));
    document.getElementById('cfd-velocity-slider')?.addEventListener('input', (e) => syncVel(parseFloat(e.target.value)));

    document.getElementById('cfd-ground-mode')?.addEventListener('change', (e) => {
      const cfd = this._cfd();
      if (!cfd) return;
      cfd.ground_mode = e.target.value;
      this._notify(true);
    });
    this._bindOptNum('cfd-sym-plane', (v) => this._setNested('domain', 'symmetry_plane', v), true);
    document.getElementById('cfd-turb-model')?.addEventListener('change', (e) => {
      this._setNested('turbulence', 'model', e.target.value === 'kOmegaSST' ? null : e.target.value);
      this._notify(true);
    });
    this._bindNum('cfd-turb-intensity', (v) => {
      const cfd = this._cfd();
      if (!cfd) return;
      cfd.turbulence_intensity = v;
      if (cfd.turbulence && 'intensity' in cfd.turbulence) cfd.turbulence.intensity = v;
    }, true);
    this._bindOptNum('cfd-turb-nutratio', (v) => this._setNested('turbulence', 'nut_ratio', v), true);
    this._bindOptNum('cfd-fluid-rho', (v) => this._setNested('fluid', 'rho', v), true);
    this._bindOptNum('cfd-fluid-nu', (v) => this._setNested('fluid', 'nu', v), true);

    // Sub-tab 3: Domain & Ground
    document.getElementById('cfd-domain-mode')?.addEventListener('change', (e) => {
      const cfd = this._cfd();
      if (!cfd) return;
      const mode = e.target.value;
      if (mode === 'rules_box') {
        delete cfd.domain_mode;
        cfd.domain_box = 'auto';
      } else if (mode === 'stl') {
        cfd.domain_mode = 'stl';
        cfd.domain_box = 'auto';
      } else {
        cfd.domain_mode = 'custom';
        const fallback = this.lastPlan?.domain_box || { min: [0, -1.6, -5.0], max: [2.0, 3.3, 2.5] };
        if (!cfd.domain_box || typeof cfd.domain_box !== 'object') {
          cfd.domain_box = { min: [...fallback.min], max: [...fallback.max] };
        }
      }
      this._toggleDomainModeUI(mode, cfd);
      this._notify(true);
    });

    this._bindOptNum('cfd-pad-up', (v) => this._setNested('domain', 'upstream_factor', v), true);
    this._bindOptNum('cfd-pad-down', (v) => this._setNested('domain', 'downstream_factor', v), true);
    this._bindOptNum('cfd-pad-lat', (v) => this._setNested('domain', 'lateral_factor', v), true);
    this._bindOptNum('cfd-pad-top', (v) => {
      this._setNested('domain', 'top_factor', v);
      this._setNested('domain', 'bottom_factor', v);
    }, true);
    this._bindOptNum('cfd-ground-plane', (v) => this._setNested('domain', 'ground_plane', v), true);
    this._bindOptNum('cfd-ground-clearance', (v) => this._setNested('domain', 'ground_clearance', v), true);

    const domMap = [
      ['cfd-dom-xmin', 'min', 0], ['cfd-dom-ymin', 'min', 1], ['cfd-dom-zmin', 'min', 2],
      ['cfd-dom-xmax', 'max', 0], ['cfd-dom-ymax', 'max', 1], ['cfd-dom-zmax', 'max', 2],
    ];
    for (const [id, side, idx] of domMap) {
      this._bindNum(id, (v) => {
        const cfd = this._cfd();
        if (!cfd) return;
        const fb = this.lastPlan?.domain_box || { min: [0, -1.6, -5.0], max: [2.0, 3.3, 2.5] };
        if (!cfd.domain_box || typeof cfd.domain_box !== 'object') {
          cfd.domain_box = { min: [...fb.min], max: [...fb.max] };
        }
        cfd.domain_mode = 'custom';
        cfd.domain_box[side][idx] = v;
      }, true);
    }

    // Sub-tab 4: Mesh & Boundary Layers
    this._bindOptNum('cfd-base-cell', (v) => {
      const cfd = this._cfd();
      if (!cfd) return;
      cfd.base_cell_size = (v === null) ? 'auto' : v;
    }, true);
    this._bindOptNum('cfd-cpl', (v) => this._setNested('mesh_params', 'cells_per_length', v), true);
    this._bindOptNum('cfd-max-level', (v) => this._setNested('mesh_params', 'max_surface_level', v === null ? null : Math.round(v)), true);

    const updateSurfPair = () => {
      const lo = parseInt(document.getElementById('cfd-surf-min')?.value, 10);
      const hi = parseInt(document.getElementById('cfd-surf-max')?.value, 10);
      if (Number.isFinite(lo) && Number.isFinite(hi)) {
        this._setNested('mesh_params', 'surface_level', [lo, Math.max(lo, hi)]);
      } else {
        this._setNested('mesh_params', 'surface_level', null);
      }
      this._notify(true);
    };
    document.getElementById('cfd-surf-min')?.addEventListener('change', updateSurfPair);
    document.getElementById('cfd-surf-max')?.addEventListener('change', updateSurfPair);
    this._bindOptNum('cfd-edge-level', (v) => this._setNested('mesh_params', 'edge_level', v === null ? null : Math.round(v)), true);
    this._bindOptNum('cfd-near-wake', (v) => this._setNested('mesh_params', 'near_wake_level', v === null ? null : Math.round(v)), true);
    this._bindOptNum('cfd-far-wake', (v) => this._setNested('mesh_params', 'far_wake_level', v === null ? null : Math.round(v)), true);
    this._bindOptNum('cfd-feature-cells', (v) => this._setNested('mesh_params', 'feature_cells', v), true);
    document.getElementById('cfd-grading')?.addEventListener('change', (e) => {
      this._setNested('mesh_params', 'grading', e.target.value === 'off' ? null : e.target.value);
      this._notify(true);
    });
    this._bindOptNum('cfd-grading-ratio', (v) => this._setNested('mesh_params', 'grading_ratio', v), true);
    this._bindOptNum('cfd-feature-angle', (v) => this._setNested('mesh_params', 'resolveFeatureAngle', v), true);

    const bindMeshBool = (id, section, key) => {
      document.getElementById(id)?.addEventListener('change', (e) => {
        this._setNested(section, key, !!e.target.checked);
        this._notify(true);
      });
    };
    bindMeshBool('cfd-auto-gap', 'mesh_params', 'auto_gap');
    bindMeshBool('cfd-auto-size', 'mesh_params', 'auto_size');
    bindMeshBool('cfd-auto-fangle', 'mesh_params', 'auto_feature_angle');
    bindMeshBool('cfd-multiregion-snap', 'snap', 'multiRegionFeatureSnap');

    document.getElementById('btn-cfd-clear-persurf')?.addEventListener('click', () => {
      const cfd = this._cfd();
      if (!cfd) return;
      delete cfd.mesh_regions;
      this._notify(true);
    });

    document.getElementById('cfd-bl-mode')?.addEventListener('change', (e) => {
      const mode = e.target.value;
      const cfd = this._cfd();
      if (!cfd) return;
      if (!cfd.layers) cfd.layers = {};
      if (mode === 'yplus') {
        cfd.layers.relativeSizes = false;
        delete cfd.layers.first_layer_thickness;
        if (cfd.layers.y_plus_target == null) cfd.layers.y_plus_target = 30;
      } else if (mode === 'absolute') {
        cfd.layers.relativeSizes = false;
        cfd.layers.y_plus_target = null;
        if (cfd.layers.first_layer_thickness == null) cfd.layers.first_layer_thickness = 0.0003;
      } else {
        cfd.layers.relativeSizes = true;
        cfd.layers.y_plus_target = null;
        if (cfd.layers.first_layer_thickness == null) cfd.layers.first_layer_thickness = 0.3;
      }
      this.renderFromDraft();
      this._notify(true);
    });
    this._bindOptNum('cfd-bl-nlayers', (v) => this._setNested('layers', 'n_layers', v === null ? null : Math.max(0, Math.round(v))), true);
    this._bindOptNum('cfd-bl-exp', (v) => this._setNested('layers', 'expansion_ratio', v), true);
    this._bindOptNum('cfd-bl-yplus', (v) => this._setNested('layers', 'y_plus_target', v), true);
    this._bindOptNum('cfd-bl-first', (v) => this._setNested('layers', 'first_layer_thickness', v), true);
    this._bindOptNum('cfd-bl-minthick', (v) => this._setNested('layers', 'min_thickness', v), true);
    this._bindOptNum('cfd-bl-minratio', (v) => this._setNested('layers', 'min_thickness_ratio', v), true);
    this._bindOptNum('cfd-bl-maxstack', (v) => this._setNested('layers', 'max_stack_m', v === null ? null : Math.round((v / 1000.0) * 1e6) / 1e6), true);
    this._bindOptNum('cfd-bl-gnd-nlayers', (v) => this._setNested('layers', 'ground_n_layers', v === null ? null : Math.max(0, Math.round(v))), true);
    bindMeshBool('cfd-bl-gnd-en', 'layers', 'ground_layers');
    bindMeshBool('cfd-bl-twopass', 'layers', 'two_pass');
    bindMeshBool('cfd-bl-yplusfit', 'layers', 'y_plus_fit');

    // Sub-tab 5: Solver, Monitor, Force Refs, Field Outputs & SLURM
    this._bindOptNum('cfd-solver-endtime', (v) => this._setNested('solver', 'end_time', v === null ? null : Math.round(v)), true);
    this._bindOptNum('cfd-solver-write', (v) => this._setNested('solver', 'write_interval', v === null ? null : Math.round(v)), false);
    this._bindOptNum('cfd-solver-purge', (v) => this._setNested('solver', 'purge_write', v === null ? null : Math.max(0, Math.round(v))), false);
    document.getElementById('cfd-solver-reconstruct')?.addEventListener('change', (e) => {
      this._setNested('solver', 'reconstruct', e.target.value || null);
      this._notify(false);
    });
    this._bindOptNum('cfd-mon-window', (v) => this._setNested('monitor', 'window', v === null ? null : Math.round(v)), false);
    this._bindOptNum('cfd-mon-thresh', (v) => this._setNested('monitor', 'threshold', v), false);
    this._bindOptNum('cfd-mon-miniters', (v) => this._setNested('monitor', 'min_iters', v === null ? null : Math.round(v)), false);
    bindMeshBool('cfd-mon-faildiv', 'monitor', 'fail_on_divergence');

    this._bindOptNum('cfd-ref-aref', (v) => this._setNested('force_refs', 'Aref', v === null ? 1.0 : v), false);
    this._bindOptNum('cfd-ref-lref', (v) => this._setNested('force_refs', 'lRef', v === null ? 1.0 : v), false);

    const cofrIds = ['cfd-cofr-x', 'cfd-cofr-y', 'cfd-cofr-z'];
    for (const id of cofrIds) {
      document.getElementById(id)?.addEventListener('change', () => {
        const cfd = this._cfd();
        if (!cfd) return;
        const vals = cofrIds.map(cid => document.getElementById(cid)?.value?.trim());
        if (vals.every(v => !v)) {
          this._setNested('force_refs', 'CofR', 'auto');
        } else {
          const parsed = vals.map(v => parseFloat(v) || 0.0);
          this._setNested('force_refs', 'CofR', parsed);
        }
        this._notify(true);
      });
    }
    bindMeshBool('cfd-fo-yplus', 'field_outputs', 'y_plus');
    bindMeshBool('cfd-fo-wss', 'field_outputs', 'wall_shear_stress');
    bindMeshBool('cfd-fo-minmax', 'field_outputs', 'field_min_max');
    bindMeshBool('cfd-fo-vort', 'field_outputs', 'vorticity');

    this._bindNum('cfd-nprocs', (v) => {
      const cfd = this._cfd();
      if (cfd) cfd.n_procs = Math.max(1, Math.round(v));
    }, false);
    document.getElementById('cfd-parallel-method')?.addEventListener('change', (e) => {
      this._setNested('parallel', 'method', e.target.value === 'scotch' ? null : e.target.value);
      this._notify(false);
    });
    this._bindOptNum('cfd-slurm-cpus', (v) => this._setNested('slurm', 'cpus_per_task', v === null ? null : Math.max(1, Math.round(v))), false);
    const bindSlurmStr = (id, key) => {
      document.getElementById(id)?.addEventListener('change', (e) => {
        const val = e.target.value.trim();
        this._setNested('slurm', key, val || null);
        this._notify(false);
      });
    };
    bindSlurmStr('cfd-slurm-partition', 'partition');
    bindSlurmStr('cfd-slurm-qos', 'qos');
    bindSlurmStr('cfd-slurm-time', 'time');
    bindSlurmStr('cfd-slurm-mem', 'mem_per_cpu');
    bindSlurmStr('cfd-slurm-exclude', 'exclude');
    bindSlurmStr('cfd-slurm-source', 'openfoam_source');
    document.getElementById('cfd-slurm-modules')?.addEventListener('change', (e) => {
      const mods = e.target.value.split(',').map(s => s.trim()).filter(Boolean);
      this._setNested('slurm', 'openfoam_module', mods.length ? mods : null);
      this._notify(false);
    });

    // Single-case & Grid-study execution buttons
    document.getElementById('btn-cfd-build-single')?.addEventListener('click', () => this.runSingleCase(false));
    document.getElementById('btn-cfd-submit-single')?.addEventListener('click', () => this.runSingleCase(true));
    document.getElementById('btn-cfd-grid-local')?.addEventListener('click', () => this.runGridStudy(false));
    document.getElementById('btn-cfd-grid-hpc')?.addEventListener('click', () => this.runGridStudy(true));
  }

  _bindNum(id, setter, replan) {
    document.getElementById(id)?.addEventListener('change', (e) => {
      const v = parseFloat(e.target.value);
      if (!Number.isFinite(v)) return;
      setter(v);
      this._notify(replan);
    });
  }

  _bindOptNum(id, setter, replan) {
    document.getElementById(id)?.addEventListener('change', (e) => {
      const raw = String(e.target.value ?? '').trim();
      if (raw === '') {
        setter(null);
      } else {
        const v = parseFloat(raw);
        if (!Number.isFinite(v)) return;
        setter(v);
      }
      this._notify(replan);
    });
  }

  _toggleDomainModeUI(mode, cfd) {
    const padGrp = document.getElementById('cfd-domain-padding-group');
    const custGrp = document.getElementById('cfd-domain-custom-group');
    if (padGrp) padGrp.style.display = (mode === 'custom') ? 'none' : '';
    if (custGrp) custGrp.style.display = (mode === 'custom') ? '' : 'none';
    if (mode === 'custom' && cfd?.domain_box && typeof cfd.domain_box === 'object') {
      const mn = cfd.domain_box.min || [0, -1.6, -5];
      const mx = cfd.domain_box.max || [2, 3.3, 2.5];
      const vals = {
        'cfd-dom-xmin': mn[0], 'cfd-dom-ymin': mn[1], 'cfd-dom-zmin': mn[2],
        'cfd-dom-xmax': mx[0], 'cfd-dom-ymax': mx[1], 'cfd-dom-zmax': mx[2],
      };
      for (const [id, v] of Object.entries(vals)) {
        const el = document.getElementById(id);
        if (el) el.value = v;
      }
    }
  }

  renderFromDraft() {
    const cfg = this.state.draftConfig;
    if (!cfg) return;
    const cfd = cfg.cfd || {};
    const mp = cfd.mesh_params || {};
    const ly = cfd.layers || {};
    const sl = cfd.solver || {};
    const mn = cfd.monitor || {};
    const dom = cfd.domain || {};
    const tb = cfd.turbulence || {};
    const fl = cfd.fluid || {};
    const fr = cfd.force_refs || {};
    const fo = cfd.field_outputs || {};
    const slurm = cfd.slurm || {};

    const setVal = (id, v) => {
      const el = document.getElementById(id);
      if (el) el.value = (v === undefined || v === null) ? '' : v;
    };
    const setChk = (id, v) => {
      const el = document.getElementById(id);
      if (el) el.checked = !!v;
    };

    // Fidelity cards
    const expFid = cfd.explore_fidelity || 'fast';
    const cardMode = this.selectedCardMode === 'grid' ? 'grid' : expFid;
    document.querySelectorAll('#cfd-fidelity-cards .fidelity-card').forEach(c => {
      const isSel = c.dataset.fidelity === cardMode;
      c.classList.toggle('selected', isSel);
      const r = c.querySelector('input[type="radio"]');
      if (r) r.checked = isSel;
    });
    setVal('cfd-verify-fidelity', cfd.verify_fidelity || 'standard');
    setVal('cfd-verify-topk', cfd.verify_top_k ?? 5);

    const studyName = cfg.study_name || 'wing';
    const scEl = document.getElementById('cfd-single-case-name');
    if (scEl && (!scEl.dataset.userEdited)) scEl.value = `${studyName}_single`;
    const gsEl = document.getElementById('cfd-grid-name');
    if (gsEl && (!gsEl.dataset.userEdited)) gsEl.value = `${studyName}_grid`;

    // Flow & Air
    const vel = Number(cfd.velocity ?? 20.0);
    setVal('cfd-velocity', vel);
    setVal('cfd-velocity-kmh', (vel * 3.6).toFixed(1));
    const slEl = document.getElementById('cfd-velocity-slider');
    if (slEl) slEl.value = Math.min(45, Math.max(5, vel));
    setVal('cfd-ground-mode', cfd.ground_mode || 'slip');
    setVal('cfd-sym-plane', dom.symmetry_plane ?? '');
    setVal('cfd-turb-model', tb.model || 'kOmegaSST');
    setVal('cfd-turb-intensity', cfd.turbulence_intensity ?? tb.intensity ?? 0.005);
    setVal('cfd-turb-nutratio', tb.nut_ratio ?? '');
    setVal('cfd-fluid-rho', fl.rho ?? '');
    setVal('cfd-fluid-nu', fl.nu ?? '');

    // Domain
    let dMode = cfd.domain_mode;
    if (!dMode) {
      dMode = (cfd.domain_box && typeof cfd.domain_box === 'object') ? 'custom' : 'rules_box';
    }
    setVal('cfd-domain-mode', dMode);
    this._toggleDomainModeUI(dMode, cfd);
    setVal('cfd-pad-up', dom.upstream_factor ?? '');
    setVal('cfd-pad-down', dom.downstream_factor ?? '');
    setVal('cfd-pad-lat', dom.lateral_factor ?? '');
    setVal('cfd-pad-top', dom.top_factor ?? '');
    setVal('cfd-ground-plane', dom.ground_plane ?? '');
    setVal('cfd-ground-clearance', dom.ground_clearance ?? '');

    // Mesh & Layers
    setVal('cfd-base-cell', (cfd.base_cell_size === 'auto' || cfd.base_cell_size == null) ? '' : cfd.base_cell_size);
    setVal('cfd-cpl', mp.cells_per_length ?? '');
    setVal('cfd-max-level', mp.max_surface_level ?? 6);
    setVal('cfd-surf-min', Array.isArray(mp.surface_level) ? mp.surface_level[0] : '');
    setVal('cfd-surf-max', Array.isArray(mp.surface_level) ? mp.surface_level[1] : '');
    setVal('cfd-edge-level', mp.edge_level ?? '');
    setVal('cfd-near-wake', mp.near_wake_level ?? '');
    setVal('cfd-far-wake', mp.far_wake_level ?? '');
    setVal('cfd-feature-cells', mp.feature_cells ?? '');
    setVal('cfd-grading', mp.grading || 'off');
    setVal('cfd-grading-ratio', mp.grading_ratio ?? '');
    setVal('cfd-feature-angle', mp.resolveFeatureAngle ?? '');
    setChk('cfd-auto-gap', mp.auto_gap !== false);
    setChk('cfd-auto-size', mp.auto_size !== false);
    setChk('cfd-auto-fangle', mp.auto_feature_angle !== false);
    setChk('cfd-multiregion-snap', (cfd.snap || {}).multiRegionFeatureSnap !== false);

    let blMode = 'yplus';
    if (ly.relativeSizes === true) blMode = 'relative';
    else if (ly.y_plus_target == null && ly.first_layer_thickness != null) blMode = 'absolute';
    setVal('cfd-bl-mode', blMode);
    setVal('cfd-bl-nlayers', ly.n_layers ?? 4);
    setVal('cfd-bl-exp', ly.expansion_ratio ?? 1.15);
    setVal('cfd-bl-yplus', ly.y_plus_target ?? '');
    setVal('cfd-bl-first', ly.first_layer_thickness ?? '');
    setVal('cfd-bl-minthick', ly.min_thickness ?? '');
    setVal('cfd-bl-minratio', ly.min_thickness_ratio ?? '');
    setVal('cfd-bl-maxstack', (typeof ly.max_stack_m === 'number') ? +(ly.max_stack_m * 1000).toFixed(3) : '');
    setVal('cfd-bl-gnd-nlayers', ly.ground_n_layers ?? '');
    setChk('cfd-bl-gnd-en', ly.ground_layers ?? (cfd.ground_mode === 'moving'));
    setChk('cfd-bl-twopass', ly.two_pass !== false);
    setChk('cfd-bl-yplusfit', !!ly.y_plus_fit);

    // Solver, Refs & SLURM
    setVal('cfd-solver-endtime', sl.end_time ?? '');
    setVal('cfd-solver-write', sl.write_interval ?? '');
    setVal('cfd-solver-purge', sl.purge_write ?? '');
    setVal('cfd-solver-reconstruct', sl.reconstruct ?? '');
    setVal('cfd-mon-window', mn.window ?? '');
    setVal('cfd-mon-thresh', mn.threshold ?? '');
    setVal('cfd-mon-miniters', mn.min_iters ?? '');
    setChk('cfd-mon-faildiv', mn.fail_on_divergence !== false);

    setVal('cfd-ref-aref', fr.Aref ?? 1.0);
    setVal('cfd-ref-lref', fr.lRef ?? 1.0);
    const cofrArr = Array.isArray(fr.CofR) ? fr.CofR : null;
    setVal('cfd-cofr-x', cofrArr ? cofrArr[0] : '');
    setVal('cfd-cofr-y', cofrArr ? cofrArr[1] : '');
    setVal('cfd-cofr-z', cofrArr ? cofrArr[2] : '');
    setChk('cfd-fo-yplus', fo.y_plus !== false);
    setChk('cfd-fo-wss', fo.wall_shear_stress !== false);
    setChk('cfd-fo-minmax', fo.field_min_max !== false);
    setChk('cfd-fo-vort', !!fo.vorticity);

    const par = cfd.parallel || {};
    setVal('cfd-nprocs', cfd.n_procs ?? 16);
    setVal('cfd-parallel-method', par.method || 'scotch');
    setVal('cfd-slurm-cpus', slurm.cpus_per_task ?? '');
    setVal('cfd-slurm-partition', slurm.partition ?? '');
    setVal('cfd-slurm-qos', slurm.qos ?? '');
    setVal('cfd-slurm-time', slurm.time ?? '');
    setVal('cfd-slurm-mem', slurm.mem_per_cpu ?? '');
    setVal('cfd-slurm-exclude', slurm.exclude ?? '');
    setVal('cfd-slurm-source', slurm.openfoam_source ?? '');
    setVal('cfd-slurm-modules', Array.isArray(slurm.openfoam_module) ? slurm.openfoam_module.join(', ') : (slurm.openfoam_module ?? ''));

    this.updateLauncherSummaryPill();
  }

  updateLauncherSummaryPill() {
    const el = document.getElementById('launcher-cfd-summary-text');
    if (!el || !this.state.draftConfig) return;
    const cfd = this.state.draftConfig.cfd || {};
    const fid = cfd.explore_fidelity || 'fast';
    const vel = Number(cfd.velocity ?? 20).toFixed(0);
    const gm = cfd.ground_mode || 'slip';
    const np = cfd.n_procs ?? 16;
    const bc = (cfd.base_cell_size === 'auto' || cfd.base_cell_size == null) ? 'auto cell' : `${cfd.base_cell_size}m`;
    const dm = (cfd.domain_box && typeof cfd.domain_box === 'object') ? 'custom domain' : (cfd.domain_mode === 'stl' ? 'auto(STL)' : 'auto(rules)');
    el.textContent = `CFD: ${fid} mesh · ${vel} m/s · ${gm} · ${np} cores · ${bc} · ${dm}`;
  }

  /** Forget the plan and 3D model of the study being left (see switchStudy in app.js). */
  clearForStudySwitch() {
    this.lastPlan = null;
    this.lastStlHash = null;
    if (this.viewer) this.viewer.clearModel();
    const alerts = document.getElementById('cfd-plan-alerts');
    if (alerts) alerts.innerHTML = '<div class="cfd-alert-line">Loading study…</div>';
  }

  async onTabActivated() {
    this.renderFromDraft();
    this.viewer.init();
    setTimeout(() => this.viewer.resize(), 40);
    await this.refreshPlan(true);
  }

  async refreshPlan(reloadStls = false) {
    if (!this.state.draftConfig) return;
    const body = {
      study_file: this.state.currentStudy ? this.state.currentStudy.file : 'rear_wing_3elem.json',
      study_config: this.state.draftConfig,
      params: this.state.params,
      airfoil_overrides: this.state.airfoilOverrides,
      attitude: this.state.attitude,
    };

    const gen = this.state.studyGen;
    try {
      const plan = await api('/api/cfd/plan-preview', {
        method: 'POST',
        body: JSON.stringify(body),
      });
      if (gen !== this.state.studyGen) return;  // the study changed while this was in flight
      this.lastPlan = plan;
      this._renderPlanMetrics(plan);
      this._renderPerSurfaceTable(plan.per_surface || []);

      // Reload 3D wing STLs only if hash changed or first time
      if (reloadStls || this.lastStlHash !== plan.design_hash) {
        const bundle = await api('/api/design/stl-bundle', {
          method: 'POST',
          body: JSON.stringify(body),
        });
        if (gen !== this.state.studyGen) return;
        this.viewer.loadSTLBundle(bundle);
        this.lastStlHash = plan.design_hash;
      }

      this.viewer.setCfdOverlays({
        domainBox: plan.domain_box,
        wakeBoxes: plan.mesh_params?.refinement_regions || [],
        cofr: plan.force_refs?.CofR,
        groundMode: plan.ground_mode,
        symmetryPlane: plan.symmetry_plane,
      });
      if (reloadStls) {
        this.viewer.fitView(this.viewer.focusTarget);
      }
    } catch (err) {
      if (gen !== this.state.studyGen) return;
      const alerts = document.getElementById('cfd-plan-alerts');
      if (alerts) {
        alerts.innerHTML = `<div class="cfd-alert-line err">Could not compute the mesh plan: ${esc(err.message)}</div>`;
      }
    }
  }

  _renderPlanMetrics(plan) {
    const mp = plan.mesh_params || {};
    const lr = plan.layers?.resolved || {};
    const db = plan.domain_box;

    const setTxt = (id, t) => { const e = document.getElementById(id); if (e) e.textContent = t; };
    setTxt('cfd-plan-elapsed', `${plan.elapsed_ms ?? '--'} ms · ${plan.fidelity}`);
    setTxt('cfd-kpi-basecell', mp.base_cell_size != null ? `${(mp.base_cell_size * 1000).toFixed(1)} mm` : '--');
    const bc = mp.block_cells || [];
    const totalM = mp.block_cell_count ? `${(mp.block_cell_count / 1e6).toFixed(2)}M` : '--';
    setTxt('cfd-kpi-blockcells', bc.length === 3 ? `${totalM} (${bc.join('×')})` : totalM);

    const stackMm = typeof lr.stack === 'number' ? `${(lr.stack * 1000).toFixed(2)} mm` : '--';
    const clampedTag = lr.gap_clamped ? ' (limited by gap)' : '';
    setTxt('cfd-kpi-stack', `${plan.layers?.n_layers ?? '?'} layers · ${stackMm}${clampedTag}`);

    const yp = typeof lr.y_plus_effective === 'number' ? lr.y_plus_effective.toFixed(1) : '--';
    const ypTgt = plan.layers?.y_plus_target ? ` / ${plan.layers.y_plus_target}` : '';
    setTxt('cfd-kpi-yplus', `${yp}${ypTgt}`);

    if (db && db.min && db.max) {
      const dx = (db.max[0] - db.min[0]).toFixed(2);
      const dy = (db.max[1] - db.min[1]).toFixed(2);
      const dz = (db.max[2] - db.min[2]).toFixed(2);
      setTxt('cfd-domain-dims-badge', `Domain ${dx} × ${dy} × ${dz} m · Y ${db.min[1]} to ${db.max[1]} · Z ${db.min[2]} to ${db.max[2]}`);
    }

    const alerts = document.getElementById('cfd-plan-alerts');
    if (alerts) {
      const lines = [];
      for (const e of (plan.errors || [])) {
        lines.push(`<div class="cfd-alert-line err">${esc(e)}</div>`);
      }
      if (lr.gap_clamped) {
        lines.push(`<div class="cfd-alert-line ok">Prism layers are limited to ${(lr.max_stack_m * 1000).toFixed(2)} mm so they fit the slot gaps.</div>`);
      }
      if (mp.refinement_regions?.length) {
        const nw = mp.refinement_regions.find(r => r.name === 'nearWakeBox');
        if (nw) {
          lines.push(`<div class="cfd-alert-line ok">Near-wake box Y ${nw.min[1]} to ${nw.max[1]}, Z ${nw.min[2]} to ${nw.max[2]}. The solver runs up to ${plan.solver?.end_time ?? 'the preset number of'} iterations.</div>`);
        }
      }
      for (const w of (plan.warnings || [])) {
        lines.push(`<div class="cfd-alert-line warn">${esc(w)}</div>`);
      }
      if (!lines.length) {
        lines.push('<div class="cfd-alert-line ok">The configuration is valid and ready to generate or run.</div>');
      }
      alerts.innerHTML = lines.join('');
    }
  }

  _renderPerSurfaceTable(rows) {
    const tbody = document.getElementById('cfd-persurf-tbody');
    if (!tbody) return;
    const cfd = this._cfd() || {};
    const regions = cfd.mesh_regions || {};
    tbody.innerHTML = '';

    for (const row of rows) {
      const ov = regions[row.name] || {};
      const tr = document.createElement('tr');
      const slOv = Array.isArray(ov.surface_level) ? ov.surface_level : null;
      tr.innerHTML = `
        <td>${esc(row.name)}${row.overridden ? ' <span title="Overridden">*</span>' : ''}</td>
        <td><input type="number" min="1" max="8" step="1" data-ps="lo" value="${slOv ? slOv[0] : ''}" placeholder="${row.surface_level[0]}"></td>
        <td><input type="number" min="1" max="9" step="1" data-ps="hi" value="${slOv ? slOv[1] : ''}" placeholder="${row.surface_level[1]}"></td>
        <td><input type="number" min="1" max="9" step="1" data-ps="edge" value="${ov.edge_level ?? ''}" placeholder="${row.edge_level}"></td>
        <td><input type="number" min="0" max="25" step="1" data-ps="nl" value="${ov.n_layers ?? ''}" placeholder="${row.n_layers}"></td>
      `;
      tr.querySelectorAll('input').forEach(inp => {
        inp.addEventListener('change', () => {
          const curCfd = this._cfd();
          if (!curCfd) return;
          if (!curCfd.mesh_regions) curCfd.mesh_regions = {};
          const loVal = tr.querySelector('[data-ps="lo"]').value.trim();
          const hiVal = tr.querySelector('[data-ps="hi"]').value.trim();
          const edVal = tr.querySelector('[data-ps="edge"]').value.trim();
          const nlVal = tr.querySelector('[data-ps="nl"]').value.trim();
          const entry = {};
          if (loVal !== '' || hiVal !== '') {
            const lo = loVal !== '' ? parseInt(loVal, 10) : row.surface_level[0];
            const hi = hiVal !== '' ? parseInt(hiVal, 10) : Math.max(lo, row.surface_level[1]);
            entry.surface_level = [lo, Math.max(lo, hi)];
          }
          if (edVal !== '') entry.edge_level = parseInt(edVal, 10);
          if (nlVal !== '') entry.n_layers = parseInt(nlVal, 10);
          if (Object.keys(entry).length > 0) {
            curCfd.mesh_regions[row.name] = entry;
          } else {
            delete curCfd.mesh_regions[row.name];
            if (Object.keys(curCfd.mesh_regions).length === 0) delete curCfd.mesh_regions;
          }
          this._notify(true);
        });
      });
      tbody.appendChild(tr);
    }
  }

  async runSingleCase(submitHpc) {
    if (!this.state.draftConfig) return;
    if (submitHpc && !this.state.sshConnected) {
      toast('Connect to the cluster first', 'err');
      return;
    }
    const outName = document.getElementById('cfd-single-case-name')?.value?.trim() || 'studio_single';
    toast(submitHpc ? `Generating & submitting ${outName} on the cluster…` : `Generating OpenFOAM case ${outName}…`);
    try {
      const res = await api('/api/cfd/run-single', {
        method: 'POST',
        body: JSON.stringify({
          study_file: this.state.currentStudy ? this.state.currentStudy.file : 'rear_wing_3elem.json',
          study_config: this.state.draftConfig,
          params: this.state.params,
          airfoil_overrides: this.state.airfoilOverrides,
          attitude: this.state.attitude,
          out_name: outName,
          submit_hpc: submitHpc,
        }),
      });
      if (res.submitted) {
        toast(`Submitted SLURM job ${res.job_id} (${res.remote_case_dir})`, 'ok');
      } else {
        toast(`Case ready at ${res.case_dir}`, 'ok');
      }
    } catch (err) {
      toast(`Case build failed: ${err.message}`, 'err');
    }
  }

  async runGridStudy(submitHpc) {
    if (!this.state.draftConfig) return;
    if (submitHpc && !this.state.sshConnected) {
      toast('Connect to the cluster first', 'err');
      return;
    }
    const outName = document.getElementById('cfd-grid-name')?.value?.trim() || 'rw26_grid_study';
    const basePreset = document.getElementById('cfd-grid-base-preset')?.value || 'standard';
    const rawLevels = (document.getElementById('cfd-grid-levels')?.value || '20, 30, 45')
      .split(',')
      .map(s => parseInt(s.trim(), 10))
      .filter(n => Number.isFinite(n) && n >= 5);
    const coRefine = document.getElementById('cfd-grid-corefine')?.value === 'true';

    toast(submitHpc ? `Generating & submitting ${rawLevels.length} grid-study cases on the cluster…` : `Generating ${rawLevels.length} grid-study cases…`);
    try {
      const res = await api('/api/cfd/grid-study', {
        method: 'POST',
        body: JSON.stringify({
          study_file: this.state.currentStudy ? this.state.currentStudy.file : 'rear_wing_3elem.json',
          study_config: this.state.draftConfig,
          params: this.state.params,
          airfoil_overrides: this.state.airfoilOverrides,
          attitude: this.state.attitude,
          out_name: outName,
          base_preset: basePreset,
          levels: rawLevels,
          co_refine_surface: coRefine,
          submit_hpc: submitHpc,
        }),
      });
      if (submitHpc) {
        const ids = (res.cases || []).map(c => c.job_id).filter(Boolean).join(', ');
        toast(`Grid study submitted (${res.cases.length} SLURM jobs: ${ids})`, 'ok');
      } else {
        toast(`Generated ${res.cases.length} grid-study cases in ${res.study_dir}`, 'ok');
      }
    } catch (err) {
      toast(`Grid study failed: ${err.message}`, 'err');
    }
  }
}
