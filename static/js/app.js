/* Shared UI helpers for MedSupply */

function toggleSidebar() {
  const sidebar = document.getElementById('msSidebar');
  const backdrop = document.getElementById('msSidebarBackdrop');
  if (sidebar && backdrop) {
    sidebar.classList.toggle('open');
    backdrop.classList.toggle('open');
  }
}

function showToast(message, type = 'success') {
  const container = document.getElementById('msToastContainer');
  if (!container) return;

  const bgClass =
    type === 'danger'
      ? 'text-bg-danger'
      : type === 'warning'
      ? 'text-bg-warning'
      : 'text-bg-primary';

  const toastEl = document.createElement('div');
  toastEl.className = `toast align-items-center ${bgClass} border-0`;
  toastEl.setAttribute('role', 'alert');
  toastEl.innerHTML = `
    <div class="d-flex">
      <div class="toast-body fw-medium">${escapeHtml(message)}</div>
      <button type="button" class="btn-close btn-close-white me-2 m-auto" data-bs-dismiss="toast"></button>
    </div>
  `;
  container.appendChild(toastEl);
  const toast = new bootstrap.Toast(toastEl, { delay: 3800 });
  toast.show();
  toastEl.addEventListener('hidden.bs.toast', () => toastEl.remove());
}

function escapeHtml(str) {
  if (str === null || str === undefined) return '';
  return String(str)
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;');
}

async function apiFetch(url, options = {}) {
  const opts = {
    headers: { 'Content-Type': 'application/json', ...(options.headers || {}) },
    ...options,
  };
  const resp = await fetch(url, opts);
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data.error || `Request failed (${resp.status})`);
  }
  return data;
}

async function resetDemoData() {
  if (!confirm('Reset all inventory batches and decisions back to the initial simulated demo dataset?')) {
    return;
  }
  try {
    const res = await apiFetch('/api/demo/reset', { method: 'POST' });
    showToast(res.message || 'Demo data reset.', 'success');
    setTimeout(() => window.location.reload(), 600);
  } catch (err) {
    showToast(err.message, 'danger');
  }
}
