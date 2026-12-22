/** Cluster login dialog, a port of RapidFOAM Studio's (same fields, wording and profile file). */

const clusterLogin = { member: '', profileName: '', authTab: 'password', keyData: null };

const sshVal = id => document.getElementById(id).value.trim();
const setSshVal = (id, value) => { document.getElementById(id).value = value; };
const showIf = (id, visible, display = '') => { document.getElementById(id).style.display = visible ? display : 'none'; };

function showSshAlert(id, text) {
  document.getElementById(id).textContent = text;
  showIf(id, Boolean(text), 'block');
}
const showSshError = text => showSshAlert('ssh-error-alert', text);
const showSshSuccess = text => showSshAlert('ssh-success-alert', text);

/** Same rule as RapidFOAM's normalize_member_name. */
function normalizeMemberName(raw) {
  return String(raw || '').trim().toLowerCase().replace(/[^a-z0-9_-]+/g, '_').replace(/^[_-]+|[_-]+$/g, '').slice(0, 32);
}

/** Split `ssh user@host -p 2222` or `user@host:2222`; null for a plain host name. */
function parseSshCommand(raw) {
  const text = String(raw || '').trim();
  if (!text) return null;
  const cleaned = text.replace(/^ssh\s+/i, '').trim();
  const portMatch = cleaned.match(/(?:^|\s)-p\s*(\d{1,5})(?:\s|$)/);
  let port = portMatch ? Number(portMatch[1]) : null;
  const token = cleaned
    .replace(/(?:^|\s)-p\s*\d+/g, ' ')
    .replace(/(?:^|\s)-[A-Za-z]\s+\S+/g, ' ')
    .replace(/(?:^|\s)-[A-Za-z]+/g, ' ')
    .trim().split(/\s+/)[0] || '';
  if (!token) return null;
  const at = token.lastIndexOf('@');
  const username = at < 0 ? '' : token.slice(0, at);
  let host = token.slice(at + 1);
  const hostPort = host.match(/^([^:]+):(\d{1,5})$/);
  if (hostPort) {
    host = hostPort[1];
    port = Number(hostPort[2]);
  }
  if (!username && !port && host === text) return null;
  return { host, username, port };
}

function applySmartHostParse() {
  const parsed = parseSshCommand(sshVal('ssh-host'));
  if (!parsed) return;
  if (parsed.host) setSshVal('ssh-host', parsed.host);
  if (parsed.username && !sshVal('ssh-username')) setSshVal('ssh-username', parsed.username);
  if (parsed.port) setSshVal('ssh-port', parsed.port);
}

function setSshAuthTab(mode) {
  clusterLogin.authTab = mode === 'key' ? 'key' : 'password';
  showIf('ssh-auth-password-panel', clusterLogin.authTab === 'password');
  showIf('ssh-auth-key-panel', clusterLogin.authTab === 'key');
  document.querySelectorAll('.ssh-auth-tab').forEach((tab) => {
    const active = tab.dataset.authTab === clusterLogin.authTab;
    tab.classList.toggle('active', active);
    tab.setAttribute('aria-selected', String(active));
  });
}

async function openSshModal() {
  const cfg = await api('/api/cluster/saved-config').catch(() => ({}));
  clusterLogin.member = normalizeMemberName(cfg.member_name);
  clusterLogin.profileName = cfg.profile_name || '';
  setSshVal('ssh-host', cfg.host || '');
  setSshVal('ssh-port', cfg.port || 22);
  setSshVal('ssh-username', cfg.username || '');
  setSshVal('ssh-basepath', cfg.remote_base_path || '');
  setSshVal('ssh-programpath', cfg.remote_rapidwing_root || '');
  setSshVal('ssh-keypath', cfg.key_path || '');
  document.getElementById('ssh-auto-connect').checked = cfg.auto_connect !== false;
  showIf('ssh-saved-pw-hint', cfg.has_saved_password, 'block');
  setSshAuthTab(cfg.key_path ? 'key' : 'password');
  loadLocalKeys();

  showSshError('');
  showSshSuccess('');
  if (state.sshConnected) renderSshPostConnect(state.cluster);
  else showIf('ssh-post-connect', false);
  document.getElementById('btn-cancel-ssh').textContent = state.sshConnected ? 'Done' : 'Cancel';
  document.getElementById('ssh-modal').classList.add('open');
}

function closeSshModal() {
  document.getElementById('ssh-modal').classList.remove('open');
}

