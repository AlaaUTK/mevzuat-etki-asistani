/* =====================================================================
   Mevzuat Copilot v2.1 — Kurumsal tek sayfa arayüz (app/static/js/app.js)
   - Giriş / kayıt ekranı (sunucu tarafı oturum çerezi)
   - Hash tabanlı sayfa yönlendirme (#/dashboard, #/editor ...)
   - Adım adım "Değişiklik Masası": mevzuat seç → madde seç → değişikliği yaz →
     taslağı onayla → bağlı maddeler → kontrol ve çıktı
   Tüm kullanıcı/LLM metinleri esc() ile kaçışlanır; tıklamalar data-act ile yönetilir.
   ===================================================================== */
'use strict';

/* ---------------------------- Sabitler ---------------------------- */
const VIS_URL = 'https://unpkg.com/vis-network@9.1.9/standalone/umd/vis-network.min.js';
const LEVEL = { 1: 'Kanun', 2: 'YÖK / Cumhurbaşkanlığı düzenlemesi', 3: 'Üniversite Yönetmeliği', 4: 'Yönerge / Usul ve Esaslar' };
const REL = {
  DAYANAK_ALIR: 'Dayanak alır', SURE_VEYA_SAYI_BAGLAR: 'Süre / sayı bağı',
  USUL_BELIRLER: 'Usul belirler', ISTISNA_GETIRIR: 'İstisna getirir'
};
const QSTATUS = {
  BEKLIYOR: ['Bekliyor', ''], DUZENLENIYOR: ['İnceleniyor', 'amber'],
  ONAYLANDI: ['Onaylandı', 'green'], ONAYLANMADI: ['Orijinal korundu', 'red']
};
const RISK = { DUSUK: ['Düşük', 'green'], ORTA: ['Orta', 'amber'], YUKSEK: ['Yüksek', 'red'], KRITIK: ['Kritik', 'red'] };
const ACTION_LABEL = {
  DRAFT_UPDATED: 'Taslak güncellendi', RED_WALL_BLOCKED: 'Kırmızı Duvar', UNDO_RESTORED: 'Geri alındı',
  REDO_RESTORED: 'İleri alındı', INFO_RESPONSE: 'Bilgi', CASCADE_TRANSITIONED: 'Uyum taslağı',
  CASCADE_COMPLETED: 'Bağlı maddeler tamamlandı', PRIMARY_APPROVED: 'Ana madde onaylandı',
  PRIMARY_REJECTED_PANEL_CLOSED: 'Orijinal korundu', SUB_ONAYLANDI: 'Bağlı madde onaylandı',
  SUB_ONAYLANMADI: 'Bağlı maddede orijinal korundu', ALL_COMPLETED: 'Tüm kararlar verildi',
  FULL_LEGISLATION_CHECK_COMPLETED: 'Bütün mevzuat kontrolü', TRANSITIONAL_ARTICLE_APPROVED: 'Geçici madde onaylandı',
  MANUAL_EDIT_NO_CHANGE: 'Değişiklik yok', VERSION_SELECTED: 'Versiyon seçildi', WORKSPACE_LOADED: 'Çalışma yüklendi',
  DRAFT_RESUMED: 'Taslağa devam edildi', TARGET_NEEDED: 'Madde belirsiz', TARGET_SEARCHING: 'Madde aranıyor'
};
const UYUM = {
  UYUMLU: ['Üst norma uygun', 'green'], UYARI: ['Denetim uyarısı', 'amber'], IHLAL: ['Üst norma aykırı', 'red'],
  IHLAL_BASKA_NORM: ['Üst norma aykırı', 'red'], DENETLENMEDI: ['Denetlenmedi', 'amber']
};
const PAGES = {
  dashboard: 'Genel Bakış', chat: 'Mevzuat Sohbeti', editor: 'Değişiklik Masası', impact: 'Etki Analizi',
  check: 'Kontrol ve Çıktılar', library: 'Mevzuat Kütüphanesi', history: 'Çalışmalarım'
};
const STEPS = ['Mevzuat seç', 'Madde seç', 'Değişikliği yaz', 'Taslağı onayla', 'Bağlı maddeler', 'Kontrol ve çıktı'];

/* ---------------------------- Durum ---------------------------- */
let ME = null;       // giriş yapan kullanıcı
let S = null;        // sunucudan gelen çalışma alanı durumu
let CORPUS = null;   // külliyat bilgisi (belgeler, sayılar, tam graf)
const ui = {
  page: 'dashboard', authMode: 'login', cmd: '', quote: '', manual: false,
  articleSearch: '', libSearch: '', libLevel: '', libDoc: null, libArticleSearch: '',
  checkTab: 'cross', graphFocus: undefined, dismissedBanner: null,
  adaptingIds: new Set(), adaptFailures: new Set(), adaptControllers: {},
  docCache: {}, docLoading: new Set(), expectedScroll: {}, syncPauseUntil: 0, scrollAnchor: null,
  chat: { loaded: false, list: [], convId: null, conv: null, sending: false, pendingText: '', draft: '', focusIdx: null, focusLabel: null, scrollBottom: false, openSources: new Set() }
};
let visNetwork = null;

/* ---------------------------- Yardımcılar ---------------------------- */
const $ = (sel) => document.querySelector(sel);
function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
function nl2br(s) { return esc(s).replace(/\n/g, '<br>'); }
function pill(text, cls = '') { return `<span class="pill ${cls}">${esc(text)}</span>`; }
function lvl(level) { return `<span class="lvl lvl-${level}"><i></i>${esc(LEVEL[level] || 'Mevzuat')}</span>`; }
// Kilit bilgisi sunucudan gelir: Kanun, Cumhurbaşkanlığı ve YÖK düzenlemeleri (norm seviyesi 1-2) değiştirilemez.
function lockedPrefixes() { return ((CORPUS && CORPUS.documents) || []).filter((d) => d.degistirilemez).map((d) => d.madde_prefix).filter(Boolean); }
function isLockedId(id) {
  const body = String(id || '').split(':').pop();
  return lockedPrefixes().some((p) => body.startsWith(p + '_m') || body.startsWith(p + '_em') || body.startsWith(p + '_gm') || body === p + '_giris');
}
function initials(name) { return (name || '?').split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0].toLocaleUpperCase('tr')).join(''); }
function trLower(s) { return String(s || '').toLocaleLowerCase('tr'); }
function riskPill(level) { const r = RISK[level] || [level || '—', '']; return pill(r[0], r[1]); }
function dlLink(kind, name, label) {
  return `<a class="btn btn-outline btn-sm" href="/api/download_${kind}/${encodeURIComponent(name)}">${esc(label)}</a>`;
}
function todayLabel() {
  return new Date().toLocaleDateString('tr-TR', { day: 'numeric', month: 'long', year: 'numeric' }).toLocaleUpperCase('tr');
}

class ApiError extends Error {}

// Sunucu 401 ile oturumun neden kapandığını bildirir (ör. başka cihazdan giriş yapıldı, T1)
function sessionClosedMessage(data) {
  const d = data && typeof data.detail === 'string' ? data.detail : '';
  return d && !d.startsWith('Oturumunuzun süresi doldu') ? d : 'Oturumunuzun süresi doldu. Lütfen yeniden giriş yapın.';
}
const BUSY_RETRY_MS = 2000, BUSY_MAX_WAIT_MS = 5 * 60 * 1000;

async function api(path, body, method, signal) {
  const opts = { method: method || (body === undefined ? 'GET' : 'POST'), headers: {}, credentials: 'same-origin', signal };
  if (body !== undefined) { opts.headers['Content-Type'] = 'application/json'; opts.body = JSON.stringify(body); }
  let res, data = null;
  const started = Date.now();
  for (;;) {
    try { res = await fetch(path, opts); } catch (e) { if (e && e.name === 'AbortError') throw e; throw new ApiError('Sunucuya ulaşılamadı. Sunucunun çalıştığından emin olun.'); }
    data = null;
    try { data = await res.json(); } catch (_) { data = null; }
    // T2: masada uzun bir işlem sürüyorsa okuma (GET) istekleri işlem bitene kadar kısa aralıklarla yeniden denenir
    if (res.status === 409 && data && data.busy && opts.method === 'GET' && Date.now() - started < BUSY_MAX_WAIT_MS) {
      await new Promise((r) => setTimeout(r, BUSY_RETRY_MS));
      continue;
    }
    break;
  }
  if (res.status === 401 && !path.startsWith('/api/auth/')) {
    showLogin(sessionClosedMessage(data));
    throw new ApiError('Oturum kapandı.');
  }
  if (!res.ok) throw new ApiError((data && data.detail && (typeof data.detail === 'string' ? data.detail : 'Gönderilen bilgiler geçersiz.')) || 'İşlem tamamlanamadı.');
  return data;
}

/* ---------------------------- Katmanlar ---------------------------- */
function toast(msg, kind = '') {
  const el = document.createElement('div');
  el.className = `toast ${kind}`;
  el.textContent = msg;
  $('#toastRoot').appendChild(el);
  setTimeout(() => el.remove(), kind === 'error' ? 6000 : 3200);
}

let loadingTimer = null;
function showLoading(title, sub) {
  const started = Date.now();
  $('#loadingRoot').innerHTML = `<div class="loading-layer"><div class="loading-card"><span class="spinner"></span><div><strong>${esc(title)}</strong><small>${esc(sub || '')} <span id="loadingSec"></span></small></div></div></div>`;
  clearInterval(loadingTimer);
  loadingTimer = setInterval(() => {
    const el = $('#loadingSec');
    const sec = Math.round((Date.now() - started) / 1000);
    if (el && sec >= 3) el.textContent = `· ${sec} sn`;
  }, 1000);
}
function hideLoading() { clearInterval(loadingTimer); $('#loadingRoot').innerHTML = ''; }

async function busy(title, sub, fn) {
  showLoading(title, sub);
  try { return await fn(); } catch (err) { if (!(err instanceof ApiError && err.message === 'Oturum kapandı.')) toast(err.message || String(err), 'error'); return null; } finally { hideLoading(); }
}

function openModal(html) {
  $('#modalRoot').innerHTML = `<div class="modal-backdrop" data-act="modalBackdrop"><div class="modal" role="dialog" aria-modal="true">${html}</div></div>`;
  const first = $('#modalRoot input, #modalRoot textarea');
  if (first) first.focus();
}
function closeModal() { $('#modalRoot').innerHTML = ''; }

function confirmBox(title, text, okLabel = 'Devam et', danger = false) {
  return new Promise((resolve) => {
    openModal(`<div class="modal-head"><h2>${esc(title)}</h2><button class="close" data-act="confirmNo">×</button></div>
      <p style="color:#4b525c;line-height:1.6">${esc(text)}</p>
      <div class="modal-foot"><button class="btn btn-outline" data-act="confirmNo">Vazgeç</button>
      <button class="btn ${danger ? 'btn-primary' : 'btn-primary'}" data-act="confirmYes">${esc(okLabel)}</button></div>`);
    confirmResolver = (v) => { closeModal(); resolve(v); };
  });
}
let confirmResolver = null;

/* ---------------------------- Giriş ---------------------------- */
let registrationAllowed = true;

function setAuthMode(mode) {
  ui.authMode = mode;
  const reg = mode === 'register';
  document.querySelectorAll('#authTabs button').forEach((b) => b.classList.toggle('active', b.dataset.mode === mode));
  $('#nameField').classList.toggle('hidden', !reg);
  $('#pass2Field').classList.toggle('hidden', !reg);
  $('#authTitle').textContent = reg ? 'Hesap oluşturun' : 'Hoş geldiniz';
  $('#authSubtitle').textContent = reg ? 'Kurumsal e-posta adresinizle yeni bir hesap açın.' : 'Devam etmek için hesabınızla giriş yapın.';
  $('#authSubmit').textContent = reg ? 'Hesap oluştur →' : 'Giriş yap →';
  $('#authPass').setAttribute('autocomplete', reg ? 'new-password' : 'current-password');
  $('#authError').classList.add('hidden');
}

function showLogin(message) {
  ME = null; S = null;
  $('#app').classList.add('hidden');
  $('#login').classList.remove('hidden');
  hideLoading(); closeModal();
  if (message) { $('#authError').textContent = message; $('#authError').classList.remove('hidden'); }
}

async function submitAuth(e) {
  e.preventDefault();
  const email = $('#authEmail').value.trim();
  const password = $('#authPass').value;
  const errBox = $('#authError');
  errBox.classList.add('hidden');
  const fail = (msg) => { errBox.textContent = msg; errBox.classList.remove('hidden'); };
  if (!email || !password) return fail('E-posta ve şifre gerekli.');
  $('#authSubmit').disabled = true;
  try {
    if (ui.authMode === 'register') {
      const fullName = $('#authName').value.trim();
      if (password !== $('#authPass2').value) return fail('Şifreler eşleşmiyor.');
      await api('/api/auth/register', { email, full_name: fullName, password });
      toast('Hesabınız oluşturuldu. Giriş yapılıyor...', 'success');
    }
    const res = await api('/api/auth/login', { email, password });
    ME = res.user;
    $('#authPass').value = ''; $('#authPass2').value = '';
    await enterApp();
  } catch (err) {
    fail(err.message);
  } finally {
    $('#authSubmit').disabled = false;
  }
}

async function logout() {
  try { await api('/api/auth/logout', {}); } catch (_) { /* yine de çıkış ekranına dön */ }
  if (visNetwork) { try { visNetwork.destroy(); } catch (_) {} visNetwork = null; }
  showLogin();
  setAuthMode('login');
}

async function enterApp() {
  $('#login').classList.add('hidden');
  $('#app').classList.remove('hidden');
  $('#userName').textContent = ME.full_name;
  $('#userRole').textContent = ME.role === 'yonetici' ? 'Yönetici' : ME.email;
  $('#userAvatar').textContent = initials(ME.full_name);
  $('#view').innerHTML = '<div class="empty"><span class="spinner"></span><p>Çalışma alanınız yükleniyor...</p></div>';
  // Önceki kullanıcının sohbet durumu yeni girişe taşınmasın
  Object.assign(ui.chat, { loaded: false, list: [], convId: null, conv: null, sending: false, pendingText: '', draft: '', focusIdx: null, focusLabel: null, openSources: new Set() });
  try {
    const [corpus, state] = await Promise.all([api('/api/corpus'), api('/api/state')]);
    CORPUS = corpus;
    S = state;
    ui.page = pageFromHash();
    render();
    maybeRunCascade();
  } catch (err) {
    if (err.message !== 'Oturum kapandı.') $('#view').innerHTML = `<div class="card empty"><h3>Çalışma alanı yüklenemedi</h3><p>${esc(err.message)}</p><button class="btn btn-primary" data-act="reload">Tekrar dene</button></div>`;
  }
}

/* ---------------------------- Yönlendirme ---------------------------- */
function pageFromHash() { const p = (location.hash || '').replace('#/', ''); return PAGES[p] ? p : 'dashboard'; }
function navigate(page) { if (location.hash !== `#/${page}`) location.hash = `#/${page}`; else { ui.page = page; render(); } }
window.addEventListener('hashchange', () => { ui.page = pageFromHash(); if (ME && S) render(); });

