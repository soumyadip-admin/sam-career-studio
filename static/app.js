const $ = (s, root = document) => root.querySelector(s);
const $$ = (s, root = document) => [...root.querySelectorAll(s)];
const STATUSES = ['Interested', 'Applied', 'Assessment', 'Interview', 'HR Round', 'Selected'];
const state = { roles: [], portals: [], liveJobs: [], liveCount: 0, shortlist: [], jobs: [], projects: [], currentProject: null, currentTab: 'excel_guide', questions: [], qIndex: 0, visibleJobs: 20, jarvisLastJobs: [], resumeRequest: null, factoryJobs: [], factoryPreview: null, previousVisit: localStorage.getItem('samLastJobVisit') || null };
let deferredInstallPrompt = null;
let jarvisRecognition = null;
let accessGatePromise = null;
let lastWakeNotice = 0;

const ROADMAP_PHASES = [
  {title:'Analytics foundation', duration:'Weeks 1–2', tasks:[
    ['foundation-analytics','Understand descriptive, diagnostic, predictive and prescriptive analytics','Write one business example for each from your operations experience','https://roadmap.sh/data-analyst'],
    ['foundation-excel','Master Excel cleaning, lookups, pivots and Power Query','Complete one messy-data cleanup and reconciliation workbook','https://support.microsoft.com/excel'],
    ['foundation-stats','Learn statistics for analysts','Practice distributions, sampling, confidence intervals, correlation and regression','https://www.khanacademy.org/math/statistics-probability'],
    ['foundation-kpi','Define trustworthy KPI logic','Document grain, numerator, denominator, filters and limitations for five KPIs','']
  ]},
  {title:'SQL for analysis', duration:'Weeks 3–5', tasks:[
    ['sql-core','Query relational data confidently','SELECT, WHERE, GROUP BY, CASE, JOIN and date logic','https://sqlbolt.com/'],
    ['sql-advanced','Use CTEs and window functions','Practice ROW_NUMBER, RANK, LAG, LEAD and running totals','https://www.postgresql.org/docs/current/tutorial-window.html'],
    ['sql-quality','Build data-quality checks','Test nulls, duplicates, orphan keys, reconciliation totals and valid ranges',''],
    ['sql-project','Publish one SQL case study','Include schema, questions, queries, findings and limitations','']
  ]},
  {title:'Power BI & storytelling', duration:'Weeks 6–8', tasks:[
    ['bi-query','Transform data with Power Query','Use typed steps, merges, append, parameters and refresh-safe logic','https://learn.microsoft.com/training/powerplatform/power-bi'],
    ['bi-model','Build a star schema','Set fact grain, dimensions, relationships and a proper Date table','https://learn.microsoft.com/power-bi/guidance/star-schema'],
    ['bi-dax','Write reusable DAX measures','Practice CALCULATE, iterators, time intelligence and filter context','https://learn.microsoft.com/dax/'],
    ['bi-dashboard','Deliver a decision-first dashboard','Show KPI definitions, exceptions, trends, drill-through and refresh time','']
  ]},
  {title:'Python & automation', duration:'Weeks 9–10', tasks:[
    ['python-core','Use Python and Pandas','Load, clean, join, aggregate and validate tabular data','https://pandas.pydata.org/docs/getting_started/intro_tutorials/'],
    ['python-viz','Create clear analytical visuals','Use Matplotlib or Seaborn with accurate titles, units and annotations','https://seaborn.pydata.org/tutorial.html'],
    ['python-etl','Automate a repeatable ETL task','Add logging, quality assertions, idempotent output and a run summary',''],
    ['python-api','Read one public API safely','Handle pagination, timeouts, retries, schemas and provenance','']
  ]},
  {title:'Portfolio evidence', duration:'Weeks 11–13', tasks:[
    ['portfolio-ops','Complete an operations analytics project','Use transferable SLA/WFM context without targeting call-centre process work',''],
    ['portfolio-domain','Complete a non-BPO domain project','Choose finance, e-commerce, supply chain, product or revenue analytics',''],
    ['portfolio-readme','Write strong project documentation','State problem, data, method, quality checks, findings, limitations and next action','https://docs.github.com/repositories/managing-your-repositorys-settings-and-features/customizing-your-repository/about-readmes'],
    ['portfolio-resume','Convert evidence into truthful resume bullets','Use action + method + business decision + verified outcome; never invent metrics','']
  ]},
  {title:'Interview & job system', duration:'Ongoing', tasks:[
    ['career-sql','Practice SQL interview questions weekly','Explain assumptions, edge cases, performance and validation—not only syntax',''],
    ['career-case','Practice analytics case studies','Clarify objective, grain, KPIs, segments, trade-offs and recommendations',''],
    ['career-star','Prepare six STAR stories','Cover ambiguity, stakeholder conflict, quality defect, automation, insight and learning',''],
    ['career-ats','Tailor every application','Use the ATS matcher against the real JD and retain only truthful evidence',''],
    ['career-apply','Run a weekly application routine','Review live roles, verify the source, apply selectively and update the CRM stage','']
  ]}
];

function esc(value = '') {
  return String(value).replace(/[&<>'"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;',"'":'&#39;','"':'&quot;'}[c]));
}
function safeUrl(value = '') {
  try { const u = new URL(value, location.origin); return ['http:', 'https:'].includes(u.protocol) ? u.href : '#'; }
  catch { return '#'; }
}
function requestAccessKey() {
  if (accessGatePromise) return accessGatePromise;
  const dialog = $('#accessKeyModal');
  if (!dialog) {
    const supplied = window.prompt('Enter your Sam Career Studio app access key. Do not use a Gmail or GitHub password.');
    if (!supplied) return Promise.reject(new Error('App access key required'));
    localStorage.setItem('samAppAccessKey', supplied.trim());
    return Promise.resolve(supplied.trim());
  }
  accessGatePromise = new Promise((resolve, reject) => {
    const form = $('#accessKeyForm'), input = $('#accessKeyInput'), error = $('#accessKeyError');
    const cancel = $('#accessKeyCancel'), submit = $('#accessKeySubmit');
    const cleanup = () => {
      form.removeEventListener('submit', onSubmit); cancel.removeEventListener('click', onCancel); dialog.removeEventListener('cancel', onCancel);
    };
    const onCancel = event => {
      event.preventDefault(); cleanup(); if (dialog.open) dialog.close(); reject(new Error('App access key required'));
    };
    const onSubmit = async event => {
      event.preventDefault(); const candidate = input.value.trim();
      if (!candidate) { error.textContent = 'Enter the private app access key saved in Render.'; return; }
      submit.disabled = true; submit.textContent = 'Checking…'; error.textContent = '';
      try {
        const check = await fetchWithWakeRetry('/api/auth/verify', {headers:{'X-App-Key':candidate,'Cache-Control':'no-store'}, cache:'no-store'}, 4);
        if (!check.ok) { error.textContent = 'That key was not accepted. Check capitalization and use the latest Render value.'; input.select(); return; }
        localStorage.setItem('samAppAccessKey', candidate); cleanup(); dialog.close(); resolve(candidate); toast('Private app access confirmed.');
      } catch {
        error.textContent = 'The server could not verify the key. Check your internet connection and try again.';
      } finally { submit.disabled = false; submit.textContent = 'Unlock app'; }
    };
    form.addEventListener('submit', onSubmit); cancel.addEventListener('click', onCancel); dialog.addEventListener('cancel', onCancel);
    input.value = ''; error.textContent = ''; dialog.showModal(); setTimeout(() => input.focus(), 80);
  }).finally(() => { accessGatePromise = null; });
  return accessGatePromise;
}

const WAKE_RETRY_DELAYS = [2000, 4000, 7000, 10000, 15000, 20000];
const TRANSIENT_SERVER_STATUS = new Set([502, 503, 504]);
const wait = milliseconds => new Promise(resolve => setTimeout(resolve, milliseconds));
function announceServerWake() {
  if (Date.now() - lastWakeNotice < 15000) return;
  lastWakeNotice = Date.now(); toast('Free server is waking up. Retrying automatically…', 'error');
}
const REQUEST_TIMEOUT_MS = 75000;
async function fetchWithWakeRetry(url, options = {}, maxRetries = WAKE_RETRY_DELAYS.length) {
  let lastError = null;
  for (let attempt = 0; attempt <= maxRetries; attempt++) {
    let timer = null;
    const controller = new AbortController();
    const requestOptions = {...options, signal: options.signal || controller.signal};
    try {
      // A request that never settles is worse than one that fails: the panel would sit on
      // "Loading…" forever. Give every attempt a hard deadline and report it honestly.
      timer = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
      const response = await fetch(url, requestOptions);
      if (!TRANSIENT_SERVER_STATUS.has(response.status) || attempt === maxRetries) return response;
      lastError = new Error(`Temporary server response ${response.status}`);
    } catch (error) {
      if (error.name === 'AbortError') {
        throw new Error(`The server did not answer within ${Math.round(REQUEST_TIMEOUT_MS / 1000)} seconds. Reload the page or try again in a minute.`);
      }
      lastError = error;
      if (!navigator.onLine || attempt === maxRetries) throw error;
    } finally {
      if (timer) clearTimeout(timer);
    }
    announceServerWake(); await wait(WAKE_RETRY_DELAYS[Math.min(attempt, WAKE_RETRY_DELAYS.length - 1)]);
  }
  throw lastError || new Error('Server unavailable');
}

async function api(url, options = {}, retried = false) {
  const accessKey = localStorage.getItem('samAppAccessKey') || '';
  const headers = {'Content-Type':'application/json', ...(accessKey ? {'X-App-Key': accessKey} : {}), ...(options.headers || {})};
  const response = await fetchWithWakeRetry(url, {...options, headers});
  if (response.status === 401 && !retried) {
    const latestKey = localStorage.getItem('samAppAccessKey') || '';
    if (latestKey && latestKey !== accessKey) return api(url, options, true);
    if (accessKey) localStorage.removeItem('samAppAccessKey');
    await requestAccessKey();
    return api(url, options, true);
  }
  if (!response.ok) {
    let detail = TRANSIENT_SERVER_STATUS.has(response.status)
      ? 'The free server is still waking up. Wait one minute and try again.'
      : `Request failed (${response.status})`;
    try { const body = await response.json(); detail = body.detail || detail; } catch {}
    if (response.status === 401) localStorage.removeItem('samAppAccessKey');
    throw new Error(detail);
  }
  return response.json();
}
function toast(message, type = 'success') {
  const el = document.createElement('div'); el.className = `toast ${type}`; el.textContent = message;
  $('#toastStack').append(el); setTimeout(() => el.remove(), 3800);
}
function formatDate(value) {
  if (!value) return 'Date not supplied';
  let date;
  if (/^\d{10}$/.test(String(value))) date = new Date(Number(value) * 1000);
  else date = new Date(value);
  if (Number.isNaN(date.valueOf())) return 'Date not supplied';
  return new Intl.DateTimeFormat('en-IN', { day:'2-digit', month:'short', year:'numeric' }).format(date);
}
function relativeTime(value) {
  if (!value) return 'freshness unavailable';
  const date = /^\d{10}$/.test(String(value)) ? new Date(Number(value) * 1000) : new Date(value);
  if (Number.isNaN(date.valueOf())) return 'freshness unavailable';
  const hours = Math.max(0, (Date.now() - date.valueOf()) / 36e5);
  if (hours < 1) return 'seen this hour';
  if (hours < 24) return `seen ${Math.floor(hours)}h ago`;
  return `seen ${Math.floor(hours / 24)}d ago`;
}
function initials(name = '?') { return name.split(/\s+/).filter(Boolean).slice(0,2).map(x => x[0]).join('').toUpperCase() || '?'; }
function jobObservedLabel(job) {
  if (job.source === 'Google Sheet Tracker') return `tracked ${relativeTime(job.source_observed_at).replace(/^seen /, '')}`;
  return relativeTime(job.last_seen_at);
}
function jobFreshnessLabel(job) {
  if (job.source === 'Google Sheet Tracker') return 'application event · posting date not supplied';
  return job.freshness_verified ? `posted ${relativeTime(job.posted_at).replace('seen ','')}` : 'active source result · age not supplied';
}

function updateConnectionState() {
  const online = navigator.onLine;
  const badge = $('#connectionState');
  if (!badge) return;
  badge.classList.toggle('offline', !online);
  $('span', badge).textContent = online ? 'Online' : 'Offline cache';
  $('#systemStatus').textContent = online ? ($('#systemStatus').textContent === 'OFFLINE' ? 'CONNECTING' : $('#systemStatus').textContent) : 'OFFLINE';
}
async function registerPWA() {
  updateConnectionState();
  window.addEventListener('online', () => { updateConnectionState(); toast('Back online. Refreshing current data.'); Promise.all([loadMetrics(), loadLiveJobs()]).catch(()=>{}); });
  window.addEventListener('offline', () => { updateConnectionState(); toast('Offline: showing the most recently cached data.', 'error'); });
  window.addEventListener('beforeinstallprompt', event => {
    event.preventDefault(); deferredInstallPrompt = event; $('#installApp').hidden = false;
  });
  window.addEventListener('appinstalled', () => { deferredInstallPrompt = null; $('#installApp').hidden = true; toast('Sam Career Studio installed.'); });
  if (window.matchMedia('(display-mode: standalone)').matches) $('#installApp').hidden = true;
  if ('serviceWorker' in navigator) {
    // A cached old app.js running against fresh HTML leaves panels on "Loading…" forever.
    // When a new worker takes over, reload once so markup and script always match.
    let reloading = false;
    navigator.serviceWorker.addEventListener('controllerchange', () => {
      if (reloading) return;
      reloading = true;
      location.reload();
    });
    try {
      const registration = await navigator.serviceWorker.register('/sw.js', {scope:'/'});
      registration.addEventListener('updatefound', () => {
        const worker = registration.installing;
        worker?.addEventListener('statechange', () => {
          if (worker.state === 'installed' && navigator.serviceWorker.controller) worker.postMessage('SKIP_WAITING');
        });
      });
    }
    catch (error) { console.warn('Service worker registration failed', error); }
  }
}
async function installPWA() {
  if (deferredInstallPrompt) {
    deferredInstallPrompt.prompt();
    await deferredInstallPrompt.userChoice;
    deferredInstallPrompt = null; $('#installApp').hidden = true;
  } else {
    toast('In Chrome, open the menu and choose “Install app” or “Add to Home screen”.');
  }
}

async function loadMetrics() {
  try {
    const m = await api('/api/metrics');
    const active = Number(m.live_jobs?.active || 0), avg = Number(m.live_jobs?.avg_match || 0);
    const tracked = Object.values(m.pipeline || {}).reduce((a,b) => a + Number(b), 0);
    $('#heroLive').textContent = active; $('#heroMatch').textContent = avg ? `${avg}%` : '—'; $('#heroPipeline').textContent = tracked;
    $('#metricJobs').textContent = active; $('#metricPipeline').textContent = tracked; $('#metricProjects').textContent = m.projects?.total || 16;
    $('#metricSkills').textContent = m.skill_average ? `${m.skill_average}%` : '—'; $('#readinessValue').textContent = m.skill_average ? `${m.skill_average}%` : '—';
    const last = m.live_jobs?.last_refresh;
    const undated = Number(m.live_jobs?.age_unknown || 0), sheetTracked = Number(m.live_jobs?.sheet_tracked || 0);
    $('#metricJobsSub').textContent = last ? `${Number(m.live_jobs?.active_72h || 0)} in 72h · ${sheetTracked} Sheet-tracked age-unknown · ${undated} total age-unknown` : (m.scanner_running ? 'First source scan running…' : 'Waiting for first scan');
    $('#lastSync').textContent = last ? `Fetched ${formatDate(last)} · ${relativeTime(last)}` : (m.scanner_running ? 'Source refresh running…' : 'Not synced yet');
    $('#systemStatus').textContent = m.scanner_running ? 'SCANNING' : 'ONLINE';
    $$('.sync-button, #syncRadar').forEach(el => el.classList.toggle('running', m.scanner_running));
    return m;
  } catch (e) { $('#systemStatus').textContent = 'DEGRADED'; return null; }
}

