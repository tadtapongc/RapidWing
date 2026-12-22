/**
 * Shared look-and-feel helpers, loaded before every other Studio script:
 * part colours, CSS colours for charts and SVG, HTML escaping, and the app's own dialogs.
 */

// RapidFOAM Studio's categorical colours, in its order. A part keeps its colour in every view.
const SERIES_COLORS = ['#338ced', '#e76624', '#00a888', '#d28e05', '#9887ef', '#e24d8b'];
const PART_COLORS = {
  mainplane: SERIES_COLORS[0],
  flap1: SERIES_COLORS[1],
  flap2: SERIES_COLORS[2],
  flap3: SERIES_COLORS[3],
  endplate: SERIES_COLORS[4],
  footplate: SERIES_COLORS[5],
};
const DOWNFORCE_COLOR = SERIES_COLORS[0];
const DRAG_COLOR = SERIES_COLORS[1];
const LD_COLOR = SERIES_COLORS[2];

function partColor(name) {
  return PART_COLORS[name] || '#868990';
}

/** The value of a CSS custom property, for canvas and SVG drawing. */
function themeColor(name) {
  return getComputedStyle(document.body).getPropertyValue(name).trim();
}

/** Escape text from studies, runs, logs or the cluster before putting it in innerHTML. */
function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));
}

function openDialog({ title, message, confirmText, danger = false, input = null }) {
  return new Promise((resolve) => {
    const modal = document.getElementById('confirm-modal');
    const field = document.getElementById('confirm-modal-input');
    const ok = document.getElementById('btn-confirm-proceed');
    const cancel = document.getElementById('btn-confirm-cancel');
    const returnFocus = document.activeElement;
    document.getElementById('confirm-modal-title').textContent = title;
    document.getElementById('confirm-modal-message').textContent = message;
    field.style.display = input === null ? 'none' : 'block';
    field.value = input ?? '';
    ok.textContent = confirmText;
    ok.className = `btn ${danger ? 'btn-confirm-danger' : 'btn-primary'}`;

    const close = (accepted) => {
      modal.classList.remove('open');
      document.removeEventListener('keydown', onKey, true);
      ok.onclick = cancel.onclick = modal.onclick = null;
      if (returnFocus && returnFocus.focus) returnFocus.focus();
      resolve(accepted ? (input === null ? true : field.value.trim()) : (input === null ? false : null));
    };
    const onKey = (e) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        e.stopPropagation();
        close(false);
      } else if (e.key === 'Enter' && document.activeElement === field) {
        e.preventDefault();
        close(true);
      } else if (e.key === 'Tab') {
        const stops = [field, cancel, ok].filter(el => el.style.display !== 'none');
        const step = e.shiftKey ? stops.length - 1 : 1;
        e.preventDefault();
        stops[(stops.indexOf(document.activeElement) + step + stops.length) % stops.length].focus();
      }
    };
    document.addEventListener('keydown', onKey, true);
    ok.onclick = () => close(true);
    cancel.onclick = () => close(false);
    modal.onclick = (e) => { if (e.target === modal) close(false); };
    modal.classList.add('open');
    // A destructive dialog starts on Cancel, so a stray Enter changes nothing.
    if (input !== null) field.select();
    else (danger ? cancel : ok).focus();
  });
}

/** The app's window.confirm: resolves to true or false. */
function showConfirmDialog(title, message, confirmText, { danger = true } = {}) {
  return openDialog({ title, message, confirmText, danger });
}

/** The app's window.prompt: resolves to the trimmed text, or null when cancelled. */
function showPromptDialog(title, message, value, confirmText = 'Save') {
  return openDialog({ title, message, confirmText, input: value });
}