function applyState(data, { silent = false } = {}) {
  if (!data) return;
  S = data;
  if (!silent || ['editor', 'dashboard', 'check', 'impact', 'history'].includes(ui.page)) render();
  maybeRunCascade();
}

function render() {
  document.querySelectorAll('.nav-item').forEach((a) => a.classList.toggle('active', a.dataset.page === ui.page));
  $('#crumb').textContent = PAGES[ui.page] || '';
  const badge = $('#navEditorBadge');
  const pending = (S?.cascade_queue || []).filter((q) => !['ONAYLANDI', 'ONAYLANMADI'].includes(q.status)).length;
  if (S?.primary_approved && pending) { badge.textContent = pending; badge.classList.remove('hidden'); } else badge.classList.add('hidden');
  if (ui.page !== 'impact' && visNetwork) { try { visNetwork.destroy(); } catch (_) {} visNetwork = null; }
  const keep = captureViewerScroll();
  const listTop = $('#articleList')?.scrollTop;
  const winTop = window.scrollY;
  const v = $('#view');
  const renderers = { dashboard: renderDashboard, chat: renderChat, editor: renderEditor, impact: renderImpact, check: renderCheck, library: renderLibrary, history: renderHistory };
  (renderers[ui.page] || renderDashboard)(v);
  setupViewers(keep);
  // Aynı ekranda yeniden çizimde sol madde listesi ve sayfa konumu korunur (zıplama olmasın)
  if (listTop !== undefined && $('#articleList')) $('#articleList').scrollTop = listTop;
  if (ui.lastPage === ui.page) window.scrollTo(0, winTop); else window.scrollTo(0, 0);
  ui.lastPage = ui.page;
}

/* =====================================================================
   PDF BENZERİ BELGE GÖRÜNTÜLEYİCİ
   Belgenin tüm maddeleri silik olarak, hedef madde ise ortada vurgulu kart olarak
   gösterilir. Sol/sağ paneller birlikte kayar; hedef madde ekrandan çıkınca köşede
   "Hedef maddeye dön" oku belirir.
   ===================================================================== */
function articleTitle(m) { return `${m.madde_no || ''} – ${m.madde_basligi || ''}`.replace(/ – $/, ''); }

async function ensureDoc(mevzuatId) {
  if (!mevzuatId || ui.docCache[mevzuatId] || ui.docLoading.has(mevzuatId)) return;
  ui.docLoading.add(mevzuatId);
  try {
    ui.docCache[mevzuatId] = await api(`/api/library/document?mevzuat_id=${encodeURIComponent(mevzuatId)}`);
    if (ui.page === 'editor') render();
  } catch (_) { /* tam belge alınamazsa komşu maddelerle devam edilir */ } finally { ui.docLoading.delete(mevzuatId); }
}

/* articles: belgedeki maddeler; focusHTML: hedef maddenin kartı; opts.clickable: maddeye tıklayınca seç;
   opts.changed: {madde_id: yeni metin} (onaylanmış değişikliği olan diğer maddeler) */
function docPageHTML(docTitle, articles, targetId, focusHTML, opts = {}) {
  const out = [`<div class="pdf-doc-title">${esc(docTitle)}</div>`];
  if (opts.note) out.push(`<div class="viewer-loading">${esc(opts.note)}</div>`);
  let lastBolum = null;
  for (const m of articles) {
    const bolum = m.bolum || '';
    if (m.madde_id === targetId) { out.push(focusHTML); lastBolum = bolum; continue; }
    if (bolum && bolum !== lastBolum) out.push(`<div class="pdf-bolum" style="opacity:.45">${esc(bolum)}</div>`);
    lastBolum = bolum;
    const changed = opts.changed && opts.changed[m.madde_id];
    const titleHTML = `<div class="pdf-art-title">${esc(articleTitle(m))}${changed ? '<span class="changed-tag">ONAYLI DEĞİŞİKLİK</span>' : ''}</div>`;
    const bodyHTML = `<div class="pdf-art-body">${esc(changed || m.tam_metin || '')}</div>`;
    if (opts.clickable) out.push(`<div class="pdf-article clickable" data-act="preselect" data-arg="${esc(m.madde_id)}" title="Bu maddeyi seçmek için tıklayın">${titleHTML}${bodyHTML}</div>`);
    else out.push(`<div class="pdf-article ${changed ? 'changed' : 'faded'}">${titleHTML}${bodyHTML}</div>`);
  }
  return out.join('');
}

function viewerHTML(side, headTitle, headRight, pageInner) {
  return `<div class="viewer"><div class="viewer-head"><span>${headTitle}</span>${headRight || ''}</div>
    <div class="viewer-scroll" id="vs-${side}"><div class="pdf-page">${pageInner}</div></div>
    <button class="jump-btn hidden" id="jump-${side}" data-act="jumpTarget" data-arg="${side}">↑ Hedef maddeye dön</button></div>`;
}

function viewerKey() { return `${ui.page}|${S?.active_madde_id || ''}|${S?.preselected_madde_id || ''}|${S?.selected_mevzuat_id || ''}`; }

function captureViewerScroll() {
  const offsets = {};
  ['left', 'right', 'main'].forEach((s) => {
    const sc = document.getElementById(`vs-${s}`);
    const f = document.getElementById(`focus-${s}`);
    if (sc && f) offsets[s] = sc.scrollTop - f.offsetTop;
  });
  return Object.keys(offsets).length ? { key: viewerKey(), offsets } : null;
}

function centerTop(sc, f) { return Math.max(0, f.offsetTop - Math.max(40, (sc.clientHeight - f.offsetHeight) / 2)); }

function setupViewers(keep) {
  const anchor = ui.scrollAnchor;
  ui.scrollAnchor = null;
  ['left', 'right', 'main'].forEach((s) => {
    const sc = document.getElementById(`vs-${s}`);
    const f = document.getElementById(`focus-${s}`);
    if (!sc) return;
    if (f) {
      if (anchor && anchor.side === s) {
        // Kullanıcı sayfadaki bir maddeye tıkladıysa: o madde ekranda tıklandığı yerde kalsın (kayma olmasın)
        sc.scrollTop = Math.max(0, f.offsetTop - anchor.top);
      } else {
        const restore = keep && keep.key === viewerKey() && keep.offsets[s] !== undefined;
        sc.scrollTop = restore ? f.offsetTop + keep.offsets[s] : centerTop(sc, f);
      }
      ui.expectedScroll[s] = sc.scrollTop;
    }
    sc.addEventListener('scroll', () => { updateJump(s); syncScroll(s); }, { passive: true });
    updateJump(s);
  });
}

function updateJump(s) {
  const sc = document.getElementById(`vs-${s}`);
  const f = document.getElementById(`focus-${s}`);
  const btn = document.getElementById(`jump-${s}`);
  if (!sc || !btn) return;
  if (!f) { btn.classList.add('hidden'); return; }
  const top = f.offsetTop - sc.scrollTop;
  const visible = top < sc.clientHeight - 30 && top + f.offsetHeight > 30;
  btn.classList.toggle('hidden', visible);
  if (!visible) btn.textContent = top < 0 ? '↑ Hedef maddeye dön' : '↓ Hedef maddeye dön';
}

/* Sol (orijinal) ve sağ (taslak) paneli hedef maddeye göre hizalı tutar.
   Kodla yapılan kaydırmanın oluşturduğu "yankı" olayı, beklenen konum (expectedScroll) ile
   tanınıp yok sayılır; böylece paneller birbirini geri kaydırıp animasyonu kesmez. */
function syncScroll(s) {
  if (s !== 'left' && s !== 'right') return;
  const sc = document.getElementById(`vs-${s}`);
  if (!sc) return;
  const expected = ui.expectedScroll[s];
  if (expected !== undefined && expected !== null && Math.abs(sc.scrollTop - expected) <= 1) { ui.expectedScroll[s] = null; return; }
  if (Date.now() < ui.syncPauseUntil) return;
  const other = s === 'left' ? 'right' : 'left';
  const f = document.getElementById(`focus-${s}`);
  const osc = document.getElementById(`vs-${other}`), of = document.getElementById(`focus-${other}`);
  if (!f || !osc || !of) return;
  osc.scrollTop = of.offsetTop + (sc.scrollTop - f.offsetTop);
  ui.expectedScroll[other] = osc.scrollTop;
  updateJump(other);
}

/* ---------------------------- Aşama hesabı ---------------------------- */
function currentStage() {
  if (!S) return 1;
  if (S.all_cascade_completed) return 6;
  if (S.primary_approved) return 5;
  if (S.has_active_article) return (S.active_version_index || 0) > 0 ? 4 : 3;
  if (S.selected_mevzuat_id) return 2;
  return 1;
}
function stepperHTML() {
  const st = currentStage();
  return `<div class="stepper">${STEPS.map((name, i) => {
    const n = i + 1;
    const cls = n < st ? 'done' : n === st ? 'current' : '';
    return `<div class="step ${cls}"><b>${n < st ? '✓' : n}</b>${esc(name)}</div>`;
  }).join('')}</div>`;
}
function approvedCount() { return Object.values(S?.package_decisions || {}).filter((d) => d.decision === 'ONAYLANDI').length; }
function activeLabel() {
  const cv = S?.comparison_view;
  if (cv && cv.document_bundle) {
    const ta = cv.document_bundle.target_article || {};
    return `${cv.document_bundle.mevzuat_adi} — ${ta.madde_no || ''}`;
  }
  const p = S?.primary_article_info;
  return p ? `${p.mevzuat_adi} — ${p.madde_no}` : '';
}

/* =====================================================================
   GENEL BAKIŞ
   ===================================================================== */
function renderDashboard(v) {
  const first = (ME.full_name || '').split(' ')[0];
  const st = currentStage();
  const ongoing = S.has_active_article || S.selected_mevzuat_id || S.primary_madde_id;
  const saved = (S.saved_workspaces || []).slice(0, 5);
  v.innerHTML = `
  <div class="page-head"><div><div class="eyebrow">${esc(todayLabel())}</div><h1>Merhaba ${esc(first)}</h1></div></div>

  ${ongoing ? `<div class="card hero-card">
    <div><div class="mini-label">Devam eden çalışma · ${st}. adım: ${esc(STEPS[st - 1])}</div>
    <h2>${esc(activeLabel() || 'Belge seçildi, madde bekleniyor')}</h2></div>
    <div class="actions"><button class="btn btn-outline" data-act="saveWsModal">Kaydet</button><button class="btn btn-primary" data-act="go" data-arg="editor">Devam et →</button></div></div>`
  : `<div class="card hero-card">
    <div><div class="mini-label">Yeni değişiklik</div><h2>Bir maddede değişiklik yapmak mı istiyorsunuz?</h2>
    <div class="card-sub">Belgeyi ve maddeyi seçin, değişikliği günlük dille yazın.</div></div>
    <button class="btn btn-primary" data-act="newWork">＋ Değişiklik başlat</button></div>`}

  <div class="grid grid-3" style="margin-top:16px">
    <button class="card quick-card" data-act="go" data-arg="library"><div class="quick-icon">▤</div><div><h3>Mevzuatı incele</h3><p>Belgeleri okuyun ve arayın</p></div></button>
    <button class="card quick-card" data-act="go" data-arg="impact"><div class="quick-icon">⌘</div><div><h3>Etkileri gör</h3><p>Bir değişiklik hangi maddeleri etkiler?</p></div></button>
    <button class="card quick-card" data-act="go" data-arg="check"><div class="quick-icon">✓</div><div><h3>Çıktıları indir</h3><p>Word ve PDF belgeleri</p></div></button>
  </div>

  ${(S.drafts || []).filter((d) => !d.is_current).length ? `<div class="card" style="margin-top:16px"><div class="card-head"><div><h3>Yarım kalan taslaklar</h3>
    <div class="card-sub">En az bir değişiklik yazılmış çalışmalar otomatik olarak saklanır.</div></div></div>
    ${draftRowsHTML((S.drafts || []).filter((d) => !d.is_current).slice(0, 5))}</div>` : ''}

  <div class="card" style="margin-top:16px"><div class="card-head"><h3>Kayıtlı çalışmalarım</h3>${saved.length ? '<button class="text-link" data-act="go" data-arg="history">Tümü →</button>' : ''}</div>
    ${saved.map((w) => `<div class="list-row"><div class="row-main"><strong>${esc(w.name)}</strong><small>${esc(w.saved_at)}</small></div><button class="btn btn-ghost btn-sm" data-act="loadWs" data-arg="${esc(w.workspace_id)}">Aç →</button></div>`).join('')
      || '<div class="empty" style="padding:22px">Henüz kayıtlı çalışmanız yok. Kontrol ve Çıktılar sayfasında son kontrolden sonra "Çalışmayı kaydet" ile saklayabilirsiniz.</div>'}</div>

  <div class="steps-strip">
    <span><b>1</b>Maddeyi seçin</span><i>→</i><span><b>2</b>Değişikliği yazın</span><i>→</i><span><b>3</b>Kontrolü inceleyin</span><i>→</i><span><b>4</b>Onaylayıp indirin</span>
  </div>`;
}

function actionPill(l) {
  const a = l.turn_action;
  const cls = a === 'RED_WALL_BLOCKED' ? 'red' : /APPROVED|ONAYLANDI|ALL_COMPLETED|DRAFT_UPDATED/.test(a) ? 'green' : '';
  return pill(ACTION_LABEL[a] || a || 'İşlem', cls);
}

/* =====================================================================
   MEVZUAT SOHBETİ
   Kaynak gösterimli soru-cevap ve fikir danışma. Cevaptaki [K#] etiketleri tıklanabilir;
   fikir danışmada "masada dene" önerisi Değişiklik Masası'nda yeni çalışma başlatır.
   ===================================================================== */
const CHAT_EXAMPLES = {
  info: ['Lisans öğrencileri için azami öğrenim süresi ne kadar?', 'Ek sınav hakkı kaç defa kullanılabilir?', 'Çift ana dal başvuru koşulları nelerdir?'],
  idea: ['Lisans yönetmeliğinde azami süreyi bir yıl uzatsak ne olur?', 'Çift ana dal için not ortalaması şartını 2,50\'ye düşürebilir miyiz?']
};
const ASSESS = { UYGUN: ['Yapılabilir görünüyor', 'green'], DIKKAT: ['Dikkat gerektiriyor', 'amber'], UYGUN_DEGIL: ['Uygun değil', 'red'] };

async function loadChatList() {
  try { const r = await api('/api/chat/conversations'); ui.chat.list = r.conversations || []; ui.chat.loaded = true; } catch (_) { ui.chat.loaded = true; }
  if (ui.page === 'chat') render();
}

// Cevap metni: önce kaçışlanır, sonra **kalın** ve "- " listeleri eklenir.
// Kaynak etiketleri ([K1] gibi) metinde gösterilmez; kaynaklar cevabın altındaki açılır listede yer alır.
function chatTextHTML(text) {
  const clean = String(text || '').replace(/\s*\[K\d+\]/g, '');
  const inline = (s) => esc(s).replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>');
  const out = [];
  let list = [];
  const flush = () => { if (list.length) { out.push(`<ul>${list.map((li) => `<li>${inline(li)}</li>`).join('')}</ul>`); list = []; } };
  clean.split('\n').forEach((line) => {
    const t = line.trim();
    if (/^[-•*]\s+/.test(t)) list.push(t.replace(/^[-•*]\s+/, ''));
    else { flush(); if (t) out.push(`<p>${inline(t)}</p>`); }
  });
  flush();
  return out.join('');
}

