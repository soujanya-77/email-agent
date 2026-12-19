/* InboxPilot dashboard — vanilla JS, no dependencies, DOM-safe rendering. */
(() => {
  'use strict';

  const SVG_NS = 'http://www.w3.org/2000/svg';
  const MUTATING = new Set(['POST', 'PUT', 'PATCH', 'DELETE']);
  const DRAFT_TABS = [
    { key: 'pending', label: 'Pending' },
    { key: 'sent', label: 'Sent' },
    { key: 'rejected', label: 'Rejected' },
  ];
  const MAX_VISIBLE_DRAFTS = 4;
  const DRAFTS_STEP = 5;
  const MAX_VISIBLE_EMAILS = 10;
  const EMAILS_STEP = 10;

  const WEEKDAYS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
  const WEEKDAYS_LONG = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];
  const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  const MONTHS_LONG = [
    'January', 'February', 'March', 'April', 'May', 'June',
    'July', 'August', 'September', 'October', 'November', 'December',
  ];

  const ACTIVITY_STYLES = {
    run: { icon: 'refresh', color: '#2B5C99', tint: '#E6EEF8' },
    draft_created: { icon: 'edit', color: '#9D6A1C', tint: '#F7EBD5' },
    draft_edited: { icon: 'edit', color: '#9D6A1C', tint: '#F7EBD5' },
    draft_sent: { icon: 'send', color: '#155A43', tint: '#E1F1E9' },
    draft_rejected: { icon: 'trash', color: '#A93A2E', tint: '#FAE4E0' },
    digest_sent: { icon: 'plane', color: '#155A43', tint: '#E1F1E9' },
    digest_failed: { icon: 'alert', color: '#A93A2E', tint: '#FAE4E0' },
    send_failed: { icon: 'alert', color: '#A93A2E', tint: '#FAE4E0' },
    demo_reset: { icon: 'refresh', color: '#2B5C99', tint: '#E6EEF8' },
  };

  const state = {
    data: null,
    loaded: false,
    loading: false,
    fatal: null,
    busy: null,
    draftTab: 'pending',
    draftLimit: MAX_VISIBLE_DRAFTS,
    emailLabel: null,
    emailNeeds: false,
    emailSearch: '',
    emailLimit: MAX_VISIBLE_EMAILS,
    expandedEmails: new Set(),
    editing: null,
    confirm: null,
    digestMode: 'html',
    digestConfirm: null,
    digestFrameKey: null,
  };

  const $ = (id) => document.getElementById(id);

  /* ------------------------------------------------------------------------
     Tiny DOM helpers (all dynamic text goes through textContent)
     ------------------------------------------------------------------------ */

  function appendChildren(node, children) {
    for (const child of children.flat(Infinity)) {
      if (child === null || child === undefined || child === false) continue;
      node.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
  }

  function el(tag, props, ...children) {
    const node = document.createElement(tag);
    if (props) {
      for (const [key, value] of Object.entries(props)) {
        if (value === null || value === undefined || value === false) continue;
        if (key === 'class') node.className = value;
        else if (key === 'text') node.textContent = value;
        else if (key === 'dataset') Object.assign(node.dataset, value);
        else if (value === true) node.setAttribute(key, '');
        else node.setAttribute(key, String(value));
      }
    }
    appendChildren(node, children);
    return node;
  }

  function icon(name) {
    const svg = document.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('class', 'icon');
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('focusable', 'false');
    const use = document.createElementNS(SVG_NS, 'use');
    use.setAttribute('href', `#i-${name}`);
    svg.append(use);
    return svg;
  }

  function spinner() {
    return el('span', { class: 'spinner', 'aria-hidden': 'true' });
  }

  function clear(node) {
    if (node) node.replaceChildren();
  }

  function safeColor(value, fallback) {
    return typeof value === 'string' && /^#[0-9a-fA-F]{3,8}$/.test(value) ? value : fallback;
  }

  /* ------------------------------------------------------------------------
     Formatting helpers (timezone-aware, using the server's clock as "now")
     ------------------------------------------------------------------------ */

  const DEFAULTS = { timezone: 'UTC', now: new Date().toISOString() };

  function ws() {
    return state.data ? state.data.workspace : DEFAULTS;
  }

  function tzParts(date, tz) {
    try {
      const parts = new Intl.DateTimeFormat('en-US', {
        timeZone: tz,
        year: 'numeric', month: '2-digit', day: '2-digit',
        hour: '2-digit', minute: '2-digit', second: '2-digit',
        hourCycle: 'h23',
      }).formatToParts(date);
      const out = {};
      for (const part of parts) if (part.type !== 'literal') out[part.type] = part.value;
      return {
        year: Number(out.year),
        month: Number(out.month),
        day: Number(out.day),
        hour: Number(out.hour) % 24,
        minute: Number(out.minute),
        second: Number(out.second),
      };
    } catch (err) {
      return {
        year: date.getFullYear(), month: date.getMonth() + 1, day: date.getDate(),
        hour: date.getHours(), minute: date.getMinutes(), second: date.getSeconds(),
      };
    }
  }

  function dayStamp(p) {
    return Math.floor(Date.UTC(p.year, p.month - 1, p.day) / 86400000);
  }

  function weekdayIndex(p) {
    return new Date(Date.UTC(p.year, p.month - 1, p.day)).getUTCDay();
  }

  function fmtClock(iso, tz) {
    const p = tzParts(new Date(iso), tz);
    const hour12 = p.hour % 12 || 12;
    return `${hour12}:${String(p.minute).padStart(2, '0')} ${p.hour >= 12 ? 'PM' : 'AM'}`;
  }

  function fmtEmailTime(iso, tz, refIso) {
    if (!iso) return '';
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return '';
    const p = tzParts(d, tz);
    const r = tzParts(new Date(refIso), tz);
    const diff = dayStamp(r) - dayStamp(p);
    const clock = fmtClock(iso, tz);
    if (diff === 0) return `Today · ${clock}`;
    if (diff === 1) return `Yesterday · ${clock}`;
    const label = `${WEEKDAYS[weekdayIndex(p)]} ${p.day} ${MONTHS[p.month - 1]}`;
    if (p.year !== r.year) return `${label} ${p.year}`;
    return `${label} · ${clock}`;
  }

  function fmtLongDate(date, tz) {
    const p = tzParts(date, tz);
    return `${WEEKDAYS_LONG[weekdayIndex(p)]}, ${p.day} ${MONTHS_LONG[p.month - 1]} ${p.year}`;
  }

  function fmtShortDate(date, tz) {
    const p = tzParts(date, tz);
    return `${WEEKDAYS[weekdayIndex(p)]} ${p.day} ${MONTHS[p.month - 1]}`;
  }

  function fmtDateOnly(iso, tz) {
    if (!iso) return '';
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return '';
    const p = tzParts(d, tz);
    return `${WEEKDAYS[weekdayIndex(p)]}, ${p.day} ${MONTHS[p.month - 1]}`;
  }

  function greetingFor(tz) {
    const hour = tzParts(new Date(ws().now), tz).hour;
    if (hour < 12) return 'Good morning';
    if (hour < 17) return 'Good afternoon';
    return 'Good evening';
  }

  function timeAgo(iso) {
    if (!iso) return '';
    const then = new Date(iso).getTime();
    if (Number.isNaN(then)) return '';
    const now = new Date(ws().now).getTime();
    const sec = Math.max(0, Math.round((now - then) / 1000));
    if (sec < 45) return 'just now';
    if (sec < 90) return '1 min ago';
    if (sec < 3600) return `${Math.round(sec / 60)} min ago`;
    if (sec < 7200) return '1 hr ago';
    if (sec < 86400) return `${Math.round(sec / 3600)} hr ago`;
    return fmtEmailTime(iso, ws().timezone, ws().now);
  }

  function initials(name) {
    const clean = String(name || '').split(/[—–]/)[0].trim();
    if (!clean) return '?';
    const tokens = clean.split(/[\s.@_-]+/).filter(Boolean);
    if (!tokens.length) return '?';
    if (tokens.length === 1) return tokens[0].slice(0, 2).toUpperCase();
    return (tokens[0][0] + tokens[tokens.length - 1][0]).toUpperCase();
  }

  function displayName(email) {
    if (email && email.sender_name) return email.sender_name;
    if (email && email.sender_email) return email.sender_email.split('@')[0];
    return 'Unknown sender';
  }

  function plural(count, singular, pluralForm) {
    return count === 1 ? singular : (pluralForm || `${singular}s`);
  }

  function formatSeconds(value) {
    const sec = Number(value) || 0;
    if (sec < 60) return `${sec.toFixed(sec < 10 ? 1 : 0)}s`;
    const min = Math.floor(sec / 60);
    const rest = Math.round(sec % 60);
    return `${min}m ${String(rest).padStart(2, '0')}s`;
  }

  /* ------------------------------------------------------------------------
     API + toasts
     ------------------------------------------------------------------------ */

  async function api(path, options = {}) {
    const method = options.method || 'GET';
    const headers = { Accept: 'application/json' };
    let body;
    if (options.body !== undefined) {
      headers['Content-Type'] = 'application/json';
      body = JSON.stringify(options.body);
    }
    if (MUTATING.has(method)) headers['X-InboxPilot-Request'] = '1';
    let response;
    try {
      response = await fetch(path, { method, headers, body, cache: 'no-store' });
    } catch (err) {
      throw new Error('Could not reach the InboxPilot server. Check that it is still running and try again.');
    }
    let payload = null;
    try {
      payload = await response.json();
    } catch (err) {
      payload = null;
    }
    if (!response.ok) {
      const detail = payload && typeof payload.detail === 'string' ? payload.detail : null;
      throw new Error(detail || `Request failed (${response.status} ${response.statusText || 'error'}).`);
    }
    return payload;
  }

  function dismissToast(node) {
    if (!node || !node.isConnected || node.classList.contains('is-leaving')) return;
    node.classList.add('is-leaving');
    window.setTimeout(() => node.remove(), 230);
  }

  function toast(message, kind = 'success') {
    const stack = $('toasts');
    if (!stack) return;
    const node = el('div', { class: `toast${kind === 'error' ? ' is-error' : ''}`, role: 'status' },
      el('span', { class: 'toast-icon' }, icon(kind === 'error' ? 'alert' : 'check')),
      el('span', { class: 'toast-msg', text: message }),
    );
    const close = el('button', { class: 'toast-close', type: 'button', 'aria-label': 'Dismiss notification' }, icon('close'));
    close.addEventListener('click', () => dismissToast(node));
    node.append(close);
    stack.append(node);
    while (stack.children.length > 3) stack.firstElementChild.remove();
    window.setTimeout(() => dismissToast(node), kind === 'error' ? 7000 : 4600);
  }

  /* ------------------------------------------------------------------------
     Lookups
     ------------------------------------------------------------------------ */

  function labelSpec(name) {
    const labels = (state.data && state.data.labels) || [];
    return labels.find((item) => item.name === name) || { name: name || 'FYI', color: '#526174', tint: '#EBEFF4' };
  }

  function labelPill(name) {
    if (!name) return null;
    const spec = labelSpec(name);
    const pill = el('span', { class: 'label-pill', text: name });
    pill.style.setProperty('--pill-color', safeColor(spec.color, '#526174'));
    pill.style.setProperty('--pill-tint', safeColor(spec.tint, '#EBEFF4'));
    return pill;
  }

  function avatar(name, extraClass = '') {
    return el('span', { class: `avatar ${extraClass}`.trim(), 'aria-hidden': 'true', text: initials(name) });
  }

  function statusPill(status) {
    const map = {
      pending: { label: 'Pending', cls: 'is-pending' },
      sent: { label: 'Sent', cls: 'is-sent' },
      rejected: { label: 'Rejected', cls: 'is-rejected' },
    };
    const info = map[status] || map.pending;
    return el('span', { class: `status-pill ${info.cls}`, text: info.label });
  }

  function emptyInline(iconName, title, body, extraClass = '') {
    return el('div', { class: `empty-inline ${extraClass}`.trim() },
      el('span', { class: 'empty-icon' }, icon(iconName)),
      el('h3', { text: title }),
      el('p', { text: body }),
    );
  }

  /* ------------------------------------------------------------------------
     Render: header, hero, stats, empty/fatal
     ------------------------------------------------------------------------ */

  function renderStatic() {
    const chipRow = $('status-chips');
    clear(chipRow);
    const anyBusy = Boolean(state.busy) || state.loading;
    const runBtn = $('run-triage-btn');
    const refreshBtn = $('refresh-btn');

    if (state.data) {
      const d = state.data;
      const kind = d.workspace.mode === 'demo' ? 'Demo workspace' : 'Google account';
      const transport = d.workspace.transport === 'mcp' ? 'MCP' : 'REST';
      const modeChip = el('span', { class: 'chip', title: `${d.workspace.mode_label} · ${d.workspace.transport_label}` },
        el('span', { class: 'chip-dot' }), `${kind} · ${transport}`);
      const engineLabel = d.workspace.engine.startsWith('llm:')
        ? `LLM · ${d.workspace.engine.slice(4)}`
        : 'Offline engine';
      const engineChip = el('span', { class: 'chip', title: `Triage engine: ${d.workspace.engine}` },
        icon('cpu'), engineLabel);
      chipRow.append(modeChip, engineChip);
    }

    refreshBtn.disabled = anyBusy;
    runBtn.disabled = anyBusy;
    const loadingDash = state.loading && Boolean(state.data);
    const triaging = state.busy === 'triage';
    refreshBtn.replaceChildren(
      state.busy === 'refresh' || loadingDash ? spinner() : icon('refresh'),
      el('span', { text: state.busy === 'refresh' || loadingDash ? 'Loading…' : 'Refresh' }),
    );
    runBtn.replaceChildren(
      triaging ? spinner() : icon('play'),
      el('span', { text: triaging ? 'Triaging…' : 'Run triage' }),
    );
  }

  function renderHero() {
    const dateEl = $('hero-date');
    const titleEl = $('hero-title');
    const copyEl = $('hero-copy');
    const nameEl = $('hero-name');

    if (!state.data) {
      if (state.fatal) {
        dateEl.textContent = 'InboxPilot · connection problem';
        titleEl.replaceChildren('We couldn’t load your inbox', el('span', { class: 'hero-dot', text: '.' }));
        copyEl.textContent = 'The dashboard could not reach the local InboxPilot server. Your emails and drafts are untouched — try again in a moment.';
      } else {
        dateEl.textContent = 'Connecting to workspace…';
        titleEl.replaceChildren('Good morning, ', el('span', { id: 'hero-name', text: 'there' }), el('span', { class: 'hero-dot', text: '.' }));
        copyEl.textContent = 'Waking up the Gmail and Google Calendar MCP servers…';
      }
      return;
    }

    const d = state.data;
    const tz = d.workspace.timezone;
    const now = new Date(d.workspace.now);
    dateEl.textContent = `${fmtLongDate(now, tz)} · ${tz.replace(/_/g, ' ')}`;
    nameEl.textContent = d.workspace.owner_name;
    titleEl.replaceChildren(`${greetingFor(tz)}, `, nameEl, el('span', { class: 'hero-dot', text: '.' }));

    const s = d.stats;
    clear(copyEl);
    if (s.total === 0) {
      copyEl.append(`Your workspace is connected and waiting${d.workspace.mode === 'demo' ? ' with 50 demo emails' : ''}. Run the first triage to label, summarize and draft replies in one pass.`);
      return;
    }
    copyEl.append(
      'InboxPilot read ', el('strong', { text: String(s.total) }),
      ` ${plural(s.total, 'email')} and sorted them into six tidy buckets. `,
      el('strong', { text: String(s.pending_drafts) }),
      ` routine ${s.pending_drafts === 1 ? 'reply is' : 'replies are'} drafted and waiting for your nod; `,
      el('strong', { text: String(s.needs_attention) }),
      ` ${plural(s.needs_attention, 'message')} ${s.needs_attention === 1 ? 'needs' : 'need'} your judgment.`,
    );
    if (s.sent_drafts > 0) {
      copyEl.append(' ', el('strong', { text: String(s.sent_drafts) }),
        ` approved ${s.sent_drafts === 1 ? 'reply has' : 'replies have'} been sent.`);
    }
  }

  function statCard({ label, value, sub, iconName, accent, tint, valueClass = '', meter = null }) {
    const card = el('article', { class: 'stat-card' });
    card.style.setProperty('--stat-accent', accent);
    card.style.setProperty('--stat-tint', tint);
    card.append(
      el('div', { class: 'stat-top' },
        el('span', { class: 'stat-label', text: label }),
        el('span', { class: 'stat-icon' }, icon(iconName)),
      ),
      el('div', { class: `stat-value ${valueClass}`.trim(), text: String(value) }),
      el('div', { class: 'stat-sub', text: sub }),
    );
    if (meter) {
      const bar = el('div', { class: 'meter', role: 'presentation' });
      bar.style.setProperty('--meter-color', meter.color);
      const fill = el('span');
      fill.style.width = `${Math.max(0, Math.min(100, meter.pct))}%`;
      bar.append(fill);
      card.append(bar);
    }
    return card;
  }

  function renderStats() {
    const wrap = $('stats');
    clear(wrap);
    const d = state.data;
    if (!d || d.stats.total === 0) return;
    const s = d.stats;
    const pct = s.total ? Math.round((s.labeled / s.total) * 100) : 0;

    wrap.append(
      statCard({
        label: 'Emails reviewed', value: s.total, iconName: 'inbox',
        accent: '#2B5C99', tint: '#E6EEF8',
        sub: `${s.labeled} of ${s.total} labeled · ${pct}% sorted`,
        meter: { pct, color: '#2B5C99' },
      }),
      statCard({
        label: 'Need your attention', value: s.needs_attention, iconName: 'alert',
        accent: '#BF4E2C', tint: '#F8E6DC', valueClass: 'stat-value-accent',
        sub: s.needs_attention === 0 ? 'Nothing waiting on your judgment' : 'Read, decide or reply yourself',
      }),
      statCard({
        label: 'Awaiting approval', value: s.pending_drafts, iconName: 'edit',
        accent: '#9D6A1C', tint: '#F7EBD5',
        sub: s.pending_drafts === 0 ? 'The approval queue is clear' : 'Routine replies held for your nod',
      }),
      statCard({
        label: 'Replies sent', value: s.sent_drafts, iconName: 'send',
        accent: '#1E7658', tint: '#E1F1E9',
        sub: s.rejected_drafts > 0
          ? `Approved and delivered · ${s.rejected_drafts} discarded`
          : 'Only after you approve them',
      }),
    );
  }

  function renderEmptyAndLayout() {
    const fatalEl = $('fatal');
    const emptyEl = $('empty-state');
    const layoutEl = $('layout');
    const statsEl = $('stats');

    if (!state.data) {
      emptyEl.hidden = true;
      layoutEl.hidden = true;
      statsEl.hidden = true;
      fatalEl.hidden = !state.fatal;
      if (state.fatal) {
        $('fatal-message').textContent = state.fatal;
        const retry = $('fatal-retry-btn');
        retry.disabled = state.loading;
        retry.replaceChildren(state.loading ? spinner() : icon('refresh'), el('span', { text: state.loading ? 'Trying again…' : 'Try again' }));
      }
      return;
    }

    fatalEl.hidden = true;
    const isEmpty = state.data.stats.total === 0;
    emptyEl.hidden = !isEmpty;
    layoutEl.hidden = isEmpty;
    statsEl.hidden = isEmpty;

    if (isEmpty) {
      const d = state.data;
      const copy = emptyEl.querySelector('.empty-copy');
      if (copy) {
        copy.textContent = d.workspace.mode === 'demo'
          ? 'InboxPilot is connected to the bundled Gmail and Google Calendar MCP servers, with a synthetic inbox of 50 realistic emails. Run the first triage to label every message, summarize it, check your availability for meeting replies, and hold routine drafts here for your approval.'
          : 'InboxPilot is connected to your Google account through the Gmail and Google Calendar MCP servers. Run the first triage to label and summarize the latest 50 inbox emails, check your calendar for meeting replies, and hold routine drafts here for your approval.';
      }
      const btn = $('empty-run-btn');
      const triaging = state.busy === 'triage';
      btn.disabled = Boolean(state.busy) || state.loading;
      btn.replaceChildren(
        triaging ? spinner() : icon('play'),
        el('span', { text: triaging ? 'Reading the inbox…' : 'Run first triage' }),
      );
    }
  }

  /* ------------------------------------------------------------------------
     Render: draft approval queue
     ------------------------------------------------------------------------ */

  function draftActionButton({ action, id, kind = 'ghost', iconName, label, busy = false, busyLabel = '', disabled = false, type = 'button' }) {
    const btn = el('button', {
      type, class: `btn btn-${kind} btn-sm`, dataset: { action, id },
      disabled: disabled || undefined,
    });
    btn.append(busy ? spinner() : icon(iconName), el('span', { text: busy && busyLabel ? busyLabel : label }));
    return btn;
  }

  function renderDraftTabs() {
    const wrap = $('draft-tabs');
    clear(wrap);
    const drafts = (state.data && state.data.drafts) || [];
    for (const tab of DRAFT_TABS) {
      const count = drafts.filter((d) => d.status === tab.key).length;
      const active = state.draftTab === tab.key;
      const btn = el('button', {
        type: 'button', role: 'tab', class: `seg-btn${active ? ' is-active' : ''}`,
        'aria-selected': active ? 'true' : 'false', dataset: { draftTab: tab.key },
      }, tab.label, el('span', { class: 'seg-count', text: String(count) }));
      wrap.append(btn);
    }
  }

  function draftTop(draft) {
    const spec = labelSpec(draft.email_label);
    const av = avatar(draft.to_name || draft.to_email);
    av.style.setProperty('--avatar-tint', safeColor(spec.tint, '#F8E6DC'));
    av.style.setProperty('--avatar-color', safeColor(spec.color, '#9B3B1E'));

    const badges = el('div', { class: 'draft-badges' }, statusPill(draft.status));
    if (draft.email_label) badges.append(labelPill(draft.email_label));
    if (draft.edited_by_user) badges.append(el('span', { class: 'mini-badge mini-badge-gold', text: 'Edited by you' }));

    return el('div', { class: 'draft-top' },
      av,
      el('div', { class: 'draft-who' },
        el('div', { class: 'draft-to' },
          el('span', { text: draft.to_name || draft.to_email }),
          el('span', { class: 'draft-to-email', text: `<${draft.to_email}>` }),
        ),
        el('div', { class: 'draft-source', title: draft.email_subject || '' },
          el('b', { text: 'In reply to' }), draft.email_subject || 'an email'),
      ),
      badges,
    );
  }

  function renderEditForm(draft) {
    const editing = state.editing;
    const anyBusy = Boolean(state.busy) || state.loading;
    const busySave = state.busy === `draft-save:${draft.id}`;
    const subjectId = `edit-subject-${draft.id}`;
    const bodyId = `edit-body-${draft.id}`;

    const subjectInput = el('input', {
      class: 'input', id: subjectId, type: 'text', maxlength: '300',
      value: editing.subject, dataset: { editField: 'subject' }, autocomplete: 'off',
    });
    const bodyInput = el('textarea', {
      class: 'textarea', id: bodyId, maxlength: '12000', rows: '7', dataset: { editField: 'body' },
    });
    bodyInput.value = editing.body;

    const counter = el('span', { class: 'field-hint', dataset: { charCount: 'true' } }, String(editing.body.length), ' characters');
    const form = el('form', { class: 'edit-form', novalidate: true },
      el('div', {},
        el('label', { class: 'field-label', for: subjectId }, 'Subject', el('span', { class: 'field-hint', text: 'Plain text' })),
        subjectInput,
      ),
      el('div', {},
        el('label', { class: 'field-label', for: bodyId }, el('span', { text: 'Body' }),
          counter),
        bodyInput,
      ),
      el('div', { class: 'edit-actions' },
        el('span', { class: 'draft-hold' }, icon('shield'), 'Saved here and synced on approval'),
        el('button', { type: 'button', class: 'btn btn-ghost btn-sm', dataset: { action: 'cancel-edit', id: draft.id }, disabled: anyBusy || undefined }, 'Cancel'),
        el('button', { type: 'submit', class: 'btn btn-dark btn-sm', dataset: { action: 'save-edit', id: draft.id }, disabled: anyBusy || undefined },
          busySave ? spinner() : icon('check'), el('span', { text: busySave ? 'Saving…' : 'Save changes' })),
      ),
    );
    return form;
  }

  function renderDraftCard(draft) {
    const anyBusy = Boolean(state.busy) || state.loading;
    const isPending = draft.status === 'pending';
    const isEditing = isPending && state.editing && state.editing.id === draft.id;
    const confirming = isPending && !isEditing && state.confirm && state.confirm.id === draft.id;
    const tz = ws().timezone;
    const nowIso = ws().now;

    const card = el('article', { class: `draft-card is-${draft.status}`, dataset: { draftId: draft.id }, tabindex: '-1' });
    card.append(draftTop(draft));

    if (isEditing) {
      card.append(renderEditForm(draft));
      return card;
    }

    card.append(el('p', { class: 'draft-subject', text: draft.subject }));
    card.append(el('div', { class: 'draft-body', text: draft.body }));

    if (draft.calendar_note) {
      const good = draft.calendar_note.startsWith('Proposed time is free') || draft.calendar_note.startsWith('No specific time');
      card.append(el('div', { class: `draft-note${good ? ' is-good' : ''}` },
        icon('calendar'), el('span', { text: draft.calendar_note })));
    }
    if (draft.error) {
      card.append(el('div', { class: 'draft-error' }, icon('alert'), el('span', { text: `Last attempt failed: ${draft.error}` })));
    }

    if (isPending) {
      if (confirming && state.confirm.kind === 'send') {
        const busySend = state.busy === `draft-send:${draft.id}`;
        card.append(el('div', { class: 'confirm-bar' },
          el('div', { class: 'confirm-text' },
            icon('send'),
            el('span', {}, `Send this reply to ${draft.to_name || draft.to_email}?`,
              el('small', { text: draft.subject })),
          ),
          el('div', { class: 'confirm-actions' },
            el('button', { type: 'button', class: 'btn btn-ghost btn-sm', dataset: { action: 'cancel-confirm', id: draft.id }, disabled: anyBusy || undefined }, 'Cancel'),
            draftActionButton({ action: 'confirm-send', id: draft.id, kind: 'teal', iconName: 'send', label: 'Yes, send reply', busy: busySend, busyLabel: 'Sending…', disabled: anyBusy }),
          ),
        ));
      } else if (confirming && state.confirm.kind === 'reject') {
        const busyReject = state.busy === `draft-reject:${draft.id}`;
        card.append(el('div', { class: 'confirm-bar is-danger' },
          el('div', { class: 'confirm-text' },
            icon('trash'),
            el('span', {}, 'Discard this draft?',
              el('small', { text: 'It is removed from Gmail drafts. Nothing is sent.' })),
          ),
          el('div', { class: 'confirm-actions' },
            el('button', { type: 'button', class: 'btn btn-ghost btn-sm', dataset: { action: 'cancel-confirm', id: draft.id }, disabled: anyBusy || undefined }, 'Keep draft'),
            draftActionButton({ action: 'confirm-reject', id: draft.id, kind: 'danger', iconName: 'trash', label: 'Discard draft', busy: busyReject, busyLabel: 'Discarding…', disabled: anyBusy }),
          ),
        ));
      } else {
        const busyEdit = false;
        card.append(el('div', { class: 'draft-actions' },
          el('span', { class: 'draft-hold' }, icon('lock'), 'Held for your approval'),
          draftActionButton({ action: 'ask-reject', id: draft.id, kind: 'danger-ghost', iconName: 'trash', label: 'Reject', disabled: anyBusy }),
          draftActionButton({ action: 'edit', id: draft.id, kind: 'ghost', iconName: 'edit', label: 'Edit', busy: busyEdit, disabled: anyBusy }),
          draftActionButton({ action: 'ask-send', id: draft.id, kind: 'teal', iconName: 'send', label: 'Approve & send', disabled: anyBusy }),
        ));
      }
    } else if (draft.status === 'sent') {
      card.append(el('div', { class: 'draft-actions' },
        el('span', { class: 'draft-hold' }, icon('check'), `Sent ${fmtEmailTime(draft.sent_at, tz, nowIso) || 'from your mailbox'}`),
      ));
    } else {
      card.append(el('div', { class: 'draft-actions' },
        el('span', { class: 'draft-hold' }, icon('close'), `Discarded ${fmtEmailTime(draft.updated_at, tz, nowIso)} · nothing sent`),
      ));
    }
    return card;
  }

  function renderDrafts() {
    const list = $('draft-list');
    const moreWrap = $('draft-more-wrap');
    const moreBtn = $('draft-more-btn');
    const sub = $('drafts-sub');
    if (!list) return;
    const drafts = (state.data && state.data.drafts) || [];
    const filtered = drafts.filter((d) => d.status === state.draftTab);

    const subtitles = {
      pending: 'Nothing is sent until you approve it. Edit any draft first if you want to change the wording.',
      sent: 'Replies you approved. They were sent from your mailbox in the original thread.',
      rejected: 'Drafts you discarded. Nothing was sent and the Gmail draft was removed.',
    };
    sub.textContent = subtitles[state.draftTab] || '';

    clear(list);
    if (!filtered.length) {
      const copy = {
        pending: ['check', 'Approval queue is clear', 'No routine drafts are waiting for your nod. Run triage to check the inbox again.'],
        sent: ['send', 'Nothing sent yet', 'When you approve a draft, it moves here with the time it was sent.'],
        rejected: ['trash', 'No drafts discarded', 'Rejected drafts will be listed here, and nothing is ever sent for them.'],
      }[state.draftTab];
      list.append(emptyInline(copy[0], copy[1], copy[2]));
    } else {
      for (const draft of filtered.slice(0, state.draftLimit)) {
        list.append(renderDraftCard(draft));
      }
    }

    const remaining = filtered.length - state.draftLimit;
    if (remaining > 0) {
      moreWrap.hidden = false;
      moreBtn.disabled = Boolean(state.busy) || state.loading;
      const step = Math.min(remaining, DRAFTS_STEP);
      moreWrap.dataset.draftMoreStep = String(step);
      moreBtn.replaceChildren(icon('chevron'), el('span', { text: `Show ${step} more ${plural(step, 'draft')} (${remaining} hidden)` }));
    } else {
      moreWrap.hidden = true;
    }
  }

  /* ------------------------------------------------------------------------
     Render: inbox feed
     ------------------------------------------------------------------------ */

  function filteredEmails() {
    const emails = (state.data && state.data.emails) || [];
    const q = state.emailSearch.trim().toLowerCase();
    return emails.filter((email) => {
      if (state.emailLabel && email.label !== state.emailLabel) return false;
      if (state.emailNeeds && !email.needs_human) return false;
      if (q) {
        const haystack = [email.sender_name, email.sender_email, email.subject, email.summary, email.snippet, email.body, email.label]
          .filter(Boolean).join(' ').toLowerCase();
        if (!haystack.includes(q)) return false;
      }
      return true;
    });
  }

  function renderFilters() {
    const wrap = $('feed-filters');
    clear(wrap);
    const emails = (state.data && state.data.emails) || [];
    const labels = (state.data && state.data.labels) || [];
    const counts = {};
    for (const email of emails) {
      if (email.label) counts[email.label] = (counts[email.label] || 0) + 1;
    }
    if (state.emailLabel && !counts[state.emailLabel]) state.emailLabel = null;

    const allActive = state.emailLabel === null;
    const allBtn = el('button', {
      type: 'button', class: `filter-chip${allActive ? ' is-active' : ''}`, dataset: { filterLabel: '__all__' },
      'aria-pressed': allActive ? 'true' : 'false',
    }, 'All', el('span', { class: 'n', text: String(emails.length) }));
    wrap.append(allBtn);

    for (const spec of labels) {
      const count = counts[spec.name] || 0;
      if (!count) continue;
      const active = state.emailLabel === spec.name;
      const btn = el('button', {
        type: 'button', class: `filter-chip${active ? ' is-active' : ''}`, dataset: { filterLabel: spec.name },
        'aria-pressed': active ? 'true' : 'false', title: spec.description || '',
      }, el('span', { class: 'dot' }), spec.name, el('span', { class: 'n', text: String(count) }));
      btn.style.setProperty('--chip-color', safeColor(spec.color, '#526174'));
      btn.style.setProperty('--chip-active', safeColor(spec.color, '#1B2A33'));
      wrap.append(btn);
    }
  }

  function renderEmailItem(email) {
    const tz = ws().timezone;
    const nowIso = ws().now;
    const open = state.expandedEmails.has(email.id);
    const spec = labelSpec(email.label);

    const av = avatar(displayName(email), 'avatar-sm');
    av.style.setProperty('--avatar-tint', safeColor(spec.tint, '#EBEFF4'));
    av.style.setProperty('--avatar-color', safeColor(spec.color, '#526174'));

    const badges = el('div', { class: 'email-badges' });
    if (email.label) badges.append(labelPill(email.label));
    if (email.priority === 'high') {
      badges.append(el('span', { class: 'mini-badge mini-badge-high', title: 'High priority' }, icon('alert'), 'High'));
    } else if (email.needs_human) {
      badges.append(el('span', { class: 'mini-badge mini-badge-gold', title: 'Needs your review' }, 'Needs you'));
    }
    if (email.draft_status === 'pending') badges.append(el('span', { class: 'mini-badge mini-badge-teal', text: 'Draft ready' }));
    else if (email.draft_status === 'sent') badges.append(el('span', { class: 'mini-badge mini-badge-teal', text: 'Replied' }));
    else if (email.draft_status === 'rejected') badges.append(el('span', { class: 'mini-badge mini-badge-muted', text: 'Draft discarded' }));
    badges.append(el('span', { class: 'email-chevron' }, icon('chevron')));

    const rowBtn = el('button', {
      type: 'button', class: 'email-row-btn', 'aria-expanded': open ? 'true' : 'false',
      dataset: { action: 'toggle-email', id: email.id },
      'aria-label': `${open ? 'Hide' : 'Show'} details for ${email.subject || 'email'} from ${displayName(email)}`,
    },
      av,
      el('span', { class: 'email-main' },
        el('span', { class: 'email-sender-line' },
          el('span', { class: 'email-sender', text: displayName(email) }),
          el('span', { class: 'email-addr', text: `<${email.sender_email}>` }),
        ),
        el('span', { class: 'email-subject', text: email.subject || '(no subject)' }),
        el('span', { class: 'email-summary', text: email.summary || email.snippet || '' }),
      ),
      el('span', { class: 'email-side' },
        el('span', { class: 'email-time', text: fmtEmailTime(email.received_at, tz, nowIso) }),
        badges,
      ),
    );

    const item = el('article', { class: `email-item${email.needs_human ? ' is-attention' : ''}${open ? ' is-open' : ''}`, dataset: { emailId: email.id } }, rowBtn);

    if (open) {
      const detail = el('div', { class: 'email-detail' });
      detail.append(el('div', { class: 'detail-summary' },
        el('b', {}, icon('spark'), 'Why this label'),
        el('span', { text: email.reason || 'Classified by InboxPilot.' }),
      ));
      detail.append(el('div', { class: 'detail-body', text: email.body || email.snippet || '(empty message)' }));
      if (email.calendar_note) {
        detail.append(el('div', { class: 'detail-note' }, icon('calendar'), el('span', { text: email.calendar_note })));
      }
      const meta = el('div', { class: 'detail-meta' });
      if (email.routine) meta.append(el('span', { class: 'mini-badge mini-badge-gold' }, icon('spark'), 'Routine reply drafted'));
      if (email.needs_reply) meta.append(el('span', { class: 'mini-badge mini-badge-blue', text: 'Reply expected' }));
      else meta.append(el('span', { class: 'mini-badge mini-badge-muted', text: 'No reply needed' }));
      if (typeof email.confidence === 'number') {
        meta.append(el('span', { class: 'mini-badge mini-badge-muted', text: `${Math.round(email.confidence * 100)}% confidence` }));
      }
      if (email.draft_status) {
        const map = { pending: 'Draft awaiting approval', sent: 'Reply sent', rejected: 'Draft discarded' };
        meta.append(el('span', { class: 'mini-badge mini-badge-teal', text: map[email.draft_status] || email.draft_status }));
      }
      detail.append(meta);

      const footer = el('div', { class: 'detail-footer' });
      footer.append(el('span', { class: 'detail-facts', text: `To ${email.recipient || ws().owner_email} · received ${fmtEmailTime(email.received_at, tz, nowIso)}` }));
      if (email.draft_id) {
        const draft = (state.data.drafts || []).find((d) => d.id === email.draft_id);
        const status = (draft && draft.status) || email.draft_status || 'pending';
        const label = status === 'pending' ? 'Review draft' : status === 'sent' ? 'View sent reply' : 'View discarded draft';
        footer.append(el('button', { type: 'button', class: 'btn btn-soft btn-sm', dataset: { action: 'goto-draft', id: email.draft_id } },
          el('span', { text: label }), icon('arrow')));
      }
      detail.append(footer);
      item.append(detail);
    }
    return item;
  }

  function renderEmails() {
    const list = $('email-list');
    const countEl = $('feed-count');
    const moreWrap = $('feed-more-wrap');
    const moreBtn = $('feed-more-btn');
    if (!list) return;
    const all = (state.data && state.data.emails) || [];
    const filtered = filteredEmails();
    const shown = filtered.slice(0, state.emailLimit);

    let countText;
    if (filtered.length === all.length) countText = `${all.length} ${plural(all.length, 'email')}`;
    else countText = `${filtered.length} of ${all.length} emails`;
    if (state.emailSearch.trim()) countText += ` matching “${state.emailSearch.trim()}”`;

    clear(list);
    if (!filtered.length) {
      countEl.textContent = countText;
      list.classList.add('is-empty');
      list.append(emptyInline('search', 'Nothing matches that view', 'Try a different label, turn off “Needs attention only”, or clear the search box.'));
      moreWrap.hidden = true;
      return;
    }
    list.classList.remove('is-empty');
    for (const email of shown) list.append(renderEmailItem(email));
    countEl.textContent = countText;

    const remaining = filtered.length - shown.length;
    if (remaining > 0) {
      moreWrap.hidden = false;
      moreBtn.disabled = false;
      const step = Math.min(remaining, EMAILS_STEP);
      moreWrap.dataset.emailMoreStep = String(step);
      const remainder = remaining - step;
      moreBtn.replaceChildren(icon('chevron'), el('span', { text: `Show ${step} more ${plural(step, 'email')}${remainder > 0 ? ` (${remaining} hidden)` : ''}` }));
    } else {
      moreWrap.hidden = true;
    }
  }

  /* ------------------------------------------------------------------------
     Render: calendar, digest, activity, system, footer
     ------------------------------------------------------------------------ */

  function parseDate(value) {
    if (!value) return null;
    const d = new Date(value);
    return Number.isNaN(d.getTime()) ? null : d;
  }

  function renderCalendar() {
    const d = state.data;
    const tz = d.workspace.timezone;
    const now = new Date(d.workspace.now);
    const events = (d.calendar && d.calendar.events) || [];
    $('calendar-date').textContent = fmtShortDate(now, tz);

    const wrap = $('calendar-list');
    clear(wrap);
    if (!events.length) {
      wrap.append(el('p', { class: 'cal-empty', text: 'No events on the calendar today. A clear day for focused work.' }));
      return;
    }
    const listEl = el('div', { class: 'cal-list' });
    for (const event of events) {
      const start = parseDate(event.start);
      const end = parseDate(event.end);
      const allDay = Boolean(event.all_day);
      let stateClass = '';
      if (!allDay && start && end) {
        if (now >= start && now < end) stateClass = ' is-now';
        else if (end <= now) stateClass = ' is-past';
      }
      const startLabel = allDay ? 'All day' : (start ? fmtClock(event.start, tz) : '—');
      const endLabel = allDay ? '' : (end ? fmtClock(event.end, tz) : '');
      const timeCol = el('div', { class: 'cal-time' },
        el('span', { class: 'cal-time-start', text: startLabel }),
        endLabel ? el('span', { class: 'cal-time-end', text: `to ${endLabel}` }) : null,
      );
      const titleLine = el('div', { class: 'cal-title' }, event.title || '(no title)');
      if (stateClass === ' is-now') titleLine.append(el('span', { class: 'cal-now-flag', text: 'Now' }));
      const body = el('div', { class: 'cal-body' }, titleLine);
      if (event.location) {
        body.append(el('div', { class: 'cal-loc' }, icon('pin'), el('span', { text: event.location })));
      }
      listEl.append(el('div', { class: `cal-event${stateClass}` },
        timeCol,
        el('div', { class: 'cal-rail' }, el('span', { class: 'cal-dot' })),
        body,
      ));
    }
    wrap.append(listEl);
  }

  function renderDigest() {
    const d = state.data;
    const digest = d && d.digest;
    const tz = d ? d.workspace.timezone : 'UTC';
    const statusEl = $('digest-status');
    const subjectEl = $('digest-subject');
    const metaEl = $('digest-meta');
    const frameWrap = $('digest-frame-wrap');
    const deliveryEl = $('digest-delivery');
    const actionsEl = $('digest-actions');

    if (!digest) {
      subjectEl.textContent = 'Today’s digest could not be built yet.';
      metaEl.textContent = '';
      deliveryEl.textContent = '';
      clear(actionsEl);
      clear(frameWrap);
      state.digestFrameKey = null;
      return;
    }

    const sent = Boolean(digest.sent);
    statusEl.textContent = sent ? 'Sent today' : 'Preview';
    statusEl.className = `status-pill ${sent ? 'is-sent' : ''}`.trim();
    subjectEl.textContent = digest.subject;

    if (sent) {
      metaEl.textContent = `For ${digest.for_date} · ${digest.email_count} ${plural(digest.email_count, 'email')} in the edition · sent ${fmtEmailTime(digest.sent_at, tz, d.workspace.now).replace('Today · ', 'today at ')}`;
    } else {
      metaEl.textContent = `Covers the last ${d.workspace.digest_window_hours} hours · ${digest.email_count} ${plural(digest.email_count, 'email')} in this edition · previewed ${fmtClock(d.workspace.now, tz)}`;
    }

    // Segmented HTML / plain-text toggle
    for (const btn of $('digest-modes').querySelectorAll('[data-digest-mode]')) {
      const active = btn.dataset.digestMode === state.digestMode;
      btn.classList.toggle('is-active', active);
      btn.setAttribute('aria-selected', active ? 'true' : 'false');
    }

    const key = `${digest.id}|${state.digestMode}|${digest.sent_at || ''}`;
    if (state.digestFrameKey !== key) {
      clear(frameWrap);
      if (state.digestMode === 'text') {
        frameWrap.append(el('pre', { class: 'digest-text', tabindex: '0', text: digest.text || '' }));
      } else {
        const frame = el('iframe', {
          class: 'digest-frame', title: 'Morning digest email preview',
          sandbox: '', referrerpolicy: 'no-referrer',
        });
        frame.srcdoc = digest.html || '';
        frameWrap.append(frame);
      }
      state.digestFrameKey = key;
    }

    clear(deliveryEl);
    if (sent) {
      deliveryEl.append(
        el('strong', { text: 'Delivered' }),
        ` to ${d.workspace.owner_email} ${fmtEmailTime(digest.sent_at, tz, d.workspace.now).replace('Today · ', 'today at ')}. A copy is in your Gmail Sent folder.`,
      );
    } else {
      deliveryEl.append(`Not sent yet. Sending mails this edition to `, el('strong', { text: d.workspace.owner_email }), '.');
    }

    clear(actionsEl);
    const anyBusy = Boolean(state.busy) || state.loading;
    const busyDigest = state.busy === 'digest';
    if (state.digestConfirm && !anyBusy) {
      const resend = state.digestConfirm === 'resend';
      actionsEl.append(el('div', { class: 'confirm-bar' },
        el('div', { class: 'confirm-text' },
          icon('send'),
          el('span', {}, resend ? 'Send a second copy of today’s digest?' : 'Send today’s digest?',
            el('small', { text: resend ? 'It was already delivered once today.' : `To ${d.workspace.owner_email}` })),
        ),
        el('div', { class: 'confirm-actions' },
          el('button', { type: 'button', class: 'btn btn-ghost btn-sm', dataset: { action: 'digest-cancel' }, disabled: anyBusy || undefined }, 'Cancel'),
          el('button', { type: 'button', class: 'btn btn-dark btn-sm', dataset: { action: 'digest-confirm-send' }, disabled: anyBusy || undefined },
            icon('send'), el('span', { text: resend ? 'Send another copy' : 'Send digest' })),
        ),
      ));
    } else if (sent) {
      const btn = el('button', { type: 'button', class: 'btn btn-soft btn-sm btn-block', dataset: { action: 'digest-ask-resend' }, disabled: anyBusy || undefined });
      btn.append(busyDigest ? spinner() : icon('refresh'), el('span', { text: busyDigest ? 'Sending…' : 'Send another copy' }));
      actionsEl.append(btn);
    } else {
      const btn = el('button', { type: 'button', class: 'btn btn-dark btn-sm btn-block', dataset: { action: 'digest-ask-send' }, disabled: anyBusy || undefined });
      btn.append(busyDigest ? spinner() : icon('send'), el('span', { text: busyDigest ? 'Sending digest…' : 'Send digest to my inbox' }));
      actionsEl.append(btn);
    }
  }

  function renderActivity() {
    const wrap = $('activity-list');
    clear(wrap);
    const items = (state.data && state.data.activity) || [];
    if (!items.length) {
      wrap.append(el('p', { class: 'act-empty', text: 'No activity yet. Run triage to see what the agent does, step by step.' }));
      return;
    }
    for (const item of items) {
      const style = ACTIVITY_STYLES[item.type] || { icon: 'spark', color: '#526174', tint: '#EBEFF4' };
      const iconBox = el('span', { class: 'act-icon' }, icon(style.icon));
      iconBox.style.setProperty('--act-color', style.color);
      iconBox.style.setProperty('--act-tint', style.tint);
      wrap.append(el('div', { class: 'activity-item' },
        iconBox,
        el('div', {},
          el('div', { class: 'act-message', text: item.message }),
          el('div', { class: 'act-time' }, el('time', { datetime: item.created_at || '', title: fmtEmailTime(item.created_at, ws().timezone, ws().now), text: timeAgo(item.created_at) })),
        ),
      ));
    }
  }

  function baseName(path) {
    return String(path || '').split(/[\\/]/).pop() || '';
  }

  function renderSystem() {
    const d = state.data;
    const wrap = $('system-list');
    const manifest = $('manifest');
    const wasOpen = manifest ? manifest.open : false;
    clear(wrap);

    const conn = d.connections || {};
    const gmail = conn.gmail || {};
    const calendar = conn.calendar || {};
    const scheduler = d.workspace.scheduler || {};

    function row(label, value, on = true) {
      return el('div', { class: 'sys-row' },
        el('span', { class: 'sys-label' }, el('span', { class: `sys-dot${on ? '' : ' is-off'}` }), label),
        el('span', { class: 'sys-value', title: value, text: value }),
      );
    }

    const gmailTools = Array.isArray(gmail.tools) ? gmail.tools.length : 0;
    const calTools = Array.isArray(calendar.tools) ? calendar.tools.length : 0;
    const gmailValue = gmail.connected === false ? 'Not connected' : (gmailTools ? `Connected · ${gmailTools} tools` : 'Connected');
    const calValue = calendar.connected === false ? 'Not connected' : (calTools ? `Connected · ${calTools} tools` : 'Connected');
    const schedValue = scheduler.enabled ? `Daily · ${String(scheduler.hour).padStart(2, '0')}:${String(scheduler.minute).padStart(2, '0')}` : 'Disabled';

    const mcpSuffix = d.workspace.transport === 'mcp' ? ' MCP' : '';
    const withMcp = (label) => (label && /mcp/i.test(label) ? label : `${label || ''}${mcpSuffix}`.trim());

    wrap.append(
      row(withMcp(gmail.label || 'Gmail'), gmailValue, gmail.connected !== false),
      row(withMcp(calendar.label || 'Google Calendar'), calValue, calendar.connected !== false),
      row('Triage engine', d.workspace.engine.startsWith('llm:') ? `LLM · ${d.workspace.engine.slice(4)}` : 'Offline rules', true),
      row('Digest schedule', schedValue, Boolean(scheduler.enabled)),
      row('Digest window', `Last ${d.workspace.digest_window_hours} hours`, true),
    );

    if (manifest) {
      const body = $('manifest-body');
      clear(body);
      const groups = [
        { title: d.workspace.transport === 'mcp' ? 'Gmail MCP server' : 'Gmail (REST)', info: gmail },
        { title: d.workspace.transport === 'mcp' ? 'Calendar MCP server' : 'Calendar (REST)', info: calendar },
      ];
      let anyTools = false;
      for (const group of groups) {
        const box = el('div', { class: 'manifest-group' }, el('b', { text: group.title }));
        const info = group.info || {};
        const tools = Array.isArray(info.tools) ? info.tools : [];
        if (info.command) {
          const cmd = [baseName(info.command), ...(Array.isArray(info.args) ? info.args : [])].join(' ');
          box.append(el('div', { class: 'manifest-tools', text: `stdio · ${cmd}` }));
        }
        if (tools.length) {
          anyTools = true;
          box.append(el('div', { class: 'manifest-tools', text: tools.join(' · ') }));
        } else {
          box.append(el('div', { class: 'manifest-tools', text: 'No MCP tool list reported by this transport.' }));
        }
        body.append(box);
      }
      if (!anyTools) {
        body.append(el('div', { class: 'manifest-tools', text: 'Switch WORKSPACE_TRANSPORT=mcp to route every action through the bundled Gmail and Calendar MCP servers.' }));
      }
      manifest.open = wasOpen;
    }
  }

  function renderFooter() {
    const d = state.data;
    if (!d) return;
    $('footer-version').textContent = `v${d.workspace.app_version}`;
    $('footer-note').textContent = d.workspace.mode === 'demo'
      ? 'Demo workspace · synthetic emails and calendar events · no routine reply leaves drafts without your approval.'
      : 'Connected to your Google account · routine replies stay in Gmail drafts until you approve them.';
  }

  function renderAll() {
    renderStatic();
    renderHero();
    renderEmptyAndLayout();
    if (!state.data) return;
    renderStats();
    renderDraftTabs();
    renderDrafts();
    renderFilters();
    renderEmails();
    renderCalendar();
    renderDigest();
    renderActivity();
    renderSystem();
    renderFooter();
  }

  /* ------------------------------------------------------------------------
     Actions
     ------------------------------------------------------------------------ */

  function applyDashboard(payload) {
    if (!payload) return;
    state.data = payload;
    state.loaded = true;
    state.fatal = null;
  }

  function setBusy(value) {
    state.busy = value;
    renderAll();
  }

  async function loadDashboard({ manual = false } = {}) {
    if (state.loading && !manual) return;
    state.loading = true;
    if (manual) {
      if (state.busy) { state.loading = false; return; }
      state.busy = 'refresh';
    }
    renderAll();
    try {
      const payload = await api('/api/dashboard');
      applyDashboard(payload);
      if (manual) toast('Dashboard refreshed with the latest draft and digest state.', 'success');
    } catch (err) {
      if (!state.data) {
        state.fatal = err.message || 'Unexpected error.';
      } else {
        toast(err.message || 'Could not refresh the dashboard.', 'error');
      }
    } finally {
      state.loading = false;
      if (manual) state.busy = null;
      renderAll();
    }
  }

  async function runTriage() {
    if (state.busy || state.loading) return;
    state.confirm = null;
    state.editing = null;
    state.busy = 'triage';
    renderAll();
    try {
      const payload = await api('/api/triage/run', { method: 'POST', body: { limit: 50 } });
      applyDashboard(payload.dashboard);
      const r = payload.result || {};
      if (r.newly_processed > 0) {
        toast(
          `Triaged ${r.newly_processed} ${plural(r.newly_processed, 'email')} in ${formatSeconds(r.duration_seconds)} — ` +
          `${r.drafts_created} ${plural(r.drafts_created, 'draft')} ready, ${r.needs_human} need your review.`,
          'success',
        );
      } else {
        toast(`Checked the latest ${r.fetched || 0} emails — nothing new to triage.`, 'success');
      }
    } catch (err) {
      toast(err.message || 'Triage failed.', 'error');
      try {
        applyDashboard(await api('/api/dashboard'));
      } catch (refreshErr) { /* keep current view */ }
    } finally {
      state.busy = null;
      state.loading = false;
      renderAll();
    }
  }

  async function sendDraft(id) {
    if (state.busy) return;
    const draft = ((state.data && state.data.drafts) || []).find((d) => d.id === id);
    const name = draft ? (draft.to_name || draft.to_email) : 'the sender';
    state.busy = `draft-send:${id}`;
    renderAll();
    try {
      const payload = await api(`/api/drafts/${encodeURIComponent(id)}/approve`, { method: 'POST' });
      applyDashboard(payload.dashboard);
      state.confirm = null;
      state.editing = null;
      toast(`Reply sent to ${name}. The thread is updated in your mailbox.`, 'success');
    } catch (err) {
      toast(`Could not send the reply: ${err.message}`, 'error');
      try {
        applyDashboard(await api('/api/dashboard'));
      } catch (refreshErr) { /* keep current view */ }
    } finally {
      state.busy = null;
      renderAll();
    }
  }

  async function rejectDraft(id) {
    if (state.busy) return;
    state.busy = `draft-reject:${id}`;
    renderAll();
    try {
      const payload = await api(`/api/drafts/${encodeURIComponent(id)}/reject`, { method: 'POST' });
      applyDashboard(payload.dashboard);
      state.confirm = null;
      state.editing = null;
      toast('Draft discarded. Nothing was sent and it was removed from Gmail drafts.', 'success');
    } catch (err) {
      toast(`Could not discard the draft: ${err.message}`, 'error');
      try {
        applyDashboard(await api('/api/dashboard'));
      } catch (refreshErr) { /* keep current view */ }
    } finally {
      state.busy = null;
      renderAll();
    }
  }

  async function saveEdit(id) {
    if (state.busy || !state.editing || state.editing.id !== id) return;
    const subject = state.editing.subject.trim();
    const body = state.editing.body.trim();
    if (!subject) {
      toast('Subject cannot be empty.', 'error');
      return;
    }
    if (!body) {
      toast('The reply body cannot be empty.', 'error');
      return;
    }
    state.busy = `draft-save:${id}`;
    renderAll();
    try {
      const payload = await api(`/api/drafts/${encodeURIComponent(id)}`, { method: 'PATCH', body: { subject, body } });
      applyDashboard(payload.dashboard);
      state.editing = null;
      state.confirm = null;
      toast('Draft updated. It is still held for your approval before anything is sent.', 'success');
    } catch (err) {
      toast(`Could not save the draft: ${err.message}`, 'error');
    } finally {
      state.busy = null;
      renderAll();
    }
  }

  async function sendDigest(force) {
    if (state.busy) return;
    state.busy = 'digest';
    renderAll();
    try {
      const payload = await api('/api/digest/send', { method: 'POST', body: { force: Boolean(force) } });
      applyDashboard(payload.dashboard);
      state.digestConfirm = null;
      if (payload.sent) {
        toast(force ? 'Another copy of today’s digest was sent to your inbox.' : 'Morning digest sent to your inbox.', 'success');
      } else {
        toast('Today’s digest was already sent — showing the delivered copy.', 'success');
      }
    } catch (err) {
      toast(`Could not send the digest: ${err.message}`, 'error');
      try {
        applyDashboard(await api('/api/dashboard'));
      } catch (refreshErr) { /* keep current view */ }
    } finally {
      state.busy = null;
      renderAll();
    }
  }

  function gotoDraft(draftId) {
    const drafts = (state.data && state.data.drafts) || [];
    const draft = drafts.find((d) => d.id === draftId);
    if (!draft) {
      toast('That draft is no longer available.', 'error');
      return;
    }
    state.draftTab = draft.status;
    state.confirm = null;
    state.editing = null;
    const index = drafts.filter((d) => d.status === draft.status).findIndex((d) => d.id === draftId);
    const needed = index + 1;
    if (needed > state.draftLimit) {
      state.draftLimit = Math.min(drafts.filter((d) => d.status === draft.status).length, Math.ceil(needed / DRAFTS_STEP) * DRAFTS_STEP);
    }
    renderAll();
    const card = Array.from(document.querySelectorAll('.draft-card')).find((node) => node.dataset.draftId === draftId);
    if (card) {
      card.scrollIntoView({ behavior: 'smooth', block: 'center' });
      card.focus({ preventScroll: true });
    }
  }

  function startEdit(id) {
    const draft = ((state.data && state.data.drafts) || []).find((d) => d.id === id);
    if (!draft || draft.status !== 'pending') return;
    state.editing = { id, subject: draft.subject, body: draft.body };
    state.confirm = null;
    renderAll();
    const form = Array.from(document.querySelectorAll('.draft-card')).find((n) => n.dataset.draftId === id)?.querySelector('.edit-form');
    const subject = form && form.querySelector('[data-edit-field="subject"]');
    if (subject) {
      subject.focus();
      subject.setSelectionRange(subject.value.length, subject.value.length);
    }
  }

  /* ------------------------------------------------------------------------
     Event wiring
     ------------------------------------------------------------------------ */

  function wireEvents() {
    $('run-triage-btn').addEventListener('click', runTriage);
    $('empty-run-btn').addEventListener('click', runTriage);
    $('refresh-btn').addEventListener('click', () => { if (!state.busy) loadDashboard({ manual: true }); });
    $('fatal-retry-btn').addEventListener('click', () => { if (!state.loading) loadDashboard({ manual: true }); });

    $('draft-tabs').addEventListener('click', (event) => {
      const btn = event.target.closest('[data-draft-tab]');
      if (!btn || state.busy) return;
      const tab = btn.dataset.draftTab;
      if (!DRAFT_TABS.some((t) => t.key === tab)) return;
      state.draftTab = tab;
      state.draftLimit = MAX_VISIBLE_DRAFTS;
      state.confirm = null;
      state.editing = null;
      renderAll();
    });

    const draftList = $('draft-list');
    draftList.addEventListener('click', (event) => {
      const btn = event.target.closest('[data-action]');
      if (!btn || btn.disabled) return;
      const action = btn.dataset.action;
      const id = btn.dataset.id;
      if (!id) return;
      if (action === 'ask-send') {
        if (state.busy) return;
        state.confirm = { id, kind: 'send' };
        state.editing = null;
        renderAll();
      } else if (action === 'ask-reject') {
        if (state.busy) return;
        state.confirm = { id, kind: 'reject' };
        state.editing = null;
        renderAll();
      } else if (action === 'cancel-confirm') {
        state.confirm = null;
        renderAll();
      } else if (action === 'confirm-send') {
        sendDraft(id);
      } else if (action === 'confirm-reject') {
        rejectDraft(id);
      } else if (action === 'edit') {
        startEdit(id);
      } else if (action === 'cancel-edit') {
        state.editing = null;
        renderAll();
      }
    });

    draftList.addEventListener('submit', (event) => {
      const form = event.target.closest('.edit-form');
      if (!form) return;
      event.preventDefault();
      const button = form.querySelector('[data-action="save-edit"]');
      const id = button && button.dataset.id;
      if (id) saveEdit(id);
    });

    draftList.addEventListener('input', (event) => {
      const field = event.target.closest('[data-edit-field]');
      if (!field || !state.editing) return;
      const name = field.dataset.editField;
      if (name === 'subject') state.editing.subject = field.value;
      if (name === 'body') {
        state.editing.body = field.value;
        const form = field.closest('.edit-form');
        const counter = form && form.querySelector('[data-char-count]');
        if (counter) counter.textContent = `${field.value.length} characters`;
      }
    });

    $('draft-more-btn').addEventListener('click', () => {
      const step = Number($('draft-more-wrap').dataset.draftMoreStep) || DRAFTS_STEP;
      state.draftLimit += step;
      renderDrafts();
    });

    $('feed-filters').addEventListener('click', (event) => {
      const btn = event.target.closest('[data-filter-label]');
      if (!btn) return;
      const value = btn.dataset.filterLabel;
      state.emailLabel = value === '__all__' ? null : value;
      state.emailLimit = MAX_VISIBLE_EMAILS;
      renderFilters();
      renderEmails();
    });

    $('needs-toggle').addEventListener('change', (event) => {
      state.emailNeeds = Boolean(event.target.checked);
      state.emailLimit = MAX_VISIBLE_EMAILS;
      renderEmails();
    });

    $('feed-search').addEventListener('input', (event) => {
      state.emailSearch = event.target.value || '';
      state.emailLimit = MAX_VISIBLE_EMAILS;
      renderEmails();
    });

    $('feed-more-btn').addEventListener('click', () => {
      const step = Number($('feed-more-wrap').dataset.emailMoreStep) || EMAILS_STEP;
      state.emailLimit += step;
      renderEmails();
    });

    const emailList = $('email-list');
    emailList.addEventListener('click', (event) => {
      const trigger = event.target.closest('[data-action]');
      if (!trigger) return;
      const action = trigger.dataset.action;
      const id = trigger.dataset.id;
      if (action === 'toggle-email') {
        if (state.expandedEmails.has(id)) state.expandedEmails.delete(id);
        else state.expandedEmails.add(id);
        renderEmails();
        const again = Array.from(emailList.querySelectorAll('[data-action="toggle-email"]')).find((n) => n.dataset.id === id);
        if (again) again.focus({ preventScroll: true });
      } else if (action === 'goto-draft') {
        gotoDraft(id);
      }
    });

    $('digest-modes').addEventListener('click', (event) => {
      const btn = event.target.closest('[data-digest-mode]');
      if (!btn) return;
      const mode = btn.dataset.digestMode;
      if (mode !== 'html' && mode !== 'text') return;
      if (state.digestMode === mode) return;
      state.digestMode = mode;
      state.digestFrameKey = null;
      renderDigest();
    });

    $('digest-actions').addEventListener('click', (event) => {
      const btn = event.target.closest('[data-action]');
      if (!btn || btn.disabled) return;
      const action = btn.dataset.action;
      if (action === 'digest-ask-send') {
        if (state.busy) return;
        state.digestConfirm = 'send';
        renderDigest();
      } else if (action === 'digest-ask-resend') {
        if (state.busy) return;
        state.digestConfirm = 'resend';
        renderDigest();
      } else if (action === 'digest-cancel') {
        state.digestConfirm = null;
        renderDigest();
      } else if (action === 'digest-confirm-send') {
        sendDigest(state.digestConfirm === 'resend');
      }
    });

    document.addEventListener('keydown', (event) => {
      if (event.key !== 'Escape') return;
      if (event.target && event.target.id === 'feed-search') return;
      if (state.editing) {
        state.editing = null;
        renderAll();
      } else if (state.confirm) {
        state.confirm = null;
        renderAll();
      } else if (state.digestConfirm) {
        state.digestConfirm = null;
        renderDigest();
      }
    });
  }

  function init() {
    wireEvents();
    loadDashboard();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