async function loadRoles() {
  state.roles = await api('/api/roles');
  const options = state.roles.map(r => `<option value="${esc(r.name)}">${esc(r.name)}</option>`).join('');
  $('#portalRole').innerHTML = options;
  $('#roleFilter').insertAdjacentHTML('beforeend', options);
}
async function loadPortals() {
  const role = $('#portalRole').value || 'Data Analyst', locationValue = $('#portalLocation').value || 'Bangalore';
  state.portals = await api(`/api/portals?role=${encodeURIComponent(role)}&location=${encodeURIComponent(locationValue)}`);
  // The hub row is not an external site: it scrolls to the verified employer/staffing panel below.
  $('#portalGrid').innerHTML = state.portals.map((p, i) => {
    const hub = p.adapter === 'hub';
    const href = hub ? '#careersHub' : safeUrl(p.search_url);
    const link = hub ? ' data-hub="1"' : ' target="_blank" rel="noopener"';
    return `
    <a class="portal-card" href="${href}"${link} title="${hub ? 'Jump to the careers & staffing hub' : `Open ${esc(p.name)} search`}">
      <div class="portal-card-head"><b>${String(i+1).padStart(2,'0')} · ${esc(p.name)}</b><span class="coverage-badge ${p.live_ingestion ? 'live' : ''}">${esc(p.coverage_label)}</span></div>
      <small>${esc(p.coverage_note)}${hub ? ' ↓' : ' ↗'}</small>
    </a>`;
  }).join('');
  const counter = $('#portalCount'); if (counter) counter.textContent = String(state.portals.length);
}

async function loadLiveJobs() {
  const role = $('#roleFilter').value, source = $('#sourceFilter').value, min = $('#scoreFilter').value, sort = $('#jobSort').value;
  const freshness = $('#freshnessFilter').value, locationGroup = $('#locationFilter').value;
  const url = `/api/scraper/live?role=${encodeURIComponent(role)}&source=${encodeURIComponent(source)}&location_group=${encodeURIComponent(locationGroup)}&min_score=${min}&freshness=${freshness}&sort=${sort}&limit=500`;
  try {
    const result = await api(url); state.liveJobs = result.items; state.liveCount = Number(result.count || result.items.length); state.liveFallback = result.fallback_reason || ''; state.visibleJobs = 20;
    const sources = (result.source_counts || []).map(x => `${x.source} ${x.count}`).join(' · ');
    $('#sourceSummary').title = state.liveFallback;
    $('#sourceSummary').innerHTML = `<i class="signal-dot ${result.fallback ? 'amber' : ''}"></i>${esc(result.freshness)}${result.fallback ? ' · clearly labeled fallback' : ''}${sources ? ` · ${esc(sources)}` : ''}`;
    renderLocationSegments(result.location_counts || [], locationGroup);
    renderLiveJobs();
  } catch (e) {
    $('#jobGrid').innerHTML = `<div class="job-card"><h3>Live feed unavailable</h3><p class="company-name">${esc(e.message)}</p><button class="btn btn-secondary" onclick="loadLiveJobs()">Retry</button></div>`;
  }
}
function renderLocationSegments(counts, selected) {
  const countMap = Object.fromEntries(counts.map(x => [x.location_group, Number(x.count)]));
  const groups = [['kolkata','Kolkata'],['bengaluru','Bengaluru'],['hyderabad','Hyderabad'],['remote','Remote'],['other-india','Other India']];
  $('#locationSegments').innerHTML = groups.map(([value,label]) => `<button class="location-segment ${selected === value ? 'active' : ''}" data-location="${value}"><span>${label}</span><b>${countMap[label] || 0}</b></button>`).join('');
  $$('.location-segment').forEach(button => button.addEventListener('click', () => { $('#locationFilter').value = button.dataset.location; loadLiveJobs(); }));
}
function filteredJobs() {
  const q = $('#jobSearch').value.trim().toLowerCase();
  return !q ? state.liveJobs : state.liveJobs.filter(j => `${j.title} ${j.company} ${j.location}`.toLowerCase().includes(q));
}
function renderLiveJobs() {
  const filtered = filteredJobs(), shown = filtered.slice(0, state.visibleJobs);
  const isNew = j => !state.previousVisit || new Date(j.first_seen_at) > new Date(state.previousVisit);
  const newCount = filtered.filter(isNew).length;
  const searching = Boolean($('#jobSearch').value.trim());
  const total = searching ? filtered.length : state.liveCount;
  $('#jobCount').textContent = `${total} qualifying job${total === 1 ? '' : 's'} · showing ${shown.length} · ${newCount} new in loaded results · no salary cap`;
  $('#showMoreJobs').hidden = shown.length >= filtered.length;
  if (!shown.length) {
    $('#jobGrid').innerHTML = `<div class="job-card"><div class="company-mark">∅</div><h3>No qualifying jobs match these filters</h3><p class="company-name">Try all roles, lower the profile-match threshold, include current age-unknown listings, or use a target portal launcher. Call-centre roles remain excluded.</p></div>`;
    return;
  }
  $('#jobGrid').innerHTML = shown.map(j => `
    <article class="job-card">
      <div class="job-top"><div class="company-mark">${esc(initials(j.company || j.source))}</div><div>${isNew(j) ? '<span class="new-chip">NEW</span>' : ''}<span class="match-score" title="Profile relevance heuristic">${Number(j.match_score || 0)}% · ${esc(j.fit_tier || 'Explore')}</span></div></div>
      <h3>${esc(j.title)}</h3><div class="company-name">${esc(j.company || 'Company not supplied')}</div>
      <div class="job-meta"><span>${esc(j.location || 'Location not supplied')}</span><span class="source-chip">${esc(j.source)}</span>${j.employment_type ? `<span>${esc(j.employment_type)}</span>` : ''}${j.salary_text ? `<span class="salary-chip">${esc(j.salary_text)}</span>` : ''}</div>
      <div class="job-freshness"><span>${esc(jobObservedLabel(j))}</span><span>${esc(jobFreshnessLabel(j))}</span></div>
      <div class="radar-badges" data-badges="${j.id}"></div>
      <div class="job-actions"><button class="btn btn-secondary add-live" data-id="${j.id}">+ Pipeline</button><button class="btn btn-secondary job-resume" data-id="${j.id}" title="Build an ATS resume for this exact posting">Resume ⤓</button><button class="btn btn-secondary job-email" data-id="${j.id}" title="Write the recruiter email for this posting">✉ Email</button><a class="btn btn-primary" href="${safeUrl(j.url)}" target="_blank" rel="noopener">Apply on portal ↗</a></div>
    </article>`).join('');
  $$('.add-live').forEach(button => button.addEventListener('click', () => openLiveJob(Number(button.dataset.id))));
  $$('.job-resume').forEach(button => button.addEventListener('click', () => jumpToFactory(Number(button.dataset.id))));
  $$('.job-email').forEach(button => button.addEventListener('click', () => jumpToOutreach(Number(button.dataset.id))));
  paintRadarBadges();
}
function paintRadarBadges() {
  const index = state.factoryIndex || {};
  $$('.radar-badges').forEach(node => {
    const info = index[Number(node.dataset.badges)];
    if (!info) return;
    const gate = (info.knockout_summary && info.knockout_summary.status) || 'CLEAR';
    const gateClass = gate === 'BLOCKED' ? 'gate-blocked' : gate === 'REVIEW' ? 'gate-review' : 'gate-clear';
    const gateLabel = gate === 'BLOCKED' ? 'Gate blocked' : gate === 'REVIEW' ? 'Gate review' : 'No hard gate';
    const layout = (info.auto_layout && info.auto_layout.label) || '';
    node.innerHTML = `${layout ? `<span class="radar-layout" title="${esc((info.auto_layout && info.auto_layout.reason) || '')}">${esc(layout.split('·')[0].trim())}</span>` : ''}
      <span class="${gateClass}" title="${esc((info.knockout_summary && info.knockout_summary.headline) || '')}">${gateLabel}</span>
      ${info.score ? `<span>${info.score}% match</span>` : ''}`;
  });
}
function jumpToFactory(id) {
  const section = $('#factory');
  if (!section) return;
  section.scrollIntoView({behavior: 'smooth', block: 'start'});
  previewFactoryJob(id);
}
function openLiveJob(id) {
  const j = [...state.liveJobs, ...state.shortlist].find(x => x.id === id); if (!j) return;
  $('#jobModalTitle').textContent = 'Add verified source lead'; $('#jobLiveId').value = j.id;
  $('#jobTitle').value = j.title || ''; $('#jobCompany').value = j.company || ''; $('#jobLocation').value = j.location || '';
  $('#jobPortal').value = j.source || ''; $('#jobUrl').value = j.url || ''; $('#jobNotes').value = `Imported from ${j.provenance || j.source}. Verify details before applying.`;
  $('#jobModal').showModal();
}

async function loadShortlist() {
  const locationGroup = $('#shortlistLocation').value || 'preferred';
  try {
    const result = await api(`/api/recommendations?location_group=${encodeURIComponent(locationGroup)}&limit=20`);
    state.shortlist = result.items || [];
    $('#shortlistNote').textContent = `${result.count} current roles · ${result.dated_count} source-dated · tracker events clearly labeled · refreshed from the live database`;
    renderShortlist();
  } catch (error) {
    $('#shortlistGrid').innerHTML = `<div class="empty-pipeline">Shortlist unavailable: ${esc(error.message)}</div>`;
  }
}
function renderShortlist() {
  if (!state.shortlist.length) {
    $('#shortlistGrid').innerHTML = '<div class="empty-pipeline">No transition roles match this location right now. Try All preferred locations or refresh the sources.</div>';
    return;
  }
  $('#shortlistGrid').innerHTML = state.shortlist.map(j => `
    <article class="shortlist-card">
      <div class="shortlist-meta"><span>${esc(j.location_group || 'Other India')}</span><span>${esc(j.source)}</span><span>${Number(j.match_score || 0)}% fit</span></div>
      <h4>${esc(j.title)}</h4><p>${esc(j.company || 'Company not supplied')} · ${esc(j.location || 'Location not supplied')}</p>
      <p class="transition-reason">${esc(j.transition_reason || 'Verify the description before applying.')}</p>
      <div class="job-freshness"><span>${esc(jobObservedLabel(j))}</span><span>${esc(jobFreshnessLabel(j))}</span></div>
      <div class="shortlist-actions"><button class="btn btn-secondary track-shortlist" data-id="${j.id}">+ Track job</button><a class="btn btn-primary" href="${safeUrl(j.url)}" target="_blank" rel="noopener">Apply ↗</a></div>
    </article>`).join('');
  $$('.track-shortlist').forEach(button => button.addEventListener('click', () => openLiveJob(Number(button.dataset.id))));
}

function isObsoleteDemoJob(job) {
  const key = `${job.company || ''}|${job.title || ''}`;
  const oldSeeds = new Set([
    'Amazon|Operations Intelligence & WFM Analyst', 'Concentrix|MIS & Reporting Team Lead',
    'Startek|WFM Reporting Lead & Data Specialist', 'Alorica|Senior Business Analytics Specialist',
    'Teleperformance|Lead BI Developer & Operations Analyst', 'Genpact|Power BI & DAX Specialist (Analytics Core)'
  ]);
  return job.listing_type === 'search_lead' || oldSeeds.has(key);
}
function readPipelineCache() {
  try {
    const value = JSON.parse(localStorage.getItem('samPipelineCache') || '[]');
    // Earlier builds cached permanent demo/search cards. They are not applications and
    // must not survive a build upgrade. Manual and live-imported user records remain.
    return Array.isArray(value) ? value.filter(job => !isObsoleteDemoJob(job)) : [];
  } catch { return []; }
}
function readPipelineTombstones() {
  try { const value = JSON.parse(localStorage.getItem('samPipelineDeletedUrls') || '[]'); return new Set(Array.isArray(value) ? value : []); }
  catch { return new Set(); }
}
function savePipelineCache() {
  localStorage.setItem('samPipelineCache', JSON.stringify(state.jobs));
}
async function loadPipeline() {
  const cached = readPipelineCache(), deleted = readPipelineTombstones();
  try {
    const remote = (await api('/api/jobs')).filter(job => !deleted.has(job.url) && !isObsoleteDemoJob(job));
    const merged = new Map(remote.map(job => [job.url, job]));
    cached.filter(job => !deleted.has(job.url)).forEach(job => {
      const serverJob = merged.get(job.url);
      if (!serverJob || new Date(job.updated_at || 0) > new Date(serverJob.updated_at || 0)) merged.set(job.url, job);
    });
    state.jobs = [...merged.values()]; savePipelineCache();
  } catch (error) {
    state.jobs = cached.filter(job => !deleted.has(job.url));
    if (state.jobs.length) toast('Pipeline loaded from this device; server sync is unavailable.', 'error');
  }
  renderPipeline();
}
function renderPipeline() {
  $('#kanban').innerHTML = STATUSES.map(status => {
    const jobs = state.jobs.filter(j => j.status === status);
    return `<section class="kanban-column" data-status="${status}"><div class="column-head"><b>${esc(status.toUpperCase())}</b><span>${jobs.length}</span></div><div class="column-body">${jobs.map(pipelineCard).join('')}</div></section>`;
  }).join('');
  $$('.pipeline-card').forEach(card => {
    card.addEventListener('dragstart', e => e.dataTransfer.setData('text/plain', card.dataset.id));
  });
  $$('.kanban-column').forEach(col => {
    col.addEventListener('dragover', e => { e.preventDefault(); col.classList.add('drag-over'); });
    col.addEventListener('dragleave', () => col.classList.remove('drag-over'));
    col.addEventListener('drop', async e => {
      e.preventDefault(); col.classList.remove('drag-over'); const id = Number(e.dataTransfer.getData('text/plain'));
      const job = state.jobs.find(item => Number(item.id) === id); if (!job) return;
      job.status = col.dataset.status; job.updated_at = new Date().toISOString(); job._device_cached = true;
      savePipelineCache(); renderPipeline();
      if (id < 0) return toast(`Moved to ${job.status} on this device.`);
      try { await api(`/api/jobs/${id}`, {method:'PATCH', body:JSON.stringify({status:job.status})}); toast(`Moved to ${job.status} · synced`); await loadPipeline(); await loadMetrics(); }
      catch (err) { toast(`Saved on this device; server sync failed: ${err.message}`, 'error'); }
    });
  });
  $$('.remove-lead').forEach(btn => btn.addEventListener('click', async () => {
    if (!confirm('Remove this lead from the pipeline?')) return;
    const id = Number(btn.dataset.id), job = state.jobs.find(item => Number(item.id) === id); if (!job) return;
    const deleted = readPipelineTombstones(); deleted.add(job.url); localStorage.setItem('samPipelineDeletedUrls', JSON.stringify([...deleted]));
    state.jobs = state.jobs.filter(item => Number(item.id) !== id); savePipelineCache(); renderPipeline();
    if (id < 0) return toast('Device-only lead removed.');
    try { await api(`/api/jobs/${id}`, {method:'DELETE'}); toast('Lead removed · synced'); await loadMetrics(); }
    catch (e) { toast(`Removed on this device; server sync failed: ${e.message}`, 'error'); }
  }));
  const tracked = state.jobs.length; $('#heroPipeline').textContent = tracked; $('#metricPipeline').textContent = tracked;
}
function pipelineCard(j) {
  return `<article class="pipeline-card ${j.verified ? 'verified' : ''}" draggable="true" data-id="${j.id}">
    <span class="card-label">${j._device_cached ? 'DEVICE-SAVED' : j.verified ? 'SOURCE IMPORT' : j.listing_type === 'search_lead' ? 'SEARCH LEAD' : 'MANUAL LEAD'}</span>
    <h4>${esc(j.title)}</h4><p>${esc(j.company)} · ${esc(j.location || 'Location open')}</p>
    <div class="pipeline-actions"><a href="${safeUrl(j.url)}" target="_blank" rel="noopener">🚀 Apply on portal</a><button class="remove-lead" data-id="${j.id}" title="Remove lead" aria-label="Remove ${esc(j.title)}">×</button></div>
  </article>`;
}