async function loadLocalKeys() {
  const { keys = [] } = await api('/api/cluster/local-keys').catch(() => ({}));
  document.getElementById('ssh-key-select').innerHTML = '<option value="">Choose a detected key…</option>'
    + keys.map(k => `<option value="${esc(k.path)}">${esc(k.display_path || k.name)}</option>`).join('');
  showIf('ssh-key-select-group', keys.length);
}

async function readKeyFile(file) {
  const name = file.name.toLowerCase();
  if (name.endsWith('.pub')) {
    showSshError(`'${file.name}' is a public key (.pub). Pick the matching private key file without .pub.`);
    return;
  }
  if (name.endsWith('.ppk')) {
    showSshError(`'${file.name}' is a PuTTY (.ppk) key. Export as OpenSSH format in PuTTYgen, or use Password login.`);
    return;
  }
  clusterLogin.keyData = await file.text();
  showSshError('');
  setSshVal('ssh-keypath', '');
  document.getElementById('ssh-key-file-badge').textContent = `Loaded key file: ${file.name} (used in memory for this login)`;
  showIf('ssh-key-file-badge', true, 'block');
}

// ==================== CLUSTER PROFILE FILE (shared with RapidFOAM Studio) ====================
const PROFILE_SLURM_KEYS = ['qos', 'partition', 'openfoam_module', 'openfoam_source', 'mem_per_cpu', 'exclude'];

function exportClusterProfile() {
  const host = sshVal('ssh-host');
  if (!host) {
    toast('Enter a cluster address before exporting a profile', 'err');
    return;
  }
  const basePath = sshVal('ssh-basepath');
  const profile = {
    schema: 'rapidfoam-cluster-profile/v1',
    name: clusterLogin.profileName || `${host} cluster`,
    host,
    port: Number(sshVal('ssh-port')) || 22,
    username: sshVal('ssh-username'),
    remote_base_path: basePath,
    shared_account: Boolean(basePath),
    remote_rapidwing_root: sshVal('ssh-programpath'), // RapidFOAM Studio ignores this one
  };
  const studySlurm = state.cfdSetup?._cfd()?.slurm || {};
  const slurm = Object.fromEntries(PROFILE_SLURM_KEYS.filter(k => studySlurm[k]).map(k => [k, studySlurm[k]]));
  if (Object.keys(slurm).length) profile.slurm = slurm;

  const slug = profile.name.toLowerCase().replace(/[^a-z0-9_-]+/g, '-').replace(/^-|-$/g, '') || 'cluster';
  const url = URL.createObjectURL(new Blob([`${JSON.stringify(profile, null, 2)}\n`], { type: 'application/json' }));
  const a = document.createElement('a');
  a.href = url;
  a.download = `${slug}.rapidfoam-cluster.json`;
  a.click();
  URL.revokeObjectURL(url);
  toast(`Exported ${slug}.rapidfoam-cluster.json (no passwords included)`, 'ok');
}

async function importClusterProfile(file) {
  let profile = null;
  try { profile = JSON.parse(await file.text()); } catch (_) { /* reported below */ }
  if (!profile || typeof profile !== 'object' || !profile.host) {
    showSshError(`Could not read cluster profile '${file.name}' (expected a .rapidfoam-cluster.json file).`);
    return;
  }
  showSshError('');
  clusterLogin.profileName = String(profile.name || '').trim();
  setSshVal('ssh-host', profile.host);
  if (profile.port) setSshVal('ssh-port', profile.port);
  if (profile.username) setSshVal('ssh-username', profile.username);
  if (profile.remote_base_path) setSshVal('ssh-basepath', profile.remote_base_path);
  if (profile.remote_rapidwing_root) setSshVal('ssh-programpath', profile.remote_rapidwing_root);

  const cfd = state.cfdSetup?._cfd();
  if (cfd && profile.slurm && typeof profile.slurm === 'object') {
    cfd.slurm = { ...(cfd.slurm || {}), ...profile.slurm };
    state.cfdSetup.renderFromDraft();
    state.cfdSetup._notify(false);
  }
  // Saved now, so the profile survives a reload even before the first login.
  api('/api/cluster/save-profile-defaults', {
    method: 'POST',
    body: JSON.stringify({
      profile_name: clusterLogin.profileName,
      host: String(profile.host),
      port: Number(profile.port) || 22,
      username: String(profile.username || ''),
      remote_base_path: String(profile.remote_base_path || ''),
      remote_rapidwing_root: String(profile.remote_rapidwing_root || ''),
    }),
  }).catch(() => {});
  const name = clusterLogin.profileName;
  if (name) {
    document.getElementById('ssh-profile-hint').textContent = `Loaded profile "${name}" — log in below, then choose your nickname.`;
  }
  toast(`Loaded cluster profile${name ? `: ${name}` : ''}`, 'ok');
}