function proposalHTML(p, idx) {
  const a = ASSESS[p.degerlendirme] || ASSESS.DIKKAT;
  let foot;
  if (p.status === 'MASADA_ACILDI') foot = `<div class="actions">${p.masa_sonucu === 'RED_WALL_BLOCKED' ? pill('Masada Kırmızı Duvar\'a takıldı', 'red') : pill('Masada açıldı', 'green')}<button class="btn btn-outline btn-sm" data-act="go" data-arg="editor">Masaya git →</button><button class="btn btn-ghost btn-sm" data-act="chatStartDraft" data-arg="${idx}">Tekrar dene</button></div>`;
  else if (p.status === 'REDDEDILDI') foot = `<div class="actions">${pill('Denenmedi', '')}<button class="btn btn-ghost btn-sm" data-act="chatStartDraft" data-arg="${idx}">Yine de masada dene</button></div>`;
  else foot = `<div class="actions"><button class="btn btn-primary btn-sm" data-act="chatStartDraft" data-arg="${idx}">Evet, masada dene</button><button class="btn btn-ghost btn-sm" data-act="chatDecline" data-arg="${idx}">Hayır</button></div>`;
  return `<div class="proposal"><div class="proposal-head">${pill(a[0], a[1])}<strong>Bu değişikliği Değişiklik Masası'nda denemek ister misiniz?</strong></div>
    <div class="proposal-body"><small>${esc(p.label)}</small><p>“${esc(p.talimat)}”</p></div>${foot}</div>`;
}

function chatMessageHTML(m, idx) {
  if (m.role === 'user') return `<div class="msg user"><div class="bubble">${nl2br(m.content)}</div></div>`;
  const notice = m.yeterli_bilgi === false ? `<div class="chat-note">Bu soru için yüklü mevzuatta yeterli dayanak bulunamadı.</div>` : '';
  const assess = !m.proposal && m.niyet === 'DEGISIKLIK_FIKRI' && m.degerlendirme ? `<div style="margin-top:8px">${pill((ASSESS[m.degerlendirme] || [''])[0], (ASSESS[m.degerlendirme] || ['', ''])[1])}</div>` : '';
  const srcs = m.kaynaklar || [];
  const open = ui.chat.openSources.has(idx);
  const src = srcs.length ? `<button class="text-link chat-src-link" data-act="chatToggleSources" data-arg="${idx}">${srcs.length} kaynak madde ${open ? '▴' : '▾'}</button>` : '';
  const sec = m.metrics?.total_ms ? `<span>${(m.metrics.total_ms / 1000).toFixed(0)} sn</span>` : '';
  const list = open ? `<div class="source-list">${srcs.map((s) => `<button class="source-item" data-act="chatOpenSource" data-arg="${idx}|${esc(s.label)}">
      <span class="source-main"><strong>${esc(s.madde_no)} — ${esc(s.madde_basligi || 'Başlıksız')}</strong>
      <small>${s.degistirilemez ? '🔒 ' : ''}${esc(s.mevzuat_adi)}</small></span></button>`).join('')}</div>` : '';
  return `<div class="msg"><div class="msg-avatar">✳</div><div class="bubble">
    ${chatTextHTML(m.content)}${notice}${assess}
    ${m.proposal ? proposalHTML(m.proposal, idx) : ''}
    <div class="msg-meta">${src}${sec}</div>${list}</div></div>`;
}

function renderChat(v) {
  if (!ui.chat.loaded) loadChatList();
  const msgs = ui.chat.conv?.messages || [];
  const welcome = !msgs.length && !ui.chat.sending;
  const stream = welcome
    ? `<div class="msg"><div class="msg-avatar">✳</div><div class="bubble">
        <p>Merhaba! ODTÜ ve YÖK mevzuatı hakkında sorularınızı yanıtlıyorum. Her cevabın altında dayandığı maddeleri görebilirsiniz.</p>
        <p>Bir değişiklik fikriniz varsa da sorabilirsiniz: üst normlara uygun olup olmadığını ve hangi maddeleri etkileyeceğini değerlendirip isterseniz Değişiklik Masası'nda deneriz.</p></div></div>`
    : msgs.map(chatMessageHTML).join('');
  const pendingUser = ui.chat.sending ? `<div class="msg user"><div class="bubble">${nl2br(ui.chat.pendingText)}</div></div>
    <div class="msg"><div class="msg-avatar">✳</div><div class="bubble" id="chatLive">${chatLiveHTML()}</div></div>` : '';
  const list = ui.chat.list || [];
  const prevScroll = $('#chatStream')?.scrollTop;
  v.innerHTML = `
  <div class="page-head"><div><div class="eyebrow">YAPAY ZEKÂ DESTEKLİ SORU-CEVAP</div><h1>Mevzuat Sohbeti</h1></div>
    <div class="actions"><button class="btn btn-outline btn-sm" data-act="chatNew">＋ Yeni sohbet</button></div></div>
  <div class="chat-layout">
    <section class="card chat-main">
      <div class="card-head chat-head"><div><strong>${esc(ui.chat.conv?.title || 'Yeni sohbet')}</strong><div class="card-sub">Cevaplar bilgilendirme amaçlıdır; resmî hukuki görüş yerine geçmez.</div></div></div>
      <div class="chat-stream" id="chatStream">${stream}${pendingUser}</div>
      <div class="composer"><div class="composer-row"><textarea id="chatInput" placeholder="Sorunuzu yazın... (ör. Azami süre sonunda kaç ek sınav hakkı var?)" ${ui.chat.sending ? 'disabled' : ''}>${esc(ui.chat.draft || '')}</textarea>
        <button class="btn btn-primary btn-sm composer-send" data-act="chatSend" ${ui.chat.sending ? 'disabled' : ''}>Gönder ↑</button></div>
        ${welcome ? `<div class="chips composer-chips">${[...CHAT_EXAMPLES.info, ...CHAT_EXAMPLES.idea].map((q) => `<button class="chip" data-act="chatAskExample" data-arg="${esc(q)}">${esc(q)}</button>`).join('')}</div>` : ''}</div>
    </section>
    <aside class="chat-aside">
      <div class="card"><div class="card-head"><h3>Sohbetlerim</h3></div>
        ${list.map((c) => `<div class="list-row conv-row ${c.conversation_id === ui.chat.convId ? 'active' : ''}"><button class="row-main conv-open" data-act="chatOpen" data-arg="${esc(c.conversation_id)}" title="${esc(c.title)}">${esc(c.title)}</button>
          <button class="btn btn-ghost btn-sm" data-act="chatDelete" data-arg="${esc(c.conversation_id)}" title="Sohbeti sil">×</button></div>`).join('')
          || '<div class="empty" style="padding:14px">Henüz sohbetiniz yok.</div>'}</div>
    </aside>
  </div>`;
  const st = $('#chatStream');
  if (st && ui.chat.scrollBottom) { st.scrollTop = st.scrollHeight; ui.chat.scrollBottom = false; }
  else if (st && prevScroll !== undefined) st.scrollTop = prevScroll;
  if (!ui.chat.sending) $('#chatInput')?.focus({ preventScroll: true });
}

// Akış sırasındaki geçici asistan balonu: cevap gelmeye başlayana kadar aşama bilgisi,
// sonra gelen metin (nihai, doğrulanmış mesaj gelince sohbet yeniden çizilir).
const TYPE_CARET = '⁣';  // görünmez işaret: imlecin metindeki yeri