async function loadProjects() {
  state.projects = await api('/api/projects');
  $('#projectGrid').innerHTML = state.projects.map((p, i) => `
    <article class="project-card" tabindex="0" role="button" data-id="${p.id}" aria-label="Open ${esc(p.title)}">
      <span class="project-number">LAB / ${String(i+1).padStart(2,'0')}</span><h3>${esc(p.title)}</h3><p>${esc(p.objective)}</p>
      <div class="project-card-footer"><div><span class="category-chip">${esc(p.category)}</span><span class="source-state ${p.source_status}"> · ${sourceStatusText(p.source_status)}</span></div><span class="open-project">↗</span></div>
    </article>`).join('');
  $$('.project-card').forEach(card => {
    const open = () => openProject(Number(card.dataset.id)); card.addEventListener('click', open); card.addEventListener('keydown', e => { if (e.key === 'Enter') open(); });
  });
}
function sourceStatusText(status) {
  return ({reachable:'source reachable', access_restricted:'access restricted', unreachable:'source unavailable', not_checked:'not checked'})[status] || status.replace('http_','HTTP ');
}
function openProject(id) {
  const p = state.projects.find(x => x.id === id); if (!p) return; state.currentProject = p; state.currentTab = 'excel_guide';
  $('#projectCategory').textContent = p.category; $('#projectTitle').textContent = p.title; $('#projectObjective').textContent = p.objective;
  $('#datasetLink').href = safeUrl(p.dataset_url); $('#datasetStatus').textContent = `Source status: ${sourceStatusText(p.source_status)} · checked ${p.source_checked_at ? formatDate(p.source_checked_at) : 'not yet'}`;
  $$('.tab-list button').forEach((b,i) => b.classList.toggle('active', i === 0)); renderProjectTab(); $('#projectModal').showModal();
}
function renderProjectTab() {
  if (!state.currentProject) return; const labels = {excel_guide:'EXECUTION GUIDE',powerbi_dax:'DAX / MODEL',production_sql:'SQL',python_script:'PYTHON'};
  $('#codeLabel').textContent = labels[state.currentTab]; $('#projectCode').textContent = state.currentProject[state.currentTab] || '';
}
async function loadTrends() {
  try {
    const result = await api('/api/project-trends');
    $('#trendGrid').innerHTML = result.items.length ? result.items.map(t => `<a class="trend-card" href="${safeUrl(t.url)}" target="_blank" rel="noopener"><b>${esc(t.title)}</b><p>${esc(t.description || 'No repository description supplied.')}</p><span class="trend-meta">${esc(t.language || 'Language n/a')} · ★ ${Number(t.stars || 0)} · updated ${formatDate(t.updated_at)}</span></a>`).join('') : '<p class="company-name">Trend signal will populate after the first daily scan.</p>';
  } catch { $('#trendGrid').innerHTML = '<p class="company-name">Trend signal unavailable.</p>'; }
}

function roadmapCompleted() {
  try { return new Set(JSON.parse(localStorage.getItem('samRoadmapProgressV1') || '[]')); }
  catch { return new Set(); }
}
function renderRoadmap() {
  const completed = roadmapCompleted();
  const total = ROADMAP_PHASES.reduce((sum, phase) => sum + phase.tasks.length, 0);
  const done = [...completed].filter(id => ROADMAP_PHASES.some(phase => phase.tasks.some(task => task[0] === id))).length;
  const percent = Math.round(100 * done / total);
  $('#roadmapPercent').textContent = `${percent}%`; $('#roadmapCount').textContent = `${done} of ${total} complete`; $('#roadmapBar').style.width = `${percent}%`;
  $('#roadmapGrid').innerHTML = ROADMAP_PHASES.map((phase, index) => {
    const phaseDone = phase.tasks.filter(task => completed.has(task[0])).length;
    return `<article class="roadmap-phase"><div class="roadmap-phase-head"><div><span>PHASE ${String(index+1).padStart(2,'0')}</span><h3>${esc(phase.title)}</h3><small>${esc(phase.duration)}</small></div><b>${phaseDone}/${phase.tasks.length}</b></div>${phase.tasks.map(task => `<label class="roadmap-task ${completed.has(task[0]) ? 'done' : ''}"><input type="checkbox" data-roadmap="${esc(task[0])}" ${completed.has(task[0]) ? 'checked' : ''}><span><b>${esc(task[1])}</b><small>${esc(task[2])}</small></span>${task[3] ? `<a href="${safeUrl(task[3])}" target="_blank" rel="noopener" title="Open free resource">↗</a>` : '<i></i>'}</label>`).join('')}</article>`;
  }).join('');
  $$('[data-roadmap]').forEach(input => input.addEventListener('change', () => {
    const next = roadmapCompleted(); input.checked ? next.add(input.dataset.roadmap) : next.delete(input.dataset.roadmap);
    localStorage.setItem('samRoadmapProgressV1', JSON.stringify([...next])); renderRoadmap();
  }));
  $$('.roadmap-task a').forEach(link => link.addEventListener('click', event => event.stopPropagation()));
}

async function loadSkills() {
  const skills = await api('/api/skills');
  $('#skillGrid').innerHTML = skills.map(s => `<article class="skill-card"><div class="skill-top"><div><span class="skill-category">${esc(s.category.toUpperCase())}</span><h3>${esc(s.name)}</h3></div><span class="skill-value" id="skillValue${s.id}">${s.mastery}%</span></div><p>${esc(s.evidence)}</p><input class="skill-slider" data-id="${s.id}" type="range" min="0" max="100" value="${s.mastery}" aria-label="${esc(s.name)} mastery"></article>`).join('');
  $$('.skill-slider').forEach(slider => {
    slider.addEventListener('input', () => $(`#skillValue${slider.dataset.id}`).textContent = `${slider.value}%`);
    slider.addEventListener('change', async () => {
      try { await api(`/api/skills/${slider.dataset.id}`, {method:'PATCH', body:JSON.stringify({mastery:Number(slider.value)})}); toast('Skill assessment saved'); await loadMetrics(); }
      catch (e) { toast(e.message,'error'); }
    });
  });
}

async function loadQuestions() {
  const cat = $('#interviewCategory').value, diff = $('#interviewDifficulty').value;
  state.questions = await api(`/api/interview?category=${encodeURIComponent(cat)}&difficulty=${encodeURIComponent(diff)}`); state.qIndex = 0; renderQuestion();
}
function renderQuestion() {
  const q = state.questions[state.qIndex]; $('#answerBox').hidden = true; $('#revealAnswer').textContent = 'Reveal answer';
  if (!q) { $('#qCategory').textContent = 'NO MATCH'; $('#qDifficulty').textContent = '—'; $('#qText').textContent = 'No question matches those filters.'; return; }
  $('#qCategory').textContent = q.category; $('#qDifficulty').textContent = q.difficulty; $('#qText').textContent = q.question; $('#qAnswer').textContent = q.answer;
}

function resumeChips(items, className, emptyText) {
  return items.length ? items.map(item => `<span class="${className}">${esc(item)}</span>`).join('') : `<span>${esc(emptyText)}</span>`;
}
function renderResumeAnalysis(result) {
  $('#resumeEmpty').hidden = true; $('#resumeResult').hidden = false;
  $('#resumeRecommendation').textContent = result.recommendation || 'ANALYSIS COMPLETE';
  $('#resumeResultTitle').textContent = `${result.job_title}${result.company ? ` · ${result.company}` : ''}`;
  $('#resumeAnalysisId').textContent = `Analysis ${result.analysis_id} · ${result.scoring_version} · ${result.source_correction}`;
  $('#resumeScore').textContent = `${Number(result.score || 0)}%`;
  $('#resumeDisclaimer').textContent = result.disclaimer || '';
  $('#resumeSkillScore').textContent = `${Number(result.breakdown?.supported_keyword_coverage || 0)}%`;
  $('#resumeOriginalScore').textContent = `${Number(result.original_keyword_visibility || 0)}%`;
  $('#resumeTailoredScore').textContent = `${Number(result.tailored_keyword_visibility || 0)}%`;
  $('#resumeExperienceScore').textContent = `${Number(result.breakdown?.experience_alignment || 0)}%`;
  const warnings = [
    result.eligibility_warning ? `<p class="resume-warning">${esc(result.eligibility_warning)}</p>` : '',
    result.mixed_role_warning ? `<p class="resume-warning mixed">${esc(result.mixed_role_warning)}</p>` : '',
  ].join('');
  $('#resumeWarnings').innerHTML = warnings;
  $('#resumeMatched').innerHTML = resumeChips(result.matched || [], 'match', 'No supported JD skill group detected');
  $('#resumePartial').innerHTML = resumeChips(result.partial || [], '', 'No partial-evidence requirement detected');
  $('#resumeMissing').innerHTML = resumeChips(result.missing || [], 'missing', 'No detected taxonomy gap');
  const evidence = (result.requirements || []).map(item => `<div class="resume-evidence-row ${esc(item.status)}"><b>${esc(item.label)} · ${esc(item.status.toUpperCase())}</b><span>JD wording: ${esc((item.keywords || []).join(', '))}</span><small>${esc(item.evidence)}</small></div>`).join('');
  const checks = (result.ats_checks || []).map(check => `<div class="resume-evidence-row matched"><b>✓ ${esc(check)}</b></div>`).join('');
  $('#resumeEvidence').innerHTML = evidence + checks;
  $('#resumeSummary').textContent = result.summary_preview || '';
}
async function buildTailoredResume(event) {
  event.preventDefault();
  const request = {
    job_title: $('#resumeTitle').value.trim() || 'Target role',
    company: $('#resumeCompany').value.trim(),
    source_url: $('#resumeSourceUrl').value.trim(),
    job_description: $('#resumeDescription').value.trim(),
  };
  if (request.job_description.length < 30) return toast('Paste at least 30 characters from a real job description.', 'error');
  const button = $('#buildResume'); button.disabled = true; button.textContent = 'Analyzing evidence…';
  try {
    const result = await api('/api/resume/analyze', {method:'POST', body:JSON.stringify(request)});
    state.resumeRequest = request; renderResumeAnalysis(result);
    $('#resumeResult').scrollIntoView({behavior:'smooth', block:'start'});
    toast('Tailored resume is ready. Review the gaps before downloading.');
  } catch (error) { toast(error.message, 'error'); }
  finally { button.disabled = false; button.textContent = 'Analyze & build tailored resume'; }
}
function contentDispositionFilename(header, fallback) {
  const match = String(header || '').match(/filename="?([^";]+)"?/i);
  return match ? match[1] : fallback;
}
async function downloadTailoredResume(fileFormat) {
  if (!state.resumeRequest) return toast('Analyze a job description first.', 'error');
  const button = fileFormat === 'pdf' ? $('#downloadResumePdf') : $('#downloadResumeDocx');
  const oldLabel = button.textContent; button.disabled = true; button.textContent = 'Building file…';
  try {
    const fetchDownload = async (retried = false) => {
      const key = localStorage.getItem('samAppAccessKey') || '';
      const response = await fetchWithWakeRetry('/api/resume/download', {
        method:'POST',
        headers:{'Content-Type':'application/json', ...(key ? {'X-App-Key':key} : {})},
        body:JSON.stringify({...state.resumeRequest, file_format:fileFormat}),
      });
      if (response.status === 401 && !retried) {
        localStorage.removeItem('samAppAccessKey'); await requestAccessKey(); return fetchDownload(true);
      }
      if (!response.ok) {
        let detail = `Resume download failed (${response.status})`;
        try { detail = (await response.json()).detail || detail; } catch {}
        throw new Error(detail);
      }
      return response;
    };
    const response = await fetchDownload();
    const blob = await response.blob();
    const fallback = `Soumyadip_Sarkar_Tailored_Resume.${fileFormat}`;
    const filename = contentDispositionFilename(response.headers.get('Content-Disposition'), fallback);
    const url = URL.createObjectURL(blob); const link = document.createElement('a'); link.href = url; link.download = filename;
    document.body.append(link); link.click(); link.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000);
    toast(`${fileFormat.toUpperCase()} resume downloaded. Review it before applying.`);
  } catch (error) { toast(error.message, 'error'); }
  finally { button.disabled = false; button.textContent = oldLabel; }
}


/* ---------------------------------------------------------------- Resume factory
   One ATS-safe resume per live radar job. The backend does the tailoring and the
   parser audit; the browser only renders results and triggers downloads. */