// ==================== CONNECT ====================
async function submitSshConnect() {
  applySmartHostParse();
  const useKey = clusterLogin.authTab === 'key';
  const button = document.getElementById('btn-connect-ssh-submit');
  if (button.disabled) return;
  showSshError('');
  showSshSuccess('');
  button.disabled = true;
  button.textContent = 'Connecting...';
  try {
    const res = await api('/api/cluster/connect', {
      method: 'POST',
      body: JSON.stringify({
        host: sshVal('ssh-host'),
        port: Number(sshVal('ssh-port')) || 22,
        username: sshVal('ssh-username'),
        password: useKey ? null : document.getElementById('ssh-password').value || null,
        passphrase: useKey ? document.getElementById('ssh-passphrase').value || null : null,
        key_path: useKey ? sshVal('ssh-keypath') || null : null,
        key_data: useKey ? clusterLogin.keyData : null,
        remote_rapidwing_root: sshVal('ssh-programpath'),
        remote_base_path: sshVal('ssh-basepath'),
        // The name belongs to the team folder, so without one there is nothing to put it in.
        member_name: sshVal('ssh-basepath') ? clusterLogin.member : '',
        profile_name: clusterLogin.profileName,
        auto_create_workspace: document.getElementById('ssh-auto-create').checked,
        auto_connect: document.getElementById('ssh-auto-connect').checked,
        save_password: !useKey && document.getElementById('ssh-save-pw').checked,
      }),
    });
    setSshVal('ssh-password', '');
    setSshVal('ssh-passphrase', '');
    setSshVal('ssh-programpath', res.remote_rapidwing_root); // the folder in use, so an exported profile has it
    await refreshClusterViews();
    renderSshPostConnect(res);
    showSshSuccess(`Connected to ${res.remote_host || res.host} · workspace ${res.remote_workspace}`);
    toast(`Connected to ${res.host}`, 'ok');
    // Stay open while there is something left to do: choose a member, or set up a key.
    if (res.auth_mode === 'password' || res.remote_base_path) {
      document.getElementById('btn-cancel-ssh').textContent = 'Done';
      document.getElementById('ssh-post-connect').scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    } else {
      setTimeout(closeSshModal, 900);
    }
  } catch (err) {
    showSshError(err.message);
    state.sshConnected = false; // a failed login closed the old session: not a lost connection
    await syncClusterStatus();
  } finally {
    button.disabled = false;
    button.textContent = 'Connect';
  }
}

function renderSshPostConnect(data) {
  const badge = (ok, label) => `<span class="ssh-health-badge ${ok ? 'is-ok' : 'is-warn'}">${ok ? '✓' : '!'} ${esc(label)}</span>`;
  document.getElementById('ssh-health-badges').innerHTML = [
    badge(true, `Connected (${data.remote_host || data.host})`),
    badge(data.workspace_ready, data.workspace_ready ? 'Workspace ready' : 'Workspace missing'),
    badge(data.slurm_available, data.slurm_available ? 'Slurm ready' : 'Slurm not found'),
    badge(data.openfoam_found, data.openfoam_found ? 'OpenFOAM found' : 'OpenFOAM path not auto-detected'),
    badge(data.install_ok, data.install_ok ? 'Python ready' : 'Python environment not found'),
  ].join('');

  if (data.remote_base_path) {
    const members = data.existing_members || [];
    const option = (value, label, selected) => `<option value="${esc(value)}"${selected ? ' selected' : ''}>${esc(label)}</option>`;
    document.getElementById('ssh-existing-member-select').innerHTML = [
      ...members.map(m => option(m, m, m === data.member_name)),
      option('__new__', '+ Create new member…', !members.includes(data.member_name)),
      option('__shared__', 'Shared folder (runs from before member folders)', false),
    ].join('');
    syncMemberSwitcherMode();
  }
  showIf('ssh-member-switcher-row', data.remote_base_path);
  showIf('ssh-key-upgrade-row', data.auth_mode === 'password', 'flex');
  showIf('ssh-post-connect', true, 'flex');
}

function syncMemberSwitcherMode() {
  const creating = document.getElementById('ssh-existing-member-select').value === '__new__';
  showIf('ssh-new-member-input', creating);
  if (creating) document.getElementById('ssh-new-member-input').focus();
  document.getElementById('btn-switch-member').textContent = creating ? 'Create & switch' : 'Switch';
}

