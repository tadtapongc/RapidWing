/** Cluster & jobs tab, a port of RapidFOAM Studio's: connection, SLURM queue and free capacity per node. */

const RESOURCES_REFRESH_MS = 30000; // one slower SSH command, so less often than the queue
const QUEUE_REFRESH_MS = 5000;

const clusterTab = { jobs: [], speeds: {}, resources: null, resourcesAt: 0, queueBusy: false, resourcesBusy: false };

const clusterTabActive = () => document.getElementById('tab-cluster').classList.contains('active');
const formatGB = mb => (mb == null || !Number.isFinite(mb) ? '? GB' : `${Math.round(mb / 1024)} GB`);

/** The four cards at the top; before the first login they show the saved settings. */
async function renderClusterSummary() {
  const st = state.sshConnected ? state.cluster : await api('/api/cluster/saved-config').catch(() => ({}));
  const show = (id, text) => { document.getElementById(id).textContent = text; };
  const savedFolder = st.remote_base_path && st.member_name
    ? `${st.remote_base_path}/${st.member_name}/RapidWing` : st.remote_rapidwing_root;
  show('disp-cluster-host', st.host || 'Not configured');
  show('disp-cluster-user', st.username || '--');
  show('disp-remote-repo', st.remote_workspace || savedFolder || '--');
  let status = 'Disconnected';
  if (state.sshConnected) status = st.slurm_available === false ? 'SLURM not found' : 'Active & Ready';
  else if (state.clusterLost) status = 'Connection lost';
  show('disp-slurm-status', status);
}

/** Give the cluster this computer's code. Every launch does this too; here it shows and saves the wait. */
async function syncClusterCode() {
  const show = (text, version = '', title = '') => {
    const el = document.getElementById('disp-code-sync');
    el.textContent = text;
    el.title = title;
    document.getElementById('disp-code-version').textContent = version;
  };
  if (!state.sshConnected) {
    show('--');
    return;
  }
  show('Syncing…');
  try {
    const c = await api('/api/cluster/sync-code', { method: 'POST' });
    show('Same as this computer', `RapidWing ${c.rapidwing.slice(0, 7)} · RapidFOAM ${c.rapidfoam.slice(0, 7)}`,
      `Version ${c.version}, uncommitted edits included\n${c.path}`);
  } catch (err) {
    show('Not synced', err.message);
  }
}

async function refreshSlurmQueue() {
  const kpi = document.getElementById('run-kpi-slurm');
  const kpiSub = document.getElementById('run-kpi-slurm-sub');
  if (!state.sshConnected) {
    clusterTab.jobs = [];
    clusterTab.resources = null;
    state.lastSlurmJobs = [];
    kpi.textContent = '0';
    kpiSub.textContent = 'Disconnected';
    renderQueueTable();
    renderResources();
    return;
  }
  if (clusterTab.queueBusy) return;
  clusterTab.queueBusy = true;
  try {
    const data = await api('/api/cluster/queue');
    if (!data.connected) {
      await syncClusterStatus(); // the session dropped, or a key login just came back
      if (state.sshConnected) return;
      clusterTab.resources = null;
      renderResources();
    }
    clusterTab.jobs = data.jobs || [];
    state.lastSlurmJobs = clusterTab.jobs;
    studioUX.updateHpcTicker({ runData: state.pareto?.runData, slurmJobs: clusterTab.jobs });
    kpi.textContent = String(clusterTab.jobs.length);
    kpiSub.textContent = clusterTab.jobs.length ? 'running or queued' : 'Queue is idle';
    renderQueueTable();
  } catch (err) {
    kpiSub.textContent = 'Queue not available'; // keep the last table and try again
    kpiSub.title = err.message;
  } finally {
    clusterTab.queueBusy = false;
  }
}

function jobOwnerTag(job) {
  if (!state.cluster?.remote_base_path) return '';
  if (job.mine) return '<span class="job-owner-tag is-mine">Yours</span>';
  if (job.member) return `<span class="job-owner-tag">${esc(job.member)}</span>`;
  return '<span class="job-owner-tag" title="It runs outside the team\'s member folders">Other folder</span>';
}