function factoryParams() {
  return {
    location_group: $('#factoryLocation').value,
    role: '',
    limit: Number($('#factoryLimit').value || 12),
    template: $('#factoryTemplate').value,
  };
}
function factoryScoreTone(score) {
  return score >= 85 ? 'strong' : score >= 70 ? 'good' : score >= 55 ? 'stretch' : 'low';
}
async function loadFactory() {
  const params = factoryParams();
  const url = `/api/resume/factory/jobs?location_group=${encodeURIComponent(params.location_group)}&limit=${params.limit}`;
  $('#factoryMeta').textContent = 'Building tailored readiness for current radar jobs…';
  try {
    const result = await api(url);
    state.factoryJobs = result.items || [];
    indexFactoryJobs();
    paintRadarBadges();
    const tailorable = state.factoryJobs.filter(job => job.tailorable);
    $('#factoryMeta').textContent = `${tailorable.length} of ${state.factoryJobs.length} live jobs are ready for a tailored resume · ${esc(result.selected_location)} focus · generated from the same records as the radar`;
    renderFactoryCards();
  } catch (error) {
    $('#factoryGrid').innerHTML = `<div class="factory-card"><h3>Factory unavailable</h3><p class="company-name">${esc(error.message)}</p><button class="btn btn-secondary" onclick="loadFactory()">Retry</button></div>`;
    $('#factoryMeta').textContent = 'Resume factory could not load live jobs.';
  }
}
function renderFactoryCards() {
  const jobs = state.factoryJobs;
  if (!jobs.length) {
    $('#factoryGrid').innerHTML = `<div class="factory-card"><h3>No live jobs to tailor right now</h3><p class="company-name">Refresh the radar first. The factory only builds resumes for jobs the scanner is currently showing — it never invents postings.</p></div>`;
    return;
  }
  $('#factoryGrid').innerHTML = jobs.map(job => {
    if (!job.tailorable) {
      return `<article class="factory-card"><div class="factory-card-top"><div class="factory-score low"><strong>—</strong><small>no JD</small></div>
        <div><span class="factory-source">${esc(job.source || 'source')}</span><h3>${esc(job.title || 'Untitled role')}</h3><p class="company-name">${esc(job.company || 'Company not supplied')}</p></div></div>
        <p class="factory-gap-line">${esc(job.reason || 'This record has no usable description.')}</p>
        <div class="factory-card-actions"><a class="btn btn-secondary btn-small" href="${safeUrl(job.url)}" target="_blank" rel="noopener">Open posting ↗</a></div></article>`;
    }
    const matched = (job.matched || []).slice(0, 5);
    const gaps = job.missing || [];
    const layoutKey = (job.auto_layout && job.auto_layout.key) || 'shareable';
    const layoutLabel = (job.auto_layout && job.auto_layout.label) || 'Shareable ATS';
    const knockout = job.knockout_summary || {status: 'CLEAR', headline: 'No hard gate found'};
    const knockoutClass = knockout.status === 'BLOCKED' ? 'blocked' : knockout.status === 'REVIEW' ? 'review' : 'clear';
    return `<article class="factory-card">
      <div class="factory-card-top">
        <div class="factory-score ${factoryScoreTone(job.score)}"><strong>${Number(job.score || 0)}</strong><small>readiness</small></div>
        <div><span class="factory-source">${esc(job.source || 'source')} · ${esc(job.location || 'location not supplied')}</span><h3>${esc(job.title || '')}</h3><p class="company-name">${esc(job.company || 'Company not supplied')}</p></div>
      </div>
      <div class="factory-badges">
        <span class="layout-badge" title="${esc((job.auto_layout && job.auto_layout.reason) || '')}">${esc(layoutLabel)}</span>
        <span class="knockout-badge ${knockoutClass}" title="${esc(knockout.headline)}">${knockout.status === 'CLEAR' ? 'No hard gate' : knockout.status === 'BLOCKED' ? 'Gate blocked' : 'Gate review'}</span>
        ${job.wildcard ? '<span class="knockout-badge review">Thin JD</span>' : ''}
      </div>
      <div class="chip-list factory-chips">${matched.map(label => `<span class="match">${esc(label)}</span>`).join('') || '<span>No supported skill group detected</span>'}</div>
      <p class="factory-gap-line">${gaps.length ? `<b>Kept out of the file:</b> ${esc(gaps.join(', '))}` : '<b>No detected skill gaps</b> for this posting.'}${job.wildcard ? ' Thin captured description — open the posting before applying.' : ''}</p>
      <div class="factory-card-actions">
        <button class="btn btn-secondary btn-small factory-preview" data-id="${job.id}">Preview &amp; audit</button>
        <button class="btn btn-primary btn-small factory-download" data-id="${job.id}" data-format="pdf">PDF</button>
        <button class="btn btn-secondary btn-small factory-download" data-id="${job.id}" data-format="docx">DOCX</button>
        <button class="btn btn-secondary btn-small factory-cover" data-id="${job.id}">Cover letter</button>
        <a class="btn btn-ghost btn-small" href="${safeUrl(job.url)}" target="_blank" rel="noopener">Posting ↗</a>
      </div>
    </article>`;
  }).join('');
  $$('.factory-preview').forEach(button => button.addEventListener('click', () => previewFactoryJob(Number(button.dataset.id))));
  $$('.factory-download').forEach(button => button.addEventListener('click', () => downloadFactoryResume(Number(button.dataset.id), button.dataset.format, button)));
  $$('.factory-cover').forEach(button => button.addEventListener('click', () => downloadFactoryResume(Number(button.dataset.id), 'pdf', button, 'cover_letter')));
}
function factoryChecks(checks = []) {
  return checks.map(check => `<div class="ats-check ${check.passed ? 'pass' : 'fail'}"><b>${check.passed ? '✓' : '✕'} ${esc(check.check)}</b><small>${esc(check.detail)}</small></div>`).join('');
}
async function previewFactoryJob(id) {
  const job = state.factoryJobs.find(item => item.id === id);
  const panel = $('#factoryDetail');
  panel.hidden = false;
  panel.innerHTML = `<div class="factory-detail-head"><div><span>GENERATING</span><h3>${esc(job?.title || 'Live job')}</h3></div></div><p class="company-name">Rendering both formats and running the parser audit…</p>`;
  panel.scrollIntoView({behavior:'smooth', block:'start'});
  try {
    const template = $('#factoryTemplate').value;
    const result = await api(`/api/resume/factory/job/${id}?template=${encodeURIComponent(template)}`);
    state.factoryPreview = result;
    const pdf = result.files?.pdf || {};
    const checks = pdf.ats_checks || [];
    panel.innerHTML = `
      <div class="factory-detail-head">
        <div><span>${esc(result.recommendation || 'READINESS')}</span><h3>${esc(result.job.title)} · ${esc(result.job.company || 'company not supplied')}</h3><small>Analysis ${esc(result.analysis_id)} · ${esc(result.template_label)} · ${result.compact_layout ? 'compact one-page layout' : 'standard layout'}</small></div>
        <div class="resume-score"><strong>${Number(result.score || 0)}%</strong><small>readiness diagnostic</small></div>
      </div>
      <p class="resume-disclaimer">${esc(result.disclaimer || '')}</p>
      <div class="layout-explain"><b>Layout chosen:</b> ${esc(result.template_label)} — ${esc((result.layout && result.layout.reason) || '')}</div>
      ${(result.knockout || []).length ? `<div class="knockout-grid">${result.knockout.map(gate => `<div class="knockout-row ${gate.status.toLowerCase()}"><b>${esc(gate.status)} · ${esc(gate.gate)}</b><span>${esc(gate.detail)}</span><small>${esc(gate.advice)}</small></div>`).join('')}</div>` : ''}
      ${result.thin_description ? '<p class="resume-warning">The scanner captured only a thin description for this posting, so matching used the title, location and source fields. Open the original posting and re-run the studio with the full JD before applying.</p>' : ''}
      ${result.eligibility_warning ? `<p class="resume-warning">${esc(result.eligibility_warning)}</p>` : ''}
      <div class="factory-detail-grid">
        <div>
          <h4>MATCHED WITH YOUR EVIDENCE</h4><div class="chip-list">${(result.matched || []).map(x => `<span class="match">${esc(x)}</span>`).join('') || '<span>None detected</span>'}</div>
          <h4>PARTIAL / TRANSFERABLE</h4><div class="chip-list">${(result.partial || []).map(x => `<span>${esc(x)}</span>`).join('') || '<span>None detected</span>'}</div>
          <h4>REAL GAPS — NOT ADDED</h4><div class="chip-list">${(result.missing || []).map(x => `<span class="missing">${esc(x)}</span>`).join('') || '<span>No taxonomy gap detected</span>'}</div>
          <h4>PORTFOLIO PROJECTS RANKED FOR THIS JD</h4><ul class="factory-projects">${(result.selected_projects || []).map(x => `<li>${esc(x)}</li>`).join('')}</ul>
        </div>
        <div>
          <h4>ATS PARSER AUDIT · ${checks.filter(c => c.passed).length}/${checks.length} PASSED</h4>
          <div class="ats-check-list">${factoryChecks(checks)}</div>
          <p class="factory-detail-note">This audit opens the generated file and checks the layout, headings, contact text, corrected dates and that no unsupported skill appears.</p>
        </div>
      </div>
      <div class="resume-downloads">
        <button class="btn btn-primary" id="factoryDetailPdf">Download ATS PDF</button>
        <button class="btn btn-secondary" id="factoryDetailDocx">Download ATS DOCX</button>
        <button class="btn btn-secondary" id="factoryDetailCover">Cover letter</button>
        <a class="btn btn-secondary" href="${safeUrl(result.job.url)}" target="_blank" rel="noopener">Open original posting ↗</a>
      </div>
      <div class="prep-split">
        <div><h4>INTERVIEW PREP FOR THIS POSTING</h4><div id="factoryPrep"><small>Loading…</small></div></div>
        <div><h4>REFERRAL / OUTREACH NOTE</h4><div id="factoryReferral"><small>Loading…</small></div></div>
      </div>`;
    $('#factoryDetailPdf').addEventListener('click', event => downloadFactoryResume(id, 'pdf', event.currentTarget));
    $('#factoryDetailDocx').addEventListener('click', event => downloadFactoryResume(id, 'docx', event.currentTarget));
    $('#factoryDetailCover')?.addEventListener('click', event => downloadFactoryResume(id, 'pdf', event.currentTarget, 'cover_letter'));
    loadPrepAndReferral(id);
  } catch (error) {
    panel.innerHTML = `<div class="factory-detail-head"><div><span>UNAVAILABLE</span><h3>Could not build this resume</h3></div></div><p class="company-name">${esc(error.message)}</p>`;
  }
}
async function factoryFetch(url, body) {
  const send = async (retried = false) => {
    const key = localStorage.getItem('samAppAccessKey') || '';
    const response = await fetchWithWakeRetry(url, {
      method: 'POST',
      headers: {'Content-Type': 'application/json', ...(key ? {'X-App-Key': key} : {})},
      body: JSON.stringify(body),
    });
    if (response.status === 401 && !retried) {
      localStorage.removeItem('samAppAccessKey'); await requestAccessKey(); return send(true);
    }
    if (!response.ok) {
      let detail = `Resume factory request failed (${response.status})`;
      try { detail = (await response.json()).detail || detail; } catch {}
      throw new Error(detail);
    }
    return response;
  };
  return send();
}
async function saveFactoryBlob(response, fallback) {
  const blob = await response.blob();
  const filename = contentDispositionFilename(response.headers.get('Content-Disposition'), fallback);
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a'); link.href = url; link.download = filename;
  document.body.append(link); link.click(); link.remove(); setTimeout(() => URL.revokeObjectURL(url), 1500);
  return filename;
}
async function downloadFactoryResume(id, fileFormat, button, documentKind = 'resume') {
  const job = state.factoryJobs.find(item => item.id === id);
  const oldLabel = button?.textContent;
  if (button) { button.disabled = true; button.textContent = documentKind === 'cover_letter' ? 'Writing…' : 'Building…'; }
  try {
    const response = await factoryFetch('/api/resume/factory/download', {
      job_id: id, file_format: fileFormat, template: $('#factoryTemplate').value, document: documentKind,
    });
    const failed = Number(response.headers.get('X-ATS-Checks-Failed') || 0);
    const filename = await saveFactoryBlob(response, `Soumyadip_Sarkar_${documentKind === 'cover_letter' ? 'Cover_Letter' : 'ATS'}.${fileFormat}`);
    if (documentKind === 'cover_letter') toast(`${filename} downloaded. Read it once before sending — it is written from your own evidence.`);
    else toast(`${filename} · layout ${response.headers.get('X-ATS-Layout') || '—'} · readiness ${response.headers.get('X-Readiness-Score') || '—'}%${failed ? ` · ${failed} audit check(s) flagged` : ' · all ATS checks passed'} · gate ${response.headers.get('X-Knockout-Status') || '—'}`);
    if (job) state.lastFactoryJob = job;
  } catch (error) { toast(error.message, 'error'); }
  finally { if (button) { button.disabled = false; button.textContent = oldLabel; } }
}
async function downloadFactoryBundle() {
  const button = $('#factoryBundle');
  const label = button.textContent;
  const params = factoryParams();
  const ids = state.factoryJobs.filter(job => job.tailorable).map(job => job.id);
  if (!ids.length) return toast('Load live jobs first — the bundle only covers current radar records.', 'error');
  button.disabled = true; button.textContent = `Building ${ids.length} × resumes…`;
  try {
    const response = await factoryFetch('/api/resume/factory/bundle', {
      job_ids: ids, limit: ids.length, file_format: $('#factoryFormat').value,
      template: params.template, location_group: params.location_group,
    });
    const filename = await saveFactoryBlob(response, 'SAM_Resume_Factory.zip');
    toast(`${filename} downloaded with ${ids.length} tailored resumes, JDs and the ATS audit sheet.`);
  } catch (error) { toast(error.message, 'error'); }
  finally { button.disabled = false; button.textContent = label; }
}


async function loadPrepAndReferral(id) {
  const prep = $('#factoryPrep'), referral = $('#factoryReferral');
  try {
    const data = await api(`/api/resume/factory/job/${id}/interview-prep`);
    prep.innerHTML = `<ol class="prep-list">${(data.questions || []).map(q => `<li><b>${esc(q.question)}</b><span>${esc(q.evidence)}</span></li>`).join('')}</ol>`;
  } catch (error) { prep.innerHTML = `<small>${esc(error.message)}</small>`; }
  try {
    const data = await api(`/api/resume/factory/job/${id}/referral-note`);
    referral.innerHTML = `<p class="referral-note">${esc(data.note)}</p><small>${esc(data.advice)}</small><button class="btn btn-secondary btn-small" id="copyReferral">Copy note</button>`;
    $('#copyReferral')?.addEventListener('click', async () => {
      try { await navigator.clipboard.writeText(data.note); toast('Referral note copied. Personalise the first line before sending.'); }
      catch { toast('Copy failed — select the text manually.', 'error'); }
    });
  } catch (error) { referral.innerHTML = `<small>${esc(error.message)}</small>`; }
}
async function loadFollowUps() {
  const container = $('#followUpQueue');
  if (!container) return;
  try {
    const data = await api('/api/follow-ups');
    const items = data.items || [];
    if (!items.length) { container.innerHTML = ''; return; }
    container.innerHTML = `<div class="queue-head"><span>FOLLOW-UP QUEUE</span><small>${data.overdue} overdue · ${data.due_today} due today · ${esc(data.rule)}</small></div>
      <div class="queue-items">${items.slice(0, 6).map(item => `<button class="queue-item ${item.state}" data-job="${item.job_id}"><b>${esc(item.title || 'Role')}</b><span>${esc(item.company || '')} · ${esc(item.status)} · ${item.state === 'overdue' ? `${Math.abs(item.days_until)}d overdue` : item.state === 'due' ? 'due today' : `in ${item.days_until}d`}</span></button>`).join('')}</div>`;
    $$('.queue-item').forEach(button => button.addEventListener('click', async () => {
      try {
        await api(`/api/jobs/${button.dataset.job}/follow-up`, {method:'POST', body:JSON.stringify({days: 7})});
        toast('Follow-up logged for 7 business days from today.'); loadFollowUps();
      } catch (error) { toast(error.message, 'error'); }
    }));
  } catch { container.innerHTML = ''; }
}
const INSIGHT_PANELS = {
  funnel: {selector: '#insightFunnel', label: 'APPLICATION FUNNEL'},
  gaps: {selector: '#insightGaps', label: 'GAPS ACROSS YOUR LIVE JDS'},
  reposts: {selector: '#insightReposts', label: 'REPOST / GHOST CHECK'},
  stack: {selector: '#insightStack', label: 'RESUME STACK'},
};
function panelSkeleton(key, message) {
  const panel = INSIGHT_PANELS[key];
  const node = $(panel.selector);
  if (!node) return;
  node.innerHTML = `<span class="insight-label">${panel.label}</span><p class="insight-empty">${esc(message)}</p>`;
}
function panelFailure(key, error) {
  const panel = INSIGHT_PANELS[key];
  const node = $(panel.selector);
  if (!node) return;
  node.innerHTML = `<span class="insight-label">${panel.label}</span>
    <p class="insight-empty">Could not load: ${esc(error.message || String(error))}</p>
    <button class="btn btn-secondary btn-small insight-retry">Retry</button>`;
  node.querySelector('.insight-retry')?.addEventListener('click', ev => {
    ev.currentTarget.disabled = true;
    ev.currentTarget.textContent = 'Retrying…';
    loadInsights();
  });
}
async function loadInsights() {
  // One endpoint failing must never freeze the other three: each panel renders on its own result.
  const jobs = {
    funnel: () => api('/api/insights/funnel'),
    gaps: () => api('/api/insights/gaps'),
    reposts: () => api('/api/insights/reposts'),
    stack: () => api('/api/resume/stack'),
  };
  const results = await Promise.allSettled(Object.keys(jobs).map(key => jobs[key]()));
  const failed = [];
  results.forEach((result, index) => {
    const key = Object.keys(jobs)[index];
    if (result.status === 'rejected') { failed.push(key); panelFailure(key, result.reason); }
  });
  const [funnel, gaps, reposts, stack] = results.map(result => result.status === 'fulfilled' ? result.value : null);
  try {
    if (funnel) $('#insightFunnel').innerHTML = `<span class="insight-label">APPLICATION FUNNEL</span>
      <div class="funnel-row">${Object.entries(funnel.by_status || {}).map(([stage, count]) => `<div><b>${count}</b><small>${esc(stage)}</small></div>`).join('')}</div>
      <p class="insight-note">${funnel.applied ? `${funnel.interview_rate}% of applications reached interview · ${funnel.resume_versions && Object.keys(funnel.resume_versions).length} resume layouts used` : 'Move cards to Applied to start measuring your own funnel.'}</p>`;
  } catch (error) { panelFailure('funnel', error); }
  try {
    if (gaps) $('#insightGaps').innerHTML = `<span class="insight-label">GAPS ACROSS YOUR LIVE JDS</span>
      ${(gaps.gaps || []).length ? `<ul class="insight-list">${gaps.gaps.slice(0, 5).map(g => `<li><b>${esc(g.gap)}</b><span>${g.jobs}/${gaps.scanned_jobs} postings (${g.share}%) · ${esc(g.suggestion.task)}</span></li>`).join('')}</ul>` : `<p class="insight-empty">${gaps.scanned_jobs ? `No gap repeats across the ${gaps.scanned_jobs} postings read in the last ${gaps.days} days.` : 'No live postings in the last 14 days yet — refresh the radar.'}</p>`}`;
  } catch (error) { panelFailure('gaps', error); }
  try {
    if (reposts) $('#insightReposts').innerHTML = `<span class="insight-label">REPOST / GHOST CHECK</span>
      ${(reposts.items || []).length ? `<ul class="insight-list">${reposts.items.slice(0, 4).map(r => `<li><b>${esc(r.title)}</b><span>${esc(r.company)} · listed ${r.count}× on ${r.sources.join(', ')}</span></li>`).join('')}</ul>` : '<p class="insight-empty">No duplicate title + company pairs in the last 30 days.</p>'}`;
  } catch (error) { panelFailure('reposts', error); }
  try {
    if (stack) $('#insightStack').innerHTML = `<span class="insight-label">RESUME STACK</span>
      ${(stack.items || []).length ? `<ul class="insight-list">${stack.items.slice(0, 5).map(a => `<li><b>${esc(a.filename)}</b><span>${esc(a.job_title || '')} · ${esc(a.template)} · ${a.readiness || '—'}% · ${esc(a.file_format.toUpperCase())}</span></li>`).join('')}</ul>` : '<p class="insight-empty">Download a resume and it lands here with its fingerprint.</p>'}`;
  } catch (error) { panelFailure('stack', error); }
  if (failed.length) toast(`Background data: ${failed.join(', ')} did not load. Each panel says why.`, 'error');
}


