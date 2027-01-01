// API Base URL
const API_BASE = '/api';

// Current state
let currentView = 'jobs';
let currentJobId = null;
let refreshIntervals = [];
let videoRefreshInterval = null;
let confirmCallback = null;

// ===== Live Cameras (pinned job snapshots) =====
// Declared here rather than in the homepage section so the job views can read
// the pin state without depending on homepage render order.
const DASHBOARD_MAX_JOBS = 3;
const CAMERA_PIN_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><line x1="12" y1="17" x2="12" y2="22"/><path d="M5 17h14l-1.5-4.5A3 3 0 0 0 14.6 10H9.4a3 3 0 0 0-2.9 2.5L5 17z"/></svg>';
let _dashboardPinnedJobIds = [];

// =============================================================================
// Template Variable Definitions (single source of truth for UI hints)
// =============================================================================

// Master template variable definitions (single source of truth for UI hints)
// ctx: 'both' = naming + overlay, 'naming' = naming only, 'overlay' = overlay only
const TEMPLATE_VARS = [
    { name: 'job_name',     ctx: 'both' },
    { name: 'count',        ctx: 'naming' },
    { name: 'timestamp',    ctx: 'both' },
    { name: 'date',         ctx: 'both' },
    { name: 'time',         ctx: 'overlay' },
    { name: 'datetime',     ctx: 'overlay' },
    { name: 'year',         ctx: 'both' },
    { name: 'month',        ctx: 'both' },
    { name: 'full_month',   ctx: 'both' },
    { name: 'day',          ctx: 'both' },
    { name: 'hour',         ctx: 'both' },
    { name: 'minute',       ctx: 'both' },
    { name: 'second',       ctx: 'both' },
    { name: 'frame',        ctx: 'overlay' },
    { name: 'total_frames', ctx: 'overlay' },
    { name: 'sunrise',      ctx: 'overlay' },
    { name: 'sunset',       ctx: 'overlay' },
    { name: 'temp',         ctx: 'overlay' },
    { name: 'feels_like',   ctx: 'overlay' },
    { name: 'humidity',     ctx: 'overlay' },
    { name: 'dew_point',    ctx: 'overlay' },
    { name: 'wind',         ctx: 'overlay' },
    { name: 'gusts',        ctx: 'overlay' },
    { name: 'wind_dir',     ctx: 'overlay' },
    { name: 'pressure',     ctx: 'overlay' },
    { name: 'pressure_msl', ctx: 'overlay' },
    { name: 'clouds',       ctx: 'overlay' },
    { name: 'cloud_base',   ctx: 'overlay' },
    { name: 'precip',       ctx: 'overlay' },
    { name: 'uv',           ctx: 'overlay' },
    { name: 'visibility',   ctx: 'overlay' },
    { name: 'conditions',   ctx: 'overlay' },
    { name: 'sunrise_quality',      ctx: 'overlay' },
    { name: 'sunrise_quality_text', ctx: 'overlay' },
    { name: 'sunrise_cloud_cover',  ctx: 'overlay' },
    { name: 'sunset_quality',       ctx: 'overlay' },
    { name: 'sunset_quality_text',  ctx: 'overlay' },
    { name: 'sunset_cloud_cover',   ctx: 'overlay' },
];
const NAMING_PATTERN_VARS = TEMPLATE_VARS.filter(v => v.ctx !== 'overlay').map(v => v.name);
const TEXT_OVERLAY_VARS   = TEMPLATE_VARS.filter(v => v.ctx !== 'naming').map(v => v.name);
const TEMPLATE_VARS_DOC   = 'https://github.com/emfa-cz/meteocam#template-variables';

function renderVarHints(vars) {
    return vars.map(v => `<code>{${v}}</code>`).join(' ');
}

function renderDocLink(label) {
    return `<a href="${TEMPLATE_VARS_DOC}" target="_blank" rel="noopener" style="color:var(--text-secondary);">${label || 'Variable reference'}</a>`;
}

const _NAMING_VAR_SET = new Set(NAMING_PATTERN_VARS);
const _OVERLAY_ONLY_SET = new Set(TEXT_OVERLAY_VARS.filter(v => !_NAMING_VAR_SET.has(v)));
const _ALL_VAR_SET = new Set([...NAMING_PATTERN_VARS, ...TEXT_OVERLAY_VARS]);
const _UNSAFE_CHARS = /[<>:"/\\|?*]/;
const _ALLOWED_LITERAL = /^[A-Za-z0-9 _\-.{}]*$/;

function validateNamingPattern(pattern) {
    if (!pattern || !pattern.trim()) return null;
    const literal = pattern.replace(/\{[^}]+\}/g, '');
    if (_UNSAFE_CHARS.test(literal)) return 'Characters not allowed: < > : " / \\ | ? *';
    if (!_ALLOWED_LITERAL.test(pattern)) {
        const bad = literal.replace(/[A-Za-z0-9 _\-.{}]/g, '');
        if (bad) return `Characters not allowed: ${[...new Set(bad)].join(' ')}`;
    }
    const tokens = [...pattern.matchAll(/\{([^}]+)\}/g)].map(m => m[1].split(':')[0]);
    for (const name of tokens) {
        if (_OVERLAY_ONLY_SET.has(name))
            return `{${name}} is not allowed in naming patterns`;
        if (!_NAMING_VAR_SET.has(name) && name !== 'num' && !_ALL_VAR_SET.has(name))
            return `Unknown variable {${name}}`;
    }
    return null;
}

// =============================================================================
// Theme Toggle & Presets
// =============================================================================

const THEME_PRESETS = {
    cosmic:  { name: 'Cosmic',  colors: ['#6d9eff', '#a99cf5', '#e58aa1'] },
    ocean:   { name: 'Ocean',   colors: ['#38bdf8', '#818cf8', '#a78bfa'] },
    forest:  { name: 'Forest',  colors: ['#4ade80', '#a3e635', '#f59e0b'] },
    sunset:  { name: 'Sunset',  colors: ['#fb923c', '#f472b6', '#c084fc'] },
    ember:   { name: 'Ember',   colors: ['#ef4444', '#f97316', '#fbbf24'] },
    minimal: { name: 'Minimal', colors: ['#a1a1aa', '#d4d4d8', '#f4f4f5'] },
};

function initTheme() {
    const saved = localStorage.getItem('theme');
    if (saved) {
        document.documentElement.setAttribute('data-theme', saved);
    }
    const preset = localStorage.getItem('themePreset') || 'cosmic';
    document.documentElement.setAttribute('data-preset', preset);
}

function toggleTheme() {
    const current = document.documentElement.getAttribute('data-theme');
    const next = current === 'light' ? 'dark' : 'light';
    document.documentElement.setAttribute('data-theme', next);
    localStorage.setItem('theme', next);
    if (currentView === 'storage') loadStorage();
    renderThemePresets();
}

function toggleMobileNav() {
    document.querySelector('.navbar').classList.toggle('nav-open');
}

function closeMobileNav() {
    document.querySelector('.navbar').classList.remove('nav-open');
}

function setThemePreset(preset) {
    document.documentElement.setAttribute('data-preset', preset);
    localStorage.setItem('themePreset', preset);
    if (currentView === 'storage') loadStorage();
    renderThemePresets();
}

function renderThemePresets() {
    const grid = document.getElementById('theme-preset-grid');
    if (!grid) return;
    const current = localStorage.getItem('themePreset') || 'cosmic';
    grid.innerHTML = Object.entries(THEME_PRESETS).map(([key, preset]) => `
        <div class="theme-preset-card ${key === current ? 'active' : ''}" onclick="setThemePreset('${key}')">
            <div class="theme-preset-swatches">
                ${preset.colors.map(c => `<span style="background:${c};"></span>`).join('')}
            </div>
            <div class="theme-preset-name">${preset.name}</div>
        </div>
    `).join('');
}

function getTimeFormat() {
    return localStorage.getItem('timeFormat') || '24';
}

function setTimeFormat(format) {
    localStorage.setItem('timeFormat', format);
}

function getDateFormat() {
    const value = localStorage.getItem('dateFormat') || 'auto';
    return ['auto', 'us', 'eu', 'iso'].includes(value) ? value : 'auto';
}

function setDateFormat(format) {
    localStorage.setItem('dateFormat', format);
}

// Resolve the configured date format preference to a locale that controls
// the date field order. 'auto' uses the browser's regional locale.
function getDateLocale() {
    switch (getDateFormat()) {
        case 'us': return 'en-US';   // MM/DD/YYYY
        case 'eu': return 'en-GB';   // DD/MM/YYYY
        case 'iso': return 'en-CA';  // YYYY-MM-DD
        default: return undefined;   // auto: browser locale
    }
}

// Apply theme immediately (before DOMContentLoaded)
initTheme();

// =============================================================================
// Universal Utility Functions
// =============================================================================

/**
 * Get element value with optional parsing and default
 * @param {string} id - Element ID
 * @param {Object} options - { parse: 'int'|'float'|'bool', default: any }
 */
function getValue(id, options = {}) {
    const element = document.getElementById(id);
    if (!element) return options.default ?? null;
    
    let value = element.type === 'checkbox' ? element.checked : element.value;
    
    // Handle empty string
    if (value === '' && options.default !== undefined) {
        return options.default;
    }
    
    // Parse if requested
    if (options.parse === 'int') return parseInt(value) || options.default || 0;
    if (options.parse === 'float') return parseFloat(value) || options.default || 0;
    if (options.parse === 'bool') return Boolean(value);
    
    return value || options.default || null;
}

/**
 * Set element value (works with inputs, selects, checkboxes)
 */
function setValue(id, value) {
    const element = document.getElementById(id);
    if (!element) return;
    
    if (element.type === 'checkbox') {
        element.checked = Boolean(value);
    } else {
        element.value = value ?? '';
    }
}

/**
 * Universal API request wrapper with error handling
 * @param {string} endpoint - API endpoint (relative to API_BASE)
 * @param {Object} options - fetch options { method, body, query }
 */
async function apiRequest(endpoint, options = {}) {
    const { method = 'GET', body = null, rawBody = null, query = null } = options;
    
    // Build URL with query params
    let url = `${API_BASE}${endpoint}`;
    if (query) {
        const params = new URLSearchParams();
        Object.entries(query).forEach(([key, val]) => {
            if (val !== null && val !== undefined) params.append(key, val);
        });
        const queryStr = params.toString();
        if (queryStr) url += `?${queryStr}`;
    }
    
    const fetchOptions = { method, headers: {} };
    
    if (rawBody) {
        // FormData or other raw body — let browser set Content-Type (multipart boundary)
        fetchOptions.body = rawBody;
    } else if (body) {
        fetchOptions.headers['Content-Type'] = 'application/json';
        fetchOptions.body = JSON.stringify(body);
    }
    
    const response = await fetch(url, fetchOptions);

    if (response.status === 401) {
        handleSessionExpired();
        throw new Error('Session expired');
    }

    if (!response.ok) {
        const error = await response.json().catch(() => ({ detail: 'Unknown error' }));
        const message = typeof error.detail === 'string' 
            ? error.detail 
            : Array.isArray(error.detail) 
                ? error.detail.map(e => e.msg || e.message || JSON.stringify(e)).join('; ')
                : `Request failed: ${response.status}`;
        throw new Error(message);
    }
    
    // Return parsed JSON or null for 204 responses
    return response.status === 204 ? null : await response.json();
}

/**
 * Batch get values from multiple elements
 * @param {Object} config - { elementId: { parse?, default? } }
 * @returns {Object} - { elementId: value }
 */
function getValues(config) {
    const result = {};
    Object.entries(config).forEach(([key, opts]) => {
        result[key] = getValue(key, opts || {});
    });
    return result;
}

/**
 * Batch set values to multiple elements
 * @param {Object} values - { elementId: value }
 */
function setValues(values) {
    Object.entries(values).forEach(([id, value]) => {
        setValue(id, value);
    });
}

/**
 * Clear form elements
 * @param {string[]} ids - Array of element IDs to clear
 */

// =============================================================================
// End Universal Utilities
// =============================================================================

// Notification system
let _notificationTimer = null;

function showNotification(message, type = 'success') {
    // Never stack toasts on top of the login screen; it has its own error area.
    if (document.body.classList.contains('auth-unauthenticated')) return;

    const toast = document.getElementById('notification-toast');
    const messageEl = document.getElementById('notification-message');
    
    if (_notificationTimer) clearTimeout(_notificationTimer);
    
    messageEl.textContent = message;
    toast.className = `notification-toast ${type}`;
    
    setTimeout(() => toast.classList.add('show'), 10);
    
    _notificationTimer = setTimeout(() => {
        toast.classList.remove('show');
        _notificationTimer = null;
    }, 3000);
}

function dismissNotification() {
    if (_notificationTimer) {
        clearTimeout(_notificationTimer);
        _notificationTimer = null;
    }
    document.getElementById('notification-toast').classList.remove('show');
}

// ─── Event Log ────────────────────────────────────────────────
let _eventPanelOpen = false;
let _lastSeenEventTimestamp = localStorage.getItem('lastSeenEventTimestamp') || '';
let _eventPollTimer = null;

function toggleEventPanel() {
    const panel = document.getElementById('event-panel');
    _eventPanelOpen = !_eventPanelOpen;
    panel.style.display = _eventPanelOpen ? 'block' : 'none';
    if (_eventPanelOpen) {
        fetchEvents().then(() => {
            // Mark all as seen
            const body = document.getElementById('event-panel-body');
            const firstItem = body.querySelector('.event-item');
            if (firstItem) {
                _lastSeenEventTimestamp = firstItem.dataset.timestamp || '';
                localStorage.setItem('lastSeenEventTimestamp', _lastSeenEventTimestamp);
            }
            updateEventBadge(0);
        });
    }
}

async function fetchEvents() {
    try {
        const res = await fetch('/api/events/');
        if (!res.ok) return;
        const events = await res.json();
        renderEvents(events);
        if (!_eventPanelOpen) {
            const unseen = events.filter(e => e.timestamp > _lastSeenEventTimestamp).length;
            updateEventBadge(unseen);
        }
    } catch (e) { /* silently fail */ }
}

function renderEvents(events) {
    const body = document.getElementById('event-panel-body');
    if (!events.length) {
        body.innerHTML = '<div class="event-empty">No events yet</div>';
        return;
    }
    body.innerHTML = events.map(ev => {
        const validCats = ['job', 'video', 'import', 'export', 'system'];
        const cat = validCats.includes(ev.category) ? ev.category : 'system';
        const time = formatEventTime(ev.timestamp);
        const ts = escapeAttr(ev.timestamp || '');
        return `<div class="event-item" data-timestamp="${ts}">
            <span class="event-item-dot cat-${cat}"></span>
            <div class="event-item-content">
                <div class="event-item-msg">${escapeHtml(ev.message)}</div>
                <div class="event-item-time">${time}</div>
            </div>
        </div>`;
    }).join('');
}

function formatEventTime(isoStr) {
    try {
        const d = new Date(isoStr);
        const now = new Date();
        const diffMs = now - d;
        const diffMin = Math.floor(diffMs / 60000);
        if (diffMin < 1) return 'Just now';
        if (diffMin < 60) return `${diffMin}m ago`;
        const diffHr = Math.floor(diffMin / 60);
        if (diffHr < 24) return `${diffHr}h ago`;
        return d.toLocaleDateString(getDateLocale(), { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
    } catch { return ''; }
}

function updateEventBadge(count) {
    const btn = document.querySelector('.event-bell');
    if (count > 0) {
        btn.classList.add('has-unseen');
    } else {
        btn.classList.remove('has-unseen');
    }
}

function escapeHtml(str) {
    const div = document.createElement('div');
    div.textContent = str;
    return div.innerHTML;
}

// Escape a string for safe use inside JS string literals within HTML onclick attributes
function escapeAttr(str) {
    if (str == null) return '';
    return String(str).replace(/&/g, '&amp;').replace(/\\/g, '\\\\').replace(/'/g, '&#39;').replace(/"/g, '&quot;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

/**
 * Escape a value for a JS string literal embedded in an HTML attribute —
 * e.g. onclick="doThing('${escapeAttrJs(name)}')".
 *
 * Identical to escapeAttr() except for the single quote and control chars.
 * escapeAttr() emits `&#39;`, which is correct for a plain attribute value but
 * wrong here: the HTML parser decodes character references before the JS is
 * ever evaluated, so `&#39;` reaches the script as a bare `'` and terminates the
 * string literal early (a job named "Bob's Yard" throws a SyntaxError). It has
 * to be a `\'` JS escape instead — which is also why this can't simply be
 * folded into escapeAttr(): a literal backslash would corrupt the many call
 * sites that use it for ordinary attribute values like value="...".
 */
function escapeAttrJs(str) {
    if (str == null) return '';
    return String(str)
        .replace(/&/g, '&amp;')
        .replace(/\\/g, '\\\\')
        .replace(/'/g, "\\'")
        .replace(/"/g, '&quot;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/\r/g, '\\r')
        .replace(/\n/g, '\\n');
}

function isYouTubeUrl(url) {
    if (!url) return false;
    try {
        const parsed = new URL(url);
        if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return false;
        const host = parsed.hostname.toLowerCase();
        return host === 'youtu.be'
            || host === 'youtube.com'
            || host.endsWith('.youtube.com')
            || host === 'youtube-nocookie.com'
            || host.endsWith('.youtube-nocookie.com');
    } catch {
        return false;
    }
}

function detectStreamType(url) {
    if (!url) return 'http';
    if (url.startsWith('/dev/video')) return 'device';
    const lower = url.toLowerCase();
    if (lower.startsWith('rtsp://') || lower.startsWith('rtsps://')) return 'rtsp';
    if (isYouTubeUrl(url)) return 'youtube';
    return 'http';
}

function sourceModeLabel(job) {
    if (job.stream_type === 'youtube') return 'YouTube live stream';
    const mode = job.source_mode || 'auto';
    if (mode === 'image') return 'Static image (snapshot on change)';
    if (mode === 'stream') return 'Live stream';
    if (job.detected_source_mode === 'image') return 'Auto → static image (snapshot on change)';
    if (job.detected_source_mode === 'stream') return 'Auto → live stream';
    return 'Auto-detect';
}

function startEventPolling() {
    fetchEvents();
    _eventPollTimer = setInterval(fetchEvents, 30000);
}

function stopEventPolling() {
    if (_eventPollTimer) {
        clearInterval(_eventPollTimer);
        _eventPollTimer = null;
    }
}

function refreshEventsSoon() {
    setTimeout(fetchEvents, 500);
}

// Close event panel on outside click
document.addEventListener('click', (e) => {
    if (!_eventPanelOpen) return;
    const panel = document.getElementById('event-panel');
    const bell = document.querySelector('.event-bell');
    if (!panel.contains(e.target) && !bell.contains(e.target)) {
        _eventPanelOpen = false;
        panel.style.display = 'none';
    }
});
// ─── End Event Log ────────────────────────────────────────────

// Confirmation system
function showConfirm(message, callback) {
    const modal = document.getElementById('confirm-modal');
    const messageEl = document.getElementById('confirm-message');
    
    messageEl.textContent = message;
    confirmCallback = callback;
    
    modal.classList.add('active');
}

function closeConfirmModal(confirmed) {
    const modal = document.getElementById('confirm-modal');
    modal.classList.remove('active');
    
    if (confirmCallback) {
        confirmCallback(confirmed);
        confirmCallback = null;
    }
}

/**
 * Show a confirmation dialog and execute an action if confirmed.
 * Replaces the repeated showConfirm + if(confirmed) pattern.
 * @param {string} message - Confirmation message
 * @param {Function} actionFn - Async function to run if confirmed
 * @param {Object} opts - Options: { closeModalId: string to close before action }
 */
function confirmAction(message, actionFn, opts = {}) {
    showConfirm(message, async (confirmed) => {
        if (confirmed) {
            if (opts.closeModalId) closeModal(opts.closeModalId);
            await actionFn();
        }
    });
}

/**
 * Toggle visibility of a field group and optionally set required attributes.
 * @param {string} checkboxId - ID of the controlling checkbox
 * @param {string} containerId - ID of the container to show/hide
 * @param {Object} opts - { requiredIds: string[], display: string, onToggle: fn }
 */
function toggleFieldGroup(checkboxId, containerId, opts = {}) {
    const enabled = document.getElementById(checkboxId).checked;
    const container = document.getElementById(containerId);
    if (enabled) {
        container.classList.remove('disabled');
    } else {
        container.classList.add('disabled');
    }
    if (opts.requiredIds) {
        opts.requiredIds.forEach(id => {
            const el = document.getElementById(id);
            if (el) el.required = enabled;
        });
    }
    if (opts.onToggle) opts.onToggle(enabled);
}

/**
 * Set a button's disabled state with consistent styling.
 * @param {string|Element} btnOrId - Button element or ID
 * @param {boolean} disabled - Whether to disable
 */
function setButtonState(btnOrId, disabled) {
    const btn = typeof btnOrId === 'string' ? document.getElementById(btnOrId) : btnOrId;
    if (!btn) return;
    btn.disabled = disabled;
}

// =============================================================================
// SelectionManager — reusable bulk selection for card grids
// =============================================================================

class SelectionManager {
    constructor({ name, cardSelector, dataAttr, controlsId, countId, toggleBtnId, deleteEndpoint, deleteBodyKey, favoriteEndpoint, itemLabel, onReload }) {
        this.name = name;
        this.selected = new Set();
        this.cardSelector = cardSelector;
        this.dataAttr = dataAttr;
        this.controlsId = controlsId;
        this.countId = countId;
        this.toggleBtnId = toggleBtnId;
        this.deleteEndpoint = deleteEndpoint;
        this.deleteBodyKey = deleteBodyKey;
        this.favoriteEndpoint = favoriteEndpoint;
        this.itemLabel = itemLabel;
        this.onReload = onReload;
    }

    has(id) { return this.selected.has(id); }
    get size() { return this.selected.size; }

    handleCardClick(id, event, openFn) {
        if (event.target.type === 'checkbox') return;
        if (this.selected.size > 0) {
            this.toggle(id, event);
        } else {
            openFn(id);
        }
    }

    toggle(id, event) {
        if (event) event.stopPropagation();
        if (this.selected.has(id)) {
            this.selected.delete(id);
        } else {
            this.selected.add(id);
        }
        const card = document.querySelector(`${this.cardSelector}[${this.dataAttr}="${id}"]`);
        if (card) {
            card.classList.toggle('selected', this.selected.has(id));
            const cb = card.querySelector('.capture-checkbox');
            if (cb) cb.checked = this.selected.has(id);
        }
        this.updateControls();
    }

    toggleAll() {
        const cards = document.querySelectorAll(`${this.cardSelector}[${this.dataAttr}]`);
        const allSelected = cards.length > 0 && [...cards].every(c => this.selected.has(parseInt(c.getAttribute(this.dataAttr))));
        cards.forEach(card => {
            const id = parseInt(card.getAttribute(this.dataAttr));
            if (allSelected) {
                this.selected.delete(id);
                card.classList.remove('selected');
                const cb = card.querySelector('.capture-checkbox');
                if (cb) cb.checked = false;
            } else {
                this.selected.add(id);
                card.classList.add('selected');
                const cb = card.querySelector('.capture-checkbox');
                if (cb) cb.checked = true;
            }
        });
        this.updateControls();
    }

    updateControls() {
        const count = this.selected.size;
        const controls = document.getElementById(this.controlsId);

        controls.style.display = count > 0 ? 'flex' : 'none';
        document.getElementById(this.countId).textContent = `${count} selected`;

        // Compare icon: enabled for videos 2-4, captures exactly 2
        if (this.name === 'videos') {
            const compareBtn = document.getElementById('video-compare-btn');
            if (compareBtn) compareBtn.disabled = !(count >= 2 && count <= 4);
            const mergeBtn = document.getElementById('video-merge-btn');
            if (mergeBtn) mergeBtn.disabled = count < 2;
        } else if (this.name === 'captures') {
            const compareBtn = document.getElementById('capture-compare-btn');
            if (compareBtn) compareBtn.disabled = !(count >= 1 && count <= 2);
        }

        // Smart favorite: check if all selected are favorited
        const favBtnId = this.name === 'videos' ? 'video-fav-btn' : 'capture-fav-btn';
        const favBtn = document.getElementById(favBtnId);
        if (favBtn && count > 0) {
            const allFav = this._allSelectedFavorited();
            favBtn.classList.toggle('fav-active', allFav);
            favBtn.title = allFav ? 'Unfavorite' : 'Favorite';
        }

        // Select all toggle icon title
        const cards = document.querySelectorAll(`${this.cardSelector}[${this.dataAttr}]`);
        const allSelected = cards.length > 0 && [...cards].every(c => this.selected.has(parseInt(c.getAttribute(this.dataAttr))));
        const toggleBtn = document.getElementById(this.toggleBtnId);
        if (toggleBtn) toggleBtn.title = allSelected ? 'Clear Selection' : 'Select Visible';
    }

    _allSelectedFavorited() {
        for (const id of this.selected) {
            const card = document.querySelector(`${this.cardSelector}[${this.dataAttr}="${id}"]`);
            if (card) {
                const favBtn = card.querySelector('.card-fav-btn');
                if (favBtn && !favBtn.classList.contains('favorited')) return false;
            }
        }
        return true;
    }

    smartFavorite() {
        if (this.selected.size === 0) return;
        const allFav = this._allSelectedFavorited();
        this.favoriteSelected(!allFav);
    }

    clear() {
        this.selected.clear();
        document.querySelectorAll(`${this.cardSelector}.selected`).forEach(c => c.classList.remove('selected'));
        document.querySelectorAll(`${this.cardSelector} .capture-checkbox`).forEach(cb => cb.checked = false);
        this.updateControls();
    }

    deleteSelected() {
        const count = this.selected.size;
        if (count === 0) return;
        const plural = count > 1 ? 's' : '';
        confirmAction(
            `Are you sure you want to delete ${count} ${this.itemLabel}${plural}?`,
            async () => {
                try {
                    const result = await apiRequest(this.deleteEndpoint, {
                        method: 'POST',
                        body: { [this.deleteBodyKey]: [...this.selected] }
                    });
                    if (result.errors && result.errors.length > 0) {
                        showNotification(`Deleted ${result.deleted} of ${result.requested} ${this.itemLabel}s. Some errors occurred.`, 'warning');
                    } else {
                        showNotification(`Deleted ${result.deleted} ${this.itemLabel}${result.deleted > 1 ? 's' : ''}`);
                    }
                    this.selected.clear();
                    this.onReload();
                    this.updateControls();
                    refreshEventsSoon();
                } catch (error) {
                    showNotification(`Failed to delete ${this.itemLabel}s`, 'error');
                }
            }
        );
    }

    favoriteSelected(isFavorite) {
        const count = this.selected.size;
        if (count === 0) return;
        (async () => {
            try {
                await apiRequest(this.favoriteEndpoint, {
                    method: 'POST',
                    body: { ids: [...this.selected], is_favorite: isFavorite }
                });
                showNotification(`${count} ${this.itemLabel}${count > 1 ? 's' : ''} ${isFavorite ? 'favorited' : 'unfavorited'}`);
                await this.onReload();
                this.updateControls();
            } catch (error) {
                showNotification('Failed to update favorites', 'error');
            }
        })();
    }
}

// Prevent Enter key from submitting forms
function preventEnterSubmit(event) {
    if (event.key === 'Enter' && event.target.tagName !== 'TEXTAREA') {
        event.preventDefault();
        return false;
    }
}

// Toggle time window fields visibility
let _timeWindowListenersAdded = false;
function toggleTimeWindow() {
    toggleFieldGroup('time_window_enabled', 'time-window-fields', {
        requiredIds: ['time_window_start', 'time_window_end'],
        onToggle: (enabled) => {
            if (enabled && !_timeWindowListenersAdded) {
                document.getElementById('time_window_start').addEventListener('change', updateDurationEstimate);
                document.getElementById('time_window_end').addEventListener('change', updateDurationEstimate);
                _timeWindowListenersAdded = true;
            }
            updateDurationEstimate();
        }
    });
}

// Initialize app
// Real initialization is deferred until the server confirms a valid session
// (see initAuthGate / startApp below).
document.addEventListener('DOMContentLoaded', () => {
    initAuthGate();
});

function startApp() {
    if (_appStarted) return;
    _appStarted = true;

    setupNavigation();

    // Populate template variable hints from shared definitions
    const settingsVars = document.getElementById('settings-naming-vars');
    if (settingsVars) settingsVars.innerHTML = renderVarHints(NAMING_PATTERN_VARS) + ' (' + renderDocLink('docs') + ')';
    const jobVars = document.getElementById('job-naming-vars');
    if (jobVars) jobVars.innerHTML = renderDocLink('Variable reference');
    
    // Measure navbar height for detail view layout calculations
    const navbar = document.querySelector('.navbar');
    if (navbar) {
        const updateNavbarHeight = () => {
            document.documentElement.style.setProperty('--navbar-height', navbar.offsetHeight + 'px');
        };
        updateNavbarHeight();
        window.addEventListener('resize', updateNavbarHeight);
    }
    // Load tags globally (needed by tag pickers in modals)
    loadTagManager();
    
    // Start event log polling
    startEventPolling();

    // Auto-load more timelapses when the list is scrolled near the bottom
    window.addEventListener('scroll', handleVideosScroll, { passive: true });
    
    // Route based on current URL path (with hash fallback for old bookmarks)
    handleRoute();
    
    // Setup refresh intervals
    refreshIntervals.push(setInterval(() => {
        if (currentView === 'jobs') loadJobs();
    }, 5000));
    
    // Setup event listeners for job creation form
    const startInput = document.getElementById('start_datetime');
    const intervalInput = document.getElementById('interval_seconds');
    
    if (startInput) {
        startInput.addEventListener('change', updateEndDateMin);
    }
    if (intervalInput) {
        intervalInput.addEventListener('change', updateEndDateMin);
    }
    
    // Setup range checkbox — duration estimate updates
    document.getElementById('use_range').addEventListener('change', (e) => {
        if (e.target.checked) {
            setTimeout(() => updateVideoDurationEstimate(), 100);
        } else {
            updateVideoDurationEstimate();
        }
    });
    
    // Setup framerate change listener for video modal
    const videoFramerateInput = document.getElementById('video_framerate');
    if (videoFramerateInput) {
        videoFramerateInput.addEventListener('change', () => {
            if (window.currentJobId) {
                updateVideoDurationEstimate();
            }
        });
        videoFramerateInput.addEventListener('input', debounce(() => {
            if (window.currentJobId) {
                updateVideoDurationEstimate();
            }
        }, 300));
    }

    // Quality / encoder changes re-estimate how long the manual build will take
    ['video_quality', 'video_encoder'].forEach(id => {
        const el = document.getElementById(id);
        if (el) el.addEventListener('change', scheduleVideoBuildEstimate);
    });

    // Setup duration estimate listeners for job creation form
    const jobCreationEstimateFields = ['start_datetime', 'end_datetime', 'interval_seconds', 'framerate', 
                                       'time_window_enabled', 'time_window_start', 'time_window_end'];
    jobCreationEstimateFields.forEach(fieldId => {
        const element = document.getElementById(fieldId);
        if (element) {
            element.addEventListener('change', updateDurationEstimate);
            element.addEventListener('input', updateDurationEstimate);
        }
    });
    
    // Trigger initial duration estimate
    updateDurationEstimate();
    
    // Mount create-job auto-build overlay widget
    initCreateJobOverlay();

    // Detected video encoders for the job forms
    loadEncoderOptions();
    
    // Prevent Enter key from submitting forms (the login form is the one place
    // where Enter should submit, so it is excluded)
    document.querySelectorAll('form:not(#login-form)').forEach(form => {
        form.addEventListener('keydown', preventEnterSubmit);
    });
}

// =============================================================================
// Authentication gate
// =============================================================================

let _appStarted = false;
let _sessionExpiredHandled = false;

async function initAuthGate() {
    let status = null;
    let reachable = false;

    try {
        const res = await fetch('/api/auth/status', {
            credentials: 'same-origin',
            cache: 'no-store'
        });
        if (res.ok) {
            status = await res.json();
            reachable = true;
        }
    } catch (e) {
        // Server unreachable (or opened as a static preview without the API).
    }

    if (status && status.authenticated) {
        window._currentUser = { username: status.username, role: status.role };
        showApp();
        return;
    }

    if (!reachable) {
        showLoginScreen('Could not reach the Meteocam server.');
    } else if (status && status.password_set === false) {
        showLoginScreen('No password is configured yet. Check the container logs for the initial password.');
    } else {
        showLoginScreen('');
    }
}

function showApp() {
    document.body.classList.remove('auth-checking', 'auth-unauthenticated');
    document.body.classList.add('auth-ready');
    startApp();
}

function showLoginScreen(message) {
    document.body.classList.remove('auth-checking', 'auth-ready');
    document.body.classList.add('auth-unauthenticated');

    const errorEl = document.getElementById('login-error');
    if (errorEl) {
        errorEl.textContent = message || '';
    }

    const input = document.getElementById('login-password');
    if (input) {
        input.value = '';
        setTimeout(() => input.focus(), 30);
    }
}

function stopAllPolling() {
    refreshIntervals.forEach(clearInterval);
    refreshIntervals = [];
    if (videoRefreshInterval) {
        clearInterval(videoRefreshInterval);
        videoRefreshInterval = null;
    }
    if (typeof stopEventPolling === 'function') stopEventPolling();
    if (typeof stopHomepagePoll === 'function') stopHomepagePoll();
    if (typeof stopWallPoll === 'function') stopWallPoll();
}

function handleSessionExpired() {
    if (_sessionExpiredHandled) return;
    _sessionExpiredHandled = true;
    stopAllPolling();
    showLoginScreen('Your session has expired. Sign in again.');
}

async function submitLogin(event) {
    event.preventDefault();

    const input = document.getElementById('login-password');
    const button = document.getElementById('login-submit-btn');
    const errorEl = document.getElementById('login-error');
    if (!input || !button) return;

    if (errorEl) errorEl.textContent = '';
    button.disabled = true;
    button.textContent = 'Signing in...';

    try {
        const res = await fetch('/api/auth/login', {
            method: 'POST',
            credentials: 'same-origin',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                username: document.getElementById('login-username')?.value.trim() || 'admin',
                password: input.value,
            })
        });

        if (res.ok) {
            window.location.reload();
            return;
        }

        let message = 'Incorrect password.';
        if (res.status === 429) {
            message = 'Too many failed attempts. Try again in a few minutes.';
        } else {
            try {
                const data = await res.json();
                if (typeof data.detail === 'string') message = data.detail;
            } catch (e) { /* keep fallback */ }
        }
        if (errorEl) errorEl.textContent = message;
        input.select();
    } catch (e) {
        if (errorEl) errorEl.textContent = 'Could not reach the server.';
    } finally {
        button.disabled = false;
        button.textContent = 'Sign in';
    }
}

async function logout() {
    try {
        await fetch('/api/auth/logout', {
            method: 'POST',
            credentials: 'same-origin',
            headers: { 'Content-Type': 'application/json' }
        });
    } catch (e) { /* clear the cookie server-side is best-effort; reload anyway */ }
    window.location.reload();
}

async function changePassword(button) {
    const current = document.getElementById('current-password');
    const next = document.getElementById('new-password');
    const confirm = document.getElementById('confirm-password');
    if (!current || !next || !confirm) return;

    if (!current.value) {
        showNotification('Enter your current password', 'error');
        return;
    }
    if (next.value.length < 8) {
        showNotification('New password must be at least 8 characters', 'error');
        return;
    }
    if (next.value !== confirm.value) {
        showNotification('New passwords do not match', 'error');
        return;
    }

    if (button) button.disabled = true;
    try {
        await apiRequest('/auth/password', {
            method: 'POST',
            body: { current_password: current.value, new_password: next.value }
        });
        current.value = '';
        next.value = '';
        confirm.value = '';
        showNotification('Password updated', 'success');
    } catch (error) {
        showNotification(error.message || 'Failed to update password', 'error');
    } finally {
        if (button) button.disabled = false;
    }
}

// Navigation & Routing
const _routeMap = {
    '/': 'homepage', '/jobs': 'jobs', '/timelapses': 'videos', '/wall': 'wall',
    '/captures': 'captures', '/storage': 'storage', '/settings': 'settings',
};
const _viewToPath = {
    'homepage': '/', 'jobs': '/jobs', 'videos': '/timelapses', 'wall': '/wall',
    'captures': '/captures', 'storage': '/storage', 'settings': '/settings',
    'job-detail': '/jobs', 'video-detail': '/timelapses',
};

function parseRoute(pathname) {
    pathname = pathname || window.location.pathname;
    // Direct view match
    if (_routeMap[pathname]) return { view: _routeMap[pathname], id: null };
    // Detail routes: /jobs/:id, /timelapses/:id
    const jobMatch = pathname.match(/^\/jobs\/(\d+)$/);
    if (jobMatch) return { view: 'job-detail', id: parseInt(jobMatch[1]) };
    const videoMatch = pathname.match(/^\/timelapses\/(\d+)$/);
    if (videoMatch) return { view: 'video-detail', id: parseInt(videoMatch[1]) };
    // Unknown route falls back to homepage
    return { view: 'homepage', id: null };
}

function handleRoute(pushState = false) {
    const route = parseRoute();
    if (route.view === 'job-detail' && route.id) {
        switchView('job-detail', pushState);
        loadJobDetail(route.id);
    } else if (route.view === 'video-detail' && route.id) {
        switchView('video-detail', pushState);
        loadVideoDetail(route.id);
    } else {
        switchView(route.view, pushState);
    }
}

function navigateTo(path, replace = false) {
    if (replace) {
        history.replaceState({ path }, '', path);
    } else {
        history.pushState({ path }, '', path);
    }
    handleRoute(false);
}

function setupNavigation() {
    document.querySelectorAll('.nav-link').forEach(link => {
        link.addEventListener('click', (e) => {
            e.preventDefault();
            closeMobileNav();
            navigateTo(e.currentTarget.getAttribute('href'));
        });
    });
    
    // Handle browser back/forward buttons
    window.addEventListener('popstate', (e) => {
        // If a modal is open, close the topmost one
        const activeModals = document.querySelectorAll('.modal.active');
        if (activeModals.length > 0) {
            _closingFromPopstate = true;
            _modalHistoryDepth = Math.max(0, _modalHistoryDepth - 1);
            const topModal = activeModals[activeModals.length - 1];
            if (topModal.id === 'comparison-modal') {
                closeComparison();
            } else if (topModal.id === 'confirm-modal') {
                topModal.classList.remove('active');
            } else {
                closeModal(topModal.id);
            }
            _closingFromPopstate = false;
            return;
        }
        
        handleRoute(false);
    });
}

function switchView(view, pushState = true) {
    // Remember where the user was in the Timelapses list before leaving it.
    if (currentView === 'videos' && view !== 'videos') {
        rememberVideosScroll();
    }
    // Clean up video detail polling when leaving that view
    if (view !== 'video-detail' && _videoDetailPollInterval) {
        clearInterval(_videoDetailPollInterval);
        _videoDetailPollInterval = null;
    }
    // Clean up homepage polling when leaving
    if (view !== 'homepage') stopHomepagePoll();
    // Clean up camera wall polling / fullscreen when leaving
    if (view !== 'wall') stopWall();
    
    // Update navigation highlights (Jobs active for job-detail, Timelapses for video-detail, none for homepage)
    const navView = (view === 'job-detail') ? 'jobs' : (view === 'video-detail') ? 'videos' : view;
    document.querySelectorAll('.nav-link').forEach(link => {
        link.classList.toggle('active', link.dataset.view === navView);
    });
    
    // Update content
    document.querySelectorAll('.view').forEach(v => {
        v.classList.toggle('active', v.id === `${view}-view`);
    });
    
    // Lock page scroll when a detail view is active (sidebar stays static, only config scrolls)
    const isDetail = (view === 'job-detail' || view === 'video-detail');
    document.body.classList.toggle('detail-view-active', isDetail);
    document.body.classList.toggle('wall-view-active', view === 'wall');
    
    currentView = view;
    
    // Push to browser history if requested
    if (pushState && _viewToPath[view]) {
        history.pushState({ path: _viewToPath[view] }, '', _viewToPath[view]);
    }
    
    // Load data for list views
    if (view === 'homepage') loadHomepage();
    if (view === 'jobs') loadJobs();
    if (view === 'videos') loadVideos({ restoreScroll: _videosScrollState.pending });
    if (view === 'storage') loadStorage();
    if (view === 'settings') loadSettings();
    if (view === 'captures') loadCaptures();
    if (view === 'wall') loadWall();
}

// Jobs
let allJobs = [];

async function loadJobs() {
    try {
        const jobs = await apiRequest('/jobs/');
        allJobs = jobs;
        // Seed the pin state so the toggle buttons know what's pinned even when
        // the user lands straight on the Jobs view without visiting the homepage
        _dashboardPinnedJobIds = jobs.filter(j => j.dashboard_enabled).map(j => j.id);
        // Initialize status filter (once)
        const statusWrap = document.getElementById('job-status-filter-wrap');
        if (statusWrap && !statusWrap._statusFilterSelected) {
            renderStatusFilter('job-status-filter-wrap', () => filterJobs());
        }
        // Initialize tag filter (once)
        const tagWrap = document.getElementById('job-tag-filter-wrap');
        if (tagWrap && !tagWrap._tagFilterSelected) {
            renderTagFilter('job-tag-filter-wrap', () => filterJobs());
        }
        filterJobs();
        updateJobWarningBadge(jobs);
    } catch (error) {
        console.error('Failed to load jobs:', error);
    }
}

function filterJobs() {
    const search = (document.getElementById('job-search').value || '').toLowerCase();
    const activeStatuses = getStatusFilterValues('job-status-filter-wrap');
    const sort = document.getElementById('job-sort').value;
    
    let filtered = allJobs;
    
    if (search) {
        filtered = filtered.filter(j =>
            j.name.toLowerCase().includes(search) ||
            j.url.toLowerCase().includes(search)
        );
    }
    
    if (activeStatuses.length > 0) {
        filtered = filtered.filter(j => activeStatuses.includes(j.status));
    }
    
    // Tag filter
    const selectedTagIds = getTagFilterIds('job-tag-filter-wrap');
    if (selectedTagIds.length > 0) {
        filtered = filtered.filter(j =>
            j.tags && j.tags.some(t => selectedTagIds.includes(t.id))
        );
    }
    
    // Sort
    filtered = [...filtered];
    switch (sort) {
        case 'created_asc': filtered.sort((a, b) => a.created_at.localeCompare(b.created_at)); break;
        case 'name_asc': filtered.sort((a, b) => a.name.localeCompare(b.name)); break;
        case 'name_desc': filtered.sort((a, b) => b.name.localeCompare(a.name)); break;
        case 'captures_desc': filtered.sort((a, b) => b.capture_count - a.capture_count); break;
        default: filtered.sort((a, b) => b.created_at.localeCompare(a.created_at)); break;
    }
    
    const hasFilters = search || activeStatuses.length > 0 || selectedTagIds.length > 0;
    document.getElementById('job-filter-reset').style.display = hasFilters ? '' : 'none';
    
    renderJobs(filtered);
}

function resetJobFilters() {
    document.getElementById('job-search').value = '';
    clearStatusFilter('job-status-filter-wrap');
    clearTagFilter('job-tag-filter-wrap');
    filterJobs();
}

function renderJobs(jobs) {
    const container = document.getElementById('jobs-list');
    const countEl = document.getElementById('job-count');
    if (countEl) countEl.textContent = `${allJobs.length} jobs`;
    
    if (jobs.length === 0) {
        container.innerHTML = `
            <div class="empty-state">
                <h3>No jobs yet</h3>
                <p>Create your first timelapse job to get started</p>
            </div>
        `;
        return;
    }
    
    container.innerHTML = jobs.map((job, idx) => {
        const thumbnailHtml = job.latest_capture 
            ? `<div class="job-thumbnail" style="background-image: url('${API_BASE}/captures/${job.latest_capture.id}/thumbnail'); background-size: cover; background-position: center; height: 120px; border-radius: var(--radius-md); margin-bottom: 1rem;"></div>`
            : `<div class="job-thumbnail" style="background: var(--border-color); height: 120px; border-radius: var(--radius-md); margin-bottom: 1rem; display: flex; align-items: center; justify-content: center; color: var(--text-secondary);">No captures yet</div>`;
        
        // Determine status display
        let statusLabel, statusClass;
        if (job.status === 'warning') {
            statusLabel = 'Warning';
            statusClass = 'warning';
        } else if (job.status === 'sleeping') {
            statusLabel = 'Sleeping';
            statusClass = 'sleeping';
        } else if (job.status === 'disabled') {
            statusLabel = 'Disabled';
            statusClass = 'disabled';
        } else {
            statusLabel = job.status.charAt(0).toUpperCase() + job.status.slice(1);
            statusClass = job.status;
        }
        
        // Build time window info
        let timeWindowInfo = '';
        if (job.time_window_enabled) {
            timeWindowInfo = `<div><strong>Time Window:</strong> ${job.time_window_start} - ${job.time_window_end}</div>`;
        }
        
        // Last capture info
        let lastCaptureInfo = '';
        if (job.latest_capture && job.latest_capture.captured_at) {
            lastCaptureInfo = `<div><strong>Last Capture:</strong> ${formatDateTime(job.latest_capture.captured_at)}</div>`;
        } else if (job.capture_count === 0) {
            lastCaptureInfo = `<div><strong>Last Capture:</strong> No captures yet</div>`;
        }
        
        // Next capture info
        let nextCaptureInfo = '';
        // Use next_scheduled_capture_at from scheduler (schedule-based) if available, fallback to next_capture_at
        const nextCapture = job.next_scheduled_capture_at || job.next_capture_at;
        if (nextCapture && job.status !== 'disabled' && job.status !== 'completed') {
            nextCaptureInfo = `<div><strong>Next Capture:</strong> ${formatDateTime(nextCapture)}</div>`;
        }
        
        let nextAutoBuildInfo = '';
        if (job.next_auto_build_at && job.auto_build_enabled) {
            nextAutoBuildInfo = `<div><strong>Next Auto-Build:</strong> ${formatDateTime(job.next_auto_build_at)}</div>`;
        }
        
        return `
        <div class="job-card" style="--i:${idx}" onclick="navigateTo('/jobs/${job.id}')">
            ${thumbnailHtml}
            <div class="job-card-header">
                <div class="job-card-title">${escapeHtml(job.name)}</div>
                <div class="job-card-status-row">
                    <span class="job-status ${statusClass}">${statusLabel}</span>
                    ${job.auto_build_enabled ? '<span class="auto-build-badge">Auto-Build</span>' : ''}
                    ${job.dashboard_enabled ? `<span class="auto-build-badge dashboard-badge">On Dashboard</span>` : ''}
                </div>
            </div>
            <div class="job-info">
                <div><strong>${job.stream_type === 'device' ? 'Device:' : (job.stream_type === 'youtube' ? 'YouTube URL:' : 'Stream URL:')}</strong> <span style="overflow: hidden; text-overflow: ellipsis; white-space: nowrap; display: inline-block; max-width: 250px; vertical-align: bottom;">${escapeHtml(job.stream_type === 'device' ? job.url : getStreamHost(job.url))}</span></div>
                ${job.stream_type !== 'device' ? `<div><strong>Source:</strong> ${sourceModeLabel(job)}</div>` : ''}
                <div><strong>Interval:</strong> ${job.interval_seconds}s</div>
                <div><strong>Quality:</strong> ${(job.capture_quality || 'maximum').charAt(0).toUpperCase() + (job.capture_quality || 'maximum').slice(1)} · ${job.capture_resolution && job.capture_resolution !== 'native' ? job.capture_resolution : (job.source_width && job.source_height ? job.source_width + 'x' + job.source_height : 'Native')}</div>
                ${timeWindowInfo}
                ${job.start_datetime ? `<div><strong>Start:</strong> ${formatDateTimeNoSeconds(job.start_datetime)}</div>` : ''}
                ${job.end_datetime ? `<div><strong>End:</strong> ${formatDateTimeNoSeconds(job.end_datetime)}</div>` : '<div><strong>Ongoing capture</strong></div>'}
                ${nextCaptureInfo}
                ${nextAutoBuildInfo}
                ${lastCaptureInfo}
                <div style="margin-top: 0.5rem;">
                    <a href="#" onclick="event.stopPropagation(); viewJobCaptures(${job.id}); return false;" 
                       style="color: var(--primary-color); text-decoration: underline; font-weight: 500;"
                       title="View captures">
                        ${job.capture_count} captures
                    </a> · 
                    ${job.video_count > 0 ? `<a href="#" onclick="event.stopPropagation(); viewJobTimelapses(${job.id}); return false;"
                       style="color: var(--primary-color); text-decoration: underline; font-weight: 500;"
                       title="View timelapses">
                        ${job.video_count} timelapse${job.video_count !== 1 ? 's' : ''}
                    </a> · ` : ''}
                    <span class="stat-inline">${formatBytes(job.storage_size)}</span>
                </div>
            </div>
            ${job.tags && job.tags.length ? `<div class="job-card-tags"><div class="card-tags">${job.tags.map(t => tagChipHTML(t, true)).join('')}</div></div>` : ''}
        </div>
    `;
    }).join('');
}

async function loadJobDetail(jobId) {
    currentJobId = jobId;
    try {
        const [job, capturesData, dashboard] = await Promise.all([
            apiRequest(`/jobs/${jobId}`),
            apiRequest('/captures/', { query: { job_id: jobId, page: 1, page_size: 1, sort_order: 'desc' } }),
            apiRequest('/jobs/dashboard')
        ]);

        // Keep the pin toggle's cap check accurate when this view is reached
        // directly (deep link / reload) without passing through the jobs list
        _dashboardPinnedJobIds = dashboard.map(j => j.id);
        
        const content = document.getElementById('job-detail-content');
        const title = document.getElementById('job-detail-title');
        title.textContent = job.name;
        
        content.innerHTML = `
                <div class="detail-layout">
                    <div class="detail-sidebar">
                        ${renderJobSidebar(job, capturesData)}
                    </div>
                    <div class="detail-main">
                        ${renderJobWarning(job)}
                        ${renderJobTimeWindow(job)}
                        ${renderJobSourceSection(job)}
                        ${renderJobScheduleSection(job)}
                        ${renderJobWeatherSection(job)}
                        ${renderJobAutoBuildSection(job)}
                        ${renderJobDashboardSection(job)}
                        <div class="form-section">
                            <div class="form-section-title">Tags</div>
                            <div class="form-group" style="margin-bottom: 1rem;">
                                <div class="tag-picker" id="edit-job-tags"></div>
                            </div>
                        </div>
                    </div><!-- /detail-main -->
                </div><!-- /detail-layout -->
                <input type="hidden" id="edit_start_datetime" value="${job.start_datetime}">
        `;
        
        initJobDetailPostRender(job, capturesData);
    } catch (error) {
        console.error('Failed to load job details:', error);
        showNotification('Failed to load job details', 'error');
        navigateTo('/jobs');
    }
}

function renderJobSidebar(job, capturesData) {
    const { statusLabel, statusClass } = getJobStatusDisplay(job);
    const lastCaptureHtml = capturesData.captures?.length > 0
        ? `<div><strong>Last Capture:</strong> ${formatDateTime(capturesData.captures[0].captured_at)}</div>`
        : `<div><strong>Last Capture:</strong> No captures yet</div>`;

    const nextCapture = job.next_scheduled_capture_at || job.next_capture_at;
    const nextCaptureHtml = nextCapture && job.status !== 'disabled' && job.status !== 'completed'
        ? `<div><strong>Next Capture:</strong> ${formatDateTime(nextCapture)}</div>` : '';

    const nextAutoBuildHtml = job.next_auto_build_at && job.auto_build_enabled
        ? `<div><strong>Next Auto-Build:</strong> ${formatDateTime(job.next_auto_build_at)}</div>` : '';

    const autoBuildTimeHtml = job.auto_build_time
        ? `<div><strong>Auto-Build Time:</strong> daily at ${escapeHtml(job.auto_build_time)}</div>` : '';

    const retentionHtml = job.retention_days > 0
        ? `<div><strong>Retention:</strong> <span title="Snapshots older than this are deleted automatically once a day. Favourites are kept.">${job.retention_days} day${job.retention_days === 1 ? '' : 's'}</span></div>` : '';

    return `
        ${capturesData.captures?.length > 0 ? `
            <img src="${API_BASE}/captures/${capturesData.captures[0].id}/image" alt="Latest capture" onclick="openOverlayLightbox(this)" title="Click to enlarge">
        ` : ''}
        <div class="detail-meta">
            <div><strong>Status:</strong> <span class="job-status ${statusClass}">${statusLabel}</span></div>
            <div><strong>Start:</strong> ${formatDateTimeNoSeconds(job.start_datetime)}</div>
            ${job.end_datetime ? `<div><strong>End:</strong> ${formatDateTimeNoSeconds(job.end_datetime)}</div>` : ''}
            ${nextCaptureHtml}
            ${nextAutoBuildHtml}
            ${autoBuildTimeHtml}
            ${retentionHtml}
            ${lastCaptureHtml}
            <div><strong>Storage:</strong> ${formatBytes(job.storage_size)}</div>
            <div><strong>Snapshot URL:</strong> <a href="/${escapeAttr(job.slug || '')}" target="_blank" rel="noopener" title="Latest snapshot as a static image">/${escapeHtml(job.slug || '—')}</a> <small style="color: var(--text-secondary);">${job.snapshot_public ? '(public)' : '(API key required)'}</small></div>
            <div><strong>Pattern:</strong> <span class="text-xs" style="color: var(--text-secondary);">${escapeHtml(job.naming_pattern || '{job_name}_{count}_{timestamp}')}</span></div>
            <div><strong>Folder:</strong> <span class="text-xs" style="word-break: break-all;">${escapeHtml(job.capture_path)}</span></div>
            <div class="detail-meta-actions">
                <strong>Captures:</strong>
                <a href="#" onclick="event.stopPropagation(); viewJobCaptures(${job.id}); return false;" 
                   style="color: var(--primary-color); text-decoration: none;" title="View captures">
                    ${job.capture_count}
                </a>
                <button class="btn-icon" onclick="event.stopPropagation(); manualCapture(${job.id}, '${escapeAttr(job.name)}')" title="Take Snapshot">
                    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                        <path d="M23 19a2 2 0 0 1-2 2H3a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h4l2-3h6l2 3h4a2 2 0 0 1 2 2z"></path>
                        <circle cx="12" cy="13" r="4"></circle>
                    </svg>
                </button>
                <button class="btn-icon" onclick="event.stopPropagation(); openCompareModal(${job.id})" title="Compare Captures">
                    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                        <rect x="2" y="2" width="20" height="20" rx="2"/>
                        <path d="M12 2v20"/>
                        <circle cx="7.5" cy="7.5" r="1.5"/>
                        <path d="M6 18l3-4 2 2 4-5 3 4"/>
                        <rect x="12" y="2" width="10" height="20" rx="2" fill="currentColor" opacity="0.15" stroke="none"/>
                    </svg>
                </button>
                <button class="btn-icon" onclick="event.stopPropagation(); performMaintenanceScan(${job.id}, '${escapeAttr(job.name)}')" title="Sync">
                    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                        <polyline points="23 4 23 10 17 10"></polyline>
                        <polyline points="1 20 1 14 7 14"></polyline>
                        <path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15"></path>
                    </svg>
                </button>
            </div>
            <div class="detail-meta-actions">
                <strong>Timelapses:</strong>
                ${job.video_count > 0 ? `<a href="#" onclick="event.stopPropagation(); viewJobTimelapses(${job.id}); return false;"
                   style="color: var(--primary-color); text-decoration: none;" title="View timelapses">
                    ${job.video_count}
                </a>` : '0'}
            </div>
        </div>
        <div class="detail-sidebar-actions">
            <button id="save-job-btn" class="btn btn-primary" onclick="saveJobChanges(${job.id})" disabled style="width: 100%;">
                Save Changes
            </button>
            <button class="btn btn-accent btn-sm" onclick="event.stopPropagation(); showProcessVideoModal(${job.id}, '${escapeAttr(job.name)}')" style="width: 100%;">
                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="23 7 16 12 23 17 23 7"/><rect x="1" y="5" width="15" height="14" rx="2" ry="2"/></svg>
                Build Timelapse
            </button>
            ${renderJobActionButtons(job)}
        </div>
    `;
}

function getJobStatusDisplay(job) {
    if (job.status === 'warning') return { statusLabel: 'Warning', statusClass: 'warning' };
    if (job.status === 'sleeping') return { statusLabel: 'Sleeping', statusClass: 'sleeping' };
    if (job.status === 'disabled') return { statusLabel: 'Disabled', statusClass: 'disabled' };
    return { statusLabel: job.status.charAt(0).toUpperCase() + job.status.slice(1), statusClass: job.status };
}

function renderJobActionButtons(job) {
    return `
        <div class="detail-sidebar-actions-row">
            ${job.status !== 'completed' ? 
                `<button class="btn-icon" onclick="confirmCompleteJob(${job.id}, '${escapeAttr(job.name)}')" title="Complete Job">
                    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"/><polyline points="22 4 12 14.01 9 11.01"/></svg>
                </button>` : ''
            }
            ${job.status === 'active' || job.status === 'sleeping' ? 
                `<button class="btn-icon" onclick="confirmDisableJob(${job.id}, '${escapeAttr(job.name)}')" title="Disable Job">
                    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><line x1="10" y1="15" x2="10" y2="9"/><line x1="14" y1="15" x2="14" y2="9"/></svg>
                </button>` :
                job.status === 'disabled' ?
                `<button class="btn-icon" onclick="confirmEnableJob(${job.id}, '${escapeAttr(job.name)}')" title="Enable Job">
                    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><polygon points="10 8 16 12 10 16 10 8"/></svg>
                </button>` : ''
            }
            <button class="btn-icon" onclick="duplicateJob(${job.id})" title="Duplicate Job">
                <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                    <rect x="9" y="9" width="13" height="13" rx="2" ry="2"></rect>
                    <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"></path>
                </svg>
            </button>
            <button class="btn-icon" onclick="exportJob(${job.id}, '${escapeAttr(job.name)}')" title="Export Job">
                <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                    <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/>
                </svg>
            </button>
            <button class="btn-icon" onclick="deleteJob(${job.id}, '${escapeAttr(job.name)}')" title="Delete Job">
                <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                    <polyline points="3 6 5 6 21 6"></polyline>
                    <path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"></path>
                    <line x1="10" y1="11" x2="10" y2="17"></line>
                    <line x1="14" y1="11" x2="14" y2="17"></line>
                </svg>
            </button>
        </div>
    `;
}

function renderJobWarning(job) {
    if (job.status !== 'warning' || !job.warning_message) return '';
    return `
        <div class="info-box" style="margin-bottom: 1rem; border-left-color: var(--warning-color);">
            <div>
                <strong style="color: var(--warning-color);">Capture Warning</strong>
                <p class="mt-sm text-base">${escapeHtml(job.warning_message)}</p>
                <p class="mt-sm text-xs" style="opacity: 0.8;">Verify settings for the job. The job will continue attempting captures in case this is a temporary issue.</p>
            </div>
        </div>
    `;
}

function renderJobTimeWindow(job) {
    if (!job.time_window_enabled) return '';
    return `
        <div class="info-box" style="margin: 1rem 0;">
            <div>
                <strong>Time Window Enabled</strong>
                <p class="mt-sm text-base">Captures only happen between <strong>${job.time_window_start}</strong> and <strong>${job.time_window_end}</strong> each day.</p>
                ${job.time_window_start > job.time_window_end ? '<p class="mt-sm text-xs" style="opacity: 0.8;">This window spans midnight (e.g., captures from evening to early morning)</p>' : ''}
            </div>
        </div>
    `;
}

function renderJobSourceSection(job) {
    const sourceInput = job.stream_type === 'device' ? `
        <label>Camera Device</label>
        <div class="source-row">
            <select id="edit_device_path" class="form-control" style="flex: 1; min-width: 0;">
                <option value="${escapeAttr(job.url)}" selected>${escapeHtml(job.url)}</option>
            </select>
            <input type="hidden" id="edit_url" value="${escapeAttr(job.url)}">
            <button type="button" class="compare-btn" onclick="refreshDevices('edit_device_path')" title="Refresh devices" style="padding: 0.625rem 0.5rem;">
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                    <polyline points="23 4 23 10 17 10"></polyline>
                    <path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"></path>
                </svg>
            </button>
            <button type="button" class="compare-btn" onclick="previewStream('edit_device_path', 'edit-preview-result', 'edit_capture_quality', 'edit_capture_resolution', 'edit-source-info', 'edit-source-dimensions')" style="white-space: nowrap; display: flex; align-items: center; gap: 0.35rem;">
                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                    <path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"></path>
                    <circle cx="12" cy="12" r="3"></circle>
                </svg>
                Preview
            </button>
            <div class="warn-after-group">
                <label>Warn After</label>
                <input type="number" id="edit_warning_threshold" class="form-control" value="${job.warning_threshold || 3}" min="1" max="50">
            </div>
        </div>
    ` : `
        <label>Stream URL *</label>
        <div class="source-row">
            <input type="text" id="edit_url" class="form-control" value="${escapeAttr(job.url)}" required style="flex: 1; min-width: 0;">
            <button type="button" class="compare-btn" onclick="previewStream('edit_url', 'edit-preview-result', 'edit_capture_quality', 'edit_capture_resolution', 'edit-source-info', 'edit-source-dimensions')" style="white-space: nowrap; display: flex; align-items: center; gap: 0.35rem;">
                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                    <path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"></path>
                    <circle cx="12" cy="12" r="3"></circle>
                </svg>
                Preview
            </button>
            <div class="warn-after-group">
                <label>Warn After</label>
                <input type="number" id="edit_warning_threshold" class="form-control" value="${job.warning_threshold || 3}" min="1" max="50">
            </div>
        </div>
        ${job.stream_type === 'youtube' ? `
        <div class="form-group" style="margin-top: 0.5rem; margin-bottom: 0;">
            <small style="color: var(--text-secondary);">
                YouTube live stream — each capture resolves the current stream URL with yt-dlp, so the stream must be public (or unlisted) and currently live.
            </small>
        </div>
        ` : `
        <div class="form-group" style="margin-top: 0.5rem; margin-bottom: 0;">
            <label>HTTP Source <small style="color:var(--text-secondary);font-weight:normal;font-size:0.75rem;">(live stream vs. periodically-updated image)</small></label>
            <select id="edit_source_mode" class="form-control" style="max-width: 320px;">
                <option value="auto" ${(!job.source_mode || job.source_mode === 'auto') ? 'selected' : ''}>Auto-detect (recommended)</option>
                <option value="stream" ${job.source_mode === 'stream' ? 'selected' : ''}>Live stream (MJPEG / HTTP video)</option>
                <option value="image" ${job.source_mode === 'image' ? 'selected' : ''}>Static image (updates on a schedule)</option>
            </select>
            <small style="color: var(--text-secondary); display: block; margin-top: 0.35rem;">
                ${job.detected_source_mode ? `Auto-detect result: <strong>${job.detected_source_mode === 'image' ? 'static image' : 'live stream'}</strong>. ` : ''}For a static image, the Capture Interval becomes the check interval and a snapshot is stored only when the image changes.
            </small>
        </div>
        `}
    `;

    return `
        <div class="form-section">
            <div class="form-section-title">Source</div>
            <div class="form-group" style="margin-bottom: 0.75rem;">
                ${sourceInput}
                <div id="edit-preview-result" class="test-result"></div>
            </div>
            <div class="form-row-wrap" style="gap: 1rem; margin-top: 0.75rem;">
                <div class="form-group" style="flex: 1; min-width: 140px; margin-bottom: 0;">
                    <label>Capture Quality</label>
                    <select id="edit_capture_quality" class="form-control">
                        <option value="maximum" ${(!job.capture_quality || job.capture_quality === 'maximum') ? 'selected' : ''}>Maximum</option>
                        <option value="high" ${job.capture_quality === 'high' ? 'selected' : ''}>High</option>
                        <option value="medium" ${job.capture_quality === 'medium' ? 'selected' : ''}>Medium</option>
                        <option value="low" ${job.capture_quality === 'low' ? 'selected' : ''}>Low</option>
                    </select>
                </div>
                <div class="form-group" style="flex: 1; min-width: 140px; margin-bottom: 0;">
                    <label>Capture Resolution</label>
                    <select id="edit_capture_resolution" class="form-control">
                        <option value="native" selected>Native</option>
                        ${job.capture_resolution && job.capture_resolution !== 'native' ? `<option value="${escapeAttr(job.capture_resolution)}" selected>${escapeHtml(job.capture_resolution)}</option>` : ''}
                    </select>
                </div>
                <div class="form-group" id="edit-source-info" style="flex: 0 0 auto; display: none; align-self: flex-end; padding-bottom: 0.35rem; margin-bottom: 0;">
                    <small id="edit-source-dimensions" style="color: var(--text-secondary);"></small>
                </div>
            </div>
        </div>
    `;
}

function renderJobScheduleSection(job) {
    return `
        <div class="form-section">
            <div class="form-section-title">Schedule</div>
            <div class="form-group" style="margin-bottom: 1rem;">
                <label style="display:flex;align-items:baseline;gap:0.5rem;">End Date & Time <small style="color:var(--text-secondary);font-weight:normal;font-size:0.75rem;">Leave empty for ongoing</small></label>
                <input type="datetime-local" id="edit_end_datetime" class="form-control" style="max-width: 280px;">
            </div>
            
            <div class="form-group mb-lg">
                <div class="form-row-wrap gap-md">
                    <label class="form-row" style="cursor: pointer; margin: 0;">
                        <input type="checkbox" id="edit_time_window_enabled" ${job.time_window_enabled ? 'checked' : ''} style="cursor: pointer;" onchange="toggleEditTimeWindow()">
                        <span><strong>Daily Time Window</strong></span>
                    </label>
                    <div id="edit-time-window-fields" class="toggle-fields form-row ${job.time_window_enabled ? '' : 'disabled'}">
                        <label class="text-sm" style="margin: 0;">Start</label>
                        <div class="time-picker-container" style="margin: 0;">
                            <input type="time" id="edit_time_window_start_time" class="form-control" style="padding: 0.3rem 0.5rem;">
                        </div>
                        <input type="hidden" id="edit_time_window_start">
                        <label class="text-sm" style="margin: 0;">End</label>
                        <div class="time-picker-container" style="margin: 0;">
                            <input type="time" id="edit_time_window_end_time" class="form-control" style="padding: 0.3rem 0.5rem;">
                        </div>
                        <input type="hidden" id="edit_time_window_end">
                    </div>
                </div>
            </div>

            <div class="form-row-wrap" style="gap: 1rem; align-items: flex-start;">
                <div class="form-group" style="margin-bottom: 0;">
                    <label>Capture Interval (s) *</label>
                    <input type="number" id="edit_interval_seconds" class="form-control" value="${job.interval_seconds}" min="0.1" step="0.1" required style="width: 140px;">
                </div>
                <div class="form-group" style="margin-bottom: 0;">
                    <label>Timelapse FPS</label>
                    <input type="number" id="edit_framerate" class="form-control" value="30" min="1" max="120" required style="width: 140px;">
                </div>
                <div class="duration-estimate" id="edit-duration-estimate" style="flex: 1; min-width: 200px; margin: 0;"></div>
            </div>
        </div>
    `;
}

function renderJobWeatherSection(job) {
    return `
        <div class="form-section">
            <div class="form-section-title">Weather &amp; Alerts</div>
            <p class="settings-description" style="margin-bottom:0.75rem;">
                Location for weather overlay variables ({temp} {wind} {conditions} …) and {sunrise}/{sunset}. Data comes from Open-Meteo and needs no account. Add a Sunsethue API key in Settings to also use {sunset_quality}, {sunrise_quality} and related forecast variables.
            </p>
            <div class="form-row">
                <div class="form-group flex-1">
                    <label>Search Location <small style="color:var(--text-secondary);font-weight:normal;font-size:0.75rem;">(fills lat/lon below)</small></label>
                    <input type="text" id="edit_geo_query" class="form-control" placeholder="City or town…"
                           onkeydown="if(event.key==='Enter'){event.preventDefault();searchLocation('edit_geo_query','edit-geo-results','edit_latitude','edit_longitude');}">
                </div>
                <div class="form-group" style="flex:0 0 auto; align-self:flex-end; padding-bottom:0.35rem;">
                    <button type="button" class="btn btn-secondary compare-btn" onclick="searchLocation('edit_geo_query','edit-geo-results','edit_latitude','edit_longitude')">Search</button>
                </div>
            </div>
            <div id="edit-geo-results" style="display:none; margin-bottom:0.5rem;"></div>
            <div class="form-row">
                <div class="form-group flex-1">
                    <label>Latitude</label>
                    <input type="number" step="any" min="-90" max="90" id="edit_latitude" class="form-control" value="${job.latitude ?? ''}" placeholder="50.0755">
                </div>
                <div class="form-group flex-1">
                    <label>Longitude</label>
                    <input type="number" step="any" min="-180" max="180" id="edit_longitude" class="form-control" value="${job.longitude ?? ''}" placeholder="14.4378">
                </div>
                <div class="form-group" style="flex:0 0 auto; align-self:flex-end; padding-bottom:0.35rem;">
                    <button type="button" class="btn btn-secondary compare-btn" onclick="previewWeather('edit_latitude','edit_longitude','edit-weather-preview')">Test Weather</button>
                </div>
            </div>
            <div id="edit-weather-preview" class="info-box" style="display:none; margin-bottom:0.75rem;"></div>
            <div class="form-group">
                <label style="display:flex; align-items:center; gap:0.5rem; cursor:pointer; margin:0;">
                    <input type="checkbox" id="edit_daylight_only" ${job.daylight_only ? 'checked' : ''} style="cursor:pointer;">
                    <span><strong>Daylight Only</strong></span>
                    <small style="color:var(--text-secondary); font-weight:normal;">capture between sunrise and sunset instead of a fixed time window</small>
                </label>
            </div>
            <div class="form-group" style="margin-bottom:0;">
                <label style="display:flex; align-items:baseline; gap:0.5rem;">
                    Stale Capture Alert
                    <small style="color:var(--text-secondary);font-weight:normal;font-size:0.75rem;">(minutes; 0 = off)</small>
                </label>
                <input type="number" id="edit_stale_alert_minutes" class="form-control" min="0" max="10080" value="${job.stale_alert_minutes || 0}" style="width: 120px;">
                <small style="color: var(--text-secondary); display: block; margin-top: 0.35rem;">
                    Notify when an active job hasn't produced a new snapshot for this long (camera offline, stream hung, …).
                </small>
            </div>
        </div>
    `;
}

const YOUTUBE_CATEGORIES = [
    ['22', 'People & Blogs'],
    ['28', 'Science & Technology'],
    ['19', 'Travel & Events'],
    ['17', 'Sports'],
    ['15', 'Pets & Animals'],
    ['27', 'Education'],
    ['24', 'Entertainment'],
    ['10', 'Music'],
    ['2', 'Autos & Vehicles'],
    ['1', 'Film & Animation'],
    ['25', 'News & Politics'],
    ['26', 'Howto & Style'],
];

const YOUTUBE_PRIVACY = [
    ['unlisted', 'Unlisted'],
    ['public', 'Public'],
    ['private', 'Private'],
];

/** <option> markup for the edit form's YouTube selects. */
function youtubeSelectOptions(kind, selected) {
    if (kind === 'privacy') {
        const value = selected || 'unlisted';
        return YOUTUBE_PRIVACY
            .map(([v, label]) => `<option value="${v}" ${value === v ? 'selected' : ''}>${label}</option>`)
            .join('');
    }
    // A stored category that isn't in our short list is preserved as-is.
    const list = YOUTUBE_CATEGORIES.slice();
    const value = selected || '22';
    if (!list.some(([v]) => v === value)) list.push([value, `Category ${value}`]);
    return list
        .map(([v, label]) => `<option value="${v}" ${value === v ? 'selected' : ''}>${label}</option>`)
        .join('');
}

function renderJobAutoBuildSection(job) {
    return `
        <div class="form-section">
            <div class="form-section-title">Auto Build</div>
            <div class="form-group" style="margin-bottom: 1rem;">
                <label style="display: flex; align-items: center; gap: 0.5rem; cursor: pointer; margin-bottom: 0.5rem;">
                    <input type="checkbox" id="edit_auto_build_enabled" ${job.auto_build_enabled ? 'checked' : ''} style="cursor: pointer;" onchange="toggleEditAutoBuildFields()">
                    <span><strong>Enable Auto-Build</strong></span>
                    <small style="color: var(--text-secondary); font-weight: normal; font-size: 0.75rem;">Automatically build on a recurring schedule</small>
                </label>
            </div>

            <div id="edit-auto-build-fields" class="toggle-fields ${job.auto_build_enabled ? '' : 'disabled'}" style="margin-bottom: 1rem; margin-left: 1.5rem;">
                <div class="form-group" style="margin-bottom: 0.75rem;">
                    <label>Build Interval</label>
                    <div style="display: flex; align-items: center; gap: 0.5rem; flex-wrap: wrap;">
                        <input type="number" id="edit_auto_build_interval_hours" class="form-control" min="1" max="8760" value="${job.auto_build_interval_hours || 168}" style="width: 100px;">
                        <small style="color: var(--text-secondary);">hours</small>
                        <div class="auto-build-presets" style="display: flex; gap: 0.25rem; flex-wrap: wrap; margin-left: 0.5rem;">
                            <button type="button" class="btn btn-sm btn-secondary" onclick="setAutoBuildInterval('edit_auto_build_interval_hours', 1)">Hourly</button>
                            <button type="button" class="btn btn-sm btn-secondary" onclick="setAutoBuildInterval('edit_auto_build_interval_hours', 24)">Daily</button>
                            <button type="button" class="btn btn-sm btn-secondary" onclick="setAutoBuildInterval('edit_auto_build_interval_hours', 168)">Weekly</button>
                            <button type="button" class="btn btn-sm btn-secondary" onclick="setAutoBuildInterval('edit_auto_build_interval_hours', 720)">Monthly</button>
                        </div>
                    </div>
                </div>
                <div class="form-group" style="margin-bottom: 0.75rem;">
                    <label>Build at a Specific Time <small style="color:var(--text-secondary);font-weight:normal;font-size:0.75rem;">(optional — overrides the interval, builds once a day)</small></label>
                    <div style="display: flex; align-items: center; gap: 0.5rem; flex-wrap: wrap;">
                        <div class="time-picker-container" style="margin: 0;">
                            <input type="time" id="edit_auto_build_time_time" class="form-control" style="padding: 0.3rem 0.5rem;">
                        </div>
                        <input type="hidden" id="edit_auto_build_time">
                        <button type="button" class="btn btn-sm btn-secondary" onclick="clearAutoBuildTime('edit')">Clear</button>
                        <small style="color: var(--text-secondary);">Builds every day at this local time</small>
                    </div>
                </div>
                <div class="form-row">
                    <div class="form-group flex-1">
                        <label>FPS</label>
                        <input type="number" id="edit_auto_build_fps" class="form-control" min="1" max="120" value="${job.auto_build_fps || 30}">
                    </div>
                    <div class="form-group flex-1">
                        <label>Quality</label>
                        <select id="edit_auto_build_quality" class="form-control">
                            <option value="low" ${job.auto_build_quality === 'low' ? 'selected' : ''}>Low</option>
                            <option value="medium" ${(!job.auto_build_quality || job.auto_build_quality === 'medium') ? 'selected' : ''}>Medium</option>
                            <option value="high" ${job.auto_build_quality === 'high' ? 'selected' : ''}>High</option>
                            <option value="maximum" ${job.auto_build_quality === 'maximum' ? 'selected' : ''}>Maximum</option>
                        </select>
                    </div>
                </div>
                <div class="form-row">
                    <div class="form-group flex-1">
                        <label>Encoder</label>
                        <select id="edit_auto_build_encoder" class="form-control">
                            <option value="auto">Auto (best available)</option>
                        </select>
                        <small id="edit-encoder-hint" style="color:var(--text-secondary); display:block; margin-top:0.25rem;"></small>
                    </div>
                    <div class="form-group flex-1">
                        <label>Target Length <small style="color:var(--text-secondary);font-weight:normal;font-size:0.75rem;">(seconds; 0 = use FPS)</small></label>
                        <input type="number" id="edit_auto_build_target_seconds" class="form-control" min="0" max="86400" value="${job.auto_build_target_seconds || 0}">
                    </div>
                </div>
                <div id="edit-ab-overlay-container"></div>
                ${job.last_auto_build_at ? `<small style="color: var(--text-secondary);">Last auto-build: ${formatDateTime(job.last_auto_build_at)}</small>` : ''}
            </div>
        </div>

        <div class="form-section">
            <div class="form-section-title">YouTube Upload</div>
            <div class="form-group" style="margin-bottom: 1rem;">
                <label style="display: flex; align-items: center; gap: 0.5rem; cursor: pointer; margin-bottom: 0.5rem;">
                    <input type="checkbox" id="edit_youtube_upload_enabled" ${job.youtube_upload_enabled ? 'checked' : ''} style="cursor: pointer;" onchange="toggleYoutubeFields('edit')">
                    <span><strong>Upload Auto-Builds to YouTube</strong></span>
                    <small style="color: var(--text-secondary); font-weight: normal; font-size: 0.75rem;">Every completed auto-build is published using the credentials in Settings</small>
                </label>
            </div>
            <div id="edit-youtube-fields" class="toggle-fields ${job.youtube_upload_enabled ? '' : 'disabled'}" style="margin-bottom: 1rem; margin-left: 1.5rem;">
                <div class="form-group" style="margin-bottom: 0.75rem;">
                    <label>Title</label>
                    <input type="text" id="edit_youtube_title_template" class="form-control" value="${escapeAttr(job.youtube_title_template || '')}" placeholder="{job_name} - {capture_date}">
                    <small style="color: var(--text-secondary); display:block; margin-top:0.35rem;">
                        Variables: {job_name} {capture_date} {capture_date_iso} {date} {time} {frames} {duration} {resolution} {fps} — leave empty for the default.
                    </small>
                </div>
                <div class="form-group" style="margin-bottom: 0.75rem;">
                    <label>Description</label>
                    <textarea id="edit_youtube_description_template" class="form-control" rows="3" placeholder="Timelapse of {job_name} from {capture_date}.">${escapeHtml(job.youtube_description_template || '')}</textarea>
                </div>
                <div class="form-row">
                    <div class="form-group flex-1">
                        <label>Visibility</label>
                        <select id="edit_youtube_privacy_status" class="form-control">
                            ${youtubeSelectOptions('privacy', job.youtube_privacy_status)}
                        </select>
                    </div>
                    <div class="form-group flex-1">
                        <label>Category</label>
                        <select id="edit_youtube_category_id" class="form-control">
                            ${youtubeSelectOptions('category', job.youtube_category_id)}
                        </select>
                    </div>
                </div>
                <div class="form-group" style="margin-bottom: 0.75rem;">
                    <label>Tags <small style="color:var(--text-secondary);font-weight:normal;font-size:0.75rem;">(comma-separated)</small></label>
                    <input type="text" id="edit_youtube_tags" class="form-control" value="${escapeAttr(job.youtube_tags || '')}" placeholder="timelapse, weather">
                </div>
                <div class="form-group" style="margin-bottom: 0.75rem;">
                    <label>Playlist ID <small style="color:var(--text-secondary);font-weight:normal;font-size:0.75rem;">(optional — uploads are added to this playlist)</small></label>
                    <input type="text" id="edit_youtube_playlist_id" class="form-control" value="${escapeAttr(job.youtube_playlist_id || '')}" placeholder="PL…">
                </div>
                <div class="form-group" style="margin-bottom: 0;">
                    <label style="display:flex; align-items:center; gap:0.5rem; cursor:pointer;">
                        <input type="checkbox" id="edit_youtube_upload_thumbnail" ${job.youtube_upload_thumbnail ? 'checked' : ''} style="cursor:pointer;">
                        <span>Use the timelapse thumbnail as the YouTube thumbnail</span>
                    </label>
                    <label style="display:flex; align-items:center; gap:0.5rem; cursor:pointer; margin-top:0.5rem;">
                        <input type="checkbox" id="edit_youtube_made_for_kids" ${job.youtube_made_for_kids ? 'checked' : ''} style="cursor:pointer;">
                        <span>Made for kids</span>
                    </label>
                </div>
            </div>
        </div>

        <div class="form-section">
            <div class="form-section-title">Snapshot Retention</div>
            <div class="form-group" style="margin-bottom: 0.5rem;">
                <label style="display: flex; align-items: baseline; gap: 0.5rem;">
                    Auto-Delete Snapshots After
                    <small style="color:var(--text-secondary);font-weight:normal;font-size:0.75rem;">(0 = keep forever)</small>
                </label>
                <div style="display: flex; align-items: center; gap: 0.5rem; flex-wrap: wrap;">
                    <input type="number" id="edit_retention_days" class="form-control" min="0" max="3650" value="${job.retention_days || 0}" style="width: 100px;">
                    <small style="color: var(--text-secondary);">days</small>
                    <div class="auto-build-presets" style="display: flex; gap: 0.25rem; flex-wrap: wrap; margin-left: 0.5rem;">
                        <button type="button" class="btn btn-sm btn-secondary" onclick="setRetentionDays('edit_retention_days', 3)">3 days</button>
                        <button type="button" class="btn btn-sm btn-secondary" onclick="setRetentionDays('edit_retention_days', 7)">1 week</button>
                        <button type="button" class="btn btn-sm btn-secondary" onclick="setRetentionDays('edit_retention_days', 30)">1 month</button>
                        <button type="button" class="btn btn-sm btn-secondary" onclick="setRetentionDays('edit_retention_days', 0)">Keep all</button>
                    </div>
                </div>
                <small style="color: var(--text-secondary); display: block; margin-top: 0.35rem;">
                    Expired snapshots are deleted automatically once a day. Favourites are never auto-deleted.
                </small>
                <div id="edit-retention-status" style="margin-top: 0.5rem;"></div>
            </div>
            <div class="form-group" style="margin-bottom:0;">
                <label style="display:flex; align-items:baseline; gap:0.5rem;">
                    Storage Quota
                    <small style="color:var(--text-secondary);font-weight:normal;font-size:0.75rem;">(MB; 0 = unlimited)</small>
                </label>
                <input type="number" id="edit_storage_quota_mb" class="form-control" min="0" max="10000000" value="${job.storage_quota_mb || 0}" style="width: 120px;">
                <small style="color: var(--text-secondary); display: block; margin-top: 0.35rem;">
                    When the job exceeds this size, the oldest snapshots are trimmed automatically. Favourites are never deleted.
                </small>
            </div>
        </div>
    `;
}

function renderJobDashboardSection(job) {
    return `
        <div class="form-section">
            <div class="form-section-title">Dashboard &amp; Sharing</div>
            <div class="form-group" style="margin-bottom: 1rem;">
                <label style="display: flex; align-items: flex-start; gap: 0.5rem; cursor: pointer;">
                    <input type="checkbox" id="edit_dashboard_enabled" data-job-id="${job.id}" ${job.dashboard_enabled ? 'checked' : ''} style="cursor: pointer; margin-top: 0.15rem;" onchange="updateDashboardFieldHints()">
                    <span>
                        <strong>Show on Dashboard</strong>
                        <small style="display: block; color: var(--text-secondary); font-weight: normal; font-size: 0.75rem;">
                            Pin this camera's latest snapshot to the homepage. Up to 3 jobs can be pinned at once.
                        </small>
                    </span>
                </label>
                <div id="edit-dashboard-hint" style="margin-top: 0.4rem; margin-left: 1.5rem;"></div>
            </div>

            <div class="form-group" style="margin-bottom: 1rem;">
                <label style="display: flex; align-items: flex-start; gap: 0.5rem; cursor: pointer;">
                    <input type="checkbox" id="edit_snapshot_public" ${job.snapshot_public ? 'checked' : ''} style="cursor: pointer; margin-top: 0.15rem;" onchange="updateDashboardFieldHints()">
                    <span>
                        <strong>Public Snapshot URL</strong>
                        <small style="display: block; color: var(--text-secondary); font-weight: normal; font-size: 0.75rem;">
                            Let anyone who can reach this Meteocam server load this snapshot without an API key.
                        </small>
                    </span>
                </label>
            </div>

            <div class="form-group" style="margin-bottom: 0;">
                <label style="display: flex; align-items: baseline; gap: 0.5rem;">
                    Snapshot URL
                    <small style="color: var(--text-secondary); font-weight: normal; font-size: 0.75rem;">(this camera's live image)</small>
                </label>
                <div style="display: flex; align-items: center; gap: 0.5rem; flex-wrap: wrap;">
                    <code id="edit-snapshot-url" style="flex: 1; min-width: 220px; word-break: break-all; padding: 0.4rem 0.5rem; background: var(--input-bg); border: 1px solid var(--border-color); border-radius: 6px; font-size: 0.8rem;">/${escapeHtml(job.slug || '—')}</code>
                    <button type="button" class="btn btn-sm btn-secondary" onclick="copySnapshotUrl()">Copy</button>
                    <a id="edit-snapshot-url-link" class="btn btn-sm btn-secondary" href="/${escapeAttr(job.slug || '')}" target="_blank" rel="noopener" title="Open the snapshot URL in a new tab">Open</a>
                </div>
                <small style="color: var(--text-secondary); display: block; margin-top: 0.35rem;">
                    Always shows the most recent snapshot. The URL doesn't change, so it keeps working after
                    a capture or a restart. It is assigned once and does not change if you rename the job.
                </small>
            </div>
        </div>
    `;
}

/** Explain the two sharing toggles' consequences inline (no server round-trip). */
function updateDashboardFieldHints() {
    const hint = document.getElementById('edit-dashboard-hint');
    if (!hint) return;
    const dashboardBox = document.getElementById('edit_dashboard_enabled');
    const publicBox = document.getElementById('edit_snapshot_public');

    // Count the *other* pinned jobs — this one not being pinned yet is exactly
    // what the cap is being checked against.
    const otherPinned = _dashboardPinnedJobIds.filter(id => id !== Number(dashboardBox.dataset.jobId)).length;

    const notes = [];
    if (dashboardBox.checked && otherPinned >= DASHBOARD_MAX_JOBS) {
        notes.push(`The dashboard already has ${DASHBOARD_MAX_JOBS} jobs pinned — unpin one before enabling this.`);
    }
    if (publicBox.checked) {
        notes.push('This snapshot will be readable by anyone who can reach this server, with no API key.');
    }
    hint.innerHTML = notes.length
        ? notes.map(n => `<small style="display: block; color: var(--text-secondary); font-size: 0.75rem;">${escapeHtml(n)}</small>`).join('')
        : '';
}

function copySnapshotUrl() {
    const el = document.getElementById('edit-snapshot-url');
    if (!el) return;
    navigator.clipboard.writeText(window.location.origin + el.textContent.trim())
        .then(() => showNotification('Snapshot URL copied to clipboard', 'success'))
        .catch(() => showNotification('Could not copy to clipboard', 'error'));
}

function initJobDetailPostRender(job, capturesData) {
    const content = document.getElementById('job-detail-content');
    content.scrollTop = 0;
    initializeEditTimePickers(job);
    initEditJobOverlay(job);
    // Encoder options for the auto-build section (populate after loading so
    // the job's stored encoder can be selected)
    loadEncoderOptions().then(() => {
        const sel = document.getElementById('edit_auto_build_encoder');
        if (sel && job.auto_build_encoder) sel.value = job.auto_build_encoder;
    });
    updateDashboardFieldHints();
    
    // Populate capture resolution dropdown from persisted source dimensions
    if (job.source_width && job.source_height) {
        const options = _generateResolutionOptions(job.source_width, job.source_height, job.capture_resolution || 'native');
        _populateResolutionDropdown('edit_capture_resolution', options, job.capture_resolution || 'native');
        _nativeDimensions['edit_capture_resolution'] = { w: job.source_width, h: job.source_height };
        document.getElementById('edit-source-info').style.display = 'block';
        document.getElementById('edit-source-dimensions').textContent = `Source: ${job.source_width}x${job.source_height}`;
    }
    
    // Load device list for device-type jobs
    if (job.stream_type === 'device') {
        refreshDevices('edit_device_path').then(() => {
            const sel = document.getElementById('edit_device_path');
            if (sel) sel.value = job.url;
        });
    }
    
    // Render tag picker with auto-save on toggle
    renderTagPicker('edit-job-tags', (job.tags || []).map(t => t.id), (tagIds) => {
        apiRequest(`/jobs/${job.id}`, { method: 'PATCH', body: { tag_ids: tagIds } })
            .then(() => loadJobs())
            .catch(err => showNotification(err.message || 'Failed to update tags', 'error'));
    });
    
    setupJobEditChangeTracking(job);
    
    loadRetentionStatus(job);
}

// Render the current snapshot retention state (expired count + manual sweep)
// below the retention input in the job detail view.
async function loadRetentionStatus(job) {
    const container = document.getElementById('edit-retention-status');
    if (!container) return;
    
    if (!job.retention_days) {
        container.innerHTML = '';
        return;
    }
    
    try {
        const status = await apiRequest(`/jobs/${job.id}/retention`);
        const parts = [];
        if (status.expired_count > 0) {
            parts.push(`<strong style="color: var(--warning-color, var(--primary-color));">${status.expired_count} expired snapshot(s)</strong> ready to delete`);
        } else {
            parts.push('No expired snapshots');
        }
        if (status.favorites_protected > 0) {
            parts.push(`${status.favorites_protected} favourite(s) protected`);
        }
        if (status.next_cleanup_at) {
            parts.push(`next automatic cleanup: ${formatDateTime(status.next_cleanup_at)}`);
        }
        container.innerHTML = `
            <small style="color: var(--text-secondary);">${parts.join(' · ')}</small>
            <div style="margin-top: 0.4rem;">
                <button type="button" class="btn btn-sm btn-secondary" onclick="purgeExpiredCaptures(${job.id})">
                    Run Cleanup Now
                </button>
            </div>
        `;
    } catch (err) {
        container.innerHTML = '';
    }
}

async function purgeExpiredCaptures(jobId) {
    try {
        const result = await apiRequest(`/jobs/${jobId}/retention/purge`, { method: 'POST' });
        if (result.deleted > 0) {
            showNotification(`Deleted ${result.deleted} expired snapshot(s) (${formatBytes(result.bytes_freed)})`);
            await loadJobs();
            await loadJobDetail(jobId);
        } else {
            showNotification('No expired snapshots to delete');
        }
        refreshEventsSoon();
    } catch (err) {
        showNotification(err.message || 'Failed to run retention cleanup', 'error');
    }
}

// Compatibility wrapper for internal calls that need to navigate to job detail
function showJobDetails(jobId) {
    navigateTo(`/jobs/${jobId}`);
}

async function createJob(event) {
    event.preventDefault();
    
    // Get all form values using universal utility
    const values = getValues({
        job_name: {},
        job_url: {},
        source_mode: {},
        start_datetime: {},
        end_datetime: {},
        interval_seconds: { parse: 'float' },
        framerate: { parse: 'int' },
        warning_threshold: { parse: 'int' },
        naming_pattern: {},
        time_window_enabled: { parse: 'bool' },
        time_window_start: {},
        time_window_end: {},
        capture_quality: {},
        capture_resolution: {},
        auto_build_enabled: { parse: 'bool' },
        auto_build_interval_hours: { parse: 'int' },
        auto_build_time: {},
        auto_build_fps: { parse: 'int' },
        auto_build_quality: {},
        auto_build_encoder: {},
        auto_build_target_seconds: { parse: 'int' },
        daylight_only: { parse: 'bool' },
        stale_alert_minutes: { parse: 'int' },
        retention_days: { parse: 'int' },
        storage_quota_mb: { parse: 'int' }
    });
    
    // Validate framerate
    if (!values.framerate || values.framerate < 1 || values.framerate > 120) {
        showNotification('Framerate must be between 1 and 120 FPS', 'error');
        return;
    }
    
    // Determine source URL and stream type based on source type toggle
    let jobUrl;
    const warningThresholdVal = values.warning_threshold || 3;
    if (_createSourceType === 'device') {
        jobUrl = document.getElementById('device_path').value;
        if (!jobUrl) {
            showNotification('Please select a camera device', 'error');
            return;
        }
    } else {
        jobUrl = values.job_url;
        if (!jobUrl) {
            showNotification('Please enter a stream URL', 'error');
            return;
        }
    }
    const stream_type = detectStreamType(jobUrl);
    
    // Validate dates
    const startDate = new Date(values.start_datetime);
    
    if (values.end_datetime) {
        const endDate = new Date(values.end_datetime);
        const now = new Date();
        
        if (endDate <= startDate) {
            showNotification('End date must be after start date', 'error');
            return;
        }
        
        if (endDate < now) {
            showNotification('End date cannot be in the past', 'error');
            return;
        }
        
        const minEnd = new Date(startDate.getTime() + values.interval_seconds * 1000);
        if (endDate < minEnd) {
            showNotification(`End date must be at least ${values.interval_seconds} seconds after start date`, 'error');
            return;
        }
    }
    
    // Location (optional pair) — empty means "no weather/daylight features".
    // getValues() can't be used here: it maps an empty float input to 0,
    // which would silently mean "equator/Greenwich".
    const latRaw = document.getElementById('job_latitude').value.trim();
    const lonRaw = document.getElementById('job_longitude').value.trim();
    const latitude = latRaw === '' ? null : parseFloat(latRaw);
    const longitude = lonRaw === '' ? null : parseFloat(lonRaw);
    if ((latitude === null) !== (longitude === null)) {
        showNotification('Set both latitude and longitude, or neither', 'error');
        return;
    }
    if (latitude !== null && (latitude < -90 || latitude > 90 || longitude < -180 || longitude > 180)) {
        showNotification('Latitude must be -90…90 and longitude -180…180', 'error');
        return;
    }
    if (values.daylight_only && latitude === null) {
        showNotification('Daylight-only capture needs a location (latitude & longitude)', 'error');
        return;
    }

    const formData = {
        name: values.job_name,
        url: jobUrl,
        stream_type: stream_type,
        source_mode: _createSourceType === 'device' ? 'auto' : (values.source_mode || 'auto'),
        start_datetime: datetimeLocalToISO(values.start_datetime),
        end_datetime: values.end_datetime ? datetimeLocalToISO(values.end_datetime) : null,
        interval_seconds: values.interval_seconds,
        framerate: values.framerate,
        naming_pattern: values.naming_pattern,
        warning_threshold: warningThresholdVal,
        time_window_enabled: values.time_window_enabled,
        time_window_start: values.time_window_enabled ? values.time_window_start : null,
        time_window_end: values.time_window_enabled ? values.time_window_end : null,
        auto_build_enabled: values.auto_build_enabled,
        auto_build_interval_hours: values.auto_build_interval_hours || 168,
        auto_build_time: values.auto_build_enabled ? (values.auto_build_time || null) : null,
        auto_build_fps: values.auto_build_fps || 30,
        auto_build_quality: values.auto_build_quality || 'medium',
        // Keep the overlay config even without auto-build: 'snapshots'/'both'
        // targets bake into captures at capture time, independent of builds.
        auto_build_text_overlay: (() => {
            const cfg = readOverlayConfig('create-ab');
            return cfg ? JSON.stringify(cfg) : null;
        })(),
        auto_build_encoder: values.auto_build_encoder || 'auto',
        auto_build_target_seconds: values.auto_build_target_seconds || 0,
        latitude,
        longitude,
        daylight_only: values.daylight_only,
        stale_alert_minutes: values.stale_alert_minutes || 0,
        capture_quality: values.capture_quality || 'maximum',
        capture_resolution: values.capture_resolution || 'native',
        retention_days: values.retention_days || 0,
        storage_quota_mb: values.storage_quota_mb || 0,
        source_width: _nativeDimensions['capture_resolution']?.w || null,
        source_height: _nativeDimensions['capture_resolution']?.h || null,
        ...readYoutubeFields(''),
        tag_ids: getSelectedTagIds('create-job-tags')
    };
    
    try {
        await apiRequest('/jobs/', { method: 'POST', body: formData });
        
        closeModal('create-job-modal');
        document.getElementById('create-job-form').reset();
        loadJobs();
        showNotification(`Job "${formData.name}" created successfully!`);
        refreshEventsSoon();
    } catch (error) {
        console.error('Failed to create job:', error);
        showNotification(`Failed to create job: ${error.message}`, 'error');
    }
}

function setupJobEditChangeTracking(originalJob) {
    const saveBtn = document.getElementById('save-job-btn');
    if (!saveBtn) return;

    // Initially disabled
    setButtonState(saveBtn, true);

    // Snapshot initial form values to compare against
    const getFormSnapshot = () => {
        const vals = {};
        trackedFields.forEach(id => {
            const el = document.getElementById(id);
            if (!el) return;
            vals[id] = el.type === 'checkbox' ? el.checked : el.value;
        });
        // Include the full overlay config: any text/watermark/position edit
        // counts as a change
        vals['_overlay_config'] = JSON.stringify(readOverlayConfig('edit-ab') || null);
        return vals;
    };

    const trackedFields = [
        'edit_interval_seconds',
        'edit_end_datetime',
        'edit_time_window_enabled',
        'edit_time_window_start_time',
        'edit_time_window_end_time',
        'edit_url',
        'edit_device_path',
        'edit_stream_type',
        'edit_source_mode',
        'edit_warning_threshold',
        'edit_capture_quality',
        'edit_capture_resolution',
        'edit_auto_build_enabled',
        'edit_auto_build_interval_hours',
        'edit_auto_build_time_time',
        'edit_auto_build_fps',
        'edit_auto_build_quality',
        'edit_auto_build_encoder',
        'edit_auto_build_target_seconds',
        'edit_daylight_only',
        'edit_stale_alert_minutes',
        'edit_latitude',
        'edit_longitude',
        'edit_retention_days',
        'edit_storage_quota_mb',
        'edit_dashboard_enabled',
        'edit_snapshot_public',
        'edit_youtube_upload_enabled',
        'edit_youtube_title_template',
        'edit_youtube_description_template',
        'edit_youtube_tags',
        'edit_youtube_category_id',
        'edit_youtube_privacy_status',
        'edit_youtube_playlist_id',
        'edit_youtube_upload_thumbnail',
        'edit_youtube_made_for_kids',
        'edit-ab-overlay-enabled',
        'edit-ab-overlay-target'
    ];

    // Take snapshot after a tick so DOM values are fully populated
    let initialSnapshot = null;
    setTimeout(() => { initialSnapshot = getFormSnapshot(); }, 50);

    const checkForChanges = () => {
        if (!initialSnapshot) { setButtonState(saveBtn, true); return; }
        const current = getFormSnapshot();
        const hasChanges = Object.keys(initialSnapshot).some(k =>
            String(initialSnapshot[k]) !== String(current[k])
        );
        setButtonState(saveBtn, !hasChanges);
    };

    trackedFields.forEach(fieldId => {
        const field = document.getElementById(fieldId);
        if (field) {
            field.addEventListener('change', checkForChanges);
            field.addEventListener('input', checkForChanges);
        }
    });

    // Duration estimate watchers
    const estimateFields = ['edit_interval_seconds', 'edit_framerate', 'edit_end_datetime', 
                            'edit_time_window_enabled', 'edit_time_window_start_time', 'edit_time_window_end_time'];
    estimateFields.forEach(fieldId => {
        const field = document.getElementById(fieldId);
        if (field) {
            field.addEventListener('change', updateEditDurationEstimate);
            field.addEventListener('input', updateEditDurationEstimate);
        }
    });

    // Trigger initial estimate
    setTimeout(updateEditDurationEstimate, 100);
}

function confirmDisableJob(jobId, jobName) {
    confirmAction(
        `Are you sure you want to disable the job "${jobName}"? The job will stop capturing images until re-enabled.`,
        () => updateJobStatus(jobId, 'disabled', jobName)
    );
}

function confirmEnableJob(jobId, jobName) {
    confirmAction(
        `Are you sure you want to enable the job "${jobName}"? The job will start capturing images according to its schedule.`,
        () => updateJobStatus(jobId, 'active', jobName)
    );
}

function confirmCompleteJob(jobId, jobName) {
    confirmAction(
        `Are you sure you want to complete the job "${jobName}"? This will set the job's end time to now and mark it as completed.`,
        () => completeJob(jobId, jobName)
    );
}

async function completeJob(jobId, jobName) {
    try {
        await apiRequest(`/jobs/${jobId}`, {
            method: 'PATCH',
            body: { status: 'completed', end_datetime: new Date().toISOString() }
        });
        loadJobs();
        loadJobDetail(jobId);
        showNotification(`Job "${jobName}" completed successfully`);
        refreshEventsSoon();
    } catch (error) {
        console.error('Failed to complete job:', error);
        showNotification('Failed to complete job', 'error');
    }
}

async function updateJobStatus(jobId, status, jobName) {
    try {
        await apiRequest(`/jobs/${jobId}`, { method: 'PATCH', body: { status } });
        loadJobs();
        loadJobDetail(jobId);
        const action = status === 'active' ? 'enabled' : 'disabled';
        showNotification(`Job "${jobName}" ${action} successfully`);
    } catch (error) {
        console.error('Failed to update job:', error);
        showNotification('Failed to update job', 'error');
    }
}

async function updateJobEndTime(jobId) {
    const endDatetimeInput = document.getElementById('edit_end_datetime');
    const rawValue = endDatetimeInput.value || null;
    const endDatetime = rawValue ? datetimeLocalToISO(rawValue) : null;
    
    if (endDatetime) {
        const endTime = new Date(endDatetime);
        if (endTime <= new Date()) {
            showNotification('End time must be in the future', 'error');
            return;
        }
    }
    
    try {
        await apiRequest(`/jobs/${jobId}`, { method: 'PATCH', body: { end_datetime: endDatetime } });
        loadJobDetail(jobId);
        loadJobs();
        showNotification('End time updated successfully');
    } catch (error) {
        console.error('Failed to update end time:', error);
        showNotification(error.message || 'Failed to update end time', 'error');
    }
}

async function updateJobUrl(jobId) {
    const editDeviceEl = document.getElementById('edit_device_path');
    const url = editDeviceEl ? editDeviceEl.value : document.getElementById('edit_url').value.trim();
    
    if (!url) {
        showNotification('URL cannot be empty', 'error');
        return;
    }
    
    let stream_type = detectStreamType(url);
    
    try {
        await apiRequest(`/jobs/${jobId}`, { method: 'PATCH', body: { url, stream_type } });
        showNotification('Stream URL updated successfully');
        loadJobDetail(jobId);
    } catch (error) {
        console.error('Failed to update URL:', error);
        showNotification(error.message || 'Failed to update URL', 'error');
    }
}

async function updateJobInterval(jobId) {
    const interval = parseFloat(document.getElementById('edit_interval_seconds').value);
    
    if (!interval || interval < 0.1) {
        showNotification('Interval must be at least 0.1 seconds', 'error');
        return;
    }
    
    try {
        await apiRequest(`/jobs/${jobId}`, { method: 'PATCH', body: { interval_seconds: interval } });
        showNotification('Capture interval updated successfully');
        loadJobDetail(jobId);
    } catch (error) {
        console.error('Failed to update interval:', error);
        showNotification(error.message || 'Failed to update interval', 'error');
    }
}

function toggleEditTimeWindow() {
    toggleFieldGroup('edit_time_window_enabled', 'edit-time-window-fields', {
        requiredIds: ['edit_time_window_start', 'edit_time_window_end']
    });
}

function toggleAutoBuildFields() {
    toggleFieldGroup('auto_build_enabled', 'auto-build-fields');
    _overlayReflowAll();
}

function toggleEditAutoBuildFields() {
    toggleFieldGroup('edit_auto_build_enabled', 'edit-auto-build-fields');
    _overlayReflowAll();
}

// YouTube upload fields are gated by the job's upload toggle. context is
// 'create' or 'edit' to pick the right field-group id.
function toggleYoutubeFields(context) {
    const checkboxId = context === 'edit' ? 'edit_youtube_upload_enabled' : 'youtube_upload_enabled';
    const groupId = context === 'edit' ? 'edit-youtube-fields' : 'youtube-fields';
    toggleFieldGroup(checkboxId, groupId);
}

// Read the YouTube upload fields for a job form. `prefix` is '' for the create
// modal and 'edit' for the job-detail form.
function readYoutubeFields(prefix) {
    const p = prefix ? `${prefix}_` : '';
    const val = id => (document.getElementById(id)?.value || '').trim();
    const checked = id => !!document.getElementById(id)?.checked;
    return {
        youtube_upload_enabled: checked(`${p}youtube_upload_enabled`),
        youtube_title_template: val(`${p}youtube_title_template`) || null,
        youtube_description_template: val(`${p}youtube_description_template`) || null,
        youtube_tags: val(`${p}youtube_tags`),
        youtube_category_id: val(`${p}youtube_category_id`) || '22',
        youtube_privacy_status: val(`${p}youtube_privacy_status`) || 'unlisted',
        youtube_playlist_id: val(`${p}youtube_playlist_id`) || null,
        youtube_upload_thumbnail: checked(`${p}youtube_upload_thumbnail`),
        youtube_made_for_kids: checked(`${p}youtube_made_for_kids`)
    };
}

/** Re-measure overlay WYSIWYG stages after their container becomes visible. */
function _overlayReflowAll() {
    setTimeout(() => Object.keys(_overlayStates).forEach(p => _overlayPositionStage(p)), 80);
}

function setAutoBuildInterval(inputId, hours) {
    const input = document.getElementById(inputId);
    input.value = hours;
    input.dispatchEvent(new Event('input', { bubbles: true }));
}

// Clear the "build at a specific time" override so the build falls back to the
// interval-based schedule. context is 'create' or 'edit'.
function clearAutoBuildTime(context) {
    const baseId = context === 'edit' ? 'edit_auto_build_time' : 'auto_build_time';
    const timeInput = document.getElementById(`${baseId}_time`);
    const hiddenInput = document.getElementById(baseId);
    if (timeInput) timeInput.value = '';
    if (hiddenInput) {
        hiddenInput.value = '';
        hiddenInput.dispatchEvent(new Event('change'));
    }
    if (timeInput) timeInput.dispatchEvent(new Event('change', { bubbles: true }));
}

function setRetentionDays(inputId, days) {
    const input = document.getElementById(inputId);
    if (!input) return;
    input.value = days;
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.dispatchEvent(new Event('change', { bubbles: true }));
}

async function saveJobChanges(jobId) {
    // Collect all form values
    const interval = parseFloat(document.getElementById('edit_interval_seconds').value);
    // URL may come from device picker or text input
    const editDeviceEl = document.getElementById('edit_device_path');
    const url = editDeviceEl ? editDeviceEl.value : document.getElementById('edit_url').value.trim();
    const endDatetimeRaw = document.getElementById('edit_end_datetime').value || null;
    const endDatetime = endDatetimeRaw ? datetimeLocalToISO(endDatetimeRaw) : null;
    const timeWindowEnabled = document.getElementById('edit_time_window_enabled').checked;
    const timeWindowStart = document.getElementById('edit_time_window_start').value;
    const timeWindowEnd = document.getElementById('edit_time_window_end').value;
    const warningThreshold = parseInt(document.getElementById('edit_warning_threshold').value) || 3;
    const autoBuildEnabled = document.getElementById('edit_auto_build_enabled').checked;
    const autoBuildIntervalHours = parseInt(document.getElementById('edit_auto_build_interval_hours').value) || 168;
    const autoBuildTime = (document.getElementById('edit_auto_build_time')?.value || '').trim();
    const autoBuildFps = parseInt(document.getElementById('edit_auto_build_fps').value) || 30;
    const autoBuildQuality = document.getElementById('edit_auto_build_quality').value;
    const autoBuildEncoder = document.getElementById('edit_auto_build_encoder')?.value || 'auto';
    const autoBuildTargetSeconds = Math.max(0, parseInt(document.getElementById('edit_auto_build_target_seconds')?.value) || 0);
    const staleAlertMinutes = Math.max(0, parseInt(document.getElementById('edit_stale_alert_minutes')?.value) || 0);
    const daylightOnly = document.getElementById('edit_daylight_only')?.checked || false;
    const latRaw = document.getElementById('edit_latitude')?.value.trim() ?? '';
    const lonRaw = document.getElementById('edit_longitude')?.value.trim() ?? '';
    const latitude = latRaw === '' ? null : parseFloat(latRaw);
    const longitude = lonRaw === '' ? null : parseFloat(lonRaw);
    const captureQuality = document.getElementById('edit_capture_quality').value;
    const captureResolution = document.getElementById('edit_capture_resolution').value;
    const retentionDays = Math.max(0, parseInt(document.getElementById('edit_retention_days').value) || 0);
    const storageQuotaMb = Math.max(0, parseInt(document.getElementById('edit_storage_quota_mb')?.value) || 0);
    const editSourceModeEl = document.getElementById('edit_source_mode');
    const sourceMode = editSourceModeEl ? editSourceModeEl.value : 'auto';
    
    // Validate required fields
    if (!url) {
        showNotification('URL cannot be empty', 'error');
        return;
    }
    
    if (!interval || interval < 0.1) {
        showNotification('Interval must be at least 0.1 seconds', 'error');
        return;
    }

    // Location pair validation (weather/daylight features)
    if ((latitude === null) !== (longitude === null)) {
        showNotification('Set both latitude and longitude, or neither', 'error');
        return;
    }
    if (latitude !== null && (latitude < -90 || latitude > 90 || longitude < -180 || longitude > 180)) {
        showNotification('Latitude must be -90…90 and longitude -180…180', 'error');
        return;
    }
    if (daylightOnly && latitude === null) {
        showNotification('Daylight-only capture needs a location (latitude & longitude)', 'error');
        return;
    }
    
    // Validate time window if enabled
    if (timeWindowEnabled && (!timeWindowStart || !timeWindowEnd)) {
        showNotification('Both start and end times are required when time window is enabled', 'error');
        return;
    }
    
    // Validate end time if provided
    if (endDatetime) {
        const endTime = new Date(endDatetime);
        const now = new Date();
        
        if (endTime <= now) {
            showNotification('End time must be in the future', 'error');
            return;
        }
        
        // Check if end time is at least one interval in the future
        const minEndTime = new Date(now.getTime() + interval * 1000);
        if (endTime < minEndTime) {
            showNotification(`End time must be at least ${interval} seconds in the future`, 'error');
            return;
        }
    }
    
    // Detect stream type from URL
    let stream_type = detectStreamType(url);
    
    // Build update payload
    const updateData = {
        interval_seconds: interval,
        url: url,
        stream_type: stream_type,
        source_mode: stream_type === 'device' ? 'auto' : sourceMode,
        end_datetime: endDatetime,
        time_window_enabled: timeWindowEnabled,
        time_window_start: timeWindowEnabled ? timeWindowStart : null,
        time_window_end: timeWindowEnabled ? timeWindowEnd : null,
        warning_threshold: warningThreshold,
        auto_build_enabled: autoBuildEnabled,
        auto_build_interval_hours: autoBuildIntervalHours,
        auto_build_time: autoBuildEnabled ? (autoBuildTime || null) : null,
        auto_build_fps: autoBuildFps,
        auto_build_quality: autoBuildQuality,
        auto_build_encoder: autoBuildEncoder,
        auto_build_target_seconds: autoBuildTargetSeconds,
        auto_build_text_overlay: JSON.stringify(readOverlayConfig('edit-ab')),
        latitude,
        longitude,
        daylight_only: daylightOnly,
        stale_alert_minutes: staleAlertMinutes,
        capture_quality: captureQuality,
        capture_resolution: captureResolution,
        retention_days: retentionDays,
        storage_quota_mb: storageQuotaMb,
        dashboard_enabled: document.getElementById('edit_dashboard_enabled')?.checked || false,
        snapshot_public: document.getElementById('edit_snapshot_public')?.checked || false,
        ...readYoutubeFields('edit')
    };
    
    try {
        await apiRequest(`/jobs/${jobId}`, { method: 'PATCH', body: updateData });
        await loadJobs();
        loadJobDetail(jobId);
        showNotification('Job settings updated successfully');
    } catch (error) {
        console.error('Failed to update job:', error);
        showNotification(error.message || 'Failed to update job', 'error');
    }
}

async function deleteJob(jobId, jobName) {
    confirmAction(
        `Are you sure you want to delete the job "${jobName}"? This will permanently remove the job and all its captures. Timelapse videos will be preserved.`,
        async () => {
            try {
                await apiRequest(`/jobs/${jobId}`, { method: 'DELETE' });
                navigateTo('/jobs');
                loadJobs();
                showNotification(`Job "${jobName}" and all captures deleted successfully`);
                refreshEventsSoon();
            } catch (error) {
                console.error('Failed to delete job:', error);
                showNotification(`Failed to delete job "${jobName}"`, 'error');
            }
        }
    );
}

async function testUrl() {
    previewStream('job_url', 'test-result', 'capture_quality', 'capture_resolution', 'source-info', 'source-dimensions');
}

async function testDevice() {
    const devicePath = document.getElementById('device_path').value;
    if (!devicePath) {
        showNotification('Please select a camera device first', 'warning');
        return;
    }
    previewStream('device_path', 'device-test-result', 'capture_quality', 'capture_resolution', 'source-info', 'source-dimensions');
}

// Current source type state for create modal
let _createSourceType = 'network';

function setSourceType(type) {
    _createSourceType = type;
    const networkBtn = document.getElementById('source-type-network');
    const deviceBtn = document.getElementById('source-type-device');
    const urlInput = document.getElementById('job_url');
    const deviceSelect = document.getElementById('device_path');
    const refreshBtn = document.getElementById('device-refresh-btn');
    
    if (type === 'device') {
        networkBtn.classList.remove('active');
        deviceBtn.classList.add('active');
        urlInput.style.display = 'none';
        urlInput.removeAttribute('required');
        deviceSelect.style.display = '';
        refreshBtn.style.display = '';
        refreshDevices('device_path');
    } else {
        deviceBtn.classList.remove('active');
        networkBtn.classList.add('active');
        deviceSelect.style.display = 'none';
        refreshBtn.style.display = 'none';
        urlInput.style.display = '';
        urlInput.setAttribute('required', '');
    }
    updateCreateSourceHints();
    // Clear preview results
    document.getElementById('test-result').innerHTML = '';
    document.getElementById('device-test-result').innerHTML = '';
}

/**
 * Hide the HTTP source-kind selector for sources where it does not apply
 * (local cameras and YouTube live streams) and explain what YouTube expects.
 */
function updateCreateSourceHints() {
    const urlInput = document.getElementById('job_url');
    const sourceModeGroup = document.getElementById('source-mode-group');
    if (!urlInput) return;

    const youtube = _createSourceType !== 'device' && isYouTubeUrl(urlInput.value);
    if (sourceModeGroup) {
        sourceModeGroup.style.display = (_createSourceType === 'device' || youtube) ? 'none' : '';
    }
    urlInput.placeholder = youtube
        ? 'https://www.youtube.com/watch?v=…'
        : (_createSourceType === 'device' ? '' : 'http://, rtsp:// or a YouTube live URL');
}

async function refreshDevices(selectId) {
    const select = document.getElementById(selectId);
    if (!select) return;
    select.innerHTML = '<option value="">Scanning...</option>';
    try {
        const devices = await apiRequest('/devices/');
        select.innerHTML = '';
        if (devices.length === 0) {
            select.innerHTML = '<option value="">No cameras detected</option>';
            return;
        }
        for (const d of devices) {
            const opt = document.createElement('option');
            opt.value = d.path;
            opt.textContent = `${d.name} (${d.path})`;
            select.appendChild(opt);
        }
    } catch (err) {
        select.innerHTML = '<option value="">Error loading devices</option>';
    }
}

function _generateResolutionOptions(width, height, currentValue) {
    const options = [{ value: 'native', label: `Native (${width}x${height})` }];
    const aspect = width / height;
    // Common downscale widths
    const widths = [3840, 2560, 1920, 1280, 960, 640];
    for (const w of widths) {
        if (w >= width) continue;
        const h = Math.round(w / aspect);
        // Ensure even dimensions for ffmpeg
        const hEven = h % 2 === 0 ? h : h + 1;
        options.push({ value: `${w}x${hEven}`, label: `${w}x${hEven}` });
    }
    return options;
}

function _populateResolutionDropdown(selectId, options, currentValue) {
    const select = document.getElementById(selectId);
    if (!select) return;
    select.innerHTML = '';
    for (const opt of options) {
        const el = document.createElement('option');
        el.value = opt.value;
        el.textContent = opt.label;
        if (opt.value === currentValue) el.selected = true;
        select.appendChild(el);
    }
}

// Track native source dimensions per resolution dropdown
const _nativeDimensions = {};

async function previewStream(urlInputId, resultDivId, qualityId, resolutionId, infoId, dimsId) {
    const url = document.getElementById(urlInputId).value;
    const resultDiv = document.getElementById(resultDivId);
    
    if (!url) {
        showNotification('Please enter a URL or select a device first', 'warning');
        return;
    }
    
    // Determine stream type for the query
    const streamType = detectStreamType(url);
    
    resultDiv.innerHTML = '<div style="display:flex;justify-content:center;padding:2rem 0;"><div style="background:var(--card-bg);border:1px solid var(--border-color);border-radius:8px;padding:0.75rem 1.5rem;display:flex;align-items:center;gap:0.5rem;"><span class="spinner" style="width:14px;height:14px;border-width:2px;"></span><span style="color:var(--text-secondary);font-size:0.85rem;">Loading preview</span></div></div>';
    resultDiv.className = 'test-result';
    
    try {
        // Sent as a JSON body (not query params) so the stream URL --
        // which may embed credentials -- never lands in the request
        // URL/query string (and therefore never in access logs).
        const body = { url, stream_type: streamType };
        if (qualityId) {
            const qEl = document.getElementById(qualityId);
            if (qEl) body.quality = qEl.value;
        }
        if (resolutionId) {
            const rEl = document.getElementById(resolutionId);
            if (rEl) body.resolution = rEl.value;
        }
        
        const result = await apiRequest('/jobs/test-url', { method: 'POST', body });
        
        if (result.success) {
            const sizeStr = result.image_size ? ` (${formatBytes(result.image_size)})` : '';
            const modeNote = result.source_mode
                ? `<small style="color: var(--text-secondary); display: block; margin-top: 4px;">Detected source: <strong>${result.source_mode === 'image' ? 'static image — snapshots stored only on change' : 'live stream'}</strong></small>`
                : '';
            resultDiv.className = 'test-result';
            resultDiv.innerHTML = `
                <img src="${result.image_data}" alt="Preview capture" style="max-width: 100%; margin-top: 10px; border: 1px solid var(--border-color); border-radius: 4px;">
                <small style="color: var(--text-secondary); display: block; margin-top: 4px;">Capture size: ${sizeStr}</small>
                ${modeNote}
            `;
            
            // Use native dimensions from backend, or fall back to previously cached
            if (result.source_width && result.source_height && resolutionId) {
                _nativeDimensions[resolutionId] = { w: result.source_width, h: result.source_height };
            }
            
            const cached = _nativeDimensions[resolutionId];
            if (cached && resolutionId) {
                const currentRes = document.getElementById(resolutionId)?.value || 'native';
                const options = _generateResolutionOptions(cached.w, cached.h, currentRes);
                _populateResolutionDropdown(resolutionId, options, currentRes);
                
                if (infoId && dimsId) {
                    document.getElementById(infoId).style.display = 'block';
                    document.getElementById(dimsId).textContent = `Source: ${cached.w}x${cached.h}`;
                }
            }
        } else {
            resultDiv.className = 'test-result error';
            resultDiv.innerHTML = `<p style="color: var(--danger-color); margin-top: 10px;">${result.message}</p>`;
        }
    } catch (error) {
        resultDiv.className = 'test-result error';
        resultDiv.innerHTML = `<p style="color: var(--danger-color); margin-top: 10px;">Error: Please check the URL.</p>`;
    }
}

// Videos
// Cached video list for client-side filtering
let allVideos = [];
let currentFilteredVideos = [];
const VIDEO_PAGE_SIZE = 24;
let videosDisplayed = 0;
// Remembered scroll position of the Timelapses list so returning from a video
// detail page lands where the user left off instead of at the top.
let _videosScrollState = { scrollY: 0, displayed: 0, pending: false };
const videoSelection = new SelectionManager({
    name: 'videos',
    cardSelector: '.video-gallery-card',
    dataAttr: 'data-video-id',
    controlsId: 'video-selection-controls',
    countId: 'video-selected-count',
    toggleBtnId: 'video-toggle-selection-btn',
    deleteEndpoint: '/videos/delete-multiple',
    deleteBodyKey: 'video_ids',
    favoriteEndpoint: '/videos/favorite',
    itemLabel: 'timelapse',
    onReload: () => loadVideos()
});

function downloadSelectedVideos() {
    const ids = [...videoSelection.selected];
    if (ids.length === 0) return;
    window.location.href = `${API_BASE}/videos/download-multiple?ids=${ids.join(',')}`;
}

async function loadVideos(opts = {}) {
    try {
        const videos = await apiRequest('/videos/');
        allVideos = videos;
        
        // Check if any videos are processing
        const hasProcessing = videos.some(v => v.status === 'processing');
        
        // Start refresh interval if there are processing videos
        if (hasProcessing && !videoRefreshInterval) {
            videoRefreshInterval = setInterval(loadVideos, 5000);
        }
        // Stop refresh interval if no processing videos
        else if (!hasProcessing && videoRefreshInterval) {
            clearInterval(videoRefreshInterval);
            videoRefreshInterval = null;
        }
        
        populateVideoFilters(videos);
        filterVideos({ preserveSelection: true, restoreScroll: opts.restoreScroll });
        if (opts.restoreScroll) applyVideosScrollRestore();
    } catch (error) {
        console.error('Failed to load videos:', error);
    }
}

function populateVideoFilters(videos) {
    const yearSelect = document.getElementById('video-year-filter');
    const currentYear = yearSelect.value;
    const years = [...new Set(videos.map(v => new Date(v.created_at).getFullYear()))].sort((a, b) => b - a);
    yearSelect.innerHTML = '<option value="">Year</option>' +
        years.map(y => `<option value="${y}">${y}</option>`).join('');
    yearSelect.value = currentYear;
    
    // Populate job filter from unique jobs in videos
    const jobSelect = document.getElementById('video-job-filter');
    const currentJob = jobSelect.value;
    const jobMap = new Map();
    videos.forEach(v => { if (v.job_id && v.job_name) jobMap.set(v.job_id, v.job_name); });
    const sortedJobs = [...jobMap.entries()].sort((a, b) => a[1].localeCompare(b[1]));
    jobSelect.innerHTML = '<option value="">All Jobs</option>' +
        sortedJobs.map(([id, name]) => `<option value="${id}">${escapeHtml(name)}</option>`).join('');
    jobSelect.value = currentJob;
    
    // Initialize tag filter (once)
    const tagWrap = document.getElementById('video-tag-filter-wrap');
    if (tagWrap && !tagWrap._tagFilterSelected) {
        renderTagFilter('video-tag-filter-wrap', () => filterVideos());
    }
}

const MONTH_NAMES = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

function onYearFilterChange() {
    const yearVal = document.getElementById('video-year-filter').value;
    const monthSelect = document.getElementById('video-month-filter');
    
    if (!yearVal) {
        monthSelect.innerHTML = '<option value="">Month</option>';
        monthSelect.value = '';
        monthSelect.disabled = true;
    } else {
        // Populate months that have videos in the selected year
        const year = parseInt(yearVal);
        const months = [...new Set(
            allVideos
                .filter(v => new Date(v.created_at).getFullYear() === year)
                .map(v => new Date(v.created_at).getMonth())
        )].sort((a, b) => a - b);
        
        monthSelect.innerHTML = '<option value="">Month</option>' +
            months.map(m => `<option value="${m}">${MONTH_NAMES[m]}</option>`).join('');
        monthSelect.value = '';
        monthSelect.disabled = false;
    }
    
    filterVideos();
}

function resetVideoFilters() {
    document.getElementById('video-search').value = '';
    document.getElementById('video-year-filter').value = '';
    document.getElementById('video-month-filter').value = '';
    document.getElementById('video-month-filter').disabled = true;
    document.getElementById('video-job-filter').value = '';
    clearTagFilter('video-tag-filter-wrap');
    videoFavoritesOnly = false;
    const favBtn = document.getElementById('video-fav-filter');
    if (favBtn) favBtn.classList.remove('active');
    videoImportedOnly = false;
    const importBtn = document.getElementById('video-imported-filter');
    if (importBtn) importBtn.classList.remove('active');
    videoAutoOnly = false;
    const autoBtn = document.getElementById('video-auto-filter');
    if (autoBtn) autoBtn.classList.remove('active');
    filterVideos();
}

function filterVideos(opts = {}) {
    const search = (document.getElementById('video-search').value || '').toLowerCase();
    const yearFilter = document.getElementById('video-year-filter').value;
    const monthFilter = document.getElementById('video-month-filter').value;
    const jobFilter = document.getElementById('video-job-filter').value;
    const selectedTags = getTagFilterIds('video-tag-filter-wrap');
    
    let filtered = allVideos;
    
    if (search) {
        filtered = filtered.filter(v =>
            v.name.toLowerCase().includes(search) ||
            (v.job_name && v.job_name.toLowerCase().includes(search))
        );
    }
    
    if (yearFilter) {
        const year = parseInt(yearFilter);
        filtered = filtered.filter(v => new Date(v.created_at).getFullYear() === year);
        
        if (monthFilter !== '') {
            const month = parseInt(monthFilter);
            filtered = filtered.filter(v => new Date(v.created_at).getMonth() === month);
        }
    }
    
    if (videoImportedOnly) {
        filtered = filtered.filter(v => v.build_source === 'imported');
    }
    
    if (videoAutoOnly) {
        filtered = filtered.filter(v => v.build_source === 'auto');
    }
    
    if (jobFilter) {
        const jid = parseInt(jobFilter);
        filtered = filtered.filter(v => v.job_id === jid);
    }
    
    if (videoFavoritesOnly) {
        filtered = filtered.filter(v => v.is_favorite);
    }
    
    if (selectedTags.length > 0) {
        filtered = filtered.filter(v => v.tags && selectedTags.every(tid => v.tags.some(t => t.id === tid)));
    }
    
    // Sort
    const sort = document.getElementById('video-sort')?.value || 'created_desc';
    filtered = [...filtered];
    switch (sort) {
        case 'created_asc': filtered.sort((a, b) => a.created_at.localeCompare(b.created_at)); break;
        case 'name_asc': filtered.sort((a, b) => a.name.localeCompare(b.name)); break;
        case 'name_desc': filtered.sort((a, b) => b.name.localeCompare(a.name)); break;
        case 'duration_desc': filtered.sort((a, b) => (b.duration_seconds || 0) - (a.duration_seconds || 0)); break;
        case 'duration_asc': filtered.sort((a, b) => (a.duration_seconds || 0) - (b.duration_seconds || 0)); break;
        default: filtered.sort((a, b) => b.created_at.localeCompare(a.created_at)); break;
    }
    
    // Illuminate reset button when any filters are active
    const hasFilters = search || yearFilter || monthFilter !== '' || jobFilter || videoImportedOnly || videoAutoOnly || videoFavoritesOnly || selectedTags.length > 0;
    document.getElementById('video-filter-reset').classList.toggle('active', hasFilters);
    
    const countEl = document.getElementById('video-count');
    countEl.textContent = `${filtered.length} videos`;
    
    currentFilteredVideos = filtered;
    videosDisplayed = 0;
    if (!opts.preserveSelection) videoSelection.clear();
    document.getElementById('videos-list').innerHTML = '';

    const restore = opts.restoreScroll ? _videosScrollState : null;
    if (restore && restore.displayed > 0) {
        // Re-render up to the point the user had reached before restoring scroll.
        while (videosDisplayed < restore.displayed && videosDisplayed < currentFilteredVideos.length) {
            const batch = currentFilteredVideos.slice(videosDisplayed, videosDisplayed + VIDEO_PAGE_SIZE);
            renderVideos(batch, false);
            videosDisplayed += batch.length;
        }
        if (currentFilteredVideos.length === 0) renderVideos([], true);
        updateLoadMoreButton();
    } else {
        showMoreVideos();
    }
}

// Restore the Timelapses list scroll position after returning from a detail page.
function applyVideosScrollRestore() {
    if (!_videosScrollState.pending) return;
    const target = _videosScrollState.scrollY;
    _videosScrollState.pending = false;
    requestAnimationFrame(() => {
        window.scrollTo(0, target);
        // A second pass covers images finishing layout on slower devices.
        requestAnimationFrame(() => window.scrollTo(0, target));
    });
}

// Save the current Timelapses scroll position before navigating away.
function rememberVideosScroll() {
    _videosScrollState = {
        scrollY: window.scrollY || 0,
        displayed: videosDisplayed,
        pending: true,
    };
}

// Load the next page automatically when the user scrolls near the bottom.
let _videoScrollScheduled = false;
function handleVideosScroll() {
    if (currentView !== 'videos' || _videoScrollScheduled) return;
    _videoScrollScheduled = true;
    requestAnimationFrame(() => {
        _videoScrollScheduled = false;
        if (currentView !== 'videos') return;
        if (currentFilteredVideos.length - videosDisplayed <= 0) return;
        const btn = document.getElementById('video-load-more');
        const anchor = (btn && btn.style.display !== 'none') ? btn : document.getElementById('videos-list');
        if (!anchor) return;
        if (anchor.getBoundingClientRect().top <= window.innerHeight + 400) {
            showMoreVideos();
            // Keep filling while the trigger is still in view (short lists).
            handleVideosScroll();
        }
    });
}

function showMoreVideos() {
    const batch = currentFilteredVideos.slice(videosDisplayed, videosDisplayed + VIDEO_PAGE_SIZE);
    if (batch.length === 0 && videosDisplayed === 0) {
        renderVideos([], true);
        return;
    }
    renderVideos(batch, false);
    videosDisplayed += batch.length;
    updateLoadMoreButton();
}

function updateLoadMoreButton() {
    let btn = document.getElementById('video-load-more');
    const remaining = currentFilteredVideos.length - videosDisplayed;
    if (remaining > 0) {
        if (!btn) {
            btn = document.createElement('button');
            btn.id = 'video-load-more';
            btn.className = 'btn btn-secondary';
            btn.onclick = showMoreVideos;
            document.getElementById('videos-list').insertAdjacentElement('afterend', btn);
        }
        const next = Math.min(remaining, VIDEO_PAGE_SIZE);
        btn.textContent = `Load More (${remaining} remaining)`;
        btn.style.display = '';
    } else if (btn) {
        btn.style.display = 'none';
    }
}

function renderVideos(videos, isEmpty) {
    const container = document.getElementById('videos-list');
    
    if (isEmpty) {
        const hasFilter = document.getElementById('video-search').value ||
            document.getElementById('video-year-filter').value;
        container.innerHTML = `
            <div class="empty-state">
                <h3>${hasFilter ? 'No matching videos' : 'No processed videos'}</h3>
                <p>${hasFilter ? 'Try adjusting your search or filters' : 'Click <strong>+ Build Timelapse</strong> above to create your first timelapse video'}</p>
            </div>
        `;
        return;
    }
    
    const playIcon = `<svg viewBox="0 0 24 24" fill="currentColor"><path d="M8 5v14l11-7z"/></svg>`;
    const filmIcon = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5"><rect x="2" y="2" width="20" height="20" rx="2"/><line x1="7" y1="2" x2="7" y2="22"/><line x1="17" y1="2" x2="17" y2="22"/><line x1="2" y1="12" x2="22" y2="12"/><line x1="2" y1="7" x2="7" y2="7"/><line x1="2" y1="17" x2="7" y2="17"/><line x1="17" y1="7" x2="22" y2="7"/><line x1="17" y1="17" x2="22" y2="17"/></svg>`;
    
    const html = videos.map((video, idx) => {
        const globalIdx = videosDisplayed + idx;
        const isCompleted = video.status === 'completed';
        const isProcessing = video.status === 'processing';
        const thumbSrc = video.thumbnail_path ? `${API_BASE}/videos/${video.id}/thumbnail` : '';
        const isSelected = videoSelection.has(video.id);
        const jobText = video.job_name
            ? escapeHtml(video.job_name)
            : (video.build_source === 'imported' ? '' : 'No job');
        const sourceBadges = [
            video.build_source === 'imported' ? '<span class="auto-build-badge imported">Imported</span>' : '',
            video.build_source === 'edited' ? '<span class="auto-build-badge edited">Edited</span>' : '',
            video.build_source === 'merged' ? '<span class="auto-build-badge merged">Merged</span>' : '',
            video.build_source === 'auto' ? '<span class="auto-build-badge">Auto</span>' : ''
        ].filter(Boolean).join(' ');
        const jobLine = [jobText, sourceBadges].filter(Boolean).join(' ');
        
        return `
        <div class="video-gallery-card ${isSelected ? 'selected' : ''}" style="--i:${globalIdx}" 
             data-video-id="${video.id}"
             onclick="videoSelection.handleCardClick(${video.id}, event, openVideoDetail)" title="${escapeAttr(video.name)}"
             oncontextmenu="event.preventDefault(); openVideoInNewTab(${video.id}); return false;"
             onauxclick="if (event.button === 1) { event.preventDefault(); openVideoInNewTab(${video.id}); }">
            <input type="checkbox" class="capture-checkbox"
                   ${isSelected ? 'checked' : ''}
                   onclick="event.stopPropagation(); videoSelection.toggle(${video.id}, event)">
            <button class="card-fav-btn ${video.is_favorite ? 'favorited' : ''}" 
                    onclick="event.stopPropagation(); toggleFavorite('videos', ${video.id}, ${video.is_favorite ? 'true' : 'false'})"
                    title="${video.is_favorite ? 'Remove from favorites' : 'Add to favorites'}">
                <svg class="fav-heart-icon" viewBox="0 0 24 24"><path d="M12 21.35l-1.45-1.32C5.4 15.36 2 12.28 2 8.5 2 5.42 4.42 3 7.5 3c1.74 0 3.41.81 4.5 2.09C13.09 3.81 14.76 3 16.5 3 19.58 3 22 5.42 22 8.5c0 3.78-3.4 6.86-8.55 11.54L12 21.35z"/></svg>
            </button>
            <div class="video-gallery-thumb">
                ${thumbSrc ? 
                    `<img src="${thumbSrc}" alt="" loading="lazy">` : 
                    `<div class="thumb-placeholder">${filmIcon}</div>`
                }
                ${isCompleted ? `<div class="video-gallery-duration">${formatDuration(video.duration_seconds)}</div>` : ''}
                ${isProcessing ? `<div class="video-gallery-status"><span class="job-status processing">Processing</span></div>` : ''}
                ${video.status === 'failed' ? `<div class="video-gallery-status"><span class="job-status completed" style="background:var(--danger-color)">Failed</span></div>` : ''}
                ${isCompleted ? `<div class="video-gallery-play">${playIcon}</div>` : ''}
            </div>
            ${isProcessing ? `
                <div class="video-gallery-progress">
                    <div class="progress-bar"><div class="progress-fill" style="width: ${video.progress}%"></div></div>
                    <div class="progress-text">${Math.round(video.progress)}%</div>
                </div>
            ` : ''}
            <div class="video-gallery-info">
                <div class="video-gallery-name">${escapeHtml(video.name)}</div>
                <div class="video-gallery-job">${jobLine}</div>
                ${video.tags && video.tags.length ? `<div class="card-tags">${video.tags.map(t => tagChipHTML(t, true)).join('')}</div>` : ''}
            </div>
        </div>`;
    }).join('');
    
    container.insertAdjacentHTML('beforeend', html);
}

let _currentVideoDetailId = null;
let _videoDetailPollInterval = null;
let _currentVideoSourceFps = 30;

// Open a timelapse in a new browser tab (right-click / middle-click on a card).
function openVideoInNewTab(videoId) {
    window.open(`/timelapses/${videoId}`, '_blank', 'noopener');
}

async function loadVideoDetail(videoId) {
    try {
        const video = await apiRequest(`/videos/${videoId}`);
        _currentVideoDetailId = video.id;
        
        const title = document.getElementById('video-detail-title');
        const meta = document.getElementById('video-detail-meta');
        const actions = document.getElementById('video-detail-actions');
        const player = document.getElementById('video-detail-player');
        const source = document.getElementById('video-detail-source');
        
        title.textContent = video.name;
        cancelVideoRename();

        _currentVideoSourceFps = video.framerate || 30;

        // Set up video player
        if (video.status === 'completed') {
            source.src = `${API_BASE}/videos/${video.id}/download`;
            player.load();
            player.style.display = 'block';
        } else {
            player.style.display = 'none';
        }
        renderVideoPlaybackControls(video);
        
        // Show progress bar for processing videos
        let progressContainer = document.getElementById('video-detail-progress');
        if (!progressContainer) {
            progressContainer = document.createElement('div');
            progressContainer.id = 'video-detail-progress';
            meta.parentNode.insertBefore(progressContainer, meta);
        }
        const youtubeActive = video.youtube_upload_status === 'pending'
            || video.youtube_upload_status === 'uploading';
        if (video.status === 'processing') {
            const processingLabel = video.build_source === 'merged'
                ? 'Merging timelapses...'
                : video.build_source === 'edited'
                    ? 'Editing timelapse...'
                    : 'Building timelapse...';
            progressContainer.innerHTML = `
                <div style="margin-bottom: 1rem;">
                    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:0.4rem;">
                        <span style="font-size:0.85rem;color:var(--text-secondary);">${processingLabel}</span>
                        <span style="font-size:0.85rem;font-weight:600;color:var(--primary-color);">${Math.round(video.progress)}%</span>
                    </div>
                    <div class="progress-bar" style="height:6px;">
                        <div class="progress-fill" style="width:${video.progress}%;"></div>
                    </div>
                </div>`;
        } else {
            progressContainer.innerHTML = youtubeActive
                ? `<div style="margin-bottom:1rem;font-size:0.85rem;color:var(--text-secondary);">Uploading to YouTube…</div>`
                : '';
        }
        // Auto-refresh while the build or its YouTube upload is in progress
        if (video.status === 'processing' || youtubeActive) {
            if (!_videoDetailPollInterval) {
                _videoDetailPollInterval = setInterval(() => {
                    const route = parseRoute();
                    if (route.view === 'video-detail' && route.id) {
                        loadVideoDetail(route.id);
                    } else {
                        clearInterval(_videoDetailPollInterval);
                        _videoDetailPollInterval = null;
                    }
                }, 3000);
            }
        } else if (_videoDetailPollInterval) {
            clearInterval(_videoDetailPollInterval);
            _videoDetailPollInterval = null;
        }
        
        // Build metadata in 3 dense rows of 4 columns each
        let metaHtml = '';
        
        // Row 1: Job, Duration, Size, Status
        const jobDisplay = video.job_name
            ? (video.job_id
                ? `<a href="/jobs/${video.job_id}" class="job-link" onclick="event.preventDefault(); navigateToJob(${video.job_id})">${escapeHtml(video.job_name)}</a>`
                : escapeHtml(video.job_name))
            : video.build_source === 'imported'
                ? '<span class="auto-build-badge imported">Imported</span>'
                : video.build_source === 'merged'
                    ? '<span class="auto-build-badge merged">Merged</span>'
                    : video.build_source === 'edited'
                        ? '<span class="auto-build-badge edited">Edited</span>'
                        : 'No job';
        const sourceBadge = video.build_source === 'edited' && video.job_name
            ? ' <span class="auto-build-badge edited">Edited</span>'
            : video.build_source === 'merged' && video.job_name
                ? ' <span class="auto-build-badge merged">Merged</span>'
                : '';
        const jobEditBtn = `<button class="btn-icon" onclick="showVideoJobPicker(${video.id}, ${video.job_id || 'null'})" title="Change job" style="padding:0 0.25rem;margin-left:0.25rem;vertical-align:middle;">
            <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M11 4H4a2 2 0 00-2 2v14a2 2 0 002 2h14a2 2 0 002-2v-7"/><path d="M18.5 2.5a2.121 2.121 0 013 3L12 15l-4 1 1-4 9.5-9.5z"/></svg>
        </button>`;
        const jobVal = `${jobDisplay}${sourceBadge}${jobEditBtn}`;
        const sizeVal = (video.status === 'completed' && video.file_size) ? formatBytes(video.file_size) : 'N/A';
        metaHtml += `<dt>Job</dt><dd>${jobVal}</dd><dt>Duration</dt><dd>${formatDuration(video.duration_seconds)}</dd>`;
        metaHtml += `<dt>Size</dt><dd>${sizeVal}</dd><dt>Status</dt><dd><span class="job-status ${video.status}">${video.status}</span></dd>`;
        
        // Row 2: Start, End, Created, Completed
        metaHtml += `<dt>Start</dt><dd>${video.start_time ? formatDateTimeNoSeconds(video.start_time) : 'N/A'}</dd>`;
        metaHtml += `<dt>End</dt><dd>${video.end_time ? formatDateTimeNoSeconds(video.end_time) : 'N/A'}</dd>`;
        metaHtml += `<dt>Created</dt><dd>${formatDateTimeNoSeconds(video.created_at)}</dd>`;
        metaHtml += `<dt>Completed</dt><dd>${video.completed_at ? formatDateTimeNoSeconds(video.completed_at) : 'N/A'}</dd>`;
        
        // Row 3: Resolution, Framerate, Quality, Frames
        metaHtml += `<dt>Resolution</dt><dd>${video.resolution}</dd><dt>Framerate</dt><dd>${video.framerate} fps</dd>`;
        metaHtml += `<dt>Quality</dt><dd>${video.quality}</dd><dt>Frames</dt><dd>${video.total_frames.toLocaleString()}</dd>`;
        
        meta.innerHTML = metaHtml;
        
        // YouTube upload state / action
        const youtubeContainer = document.getElementById('video-detail-youtube');
        if (youtubeContainer) {
            youtubeContainer.innerHTML = renderVideoYoutubeBlock(video);
            if (video.status === 'completed' && video.youtube_upload_status !== 'completed'
                && video.youtube_upload_status !== 'pending' && video.youtube_upload_status !== 'uploading') {
                loadYoutubeUploadForm(video.id);
            }
        }
        
        // Build editable tags section for video
        const tagsContainer = document.getElementById('video-detail-tags');
        if (tagsContainer) {
            const currentTagIds = (video.tags || []).map(t => t.id);
            tagsContainer.innerHTML = `
                <div style="margin: 0.5rem 0;">
                    <label style="font-size:0.8rem;color:var(--text-secondary);margin-bottom:0.25rem;display:block;">Tags</label>
                    <div class="tag-picker" id="video-detail-tag-picker"></div>
                </div>
            `;
            tagsContainer.style.display = 'block';
            renderTagPicker('video-detail-tag-picker', currentTagIds, (tagIds) => {
                apiRequest(`/videos/${video.id}/tags`, { method: 'PUT', body: { tag_ids: tagIds } })
                    .then(() => loadVideos())
                    .catch(err => showNotification(err.message || 'Failed to update tags', 'error'));
            });
        }
        
        // Build actions (header icons: download, GIF, delete)
        let actionsHtml = '';
        if (video.status === 'processing') {
            actionsHtml += `<button class="btn btn-danger btn-sm" onclick="cancelVideoBuild(${video.id}, '${escapeAttr(video.name)}')">Cancel</button>`;
        } else {
            if (video.status === 'completed') {
                actionsHtml += `<button class="btn-icon video-detail-fav-btn ${video.is_favorite ? 'favorited' : ''}" title="${video.is_favorite ? 'Remove from favorites' : 'Add to favorites'}" onclick="toggleVideoFavorite(${video.id}, ${video.is_favorite ? 'true' : 'false'})">
                    <svg class="fav-heart-icon" width="18" height="18" viewBox="0 0 24 24"><path d="M12 21.35l-1.45-1.32C5.4 15.36 2 12.28 2 8.5 2 5.42 4.42 3 7.5 3c1.74 0 3.41.81 4.5 2.09C13.09 3.81 14.76 3 16.5 3 19.58 3 22 5.42 22 8.5c0 3.78-3.4 6.86-8.55 11.54L12 21.35z"/></svg>
                </button>`;
                actionsHtml += `<button class="btn-icon" title="Trim / change speed" onclick="openEditVideoModal(${video.id})">
                    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="6" cy="6" r="3"/><circle cx="6" cy="18" r="3"/><line x1="20" y1="4" x2="8.12" y2="15.88"/><line x1="14.47" y1="14.48" x2="20" y2="20"/><line x1="8.12" y1="8.12" x2="12" y2="12"/></svg>
                </button>`;
                actionsHtml += `<a href="${API_BASE}/videos/${video.id}/download" class="btn-icon" title="Download">
                    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>
                </a>`;
                actionsHtml += gifPopoverHTML(video.id, video.name);
            }
            actionsHtml += `<button class="btn-icon" title="Delete" onclick="deleteVideoFromDetail(${video.id}, '${escapeAttr(video.name)}')" style="color:var(--danger-color);">
                <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/><path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/></svg>
            </button>`;
        }
        actions.innerHTML = actionsHtml;
    } catch (error) {
        console.error('Failed to load video details:', error);
        showNotification('Failed to load video details', 'error');
        navigateTo('/timelapses');
    }
}

// Compatibility wrapper
function openVideoDetail(videoId) {
    navigateTo(`/timelapses/${videoId}`);
}

function closeVideoDetail() {
    if (_videoDetailPollInterval) {
        clearInterval(_videoDetailPollInterval);
        _videoDetailPollInterval = null;
    }
    const player = document.getElementById('video-detail-player');
    if (player) {
        player.pause();
        player.currentTime = 0;
    }
    navigateTo('/timelapses');
}

// Playback controls (speed + effective FPS) for the timelapse player.
function renderVideoPlaybackControls(video) {
    const el = document.getElementById('video-detail-playback-controls');
    if (!el) return;
    if (video.status !== 'completed') {
        el.innerHTML = '';
        return;
    }
    const sourceFps = video.framerate || 30;
    const speeds = [0.25, 0.5, 0.75, 1, 1.25, 1.5, 2, 3, 4];
    el.innerHTML = `
        <div class="video-playback-controls">
            <label class="video-playback-control">
                <span>Speed</span>
                <select id="video-playback-speed" onchange="applyVideoPlaybackSpeed(${sourceFps})">
                    ${speeds.map(s => `<option value="${s}" ${s === 1 ? 'selected' : ''}>${s}×</option>`).join('')}
                </select>
            </label>
            <label class="video-playback-control">
                <span>FPS</span>
                <input type="number" id="video-playback-fps" min="1" max="240" step="1" value="${sourceFps}" onchange="applyVideoPlaybackFps(${sourceFps})">
            </label>
            <span class="video-playback-note">Source: ${sourceFps} fps</span>
        </div>`;
}

// Set the player speed and keep the FPS field in sync (FPS = source × speed).
function applyVideoPlaybackSpeed(sourceFps) {
    const player = document.getElementById('video-detail-player');
    const select = document.getElementById('video-playback-speed');
    if (!player || !select) return;
    const speed = parseFloat(select.value) || 1;
    player.playbackRate = speed;
    const fpsInput = document.getElementById('video-playback-fps');
    if (fpsInput) fpsInput.value = Math.round(sourceFps * speed);
}

// Change the effective FPS by re-timing playback (no re-encode).
function applyVideoPlaybackFps(sourceFps) {
    const player = document.getElementById('video-detail-player');
    const fpsInput = document.getElementById('video-playback-fps');
    if (!player || !fpsInput) return;
    const fps = parseFloat(fpsInput.value);
    if (!fps || fps <= 0) {
        fpsInput.value = sourceFps;
        return;
    }
    const rate = Math.max(0.0625, Math.min(16, fps / sourceFps));
    player.playbackRate = rate;
    const select = document.getElementById('video-playback-speed');
    if (select) {
        // Snap the speed dropdown to a preset when the ratio matches one.
        const match = [...select.options].find(o => Math.abs(parseFloat(o.value) - rate) < 0.001);
        if (match) select.value = match.value;
    }
}

// YouTube upload state / action for a completed video's detail page.
function renderVideoYoutubeBlock(video) {
    if (!video || video.status !== 'completed') return '';
    const status = video.youtube_upload_status;
    const ytId = video.youtube_video_id;
    const errorText = video.youtube_upload_error ? escapeHtml(video.youtube_upload_error) : '';
    const wrap = (inner) => `<div style="margin:0.5rem 0; padding:0.6rem 0.75rem; background:var(--surface-color); border:1px solid var(--border-color); border-radius:var(--radius-md); font-size:0.85rem;">
        <span style="font-weight:600; margin-right:0.5rem;">YouTube</span>${inner}
    </div>`;

    if (status === 'completed' && ytId) {
        let inner = `<span style="color:var(--text-secondary);">On YouTube:</span> <a href="https://youtu.be/${encodeURIComponent(ytId)}" target="_blank" rel="noopener" style="color:var(--primary-color);">https://youtu.be/${escapeHtml(ytId)}</a>`;
        if (video.youtube_uploaded_at) {
            inner += ` <small style="color:var(--text-secondary);">${formatDateTime(video.youtube_uploaded_at)}</small>`;
        }
        if (errorText) {
            inner += `<div style="color:var(--text-secondary);font-size:0.75rem;margin-top:0.25rem;">Warning: ${errorText}</div>`;
        }
        return wrap(inner);
    }
    if (status === 'pending' || status === 'uploading') {
        return wrap(`<span style="color:var(--text-secondary);">Uploading to YouTube…</span>`);
    }

    // Not uploaded yet (or a previous attempt failed): show the editable form.
    const failNote = status === 'failed'
        ? `<div style="color:var(--danger-color,#ef4444);margin-bottom:0.5rem;">Previous upload failed.${errorText ? ` <span style="color:var(--text-secondary);">${errorText}</span>` : ''}</div>`
        : '';
    return wrap(`${failNote}<div id="video-youtube-form"><span style="color:var(--text-secondary);">Loading upload options…</span></div>`);
}

// Fetch the prefilled (job/default) YouTube metadata and render the upload form.
async function loadYoutubeUploadForm(videoId) {
    const formEl = document.getElementById('video-youtube-form');
    if (!formEl) return;
    let settings;
    try {
        settings = await apiRequest(`/videos/${videoId}/youtube/settings`);
    } catch (error) {
        formEl.innerHTML = `<span style="color:var(--danger-color,#ef4444);">Failed to load upload options.</span>`;
        return;
    }
    // The detail view may have been left (or switched video) while loading.
    if (!document.getElementById('video-youtube-form') || _currentVideoDetailId !== videoId) return;

    if (!settings.configured) {
        formEl.innerHTML = `<span style="color:var(--text-secondary);">YouTube upload is not configured. Add OAuth credentials in <strong>Settings &rsaquo; YouTube Upload</strong>.</span>`;
        return;
    }

    const source = settings.job_auto_upload
        ? 'Prefilled from this job&rsquo;s auto-upload settings.'
        : 'Using default YouTube settings.';
    formEl.innerHTML = `
        <div style="display:flex;flex-direction:column;gap:0.6rem;">
            <div class="form-group" style="margin:0;">
                <label style="font-size:0.75rem;color:var(--text-secondary);">Title</label>
                <input type="text" id="yt-upload-title" class="form-control" maxlength="100" value="${escapeAttr(settings.title || '')}">
            </div>
            <div class="form-group" style="margin:0;">
                <label style="font-size:0.75rem;color:var(--text-secondary);">Description</label>
                <textarea id="yt-upload-description" class="form-control" rows="3">${escapeHtml(settings.description || '')}</textarea>
            </div>
            <div class="form-row">
                <div class="form-group flex-1" style="margin:0;">
                    <label style="font-size:0.75rem;color:var(--text-secondary);">Visibility</label>
                    <select id="yt-upload-privacy" class="form-control">${youtubeSelectOptions('privacy', settings.privacy_status)}</select>
                </div>
                <div class="form-group flex-1" style="margin:0;">
                    <label style="font-size:0.75rem;color:var(--text-secondary);">Category</label>
                    <select id="yt-upload-category" class="form-control">${youtubeSelectOptions('category', settings.category_id)}</select>
                </div>
            </div>
            <div class="form-group" style="margin:0;">
                <label style="font-size:0.75rem;color:var(--text-secondary);">Tags <span style="font-weight:normal;">(comma-separated)</span></label>
                <input type="text" id="yt-upload-tags" class="form-control" value="${escapeAttr(settings.tags || '')}">
            </div>
            <div class="form-group" style="margin:0;">
                <label style="font-size:0.75rem;color:var(--text-secondary);">Playlist ID <span style="font-weight:normal;">(optional)</span></label>
                <input type="text" id="yt-upload-playlist" class="form-control" value="${escapeAttr(settings.playlist_id || '')}">
            </div>
            <label style="display:flex;align-items:center;gap:0.5rem;cursor:pointer;">
                <input type="checkbox" id="yt-upload-thumbnail" ${settings.upload_thumbnail ? 'checked' : ''}>
                <span>Use the timelapse thumbnail as the YouTube thumbnail</span>
            </label>
            <label style="display:flex;align-items:center;gap:0.5rem;cursor:pointer;">
                <input type="checkbox" id="yt-upload-made-for-kids" ${settings.made_for_kids ? 'checked' : ''}>
                <span>Made for kids</span>
            </label>
            <div style="display:flex;align-items:center;gap:0.75rem;flex-wrap:wrap;">
                <button class="btn btn-sm btn-accent" id="yt-upload-submit" onclick="submitYoutubeUpload(${videoId})">Upload to YouTube</button>
                <small style="color:var(--text-secondary);">${source}</small>
            </div>
        </div>`;
}

async function submitYoutubeUpload(videoId) {
    const btn = document.getElementById('yt-upload-submit');
    if (btn) btn.disabled = true;
    const body = {
        title: document.getElementById('yt-upload-title')?.value ?? '',
        description: document.getElementById('yt-upload-description')?.value ?? '',
        privacy_status: document.getElementById('yt-upload-privacy')?.value || 'unlisted',
        category_id: document.getElementById('yt-upload-category')?.value || '22',
        tags: document.getElementById('yt-upload-tags')?.value ?? '',
        playlist_id: document.getElementById('yt-upload-playlist')?.value ?? '',
        made_for_kids: !!document.getElementById('yt-upload-made-for-kids')?.checked,
        upload_thumbnail: !!document.getElementById('yt-upload-thumbnail')?.checked,
    };
    try {
        const data = await apiRequest(`/videos/${videoId}/youtube/upload`, { method: 'POST', body });
        showNotification(data.message || 'Video queued for YouTube upload', 'success');
        loadVideoDetail(videoId);
    } catch (error) {
        if (btn) btn.disabled = false;
        showNotification(error.message || 'Failed to queue YouTube upload', 'error');
    }
}

async function toggleVideoFavorite(videoId, currentState) {
    try {
        await apiRequest('/videos/favorite', {
            method: 'POST',
            body: { ids: [videoId], is_favorite: !currentState }
        });
        loadVideoDetail(videoId);
        loadVideos();
    } catch (error) {
        showNotification(error.message || 'Failed to update favorite', 'error');
    }
}

async function deleteVideoFromDetail(videoId, videoName) {
    confirmAction(
        `Are you sure you want to delete "${videoName}"?`,
        async () => {
            try {
                await apiRequest(`/videos/${videoId}`, { method: 'DELETE' });
                closeVideoDetail();
                loadVideos();
                showNotification(`Video "${videoName}" deleted successfully`);
                refreshEventsSoon();
            } catch (error) {
                showNotification(`Failed to delete video "${videoName}"`, 'error');
            }
        }
    );
}

let _videoRenameSaving = false;

function startVideoRename() {
    const title = document.getElementById('video-detail-title');
    const input = document.getElementById('video-rename-input');
    const btn = document.getElementById('video-rename-btn');
    const saveBtn = document.getElementById('video-rename-save');
    const cancelBtn = document.getElementById('video-rename-cancel');
    _videoRenameSaving = false;
    if (saveBtn) {
        saveBtn.disabled = false;
        saveBtn.textContent = 'Save';
    }
    
    input.value = title.textContent;
    title.style.display = 'none';
    btn.style.display = 'none';
    input.style.display = '';
    saveBtn.style.display = '';
    cancelBtn.style.display = '';
    input.focus();
    input.select();
    input.onkeydown = (e) => {
        if (e.key === 'Enter') saveVideoRename();
        if (e.key === 'Escape') cancelVideoRename();
    };
}

function cancelVideoRename() {
    const title = document.getElementById('video-detail-title');
    const input = document.getElementById('video-rename-input');
    const btn = document.getElementById('video-rename-btn');
    const saveBtn = document.getElementById('video-rename-save');
    const cancelBtn = document.getElementById('video-rename-cancel');
    
    title.style.display = '';
    btn.style.display = '';
    input.style.display = 'none';
    saveBtn.style.display = 'none';
    cancelBtn.style.display = 'none';
}

async function saveVideoRename() {
    if (_videoRenameSaving) return;
    const input = document.getElementById('video-rename-input');
    const saveBtn = document.getElementById('video-rename-save');
    const newName = input.value.trim();
    if (!newName) {
        showNotification('Name cannot be empty', 'error');
        return;
    }
    _videoRenameSaving = true;
    if (saveBtn) {
        saveBtn.disabled = true;
        saveBtn.textContent = 'Saving…';
    }
    try {
        const updated = await apiRequest(`/videos/${_currentVideoDetailId}`, {
            method: 'PATCH', body: { name: newName }
        });
        document.getElementById('video-detail-title').textContent = updated.name;
        cancelVideoRename();
        loadVideos();
        showNotification(`Video renamed to "${updated.name}"`);
        // If this timelapse was unplayable due to a stale path left by an old
        // failed rename, reloading the player makes /download recover the real
        // file on disk now. A healthy playing video is left undisturbed.
        const player = document.getElementById('video-detail-player');
        if (player && (player.error || player.networkState === 3)) {
            loadVideoDetail(updated.id);
        }
    } catch (error) {
        showNotification(error.message || 'Failed to rename video', 'error');
    } finally {
        _videoRenameSaving = false;
        if (saveBtn) {
            saveBtn.disabled = false;
            saveBtn.textContent = 'Save';
        }
    }
}

async function showVideoJobPicker(videoId, currentJobId) {
    // Fetch jobs list
    let jobs;
    try {
        const resp = await apiRequest('/jobs/');
        jobs = resp.jobs || resp;
    } catch (e) {
        showNotification('Failed to load jobs', 'error');
        return;
    }

    // Find the dd element for Job in the detail meta grid
    const metaDl = document.querySelector('#video-detail-meta');
    const dtElements = metaDl ? metaDl.querySelectorAll('dt') : [];
    let jobDd = null;
    for (const dt of dtElements) {
        if (dt.textContent.trim() === 'Job') {
            jobDd = dt.nextElementSibling;
            break;
        }
    }
    if (!jobDd) return;

    // Build inline dropdown
    const options = [`<option value="">None (Imported)</option>`]
        .concat(jobs.map(j => `<option value="${j.id}" ${j.id === currentJobId ? 'selected' : ''}>${escapeHtml(j.name)}</option>`));

    jobDd.innerHTML = `
        <select id="video-job-select" class="form-control" style="font-size:0.8rem;padding:0.15rem 0.3rem;display:inline-block;width:auto;max-width:160px;">
            ${options.join('')}
        </select>
        <button class="btn-icon" onclick="saveVideoJob(${videoId})" title="Save" style="padding:0 0.25rem;color:var(--success);vertical-align:middle;">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="20 6 9 17 4 12"/></svg>
        </button>
        <button class="btn-icon" onclick="loadVideoDetail(${videoId})" title="Cancel" style="padding:0 0.25rem;color:var(--text-secondary);vertical-align:middle;">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>
        </button>
    `;
}

async function saveVideoJob(videoId) {
    const select = document.getElementById('video-job-select');
    if (!select) return;
    const jobId = select.value ? parseInt(select.value) : null;
    try {
        await apiRequest(`/videos/${videoId}/job`, {
            method: 'PUT', body: { job_id: jobId }
        });
        loadVideoDetail(videoId);
        loadVideos();
        showNotification('Job updated');
    } catch (error) {
        showNotification(error.message || 'Failed to update job', 'error');
    }
}

async function cancelVideoBuild(videoId, videoName) {
    confirmAction(
        `Cancel the build for "${videoName}"? The partial file will be deleted.`,
        async () => {
            try {
                await apiRequest(`/videos/${videoId}/cancel`, { method: 'POST' });
                closeVideoDetail();
                loadVideos();
                refreshEventsSoon();
                showNotification(`Build cancelled for "${videoName}"`);
            } catch (error) {
                showNotification(`Failed to cancel: ${error.message}`, 'error');
            }
        }
    );
}

// ── GIF Download ────────────────────────────────────────────────────────────

function gifPopoverHTML(videoId, videoName) {
    return `
        <div class="gif-popover-wrap" id="gif-popover-wrap">
            <button class="btn-icon" title="Download as GIF" onclick="toggleGifPopover(event)">
                <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="2"/><text x="12" y="15" text-anchor="middle" font-size="7" font-weight="600" fill="currentColor" stroke="none" font-family="system-ui, sans-serif">GIF</text></svg>
            </button>
            <div class="gif-popover" id="gif-popover" style="display:none;">
                <div class="gif-popover-row">
                    <span style="font-size:0.8rem;font-weight:500;">Loop</span>
                    <label class="toggle-switch">
                        <input type="checkbox" id="gif-loop-toggle" checked>
                        <span class="toggle-slider"></span>
                    </label>
                </div>
                <button class="btn btn-accent btn-sm" id="gif-download-btn" onclick="downloadGif(${videoId}, '${escapeAttr(videoName)}')" style="width:100%;margin-top:0.5rem;">
                    Download GIF
                </button>
            </div>
        </div>
    `;
}

function toggleGifPopover(e) {
    e.stopPropagation();
    const popover = document.getElementById('gif-popover');
    if (!popover) return;
    const isOpen = popover.style.display !== 'none';
    popover.style.display = isOpen ? 'none' : '';
    if (isOpen) {
        _removeGifPopoverCloseListener();
    } else {
        _attachGifPopoverCloseListener();
    }
}

let _gifPopoverCloseListener = null;

function _removeGifPopoverCloseListener() {
    if (_gifPopoverCloseListener) {
        document.removeEventListener('click', _gifPopoverCloseListener);
        _gifPopoverCloseListener = null;
    }
}

function _attachGifPopoverCloseListener() {
    _removeGifPopoverCloseListener();
    const popover = document.getElementById('gif-popover');
    if (!popover) return;
    _gifPopoverCloseListener = (ev) => {
        if (!popover.contains(ev.target) && !ev.target.closest('.gif-popover-wrap')) {
            popover.style.display = 'none';
            _removeGifPopoverCloseListener();
        }
    };
    setTimeout(() => document.addEventListener('click', _gifPopoverCloseListener), 0);
}

async function downloadGif(videoId, videoName) {
    const btn = document.getElementById('gif-download-btn');
    const loop = document.getElementById('gif-loop-toggle').checked;
    const safeName = videoName.replace(/\s+/g, '_');
    btn.disabled = true;
    btn.textContent = 'Generating…';
    try {
        const resp = await fetch(`${API_BASE}/videos/${videoId}/gif?loop=${loop}`);
        if (!resp.ok) {
            const err = await resp.json().catch(() => ({ detail: 'GIF generation failed' }));
            throw new Error(err.detail || 'GIF generation failed');
        }
        btn.textContent = 'Downloading…';
        const blob = await resp.blob();
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = `${safeName}.gif`;
        document.body.appendChild(a);
        a.click();
        a.remove();
        URL.revokeObjectURL(url);
        showNotification('GIF downloaded', 'success');
    } catch (err) {
        showNotification(err.message, 'error');
    } finally {
        btn.disabled = false;
        btn.textContent = 'Download GIF';
    }
}

// ── Video Comparison ──────────────────────────────────────────────────────

let comparisonState = { playing: false, players: [], animFrame: null };

async function openComparison() {
    const ids = [...videoSelection.selected];
    if (ids.length < 2 || ids.length > 4) return;

    try {
        const videos = await Promise.all(ids.map(id => apiRequest(`/videos/${id}`)));

        const container = document.getElementById('comparison-players');
        container.innerHTML = '';
        container.className = `comparison-players compare-grid-${videos.length}`;

        const players = [];
        videos.forEach(video => {
            const side = document.createElement('div');
            side.className = 'comparison-side';
            const player = document.createElement('video');
            player.preload = 'metadata';
            const source = document.createElement('source');
            source.src = `${API_BASE}/videos/${video.id}/download`;
            source.type = 'video/mp4';
            player.appendChild(source);
            const label = document.createElement('div');
            label.className = 'comparison-label';
            const meta = `${video.resolution} · ${video.framerate}fps · ${formatDuration(video.duration_seconds)}`;
            label.innerHTML = `<strong>${escapeHtml(video.name)}</strong><span>${meta}</span>`;
            side.appendChild(player);
            side.appendChild(label);
            container.appendChild(side);
            players.push(player);
        });

        comparisonState.players = players;
        comparisonState.playing = false;

        document.getElementById('compare-play-icon').style.display = '';
        document.getElementById('compare-pause-icon').style.display = 'none';
        document.getElementById('compare-scrubber').value = 0;
        document.getElementById('compare-time-current').textContent = '0:00';
        document.getElementById('compare-time-duration').textContent = '0:00';

        let loaded = 0;
        const onMeta = () => {
            loaded++;
            if (loaded >= players.length) {
                const maxDur = Math.max(...players.map(p => p.duration || 0));
                document.getElementById('compare-time-duration').textContent = formatDuration(maxDur);
            }
        };
        players.forEach(p => p.addEventListener('loadedmetadata', onMeta, { once: true }));

        showModal('comparison-modal');
    } catch (error) {
        showNotification('Failed to load videos for comparison', 'error');
    }
}

function closeComparison() {
    const modal = document.getElementById('comparison-modal');
    const wasActive = modal.classList.contains('active');
    const { players, animFrame } = comparisonState;
    players.forEach(p => { p.pause(); p.currentTime = 0; });
    if (animFrame) cancelAnimationFrame(animFrame);
    comparisonState.playing = false;
    comparisonState.animFrame = null;
    comparisonState.players = [];
    modal.classList.remove('active');
    
    if (wasActive && _modalHistoryDepth > 0 && !_closingFromPopstate) {
        _modalHistoryDepth--;
        history.back();
    }
}

function toggleComparisonPlay() {
    const { players } = comparisonState;
    if (players.length === 0) return;

    if (comparisonState.playing) {
        players.forEach(p => p.pause());
        comparisonState.playing = false;
        if (comparisonState.animFrame) cancelAnimationFrame(comparisonState.animFrame);
        document.getElementById('compare-play-icon').style.display = '';
        document.getElementById('compare-pause-icon').style.display = 'none';
    } else {
        if (players.every(p => p.ended)) {
            players.forEach(p => { p.currentTime = 0; });
        }
        // Adjust playback rates so all finish at the same time
        const maxDur = Math.max(...players.map(p => p.duration || 1));
        players.forEach(p => { p.playbackRate = (p.duration || 1) / maxDur; });

        players.forEach(p => p.play());
        comparisonState.playing = true;
        document.getElementById('compare-play-icon').style.display = 'none';
        document.getElementById('compare-pause-icon').style.display = '';
        syncComparisonLoop();
    }
}

function syncComparisonLoop() {
    if (!comparisonState.playing) return;
    const { players } = comparisonState;
    const maxDur = Math.max(...players.map(p => p.duration || 1));

    const avgProgress = players.reduce((sum, p) => sum + (p.currentTime / (p.duration || 1)), 0) / players.length;

    const scrubber = document.getElementById('compare-scrubber');
    scrubber.value = Math.round(avgProgress * 1000);
    document.getElementById('compare-time-current').textContent = formatDuration(avgProgress * maxDur);

    if (players.every(p => p.ended)) {
        comparisonState.playing = false;
        if (comparisonState.animFrame) cancelAnimationFrame(comparisonState.animFrame);
        document.getElementById('compare-play-icon').style.display = '';
        document.getElementById('compare-pause-icon').style.display = 'none';
        return;
    }

    comparisonState.animFrame = requestAnimationFrame(syncComparisonLoop);
}

function scrubComparison(value) {
    const { players } = comparisonState;
    if (players.length === 0) return;
    const position = value / 1000;
    players.forEach(p => { p.currentTime = position * (p.duration || 0); });

    const maxDur = Math.max(...players.map(p => p.duration || 0));
    document.getElementById('compare-time-current').textContent = formatDuration(position * maxDur);
}

async function showProcessVideoModal(jobId, jobName) {
    try {
        // Reset form
        document.getElementById('process-video-form').reset();
        document.getElementById('use_range').checked = false;
        document.getElementById('capture-range-fields').classList.add('disabled');
        document.getElementById('video-duration-estimate').innerHTML = '<span style="color: var(--text-secondary); font-size: 0.85rem;">No job selected</span>';
        resetVideoBuildEstimate('Select a job to estimate build time');
        document.getElementById('available-range-info').style.display = 'none';
        // Reset text overlay
        resetOverlayPreview();
        const buildOverlayContainer = document.getElementById('build-overlay-container');
        if (buildOverlayContainer) buildOverlayContainer.innerHTML = '';
        // Encoder choices for this build
        loadEncoderOptions();
        window._overlayPreviewCaptureId = null;
        window._overlayJobName = null;
        const previewImage = document.getElementById('builder-preview-image');
        const previewPlaceholder = document.getElementById('builder-preview-placeholder');
        if (previewImage) previewImage.style.display = 'none';
        if (previewPlaceholder) previewPlaceholder.style.display = 'flex';
        
        const jobSelector = document.getElementById('job-selector-group');
        const jobSelect = document.getElementById('process_job_select');
        
        if (jobId && jobName) {
            // Opened from job details — hide selector, pre-select job
            jobSelector.style.display = 'none';
            jobSelect.removeAttribute('required');
            document.getElementById('process_job_id').value = jobId;
            document.querySelector('#process-video-modal .modal-header h3').textContent = `Build Timelapse - ${jobName}`;
            await populateVideoFormFromJob(jobId, jobName);
        } else {
            // Opened from Timelapses page — show job selector
            jobSelector.style.display = '';
            jobSelect.setAttribute('required', 'required');
            document.getElementById('process_job_id').value = '';
            document.querySelector('#process-video-modal .modal-header h3').textContent = 'Build Timelapse';
            
            // Populate job dropdown
            await populateJobSelector();
            
            // Disable create button until a job is selected
            const createBtn = document.getElementById('create-video-btn');
            if (createBtn) {
                setButtonState(createBtn, true);
            }
        }
        
        showModal('process-video-modal');
        
        // Render tag picker — pre-select job's tags when opened from job details
        let preselectedTagIds = [];
        if (jobId) {
            const job = allJobs.find(j => j.id === jobId);
            if (job?.tags) preselectedTagIds = job.tags.map(t => t.id);
        }
        renderTagPicker('build-video-tags', preselectedTagIds);
    } catch (error) {
        console.error('Failed to load modal data:', error);
        showNotification('Failed to load data for timelapse creation', 'error');
    }
}

async function populateJobSelector() {
    const jobSelect = document.getElementById('process_job_select');
    jobSelect.innerHTML = '<option value="">Select a job...</option>';
    
    try {
        const jobs = await apiRequest('/jobs/');
        
        // Only show jobs that have captures
        const jobsWithCaptures = jobs.filter(j => j.capture_count > 0);
        
        jobsWithCaptures.forEach(job => {
            const option = document.createElement('option');
            option.value = job.id;
            option.textContent = `${job.name} (${job.capture_count} captures)`;
            option.dataset.jobName = job.name;
            option.dataset.framerate = job.framerate;
            jobSelect.appendChild(option);
        });
        
        if (jobsWithCaptures.length === 0) {
            jobSelect.innerHTML = '<option value="">No jobs with captures available</option>';
        }
    } catch (error) {
        console.error('Failed to load jobs:', error);
        jobSelect.innerHTML = '<option value="">Failed to load jobs</option>';
    }
}

async function onJobSelectChange() {
    const jobSelect = document.getElementById('process_job_select');
    const selectedOption = jobSelect.options[jobSelect.selectedIndex];
    const jobId = jobSelect.value;
    
    // Hide preview when no job selected
    const previewImage = document.getElementById('builder-preview-image');
    const previewPlaceholder = document.getElementById('builder-preview-placeholder');
    if (previewImage) previewImage.style.display = 'none';
    if (previewPlaceholder) previewPlaceholder.style.display = 'flex';
    
    if (!jobId) {
        document.getElementById('process_job_id').value = '';
        document.getElementById('video-duration-estimate').innerHTML = '<span style="color: var(--text-secondary); font-size: 0.85rem;">No job selected</span>';
        resetVideoBuildEstimate('Select a job to estimate build time');
        document.getElementById('available-range-info').style.display = 'none';
        const createBtn = document.getElementById('create-video-btn');
        if (createBtn) {
            setButtonState(createBtn, true);
        }
        return;
    }
    
    const jobName = selectedOption.dataset.jobName;
    document.getElementById('process_job_id').value = jobId;
    
    try {
        await populateVideoFormFromJob(parseInt(jobId), jobName);
    } catch (error) {
        console.error('Failed to load job data:', error);
        showNotification('Failed to load job data', 'error');
    }
}

async function populateVideoFormFromJob(jobId, jobName) {
    const [job, timeRange, latestCaptures] = await Promise.all([
        fetch(`${API_BASE}/jobs/${jobId}`).then(r => r.json()),
        fetch(`${API_BASE}/captures/job/${jobId}/time-range`).then(r => r.json()),
        apiRequest('/captures/', { query: { job_id: jobId, page_size: 1, sort_order: 'desc' } })
    ]);
    
    // Show latest capture preview
    const previewImage = document.getElementById('builder-preview-image');
    const previewPlaceholder = document.getElementById('builder-preview-placeholder');
    if (previewImage && latestCaptures.captures && latestCaptures.captures.length > 0) {
        const cap = latestCaptures.captures[0];
        const img = document.getElementById('job-preview-img');
        const imgUrl = `${API_BASE}/captures/${cap.id}/image`;
        img.src = imgUrl;
        img._originalSrc = imgUrl;
        document.getElementById('job-preview-label').textContent = `Latest capture: ${formatDateTime(cap.captured_at)}`;
        previewImage.style.display = 'flex';
        if (previewPlaceholder) previewPlaceholder.style.display = 'none';
        // Store capture_id for text overlay preview
        window._overlayPreviewCaptureId = cap.id;
        window._overlayJobName = jobName;
    }
    // (Re)mount the overlay section for this job: timelapse-target jobs get
    // the overlay widget, snapshot-target jobs a note about baked overlays.
    // Mounted after the capture id is known so the stage can use it right away.
    initBuildOverlayForJob(job);
    
    const captureCount = timeRange.count;
    
    // Store original timestamp strings for API queries
    window.firstCaptureTimeStr = timeRange.first_capture_time;
    window.lastCaptureTimeStr = timeRange.last_capture_time;
    
    // Generate timestamp in the same format as backend (YYYYMMDD_HHMMSS)
    const now = new Date();
    const timestamp = now.getFullYear() +
        String(now.getMonth() + 1).padStart(2, '0') +
        String(now.getDate()).padStart(2, '0') + '_' +
        String(now.getHours()).padStart(2, '0') +
        String(now.getMinutes()).padStart(2, '0') +
        String(now.getSeconds()).padStart(2, '0');
    
    // Set values
    document.getElementById('process_job_id').value = jobId;
    document.getElementById('video_name').value = `${jobName}_${timestamp}`;
    document.getElementById('video_framerate').value = job.framerate;

    // Encoder options + sensible default from the job's auto-build setting
    loadEncoderOptions().then(() => {
        const encSel = document.getElementById('video_encoder');
        if (encSel && job.auto_build_encoder) {
            encSel.value = job.auto_build_encoder;
            scheduleVideoBuildEstimate();
        }
    });
    
    // Store capture count for duration calculation
    document.getElementById('video_framerate').setAttribute('data-capture-count', captureCount);
    
    // Set time range inputs to first and last capture times
    if (captureCount > 0) {
        // Parse ISO timestamps - use capture times as they represent actual available data
        const firstDate = new Date(timeRange.first_capture_time);
        const lastDate = new Date(timeRange.last_capture_time);
        
        // Store globally for validation
        window.firstCaptureTime = firstDate;
        window.lastCaptureTime = lastDate;
        
        // Display available time range in 24-hour format
        const rangeInfo = document.getElementById('available-range-info');
        const rangeSpan = document.getElementById('capture-time-range');
        
        if (rangeInfo && rangeSpan) {
            const firstFormatted = formatDateTime(firstDate.toISOString());
            const lastFormatted = formatDateTime(lastDate.toISOString());
            rangeSpan.textContent = `${firstFormatted} - ${lastFormatted}`;
            rangeInfo.style.display = 'block';
        }
        
        // Set start/end datetime-local inputs directly
        const startInput = document.getElementById('video_start_datetime');
        const endInput = document.getElementById('video_end_datetime');
        
        if (startInput) startInput.value = isoToDatetimeLocal(timeRange.first_capture_time);
        if (endInput) endInput.value = isoToDatetimeLocal(timeRange.last_capture_time);
        
        // Store job ID for time range queries
        window.currentJobId = jobId;
        
        // Set up event listeners for duration updates when time range changes
        const updateDuration = debounce(updateVideoDurationEstimate, 300);
        window._videoModalListeners = updateDuration;
        
        [startInput, endInput].forEach(input => {
            if (input) {
                input.addEventListener('change', updateDuration);
                input.addEventListener('input', updateDuration);
            }
        });
    }
    
    // Reset the use_range checkbox
    document.getElementById('use_range').checked = false;
    document.getElementById('capture-range-fields').classList.add('disabled');
    
    // Calculate and display initial duration
    updateVideoDurationEstimate();
    
    // Enable the create button now that a job is loaded
    const createBtn = document.getElementById('create-video-btn');
    if (createBtn) {
        createBtn.disabled = false;
    }
    
    // Update tag picker with job's tags
    const jobTagIds = (job.tags || []).map(t => t.id);
    renderTagPicker('build-video-tags', jobTagIds);
}

/** Effective FPS for the build: a target length overrides the manual FPS. */
function getTargetFramerate(captureCount, manualFramerate) {
    const target = parseInt(document.getElementById('video_target_seconds')?.value) || 0;
    if (target > 0 && captureCount > 0) {
        return Math.max(1, Math.min(240, Math.round(captureCount / target)));
    }
    return manualFramerate;
}

function updateVideoDurationEstimate() {
    const manualFramerate = parseInt(document.getElementById('video_framerate').value) || 30;
    const useRange = document.getElementById('use_range')?.checked;
    
    if (useRange) {
        const startTimeInput = document.getElementById('video_start_datetime');
        const endTimeInput = document.getElementById('video_end_datetime');
        
        if (!startTimeInput?.value || !endTimeInput?.value || !window.currentJobId) {
            return;
        }
        
        // Convert datetime-local values to ISO for API query
        const startTimeStr = datetimeLocalToISO(startTimeInput.value);
        const endTimeStr = datetimeLocalToISO(endTimeInput.value);
        
        fetch(`${API_BASE}/captures/job/${window.currentJobId}/time-range?start_time=${encodeURIComponent(startTimeStr)}&end_time=${encodeURIComponent(endTimeStr)}`)
            .then(r => r.json())
            .then(data => displayDurationEstimate(data.count, getTargetFramerate(data.count, manualFramerate)))
            .catch(error => console.error('Failed to get capture count:', error));
    } else {
        const captureCount = parseInt(document.getElementById('video_framerate').getAttribute('data-capture-count')) || 0;
        displayDurationEstimate(captureCount, getTargetFramerate(captureCount, manualFramerate));
    }
}

function displayDurationEstimate(captureCount, framerate) {
    const createBtn = document.getElementById('create-video-btn');
    const useRange = document.getElementById('use_range')?.checked;
    
    // Validate custom time range against available captures
    const rangeInfo = document.getElementById('available-range-info');
    let rangeWarning = false;
    
    if (useRange && window.firstCaptureTime && window.lastCaptureTime) {
        const startTimeInput = document.getElementById('video_start_datetime');
        const endTimeInput = document.getElementById('video_end_datetime');
        
        if (startTimeInput?.value && endTimeInput?.value) {
            const customStart = new Date(startTimeInput.value);
            const customEnd = new Date(endTimeInput.value);
            
            if (customEnd < window.firstCaptureTime || customStart > window.lastCaptureTime) {
                rangeWarning = true;
                if (rangeInfo) {
                    rangeInfo.style.display = '';
                    rangeInfo.style.borderLeftColor = 'var(--danger-color)';
                    rangeInfo.style.color = 'var(--danger-color)';
                    rangeInfo.innerHTML = `<strong>Warning:</strong> Selected range is outside available captures! Available: ${formatDateTime(window.firstCaptureTime.toISOString())} – ${formatDateTime(window.lastCaptureTime.toISOString())}`;
                }
                captureCount = 0;
            }
        }
    }
    
    if (captureCount === 0 && !rangeWarning && useRange) {
        if (rangeInfo) {
            rangeInfo.style.display = '';
            rangeInfo.style.borderLeftColor = 'var(--danger-color)';
            rangeInfo.style.color = 'var(--danger-color)';
            rangeInfo.innerHTML = `<strong>Warning:</strong> No captures in selected time range!`;
        }
    } else if (!rangeWarning && rangeInfo) {
        rangeInfo.style.borderLeftColor = '';
        rangeInfo.style.color = '';
    }

    // Remember the count for processVideo() — a target length needs it to
    // compute the effective FPS
    window._lastRangeCount = captureCount;
    // Also refresh the estimated render time (quality, encoder and overlay
    // edits all flow through this function).
    scheduleVideoBuildEstimate();

    if (captureCount === 0) {
        document.getElementById('video-duration-estimate').innerHTML = `
            <span style="font-weight: 600;">0s</span>
            <span style="color: var(--text-secondary); font-size: 0.85rem;"> · 0 captures @ ${framerate} FPS</span>
        `;
        if (createBtn) setButtonState(createBtn, true);
        return;
    }
    
    // Enable create button when captures exist
    if (createBtn) {
        setButtonState(createBtn, false);
    }
    
    const durationSeconds = captureCount / framerate;
    const minutes = Math.floor(durationSeconds / 60);
    const seconds = Math.floor(durationSeconds % 60);
    
    document.getElementById('video-duration-estimate').innerHTML = `
        <span style="font-weight: 600;">${minutes}m ${seconds}s</span>
        <span style="color: var(--text-secondary); font-size: 0.85rem;"> · ${captureCount} captures @ ${framerate} FPS</span>
    `;
}

// ─── Manual build render-time estimate ───

let _videoBuildEstimateTimer = null;
let _videoBuildEstimateSeq = 0;

function formatBuildTimeEstimate(seconds) {
    if (!Number.isFinite(seconds) || seconds <= 0) return '0s';
    if (seconds < 1) return '<1s';
    const total = Math.round(seconds);
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    const s = total % 60;
    if (h > 0) return m > 0 ? `${h}h ${m}m` : `${h}h`;
    if (m > 0) return s > 0 ? `${m}m ${s}s` : `${m}m`;
    return `${s}s`;
}

function resetVideoBuildEstimate(message) {
    clearTimeout(_videoBuildEstimateTimer);
    _videoBuildEstimateSeq++;
    const el = document.getElementById('video-build-time-estimate');
    if (el) {
        el.innerHTML = `<span style="color: var(--text-secondary); font-size: 0.85rem;">${escapeHtml(message)}</span>`;
    }
}

function scheduleVideoBuildEstimate() {
    clearTimeout(_videoBuildEstimateTimer);
    // Invalidate any in-flight response for an older selection.
    _videoBuildEstimateSeq++;
    _videoBuildEstimateTimer = setTimeout(updateVideoBuildEstimate, 250);
}

async function updateVideoBuildEstimate() {
    const el = document.getElementById('video-build-time-estimate');
    if (!el) return;
    const jobId = parseInt(document.getElementById('process_job_id')?.value) || 0;
    if (!jobId) {
        resetVideoBuildEstimate('Select a job to estimate build time');
        return;
    }
    const captureCount = window._lastRangeCount
        || parseInt(document.getElementById('video_framerate')?.getAttribute('data-capture-count'))
        || 0;
    if (captureCount <= 0) {
        el.innerHTML = `
            <span class="build-time-estimate-value">0s</span>
            <span style="color: var(--text-secondary); font-size: 0.8rem;">· no captures in the selected range</span>
        `;
        return;
    }

    const useRange = document.getElementById('use_range')?.checked;
    const startInput = document.getElementById('video_start_datetime');
    const endInput = document.getElementById('video_end_datetime');
    if (useRange && (!startInput?.value || !endInput?.value)) {
        resetVideoBuildEstimate('Select a time range to estimate build time');
        return;
    }

    const payload = {
        job_id: jobId,
        quality: document.getElementById('video_quality')?.value || 'high',
        encoder: document.getElementById('video_encoder')?.value || 'auto',
        start_time: useRange ? datetimeLocalToISO(startInput.value) : null,
        end_time: useRange ? datetimeLocalToISO(endInput.value) : null,
        text_overlay: readOverlayConfig('build'),
    };
    const seq = _videoBuildEstimateSeq;
    el.innerHTML = '<span style="color: var(--text-secondary); font-size: 0.85rem;">Estimating build time…</span>';
    try {
        const est = await apiRequest('/videos/build-estimate', { method: 'POST', body: payload });
        if (seq !== _videoBuildEstimateSeq) return;
        renderVideoBuildEstimate(est);
    } catch (error) {
        if (seq !== _videoBuildEstimateSeq) return;
        console.error('Failed to estimate build time:', error);
        el.innerHTML = '<span style="color: var(--text-secondary); font-size: 0.85rem;">Build time estimate unavailable</span>';
    }
}

function renderVideoBuildEstimate(est) {
    const el = document.getElementById('video-build-time-estimate');
    if (!el) return;
    if (!est || !est.frames) {
        el.innerHTML = `
            <span class="build-time-estimate-value">0s</span>
            <span style="color: var(--text-secondary); font-size: 0.8rem;">· no captures in the selected range</span>
        `;
        return;
    }
    const parts = [`${Number(est.frames).toLocaleString()} frames`];
    if (est.resolution) parts.push(String(est.resolution).replace('x', '×'));
    if (est.variants > 1) parts.push(`${est.variants} videos`);
    const detail = parts.join(' · ');
    const calib = est.calibrated
        ? ` title="Calibrated from ${Number(est.samples) || 0} recent build(s) on this server"`
        : ' title="Rough estimate — no completed builds to calibrate from yet"';
    el.innerHTML = `<span class="build-time-estimate-value"${calib}>~${escapeHtml(formatBuildTimeEstimate(est.estimated_seconds))}</span>
        <span style="color: var(--text-secondary); font-size: 0.8rem;">· ${escapeHtml(detail)}</span>`;
}

// Debounce helper function
function debounce(func, wait) {
    let timeout;
    return function executedFunction(...args) {
        const later = () => {
            clearTimeout(timeout);
            func(...args);
        };
        clearTimeout(timeout);
        timeout = setTimeout(later, wait);
    };
}

// ─── Text Overlay Component ───
// Shared font cache for the overlay widgets; the v2 editor implementation
// (WYSIWYG stage, draggable texts, watermark) follows below.

let _overlayFontsLoaded = false;
let _overlayFontsCache = [];
// ─── Text Overlay Component (v2) ───
// A WYSIWYG editor: any number of freely draggable text elements plus an
// optional watermark (bundled logo or a user-uploaded image, also draggable).
// Positions are stored as percentages (plus alignment anchors) so they scale
// to any image size; the backend renders them with the identical maths.
//
// Three instances share the component: "build" (manual build dialog),
// "create-ab" (create-job auto-build), "edit-ab" (edit-job auto-build).
// (_overlayFontsLoaded / _overlayFontsCache are declared right above, shared
// with the font loading helpers.)

const _overlayStates = {};   // prefix -> {texts, watermark, baseUrl, onChange}

const _OVERLAY_GRID_MAP = {
    'top-left':      [2, 2, 'left', 'top'],
    'top-center':    [50, 2, 'center', 'top'],
    'top-right':     [98, 2, 'right', 'top'],
    'middle-left':   [2, 50, 'left', 'middle'],
    'middle-center': [50, 50, 'center', 'middle'],
    'middle-right':  [98, 50, 'right', 'middle'],
    'bottom-left':   [2, 98, 'left', 'bottom'],
    'bottom-center': [50, 98, 'center', 'bottom'],
    'bottom-right':  [98, 98, 'right', 'bottom'],
};

function _overlayTextDefaults() {
    return {
        text: '', font: 'DejaVu Sans', font_size: 5, bold: false,
        color: '#FFFFFF', color_opacity: 1.0,
        background: true, background_color: '#000000', background_opacity: 0.5,
        // Fixed box width (% of image width) keeps the box from resizing or
        // shifting when variable values change length (e.g. NW -> NNW).
        // null = auto (fit the text); text_align applies inside a fixed box.
        box_width: null, text_align: 'center',
        x: 4, y: 90, h_align: 'left', v_align: 'bottom',
    };
}

function _overlayWmDefaults() {
    return { enabled: false, image: null, size: 8, opacity: 0.7,
             x: 94, y: 94, h_align: 'right', v_align: 'bottom' };
}

function _overlayState(prefix) {
    if (!_overlayStates[prefix]) {
        _overlayStates[prefix] = {
            texts: [], watermark: _overlayWmDefaults(), baseUrl: null,
            captureId: null, onChange: null,
        };
    }
    return _overlayStates[prefix];
}

/** Normalize one text element, converting a legacy grid position if needed. */
function _normalizeTextEl(el) {
    const needsGrid = el.x == null || el.y == null || !el.h_align || !el.v_align;
    const out = { ..._overlayTextDefaults(), ...el };
    if (needsGrid) {
        const g = _OVERLAY_GRID_MAP[el.position] || _OVERLAY_GRID_MAP['bottom-left'];
        if (el.x == null) out.x = g[0];
        if (el.y == null) out.y = g[1];
        if (!el.h_align) out.h_align = g[2];
        if (!el.v_align) out.v_align = g[3];
    }
    delete out.position;
    if (out.box_width == null || out.box_width === '') {
        out.box_width = null;
    } else {
        const bw = Number(out.box_width);
        out.box_width = Number.isFinite(bw) && bw > 0
            ? Math.max(1, Math.min(100, bw)) : null;
    }
    if (!['left', 'center', 'right'].includes(out.text_align)) {
        out.text_align = 'center';
    }
    return out;
}

/** Normalize a stored overlay config (legacy single text or v2) for editing. */
function _normalizeOverlayConfig(config) {
    const texts = [];
    if (Array.isArray(config.texts)) {
        config.texts.forEach(el => {
            if (el && typeof el === 'object') texts.push(_normalizeTextEl(el));
        });
    } else if (String(config.text || '').length) {
        texts.push(_normalizeTextEl({
            text: config.text,
            font: config.font,
            font_size: config.font_size,
            bold: config.bold,
            color: config.color,
            color_opacity: config.color_opacity,
            background: config.background,
            background_color: config.background_color,
            background_opacity: config.background_opacity,
            position: config.position,
        }));
    }
    return { texts, watermark: { ..._overlayWmDefaults(), ...(config.watermark || {}) } };
}

/** The job name shown in the WYSIWYG for {job_name} — the real job when the
 * editor knows it, so the preview matches the rendered captures. */
function _overlaySampleJobName(prefix) {
    if (prefix === 'edit-ab') return window._editOverlayJob?.name || 'Sample Job';
    if (prefix === 'create-ab') {
        const typed = document.getElementById('job_name')?.value.trim();
        return typed || 'Sample Job';
    }
    if (prefix === 'build') return window._overlayJobName || 'Sample Job';
    return 'Sample Job';
}

function _overlayLocationInputIds(prefix) {
    if (prefix === 'create-ab') return ['job_latitude', 'job_longitude'];
    if (prefix === 'edit-ab') return ['edit_latitude', 'edit_longitude'];
    return [];
}

/** Coordinates currently in the job form, used only when the preview has no
 * capture/job location of its own. Null values disable the live-weather fallback. */
function _overlayLocation(prefix) {
    const ids = _overlayLocationInputIds(prefix);
    if (!ids.length) return { latitude: null, longitude: null };
    const raw = ids.map(id => document.getElementById(id)?.value.trim() || '');
    const latitude = raw[0] === '' ? NaN : Number(raw[0]);
    const longitude = raw[1] === '' ? NaN : Number(raw[1]);
    return {
        latitude: Number.isFinite(latitude) ? latitude : null,
        longitude: Number.isFinite(longitude) ? longitude : null,
    };
}

function _overlayGeometry(el) {
    if (el.x != null && el.y != null && el.h_align && el.v_align) {
        return { x: el.x, y: el.y, h: el.h_align, v: el.v_align };
    }
    const g = _OVERLAY_GRID_MAP[el.position] || _OVERLAY_GRID_MAP['bottom-left'];
    return {
        x: el.x != null ? el.x : g[0],
        y: el.y != null ? el.y : g[1],
        h: el.h_align || g[2],
        v: el.v_align || g[3],
    };
}

function _overlayNotifyChange(prefix) {
    const st = _overlayState(prefix);
    if (st.onChange) st.onChange();
}

// ─── Public editor actions (called from inline handlers) ───

function overlayAddText(prefix) {
    const st = _overlayState(prefix);
    st.texts.push({
        ..._overlayTextDefaults(),
        // Stack new elements below each other, top-anchored so they stay
        // where they are placed
        x: 4, y: Math.min(92, 6 + st.texts.length * 10), h_align: 'left', v_align: 'top',
    });
    _overlayRenderCards(prefix);
    _overlayRenderStage(prefix);
    _overlayNotifyChange(prefix);
}

function overlayRemoveText(prefix, index) {
    const st = _overlayState(prefix);
    st.texts.splice(index, 1);
    _overlayRenderCards(prefix);
    _overlayRenderStage(prefix);
    _overlayNotifyChange(prefix);
}

function overlaySetText(prefix, index, value) {
    const st = _overlayState(prefix);
    if (!st.texts[index]) return;
    st.texts[index].text = value;
    _overlayRenderStage(prefix);
    _overlayNotifyChange(prefix);
}

function overlaySetProp(prefix, index, key, value) {
    const st = _overlayState(prefix);
    if (!st.texts[index]) return;
    st.texts[index][key] = value;
    _overlayRenderStage(prefix);
    _overlayNotifyChange(prefix);
}

/** Toggle an element's fixed-width box. Enabling it starts from the box's
 * current on-stage width so the preview doesn't jump; the box then keeps
 * that width (and position) even when the text length changes per frame. */
function overlayToggleFixedBox(prefix, index, checked) {
    const st = _overlayState(prefix);
    const el = st.texts[index];
    if (!el) return;
    if (checked) {
        const size = _overlayStageSize(prefix);
        const item = document.querySelector(
            `#${prefix}-overlay-layer [data-ov-item="text"][data-ov-index="${index}"]`);
        const placeholder = item && item.dataset.ovPlaceholder === '1';
        const w = item && item.offsetWidth
            ? item.offsetWidth - (placeholder ? 0 : 1) : 0;
        const pct = (size && w) ? (w / size.width) * 100 : 25;
        el.box_width = Math.round(Math.max(1, Math.min(100, pct)) * 10) / 10;
    } else {
        el.box_width = null;
    }
    _overlayRenderCards(prefix);
    _overlayRenderStage(prefix);
    _overlayNotifyChange(prefix);
}

function overlaySetBoxWidth(prefix, index, value) {
    const st = _overlayState(prefix);
    if (!st.texts[index]) return;
    const pct = parseFloat(value);
    if (!Number.isFinite(pct) || pct <= 0) return;
    st.texts[index].box_width = Math.round(Math.max(1, Math.min(100, pct)) * 10) / 10;
    _overlayRenderCards(prefix);
    _overlayRenderStage(prefix);
    _overlayNotifyChange(prefix);
}

function overlayClearWatermark(prefix) {
    const st = _overlayState(prefix);
    st.watermark.image = null;
    _overlayUpdateWmPreview(prefix);
    _overlayRenderStage(prefix);
    _overlayNotifyChange(prefix);
    showNotification('Using the built-in logo', 'success');
}

async function overlayUploadWatermark(prefix, input) {
    const file = input && input.files && input.files[0];
    if (!file) return;
    const formData = new FormData();
    formData.append('file', file);
    try {
        const res = await fetch(`${API_BASE}/settings/watermark`, { method: 'POST', body: formData });
        if (!res.ok) {
            const err = await res.json().catch(() => ({}));
            throw new Error(err.detail || 'Upload failed');
        }
        const data = await res.json();
        const st = _overlayState(prefix);
        st.watermark.image = data.filename;
        const cb = document.getElementById(`${prefix}-overlay-wm-enabled`);
        if (cb && !cb.checked) {
            cb.checked = true;
            cb.dispatchEvent(new Event('change'));
        }
        _overlayUpdateWmPreview(prefix);
        _overlayRenderStage(prefix);
        _overlayNotifyChange(prefix);
        showNotification('Watermark image uploaded', 'success');
    } catch (e) {
        showNotification(e.message || 'Upload failed', 'error');
    } finally {
        input.value = '';
    }
}

// ─── HTML generator ───

/**
 * Generate overlay widget HTML for a container.
 * @param {string} prefix - Unique prefix for element IDs ("build", "create-ab", "edit-ab")
 * @param {object} opts   - { label, showTarget }
 */
function generateOverlayHTML(prefix, opts = {}) {
    const label = opts.label || 'Add Text Overlay';
    const showTarget = opts.showTarget || false;
    const hintText = showTarget
        ? 'Choose where the overlay is rendered'
        : 'Burn the overlay into this build';

    const targetHtml = showTarget ? `
            <label class="overlay-target-control">
                <span class="overlay-target-label">Render into</span>
                <select id="${prefix}-overlay-target" class="form-control overlay-target-select">
                    <option value="timelapse">Timelapse build (burn during rendering)</option>
                    <option value="snapshots">Snapshots (burn into the captures)</option>
                    <option value="both">Both (keep clean + burned copies)</option>
                </select>
            </label>` : '';

    return `
        <div class="form-group" style="margin-top: 0.5rem;">
            <div style="display: flex; align-items: center; gap: 0.75rem; flex-wrap: wrap;">
                <label style="display:flex; align-items:center; gap:0.5rem; margin:0; cursor:pointer;">
                    <input type="checkbox" id="${prefix}-overlay-enabled">
                    <span>${label}</span>
                </label>
                <small style="color: var(--text-secondary); font-weight: normal; font-size: 0.75rem;">${hintText}</small>
                ${targetHtml}
            </div>
        </div>
        <div id="${prefix}-overlay-fields" class="toggle-fields disabled">
            <div class="overlay-editor">
                <div class="overlay-editor-preview">
                    <div id="${prefix}-overlay-stage" class="overlay-stage">
                        <img id="${prefix}-overlay-base" class="overlay-base" alt="" draggable="false">
                        <div id="${prefix}-overlay-placeholder" class="overlay-placeholder">No preview</div>
                        <div id="${prefix}-overlay-layer" class="overlay-layer"></div>
                    </div>
                    <small class="overlay-stage-hint">
                        Drag items on the image to move them — positions are stored as percentages and fit any image size.
                    </small>
                </div>
                <div class="overlay-editor-controls">
                    <div class="overlay-controls-header">
                        <strong>Text elements</strong>
                        <button type="button" class="btn btn-sm btn-secondary" onclick="overlayAddText('${prefix}')">+ Add text</button>
                    </div>
                    <div id="${prefix}-overlay-cards" class="overlay-cards"></div>
                    <div class="overlay-watermark-settings">
                        <label style="display:flex; align-items:center; gap:0.35rem; font-size:0.85rem; cursor:pointer; margin:0;">
                            <input type="checkbox" id="${prefix}-overlay-wm-enabled"> Watermark / logo
                        </label>
                        <div id="${prefix}-overlay-wm-fields" class="toggle-fields disabled" style="margin-top:0.4rem;">
                            <div style="display:flex; align-items:center; gap:0.5rem; flex-wrap:wrap;">
                                <img id="${prefix}-overlay-wm-preview" alt="" style="height:26px; max-width:60px; background:rgba(127,127,127,0.15); border-radius:4px; padding:2px;">
                                <label class="btn btn-sm btn-secondary" style="margin:0; cursor:pointer; font-size:0.75rem;">Upload image
                                    <input type="file" id="${prefix}-overlay-wm-file" accept="image/png,image/jpeg,image/webp" style="display:none;">
                                </label>
                                <button type="button" class="btn btn-sm btn-secondary" style="font-size:0.75rem;" onclick="overlayClearWatermark('${prefix}')">Use built-in logo</button>
                            </div>
                            <div style="display:flex; gap:0.5rem; align-items:center; margin-top:0.35rem; flex-wrap:wrap;">
                                <span style="font-size:0.75rem; color:var(--text-secondary);">Size</span>
                                <input type="range" id="${prefix}-overlay-wm-size" min="2" max="60" value="8" style="flex:0 0 90px; height:14px;">
                                <span style="font-size:0.75rem; color:var(--text-secondary);">Opacity</span>
                                <input type="range" id="${prefix}-overlay-wm-opacity" min="5" max="100" value="70" style="flex:0 0 90px; height:14px;">
                            </div>
                        </div>
                    </div>
                    <small style="color: var(--text-secondary); font-size:0.6rem;">${renderDocLink('Variable reference')}</small>
                </div>
            </div>
        </div>`;
}

function openOverlayLightbox(imgEl) {
    if (!imgEl || !imgEl.src) return;
    const lb = document.createElement('div');
    lb.className = 'overlay-lightbox';
    lb.innerHTML = `<img src="${imgEl.src}" alt="Preview">`;
    lb.addEventListener('click', () => lb.remove());
    document.body.appendChild(lb);
}

// ─── Rendering ───

function _overlayRenderCards(prefix) {
    const st = _overlayState(prefix);
    const container = document.getElementById(`${prefix}-overlay-cards`);
    if (!container) return;
    const fonts = _overlayFontsCache.length ? _overlayFontsCache : [{ name: 'DejaVu Sans' }];
    const fontOpts = fonts.map(f => `<option value="${escapeAttr(f.name)}">${escapeHtml(f.name)}</option>`).join('');

    container.innerHTML = st.texts.map((el, i) => `
        <div class="overlay-card" data-card-idx="${i}" style="border:1px solid var(--border-color); border-radius:6px; padding:0.5rem 0.5rem 0.45rem; margin-bottom:0.4rem;">
            <div style="display:flex; gap:0.35rem; align-items:flex-start;">
                <textarea class="form-control" rows="2" style="flex:1; font-size:0.8rem; resize:vertical; min-height:44px;" placeholder="{job_name} — Enter for a new line" title="Enter adds a new line" oninput="overlaySetText('${prefix}', ${i}, this.value)">${escapeHtml(el.text)}</textarea>
                <button type="button" class="btn-icon" style="padding:0.15rem 0.4rem;" title="Remove text" onclick="overlayRemoveText('${prefix}', ${i})">✕</button>
            </div>
            <div style="display:flex; gap:0.35rem; align-items:center; flex-wrap:wrap; margin-top:0.35rem;">
                <select class="form-control" style="flex:0 0 118px; font-size:0.75rem;" onchange="overlaySetProp('${prefix}', ${i}, 'font', this.value)">${fontOpts}</select>
                <input type="number" class="form-control" style="width:64px; font-size:0.75rem;" min="0.5" max="20" step="0.1" value="${el.font_size}" title="Size (% of image height, decimals allowed)" oninput="overlaySetProp('${prefix}', ${i}, 'font_size', parseFloat(this.value) || 5)">
                <label style="display:flex; align-items:center; gap:0.25rem; font-size:0.75rem; cursor:pointer;"><input type="checkbox" ${el.bold ? 'checked' : ''} onchange="overlaySetProp('${prefix}', ${i}, 'bold', this.checked)">Bold</label>
                <input type="color" value="${escapeAttr(el.color)}" title="Text color" style="width:22px; height:22px; border:none; padding:0; border-radius:50%; background:none; cursor:pointer;" oninput="overlaySetProp('${prefix}', ${i}, 'color', this.value)">
                <input type="range" min="0" max="100" value="${Math.round((el.color_opacity ?? 1) * 100)}" title="Text opacity" style="flex:1; height:12px;" oninput="overlaySetProp('${prefix}', ${i}, 'color_opacity', parseInt(this.value) / 100)">
            </div>
            <div style="display:flex; gap:0.35rem; align-items:center; flex-wrap:wrap; margin-top:0.3rem;">
                <label style="display:flex; align-items:center; gap:0.25rem; font-size:0.75rem; cursor:pointer;"><input type="checkbox" ${el.background ? 'checked' : ''} onchange="overlaySetProp('${prefix}', ${i}, 'background', this.checked)">Background</label>
                <input type="color" value="${escapeAttr(el.background_color)}" title="Background color" style="width:22px; height:22px; border:none; padding:0; border-radius:50%; background:none; cursor:pointer;" oninput="overlaySetProp('${prefix}', ${i}, 'background_color', this.value)">
                <input type="range" min="0" max="100" value="${Math.round((el.background_opacity ?? 0.5) * 100)}" title="Background opacity" style="flex:1; height:12px;" oninput="overlaySetProp('${prefix}', ${i}, 'background_opacity', parseInt(this.value) / 100)">
            </div>
            <div style="display:flex; gap:0.35rem; align-items:center; flex-wrap:wrap; margin-top:0.3rem;" title="Fixed box width keeps the box size and position constant when variable values change length (e.g. wind NW to NNW); text shrinks to fit if needed">
                <label style="display:flex; align-items:center; gap:0.25rem; font-size:0.75rem; cursor:pointer;"><input type="checkbox" ${el.box_width != null ? 'checked' : ''} onchange="overlayToggleFixedBox('${prefix}', ${i}, this.checked)">Fixed width</label>
                <input type="number" class="form-control" style="width:64px; font-size:0.75rem;" min="1" max="100" step="0.5" value="${escapeAttr(el.box_width != null ? el.box_width : 30)}" title="Box width (% of image width)" ${el.box_width != null ? '' : 'disabled'} onchange="overlaySetBoxWidth('${prefix}', ${i}, this.value)">
                <span style="font-size:0.7rem; color:var(--text-secondary);">% width</span>
                <select class="form-control" style="flex:0 0 92px; font-size:0.75rem;" title="Text alignment inside the fixed box" ${el.box_width != null ? '' : 'disabled'} onchange="overlaySetProp('${prefix}', ${i}, 'text_align', this.value)">
                    <option value="left" ${el.text_align === 'left' ? 'selected' : ''}>Left</option>
                    <option value="center" ${el.text_align !== 'left' && el.text_align !== 'right' ? 'selected' : ''}>Center</option>
                    <option value="right" ${el.text_align === 'right' ? 'selected' : ''}>Right</option>
                </select>
            </div>
        </div>`).join('') || '<small style="color:var(--text-secondary);">No text elements yet.</small>';

    // Keep each card's font select on the element's actual font
    container.querySelectorAll('.overlay-card').forEach((card, i) => {
        const sel = card.querySelector('select');
        if (sel && st.texts[i]) sel.value = st.texts[i].font || 'DejaVu Sans';
    });
}

// Server-rendered text previews, keyed by the element object. The editor
// displays PIL-rendered PNGs (the same pixels a capture gets) instead of
// trying to reproduce the backend font with CSS.
const _overlayTextPreviewCache = new WeakMap();

/** Natural pixel size of the stage background (the capture), plus the CSS
 * scale that maps it onto the stage. Falls back to the placeholder box when
 * no image is loaded yet. */
function _overlayStageSize(prefix) {
    const stage = document.getElementById(`${prefix}-overlay-stage`);
    const base = document.getElementById(`${prefix}-overlay-base`);
    if (!stage || !stage.clientWidth) return null;
    const naturalW = (base && base.naturalWidth) || 0;
    const naturalH = (base && base.naturalHeight) || 0;
    const width = naturalW || stage.clientWidth;
    const height = naturalH || stage.clientHeight;
    if (!width || !height) return null;
    return { width, height, scale: stage.clientWidth / width };
}

function _overlayCleanTextEl(el) {
    return {
        text: el.text,
        font: el.font,
        font_size: el.font_size,
        bold: !!el.bold,
        color: el.color,
        color_opacity: el.color_opacity,
        background: !!el.background,
        background_color: el.background_color,
        background_opacity: el.background_opacity,
        box_width: el.box_width ?? null,
        text_align: el.text_align || 'center',
    };
}

function _overlaySetPreviewImage(prefix, item, url) {
    item.onload = () => {
        item.style.visibility = 'visible';
        _overlayPositionStage(prefix);
    };
    item.onerror = () => { item.style.visibility = 'hidden'; };
    item.src = url;
}

/** Fetch (or reuse) the backend-rendered PNG for one text element. */
function _overlayFetchTextPreview(prefix, item, el, jobName, imageHeight, imageWidth) {
    const st = _overlayState(prefix);
    const height = Math.max(1, Math.round(imageHeight));
    const width = Math.max(1, Math.round(imageWidth));
    const location = _overlayLocation(prefix);
    const key = JSON.stringify({
        ..._overlayCleanTextEl(el),
        capture_id: st.captureId || null,
        job_name: jobName,
        image_height: height,
        image_width: width,
        ...location,
    });

    let entry = _overlayTextPreviewCache.get(el);
    if (!entry) {
        entry = {};
        _overlayTextPreviewCache.set(el, entry);
    }

    if (entry.key === key && entry.url) {
        _overlaySetPreviewImage(prefix, item, entry.url);
        return;
    }

    // Keep showing the previous render while the new one is generated.
    if (entry.url) _overlaySetPreviewImage(prefix, item, entry.url);
    const token = (entry.token || 0) + 1;
    entry.token = token;

    fetch(`${API_BASE}/videos/text-overlay-element-preview`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
            element: _overlayCleanTextEl(el),
            capture_id: st.captureId || null,
            job_name: jobName,
            image_height: height,
            image_width: width,
            ...location,
        }),
    }).then(async (res) => {
        if (res.status === 401) {
            handleSessionExpired();
            throw new Error('Session expired');
        }
        if (res.status === 204) return null;
        if (!res.ok) throw new Error(`Preview failed: ${res.status}`);
        return res.blob();
    }).then((blob) => {
        if (entry.token !== token) return;
        if (!blob) {
            item.style.visibility = 'hidden';
            return;
        }
        const url = URL.createObjectURL(blob);
        const oldUrl = entry.url;
        entry.key = key;
        entry.url = url;
        _overlaySetPreviewImage(prefix, item, url);
        if (oldUrl) setTimeout(() => URL.revokeObjectURL(oldUrl), 1000);
    }).catch((err) => {
        if (entry.token !== token) return;
        console.error('Overlay text preview failed:', err);
        if (!entry.url) item.style.visibility = 'hidden';
    });
}

function _overlayRenderStage(prefix) {
    const st = _overlayState(prefix);
    const layer = document.getElementById(`${prefix}-overlay-layer`);
    if (!layer) return;

    const size = _overlayStageSize(prefix);
    const imageHeight = size ? size.height : 0;
    const jobName = _overlaySampleJobName(prefix);

    let html = '';
    st.texts.forEach((el, i) => {
        const baseStyle = 'position:absolute; left:0; top:0; cursor:move; user-select:none;';
        if (!String(el.text || '').trim()) {
            // Empty elements still need a draggable hit area in the editor.
            html += `<div data-ov-item="text" data-ov-index="${i}" data-ov-placeholder="1" title="Drag to move" style="${baseStyle} white-space:pre; font-family:sans-serif; color:rgba(255,255,255,0.6); border:1px dashed rgba(255,255,255,0.5); padding:2px 4px;">Text</div>`;
        } else {
            html += `<img data-ov-item="text" data-ov-index="${i}" alt="" draggable="false" title="Drag to move" style="${baseStyle} display:block; max-width:none; height:auto; visibility:hidden;">`;
        }
    });
    const wm = st.watermark || {};
    if (wm.enabled) {
        const src = wm.image
            ? `${API_BASE}/settings/watermark/${encodeURIComponent(wm.image)}`
            : '/static/img/logo.png';
        html += `<img data-ov-item="wm" src="${src}" alt="" draggable="false" title="Drag to move"
            style="position:absolute; left:0; top:0; width:${wm.size || 8}%; opacity:${wm.opacity ?? 0.7}; cursor:move; user-select:none;">`;
    }
    layer.innerHTML = html;

    layer.querySelectorAll('[data-ov-item="wm"]').forEach(img => {
        img.addEventListener('load', () => _overlayPositionStage(prefix));
    });
    layer.querySelectorAll('img[data-ov-item="text"]').forEach(item => {
        const el = st.texts[parseInt(item.dataset.ovIndex, 10)];
        if (el && size && imageHeight) {
            _overlayFetchTextPreview(prefix, item, el, jobName, imageHeight, size.width);
        }
    });
    _overlayPositionStage(prefix);
}

function _overlayPositionStage(prefix) {
    const stage = document.getElementById(`${prefix}-overlay-stage`);
    const layer = document.getElementById(`${prefix}-overlay-layer`);
    if (!stage || !layer) return;
    const size = _overlayStageSize(prefix);
    if (!size) return;

    // Lay the overlay out at the capture's native pixel size, then scale the
    // whole layer down with the image. Font sizes therefore use the backend's
    // integer pixel size and tiny 1% previews never hit browser font limits.
    layer.style.width = size.width + 'px';
    layer.style.height = size.height + 'px';
    layer.style.transformOrigin = '0 0';
    layer.style.transform = `scale(${size.scale})`;

    const st = _overlayState(prefix);
    layer.querySelectorAll('[data-ov-item]').forEach(item => {
        const kind = item.dataset.ovItem;
        const el = kind === 'wm' ? st.watermark : st.texts[parseInt(item.dataset.ovIndex, 10)];
        if (!el) return;
        if (kind === 'text' && item.dataset.ovPlaceholder === '1') {
            const fs = Math.max(1, Math.round(size.height * (el.font_size || 5) / 100));
            item.style.fontSize = fs + 'px';
        }
        const geo = _overlayGeometry(el);
        // Backend text layers are one pixel larger than the nominal box (PIL
        // rectangles include the end pixel); positioning uses the nominal size,
        // exactly like _draw_text_element does.
        const nominal = kind === 'text' && item.dataset.ovPlaceholder !== '1';
        const boxW = Math.max(1, item.offsetWidth - (nominal ? 1 : 0));
        const boxH = Math.max(1, item.offsetHeight - (nominal ? 1 : 0));
        if (!item.offsetWidth || !item.offsetHeight) return;
        let px = size.width * geo.x / 100;
        if (geo.h === 'center') px -= boxW / 2; else if (geo.h === 'right') px -= boxW;
        let py = size.height * geo.y / 100;
        if (geo.v === 'middle') py -= boxH / 2; else if (geo.v === 'bottom') py -= boxH;
        px = Math.max(0, Math.min(px, size.width - boxW));
        py = Math.max(0, Math.min(py, size.height - boxH));
        px = Math.round(px);
        py = Math.round(py);
        item.style.left = px + 'px';
        item.style.top = py + 'px';
        item._ovLeftPct = px / size.width * 100;
        item._ovTopPct = py / size.height * 100;
    });
}

function _overlayUpdateWmPreview(prefix) {
    const st = _overlayState(prefix);
    const img = document.getElementById(`${prefix}-overlay-wm-preview`);
    if (!img) return;
    img.src = st.watermark.image
        ? `${API_BASE}/settings/watermark/${encodeURIComponent(st.watermark.image)}`
        : '/static/img/logo.png';
    img.title = st.watermark.image ? 'Custom watermark' : 'Built-in logo';
}

function _overlaySetBase(prefix, url, opts = {}) {
    const st = _overlayState(prefix);
    st.baseUrl = url || null;
    st.captureId = opts.captureId ?? null;
    const img = document.getElementById(`${prefix}-overlay-base`);
    const placeholder = document.getElementById(`${prefix}-overlay-placeholder`);
    if (!img) return;
    if (url) {
        img.onload = () => {
            img.style.display = 'block';
            if (placeholder) placeholder.style.display = 'none';
            // Re-render (not just reposition): the element previews need the
            // capture's native height for their font-size calculation.
            _overlayRenderStage(prefix);
        };
        img.onerror = () => {
            img.style.display = 'none';
            if (placeholder) {
                placeholder.innerHTML = '<div style="font-size:0.8rem; color:var(--text-secondary);">Preview image unavailable</div>';
                placeholder.style.display = 'flex';
            }
        };
        img.src = url;
        img.style.display = 'block';
        if (placeholder) placeholder.style.display = 'none';
        _overlayRenderStage(prefix);
    } else {
        img.removeAttribute('src');
        img.style.display = 'none';
        if (placeholder) placeholder.style.display = 'flex';
        _overlayRenderStage(prefix);
    }
}

// ─── Initialization ───

function _overlayMountDrag(prefix) {
    const layer = document.getElementById(`${prefix}-overlay-layer`);
    const stage = document.getElementById(`${prefix}-overlay-stage`);
    if (!layer || !stage || layer._ovDragMounted) return;
    layer._ovDragMounted = true;

    if (window.ResizeObserver && !stage._ovResizeObserver) {
        stage._ovResizeObserver = new ResizeObserver(() => _overlayPositionStage(prefix));
        stage._ovResizeObserver.observe(stage);
    }

    layer.addEventListener('pointerdown', (e) => {
        const item = e.target.closest('[data-ov-item]');
        if (!item) return;
        e.preventDefault();
        const st = _overlayState(prefix);
        const kind = item.dataset.ovItem;
        const index = parseInt(item.dataset.ovIndex || '0', 10);
        const rect = stage.getBoundingClientRect();
        if (!rect.width || !rect.height) return;
        const startLeft = item._ovLeftPct ?? 0;
        const startTop = item._ovTopPct ?? 0;
        const startX = e.clientX;
        const startY = e.clientY;
        let moved = false;

        const onMove = (ev) => {
            const target = kind === 'wm' ? st.watermark : st.texts[index];
            if (!target) return;
            target.x = Math.max(0, Math.min(100, startLeft + (ev.clientX - startX) / rect.width * 100));
            target.y = Math.max(0, Math.min(100, startTop + (ev.clientY - startY) / rect.height * 100));
            target.h_align = 'left';
            target.v_align = 'top';
            moved = true;
            _overlayPositionStage(prefix);
        };
        const onUp = () => {
            document.removeEventListener('pointermove', onMove);
            document.removeEventListener('pointerup', onUp);
            if (moved) _overlayNotifyChange(prefix);
        };
        document.addEventListener('pointermove', onMove);
        document.addEventListener('pointerup', onUp);
    });

    if (!window._overlayResizeBound) {
        window._overlayResizeBound = true;
        window.addEventListener('resize', () => {
            Object.keys(_overlayStates).forEach(p => _overlayPositionStage(p));
        });
    }
}

function initOverlayWidget(prefix, opts = {}) {
    const st = _overlayState(prefix);
    st.onChange = opts.onChange || null;

    // Before the first capture, weather and sun previews follow the location
    // currently typed into the create/edit form.
    _overlayLocationInputIds(prefix).forEach(id => {
        const input = document.getElementById(id);
        if (input && !input._overlayLocationWired) {
            input._overlayLocationWired = true;
            input.addEventListener('input', () => _overlayRenderStage(prefix));
        }
    });

    const cb = document.getElementById(`${prefix}-overlay-enabled`);
    const fields = document.getElementById(`${prefix}-overlay-fields`);
    if (!cb || !fields) return;

    cb.addEventListener('change', () => {
        if (cb.checked) {
            fields.classList.remove('disabled');
            if (!_overlayFontsLoaded) loadOverlayFonts();
            _overlayRenderStage(prefix);
        } else {
            fields.classList.add('disabled');
        }
        if (opts.onToggle) opts.onToggle(cb.checked);
        _overlayNotifyChange(prefix);
    });

    const target = document.getElementById(`${prefix}-overlay-target`);
    if (target) target.addEventListener('change', () => _overlayNotifyChange(prefix));

    const wmCb = document.getElementById(`${prefix}-overlay-wm-enabled`);
    if (wmCb) {
        wmCb.addEventListener('change', () => {
            st.watermark.enabled = wmCb.checked;
            const wmFields = document.getElementById(`${prefix}-overlay-wm-fields`);
            if (wmFields) wmFields.classList.toggle('disabled', !wmCb.checked);
            _overlayRenderStage(prefix);
            _overlayNotifyChange(prefix);
        });
    }
    const wmSize = document.getElementById(`${prefix}-overlay-wm-size`);
    if (wmSize) {
        wmSize.addEventListener('input', () => {
            st.watermark.size = parseInt(wmSize.value) || 8;
            _overlayRenderStage(prefix);
            _overlayNotifyChange(prefix);
        });
    }
    const wmOpacity = document.getElementById(`${prefix}-overlay-wm-opacity`);
    if (wmOpacity) {
        wmOpacity.addEventListener('input', () => {
            st.watermark.opacity = (parseInt(wmOpacity.value) || 70) / 100;
            _overlayRenderStage(prefix);
            _overlayNotifyChange(prefix);
        });
    }
    const wmFile = document.getElementById(`${prefix}-overlay-wm-file`);
    if (wmFile) wmFile.addEventListener('change', () => overlayUploadWatermark(prefix, wmFile));

    _overlayMountDrag(prefix);
    _overlayRenderCards(prefix);
    _overlayUpdateWmPreview(prefix);
}

function readOverlayConfig(prefix) {
    const cb = document.getElementById(`${prefix}-overlay-enabled`);
    if (!cb || !cb.checked) return null;
    const st = _overlayState(prefix);
    const texts = st.texts
        .filter(el => String(el.text || '').trim())
        .map(el => ({ ...el }));
    const wmEnabled = !!document.getElementById(`${prefix}-overlay-wm-enabled`)?.checked;
    if (!texts.length && !wmEnabled) return null;

    const target = document.getElementById(`${prefix}-overlay-target`);
    return {
        enabled: true,
        texts,
        watermark: { ...st.watermark, enabled: wmEnabled },
        ...(target ? { target: target.value } : {}),
    };
}

function writeOverlayConfig(prefix, config) {
    const source = config || {};
    const normalized = _normalizeOverlayConfig(source);
    const st = _overlayState(prefix);
    st.texts = normalized.texts;
    st.watermark = normalized.watermark;

    const cb = document.getElementById(`${prefix}-overlay-enabled`);
    if (cb) cb.checked = !!source.enabled;
    const fields = document.getElementById(`${prefix}-overlay-fields`);
    if (fields) fields.classList.toggle('disabled', !(cb && cb.checked));

    const target = document.getElementById(`${prefix}-overlay-target`);
    if (target && source.target) target.value = source.target;

    const wmCb = document.getElementById(`${prefix}-overlay-wm-enabled`);
    if (wmCb) wmCb.checked = !!st.watermark.enabled;
    const wmFields = document.getElementById(`${prefix}-overlay-wm-fields`);
    if (wmFields) wmFields.classList.toggle('disabled', !st.watermark.enabled);
    const wmSize = document.getElementById(`${prefix}-overlay-wm-size`);
    if (wmSize) wmSize.value = st.watermark.size || 8;
    const wmOpacity = document.getElementById(`${prefix}-overlay-wm-opacity`);
    if (wmOpacity) wmOpacity.value = Math.round((st.watermark.opacity ?? 0.7) * 100);

    _overlayRenderCards(prefix);
    _overlayUpdateWmPreview(prefix);
    _overlayRenderStage(prefix);
}

/** Mount an overlay widget into a container element. */
function mountOverlayWidget(containerId, prefix, opts = {}) {
    const container = document.getElementById(containerId);
    if (!container) return;
    container.innerHTML = generateOverlayHTML(prefix, opts);
    initOverlayWidget(prefix, opts);
}

async function loadOverlayFonts() {
    try {
        _overlayFontsCache = await apiRequest('/videos/fonts');
        _overlayFontsLoaded = true;
        Object.keys(_overlayStates).forEach(p => _overlayRenderCards(p));
    } catch (e) {
        console.error('Failed to load fonts:', e);
    }
}

// ─── Per-context wiring (build dialog, create-job, edit-job) ───

function jobOverlayTarget(job) {
    try {
        const cfg = job.auto_build_text_overlay ? JSON.parse(job.auto_build_text_overlay) : null;
        if (cfg && cfg.enabled && (cfg.target === 'snapshots' || cfg.target === 'both')) {
            return cfg.target;
        }
    } catch (e) { /* ignore invalid config */ }
    return 'timelapse';
}

function initBuildOverlayForJob(job) {
    const target = jobOverlayTarget(job);
    if (target !== 'timelapse') {
        // The overlay is already (or also) baked into the snapshots — the
        // per-build overlay widget would double-stamp, so replace it with a
        // note explaining what this build will produce.
        const container = document.getElementById('build-overlay-container');
        if (container) {
            const message = target === 'both'
                ? 'This job bakes the text overlay into snapshot variants. The build will create two videos: one with the overlay and one without.'
                : 'The text overlay is already baked into this job\u2019s snapshots. The video will be rendered from them as-is.';
            container.innerHTML = `<div class="info-box" style="margin-top:0.5rem;">${message}</div>`;
        }
        return;
    }
    initBuildOverlay();
}

function initBuildOverlay() {
    mountOverlayWidget('build-overlay-container', 'build', {
        label: 'Add Text Overlay',
        onChange: () => scheduleVideoBuildEstimate(),
    });
    if (window._overlayPreviewCaptureId) {
        _overlaySetBase('build', `${API_BASE}/captures/${window._overlayPreviewCaptureId}/image`, {
            captureId: window._overlayPreviewCaptureId,
        });
    }
}

function resetOverlayPreview() {
    // Kept for compatibility with the surrounding modals: restores the outer
    // build-modal preview to the plain capture (it is no longer overlaid;
    // editing happens in the widget's own WYSIWYG stage).
    const img = document.getElementById('job-preview-img');
    if (img && img._originalSrc) img.src = img._originalSrc;
}

function initCreateJobOverlay() {
    mountOverlayWidget('create-ab-overlay-container', 'create-ab', {
        label: 'Add Text Overlay',
        showTarget: true,
        onToggle: (enabled) => {
            if (enabled && !_overlayState('create-ab').baseUrl) {
                fetchOverlayPreviewFromUrl('create-ab');
            }
        },
    });

    // Keep the WYSIWYG's {job_name} in sync with the typed job name
    const nameInput = document.getElementById('job_name');
    if (nameInput && !nameInput._overlayStageWired) {
        nameInput._overlayStageWired = true;
        nameInput.addEventListener('input', () => _overlayRenderStage('create-ab'));
    }
}

function initEditJobOverlay(job) {
    window._editOverlayJob = job;
    mountOverlayWidget('edit-ab-overlay-container', 'edit-ab', {
        label: 'Add Text Overlay',
        showTarget: true,
        onChange: () => {
            // Re-run the edit form's dirty-tracking (the snapshot includes the
            // full overlay config)
            const el = document.getElementById('edit-ab-overlay-enabled');
            if (el) el.dispatchEvent(new Event('input', { bubbles: true }));
        },
    });

    // Load existing config from the job
    if (job.auto_build_text_overlay) {
        try {
            const config = JSON.parse(job.auto_build_text_overlay);
            if (config) writeOverlayConfig('edit-ab', config);
        } catch (e) { /* ignore invalid config */ }
    }

    // Base image: the job's latest capture, else a frame from its URL
    loadOverlayPreviewImage('edit-ab', job);
}

async function loadOverlayPreviewImage(prefix, job) {
    const placeholder = document.getElementById(`${prefix}-overlay-placeholder`);
    if (placeholder) placeholder.innerHTML = '<div style="font-size:0.8rem; color:var(--text-secondary);">Loading preview…</div>';

    try {
        const capsData = await apiRequest('/captures/', { query: { job_id: job.id, page_size: 1, sort_order: 'desc' } });
        if (capsData.captures && capsData.captures.length > 0) {
            const cap = capsData.captures[0];
            _overlaySetBase(prefix, `${API_BASE}/captures/${cap.id}/image`, {
                captureId: cap.id,
            });
        } else {
            showOverlayPreviewPlaceholder(prefix, 'No captures yet', job.url);
        }
    } catch (e) {
        console.error('loadOverlayPreviewImage error:', e);
        showOverlayPreviewPlaceholder(prefix, 'Preview unavailable');
    }
}

function showOverlayPreviewPlaceholder(prefix, message, streamUrl) {
    const placeholder = document.getElementById(`${prefix}-overlay-placeholder`);
    const base = document.getElementById(`${prefix}-overlay-base`);
    if (!placeholder) return;
    if (base) base.style.display = 'none';
    const refreshBtn = streamUrl
        ? `<button type="button" class="btn btn-secondary" style="font-size:0.75rem; padding:0.3rem 0.6rem; margin-top:0.4rem;" onclick="fetchOverlayPreviewFromUrl('${prefix}')">
               Fetch Preview
           </button>`
        : '';
    placeholder.innerHTML = `
        <div style="text-align:center;">
            <svg width="32" height="32" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" style="opacity:0.4; margin-bottom:0.25rem;">
                <rect x="2" y="2" width="20" height="20" rx="2"/>
                <circle cx="8.5" cy="8.5" r="1.5"/>
                <path d="m21 15-5-5L5 21"/>
            </svg>
            <div style="font-size:0.8rem;">${message}</div>
            ${refreshBtn}
        </div>`;
    placeholder.style.display = 'flex';
}

async function fetchOverlayPreviewFromUrl(prefix) {
    // Determine URL source based on context
    let url;
    if (prefix === 'create-ab') {
        url = document.getElementById('job_url')?.value;
    } else if (prefix === 'edit-ab') {
        url = document.getElementById('edit_url')?.value;
    }
    if (!url) {
        showOverlayPreviewPlaceholder(prefix, 'Enter a stream URL first');
        return;
    }

    const placeholder = document.getElementById(`${prefix}-overlay-placeholder`);
    if (placeholder) placeholder.innerHTML = '<div style="font-size:0.8rem; color:var(--text-secondary);">Loading preview…</div>';

    try {
        const result = await apiRequest('/jobs/test-url', { method: 'POST', body: { url } });
        if (result.success && result.image_data) {
            _overlaySetBase(prefix, result.image_data, { captureId: null });
        } else {
            showOverlayPreviewPlaceholder(prefix, 'Could not fetch preview', url);
        }
    } catch (e) {
        showOverlayPreviewPlaceholder(prefix, 'Could not fetch preview', url);
    }
}

async function processVideo(event) {
    event.preventDefault();
    
    const useRange = document.getElementById('use_range').checked;
    
    let framerate = parseInt(document.getElementById('video_framerate').value);
    
    // Validate framerate
    if (!framerate || framerate < 1) {
        showNotification('Framerate must be at least 1 FPS', 'error');
        return;
    }

    // A target length overrides the FPS: fps = frames / target seconds
    const targetSeconds = parseInt(document.getElementById('video_target_seconds')?.value) || 0;
    if (targetSeconds > 0) {
        const count = window._lastRangeCount
            || parseInt(document.getElementById('video_framerate').getAttribute('data-capture-count'))
            || 0;
        if (count > 0) {
            framerate = Math.max(1, Math.min(240, Math.round(count / targetSeconds)));
        }
    }
    
    const formData = {
        job_id: parseInt(document.getElementById('process_job_id').value),
        name: document.getElementById('video_name').value,
        // Videos always keep the source aspect ratio; the backend renders in
        // the captures' native size and never distorts.
        resolution: 'native',
        framerate: framerate,
        encoder: document.getElementById('video_encoder')?.value || 'auto',
        quality: document.getElementById('video_quality').value,
        start_time: useRange ? datetimeLocalToISO(document.getElementById('video_start_datetime').value) : null,
        end_time: useRange ? datetimeLocalToISO(document.getElementById('video_end_datetime').value) : null,
        text_overlay: readOverlayConfig('build'),
        tag_ids: getSelectedTagIds('build-video-tags')
    };
    
    try {
        const video = await apiRequest('/videos/', { method: 'POST', body: formData });
        document.getElementById('process-video-modal').classList.remove('active');
        if (_modalHistoryDepth > 0) _modalHistoryDepth--;
        document.getElementById('process-video-form').reset();
        navigateTo(`/timelapses/${video.id}`);
        showNotification('Video processing started');
    } catch (error) {
        console.error('Failed to process video:', error);
        showNotification(`Failed to start processing: ${error.message || 'Unknown error'}`, 'error');
    }
}

// =============================================================================
// Timelapse editing: trim / retime and merge
// =============================================================================

function _dismissModalForNavigation(modalId) {
    const modal = document.getElementById(modalId);
    if (modal) modal.classList.remove('active');
    if (_modalHistoryDepth > 0) _modalHistoryDepth--;
}

function formatEditableDuration(seconds) {
    const value = Number(seconds);
    if (!Number.isFinite(value) || value <= 0) return '0s';
    if (value < 60) {
        return `${Math.round(value * 100) / 100}s`;
    }
    return formatDuration(value);
}

async function openEditVideoModal(videoId) {
    try {
        const [video] = await Promise.all([
            apiRequest(`/videos/${videoId}`),
            loadEncoderOptions()
        ]);
        if (video.status !== 'completed') {
            showNotification('Only completed timelapses can be edited', 'warning');
            return;
        }
        const duration = Number(video.duration_seconds) || 0;
        if (duration <= 0) {
            showNotification('Could not determine the video duration', 'error');
            return;
        }

        document.getElementById('edit_video_id').value = video.id;
        document.getElementById('edit_video_duration').value = duration;
        document.getElementById('edit-video-source-info').innerHTML =
            `<strong>${escapeHtml(video.name)}</strong> &middot; ${formatEditableDuration(duration)} &middot; ${escapeHtml(video.resolution || '')} &middot; ${video.framerate || 30} fps`;

        const baseName = `${video.name} (edited)`;
        document.getElementById('edit_video_name').value = baseName.slice(0, 200);
        document.getElementById('edit_video_speed').value = 1;
        document.getElementById('edit_video_start').value = 0;
        const endInput = document.getElementById('edit_video_end');
        endInput.value = Math.round(duration * 100) / 100;
        endInput.max = Math.round((duration + 0.5) * 100) / 100;
        document.getElementById('edit_video_quality').value =
            ['low', 'medium', 'high', 'maximum'].includes(video.quality) ? video.quality : 'high';

        const encSel = document.getElementById('edit_video_encoder');
        if (encSel) {
            const preferred = video.encoder || 'auto';
            encSel.value = [...encSel.options].some(o => o.value === preferred) ? preferred : 'auto';
        }

        document.getElementById('edit_video_delete_source').checked = false;
        renderTagPicker('edit-video-tags', (video.tags || []).map(t => t.id));
        updateEditOutputDuration();
        showModal('edit-video-modal');
    } catch (error) {
        console.error('Failed to open edit modal:', error);
        showNotification(error.message || 'Failed to load video', 'error');
    }
}

function updateEditOutputDuration() {
    const el = document.getElementById('edit-video-output-duration');
    if (!el) return;
    const start = parseFloat(document.getElementById('edit_video_start')?.value) || 0;
    const end = parseFloat(document.getElementById('edit_video_end')?.value) || 0;
    const speed = parseFloat(document.getElementById('edit_video_speed')?.value) || 1;
    const sourceDuration = parseFloat(document.getElementById('edit_video_duration')?.value) || 0;
    if (end <= start || speed <= 0) {
        el.textContent = '—';
        return;
    }
    const outputDuration = (end - start) / speed;
    let text = outputDuration < 60
        ? `${Math.round(outputDuration * 100) / 100}s`
        : formatDuration(outputDuration);
    text += ` (${speed}x)`;
    if (sourceDuration > 0 && end > sourceDuration + 0.5) {
        text += ' — exceeds source duration';
    }
    el.textContent = text;
}

async function submitVideoEdit(event) {
    event.preventDefault();
    const videoId = parseInt(document.getElementById('edit_video_id').value);
    const name = document.getElementById('edit_video_name').value.trim();
    const start = parseFloat(document.getElementById('edit_video_start').value);
    const end = parseFloat(document.getElementById('edit_video_end').value);
    const speed = parseFloat(document.getElementById('edit_video_speed').value);
    const duration = parseFloat(document.getElementById('edit_video_duration').value) || 0;

    if (!name) {
        showNotification('Please enter a name', 'error');
        return;
    }
    if (!Number.isFinite(start) || start < 0) {
        showNotification('Start time must be 0 or greater', 'error');
        return;
    }
    if (!Number.isFinite(end) || end <= start) {
        showNotification('End time must be after the start time', 'error');
        return;
    }
    if (duration > 0 && end > duration + 0.5) {
        showNotification(`End time exceeds the video duration (${formatEditableDuration(duration)})`, 'error');
        return;
    }
    if (!Number.isFinite(speed) || speed < 0.25 || speed > 8) {
        showNotification('Speed must be between 0.25x and 8x', 'error');
        return;
    }

    const btn = document.getElementById('edit-video-submit');
    if (btn) { btn.disabled = true; btn.textContent = 'Starting…'; }
    try {
        const result = await apiRequest(`/videos/${videoId}/edit`, {
            method: 'POST',
            body: {
                name,
                start_seconds: start,
                end_seconds: duration > 0 ? Math.min(end, duration) : end,
                speed,
                quality: document.getElementById('edit_video_quality').value,
                encoder: document.getElementById('edit_video_encoder')?.value || 'auto',
                delete_source: document.getElementById('edit_video_delete_source').checked,
                tag_ids: getSelectedTagIds('edit-video-tags')
            }
        });
        _dismissModalForNavigation('edit-video-modal');
        showNotification('Edit started');
        navigateTo(`/timelapses/${result.id}`);
    } catch (error) {
        console.error('Failed to edit video:', error);
        showNotification(error.message || 'Failed to start edit', 'error');
    } finally {
        if (btn) { btn.disabled = false; btn.textContent = 'Create Edited Timelapse'; }
    }
}

let _mergeVideoIds = [];

async function openMergeModal() {
    const selectedIds = [...videoSelection.selected];
    const completed = selectedIds
        .map(id => allVideos.find(v => v.id === id))
        .filter(v => v && v.status === 'completed');
    if (completed.length < 2) {
        showNotification('Select at least two completed timelapses to merge', 'warning');
        return;
    }
    if (completed.length < selectedIds.length) {
        showNotification('Skipping unfinished timelapses', 'warning');
    }
    _mergeVideoIds = completed.map(v => v.id);

    const first = completed[0];
    const defaultName = `${first.name} (merged)`;
    document.getElementById('merge_video_name').value = defaultName.slice(0, 200);
    document.getElementById('merge_video_quality').value = 'high';
    document.getElementById('merge_video_delete_sources').checked = false;
    const encSel = document.getElementById('merge_video_encoder');
    if (encSel) encSel.value = 'auto';

    renderMergeSourceList();
    renderTagPicker('merge-video-tags', []);
    loadEncoderOptions();
    showModal('merge-video-modal');
}

function renderMergeSourceList() {
    const list = document.getElementById('merge-video-list');
    if (!list) return;
    if (_mergeVideoIds.length === 0) {
        list.innerHTML = '<div style="color:var(--text-secondary);font-size:0.85rem;padding:0.5rem;">No timelapses selected</div>';
    } else {
        list.innerHTML = _mergeVideoIds.map((id, index) => {
            const v = allVideos.find(video => video.id === id);
            if (!v) return '';
            return `<div class="merge-source-row">
                <span class="merge-source-order">${index + 1}</span>
                <div class="merge-source-info">
                    <div class="merge-source-name">${escapeHtml(v.name)}</div>
                    <div class="merge-source-meta">${formatDuration(v.duration_seconds)} &middot; ${escapeHtml(v.resolution || '')} &middot; ${v.framerate || 30} fps</div>
                </div>
                <div class="merge-source-actions">
                    <button type="button" class="btn-icon" title="Move up" onclick="moveMergeSource(${index}, -1)" ${index === 0 ? 'disabled' : ''}>
                        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="18 15 12 9 6 15"/></svg>
                    </button>
                    <button type="button" class="btn-icon" title="Move down" onclick="moveMergeSource(${index}, 1)" ${index === _mergeVideoIds.length - 1 ? 'disabled' : ''}>
                        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="6 9 12 15 18 9"/></svg>
                    </button>
                    <button type="button" class="btn-icon" title="Remove" onclick="removeMergeSource(${index})" style="color:var(--danger-color);">
                        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>
                    </button>
                </div>
            </div>`;
        }).join('');
    }
    const submit = document.getElementById('merge-video-submit');
    if (submit) submit.disabled = _mergeVideoIds.length < 2;
}

function moveMergeSource(index, delta) {
    const target = index + delta;
    if (target < 0 || target >= _mergeVideoIds.length) return;
    const ids = [..._mergeVideoIds];
    [ids[index], ids[target]] = [ids[target], ids[index]];
    _mergeVideoIds = ids;
    renderMergeSourceList();
}

function removeMergeSource(index) {
    if (index < 0 || index >= _mergeVideoIds.length) return;
    _mergeVideoIds.splice(index, 1);
    renderMergeSourceList();
}

async function submitVideoMerge(event) {
    event.preventDefault();
    const ids = [..._mergeVideoIds];
    if (ids.length < 2) {
        showNotification('Select at least two timelapses to merge', 'warning');
        return;
    }
    const name = document.getElementById('merge_video_name').value.trim();
    if (!name) {
        showNotification('Please enter a name', 'error');
        return;
    }
    const btn = document.getElementById('merge-video-submit');
    if (btn) { btn.disabled = true; btn.textContent = 'Starting…'; }
    try {
        const result = await apiRequest('/videos/merge', {
            method: 'POST',
            body: {
                video_ids: ids,
                name,
                quality: document.getElementById('merge_video_quality').value,
                encoder: document.getElementById('merge_video_encoder')?.value || 'auto',
                delete_sources: document.getElementById('merge_video_delete_sources').checked,
                tag_ids: getSelectedTagIds('merge-video-tags')
            }
        });
        _dismissModalForNavigation('merge-video-modal');
        videoSelection.clear();
        showNotification('Merge started');
        navigateTo(`/timelapses/${result.id}`);
    } catch (error) {
        console.error('Failed to merge videos:', error);
        showNotification(error.message || 'Failed to start merge', 'error');
    } finally {
        if (btn) { btn.disabled = false; btn.textContent = 'Merge Timelapses'; }
    }
}

function navigateToJob(jobId) {
    navigateTo(`/jobs/${jobId}`);
}

// Modal management
let _modalHistoryDepth = 0;

function showModal(modalId) {
    const modal = document.getElementById(modalId);
    modal.classList.add('active');

    // Overlay widgets measure their WYSIWYG stage — re-flow once visible
    _overlayReflowAll();
    
    // Always scroll to top when opening any modal
    const modalContent = modal.querySelector('.modal-content');
    if (modalContent) {
        modalContent.scrollTop = 0;
    }
    
    // Push history state so back button can close modal
    _modalHistoryDepth++;
    history.pushState({ modal: true, depth: _modalHistoryDepth }, '');
}

let _closingFromPopstate = false;

function closeModal(modalId) {
    const wasActive = document.getElementById(modalId).classList.contains('active');
    document.getElementById(modalId).classList.remove('active');
    
    // Pop history entry if we pushed one and this isn't from popstate
    if (wasActive && _modalHistoryDepth > 0 && !_closingFromPopstate) {
        _modalHistoryDepth--;
        history.back();
    }
    
    // Clear form when closing create job modal
    if (modalId === 'create-job-modal') {
        document.getElementById('create-job-form').reset();
        document.getElementById('test-result').innerHTML = '';
        // Reset datetime to now for next time modal opens
        setDefaultStartTime();
    }
    
    // Clean up import staging session when closing import modal
    if (modalId === 'import-modal') {
        resetImportModal();
    }
    
    // Clean up video modal listeners to prevent memory leaks
    if (modalId === 'process-video-modal' && window._videoModalListeners) {
        const startInput = document.getElementById('video_start_datetime');
        const endInput = document.getElementById('video_end_datetime');
        
        [startInput, endInput].forEach(input => {
            if (input && window._videoModalListeners) {
                input.removeEventListener('change', window._videoModalListeners);
                input.removeEventListener('input', window._videoModalListeners);
            }
        });
        
        window._videoModalListeners = null;
        window.currentJobId = null;
        window.firstCaptureTime = null;
        window.lastCaptureTime = null;

        // Clean up overlay state
        resetOverlayPreview();
        const buildOverlayContainer = document.getElementById('build-overlay-container');
        if (buildOverlayContainer) buildOverlayContainer.innerHTML = '';
        window._overlayPreviewCaptureId = null;
        window._overlayJobName = null;
    }
}

// Close the topmost active modal on Escape key
document.addEventListener('keydown', function(e) {
    if (e.key === 'Escape') {
        // Close lightbox first if open
        const lightbox = document.querySelector('.overlay-lightbox');
        if (lightbox) {
            lightbox.remove();
            return;
        }
        
        // Check custom modals first (confirm dialog)
        const confirmModal = document.getElementById('confirm-modal');
        if (confirmModal && confirmModal.classList.contains('active')) {
            confirmModal.classList.remove('active');
            return;
        }
        
        // Close the last opened standard modal
        const modals = document.querySelectorAll('.modal.active');
        if (modals.length > 0) {
            const topModal = modals[modals.length - 1];
            closeModal(topModal.id);
        }
    }
});

// ── Directory Import ──────────────────────────────────────────────────────

// ── Import modal (redesigned) ──────────────────────────
let _importSessionId = null;
let _importAnalysis = null;
let _importBrowsePath = '/imports';
let _importSourcePath = null;

function showImportModal() {
    resetImportModal();
    showModal('import-modal');
    loadImportBrowse();
}

function resetImportModal() {
    // Clean up any active staging session on the server
    if (_importSessionId) {
        apiRequest(`/import/${_importSessionId}`, { method: 'DELETE' }).catch(() => {});
    }
    _importSessionId = null;
    _importAnalysis = null;
    _importSourcePath = null;
    document.getElementById('import-source-panels').style.display = 'flex';
    document.getElementById('import-staging-preview').style.display = 'none';
    document.getElementById('import-upload-progress').style.display = 'none';
    document.getElementById('import-folder-input').value = '';
    const fileInput = document.getElementById('import-file-input');
    if (fileInput) fileInput.value = '';
    document.getElementById('import-job-name').value = '';
    const metaBanner = document.getElementById('import-export-metadata');
    metaBanner.style.display = 'none';
    metaBanner.innerHTML = '';
    const execBtn = document.getElementById('import-execute-btn');
    execBtn.disabled = false;
    execBtn.textContent = 'Import';
}

// --- Upload handling ---
function handleImportDrop(e) {
    e.preventDefault();
    e.currentTarget.classList.remove('drag-over');
    
    // Use webkitGetAsEntry for recursive folder traversal
    const items = e.dataTransfer.items;
    if (!items || !items.length) return;
    
    const entries = [];
    for (let i = 0; i < items.length; i++) {
        const entry = items[i].webkitGetAsEntry ? items[i].webkitGetAsEntry() : null;
        if (entry) entries.push(entry);
    }
    
    if (entries.length === 0) {
        // Fallback for browsers without webkitGetAsEntry
        if (e.dataTransfer.files.length) handleImportFiles(e.dataTransfer.files);
        return;
    }
    
    // Capture root folder/file name for job name suggestion
    if (entries.length === 1 && entries[0].isDirectory) {
        _importSourcePath = '/upload/' + entries[0].name;
    } else {
        _importSourcePath = null;
    }
    
    // Recursively collect all files from entries
    collectFilesFromEntries(entries).then(files => {
        if (files.length) handleImportFiles(files);
        else showNotification('No supported files found', 'error');
    });
}

function collectFilesFromEntries(entries) {
    return new Promise(resolve => {
        const files = [];
        let pending = entries.length;
        if (pending === 0) { resolve(files); return; }
        
        function readEntry(entry) {
            if (entry.isFile) {
                entry.file(file => {
                    files.push(file);
                    if (--pending === 0) resolve(files);
                }, () => { if (--pending === 0) resolve(files); });
            } else if (entry.isDirectory) {
                const reader = entry.createReader();
                const readBatch = () => {
                    reader.readEntries(batch => {
                        if (batch.length === 0) {
                            if (--pending === 0) resolve(files);
                            return;
                        }
                        pending += batch.length;
                        batch.forEach(readEntry);
                        readBatch(); // Continue reading (batched at 100 entries)
                    }, () => { if (--pending === 0) resolve(files); });
                };
                readBatch();
            } else {
                if (--pending === 0) resolve(files);
            }
        }
        
        entries.forEach(readEntry);
    });
}

async function handleImportFiles(files) {
    if (!files || !files.length) return;

    const progressWrap = document.getElementById('import-upload-progress');
    const progressBar = document.getElementById('import-progress-bar');
    const progressText = document.getElementById('import-progress-text');
    progressWrap.style.display = 'block';
    progressBar.style.width = '0%';

    // Convert to array (may be FileList or Array)
    const fileArr = Array.from(files);
    const total = fileArr.length;
    progressText.textContent = `Uploading ${total} file(s)...`;

    try {
        let result;
        const CHUNK_SIZE = 50; // Upload in batches of 50 files
        
        if (total === 1) {
            const formData = new FormData();
            formData.append('file', fileArr[0]);
            result = await apiRequest('/import/upload', { method: 'POST', rawBody: formData });
        } else if (total <= CHUNK_SIZE) {
            const formData = new FormData();
            for (const f of fileArr) formData.append('files', f);
            result = await apiRequest('/import/upload-batch', { method: 'POST', rawBody: formData });
        } else {
            // Upload in chunks, reusing the same session
            let uploaded = 0;
            for (let i = 0; i < total; i += CHUNK_SIZE) {
                const chunk = fileArr.slice(i, i + CHUNK_SIZE);
                const formData = new FormData();
                for (const f of chunk) formData.append('files', f);
                
                if (result) {
                    // Subsequent chunks: append to existing session
                    formData.append('session_id', result.session_id);
                }
                result = await apiRequest('/import/upload-batch', { method: 'POST', rawBody: formData });
                
                uploaded += chunk.length;
                const pct = Math.round((uploaded / total) * 100);
                progressBar.style.width = `${pct}%`;
                progressText.textContent = `Uploading ${uploaded}/${total} files...`;
            }
        }

        progressBar.style.width = '100%';
        progressText.textContent = 'Upload complete. Analyzing...';
        _importSessionId = result.session_id;
        await analyzeAndShowPreview();
    } catch (error) {
        progressText.textContent = 'Upload failed';
        showNotification(error.message || 'Upload failed', 'error');
    }
}

// --- Server path browser ---
async function loadImportBrowse(path) {
    if (path) _importBrowsePath = path;
    
    try {
        const result = await apiRequest(`/import/browse?path=${encodeURIComponent(_importBrowsePath)}`);
        _importBrowsePath = result.path;
        document.getElementById('import-browse-path').textContent = _importBrowsePath;

        const list = document.getElementById('import-browse-list');
        const scanBtn = document.getElementById('import-scan-btn');
        
        if (!result.entries.length) {
            list.innerHTML = '<div style="padding:1rem;text-align:center;color:var(--text-secondary);font-size:0.85rem;">Empty directory</div>';
            scanBtn.disabled = true;
            return;
        }

        scanBtn.disabled = false;
        list.innerHTML = result.entries.map(e => {
            const icon = e.type === 'folder' ? '📁' :
                         e.type === 'image' ? '🖼️' :
                         e.type === 'video' ? '🎬' :
                         e.type === 'archive' ? '📦' : '📄';
            const sizeStr = e.type === 'folder' ? '' : formatBytes(e.size);
            const clickAction = e.type === 'folder'
                ? `loadImportBrowse('${escapeAttr(_importBrowsePath + '/' + e.name)}')`
                : '';
            return `<div class="import-browse-item" ${clickAction ? `onclick="${clickAction}"` : ''}>
                <span class="browse-icon">${icon}</span>
                <span class="browse-name">${escapeHtml(e.name)}</span>
                <span class="browse-size">${sizeStr}</span>
            </div>`;
        }).join('');
    } catch (error) {
        document.getElementById('import-browse-list').innerHTML =
            `<div style="padding:1rem;text-align:center;color:var(--danger);font-size:0.85rem;">${escapeHtml(error.message || 'Failed to browse')}</div>`;
        document.getElementById('import-scan-btn').disabled = true;
    }
}

function browseImportParent() {
    const parts = _importBrowsePath.split('/').filter(Boolean);
    if (parts.length <= 1) return; // Already at root
    parts.pop();
    loadImportBrowse('/' + parts.join('/'));
}

async function scanImportCurrentPath() {
    try {
        const result = await apiRequest('/import/scan', {
            method: 'POST',
            body: { path: _importBrowsePath }
        });
        _importSessionId = result.session_id;
        _importSourcePath = result.source_path || _importBrowsePath;
        await analyzeAndShowPreview();
    } catch (error) {
        showNotification(error.message || 'Scan failed', 'error');
    }
}

// --- Analysis & Preview ---
async function analyzeAndShowPreview() {
    if (!_importSessionId) return;

    try {
        _importAnalysis = await apiRequest(`/import/${_importSessionId}/analyze`);
        showImportPreview();
    } catch (error) {
        showNotification(error.message || 'Analysis failed', 'error');
    }
}

async function showImportPreview() {
    const a = _importAnalysis;
    if (!a) return;

    // Fetch jobs list for video linking dropdown
    let _importJobs = [];
    try {
        const resp = await apiRequest('/jobs/');
        _importJobs = resp.jobs || resp;
    } catch (e) { /* non-critical */ }

    // Hide source panels, show preview
    document.getElementById('import-source-panels').style.display = 'none';
    document.getElementById('import-staging-preview').style.display = 'block';

    // Export metadata banner
    const metaBanner = document.getElementById('import-export-metadata');
    if (a.export_metadata) {
        const m = a.export_metadata;
        const details = [];
        if (m.stream_type) details.push(`Type: ${m.stream_type}`);
        if (m.interval_seconds) details.push(`Interval: ${m.interval_seconds}s`);
        if (m.time_window_start && m.time_window_end && m.time_window_start !== m.time_window_end)
            details.push(`Window: ${m.time_window_start} - ${m.time_window_end}`);
        if (m.exported_at) details.push(`Exported: ${formatDateTimeNoSeconds(m.exported_at)}`);
        const tagHtml = m.tags && m.tags.length
            ? '<br>' + m.tags.map(t => `<span style="display:inline-block;padding:1px 8px;border-radius:10px;font-size:0.75rem;background:${escapeAttr(t.color)}22;color:${escapeAttr(t.color)};border:1px solid ${escapeAttr(t.color)}44;margin:2px 2px 0 0;">${escapeHtml(t.name)}</span>`).join('')
            : '';
        metaBanner.innerHTML = `
            <div class="info-box" style="margin-bottom:0.75rem;border-left:3px solid var(--primary);">
                <strong>Meteocam Export Detected</strong><br>
                <small style="color:var(--text-secondary);">
                    Original job: "${escapeHtml(m.name || 'Unknown')}"${details.length ? '<br>' + details.join(' · ') : ''}
                </small>${tagHtml}
            </div>
        `;
        metaBanner.style.display = 'block';
    } else {
        metaBanner.style.display = 'none';
        metaBanner.innerHTML = '';
    }

    // Images
    const imgSection = document.getElementById('import-preview-images');
    if (a.image_count > 0) {
        imgSection.style.display = 'block';
        document.getElementById('import-images-info').innerHTML = `
            <strong>${a.image_count.toLocaleString()} images</strong> · ${formatBytes(a.image_total_size)}<br>
            <small style="color:var(--text-secondary);">
                Range: ${formatDateTimeNoSeconds(a.image_first)} → ${formatDateTimeNoSeconds(a.image_last)}
            </small>
        `;
        // Pre-fill from export metadata, otherwise from folder name
        const nameInput = document.getElementById('import-job-name');
        if (!nameInput.value) {
            if (a.export_metadata && a.export_metadata.name) {
                nameInput.value = a.export_metadata.name;
            } else {
                const srcPath = _importSourcePath || _importBrowsePath || '';
                const parts = srcPath.split('/').filter(Boolean);
                const folderName = parts.length > 1 ? parts[parts.length - 1] : '';
                nameInput.value = folderName || 'Imported';
            }
        }
    } else {
        imgSection.style.display = 'none';
    }

    // Videos
    const vidSection = document.getElementById('import-preview-videos');
    if (a.video_count > 0) {
        vidSection.style.display = 'block';
        const dupes = a.video_duplicates || {};
        const dupeCount = Object.keys(dupes).length;
        const importableCount = a.video_count - dupeCount;
        document.getElementById('import-videos-list').innerHTML = `
            <div class="info-box" style="margin-bottom:0.75rem;">
                <strong>${importableCount} video(s)</strong> · ${formatBytes(a.video_total_size)}
                ${dupeCount ? `<br><small style="color:var(--warning-color);">${dupeCount} duplicate(s) will be skipped</small>` : ''}
            </div>
            ${a.videos.map(v => {
                const baseName = v.file_name.replace(/\.[^.]+$/, '');
                const dupe = dupes[v.file_name];
                const res = v.width && v.height ? `${v.width}×${v.height}` : '';
                const dur = v.duration ? formatDuration(v.duration) : '';
                const thumbUrl = v.has_thumbnail
                    ? `${API_BASE}/import/${_importSessionId}/thumbnail/${encodeURIComponent(v.file_name)}`
                    : '';
                if (dupe) {
                    const matchLabel = dupe.match_type === 'hash' ? 'Exact match' : 'Size + duration match';
                    return `<div class="import-video-card" data-filename="${escapeAttr(v.file_name)}" data-duplicate="true" style="opacity:0.5;pointer-events:none;">
                        ${thumbUrl
                            ? `<img src="${thumbUrl}" alt="" style="width:60px;height:44px;object-fit:cover;border-radius:4px;flex-shrink:0;">`
                            : '<span style="font-size:1.5rem;flex-shrink:0;">🎬</span>'}
                        <div class="video-meta" style="flex:1;min-width:0;">
                            <div style="font-size:0.85rem;padding:0.25rem 0;font-weight:500;">${escapeHtml(baseName)}</div>
                            <small>${[res, dur, formatBytes(v.file_size), v.codec].filter(Boolean).join(' · ')}</small>
                        </div>
                        <span class="duplicate-badge" title="${matchLabel}: '${escapeAttr(dupe.existing_name)}'">Duplicate</span>
                    </div>`;
                }
                return `<div class="import-video-card" data-filename="${escapeAttr(v.file_name)}">
                    ${thumbUrl
                        ? `<img src="${thumbUrl}" alt="" style="width:60px;height:44px;object-fit:cover;border-radius:4px;flex-shrink:0;">`
                        : '<span style="font-size:1.5rem;flex-shrink:0;">🎬</span>'}
                    <div class="video-meta" style="flex:1;min-width:0;">
                        <input type="text" class="form-control" value="${escapeAttr(baseName)}" data-file="${escapeAttr(v.file_name)}" style="font-size:0.85rem;padding:0.25rem 0.5rem;margin-bottom:0.25rem;">
                        <select class="form-control import-video-job" data-file="${escapeAttr(v.file_name)}" style="font-size:0.75rem;padding:0.15rem 0.3rem;margin-bottom:0.25rem;">
                            <option value="">No job (Imported)</option>
                            ${_importJobs.map(j => `<option value="${j.id}">${escapeHtml(j.name)}</option>`).join('')}
                        </select>
                        <small>${[res, dur, formatBytes(v.file_size), v.codec].filter(Boolean).join(' · ')}</small>
                    </div>
                    <button class="btn-icon" onclick="removeImportVideo(this)" title="Remove" style="flex-shrink:0;color:var(--danger);padding:0.25rem;">
                        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>
                    </button>
                </div>`;
            }).join('')}
        `;
    } else {
        vidSection.style.display = 'none';
    }

    // Errors
    const errSection = document.getElementById('import-preview-errors');
    if (a.error_count > 0) {
        errSection.style.display = 'block';
        document.getElementById('import-errors-info').innerHTML = `
            <strong>${a.error_count} skipped</strong><br>
            <small style="color:var(--text-secondary);">
                ${a.errors.slice(0, 5).map(e => `${escapeHtml(e.file_name)}: ${escapeHtml(e.reason)}`).join('<br>')}
                ${a.error_count > 5 ? `<br>...and ${a.error_count - 5} more` : ''}
            </small>
        `;
    } else {
        errSection.style.display = 'none';
    }

    // Disable execute if nothing importable
    const hasImages = a.image_count > 0;
    const hasVideos = document.querySelectorAll('.import-video-card:not([data-duplicate])').length > 0;
    document.getElementById('import-execute-btn').disabled = (!hasImages && !hasVideos);
}

function removeImportVideo(btn) {
    const card = btn.closest('.import-video-card');
    if (!card) return;
    card.remove();
    
    // Update video count display (exclude duplicates)
    const remaining = document.querySelectorAll('.import-video-card:not([data-duplicate])').length;
    const vidSection = document.getElementById('import-preview-videos');
    if (remaining === 0) {
        // Hide only if no duplicates either
        const dupeCards = document.querySelectorAll('.import-video-card[data-duplicate]').length;
        if (dupeCards === 0) vidSection.style.display = 'none';
        else {
            const infoBox = vidSection.querySelector('.info-box');
            if (infoBox) infoBox.innerHTML = `<strong>0 video(s)</strong>`;
        }
    } else {
        const infoBox = vidSection.querySelector('.info-box');
        if (infoBox) infoBox.innerHTML = `<strong>${remaining} video(s)</strong>`;
    }
    
    // Update execute button state
    const hasImages = _importAnalysis && _importAnalysis.image_count > 0;
    document.getElementById('import-execute-btn').disabled = (!hasImages && remaining === 0);
}

// --- Execute import ---
async function executeImport() {
    if (!_importSessionId || !_importAnalysis) return;

    const body = {};

    // Image config
    if (_importAnalysis.image_count > 0) {
        const jobName = document.getElementById('import-job-name').value.trim();
        if (!jobName) { showNotification('Enter a job name for images', 'error'); return; }
        body.image_job_name = jobName;
        // Include tags from export metadata if present
        if (_importAnalysis.export_metadata && _importAnalysis.export_metadata.tags) {
            body.image_tags = _importAnalysis.export_metadata.tags;
        }
    }

    // Video configs — only include remaining (non-removed) cards
    const videoCards = document.querySelectorAll('.import-video-card:not([data-duplicate]) input[data-file]');
    if (videoCards.length > 0) {
        body.videos = Array.from(videoCards).map(input => {
            const card = input.closest('.import-video-card');
            const jobSelect = card ? card.querySelector('select.import-video-job') : null;
            const config = {
                file_name: input.dataset.file,
                name: input.value.trim() || input.dataset.file.replace(/\.[^.]+$/, ''),
            };
            if (jobSelect && jobSelect.value) {
                config.job_id = parseInt(jobSelect.value);
            }
            return config;
        });
    }

    try {
        document.getElementById('import-execute-btn').disabled = true;
        document.getElementById('import-execute-btn').textContent = 'Importing...';

        const result = await apiRequest(`/import/${_importSessionId}/execute`, {
            method: 'POST',
            body
        });

        const parts = [];
        if (result.images) parts.push(`${result.images.imported_count} images as "${result.images.job_name}"`);
        if (result.videos && result.videos.length) parts.push(`${result.videos.length} video(s)`);
        
        closeModal('import-modal');
        _importSessionId = null; // Already cleaned by execute
        showNotification(`Imported ${parts.join(' and ')}`, 'success');
        refreshEventsSoon();
        loadJobs();
        loadVideos();
    } catch (error) {
        showNotification(error.message || 'Import failed', 'error');
        document.getElementById('import-execute-btn').disabled = false;
        document.getElementById('import-execute-btn').textContent = 'Import';
    }
}

let _savedNamingPattern = '';

async function loadNamingPattern() {
    try {
        const result = await apiRequest('/settings/naming-pattern');
        document.getElementById('default-naming-pattern').value = result.naming_pattern;
    } catch (e) {
        document.getElementById('default-naming-pattern').value = '{job_name}_{count}_{timestamp}';
    }
    _savedNamingPattern = document.getElementById('default-naming-pattern').value;
    updateSettingsNamingPreview();
}

async function saveNamingPattern() {
    const input = document.getElementById('default-naming-pattern');
    const pattern = input.value.trim();
    if (!pattern) {
        showNotification('Naming pattern must not be empty', 'error');
        return;
    }
    try {
        await apiRequest('/settings/naming-pattern', { method: 'PUT', body: { naming_pattern: pattern } });
        showNotification('Default naming pattern updated', 'success');
        _savedNamingPattern = pattern;
        updateSettingsNamingPreview();
    } catch (error) {
        showNotification(error.message || 'Failed to update naming pattern', 'error');
    }
}

function buildNamingExample(pattern, jobName) {
    const now = new Date();
    const pad = (n) => (n + '').padStart(2, '0');
    const ts = now.getFullYear() + pad(now.getMonth() + 1) + pad(now.getDate())
        + '_' + pad(now.getHours()) + pad(now.getMinutes()) + pad(now.getSeconds());
    const dateStr = now.getFullYear() + '-' + pad(now.getMonth() + 1) + '-' + pad(now.getDate());
    const timeStr = pad(now.getHours()) + ':' + pad(now.getMinutes()) + ':' + pad(now.getSeconds());
    return pattern
        .replace('{job_name}', jobName)
        .replace('{count}', '000001')
        .replace(/\{num(?::0?(\d+)d)?\}/, '000001')
        .replace('{timestamp}', ts)
        .replace('{date}', dateStr)
        .replace('{time}', timeStr)
        .replace('{datetime}', dateStr + ' ' + timeStr)
        .replace('{month}', pad(now.getMonth() + 1))
        .replace('{day}', pad(now.getDate()))
        .replace('{hour}', pad(now.getHours()))
        .replace('{minute}', pad(now.getMinutes()))
        .replace('{second}', pad(now.getSeconds()));
}

function showNamingValidation(previewEl, pattern) {
    if (!previewEl) return;
    const err = validateNamingPattern(pattern);
    if (err) {
        previewEl.innerHTML = `<span style="color:var(--danger,#ef4444);">${err}</span>`;
    }
}

function updateNamingPreview() {
    const pattern = document.getElementById('naming_pattern').value || '{job_name}_{count}_{timestamp}';
    const jobName = document.getElementById('job_name')?.value || 'MyJob';
    const el = document.getElementById('naming-preview');
    if (el) el.textContent = `Example: ${buildNamingExample(pattern, jobName)}.jpg`;
    showNamingValidation(el, document.getElementById('naming_pattern').value);
}

function updateSettingsNamingPreview() {
    const raw = document.getElementById('default-naming-pattern').value;
    const pattern = raw || '{job_name}_{count}_{timestamp}';
    const el = document.getElementById('settings-naming-preview');
    if (el) el.textContent = `Example: ${buildNamingExample(pattern, 'MyJob')}.jpg`;
    const err = validateNamingPattern(raw);
    if (err && el) el.innerHTML = `<span style="color:var(--danger,#ef4444);">${err}</span>`;
    const btn = document.getElementById('save-naming-pattern-btn');
    if (btn) btn.disabled = !!err || raw === _savedNamingPattern || !raw.trim();
}

async function showCreateJobModal() {
    // Reset the form to clear any previous values
    document.getElementById('create-job-form').reset();
    
    // Reset source type to network
    _createSourceType = 'network';
    setSourceType('network');
    
    // Clear test results and estimates
    document.getElementById('test-result').innerHTML = '';
    document.getElementById('device-test-result').innerHTML = '';
    document.getElementById('duration-estimate').innerHTML = '';
    
    // Set default datetime to now
    setDefaultStartTime();
    
    // Load default naming pattern from settings
    try {
        const resp = await apiRequest('/settings/naming-pattern');
        document.getElementById('naming_pattern').value = resp.naming_pattern || '{job_name}_{count}_{timestamp}';
    } catch {
        document.getElementById('naming_pattern').value = '{job_name}_{count}_{timestamp}';
    }
    updateNamingPreview();
    
    // Set initial min for end date
    updateEndDateMin();
    
    // Reset time window
    document.getElementById('time_window_enabled').checked = false;
    document.getElementById('time-window-fields').classList.add('disabled');
    
    // Reset auto-build
    document.getElementById('auto_build_enabled').checked = false;
    document.getElementById('auto-build-fields').classList.add('disabled');
    
    // Reset YouTube upload
    const ytEnabled = document.getElementById('youtube_upload_enabled');
    if (ytEnabled) {
        ytEnabled.checked = false;
        document.getElementById('youtube-fields').classList.add('disabled');
    }
    
    showModal('create-job-modal');
    
    // Render tag picker
    renderTagPicker('create-job-tags');
    
    // Trigger initial duration estimate with default values
    setTimeout(() => {
        updateDurationEstimate();
    }, 100);
}

async function exportJob(jobId, jobName) {
    try {
        const estimate = await apiRequest(`/jobs/${jobId}/export/estimate`);
        const totalSize = formatBytes(estimate.total_size);
        const details = [];
        if (estimate.capture_count > 0) details.push(`${estimate.capture_count} captures (${formatBytes(estimate.capture_size)})`);
        if (estimate.video_count > 0) details.push(`${estimate.video_count} video(s) (${formatBytes(estimate.video_size)})`);
        
        if (!details.length) {
            showNotification('No files to export for this job', 'error');
            return;
        }
        
        confirmAction(
            `Export "${jobName}"? ${details.join(', ')} — estimated ${totalSize}`,
            async () => {
                showNotification('Building export...', 'info');
                try {
                    const response = await fetch(`${API_BASE}/jobs/${jobId}/export`, {
                        method: 'POST',
                    });
                    if (!response.ok) {
                        const err = await response.json().catch(() => ({ detail: 'Export failed' }));
                        throw new Error(err.detail || 'Export failed');
                    }
                    const blob = await response.blob();
                    const url = URL.createObjectURL(blob);
                    const a = document.createElement('a');
                    a.href = url;
                    a.download = response.headers.get('content-disposition')?.match(/filename="(.+)"/)?.[1] || `${jobId}_export.zip`;
                    document.body.appendChild(a);
                    a.click();
                    a.remove();
                    URL.revokeObjectURL(url);
                    showNotification('Export downloaded', 'success');
                    refreshEventsSoon();
                } catch (error) {
                    showNotification(error.message || 'Export failed', 'error');
                }
            },
            { closeModalId: null }
        );
    } catch (error) {
        showNotification(error.message || 'Failed to estimate export', 'error');
    }
}

async function duplicateJob(jobId) {
    try {
        const job = await apiRequest(`/jobs/${jobId}`);
        
        // Open create modal and pre-fill with job data
        document.getElementById('create-job-form').reset();
        document.getElementById('test-result').innerHTML = '';
        document.getElementById('device-test-result').innerHTML = '';
        document.getElementById('duration-estimate').innerHTML = '';
        
        // Set source type based on job
        if (job.stream_type === 'device') {
            setSourceType('device');
            const deviceSelect = document.getElementById('device_path');
            deviceSelect.innerHTML = `<option value="${escapeAttr(job.url)}" selected>${escapeHtml(job.url)}</option>`;
            refreshDevices('device_path').then(() => {
                deviceSelect.value = job.url;
            });
        } else {
            setSourceType('network');
            document.getElementById('job_url').value = job.url;
            updateCreateSourceHints();
        }
        const dupSourceModeEl = document.getElementById('source_mode');
        if (dupSourceModeEl) dupSourceModeEl.value = job.source_mode || 'auto';
        document.getElementById('warning_threshold').value = job.warning_threshold || 3;
        
        // Pre-fill fields from source job
        document.getElementById('job_name').value = `${job.name} (Copy)`;
        document.getElementById('interval_seconds').value = job.interval_seconds;
        document.getElementById('framerate').value = job.framerate || 30;
        document.getElementById('naming_pattern').value = job.naming_pattern || '{job_name}_{count}_{timestamp}';
        document.getElementById('capture_quality').value = job.capture_quality || 'maximum';
        // Populate resolution dropdown from source dimensions before setting value
        if (job.source_width && job.source_height) {
            const options = _generateResolutionOptions(job.source_width, job.source_height, job.capture_resolution || 'native');
            _populateResolutionDropdown('capture_resolution', options, job.capture_resolution || 'native');
            _nativeDimensions['capture_resolution'] = { w: job.source_width, h: job.source_height };
        } else {
            document.getElementById('capture_resolution').value = job.capture_resolution || 'native';
        }
        updateNamingPreview();
        
        // Set start to now
        setDefaultStartTime();
        
        // Copy end date if it exists
        if (job.end_datetime) {
            document.getElementById('end_datetime').value = isoToDatetimeLocal(job.end_datetime);
        }
        
        // Copy time window settings
        const twEnabled = document.getElementById('time_window_enabled');
        const twFields = document.getElementById('time-window-fields');
        if (job.time_window_enabled) {
            twEnabled.checked = true;
            twFields.classList.remove('disabled');
            if (job.time_window_start) {
                document.getElementById('time_window_start_time').value = job.time_window_start;
                document.getElementById('time_window_start_time').dispatchEvent(new Event('change'));
            }
            if (job.time_window_end) {
                document.getElementById('time_window_end_time').value = job.time_window_end;
                document.getElementById('time_window_end_time').dispatchEvent(new Event('change'));
            }
        } else {
            twEnabled.checked = false;
            twFields.classList.add('disabled');
        }
        
        // Copy weather & alert settings
        document.getElementById('job_latitude').value = job.latitude ?? '';
        document.getElementById('job_longitude').value = job.longitude ?? '';
        document.getElementById('daylight_only').checked = !!job.daylight_only;
        document.getElementById('stale_alert_minutes').value = job.stale_alert_minutes || 0;
        
        // Copy auto-build settings
        const abEnabled = document.getElementById('auto_build_enabled');
        const abFields = document.getElementById('auto-build-fields');
        if (job.auto_build_enabled) {
            abEnabled.checked = true;
            abFields.classList.remove('disabled');
            document.getElementById('auto_build_interval_hours').value = job.auto_build_interval_hours || 168;
            document.getElementById('auto_build_fps').value = job.auto_build_fps || 30;
            document.getElementById('auto_build_quality').value = job.auto_build_quality || 'medium';
            document.getElementById('auto_build_target_seconds').value = job.auto_build_target_seconds || 0;
            loadEncoderOptions().then(() => {
                const encSel = document.getElementById('auto_build_encoder');
                if (encSel) encSel.value = job.auto_build_encoder || 'auto';
            });
            
            // Copy daily build time (time picker writes through to the hidden field)
            if (job.auto_build_time) {
                document.getElementById('auto_build_time_time').value = job.auto_build_time;
                document.getElementById('auto_build_time_time').dispatchEvent(new Event('change'));
            } else {
                clearAutoBuildTime('create');
            }
            
            // Copy text overlay settings
            if (job.auto_build_text_overlay) {
                try {
                    const overlayConfig = JSON.parse(job.auto_build_text_overlay);
                    // Mount widget first, then populate
                    initCreateJobOverlay();
                    writeOverlayConfig('create-ab', overlayConfig);
                    // Trigger preview render — writeOverlayConfig sets checkbox
                    // programmatically which doesn't fire the change event
                    if (overlayConfig.enabled) {
                        fetchOverlayPreviewFromUrl('create-ab');
                    }
                } catch (e) { /* ignore invalid overlay config */ }
            }
        } else {
            abEnabled.checked = false;
            abFields.classList.add('disabled');
        }
        
        updateEndDateMin();
        showModal('create-job-modal');
        
        // Copy snapshot retention
        document.getElementById('retention_days').value = job.retention_days || 0;
        document.getElementById('storage_quota_mb').value = job.storage_quota_mb || 0;

        // Copy YouTube upload settings
        const ytEnabled = document.getElementById('youtube_upload_enabled');
        const ytFields = document.getElementById('youtube-fields');
        document.getElementById('youtube_title_template').value = job.youtube_title_template || '';
        document.getElementById('youtube_description_template').value = job.youtube_description_template || '';
        document.getElementById('youtube_tags').value = job.youtube_tags || '';
        const ytCat = job.youtube_category_id || '22';
        const ytCatSel = document.getElementById('youtube_category_id');
        if (ytCatSel && !Array.from(ytCatSel.options).some(o => o.value === ytCat)) {
            ytCatSel.insertAdjacentHTML('beforeend', `<option value="${escapeAttr(ytCat)}">Category ${escapeAttr(ytCat)}</option>`);
        }
        ytCatSel.value = ytCat;
        document.getElementById('youtube_privacy_status').value = job.youtube_privacy_status || 'unlisted';
        document.getElementById('youtube_playlist_id').value = job.youtube_playlist_id || '';
        document.getElementById('youtube_upload_thumbnail').checked = job.youtube_upload_thumbnail !== 0;
        document.getElementById('youtube_made_for_kids').checked = !!job.youtube_made_for_kids;
        if (job.youtube_upload_enabled) {
            ytEnabled.checked = true;
            ytFields.classList.remove('disabled');
        } else {
            ytEnabled.checked = false;
            ytFields.classList.add('disabled');
        }
        
        // Pre-select tags from source job
        renderTagPicker('create-job-tags', (job.tags || []).map(t => t.id));
        
        setTimeout(() => updateDurationEstimate(), 100);
    } catch (error) {
        console.error('Failed to duplicate job:', error);
        showNotification('Failed to duplicate job', 'error');
    }
}

// Update minimum end date based on start date and interval
function updateEndDateMin() {
    const startInput = document.getElementById('start_datetime');
    const endInput = document.getElementById('end_datetime');
    const intervalInput = document.getElementById('interval_seconds');
    
    if (startInput && startInput.value && intervalInput) {
        const intervalSeconds = parseInt(intervalInput.value) || 60;
        // Min validation is handled by validation logic in createJob()
    }
}

function getStreamHost(url) {
    // Extract protocol and host/domain from URL (e.g., http://example.com:8080)
    // This removes the path, query params, and fragments
    try {
        const urlObj = new URL(url);
        return `${urlObj.protocol}//${urlObj.host}`;
    } catch (e) {
        // If URL parsing fails, return first 30 chars
        return url.length > 30 ? url.substring(0, 30) + '...' : url;
    }
}

// ===== DateTime Utility Functions =====
// 
// TIMEZONE APPROACH:
// - Backend stores datetimes in ISO format with timezone (e.g., "2025-12-22T14:30:00-06:00")
// - Frontend custom pickers work in user's local browser time
// - When sending to backend: browser Date objects automatically include timezone
// - When displaying from backend: formatDateTime() parses ISO string and displays in browser's local time
// - This ensures timestamps are always shown in the user's local time while maintaining timezone info
//
// DATETIME FORMAT:
// - Always use 24-hour format for display (00:00 - 23:59)
// - Custom pickers use dropdowns (date picker + hour/minute selects) to avoid locale issues
// - Hidden inputs store values in ISO format for API submission

function toUTCString(localDateTimeString) {
    // Convert datetime-local format (YYYY-MM-DDTHH:mm) to ISO string format
    // Note: Backend stores in local time, not UTC, so we format as local ISO
    // Seconds are set to :00 for start times (schedule grid alignment)
    // and :59 for end times to be more inclusive
    if (!localDateTimeString) return null;
    const date = new Date(localDateTimeString);
    // Format as ISO but without timezone info to match backend's datetime.now() format
    const year = date.getFullYear();
    const month = String(date.getMonth() + 1).padStart(2, '0');
    const day = String(date.getDate()).padStart(2, '0');
    const hours = String(date.getHours()).padStart(2, '0');
    const minutes = String(date.getMinutes()).padStart(2, '0');
    const seconds = String(date.getSeconds()).padStart(2, '0');
    return `${year}-${month}-${day}T${hours}:${minutes}:${seconds}`;
}

function toISOStringForQuery(localDateTimeString, isEndTime) {
    // Convert datetime-local format to ISO string for database queries
    // For end times, add 59 seconds to include the entire minute
    if (!localDateTimeString) return null;
    const date = new Date(localDateTimeString);
    const year = date.getFullYear();
    const month = String(date.getMonth() + 1).padStart(2, '0');
    const day = String(date.getDate()).padStart(2, '0');
    const hours = String(date.getHours()).padStart(2, '0');
    const minutes = String(date.getMinutes()).padStart(2, '0');
    const seconds = isEndTime ? '59' : '00';  // Use 59 for end times to be inclusive
    return `${year}-${month}-${day}T${hours}:${minutes}:${seconds}`;
}

function formatDateTime(isoString, { showSeconds = true } = {}) {
    if (!isoString) return 'N/A';
    const date = new Date(isoString);
    if (isNaN(date.getTime())) return isoString;
    const use12 = getTimeFormat() === '12';
    const opts = { 
        year: 'numeric', 
        month: '2-digit', 
        day: '2-digit',
        hour: '2-digit', 
        minute: '2-digit', 
        hour12: use12 
    };
    if (showSeconds) opts.second = '2-digit';
    return date.toLocaleString(getDateLocale(), opts);
}

function formatDateTimeNoSeconds(isoString) {
    return formatDateTime(isoString, { showSeconds: false });
}

/** Convert a datetime-local input value to ISO with local timezone offset */
function datetimeLocalToISO(value) {
    if (!value) return '';
    const dt = new Date(value);
    if (isNaN(dt.getTime())) return value;
    const pad = n => String(n).padStart(2, '0');
    const offset = -dt.getTimezoneOffset();
    const sign = offset >= 0 ? '+' : '-';
    const offH = pad(Math.floor(Math.abs(offset) / 60));
    const offM = pad(Math.abs(offset) % 60);
    return `${dt.getFullYear()}-${pad(dt.getMonth()+1)}-${pad(dt.getDate())}T${pad(dt.getHours())}:${pad(dt.getMinutes())}:00${sign}${offH}:${offM}`;
}

/** Convert an ISO datetime string to datetime-local input format */
function isoToDatetimeLocal(iso) {
    if (!iso) return '';
    const d = new Date(iso);
    if (isNaN(d.getTime())) return '';
    const pad = n => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function formatDuration(seconds) {
    if (!seconds) return '0s';
    const h = Math.floor(seconds / 3600);
    const m = Math.floor((seconds % 3600) / 60);
    const s = Math.floor(seconds % 60);
    
    if (h > 0) return `${h}h ${m}m ${s}s`;
    if (m > 0) return `${m}m ${s}s`;
    return `${s}s`;
}

// Universal Duration Estimator
// Can be used for job creation, job editing, and anywhere else duration estimates are needed
function calculateAndDisplayDuration(options) {
    const {
        startDateId,
        endDateId,
        intervalId,
        framerateId,
        timeWindowEnabledId,
        timeWindowStartId,
        timeWindowEndId,
        displayElementId
    } = options;
    
    const startDate = document.getElementById(startDateId)?.value;
    const endDate = document.getElementById(endDateId)?.value;
    const interval = parseFloat(document.getElementById(intervalId)?.value);
    const framerate = parseInt(document.getElementById(framerateId)?.value) || 30;
    const timeWindowEnabled = document.getElementById(timeWindowEnabledId)?.checked || false;
    const timeWindowStart = document.getElementById(timeWindowStartId)?.value;
    const timeWindowEnd = document.getElementById(timeWindowEndId)?.value;
    const displayElement = document.getElementById(displayElementId);
    
    if (!displayElement || !startDate || !interval) {
        if (displayElement) displayElement.innerHTML = '';
        return;
    }
    
    // Helper function to calculate captures with time window
    function calculateCaptures(durationSeconds) {
        if (!timeWindowEnabled || !timeWindowStart || !timeWindowEnd) {
            return Math.floor(durationSeconds / interval);
        }
        
        if (endDate) {
            const jobStart = new Date(startDate);
            const jobEnd = new Date(endDate);
            const [startHour, startMin] = timeWindowStart.split(':').map(Number);
            const [endHour, endMin] = timeWindowEnd.split(':').map(Number);
            
            const isSameTime = startHour === endHour && startMin === endMin;
            const windowSpansMidnight = startHour > endHour || (startHour === endHour && startMin > endMin);
            
            let totalCaptures = 0;
            let current = new Date(jobStart);
            const maxIterations = 1000;
            let iterations = 0;
            
            while (current < jobEnd && iterations < maxIterations) {
                iterations++;
                const currentDate = new Date(current);
                const currentDay = new Date(currentDate.getFullYear(), currentDate.getMonth(), currentDate.getDate());
                
                let dayWindowStart = new Date(currentDay);
                dayWindowStart.setHours(startHour, startMin, 0, 0);
                
                let dayWindowEnd = new Date(currentDay);
                dayWindowEnd.setHours(endHour, endMin, 0, 0);
                
                if (isSameTime) {
                    dayWindowEnd = new Date(dayWindowStart);
                    dayWindowEnd.setMinutes(dayWindowEnd.getMinutes() + 1);
                } else if (windowSpansMidnight) {
                    dayWindowEnd.setDate(dayWindowEnd.getDate() + 1);
                }
                
                // If current time is already past today's window end, move to next day's window start
                if (current >= dayWindowEnd) {
                    // Advance to next day at the window start time
                    const nextDay = new Date(currentDay);
                    nextDay.setDate(nextDay.getDate() + 1);
                    nextDay.setHours(startHour, startMin, 0, 0);
                    current = nextDay;
                    continue;
                }
                
                // If current time is before today's window start, move to window start
                if (current < dayWindowStart) {
                    current = new Date(dayWindowStart);
                }
                
                // Calculate the actual capture window for this day
                // Must be within both the daily time window AND the job duration
                const effectiveStart = current;
                const effectiveEnd = Math.min(dayWindowEnd, jobEnd);
                const windowDuration = effectiveEnd - effectiveStart;
                
                if (windowDuration > 0) {
                    totalCaptures += Math.floor((windowDuration / 1000) / interval);
                }
                
                // Move to the next day's window start
                const nextDay = new Date(dayWindowEnd);
                if (!windowSpansMidnight) {
                    nextDay.setDate(nextDay.getDate() + 1);
                    nextDay.setHours(startHour, startMin, 0, 0);
                }
                current = nextDay;
            }
            
            return totalCaptures;
        } else {
            const [startHour, startMin] = timeWindowStart.split(':').map(Number);
            const [endHour, endMin] = timeWindowEnd.split(':').map(Number);
            
            let windowSeconds;
            if (startHour === endHour && startMin === endMin) {
                windowSeconds = 60;
            } else if (startHour > endHour || (startHour === endHour && startMin > endMin)) {
                const minutesUntilMidnight = (23 - startHour) * 60 + (60 - startMin);
                const minutesAfterMidnight = endHour * 60 + endMin;
                windowSeconds = (minutesUntilMidnight + minutesAfterMidnight) * 60;
            } else {
                const totalMinutes = (endHour - startHour) * 60 + (endMin - startMin);
                windowSeconds = totalMinutes * 60;
            }
            
            const capturesPerDay = Math.floor(windowSeconds / interval);
            return Math.floor((durationSeconds / 86400) * capturesPerDay);
        }
    }
    
    const windowNote = timeWindowEnabled && timeWindowStart && timeWindowEnd
        ? ` <small style="color: var(--text-secondary);">(${timeWindowStart}-${timeWindowEnd} window)</small>`
        : '';
    
    if (endDate) {
        const start = new Date(startDate);
        const end = new Date(endDate);
        const durationSeconds = (end - start) / 1000;
        const captures = calculateCaptures(durationSeconds);
        
        displayElement.innerHTML = `
            <h4>Estimated Video Duration${windowNote}</h4>
            <div class="duration-grid">
                <div class="duration-item">
                    <div class="duration-fps">${captures.toLocaleString()} captures @ ${framerate} FPS</div>
                    <div class="duration-time">${formatDuration(captures / framerate)}</div>
                </div>
            </div>
        `;
    } else {
        const durations = [
            { label: '1 Hour', seconds: 3600 },
            { label: '1 Day', seconds: 86400 },
            { label: '1 Week', seconds: 604800 },
            { label: '1 Month', seconds: 2592000 }
        ];
        
        let boxes = durations.map(dur => {
            const captures = calculateCaptures(dur.seconds);
            return `
                <div class="duration-item">
                    <div class="duration-label">${dur.label}</div>
                    <div class="duration-time">${formatDuration(captures / framerate)}</div>
                    <div class="duration-fps">${captures.toLocaleString()} captures</div>
                </div>`;
        }).join('');

        displayElement.innerHTML = `
            <h4>Est. Duration @ ${framerate} FPS (Ongoing)${windowNote}</h4>
            <div class="duration-grid">${boxes}</div>
        `;
    }
}

// Job Creation Duration Estimator - calls universal calculator
function updateDurationEstimate() {
    calculateAndDisplayDuration({
        startDateId: 'start_datetime',
        endDateId: 'end_datetime',
        intervalId: 'interval_seconds',
        framerateId: 'framerate',
        timeWindowEnabledId: 'time_window_enabled',
        timeWindowStartId: 'time_window_start',
        timeWindowEndId: 'time_window_end',
        displayElementId: 'duration-estimate'
    });
}

// Job Edit Duration Estimator - calls universal calculator
function updateEditDurationEstimate() {
    calculateAndDisplayDuration({
        startDateId: 'edit_start_datetime',
        endDateId: 'edit_end_datetime',
        intervalId: 'edit_interval_seconds',
        framerateId: 'edit_framerate',
        timeWindowEnabledId: 'edit_time_window_enabled',
        timeWindowStartId: 'edit_time_window_start',
        timeWindowEndId: 'edit_time_window_end',
        displayElementId: 'edit-duration-estimate'
    });
}

// Close modals on outside click — only if mousedown AND mouseup both on backdrop
let _modalMouseDownTarget = null;
window.addEventListener('mousedown', function(e) {
    _modalMouseDownTarget = e.target;
}, true);

window.addEventListener('mouseup', function(e) {
    if (_modalMouseDownTarget &&
        _modalMouseDownTarget === e.target &&
        e.target.classList.contains('modal') &&
        e.target.id !== 'confirm-modal') {
        e.target.classList.remove('active');
    }
    _modalMouseDownTarget = null;
}, true);

// Cleanup on page unload
window.addEventListener('beforeunload', () => {
    refreshIntervals.forEach(interval => clearInterval(interval));
    if (videoRefreshInterval) {
        clearInterval(videoRefreshInterval);
        videoRefreshInterval = null;
    }
});

// ===== Maintenance Functions =====

let maintenanceData = null;

async function manualCapture(jobId, jobName) {
    confirmAction(
        `Take a manual snapshot for "${jobName}"? This will not affect the scheduled capture timing.`,
        async () => {
            showNotification('Capturing snapshot...', 'info');
            
            try {
                await apiRequest(`/jobs/${jobId}/capture`, { method: 'POST' });
                
                showNotification('Snapshot captured successfully!', 'success');
                
                // Refresh job details to show updated capture count
                await loadJobDetail(jobId);
            } catch (error) {
                console.error('Manual capture failed:', error);
                showNotification(`Snapshot failed: ${error.message}`, 'error');
            }
        }
    );
}

async function performMaintenanceScan(jobId, jobName) {
    const modal = document.getElementById('maintenance-modal');
    const title = document.getElementById('maintenance-title');
    const content = document.getElementById('maintenance-content');
    
    // Update modal title with job name
    title.textContent = `${jobName} - Capture Sync`;
    
    // Show scanning message
    content.innerHTML = `
        <div style="text-align: center; padding: 2rem;">
            <div style="font-size: 2rem; margin-bottom: 1rem;">🔍</div>
            <p>Scanning database records and disk files for "${escapeHtml(jobName)}"...</p>
            <p style="color: var(--text-secondary); font-size: 0.875rem; margin-top: 0.5rem;">
                This may take a moment...
            </p>
        </div>
    `;
    showModal('maintenance-modal');
    
    try {
        maintenanceData = await apiRequest(`/jobs/${jobId}/maintenance/scan`, { method: 'POST' });
        displayMaintenanceResults(jobId, jobName);
        
    } catch (error) {
        console.error('Maintenance scan failed:', error);
        content.innerHTML = `
            <div style="text-align: center; padding: 2rem;">
                <div style="font-size: 2rem; margin-bottom: 1rem; color: var(--danger);">
                    <svg width="32" height="32" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><line x1="15" y1="9" x2="9" y2="15"/><line x1="9" y1="9" x2="15" y2="15"/></svg>
                </div>
                <p style="color: var(--danger);">Failed to scan captures</p>
                <p style="color: var(--text-secondary); font-size: 0.875rem; margin-top: 0.5rem;">
                    ${escapeHtml(error.message)}
                </p>
                <button class="btn btn-secondary mt-lg" onclick="closeMaintenance()">Close</button>
            </div>
        `;
    }
}

function displayMaintenanceResults(jobId, jobName) {
    const content = document.getElementById('maintenance-content');
    const data = maintenanceData;
    
    if (data.missing_count === 0 && (data.orphaned_count === 0 || !data.orphaned_count)) {
        // No issues found
        content.innerHTML = `
            <div style="text-align: center; padding: 2rem;">
                <h3 style="margin-bottom: 0.5rem;">Sync Results</h3>
                <p style="color: var(--text-secondary);">
                    All ${data.total_captures} database records match files on disk. Everything is in sync.
                </p>
                <button class="btn btn-primary mt-xl" onclick="closeMaintenance()">Close</button>
            </div>
        `;
    } else {
        // Issues found - show details
        const missingList = data.missing_files && data.missing_files.length > 0 ? data.missing_files.map(file => `
            <div style="padding: 0.4rem 0.5rem; background: var(--card-bg); border-radius: 3px; margin-bottom: 0.25rem; border-left: 2px solid var(--danger);">
                <div style="font-size: 0.8rem; color: var(--text-primary); word-break: break-all; font-family: monospace; line-height: 1.3;">
                    ${escapeHtml(file.file_path)}
                </div>
                <div style="font-size: 0.7rem; color: var(--text-secondary); margin-top: 0.15rem; line-height: 1.2;">
                    ${formatDateTime(file.captured_at)} • ${formatBytes(file.file_size)}
                </div>
            </div>
        `).join('') : '';
        
        content.innerHTML = `
            <div>
                <div style="text-align: center; margin-bottom: 1.5rem;">
                    <h3 style="margin-bottom: 0.5rem;">Sync Results</h3>
                </div>
                
                <div style="background: var(--bg-secondary); padding: 1rem; border-radius: 8px; margin-bottom: 1.5rem;">
                    <div style="display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 1rem;">
                        <div>
                            <div style="font-size: 0.875rem; color: var(--text-secondary);">DB Records</div>
                            <div style="font-size: 1.5rem; font-weight: bold;">${data.total_captures}</div>
                        </div>
                        <div>
                            <div style="font-size: 0.875rem; color: var(--text-secondary);">Records Without Files</div>
                            <div style="font-size: 1.5rem; font-weight: bold; color: var(--danger);">${data.missing_count}</div>
                        </div>
                        <div>
                            <div style="font-size: 0.875rem; color: var(--text-secondary);">Files Without Records</div>
                            <div style="font-size: 1.5rem; font-weight: bold; color: var(--warning-color);">${data.orphaned_count || 0}</div>
                        </div>
                        <div>
                            <div style="font-size: 0.875rem; color: var(--text-secondary);">In Sync</div>
                            <div style="font-size: 1.5rem; font-weight: bold; color: var(--success);">${data.existing_count}</div>
                        </div>
                    </div>
                </div>
                
                ${data.missing_count > 0 ? `
                <div style="margin-bottom: 1.5rem;">
                    <h4 style="margin-bottom: 0.5rem;">Records Without Files (${data.missing_count}):</h4>
                    <p style="color: var(--text-secondary); font-size: 0.8rem; margin-bottom: 0.5rem;">
                        These database records reference files that were not found on disk.
                    </p>
                    <div style="max-height: 300px; overflow-y: auto; padding: 0.4rem; background: var(--surface-color); border: 1px solid var(--border-color); border-radius: 6px;">
                        ${missingList}
                    </div>
                </div>
                
                <div style="background: var(--surface-hover); border: 1px solid var(--warning-color); padding: 1rem; border-radius: 8px; margin-bottom: 1.5rem;">
                    <strong style="color: var(--warning-color);">Caution</strong>
                    <p style="color: var(--text-secondary); margin-top: 0.5rem; margin-bottom: 0; font-size: 0.875rem;">
                        Submitting will <strong>permanently remove</strong> these database records. Before proceeding, verify that the files are truly 
                        gone and not simply inaccessible due to a changed volume mount, unmounted drive, or moved directory. 
                        This action cannot be undone.
                    </p>
                </div>
                ` : ''}
                
                ${data.orphaned_count > 0 ? `
                <div style="margin-bottom: 1.5rem; ${data.missing_count > 0 ? 'padding-top: 1rem; border-top: 2px solid var(--border-color);' : ''}">
                    <h4 style="margin-bottom: 0.5rem;">Files Without Records (${data.orphaned_count}):</h4>
                    <p style="color: var(--text-secondary); font-size: 0.8rem; margin-bottom: 0.5rem;">
                        These files exist on disk but have no matching database record.
                    </p>
                    <div style="max-height: 300px; overflow-y: auto; padding: 0.4rem; background: var(--surface-color); border: 1px solid var(--border-color); border-radius: 6px;">
                        ${(data.orphaned_files && data.orphaned_files.length > 0) ? data.orphaned_files.map(f => `
                            <div style="padding: 0.4rem 0.5rem; background: var(--card-bg); border-radius: 3px; margin-bottom: 0.25rem; border-left: 2px solid var(--warning-color);">
                                <div style="font-size: 0.8rem; color: var(--text-primary); word-break: break-all; font-family: monospace; line-height: 1.3;">
                                    ${escapeHtml(f.file_path)}
                                </div>
                                <div style="font-size: 0.7rem; color: var(--text-secondary); margin-top: 0.15rem; line-height: 1.2;">
                                    ${formatDateTime(f.captured_at)} • ${formatBytes(f.file_size)}
                                </div>
                            </div>
                        `).join('') : '<div style="padding: 1rem; text-align: center; color: var(--text-secondary);">No orphaned files data</div>'}
                    </div>
                </div>
                
                <div style="background: var(--surface-hover); border: 1px solid var(--primary-color); padding: 1rem; border-radius: 8px; margin-bottom: 1.5rem;">
                    <strong style="color: var(--primary-color);">Info</strong>
                    <p style="color: var(--text-secondary); margin-top: 0.5rem; margin-bottom: 0; font-size: 0.875rem;">
                        Submitting will create database records for these files so they appear in the capture history. 
                        Timestamps will be extracted from filenames, EXIF data, or file modification times. This action cannot be undone.
                    </p>
                </div>
                ` : ''}
                
                ${data.missing_count > 0 || data.orphaned_count > 0 ? `
                <div class="modal-actions">
                    <button class="btn btn-secondary" onclick="closeMaintenance()">Cancel</button>
                    <button class="btn btn-primary" onclick="confirmMaintenanceSubmit(${jobId}, '${escapeAttr(jobName)}')">
                        Submit
                    </button>
                </div>
                ` : `
                <div class="modal-actions">
                    <button class="btn btn-primary" onclick="closeMaintenance()">Close</button>
                </div>
                `}
            </div>
        `;
    }
}

function confirmMaintenanceSubmit(jobId, jobName) {
    const data = maintenanceData;
    const parts = [];
    if (data.missing_count > 0) parts.push(`remove ${data.missing_count} database record(s) with no matching file`);
    if (data.orphaned_count > 0) parts.push(`import ${data.orphaned_count} file(s) with no database record`);
    const summary = parts.join(' and ');
    
    confirmAction(
        `This will ${summary}. This cannot be undone.`,
        () => performMaintenanceActions(jobId, jobName)
    );
}

async function performMaintenanceActions(jobId, jobName) {
    const content = document.getElementById('maintenance-content');
    const data = maintenanceData;
    
    content.innerHTML = `
        <div style="text-align: center; padding: 2rem;">
            <p>Applying sync changes...</p>
        </div>
    `;
    
    try {
        let cleanupResult = null;
        let importResult = null;
        
        // Perform cleanup if there are missing files
        if (data.missing_count > 0) {
            const captureIds = data.missing_files.map(f => f.id);
            cleanupResult = await apiRequest(`/jobs/${jobId}/maintenance/cleanup`, {
                method: 'POST',
                body: { capture_ids: captureIds }
            });
        }
        
        // Perform import if there are orphaned files
        if (data.orphaned_count > 0) {
            importResult = await apiRequest(`/jobs/${jobId}/maintenance/import`, {
                method: 'POST',
                body: { orphaned_files: data.orphaned_files }
            });
        }
        
        // Show success with combined results
        let resultHtml = `
            <div style="text-align: center; padding: 2rem;">
                <h3 style="margin-bottom: 0.5rem;">Maintenance Complete</h3>
                <p style="color: var(--text-secondary); margin-bottom: 1rem;">Successfully processed all actions</p>
                <div style="background: var(--bg-secondary); padding: 1rem; border-radius: 8px; display: inline-block; text-align: left;">
        `;
        
        if (cleanupResult) {
            resultHtml += `
                    <div style="margin-bottom: 0.5rem;">
                        <strong>Records removed:</strong> ${cleanupResult.deleted_count}
                    </div>
                    <div style="margin-bottom: 0.5rem;">
                        <strong>Size recovered:</strong> ${formatBytes(cleanupResult.size_recovered)}
                    </div>
            `;
        }
        
        if (importResult) {
            resultHtml += `
                    <div style="margin-bottom: 0.5rem;">
                        <strong>Files imported:</strong> ${importResult.imported_count}
                    </div>
            `;
        }
        
        // Use the final result for capture count and storage
        const finalResult = importResult || cleanupResult;
        resultHtml += `
                    <div style="margin-bottom: 0.5rem;">
                        <strong>Total captures:</strong> ${finalResult.new_capture_count}
                    </div>
                    <div>
                        <strong>Total storage:</strong> ${formatBytes(finalResult.new_storage_size)}
                    </div>
                </div>
                <div style="margin-top: 1.5rem;">
                    <button class="btn btn-primary" onclick="closeMaintenance(); loadJobs()">Close</button>
                </div>
            </div>
        `;
        
        content.innerHTML = resultHtml;
        showNotification(`Maintenance completed successfully for "${jobName}"`, 'success');
        
    } catch (error) {
        console.error('Maintenance failed:', error);
        content.innerHTML = `
            <div style="text-align: center; padding: 2rem;">
                <p style="color: var(--danger);">Failed to complete maintenance</p>
                <p style="color: var(--text-secondary); font-size: 0.875rem; margin-top: 0.5rem;">
                    ${escapeHtml(error.message)}
                </p>
                <button class="btn btn-secondary mt-lg" onclick="closeMaintenance()">Close</button>
            </div>
        `;
        showNotification('Maintenance failed', 'error');
    }
}

async function performMaintenanceImport(jobId, jobName) {
    const content = document.getElementById('maintenance-content');
    
    content.innerHTML = `
        <div style="text-align: center; padding: 2rem;">
            <div style="font-size: 2rem; margin-bottom: 1rem;">📥</div>
            <p>Importing orphaned files...</p>
        </div>
    `;
    
    try {
        const result = await apiRequest(`/jobs/${jobId}/maintenance/import`, {
            method: 'POST',
            body: { orphaned_files: maintenanceData.orphaned_files }
        });
        
        // Show success
        content.innerHTML = `
            <div style="text-align: center; padding: 2rem;">
                <h3 style="margin-bottom: 0.5rem;">Import Complete</h3>
                <p style="color: var(--text-secondary); margin-bottom: 1rem;">
                    Imported ${result.imported_count} file(s) into the database
                </p>
                <div style="background: var(--bg-secondary); padding: 1rem; border-radius: 8px; display: inline-block; text-align: left;">
                    <div style="margin-bottom: 0.5rem;">
                        <strong>Files imported:</strong> ${result.imported_count}
                    </div>
                    <div style="margin-bottom: 0.5rem;">
                        <strong>Total captures:</strong> ${result.new_capture_count}
                    </div>
                    <div>
                        <strong>Total storage:</strong> ${formatBytes(result.new_storage_size)}
                    </div>
                </div>
                <div style="margin-top: 1.5rem;">
                    <button class="btn btn-primary" onclick="closeMaintenance(); loadJobs()">Close</button>
                </div>
            </div>
        `;
        
        showNotification(`Successfully imported ${result.imported_count} file(s) for "${jobName}"`, 'success');
        
    } catch (error) {
        console.error('Maintenance import failed:', error);
        content.innerHTML = `
            <div style="text-align: center; padding: 2rem;">
                <p style="color: var(--danger);">Failed to import files</p>
                <p style="color: var(--text-secondary); font-size: 0.875rem; margin-top: 0.5rem;">
                    ${escapeHtml(error.message)}
                </p>
                <button class="btn btn-secondary mt-lg" onclick="closeMaintenance()">Close</button>
            </div>
        `;
        showNotification('Maintenance import failed', 'error');
    }
}

async function performMaintenanceCleanup(jobId, jobName) {
    const content = document.getElementById('maintenance-content');
    
    // Show cleaning message
    content.innerHTML = `
        <div style="text-align: center; padding: 2rem;">
            <p>Cleaning up database records...</p>
        </div>
    `;
    
    try {
        const captureIds = maintenanceData.missing_files.map(f => f.id);
        
        const result = await apiRequest(`/jobs/${jobId}/maintenance/cleanup`, {
            method: 'POST',
            body: { capture_ids: captureIds }
        });
        
        // Show success
        content.innerHTML = `
            <div style="text-align: center; padding: 2rem;">
                <h3 style="margin-bottom: 0.5rem;">Cleanup Complete</h3>
                <p style="color: var(--text-secondary); margin-bottom: 1rem;">
                    Removed ${result.deleted_count} database record(s)
                </p>
                <div style="background: var(--bg-secondary); padding: 1rem; border-radius: 8px; display: inline-block; text-align: left;">
                    <div style="margin-bottom: 0.5rem;">
                        <strong>Size recovered:</strong> ${formatBytes(result.size_recovered)}
                    </div>
                    <div style="margin-bottom: 0.5rem;">
                        <strong>Remaining captures:</strong> ${result.new_capture_count}
                    </div>
                    <div>
                        <strong>Current storage:</strong> ${formatBytes(result.new_storage_size)}
                    </div>
                </div>
                <div style="margin-top: 1.5rem;">
                    <button class="btn btn-primary" onclick="closeMaintenance(); loadJobs()">Close</button>
                </div>
            </div>
        `;
        
        showNotification(`Successfully cleaned up ${result.deleted_count} missing file record(s)`, 'success');
        
    } catch (error) {
        console.error('Maintenance cleanup failed:', error);
        content.innerHTML = `
            <div style="text-align: center; padding: 2rem;">
                <p style="color: var(--danger);">Failed to cleanup records</p>
                <p style="color: var(--text-secondary); font-size: 0.875rem; margin-top: 0.5rem;">
                    ${escapeHtml(error.message)}
                </p>
                <button class="btn btn-secondary mt-lg" onclick="closeMaintenance()">Close</button>
            </div>
        `;
    }
}

function closeMaintenance() {
    const modal = document.getElementById('maintenance-modal');
    modal.classList.remove('active');
    maintenanceData = null;
}

// ===== Custom 24-Hour Time Picker Functions =====

function initializeTimePickers() {
    // Setup universal time input sync for time window and auto-build time fields
    // Date/time pickers are set up per-modal to avoid conflicts
    setupTimeInputSync('time_window_start');
    setupTimeInputSync('time_window_end');
    setupTimeInputSync('auto_build_time');
    
    // Set default start time to now
    setDefaultStartTime();
}

// Universal time input sync function for time-only fields (no date)
// Used for time window start/end times
function setupTimeInputSync(baseId) {
    const timeInput = document.getElementById(`${baseId}_time`);
    const hiddenInput = document.getElementById(baseId);
    
    if (!timeInput || !hiddenInput) return;
    
    const syncValue = () => {
        const time = timeInput.value;
        if (time) {
            hiddenInput.value = time;
        } else {
            hiddenInput.value = '';
        }
        // Dispatch change event so listeners on hidden input get notified
        hiddenInput.dispatchEvent(new Event('change'));
    };
    
    timeInput.addEventListener('change', syncValue);
}

function setupDateTimePickerSync(baseId, hiddenId) {
    const dateInput = document.getElementById(`${baseId}_date`);
    const hourSelect = document.getElementById(`${baseId}_hour`);
    const minuteSelect = document.getElementById(`${baseId}_minute`);
    const hiddenInput = document.getElementById(hiddenId || `${baseId}_datetime`);
    
    if (!dateInput || !hourSelect || !minuteSelect || !hiddenInput) return;
    
    const syncValue = () => {
        const date = dateInput.value;
        const hour = hourSelect.value;
        const minute = minuteSelect.value;
        
        if (date && hour && minute) {
            hiddenInput.value = `${date}T${hour}:${minute}`;
        } else {
            hiddenInput.value = '';
        }
        // Dispatch change event so listeners on hidden input get notified
        hiddenInput.dispatchEvent(new Event('change'));
    };
    
    dateInput.addEventListener('change', syncValue);
    hourSelect.addEventListener('change', syncValue);
    minuteSelect.addEventListener('change', syncValue);
}

function setDefaultStartTime() {
    const input = document.getElementById('start_datetime');
    if (input) {
        const now = new Date();
        input.value = isoToDatetimeLocal(now.toISOString());
    }
}

function initializeEditTimePickers(job) {
    // Setup universal time input sync for time windows and the auto-build time
    setupTimeInputSync('edit_time_window_start');
    setupTimeInputSync('edit_time_window_end');
    setupTimeInputSync('edit_auto_build_time');
    
    // Set initial values for time window if enabled
    if (job.time_window_enabled && job.time_window_start && job.time_window_end) {
        setTimeInputValue('edit_time_window_start', job.time_window_start);
        setTimeInputValue('edit_time_window_end', job.time_window_end);
    }
    
    // Set initial value for the daily auto-build time
    if (job.auto_build_time) {
        setTimeInputValue('edit_auto_build_time', job.auto_build_time);
    }
    
    // Set initial value for end datetime if present
    if (job.end_datetime) {
        const input = document.getElementById('edit_end_datetime');
        if (input) input.value = isoToDatetimeLocal(job.end_datetime);
    }
}

// Universal function for setting time input values
// Used for time window start/end times
function setTimeInputValue(baseId, timeString) {
    if (!timeString) return;
    
    const timeInput = document.getElementById(`${baseId}_time`);
    
    if (timeInput) {
        timeInput.value = timeString;
        timeInput.dispatchEvent(new Event('change'));
    }
}

function setDateTimePickerValue(baseId, datetimeString, hiddenId) {
    if (!datetimeString) return;
    
    const dt = new Date(datetimeString);
    // Use local date components to avoid UTC conversion issues
    const year = dt.getFullYear();
    const month = String(dt.getMonth() + 1).padStart(2, '0');
    const day = String(dt.getDate()).padStart(2, '0');
    const dateStr = `${year}-${month}-${day}`;
    const hour = dt.getHours().toString().padStart(2, '0');
    const minute = dt.getMinutes().toString().padStart(2, '0');
    
    const dateInput = document.getElementById(`${baseId}_date`);
    const hourSelect = document.getElementById(`${baseId}_hour`);
    const minuteSelect = document.getElementById(`${baseId}_minute`);
    
    if (dateInput) dateInput.value = dateStr;
    if (hourSelect) hourSelect.value = hour;
    if (minuteSelect) minuteSelect.value = minute;
    
    // Trigger sync
    if (dateInput) dateInput.dispatchEvent(new Event('change'));
}

// Initialize time pickers on page load
document.addEventListener('DOMContentLoaded', initializeTimePickers);

// Storage Functions
let storageCharts = {};

function formatBytes(bytes) {
    if (bytes === 0) return '0 B';
    const k = 1024;
    const sizes = ['B', 'KB', 'MB', 'GB', 'TB'];
    const i = Math.floor(Math.log(bytes) / Math.log(k));
    return parseFloat((bytes / Math.pow(k, i)).toFixed(1)) + ' ' + sizes[i];
}

function getChartColors() {
    const style = getComputedStyle(document.documentElement);
    const isDark = document.documentElement.getAttribute('data-theme') !== 'light';
    return {
        purple: style.getPropertyValue('--purple-mid').trim() || '#8b5cf6',
        blue: '#4f8fe8',
        green: '#57bd8c',
        amber: '#d7a24a',
        rose: '#e07a90',
        cyan: '#5aa9c8',
        indigo: '#7d8ce8',
        pink: '#c98bdb',
        teal: '#4fb8a4',
        orange: '#d88f6a',
        textPrimary: style.getPropertyValue('--text-primary').trim() || '#fff',
        textSecondary: style.getPropertyValue('--text-secondary').trim() || '#9ca3af',
        border: style.getPropertyValue('--border-color').trim() || '#374151',
        cardBg: style.getPropertyValue('--card-bg').trim() || '#1f2937',
        isDark
    };
}

const JOB_CHART_PALETTE = [
    '#6d9eff', '#5aa9e6', '#4fbfa8', '#7bc47f', '#d7a24a',
    '#e58aa1', '#a99cf5', '#c98bdb', '#e0b04f', '#8aa1b8',
    '#84c7e8', '#63b3a0', '#b3c46a', '#d88f6a', '#b6a4e8'
];

function destroyStorageCharts() {
    Object.values(storageCharts).forEach(chart => {
        if (chart) chart.destroy();
    });
    storageCharts = {};
}

async function loadStorage() {
    try {
        const data = await apiRequest('/storage/stats');
        renderStorageDashboard(data);
    } catch (error) {
        console.error('Failed to load storage:', error);
        showNotification('Failed to load storage stats', 'error');
    }
}

function renderStorageDashboard(data) {
    // Summary cards
    document.getElementById('stat-total-captures').textContent = data.captures_total_count.toLocaleString();
    document.getElementById('stat-total-videos').textContent = data.videos_total_count.toLocaleString();
    document.getElementById('stat-total-storage').textContent = formatBytes(data.captures_total_size + data.videos_total_size);
    document.getElementById('stat-disk-free').textContent = data.disk_total > 0 ? formatBytes(data.disk_free) : 'N/A';

    destroyStorageCharts();
    const colors = getChartColors();

    Chart.defaults.color = colors.textSecondary;
    Chart.defaults.borderColor = colors.border;

    renderDonutChart(data, colors);
    renderDiskChart(data, colors);
    renderJobChart(data, colors);
}

function renderDonutChart(data, colors) {
    const ctx = document.getElementById('storage-donut-chart');
    if (!ctx) return;

    const captureSize = data.captures_total_size;
    const videoSize = data.videos_total_size;

    if (captureSize === 0 && videoSize === 0) {
        storageCharts.donut = new Chart(ctx, {
            type: 'doughnut',
            data: {
                labels: ['No Data'],
                datasets: [{ data: [1], backgroundColor: [colors.border], borderWidth: 0 }]
            },
            options: {
                responsive: true,
                maintainAspectRatio: true,
                plugins: {
                    legend: { display: true, position: 'bottom', labels: { color: colors.textSecondary } },
                    tooltip: { enabled: false }
                }
            }
        });
        return;
    }

    storageCharts.donut = new Chart(ctx, {
        type: 'doughnut',
        data: {
            labels: [`Captures (${formatBytes(captureSize)})`, `Timelapses (${formatBytes(videoSize)})`],
            datasets: [{
                data: [captureSize, videoSize],
                backgroundColor: [colors.purple, colors.blue],
                borderWidth: 2,
                borderColor: colors.cardBg,
                hoverBorderColor: colors.cardBg
            }]
        },
        options: {
            responsive: true,
            maintainAspectRatio: true,
            cutout: '60%',
            plugins: {
                legend: { position: 'bottom', labels: { color: colors.textSecondary, padding: 16, usePointStyle: true, pointStyle: 'circle' } },
                tooltip: {
                    callbacks: {
                        label: (ctx) => {
                            const total = ctx.dataset.data.reduce((a, b) => a + b, 0);
                            const pct = total > 0 ? ((ctx.parsed / total) * 100).toFixed(1) : 0;
                            return ` ${ctx.label}: ${pct}%`;
                        }
                    }
                }
            }
        }
    });
}

function renderDiskChart(data, colors) {
    const ctx = document.getElementById('storage-disk-chart');
    if (!ctx) return;

    if (data.disk_total === 0) {
        storageCharts.disk = new Chart(ctx, {
            type: 'doughnut',
            data: {
                labels: ['Unavailable'],
                datasets: [{ data: [1], backgroundColor: [colors.border], borderWidth: 0 }]
            },
            options: {
                responsive: true,
                maintainAspectRatio: true,
                plugins: {
                    legend: { display: true, position: 'bottom', labels: { color: colors.textSecondary } },
                    tooltip: { enabled: false }
                }
            }
        });
        return;
    }

    const appUsed = data.captures_total_size + data.videos_total_size;
    const otherUsed = Math.max(0, data.disk_used - appUsed);
    const free = data.disk_free;

    storageCharts.disk = new Chart(ctx, {
        type: 'doughnut',
        data: {
            labels: [
                `Meteocam (${formatBytes(appUsed)})`,
                `Other (${formatBytes(otherUsed)})`,
                `Free (${formatBytes(free)})`
            ],
            datasets: [{
                data: [appUsed, otherUsed, free],
                backgroundColor: [colors.purple, colors.amber, colors.green],
                borderWidth: 2,
                borderColor: colors.cardBg,
                hoverBorderColor: colors.cardBg
            }]
        },
        options: {
            responsive: true,
            maintainAspectRatio: true,
            cutout: '60%',
            plugins: {
                legend: { position: 'bottom', labels: { color: colors.textSecondary, padding: 16, usePointStyle: true, pointStyle: 'circle' } },
                tooltip: {
                    callbacks: {
                        label: (ctx) => {
                            const pct = ((ctx.parsed / data.disk_total) * 100).toFixed(1);
                            return ` ${ctx.label}: ${pct}%`;
                        }
                    }
                }
            }
        }
    });
}

function renderJobChart(data, colors) {
    const ctx = document.getElementById('storage-job-chart');
    if (!ctx) return;

    const jobs = data.jobs.filter(j => j.total_size > 0);

    if (jobs.length === 0) {
        storageCharts.jobs = new Chart(ctx, {
            type: 'bar',
            data: { labels: ['No data'], datasets: [{ data: [0], backgroundColor: [colors.border] }] },
            options: { responsive: true, maintainAspectRatio: true, plugins: { legend: { display: false } } }
        });
        return;
    }

    const labels = jobs.map(j => j.job_name);
    const captureData = jobs.map(j => j.capture_size);
    const videoData = jobs.map(j => j.video_size);

    storageCharts.jobs = new Chart(ctx, {
        type: 'bar',
        data: {
            labels,
            datasets: [
                {
                    label: 'Captures',
                    data: captureData,
                    backgroundColor: colors.purple + 'cc',
                    borderColor: colors.purple,
                    borderWidth: 1,
                    borderRadius: 4
                },
                {
                    label: 'Timelapses',
                    data: videoData,
                    backgroundColor: colors.blue + 'cc',
                    borderColor: colors.blue,
                    borderWidth: 1,
                    borderRadius: 4
                }
            ]
        },
        options: {
            indexAxis: 'y',
            responsive: true,
            maintainAspectRatio: false,
            plugins: {
                legend: {
                    position: 'top',
                    labels: { color: colors.textSecondary, usePointStyle: true, pointStyle: 'circle', padding: 16 }
                },
                tooltip: {
                    callbacks: {
                        label: (ctx) => ` ${ctx.dataset.label}: ${formatBytes(ctx.parsed.x)}`
                    }
                }
            },
            scales: {
                x: {
                    stacked: true,
                    ticks: {
                        color: colors.textSecondary,
                        callback: (val) => formatBytes(val)
                    },
                    grid: { color: colors.border + '40' }
                },
                y: {
                    stacked: true,
                    ticks: { color: colors.textSecondary },
                    grid: { display: false }
                }
            }
        }
    });

    // Dynamically size bar chart height based on job count
    const container = ctx.closest('.storage-chart-wide');
    if (container) {
        const height = Math.max(200, jobs.length * 50 + 80);
        container.style.maxHeight = height + 'px';
        ctx.style.maxHeight = height + 'px';
    }
}

// Settings Functions
async function loadSettings() {
    const apiKeyInput = document.getElementById('api-key-display');
    if (!apiKeyInput) {
        console.error('API key input element not found');
        return;
    }
    
    try {
        const data = await apiRequest('/settings/api-key');
        apiKeyInput.value = data.api_key;
    } catch (error) {
        console.error('Failed to load settings:', error);
        showNotification('Failed to load settings', 'error');
    }
    
    // Sync time format toggle state
    updateTimeFormatButtons();
    // Sync date format toggle state
    updateDateFormatButtons();

    // Load theme presets
    renderThemePresets();

    // Load webhook settings
    loadWebhookSettings();
    // Load ntfy notification settings
    loadNtfySettings();
    // Load Sunsethue forecast settings
    loadSunsethueSettings();
    // Load YouTube upload settings
    loadYoutubeSettings();
    // Load YouTube live-stream cookie status
    loadYoutubeCookies();
    // Load weather unit system
    loadWeatherUnits();
    // Storage guard + backup/restore
    loadStorageGuard();
    loadUsers();
    const restoreInput = document.getElementById('restore-backup-file');
    if (restoreInput && !restoreInput._wired) {
        restoreInput._wired = true;
        restoreInput.addEventListener('change', () => restoreBackupFile(restoreInput));
    }
    loadTagManager();
    loadNamingPattern();
    
    // Load version and check for updates
    try {
        const ver = await apiRequest('/settings/version');
        const el = document.getElementById('app-version');
        if (el) el.textContent = `Meteocam v${ver.version}`;
        if (ver.update_available && ver.latest) {
            const badge = document.getElementById('update-badge');
            if (badge) {
                badge.textContent = `v${ver.latest} available`;
                badge.href = ver.release_url || 'https://github.com/emfa-cz/meteocam/releases';
                badge.style.display = '';
            }
        }
    } catch (e) { /* non-critical */ }
}

function updateTimeFormatButtons() {
    const current = getTimeFormat();
    const btn24 = document.getElementById('time-format-24');
    const btn12 = document.getElementById('time-format-12');
    if (btn24 && btn12) {
        btn24.className = current === '24' ? 'btn btn-sm btn-primary' : 'btn btn-sm btn-secondary';
        btn12.className = current === '12' ? 'btn btn-sm btn-primary' : 'btn btn-sm btn-secondary';
        btn24.setAttribute('aria-pressed', current === '24' ? 'true' : 'false');
        btn12.setAttribute('aria-pressed', current === '12' ? 'true' : 'false');
    }
}

function toggleTimeFormat(format) {
    setTimeFormat(format);
    updateTimeFormatButtons();
    // Refresh visible data to apply new format
    loadJobs();
    loadVideos();
    showNotification(`Time format set to ${format}-hour`, 'success');
}

const DATE_FORMAT_LABELS = {
    auto: 'Automatic (region)',
    us: 'US (MM/DD/YYYY)',
    eu: 'European (DD/MM/YYYY)',
    iso: 'ISO (YYYY-MM-DD)'
};

function updateDateFormatButtons() {
    const current = getDateFormat();
    ['auto', 'us', 'eu', 'iso'].forEach(fmt => {
        const btn = document.getElementById(`date-format-${fmt}`);
        if (btn) {
            const active = current === fmt;
            btn.className = active ? 'btn btn-sm btn-primary' : 'btn btn-sm btn-secondary';
            btn.setAttribute('aria-pressed', active ? 'true' : 'false');
        }
    });
}

function toggleDateFormat(format) {
    setDateFormat(format);
    updateDateFormatButtons();
    // Refresh visible data to apply new format
    loadJobs();
    loadVideos();
    showNotification(`Date format set to ${DATE_FORMAT_LABELS[format] || format}`, 'success');
}

// Weather units (metric / imperial) — stored server-side because capture-time
// weather is written into every snapshot with these units.
let _weatherUnits = 'metric';

async function loadWeatherUnits() {
    try {
        const data = await apiRequest('/settings/weather');
        _weatherUnits = data.units === 'imperial' ? 'imperial' : 'metric';
    } catch (error) {
        _weatherUnits = 'metric';
    }
    updateWeatherUnitsButtons();
}

function updateWeatherUnitsButtons() {
    const apply = (id, active) => {
        const btn = document.getElementById(id);
        if (!btn) return;
        btn.className = active ? 'btn btn-sm btn-primary' : 'btn btn-sm btn-secondary';
        btn.setAttribute('aria-pressed', active ? 'true' : 'false');
    };
    apply('weather-units-metric', _weatherUnits === 'metric');
    apply('weather-units-imperial', _weatherUnits === 'imperial');
}

async function saveWeatherUnits(units) {
    if (units === _weatherUnits) return;
    try {
        const data = await apiRequest('/settings/weather', {
            method: 'PUT',
            body: { units },
        });
        _weatherUnits = data.units === 'imperial' ? 'imperial' : 'metric';
        updateWeatherUnitsButtons();
        showNotification(
            `Weather units set to ${_weatherUnits === 'imperial' ? 'imperial (°F, mph)' : 'metric (°C, km/h)'}`,
            'success'
        );
    } catch (error) {
        showNotification(error.message || 'Failed to save weather units', 'error');
    }
}

async function copyApiKey() {
    const input = document.getElementById('api-key-display');
    try {
        await navigator.clipboard.writeText(input.value);
        showNotification('API key copied to clipboard', 'success');
    } catch (error) {
        // Fallback for older browsers
        input.select();
        document.execCommand('copy');
        showNotification('API key copied to clipboard', 'success');
    }
}

async function regenerateApiKey() {
    confirmAction(
        'Are you sure you want to regenerate the API key? This will invalidate the current key and any external integrations using it will need to be updated.',
        async () => {
            try {
                const data = await apiRequest('/settings/api-key/regenerate', { method: 'POST' });
                document.getElementById('api-key-display').value = data.api_key;
                showNotification('API key regenerated successfully', 'success');
            } catch (error) {
                console.error('Failed to regenerate API key:', error);
                showNotification('Failed to regenerate API key', 'error');
            }
        }
    );
}

// Webhook Settings Functions
let webhookDirty = false;
let webhookSnapshot = null;

function getWebhookCurrentValues() {
    return {
        url: document.getElementById('webhook-url').value.trim(),
        enabled: document.getElementById('webhook-enabled').checked,
        template: document.getElementById('webhook-template').value.trim(),
        events: [...document.querySelectorAll('.webhook-event-cb:checked')].map(cb => cb.value).sort().join(','),
    };
}

function markWebhookDirty() {
    if (webhookSnapshot) {
        const cur = getWebhookCurrentValues();
        webhookDirty = cur.url !== webhookSnapshot.url
            || cur.enabled !== webhookSnapshot.enabled
            || cur.template !== webhookSnapshot.template
            || cur.events !== webhookSnapshot.events;
    } else {
        webhookDirty = true;
    }
    const btn = document.getElementById('webhook-save-btn');
    if (btn) btn.disabled = !webhookDirty;
    updateWebhookToggleState();
}

function updateWebhookToggleState() {
    const url = document.getElementById('webhook-url').value.trim();
    const toggle = document.getElementById('webhook-enabled');
    if (!url) {
        toggle.disabled = true;
        toggle.checked = false;
    } else {
        toggle.disabled = false;
    }
}

async function loadWebhookSettings() {
    try {
        const data = await apiRequest('/settings/webhook');
        document.getElementById('webhook-url').value = data.webhook_url || '';
        document.getElementById('webhook-enabled').checked = data.webhook_enabled;
        document.getElementById('webhook-template').value = data.webhook_payload_template || '{"title": "{title}", "message": "{message}"}';
        // Load event filters — if empty array, check all (backwards-compatible default)
        const events = data.webhook_events || [];
        document.querySelectorAll('.webhook-event-cb').forEach(cb => {
            cb.checked = events.length === 0 || events.includes(cb.value);
        });
        updateWebhookToggleState();
        webhookSnapshot = getWebhookCurrentValues();
        webhookDirty = false;
        const btn = document.getElementById('webhook-save-btn');
        if (btn) btn.disabled = true;
    } catch (error) {
        console.error('Failed to load webhook settings:', error);
    }
}

function isValidWebhookUrl(url) {
    if (!url.startsWith('http://') && !url.startsWith('https://')) return false;
    try {
        const parsed = new URL(url);
        return parsed.hostname.length > 0;
    } catch { return false; }
}

async function saveWebhookSettings() {
    const url = document.getElementById('webhook-url').value.trim();
    const template = document.getElementById('webhook-template').value.trim();
    const defaultTemplate = '{"title": "{title}", "message": "{message}"}';

    if (url && !isValidWebhookUrl(url)) {
        showNotification('Webhook URL must be a valid http:// or https:// URL', 'error');
        return;
    }

    const settings = {
        webhook_enabled: document.getElementById('webhook-enabled').checked && !!url,
        webhook_url: url,
        webhook_payload_template: template || defaultTemplate,
        webhook_events: [...document.querySelectorAll('.webhook-event-cb:checked')].map(cb => cb.value),
    };

    // If template was empty, update the textarea to show the default
    if (!template) {
        document.getElementById('webhook-template').value = defaultTemplate;
    }

    // Validate JSON template
    try {
        const testPayload = settings.webhook_payload_template
            .replace(/\{job_name\}/g, 'test')
            .replace(/\{job_id\}/g, '0')
            .replace(/\{failure_count\}/g, '3')
            .replace(/\{error_message\}/g, 'test')
            .replace(/\{title\}/g, 'test')
            .replace(/\{message\}/g, 'test');
        JSON.parse(testPayload);
    } catch (e) {
        showNotification('Payload template must produce valid JSON', 'error');
        return;
    }

    try {
        await apiRequest('/settings/webhook', {
            method: 'PUT',
            body: settings
        });
        webhookSnapshot = getWebhookCurrentValues();
        webhookDirty = false;
        const btn = document.getElementById('webhook-save-btn');
        if (btn) btn.disabled = true;
        showNotification('Webhook settings saved', 'success');
    } catch (error) {
        console.error('Failed to save webhook settings:', error);
        showNotification('Failed to save webhook settings', 'error');
    }
}

async function testWebhook() {
    const url = document.getElementById('webhook-url').value.trim();
    const template = document.getElementById('webhook-template').value;

    if (!url) {
        showNotification('Enter a webhook URL first', 'error');
        return;
    }

    if (!isValidWebhookUrl(url)) {
        showNotification('Webhook URL must be a valid http:// or https:// URL', 'error');
        return;
    }

    try {
        const data = await apiRequest('/settings/webhook/test', {
            method: 'POST',
            body: { url, payload_template: template }
        });
        showNotification(data.message, data.success ? 'success' : 'error');
    } catch (error) {
        console.error('Webhook test failed:', error);
        showNotification('Webhook test failed', 'error');
    }
}

// ntfy Settings Functions
let ntfyDirty = false;
let ntfySnapshot = null;

function getNtfyCurrentValues() {
    return {
        server: document.getElementById('ntfy-server').value.trim(),
        topic: document.getElementById('ntfy-topic').value.trim(),
        token: document.getElementById('ntfy-token').value.trim(),
        enabled: document.getElementById('ntfy-enabled').checked,
    };
}

function markNtfyDirty() {
    if (ntfySnapshot) {
        const cur = getNtfyCurrentValues();
        ntfyDirty = cur.server !== ntfySnapshot.server
            || cur.topic !== ntfySnapshot.topic
            || cur.token !== ntfySnapshot.token
            || cur.enabled !== ntfySnapshot.enabled;
    } else {
        ntfyDirty = true;
    }
    const btn = document.getElementById('ntfy-save-btn');
    if (btn) btn.disabled = !ntfyDirty;
}

async function loadNtfySettings() {
    try {
        const data = await apiRequest('/settings/ntfy');
        document.getElementById('ntfy-server').value = data.ntfy_server || 'https://ntfy.sh';
        document.getElementById('ntfy-topic').value = data.ntfy_topic || '';
        document.getElementById('ntfy-token').value = data.ntfy_token || '';
        document.getElementById('ntfy-enabled').checked = !!data.ntfy_enabled;
        ntfySnapshot = getNtfyCurrentValues();
        ntfyDirty = false;
        const btn = document.getElementById('ntfy-save-btn');
        if (btn) btn.disabled = true;
    } catch (error) {
        console.error('Failed to load ntfy settings:', error);
    }
}

async function saveNtfySettings() {
    const values = getNtfyCurrentValues();
    if (values.server && !isValidWebhookUrl(values.server)) {
        showNotification('ntfy server must be a valid http:// or https:// URL', 'error');
        return;
    }
    if (values.enabled && !values.topic) {
        showNotification('Enter an ntfy topic first', 'error');
        return;
    }
    try {
        await apiRequest('/settings/ntfy', {
            method: 'PUT',
            body: {
                ntfy_enabled: values.enabled && !!values.topic,
                ntfy_server: values.server || 'https://ntfy.sh',
                ntfy_topic: values.topic,
                ntfy_token: values.token,
            }
        });
        ntfySnapshot = getNtfyCurrentValues();
        ntfyDirty = false;
        const btn = document.getElementById('ntfy-save-btn');
        if (btn) btn.disabled = true;
        showNotification('ntfy settings saved', 'success');
    } catch (error) {
        console.error('Failed to save ntfy settings:', error);
        showNotification('Failed to save ntfy settings', 'error');
    }
}

async function testNtfy() {
    const values = getNtfyCurrentValues();
    if (!values.topic) {
        showNotification('Enter an ntfy topic first', 'error');
        return;
    }
    try {
        const data = await apiRequest('/settings/ntfy/test', {
            method: 'POST',
            body: { server: values.server || 'https://ntfy.sh', topic: values.topic, token: values.token }
        });
        showNotification(data.message, data.success ? 'success' : 'error');
    } catch (error) {
        console.error('ntfy test failed:', error);
        showNotification('ntfy test failed', 'error');
    }
}

// Sunsethue Forecasts Settings Functions
let sunsethueDirty = false;
let sunsethueSnapshot = null;

function getSunsethueCurrentValues() {
    return {
        api_key: document.getElementById('sunsethue-api-key').value.trim(),
    };
}

function markSunsethueDirty() {
    if (sunsethueSnapshot) {
        const cur = getSunsethueCurrentValues();
        sunsethueDirty = cur.api_key !== sunsethueSnapshot.api_key;
    } else {
        sunsethueDirty = true;
    }
    const btn = document.getElementById('sunsethue-save-btn');
    if (btn) btn.disabled = !sunsethueDirty;
}

async function loadSunsethueSettings() {
    try {
        const data = await apiRequest('/settings/sunsethue');
        document.getElementById('sunsethue-api-key').value = data.api_key || '';
        sunsethueSnapshot = getSunsethueCurrentValues();
        sunsethueDirty = false;
        const btn = document.getElementById('sunsethue-save-btn');
        if (btn) btn.disabled = true;
    } catch (error) {
        console.error('Failed to load Sunsethue settings:', error);
    }
}

async function saveSunsethueSettings() {
    const values = getSunsethueCurrentValues();
    try {
        await apiRequest('/settings/sunsethue', {
            method: 'PUT',
            body: { api_key: values.api_key },
        });
        sunsethueSnapshot = getSunsethueCurrentValues();
        sunsethueDirty = false;
        const btn = document.getElementById('sunsethue-save-btn');
        if (btn) btn.disabled = true;
        showNotification('Sunsethue settings saved', 'success');
    } catch (error) {
        console.error('Failed to save Sunsethue settings:', error);
        showNotification('Failed to save Sunsethue settings', 'error');
    }
}

async function testSunsethue() {
    const values = getSunsethueCurrentValues();
    if (!values.api_key) {
        showNotification('Enter a Sunsethue API key first', 'error');
        return;
    }
    try {
        const data = await apiRequest('/settings/sunsethue/test', {
            method: 'POST',
            body: { api_key: values.api_key },
        });
        showNotification(data.message, data.success ? 'success' : 'error');
    } catch (error) {
        console.error('Sunsethue test failed:', error);
        showNotification('Sunsethue test failed', 'error');
    }
}

// YouTube Upload Settings Functions
let youtubeSnapshot = null;

function getYoutubeCurrentValues() {
    return {
        client_id: document.getElementById('youtube-client-id').value.trim(),
        client_secret: document.getElementById('youtube-client-secret').value.trim(),
        refresh_token: document.getElementById('youtube-refresh-token').value.trim(),
    };
}

function markYoutubeDirty() {
    const btn = document.getElementById('youtube-save-btn');
    if (!youtubeSnapshot) {
        if (btn) btn.disabled = false;
        return;
    }
    const cur = getYoutubeCurrentValues();
    const dirty = Object.keys(cur).some(k => cur[k] !== youtubeSnapshot[k]);
    if (btn) btn.disabled = !dirty;
}

async function loadYoutubeSettings() {
    try {
        const data = await apiRequest('/settings/youtube');
        document.getElementById('youtube-client-id').value = data.client_id || '';
        document.getElementById('youtube-client-secret').value = data.client_secret || '';
        document.getElementById('youtube-refresh-token').value = data.refresh_token || '';
        youtubeSnapshot = getYoutubeCurrentValues();
        const btn = document.getElementById('youtube-save-btn');
        if (btn) btn.disabled = true;
    } catch (error) {
        console.error('Failed to load YouTube settings:', error);
    }
}

async function saveYoutubeSettings() {
    const values = getYoutubeCurrentValues();
    try {
        await apiRequest('/settings/youtube', { method: 'PUT', body: values });
        youtubeSnapshot = getYoutubeCurrentValues();
        const btn = document.getElementById('youtube-save-btn');
        if (btn) btn.disabled = true;
        showNotification('YouTube settings saved', 'success');
    } catch (error) {
        console.error('Failed to save YouTube settings:', error);
        showNotification('Failed to save YouTube settings', 'error');
    }
}

async function testYoutube() {
    const values = getYoutubeCurrentValues();
    if (!values.client_id || !values.client_secret || !values.refresh_token) {
        showNotification('Fill in the client ID, client secret and refresh token first', 'error');
        return;
    }
    try {
        const data = await apiRequest('/settings/youtube/test', { method: 'POST', body: values });
        showNotification(data.message, data.success ? 'success' : 'error');
    } catch (error) {
        console.error('YouTube test failed:', error);
        showNotification('YouTube test failed', 'error');
    }
}

// YouTube live-stream cookies ("Sign in to confirm you're not a bot")
function setYoutubeCookieStatus(data) {
    const pathEl = document.getElementById('youtube-cookies-path');
    if (pathEl && data.path) pathEl.textContent = data.path;

    const statusEl = document.getElementById('youtube-cookies-status');
    if (!statusEl) return;
    if (!data.configured) {
        statusEl.textContent = 'No cookies stored — live streams are resolved anonymously.';
        return;
    }
    const parts = [`${data.youtube_cookie_count} YouTube/Google cookie${data.youtube_cookie_count === 1 ? '' : 's'}`];
    if (!data.login_cookie_count) {
        parts.push('no login session found — export cookies while signed in');
    }
    if (data.updated_at) {
        const when = new Date(data.updated_at);
        if (!isNaN(when)) parts.push(`uploaded ${when.toLocaleString()}`);
    }
    statusEl.textContent = parts.join(' · ');
}

async function loadYoutubeCookies() {
    try {
        setYoutubeCookieStatus(await apiRequest('/settings/youtube-cookies'));
    } catch (error) {
        console.error('Failed to load YouTube cookie status:', error);
    }
}

async function saveYoutubeCookies() {
    const input = document.getElementById('youtube-cookies');
    const cookies = (input?.value || '').trim();
    if (!cookies) {
        showNotification('Paste the contents of a cookies.txt file first', 'error');
        return;
    }
    try {
        const data = await apiRequest('/settings/youtube-cookies', { method: 'PUT', body: { cookies } });
        if (input) input.value = '';
        setYoutubeCookieStatus(data);
        showNotification(data.message || 'Cookies saved', data.login_cookie_count ? 'success' : 'warning');
    } catch (error) {
        console.error('Failed to save YouTube cookies:', error);
        showNotification(error.message || 'Failed to save YouTube cookies', 'error');
    }
}

function removeYoutubeCookies() {
    confirmAction(
        'Remove the stored YouTube cookies? Live-stream captures will go back to anonymous resolution.',
        async () => {
            try {
                const data = await apiRequest('/settings/youtube-cookies', { method: 'DELETE' });
                setYoutubeCookieStatus(data);
                showNotification('YouTube cookies removed', 'success');
            } catch (error) {
                console.error('Failed to remove YouTube cookies:', error);
                showNotification(error.message || 'Failed to remove YouTube cookies', 'error');
            }
        }
    );
}

// =============================================================================
// Storage guard & backup/restore (Settings page)
// =============================================================================
let storageGuardSnapshot = null;

function markStorageGuardDirty() {
    const el = document.getElementById('storage-min-free');
    const btn = document.getElementById('storage-guard-save-btn');
    if (!el || !btn) return;
    btn.disabled = storageGuardSnapshot !== null && (parseFloat(el.value || '0') || 0) === storageGuardSnapshot;
}

async function loadStorageGuard() {
    try {
        const data = await apiRequest('/settings/storage-guard');
        const el = document.getElementById('storage-min-free');
        if (el) el.value = data.min_free_gb ?? 0;
        storageGuardSnapshot = data.min_free_gb ?? 0;
        const btn = document.getElementById('storage-guard-save-btn');
        if (btn) btn.disabled = true;
    } catch (error) {
        console.error('Failed to load storage guard:', error);
    }
}

async function saveStorageGuard() {
    const el = document.getElementById('storage-min-free');
    const value = Math.max(0, parseFloat(el?.value || '0') || 0);
    try {
        await apiRequest('/settings/storage-guard', { method: 'PUT', body: { min_free_gb: value } });
        storageGuardSnapshot = value;
        const btn = document.getElementById('storage-guard-save-btn');
        if (btn) btn.disabled = true;
        showNotification('Storage guard saved', 'success');
    } catch (error) {
        showNotification('Failed to save storage guard', 'error');
    }
}

function downloadBackup() {
    window.location.href = `${API_BASE}/settings/backup`;
}

async function restoreBackupFile(input) {
    const file = input?.files?.[0];
    if (!file) return;
    input.value = '';
    confirmAction(
        'Restoring replaces the whole database (jobs, capture metadata, settings) with the backup. Continue?',
        async () => {
            const formData = new FormData();
            formData.append('file', file);
            try {
                const res = await fetch(`${API_BASE}/settings/restore`, { method: 'POST', body: formData });
                const data = await res.json().catch(() => ({}));
                if (!res.ok) throw new Error(data.detail || 'Restore failed');
                showNotification(data.message || 'Backup restored — reloading…', 'success');
                setTimeout(() => window.location.reload(), 2000);
            } catch (error) {
                showNotification(error.message || 'Restore failed', 'error');
            }
        }
    );
}

// =============================================================================
// User accounts (Settings > Security, admin only)
// =============================================================================

async function loadUsers() {
    const block = document.getElementById('users-admin-block');
    const list = document.getElementById('users-list');
    if (!block || !list) return;
    try {
        const users = await apiRequest('/settings/users');
        block.style.display = 'block';
        const me = window._currentUser?.username || '';
        list.innerHTML = users.map(u => `
            <div class="flex-between" style="padding:0.5rem 0.6rem; background:var(--bg-color); border-radius:var(--radius-sm); margin-bottom:0.4rem; gap:0.5rem; flex-wrap:wrap;">
                <div style="flex:1; min-width:120px;">
                    <strong>${escapeHtml(u.username)}</strong>
                    ${u.username === me ? '<small style="color:var(--text-secondary);"> (you)</small>' : ''}
                </div>
                <select class="form-control" style="flex:0 0 110px; font-size:0.8rem;" onchange="updateUserRole(${u.id}, this.value)" ${u.username === me ? 'disabled' : ''}>
                    <option value="viewer" ${u.role === 'viewer' ? 'selected' : ''}>Viewer</option>
                    <option value="admin" ${u.role === 'admin' ? 'selected' : ''}>Admin</option>
                </select>
                <button class="btn btn-sm btn-secondary" style="font-size:0.75rem;" onclick="resetUserPassword(${u.id}, '${escapeAttr(u.username)}')">Reset password</button>
                <button class="btn btn-sm btn-danger" style="font-size:0.75rem;" ${u.username === me ? 'disabled' : ''} onclick="confirmDeleteUser(${u.id}, '${escapeAttr(u.username)}')">Delete</button>
            </div>`).join('');
    } catch (error) {
        // Viewer accounts get a 403 here — hide the whole block
        block.style.display = 'none';
    }
}

async function addUserAccount() {
    const username = document.getElementById('new-user-username')?.value.trim();
    const password = document.getElementById('new-user-password')?.value;
    const role = document.getElementById('new-user-role')?.value || 'viewer';
    if (!username) {
        showNotification('Enter a username', 'error');
        return;
    }
    if (!password || password.length < 8) {
        showNotification('Password must be at least 8 characters', 'error');
        return;
    }
    try {
        await apiRequest('/settings/users', { method: 'POST', body: { username, password, role } });
        document.getElementById('new-user-username').value = '';
        document.getElementById('new-user-password').value = '';
        showNotification(`User '${username}' created`, 'success');
        loadUsers();
    } catch (error) {
        showNotification(error.message || 'Failed to create user', 'error');
    }
}

async function updateUserRole(userId, role) {
    try {
        await apiRequest(`/settings/users/${userId}`, { method: 'PATCH', body: { role } });
        showNotification('Role updated', 'success');
        loadUsers();
    } catch (error) {
        showNotification(error.message || 'Failed to update role', 'error');
        loadUsers();
    }
}

function confirmDeleteUser(userId, username) {
    confirmAction(`Delete the user '${username}'? They will be signed out everywhere.`, async () => {
        try {
            await apiRequest(`/settings/users/${userId}`, { method: 'DELETE' });
            showNotification(`User '${username}' deleted`, 'success');
            loadUsers();
        } catch (error) {
            showNotification(error.message || 'Failed to delete user', 'error');
        }
    });
}

async function resetUserPassword(userId, username) {
    const password = window.prompt(`New password for '${username}' (min 8 characters):`);
    if (!password) return;
    try {
        const data = await apiRequest(`/settings/users/${userId}/password`, {
            method: 'POST',
            body: { new_password: password },
        });
        showNotification(data.message || 'Password updated', 'success');
    } catch (error) {
        showNotification(error.message || 'Failed to reset password', 'error');
    }
}

// =============================================================================
// Weather & Location helpers
// =============================================================================
const _geoResults = {};

async function searchLocation(queryId, resultsId, latId, lonId) {
    const query = document.getElementById(queryId)?.value.trim();
    const container = document.getElementById(resultsId);
    if (!container) return;
    if (!query) { container.style.display = 'none'; return; }

    container.style.display = 'block';
    container.innerHTML = '<small style="color:var(--text-secondary);">Searching…</small>';
    try {
        const data = await apiRequest('/weather/geocode', { query: { q: query } });
        const results = data.results || [];
        _geoResults[resultsId] = results;
        if (!results.length) {
            container.innerHTML = '<small style="color:var(--text-secondary);">No matches found</small>';
            return;
        }
        container.innerHTML = results.map((r, i) => {
            const label = [r.name, r.admin1, r.country].filter(Boolean).join(', ');
            return `<button type="button" class="btn btn-secondary" style="font-size:0.8rem; display:block; width:100%; text-align:left; margin-bottom:0.25rem;" onclick="applyLocation(${i}, '${resultsId}', '${latId}', '${lonId}')">${escapeHtml(label)} <small style="color:var(--text-secondary);">${r.latitude.toFixed(3)}, ${r.longitude.toFixed(3)}</small></button>`;
        }).join('');
    } catch (error) {
        console.error('Location search failed:', error);
        container.innerHTML = '<small style="color:var(--text-secondary);">Search failed</small>';
    }
}

function applyLocation(index, resultsId, latId, lonId) {
    const result = (_geoResults[resultsId] || [])[index];
    if (!result) return;
    const lat = document.getElementById(latId);
    const lon = document.getElementById(lonId);
    if (lat) {
        lat.value = result.latitude;
        lat.dispatchEvent(new Event('input', { bubbles: true }));
    }
    if (lon) {
        lon.value = result.longitude;
        lon.dispatchEvent(new Event('input', { bubbles: true }));
    }
    const container = document.getElementById(resultsId);
    if (container) { container.style.display = 'none'; container.innerHTML = ''; }
}

async function previewWeather(latId, lonId, previewId) {
    const lat = parseFloat(document.getElementById(latId)?.value);
    const lon = parseFloat(document.getElementById(lonId)?.value);
    const box = document.getElementById(previewId);
    if (!box) return;
    if (!Number.isFinite(lat) || !Number.isFinite(lon)) {
        showNotification('Enter a latitude and longitude first', 'error');
        return;
    }
    box.style.display = 'block';
    box.textContent = 'Loading weather…';
    try {
        const data = await apiRequest('/weather/current', { query: { latitude: lat, longitude: lon } });
        const w = data.weather || {};
        box.textContent = [
            w.conditions || '—',
            `${w.temp || '—'} (feels ${w.feels_like || '—'})`,
            `wind ${w.wind || '—'} ${w.wind_dir || ''}`.trim() + ` · gusts ${w.gusts || '—'}`,
            `humidity ${w.humidity || '—'} · dew ${w.dew_point || '—'}`,
            w.pressure || '—',
            `clouds ${w.clouds || '—'} · cloud base ${w.cloud_base || '—'} (estimated) · rain ${w.precip || '—'}`,
            `UV ${w.uv || '—'} · visibility ${w.visibility || '—'}`,
        ].join(' · ');
    } catch (error) {
        box.textContent = 'Weather lookup failed';
    }
}

// =============================================================================
// Encoder options (shared by the job forms and the build dialog)
// =============================================================================

let _encodersLoaded = false;
let _encoderInfo = { encoders: [], auto: 'libx264' };

async function loadEncoderOptions(force = false) {
    if (_encodersLoaded && !force) {
        applyEncoderOptions();
        return;
    }
    try {
        const data = await apiRequest('/videos/encoders');
        _encoderInfo = { encoders: data.encoders || [], auto: data.auto || 'libx264' };
        _encodersLoaded = true;
    } catch (error) {
        console.error('Failed to load encoders:', error);
        return;
    }
    applyEncoderOptions();
}

function applyEncoderOptions() {
    const optionsHtml = '<option value="auto">Auto (best available)</option>' + _encoderInfo.encoders.map(e =>
        `<option value="${e.id}"${e.available ? '' : ' disabled'}>${e.label}${e.available ? '' : ' — unavailable'}</option>`
    ).join('');
    const autoLabel = (_encoderInfo.encoders.find(e => e.id === _encoderInfo.auto) || {}).label || _encoderInfo.auto;

    for (const id of ['auto_build_encoder', 'edit_auto_build_encoder', 'video_encoder', 'edit_video_encoder', 'merge_video_encoder']) {
        const sel = document.getElementById(id);
        if (!sel) continue;
        const current = sel.value || 'auto';
        sel.innerHTML = optionsHtml;
        sel.value = [...sel.options].some(o => o.value === current) ? current : 'auto';
    }
    for (const hintId of ['encoder-hint', 'edit-encoder-hint', 'edit-video-encoder-hint', 'merge-video-encoder-hint']) {
        const hint = document.getElementById(hintId);
        if (hint) hint.textContent = `Auto currently uses: ${autoLabel}`;
    }
}

// =============================================================================
// Tags Manager & Tag Picker
// =============================================================================

let allTags = [];

const TAG_COLORS = [
    '#ef4444', '#f97316', '#f59e0b', '#eab308',
    '#22c55e', '#10b981', '#14b8a6', '#06b6d4',
    '#3b82f6', '#6366f1', '#8b5cf6', '#a855f7',
    '#ec4899', '#f43f5e', '#78716c', '#64748b'
];

function colorSwatchHTML(containerId, selectedColor) {
    return `<div class="color-swatch-row" id="${containerId}">${TAG_COLORS.map(c =>
        `<span class="color-swatch${c === selectedColor ? ' selected' : ''}" style="background:${c};" data-color="${c}" onclick="selectSwatch(this)"></span>`
    ).join('')}</div>`;
}

function selectSwatch(el) {
    el.parentElement.querySelectorAll('.color-swatch').forEach(s => s.classList.remove('selected'));
    el.classList.add('selected');
}

function getSwatchColor(containerId, fallback = '#6366f1') {
    const selected = document.querySelector(`#${containerId} .color-swatch.selected`);
    return selected ? selected.dataset.color : fallback;
}

async function loadTagManager() {
    try {
        allTags = await apiRequest('/tags/');
        renderTagList();
        // Render create swatches if not already populated
        const swatchContainer = document.getElementById('tag-create-swatches');
        if (swatchContainer && !swatchContainer.children.length) {
            swatchContainer.innerHTML = TAG_COLORS.map(c =>
                `<span class="color-swatch${c === '#6366f1' ? ' selected' : ''}" style="background:${c};" data-color="${c}" onclick="selectSwatch(this)"></span>`
            ).join('');
        }
    } catch (error) {
        console.error('Failed to load tags:', error);
    }
}

function renderTagList() {
    const container = document.getElementById('tag-list');
    if (!container) return;

    if (allTags.length === 0) {
        container.innerHTML = '<div style="color: var(--text-secondary); font-size: 0.85rem; padding: 0.5rem;">No tags yet. Create one above.</div>';
        return;
    }

    container.innerHTML = allTags.map(tag => `
        <div class="tag-list-item" data-tag-id="${tag.id}">
            <span class="tag-chip" style="background: ${tag.color}22; color: ${tag.color}; border: 1px solid ${tag.color}44;">
                <span style="width:8px;height:8px;border-radius:50%;background:${tag.color};display:inline-block;"></span>
                ${escapeHtml(tag.name)}
            </span>
            <span class="tag-usage">${tag.job_count} job${tag.job_count !== 1 ? 's' : ''}, ${tag.video_count} video${tag.video_count !== 1 ? 's' : ''}</span>
            <span class="tag-actions">
                <button onclick="editTagInline(${tag.id})" title="Edit" class="tag-action-btn">
                    <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M17 3a2.85 2.85 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5Z"/></svg>
                </button>
                <button onclick="deleteTag(${tag.id}, '${escapeAttr(tag.name)}')" title="Delete" class="tag-action-btn tag-action-delete">
                    <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18"/><path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6"/></svg>
                </button>
            </span>
        </div>
    `).join('');
}

async function createTag() {
    const nameInput = document.getElementById('tag-create-name');
    const color = getSwatchColor('tag-create-swatches');
    const name = nameInput.value.trim();
    if (!name) {
        showNotification('Enter a tag name', 'error');
        return;
    }
    try {
        await apiRequest('/tags/', {
            method: 'POST',
            body: { name, color }
        });
        nameInput.value = '';
        await loadTagManager();
        showNotification(`Tag "${name}" created`);
    } catch (error) {
        showNotification(error.message || 'Failed to create tag', 'error');
    }
}

function editTagInline(tagId) {
    const tag = allTags.find(t => t.id === tagId);
    if (!tag) return;

    const item = document.querySelector(`.tag-list-item[data-tag-id="${tagId}"]`);
    if (!item) return;

    item.innerHTML = `
        <input type="text" class="form-control" value="${escapeAttr(tag.name)}" id="tag-edit-name-${tagId}" style="flex:1;max-width:150px;font-size:0.85rem;padding:0.25rem 0.5rem;">
        ${colorSwatchHTML(`tag-edit-swatches-${tagId}`, tag.color)}
        <button class="btn btn-sm btn-accent" onclick="saveTagEdit(${tagId})">Save</button>
        <button class="btn btn-sm btn-secondary" onclick="renderTagList()">Cancel</button>
    `;
    document.getElementById(`tag-edit-name-${tagId}`).focus();
}

async function saveTagEdit(tagId) {
    const name = document.getElementById(`tag-edit-name-${tagId}`).value.trim();
    const color = getSwatchColor(`tag-edit-swatches-${tagId}`);
    if (!name) {
        showNotification('Tag name cannot be empty', 'error');
        return;
    }
    try {
        await apiRequest(`/tags/${tagId}`, {
            method: 'PUT',
            body: { name, color }
        });
        await loadTagManager();
        showNotification('Tag updated');
    } catch (error) {
        showNotification(error.message || 'Failed to update tag', 'error');
    }
}

async function deleteTag(tagId, tagName) {
    confirmAction(`Delete tag "${tagName}"? It will be removed from all jobs and timelapses.`, async () => {
        try {
            await apiRequest(`/tags/${tagId}`, { method: 'DELETE' });
            await loadTagManager();
            showNotification(`Tag "${tagName}" deleted`);
        } catch (error) {
            showNotification('Failed to delete tag', 'error');
        }
    });
}

// Tag chip HTML helper
function tagChipHTML(tag, small = false) {
    const sizeStyle = small ? 'font-size:0.6rem;padding:0.1rem 0.4rem;' : '';
    return `<span class="tag-chip" style="${sizeStyle}background:${tag.color}22;color:${tag.color};border:1px solid ${tag.color}44;">
        <span style="width:6px;height:6px;border-radius:50%;background:${tag.color};display:inline-block;"></span>
        ${escapeHtml(tag.name)}</span>`;
}

// Tag picker for modals — renders all tags, toggles selection on click
// onToggle(tagIds): optional callback fired after every toggle (for auto-save)
function renderTagPicker(containerId, selectedTagIds = [], onToggle = null) {
    const container = document.getElementById(containerId);
    if (!container) return;

    container._tagOnToggle = onToggle;
    container._tagPickerId = containerId;

    container.innerHTML = allTags.map(tag => {
        const isSelected = selectedTagIds.includes(tag.id);
        return `<span class="tag-chip ${isSelected ? 'selected' : ''}" data-tag-id="${tag.id}"
            style="background:${tag.color}22;color:${tag.color};border:1px solid ${tag.color}44;cursor:pointer;opacity:${isSelected ? '1' : '0.4'};"
            onclick="toggleTagInPicker(this)">
            <span style="width:6px;height:6px;border-radius:50%;background:${tag.color};display:inline-block;"></span>
            ${escapeHtml(tag.name)}</span>`;
    }).join('');

    // Render footer: form always in flow (reserves height), button overlays it
    let footer = container.parentElement.querySelector('.tag-picker-footer');
    if (!footer) {
        footer = document.createElement('div');
        footer.className = 'tag-picker-footer';
        container.parentElement.appendChild(footer);
    }
    const swatchesHTML = TAG_COLORS.map(c =>
        `<span class="color-swatch${c === '#6366f1' ? ' selected' : ''}" style="background:${c};" data-color="${c}" onclick="selectSwatch(this)"></span>`
    ).join('');
    footer.innerHTML = `
        <span class="tag-create-btn" onclick="showInlineTagCreate('${containerId}')" title="Create new tag">＋ New Tag</span>
        <div class="tag-inline-form" style="visibility:hidden;">
            <input type="text" class="form-control" placeholder="New tag name..." maxlength="50" tabindex="-1">
            <div class="color-swatch-row">${swatchesHTML}</div>
            <button type="button" class="btn btn-accent btn-sm" tabindex="-1">Add Tag</button>
            <button type="button" class="btn btn-secondary btn-sm" tabindex="-1">Cancel</button>
        </div>
    `;
}

function showInlineTagCreate(containerId) {
    const container = document.getElementById(containerId);
    if (!container) return;
    const footer = container.parentElement.querySelector('.tag-picker-footer');
    if (!footer) return;
    const btn = footer.querySelector('.tag-create-btn');
    const form = footer.querySelector('.tag-inline-form');
    if (!form || !btn) return;

    btn.style.display = 'none';
    form.style.visibility = 'visible';

    // Wire up the buttons now that form is active
    const input = form.querySelector('input');
    input.removeAttribute('tabindex');
    form.querySelectorAll('button').forEach(b => b.removeAttribute('tabindex'));
    const addBtn = form.querySelectorAll('button')[0];
    const cancelBtn = form.querySelectorAll('button')[1];
    addBtn.onclick = () => submitInlineTag(containerId);
    cancelBtn.onclick = () => cancelInlineTagCreate(containerId);
    input.focus();
    if (!input._keydownHandler) {
        input._keydownHandler = e => {
            if (e.key === 'Enter') submitInlineTag(containerId);
            if (e.key === 'Escape') cancelInlineTagCreate(containerId);
        };
        input.addEventListener('keydown', input._keydownHandler);
    }
}

function cancelInlineTagCreate(containerId) {
    const container = document.getElementById(containerId);
    const footer = container?.parentElement.querySelector('.tag-picker-footer');
    if (!footer) return;
    const btn = footer.querySelector('.tag-create-btn');
    const form = footer.querySelector('.tag-inline-form');
    if (btn) btn.style.display = '';
    if (form) {
        form.style.visibility = 'hidden';
        form.querySelector('input').value = '';
    }
}

async function submitInlineTag(containerId) {
    const container = document.getElementById(containerId);
    const footer = container?.parentElement.querySelector('.tag-picker-footer');
    const form = footer?.querySelector('.tag-inline-form');
    if (!form) return;
    const name = form.querySelector('input').value.trim();
    const swatchRow = form.querySelector('.color-swatch-row');
    const selected = swatchRow?.querySelector('.color-swatch.selected');
    const color = selected ? selected.dataset.color : '#6366f1';
    if (!name) { showNotification('Enter a tag name', 'error'); return; }
    try {
        const newTag = await apiRequest('/tags/', { method: 'POST', body: { name, color } });
        allTags.push(newTag);
        const currentIds = getSelectedTagIds(containerId);
        currentIds.push(newTag.id);
        const onToggle = container._tagOnToggle || null;
        renderTagPicker(containerId, currentIds, onToggle);
        if (onToggle) onToggle(currentIds);
        showNotification(`Tag "${name}" created`);
    } catch (error) {
        showNotification(error.message || 'Failed to create tag', 'error');
    }
}

function toggleTagInPicker(el) {
    el.classList.toggle('selected');
    el.style.opacity = el.classList.contains('selected') ? '1' : '0.4';
    // Fire auto-save callback if present
    const container = el.closest('.tag-picker');
    if (container?._tagOnToggle) {
        const tagIds = getSelectedTagIds(container._tagPickerId);
        container._tagOnToggle(tagIds);
    }
}

function getSelectedTagIds(containerId) {
    const container = document.getElementById(containerId);
    if (!container) return [];
    return Array.from(container.querySelectorAll('.tag-chip.selected')).map(el => parseInt(el.dataset.tagId));
}

// Tag filter dropdown for galleries — searchable multi-select
function renderTagFilter(wrapId, onChange) {
    const wrap = document.getElementById(wrapId);
    if (!wrap) return;

    wrap._tagFilterSelected = new Set();
    wrap._tagFilterOnChange = onChange;

    wrap.innerHTML = `
        <div class="tag-filter-trigger" onclick="toggleTagFilterDropdown('${wrapId}')">
            <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M20.59 13.41l-7.17 7.17a2 2 0 0 1-2.83 0L2 12V2h10l8.59 8.59a2 2 0 0 1 0 2.82z"/><circle cx="7" cy="7" r="1.5"/></svg>
            <span class="tag-filter-label">Tags</span>
        </div>
        <div class="tag-filter-dropdown" id="${wrapId}-dropdown">
            <div class="tag-filter-search">
                <input type="text" placeholder="Search tags..." oninput="filterTagDropdown('${wrapId}', this.value)">
            </div>
            <div class="tag-filter-list" id="${wrapId}-list"></div>
        </div>
    `;

    populateTagFilterList(wrapId);

    // Close on outside click (remove previous handler to prevent leaks)
    if (wrap._outsideClickHandler) document.removeEventListener('click', wrap._outsideClickHandler);
    wrap._outsideClickHandler = (e) => {
        if (!wrap.contains(e.target)) {
            const dd = document.getElementById(`${wrapId}-dropdown`);
            if (dd) dd.classList.remove('open');
            const trigger = wrap.querySelector('.tag-filter-trigger');
            if (trigger) trigger.classList.remove('active');
        }
    };
    document.addEventListener('click', wrap._outsideClickHandler);
}

function populateTagFilterList(wrapId) {
    const list = document.getElementById(`${wrapId}-list`);
    if (!list) return;
    const wrap = document.getElementById(wrapId);
    const selected = wrap?._tagFilterSelected || new Set();

    list.innerHTML = allTags.map(tag => `
        <div class="tag-filter-item ${selected.has(tag.id) ? 'selected' : ''}" data-tag-id="${tag.id}" data-name="${escapeAttr(tag.name.toLowerCase())}"
             onclick="toggleTagFilter('${wrapId}', ${tag.id})">
            <span class="tag-filter-check"></span>
            <span class="tag-filter-dot" style="background:${tag.color};"></span>
            <span>${escapeHtml(tag.name)}</span>
        </div>
    `).join('');

    if (allTags.length === 0) {
        list.innerHTML = '<div style="padding:0.5rem;color:var(--text-secondary);font-size:0.8rem;">No tags</div>';
    }
}

function toggleTagFilterDropdown(wrapId) {
    const dd = document.getElementById(`${wrapId}-dropdown`);
    const trigger = document.querySelector(`#${wrapId} .tag-filter-trigger`);
    if (!dd) return;
    const isOpen = dd.classList.toggle('open');
    if (trigger) trigger.classList.toggle('active', isOpen);
    if (isOpen) {
        populateTagFilterList(wrapId);
        const input = dd.querySelector('input');
        if (input) { input.value = ''; input.focus(); }
    }
}

function filterTagDropdown(wrapId, query) {
    const list = document.getElementById(`${wrapId}-list`);
    if (!list) return;
    const q = query.toLowerCase();
    list.querySelectorAll('.tag-filter-item').forEach(item => {
        item.style.display = item.dataset.name.includes(q) ? '' : 'none';
    });
}

function toggleTagFilter(wrapId, tagId) {
    const wrap = document.getElementById(wrapId);
    if (!wrap) return;
    const selected = wrap._tagFilterSelected;
    if (selected.has(tagId)) selected.delete(tagId);
    else selected.add(tagId);

    // Update item visual
    const item = document.querySelector(`#${wrapId}-list .tag-filter-item[data-tag-id="${tagId}"]`);
    if (item) item.classList.toggle('selected', selected.has(tagId));

    // Update trigger label
    updateTagFilterTrigger(wrapId);

    // Fire callback
    if (wrap._tagFilterOnChange) wrap._tagFilterOnChange([...selected]);
}

function updateTagFilterTrigger(wrapId) {
    const wrap = document.getElementById(wrapId);
    if (!wrap) return;
    const selected = wrap._tagFilterSelected;
    const label = wrap.querySelector('.tag-filter-label');
    if (!label) return;

    if (selected.size === 0) {
        label.textContent = 'Tags';
    } else if (selected.size <= 2) {
        const names = allTags.filter(t => selected.has(t.id)).map(t => t.name);
        label.textContent = names.join(', ');
    } else {
        label.innerHTML = `Tags <span class="tag-filter-count">${selected.size}</span>`;
    }
}

function getTagFilterIds(wrapId) {
    const wrap = document.getElementById(wrapId);
    return wrap?._tagFilterSelected ? [...wrap._tagFilterSelected] : [];
}

function clearTagFilter(wrapId) {
    const wrap = document.getElementById(wrapId);
    if (wrap?._tagFilterSelected) wrap._tagFilterSelected.clear();
    updateTagFilterTrigger(wrapId);
}

// ── Status Filter Dropdown ─────────────────────────────────────────────

const JOB_STATUSES = [
    { value: 'active', label: 'Active', color: 'var(--success-color)' },
    { value: 'sleeping', label: 'Sleeping', color: 'var(--primary-color)' },
    { value: 'warning', label: 'Warning', color: 'var(--warning-color)' },
    { value: 'completed', label: 'Completed', color: 'var(--text-secondary)' },
    { value: 'disabled', label: 'Disabled', color: 'var(--text-muted, #666)' },
];

function renderStatusFilter(wrapId, onChange) {
    const wrap = document.getElementById(wrapId);
    if (!wrap) return;
    
    wrap._statusFilterSelected = new Set();
    wrap._statusFilterOnChange = onChange;

    wrap.innerHTML = `
        <div class="tag-filter-trigger" onclick="toggleStatusFilterDropdown('${wrapId}')">
            <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="10"/><path d="M12 8v4l3 3"/></svg>
            <span class="tag-filter-label">Status</span>
        </div>
        <div class="tag-filter-dropdown" id="${wrapId}-dropdown">
            <div class="tag-filter-list" id="${wrapId}-list">
                ${JOB_STATUSES.map(s => `
                    <div class="tag-filter-item" data-status="${s.value}"
                         onclick="toggleStatusFilter('${wrapId}', '${s.value}')">
                        <span class="tag-filter-check"></span>
                        <span class="tag-filter-dot" style="background:${s.color};"></span>
                        <span>${s.label}</span>
                    </div>
                `).join('')}
            </div>
        </div>
    `;

    if (wrap._outsideClickHandler) document.removeEventListener('click', wrap._outsideClickHandler);
    wrap._outsideClickHandler = (e) => {
        if (!wrap.contains(e.target)) {
            const dd = document.getElementById(`${wrapId}-dropdown`);
            if (dd) dd.classList.remove('open');
            const trigger = wrap.querySelector('.tag-filter-trigger');
            if (trigger) trigger.classList.remove('active');
        }
    };
    document.addEventListener('click', wrap._outsideClickHandler);
}

function toggleStatusFilterDropdown(wrapId) {
    const dd = document.getElementById(`${wrapId}-dropdown`);
    const trigger = document.querySelector(`#${wrapId} .tag-filter-trigger`);
    if (!dd) return;
    const isOpen = dd.classList.toggle('open');
    if (trigger) trigger.classList.toggle('active', isOpen);
}

function toggleStatusFilter(wrapId, status) {
    const wrap = document.getElementById(wrapId);
    if (!wrap) return;
    const selected = wrap._statusFilterSelected;
    if (selected.has(status)) selected.delete(status);
    else selected.add(status);

    const item = document.querySelector(`#${wrapId}-list .tag-filter-item[data-status="${status}"]`);
    if (item) item.classList.toggle('selected', selected.has(status));

    updateStatusFilterTrigger(wrapId);
    if (wrap._statusFilterOnChange) wrap._statusFilterOnChange();
}

function updateStatusFilterTrigger(wrapId) {
    const wrap = document.getElementById(wrapId);
    if (!wrap) return;
    const selected = wrap._statusFilterSelected;
    const label = wrap.querySelector('.tag-filter-label');
    if (!label) return;
    const trigger = wrap.querySelector('.tag-filter-trigger');

    if (selected.size === 0) {
        label.textContent = 'Status';
        if (trigger) trigger.classList.remove('active');
    } else if (selected.size <= 2) {
        const names = JOB_STATUSES.filter(s => selected.has(s.value)).map(s => s.label);
        label.textContent = names.join(', ');
        if (trigger) trigger.classList.add('active');
    } else {
        label.innerHTML = `Status <span class="tag-filter-count">${selected.size}</span>`;
        if (trigger) trigger.classList.add('active');
    }
}

function getStatusFilterValues(wrapId) {
    const wrap = document.getElementById(wrapId);
    return wrap?._statusFilterSelected ? [...wrap._statusFilterSelected] : [];
}

function clearStatusFilter(wrapId) {
    const wrap = document.getElementById(wrapId);
    if (wrap?._statusFilterSelected) {
        wrap._statusFilterSelected.clear();
        const items = document.querySelectorAll(`#${wrapId}-list .tag-filter-item`);
        items.forEach(i => i.classList.remove('selected'));
    }
    updateStatusFilterTrigger(wrapId);
}

// Nav Warning Badge
function updateJobWarningBadge(jobs) {
    const jobsLink = document.querySelector('.nav-link[data-view="jobs"]');
    if (!jobsLink) return;

    // Remove existing badge
    const existing = jobsLink.querySelector('.nav-warning-badge');
    if (existing) existing.remove();

    // Check if any job has warning status
    const hasWarnings = jobs && jobs.some(j => j.status === 'warning');
    if (hasWarnings) {
        const badge = document.createElement('span');
        badge.className = 'nav-warning-badge';
        badge.title = 'One or more jobs have warnings';
        jobsLink.appendChild(badge);
    }
}

// =============================================================================
// Captures Management
// =============================================================================

let capturesState = {
    currentPage: 1,
    pageSize: 16,
    sortOrder: 'desc',
    jobFilter: null,
    tagFilter: null,
    startTime: null,
    endTime: null,
    favoritesOnly: false,
    currentCaptureId: null,
    visibleIds: []
};

const captureSelection = new SelectionManager({
    name: 'captures',
    cardSelector: '.capture-card',
    dataAttr: 'data-capture-id',
    controlsId: 'selection-controls',
    countId: 'captures-selected-count',
    toggleBtnId: 'toggle-selection-btn',
    deleteEndpoint: '/captures/delete-multiple',
    deleteBodyKey: 'capture_ids',
    favoriteEndpoint: '/captures/favorite',
    itemLabel: 'capture',
    onReload: () => loadCapturesPage()
});

async function loadCaptures() {
    try {
        // Load job filter options first time
        const jobSelect = document.getElementById('captures-job-filter');
        if (jobSelect.options.length === 1) {
            const jobs = await apiRequest('/jobs/');
            jobs.forEach(job => {
                const option = document.createElement('option');
                option.value = job.id;
                option.textContent = job.name;
                jobSelect.appendChild(option);
            });
        }
        
        // Initialize tag filter (once)
        const tagWrap = document.getElementById('captures-tag-filter-wrap');
        if (tagWrap && !tagWrap._tagFilterSelected) {
            renderTagFilter('captures-tag-filter-wrap', () => applyCaptureSortAndFilter());
        }
        
        await loadCapturesPage();
        loadCaptureCalendar();
    } catch (error) {
        console.error('Failed to load captures:', error);
        showNotification('Failed to load captures', 'error');
    }
}

async function scanOrphanedCaptures() {
    const modal = document.getElementById('maintenance-modal');
    const title = document.getElementById('maintenance-title');
    const content = document.getElementById('maintenance-content');
    
    title.textContent = 'Captures Cleanup';
    content.innerHTML = `
        <div style="text-align: center; padding: 2rem;">
            <div style="font-size: 2rem; margin-bottom: 1rem;">🔍</div>
            <p>Scanning for orphaned captures...</p>
            <p style="color: var(--text-secondary); font-size: 0.875rem; margin-top: 0.5rem;">
                Checking filesystem and database...
            </p>
        </div>
    `;
    showModal('maintenance-modal');
    
    try {
        const data = await apiRequest('/captures/orphaned');
        displayOrphanedResults(data);
    } catch (error) {
        console.error('Orphaned scan failed:', error);
        content.innerHTML = `
            <div style="text-align: center; padding: 2rem;">
                <div style="font-size: 2rem; margin-bottom: 1rem; color: var(--danger);">
                    <svg width="32" height="32" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><line x1="15" y1="9" x2="9" y2="15"/><line x1="9" y1="9" x2="15" y2="15"/></svg>
                </div>
                <p style="color: var(--danger);">Failed to scan for orphaned captures</p>
                <p style="color: var(--text-secondary); font-size: 0.875rem; margin-top: 0.5rem;">
                    ${escapeHtml(error.message)}
                </p>
                <button class="btn btn-secondary mt-lg" onclick="closeMaintenance()">Close</button>
            </div>
        `;
    }
}

function displayOrphanedResults(data) {
    const content = document.getElementById('maintenance-content');
    
    if (!data.orphaned_groups || data.orphaned_groups.length === 0) {
        content.innerHTML = `
            <div style="text-align: center; padding: 2rem;">
                <h3 style="margin-bottom: 0.5rem;">All Clean</h3>
                <p style="color: var(--text-secondary);">
                    No orphaned captures found. All files and records belong to active jobs.
                </p>
                <button class="btn btn-primary mt-xl" onclick="closeMaintenance()">Close</button>
            </div>
        `;
        return;
    }
    
    const groupsHtml = data.orphaned_groups.map(group => {
        const typeLabel = group.type === 'both' ? 'Files + DB Records' 
            : group.type === 'database' ? 'DB Records Only' 
            : 'Files Only';
        const typeBadgeColor = group.type === 'both' ? 'var(--danger-color)' 
            : group.type === 'database' ? 'var(--primary-color)' 
            : 'var(--accent-color)';
        
        let details = '';
        if (group.type === 'filesystem') {
            details = `${group.file_count} file${group.file_count !== 1 ? 's' : ''} on disk · ${formatBytes(group.total_size)}`;
        } else if (group.type === 'database') {
            details = `${group.record_count} DB record${group.record_count !== 1 ? 's' : ''}`;
        } else {
            details = `${group.file_count} file${group.file_count !== 1 ? 's' : ''} on disk + ${group.record_count} DB record${group.record_count !== 1 ? 's' : ''} · ${formatBytes(group.total_size - (group.db_size || 0))}`;
        }
        
        // Build cleanup params based on type
        const cleanupArg = group.type === 'filesystem' 
            ? `'fs', '${escapeAttr(group.folder_path)}', null`
            : group.type === 'database'
            ? `'db', null, ${group.original_job_id}`
            : `'both', '${escapeAttr(group.folder_path)}', ${group.original_job_id}`;
        
        return `
            <div class="flex-between" style="padding: 0.75rem; background: var(--bg-color); border-radius: var(--radius-sm); margin-bottom: 0.5rem;">
                <div style="flex: 1; min-width: 0;">
                    <div class="form-row-wrap">
                        <strong>${escapeHtml(group.original_job_name)}</strong>
                        <span class="text-xs" style="padding: 0.1rem 0.4rem; border-radius: 0.25rem; background: ${typeBadgeColor}; color: var(--primary-text-on);">${typeLabel}</span>
                    </div>
                    <div class="text-sm text-secondary mt-sm">
                        ${details}
                    </div>
                </div>
                <button class="btn btn-danger btn-sm" style="white-space: nowrap; margin-left: 0.5rem;" 
                    onclick="deleteOrphanedGroup(${cleanupArg}, '${escapeAttr(group.original_job_name)}')">
                    Delete
                </button>
            </div>
        `;
    }).join('');
    
    // Summary line
    const summaryParts = [];
    if (data.total_fs_files > 0) summaryParts.push(`${data.total_fs_files} files on disk (${formatBytes(data.total_fs_size)})`);
    if (data.total_db_records > 0) summaryParts.push(`${data.total_db_records} DB records`);
    
    content.innerHTML = `
        <div>
            <div class="mb-lg">
                <strong class="text-warning">Orphaned Captures Found</strong>
                <div class="text-sm text-secondary mt-sm">
                    ${data.orphaned_groups.length} group${data.orphaned_groups.length > 1 ? 's' : ''} · ${summaryParts.join(' · ')}
                </div>
            </div>
            <div style="max-height: 400px; overflow-y: auto;">
                ${groupsHtml}
            </div>
            <div class="flex-between" style="margin-top: 1rem; padding-top: 1rem; border-top: 1px solid var(--border-color);">
                <button class="btn btn-secondary" onclick="closeMaintenance()">Close</button>
                ${data.orphaned_groups.length > 1 ? `
                    <button class="btn btn-danger" onclick="deleteAllOrphanedCaptures()">Delete All</button>
                ` : ''}
            </div>
        </div>
    `;
}

async function deleteOrphanedGroup(type, folderPath, jobId, jobName) {
    confirmAction(
        `Delete all orphaned captures from "${jobName}"? This will permanently remove ${type === 'database' ? 'database records' : type === 'both' ? 'files and database records' : 'files from disk'}.`,
        async () => {
            try {
                const body = {};
                if (folderPath) body.folders = [folderPath];
                if (jobId) body.job_ids = [jobId];
                
                const response = await apiRequest('/captures/orphaned/cleanup', {
                    method: 'POST',
                    body
                });
                
                const parts = [];
                if (response.total_folders_deleted > 0) parts.push(`${response.total_folders_deleted} folder(s)`);
                if (response.total_db_records_deleted > 0) parts.push(`${response.total_db_records_deleted} DB records`);
                if (response.total_freed > 0) parts.push(`${formatBytes(response.total_freed)} freed`);
                
                showNotification(`Cleaned up ${parts.join(', ')}`, 'success');
                const data = await apiRequest('/captures/orphaned');
                displayOrphanedResults(data);
                loadCapturesPage();
            } catch (error) {
                console.error('Failed to delete orphaned captures:', error);
                showNotification('Failed to delete orphaned captures', 'error');
            }
        }
    );
}

async function deleteAllOrphanedCaptures() {
    confirmAction(
        'Delete ALL orphaned captures? This will permanently remove all orphaned files and database records.',
        async () => {
            try {
                const response = await apiRequest('/captures/orphaned/cleanup', {
                    method: 'POST',
                    body: { delete_all: true }
                });
                
                const parts = [];
                if (response.total_folders_deleted > 0) parts.push(`${response.total_folders_deleted} folder(s)`);
                if (response.total_db_records_deleted > 0) parts.push(`${response.total_db_records_deleted} DB records`);
                if (response.total_freed > 0) parts.push(`${formatBytes(response.total_freed)} freed`);
                
                showNotification(`Cleaned up ${parts.join(', ')}`, 'success');
                const data = await apiRequest('/captures/orphaned');
                displayOrphanedResults(data);
                loadCapturesPage();
            } catch (error) {
                console.error('Failed to delete orphaned captures:', error);
                showNotification('Failed to delete orphaned captures', 'error');
            }
        }
    );
}

async function loadCapturesPage() {
    try {
        const query = {
            page: capturesState.currentPage,
            page_size: capturesState.pageSize,
            sort_order: capturesState.sortOrder
        };
        
        if (capturesState.jobFilter) {
            query.job_id = capturesState.jobFilter;
        }
        
        if (capturesState.startTime) {
            query.start_time = capturesState.startTime;
        }
        
        if (capturesState.endTime) {
            query.end_time = capturesState.endTime;
        }
        
        if (capturesState.favoritesOnly) {
            query.favorites_only = true;
        }
        
        if (capturesState.tagFilter) {
            query.tag_id = capturesState.tagFilter;
        }
        
        const data = await apiRequest('/captures/', { query });
        
        const countEl = document.getElementById('captures-count');
        countEl.textContent = `${data.total} captures`;
        
        capturesState.visibleIds = data.captures.map(c => c.id);
        renderCaptures(data.captures);
        renderPagination(data);
        captureSelection.updateControls();
    } catch (error) {
        console.error('Failed to load captures page:', error);
        showNotification('Failed to load captures', 'error');
    }
}

function renderCaptures(captures) {
    const grid = document.getElementById('captures-grid');
    
    if (captures.length === 0) {
        grid.innerHTML = '<div style="grid-column: 1/-1; text-align: center; padding: 3rem; color: var(--text-secondary);">No captures found</div>';
        return;
    }
    
    grid.innerHTML = captures.map((capture, idx) => `
        <div class="capture-card ${captureSelection.has(capture.id) ? 'selected' : ''}" 
             style="--i:${idx}"
             data-capture-id="${capture.id}"
             onclick="captureSelection.handleCardClick(${capture.id}, event, showCapturePreview)">
            <input type="checkbox" 
                   class="capture-checkbox" 
                   ${captureSelection.has(capture.id) ? 'checked' : ''}
                   onclick="event.stopPropagation(); captureSelection.toggle(${capture.id}, event)">
            <button class="card-fav-btn ${capture.is_favorite ? 'favorited' : ''}" 
                    onclick="event.stopPropagation(); toggleFavorite('captures', ${capture.id}, ${capture.is_favorite ? 'true' : 'false'})"
                    title="${capture.is_favorite ? 'Remove from favorites' : 'Add to favorites'}">
                <svg class="fav-heart-icon" viewBox="0 0 24 24"><path d="M12 21.35l-1.45-1.32C5.4 15.36 2 12.28 2 8.5 2 5.42 4.42 3 7.5 3c1.74 0 3.41.81 4.5 2.09C13.09 3.81 14.76 3 16.5 3 19.58 3 22 5.42 22 8.5c0 3.78-3.4 6.86-8.55 11.54L12 21.35z"/></svg>
            </button>
            <img src="${API_BASE}/captures/${capture.id}/thumbnail" 
                 class="capture-thumbnail"
                 alt="Capture thumbnail"
                 onerror="this.src='data:image/svg+xml,%3Csvg xmlns=%22http://www.w3.org/2000/svg%22 width=%22200%22 height=%22112%22%3E%3Crect width=%22200%22 height=%22112%22 fill=%22%231e293b%22/%3E%3Ctext x=%2250%25%22 y=%2250%25%22 text-anchor=%22middle%22 dy=%22.3em%22 fill=%22%23cbd5e1%22 font-family=%22sans-serif%22%3ENo Preview%3C/text%3E%3C/svg%3E'">
            <div class="capture-info">
                <div class="capture-job-name">${escapeHtml(capture.job_name || 'Unknown Job')}</div>
                <div class="capture-time">${formatDateTime(capture.captured_at)}</div>
                ${capture.tags && capture.tags.length ? `<div class="card-tags">${capture.tags.map(t => tagChipHTML(t, true)).join('')}</div>` : ''}
            </div>
        </div>
    `).join('');
}

function renderPagination(data) {
    const container = document.getElementById('captures-pagination');
    
    if (data.total_pages <= 1) {
        container.innerHTML = '';
        return;
    }
    
    const currentPage = data.page;
    const totalPages = data.total_pages;
    
    let pages = [];
    
    // Always show first page
    pages.push(1);
    
    // Show pages around current page
    for (let i = Math.max(2, currentPage - 1); i <= Math.min(totalPages - 1, currentPage + 1); i++) {
        if (!pages.includes(i)) pages.push(i);
    }
    
    // Always show last page
    if (totalPages > 1 && !pages.includes(totalPages)) {
        pages.push(totalPages);
    }
    
    container.innerHTML = `
        <button onclick="goToPage(${currentPage - 1})" ${currentPage === 1 ? 'disabled' : ''}>
            Previous
        </button>
        ${pages.map((page, index) => {
            // Add ellipsis if there's a gap
            const gap = index > 0 && page - pages[index - 1] > 1 ? '<span class="pagination-ellipsis">...</span>' : '';
            return `${gap}<button class="${page === currentPage ? 'active' : ''}" onclick="goToPage(${page})">${page}</button>`;
        }).join('')}
        <button onclick="goToPage(${currentPage + 1})" ${currentPage === totalPages ? 'disabled' : ''}>
            Next
        </button>
        <span class="pagination-info">
            Page ${currentPage} of ${totalPages} (${data.total} captures)
        </span>
    `;
}

function goToPage(page) {
    capturesState.currentPage = page;
    loadCapturesPage();
}

function applyCaptureSortAndFilter() {
    const jobFilter = getValue('captures-job-filter');
    const selectedTags = getTagFilterIds('captures-tag-filter-wrap');
    const startTime = getValue('captures-start-time');
    const endTime = getValue('captures-end-time');
    const sortOrder = getValue('captures-sort-order');
    const pageSize = getValue('captures-page-size');
    
    capturesState.jobFilter = jobFilter || null;
    capturesState.tagFilter = selectedTags.length > 0 ? selectedTags.join(',') : null;
    capturesState.startTime = startTime ? datetimeLocalToISO(startTime) : null;
    // Advance end time to the next minute so the entire selected minute is inclusive
    capturesState.endTime = endTime ? datetimeLocalToISO(new Date(new Date(endTime).getTime() + 60000)) : null;
    capturesState.sortOrder = sortOrder || 'desc';
    capturesState.pageSize = parseInt(pageSize) || 16;
    capturesState.currentPage = 1;
    
    // Illuminate reset button when any filters are active
    const hasFilters = jobFilter || selectedTags.length > 0 || startTime || endTime || capturesState.favoritesOnly;
    document.getElementById('captures-filter-reset').classList.toggle('active', hasFilters);

    // Drop the calendar day marker when the date inputs no longer span exactly
    // that day (e.g. the user edited them by hand)
    if (_captureCalendar.day) {
        const expectedStart = `${_captureCalendar.day}T00:00`;
        if ((startTime || '') !== expectedStart) _captureCalendar.day = null;
    }
    
    loadCapturesPage();
    loadCaptureCalendar();
}

// ─── Capture calendar (per-day heatmap; click a day to filter) ───

let _captureCalendar = { monthDate: null, day: null };

function _calendarMonthString(date) {
    return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}`;
}

async function loadCaptureCalendar(monthStr) {
    const container = document.getElementById('captures-calendar');
    if (!container) return;
    if (!_captureCalendar.monthDate) _captureCalendar.monthDate = new Date();
    if (monthStr) {
        const [year, month] = monthStr.split('-').map(Number);
        _captureCalendar.monthDate = new Date(year, month - 1, 1);
    }
    const month = monthStr || _calendarMonthString(_captureCalendar.monthDate);

    const query = { month };
    if (capturesState.jobFilter) query.job_id = capturesState.jobFilter;

    let data;
    try {
        data = await apiRequest('/captures/calendar', { query });
    } catch (error) {
        console.error('Failed to load capture calendar:', error);
        return;
    }

    const title = document.getElementById('captures-calendar-title');
    const monthDate = new Date(`${data.month}-01T00:00:00`);
    if (title) title.textContent = monthDate.toLocaleString('en', { month: 'long', year: 'numeric' });

    const counts = data.days || {};
    const maxCount = Math.max(1, ...Object.values(counts).map(d => d.count));
    const totalCount = Object.values(counts).reduce((sum, d) => sum + d.count, 0);
    const legend = document.getElementById('captures-calendar-legend');
    if (legend) legend.textContent = totalCount ? `${totalCount} captures this month` : 'No captures this month';

    const headers = ['Mo', 'Tu', 'We', 'Th', 'Fr', 'Sa', 'Su']
        .map(h => `<div style="text-align:center; font-size:0.65rem; color:var(--text-secondary);">${h}</div>`).join('');
    const blanks = Array.from({ length: data.start_weekday }, () => '<div></div>').join('');
    const todayIso = new Date().toISOString().slice(0, 10);

    const cells = Array.from({ length: data.days_in_month }, (_, i) => {
        const dayNum = i + 1;
        const iso = `${data.month}-${String(dayNum).padStart(2, '0')}`;
        const info = counts[iso];
        const ratio = info ? info.count / maxCount : 0;
        const bg = info
            ? `background: rgba(109, 158, 255, ${(0.18 + 0.72 * ratio).toFixed(2)});`
            : 'background: rgba(127,127,127,0.07);';
        const isSelected = _captureCalendar.day === iso;
        const outline = isSelected
            ? 'outline:2px solid var(--primary-color); outline-offset:-2px;'
            : (iso === todayIso ? 'outline:1px dashed var(--border-color); outline-offset:-1px;' : '');
        const tooltip = info
            ? `${iso}: ${info.count} captures (${formatBytes(info.bytes)})`
            : `${iso}: no captures`;
        return `<div title="${tooltip}" onclick="applyCaptureCalendarDay('${iso}')"
                     style="cursor:pointer; text-align:center; padding:0.3rem 0; border-radius:5px; font-size:0.7rem; color:var(--text-primary); ${bg} ${outline}">${dayNum}</div>`;
    }).join('');

    container.innerHTML = headers + blanks + cells;

    const clearBtn = document.getElementById('captures-calendar-clear');
    if (clearBtn) clearBtn.style.display = _captureCalendar.day ? '' : 'none';
}

function shiftCaptureCalendar(delta) {
    const current = _captureCalendar.monthDate || new Date();
    const next = new Date(current.getFullYear(), current.getMonth() + delta, 1);
    loadCaptureCalendar(_calendarMonthString(next));
}

function applyCaptureCalendarDay(iso) {
    _captureCalendar.day = iso;
    const startEl = document.getElementById('captures-start-time');
    const endEl = document.getElementById('captures-end-time');
    if (startEl) startEl.value = `${iso}T00:00`;
    if (endEl) endEl.value = `${iso}T23:59`;
    applyCaptureSortAndFilter();
}

function clearCalendarDayFilter() {
    _captureCalendar.day = null;
    const startEl = document.getElementById('captures-start-time');
    const endEl = document.getElementById('captures-end-time');
    if (startEl) startEl.value = '';
    if (endEl) endEl.value = '';
    applyCaptureSortAndFilter();
}

function clearCaptureFilters() {
    setValue('captures-job-filter', '');
    clearTagFilter('captures-tag-filter-wrap');
    setValue('captures-start-time', '');
    setValue('captures-end-time', '');
    document.getElementById('captures-filter-reset').classList.remove('active');
    capturesState.jobFilter = null;
    capturesState.tagFilter = null;
    capturesState.startTime = null;
    capturesState.endTime = null;
    capturesState.favoritesOnly = false;
    capturesState.currentPage = 1;
    const favBtn = document.getElementById('captures-fav-filter');
    if (favBtn) favBtn.classList.remove('active');
    loadCapturesPage();
}

async function showCapturePreview(captureId) {
    try {
        const capture = await apiRequest(`/captures/${captureId}`);
        
        capturesState.currentCaptureId = captureId;
        
        // Populate modal
        const img = document.getElementById('capture-preview-image');
        img.style.opacity = '0';
        img.src = `${API_BASE}/captures/${captureId}/image`;
        img.onload = () => { img.style.opacity = '1'; };
        
        document.getElementById('capture-detail-job').innerHTML = `<a href="/jobs/${capture.job_id}" onclick="event.preventDefault(); closeModal('capture-preview-modal'); navigateTo('/jobs/${capture.job_id}');" style="color: var(--primary-color); text-decoration: underline;">${escapeHtml(capture.job_name || 'Unknown Job')}</a>`;
        document.getElementById('capture-detail-time').textContent = formatDateTime(capture.captured_at);
        document.getElementById('capture-detail-size').textContent = formatBytes(capture.file_size);
        document.getElementById('capture-detail-path').textContent = capture.file_path;
        
        // Update nav button states
        updateCaptureNavButtons();
        
        showModal('capture-preview-modal');
        document.addEventListener('keydown', handleCaptureNavKeys);
    } catch (error) {
        console.error('Failed to load capture preview:', error);
        showNotification(`Failed to load capture preview: ${error.message}`, 'error');
    }
}

function updateCaptureNavButtons() {
    const ids = capturesState.visibleIds;
    const idx = ids.indexOf(capturesState.currentCaptureId);
    const prevBtn = document.getElementById('capture-nav-prev');
    const nextBtn = document.getElementById('capture-nav-next');
    const counter = document.getElementById('capture-nav-counter');
    if (prevBtn) prevBtn.disabled = idx <= 0;
    if (nextBtn) nextBtn.disabled = idx < 0 || idx >= ids.length - 1;
    if (counter && ids.length > 0) counter.textContent = `${idx + 1} / ${ids.length}`;
    else if (counter) counter.textContent = '';
}

function showPrevCapture() {
    const ids = capturesState.visibleIds;
    const idx = ids.indexOf(capturesState.currentCaptureId);
    if (idx > 0) showCapturePreview(ids[idx - 1]);
}

function showNextCapture() {
    const ids = capturesState.visibleIds;
    const idx = ids.indexOf(capturesState.currentCaptureId);
    if (idx >= 0 && idx < ids.length - 1) showCapturePreview(ids[idx + 1]);
}

function closeCapturePreview() {
    document.getElementById('capture-preview-modal').classList.remove('active');
    capturesState.currentCaptureId = null;
    document.removeEventListener('keydown', handleCaptureNavKeys);
}

function handleCaptureNavKeys(e) {
    if (!document.getElementById('capture-preview-modal').classList.contains('active')) return;
    if (e.key === 'ArrowLeft') { e.preventDefault(); showPrevCapture(); }
    if (e.key === 'ArrowRight') { e.preventDefault(); showNextCapture(); }
}

function deleteSingleCapture() {
    if (!capturesState.currentCaptureId) return;
    
    confirmAction('Are you sure you want to delete this capture? This action cannot be undone.', async () => {
        try {
            await apiRequest(`/captures/${capturesState.currentCaptureId}`, { method: 'DELETE' });
            showNotification('Capture deleted successfully', 'success');
            closeCapturePreview();
            loadCapturesPage();
        } catch (error) {
            console.error('Failed to delete capture:', error);
            showNotification('Failed to delete capture', 'error');
        }
    });
}

// Shared favorite toggle — works for both captures and videos
async function toggleFavorite(type, id, currentState) {
    const endpoint = type === 'captures' ? '/captures/favorite' : '/videos/favorite';
    try {
        await apiRequest(endpoint, {
            method: 'POST',
            body: { ids: [id], is_favorite: !currentState }
        });
        
        const selector = type === 'captures' 
            ? `[data-capture-id="${id}"]` 
            : `.video-gallery-card[data-video-id="${id}"]`;
        const card = document.querySelector(selector);
        if (card) {
            const btn = card.querySelector('.card-fav-btn');
            if (btn) {
                const nowFav = !currentState;
                btn.classList.toggle('favorited', nowFav);
                btn.title = nowFav ? 'Remove from favorites' : 'Add to favorites';
                btn.setAttribute('onclick', `event.stopPropagation(); toggleFavorite('${type}', ${id}, ${nowFav})`);
            }
        }
    } catch (error) {
        console.error('Failed to toggle favorite:', error);
        showNotification('Failed to update favorite', 'error');
    }
}

function toggleCaptureFavoritesFilter() {
    capturesState.favoritesOnly = !capturesState.favoritesOnly;
    capturesState.currentPage = 1;
    document.getElementById('captures-fav-filter').classList.toggle('active', capturesState.favoritesOnly);
    const jobFilter = getValue('captures-job-filter');
    const selectedTags = getTagFilterIds('captures-tag-filter-wrap');
    const startTime = getValue('captures-start-time');
    const endTime = getValue('captures-end-time');
    const hasFilters = jobFilter || selectedTags.length > 0 || startTime || endTime || capturesState.favoritesOnly;
    document.getElementById('captures-filter-reset').classList.toggle('active', hasFilters);
    loadCapturesPage();
}

let videoFavoritesOnly = false;
let videoImportedOnly = false;
let videoAutoOnly = false;

function toggleVideoFavoritesFilter() {
    videoFavoritesOnly = !videoFavoritesOnly;
    document.getElementById('video-fav-filter').classList.toggle('active', videoFavoritesOnly);
    loadVideos();
}

function toggleVideoImportedFilter() {
    videoImportedOnly = !videoImportedOnly;
    if (videoImportedOnly) videoAutoOnly = false;
    document.getElementById('video-imported-filter').classList.toggle('active', videoImportedOnly);
    document.getElementById('video-auto-filter').classList.toggle('active', videoAutoOnly);
    filterVideos();
}

function toggleVideoAutoFilter() {
    videoAutoOnly = !videoAutoOnly;
    if (videoAutoOnly) videoImportedOnly = false;
    document.getElementById('video-auto-filter').classList.toggle('active', videoAutoOnly);
    document.getElementById('video-imported-filter').classList.toggle('active', videoImportedOnly);
    filterVideos();
}

async function viewJobCaptures(jobId) {
    // Set the job filter in state AND dropdown BEFORE switching view
    capturesState.jobFilter = jobId;
    capturesState.currentPage = 1;
    
    // Ensure dropdown is populated and set to the correct value
    const jobSelect = document.getElementById('captures-job-filter');
    if (jobSelect && jobSelect.options.length === 1) {
        const jobs = await apiRequest('/jobs/');
        jobs.forEach(job => {
            const option = document.createElement('option');
            option.value = job.id;
            option.textContent = job.name;
            jobSelect.appendChild(option);
        });
    }
    
    // Set dropdown value to match the filter
    setValue('captures-job-filter', jobId);
    
    // Switch to captures view (this calls loadCaptures which will use the filter we just set)
    navigateTo('/captures');
}

async function viewJobTimelapses(jobId) {
    // Navigate to timelapses view, then set the job filter once videos are loaded
    navigateTo('/timelapses');
    // Wait briefly for the view to render and videos to load
    await new Promise(r => setTimeout(r, 100));
    const jobSelect = document.getElementById('video-job-filter');
    if (jobSelect) {
        // Ensure dropdown is populated (loadVideos may still be running)
        if (jobSelect.options.length <= 1) {
            await loadVideos();
        }
        jobSelect.value = String(jobId);
        filterVideos();
    }
}



// ===== Homepage (dashboard) =====
let _homepagePollInterval = null;
// job_id -> signature (capture_id + status) of the tile currently on screen
let _homepageCameraSignatures = new Map();
const HOMEPAGE_RECENT_LIMIT = 6;
const HOMEPAGE_JOB_LIMIT = 6;
const HOMEPAGE_EVENT_LIMIT = 5;

async function fetchHomepageData() {
    // Events and the storage guard are optional extras: a failure in either
    // must not blank the whole dashboard.
    const [stats, captures, allVideos, jobs, dashboard, events, storageGuard] = await Promise.all([
        apiRequest('/storage/stats'),
        apiRequest('/captures/', { query: { page: 1, page_size: HOMEPAGE_RECENT_LIMIT, sort_order: 'desc' } }),
        apiRequest('/videos/'),
        apiRequest('/jobs/'),
        apiRequest('/jobs/dashboard'),
        apiRequest('/events/').catch(() => []),
        apiRequest('/settings/storage-guard').catch(() => null)
    ]);
    return { stats, captures, allVideos, jobs, dashboard, events, storageGuard };
}

async function loadHomepage() {
    const data = await fetchHomepageData();
    renderHomepage(data);
    startHomepagePoll();
}

function renderHomepage(data) {
    renderHomepageAlerts(data.stats, data.jobs, data.storageGuard);
    renderHomepageStats(data.stats, data.jobs);
    renderHomepageDashboard(data.dashboard);
    renderHomepageBuilds(data.allVideos);
    renderHomepageVideos(data.allVideos);
    renderHomepageCaptures(data.captures);
    renderHomepageJobs(data.jobs);
    renderHomepageEvents(data.events);
}

function startHomepagePoll() {
    stopHomepagePoll();
    _homepagePollInterval = setInterval(pollHomepageUpdates, 10000);
}

function stopHomepagePoll() {
    if (_homepagePollInterval) {
        clearInterval(_homepagePollInterval);
        _homepagePollInterval = null;
    }
}

async function pollHomepageUpdates() {
    if (currentView !== 'homepage') {
        stopHomepagePoll();
        return;
    }

    try {
        renderHomepage(await fetchHomepageData());
    } catch (e) {
        // Silent fail on poll
    }
}

const PLACEHOLDER_IMG_SVG = "data:image/svg+xml,%3Csvg xmlns=%22http://www.w3.org/2000/svg%22 width=%22200%22 height=%22112%22%3E%3Crect width=%22200%22 height=%22112%22 fill=%22%231e293b%22/%3E%3Ctext x=%2250%25%22 y=%2250%25%22 text-anchor=%22middle%22 dy=%22.3em%22 fill=%22%23cbd5e1%22 font-family=%22sans-serif%22%3ENo Preview%3C/text%3E%3C/svg%3E";
const VIDEO_PLACEHOLDER_SVG = '<svg width="32" height="32" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5"><polygon points="23 7 16 12 23 17 23 7"/><rect x="1" y="5" width="15" height="14" rx="2"/></svg>';

function buildCaptureCardHtml(c, extraClass) {
    return `
        <div class="homepage-capture-card${extraClass ? ' ' + extraClass : ''}" onclick="navigateTo('/captures'); setTimeout(() => showCapturePreview(${c.id}), 300)" title="${escapeAttr(c.job_name || 'Capture')} · ${formatDateTime(c.captured_at)}">
            <img src="${API_BASE}/captures/${c.id}/thumbnail" alt="" loading="lazy" onerror="this.src='${PLACEHOLDER_IMG_SVG}'">
            <div class="homepage-card-overlay">
                <div class="homepage-card-title">${escapeHtml(c.job_name || 'Unknown')}</div>
                <div class="homepage-card-sub">${formatDateTime(c.captured_at)}</div>
            </div>
        </div>`;
}

function buildVideoCardHtml(v, extraClass) {
    const thumbSrc = v.thumbnail_path ? `${API_BASE}/videos/${v.id}/thumbnail` : '';
    return `
        <div class="homepage-capture-card${extraClass ? ' ' + extraClass : ''}" onclick="navigateTo('/timelapses/${v.id}')" title="${escapeAttr(v.name)}">
            ${thumbSrc ? `<img src="${thumbSrc}" alt="" loading="lazy">` :
                `<div style="width:100%;height:100%;display:flex;align-items:center;justify-content:center;background:var(--bg-color);color:var(--text-muted);position:absolute;inset:0;">
                    ${VIDEO_PLACEHOLDER_SVG}
                </div>`}
            <div class="homepage-card-overlay">
                <div class="homepage-card-title">${escapeHtml(v.name)}</div>
                <div class="homepage-card-sub">${v.duration_seconds ? formatDuration(v.duration_seconds) : ''} ${v.job_name ? '· ' + escapeHtml(v.job_name) : ''}</div>
            </div>
        </div>`;
}

/** Update a container's HTML only when it actually changed, so the 10s poll doesn't churn the DOM. */
function setDashboardHtml(container, html) {
    if (!container || container._dashboardHtml === html) return;
    container._dashboardHtml = html;
    container.innerHTML = html;
}

/** Short "in 5 min" style label for a future ISO timestamp. */
function formatRelativeFuture(isoString) {
    if (!isoString) return '';
    const date = new Date(isoString);
    if (isNaN(date.getTime())) return '';
    const diffMin = Math.floor((date.getTime() - Date.now()) / 60000);
    if (diffMin < 0) return 'due now';
    if (diffMin < 1) return 'in <1 min';
    if (diffMin < 60) return `in ${diffMin} min`;
    const diffHr = Math.floor(diffMin / 60);
    if (diffHr < 24) {
        const remMin = diffMin % 60;
        return remMin ? `in ${diffHr}h ${remMin}m` : `in ${diffHr}h`;
    }
    return `in ${Math.floor(diffHr / 24)}d`;
}

function renderHomepageAlerts(stats, jobs, storageGuard) {
    const container = document.getElementById('homepage-alerts');
    if (!container) return;
    const alerts = [];

    jobs.filter(job => job.status === 'warning').forEach(job => {
        alerts.push({
            level: 'warning',
            message: `${job.name}: ${job.warning_message || 'Capture is failing'}`,
            actionLabel: 'Open job',
            onClick: `navigateTo('/jobs/${job.id}')`
        });
    });

    const minFreeGb = Number(storageGuard && storageGuard.min_free_gb) || 0;
    if (minFreeGb > 0 && stats.disk_total > 0 && stats.disk_free < minFreeGb * 1024 * 1024 * 1024) {
        alerts.push({
            level: 'danger',
            message: `Storage guard is active — only ${formatBytes(stats.disk_free)} free on disk, captures are paused until space is freed. Minimum is ${minFreeGb} GB.`,
            actionLabel: 'Storage',
            onClick: `navigateTo('/storage')`
        });
    }

    container.hidden = alerts.length === 0;
    setDashboardHtml(container, alerts.map(a => `
        <div class="dashboard-alert ${a.level}">
            <span class="dashboard-alert-icon" aria-hidden="true"></span>
            <span class="dashboard-alert-text">${escapeHtml(a.message)}</span>
            <button type="button" class="dashboard-alert-action" onclick="${a.onClick}">${escapeHtml(a.actionLabel)}</button>
        </div>`).join(''));
}

function renderHomepageStats(stats, jobs) {
    const container = document.getElementById('homepage-stats');
    if (!container) return;

    const activeJobs = jobs.filter(j => j.status === 'active').length;
    const warningJobs = jobs.filter(j => j.status === 'warning').length;
    const totalJobs = jobs.length;
    const mediaUsed = stats.captures_total_size + stats.videos_total_size;
    const hasDisk = stats.disk_total > 0;
    const diskPct = hasDisk ? Math.min(100, Math.round((stats.disk_used / stats.disk_total) * 100)) : null;

    if (!container.querySelector('.homepage-stat-value')) {
        container.innerHTML = `
            <button type="button" class="homepage-stat-card" onclick="navigateTo('/jobs')" title="View jobs">
                <div class="homepage-stat-value" id="hp-stat-jobs">0</div>
                <div class="homepage-stat-label">Active Jobs <span class="homepage-stat-sub" id="hp-stat-jobs-sub"></span></div>
            </button>
            <button type="button" class="homepage-stat-card" onclick="navigateTo('/captures')" title="View captures">
                <div class="homepage-stat-value" id="hp-stat-captures">0</div>
                <div class="homepage-stat-label">Captures <span class="homepage-stat-sub" id="hp-stat-captures-sub"></span></div>
            </button>
            <button type="button" class="homepage-stat-card" onclick="navigateTo('/timelapses')" title="View timelapses">
                <div class="homepage-stat-value" id="hp-stat-videos">0</div>
                <div class="homepage-stat-label">Timelapses <span class="homepage-stat-sub" id="hp-stat-videos-sub"></span></div>
            </button>
            <button type="button" class="homepage-stat-card" onclick="navigateTo('/storage')" title="View storage">
                <div class="homepage-stat-value" id="hp-stat-storage">0 B</div>
                <div class="homepage-stat-label">Storage <span class="homepage-stat-sub" id="hp-stat-storage-sub"></span></div>
                <div class="homepage-disk-bar" id="hp-stat-disk-bar" hidden><span id="hp-stat-disk-fill"></span></div>
            </button>
        `;
    }

    document.getElementById('hp-stat-jobs').textContent = activeJobs.toLocaleString();
    document.getElementById('hp-stat-jobs-sub').textContent = warningJobs > 0
        ? `${warningJobs} warning${warningJobs === 1 ? '' : 's'} · ${totalJobs} total`
        : `${totalJobs} total`;
    document.getElementById('hp-stat-captures').textContent = stats.captures_total_count.toLocaleString();
    document.getElementById('hp-stat-captures-sub').textContent = formatBytes(stats.captures_total_size);
    document.getElementById('hp-stat-videos').textContent = stats.videos_total_count.toLocaleString();
    document.getElementById('hp-stat-videos-sub').textContent = formatBytes(stats.videos_total_size);
    document.getElementById('hp-stat-storage').textContent = formatBytes(mediaUsed);
    document.getElementById('hp-stat-storage-sub').textContent = hasDisk
        ? `${formatBytes(stats.disk_free)} free`
        : 'disk info unavailable';

    const bar = document.getElementById('hp-stat-disk-bar');
    const fill = document.getElementById('hp-stat-disk-fill');
    if (bar && fill) {
        bar.hidden = !hasDisk;
        if (hasDisk) {
            fill.style.width = `${diskPct}%`;
            fill.classList.toggle('warn', diskPct >= 85 && diskPct < 95);
            fill.classList.toggle('danger', diskPct >= 95);
            bar.title = `${diskPct}% of disk used (${formatBytes(stats.disk_used)} of ${formatBytes(stats.disk_total)})`;
        }
    }
}

function renderHomepageBuilds(allVideos) {
    const section = document.getElementById('homepage-builds-section');
    const container = document.getElementById('homepage-builds');
    if (!section || !container) return;

    const builds = allVideos.filter(v => v.status === 'processing');
    section.hidden = builds.length === 0;
    if (!builds.length) {
        setDashboardHtml(container, '');
        return;
    }

    setDashboardHtml(container, builds.map(v => {
        const pct = Math.max(0, Math.min(100, Math.round(v.progress || 0)));
        return `
            <div class="dashboard-build-row" onclick="navigateTo('/timelapses/${v.id}')" title="Open build">
                <div class="dashboard-build-head">
                    <span class="dashboard-build-name">${escapeHtml(v.name)}</span>
                    <span class="dashboard-build-job">${escapeHtml(v.job_name || '')}</span>
                    <span class="job-status processing">Processing</span>
                    <span class="dashboard-build-pct">${pct}%</span>
                </div>
                <div class="progress-bar dashboard-build-progress"><div class="progress-fill" style="width:${pct}%"></div></div>
            </div>`;
    }).join(''));
}

function renderHomepageCaptures(data) {
    const container = document.getElementById('homepage-captures');
    if (!container) return;
    const captures = (data && data.captures) || [];

    if (!captures.length) {
        setDashboardHtml(container, `
            <div class="homepage-empty">
                <svg width="48" height="48" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" style="opacity:0.4">
                    <rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8.5" cy="8.5" r="1.5"/><path d="M21 15l-5-5L5 21"/>
                </svg>
                <p>No captures yet</p>
                <span>Create a job to start capturing images on a schedule</span>
                <button class="btn btn-accent btn-sm" onclick="navigateTo('/jobs')">Go to Jobs →</button>
            </div>`);
        return;
    }

    setDashboardHtml(container, captures.slice(0, HOMEPAGE_RECENT_LIMIT).map(c => buildCaptureCardHtml(c)).join(''));
}

function renderHomepageVideos(allVideos) {
    const container = document.getElementById('homepage-videos');
    if (!container) return;
    const completed = allVideos.filter(v => v.status === 'completed').slice(0, HOMEPAGE_RECENT_LIMIT);

    if (!completed.length) {
        setDashboardHtml(container, `
            <div class="homepage-empty">
                <svg width="48" height="48" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" style="opacity:0.4">
                    <polygon points="23 7 16 12 23 17 23 7"/><rect x="1" y="5" width="15" height="14" rx="2"/>
                </svg>
                <p>No timelapses yet</p>
                <span>Build a timelapse from your captures or import existing videos</span>
                <button class="btn btn-accent btn-sm" onclick="navigateTo('/timelapses')">Go to Timelapses →</button>
            </div>`);
        return;
    }

    setDashboardHtml(container, completed.map(v => buildVideoCardHtml(v)).join(''));
}

function renderHomepageJobs(jobs) {
    const container = document.getElementById('homepage-jobs');
    if (!container) return;

    if (!jobs.length) {
        setDashboardHtml(container, `
            <div class="dashboard-panel-empty">
                <p>No jobs yet</p>
                <button class="btn btn-accent btn-sm" onclick="showCreateJobModal()">+ Create Job</button>
            </div>`);
        return;
    }

    const priority = { warning: 0, active: 1, sleeping: 2, completed: 3, disabled: 4 };
    const sorted = [...jobs].sort((a, b) => (priority[a.status] ?? 5) - (priority[b.status] ?? 5));
    const visible = sorted.slice(0, HOMEPAGE_JOB_LIMIT);

    let html = visible.map(job => {
        const { statusLabel, statusClass } = getJobStatusDisplay(job);
        const last = job.latest_capture && job.latest_capture.captured_at;
        const next = job.next_scheduled_capture_at || job.next_capture_at;
        let meta;
        if (job.status === 'warning') {
            meta = job.warning_message || 'Capture is failing';
        } else if (job.status === 'disabled') {
            meta = last ? `Last capture ${formatEventTime(last)}` : 'No captures yet';
        } else if (job.status === 'completed') {
            meta = last ? `Last capture ${formatEventTime(last)}` : 'Completed';
        } else {
            const parts = [];
            if (last) parts.push(`Last ${formatEventTime(last)}`);
            if (next) parts.push(`Next ${formatRelativeFuture(next)}`);
            meta = parts.join(' · ') || 'No captures yet';
        }
        const title = job.status === 'warning'
            ? meta
            : `Open ${job.name}${next ? ` — next capture ${formatDateTime(next)}` : ''}`;
        return `
            <div class="dashboard-job-row" onclick="navigateTo('/jobs/${job.id}')" title="${escapeAttr(title)}">
                <span class="dashboard-status-dot ${statusClass}" aria-hidden="true"></span>
                <div class="dashboard-job-main">
                    <div class="dashboard-job-name">${escapeHtml(job.name)}</div>
                    <div class="dashboard-job-meta${job.status === 'warning' ? ' warning' : ''}">${escapeHtml(meta)}</div>
                </div>
                <span class="job-status ${statusClass}">${statusLabel}</span>
            </div>`;
    }).join('');

    if (jobs.length > visible.length) {
        html += `<button type="button" class="dashboard-panel-more" onclick="navigateTo('/jobs')">View all ${jobs.length} jobs →</button>`;
    }
    setDashboardHtml(container, html);
}

function renderHomepageEvents(events) {
    const container = document.getElementById('homepage-events');
    if (!container) return;
    events = Array.isArray(events) ? events : [];

    if (!events.length) {
        setDashboardHtml(container, '<div class="dashboard-panel-empty"><p>No recent activity</p></div>');
        return;
    }

    const validCats = ['job', 'video', 'import', 'export', 'system'];
    const html = events.slice(0, HOMEPAGE_EVENT_LIMIT).map(ev => {
        const cat = validCats.includes(ev.category) ? ev.category : 'system';
        return `
            <div class="dashboard-event-row">
                <span class="event-item-dot cat-${cat}"></span>
                <div class="dashboard-event-main">
                    <div class="dashboard-event-msg">${escapeHtml(ev.message)}</div>
                    <div class="dashboard-event-time">${formatEventTime(ev.timestamp)}</div>
                </div>
            </div>`;
    }).join('');
    setDashboardHtml(container, html);
}


// ===== Live Cameras (pinned job snapshots) =====

/**
 * Build one pinned-camera tile.
 *
 * Uses the full-resolution snapshot rather than the 384x216 thumbnail: a tile is
 * a third of the screen wide, where a thumbnail looks blurry, and this is the
 * whole point of the section. The capture id is a cache-buster, so the browser
 * only re-downloads when a genuinely new frame exists — not on every poll — which
 * keeps the cost proportional to the job's capture interval, not the UI's.
 */
function buildDashboardCameraHtml(job, extraClass) {
    const hasSnapshot = job.capture_id != null;
    const imgSrc = hasSnapshot ? `${API_BASE}/captures/${job.capture_id}/image?v=${job.capture_id}` : '';
    const { statusLabel, statusClass } = getJobStatusDisplay(job);
    return `
        <div class="homepage-camera-card${extraClass ? ' ' + extraClass : ''}" data-job-id="${job.id}" onclick="navigateTo('/jobs/${job.id}')" title="${escapeAttr(job.name)} — latest snapshot">
            <div class="homepage-camera-media">
                ${hasSnapshot
                    ? `<img src="${escapeAttr(imgSrc)}" alt="${escapeAttr(job.name)}" loading="lazy" onerror="onDashboardCameraImageError(this)">`
                    : `<div class="homepage-camera-empty">
                           <svg width="40" height="40" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">
                               <rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8.5" cy="8.5" r="1.5"/><path d="M21 15l-5-5L5 21"/>
                           </svg>
                           <p>No snapshot yet</p>
                       </div>`}
                <div class="homepage-camera-badge"><span class="dashboard-status-dot ${statusClass}" aria-hidden="true"></span>${statusLabel}</div>
                <button class="homepage-camera-pin" onclick="event.stopPropagation(); toggleDashboardJob(${job.id}, '${escapeAttrJs(job.name)}')" title="Unpin from dashboard" aria-label="Unpin from dashboard">
                    ${CAMERA_PIN_SVG}
                </button>
                ${hasSnapshot ? `<a class="homepage-camera-open" href="/${escapeAttr(job.slug)}" target="_blank" rel="noopener" onclick="event.stopPropagation()" title="Open the full-resolution live snapshot at /${escapeAttr(job.slug)}" aria-label="Open live snapshot">
                    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg>
                </a>` : ''}
            </div>
            <div class="homepage-camera-footer">
                <div class="homepage-camera-name">${escapeHtml(job.name)}</div>
                <div class="homepage-camera-time">${hasSnapshot ? formatDateTime(job.captured_at) : 'Waiting for first snapshot'}</div>
            </div>
        </div>`;
}

const CAMERA_IMAGE_ERROR_HTML = '<div class="homepage-camera-empty"><p>Snapshot unavailable</p></div>';

/** Replace a failed camera image with a static placeholder, keeping the tile. */
function onDashboardCameraImageError(img) {
    const card = img.closest('.homepage-camera-card');
    if (!card || card.dataset.imageFailed === '1') return;
    card.dataset.imageFailed = '1';
    const media = img.closest('.homepage-camera-media') || card;
    img.remove();
    media.insertAdjacentHTML('afterbegin', CAMERA_IMAGE_ERROR_HTML);
}

function cameraTileSignature(job) {
    return `${job.capture_id ?? ''}|${job.status || ''}`;
}

function renderHomepageDashboard(jobs) {
    const section = document.getElementById('homepage-dashboard-section');
    const container = document.getElementById('homepage-dashboard');
    if (!section || !container) return;

    jobs = jobs || [];
    _dashboardPinnedJobIds = jobs.map(j => j.id);
    section.hidden = false;
    container.classList.toggle('homepage-dashboard-single', jobs.length === 1);

    if (jobs.length === 0) {
        // Don't rewrite the prompt on every poll — it would fight with any
        // hover state and needlessly touch the DOM.
        if (container.querySelector('.homepage-dashboard-empty')) return;
        container.innerHTML = `
            <div class="homepage-dashboard-empty">
                <p>No cameras pinned yet</p>
                <span>Pin up to ${DASHBOARD_MAX_JOBS} jobs to see their latest snapshot here, refreshed automatically on every capture.</span>
                <button class="btn btn-accent btn-sm" onclick="navigateTo('/jobs')">Choose Jobs →</button>
            </div>`;
        _homepageCameraSignatures = new Map();
        return;
    }

    // Re-render everything when the pinned set or its order changed; otherwise
    // only the tiles whose newest snapshot (or status) actually moved, so the
    // DOM isn't churned on every 10s poll. Comparing the id *sequence* (not just
    // the set) keeps tile order in step with the server's dashboard_order —
    // unpinning and re-pinning a job keeps the same ids but changes the order.
    const currentIds = jobs.map(j => j.id);
    const renderedIds = [..._homepageCameraSignatures.keys()];
    const orderChanged = currentIds.length !== renderedIds.length
        || currentIds.some((id, i) => id !== renderedIds[i]);

    if (orderChanged) {
        container.innerHTML = jobs.map(j => buildDashboardCameraHtml(j)).join('');
        _homepageCameraSignatures = new Map(jobs.map(j => [j.id, cameraTileSignature(j)]));
        return;
    }

    jobs.forEach(job => {
        const signature = cameraTileSignature(job);
        const previous = _homepageCameraSignatures.get(job.id);
        _homepageCameraSignatures.set(job.id, signature);
        if (previous === signature) return;
        const card = container.querySelector(`.homepage-camera-card[data-job-id="${job.id}"]`);
        if (!card) return;
        const wrapper = document.createElement('div');
        wrapper.innerHTML = buildDashboardCameraHtml(job, 'homepage-camera-refresh');
        card.replaceWith(wrapper.firstElementChild);
    });
}

/**
 * Pin/unpin a job's live camera tile on the dashboard. The cap is enforced
 * server-side (409), but check it here too so the button can be disabled
 * rather than failing after the fact.
 */
async function toggleDashboardJob(jobId, jobName) {
    const isPinned = _dashboardPinnedJobIds.includes(jobId);

    if (!isPinned && _dashboardPinnedJobIds.length >= DASHBOARD_MAX_JOBS) {
        showNotification(`Dashboard is limited to ${DASHBOARD_MAX_JOBS} jobs — unpin one first`, 'error');
        return;
    }

    try {
        await apiRequest(`/jobs/${jobId}`, { method: 'PATCH', body: { dashboard_enabled: !isPinned } });
        if (isPinned) {
            _dashboardPinnedJobIds = _dashboardPinnedJobIds.filter(id => id !== jobId);
        } else {
            _dashboardPinnedJobIds.push(jobId);
        }
        showNotification(isPinned ? `'${jobName}' unpinned from dashboard` : `'${jobName}' pinned to dashboard`);
        await refreshDashboardViews();
    } catch (e) {
        showNotification(e.message, 'error');
    }
}

/** Re-render whichever dashboard surfaces are currently mounted. */
async function refreshDashboardViews() {
    if (currentView === 'homepage') {
        try {
            renderHomepageDashboard(await apiRequest('/jobs/dashboard'));
        } catch (e) { /* silent */ }
    }
    if (currentView === 'jobs') await loadJobs();
    if (currentView === 'job-detail' && currentJobId) await loadJobDetail(currentJobId);
}


// ===== Camera Wall =====
//
// A viewport-filling mosaic of every selected camera's newest snapshot. The
// snapshots are never cropped or stretched: computeWallLayout() sizes each tile
// to the image's own aspect ratio and finds the row breaks that use the most of
// the available screen. The listing is polled so a tile swaps in a new frame as
// soon as its job captures one, which makes the view usable as a TV/kiosk page.
const WALL_STORAGE_KEY = 'meteocamWallSelectedJobIds';
const WALL_LAYOUT_STORAGE_KEY = 'meteocamWallLayout';
const WALL_OPTIONS_STORAGE_KEY = 'meteocamWallOptions';
const WALL_DEFAULT_REFRESH_S = 5;
const WALL_REFRESH_OPTIONS = [5, 10, 15, 30, 60];
const WALL_GAP_OPTIONS = [0, 2, 4, 8, 12, 16];
const WALL_DEFAULT_GAP = 4;
const WALL_DEFAULT_ASPECT = 16 / 9;
const WALL_CONTROLS_HIDE_MS = 4000;
const WALL_EDIT_SNAP = 0.005; // 0.5% of the stage per edit step
const WALL_MIN_RECT = 0.06;   // smallest tile width/height while resizing
const WALL_SNAP_PX = 8;       // magnet distance to stage/other tile edges

let _wallJobs = [];
let _wallSelectedIds = null; // null means "all jobs", including jobs added later
let _wallSelectionLoaded = false;
let _wallPreferencesLoaded = false;
let _wallServerPreferencesLoaded = false;
let _wallPrefsSaveTimer = null;
let _wallPrefsSaving = false;
let _wallPrefsDirty = false;
let _wallPrefsErrorShown = false;
let _wallLayoutMode = 'auto'; // 'auto' | 'custom'
let _wallLayoutAspect = 16 / 9; // design stage aspect ratio custom rects are normalized to
let _wallCustomRects = {};    // job id -> normalized { x, y, w, h } within that canvas
let _wallEditing = false;
let _wallSelectedTileId = null;
let _wallDrag = null;
let _wallFocusedJobId = null; // non-null while one camera is shown full-view
let _wallOptions = {
    showLabels: true,
    snapGrid: true,
    refreshSeconds: WALL_DEFAULT_REFRESH_S,
    gap: WALL_DEFAULT_GAP,
};
let _wallPollTimer = null;
let _wallLayoutFrame = null;
let _wallResizeObserver = null;
let _wallTiles = new Map();
let _wallAspects = new Map();
let _wallSelectorSignature = null;
let _wallSelectorOpen = false;
let _wallOptionsOpen = false;
let _wallControlsHideTimer = null;
let _wallListenersAttached = false;

/**
 * Lay out images in a viewport without cropping or stretching them.
 *
 * Images are kept in their given order and grouped into rows. A row is
 * justified to the full available width, so its height follows from the sum of
 * its aspect ratios. Among partitions that fit the stage height, the one whose
 * images cover the most screen area is chosen -- these keep every row flush to
 * the full width (no side bars). If no partition fits, the whole block is
 * scaled down uniformly and centred.
 *
 * Returns one { x, y, width, height } rectangle per aspect ratio, in the same
 * order. Pure function (no DOM) so the layout can be unit-tested.
 */
function computeWallLayout(aspects, width, height, gap = 0) {
    const W = Number(width) || 0;
    const H = Number(height) || 0;
    const g = Math.max(0, Number(gap) || 0);
    const n = Array.isArray(aspects) ? aspects.length : 0;
    if (!n || W <= 0 || H <= 0) return [];

    const ratios = aspects.map(a => (Number.isFinite(a) && a > 0) ? a : WALL_DEFAULT_ASPECT);

    function evaluate(ranges) {
        const rowInfo = [];
        let totalHeight = 0;
        let contentArea = 0;

        for (const [start, end] of ranges) {
            let sum = 0;
            for (let i = start; i < end; i++) sum += ratios[i];
            const count = end - start;
            const availableWidth = Math.max(0, W - Math.max(0, count - 1) * g);
            const rowHeight = sum > 0 ? availableWidth / sum : 0;
            rowInfo.push({ start, end, height: rowHeight });
            totalHeight += rowHeight;
            // Sum of the tiles in this row: each tile is ratio * rowHeight wide
            // and rowHeight tall, so the row covers availableWidth * rowHeight.
            contentArea += availableWidth * rowHeight;
        }
        totalHeight += Math.max(0, ranges.length - 1) * g;
        if (totalHeight <= 0) return null;

        const scale = Math.min(1, H / totalHeight);
        return {
            ranges,
            rowInfo,
            totalHeight,
            scale,
            score: contentArea * scale * scale,
        };
    }

    let best = null;
    const SCORE_TIE_EPS = 1e-3; // relative: 0.1% area is visually identical
    const consider = (ranges) => {
        const candidate = evaluate(ranges);
        if (!candidate) return;
        if (!best) {
            best = candidate;
            return;
        }
        // A layout that fits without shrinking spans the full stage width;
        // always prefer that over a scaled-down block with side bars.
        const candidateFits = candidate.scale >= 1 - 1e-9;
        const bestFits = best.scale >= 1 - 1e-9;
        if (candidateFits !== bestFits) {
            if (candidateFits) best = candidate;
            return;
        }
        const diff = candidate.score - best.score;
        const tolerance = Math.max(candidate.score, best.score) * SCORE_TIE_EPS;
        if (diff > tolerance) {
            best = candidate;
            return;
        }
        // Near-equal-area partitions (e.g. two identical landscape cameras on
        // a 16:9 screen side-by-side vs stacked) look better without shrinking
        // the block, so prefer the one that fills the screen at a larger scale.
        if (Math.abs(diff) <= tolerance && candidate.scale > best.scale + 1e-9) {
            best = candidate;
        }
    };

    if (n <= 14) {
        // Exhaustive over every contiguous row partition: 2^(n-1) at most,
        // which is small for the handful of cameras a wall normally shows.
        const ranges = [];
        const walk = (start) => {
            if (start === n) {
                consider(ranges.map(range => range.slice()));
                return;
            }
            for (let end = start + 1; end <= n; end++) {
                ranges.push([start, end]);
                walk(end);
                ranges.pop();
            }
        };
        walk(0);
    } else {
        // For many cameras, try each plausible row count and pick the best
        // partition for that count with a small dynamic program (rows close to
        // an even share of the height). Still polynomial, unlike enumerating
        // every partition.
        const prefix = [0];
        for (let i = 0; i < n; i++) prefix.push(prefix[i] + ratios[i]);
        const maxRows = Math.min(n, 24);

        for (let rowCount = 1; rowCount <= maxRows; rowCount++) {
            const target = Math.max(1e-6, (H - (rowCount - 1) * g) / rowCount);
            const dp = Array.from({ length: rowCount + 1 }, () => new Array(n + 1).fill(Infinity));
            const parent = Array.from({ length: rowCount + 1 }, () => new Array(n + 1).fill(-1));
            dp[0][0] = 0;

            for (let row = 1; row <= rowCount; row++) {
                for (let end = row; end <= n; end++) {
                    for (let start = row - 1; start < end; start++) {
                        if (!Number.isFinite(dp[row - 1][start])) continue;
                        const sum = prefix[end] - prefix[start];
                        if (sum <= 0) continue;
                        const availableWidth = Math.max(0, W - Math.max(0, end - start - 1) * g);
                        const rowHeight = availableWidth / sum;
                        const cost = dp[row - 1][start] + (rowHeight - target) ** 2;
                        if (cost < dp[row][end]) {
                            dp[row][end] = cost;
                            parent[row][end] = start;
                        }
                    }
                }
            }

            if (Number.isFinite(dp[rowCount][n])) {
                const ranges = [];
                let end = n;
                for (let row = rowCount; row >= 1; row--) {
                    const start = parent[row][end];
                    ranges.unshift([start, end]);
                    end = start;
                }
                consider(ranges);
            }
        }
    }

    if (!best) return [];

    const scaledGap = g * best.scale;
    const blockWidth = W * best.scale;
    const blockHeight = best.totalHeight * best.scale;
    const left = Math.max(0, (W - blockWidth) / 2);
    const top = Math.max(0, (H - blockHeight) / 2);
    const rects = new Array(n);
    let y = top;

    for (let row = 0; row < best.ranges.length; row++) {
        const { start, end, height } = best.rowInfo[row];
        const rowHeight = height * best.scale;
        let x = left;
        for (let i = start; i < end; i++) {
            const tileWidth = ratios[i] * rowHeight;
            rects[i] = { x, y, width: tileWidth, height: rowHeight };
            x += tileWidth + scaledGap;
        }
        y += rowHeight + scaledGap;
    }

    return rects;
}

/**
 * Clamp a stored custom tile rectangle to the normalized stage (0..1).
 * Returns null when the input is not a valid rectangle.
 */
function sanitizeWallRect(rect) {
    if (!rect || typeof rect !== 'object') return null;
    const x = Number(rect.x);
    const y = Number(rect.y);
    const w = Number(rect.w);
    const h = Number(rect.h);
    if (![x, y, w, h].every(Number.isFinite)) return null;
    if (w <= 0 || h <= 0) return null;
    const width = Math.min(1, Math.max(0.001, w));
    const height = Math.min(1, Math.max(0.001, h));
    return {
        x: Math.min(1 - width, Math.max(0, x)),
        y: Math.min(1 - height, Math.max(0, y)),
        w: width,
        h: height,
    };
}

/**
 * Fit the custom layout's design canvas into the current stage without
 * changing its aspect ratio. Custom rectangles are fractions of this canvas,
 * so entering fullscreen (where the stage gets taller) scales the whole
 * arrangement uniformly instead of stretching tile boxes and letterboxing
 * every snapshot inside them.
 */
function computeWallCanvas(stageWidth, stageHeight, designAspect) {
    const sw = Number(stageWidth) || 0;
    const sh = Number(stageHeight) || 0;
    let aspect = Number(designAspect);
    if (!Number.isFinite(aspect) || aspect <= 0) {
        aspect = (sw > 0 && sh > 0) ? sw / sh : WALL_DEFAULT_ASPECT;
    }
    if (sw <= 0 || sh <= 0) {
        return { width: 0, height: 0, offsetX: 0, offsetY: 0, aspect };
    }
    let width = sw;
    let height = sw / aspect;
    if (height > sh) {
        height = sh;
        width = sh * aspect;
    }
    return {
        width,
        height,
        offsetX: (sw - width) / 2,
        offsetY: (sh - height) / 2,
        aspect,
    };
}

function getWallStageAspect() {
    const stage = document.getElementById('wall-stage');
    if (stage && stage.clientWidth > 0 && stage.clientHeight > 0) {
        return stage.clientWidth / stage.clientHeight;
    }
    return WALL_DEFAULT_ASPECT;
}

/** Snap a moving tile edge to the stage or another tile, within threshold. */
function snapWallMove(value, size, targets, threshold) {
    let best = value;
    let bestDist = threshold + 1e-9;
    for (const edge of [value, value + size]) {
        for (const target of targets) {
            const delta = target - edge;
            const dist = Math.abs(delta);
            if (dist <= threshold && dist < bestDist) {
                bestDist = dist;
                best = value + delta;
            }
        }
    }
    return best;
}

/** Snap a resizing tile's far edge to another edge, within threshold. */
function snapWallResize(start, size, minSize, maxSize, targets, threshold) {
    let best = size;
    let bestDist = threshold + 1e-9;
    const end = start + size;
    for (const target of targets) {
        const delta = target - end;
        const dist = Math.abs(delta);
        const candidate = target - start;
        if (dist <= threshold && dist < bestDist
            && candidate >= minSize && candidate <= maxSize) {
            bestDist = dist;
            best = candidate;
        }
    }
    return best;
}

function normalizeWallOptions(raw) {
    const options = {
        showLabels: true,
        snapGrid: true,
        refreshSeconds: WALL_DEFAULT_REFRESH_S,
        gap: WALL_DEFAULT_GAP,
    };
    if (!raw || typeof raw !== 'object') return options;
    if (typeof raw.showLabels === 'boolean') options.showLabels = raw.showLabels;
    if (typeof raw.snapGrid === 'boolean') options.snapGrid = raw.snapGrid;
    if (WALL_REFRESH_OPTIONS.includes(Number(raw.refreshSeconds))) {
        options.refreshSeconds = Number(raw.refreshSeconds);
    }
    if (WALL_GAP_OPTIONS.includes(Number(raw.gap))) {
        options.gap = Number(raw.gap);
    }
    return options;
}

function normalizeWallLayout(raw) {
    if (!raw || typeof raw !== 'object') return null;
    if (raw.mode === 'auto') {
        return { mode: 'auto', aspect: null, rects: {} };
    }
    if (raw.mode !== 'custom' || !raw.rects || typeof raw.rects !== 'object') {
        return null;
    }
    const rects = {};
    Object.keys(raw.rects).forEach((key) => {
        const jobId = Number(key);
        if (!Number.isInteger(jobId) || jobId <= 0) return;
        const rect = sanitizeWallRect(raw.rects[key]);
        if (rect) rects[jobId] = rect;
    });
    const parsedAspect = Number(raw.aspect);
    return {
        mode: 'custom',
        aspect: (Number.isFinite(parsedAspect) && parsedAspect > 0)
            ? parsedAspect
            : getWallStageAspect(),
        rects,
    };
}

function normalizeWallSelection(raw) {
    if (!Array.isArray(raw)) return null;
    const ids = [];
    const seen = new Set();
    raw.forEach((value) => {
        const jobId = Number(value);
        if (!Number.isInteger(jobId) || jobId <= 0 || seen.has(jobId)) return;
        seen.add(jobId);
        ids.push(jobId);
    });
    return ids;
}

function normalizeWallPreferences(raw) {
    const source = raw && typeof raw === 'object' ? raw : {};
    return {
        layout: normalizeWallLayout(source.layout) || { mode: 'auto', aspect: null, rects: {} },
        options: normalizeWallOptions(source.options),
        selection: normalizeWallSelection(source.selection),
    };
}

function applyWallLayoutState(layout) {
    if (!layout) return;
    if (layout.mode === 'custom') {
        _wallLayoutMode = 'custom';
        _wallLayoutAspect = layout.aspect;
        _wallCustomRects = { ...layout.rects };
    } else {
        _wallLayoutMode = 'auto';
        _wallLayoutAspect = getWallStageAspect();
        _wallCustomRects = {};
    }
}

function applyWallPreferences(prefs) {
    if (!prefs) return;
    const normalized = normalizeWallPreferences(prefs);
    _wallOptions = normalized.options;
    applyWallLayoutState(normalized.layout);
    _wallSelectedIds = normalized.selection === null ? null : new Set(normalized.selection);
    _wallSelectionLoaded = true;
}

function hasLocalWallPreferences() {
    try {
        return localStorage.getItem(WALL_STORAGE_KEY) != null
            || localStorage.getItem(WALL_LAYOUT_STORAGE_KEY) != null
            || localStorage.getItem(WALL_OPTIONS_STORAGE_KEY) != null;
    } catch (e) {
        return false;
    }
}

function clearLocalWallPreferences() {
    try {
        localStorage.removeItem(WALL_STORAGE_KEY);
        localStorage.removeItem(WALL_LAYOUT_STORAGE_KEY);
        localStorage.removeItem(WALL_OPTIONS_STORAGE_KEY);
    } catch (e) {
        // Storage may be unavailable; server-side preferences are unaffected.
    }
}

function buildWallPreferencesPayload() {
    const rects = {};
    if (_wallLayoutMode === 'custom') {
        Object.keys(_wallCustomRects).forEach((jobId) => {
            const rect = _wallCustomRects[jobId];
            if (rect) rects[jobId] = { x: rect.x, y: rect.y, w: rect.w, h: rect.h };
        });
    }
    return {
        layout: _wallLayoutMode === 'custom'
            ? { mode: 'custom', aspect: _wallLayoutAspect, rects }
            : { mode: 'auto', aspect: null, rects: {} },
        options: {
            showLabels: !!_wallOptions.showLabels,
            snapGrid: !!_wallOptions.snapGrid,
            refreshSeconds: _wallOptions.refreshSeconds,
            gap: _wallOptions.gap,
        },
        selection: _wallSelectedIds === null ? null : [..._wallSelectedIds],
    };
}

function scheduleWallPreferencesSave() {
    _wallPrefsDirty = true;
    if (_wallPrefsSaveTimer) clearTimeout(_wallPrefsSaveTimer);
    _wallPrefsSaveTimer = setTimeout(() => {
        _wallPrefsSaveTimer = null;
        flushWallPreferencesSave();
    }, 150);
}

async function flushWallPreferencesSave() {
    if (_wallPrefsSaving) return;
    _wallPrefsSaving = true;
    let failed = false;
    try {
        while (_wallPrefsDirty) {
            _wallPrefsDirty = false;
            const payload = buildWallPreferencesPayload();
            await apiRequest('/wall/preferences', { method: 'PUT', body: payload });
            clearLocalWallPreferences();
            _wallPrefsErrorShown = false;
        }
    } catch (error) {
        failed = true;
        _wallPrefsDirty = true;
        if (!_wallPrefsErrorShown) {
            _wallPrefsErrorShown = true;
            showNotification(error.message || 'Failed to save wall settings', 'error');
        }
    } finally {
        _wallPrefsSaving = false;
        if (_wallPrefsDirty && !failed && !_wallPrefsSaveTimer) {
            scheduleWallPreferencesSave();
        }
    }
}

async function loadWallPreferencesFromServer() {
    if (_wallServerPreferencesLoaded) return;

    let remote = null;
    try {
        remote = await apiRequest('/wall/preferences');
    } catch (error) {
        // Fall back to locally loaded preferences; edits will retry the server.
        _wallServerPreferencesLoaded = true;
        return;
    }

    if (_wallPrefsDirty || _wallPrefsSaving) {
        // The user changed something before the server snapshot arrived; keep
        // the local change and let the queued save become authoritative.
        _wallServerPreferencesLoaded = true;
        return;
    }

    if (remote && remote.updated_at) {
        applyWallPreferences(remote);
        clearLocalWallPreferences();
        _wallServerPreferencesLoaded = true;
        return;
    }

    _wallServerPreferencesLoaded = true;
    // No server-side row yet: migrate any preferences from the old
    // browser-only localStorage implementation once.
    if (hasLocalWallPreferences()) {
        _wallPrefsDirty = true;
        await flushWallPreferencesSave();
    }
}

function loadWallPreferences() {
    if (_wallPreferencesLoaded) return;
    _wallPreferencesLoaded = true;

    try {
        const rawOptions = localStorage.getItem(WALL_OPTIONS_STORAGE_KEY);
        if (rawOptions != null) {
            _wallOptions = normalizeWallOptions(JSON.parse(rawOptions));
        }
    } catch (e) {
        // Ignore corrupt options and keep the defaults.
    }

    try {
        const rawLayout = localStorage.getItem(WALL_LAYOUT_STORAGE_KEY);
        if (rawLayout != null) {
            const layout = normalizeWallLayout(JSON.parse(rawLayout));
            if (layout) applyWallLayoutState(layout);
        }
    } catch (e) {
        _wallLayoutMode = 'auto';
        _wallLayoutAspect = getWallStageAspect();
        _wallCustomRects = {};
    }
}

function saveWallOptions() {
    scheduleWallPreferencesSave();
}

function saveWallLayout() {
    scheduleWallPreferencesSave();
}

function syncWallOptionsControls() {
    const labels = document.getElementById('wall-option-labels');
    if (labels) labels.checked = !!_wallOptions.showLabels;
    const snap = document.getElementById('wall-option-snap');
    if (snap) snap.checked = !!_wallOptions.snapGrid;
    const refresh = document.getElementById('wall-option-refresh');
    if (refresh) refresh.value = String(_wallOptions.refreshSeconds);
    const gap = document.getElementById('wall-option-gap');
    if (gap) gap.value = String(_wallOptions.gap);
}

function applyWallOptions() {
    const shell = document.getElementById('wall-shell');
    if (shell) shell.classList.toggle('wall-hide-labels', !_wallOptions.showLabels);
    syncWallOptionsControls();
}

function setWallOption(key, value) {
    loadWallPreferences();
    if (key === 'showLabels') {
        _wallOptions.showLabels = Boolean(value);
        applyWallOptions();
    } else if (key === 'snapGrid') {
        _wallOptions.snapGrid = Boolean(value);
    } else if (key === 'refreshSeconds') {
        const n = Number(value);
        if (!WALL_REFRESH_OPTIONS.includes(n)) return;
        _wallOptions.refreshSeconds = n;
        if (_wallPollTimer) startWallPoll();
    } else if (key === 'gap') {
        const n = Number(value);
        if (!WALL_GAP_OPTIONS.includes(n)) return;
        _wallOptions.gap = n;
        if (_wallLayoutMode === 'auto') scheduleWallLayout();
    } else {
        return;
    }
    saveWallOptions();
    syncWallOptionsControls();
    updateWallToolbar();
}

function loadWallSelection() {
    if (_wallSelectionLoaded) return;
    _wallSelectionLoaded = true;
    try {
        const raw = localStorage.getItem(WALL_STORAGE_KEY);
        if (raw == null) {
            _wallSelectedIds = null; // no preference yet: show everything
            return;
        }
        const parsed = JSON.parse(raw);
        const ids = normalizeWallSelection(parsed);
        _wallSelectedIds = ids === null ? null : new Set(ids);
    } catch (e) {
        _wallSelectedIds = null;
    }
}

function saveWallSelection() {
    scheduleWallPreferencesSave();
}

function isWallJobSelected(jobId) {
    return _wallSelectedIds === null || _wallSelectedIds.has(jobId);
}

function getSelectedWallJobs() {
    return _wallJobs.filter(job => isWallJobSelected(job.id));
}

async function loadWall() {
    loadWallSelection();
    loadWallPreferences();
    attachWallListeners();
    applyWallOptions();
    setupWallResizeObserver();
    await loadWallPreferencesFromServer();
    applyWallOptions();
    startWallPoll();
    await refreshWall();
}

async function refreshWall() {
    try {
        const jobs = await apiRequest('/jobs/wall', { query: { _: Date.now() } });
        if (currentView !== 'wall') return;
        _wallJobs = Array.isArray(jobs) ? jobs : [];

        const knownIds = new Set(_wallJobs.map(job => job.id));
        let layoutChanged = false;
        for (const jobId of [..._wallAspects.keys()]) {
            if (!knownIds.has(jobId)) _wallAspects.delete(jobId);
        }
        for (const jobId of Object.keys(_wallCustomRects)) {
            if (!knownIds.has(Number(jobId))) {
                delete _wallCustomRects[jobId];
                layoutChanged = true;
            }
        }
        if (layoutChanged) saveWallLayout();

        renderWallSelector();
        syncWallTiles();
        updateWallToolbar();
    } catch (e) {
        // Keep the last rendered frames on a transient poll failure; a kiosk
        // should not blank the wall because one request timed out.
    }
}

function startWallPoll() {
    stopWallPoll();
    _wallPollTimer = setInterval(() => {
        if (currentView !== 'wall') {
            stopWallPoll();
            return;
        }
        refreshWall();
    }, _wallOptions.refreshSeconds * 1000);
}

function stopWallPoll() {
    if (_wallPollTimer) {
        clearInterval(_wallPollTimer);
        _wallPollTimer = null;
    }
}

function stopWall() {
    stopWallPoll();
    closeWallSelector();
    closeWallOptions();
    cancelWallDrag();
    _wallEditing = false;
    _wallSelectedTileId = null;
    _wallFocusedJobId = null;
    for (const tile of _wallTiles.values()) {
        tile.classList.remove('wall-tile-selected', 'wall-tile-dragging', 'wall-tile-focused');
    }

    if (_wallLayoutFrame != null) {
        if (typeof cancelAnimationFrame === 'function') cancelAnimationFrame(_wallLayoutFrame);
        else clearTimeout(_wallLayoutFrame);
        _wallLayoutFrame = null;
    }

    if (_wallControlsHideTimer) {
        clearTimeout(_wallControlsHideTimer);
        _wallControlsHideTimer = null;
    }

    const shell = document.getElementById('wall-shell');
    if (shell) shell.classList.remove('wall-controls-visible', 'wall-editing', 'wall-focus');

    if (document.fullscreenElement && document.exitFullscreen) {
        const view = document.getElementById('wall-view');
        if (view && (document.fullscreenElement === view || view.contains(document.fullscreenElement))) {
            document.exitFullscreen().catch(() => {});
        }
    }
    updateWallFullscreenButton();
}

function attachWallListeners() {
    if (_wallListenersAttached) return;
    _wallListenersAttached = true;

    window.addEventListener('resize', () => {
        if (currentView === 'wall') scheduleWallLayout();
    });
    document.addEventListener('fullscreenchange', onWallFullscreenChange);
    document.addEventListener('mousemove', onWallFullscreenActivity);
    document.addEventListener('touchstart', onWallFullscreenActivity, { passive: true });
    document.addEventListener('click', (e) => {
        if (_wallSelectorOpen) {
            const panel = document.getElementById('wall-selector-panel');
            const button = document.getElementById('wall-selector-btn');
            if (panel && !panel.contains(e.target) && button && !button.contains(e.target)) {
                closeWallSelector();
            }
        }
        if (_wallOptionsOpen) {
            const panel = document.getElementById('wall-options-panel');
            const button = document.getElementById('wall-options-btn');
            if (panel && !panel.contains(e.target) && button && !button.contains(e.target)) {
                closeWallOptions();
            }
        }
    });
    document.addEventListener('keydown', (e) => {
        const tag = e.target && e.target.tagName;
        const inField = tag === 'INPUT' || tag === 'SELECT' || tag === 'TEXTAREA';

        if (e.key === 'Escape') {
            if (_wallSelectorOpen) {
                closeWallSelector();
                return;
            }
            if (_wallOptionsOpen) {
                closeWallOptions();
                return;
            }
            if (_wallEditing && !isWallFullscreenActive()) {
                setWallEditMode(false);
                return;
            }
            if (_wallFocusedJobId != null && !isWallFullscreenActive()) {
                setWallFocusedJob(null);
                return;
            }
        }

        if (inField || !_wallEditing || _wallSelectedTileId == null) return;
        const rect = _wallCustomRects[_wallSelectedTileId];
        if (!rect) return;
        let dx = 0;
        let dy = 0;
        const step = WALL_EDIT_SNAP * (e.shiftKey ? 4 : 1);
        if (e.key === 'ArrowLeft') dx = -step;
        else if (e.key === 'ArrowRight') dx = step;
        else if (e.key === 'ArrowUp') dy = -step;
        else if (e.key === 'ArrowDown') dy = step;
        else return;
        e.preventDefault();
        const x = Math.min(1 - rect.w, Math.max(0, rect.x + dx));
        const y = Math.min(1 - rect.h, Math.max(0, rect.y + dy));
        if (x !== rect.x || y !== rect.y) {
            _wallCustomRects[_wallSelectedTileId] = { x, y, w: rect.w, h: rect.h };
            saveWallLayout();
            layoutWall();
        }
    });

    const stage = document.getElementById('wall-stage');
    if (stage) {
        stage.addEventListener('pointerdown', onWallTilePointerDown);
        stage.addEventListener('click', onWallStageClick);
    }
    window.addEventListener('pointermove', onWallTilePointerMove);
    window.addEventListener('pointerup', (e) => endWallDrag(e, false));
    window.addEventListener('pointercancel', (e) => endWallDrag(e, true));
}

function setupWallResizeObserver() {
    if (typeof ResizeObserver === 'undefined' || _wallResizeObserver) return;
    const stage = document.getElementById('wall-stage');
    if (!stage) return;
    _wallResizeObserver = new ResizeObserver(() => scheduleWallLayout());
    _wallResizeObserver.observe(stage);
}

function isWallFullscreenActive() {
    const view = document.getElementById('wall-view');
    if (!view) return false;
    return document.fullscreenElement === view
        || (document.fullscreenElement && view.contains(document.fullscreenElement));
}

function showWallControlsTemporarily() {
    if (!isWallFullscreenActive()) return;
    const shell = document.getElementById('wall-shell');
    if (!shell) return;

    shell.classList.add('wall-controls-visible');
    if (_wallControlsHideTimer) {
        clearTimeout(_wallControlsHideTimer);
        _wallControlsHideTimer = null;
    }
    // Keep the toolbar up while the user is editing, choosing cameras or
    // changing display options; closing those restarts the auto-hide timer.
    if (_wallSelectorOpen || _wallOptionsOpen || _wallEditing) return;
    _wallControlsHideTimer = setTimeout(() => {
        _wallControlsHideTimer = null;
        if (!_wallSelectorOpen && !_wallOptionsOpen && !_wallEditing) {
            shell.classList.remove('wall-controls-visible');
        }
    }, WALL_CONTROLS_HIDE_MS);
}

function onWallFullscreenActivity() {
    if (isWallFullscreenActive()) showWallControlsTemporarily();
}

function onWallFullscreenChange() {
    const active = isWallFullscreenActive();
    const shell = document.getElementById('wall-shell');

    if (shell) shell.classList.toggle('wall-controls-visible', active);
    if (active) {
        showWallControlsTemporarily();
    } else {
        if (_wallControlsHideTimer) {
            clearTimeout(_wallControlsHideTimer);
            _wallControlsHideTimer = null;
        }
        if (shell) shell.classList.remove('wall-controls-visible');
        closeWallSelector();
        closeWallOptions();
    }

    updateWallFullscreenButton();
    scheduleWallLayout();
    setTimeout(scheduleWallLayout, 300);
}

async function toggleWallFullscreen() {
    const view = document.getElementById('wall-view');
    if (!view) return;

    try {
        if (document.fullscreenElement) {
            if (document.exitFullscreen) await document.exitFullscreen();
        } else if (view.requestFullscreen) {
            await view.requestFullscreen();
        } else {
            showNotification('Fullscreen is not supported by this browser', 'error');
        }
    } catch (e) {
        showNotification('Could not enter fullscreen', 'error');
    }
}

function updateWallFullscreenButton() {
    const button = document.getElementById('wall-fullscreen-btn');
    if (!button) return;
    button.textContent = isWallFullscreenActive() ? 'Exit Fullscreen' : 'Fullscreen';
}

function openWallSelector() {
    const panel = document.getElementById('wall-selector-panel');
    const button = document.getElementById('wall-selector-btn');
    if (!panel || !button) return;
    if (_wallOptionsOpen) closeWallOptions();
    _wallSelectorOpen = true;
    panel.hidden = false;
    button.setAttribute('aria-expanded', 'true');
    renderWallSelector();
    if (isWallFullscreenActive()) showWallControlsTemporarily();
}

function closeWallSelector() {
    const panel = document.getElementById('wall-selector-panel');
    const button = document.getElementById('wall-selector-btn');
    if (panel) panel.hidden = true;
    if (button) button.setAttribute('aria-expanded', 'false');
    _wallSelectorOpen = false;
    if (isWallFullscreenActive()) showWallControlsTemporarily();
}

function toggleWallSelector() {
    if (_wallSelectorOpen) closeWallSelector();
    else openWallSelector();
}

function openWallOptions() {
    const panel = document.getElementById('wall-options-panel');
    const button = document.getElementById('wall-options-btn');
    if (!panel || !button) return;
    if (_wallSelectorOpen) closeWallSelector();
    _wallOptionsOpen = true;
    panel.hidden = false;
    button.setAttribute('aria-expanded', 'true');
    syncWallOptionsControls();
    if (isWallFullscreenActive()) showWallControlsTemporarily();
}

function closeWallOptions() {
    const panel = document.getElementById('wall-options-panel');
    const button = document.getElementById('wall-options-btn');
    if (panel) panel.hidden = true;
    if (button) button.setAttribute('aria-expanded', 'false');
    _wallOptionsOpen = false;
    if (isWallFullscreenActive()) showWallControlsTemporarily();
}

function toggleWallOptions() {
    if (_wallOptionsOpen) closeWallOptions();
    else openWallOptions();
}

function renderWallSelector(force = false) {
    const list = document.getElementById('wall-selector-list');
    if (!list) return;

    const signature = _wallJobs
        .map(job => `${job.id}:${job.name}:${job.status}:${job.capture_id != null ? 1 : 0}`)
        .join('|');
    if (!force && signature === _wallSelectorSignature) return;
    _wallSelectorSignature = signature;

    if (!_wallJobs.length) {
        list.innerHTML = '<div class="wall-selector-empty">No cameras configured yet</div>';
        return;
    }

    list.innerHTML = _wallJobs.map(job => {
        const meta = job.capture_id != null ? 'Ready' : 'No snapshot';
        return `<label class="wall-selector-item">
            <input type="checkbox" ${isWallJobSelected(job.id) ? 'checked' : ''} onchange="toggleWallJob(${job.id}, this.checked)">
            <span class="wall-selector-name">${escapeHtml(job.name)}</span>
            <span class="wall-selector-meta">${meta}</span>
        </label>`;
    }).join('');
}

function toggleWallJob(jobId, checked) {
    loadWallSelection();
    if (_wallSelectedIds === null) {
        _wallSelectedIds = new Set(_wallJobs.map(job => job.id));
    }

    if (checked) _wallSelectedIds.add(jobId);
    else _wallSelectedIds.delete(jobId);

    // Selecting every current job returns to "all" mode, so cameras created
    // later appear automatically instead of being silently left out.
    if (_wallJobs.length && _wallJobs.every(job => _wallSelectedIds.has(job.id))) {
        _wallSelectedIds = null;
    }

    saveWallSelection();
    syncWallTiles();
    updateWallToolbar();
}

function selectAllWallJobs() {
    _wallSelectedIds = null;
    saveWallSelection();
    renderWallSelector(true);
    syncWallTiles();
    updateWallToolbar();
}

function selectNoWallJobs() {
    _wallSelectedIds = new Set();
    saveWallSelection();
    renderWallSelector(true);
    syncWallTiles();
    updateWallToolbar();
}

function seedWallCustomRectsFromAuto() {
    const jobs = getSelectedWallJobs();
    const stage = document.getElementById('wall-stage');
    const width = stage && stage.clientWidth > 0 ? stage.clientWidth : 1600;
    const height = stage && stage.clientHeight > 0 ? stage.clientHeight : 900;
    const rects = computeWallLayout(
        jobs.map(job => _wallAspects.get(job.id) || WALL_DEFAULT_ASPECT),
        width,
        height,
        _wallOptions.gap,
    );
    _wallLayoutAspect = width / height;
    jobs.forEach((job, index) => {
        const rect = rects[index];
        if (!rect) return;
        const normalized = sanitizeWallRect({
            x: rect.x / width,
            y: rect.y / height,
            w: rect.width / width,
            h: rect.height / height,
        });
        if (normalized) _wallCustomRects[job.id] = normalized;
    });
}

/**
 * Make sure every selected job has a custom rectangle. Newly selected jobs
 * split the largest existing tile in half so they never land on top of a
 * neighbour or force the user's other arrangements to be thrown away.
 */
function ensureWallCustomRects(jobs) {
    if (!jobs.length) return false;
    const missing = jobs.filter(job => !_wallCustomRects[job.id]);
    if (!missing.length) return false;

    if (!Object.keys(_wallCustomRects).length) {
        seedWallCustomRectsFromAuto();
        return true;
    }

    const stageAspect = (Number.isFinite(_wallLayoutAspect) && _wallLayoutAspect > 0)
        ? _wallLayoutAspect
        : getWallStageAspect();

    for (const job of missing) {
        let targetId = null;
        let target = null;
        for (const key of Object.keys(_wallCustomRects)) {
            const rect = _wallCustomRects[key];
            if (!rect) continue;
            if (!target || rect.w * rect.h > target.w * target.h) {
                target = rect;
                targetId = key;
            }
        }
        if (!target) {
            _wallCustomRects[job.id] = { x: 0, y: 0, w: 1, h: 1 };
            continue;
        }
        if (target.w * stageAspect >= target.h) {
            const half = target.w / 2;
            _wallCustomRects[targetId] = { x: target.x, y: target.y, w: half, h: target.h };
            _wallCustomRects[job.id] = { x: target.x + half, y: target.y, w: half, h: target.h };
        } else {
            const half = target.h / 2;
            _wallCustomRects[targetId] = { x: target.x, y: target.y, w: target.w, h: half };
            _wallCustomRects[job.id] = { x: target.x, y: target.y + half, w: target.w, h: half };
        }
    }
    return true;
}

function selectWallTile(jobId) {
    _wallSelectedTileId = jobId;
    _wallTiles.forEach((tile, id) => {
        tile.classList.toggle('wall-tile-selected', _wallEditing && id === jobId);
    });
}

function applyWallFocusState() {
    const shell = document.getElementById('wall-shell');
    if (shell) shell.classList.toggle('wall-focus', _wallFocusedJobId != null);
    _wallTiles.forEach((tile, id) => {
        tile.classList.toggle('wall-tile-focused', _wallFocusedJobId != null && id === _wallFocusedJobId);
    });
}

function setWallFocusedJob(jobId) {
    const nextId = jobId == null ? null : Number(jobId);
    const normalized = Number.isFinite(nextId) ? nextId : null;
    if (normalized === _wallFocusedJobId) return;
    _wallFocusedJobId = normalized;
    if (_wallFocusedJobId != null) {
        // Focusing is a viewing mode; leave layout editing and floating panels.
        if (_wallEditing) setWallEditMode(false);
        closeWallSelector();
        closeWallOptions();
    }
    applyWallFocusState();
    layoutWall();
    updateWallToolbar();
    if (isWallFullscreenActive()) showWallControlsTemporarily();
}

function toggleWallTileFocus(jobId) {
    if (_wallFocusedJobId === jobId) setWallFocusedJob(null);
    else setWallFocusedJob(jobId);
}

function onWallStageClick(e) {
    if (currentView !== 'wall' || _wallEditing) return;
    const target = e.target;
    const tile = target && target.closest ? target.closest('.wall-tile') : null;
    if (!tile || !tile.dataset.jobId) return;
    const jobId = Number(tile.dataset.jobId);
    if (!Number.isFinite(jobId)) return;
    toggleWallTileFocus(jobId);
}

function setWallEditMode(editing) {
    if (editing && _wallFocusedJobId != null) {
        _wallFocusedJobId = null;
        applyWallFocusState();
    }
    _wallEditing = editing;
    if (!editing) {
        _wallSelectedTileId = null;
        cancelWallDrag();
        _wallTiles.forEach((tile) => {
            tile.classList.remove('wall-tile-selected', 'wall-tile-dragging');
        });
    }
    const shell = document.getElementById('wall-shell');
    if (shell) shell.classList.toggle('wall-editing', editing);
    layoutWall();
    updateWallToolbar();
    if (isWallFullscreenActive()) showWallControlsTemporarily();
}

function toggleWallEditMode() {
    if (_wallEditing) {
        setWallEditMode(false);
        return;
    }
    loadWallSelection();
    loadWallPreferences();
    const jobs = getSelectedWallJobs();
    if (!jobs.length) {
        showNotification('Select at least one camera before editing the layout', 'error');
        return;
    }
    if (_wallLayoutMode !== 'custom') {
        _wallCustomRects = {};
        _wallLayoutMode = 'custom';
        seedWallCustomRectsFromAuto();
    } else {
        ensureWallCustomRects(jobs);
    }
    saveWallLayout();
    setWallEditMode(true);
}

function resetWallAutoLayout() {
    _wallLayoutMode = 'auto';
    _wallCustomRects = {};
    _wallLayoutAspect = getWallStageAspect();
    _wallEditing = false;
    _wallSelectedTileId = null;
    _wallFocusedJobId = null;
    applyWallFocusState();
    cancelWallDrag();
    const shell = document.getElementById('wall-shell');
    if (shell) shell.classList.remove('wall-editing');
    _wallTiles.forEach((tile) => {
        tile.classList.remove('wall-tile-selected', 'wall-tile-dragging');
    });
    saveWallLayout();
    layoutWall();
    updateWallToolbar();
    if (isWallFullscreenActive()) showWallControlsTemporarily();
}

function getWallSnapTargets(excludeJobId) {
    const xs = [0, 1];
    const ys = [0, 1];
    Object.keys(_wallCustomRects).forEach((key) => {
        if (Number(key) === excludeJobId) return;
        const rect = _wallCustomRects[key];
        if (!rect) return;
        xs.push(rect.x, rect.x + rect.w);
        ys.push(rect.y, rect.y + rect.h);
    });
    return { xs, ys };
}

function cancelWallDrag() {
    if (!_wallDrag) return;
    const drag = _wallDrag;
    const tile = _wallTiles.get(drag.jobId);
    if (tile) {
        tile.classList.remove('wall-tile-dragging');
        try {
            if (tile.hasPointerCapture && tile.hasPointerCapture(drag.pointerId)) {
                tile.releasePointerCapture(drag.pointerId);
            }
        } catch (e) { /* pointer capture already gone */ }
    }
    _wallDrag = null;
}

function endWallDrag(e, cancelled) {
    if (!_wallDrag) return;
    if (e && e.pointerId != null && e.pointerId !== _wallDrag.pointerId) return;
    const drag = _wallDrag;
    const tile = _wallTiles.get(drag.jobId);
    if (tile) {
        tile.classList.remove('wall-tile-dragging');
        try {
            if (tile.hasPointerCapture && tile.hasPointerCapture(drag.pointerId)) {
                tile.releasePointerCapture(drag.pointerId);
            }
        } catch (err) { /* ignore */ }
    }
    _wallDrag = null;
    if (cancelled) {
        _wallCustomRects[drag.jobId] = { ...drag.orig };
        layoutWall();
    } else if (drag.moved) {
        saveWallLayout();
    }
}

function onWallTilePointerDown(e) {
    if (!_wallEditing || currentView !== 'wall') return;
    if (e.button != null && e.button !== 0) return;
    const target = e.target;
    const tile = target && target.closest ? target.closest('.wall-tile') : null;
    if (!tile) return;

    const jobId = Number(tile.dataset.jobId);
    if (!Number.isFinite(jobId)) return;

    loadWallPreferences();
    if (_wallLayoutMode !== 'custom') {
        _wallLayoutMode = 'custom';
        seedWallCustomRectsFromAuto();
        saveWallLayout();
    } else if (!_wallCustomRects[jobId]) {
        ensureWallCustomRects(getSelectedWallJobs());
        saveWallLayout();
    }
    const rect = _wallCustomRects[jobId];
    const stage = document.getElementById('wall-stage');
    if (!rect || !stage) return;
    const bounds = stage.getBoundingClientRect();
    if (bounds.width <= 0 || bounds.height <= 0) return;

    const action = target.closest('.wall-tile-resize') ? 'resize' : 'move';
    e.preventDefault();
    selectWallTile(jobId);
    cancelWallDrag();
    const canvas = computeWallCanvas(bounds.width, bounds.height, _wallLayoutAspect);
    if (canvas.width <= 0 || canvas.height <= 0) return;
    _wallDrag = {
        jobId,
        action,
        pointerId: e.pointerId,
        startX: e.clientX,
        startY: e.clientY,
        canvasWidth: canvas.width,
        canvasHeight: canvas.height,
        orig: { ...rect },
        moved: false,
    };
    tile.classList.add('wall-tile-dragging');
    try {
        if (tile.setPointerCapture && e.pointerId != null) tile.setPointerCapture(e.pointerId);
    } catch (err) { /* capture is a nice-to-have */ }
}

function onWallTilePointerMove(e) {
    if (!_wallDrag || !_wallEditing) return;
    if (e.pointerId != null && e.pointerId !== _wallDrag.pointerId) return;
    const drag = _wallDrag;
    const dx = (e.clientX - drag.startX) / drag.canvasWidth;
    const dy = (e.clientY - drag.startY) / drag.canvasHeight;
    const snapOn = !!_wallOptions.snapGrid;
    const snapStep = WALL_EDIT_SNAP;

    if (drag.action === 'move') {
        let x = drag.orig.x + dx;
        let y = drag.orig.y + dy;
        x = Math.min(1 - drag.orig.w, Math.max(0, x));
        y = Math.min(1 - drag.orig.h, Math.max(0, y));
        if (snapOn) {
            x = Math.round(x / snapStep) * snapStep;
            y = Math.round(y / snapStep) * snapStep;
            const targets = getWallSnapTargets(drag.jobId);
            x = snapWallMove(x, drag.orig.w, targets.xs, WALL_SNAP_PX / drag.canvasWidth);
            y = snapWallMove(y, drag.orig.h, targets.ys, WALL_SNAP_PX / drag.canvasHeight);
            x = Math.min(1 - drag.orig.w, Math.max(0, x));
            y = Math.min(1 - drag.orig.h, Math.max(0, y));
        }
        _wallCustomRects[drag.jobId] = { x, y, w: drag.orig.w, h: drag.orig.h };
    } else {
        let w = drag.orig.w + dx;
        let h = drag.orig.h + dy;
        const maxW = 1 - drag.orig.x;
        const maxH = 1 - drag.orig.y;
        w = Math.min(maxW, Math.max(WALL_MIN_RECT, w));
        h = Math.min(maxH, Math.max(WALL_MIN_RECT, h));
        if (snapOn) {
            w = Math.round(w / snapStep) * snapStep;
            h = Math.round(h / snapStep) * snapStep;
            w = Math.min(maxW, Math.max(WALL_MIN_RECT, w));
            h = Math.min(maxH, Math.max(WALL_MIN_RECT, h));
            const targets = getWallSnapTargets(drag.jobId);
            w = snapWallResize(
                drag.orig.x, w, WALL_MIN_RECT, maxW,
                targets.xs, WALL_SNAP_PX / drag.canvasWidth
            );
            h = snapWallResize(
                drag.orig.y, h, WALL_MIN_RECT, maxH,
                targets.ys, WALL_SNAP_PX / drag.canvasHeight
            );
            w = Math.min(maxW, Math.max(WALL_MIN_RECT, w));
            h = Math.min(maxH, Math.max(WALL_MIN_RECT, h));
        }
        _wallCustomRects[drag.jobId] = { x: drag.orig.x, y: drag.orig.y, w, h };
    }
    drag.moved = true;
    layoutWall();
}

function updateWallToolbar() {
    const selected = getSelectedWallJobs();
    const count = document.getElementById('wall-camera-count');
    if (count) count.textContent = `${selected.length}/${_wallJobs.length}`;

    const status = document.getElementById('wall-status');
    if (status) {
        if (_wallEditing) {
            status.textContent = 'Drag a camera to move it · drag its corner handle to resize · changes save automatically';
        } else if (_wallFocusedJobId != null && _wallJobs.some(job => job.id === _wallFocusedJobId)) {
            const focused = _wallJobs.find(job => job.id === _wallFocusedJobId);
            status.textContent = `Viewing ${focused.name || 'Camera'} · click again to show all cameras · auto-refresh every ${_wallOptions.refreshSeconds} s`;
        } else if (_wallJobs.length) {
            status.textContent = `Showing ${selected.length} of ${_wallJobs.length} cameras · auto-refresh every ${_wallOptions.refreshSeconds} s`;
        } else {
            status.textContent = 'No cameras configured';
        }
    }

    const editButton = document.getElementById('wall-edit-btn');
    if (editButton) {
        editButton.textContent = _wallEditing ? 'Done' : 'Edit layout';
        editButton.classList.toggle('btn-accent', _wallEditing);
        editButton.classList.toggle('btn-secondary', !_wallEditing);
        editButton.setAttribute('aria-pressed', _wallEditing ? 'true' : 'false');
    }

    const autoButton = document.getElementById('wall-auto-btn');
    if (autoButton) autoButton.hidden = _wallLayoutMode !== 'custom';
}

function createWallTile() {
    const tile = document.createElement('div');
    tile.className = 'wall-tile';
    tile.innerHTML = `
        <div class="wall-tile-placeholder">
            <svg width="34" height="34" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">
                <rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8.5" cy="8.5" r="1.5"/><path d="M21 15l-5-5L5 21"/>
            </svg>
            <span class="wall-tile-placeholder-text">No snapshot yet</span>
        </div>
        <img class="wall-tile-image" alt="" decoding="async" style="display:none" onload="onWallImageLoad(this)" onerror="onWallImageError(this)">
        <div class="wall-tile-label">
            <span class="wall-tile-name"></span>
            <span class="wall-tile-time"></span>
        </div>
        <div class="wall-tile-resize" title="Drag to resize" aria-hidden="true"></div>`;
    return tile;
}

function syncWallTiles() {
    const stage = document.getElementById('wall-stage');
    if (!stage) return;

    const selected = getSelectedWallJobs();
    const selectedIds = new Set(selected.map(job => job.id));

    for (const [jobId, tile] of [..._wallTiles.entries()]) {
        if (!selectedIds.has(jobId)) {
            tile.remove();
            _wallTiles.delete(jobId);
        }
    }
    if (_wallSelectedTileId != null && !selectedIds.has(_wallSelectedTileId)) {
        _wallSelectedTileId = null;
    }
    if (_wallFocusedJobId != null && !selectedIds.has(_wallFocusedJobId)) {
        _wallFocusedJobId = null;
    }

    selected.forEach(job => {
        let tile = _wallTiles.get(job.id);
        if (!tile) {
            tile = createWallTile();
            _wallTiles.set(job.id, tile);
        }
        // Appending in listing order keeps tiles stable when the selection
        // changes without rebuilding (and re-downloading) the whole wall.
        stage.appendChild(tile);
        updateWallTile(tile, job);
    });

    const empty = document.getElementById('wall-empty');
    if (empty) {
        const showEmpty = selected.length === 0;
        empty.hidden = !showEmpty;
        if (showEmpty) {
            const title = document.getElementById('wall-empty-title');
            const text = document.getElementById('wall-empty-text');
            const button = document.getElementById('wall-empty-btn');
            if (_wallJobs.length) {
                if (title) title.textContent = 'No cameras selected';
                if (text) text.textContent = 'Choose which cameras to show on the wall.';
                if (button) button.textContent = 'Choose cameras';
            } else {
                if (title) title.textContent = 'No cameras configured';
                if (text) text.textContent = 'Create a capture job to put its live snapshot on the wall.';
                if (button) button.textContent = 'Go to Jobs';
            }
        }
    }

    applyWallFocusState();
    scheduleWallLayout();
}

function updateWallTile(tile, job) {
    tile.dataset.jobId = String(job.id);

    const name = tile.querySelector('.wall-tile-name');
    const time = tile.querySelector('.wall-tile-time');
    const image = tile.querySelector('.wall-tile-image');
    const placeholder = tile.querySelector('.wall-tile-placeholder');
    const placeholderText = tile.querySelector('.wall-tile-placeholder-text');
    if (name) name.textContent = job.name || 'Camera';
    if (time) time.textContent = job.capture_id != null ? formatDateTime(job.captured_at) : '';

    const captureId = job.capture_id != null ? Number(job.capture_id) : null;
    const currentId = tile.dataset.captureId ? Number(tile.dataset.captureId) : null;

    if (captureId === null) {
        if (currentId !== null) {
            tile.dataset.captureId = '';
            tile.dataset.loadingCaptureId = '';
            tile.dataset.imageReady = '';
            image.removeAttribute('src');
            image.style.display = 'none';
        }
        if (placeholder) placeholder.style.display = '';
        if (placeholderText) placeholderText.textContent = 'Waiting for first snapshot';
        return;
    }

    if (currentId === captureId) return;

    const hadImage = tile.dataset.imageReady === '1' && image.getAttribute('src');
    const url = `${API_BASE}/captures/${captureId}/image?v=${captureId}`;

    if (!hadImage) {
        tile.dataset.captureId = String(captureId);
        tile.dataset.imageReady = '';
        if (placeholderText) placeholderText.textContent = 'Loading snapshot…';
        image.src = url;
        return;
    }

    // A new frame arrived: preload it before swapping, so a slow or failed
    // fetch never replaces the currently visible snapshot with a blank tile.
    // captureId only commits once the loader succeeds, which also gives a
    // failed fetch another chance on the next poll.
    if (tile.dataset.loadingCaptureId === String(captureId)) return;
    tile.dataset.loadingCaptureId = String(captureId);
    const loader = new Image();
    loader.onload = () => {
        if (tile.dataset.loadingCaptureId !== String(captureId)) return;
        tile.dataset.loadingCaptureId = '';
        tile.dataset.captureId = String(captureId);
        const aspect = loader.naturalWidth / loader.naturalHeight;
        if (Number.isFinite(aspect) && aspect > 0) {
            _wallAspects.set(job.id, aspect);
            scheduleWallLayout();
        }
        image.src = url;
    };
    loader.onerror = () => {
        if (tile.dataset.loadingCaptureId === String(captureId)) {
            tile.dataset.loadingCaptureId = '';
        }
    };
    loader.src = url;
}

function onWallImageLoad(image) {
    const tile = image.closest('.wall-tile');
    if (!tile) return;

    const jobId = Number(tile.dataset.jobId);
    const aspect = image.naturalWidth / image.naturalHeight;
    if (Number.isFinite(aspect) && aspect > 0) {
        _wallAspects.set(jobId, aspect);
    }

    tile.dataset.imageReady = '1';
    image.style.display = '';
    const placeholder = tile.querySelector('.wall-tile-placeholder');
    if (placeholder) placeholder.style.display = 'none';

    tile.classList.add('wall-tile-updated');
    setTimeout(() => tile.classList.remove('wall-tile-updated'), 700);
    scheduleWallLayout();
}

function onWallImageError(image) {
    const tile = image.closest('.wall-tile');
    if (!tile) return;

    // A preloaded frame that fails to load never touches this <img>, so the
    // previous snapshot stays visible. Reaching here means the visible frame
    // itself failed: show the placeholder and clear the identity so the next
    // poll retries the same capture.
    image.style.display = 'none';
    tile.dataset.imageReady = '';
    tile.dataset.captureId = '';
    tile.dataset.loadingCaptureId = '';
    const placeholder = tile.querySelector('.wall-tile-placeholder');
    const placeholderText = tile.querySelector('.wall-tile-placeholder-text');
    if (placeholder) placeholder.style.display = '';
    if (placeholderText) placeholderText.textContent = 'Snapshot unavailable';
}

function handleWallEmptyAction() {
    if (!_wallJobs.length) navigateTo('/jobs');
    else openWallSelector();
}

function scheduleWallLayout() {
    if (currentView !== 'wall' || _wallLayoutFrame != null) return;
    const run = () => {
        _wallLayoutFrame = null;
        layoutWall();
    };
    if (typeof requestAnimationFrame === 'function') _wallLayoutFrame = requestAnimationFrame(run);
    else _wallLayoutFrame = setTimeout(run, 16);
}

function layoutWall() {
    const stage = document.getElementById('wall-stage');
    if (!stage || currentView !== 'wall') return;

    const jobs = getSelectedWallJobs();
    const width = stage.clientWidth;
    const height = stage.clientHeight;
    if (!jobs.length || width <= 0 || height <= 0) return;

    if (_wallFocusedJobId != null && jobs.some(job => job.id === _wallFocusedJobId)) {
        const tile = _wallTiles.get(_wallFocusedJobId);
        const aspect = _wallAspects.get(_wallFocusedJobId) || WALL_DEFAULT_ASPECT;
        const rect = computeWallLayout([aspect], width, height, 0)[0];
        if (tile && rect) {
            tile.style.transform = `translate(${rect.x}px, ${rect.y}px)`;
            tile.style.width = `${rect.width}px`;
            tile.style.height = `${rect.height}px`;
        }
        return;
    }

    if (_wallLayoutMode === 'custom') {
        if (ensureWallCustomRects(jobs)) saveWallLayout();
        const canvas = computeWallCanvas(width, height, _wallLayoutAspect);
        if (canvas.width <= 0 || canvas.height <= 0) return;
        jobs.forEach((job) => {
            const tile = _wallTiles.get(job.id);
            const rect = _wallCustomRects[job.id];
            if (!tile || !rect) return;
            tile.style.transform = `translate(${canvas.offsetX + rect.x * canvas.width}px, ${canvas.offsetY + rect.y * canvas.height}px)`;
            tile.style.width = `${rect.w * canvas.width}px`;
            tile.style.height = `${rect.h * canvas.height}px`;
        });
        return;
    }

    const rects = computeWallLayout(
        jobs.map(job => _wallAspects.get(job.id) || WALL_DEFAULT_ASPECT),
        width,
        height,
        _wallOptions.gap,
    );

    jobs.forEach((job, index) => {
        const tile = _wallTiles.get(job.id);
        const rect = rects[index];
        if (!tile || !rect) return;
        tile.style.transform = `translate(${rect.x}px, ${rect.y}px)`;
        tile.style.width = `${rect.width}px`;
        tile.style.height = `${rect.height}px`;
    });
}


// ===== Capture Comparison =====
let compareState = {
    jobId: null,
    captureA: null,
    captureB: null,
    mode: 'side',
    firstTime: null,
    lastTime: null
};

async function openCaptureCompareFromSelection() {
    const ids = [...captureSelection.selected];
    if (ids.length === 0 || ids.length > 2) return;

    try {
        if (ids.length === 2) {
            const [capA, capB] = await Promise.all([
                apiRequest(`/captures/${ids[0]}`),
                apiRequest(`/captures/${ids[1]}`)
            ]);
            // Order by time: older on left
            const sorted = [capA, capB].sort((a, b) =>
                new Date(a.captured_at) - new Date(b.captured_at)
            );
            await openCompareWithCaptures(sorted[0], sorted[1]);
        } else {
            const cap = await apiRequest(`/captures/${ids[0]}`);
            if (!cap.job_id) {
                showNotification('Cannot compare: capture has no job', 'error');
                return;
            }
            const range = await apiRequest(`/captures/job/${cap.job_id}/time-range`);
            if (range.count < 2) {
                showNotification('Need at least 2 captures in this job to compare', 'error');
                return;
            }
            // If selected is the newest, pair with oldest; otherwise pair with newest
            const isNewest = cap.captured_at === range.last_capture_time;
            const pairTimestamp = isNewest ? range.first_capture_time : range.last_capture_time;
            const pairCap = await apiRequest(`/captures/job/${cap.job_id}/nearest`, {
                query: { timestamp: pairTimestamp }
            });
            // Order by time
            const sorted = [cap, pairCap].sort((a, b) =>
                new Date(a.captured_at) - new Date(b.captured_at)
            );
            await openCompareWithCaptures(sorted[0], sorted[1]);
        }
    } catch (e) {
        console.error('Failed to open comparison:', e);
        showNotification('Failed to load captures for comparison', 'error');
    }
}

async function openCompareWithCaptures(capA, capB) {
    compareState = {
        jobId: capA.job_id || capB.job_id,
        captureA: capA,
        captureB: capB,
        mode: 'side',
        firstTime: capA.captured_at,
        lastTime: capB.captured_at
    };

    setCompareMode('side');

    // Populate job selector and controls for further browsing
    const select = document.getElementById('compare-job-select');
    select.innerHTML = '<option value="">Choose a job...</option>';
    try {
        const jobs = await apiRequest('/jobs/');
        jobs.filter(j => j.capture_count >= 2).forEach(job => {
            const opt = document.createElement('option');
            opt.value = job.id;
            opt.textContent = `${job.name} (${job.capture_count} captures)`;
            select.appendChild(opt);
        });
    } catch (_) {}

    if (compareState.jobId) {
        select.value = compareState.jobId;
        // Set date pickers and store actual job range for First vs Last
        const range = await apiRequest(`/captures/job/${compareState.jobId}/time-range`).catch(() => null);
        if (range) {
            compareState.firstTime = range.first_capture_time;
            compareState.lastTime = range.last_capture_time;
            const firstLocal = isoToDatetimeLocal(range.first_capture_time);
            const lastLocal = isoToDatetimeLocal(range.last_capture_time);
            const dateA = document.getElementById('compare-date-a');
            const dateB = document.getElementById('compare-date-b');
            dateA.min = firstLocal; dateA.max = lastLocal;
            dateB.min = firstLocal; dateB.max = lastLocal;
            dateA.value = isoToDatetimeLocal(capA.captured_at);
            dateB.value = isoToDatetimeLocal(capB.captured_at);
        }
        document.getElementById('compare-controls').style.display = '';
    } else {
        document.getElementById('compare-controls').style.display = 'none';
    }

    // Load images directly
    const imgUrlA = `${API_BASE}/captures/${capA.id}/image`;
    const imgUrlB = `${API_BASE}/captures/${capB.id}/image`;
    const labelA = formatDateTime(capA.captured_at);
    const labelB = formatDateTime(capB.captured_at);

    document.getElementById('compare-img-a').src = imgUrlA;
    document.getElementById('compare-img-b').src = imgUrlB;
    document.getElementById('compare-label-a').textContent = labelA;
    document.getElementById('compare-label-b').textContent = labelB;
    document.getElementById('compare-slider-img-a').src = imgUrlA;
    document.getElementById('compare-slider-img-b').src = imgUrlB;
    document.getElementById('compare-slider-label-a').textContent = labelA;
    document.getElementById('compare-slider-label-b').textContent = labelB;

    document.getElementById('compare-display').style.display = '';
    document.getElementById('compare-empty').style.display = 'none';

    showModal('compare-modal');
    updateSliderPosition(0.5);
}

async function openCompareModal(preselectedJobId) {
    compareState = { jobId: null, captureA: null, captureB: null, mode: 'side', firstTime: null, lastTime: null };
    document.getElementById('compare-controls').style.display = 'none';
    document.getElementById('compare-display').style.display = 'none';
    document.getElementById('compare-empty').style.display = '';
    document.getElementById('compare-empty').textContent = 'Select a job to begin comparing captures';
    setCompareMode('side');

    const select = document.getElementById('compare-job-select');
    select.innerHTML = '<option value="">Choose a job...</option>';
    try {
        const jobs = await apiRequest('/jobs/');
        const jobsWithCaptures = jobs.filter(j => j.capture_count >= 2);
        jobsWithCaptures.forEach(job => {
            const opt = document.createElement('option');
            opt.value = job.id;
            opt.textContent = `${job.name} (${job.capture_count} captures)`;
            select.appendChild(opt);
        });
    } catch (e) {
        console.error('Failed to load jobs for comparison:', e);
    }

    const activeFilter = preselectedJobId || capturesState.jobFilter;
    if (activeFilter) {
        select.value = activeFilter;
    }

    showModal('compare-modal');

    if (activeFilter && select.value) {
        await onCompareJobSelected();
    }
}

async function onCompareJobSelected() {
    const jobId = parseInt(document.getElementById('compare-job-select').value);
    if (!jobId) {
        document.getElementById('compare-controls').style.display = 'none';
        document.getElementById('compare-display').style.display = 'none';
        document.getElementById('compare-empty').style.display = '';
        document.getElementById('compare-empty').textContent = 'Select a job to begin comparing captures';
        return;
    }

    compareState.jobId = jobId;
    document.getElementById('compare-empty').textContent = 'Loading captures...';

    try {
        const range = await apiRequest(`/captures/job/${jobId}/time-range`);
        if (range.count < 2) {
            document.getElementById('compare-empty').textContent = 'This job needs at least 2 captures to compare.';
            document.getElementById('compare-controls').style.display = 'none';
            document.getElementById('compare-display').style.display = 'none';
            return;
        }

        compareState.firstTime = range.first_capture_time;
        compareState.lastTime = range.last_capture_time;

        const firstLocal = isoToDatetimeLocal(range.first_capture_time);
        const lastLocal = isoToDatetimeLocal(range.last_capture_time);

        const dateA = document.getElementById('compare-date-a');
        const dateB = document.getElementById('compare-date-b');
        dateA.min = firstLocal;
        dateA.max = lastLocal;
        dateB.min = firstLocal;
        dateB.max = lastLocal;

        document.getElementById('compare-controls').style.display = '';
        document.getElementById('compare-empty').style.display = 'none';

        await compareFirstLast();
    } catch (e) {
        console.error('Failed to load capture range:', e);
        document.getElementById('compare-empty').textContent = 'Failed to load capture data.';
    }
}

async function compareFirstLast() {
    if (!compareState.jobId || !compareState.firstTime || !compareState.lastTime) return;

    document.getElementById('compare-date-a').value = isoToDatetimeLocal(compareState.firstTime);
    document.getElementById('compare-date-b').value = isoToDatetimeLocal(compareState.lastTime);

    await loadCompareCaptures(compareState.firstTime, compareState.lastTime);
}

async function onCompareDateChanged(which) {
    const dateA = document.getElementById('compare-date-a').value;
    const dateB = document.getElementById('compare-date-b').value;

    if (!dateA || !dateB) return;

    const tsA = new Date(dateA).toISOString();
    const tsB = new Date(dateB).toISOString();

    if (tsB <= tsA) {
        showNotification('Capture B must be after Capture A', 'error');
        return;
    }

    await loadCompareCaptures(tsA, tsB);
}

async function loadCompareCaptures(timestampA, timestampB) {
    try {
        const [capA, capB] = await Promise.all([
            apiRequest(`/captures/job/${compareState.jobId}/nearest`, { query: { timestamp: timestampA } }),
            apiRequest(`/captures/job/${compareState.jobId}/nearest`, { query: { timestamp: timestampB } })
        ]);

        if (capA.id === capB.id) {
            document.getElementById('compare-display').style.display = 'none';
            document.getElementById('compare-empty').style.display = '';
            document.getElementById('compare-empty').textContent = 'Both dates resolve to the same capture. Try a wider range.';
            return;
        }

        compareState.captureA = capA;
        compareState.captureB = capB;

        const imgUrlA = `${API_BASE}/captures/${capA.id}/image`;
        const imgUrlB = `${API_BASE}/captures/${capB.id}/image`;
        const labelA = formatDateTime(capA.captured_at);
        const labelB = formatDateTime(capB.captured_at);

        // Side by side
        document.getElementById('compare-img-a').src = imgUrlA;
        document.getElementById('compare-img-b').src = imgUrlB;
        document.getElementById('compare-label-a').textContent = labelA;
        document.getElementById('compare-label-b').textContent = labelB;

        // Slider
        document.getElementById('compare-slider-img-a').src = imgUrlA;
        document.getElementById('compare-slider-img-b').src = imgUrlB;
        document.getElementById('compare-slider-label-a').textContent = labelA;
        document.getElementById('compare-slider-label-b').textContent = labelB;

        document.getElementById('compare-display').style.display = '';
        document.getElementById('compare-empty').style.display = 'none';

        updateSliderPosition(0.5);
    } catch (e) {
        console.error('Failed to load comparison captures:', e);
        showNotification('Failed to load captures for comparison', 'error');
    }
}

function setCompareMode(mode) {
    compareState.mode = mode;

    document.getElementById('compare-mode-side').classList.toggle('active', mode === 'side');
    document.getElementById('compare-mode-slider').classList.toggle('active', mode === 'slider');

    document.getElementById('compare-side-by-side').style.display = mode === 'side' ? '' : 'none';
    document.getElementById('compare-slider').style.display = mode === 'slider' ? '' : 'none';

    if (mode === 'slider') {
        const imgB = document.getElementById('compare-slider-img-b');
        if (imgB.complete && imgB.naturalWidth) {
            initSliderWidth();
        } else {
            imgB.onload = initSliderWidth;
        }
    }
}

function initSliderWidth() {
    const container = document.getElementById('compare-slider-container');
    if (container) {
        container.style.setProperty('--slider-full-width', container.offsetWidth + 'px');
        updateSliderPosition(0.5);
    }
}

function updateSliderPosition(ratio) {
    const overlay = document.getElementById('compare-slider-overlay');
    const handle = document.getElementById('compare-slider-handle');
    if (overlay && handle) {
        const pct = (ratio * 100).toFixed(2) + '%';
        overlay.style.width = pct;
        handle.style.left = pct;
    }
}

// Slider drag interaction
(function() {
    let isDragging = false;

    function getSliderRatio(e, container) {
        const rect = container.getBoundingClientRect();
        const clientX = e.touches ? e.touches[0].clientX : e.clientX;
        return Math.max(0, Math.min(1, (clientX - rect.left) / rect.width));
    }

    document.addEventListener('mousedown', function(e) {
        const container = document.getElementById('compare-slider-container');
        if (container && container.contains(e.target)) {
            isDragging = true;
            updateSliderPosition(getSliderRatio(e, container));
            e.preventDefault();
        }
    });

    document.addEventListener('mousemove', function(e) {
        if (!isDragging) return;
        const container = document.getElementById('compare-slider-container');
        if (container) updateSliderPosition(getSliderRatio(e, container));
    });

    document.addEventListener('mouseup', function() {
        isDragging = false;
    });

    document.addEventListener('touchstart', function(e) {
        const container = document.getElementById('compare-slider-container');
        if (container && container.contains(e.target)) {
            isDragging = true;
            updateSliderPosition(getSliderRatio(e, container));
        }
    }, { passive: true });

    document.addEventListener('touchmove', function(e) {
        if (!isDragging) return;
        const container = document.getElementById('compare-slider-container');
        if (container) {
            updateSliderPosition(getSliderRatio(e, container));
            e.preventDefault();
        }
    }, { passive: false });

    document.addEventListener('touchend', function() {
        isDragging = false;
    });
})();