async function switchMemberWorkspace() {
  const choice = document.getElementById('ssh-existing-member-select').value;
  const creating = choice === '__new__';
  const shared = choice === '__shared__';
  const member = shared ? '' : normalizeMemberName(creating ? sshVal('ssh-new-member-input') : choice);
  if (!member && !shared) {
    toast('Enter a valid member name (letters, digits, _ or -)', 'err');
    document.getElementById('ssh-new-member-input').focus();
    return;
  }
  const button = document.getElementById('btn-switch-member');
  button.disabled = true;
  try {
    const res = await api('/api/cluster/switch-member', { method: 'POST', body: JSON.stringify({ member_name: member }) });
    setSshVal('ssh-new-member-input', '');
    clusterLogin.member = res.member_name;
    await refreshClusterViews();
    renderSshPostConnect(res);
    if (shared) document.getElementById('ssh-existing-member-select').value = '__shared__';
    syncMemberSwitcherMode();
    showSshSuccess(`Connected to ${res.remote_host || res.host} · workspace ${res.remote_workspace}`);
    const where = shared ? 'the shared folder' : `workspace ${res.member_name}`;
    toast(creating ? `Created & switched to ${where}` : `Switched to ${where}`, 'ok');
  } catch (err) {
    toast(err.message, 'err');
  } finally {
    button.disabled = false;
  }
}

async function setupPasswordlessKey() {
  const button = document.getElementById('btn-setup-ssh-key');
  button.disabled = true;
  button.textContent = 'Setting up key…';
  showSshError('');
  try {
    const res = await api('/api/cluster/setup-key', { method: 'POST' });
    clusterLogin.keyData = null;
    setSshVal('ssh-keypath', res.key_path);
    setSshAuthTab('key');
    showIf('ssh-saved-pw-hint', false);
    showIf('ssh-key-upgrade-row', false);
    showSshSuccess(`Passwordless login enabled (${res.display_path || res.key_path}).`);
    toast('Passwordless SSH key configured for this laptop', 'ok');
  } catch (err) {
    showSshError(err.message);
  } finally {
    await syncClusterStatus();
    button.disabled = false;
    button.textContent = 'Enable passwordless login';
  }
}

/** Log in with the saved credentials; quiet when offline, without VPN or never set up. */
async function tryAutoConnectCluster() {
  const res = await api('/api/cluster/auto-connect', { method: 'POST' }).catch(() => ({}));
  if (!res.connected || state.sshConnected) return;
  await refreshClusterViews();
  toast(`Auto-connected to ${res.host}`, 'ok');
}

function bindClusterLogin() {
  const on = (id, event, fn) => document.getElementById(id).addEventListener(event, fn);
  const pickFile = (buttonId, inputId, read) => {
    on(buttonId, 'click', () => document.getElementById(inputId).click());
    on(inputId, 'change', async (e) => {
      if (e.target.files[0]) await read(e.target.files[0]);
      e.target.value = ''; // so the same file can be picked again
    });
  };
  on('btn-open-ssh', 'click', openSshModal);
  on('btn-close-ssh-modal', 'click', closeSshModal);
  on('btn-cancel-ssh', 'click', closeSshModal);
  on('ssh-modal', 'mousedown', (e) => { if (e.target.id === 'ssh-modal') closeSshModal(); });
  on('btn-connect-ssh-submit', 'click', submitSshConnect);
  document.querySelectorAll('.ssh-auth-tab').forEach(tab => tab.addEventListener('click', () => setSshAuthTab(tab.dataset.authTab)));
  on('ssh-host', 'change', applySmartHostParse);
  on('ssh-key-select', 'change', (e) => {
    if (!e.target.value) return;
    clusterLogin.keyData = null;
    setSshVal('ssh-keypath', e.target.value);
    showIf('ssh-key-file-badge', false);
  });
  pickFile('btn-browse-ssh-key', 'ssh-key-file', readKeyFile);
  pickFile('btn-import-cluster-profile', 'ssh-profile-file', importClusterProfile);
  on('btn-export-cluster-profile', 'click', exportClusterProfile);
  on('btn-setup-ssh-key', 'click', setupPasswordlessKey);
  on('btn-switch-member', 'click', switchMemberWorkspace);
  on('ssh-existing-member-select', 'change', syncMemberSwitcherMode);
  on('ssh-connect-form', 'keydown', (e) => {
    if (e.key !== 'Enter' || !e.target.matches('input:not([type="checkbox"]):not([type="file"])')) return;
    e.preventDefault();
    if (e.target.id === 'ssh-new-member-input') switchMemberWorkspace();
    else submitSshConnect();
  });
}