/* ---------------- Recruiter outreach ---------------- */
function outreachJobOptions() {
  const jobs = state.factoryJobs || [];
  const select = $('#outreachJob');
  const current = select.value;
  select.innerHTML = jobs.length
    ? jobs.map(job => `<option value="${job.id}">${esc(job.title)} · ${esc(job.company || '')}</option>`).join('')
    : '<option value="">No live jobs — refresh the radar first</option>';
  if (current && jobs.some(job => String(job.id) === String(current))) select.value = current;
}
function activeKind() {
  return ($('#outreachKinds .active')?.dataset.kind) || 'application';
}
function setOutreachKind(kind) {
  $$('#outreachKinds button').forEach(button => button.classList.toggle('active', button.dataset.kind === kind));
  const config = (state.outreachSettings?.kinds || []).find(item => item.key === kind);
  if (config) {
    $('#kindHelp').textContent = config.help;
    $('#attachResume').checked = Boolean(config.attachments);
    $('#attachCover').checked = Boolean(config.attachments);
  }
}
async function loadOutreach() {
  try {
    const [settings, log] = await Promise.all([api('/api/outreach/settings'), api('/api/outreach/log')]);
    state.outreachSettings = settings;
    state.outreachContacts = log.contacts || [];
    state.outreachSettings.contacts = state.outreachContacts;
    renderOutreachSettings(settings);
    renderOutreachLog(log);
  } catch (error) {
    $('#deliveryState').textContent = 'Sender unavailable';
  }
  if (!state.factoryJobs?.length) {
    try {
      const data = await factoryFetch('/api/resume/factory/jobs?limit=40');
      state.factoryJobs = data.items || [];
    } catch { /* the picker stays empty and says so */ }
  }
  outreachJobOptions();
  if (!$('#outreachKinds').children.length) {
    const kinds = state.outreachSettings?.kinds || [
      {key:'application', label:'Application', help:'Sending your resume for a posted role.'},
      {key:'referral', label:'Referral request', help:'Asking someone inside the company for a referral.'},
      {key:'follow_up', label:'Follow-up', help:'Following up on an application.'},
      {key:'recruiter_intro', label:'Recruiter intro', help:'A cold note to a recruiter.'},
    ];
    $('#outreachKinds').innerHTML = kinds.map(kind =>
      `<button type="button" data-kind="${kind.key}">${esc(kind.label)}</button>`).join('');
    $$('#outreachKinds button').forEach(button =>
      button.addEventListener('click', () => setOutreachKind(button.dataset.kind)));
    setOutreachKind('application');
  }
  indexFactoryJobs();
  paintRadarBadges();
}
function indexFactoryJobs() {
  const index = {};
  (state.factoryJobs || []).forEach(job => { index[job.id] = job; });
  state.factoryIndex = index;
}
function renderOutreachSettings(settings) {
  const sender = settings.sender || {};
  $('#outreachSender').textContent = sender.email || 'Set SMTP_USER to choose a sender';
  const ready = settings.delivery === 'smtp';
  $('#deliveryState').textContent = ready
    ? `Direct sending ready · ${settings.host}:${settings.port}`
    : 'Gmail link mode · add an App Password to send from the app';
  $('#outreachNote').textContent = ready
    ? 'Send is one click: the app emails the recruiter from your mailbox and logs it.'
    : 'Direct sending is off, so “Send” saves the draft and opens Gmail with everything filled in.';
  const setup = settings.setup || [];
  $('#smtpSetup').innerHTML = `<ol>${setup.map(step => `<li>${esc(step)}</li>`).join('')}</ol>`;
  $('#sendEmail').textContent = ready ? 'Send from my Gmail' : 'Save draft & open Gmail';
}
function renderOutreachLog(data) {
  const counts = data.counts || {};
  $('#outreachCounts').textContent = `${counts.sent || 0} sent · ${counts.drafts || 0} drafts · ${counts.failed || 0} failed`;
  const items = data.items || [];
  $('#outreachLog').innerHTML = items.length
    ? `<div class="log-table">${items.slice(0, 12).map(item => `<div class="log-row">
        <span class="log-status ${esc(item.status)}">${esc(item.status)}</span>
        <b>${esc(item.to_email || 'No recipient')}</b>
        <span class="hide-sm">${esc(item.subject || '')}</span>
        <span class="hide-sm">${esc((item.created_at || '').slice(0, 10))}</span>
      </div>`).join('')}</div>`
    : '<p class="insight-empty">No emails yet. Write the first one above — it will be logged here with its recipient.</p>';
}
function jumpToOutreach(id) {
  const section = $('#outreach');
  if (!section) return;
  section.scrollIntoView({behavior: 'smooth', block: 'start'});
  const select = $('#outreachJob');
  if (select && [...select.options].some(option => Number(option.value) === Number(id))) {
    select.value = String(id);
    generateEmail();
  }
}
function updateEmailLinks() {
  const to = $('#emailTo').value.trim();
  const subject = $('#emailSubject').value.trim();
  const body = $('#emailBody').value;
  const base = 'https://mail.google.com/mail/?view=cm&fs=1';
  $('#openGmail').href = `${base}&to=${encodeURIComponent(to)}&su=${encodeURIComponent(subject)}&body=${encodeURIComponent(body)}`;
  $('#copyEmail').disabled = !body;
  $('#sendEmail').disabled = !body;
  $('#emailMeta').textContent = body ? `${body.trim().split(/\s+/).length} words · ${body.length} characters` : '';
}
async function generateEmail() {
  const jobId = Number($('#outreachJob').value);
  if (!jobId) { toast('Pick a live posting first.', 'error'); return; }
  const button = $('#generateEmail');
  button.disabled = true; button.textContent = 'Writing…';
  try {
    const params = new URLSearchParams({
      job_id: jobId, kind: activeKind(),
      recruiter_name: $('#outreachName').value.trim(),
      recruiter_email: $('#outreachTo').value.trim(),
      attach_resume: $('#attachResume').checked,
      attach_cover: $('#attachCover').checked,
    });
    const draft = await api(`/api/outreach/draft?${params}`);
    state.outreachDraft = draft;
    $('#emailTo').value = draft.to || $('#outreachTo').value.trim();
    $('#emailSubject').value = draft.subject;
    $('#emailBody').value = draft.body;
    renderGuidance(draft);
    updateEmailLinks();
    toast(`Draft ready · ${draft.layout.label} · ${draft.word_count} words`);
  } catch (error) {
    toast(error.message, 'error');
  } finally {
    button.disabled = false; button.textContent = 'Write the email';
  }
}
function renderGuidance(draft) {
  const notes = [];
  (draft.warnings || []).forEach(text => notes.push(`<div>${esc(text)}</div>`));
  if (draft.gate === 'BLOCKED') notes.push('<div>The knockout pre-check is blocked for this posting.</div>');
  if (!(draft.warnings || []).length) {
    notes.push(`<div class="ok">Evidence used: ${esc((draft.evidence_used || []).length)} number${(draft.evidence_used || []).length === 1 ? '' : 's'} from your own work. Attachments: ${esc((draft.attachments || []).join(', ') || 'none')}</div>`);
  }
  $('#emailGuidance').innerHTML = notes.join('');
}
async function sendOutreach(saveOnly = false) {
  const jobId = Number($('#outreachJob').value);
  const body = $('#emailBody').value.trim();
  if (!jobId || !body) { toast('Write the email first.', 'error'); return; }
  const button = saveOnly ? $('#saveDraftEmail') : $('#sendEmail');
  const label = button.textContent;
  button.disabled = true; button.textContent = saveOnly ? 'Saving…' : 'Sending…';
  try {
    const result = await api('/api/outreach/send', {
      method: 'POST',
      body: JSON.stringify({
        job_id: jobId, kind: activeKind(), to: $('#emailTo').value.trim(),
        subject: $('#emailSubject').value.trim(), body,
        recruiter_name: $('#outreachName').value.trim(), recruiter_role: $('#outreachRole').value.trim(),
        attach_resume: $('#attachResume').checked, attach_cover: $('#attachCover').checked,
        mark_applied: !saveOnly, save_only: saveOnly,
      }),
    });
    if (result.sent) {
      toast(`Sent to ${result.to} · attached ${result.attachments.join(', ')}${result.follow_up_on ? ` · follow-up ${result.follow_up_on}` : ''}`);
    } else if (saveOnly) {
      toast('Draft saved. Nothing was sent.');
    } else {
      toast(result.message);
      if (result.gmail_url) window.open(result.gmail_url, '_blank', 'noopener');
    }
    const log = await api('/api/outreach/log');
    renderOutreachLog(log);
    loadFollowUps();
  } catch (error) {
    toast(error.message, 'error');
  } finally {
    button.disabled = false; button.textContent = label;
  }
}

/* ---------------- Cover letters tab ---------------- */
async function loadLetters() {
  const meta = $('#lettersMeta');
  meta.textContent = 'Writing letters for the current radar jobs…';
  const slowNotice = setTimeout(() => { meta.textContent = 'Still writing letters — this can take a minute on the free server…'; }, 12000);
  try {
    const data = await api('/api/cover-letters?limit=12');
    clearTimeout(slowNotice);
    state.letters = data.items || [];
    $('#lettersNote').innerHTML = `<i class="signal-dot"></i> ${esc((data.note || '').slice(0, 76))}…`;
    meta.textContent = `${data.count} letters from live postings · every letter is a separate draft`;
    renderLetters();
  } catch (error) {
    clearTimeout(slowNotice);
    meta.textContent = 'Cover letters could not load: ' + error.message;
    $('#letterGrid').innerHTML = `<div class="letter-card"><h3>No letters yet</h3>
      <p class="company-name">${esc(error.message)}</p>
      <button class="btn btn-secondary btn-small" id="lettersRetry">Try again</button></div>`;
    $('#lettersRetry')?.addEventListener('click', loadLetters);
  }
}
function renderLetters() {
  const items = state.letters || [];
  const grid = $('#letterGrid');
  if (!items.length) { grid.innerHTML = `<div class="letter-card"><h3>No live postings</h3><p class="company-name">The letters come from the live radar. Refresh the radar first.</p></div>`; return; }
  grid.innerHTML = items.map(item => {
    if (item.error) {
      return `<article class="letter-card"><header><div><h3>${esc(item.title || 'Role')}</h3><p class="company-name">${esc(item.company || '')}</p></div></header><p class="company-name">Skipped: ${esc(item.error)}</p></article>`;
    }
    return `<article class="letter-card" data-job="${item.job_id}">
      <header><div><h3>${esc(item.title || 'Role')}</h3><p class="company-name">${esc(item.company || '')} · ${esc(item.location || '')}</p></div><span class="letter-badge">${esc(item.layout)}</span></header>
      <p class="company-name">Written for: ${esc((item.requirements || []).join(', ') || 'the posting\'s own wording')}</p>
      <div class="letter-preview">${esc(item.text)}</div>
      <div class="letter-actions">
        <button class="btn btn-primary btn-small letter-pdf" data-job="${item.job_id}">PDF</button>
        <button class="btn btn-secondary btn-small letter-docx" data-job="${item.job_id}">DOCX</button>
        <a class="btn btn-secondary btn-small" href="/api/cover-letters/${item.job_id}/text" download>TXT</a>
        <button class="btn btn-secondary btn-small letter-copy" data-job="${item.job_id}">Copy</button>
        <button class="btn btn-ghost btn-small letter-email" data-job="${item.job_id}">✉ Email this</button>
      </div>
      <p class="company-name">${item.words} words · ${esc(item.family_label || item.family || '')} · readiness ${item.readiness || '—'}%</p>
      <p class="company-name letter-review">${(item.review || []).length ? 'Needs a look: ' + esc((item.review || []).join('; ')) : 'Checked: no clichés · quantified proof · mapped to this posting'}</p>
    </article>`;
  }).join('');
  $$('.letter-pdf').forEach(button => button.addEventListener('click', () => downloadLetter(Number(button.dataset.job), 'pdf', button)));
  $$('.letter-docx').forEach(button => button.addEventListener('click', () => downloadLetter(Number(button.dataset.job), 'docx', button)));
  $$('.letter-copy').forEach(button => button.addEventListener('click', async () => {
    const item = (state.letters || []).find(letter => letter.job_id === Number(button.dataset.job));
    try { await navigator.clipboard.writeText(item.text); toast('Cover letter copied — paste it into the portal field.'); }
    catch { toast('Copy failed — select the text manually.', 'error'); }
  }));
  $$('.letter-email').forEach(button => button.addEventListener('click', () => jumpToOutreach(Number(button.dataset.job))));
}
async function downloadLetter(jobId, format, button) {
  const label = button.textContent;
  button.disabled = true; button.textContent = '…';
  try {
    const response = await factoryFetch('/api/resume/factory/download', {
      job_id: jobId, file_format: format, template: 'auto', document: 'cover_letter',
    });
    if (!response.ok) throw new Error((await response.json().catch(() => ({}))).detail || 'Download failed');
    const blob = await response.blob();
    const name = `Soumyadip_Sarkar_Cover_Letter.${format}`;
    const link = document.createElement('a');
    link.href = URL.createObjectURL(blob); link.download = name; link.click();
    URL.revokeObjectURL(link.href);
    toast(`${name} downloaded.`);
  } catch (error) { toast(error.message, 'error'); }
  finally { button.disabled = false; button.textContent = label; }
}

/* ---------------- Daily automation ---------------- */
async function loadAutomation() {
  try {
    const data = await api('/api/outreach/automation');
    renderAutomation(data);
  } catch (error) {
    $('#automationStatus').innerHTML = `<span class="insight-empty">Automation unavailable: ${esc(error.message)}</span>`;
  }
}
function renderAutomation(data) {
  const settings = data.settings || {};
  $('#autoEnabled').checked = Boolean(settings.auto_enabled);
  $('#autoCap').value = settings.daily_cap ?? 20;
  $('#autoStart').value = settings.window_start || '09:30';
  $('#autoEnd').value = settings.window_end || '19:00';
  $('#autoGap').value = settings.gap_seconds ?? 120;
  $('#autoScore').value = settings.min_score ?? 55;
  const delivery = data.configured ? '<span class="pill ready">SMTP ready</span>' : '<span class="pill paused">Gmail link mode</span>';
  const paused = settings.auto_enabled ? '' : '<span class="pill paused">Paused</span>';
  const windowState = data.in_window ? '<span class="pill ready">inside window</span>' : '<span class="pill off">outside window</span>';
  $('#automationStatus').innerHTML = `<b>${data.sent_today}/${data.cap}</b> sent today · <b>${data.queue_size}</b> queued ·
    window ${esc(data.window)} ${windowState} ${delivery} ${paused}
    <span class="insight-empty">${esc(data.note || '')}</span>`;
  $('#automationQueue').innerHTML = (data.queue || []).slice(0, 8).map(item =>
    `<div class="auto-queue-row"><b>${esc(item.title || '')}</b><span>${esc(item.company || '')} · ${esc(item.to || '')}</span><em>${item.score || 0}%</em></div>`
  ).join('') || '<p class="insight-empty">No posting has a recruiter address saved yet, so the queue is empty. Add one with ✉ Email → Recruiter email.</p>';
  $('#automationReport').innerHTML = (data.runs || []).slice(0, 4).map(run => {
    const entries = (run.report && run.report.entries) || [];
    const detail = entries.slice(0, 3).map(entry =>
      `<span class="${entry.status === 'sent' ? 'ok' : entry.status === 'failed' ? 'fail' : 'skip'}">${esc(entry.title || '')}: ${esc(entry.status)}${entry.why ? ' — ' + esc(entry.why) : ''}</span>`).join(' · ');
    return `<div class="auto-report-row"><span>${esc(run.run_on || '')}</span><span>${run.sent} sent · ${run.skipped} skipped · ${run.failed} failed ${detail ? ' — ' + detail : ''}</span><span>${esc(run.reason || '')}</span></div>`;
  }).join('') || '<p class="insight-empty">No batch has run yet. “Preview today’s batch” shows exactly what would go out without sending.</p>';
}
async function saveAutomation() {
  try {
    const data = await api('/api/outreach/automation', {method: 'POST', body: JSON.stringify({
      auto_enabled: $('#autoEnabled').checked,
      daily_cap: Number($('#autoCap').value) || 20,
      window_start: $('#autoStart').value || '09:30',
      window_end: $('#autoEnd').value || '19:00',
      gap_seconds: Number($('#autoGap').value) || 0,
      min_score: Number($('#autoScore').value) || 0,
    })});
    renderAutomation({...data.status, runs: []});
    toast('Automation settings saved.');
    loadAutomation();
  } catch (error) { toast(error.message, 'error'); }
}
async function runAutomation(dryRun) {
  const button = dryRun ? $('#autoDryRun') : $('#autoSendNow');
  const label = button.textContent;
  if (!dryRun && !confirm('Send today’s batch now to the saved recruiter addresses? Each posting gets one email, ever.')) return;
  button.disabled = true; button.textContent = dryRun ? 'Checking…' : 'Sending…';
  try {
    const result = await api('/api/outreach/run-daily', {method: 'POST', body: JSON.stringify({dry_run: dryRun})});
    toast(result.message);
    if (result.entries) {
      $('#automationReport').innerHTML = result.entries.map(entry =>
        `<div class="auto-report-row"><span>${esc(entry.status)}</span><span>${esc(entry.title || '')}${entry.why ? ' — ' + esc(entry.why) : ''}${entry.subject ? ' — ' + esc(entry.subject) : ''}</span><span>${esc(entry.to || '')}</span></div>`).join('');
    }
    loadAutomation();
    loadOutreach();
    loadFollowUps();
  } catch (error) { toast(error.message, 'error'); }
  finally { button.disabled = false; button.textContent = label; }
}