function chatLiveHTML() {
  const live = ui.chat.live || { status: '', shown: '' };
  const sec = `<span id="chatSec">${live.started ? `· ${Math.round((Date.now() - live.started) / 1000)} sn` : ''}</span>`;
  if (!live.shown) return `<div class="typing"><span class="spinner"></span> ${esc(live.status || 'Hazırlanıyor')}... ${sec}</div>`;
  // Yarım kalmış biçim parçaları bir an ham görünmesin: sondaki açık "**" ve "[K.." gizlenir
  let t = live.shown.replace(/\s*\[K?\d*$/, '');
  if (((t.match(/\*\*/g) || []).length) % 2 === 1) t = t.replace(/\*\*(?!.*\*\*)/s, '');
  t = t.replace(/\*$/, '');
  const body = chatTextHTML(t + TYPE_CARET).replace(TYPE_CARET, '<span class="type-caret"></span>');
  return `${body}<div class="typing chat-live-status"><span class="spinner"></span> ${esc(live.status)} ${sec}</div>`;
}

// Daktilo tamponu: sunucudan düzensiz paketlerle gelen metin (live.target) ekrana kare kare,
// harf harf (live.shown) yansıtılır. Hız tampondaki birikime göre ayarlanır; böylece ekran
// gerçek akışın en fazla ~0,2 sn gerisinde kalır ve toplam süre değişmez.
const TYPE_BASE_CPS = 35;     // birikim yokken saniyedeki harf
const TYPE_CATCHUP = 5;       // birikimdeki her harf için ek hız (harf/sn)
const TYPE_DRAIN_CATCHUP = 14; // akış bittiğinde kalan metni hızla tamamlamak için

function chatTypeStep(ts) {
  const live = ui.chat.live;
  if (!live) return;
  const dt = live.lastTs ? Math.min(ts - live.lastTs, 100) / 1000 : 0;
  live.lastTs = ts;
  const backlog = live.target.length - live.shown.length;
  if (backlog > 0) {
    const cps = TYPE_BASE_CPS + backlog * (live.draining ? TYPE_DRAIN_CATCHUP : TYPE_CATCHUP);
    live.carry += cps * dt;
    const n = Math.min(backlog, Math.floor(live.carry));
    if (n > 0) {
      live.carry -= n;
      live.shown = live.target.slice(0, live.shown.length + n);
      updateChatLive();
    }
  }
  if (live.shown.length < live.target.length) live.raf = requestAnimationFrame(chatTypeStep);
  else {
    live.raf = null; live.lastTs = 0; live.carry = 0;
    if (live.onDrained) { const f = live.onDrained; live.onDrained = null; f(); }
  }
}

function chatTypeKick() {
  const live = ui.chat.live;
  if (live && !live.raf && live.shown.length < live.target.length) live.raf = requestAnimationFrame(chatTypeStep);
}

// Akış bitti: kalan metni hızla yaz, en geç 1,5 sn sonra devam et (sekme arka plandaysa rAF durur)
function chatTypeDrain() {
  const live = ui.chat.live;
  if (!live || live.shown.length >= live.target.length) return Promise.resolve();
  live.draining = true;
  return new Promise((resolve) => {
    const timer = setTimeout(() => { live.onDrained = null; resolve(); }, 1500);
    live.onDrained = () => { clearTimeout(timer); resolve(); };
    chatTypeKick();
  });
}

function chatTypeStop() {
  const live = ui.chat.live;
  if (live && live.raf) cancelAnimationFrame(live.raf);
  if (live) { live.raf = null; live.onDrained = null; }
}

function updateChatLive() {
  const el = $('#chatLive');
  if (!el) return;
  const st = $('#chatStream');
  const nearBottom = st ? st.scrollHeight - st.scrollTop - st.clientHeight < 80 : false;
  el.innerHTML = chatLiveHTML();
  if (st && nearBottom) st.scrollTop = st.scrollHeight;
}

// /api/chat/ask_stream (SSE) yanıtını okur; her olay için onEvent(tür, veri) çağrılır, "done" verisi döner.
async function chatAskStream(body, onEvent) {
  let res;
  try {
    res = await fetch('/api/chat/ask_stream', { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' }, body: JSON.stringify(body) });
  } catch (_) { throw new ApiError('Sunucuya ulaşılamadı. Sunucunun çalıştığından emin olun.'); }
  if (res.status === 401) { let d = null; try { d = await res.json(); } catch (_) { /* yok */ } showLogin(sessionClosedMessage(d)); throw new ApiError('Oturum kapandı.'); }
  if (!res.ok || !res.body) {
    let data = null; try { data = await res.json(); } catch (_) { /* yok */ }
    throw new ApiError((data && typeof data.detail === 'string' && data.detail) || 'İşlem tamamlanamadı.');
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder('utf-8');
  let buf = '', done = null;
  const handle = (block) => {
    let ev = 'message'; const lines = [];
    block.split('\n').forEach((l) => { if (l.startsWith('event:')) ev = l.slice(6).trim(); else if (l.startsWith('data:')) lines.push(l.slice(5).replace(/^ /, '')); });
    if (!lines.length) return;  // ": canli" gibi yorum satırları
    let data; try { data = JSON.parse(lines.join('\n')); } catch (_) { return; }
    if (ev === 'error') throw new ApiError(data.detail || 'Cevap üretilemedi.');
    if (ev === 'done') done = data; else onEvent(ev, data);
  };
  for (;;) {
    const { value, done: end } = await reader.read();
    if (value) buf += decoder.decode(value, { stream: true });
    buf = buf.replace(/\r\n/g, '\n');
    let i;
    while ((i = buf.indexOf('\n\n')) !== -1) { const block = buf.slice(0, i); buf = buf.slice(i + 2); handle(block); }
    if (end) break;
  }
  if (buf.trim()) handle(buf);
  if (!done) throw new ApiError('Bağlantı cevap tamamlanmadan kesildi. Cevap birazdan sohbet geçmişinde görünebilir.');
  return done;
}

async function chatSend(text) {
  const msg = (text || '').trim();
  if (!msg || ui.chat.sending) return;
  ui.chat.sending = true; ui.chat.pendingText = msg; ui.chat.draft = ''; ui.chat.focusIdx = null; ui.chat.scrollBottom = true;
  ui.chat.live = { status: 'Mesaj gönderiliyor', target: '', shown: '', started: Date.now(), raf: null, lastTs: 0, carry: 0, draining: false, onDrained: null };
  render();
  const timer = setInterval(() => { const el = $('#chatSec'); if (el) el.textContent = `· ${Math.round((Date.now() - ui.chat.live.started) / 1000)} sn`; }, 1000);
  let res = null;
  try {
    res = await chatAskStream({ message: msg, conversation_id: ui.chat.convId }, (ev, data) => {
      if (ev === 'status') { ui.chat.live.status = data.text || ui.chat.live.status; updateChatLive(); }
      else if (ev === 'delta') { ui.chat.live.target += data.text || ''; chatTypeKick(); }
    });
    await chatTypeDrain();
  }
  catch (err) { if (err.message !== 'Oturum kapandı.') toast(err.message, 'error'); ui.chat.draft = msg; }
  finally { clearInterval(timer); chatTypeStop(); ui.chat.sending = false; }
  if (res) {
    ui.chat.conv = res.conversation; ui.chat.convId = res.conversation.conversation_id; ui.chat.list = res.conversations || ui.chat.list;
  }
  ui.chat.scrollBottom = true;
  if (ui.page === 'chat') render();
  // "evet" gibi bir cevapla bekleyen öneri kabul edildiyse masada çalışma başlatılır
  const last = res?.conversation?.messages?.slice(-1)[0];
  if (last && last.start_draft_for != null) chatStartDraft(last.start_draft_for);
}

async function chatStartDraft(idx) {
  const m = ui.chat.conv?.messages?.[Number(idx)];
  if (!m || !m.proposal) return;
  const hasWork = S.has_active_article || S.selected_mevzuat_id || Object.keys(S.package_decisions || {}).length;
  if (hasWork) {
    const saved = (S.work_stage || 0) >= 4;
    const yes = await confirmBox('Masada yeni çalışma başlatılsın mı?',
      saved ? 'Masadaki açık çalışmanız "Yarım kalan taslaklar" listesinde saklı; daha sonra kaldığınız yerden devam edebilirsiniz.'
        : 'Masadaki açık çalışmada henüz değişiklik yazılmadığı için taslak olarak saklanmayacak.', 'Başlat', !saved);
    if (!yes) return;
  }
  const r = await busy('Masada taslak hazırlanıyor...', `${m.proposal.label} · değişiklik yazılıyor ve üst norm denetimi yapılıyor`,
    () => api('/api/chat/start_draft', { conversation_id: ui.chat.convId, message_index: Number(idx) }));
  if (!r) return;
  ui.chat.conv = r.conversation;
  Object.assign(ui, { cmd: '', quote: '', manual: false, articleSearch: '', dismissedBanner: null });
  ui.adaptFailures.clear();
  S = r.state;
  navigate('editor'); render();
  if ((S.work_stage || 0) >= 4) toast('Değişiklik masada açıldı ve taslaklara kaydedildi.', 'success');
  else if (S.last_turn?.turn_action === 'RED_WALL_BLOCKED') toast('Madde masada açıldı ancak Kırmızı Duvar değişikliği durdurdu; gerekçesi ekranda.', 'error');
  else toast('Madde masada açıldı.', '');
}

async function chatOpenSource(idx, label) {
  const m = ui.chat.conv?.messages?.[Number(idx)];
  const s = [...(m?.kaynaklar || []), ...(m?.diger_kaynaklar || [])].find((x) => x.label === label);
  if (!s) return;
  ui.chat.focusIdx = Number(idx); ui.chat.focusLabel = label;
  if (!ui.docCache[s.mevzuat_id]) {
    const d = await busy('Madde açılıyor...', '', () => api(`/api/library/document?mevzuat_id=${encodeURIComponent(s.mevzuat_id)}`));
    if (!d) return;
    ui.docCache[s.mevzuat_id] = d;
  }
  const doc = ui.docCache[s.mevzuat_id];
  const art = (doc.maddeler || []).find((x) => x.madde_id === s.madde_id);
  render();
  openModal(`<div class="modal-head"><div><div class="mini-label" style="margin:0">${esc(LEVEL[s.norm_seviyesi] || '')}${s.degistirilemez ? ' · 🔒 değiştirilemez' : ''}</div>
      <h2>${esc(s.madde_no)} — ${esc(s.madde_basligi || 'Başlıksız')}</h2><div class="card-sub">${esc(s.mevzuat_adi)}</div></div><button class="close" data-act="closeModal">×</button></div>
    <div class="source-text">${art ? nl2br(art.tam_metin) : '<div class="empty">Madde metni bulunamadı.</div>'}</div>
    <div class="modal-foot"><button class="btn btn-outline" data-act="chatOpenInLibrary" data-arg="${esc(s.mevzuat_id)}">Belgeyi Kütüphanede aç</button><button class="btn btn-primary" data-act="closeModal">Kapat</button></div>`);
}

/* =====================================================================
   DEĞİŞİKLİK MASASI
   ===================================================================== */
function renderEditor(v) {
  const st = currentStage();
  let body = '';
  if (st === 1) body = editorDocPicker();
  else if (st === 2) body = editorArticlePicker();
  else if (st === 6) body = editorDoneHTML();
  else body = editorCompare();
  v.innerHTML = `
  <div class="page-head"><div><div class="eyebrow">MEVZUAT DEĞİŞİKLİĞİ</div><h1>Değişiklik Masası</h1>
    <p>Maddeyi seçin, değişikliği yazın, sonucu inceleyip onaylayın.</p></div>
    <div class="actions">${st > 1 ? '<button class="btn btn-outline btn-sm" data-act="saveWsModal">💾 Kaydet</button><button class="btn btn-ghost btn-sm" data-act="newWork">＋ Yeni çalışma</button>' : ''}</div></div>
  ${stepperHTML()}
  ${body}`;
  bindEditorDom();
}

/* ---- Adım 6: tüm kararlar verildi ---- */
function editorDoneHTML() {
  return `<div class="card done-card"><div><h3>Tüm kararlar verildi</h3>
    <div class="card-sub">Son kontrolü yapıp Word / PDF çıktılarını indirebilirsiniz.</div></div>
    <button class="btn btn-primary" data-act="go" data-arg="check">Kontrol ve çıktılara git →</button></div>`;
}

/* ---- Taslaklar (en az bir değişiklik üretilmiş, yarım kalan çalışmalar) ---- */
function draftRowsHTML(drafts) {
  return drafts.map((d) => `<div class="list-row"><div class="row-main"><strong>${esc(d.name)}</strong>
      <small>${esc(d.updated_at)} · ${esc(d.origin)}${d.approved_count ? ` · ${d.approved_count} onaylı madde` : ''}</small></div>
      <div class="actions">${pill(`${d.stage}/6 · ${STEPS[d.stage - 1] || ''}`, d.stage >= 5 ? 'green' : 'blue')}
      <button class="btn btn-primary btn-sm" data-act="resumeDraft" data-arg="${esc(d.draft_id)}">Devam et →</button>
      <button class="btn btn-ghost btn-sm" data-act="deleteDraft" data-arg="${esc(d.draft_id)}" title="Taslağı sil">Sil</button></div></div>`).join('');
}

/* ---- Adım 1: Mevzuat seçimi ---- */
function editorDocPicker() {
  const groups = [1, 2, 3, 4].map((level) => {
    const docs = (CORPUS.documents || []).filter((d) => d.norm_seviyesi === level);
    if (!docs.length) return '';
    return `<div class="doc-group"><div class="doc-group-head">${lvl(level)}${level <= 2 ? '<span class="card-sub" style="margin:0">· üst norm, yalnızca incelenebilir</span>' : ''}</div>
      <div class="doc-list">${docs.map(docRow).join('')}</div></div>`;
  }).join('');
  const drafts = S.drafts || [];
  return `
  ${bannerHTML()}
  ${drafts.length ? `<div class="card" style="margin-bottom:16px"><div class="card-head"><div><h3>Yarım kalan taslaklarınız</h3>
    <div class="card-sub">Kaldığınız yerden devam edin ya da aşağıdan yeni bir değişiklik başlatın.</div></div></div>
    ${draftRowsHTML(drafts)}</div>` : ''}
  <div class="card composer-hero"><div class="mini-label">Yeni değişiklik</div><h3 style="margin-bottom:10px">Ne değiştirmek istiyorsunuz?</h3>
  ${composerHTML('Örn. Lisans yönetmeliği 35. maddeye, başvuruların elektronik ortamda alınacağını ekle.', ['Lisans yönetmeliğinde azami öğrenim süresini değiştir', 'Ek sınav başvurularının elektronik ortamda alınacağını ekle'])}</div>
  <div class="card" style="margin-top:16px"><div class="card-head"><h3>Mevzuat Listesi</h3></div>${groups}</div>`;
}
function docRow(d) {
  const locked = !!d.degistirilemez;
  return `<button class="doc-row" data-act="selectDoc" data-arg="${esc(d.mevzuat_id)}" title="${esc(d.mevzuat_adi)}">
    <span class="doc-row-icon">${locked ? '🔒' : '▤'}</span><span class="doc-row-name">${esc(d.mevzuat_adi)}</span>
    <span class="doc-row-count">${d.article_count} madde</span></button>`;
}

/* ---- Adım 2: Madde seçimi ---- */
function editorArticlePicker() {
  const doc = S.selected_document_view || {};
  const pre = S.preselected_article;
  const locked = (doc.maddeler || []).length && isLockedId(doc.maddeler[0].madde_id);
  const preArt = pre ? ((doc.maddeler || []).find((m) => m.madde_id === pre.madde_id) || pre) : null;
  const focus = preArt ? `<div class="focus-card select" id="focus-main" data-act="preselect" data-arg="${esc(preArt.madde_id)}" title="Seçimi kaldırmak için tıklayın"><div class="focus-top"><span class="focus-chip">Seçili madde</span></div>
      ${preArt.bolum ? `<div class="pdf-bolum">${esc(preArt.bolum)}</div>` : ''}<div class="pdf-art-title">${esc(articleTitle(preArt))}</div>
      <div class="pdf-art-body">${esc(preArt.tam_metin)}</div></div>` : '';
  return `
  ${bannerHTML()}
  ${locked ? `<div class="banner amber"><h4>Bu belge bir üst normdur</h4>Kanun ve YÖK çerçeve düzenlemeleri üniversite tarafından değiştirilemez. Maddeleri inceleyebilir, bunlara dayanan ODTÜ düzenlemelerinde değişiklik yapabilirsiniz.</div>` : ''}
  <div class="picker">
    <div class="card"><div class="card-head" style="align-items:flex-start"><div><div class="mini-label">${esc(LEVEL[doc.norm_seviyesi] || '')}</div><h3>${esc(doc.mevzuat_adi)}</h3>
      <div class="card-sub">${doc.article_count || 0} madde</div></div></div>
      <button class="btn btn-ghost btn-sm" data-act="selectDoc" data-arg="" style="padding-left:0">← Başka belge seç</button>
      <div class="searchbar" style="margin-top:8px"><input class="input" id="articleSearch" placeholder="Madde no, başlık veya metinde ara..." value="${esc(ui.articleSearch)}"></div>
      <div class="article-list" id="articleList">${articleListHTML(doc.maddeler || [], S.preselected_madde_id)}</div></div>
    <div>
      ${viewerHTML('main', 'Belge önizleme', pre ? pill(`Seçili: ${pre.madde_no}`, 'blue') : pill('Değiştirmek istediğiniz maddeye tıklayın'),
        docPageHTML(doc.mevzuat_adi, doc.maddeler || [], pre ? pre.madde_id : null, focus, { clickable: true }))}
      ${locked ? '' : `<div style="margin-top:14px">${pre
        ? `<div class="mini-label">${esc(pre.madde_no)} maddesinde ne değişsin?</div>${composerHTML('Örn. Başvuruların elektronik ortamda alınacağını ve sonuçların ilan edileceğini ekle.', ['Başvuruların elektronik ortamda alınacağını ekle', 'Bu fıkrayı daha anlaşılır hale getir', 'Bu maddenin etkisi nedir?'])}`
        : `<div class="mini-label">Ya da madde numarasıyla doğrudan yazın</div>${composerHTML('Örn. 10. maddeye, başvuruların dönem başında ilan edileceğini ekle.', [])}`}</div>`}
    </div>
  </div>`;
}
function articleListHTML(maddeler, selectedId) {
  const q = trLower(ui.articleSearch);
  const rows = maddeler.filter((m) => !q || trLower(`${m.madde_no} ${m.madde_basligi} ${m.tam_metin}`).includes(q));
  if (!rows.length) return '<div class="empty">Aramanızla eşleşen madde yok.</div>';
  return rows.map((m) => `<button class="article-item ${m.madde_id === selectedId ? 'active' : ''}" data-act="preselect" data-arg="${esc(m.madde_id)}">
    <strong>${esc(m.madde_no)} — ${esc(m.madde_basligi || 'Başlıksız')}</strong></button>`).join('');
}

/* ---- Adım 3-6: Karşılaştırma, onay ve bağlı maddeler ---- */
function editorCompare() {
  const cv = S.comparison_view;
  if (!cv || !cv.document_bundle) return `${bannerHTML()}<div class="card empty"><h3>Açık madde yok</h3><button class="btn btn-primary" data-act="newWork">Yeni çalışma başlat</button></div>`;
  const b = cv.document_bundle;
  const ta = b.target_article || {};
  const cur = cv.current_version || {};
  const versions = S.versions || [];
  const idx = S.active_version_index || 0;
  const isCascade = S.primary_approved && S.active_madde_id !== S.primary_madde_id;
  const locked = isLockedId(S.active_madde_id);
  const decided = S.package_decisions?.[S.active_madde_id]?.decision;
  const adapting = !decided && (S.needs_llm_adaptation_for === S.active_madde_id || ui.adaptingIds.has(S.active_madde_id)) && versions.length <= 1;
  // Belgenin tamamı (önbellekte yoksa arka planda yüklenir; o sırada komşu maddeler gösterilir)
  const fullDoc = ui.docCache[b.mevzuat_id];
  if (!fullDoc) setTimeout(() => ensureDoc(b.mevzuat_id), 0);
  const articles = fullDoc ? fullDoc.maddeler : [...(b.previous_articles || []), ta, ...(b.next_articles || [])];
  const note = fullDoc ? '' : 'Belgenin tamamı yükleniyor...';
  const changed = {};
  Object.values(S.package_decisions || {}).forEach((d) => {
    if (d.decision === 'ONAYLANDI' && d.madde_id !== S.active_madde_id && d.proposed_text) changed[d.madde_id] = d.proposed_text;
  });
  const stats = cv.split_diff?.stats || {};
  const hasDraft = idx > 0 || versions.length > 1;
  const bolumHTML = ta.bolum ? `<div class="pdf-bolum">${esc(ta.bolum)}</div>` : '';
  const leftFocus = `<div class="focus-card left" id="focus-left"><div class="focus-top"><span class="focus-chip">Odak madde — orijinal (v0)</span></div>
    ${bolumHTML}<div class="pdf-art-title">${esc(articleTitle(ta))}</div>
    <div class="pdf-art-body">${cv.split_diff?.left_html || esc(cv.original_version?.draft_text)}</div></div>`;
  let rightBody;
  if (adapting) rightBody = '<div class="empty" style="font-family:Inter,sans-serif"><span class="spinner"></span><p>Onaylanan ana maddeye göre uyum taslağı hazırlanıyor...</p></div>';
  else if (ui.manual) rightBody = `<textarea id="manualText">${esc(cur.draft_text)}</textarea>
    <div style="display:flex;gap:8px;margin-top:8px;font-family:Inter,sans-serif"><input id="manualNote" class="input" placeholder="Değişiklik notu (isteğe bağlı)">
    <button class="btn btn-outline btn-sm" data-act="toggleManual">Vazgeç</button><button class="btn btn-success btn-sm" data-act="saveManual">Denetle ve kaydet</button></div>`;
  else rightBody = `<div class="pdf-art-body" id="draftPane">${hasDraft ? (cv.split_diff?.right_html || esc(cur.draft_text)) : esc(cur.draft_text)}</div>`;
  const rightFocus = `<div class="focus-card right" id="focus-right"><div class="focus-top"><span class="focus-chip">Odak madde — ${esc(cur.version_label || 'v0')}</span>
    ${locked || adapting || ui.manual ? '' : '<button class="focus-btn" data-act="toggleManual">✎ Metni elle düzenle</button>'}</div>
    ${bolumHTML}<div class="pdf-art-title">${esc(articleTitle(ta))}</div>${rightBody}</div>`;

  return `
  ${S.primary_approved ? dominoPanelHTML() : ''}
  ${bannerHTML()}
  <div class="ws-head">
    <div><div class="mini-label">${esc(b.mevzuat_adi)}</div>
      <div class="ws-title">${esc(ta.madde_no)} — ${esc(ta.madde_basligi || '')}</div>
      <div class="actions" style="margin-top:6px">${isCascade ? pill('Bağlı madde', 'blue') : ''} ${locked ? pill('Üst norm · değiştirilemez', 'amber') : ''}
        ${decided ? pill(decided === 'ONAYLANDI' ? 'Onaylandı' : 'Orijinal korundu', decided === 'ONAYLANDI' ? 'green' : 'red') : ''}</div></div>
    <div class="toolbar">
      <button class="btn btn-outline btn-sm" data-act="undo" ${idx <= 0 ? 'disabled' : ''} title="Bir önceki versiyona dön">↶ Geri al</button>
      <button class="btn btn-outline btn-sm" data-act="redo" ${idx >= versions.length - 1 ? 'disabled' : ''} title="Sonraki versiyona geç">↷ İleri al</button>
    </div>
  </div>
  ${versions.length > 1 ? `<div class="version-strip" style="margin-bottom:12px"><span class="card-sub" style="margin:4px 6px 0 0">Sürümler:</span>${versions.map((ver) => `<button class="version-chip ${ver.is_active ? 'active' : ''} ${ver.is_approved ? 'approved' : ''}" data-act="selectVersion" data-arg="${ver.index}" title="${esc(ver.user_instruction)}">${esc(ver.version_label)}</button>`).join('')}</div>` : ''}

  <div class="compare">
    ${viewerHTML('left', 'Orijinal belge (v0 — yürürlükteki hali)', pill(`−${stats.removed_words || 0}`, 'red'), docPageHTML(b.mevzuat_adi, articles, S.active_madde_id, leftFocus, { note }))}
    ${viewerHTML('right', `Güncel taslak (${esc(cur.version_label || 'v0')})`, pill(`+${stats.added_words || 0}`, 'green'), docPageHTML(b.mevzuat_adi, articles, S.active_madde_id, rightFocus, { note, changed }))}
  </div>
  ${!hasDraft && !locked && !adapting ? '<div class="card-sub" style="margin-top:10px">İpucu: Sağdaki metinden bir bölümü fareyle seçerseniz değişiklik yalnızca o bölüme uygulanır.</div>' : ''}

  ${locked || S.all_cascade_completed ? '' : `<div style="margin-top:14px">${composerHTML(
    idx > 0 ? 'Taslakta başka ne değişsin?' : 'Bu maddede ne değişsin? Örn. "Başvuruların elektronik ortamda alınacağını ekle"',
    idx > 0 ? ['Daha sade yaz', 'Son değişikliği geri al'] : [])}</div>`}

  ${decisionBarHTML(isCascade, idx, locked, adapting)}

  ${impactLineHTML()}`;
}

function decisionBarHTML(isCascade, idx, locked, adapting) {
  if (locked || S.all_cascade_completed) return '';
  if (!isCascade && S.primary_approved) return '';
  // H2: Kırmızı Duvar'a takılmış metin onaylanamaz (sunucu da reddeder)
  const curVer = S.comparison_view?.current_version || {};
  const redWall = curVer.conflict_level === 'BLOKLAYICI_KIRMIZI_DUVAR';
  const canApprove = (isCascade ? !adapting : idx > 0) && !redWall;
  const decided = isCascade ? S.package_decisions?.[S.active_madde_id]?.decision : null;
  const sub = redWall
    ? `Bu metin üst norm denetiminde Kırmızı Duvar'a takıldı${curVer.ihlal_edilen_ust_norm_id ? ` (${esc(curVer.ihlal_edilen_ust_norm_id)})` : ''}; onaylanamaz. Metni düzeltin, başka bir versiyon seçin veya orijinal metni koruyun.`
    : isCascade
    ? (decided ? `Kararınız: ${decided === 'ONAYLANDI' ? 'düzenleme onaylandı' : 'orijinal metin korundu'}. İsterseniz değiştirebilirsiniz.`
      : adapting ? 'Uyum önerisi hazırlanıyor. Bu maddede değişiklik gerekmiyorsa orijinal metni şimdi koruyabilirsiniz.'
        : 'Önerilen uyum metnini onaylayın ya da mevcut metni koruyun.')
    : idx > 0 ? 'Onayladığınızda bu maddeye bağlı diğer maddeler listelenir.' : 'Onaylamak için önce bir değişiklik yapın.';
  return `<div class="decision-bar"><div><strong>${isCascade ? 'Bu bağlı madde için kararınız' : 'Taslak hazır mı?'}</strong>
    <div class="card-sub">${sub}</div></div>
    <div class="actions"><button class="btn btn-danger-outline btn-sm" data-act="decide" data-arg="ONAYLANMADI">${isCascade ? 'Orijinal metni koru' : 'Değişiklikten vazgeç'}</button>
    <button class="btn btn-success" data-act="decide" data-arg="ONAYLANDI" ${canApprove ? '' : 'disabled'}>✓ Düzenlemeyi onayla</button></div></div>`;
}

function impactLineHTML() {
  const ia = S.impact_analysis || {};
  const n = ia.total_affected_count ?? (ia.direct_dependents || []).length;
  if (!Object.keys(ia).length || S.primary_approved) return '';
  return `<div class="card" style="margin-top:14px;display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap">
    <div><strong>${n ? `Bu değişiklik ${n} maddeyi etkileyebilir` : 'Bu maddeye bağlı başka madde görünmüyor'}</strong>
    <div class="card-sub">${n ? 'Onayladıktan sonra bu maddeler size tek tek gösterilecek.' : 'Değişiklik yalnızca bu maddeyi etkiler.'}</div></div>
    ${n ? '<button class="btn btn-outline btn-sm" data-act="go" data-arg="impact">Etkileri gör →</button>' : ''}</div>`;
}

function dominoPanelHTML() {
  const q = S.cascade_queue || [];
  const done = q.filter((i) => ['ONAYLANDI', 'ONAYLANMADI'].includes(i.status)).length;
  const pct = q.length ? Math.round((done / q.length) * 100) : 100;
  if (S.all_cascade_completed) {
    return `<div class="banner green"><h4>Tüm kararlar verildi</h4>Şimdi son kontrolü yapıp Word / PDF çıktılarını indirebilirsiniz.
      <div style="margin-top:10px"><button class="btn btn-primary btn-sm" data-act="go" data-arg="check">Kontrol ve çıktılara git →</button></div></div>`;
  }
  return `<div class="card" style="margin-bottom:14px"><div class="card-head" style="margin-bottom:4px"><div><h3>Bağlı maddelerin uyumlaştırılması</h3>
    <div class="card-sub">Ana madde onaylandı. Bu maddeler için uyum önerileri hazırlanıyor; her birini açıp karar verin.</div></div>
    <strong style="font-size:13px">${done}/${q.length}</strong></div>
    <div class="progress"><div style="width:${pct}%"></div></div>
    ${q.map((item, i) => {
      const [label, cls] = QSTATUS[item.status] || [item.status, ''];
      const decidedItem = ['ONAYLANDI', 'ONAYLANMADI'].includes(item.status);
      const adapting = !decidedItem && (item.is_adapting || ui.adaptingIds.has(item.madde_id));
      const failed = ui.adaptFailures.has(item.madde_id) && !item.has_draft;
      return `<button class="queue-item ${item.madde_id === S.active_madde_id ? 'active' : ''}" data-act="openArticle" data-arg="${esc(item.madde_id)}">
        <span class="queue-num">${i + 1}</span><span class="row-main"><strong>${esc(item.mevzuat_adi)} — ${esc(item.madde_no)}</strong></span>
        ${adapting ? '<span class="spinner" title="Öneri hazırlanıyor"></span>' : failed ? `<span class="pill red" data-act="retryAdapt" data-arg="${esc(item.madde_id)}">Hazırlanamadı · tekrar dene</span>` : ''}
        ${pill(label, cls)}</button>`;
    }).join('')}</div>`;
}

/* ---- Bildirim bandı (son işlemin sonucu) ---- */
function bannerHTML() {
  const t = S.last_turn;
  if (!t || !t.status_message) return '';
  const key = `${t.turn_action}|${t.status_message}`;
  if (ui.dismissedBanner === key) return '';
  const close = `<button class="close" style="float:right;width:24px;height:24px;font-size:14px" data-act="dismissBanner" data-arg="${esc(key)}">×</button>`;
  if (t.turn_action === 'RED_WALL_BLOCKED') {
    const c = t.conflict_report || {};
    const a = t.advisor_response || {};
    return `<div class="banner red">${close}<h4>⛔ Bu değişiklik yapılamaz: üst norma aykırı</h4>
      <div>Taslağınız değiştirilmeden korundu. Aşağıdaki önerilerden birini kullanabilirsiniz.</div>
      ${c.gerekce ? `<details class="more"><summary>Neden?</summary><div>${esc(c.gerekce)}</div></details>` : ''}
      ${(a.onerilen_alternatifler || []).map((alt, i) => `<div class="alt-card"><div><div class="mini-label" style="margin-bottom:3px">Öneri ${i + 1}</div>${esc(alt)}</div>
        <button class="btn btn-outline btn-sm" data-act="useAlt" data-arg="${i}">Bunu kullan</button></div>`).join('')}
      ${a.hukuki_tavsiye ? `<details class="more"><summary>Hukuki tavsiye</summary><div>${esc(a.hukuki_tavsiye)}</div></details>` : ''}</div>`;
  }
  if (t.turn_action === 'TARGET_NEEDED') {
    // H6: komutun hangi maddeye ait olduğu belirlenemedi; hiçbir madde değiştirilmedi
    const cands = t.target_candidates || [];
    return `<div class="banner amber">${close}<h4>Hangi maddeyi kastettiniz?</h4>
      <div>Komutunuzun hangi maddeye uygulanacağı belirlenemedi, bu yüzden hiçbir madde değiştirilmedi. Belgeyi ve madde numarasını yazın (örn. "ODTÜ Lisans Yönetmeliği madde 35") ya da aşağıdan maddeyi açıp komutu tekrar gönderin.</div>
      ${cands.map((c) => `<div class="alt-card"><div><strong>${esc(c.mevzuat_adi)} — ${esc(c.madde_no)}</strong> ${esc(c.madde_basligi || '')}${c.degistirilemez ? ' ' + pill('Üst norm · değiştirilemez', 'amber') : ''}</div>
        ${c.degistirilemez ? '' : `<button class="btn btn-outline btn-sm" data-act="openArticleAnywhere" data-arg="${esc(c.madde_id)}">Bu maddeyi aç</button>`}</div>`).join('')}</div>`;
  }
  if (t.turn_action === 'DRAFT_UPDATED') {
    const c = t.conflict_report || {};
    const warn = c.conflict_level === 'UYARI_DUZENLEME_GEREKLI';
    const reason = t.draft_output?.degisiklik_gerekcesi;
    return `<div class="banner ${warn ? 'amber' : 'green'}">${close}<h4>${warn ? '⚠ Taslak güncellendi, dikkat edilmesi gereken bir nokta var' : '✓ Taslak güncellendi ve üst normlara uygun bulundu'}</h4>
      ${warn && c.gerekce ? `<div>${esc(c.gerekce)}</div>` : ''}
      ${reason ? `<details class="more"><summary>Değişikliğin gerekçesi</summary><div>${esc(reason)}</div></details>` : ''}</div>`;
  }
  const green = /APPROVED|ONAYLANDI|ALL_COMPLETED|CASCADE_COMPLETED|LOADED|RESUMED/.test(t.turn_action || '');
  return `<div class="banner ${green ? 'green' : 'blue'}">${close}${esc(t.status_message)}</div>`;
}

/* ---- Komut alanı ---- */
function composerHTML(placeholder, examples) {
  return `<div class="composer">
    ${ui.quote ? `<div class="quote-chip" style="margin-bottom:6px">Seçili bölüm: <span>“${esc(ui.quote)}”</span><button data-act="clearQuote" title="Seçimi kaldır">×</button></div>` : ''}
    <div class="composer-row"><textarea id="cmdInput" placeholder="${esc(placeholder)}">${esc(ui.cmd)}</textarea>
    <button class="btn btn-primary btn-sm composer-send" data-act="sendCmd">Gönder ↑</button></div>
    ${examples.length ? `<div class="chips composer-chips">${examples.map((ex) => `<button class="chip" data-act="fillCmd" data-arg="${esc(ex)}">${esc(ex)}</button>`).join('')}</div>` : ''}</div>`;
}

function bindEditorDom() {
  const pane = $('#draftPane');
  if (pane) {
    pane.addEventListener('mouseup', () => {
      const sel = (window.getSelection()?.toString() || '').trim();
      if (sel.length >= 3 && sel.length <= 1500 && sel !== ui.quote) { ui.quote = sel; render(); const c = $('#cmdInput'); if (c) c.focus(); }
    });
  }
}

/* =====================================================================
   ETKİ ANALİZİ
   ===================================================================== */
function renderImpact(v) {
  const ia = S.impact_analysis || {};
  const has = Object.keys(ia).length > 0;
  const direct = ia.direct_dependents || [];
  const indirect = ia.indirect_dependents || [];
  const uppers = (S.context_articles || []).filter((c) => c.source_type === 'graph_upper_norm');
  const ta = S.comparison_view?.document_bundle?.target_article;
  // Odak: kullanıcının grafta seçtiği madde; ilk açılışta masada açık madde varsa o madde
  if (ui.lastPage !== 'impact') ui.graphFocus = undefined;
  if (ui.graphFocus === undefined) ui.graphFocus = graphHasNode(S.active_madde_id) ? S.active_madde_id : null;
  v.innerHTML = `
  <div class="page-head"><div><div class="eyebrow">BAĞIMLILIK VE ETKİ HARİTASI</div><h1>Etki Analizi</h1>
    <p>Bir maddede yapılacak değişikliğin hangi maddeleri etkilediğini görün.</p></div>
    <div class="actions">${has ? '<button class="btn btn-outline" data-act="go" data-arg="editor">← Değişiklik Masası</button>' : ''}</div></div>
  ${has ? `
  <div class="grid grid-3">
    <div class="card"><div class="card-sub">İncelenen madde</div><h3 style="margin-top:12px">${esc(activeLabel())}</h3><div class="card-sub">${esc(ta?.madde_basligi || '')}</div></div>
    <div class="card"><div class="card-sub">Etki düzeyi</div><div style="margin-top:14px">${riskPill(ia.risk_level || ia.impact_level)}</div></div>
    <div class="card"><div class="card-sub">Etkilenen madde</div><div class="stat">${direct.length + indirect.length}</div></div>
  </div>
  <div class="grid grid-2" style="margin-top:16px">
    <div class="card"><h3>Etkilenen maddeler</h3><div class="card-sub" style="margin-bottom:12px">Bu madde değişirse gözden geçirilmesi gereken maddeler</div>
      <div class="impact-node primary"><strong>● ${esc(activeLabel())}</strong><small>Değişiklik yapılan madde</small></div>
      ${direct.length ? `<div class="impact-children">${direct.map((d) => `<div class="impact-node"><strong>${esc(d.mevzuat_adi)} — ${esc(d.madde_no)}</strong><small>${esc(d.madde_basligi || '')}</small>
        ${indirect.filter((x) => (x.aciklama || '').includes(d.madde_id)).length ? '' : ''}</div>`).join('')}
        ${indirect.map((d) => `<div class="impact-node" style="margin-left:22px;border-style:dashed"><strong>${esc(d.mevzuat_adi)} — ${esc(d.madde_no)}</strong><small>${esc(d.madde_basligi || '')} · dolaylı</small></div>`).join('')}</div>`
        : '<div class="empty">Bu maddeye dayanan başka madde bulunmadı.</div>'}</div>
    <div class="card"><h3>Uyulması gereken üst hükümler</h3><div class="card-sub" style="margin-bottom:12px">Bu madde aşağıdaki Kanun ve YÖK hükümlerine aykırı olamaz</div>
      ${uppers.map((u) => `<div class="list-row"><div class="row-main"><strong>${esc(u.mevzuat_adi)} — ${esc(u.madde_no)}</strong><small>${esc(u.madde_basligi || '')}</small></div>${lvl(u.norm_seviyesi)}</div>`).join('') || '<div class="empty">Bağlamda üst norm bulunmadı.</div>'}</div>
  </div>` : `<div class="card empty" style="margin-bottom:16px"><h3>Henüz incelenen bir madde yok</h3><p>Etki analizi için Değişiklik Masası'nda bir madde açın. Aşağıda tüm külliyatın ilişki haritasını inceleyebilirsiniz.</p>
    <button class="btn btn-primary" data-act="go" data-arg="editor">Değişiklik Masası'na git</button></div>`}
  <div class="card" style="margin-top:16px"><div class="card-head" id="graphHead">${graphHeadHTML()}</div>
    <div class="graph-box" id="graphBox"><div class="empty"><span class="spinner"></span><p>Graf yükleniyor...</p></div></div>
    <div class="legend">${[1, 2, 3, 4].map(lvl).join('')}</div></div>`;
  drawGraph();
}

function loadScript(src) {
  return new Promise((resolve, reject) => {
    if (document.querySelector(`script[src="${src}"]`)) { resolve(); return; }
    const s = document.createElement('script');
    s.src = src; s.onload = resolve; s.onerror = () => reject(new Error('Graf kütüphanesi yüklenemedi (internet bağlantısı gerekli).'));
    document.head.appendChild(s);
  });
}

function graphHasNode(id) { return !!id && (CORPUS.full_graph_data?.nodes || []).some((n) => n.id === id); }
function docIdForMadde(id) {
  const body = String(id || '').split(':').pop();
  const docs = (CORPUS.documents || []).filter((d) => d.madde_prefix && body.startsWith(d.madde_prefix + '_'));
  docs.sort((a, b) => b.madde_prefix.length - a.madde_prefix.length);
  return docs[0] || null;
}
function graphHeadHTML() {
  const f = ui.graphFocus;
  if (!f) return `<div><h3>İlişki haritası</h3><div class="card-sub">Bir maddeye tıklayınca o madde ve bağlı olduğu maddeler gösterilir.</div></div>`;
  const node = (CORPUS.full_graph_data?.nodes || []).find((n) => n.id === f);
  const doc = docIdForMadde(f);
  const label = (node?.title || f).split(' (Seviye')[0];
  return `<div><h3>${esc(label)}</h3><div class="card-sub">Seçili madde ve bağlı olduğu maddeler · tüm haritaya dönmek için maddeye tekrar ya da boş alana tıklayın</div></div>
    <div class="actions"><button class="btn btn-ghost btn-sm" data-act="graphReset">Tüm harita</button>
    ${doc && !doc.degistirilemez ? `<button class="btn btn-primary btn-sm" data-act="graphEdit" data-arg="${esc(f)}">Bu maddede değişiklik yap</button>` : pill('Üst norm · değiştirilemez', 'amber')}</div>`;
}

function graphData() {
  const full = CORPUS.full_graph_data || { nodes: [], edges: [] };
  const f = ui.graphFocus;
  if (!f) return { data: full, focused: false };
  const edges = full.edges.filter((e) => e.from === f || e.to === f);
  const ids = new Set([f, ...edges.map((e) => e.from), ...edges.map((e) => e.to)]);
  const nodes = full.nodes.filter((n) => ids.has(n.id)).map((n) => (n.id === f ? { ...n, borderWidth: 4, color: { ...n.color, border: '#9d1d32' } } : n));
  return { data: { nodes, edges }, focused: true };
}

async function drawGraph() {
  const box = $('#graphBox');
  if (!box) return;
  try {
    await loadScript(VIS_URL);
  } catch (err) { box.innerHTML = `<div class="empty">${esc(err.message)}</div>`; return; }
  if (!$('#graphBox') || ui.page !== 'impact') return;
  const { data, focused } = graphData();
  const head = $('#graphHead');
  if (head) head.innerHTML = graphHeadHTML();
  box.innerHTML = '';
  if (visNetwork) { try { visNetwork.destroy(); } catch (_) {} }
  /* global vis */
  const nodes = (data.nodes || []).map((n) => ({ ...n, title: String(n.title || '').replace(' — Açmak için tıklayın', '') }));
  visNetwork = new vis.Network(box, { nodes: new vis.DataSet(nodes), edges: new vis.DataSet(data.edges || []) }, {
    nodes: { shape: 'dot', font: { color: '#20242b', size: focused ? 13 : 11, face: 'Inter, Segoe UI' } },
    edges: { font: { color: '#8a9099', size: focused ? 10 : 0, align: 'middle', strokeWidth: 3, strokeColor: '#fbfbfc' }, smooth: { type: 'cubicBezier' } },
    physics: { barnesHut: { gravitationalConstant: focused ? -3800 : -5200, springLength: focused ? 150 : 170, damping: 0.2 } },
    interaction: { hover: true, tooltipDelay: 120 }
  });
  visNetwork.on('click', (params) => {
    const id = String((params.nodes || [])[0] || '');
    // Aynı maddeye ya da boş alana tıklanırsa tüm harita; başka bir maddeye tıklanırsa ona odaklanılır
    ui.graphFocus = !id || id === ui.graphFocus ? null : id;
    drawGraph();
  });
}

/* =====================================================================
   KONTROL VE ÇIKTILAR
   ===================================================================== */
function renderCheck(v) {
  const r = S.full_check_report;
  const exportsList = S.modified_document_exports || [];
  v.innerHTML = `
  <div class="page-head"><div><div class="eyebrow">BÜTÜN MEVZUAT KONTROLÜ</div><h1>Kontrol ve Çıktılar</h1>
    <p>Son kontrolü yapın ve Word / PDF çıktılarını indirin.</p></div>
    <div class="actions">${r
      ? (S.work_saved
        ? `<button class="btn btn-primary" disabled title="${esc(S.saved_workspace_name ? `Kayıt adı: ${S.saved_workspace_name}` : '')}">✓ Çalışma kayıtlı</button>`
        : '<button class="btn btn-primary" data-act="saveWsModal">💾 Çalışmayı kaydet</button>')
      : '<button class="btn btn-primary" data-act="runCheck">✓ Son kontrolü yap</button>'}</div></div>

  <div class="card" style="margin-bottom:16px"><div class="card-head"><div><h3>İndirilebilir belgeler</h3><div class="card-sub">Her onayınızda otomatik güncellenir.</div></div></div>
    ${S.docx_filename || exportsList.length ? `
      ${S.docx_filename || S.comparison_pdf_filename ? `<div class="list-row"><div class="row-main"><strong>Değişiklik paketi</strong><small>Tüm kararlarınız tek belgede; PDF'i mevcut ve önerilen metni yan yana gösteren karşılaştırma cetvelidir</small></div>
        <div class="actions">${S.docx_filename ? dlLink('docx', S.docx_filename, '⬇ Word') : ''}${S.comparison_pdf_filename ? dlLink('pdf', S.comparison_pdf_filename, '⬇ Karşılaştırma cetveli (PDF)') : ''}</div></div>` : ''}
      ${exportsList.map((e) => `<div class="list-row"><div class="row-main"><strong>${esc(e.mevzuat_adi)}</strong><small>Değişikliklerin işlendiği son hali</small></div>
        <div class="actions">${e.full_docx_filename ? dlLink('docx', e.full_docx_filename, '⬇ Word') : ''}${e.updated_pdf_filename ? dlLink('pdf', e.updated_pdf_filename, '⬇ PDF') : ''}</div></div>`).join('')}`
      : '<div class="empty">Henüz belge yok. Bir değişikliği onayladığınızda burada görünür.</div>'}
  </div>

  ${r ? checkReportHTML(r) : `<div class="card empty"><h3>Son kontrol henüz yapılmadı</h3><p>Kontrol, bağlı maddelerde eksik kalan bir şey olup olmadığına bakar, geçiş hükmü önerir ve Senato özetini hazırlar.</p>
    <button class="btn btn-primary" data-act="runCheck">Son kontrolü yap</button></div>`}`;
}

function checkReportHTML(r) {
  const warnings = r.cross_check_warnings || [];
  const items = r.comparison_items || [];
  const docs = r.modified_documents_preview || [];
  const gm = r.transitional_article_proposal || {};
  const tabs = [['cross', 'Sonuç', warnings.length], ['docs', 'Değişen belgeler', ''], ['gm', 'Geçiş hükmü', gm.is_approved ? '✓' : ''], ['senate', 'Senato özeti', '']];
  let body = '';
  if (ui.checkTab === 'cross') {
    body = `${warnings.length ? warnings.map((w) => `<div class="banner amber"><div style="display:flex;justify-content:space-between;gap:12px;align-items:flex-start"><div><h4>${esc(w.alt_mevzuat_adi)} — ${esc(w.alt_madde_no)}</h4>${w.uyari_tipi === 'ONAYLANMAYAN_ALT_MADDE' ? 'Bu maddede mevcut metni korudunuz; ana değişiklikle çelişmediğinden emin olun.' : 'Bu madde henüz ana değişikliğe göre gözden geçirilmedi.'}</div>
      <button class="btn btn-outline btn-sm" data-act="openArticleAnywhere" data-arg="${esc(w.alt_madde_id)}">Maddeyi aç</button></div></div>`).join('') : '<div class="banner green">✓ Bağlı maddelerde eksik kalan bir şey görünmüyor.</div>'}
      <div class="section-title" style="margin-top:8px"><h2>Değişiklikleriniz</h2></div>
      ${items.map((it) => `<div class="card" style="margin-bottom:14px"><div class="card-head"><div><div class="mini-label">${esc(it.mevzuat_adi)}</div><h3>${esc(it.madde_no)} — ${esc(it.madde_basligi)}</h3></div>
        <div class="actions">${it.is_primary ? pill('Ana madde', 'red') : ''}${it.uyum_kodu && it.decision !== 'ONAYLANMADI' ? pill((UYUM[it.uyum_kodu] || [it.uyum_kodu])[0], (UYUM[it.uyum_kodu] || [, ''])[1]) : ''}${pill(it.decision === 'ONAYLANDI' ? 'Onaylandı' : it.decision === 'TASLAK_ACIK' ? 'Taslak (onaylanmadı)' : 'Orijinal korundu', it.decision === 'ONAYLANDI' ? 'green' : it.decision === 'TASLAK_ACIK' ? 'amber' : 'red')}</div></div>
        <div class="compare"><div><div class="mini-label">Mevcut metin</div><div class="diff-text" style="font-size:13px">${it.left_diff_html || ''}</div></div><div><div class="mini-label">Yeni metin</div><div class="diff-text" style="font-size:13px">${it.right_diff_html || ''}</div></div></div>
        </div>`).join('') || '<div class="empty">Henüz onaylanmış bir değişiklik yok.</div>'}`;
  } else if (ui.checkTab === 'docs') {
    body = (r.comparison_pdf_filename ? `<div class="banner" style="display:flex;justify-content:space-between;align-items:center;gap:12px"><span>Tüm değişen maddeler (onay bekleyenler dahil) yan yana karşılaştırma cetvelinde.</span>${dlLink('pdf', r.comparison_pdf_filename, '⬇ Karşılaştırma cetveli (PDF)')}</div>` : '') + docs.map((d) => `<div class="card" style="margin-bottom:14px"><div class="card-head"><div><h3>${esc(d.mevzuat_adi)}</h3><div class="card-sub">${d.modified_count} madde değişti</div></div>
      <div class="actions">${d.full_docx_filename ? dlLink('docx', d.full_docx_filename, '⬇ Word') : ''}${d.updated_pdf_filename ? dlLink('pdf', d.updated_pdf_filename, '⬇ PDF') : ''}</div></div>
      ${(d.maddeler || []).filter((m) => m.is_modified).map((m) => `<div style="border-top:1px solid #f0f1f3;padding:12px 0"><strong style="font-size:13px">${esc(m.madde_no)} — ${esc(m.madde_basligi)}</strong> ${m.is_new_transitional ? pill('Yeni geçici madde', 'blue') : ''}
        <div class="diff-text" style="font-size:13px;margin-top:6px">${m.rendered_html || nl2br(m.tam_metin)}</div></div>`).join('')}</div>`).join('') || '<div class="empty">Henüz onaylanmış değişiklik içeren belge yok.</div>';
  } else if (ui.checkTab === 'gm') {
    body = `<div class="card"><div class="card-head"><div><h3>Geçiş hükmü (geçici madde)</h3><div class="card-sub">Şu an kayıtlı öğrencilerin haklarını korumak için önerilen metin. Düzenleyip onaylayabilirsiniz.</div></div>${gm.is_approved ? pill('Onaylandı', 'green') : pill('Taslak', 'amber')}</div>
      <div class="field"><label for="gmNo">Madde numarası</label><input id="gmNo" value="${esc(gm.gecici_madde_no || '')}"></div>
      <div class="field"><label for="gmText">Madde metni</label><textarea id="gmText" rows="7">${esc(gm.proposed_text || '')}</textarea></div>
      <div class="field"><label for="gmRationale">Gerekçe</label><textarea id="gmRationale" rows="3">${esc(gm.rationale || '')}</textarea></div>
      <div style="display:flex;justify-content:flex-end"><button class="btn btn-success" data-act="approveGm" data-arg="${esc(gm.mevzuat_id || '')}">✓ ${gm.is_approved ? 'Güncelle' : 'Onayla ve pakete ekle'}</button></div></div>`;
  } else {
    const s = r.senate_summary || {};
    body = `<div style="display:flex;justify-content:flex-end;margin-bottom:10px">${S.docx_filename ? dlLink('docx', S.docx_filename, '⬇ Birleşik paket (Word)') : ''}</div>
      <div class="formal"><h2>${esc(s.baslik)}</h2><p style="text-align:right">${esc(s.tarih)}</p>
      <h4>Konu</h4><p>${esc(s.konu)}</p>
      <h4>Dayanak üst normlar</h4><ul>${(s.dayanak_ust_normlar || []).map((u) => `<li>${esc(u)}</li>`).join('')}</ul>
      <h4>Değişen belgeler</h4><ul>${(s.degisen_belgeler || []).map((d) => `<li>${esc(d.mevzuat_adi)} (${esc(d.norm_turu)}) — ${d.modified_count} madde</li>`).join('') || '<li>—</li>'}</ul>
      <h4>Genel gerekçe</h4><p>${esc(s.genel_gerekce)}</p>
      <h4>Madde kararları</h4><div class="table-wrap"><table class="table"><thead><tr><th>Mevzuat</th><th>Madde</th><th>Karar</th><th>Gerekçe</th></tr></thead><tbody>
      ${(s.madde_kararlari || []).map((m) => `<tr><td>${esc(m.mevzuat_adi)}</td><td>${esc(m.madde_no)} — ${esc(m.madde_basligi)}</td><td>${esc(m.decision)}</td><td>${esc(m.rationale)}</td></tr>`).join('')}</tbody></table></div></div>`;
  }
  const auditProblems = r.audit_problem_items || [];
  const consistencyWarn = r.internal_consistency_status && r.internal_consistency_status !== 'TUTARLI';
  const reviewCount = warnings.length + auditProblems.length + (consistencyWarn ? 1 : 0);
  const statusOk = reviewCount === 0;
  return `
  <div class="banner ${statusOk ? 'green' : 'amber'}"><h4>${statusOk ? '✓ Kontrol tamamlandı, açık konu yok' : `Kontrol tamamlandı, ${reviewCount} konu gözden geçirilmeli`}</h4>
    ${r.approved_changes_count} değişiklik onaylandı${r.open_draft_count ? `, ${r.open_draft_count} madde onaylanmamış taslak hâlinde` : ''}${r.rejected_changes_count ? `, ${r.rejected_changes_count} maddede mevcut metin korundu` : ''}. Bu kontrol otomatik bir ön incelemedir; hukuki inceleme yerine geçmez.
    ${auditProblems.length ? `<ul style="margin:6px 0 0 18px">${auditProblems.map((a) => `<li>${esc(a)}</li>`).join('')}</ul>` : ''}
    ${consistencyWarn ? `<ul style="margin:6px 0 0 18px">${(r.internal_consistency_notes || []).map((n) => `<li>${esc(n)}</li>`).join('')}</ul>` : ''}</div>
  <div class="tabs">${tabs.map(([k, label, count]) => `<button class="tab ${ui.checkTab === k ? 'active' : ''}" data-act="checkTab" data-arg="${k}">${esc(label)}${count !== '' && count !== 0 ? `<span class="count">${esc(count)}</span>` : ''}</button>`).join('')}</div>
  ${body}`;
}

/* =====================================================================
   MEVZUAT KÜTÜPHANESİ
   ===================================================================== */
function renderLibrary(v) {
  if (ui.libDoc) { renderLibraryDoc(v); return; }
  v.innerHTML = `
  <div class="page-head"><div><div class="eyebrow">KURUMSAL KAYNAKLAR</div><h1>Mevzuat Kütüphanesi</h1>
    <p>Mevzuat belgelerini okuyun, arayın ve değişiklik başlatın.</p></div></div>
  <div class="card"><div class="searchbar"><input id="libSearch" class="input" placeholder="Mevzuat adında ara..." value="${esc(ui.libSearch)}">
    <select id="libLevel" class="input" style="max-width:220px"><option value="">Tüm norm seviyeleri</option>${[1, 2, 3, 4].map((l) => `<option value="${l}" ${String(ui.libLevel) === String(l) ? 'selected' : ''}>${esc(LEVEL[l])}</option>`).join('')}</select></div>
    <div id="libRows">${libRowsHTML()}</div></div>`;
}
function libRowsHTML() {
  const q = trLower(ui.libSearch);
  const rows = (CORPUS.documents || []).filter((d) => (!q || trLower(d.mevzuat_adi).includes(q)) && (!ui.libLevel || String(d.norm_seviyesi) === String(ui.libLevel)));
  return rows.map((d) => {
    const locked = !!d.degistirilemez;
    return `<div class="list-row"><div class="doc-icon ${locked ? 'locked' : ''}">${locked ? '🔒' : 'PDF'}</div>
      <div class="row-main"><strong>${esc(d.mevzuat_adi)}</strong><small>${d.article_count} madde</small></div>
      ${lvl(d.norm_seviyesi)}
      <div class="actions"><button class="btn btn-outline btn-sm" data-act="libOpen" data-arg="${esc(d.mevzuat_id)}">İncele</button>
      ${locked ? '' : `<button class="btn btn-primary btn-sm" data-act="workInDoc" data-arg="${esc(d.mevzuat_id)}">Bu belgede çalış</button>`}</div></div>`;
  }).join('') || '<div class="empty">Aramanızla eşleşen belge yok.</div>';
}
function renderLibraryDoc(v) {
  const d = ui.libDoc;
  const locked = (d.maddeler || []).length && isLockedId(d.maddeler[0].madde_id);
  v.innerHTML = `
  <div class="page-head"><div><div class="eyebrow"><button class="text-link" data-act="libBack">← Kütüphane</button> / BELGE</div><h1>${esc(d.mevzuat_adi)}</h1>
    <p>${d.article_count} madde</p></div>
    <div class="actions">${lvl(d.norm_seviyesi)}${locked ? pill('Üst norm · değiştirilemez', 'amber') : `<button class="btn btn-primary" data-act="workInDoc" data-arg="${esc(d.mevzuat_id)}">Bu belgede değişiklik başlat</button>`}</div></div>
  <div class="searchbar"><input id="libArticleSearch" class="input" placeholder="Bu belgede ara (madde no, başlık veya metin)..." value="${esc(ui.libArticleSearch)}"></div>
  <div class="viewer"><div class="viewer-scroll" style="height:auto;min-height:0;overflow:visible"><div class="pdf-page">
    <div class="pdf-doc-title">${esc(d.mevzuat_adi)}</div><div id="libArticles">${libArticlesHTML(d, locked)}</div></div></div></div>`;
}
function libArticlesHTML(d, locked) {
  const q = trLower(ui.libArticleSearch);
  const rows = (d.maddeler || []).filter((m) => !q || trLower(`${m.madde_no} ${m.madde_basligi} ${m.tam_metin}`).includes(q));
  let lastBolum = null;
  return rows.map((m) => {
    const head = m.bolum && m.bolum !== lastBolum ? `<div class="pdf-bolum">${esc(m.bolum)}</div>` : '';
    lastBolum = m.bolum || lastBolum;
    return `${head}<div class="pdf-article"><div class="focus-top" style="margin:0"><div class="pdf-art-title" style="font-family:'Times New Roman',Times,serif">${esc(articleTitle(m))}</div>
      ${locked ? '' : `<button class="focus-btn" style="flex:none" data-act="editArticle" data-arg="${esc(m.madde_id)}" data-doc="${esc(d.mevzuat_id)}">Bu maddeyi düzenle</button>`}</div>
      <div class="pdf-art-body">${esc(m.tam_metin)}</div></div>`;
  }).join('') || '<div class="empty">Aramanızla eşleşen madde yok.</div>';
}

/* =====================================================================
   ÇALIŞMALARIM
   ===================================================================== */
function renderHistory(v) {
  const saved = S.saved_workspaces || [];
  const logs = S.audit_logs || [];
  v.innerHTML = `
  <div class="page-head"><div><div class="eyebrow">KAYITLI ÇALIŞMALAR VE İŞLEM GEÇMİŞİ</div><h1>Çalışmalarım</h1>
    <p>Kayıtlı çalışmalarınıza ve taslaklarınıza buradan devam edin.</p></div></div>
  <div class="card" style="margin-bottom:16px"><h3>Yarım kalan taslaklar</h3><div class="card-sub">En az bir değişiklik yazılmış çalışmalar otomatik olarak saklanır.</div>
    ${draftRowsHTML(S.drafts || []) || '<div class="empty">Yarım kalan taslağınız yok.</div>'}</div>
  <div class="card" style="margin-bottom:16px"><h3>Kayıtlı çalışmalar</h3><div class="card-sub">Yalnızca siz görebilirsiniz.</div>
    ${saved.map((w) => `<div class="list-row"><div class="row-main"><strong>${esc(w.name)}</strong><small>${esc(w.saved_at)} · ${esc(w.primary_label)}</small></div>
      <div class="actions"><button class="btn btn-outline btn-sm" data-act="loadWs" data-arg="${esc(w.workspace_id)}">Yükle</button><button class="btn btn-ghost btn-sm" data-act="deleteWs" data-arg="${esc(w.workspace_id)}" title="Sil">Sil</button></div></div>`).join('')
      || '<div class="empty">Henüz kayıtlı çalışmanız yok. Kontrol ve Çıktılar sayfasında son kontrolden sonra "Çalışmayı kaydet" ile saklayabilirsiniz.</div>'}</div>
  <div class="card"><div class="card-head"><div><h3>İşlem geçmişi</h3><div class="card-sub">Son yaptığınız işlemler</div></div>
    ${logs.length ? '<button class="btn btn-ghost btn-sm" data-act="clearLogs">Geçmişi temizle</button>' : ''}</div>
    ${logs.length ? `<div class="table-wrap"><table class="table"><thead><tr><th>Zaman</th><th>İşlem</th><th>Belge</th><th>Sonuç</th></tr></thead><tbody>
      ${logs.map((l) => `<tr><td style="white-space:nowrap">${esc(l.timestamp)}</td><td>${esc(l.user_query)}</td>
        <td>${esc(l.target_mevzuat)}</td><td>${actionPill(l)}</td></tr>`).join('')}</tbody></table></div>`
      : '<div class="empty">Henüz işlem yapılmadı.</div>'}</div>`;
}

/* =====================================================================
   İŞLEMLER
   ===================================================================== */
async function runPrompt(message) {
  const msg = (message || '').trim();
  if (!msg) { toast('Lütfen bir komut yazın.'); return; }
  ui.manual = false;
  const quote = ui.quote || null;
  const ok = await busy('Hedef madde bulunuyor...', 'Komutunuz çözümleniyor', async () => {
    const prep = await api('/api/prepare_turn', { message: msg });
    S = prep;
    if (ui.page !== 'editor') navigate('editor'); else render();
    showLoading('Taslak hazırlanıyor...', 'Değişiklik yazılıyor ve üst norm denetimi yapılıyor');
    const res = await api('/api/turn', { message: msg, selected_quote: quote });
    ui.cmd = ''; ui.quote = ''; ui.dismissedBanner = null;
    applyState(res);
    return true;
  });
  if (!ok) render();
}

async function decide(decision) {
  const isPrimary = !S.primary_approved || S.active_madde_id === S.primary_madde_id;
  if (decision === 'ONAYLANMADI' && isPrimary) {
    const yes = await confirmBox('Değişiklikten vazgeçilsin mi?', 'Bu maddede yazılan taslaklar silinir, yürürlükteki metin aynen kalır ve yeni bir değişiklik ekranına dönersiniz.', 'Evet, vazgeç', true);
    if (!yes) return;
  }
  // Uyum önerisi hazırlanırken "orijinal metni koru" denirse o maddenin isteği bırakılır, diğerleri sürer
  if (decision === 'ONAYLANMADI' && !isPrimary) ui.adaptControllers[S.active_madde_id]?.abort();
  const res = await busy(decision === 'ONAYLANDI' ? 'Onaylanıyor...' : 'Karar kaydediliyor...', 'Word ve PDF çıktıları güncelleniyor', () => api('/api/decision', { decision }));
  if (!res) return;
  ui.manual = false;
  ui.dismissedBanner = decision === 'ONAYLANMADI' && isPrimary ? `${res.last_turn?.turn_action}|${res.last_turn?.status_message}` : null;
  applyState(res);
  if (decision === 'ONAYLANDI') toast('Karar kaydedildi.', 'success');
  else if (isPrimary) toast('Değişiklikten vazgeçildi; yürürlükteki metin aynen korundu.');
}

async function openArticleAnywhere(maddeId) {
  const res = await busy('Madde açılıyor...', '', () => api('/api/open_article', { madde_id: maddeId }));
  if (res) { ui.manual = false; ui.quote = ''; S = res; navigate('editor'); render(); maybeRunCascade(); }
}

/* Bağlı maddeler için arka planda uyum taslağı üretimi.
   - Aynı anda en fazla 2 madde işlenir; biri bitince sıradaki başlar.
   - Başarısız olan madde bir daha otomatik denenmez (H14), "tekrar dene" ile yeniden başlatılır.
   - Öneri hazırlanırken kullanıcı "Orijinal metni koru" derse o maddenin isteği iptal edilir
     (AbortController); sunucu da gelen sonucu karar verilmiş madde için yok sayar. */
const CASCADE_CONCURRENCY = 2;
function maybeRunCascade() {
  if (!S || !S.primary_approved) return;
  const slots = CASCADE_CONCURRENCY - ui.adaptingIds.size;
  if (slots <= 0) return;
  (S.cascade_queue || [])
    .filter((i) => !i.has_draft && !i.is_adapting && !ui.adaptingIds.has(i.madde_id) && !ui.adaptFailures.has(i.madde_id)
      && !['ONAYLANDI', 'ONAYLANMADI'].includes(i.status))
    .slice(0, slots)
    .forEach(runCascadeAdaptation);
}

async function runCascadeAdaptation(item) {
  const id = item.madde_id;
  const ctl = new AbortController();
  ui.adaptControllers[id] = ctl;
  ui.adaptingIds.add(id);
  if (ui.page === 'editor') render();
  try {
    const data = await api('/api/adapt_cascade_article', { madde_id: id }, undefined, ctl.signal);
    if (!ctl.signal.aborted) S = data;
  } catch (err) {
    if (!ctl.signal.aborted && err.message !== 'Oturum kapandı.') {
      ui.adaptFailures.add(id);
      toast(`${item.mevzuat_adi} ${item.madde_no}: uyum taslağı üretilemedi. ${err.message}`, 'error');
    }
  } finally {
    ui.adaptingIds.delete(id);
    delete ui.adaptControllers[id];
  }
  if (ME) { if (['editor', 'dashboard'].includes(ui.page)) render(); maybeRunCascade(); }
}

function openSaveModal() {
  openModal(`<div class="modal-head"><h2>Çalışmayı kaydet</h2><button class="close" data-act="closeModal">×</button></div>
    <p class="card-sub">Tüm versiyonlar, kararlar ve işlem geçmişi bu isimle saklanır.</p>
    <div class="field"><label for="wsName">Çalışma adı</label><input id="wsName" maxlength="120" placeholder="Örn. Ek sınav başvurularının elektronik ortama taşınması" value="${esc(activeLabel())}"></div>
    <div class="modal-foot"><button class="btn btn-outline" data-act="closeModal">Vazgeç</button><button class="btn btn-primary" data-act="saveWs">Kaydet</button></div>`);
}

const ACTIONS = {
  go: (page) => navigate(page),
  reload: () => location.reload(),
  closeModal: () => closeModal(),
  modalBackdrop: (_, el, e) => { if (e.target === el) { if (confirmResolver) { const r = confirmResolver; confirmResolver = null; r(false); } else closeModal(); } },
  confirmYes: () => { if (confirmResolver) { const r = confirmResolver; confirmResolver = null; r(true); } },
  confirmNo: () => { if (confirmResolver) { const r = confirmResolver; confirmResolver = null; r(false); } },
  dismissBanner: (key) => { ui.dismissedBanner = key; render(); },
  jumpTarget: (side) => {
    // Karşılaştırma ekranında iki panel birlikte, seçme ekranında tek panel hedef maddeye kaydırılır
    const sides = side === 'main' ? ['main'] : ['left', 'right'];
    ui.syncPauseUntil = Date.now() + 900;
    sides.forEach((s) => {
      const sc = document.getElementById(`vs-${s}`), f = document.getElementById(`focus-${s}`);
      if (sc && f) sc.scrollTo({ top: centerTop(sc, f), behavior: 'smooth' });
    });
  },

  newWork: async () => {
    const hasWork = S.has_active_article || S.primary_madde_id || S.selected_mevzuat_id || Object.keys(S.package_decisions || {}).length;
    if (hasWork) {
      const saved = (S.work_stage || 0) >= 4;
      const yes = await confirmBox('Yeni çalışma başlatılsın mı?',
        saved ? 'Mevcut çalışmanız "Yarım kalan taslaklar" listesine kaydedildi; istediğiniz zaman kaldığınız yerden devam edebilirsiniz.'
          : 'Bu çalışmada henüz bir değişiklik yazılmadığı için taslak olarak saklanmayacak.',
        'Yeni çalışma başlat', !saved);
      if (!yes) return;
    }
    const res = await busy('Yeni çalışma hazırlanıyor...', '', () => api('/api/reset', {}));
    if (res) { Object.assign(ui, { cmd: '', quote: '', manual: false, articleSearch: '', dismissedBanner: null }); ui.adaptFailures.clear(); S = res; navigate('editor'); render(); }
  },
  selectDoc: async (id) => {
    const res = await busy('Belge açılıyor...', '', () => api('/api/select_document', { mevzuat_id: id || null }));
    if (res) { ui.articleSearch = ''; ui.dismissedBanner = null; S = res; navigate('editor'); render(); }
  },
  preselect: async (id, el) => {
    // Sayfadaki maddeye tıklandıysa, maddenin ekrandaki konumunu sakla; yeniden çizimde aynı yerde tutulur
    const sc = document.getElementById('vs-main');
    const anchor = sc && el && sc.contains(el) ? { side: 'main', top: el.offsetTop - sc.scrollTop } : null;
    let res;
    try { res = await api('/api/preselect_article', { madde_id: id }); } catch (err) { toast(err.message, 'error'); return; }
    ui.scrollAnchor = anchor;
    ui.dismissedBanner = `${res.last_turn?.turn_action}|${res.last_turn?.status_message}`;
    applyState(res);
    const c = $('#cmdInput');
    if (c) c.focus({ preventScroll: true });
  },
  openArticle: (id) => openArticleAnywhere(id),
  openArticleAnywhere: (id) => openArticleAnywhere(id),
  fillCmd: (text) => { ui.cmd = text; const c = $('#cmdInput'); if (c) { c.value = text; c.focus(); } },
  sendCmd: () => { const c = $('#cmdInput'); runPrompt(c ? c.value : ui.cmd); },
  clearQuote: () => { ui.quote = ''; render(); },
  useAlt: (i) => {
    const alt = S.last_turn?.advisor_response?.onerilen_alternatifler?.[Number(i)];
    if (alt) { ui.cmd = alt; render(); const c = $('#cmdInput'); if (c) { c.focus(); c.scrollIntoView({ behavior: 'smooth', block: 'center' }); } }
  },
  undo: async () => { const r = await busy('Geri alınıyor...', '', () => api('/api/undo', {})); if (r) applyState(r); },
  redo: async () => { const r = await busy('İleri alınıyor...', '', () => api('/api/redo', {})); if (r) applyState(r); },
  selectVersion: async (i) => { const r = await busy('Versiyon açılıyor...', '', () => api('/api/select_version', { version_index: Number(i) })); if (r) applyState(r); },
  toggleManual: () => { ui.manual = !ui.manual; render(); if (ui.manual) $('#manualText')?.focus(); },
  saveManual: async () => {
    const text = $('#manualText')?.value || '';
    const note = $('#manualNote')?.value || '';
    const r = await busy('Elle düzenleme denetleniyor...', 'Üst normlara uygunluk kontrol ediliyor', () => api('/api/manual_edit', { new_text: text, note }));
    if (r) { if (r.last_turn?.turn_action !== 'RED_WALL_BLOCKED') ui.manual = false; ui.dismissedBanner = null; applyState(r); }
  },
  decide: (d) => decide(d),
  retryAdapt: (id) => { ui.adaptFailures.delete(id); maybeRunCascade(); },

  graphReset: () => { ui.graphFocus = null; drawGraph(); },
  graphEdit: async (maddeId) => {
    const doc = docIdForMadde(maddeId);
    if (!doc) return;
    const hasWork = S.has_active_article || S.primary_madde_id || S.selected_mevzuat_id || Object.keys(S.package_decisions || {}).length;
    if (hasWork) {
      const saved = (S.work_stage || 0) >= 4;
      const yes = await confirmBox('Bu maddede yeni çalışma başlatılsın mı?',
        saved ? 'Masadaki açık çalışmanız "Yarım kalan taslaklar" listesinde saklı; daha sonra devam edebilirsiniz.'
          : 'Masadaki açık çalışmada henüz değişiklik yazılmadığı için taslak olarak saklanmayacak.', 'Başlat', !saved);
      if (!yes) return;
    }
    const res = await busy('Madde hazırlanıyor...', '', async () => {
      if (hasWork) await api('/api/reset', {});
      await api('/api/select_document', { mevzuat_id: doc.mevzuat_id });
      return api('/api/preselect_article', { madde_id: maddeId });
    });
    if (res) { Object.assign(ui, { cmd: '', quote: '', manual: false, articleSearch: '' }); ui.dismissedBanner = `${res.last_turn?.turn_action}|${res.last_turn?.status_message}`; S = res; navigate('editor'); render(); }
  },
  runCheck: async () => {
    const r = await busy('Bütün mevzuat kontrolü yapılıyor...', 'Değişiklikler tüm külliyatla karşılaştırılıyor', () => api('/api/full_legislation_check', {}));
    if (r) { ui.checkTab = 'cross'; S = r; navigate('check'); render(); toast('Kontrol tamamlandı.', 'success'); }
  },
  checkTab: (t) => { ui.checkTab = t; render(); },
  approveGm: async (mevzuatId) => {
    const body = { mevzuat_id: mevzuatId, gecici_madde_no: $('#gmNo').value, gecici_madde_text: $('#gmText').value, rationale: $('#gmRationale').value };
    if (!body.gecici_madde_text.trim()) { toast('Geçici madde metni boş olamaz.', 'error'); return; }
    const r = await busy('Geçici madde ekleniyor...', 'Çıktılar güncelleniyor', () => api('/api/approve_transitional_article', body));
    if (r) { S = r; render(); toast('Geçici madde pakete eklendi.', 'success'); }
  },

  libOpen: async (id) => {
    const doc = await busy('Belge yükleniyor...', '', () => api(`/api/library/document?mevzuat_id=${encodeURIComponent(id)}`));
    if (doc) { ui.libDoc = doc; ui.libArticleSearch = ''; render(); window.scrollTo(0, 0); }
  },
  libBack: () => { ui.libDoc = null; render(); },
  workInDoc: (id) => ACTIONS.selectDoc(id),
  editArticle: async (maddeId, el) => {
    const docId = el.dataset.doc;
    const res = await busy('Madde hazırlanıyor...', '', async () => {
      await api('/api/select_document', { mevzuat_id: docId });
      return api('/api/preselect_article', { madde_id: maddeId });
    });
    if (res) { ui.dismissedBanner = `${res.last_turn?.turn_action}|${res.last_turn?.status_message}`; S = res; navigate('editor'); render(); }
  },

  saveWsModal: () => openSaveModal(),
  saveWs: async () => {
    const name = $('#wsName')?.value || '';
    const r = await busy('Kaydediliyor...', '', () => api('/api/workspaces/save', { name }));
    if (r) { closeModal(); S = r; render(); toast(`"${r.saved_workspace_info?.name || name}" kaydedildi.`, 'success'); }
  },
  loadWs: async (id) => {
    const yes = await confirmBox('Çalışma yüklensin mi?', 'Açık çalışmanız bu kayıtla değiştirilecek. En az bir değişiklik yazılmışsa açık çalışmanız taslaklarda saklanır.', 'Yükle');
    if (!yes) return;
    const r = await busy('Çalışma yükleniyor...', 'Versiyonlar ve çıktılar geri yükleniyor', () => api('/api/workspaces/load', { workspace_id: id }));
    if (r) { ui.adaptFailures.clear(); ui.dismissedBanner = null; S = r; navigate('editor'); render(); maybeRunCascade(); }
  },
  chatSend: () => chatSend($('#chatInput')?.value || ''),
  chatAskExample: (q) => chatSend(q),
  chatNew: () => { Object.assign(ui.chat, { convId: null, conv: null, draft: '', focusIdx: null, focusLabel: null, openSources: new Set() }); render(); },
  chatOpen: async (id) => {
    const r = await busy('Sohbet açılıyor...', '', () => api(`/api/chat/conversations/${encodeURIComponent(id)}`));
    if (r) { Object.assign(ui.chat, { conv: r.conversation, convId: id, focusIdx: null, focusLabel: null, scrollBottom: true, openSources: new Set() }); render(); }
  },
  chatDelete: async (id) => {
    const yes = await confirmBox('Sohbet silinsin mi?', 'Bu sohbetteki tüm mesajlar kalıcı olarak silinecek.', 'Sil', true);
    if (!yes) return;
    let r;
    try { r = await api(`/api/chat/conversations/${encodeURIComponent(id)}`, undefined, 'DELETE'); } catch (err) { toast(err.message, 'error'); return; }
    ui.chat.list = r.conversations || [];
    if (ui.chat.convId === id) Object.assign(ui.chat, { convId: null, conv: null, focusIdx: null, focusLabel: null });
    render();
  },
  chatOpenSource: (arg) => { const [i, lab] = String(arg).split('|'); chatOpenSource(i, lab); },
  chatToggleSources: (i) => { const k = Number(i); if (ui.chat.openSources.has(k)) ui.chat.openSources.delete(k); else ui.chat.openSources.add(k); render(); },
  chatOpenInLibrary: async (id) => { closeModal(); await ACTIONS.libOpen(id); navigate('library'); },
  chatStartDraft: (i) => chatStartDraft(i),
  chatDecline: (i) => {
    const msgs = ui.chat.conv?.messages || [];
    const lastAssistant = msgs.map((m, k) => (m.role === 'assistant' ? k : -1)).filter((k) => k >= 0).pop();
    if (Number(i) === lastAssistant) chatSend('Hayır, şimdilik denemeyelim.');
    else { const p = msgs[Number(i)]?.proposal; if (p) { p.status = 'REDDEDILDI'; render(); } }
  },
  resumeDraft: async (id) => {
    const r = await busy('Taslak açılıyor...', 'Versiyonlar ve kararlar geri yükleniyor', () => api('/api/drafts/resume', { draft_id: id }));
    if (r) { Object.assign(ui, { cmd: '', quote: '', manual: false, articleSearch: '', dismissedBanner: null }); ui.adaptFailures.clear(); S = r; navigate('editor'); render(); maybeRunCascade(); }
  },
  deleteDraft: async (id) => {
    const yes = await confirmBox('Taslak silinsin mi?', 'Bu taslaktaki tüm versiyonlar ve kararlar kalıcı olarak silinecek.', 'Sil', true);
    if (!yes) return;
    const r = await busy('Siliniyor...', '', () => api('/api/drafts/delete', { draft_id: id }));
    if (r) { S = r; render(); }
  },
  deleteWs: async (id) => {
    const yes = await confirmBox('Kayıt silinsin mi?', 'Bu kayıtlı çalışma kalıcı olarak silinecek.', 'Sil', true);
    if (!yes) return;
    const r = await busy('Siliniyor...', '', () => api('/api/workspaces/delete', { workspace_id: id }));
    if (r) { S = r; render(); }
  },
  clearLogs: async () => {
    const yes = await confirmBox('İşlem geçmişi ekrandan temizlensin mi?', 'Kayıtlar bu ekrandan kaldırılır, ancak denetim amacıyla sunucuda saklanmaya devam eder. Kayıtlı çalışmalarınız ve taslaklarınız etkilenmez.', 'Temizle', true);
    if (!yes) return;
    const r = await busy('Temizleniyor...', '', () => api('/api/clear_logs', {}));
    if (r) { S = r; render(); }
  }
};

/* ---------------------------- Olay bağlama ---------------------------- */
document.addEventListener('click', (e) => {
  const nav = e.target.closest('.nav-item[data-page]');
  if (nav) { e.preventDefault(); if (nav.dataset.page === 'library') ui.libDoc = null; navigate(nav.dataset.page); return; }
  const el = e.target.closest('[data-act]');
  if (!el) return;
  const fn = ACTIONS[el.dataset.act];
  if (fn) { e.preventDefault(); e.stopPropagation(); fn(el.dataset.arg, el, e); }
});

document.addEventListener('input', (e) => {
  const id = e.target.id;
  if (id === 'cmdInput') ui.cmd = e.target.value;
  else if (id === 'chatInput') ui.chat.draft = e.target.value;
  else if (id === 'articleSearch') { ui.articleSearch = e.target.value; const list = $('#articleList'); if (list) list.innerHTML = articleListHTML(S.selected_document_view?.maddeler || [], S.preselected_madde_id); }
  else if (id === 'libSearch') { ui.libSearch = e.target.value; $('#libRows').innerHTML = libRowsHTML(); }
  else if (id === 'libArticleSearch') { ui.libArticleSearch = e.target.value; const d = ui.libDoc; $('#libArticles').innerHTML = libArticlesHTML(d, (d.maddeler || []).length && isLockedId(d.maddeler[0].madde_id)); }
});
document.addEventListener('change', (e) => {
  if (e.target.id === 'libLevel') { ui.libLevel = e.target.value; $('#libRows').innerHTML = libRowsHTML(); }
});
document.addEventListener('keydown', (e) => {
  if (e.target.id === 'cmdInput' && e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); runPrompt(e.target.value); }
  if (e.target.id === 'chatInput' && e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); chatSend(e.target.value); }
  if (e.key === 'Escape' && $('#modalRoot').innerHTML) { if (confirmResolver) { const r = confirmResolver; confirmResolver = null; r(false); } else closeModal(); }
  if (e.target.id === 'wsName' && e.key === 'Enter') { e.preventDefault(); ACTIONS.saveWs(); }
});

$('#authForm').addEventListener('submit', submitAuth);
document.querySelectorAll('#authTabs button').forEach((b) => b.addEventListener('click', () => setAuthMode(b.dataset.mode)));
$('#logoutBtn').addEventListener('click', logout);

/* ---------------------------- Açılış ---------------------------- */
(async function boot() {
  try {
    const cfg = await api('/api/auth/config');
    registrationAllowed = !!cfg.registration_allowed;
  } catch (_) { registrationAllowed = false; }
  $('#authTabs').classList.toggle('hidden', !registrationAllowed);
  $('#authHint').textContent = registrationAllowed
    ? 'Hesabınız yoksa "Hesap oluştur" sekmesinden kurumsal e-postanızla kayıt olabilirsiniz.'
    : 'Hesabınız yoksa sistem yöneticisinden hesap açmasını isteyin.';
  try {
    const me = await api('/api/auth/me');
    ME = me.user;
    await enterApp();
  } catch (_) {
    showLogin();
    setAuthMode('login');
  }
})();