function renderQueueTable() {
  const tbody = document.getElementById('slurm-queue-tbody');
  if (!clusterTab.jobs.length) {
    const text = state.sshConnected ? 'No active cluster jobs found.' : 'Connect to the cluster to see its queue.';
    tbody.innerHTML = `<tr><td colspan="9" class="empty-cell">${text}</td></tr>`;
    return;
  }
  const details = clusterTab.resources?.jobs || {};
  tbody.innerHTML = clusterTab.jobs.map((job) => {
    const running = job.state === 'RUNNING';
    const extra = details[job.job_id] || {};
    // squeue's %R: the node a job runs on, or "(Reason)" while it waits.
    const reason = extra.reason || String(job.reason || '').replace(/^\(|\)$/g, '');
    return `<tr>
      <td><strong>${esc(job.job_id)}</strong></td>
      <td>${esc(job.name)}${jobOwnerTag(job)}</td>
      <td>${esc(job.partition)}</td>
      <td><span class="${running ? 'tag-running' : 'tag-pending'}">${esc(job.state)}</span></td>
      <td class="nowrap">${extra.cpus ? `${esc(extra.cpus)} cores · ${formatGB(extra.mem_mb)}` : '—'}</td>
      <td class="nowrap">${esc(job.time_used)}</td>
      <td class="nowrap">${esc(job.time_limit)}</td>
      <td>${running ? esc(job.reason) : `<span class="queue-reason">${esc(reason)}</span>`}</td>
      <td>${job.mine ? `<button class="btn btn-outline btn-xs" data-cancel-job="${esc(job.job_id)}">Cancel</button>` : ''}</td>
    </tr>`;
  }).join('');
  tbody.querySelectorAll('[data-cancel-job]').forEach(b => b.addEventListener('click', () => cancelSlurmJob(b.dataset.cancelJob)));
}

async function cancelSlurmJob(jobId) {
  const name = clusterTab.jobs.find(j => j.job_id === jobId)?.name;
  const what = `SLURM job ${jobId}${name ? ` (${name})` : ''}`;
  if (!await showConfirmDialog('Cancel this job?', `${what} stops and its unfinished work is lost.`, 'Cancel job')) return;
  try {
    await api('/api/cluster/cancel-job', { method: 'POST', body: JSON.stringify({ job_id: jobId }) });
    toast(`Cancelled SLURM job ${jobId}`, 'ok');
    refreshSlurmQueue();
  } catch (err) {
    toast(`Cancel failed: ${err.message}`, 'err');
  }
}

/** Cores and memory per job, the QoS share, and free capacity per node for a case of the open study. */
async function refreshResources(force = false) {
  if (!state.sshConnected || clusterTab.resourcesBusy) return;
  if (!force && Date.now() - clusterTab.resourcesAt < RESOURCES_REFRESH_MS) return;
  clusterTab.resourcesBusy = true;
  const note = document.getElementById('node-capacity-note');
  try {
    const data = await api('/api/cluster/resources', {
      method: 'POST',
      body: JSON.stringify({
        study_file: state.currentStudy?.file || 'rear_wing_3elem.json',
        study_config: state.draftConfig,
        params: state.params,
        airfoil_overrides: state.airfoilOverrides,
      }),
    });
    if (!data.connected) return;
    clusterTab.resources = data;
    note.textContent = 'Memory is what SLURM has not yet given to jobs';
    renderResources();
    renderQueueTable();
  } catch (err) {
    note.textContent = `Could not read the free capacity: ${err.message}`; // keep the last picture
  } finally {
    clusterTab.resourcesAt = Date.now();
    clusterTab.resourcesBusy = false;
  }
}

/** Reads every solver log on the cluster, so only when the tab opens. */
async function refreshNodeSpeeds() {
  if (!state.sshConnected) return;
  try {
    clusterTab.speeds = (await api('/api/cluster/node-speeds')).speeds;
    renderResources();
  } catch (_) {} // the column stays empty; nothing else depends on it
}