/* ---------------- Interviews ---------------- */
async function loadInterviews() {
  try {
    const data = await api('/api/interviews');
    state.interviews = data.items || [];
    const counts = data.counts || {};
    $('#interviewCounts').textContent = `${counts.upcoming} upcoming · ${counts.confirmed} confirmed`;
    const next = (data.upcoming || [])[0];
    $('#interviewNext').textContent = next ? `Next: ${next.local_label}` : 'Nothing scheduled';
    renderInterviews(data);
  } catch (error) {
    $('#interviewList').innerHTML = `<p class="insight-empty">Interviews unavailable: ${esc(error.message)}</p>`;
  }
  interviewJobOptions();
  try {
    const slots = await api('/api/interviews/slots?count=3');
    state.interviewSlots = slots.slots || [];
    renderSlotStrip(state.interviewSlots);
  } catch { /* suggestions are optional */ }
}
function interviewJobOptions() {
  const select = $('#interviewJob');
  if (!select) return;
  const jobs = state.factoryJobs || [];
  const current = select.value;
  select.innerHTML = '<option value="">Pick a live posting</option>' + jobs.map(job =>
    `<option value="${job.id}">${esc(job.title)} · ${esc(job.company || '')}</option>`).join('');
  if (current) select.value = current;
}
function renderSlotStrip(slots) {
  $('#slotStrip').innerHTML = (slots || []).map(slot =>
    `<button type="button" data-iso="${esc(slot.iso)}">${esc(slot.label)}</button>`).join('');
  $$('#slotStrip button').forEach(button => button.addEventListener('click', () => {
    $$('#slotStrip button').forEach(other => other.classList.remove('active'));
    button.classList.add('active');
    $('#interviewWhen').value = button.dataset.iso.slice(0, 16);
  }));
}
function renderInterviews(data) {
  const items = data.items || [];
  const box = $('#interviewList');
  if (!items.length) {
    box.innerHTML = '<p class="insight-empty">No interviews yet. Paste a recruiter reply on the left to add the first round.</p>';
    return;
  }
  box.innerHTML = `<div class="interview-list">` + items.map(item => `
    <article class="interview-card ${esc(item.state)}">
      <header><h4>${esc(item.title || 'Interview')}</h4><span class="status-pill ${esc(item.status)}">${esc(item.status)}</span></header>
      <div class="when">${esc(item.local_label)}</div>
      <div class="meta"><span>${esc(item.company || '')}</span><span>${esc(item.mode || '')}</span>${item.interviewer ? `<span>${esc(item.interviewer)}</span>` : ''}${item.hours_until !== null ? `<span>in ${item.hours_until}h</span>` : ''}</div>
      <div class="actions">
        <a class="btn btn-secondary btn-small" href="${item.ics_url}">Calendar (.ics)</a>
        ${item.prep_url ? `<button class="btn btn-secondary btn-small interview-prep" data-job="${item.job_id}">Prep sheet</button>` : ''}
        <button class="btn btn-secondary btn-small interview-reply" data-id="${item.id}" data-job="${item.job_id || ''}">Confirmation email</button>
        <button class="btn btn-ghost btn-small interview-confirm" data-id="${item.id}">${item.status === 'Confirmed' ? 'Mark completed' : 'Confirm'}</button>
        <button class="btn btn-ghost btn-small interview-delete" data-id="${item.id}">Remove</button>
      </div>
    </article>`).join('') + '</div>';
  $$('.interview-prep').forEach(button => button.addEventListener('click', () => {
    document.querySelector('#factory').scrollIntoView({behavior: 'smooth'});
    previewFactoryJob(Number(button.dataset.job));
  }));
  $$('.interview-reply').forEach(button => button.addEventListener('click', () => interviewReply(Number(button.dataset.id), Number(button.dataset.job) || null)));
  $$('.interview-confirm').forEach(button => button.addEventListener('click', async () => {
    const item = (state.interviews || []).find(record => record.id === Number(button.dataset.id));
    const status = item && item.status === 'Confirmed' ? 'Completed' : 'Confirmed';
    try { await api(`/api/interviews/${button.dataset.id}`, {method: 'PATCH', body: JSON.stringify({status})}); toast(`Marked ${status}.`); loadInterviews(); }
    catch (error) { toast(error.message, 'error'); }
  }));
  $$('.interview-delete').forEach(button => button.addEventListener('click', async () => {
    if (!confirm('Remove this interview from the tracker? The calendar file you already sent stays valid.')) return;
    try { await api(`/api/interviews/${button.dataset.id}`, {method: 'DELETE'}); toast('Removed.'); loadInterviews(); }
    catch (error) { toast(error.message, 'error'); }
  }));
}
async function parseInterviewReply() {
  const text = $('#replyText').value.trim();
  if (!text) { toast('Paste the recruiter’s reply first.', 'error'); return; }
  try {
    const data = await api('/api/interviews/parse-reply', {method: 'POST', body: JSON.stringify({text})});
    if ((data.proposed || []).length) {
      $('#interviewWhen').value = data.proposed[0].iso.slice(0, 16);
      toast(`Found: ${data.proposed[0].label}`);
    } else {
      toast('No date or time found — pick one of the suggested slots.');
    }
    if ((data.suggestions || []).length) { state.interviewSlots = data.suggestions; renderSlotStrip(data.suggestions); }
    $('#interviewHint').textContent = data.advice;
  } catch (error) { toast(error.message, 'error'); }
}
async function createInterview() {
  const jobId = Number($('#interviewJob').value) || null;
  const when = $('#interviewWhen').value;
  if (!when) { toast('Pick a slot or a time first.', 'error'); return; }
  try {
    const record = await api('/api/interviews', {method: 'POST', body: JSON.stringify({
      job_id: jobId, scheduled_for: new Date(when).toISOString(),
      mode: $('#interviewMode').value, meeting_link: $('#interviewLink').value.trim(),
      interviewer: $('#interviewerName').value.trim(), status: $('#interviewStatus').value,
    })});
    toast(`Added: ${record.local_label}`);
    $('#replyText').value = ''; $('#interviewWhen').value = '';
    loadInterviews();
  } catch (error) { toast(error.message, 'error'); }
}
async function interviewReply(interviewId, jobId) {
  if (!jobId) { toast('This interview is not linked to a live posting, so there is no draft to ground.', 'error'); return; }
  try {
    const draft = await api(`/api/jobs/${jobId}/interview-invite`, {
      method: 'POST', body: JSON.stringify({interview_id: interviewId, mode: $('#interviewMode').value}),
    });
    $('#emailTo').value = draft.to || '';
    $('#emailSubject').value = draft.subject;
    $('#emailBody').value = draft.body;
    updateEmailLinks();
    document.querySelector('#outreach').scrollIntoView({behavior: 'smooth'});
    toast('Confirmation email drafted below — review, then send.');
  } catch (error) { toast(error.message, 'error'); }
}

/* ---------------- AI desk: assistant, leads, replies ---------------- */
const DESK_STORAGE = 'samDeskChat';

