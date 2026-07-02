/**
 * Fuel Price Monitor â€” Core JavaScript
 * Handles modals, toasts, sidebar, and API interactions.
 */

// ---- Sidebar Toggle ----
function toggleSidebar() {
    const sidebar = document.getElementById('sidebar');
    if (sidebar) sidebar.classList.toggle('open');
}

// Close sidebar on outside click (mobile)
document.addEventListener('click', function (e) {
    const sidebar = document.getElementById('sidebar');
    const toggle = document.querySelector('.menu-toggle');
    if (sidebar && toggle) {
        if (sidebar.classList.contains('open') &&
            !sidebar.contains(e.target) &&
            !toggle.contains(e.target)) {
            sidebar.classList.remove('open');
        }
    }
});

// ---- Modals ----
function closeModal(id) {
    document.getElementById(id).classList.remove('active');
}

// Close modal on overlay click
document.addEventListener('click', function (e) {
    if (e.target.classList.contains('modal-overlay')) {
        e.target.classList.remove('active');
    }
});

// Close modal on Escape key
document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape') {
        document.querySelectorAll('.modal-overlay.active').forEach(m => m.classList.remove('active'));
    }
});

// ---- Toast Notifications ----
function showToast(message, type = 'info') {
    const container = document.getElementById('toastContainer');
    const toast = document.createElement('div');
    toast.className = `toast toast-${type}`;
    toast.textContent = message;
    container.appendChild(toast);

    // Auto-remove after animation
    setTimeout(() => {
        if (toast.parentNode) {
            toast.parentNode.removeChild(toast);
        }
    }, 3500);
}

// ---- Email Check Modal ----

function _toLocalISODate(d) {
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, '0');
    const day = String(d.getDate()).padStart(2, '0');
    return `${y}-${m}-${day}`;
}

function openEmailCheckModal() {
    // Valor por defecto: hace 3 dÃ­as
    setEmailDaysAgo(0);
    document.getElementById('emailCheckModal').classList.add('active');
}

function closeEmailCheckModal() {
    document.getElementById('emailCheckModal').classList.remove('active');
}

function setEmailDaysAgo(days) {
    const d = new Date();
    d.setDate(d.getDate() - days);
    document.getElementById('emailSinceDate').value = _toLocalISODate(d);
}

function confirmEmailCheck() {
    const sinceDate = document.getElementById('emailSinceDate').value;
    closeEmailCheckModal();

    const label = sinceDate ? `desde el ${sinceDate}` : 'de hoy';
    showToast(`Buscando correos ${label}...`, 'info');

    const body = sinceDate ? { since_date: sinceDate } : {};

    fetch('/api/check-emails', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
    })
        .then(r => r.json())
        .then(d => {
            if (d.success) {
                showToast('Correos procesados correctamente âœ“', 'success');
                setTimeout(() => location.reload(), 1800);
            } else {
                showToast(d.error || 'Error al revisar correos', 'error');
            }
        })
        .catch(() => showToast('Error de conexiÃ³n', 'error'));
}

// Mantener compatibilidad con llamadas antiguas a triggerEmailCheck()
function triggerEmailCheck() { openEmailCheckModal(); }


function triggerSummary() {
    showToast('Enviando resumen por WhatsApp...', 'info');
    fetch('/api/send-summary', { method: 'POST' })
        .then(r => r.json())
        .then(d => {
            if (d.success) {
                showToast('Resumen enviado', 'success');
            } else {
                showToast('Error al enviar resumen', 'error');
            }
        })
        .catch(() => showToast('Error de conexiÃ³n', 'error'));
}