function renderResources() {
  const usageEl = document.getElementById('qos-usage');
  const fitEl = document.getElementById('node-fit');
  const tbody = document.getElementById('node-capacity-tbody');
  const data = clusterTab.resources;
  usageEl.hidden = true;
  fitEl.hidden = true;
  if (!data) {
    const text = state.sshConnected ? 'Reading free capacity…' : 'Connect to the cluster to see free capacity.';
    tbody.innerHTML = `<tr><td colspan="5" class="empty-cell">${text}</td></tr>`;
    return;
  }

  const u = data.usage || {};
  const bar = (used, max) => {
    const pct = Math.min(100, (100 * used) / max);
    const level = pct >= 90 ? 'high' : pct >= 70 ? 'mid' : 'low';
    return `<span class="usage-bar ${level}"><span style="width:${pct.toFixed(0)}%"></span></span>`;
  };
  const parts = [];
  if (u.max_cpus) parts.push(`${bar(u.cpus, u.max_cpus)} ${esc(u.cpus)} / ${esc(u.max_cpus)} cores`);
  if (u.max_mem_mb) parts.push(`${bar(u.mem_mb, u.max_mem_mb)} ${formatGB(u.mem_mb)} / ${formatGB(u.max_mem_mb)}`);
  if (parts.length) {
    usageEl.innerHTML = `<span class="qos-label">Running jobs of this account in QoS ${esc(u.qos)}:</span> ${parts.join('<span class="sep">·</span>')}`;
    usageEl.hidden = false;
  }

  const req = data.request;
  const pinned = req.nodelist || [];
  const pinText = pinned.map(esc).join(', ');
  const multi = req.nodes > 1;
  const share = `${esc(req.cores_per_node)} cores and ${formatGB(req.mem_mb_per_node)} free${req.exclusive ? ' with no other jobs on it' : ''}`;
  const fits = req.within_qos && req.fits_on.length > 0;
  let verdict;
  if (!req.within_qos) {
    verdict = `would wait: it would take the account over the QoS limit (${esc(u.cpus)} + ${esc(req.cores_charged)} of `
      + `${esc(u.max_cpus)} cores, ${formatGB(u.mem_mb)} + ${formatGB(req.mem_mb)} of ${formatGB(u.max_mem_mb)})`;
  } else if (fits) {
    verdict = `fits now on ${multi ? `${esc(req.nodes)} of ` : ''}${req.fits_on.map(esc).join(', ')}`;
  } else if (multi) {
    verdict = `would wait: fewer than ${esc(req.nodes)} allowed nodes have ${share} right now`;
  } else {
    verdict = `would wait: ${pinned.length ? `${pinText} does not have` : 'no allowed node has'} ${share} right now`;
  }
  const ask = `${esc(req.cores)} cores · ${formatGB(req.mem_mb)} (${esc(req.mem_per_cpu)} per core)`
    + (multi ? ` over ${esc(req.nodes)} nodes` : '')
    + (req.exclusive ? ', no other jobs on the node' : '')
    + (pinned.length ? `, pinned to ${pinText}` : '');
  fitEl.className = `node-fit ${fits ? 'ok' : 'warn'}`;
  fitEl.innerHTML = `<strong>One case of ${esc(data.study_name)}</strong> asks for ${ask}: ${verdict}. `
    + '<span class="text-muted">Queue priority also decides when it starts.</span>';
  fitEl.hidden = false;

  if (!data.nodes.length) {
    tbody.innerHTML = '<tr><td colspan="5" class="empty-cell">No usable nodes in this partition.</td></tr>';
    return;
  }
  const cell = (free, total, short) => `<span class="${short ? 'cap-short' : ''}">${free}</span> <span class="text-muted">/ ${total}</span>`;
  tbody.innerHTML = data.nodes.map((n) => {
    const coresShort = n.cpus_free < req.cores_per_node;
    const memShort = req.mem_mb_per_node != null && (n.mem_free_mb ?? 0) < req.mem_mb_per_node;
    const short = [coresShort && 'cores', memShort && 'memory'].filter(Boolean).join(' and ');
    let fit = `<span class="tag-pending">${short ? `not enough ${short}` : 'not free'}</span>`;
    if (n.fits) fit = '<span class="tag-running">fits</span>';
    else if (pinned.length && !n.pinned) fit = '<span class="text-muted">not pinned</span>';
    let speed = '<span class="text-muted">—</span>';
    const measured = clusterTab.speeds[n.name];
    if (measured) {
      speed = (measured.relative <= 1.05 ? 'fastest' : `${measured.relative.toFixed(1)}× slower per iteration`)
        + ` <span class="text-muted">(${esc(measured.runs)} runs)</span>`;
    }
    const speedTitle = measured ? `${measured.core_us} core-µs per cell per iteration` : 'Fewer than 3 of your cluster runs used this node';
    return `<tr>
      <td class="monospace">${esc(n.name)}</td>
      <td>${cell(esc(n.cpus_free), esc(n.cpus_total), coresShort)}</td>
      <td>${cell(formatGB(n.mem_free_mb), formatGB(n.mem_total_mb), memShort)}</td>
      <td title="${esc(speedTitle)}">${speed}</td>
      <td>${fit}</td>
    </tr>`;
  }).join('');
}

function onClusterTabActivated() {
  renderClusterSummary();
  syncClusterCode();
  refreshSlurmQueue();
  refreshResources(true).then(refreshNodeSpeeds);
}

function bindClusterTab() {
  document.getElementById('btn-refresh-queue').addEventListener('click', () => {
    if (!state.sshConnected) {
      toast('Not connected to a cluster', 'err');
      return;
    }
    refreshSlurmQueue();
    refreshResources(true);
  });
  setInterval(() => {
    if (document.hidden || !clusterTabActive() || !(state.sshConnected || state.clusterLost)) return;
    if (state.clusterLost) {
      syncClusterStatus(); // a key login comes back by itself
      return;
    }
    refreshSlurmQueue();
    refreshResources();
  }, QUEUE_REFRESH_MS);
}