function deskHistoryArray() {
  try { return JSON.parse(localStorage.getItem(DESK_STORAGE) || '[]'); } catch (error) { return []; }
}
function saveDeskHistory(list) {
  try { localStorage.setItem(DESK_STORAGE, JSON.stringify(list.slice(-24))); } catch (error) { /* private mode */ }
}
function pushDeskTurn(role, text) {
  const list = deskHistoryArray();
  list.push({role, text: String(text || '').slice(0, 4000)});
  saveDeskHistory(list);
}
function formatAnswer(text) {
  return esc(String(text || ''))
    .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
    .replace(/`([^`]+)`/g, '<code>$1</code>')
    .replace(/\[([ERLJI])(\d+)\]/g, '<span class="cite-inline">[$1$2]</span>')
    .replace(/^[·•\-]\s?/gm, '<span class="dash-bullet">·</span> ')
    .replace(/\n{2,}/g, '<br><br>')
    .replace(/\n/g, '<br>');
}
function deskMeta(result) {
  if (result.used_llm) {
    const seconds = result.latency_ms ? `${(result.latency_ms / 1000).toFixed(1)}s` : 'live';
    return `${result.model || result.engine} · ${seconds}${result.cached ? ' · cached' : ''}`;
  }
  return 'built-in engine';
}
function appendAssistant(who, text, options = {}) {
  const log = $('#assistantLog');
  const item = document.createElement('div');
  item.className = `assistant-msg ${who}`;
  const cites = (options.citations || []).length
    ? `<div class="assistant-cites">${options.citations.slice(0, 6).map(cite =>
        `<span title="${esc(String(cite.label || ''))}">${esc(cite.type)} #${esc(String(cite.id))}${cite.label ? ' · ' + esc(String(cite.label).slice(0, 30)) : ''}</span>`).join('')}</div>`
    : '';
  const note = options.note ? `<small class="msg-note">${esc(options.note)}</small>` : '';
  if (who === 'user') {
    item.innerHTML = `<b>You</b><div class="msg-body">${formatAnswer(text)}</div>`;
  } else {
    item.innerHTML = `<b>AI desk${options.meta ? ` <span class="msg-engine">${esc(options.meta)}</span>` : ''}</b>
      <div class="msg-body">${formatAnswer(text)}</div>${cites}${note}
      <div class="msg-actions"><button type="button" class="msg-copy">Copy</button></div>`;
    item.querySelector('.msg-copy')?.addEventListener('click', async () => {
      try { await navigator.clipboard.writeText(text); toast('Answer copied.'); }
      catch (error) { toast('Copy blocked by the browser.', 'error'); }
    });
  }
  log.appendChild(item);
  log.scrollTop = log.scrollHeight;
  return item;
}
function setDeskChips(list, prefix = '') {
  const chips = (list || []).slice(0, 6);
  $('#assistantChips').innerHTML = chips.map(question =>
    `<button type="button" data-q="${esc(question)}">${esc(question)}</button>`).join('');
  $$('#assistantChips button').forEach(button => button.addEventListener('click', () => {
    $('#assistantAsk').value = button.dataset.q; askAssistant();
  }));
}
function restoreDeskChat() {
  if (state.deskRestored) return;
  state.deskRestored = true;
  const saved = deskHistoryArray();
  if (!saved.length) return;
  $('#assistantLog').innerHTML = '';
  saved.slice(-12).forEach(turn => appendAssistant(turn.role === 'user' ? 'user' : 'bot', turn.text,
    turn.role === 'user' ? {} : {meta: 'earlier'}));
}
async function loadDesk() {
  try {
    const [status, leads, replies] = await Promise.all([
      api('/api/assistant'), api('/api/leads'), api('/api/replies'),
    ]);
    state.deskStatus = status;
    const ready = status.llm_ready;
    $('#deskEngine').textContent = ready ? `${status.provider} · ${status.model}` : 'Built-in engine';
    $('#deskEngineNote').textContent = ready
      ? `Grounded answers, ${status.mode === 'builtin' ? 'model paused by ASSISTANT_MODE' : 'records only'}`
      : 'No key set — deterministic answers';
    $('#assistantNote').textContent = ready
      ? `Answers come from ${status.model}, using only your rows. Ask anything — including follow-ups.`
      : 'Built-in engine: deterministic answers from your records. Add GEMINI_API_KEY in the host environment for free-form answers.';
    const stats = status.stats || {};
    $('#deskStats').textContent = ready
      ? `${stats.calls || 0} model call(s) this session · ${stats.fallbacks || 0} fallback(s)${stats.last_error ? ` · last error: ${stats.last_error}` : ''}`
      : '';
    const totals = status.totals || {};
    $('#deskTotals').textContent = `${totals.sent_all_time || 0} sent · ${totals.replies || 0} replies · ${totals.leads_total || 0} leads`;
    setDeskChips(status.suggestions || []);
    restoreDeskChat();
    loadSending();
    renderLeads(leads);
    renderReplies(replies);
  } catch (error) {
    $('#deskEngine').textContent = 'Unavailable';
    $('#assistantNote').textContent = error.message;
  }
}
async function askQuestion(question) {
  const text = String(question || '').trim();
  if (!text) return;
  const history = deskHistoryArray().slice(-8);
  appendAssistant('user', text);
  pushDeskTurn('user', text);
  $('#assistantAsk').value = '';
  const button = $('#assistantSend');
  button.disabled = true; button.textContent = '…';
  const thinking = appendAssistant('bot', 'Reading your records…', {meta: 'thinking'});
  try {
    const result = await api('/api/assistant', {method: 'POST',
      body: JSON.stringify({question: text, use_llm: true, history})});
    thinking.remove();
    appendAssistant('bot', result.answer, {citations: result.citations, meta: deskMeta(result),
      note: result.note && result.note.startsWith('Model call failed') ? result.note : ''});
    pushDeskTurn('bot', result.answer);
    if ((result.followups || []).length) setDeskChips(result.followups);
    if (result.note) $('#assistantNote').textContent = result.note;
    if (result.used_llm) loadDeskStatusSoon();
  } catch (error) {
    thinking.remove();
    appendAssistant('bot', `I could not answer that: ${error.message}`);
  } finally {
    button.disabled = false; button.textContent = 'Ask';
    const log = $('#assistantLog');
    log.scrollTop = log.scrollHeight;
  }
}
function askAssistant() { askQuestion($('#assistantAsk').value); }
let deskStatusTimer = null;
function loadDeskStatusSoon() {
  clearTimeout(deskStatusTimer);
  deskStatusTimer = setTimeout(() => loadDesk(), 800);
}
async function testAssistantKey() {
  const button = $('#testKey');
  const label = button.textContent;
  button.disabled = true; button.textContent = 'Testing…';
  try {
    const result = await api('/api/assistant/check', {method: 'POST'});
    if (result.ok) toast(`Key works — ${result.provider} · ${result.model} · ${result.latency_ms} ms.`);
    else toast(`Key check failed: ${result.error}`, 'error');
    loadDesk();
  } catch (error) { toast(error.message, 'error'); }
  finally { button.disabled = false; button.textContent = label; }
}
function newDeskChat() {
  saveDeskHistory([]);
  $('#assistantLog').innerHTML = '';
  appendAssistant('bot', 'Fresh chat. Ask what went out, what came back, which addresses were found, or what to do next.');
  if (state.deskStatus) setDeskChips(state.deskStatus.suggestions || []);
}

async function loadSending() {
  try {
    const data = await api('/api/outreach/diagnostics');
    state.sending = data;
    const blocking = (data.blockers || []).filter(item => item.blocking);
    $('#sendState').textContent = !blocking.length ? 'Ready to send'
      : `${blocking.length} blocker${blocking.length > 1 ? 's' : ''}`;
    const pct = data.cap ? Math.min(100, Math.round((data.sent_today / data.cap) * 100)) : 0;
    $('#sendMeterFill').style.width = `${pct}%`;
    $('#sendMeterText').textContent =
      `${data.sent_today} of ${data.cap} sent today · ${data.remaining_today} left · ${data.queue_size} queued`;
    const discovery = data.last_discovery_at
      ? `discovery read ${data.last_discovery_scanned} posting(s), found ${data.last_discovery_found}`
      : 'discovery has not run yet';
    $('#sendMetaLine').innerHTML = [
      `<span>${data.configured ? 'SMTP ready' : 'SMTP missing'}</span>`,
      `<span>${data.in_window ? 'inside window' : 'outside window'}</span>`,
      `<span>${esc(data.window)}</span>`,
      `<span>${data.auto_enabled ? 'automation on' : 'automation off'}</span>`,
      `<span>${esc(discovery)}</span>`,
      `<span>${data.scheduler_started ? 'in-app loop running' : 'in-app loop idle'}</span>`,
    ].join('');
    $('#sendBlockers').innerHTML = (data.blockers || []).map(item => `
      <li class="${item.blocking ? 'blocking' : 'soft'}"><b>${esc(item.message)}</b><span>${esc(item.fix)}</span></li>`).join('')
      || `<li class="soft"><b>Nothing is blocking today’s batch.</b><span>The tick sends inside the window, capped at 20 a day.</span></li>`;
    const tick = data.last_tick_at ? new Date(data.last_tick_at).toLocaleString() : 'never on this deployment';
    const lastRun = data.last_run;
    const source = data.last_tick_source ? ` (via ${data.last_tick_source})` : '';
    $('#sendTickNote').textContent = lastRun
      ? `Last batch ${lastRun.run_on || ''}: ${lastRun.sent} sent, ${lastRun.skipped} skipped, ${lastRun.failed} failed. Last tick ${tick}${source}.`
      : `No batch has run yet on this deployment. Last tick ${tick}${source}.`;
  } catch (error) {
    $('#sendState').textContent = 'Unavailable';
    $('#sendTickNote').textContent = error.message;
  }
}
async function sendBatch(dryRun) {
  const button = dryRun ? $('#sendDry') : $('#sendNow');
  const label = button.textContent;
  button.disabled = true; button.textContent = dryRun ? 'Checking…' : 'Sending…';
  try {
    const result = await api(`/api/outreach/send-now?per_run=4&dry_run=${dryRun ? 'true' : 'false'}`, {method: 'POST'});
    toast(result.message || 'Tick finished.');
    await loadSending(); loadAutomation(); loadDesk();
  } catch (error) { toast(error.message, 'error'); }
  finally { button.disabled = false; button.textContent = label; }
}
function renderLeads(data) {
  const counts = data.counts || {};
  $('#leadCounts').textContent = `${counts.total || 0} found · ${counts.approved || 0} approved · ${counts.pending || 0} pending`;
  $('#leadPolicy').textContent = data.policy || '';
  const items = data.items || [];
  $('#leadList').innerHTML = items.length ? items.slice(0, 14).map(lead => `
    <article class="lead-row">
      <header><b>${esc(lead.email)}</b><span class="cat-pill ${lead.status === 'approved' ? 'interview' : lead.status === 'rejected' ? 'rejection' : 'question'}">${esc(lead.status)}</span></header>
      <div class="meta"><span>${esc(lead.job_company || lead.company || '')}</span><span>score ${lead.score}</span><span>${esc(lead.source_kind || '')}</span>${lead.job_title ? `<span>${esc(lead.job_title)}</span>` : ''}</div>
      ${lead.evidence ? `<div class="evidence">“${esc(lead.evidence.slice(0, 180))}”</div>` : ''}
      <div class="actions">
        ${lead.status !== 'approved' ? `<button class="btn btn-primary btn-small lead-approve" data-id="${lead.id}">Approve</button>` : ''}
        ${lead.status !== 'rejected' ? `<button class="btn btn-ghost btn-small lead-reject" data-id="${lead.id}">Reject</button>` : ''}
        <button class="btn btn-ghost btn-small lead-ask" data-id="${lead.id}">Ask about this</button>
        ${lead.source_url ? `<a class="btn btn-ghost btn-small" href="${safeUrl(lead.source_url)}" target="_blank" rel="noopener">Source ↗</a>` : ''}
      </div>
    </article>`).join('') : '<p class="insight-empty">No leads yet — press “Find addresses”. It reads only addresses a posting publishes.</p>';
  $$('.lead-approve').forEach(button => button.addEventListener('click', () => decideLead(Number(button.dataset.id), true)));
  $$('.lead-reject').forEach(button => button.addEventListener('click', () => decideLead(Number(button.dataset.id), false)));
  $$('.lead-ask').forEach(button => button.addEventListener('click', () => {
    const lead = (state.leads || []).find(item => item.id === Number(button.dataset.id));
    if (!lead) return;
    askQuestion(`Why is ${lead.email} on my desk, and should I use it for ${lead.job_company || lead.company || 'this posting'}?`);
  }));
  state.leads = items;
}
async function decideLead(id, approved) {
  try {
    await api(`/api/leads/${id}`, {method: 'POST', body: JSON.stringify({approved})});
    toast(approved ? 'Approved — the address is now the posting’s contact and joins the batch.' : 'Rejected.');
    loadDesk(); loadAutomation();
  } catch (error) { toast(error.message, 'error'); }
}
async function discoverLeads(includePages) {
  const button = includePages ? $('#discoverLeadsPages') : $('#discoverLeads');
  const label = button.textContent;
  button.disabled = true; button.textContent = 'Reading postings…';
  try {
    const result = await api('/api/leads/discover', {method: 'POST',
      body: JSON.stringify({limit_jobs: 25, fetch_pages: includePages, auto_approve: true})});
    toast(result.message);
    await loadDesk(); loadAutomation();
  } catch (error) { toast(error.message, 'error'); }
  finally { button.disabled = false; button.textContent = label; }
}
function renderReplies(data) {
  const counts = data.counts || {};
  $('#replyCounts').textContent = `${counts.total || 0} replies · ${counts.needs_reply || 0} need you`;
  const settings = data.settings || {};
  $('#mailboxMode').textContent = settings.configured
    ? `Read-only ${settings.host} · ${settings.mode}`
    : 'Needs SMTP_USER + SMTP_PASSWORD for IMAP';
  const items = data.items || [];
  state.replies = items;
  $('#replyList').innerHTML = items.length ? items.slice(0, 12).map(reply => `
    <article class="reply-row">
      <header><b>${esc(reply.from_name || reply.from_email)}</b><span class="cat-pill ${esc(reply.category)}">${esc(reply.category_label || reply.category)}</span></header>
      <div class="meta"><span>${esc(reply.subject || '')}</span>${reply.job_company ? `<span>${esc(reply.job_company)}</span>` : ''}<span>${esc((reply.received_at || '').slice(0, 10))}</span>${reply.needs_reply && !reply.handled ? '<span>needs reply</span>' : ''}</div>
      <div class="snippet">${esc(reply.snippet || '')}</div>
      <div class="actions">
        <button class="btn btn-primary btn-small reply-draft" data-id="${reply.id}">Draft the reply</button>
        <button class="btn btn-ghost btn-small reply-ask" data-id="${reply.id}">Ask about this</button>
        ${reply.category === 'interview' ? `<button class="btn btn-secondary btn-small reply-interview" data-id="${reply.id}">Book a slot</button>` : ''}
        <button class="btn btn-ghost btn-small reply-handled" data-id="${reply.id}">${reply.handled ? 'Mark unhandled' : 'Mark handled'}</button>
      </div>
    </article>`).join('') : '<p class="insight-empty">No replies yet. “Sync inbox” reads your mailbox read-only — nothing is marked read or deleted.</p>';
  $$('.reply-draft').forEach(button => button.addEventListener('click', () => draftReply(Number(button.dataset.id))));
  $$('.reply-ask').forEach(button => button.addEventListener('click', () => {
    const reply = (state.replies || []).find(item => item.id === Number(button.dataset.id));
    if (!reply) return;
    askQuestion(`What did ${reply.from_name || reply.from_email} ask me, and how should I answer?`);
  }));
  $$('.reply-interview').forEach(button => button.addEventListener('click', () => {
    const reply = (state.replies || []).find(item => item.id === Number(button.dataset.id));
    if (!reply) return;
    $('#replyText').value = `${reply.subject}\n\n${reply.snippet}`;
    document.querySelector('#interviews').scrollIntoView({behavior: 'smooth'});
    toast('Pasted into the interview planner — press “Find the time”.');
  }));
  $$('.reply-handled').forEach(button => button.addEventListener('click', async () => {
    try { await api(`/api/replies/${button.dataset.id}/handled`, {method: 'POST'}); loadDesk(); }
    catch (error) { toast(error.message, 'error'); }
  }));
}
async function draftReply(id) {
  try {
    const draft = await api(`/api/replies/${id}/draft`, {method: 'POST'});
    $('#emailTo').value = draft.to || '';
    $('#emailSubject').value = draft.subject;
    $('#emailBody').value = draft.body;
    updateEmailLinks();
    document.querySelector('#outreach').scrollIntoView({behavior: 'smooth'});
    toast(`Reply drafted (${draft.category_label}) — review it before sending.`);
  } catch (error) { toast(error.message, 'error'); }
}
async function syncMailbox() {
  const button = $('#syncMailbox');
  const label = button.textContent;
  button.disabled = true; button.textContent = 'Syncing…';
  try {
    const result = await api('/api/mailbox/sync', {method: 'POST', body: JSON.stringify({days: 21})});
    toast(result.message + ` ${result.stored} new reply(s).`);
    await loadDesk();
  } catch (error) { toast(error.message, 'error'); }
  finally { button.disabled = false; button.textContent = label; }
}

async function runATS() {
  const job_description = $('#atsText').value.trim(), job_title = $('#atsTitle').value.trim() || 'Target role';
  if (job_description.length < 30) return toast('Paste at least 30 characters from a real job description.', 'error');
  const button = $('#runAts'); button.disabled = true; button.textContent = 'Analyzing…';
  try {
    const r = await api('/api/ats_match', {method:'POST', body:JSON.stringify({job_description, job_title})});
    $('#atsResult').hidden = false; $('#atsResult').innerHTML = `<div class="ats-score"><strong>${r.score}%</strong><div><b>JD-specific profile comparison</b><p>Analysis ${esc(r.analysis_id)} · ${r.required_detected.length} skill groups detected</p></div></div>${r.eligibility_warning ? `<p class="ats-warning">${esc(r.eligibility_warning)}</p>` : ''}<div class="ats-breakdown"><span>Skills <b>${r.breakdown.skill_coverage}%</b></span><span>Role <b>${r.breakdown.role_alignment}%</b></span><span>Experience <b>${r.breakdown.experience_alignment}%</b></span></div><p class="ats-method">${esc(r.formula || '')} · ${esc(r.scoring_version || 'profile-JD scoring')}${r.required_years != null ? ` · JD minimum detected: ${Number(r.required_years)} year(s)` : ' · no explicit experience minimum detected'}</p><h4>MATCHED WITH PROFILE EVIDENCE</h4><div class="chip-list">${r.matched.map(x=>`<span class="match">${esc(x)}</span>`).join('') || '<span>None detected</span>'}</div>${r.partial.length ? `<h4>PARTIAL EVIDENCE</h4><div class="chip-list">${r.partial.map(x=>`<span>${esc(x)}</span>`).join('')}</div>` : ''}<h4>GAPS / NOT STATED IN PROFILE</h4><div class="chip-list">${r.missing.map(x=>`<span class="missing">${esc(x)}</span>`).join('') || '<span>No detected taxonomy gaps</span>'}</div><h4>TRUTH-SAFE BULLET STARTERS</h4><ul>${r.tailored_bullets.map(x=>`<li>${esc(x)}</li>`).join('')}</ul><p class="disclaimer">${esc(r.disclaimer)}</p>`;
  } catch (e) { toast(e.message,'error'); }
  finally { button.disabled = false; button.textContent = 'Analyze description'; }
}

function toggleJarvis(force) {
  const panel = $('#jarvisPanel');
  const open = typeof force === 'boolean' ? force : !panel.classList.contains('open');
  panel.classList.toggle('open', open); panel.setAttribute('aria-hidden', String(!open)); $('#jarvisFab').setAttribute('aria-expanded', String(open));
  if (open) setTimeout(() => $('#jarvisText').focus(), 100);
}
function jarvisMessage(text, type = 'assistant', jobs = []) {
  const node = document.createElement('div'); node.className = `jarvis-message ${type}`;
  node.innerHTML = `<span>${esc(text)}</span>${jobs.slice(0,5).map(job => `<div class="jarvis-job"><a href="${safeUrl(job.url)}" target="_blank" rel="noopener">Apply ↗</a><b>${esc(job.title)}</b><span>${esc(job.company || '')} · ${esc(job.location_group || job.location || '')}</span>${job.transition_reason ? `<small>${esc(job.transition_reason)}</small>` : ''}</div>`).join('')}`;
  $('#jarvisMessages').append(node); $('#jarvisMessages').scrollTop = $('#jarvisMessages').scrollHeight; return node;
}
function speakJarvis(text) {
  if (!('speechSynthesis' in window)) return;
  speechSynthesis.cancel(); const utterance = new SpeechSynthesisUtterance(text); utterance.lang = 'en-IN'; utterance.rate = 1; speechSynthesis.speak(utterance);
}
async function trackJarvisJobs(jobs, button) {
  if (!jobs.length) return;
  button.disabled = true; button.textContent = 'Saving…'; let saved = 0;
  for (const job of jobs) {
    try {
      await api('/api/jobs', {method:'POST', body:JSON.stringify({title:job.title,company:job.company,location:job.location || '',portal:job.source || 'Direct',url:job.url,status:'Interested',notes:'Added by Jarvis after user confirmation.',live_job_id:job.id})}); saved++;
    } catch (error) { jarvisMessage(`Could not save ${job.title}: ${error.message}`, 'assistant'); }
  }
  button.remove(); await Promise.all([loadPipeline(), loadMetrics()]);
  jarvisMessage(`${saved} job${saved === 1 ? '' : 's'} saved to Interested. No application was submitted.`, 'assistant');
}
async function askJarvis(command, spoken = false) {
  const query = String(command || '').trim(); if (query.length < 2) return;
  toggleJarvis(true); jarvisMessage(query, 'user'); $('#jarvisText').value = '';
  const waiting = document.createElement('div'); waiting.className = 'jarvis-message assistant'; waiting.textContent = 'Checking the live career database…'; $('#jarvisMessages').append(waiting);
  try {
    const context_job_ids = state.jarvisLastJobs.map(job => Number(job.id)).filter(Boolean).slice(0,20);
    const result = await api('/api/jarvis', {method:'POST', body:JSON.stringify({query, context_job_ids})}); waiting.remove();
    const resultJobs = result.jobs || []; const responseNode = jarvisMessage(result.message, 'assistant', resultJobs);
    if (resultJobs.length && result.action !== 'explain_job') state.jarvisLastJobs = resultJobs;
    if (result.action === 'confirm_track_jobs' && resultJobs.length) {
      const confirm = document.createElement('button'); confirm.className = 'jarvis-confirm'; confirm.textContent = `Confirm: save ${resultJobs.length} to Interested`;
      confirm.addEventListener('click', () => trackJarvisJobs(resultJobs, confirm)); responseNode.append(confirm);
    }
    if (spoken) speakJarvis(result.message);
    if (result.action === 'show_roadmap') $('#roadmap').scrollIntoView({behavior:'smooth'});
    if (result.action === 'show_pipeline') $('#pipeline').scrollIntoView({behavior:'smooth'});
    if (result.action === 'show_ats') $('#resume').scrollIntoView({behavior:'smooth'});
    if (result.action === 'refresh_jobs') startSync();
    if (result.action === 'filter_jobs') {
      $('#locationFilter').value = result.location_group || 'preferred';
      const matchingRole = [...$('#roleFilter').options].find(option => result.role && option.value.toLowerCase().includes(result.role.toLowerCase()));
      $('#roleFilter').value = matchingRole ? matchingRole.value : '';
      $('#freshnessFilter').value = 'verified'; $('#jobSearch').value = '';
      await loadLiveJobs(); $('#radar').scrollIntoView({behavior:'smooth'});
    }
  } catch (error) { waiting.remove(); jarvisMessage(`I could not complete that command: ${error.message}`, 'assistant'); }
}
function startJarvisVoice() {
  const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SpeechRecognition) return jarvisMessage('Voice recognition is unavailable in this browser. Use Chrome on Android or type your command.', 'assistant');
  if (jarvisRecognition) { jarvisRecognition.stop(); return; }
  jarvisRecognition = new SpeechRecognition(); jarvisRecognition.lang = 'en-IN'; jarvisRecognition.interimResults = false; jarvisRecognition.maxAlternatives = 1;
  $('#jarvisMic').classList.add('listening');
  jarvisRecognition.onresult = event => askJarvis(event.results[0][0].transcript, true);
  jarvisRecognition.onerror = event => jarvisMessage(`Voice recognition issue: ${event.error}. You can type the command instead.`, 'assistant');
  jarvisRecognition.onend = () => { jarvisRecognition = null; $('#jarvisMic').classList.remove('listening'); };
  jarvisRecognition.start();
}

async function startSync() {
  try {
    const result = await api('/api/scraper/scan', {method:'POST'}); toast(result.status === 'already_running' ? 'A source refresh is already running.' : 'Source refresh started. Public portals may take a few minutes.');
    $$('.sync-button, #syncRadar').forEach(el => el.classList.add('running'));
    let checks = 0;
    const timer = setInterval(async () => {
      checks++; const status = await api('/api/scraper/status').catch(() => ({running:false})); await loadMetrics();
      if (!status.running || checks > 80) { clearInterval(timer); await Promise.all([loadLiveJobs(), loadShortlist(), loadMetrics(), loadPortals(), loadTrends()]); toast('Source refresh complete. Live jobs and the 20-job shortlist are updated.'); $$('.sync-button, #syncRadar').forEach(el => el.classList.remove('running')); }
    }, 3000);
  } catch (e) { toast(e.message,'error'); }
}

function bindEvents() {
  $('#portalRole').addEventListener('change', loadPortals); $('#portalLocation').addEventListener('change', loadPortals);
  $('#roleFilter').addEventListener('change', loadLiveJobs); $('#locationFilter').addEventListener('change', loadLiveJobs); $('#sourceFilter').addEventListener('change', loadLiveJobs); $('#freshnessFilter').addEventListener('change', loadLiveJobs); $('#jobSort').addEventListener('change', loadLiveJobs);
  $('#shortlistLocation').addEventListener('change', loadShortlist);
  $('#scoreFilter').addEventListener('input', e => $('#scoreOutput').textContent = `${e.target.value}%+`); $('#scoreFilter').addEventListener('change', loadLiveJobs);
  $('#jobSearch').addEventListener('input', renderLiveJobs); $('#showMoreJobs').addEventListener('click', () => { state.visibleJobs += 20; renderLiveJobs(); });
  $('#syncTop').addEventListener('click', startSync); $('#syncRadar').addEventListener('click', startSync);
  $('#installApp').addEventListener('click', installPWA);
  $('#addJobButton').addEventListener('click', () => { $('#jobForm').reset(); $('#jobLiveId').value=''; $('#jobModalTitle').textContent='Add a lead'; $('#jobPortal').value='Direct'; $('#jobModal').showModal(); });
  $('#jobForm').addEventListener('submit', async e => {
    e.preventDefault(); const payload = {title:$('#jobTitle').value,company:$('#jobCompany').value,location:$('#jobLocation').value,portal:$('#jobPortal').value,url:$('#jobUrl').value,status:'Interested',notes:$('#jobNotes').value,live_job_id:Number($('#jobLiveId').value)||null};
    const deleted = readPipelineTombstones(); deleted.delete(payload.url); localStorage.setItem('samPipelineDeletedUrls', JSON.stringify([...deleted]));
    try { await api('/api/jobs',{method:'POST',body:JSON.stringify(payload)}); $('#jobModal').close(); toast('Lead saved to Interested · synced'); await loadPipeline(); await loadMetrics(); }
    catch(err){
      const stamp = new Date().toISOString();
      const localJob = {...payload,id:-Date.now(),listing_type:'manual_local',verified:0,created_at:stamp,updated_at:stamp,_device_cached:true};
      state.jobs = state.jobs.filter(job => job.url !== payload.url).concat(localJob); savePipelineCache(); renderPipeline(); $('#jobModal').close();
      toast(`Saved on this device; server sync failed: ${err.message}`, 'error');
    }
  });
  $$('.modal-close,[data-close]').forEach(b => b.addEventListener('click', () => document.getElementById(b.dataset.close || b.closest('dialog').id).close()));
  $$('.tab-list button').forEach(b => b.addEventListener('click', () => { state.currentTab=b.dataset.tab; $$('.tab-list button').forEach(x=>x.classList.toggle('active',x===b)); renderProjectTab(); }));
  $('#copyProjectCode').addEventListener('click', async () => { await navigator.clipboard.writeText($('#projectCode').textContent); toast('Project content copied'); });
  $('#interviewCategory').addEventListener('change', loadQuestions); $('#interviewDifficulty').addEventListener('change', loadQuestions);
  $('#revealAnswer').addEventListener('click', () => { const box=$('#answerBox'); box.hidden=!box.hidden; $('#revealAnswer').textContent=box.hidden?'Reveal answer':'Hide answer'; });
  $('#nextQuestion').addEventListener('click', () => { if(!state.questions.length)return; state.qIndex=(state.qIndex+1)%state.questions.length; renderQuestion(); });
  $('#resumeForm').addEventListener('submit', buildTailoredResume);
  $('#downloadResumeDocx').addEventListener('click', () => downloadTailoredResume('docx'));
  $('#downloadResumePdf').addEventListener('click', () => downloadTailoredResume('pdf'));
  $('#runAts').addEventListener('click', runATS);
  $('#factoryRefresh').addEventListener('click', loadFactory);
  $('#factoryBundle').addEventListener('click', downloadFactoryBundle);
  $('#factoryDetail')?.addEventListener('click', () => {});
  $('#generateEmail')?.addEventListener('click', generateEmail);
  $('#autoSave')?.addEventListener('click', saveAutomation);
  $('#autoDryRun')?.addEventListener('click', () => runAutomation(true));
  $('#autoSendNow')?.addEventListener('click', () => runAutomation(false));
  $('#lettersRefresh')?.addEventListener('click', loadLetters);
  $('#lettersBundle')?.addEventListener('click', downloadLetterBundle);
  $('#assistantForm')?.addEventListener('submit', event => { event.preventDefault(); askAssistant(); });
  $('#discoverLeads')?.addEventListener('click', () => discoverLeads(false));
  $('#discoverLeadsPages')?.addEventListener('click', () => discoverLeads(true));
  $('#syncMailbox')?.addEventListener('click', syncMailbox);
  $('#deskNewChat')?.addEventListener('click', newDeskChat);
  $('#sendNow')?.addEventListener('click', () => sendBatch(false));
  $('#sendDry')?.addEventListener('click', () => sendBatch(true));
  $('#refreshSend')?.addEventListener('click', loadSending);
  $('#testKey')?.addEventListener('click', testAssistantKey);
  $('#parseReply')?.addEventListener('click', parseInterviewReply);
  $('#createInterview')?.addEventListener('click', createInterview);
  $('#sendEmail')?.addEventListener('click', () => sendOutreach(false));
  $('#saveDraftEmail')?.addEventListener('click', () => sendOutreach(true));
  $('#copyEmail')?.addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(`Subject: ${$('#emailSubject').value}\n\n${$('#emailBody').value}`);
      toast('Subject and body copied.');
    } catch { toast('Copy failed — select the text manually.', 'error'); }
  });
  ['#emailTo', '#emailSubject', '#emailBody'].forEach(selector =>
    $(selector)?.addEventListener('input', updateEmailLinks));
  $('#outreachJob')?.addEventListener('change', () => {
    const saved = (state.outreachSettings?.contacts || []).find(contact => Number(contact.job_id) === Number($('#outreachJob').value));
    if (saved) { $('#outreachName').value = saved.name || ''; $('#outreachTo').value = saved.email || ''; }
  });
  ['#factoryTemplate', '#factoryLocation', '#factoryLimit'].forEach(selector =>
    $(selector).addEventListener('change', () => { $('#factoryDetail').hidden = true; loadFactory(); }));
  $('#menuButton').addEventListener('click', () => { const open=$('#nav').classList.toggle('open'); $('#menuButton').setAttribute('aria-expanded', String(open)); });
  $$('#nav a').forEach(a=>a.addEventListener('click',()=>$('#nav').classList.remove('open')));
  $('#themePulse').addEventListener('click', () => { const canvas=$('#webgl-bg'); const off=canvas.style.opacity==='0'; canvas.style.opacity=off?'.45':'0'; toast(off?'Ambient orbit enabled':'Ambient orbit paused'); });
  $('#jarvisFab').addEventListener('click', () => toggleJarvis()); $('#jarvisClose').addEventListener('click', () => toggleJarvis(false));
  $('#jarvisMic').addEventListener('click', startJarvisVoice); $('#jarvisForm').addEventListener('submit', event => { event.preventDefault(); askJarvis($('#jarvisText').value); });
  $$('.jarvis-suggestions button').forEach(button => button.addEventListener('click', () => askJarvis(button.dataset.command)));
  $('#showAccessKey')?.addEventListener('change', event => { $('#accessKeyInput').type = event.target.checked ? 'text' : 'password'; });
  $('#changeAccessKey')?.addEventListener('click', async () => {
    localStorage.removeItem('samAppAccessKey');
    try { await requestAccessKey(); location.reload(); } catch (error) { toast(error.message, 'error'); }
  });
  $$('dialog').forEach(d => d.addEventListener('click', e => { if (e.target === d && d.id !== 'accessKeyModal') d.close(); }));
  if (typeof IntersectionObserver === 'undefined') return;
  const observer = new IntersectionObserver(entries => entries.forEach(entry => { if(entry.isIntersecting) $$('#nav a').forEach(a=>a.classList.toggle('active',a.getAttribute('href')===`#${entry.target.id}`)); }), {rootMargin:'-30% 0px -60%'});
  $$('main section[id]').forEach(s=>observer.observe(s));
}

async function preparePrivateAccess() {
  try {
    const health = await fetchWithWakeRetry('/api/health', {cache:'no-store'}).then(response => response.json());
    if (!health.access_key_required) return;
    const saved = localStorage.getItem('samAppAccessKey') || '';
    if (saved) {
      const check = await fetchWithWakeRetry('/api/auth/verify', {headers:{'X-App-Key':saved,'Cache-Control':'no-store'}, cache:'no-store'}, 4);
      if (check.ok) return;
      localStorage.removeItem('samAppAccessKey');
    }
    await requestAccessKey();
  } catch (error) {
    if (navigator.onLine) throw error;
  }
}

function safeBindEvents() {
  // A stale cached app.js against newer HTML (or an old embedded browser) used to throw here
  // and silently stop the whole boot, leaving every panel on "Loading…". Bind defensively.
  try { bindEvents(); }
  catch (error) { console.error('Event binding partially failed', error); toast('Some controls may not respond — reload the page once.', 'error'); }
}
async function runLoaders(loaders, tolerateFailure = true) {
  const results = await Promise.allSettled(loaders.map(loader => loader()));
  const failures = results.filter(result => result.status === 'rejected');
  if (failures.length) {
    console.error('Loaders failed', failures.map(failure => failure.reason));
    if (!tolerateFailure) throw failures[0].reason;
  }
  return results;
}
async function initialize() {
  safeBindEvents(); renderRoadmap();
  await registerPWA();
  try {
    await preparePrivateAccess();
    await runLoaders([loadRoles, loadMetrics, loadPipeline, loadProjects, loadSkills, loadQuestions, loadTrends, loadShortlist, loadFactory, loadFollowUps, loadInsights, loadOutreach, loadLetters, loadInterviews, loadAutomation, loadDesk, loadSelfCheck]);
    await runLoaders([loadPortals, loadLiveJobs]);
    startLoadingWatchdog();
    const status = await api('/api/scraper/status').catch(() => ({running: false}));
    if (status.running) {
      const watcher = setInterval(async () => { const s=await api('/api/scraper/status').catch(()=>({running:false})); await loadMetrics(); if(!s.running){clearInterval(watcher);await Promise.all([loadLiveJobs(),loadShortlist(),loadMetrics(),loadTrends(),loadProjects()]);toast('Initial source scan complete. Live jobs and shortlist updated.');}},4000);
    }
    setTimeout(() => localStorage.setItem('samLastJobVisit', new Date().toISOString()), 5000);
  } catch (e) { toast(`Initialization issue: ${e.message}`,'error'); }
}
initialize();

// Reflect backend changes while the app stays open. This polls the already-collected
// database every five minutes; source discovery itself remains hourly or manual to
// respect public-site rate limits and the free-host budget.
setInterval(() => {
  if (navigator.onLine && !document.hidden) Promise.all([loadMetrics(), loadLiveJobs(), loadShortlist()]).catch(()=>{});
}, 5 * 60 * 1000);
document.addEventListener('visibilitychange', () => {
  if (!document.hidden && navigator.onLine) Promise.all([loadMetrics(), loadLiveJobs(), loadShortlist()]).catch(()=>{});
});

/* ---------------- Background check ---------------- */
const SELF_CHECK_TONE = {PASS: 'pass', WARN: 'warn', FAIL: 'fail'};
async function loadSelfCheck(force = false) {
  const panel = $('#insightSelfcheck');
  if (!panel) return;
  const button = $('#runSelfCheck');
  if (button) { button.disabled = true; button.textContent = 'Checking…'; }
  try {
    const data = await api('/api/self-check');
    const worst = data.failed ? 'fail' : data.warned ? 'warn' : 'pass';
    const lines = (data.checks || []).filter(check => check.status !== 'PASS').slice(0, 6).map(check =>
      `<li><b class="check-${SELF_CHECK_TONE[check.status]}">${check.status}</b> ${esc(check.name)}<span>${esc(check.detail)}${check.fix ? ' · ' + esc(check.fix) : ''}</span></li>`).join('');
    panel.innerHTML = `<span class="insight-label">BACKGROUND CHECK</span>
      <p class="selfcheck-head check-${worst}">${data.passed}/${data.total} checks passed · ${esc(data.verdict)}</p>
      ${lines ? `<ul class="insight-list">${lines}</ul>` : `<p class="insight-empty">Every panel's data path answered. Nothing needs your attention.</p>`}
      <div class="selfcheck-actions">
        <button class="btn btn-secondary btn-small" id="runSelfCheck">Run again</button>
        <button class="btn btn-ghost btn-small" id="copySelfCheck">Copy report</button>
      </div>`;
    $('#runSelfCheck')?.addEventListener('click', () => loadSelfCheck(true));
    $('#copySelfCheck')?.addEventListener('click', async () => {
      // One click gives a report that can be pasted into a message without the access key in it.
      const report = [`Sam Career Studio background check — ${new Date(data.run_at).toLocaleString()}`,
        `${data.passed}/${data.total} passed · ${data.verdict}`,
        ...(data.checks || []).filter(check => check.status !== 'PASS')
          .map(check => `${check.status} · ${check.name} · ${check.detail}${check.fix ? ' · fix: ' + check.fix : ''}`),
      ].join('\n');
      try { await navigator.clipboard.writeText(report); toast('Report copied — paste it into the chat.'); }
      catch { toast('Copy failed — select the text in the panel instead.', 'error'); }
    });
  } catch (error) {
    panel.innerHTML = `<span class="insight-label">BACKGROUND CHECK</span>
      <p class="insight-empty">The check itself could not run: ${esc(error.message)}</p>
      <button class="btn btn-secondary btn-small" id="runSelfCheck">Retry</button>`;
    $('#runSelfCheck')?.addEventListener('click', () => loadSelfCheck(true));
  }
}

function startLoadingWatchdog() {
  // Anything still showing a placeholder after this long is a real failure, not a slow load.
  const started = Date.now();
  const timer = setInterval(() => {
    let found = false;
    $$('main p, main span').forEach(node => {
      const text = (node.textContent || '').trim();
      if (!/^Loading(\u2026|\.\.\.)?$/.test(text)) return;
      found = true;
      const container = node.closest('.insight-panel, .letter-card, section') || node.parentElement;
      node.innerHTML = 'Data did not arrive. <button class="btn btn-secondary btn-small" type="button">Retry</button>';
      node.querySelector('button')?.addEventListener('click', () => location.reload());
      if (container) container.dataset.loadStalled = '1';
    });
    if (!found || Date.now() - started > 600000) clearInterval(timer);
  }, 30000);
}

async function downloadLetterBundle() {
  const button = $('#lettersBundle');
  const label = button.textContent;
  button.disabled = true; button.textContent = 'Zipping…';
  try {
    const response = await factoryFetch('/api/cover-letters/bundle', {limit: 12});
    if (!response.ok) throw new Error((await response.json().catch(() => ({}))).detail || 'Bundle failed');
    const blob = await response.blob();
    const link = document.createElement('a');
    link.href = URL.createObjectURL(blob);
    link.download = 'SAM_Cover_Letters.zip';
    link.click();
    URL.revokeObjectURL(link.href);
    toast('Cover letter bundle downloaded.');
  } catch (error) { toast(error.message, 'error'); }
  finally { button.disabled = false; button.textContent = label; }
}
