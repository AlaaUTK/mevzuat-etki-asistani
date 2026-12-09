/* =====================================================================
   Mevzuat Copilot v2.1 — Kurumsal tek sayfa arayüz (app/static/js/app.js)
   - Giriş / kayıt ekranı (sunucu tarafı oturum çerezi)
   - Hash tabanlı sayfa yönlendirme: #/projects, #/editor (proje ekranı), #/chat, #/library
   - Tek akışlı proje ekranı: mevzuat seç → madde seç → değişikliği yaz → onayla →
     bağlı maddeler → bitir ve indir (etki listesi ve son kontrol aynı ekranda)
   Tüm kullanıcı/LLM metinleri esc() ile kaçışlanır; tıklamalar data-act ile yönetilir.
   ===================================================================== */
'use strict';

/* ---------------------------- Sabitler ---------------------------- */
const VIS_URL = 'https://unpkg.com/vis-network@9.1.9/standalone/umd/vis-network.min.js';
const LEVEL = { 1: 'Kanun', 2: 'YÖK / Cumhurbaşkanlığı düzenlemesi', 3: 'Üniversite Yönetmeliği', 4: 'Yönerge / Usul ve Esaslar' };
const REL = {
  DAYANAK_ALIR: 'Dayanak alır', SURE_VEYA_SAYI_BAGLAR: 'Süre / sayı bağı',
  USUL_BELIRLER: 'Usul belirler', ISTISNA_GETIRIR: 'İstisna getirir', ES_MADDE: 'Eş madde', SON_KONTROL: 'Son kontrol'
};
const QSTATUS = {
  BEKLIYOR: ['Bekliyor', ''], DUZENLENIYOR: ['İnceleniyor', 'amber'],
  ONAYLANDI: ['Onaylandı', 'green'], ONAYLANMADI: ['Orijinal korundu', 'red'], ONERI: ['Karar bekliyor', 'amber']
};
// Bağlı madde kaydının görünen durumu (ön elemede otomatik korunan madde ayrı gösterilir)
function isPeer(item) { return !!item && item.iliski_tipi === 'ES_MADDE'; }
function queueStatus(item) {
  if (item.status === 'ONAYLANMADI' && item.otomatik_karar) return ['Değişiklik gerekmedi', ''];
  if (isPeer(item) && item.status === 'ONAYLANMADI') return ['Değiştirilmedi', ''];
  return QSTATUS[item.status] || [item.status, ''];
}
function activeQueueItem() { return (S?.cascade_queue || []).find((q) => q.madde_id === S.active_madde_id) || null; }
// Ön eleme bekleyen madde: henüz "değişiklik gerekiyor mu?" sorusu cevaplanmamış, taslağı ve kararı yok
function needsTriage(item) { return item && item.triage == null && !item.has_draft && !['ONAYLANDI', 'ONAYLANMADI'].includes(item.status); }
const UYUM = {
  UYUMLU: ['Üst norma uygun', 'green'], UYARI: ['Denetim uyarısı', 'amber'], IHLAL: ['Üst norma aykırı', 'red'],
  IHLAL_BASKA_NORM: ['Üst norma aykırı', 'red'], DENETLENMEDI: ['Denetlenmedi', 'amber']
};
const PAGES = { chat: 'Sohbet Asistanı', projects: 'Projeler', editor: 'Proje', library: 'Mevzuat Kütüphanesi', admin: 'Yönetici Paneli', llm: 'Model Ayarları' };
// Kaldırılan sayfaların eski bağlantıları (yer imleri, eski düğmeler) yeni yerlerine yönlenir
const PAGE_ALIAS = { dashboard: 'projects', history: 'projects', impact: 'editor', check: 'editor' };
const STEPS = ['Belge', 'Madde', 'Değişikliği yaz', 'Onay', 'Bağlı maddeler', 'Bitir ve indir'];

/* ---------------------------- Durum ---------------------------- */
let ME = null;       // giriş yapan kullanıcı
let S = null;        // sunucudan gelen çalışma alanı durumu
let CORPUS = null;   // külliyat bilgisi (belgeler, sayılar, tam graf)
const ui = {
  showExamples: false,
  page: 'chat', authMode: 'login', cmd: '', quote: '', manual: false,
  articleSearch: '', libSearch: '', libLevel: '', libDoc: null, libArticleSearch: '',
  checkTab: 'cross', graphFocus: undefined, dismissedBanner: null, frItems: [], reviewPreview: null,
  adaptingIds: new Set(), adaptFailures: new Set(), adaptControllers: {}, triaging: false, triageFailed: false,
  docCache: {}, docLoading: new Set(), expectedScroll: {}, syncPauseUntil: 0, scrollAnchor: null, revealUntil: 0, railDrag: null,
  chat: { loaded: false, list: [], convId: null, conv: null, sending: false, pendingText: '', draft: '', focusIdx: null, focusLabel: null, scrollBottom: false, openSources: new Set(),
    liveConvId: null, startedAck: false, followLive: false, pollTimer: null }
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
function dlLink(kind, name, label) {
  return `<a class="btn btn-outline btn-sm" href="/api/download_${kind}/${encodeURIComponent(name)}">${esc(label)}</a>`;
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

let modalReturnFocus = null;
function openModal(html) {
  if (!$('#modalRoot').innerHTML) modalReturnFocus = document.activeElement;
  $('#modalRoot').innerHTML = `<div class="modal-backdrop" data-act="modalBackdrop"><div class="modal" role="dialog" aria-modal="true" tabindex="-1">${html}</div></div>`;
  // Odak pencereye geçer: önce yazı alanı, yoksa ana düğme (Enter ile onaylanır), o da yoksa pencere
  const first = $('#modalRoot input, #modalRoot textarea') || $('#modalRoot .modal-foot .btn-primary') || $('#modalRoot .modal');
  if (first) first.focus();
}
function closeModal() {
  if (visNetwork) { try { visNetwork.destroy(); } catch (_) {} visNetwork = null; }
  $('#modalRoot').innerHTML = '';
  // Odak pencereyi açan düğmeye döner (ekranda hâlâ varsa)
  const back = modalReturnFocus;
  modalReturnFocus = null;
  if (back && document.contains(back) && typeof back.focus === 'function') back.focus({ preventScroll: true });
}
// Pencere açıkken Tab tuşu pencerenin içinde döner
function trapModalTab(e) {
  const modal = $('#modalRoot .modal');
  if (!modal) return;
  const items = [...modal.querySelectorAll('button, input, textarea, select, a[href], [tabindex]:not([tabindex="-1"])')].filter((x) => !x.disabled && x.offsetParent !== null);
  if (!items.length) { e.preventDefault(); return; }
  const firstEl = items[0], lastEl = items[items.length - 1];
  if (!modal.contains(document.activeElement)) { e.preventDefault(); firstEl.focus(); }
  else if (e.shiftKey && document.activeElement === firstEl) { e.preventDefault(); lastEl.focus(); }
  else if (!e.shiftKey && document.activeElement === lastEl) { e.preventDefault(); firstEl.focus(); }
}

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
  // Yönetici paneli yalnızca yöneticiye görünür; giriş yine Sohbet Asistanı ile açılır
  ['#navAdmin', '#navAdminSep', '#navLlm'].forEach((sel) => $(sel).classList.toggle('hidden', !isAdmin()));
  ui.admin = null; ui.llmSettings = null;
  $('#view').innerHTML = '<div class="empty"><span class="spinner"></span><p>Çalışma alanınız yükleniyor...</p></div>';
  // Önceki kullanıcının sohbet durumu yeni girişe taşınmasın
  Object.assign(ui.chat, { loaded: false, list: [], convId: null, conv: null, sending: false, pendingText: '', draft: '', focusIdx: null, focusLabel: null, openSources: new Set(), liveConvId: null, startedAck: false, followLive: false });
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
function isAdmin() { return ME?.role === 'yonetici'; }
function pageFromHash() { let p = (location.hash || '').replace('#/', ''); p = PAGE_ALIAS[p] || p; if ((p === 'admin' || p === 'llm') && !isAdmin()) return 'chat'; return PAGES[p] ? p : 'chat'; }
// Sayfa hemen değişir: navigate'ten sonra çağrılan render() yeni sayfayı çizer (eskiden önce eski sayfa
// yeniden çiziliyor, yeni sayfa hashchange ile geliyordu; kaydırma hedefi ve imleç arada kayboluyordu)
function navigate(page) { page = PAGE_ALIAS[page] || page; if (location.hash !== `#/${page}`) { location.hash = `#/${page}`; ui.page = pageFromHash(); } else { ui.page = page; render(); } }
window.addEventListener('hashchange', () => {
  const p = pageFromHash();
  if (p === ui.page && ui.lastPage === p) return;  // navigate + render ile zaten çizildi
  ui.page = p;
  if (ME && S) render();
});

function applyState(data, { silent = false } = {}) {
  if (!data) return;
  S = data;
  if (!silent || ['editor', 'projects'].includes(ui.page)) render();
  maybeRunCascade();
}

function render() {
  // Orta kaydırma çubuğu sürüklenirken ekran yeniden çizilmez (çubuk elden kaçmasın); bırakınca çizilir
  if (ui.railDrag) { ui.renderPending = true; return; }
  ui.renderPending = false;
  // Proje ekranı Projeler menüsünün altındadır
  const navPage = ui.page === 'editor' ? 'projects' : ui.page;
  document.querySelectorAll('.nav-item').forEach((a) => a.classList.toggle('active', a.dataset.page === navPage));
  $('#crumb').textContent = ui.page === 'editor' ? `Projeler / ${projectLabel()}` : (PAGES[ui.page] || '');
  const badge = $('#navEditorBadge');
  const pending = (S?.cascade_queue || []).filter((q) => !['ONAYLANDI', 'ONAYLANMADI'].includes(q.status)).length;
  if (S?.primary_approved && pending) { badge.textContent = pending; badge.classList.remove('hidden'); } else badge.classList.add('hidden');
  const keep = captureViewerScroll();
  const listTop = $('#articleList')?.scrollTop;
  const winTop = window.scrollY;
  // Odaktaki yazı kutusu hatırlanır: arka plandan gelen yeniden çizimde imleç kaçmasın
  const act = document.activeElement;
  const keepFocus = act && act.id && (act.tagName === 'INPUT' || act.tagName === 'TEXTAREA') && ui.lastPage === ui.page
    ? { id: act.id, s: act.selectionStart, e: act.selectionEnd } : null;
  const v = $('#view');
  const renderers = { projects: renderProjects, chat: renderChat, editor: renderEditor, library: renderLibrary, admin: renderAdmin, llm: renderLlmSettings };
  (renderers[ui.page] || renderChat)(v);
  const nf = keepFocus && document.getElementById(keepFocus.id);
  if (nf && document.activeElement !== nf) {
    nf.focus({ preventScroll: true });
    try { nf.setSelectionRange(Math.min(keepFocus.s, nf.value.length), Math.min(keepFocus.e, nf.value.length)); } catch (_) { /* seçim desteklenmeyen alan */ }
  }
  setupViewers(keep);
  setupRail();
  // Aynı ekranda yeniden çizimde sol madde listesi ve sayfa konumu korunur (zıplama olmasın).
  // Yeni içeriğe doğru yumuşak kaydırma sürerken araya giren çizim kaydırmayı kesmesin.
  if (listTop !== undefined && $('#articleList')) $('#articleList').scrollTop = listTop;
  if (Date.now() >= ui.revealUntil) { if (ui.lastPage === ui.page) window.scrollTo(0, winTop); else window.scrollTo(0, 0); }
  ui.lastPage = ui.page;
  // Eş madde aşaması başlayınca (arama ya da sorular) sayfa eş madde bölümüne kayar
  const phase = ui.page === 'editor' ? S?.peer_phase : null;
  if (phase && phase !== ui.lastPeerPhase && ['ARANIYOR', 'SORULUYOR'].includes(phase) && ui.lastPeerPhase !== undefined) ui.scrollTarget = ui.scrollTarget || '#peerSection';
  if (ui.page === 'editor') ui.lastPeerPhase = phase;
  // Bağlı maddelerde sıradaki madde kendiliğinden açıldıysa başlığı kısa süre vurgulanır (madde değişti)
  const activeId = ui.page === 'editor' ? S?.active_madde_id || null : undefined;
  if (activeId && ui.lastActiveMadde && activeId !== ui.lastActiveMadde && !ui.scrollTarget) ui.scrollTarget = { sel: '#wsHead', scroll: false };
  if (activeId !== undefined) ui.lastActiveMadde = activeId;
  if (ui.scrollTarget) {
    const t = ui.scrollTarget;
    ui.scrollTarget = null;
    requestAnimationFrame(() => reveal(t));
  }
}

/* Yönlendirme: bir eylemden sonra yeni çıkan ya da değişen bölüm kullanıcıya gösterilir.
   t: seçici, seçici listesi (ilk bulunan) ya da { sel, focus, scroll, flash, also }.
   - Bölüm ekranda değilse yumuşakça oraya kaydırılır (üstteki sabit çubuk payı CSS'te: scroll-padding-top)
   - Bölüm 1,5 sn hafifçe vurgulanır; "also" verilirse o öğe de vurgulanır (örn. önerilen metin kartı)
   - focus verilirse imleç o alana konur (sayfa kaydırılmadan) */
const REDUCED_MOTION = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
function reveal(t) {
  if (!t) return;
  if (typeof t === 'string' || Array.isArray(t)) t = { sel: t };
  const pick = (s) => [].concat(s || []).map((x) => (typeof x === 'string' ? $(x) : x)).find(Boolean) || null;
  const el = pick(t.sel);
  if (el && t.scroll !== false && t.block === 'nearest') {
    ui.revealUntil = Date.now() + 900;
    el.scrollIntoView({ behavior: REDUCED_MOTION ? 'auto' : 'smooth', block: 'nearest' });
  } else if (el && t.scroll !== false) {
    const r = el.getBoundingClientRect();
    const top = 72, vh = window.innerHeight;
    // Başı üst kısımda görünüyorsa ya da tamamı ekrandaysa kaydırılmaz
    const visible = t.always ? Math.abs(r.top - 84) < 24 : r.top >= top && (r.bottom <= vh || r.top <= vh * 0.45);
    if (!visible) {
      ui.revealUntil = Date.now() + 900;
      el.scrollIntoView({ behavior: REDUCED_MOTION ? 'auto' : 'smooth', block: 'start' });
    }
  }
  if (t.flash !== false) [el, pick(t.also)].forEach(flashEl);
  const f = pick(t.focus);
  if (f) f.focus({ preventScroll: true });
}
function flashEl(el) {
  if (!el) return;
  el.classList.remove('reveal-flash');
  void el.offsetWidth;  // animasyonu yeniden başlat
  el.classList.add('reveal-flash');
  setTimeout(() => el.classList.remove('reveal-flash'), 1700);
}
/* Proje / madde açılınca kalınan yere gidilir: aşamaya göre komut kutusu, madde arama,
   karşılaştırma ya da "Bitir ve indir" bölümü */
function landingTarget() {
  const st = currentStage();
  if (st === 1) return { focus: '#cmdInput', scroll: false, flash: false };
  if (st === 2) return { focus: '#articleSearch', scroll: false, flash: false };
  if (st === 6) return { sel: '#doneCard', always: true };
  if (activeQueueItem()?.status === 'ONERI') return { sel: '#peerView', always: true };
  return { sel: '#wsHead', always: true, focus: st <= 4 ? '#cmdInput' : null };
}
/* Komut / elle düzenleme sonucu: uyarı ya da bilgi kutusu varsa ona, yoksa karşılaştırmaya;
   önerilen metin kartı da vurgulanır */
function resultTarget() { return { sel: ['#turnBanner', '#wsHead'], also: '#focus-right' }; }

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

function viewerKey() { return `${ui.page}|${S?.active_madde_id || ''}|${S?.preselected_madde_id || ''}|${S?.selected_mevzuat_id || ''}|${ui.reviewPreview?.madde_id || ''}`; }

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

/* Karşılaştırma ekranının ortasındaki ortak kaydırma çubuğu.
   Panellerin kendi tekerlek kaydırması kapalıdır (CSS: .compare.has-rail .viewer-scroll), böylece fare
   panelin üzerindeyken tekerlek sayfayı kaydırır. Karşılaştırma yalnızca bu çubukla kayar: üzerinde
   tekerlek, tutup çekme, boş yere tıklama ya da (odaktayken) ok / Page Up-Down / Home-End tuşları.
   Çubuk sol paneli sürer; sağ panel syncScroll ile hedef maddeye hizalı izler. */
function railHTML() {
  return `<div class="vrail" id="vrail" role="scrollbar" tabindex="0" aria-orientation="vertical" aria-controls="vs-left vs-right"
    aria-label="Karşılaştırmayı kaydır" title="Karşılaştırmayı kaydırın: tekerlek ya da tutup çekin">
    <div class="vrail-cap" aria-hidden="true">⇅</div>
    <div class="vrail-track"><div class="vrail-thumb"></div></div></div>`;
}
function setupRail() {
  const rail = document.getElementById('vrail');
  const sc = document.getElementById('vs-left');
  ui.railLayout = null;
  if (!rail || !sc) return;
  const track = rail.querySelector('.vrail-track');
  const thumb = rail.querySelector('.vrail-thumb');
  const cap = rail.querySelector('.vrail-cap');
  const geom = () => {
    const max = Math.max(0, sc.scrollHeight - sc.clientHeight);
    const th = track.clientHeight;
    const size = max > 0 ? Math.min(th, Math.max(44, (th * sc.clientHeight) / sc.scrollHeight)) : th;
    return { max, th, size, room: Math.max(1, th - size) };
  };
  const layout = () => {
    // İz, panellerin kaydırma alanıyla aynı hizada (başlık şeridinin altında) durur
    const rr = rail.getBoundingClientRect(), sr = sc.getBoundingClientRect();
    track.style.top = `${sr.top - rr.top}px`;
    track.style.height = `${sr.height}px`;
    if (cap) cap.style.height = `${sr.top - rr.top}px`;
    const g = geom();
    thumb.style.height = `${g.size}px`;
    thumb.style.transform = `translateY(${g.max ? (g.room * sc.scrollTop) / g.max : 0}px)`;
    rail.classList.toggle('disabled', !g.max);
    rail.setAttribute('aria-valuenow', String(g.max ? Math.round((100 * sc.scrollTop) / g.max) : 0));
  };
  const scrollBy = (dy) => { sc.scrollTop = Math.max(0, Math.min(geom().max, sc.scrollTop + dy)); };
  let raf = 0;
  sc.addEventListener('scroll', () => { if (!raf) raf = requestAnimationFrame(() => { raf = 0; layout(); }); }, { passive: true });
  rail.addEventListener('wheel', (e) => {
    e.preventDefault();
    scrollBy(e.deltaMode === 1 ? e.deltaY * 32 : e.deltaMode === 2 ? e.deltaY * sc.clientHeight : e.deltaY);
  }, { passive: false });
  rail.addEventListener('pointerdown', (e) => {
    if (e.button !== 0) return;
    e.preventDefault();
    rail.focus({ preventScroll: true });
    const g = geom();
    if (!g.max) return;
    const tr = track.getBoundingClientRect();
    let grab = e.clientY - thumb.getBoundingClientRect().top;
    // Boş iz üzerine tıklandıysa tutamaç tıklanan yere gelir ve oradan sürüklenmeye devam edilir
    if (e.target !== thumb) {
      grab = g.size / 2;
      sc.scrollTop = ((e.clientY - tr.top - grab) / g.room) * g.max;
    }
    ui.railDrag = { grab };
    rail.classList.add('dragging');
    rail.setPointerCapture(e.pointerId);
  });
  rail.addEventListener('pointermove', (e) => {
    if (!ui.railDrag) return;
    const g = geom();
    const tr = track.getBoundingClientRect();
    sc.scrollTop = Math.max(0, Math.min(g.max, ((e.clientY - tr.top - ui.railDrag.grab) / g.room) * g.max));
  });
  rail.addEventListener('pointerup', railDragEnd);
  rail.addEventListener('pointercancel', railDragEnd);
  rail.addEventListener('keydown', (e) => {
    const page = sc.clientHeight * 0.9;
    const map = { ArrowDown: 48, ArrowUp: -48, PageDown: page, PageUp: -page, Home: -Infinity, End: Infinity };
    if (!(e.key in map)) return;
    e.preventDefault();
    const d = map[e.key];
    if (d === -Infinity) sc.scrollTop = 0; else if (d === Infinity) sc.scrollTop = geom().max; else scrollBy(d);
  });
  ui.railLayout = layout;
  layout();
}
function railDragEnd() {
  if (!ui.railDrag) return;
  ui.railDrag = null;
  document.getElementById('vrail')?.classList.remove('dragging');
  if (ui.renderPending) render();
}
window.addEventListener('resize', () => { if (ui.railLayout) ui.railLayout(); });
window.addEventListener('pointerup', railDragEnd);
window.addEventListener('blur', railDragEnd);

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

function currentProject() {
  return (S?.projects || []).find((x) => x.project_id === S?.current_project_id) || null;
}
function shortDoc(name) { return String(name || '').replace(/^Orta Doğu Teknik Üniversitesi\s+/, 'ODTÜ '); }
function projectLabel() {
  // Açık projenin adı (kullanıcının verdiği ya da otomatik ad) öncelikli
  const cur = currentProject();
  if (cur && cur.name && !(cur.auto_name && /^Proje P-/.test(cur.name))) return cur.name;
  return shortDoc(rawProjectLabel());
}
function rawProjectLabel() {
  const p = S?.primary_article_info;
  if (p) return `${p.mevzuat_adi} — ${p.madde_no}`;
  if (S?.has_active_article) return activeLabel();
  const pre = S?.preselected_article;
  if (pre && S?.selected_document_view?.mevzuat_adi) return `${S.selected_document_view.mevzuat_adi} — ${pre.madde_no}`;
  const fallback = S?.current_project_id ? `Proje ${S.current_project_id}` : 'Yeni proje';
  if (S?.selected_mevzuat_id) return S.selected_document_view?.mevzuat_adi || fallback;
  return fallback;
}

/* =====================================================================
   PROJELER
   Her değişiklik kimlikli bir projedir (P-0001 …) ve otomatik kaydedilir.
   Kutucukta: kimlik, ad, ilk değişiklik komutu, ilerleme özeti, durum ve son güncelleme.
   ===================================================================== */
/* Kutucuktaki kısa durum yazısı + alt şeridin rengi (done: yeşil, cascade: mavi, edit: turuncu) */
function projectStatus(pr) {
  const st = Number(pr.stage || 0);
  const o = pr.overview || {};
  if (st >= 6) return ['Tamamlandı', 'done'];
  if (st === 5) return [o.linked_total ? `Bağlı maddeler ${o.linked_total - (o.linked_pending || 0)}/${o.linked_total}` : 'Bağlı maddeler', 'cascade'];
  if (st === 4) return ['Düzenleniyor', 'edit'];
  if (o.has_article) return ['Madde seçildi', ''];
  if (o.has_document) return ['Belge seçildi', ''];
  return ['Yeni proje', ''];
}
function projectProgress(pr) {
  const o = pr.overview || {};
  const st = Number(pr.stage || 0);
  if (!o.has_document) return 'Henüz belge seçilmedi';
  if (!o.has_article) return 'Belge seçildi · madde seçilmedi';
  if (st >= 5) {
    const total = o.linked_total || 0;
    if (!total) return 'Ana madde onaylandı · bağlı madde yok';
    if (st >= 6) {
      const parts = [];
      if (o.linked_approved) parts.push(`${o.linked_approved} bağlı madde güncellendi`);
      if (o.linked_rejected) parts.push(`${o.linked_rejected} aynen kaldı`);
      return `Ana madde onaylandı · ${parts.join(', ')}`;
    }
    return `Ana madde onaylandı · bağlı maddeler ${total - (o.linked_pending || 0)}/${total}`;
  }
  if (!o.edit_count) return 'Madde seçildi · henüz değişiklik yok';
  const imp = o.impact_count ? `${o.impact_count} maddeyi etkileyebilir` : 'bağlı madde yok';
  return `${o.edit_count} düzenleme · ${imp}`;
}
function renderProjects(v) {
  const projects = S.projects || [];
  const card = (pr) => {
    const [label, cls] = projectStatus(pr);
    const o = pr.overview || {};
    const change = o.first_change;
    // Ayrıntılar kutucukta değil, fareyle üzerine gelince açılan kutuda
    const rows = [];
    if (change) rows.push(`<div class="ph-row"><span>İlk istek</span><p>“${esc(change)}”</p></div>`);
    if (o.edit_count > 1) rows.push(`<div class="ph-row"><span>Düzenleme</span><p>${o.edit_count} istek uygulandı</p></div>`);
    const progress = projectProgress(pr);
    rows.push(`<div class="ph-row"><span>Durum</span><p>${esc(progress)}</p></div>`);
    if (o.impact_count && !progress.includes('etkileyebilir')) rows.push(`<div class="ph-row"><span>Etki</span><p>${o.impact_count} maddeyi etkileyebilir</p></div>`);
    rows.push(`<div class="ph-row"><span>Kaynak</span><p>${esc(pr.origin || 'Yeni proje')}</p></div>`);
    rows.push(`<div class="ph-dates">Açıldı: ${esc(pr.created_at || '-')} · Son: ${esc(pr.updated_at || '-')}</div>`);
    return `<div class="project-card ${pr.is_current ? 'current' : ''} ${cls ? `stage-${cls}` : ''}">
      <button class="project-open" data-act="openProject" data-arg="${esc(pr.project_id)}" aria-label="${esc(pr.name)} projesini aç">
        <span class="project-id">${esc(pr.project_id)}${pr.is_current ? '<span class="project-here">açık</span>' : ''}</span>
        <strong class="project-name">${esc(pr.name)}</strong>
        <span class="project-meta"><span class="project-state">${esc(label)}</span><small>${esc(pr.updated_at || '')}</small></span>
      </button>
      <div class="project-hover" role="tooltip">${rows.join('')}</div>
      <div class="project-tools">
        <button data-act="renameProject" data-arg="${esc(pr.project_id)}" title="Adını değiştir" aria-label="Adını değiştir">✎</button>
        <button class="del" data-act="deleteProject" data-arg="${esc(pr.project_id)}" title="Projeyi sil" aria-label="Projeyi sil">×</button>
      </div></div>`;
  };
  v.innerHTML = `
  <div class="page-head"><div><h1>Projelerim</h1><p>Her değişiklik bir projedir ve otomatik kaydedilir. İstediğiniz zaman kaldığınız yerden devam edebilirsiniz.</p></div></div>
  <div class="project-grid">
    <button class="project-card project-new" data-act="newWork"><span class="project-plus">＋</span><strong>Yeni proje</strong></button>
    ${projects.map(card).join('')}
  </div>`;
}

/* =====================================================================
   MEVZUAT SOHBETİ
   Kaynak gösterimli soru-cevap ve fikir danışma. Cevaptaki [K#] etiketleri tıklanabilir;
   fikir danışmada "projede dene" önerisi yeni bir proje açar.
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
  // Proje listesi her durumda güncel gelir; listede yoksa proje silinmiştir (kimlik tekrar verilmez)
  const gone = p.project_id && !(S?.projects || []).some((x) => x.project_id === p.project_id);
  const goBtn = !p.project_id ? '' : gone
    ? `<span class="project-gone" title="${esc(p.project_id)} silindi">${esc(p.project_id)} · Bu deneme silindi</span>`
    : `<button class="btn btn-outline btn-sm" data-act="openProject" data-arg="${esc(p.project_id)}">${esc(p.project_id)} · Projeye git →</button>`;
  if (p.status === 'MASADA_ACILDI') foot = `<div class="actions">${gone ? '' : p.masa_sonucu === 'RED_WALL_BLOCKED' ? pill('Kırmızı Duvar\'a takıldı', 'red') : pill('Projede açıldı', 'green')}${goBtn}<button class="btn btn-ghost btn-sm" data-act="chatStartDraft" data-arg="${idx}">Tekrar dene</button></div>`;
  else if (p.status === 'REDDEDILDI') foot = `<div class="actions">${pill('Denenmedi', '')}<button class="btn btn-ghost btn-sm" data-act="chatStartDraft" data-arg="${idx}">Yine de projede dene</button></div>`;
  else foot = `<div class="actions"><button class="btn btn-primary btn-sm" data-act="chatStartDraft" data-arg="${idx}">Evet, projede dene</button><button class="btn btn-ghost btn-sm" data-act="chatDecline" data-arg="${idx}">Hayır</button></div>`;
  return `<div class="proposal"><div class="proposal-head">${pill(a[0], a[1])}<strong>Bu değişikliği yeni bir projede denemek ister misiniz?</strong></div>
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
  const list = open ? `<div class="source-list" id="srcList-${idx}">${srcs.map((s) => `<button class="source-item" data-act="chatOpenSource" data-arg="${idx}|${esc(s.label)}">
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
  const viewingLive = isViewingLiveChat();
  // Başka bir sekmede / sayfa yenilenmeden önce gönderilmiş, cevabı hâlâ hazırlanan sohbet
  const externalPending = !!ui.chat.conv?.pending && !viewingLive && !(ui.chat.sending && ui.chat.convId === ui.chat.liveConvId);
  const welcome = !msgs.length && !viewingLive && !externalPending;
  const stream = welcome
    ? `<div class="msg"><div class="msg-avatar">✳</div><div class="bubble">
        <p>Merhaba! ODTÜ ve YÖK mevzuatı hakkında sorularınızı yanıtlıyorum. Her cevabın altında dayandığı maddeleri görebilirsiniz.</p>
        <p>Bir değişiklik fikriniz varsa da sorabilirsiniz: üst normlara uygun olup olmadığını ve hangi maddeleri etkileyeceğini değerlendirip isterseniz yeni bir projede deneriz.</p></div></div>`
    : msgs.map(chatMessageHTML).join('');
  // Soru sunucuya yazılana kadar (birkaç milisaniye) soru balonu istemcide gösterilir; sonra sohbetin kendisinde durur
  const pendingUser = viewingLive
    ? `${ui.chat.startedAck ? '' : `<div class="msg user"><div class="bubble">${nl2br(ui.chat.pendingText)}</div></div>`}
    <div class="msg"><div class="msg-avatar">✳</div><div class="bubble" id="chatLive">${chatLiveHTML()}</div></div>`
    : externalPending ? '<div class="msg"><div class="msg-avatar">✳</div><div class="bubble"><div class="typing"><span class="spinner"></span> Cevap hazırlanıyor...</div></div></div>' : '';
  const list = ui.chat.list || [];
  const prevScroll = $('#chatStream')?.scrollTop;
  v.innerHTML = `
  <div class="page-head"><div><div class="eyebrow">YAPAY ZEKÂ DESTEKLİ SORU-CEVAP</div><h1>Sohbet Asistanı</h1></div></div>
  <div class="chat-layout">
    <section class="card chat-main">
      <div class="card-head chat-head"><div><strong>${esc(ui.chat.conv?.title || 'Yeni sohbet')}</strong><div class="card-sub">Cevaplar bilgilendirme amaçlıdır; resmî hukuki görüş yerine geçmez.</div></div></div>
      <div class="chat-stream" id="chatStream">${stream}${pendingUser}</div>
      <div class="composer"><div class="composer-row"><textarea id="chatInput" placeholder="${ui.chat.sending && !viewingLive ? 'Diğer sohbetteki sorunun cevabı hazırlanıyor; cevap gelince yeni soru sorabilirsiniz.' : 'Sorunuzu yazın... (ör. Azami süre sonunda kaç ek sınav hakkı var?)'}" ${ui.chat.sending || externalPending ? 'disabled' : ''}>${esc(ui.chat.draft || '')}</textarea>
        <button class="btn btn-primary btn-sm composer-send" data-act="chatSend" ${ui.chat.sending || externalPending ? 'disabled' : ''}>Gönder ↑</button></div>
        <div class="examples-toggle"><button class="text-link" data-act="toggleExamples" aria-expanded="${ui.showExamples}" title="Örnek sorular">Örnek sorular <span class="arrow">${ui.showExamples ? '▴' : '▾'}</span></button></div>
        ${ui.showExamples ? `<div class="chips composer-chips">${[...CHAT_EXAMPLES.info, ...CHAT_EXAMPLES.idea].map((q) => `<button class="chip" data-act="chatAskExample" data-arg="${esc(q)}">${esc(q)}</button>`).join('')}</div>` : ''}</div>
    </section>
    <aside class="chat-aside">
      <div class="card"><button class="new-chat-btn" data-act="chatNew">＋ Yeni sohbet</button>
        <div class="card-head" style="margin-top:12px"><h3>Sohbetlerim</h3></div>
        ${list.map((c) => {
          const busyConv = c.pending || (ui.chat.sending && c.conversation_id === ui.chat.liveConvId);
          return `<div class="list-row conv-row ${c.conversation_id === ui.chat.convId ? 'active' : ''}"><button class="row-main conv-open" data-act="chatOpen" data-arg="${esc(c.conversation_id)}" title="${esc(c.title)}">${esc(c.title)}</button>
          ${busyConv ? '<span class="spinner conv-spinner" title="Cevap hazırlanıyor"></span>' : `<button class="btn btn-ghost btn-sm" data-act="chatDelete" data-arg="${esc(c.conversation_id)}" title="Sohbeti sil">×</button>`}</div>`;
        }).join('')
          || '<div class="empty" style="padding:14px">Henüz sohbetiniz yok.</div>'}</div>
    </aside>
  </div>`;
  const st = $('#chatStream');
  if (st && ui.chat.scrollBottom) { st.scrollTop = st.scrollHeight; ui.chat.scrollBottom = false; }
  else if (st && prevScroll !== undefined) st.scrollTop = prevScroll;
  if (!ui.chat.sending) $('#chatInput')?.focus({ preventScroll: true });
  // Cevabı bu sekmenin dışında hazırlanan sohbet açıksa, cevap gelene kadar birkaç saniyede bir yenilenir
  if (externalPending && !ui.chat.pollTimer) {
    ui.chat.pollTimer = setTimeout(async () => {
      ui.chat.pollTimer = null;
      const id = ui.chat.convId;
      if (!id || ui.page !== 'chat') return;
      try {
        const r = await api(`/api/chat/conversations/${encodeURIComponent(id)}`);
        if (ui.chat.convId === id) { ui.chat.conv = r.conversation; if (!r.conversation.pending) { ui.chat.scrollBottom = true; loadChatList(); } }
      } catch (_) { /* sohbet silinmiş olabilir */ }
      if (ui.page === 'chat') render();
    }, 4000);
  }
}

// Ekrandaki sohbet, cevabı şu an akan sohbet mi?
function isViewingLiveChat() {
  if (!ui.chat.sending) return false;
  if (ui.chat.liveConvId) return ui.chat.convId === ui.chat.liveConvId;
  return ui.chat.followLive && ui.chat.convId === null;  // yeni sohbetin kimliği henüz gelmedi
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
  // Canlı cevabın sohbeti: mevcut sohbet ya da (yeni sohbetse) sunucunun "started" olayıyla gelecek kimlik
  ui.chat.liveConvId = ui.chat.convId; ui.chat.startedAck = false; ui.chat.followLive = true;
  ui.chat.live = { status: 'Mesaj gönderiliyor', target: '', shown: '', started: Date.now(), raf: null, lastTs: 0, carry: 0, draining: false, onDrained: null };
  render();
  const timer = setInterval(() => { const el = $('#chatSec'); if (el) el.textContent = `· ${Math.round((Date.now() - ui.chat.live.started) / 1000)} sn`; }, 1000);
  let res = null;
  try {
    res = await chatAskStream({ message: msg, conversation_id: ui.chat.convId }, (ev, data) => {
      if (ev === 'started') {
        // Soru sohbete yazıldı: yeni sohbet hemen "Sohbetlerim" listesinde, dönen işaretle görünür
        const id = data.conversation.conversation_id;
        ui.chat.liveConvId = id; ui.chat.startedAck = true;
        ui.chat.list = data.conversations || ui.chat.list;
        if (ui.chat.followLive && (ui.chat.convId === null || ui.chat.convId === id)) { ui.chat.convId = id; ui.chat.conv = data.conversation; ui.chat.scrollBottom = true; }
        if (ui.page === 'chat') render();
      } else if (ev === 'status') { ui.chat.live.status = data.text || ui.chat.live.status; updateChatLive(); }
      else if (ev === 'delta') { ui.chat.live.target += data.text || ''; chatTypeKick(); }
    });
    await chatTypeDrain();
  }
  catch (err) {
    if (err.message !== 'Oturum kapandı.') toast(err.message, 'error');
    if (isViewingLiveChat()) ui.chat.draft = msg;  // soru, yazıldığı sohbet açıksa kutuya geri konur
  }
  finally { clearInterval(timer); chatTypeStop(); }
  const liveId = ui.chat.liveConvId;
  const viewing = isViewingLiveChat();
  Object.assign(ui.chat, { sending: false, liveConvId: null, startedAck: false, followLive: false });
  if (res) {
    ui.chat.list = (res.conversations || ui.chat.list).map((c) => (c.conversation_id === liveId ? { ...c, pending: false } : c));
    if (viewing) { ui.chat.conv = res.conversation; ui.chat.convId = res.conversation.conversation_id; ui.chat.scrollBottom = true; }
  } else if (liveId) {
    // Cevap üretilemedi: sunucu soruyu geri aldı (boş kalan yeni sohbet silindi); ekran ve liste tazelenir
    await loadChatList();
    if (ui.chat.convId === liveId) {
      try { ui.chat.conv = (await api(`/api/chat/conversations/${encodeURIComponent(liveId)}`)).conversation; }
      catch (_) { ui.chat.convId = null; ui.chat.conv = null; }
    }
  }
  if (ui.page === 'chat') render();
  // "evet" gibi bir cevapla bekleyen öneri kabul edildiyse proje açılır (yalnızca o sohbet açıksa)
  const last = viewing ? res?.conversation?.messages?.slice(-1)[0] : null;
  if (last && last.start_draft_for != null) chatStartDraft(last.start_draft_for);
}

async function chatStartDraft(idx) {
  const m = ui.chat.conv?.messages?.[Number(idx)];
  if (!m || !m.proposal) return;
  const r = await busy('Proje açılıyor, taslak hazırlanıyor...', `${m.proposal.label} · değişiklik yazılıyor ve üst norm denetimi yapılıyor`,
    () => api('/api/chat/start_draft', { conversation_id: ui.chat.convId, message_index: Number(idx) }));
  if (!r) return;
  ui.chat.conv = r.conversation;
  Object.assign(ui, { cmd: '', quote: '', manual: false, articleSearch: '', dismissedBanner: null, reviewPreview: null });
  ui.adaptFailures.clear(); ui.triageFailed = false;
  S = r.state;
  ui.scrollTarget = S.has_active_article ? resultTarget() : landingTarget();
  navigate('editor'); render();
  if ((S.work_stage || 0) >= 4) toast(`${S.current_project_id || 'Proje'} açıldı ve kaydedildi.`, 'success');
  else if (S.last_turn?.turn_action === 'RED_WALL_BLOCKED') toast('Proje açıldı ancak Kırmızı Duvar değişikliği durdurdu; gerekçesi ekranda.', 'error');
  else toast('Proje açıldı.', '');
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
  <div class="page-head"><div><div class="eyebrow"><button class="text-link" data-act="go" data-arg="projects">← Projeler</button>${S.current_project_id ? ` · ${esc(S.current_project_id)}` : ''}</div>
    <h1 class="project-title">${esc(projectLabel())}${S.current_project_id ? `<button class="title-edit" data-act="renameProject" data-arg="${esc(S.current_project_id)}" title="Proje adını değiştir" aria-label="Proje adını değiştir">✎</button>` : ''}</h1></div>
    <div class="actions">${st > 1 ? '<button class="btn btn-ghost btn-sm" data-act="newWork">＋ Yeni proje</button>' : ''}</div></div>
  ${stepperHTML()}
  ${body}`;
  bindEditorDom();
}

/* ---- Adım 6: bitir ve indir (eski "Kontrol ve Çıktılar" sayfası) ---- */
function editorDoneHTML() {
  const r = S.full_check_report;
  const exportsList = S.modified_document_exports || [];
  const notes = S.review_notes || [];
  return `
  ${bannerHTML()}
  ${reviewPreviewHTML()}
  ${(S.review_queue || []).length && !S.review_edit ? `<div class="card review-edit-card"><div><div class="mini-label">Toplu düzenleme duraklatıldı</div>
    <strong>Sırada ${S.review_queue.length} madde var</strong><div class="card-sub">${S.review_queue.map((x) => esc(x.etiket || x.madde_id)).join(', ')}</div></div>
    <div class="actions"><button class="btn btn-ghost btn-sm" data-act="reviewBatchCancel">İptal et</button><button class="btn btn-primary btn-sm" data-act="reviewNext">Devam et</button></div></div>` : ''}
  <div class="card done-card ${S.full_check_stale ? 'stale' : ''}" id="doneCard"><div><h3>Tüm kararlar verildi</h3>
    <div class="card-sub">${!r ? 'Son kontrolü yapın; ardından belgeleri indirin.'
      : S.full_check_stale ? 'Son kontrolden sonra değişiklik yaptınız; aşağıdaki rapor güncel değil. Düzenlemeleri bitirince son kontrolü yenileyin.'
        : 'Belgeleri aşağıdan indirebilirsiniz.'}</div></div>
    <div class="actions">${!r ? '<button class="btn btn-primary" data-act="runCheck">✓ Son kontrolü yap</button>'
      : S.full_check_stale ? '<button class="btn btn-primary" data-act="runCheck">↻ Son kontrolü yenile</button>'
        : '<button class="btn btn-secondary btn-sm" data-act="runCheck">↻ Kontrolü yenile</button>'}</div></div>

  <div class="card" style="margin-top:16px"><div class="card-head"><h3>İndir</h3></div>
    ${S.docx_filename || S.comparison_pdf_filename ? `<div class="list-row"><div class="row-main"><strong>Değişiklik paketi</strong><small>Tüm kararlarınız ve mevcut / önerilen metin karşılaştırması</small></div>
      <div class="actions">${S.docx_filename ? dlLink('docx', S.docx_filename, '⬇ Word') : ''}${S.comparison_pdf_filename ? dlLink('pdf', S.comparison_pdf_filename, '⬇ Karşılaştırma cetveli') : ''}</div></div>` : ''}
    ${exportsList.map((e) => `<div class="list-row"><div class="row-main"><strong>${esc(e.mevzuat_adi)}</strong><small>Değişikliklerin işlendiği son hâli</small></div>
      <div class="actions">${e.full_docx_filename ? dlLink('docx', e.full_docx_filename, '⬇ Word') : ''}${e.updated_pdf_filename ? dlLink('pdf', e.updated_pdf_filename, '⬇ PDF') : ''}</div></div>`).join('')}
    ${S.docx_filename || exportsList.length ? '' : '<div class="empty">Onaylanmış değişiklik olmadığı için indirilecek belge yok.</div>'}
    ${notes.length ? `<div class="review-notes"><div class="mini-label">Pakete eklenen son kontrol notları (${notes.length}) · Word çıktısında "Son kontrol notları" bölümünde yer alır</div>
      ${notes.map((n, i) => `<div class="list-row"><div class="row-main"><strong>${esc(n.etiket || 'Son kontrol bulgusu')}</strong><small>${esc(n.aciklama)}</small></div>
        <div class="actions"><button class="btn btn-ghost btn-sm" data-act="noteRemove" data-arg="${i}">Paketten çıkar</button></div></div>`).join('')}</div>` : ''}</div>

  ${r ? `<div id="checkReport" style="margin-top:16px">${checkReportHTML(r)}</div>` : ''}`;
}

/* ---- Adım 1: Mevzuat seçimi ---- */
function editorDocPicker() {
  const groups = [1, 2, 3, 4].map((level) => {
    const docs = (CORPUS.documents || []).filter((d) => d.norm_seviyesi === level);
    if (!docs.length) return '';
    return `<div class="doc-group"><div class="doc-group-head">${lvl(level)}${level <= 2 ? '<span class="card-sub" style="margin:0">· üst norm, yalnızca incelenebilir</span>' : ''}</div>
      <div class="doc-list">${docs.map(docRow).join('')}</div></div>`;
  }).join('');
  return `
  ${bannerHTML()}
  <div class="card composer-hero"><h3 style="margin-bottom:10px">Ne değiştirmek istiyorsunuz?</h3>
  ${composerHTML('Örn. Lisans yönetmeliği 35. maddeye, başvuruların elektronik ortamda alınacağını ekle.', ['Lisans yönetmeliğinde azami öğrenim süresini değiştir', 'Ek sınav başvurularının elektronik ortamda alınacağını ekle'])}</div>
  <div class="card" style="margin-top:16px"><div class="card-head"><div><h3>Ya da belgeyi seçin</h3><div class="card-sub">Belgeyi açıp değiştirmek istediğiniz maddeye tıklayın.</div></div></div>${groups}</div>`;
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
  // Uyum taslağı yalnızca bağlı maddelerde hazırlanır. (Komut işlenirken active_madde_id ve
  // needs_llm_adaptation_for ikisi de null olabilir; null === null ana maddede yanlış mesaj gösteriyordu.)
  const qItem = isCascade ? activeQueueItem() : null;
  const review = S.review_edit;
  const isReviewArticle = !!review && review.madde_id === S.active_madde_id;
  const triagePending = isCascade && !decided && needsTriage(qItem) && !ui.triageFailed;
  const adapting = isCascade && !!S.active_madde_id && !decided
    && (triagePending || S.needs_llm_adaptation_for === S.active_madde_id || ui.adaptingIds.has(S.active_madde_id)) && versions.length <= 1;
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
  const leftFocus = `<div class="focus-card left" id="focus-left"><div class="focus-top"><span class="focus-chip">Yürürlükteki hâli</span></div>
    ${bolumHTML}<div class="pdf-art-title">${esc(articleTitle(ta))}</div>
    <div class="pdf-art-body">${cv.split_diff?.left_html || esc(cv.original_version?.draft_text)}</div></div>`;
  let rightBody;
  if (adapting) rightBody = `<div class="empty" style="font-family:Inter,sans-serif"><span class="spinner"></span><p>${triagePending
    ? 'Bu maddede değişiklik gerekip gerekmediğine bakılıyor...'
    : isPeer(qItem) ? 'Ana maddeyle aynı değişikliği uygulayan taslak hazırlanıyor...' : 'Onaylanan üst maddeye göre uyum taslağı hazırlanıyor...'}</p></div>`;
  else if (ui.manual) rightBody = `<textarea id="manualText">${esc(cur.draft_text)}</textarea>
    <div style="display:flex;gap:8px;margin-top:8px;font-family:Inter,sans-serif"><input id="manualNote" class="input" placeholder="Değişiklik notu (isteğe bağlı)">
    <button class="btn btn-outline btn-sm" data-act="toggleManual">Vazgeç</button><button class="btn btn-success btn-sm" data-act="saveManual">Denetle ve kaydet</button></div>`;
  else rightBody = `<div class="pdf-art-body" id="draftPane">${hasDraft ? (cv.split_diff?.right_html || esc(cur.draft_text)) : esc(cur.draft_text)}</div>`;
  const rightFocus = `<div class="focus-card right" id="focus-right"><div class="focus-top"><span class="focus-chip">${hasDraft ? 'Önerilen hâli' : 'Henüz değişiklik yok'}</span>
    ${locked || adapting || ui.manual ? '' : '<button class="focus-btn" data-act="toggleManual">✎ Metni elle düzenle</button>'}</div>
    ${bolumHTML}<div class="pdf-art-title">${esc(articleTitle(ta))}</div>${rightBody}</div>`;

  return `
  ${review ? reviewEditCardHTML(isReviewArticle) : ''}
  ${S.primary_approved ? dominoPanelHTML() : ''}
  ${bannerHTML()}
  <div class="ws-head" id="wsHead">
    <div><div class="mini-label">${esc(b.mevzuat_adi)}</div>
      <div class="ws-title">${esc(ta.madde_no)} — ${esc(ta.madde_basligi || '')}</div>
      <div class="actions" style="margin-top:6px">${isReviewArticle ? pill('Son kontrol düzeltmesi', 'blue') : isCascade ? pill(isPeer(qItem) ? 'Eş madde' : qItem && qItem.depth > 1 ? `Bağlı madde · ${qItem.depth}. seviye` : 'Bağlı madde', 'blue') : ''} ${locked ? pill('Üst norm · değiştirilemez', 'amber') : ''}
        ${decided ? (qItem ? pill(...queueStatus(qItem)) : pill(decided === 'ONAYLANDI' ? 'Onaylandı' : 'Orijinal korundu', decided === 'ONAYLANDI' ? 'green' : 'red')) : ''}</div>
      ${isReviewArticle ? `<div class="card-sub" style="margin-top:6px">Son kontrolde bulunan konu: ${esc(review.gerekce || '—')}</div>` : isCascade && qItem ? chainNoteHTML(qItem) : ''}</div>
    <div class="toolbar">
      ${idx > 0 && !decided ? '<button class="btn btn-outline btn-sm" data-act="undo" title="Son değişikliği geri al">↶ Önceki hâline dön</button>' : ''}
    </div>
  </div>

  ${qItem?.status === 'ONERI' ? `<div class="single-view" id="peerView">
    ${viewerHTML('main', 'Yürürlükteki metin', '', docPageHTML(b.mevzuat_adi, articles, S.active_madde_id, leftFocus.replace('id="focus-left"', 'id="focus-main"'), { note, changed }))}
  </div>` : `<div class="compare has-rail">
    ${viewerHTML('left', 'Yürürlükteki metin', pill(`−${stats.removed_words || 0}`, 'red'), docPageHTML(b.mevzuat_adi, articles, S.active_madde_id, leftFocus, { note }))}
    ${railHTML()}
    ${viewerHTML('right', 'Önerilen metin', pill(`+${stats.added_words || 0}`, 'green'), docPageHTML(b.mevzuat_adi, articles, S.active_madde_id, rightFocus, { note, changed }))}
  </div>`}
  ${!hasDraft && !locked && !adapting ? '<div class="card-sub" style="margin-top:10px">İpucu: Sağdaki metinden bir bölümü fareyle seçerseniz değişiklik yalnızca o bölüme uygulanır.</div>' : ''}

  ${locked || S.all_cascade_completed || qItem?.status === 'ONERI' || isReviewArticle ? '' : `<div style="margin-top:14px">${composerHTML(
    idx > 0 ? 'Taslakta başka ne değişsin?' : 'Bu maddede ne değişsin? Örn. "Başvuruların elektronik ortamda alınacağını ekle"',
    idx > 0 ? ['Daha sade yaz', 'Son değişikliği geri al'] : [])}</div>`}

  ${decisionBarHTML(isCascade, idx, locked, adapting)}

  ${impactLineHTML()}`;
}

function decisionBarHTML(isCascade, idx, locked, adapting) {
  if (S.review_edit && S.review_edit.madde_id === S.active_madde_id) return reviewDecisionBarHTML();
  if (locked || S.all_cascade_completed) return '';
  if (!isCascade && S.primary_approved) return '';
  // H2: Kırmızı Duvar'a takılmış metin onaylanamaz (sunucu da reddeder)
  const curVer = S.comparison_view?.current_version || {};
  const redWall = curVer.conflict_level === 'BLOKLAYICI_KIRMIZI_DUVAR';
  const canApprove = (isCascade ? !adapting : idx > 0) && !redWall;
  const decided = isCascade ? S.package_decisions?.[S.active_madde_id]?.decision : null;
  const qItem = isCascade ? activeQueueItem() : null;
  if (qItem && qItem.status === 'ONERI') {
    return `<div class="decision-bar"><div><strong>Bu madde de konuyla ilgili görünüyor</strong>
      <div class="card-sub">${esc(qItem.triage_gerekce || 'Ana maddedeki değişiklikle aynı kuralı içeriyor.')}<br>Bu maddeyi de değiştirmek ister misiniz? "Evet" derseniz ana maddeyle aynı değişikliği uygulayan taslak hazırlanır; onaylamadan önce inceleyebilirsiniz.</div></div>
      <div class="actions"><button class="btn btn-outline btn-sm" data-act="peerNo" data-arg="${esc(qItem.madde_id)}" ${ui.peerDeciding ? 'disabled' : ''}>Hayır, kalsın</button>
      <button class="btn btn-primary" data-act="peerYes" data-arg="${esc(qItem.madde_id)}" ${ui.peerDeciding ? 'disabled' : ''}>Evet, değiştir</button></div></div>`;
  }
  if (qItem && isPeer(qItem) && decided === 'ONAYLANMADI') {
    return `<div class="decision-bar"><div><strong>Bu eş madde değiştirilmedi</strong>
      <div class="card-sub">Yürürlükteki metin korundu.</div></div></div>`;
  }
  if (qItem && qItem.otomatik_karar && decided === 'ONAYLANMADI') {
    // Ön elemede "değişiklik gerekmiyor" denip orijinali otomatik korunan madde
    return `<div class="decision-bar"><div><strong>Bu maddede değişiklik gerekmedi</strong>
      <div class="card-sub">Ön değerlendirme: ${esc(qItem.triage_gerekce || 'üst maddedeki değişiklik bu maddeyi etkilemiyor.')} Orijinal metin korundu.</div></div>
      <div class="actions"><button class="btn btn-outline btn-sm" data-act="forceAdapt" data-arg="${esc(qItem.madde_id)}">Yine de uyum taslağı hazırla</button></div></div>`;
  }
  const sub = redWall
    ? `Bu metin üst norm denetiminde Kırmızı Duvar'a takıldı${curVer.ihlal_edilen_ust_norm_id ? ` (${esc(curVer.ihlal_edilen_ust_norm_id)})` : ''}; onaylanamaz. Metni düzeltin, başka bir versiyon seçin veya orijinal metni koruyun.`
    : isCascade
    ? (decided ? `Kararınız: ${decided === 'ONAYLANDI' ? 'düzenleme onaylandı' : 'orijinal metin korundu'}. İsterseniz değiştirebilirsiniz.`
      : adapting ? 'Uyum önerisi hazırlanıyor. Bu maddede değişiklik gerekmiyorsa orijinal metni şimdi koruyabilirsiniz.'
        : 'Önerilen uyum metnini onaylayın ya da mevcut metni koruyun.'
          + (qItem && qItem.triage === 'GEREKLI' && qItem.triage_gerekce ? ` <br><span style="color:var(--muted)">Neden: ${esc(qItem.triage_gerekce)}</span>` : ''))
    : idx > 0 ? 'Onayladığınızda önce aynı değişikliği alması gerekebilecek eş maddelere, sonra bağlı maddelere bakılır.' : 'Onaylamak için önce bir değişiklik yapın.';
  return `<div class="decision-bar"><div><strong>${isCascade ? (isPeer(qItem) ? 'Bu eş madde için kararınız' : 'Bu bağlı madde için kararınız') : 'Taslak hazır mı?'}</strong>
    <div class="card-sub">${sub}</div></div>
    <div class="actions">${isCascade ? '<button class="btn btn-danger-outline btn-sm" data-act="decide" data-arg="ONAYLANMADI">Orijinal metni koru</button>' : ''}
    <button class="btn btn-success" data-act="decide" data-arg="ONAYLANDI" ${canApprove ? '' : 'disabled'}>✓ Düzenlemeyi onayla</button></div></div>`;
}

function impactLineHTML() {
  const ia = S.impact_analysis || {};
  const n = ia.total_affected_count ?? (ia.direct_dependents || []).length;
  if (!Object.keys(ia).length || S.primary_approved) return '';
  const deps = [...(ia.direct_dependents || []), ...(ia.indirect_dependents || [])];
  const mapBtn = graphHasNode(S.active_madde_id) ? '<button class="btn btn-ghost btn-sm" data-act="openGraph">İlişki haritası</button>' : '';
  if (!n) {
    return `<div class="card" style="margin-top:14px;display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap">
      <div><strong>Bu maddeye bağlı başka madde görünmüyor</strong><div class="card-sub">Değişiklik yalnızca bu maddeyi etkiler.</div></div>${mapBtn}</div>`;
  }
  return `<details class="card impact-box" style="margin-top:14px">
    <summary><span><strong>Bu değişiklik ${n} maddeyi etkileyebilir</strong>
      <span class="card-sub" style="display:block">Onayladıktan sonra bu maddeler size tek tek gösterilecek. Listeyi görmek için tıklayın.</span></span></summary>
    <div style="margin-top:10px">${deps.map((d) => `<div class="list-row"><div class="row-main"><strong>${esc(d.mevzuat_adi)} — ${esc(d.madde_no)}</strong>
      <small>${esc(d.madde_basligi || '')}${d.degree === 2 ? ' · dolaylı' : ''}</small></div>${pill(REL[d.iliski_tipi] || 'Bağlı', '')}</div>`).join('')}
    <div style="display:flex;justify-content:flex-end;margin-top:8px">${mapBtn}</div></div></details>`;
}

function parentLabel(id) {
  const q = (S.cascade_queue || []).find((x) => x.madde_id === id);
  if (q) return shortDoc(`${q.mevzuat_adi} ${q.madde_no}`);
  const pa = S.primary_article_info || {};
  return id === S.primary_madde_id && pa.madde_no ? shortDoc(`${pa.mevzuat_adi || ''} ${pa.madde_no}`.trim()) : id;
}
// Proje ekranı başlığında, bağlı maddenin hangi maddeye bağlı olarak listeye girdiği
function chainNoteHTML(item) {
  if (item.iliski_tipi === 'SON_KONTROL') return `<div class="card-sub" style="margin-top:6px">Son kontrolde eklendi${item.triage_gerekce ? `: ${esc(item.triage_gerekce)}` : ''}</div>`;
  if (isPeer(item)) return `<div class="card-sub" style="margin-top:6px">Eş madde: ${esc(parentLabel(item.parent_madde_id))} ile aynı kuralı içeriyor${item.triage_gerekce ? ` — ${esc(item.triage_gerekce)}` : ''}</div>`;
  const chain = [];
  let cur = item;
  while (cur && chain.length < 6) {
    chain.unshift(parentLabel(cur.parent_madde_id));
    cur = (S.cascade_queue || []).find((x) => x.madde_id === cur.parent_madde_id);
  }
  return `<div class="card-sub" style="margin-top:6px">Değişiklik zinciri: ${chain.map(esc).join(' → ')} → <strong>bu madde</strong></div>`;
}

function peerSectionHTML() {
  const peers = (S.cascade_queue || []).filter(isPeer);
  const searching = S.peer_phase === 'ARANIYOR';
  if (!searching && !peers.length) return '';
  const head = `<div class="peer-head"><strong>Konuyla ilgili diğer maddeler (eş maddeler)</strong>
    <div class="card-sub">Bu maddeler ana maddeye atıf yapmıyor ama aynı kuralı içeriyor. Her biri için değiştirmek isteyip istemediğinizi seçin;
      "Evet" derseniz ana maddeyle aynı değişikliği uygulayan taslak hazırlanır ve onayınıza sunulur.</div></div>`;
  if (searching) return `<div id="peerSection">${head}<div class="peer-searching"><span class="spinner"></span>Aynı değişikliğin uygulanması gerekebilecek maddeler aranıyor...</div></div>`;
  return '<div id="peerSection">' + head + peers.map((item) => {
    const [label, cls] = queueStatus(item);
    const decidedItem = ['ONAYLANDI', 'ONAYLANMADI'].includes(item.status);
    const adapting = !decidedItem && item.status !== 'ONERI' && !item.has_draft && (item.is_adapting || ui.adaptingIds.has(item.madde_id));
    const failed = ui.adaptFailures.has(item.madde_id) && !item.has_draft;
    const ask = item.status === 'ONERI';
    return `<div class="peer-item ${item.madde_id === S.active_madde_id ? 'active' : ''}">
      <button class="queue-item peer" data-act="openArticle" data-arg="${esc(item.madde_id)}">
        <span class="queue-num">≡</span><span class="row-main"><strong>${esc(item.mevzuat_adi)} — ${esc(item.madde_no)}</strong>${item.triage_gerekce ? `<small>${esc(item.triage_gerekce)}</small>` : ''}</span>
        ${adapting ? '<span class="spinner" title="Taslak hazırlanıyor"></span>' : failed ? `<span class="pill red" data-act="retryAdapt" data-arg="${esc(item.madde_id)}">Hazırlanamadı · tekrar dene</span>` : ''}
        ${pill(label, cls)}</button>
      ${ask ? `<div class="peer-actions"><span>Bu maddeyi de değiştirmek ister misiniz?</span>
        <button class="btn btn-outline btn-sm" data-act="peerNo" data-arg="${esc(item.madde_id)}" ${ui.peerDeciding ? 'disabled' : ''}>Hayır, kalsın</button>
        <button class="btn btn-primary btn-sm" data-act="peerYes" data-arg="${esc(item.madde_id)}" ${ui.peerDeciding ? 'disabled' : ''}>Evet, değiştir</button></div>` : ''}
    </div>`;
  }).join('');
}

function dominoPanelHTML() {
  const all = S.cascade_queue || [];
  const q = all.filter((i) => !isPeer(i));
  const peerOpen = ['ARANIYOR', 'SORULUYOR'].includes(S.peer_phase);
  const done = all.filter((i) => ['ONAYLANDI', 'ONAYLANMADI'].includes(i.status)).length;
  const pct = all.length ? Math.round((done / all.length) * 100) : (peerOpen ? 0 : 100);
  // Tüm kararlar verilince 6. adıma (Bitir ve indir) geçilir; bu panel yalnızca 5. adımda görünür
  return `<div class="card" id="dominoPanel" style="margin-bottom:14px"><div class="card-head" style="margin-bottom:4px"><div><h3>${peerOpen ? 'Ana madde onaylandı' : 'Bağlı maddeler'}</h3>
    <div class="card-sub">${peerOpen
      ? 'Önce aynı değişikliği alması gerekebilecek eş maddelere bakılır. Eş maddelere karar verdikten sonra, onayladığınız bütün maddelerin bağlı maddeleri listelenir.'
      : 'Önce hangi maddelerin değişmesi gerektiğine bakılır; gerekenler için uyum önerisi hazırlanır. Değiştirerek onayladığınız maddenin kendi bağlı maddeleri de listeye eklenir.'}</div></div>
    <strong style="font-size:13px">${done}/${all.length}</strong></div>
    <div class="progress"><div style="width:${pct}%"></div></div>
    ${peerSectionHTML()}
    ${!peerOpen && all.some(isPeer) && q.length ? '<div class="peer-head" style="margin-top:12px"><strong>Bağlı maddeler</strong></div>' : ''}
    ${!peerOpen && !q.length ? '<div class="card-sub" style="margin-top:8px">Onaylanan maddelere atıf yapan, değiştirilebilir bir madde yok.</div>' : ''}
    ${q.map((item, i) => {
      const [label, cls] = queueStatus(item);
      const decidedItem = ['ONAYLANDI', 'ONAYLANMADI'].includes(item.status);
      const triaging = needsTriage(item) && (S.cascade_triaging || ui.triaging);
      const adapting = !decidedItem && (triaging || item.is_adapting || ui.adaptingIds.has(item.madde_id));
      const failed = ui.adaptFailures.has(item.madde_id) && !item.has_draft;
      const depth = Math.max(1, item.depth || 1);
      const sub = item.iliski_tipi === 'SON_KONTROL' ? 'Son kontrolde eklendi'
        : depth > 1 ? `${depth}. seviye · ${esc(parentLabel(item.parent_madde_id))} maddesine bağlı`
        : item.parent_madde_id && item.parent_madde_id !== S.primary_madde_id ? `${esc(parentLabel(item.parent_madde_id))} maddesine bağlı (eş madde)`
        : item.otomatik_karar && item.triage_gerekce ? esc(item.triage_gerekce) : '';
      return `<button class="queue-item ${item.madde_id === S.active_madde_id ? 'active' : ''} ${depth > 1 ? 'nested' : ''}" style="--depth:${depth - 1}" data-act="openArticle" data-arg="${esc(item.madde_id)}">
        <span class="queue-num">${i + 1}</span><span class="row-main"><strong>${esc(item.mevzuat_adi)} — ${esc(item.madde_no)}</strong>${sub ? `<small>${sub}</small>` : ''}</span>
        ${adapting ? `<span class="spinner" title="${triaging ? 'Değişiklik gerekip gerekmediğine bakılıyor' : 'Öneri hazırlanıyor'}"></span>` : failed ? `<span class="pill red" data-act="retryAdapt" data-arg="${esc(item.madde_id)}">Hazırlanamadı · tekrar dene</span>` : ''}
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
    return `<div id="turnBanner" class="banner red">${close}<h4>⛔ Bu değişiklik yapılamaz: üst norma aykırı</h4>
      <div>Taslağınız değiştirilmeden korundu. Aşağıdaki önerilerden birini kullanabilirsiniz.</div>
      ${c.gerekce ? `<details class="more"><summary>Neden?</summary><div>${esc(c.gerekce)}</div></details>` : ''}
      ${(a.onerilen_alternatifler || []).map((alt, i) => `<div class="alt-card"><div><div class="mini-label" style="margin-bottom:3px">Öneri ${i + 1}</div>${esc(alt)}</div>
        <button class="btn btn-outline btn-sm" data-act="useAlt" data-arg="${i}">Bunu kullan</button></div>`).join('')}
      ${a.hukuki_tavsiye ? `<details class="more"><summary>Hukuki tavsiye</summary><div>${esc(a.hukuki_tavsiye)}</div></details>` : ''}</div>`;
  }
  if (t.turn_action === 'TARGET_NEEDED') {
    // H6: komutun hangi maddeye ait olduğu belirlenemedi; hiçbir madde değiştirilmedi
    const cands = t.target_candidates || [];
    return `<div id="turnBanner" class="banner amber">${close}<h4>Hangi maddeyi kastettiniz?</h4>
      <div>Komutunuzun hangi maddeye uygulanacağı belirlenemedi, bu yüzden hiçbir madde değiştirilmedi. Belgeyi ve madde numarasını yazın (örn. "ODTÜ Lisans Yönetmeliği madde 35") ya da aşağıdan maddeyi açıp komutu tekrar gönderin.</div>
      ${cands.map((c) => `<div class="alt-card"><div><strong>${esc(c.mevzuat_adi)} — ${esc(c.madde_no)}</strong> ${esc(c.madde_basligi || '')}${c.degistirilemez ? ' ' + pill('Üst norm · değiştirilemez', 'amber') : ''}</div>
        ${c.degistirilemez ? '' : `<button class="btn btn-outline btn-sm" data-act="openArticleAnywhere" data-arg="${esc(c.madde_id)}">Bu maddeyi aç</button>`}</div>`).join('')}</div>`;
  }
  if (t.turn_action === 'DRAFT_UPDATED') {
    const c = t.conflict_report || {};
    const warn = c.conflict_level === 'UYARI_DUZENLEME_GEREKLI';
    const reason = t.draft_output?.degisiklik_gerekcesi;
    return `<div id="turnBanner" class="banner ${warn ? 'amber' : 'green'}">${close}<h4>${warn ? '⚠ Taslak güncellendi, dikkat edilmesi gereken bir nokta var' : '✓ Taslak güncellendi ve üst normlara uygun bulundu'}</h4>
      ${warn && c.gerekce ? `<div>${esc(c.gerekce)}</div>` : ''}
      ${reason ? `<details class="more"><summary>Değişikliğin gerekçesi</summary><div>${esc(reason)}</div></details>` : ''}</div>`;
  }
  // Son kontrolün sonucu zaten rapordaki durum bandında; teknik sayılı mesaj tekrar gösterilmez
  if (t.turn_action === 'FULL_LEGISLATION_CHECK_COMPLETED') return '';
  // Sürüm numaralı teknik mesajlar sade dille gösterilir
  const plain = { UNDO_RESTORED: 'Önceki hâline dönüldü.', REDO_RESTORED: 'Son değişiklik yeniden uygulandı.' }[t.turn_action];
  const green = /APPROVED|ONAYLANDI|ALL_COMPLETED|CASCADE_COMPLETED|LOADED|RESUMED/.test(t.turn_action || '');
  return `<div id="turnBanner" class="banner ${green ? 'green' : 'blue'}">${close}${esc(plain || t.status_message)}</div>`;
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
   İLİŞKİ HARİTASI (açılır pencere)
   Proje ekranındaki "İlişki haritası" düğmesiyle açılır; açık maddeye odaklanır.
   ===================================================================== */
function openGraphModal() {
  ui.graphFocus = graphHasNode(S.active_madde_id) ? S.active_madde_id : null;
  openModal(`<div class="modal-head"><div id="graphHead" style="flex:1">${graphHeadHTML()}</div><button class="close" data-act="closeModal">×</button></div>
    <div class="graph-box" id="graphBox"><div class="empty"><span class="spinner"></span><p>Harita yükleniyor...</p></div></div>
    <div class="legend">${[1, 2, 3, 4].map(lvl).join('')}</div>`);
  $('#modalRoot .modal')?.classList.add('modal-wide');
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
  if (!$('#graphBox')) return;  // pencere bu arada kapandıysa çizme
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

/* ---- Gerçek son kontrol (04.12): bozuk atıflar, son metinlerin LLM denetimi, atıfı olmayan ilgili maddeler ---- */
const FINAL_UYUM = { UYUMLU: ['Üst norma uygun', 'green'], UYARI: ['Uyarı', 'amber'], IHLAL: ['Aykırılık şüphesi', 'red'] };
function finalReviewIssues(fr) {
  if (!fr) return 0;
  // "Kalsın" denen ilgili maddeler artık açık konu sayılmaz (08.12.2026)
  const openRel = (fr.ilgili_maddeler || []).filter((m) => !S?.review_kept?.[m.madde_id]).length;
  return (fr.bozuk_atiflar || []).length + (fr.tutarlilik_bulgulari || []).length + openRel;
}
function finalReviewHTML(fr) {
  if (!fr) return '';
  const broken = fr.bozuk_atiflar || [], cons = fr.tutarlilik_bulgulari || [], rel = fr.ilgili_maddeler || [], verdicts = fr.madde_degerlendirmeleri || [];
  const row = (title, text, actions) => `<div class="fr-item"><div class="fr-body"><strong>${esc(title)}</strong><p>${text}</p></div>${actions || ''}</div>`;
  const llmNote = fr.llm_durumu === 'TAMAM' ? '' : fr.llm_durumu === 'HATA'
    ? '<div class="banner amber" style="margin:0 0 10px">Yapay zekâ denetimi bu sefer yapılamadı (model yanıt vermedi); kural tabanlı denetimler yapıldı. "Kontrolü yenile" ile tekrar deneyebilirsiniz.</div>' : '';
  const sections = [];
  sections.push(`<div class="fr-sec"><h4>Bozuk fıkra / bent atıfları <span class="fr-count ${broken.length ? 'bad' : ''}">${broken.length}</span></h4>${broken.length
    ? broken.map((b) => row(b.atif_yapan_etiket, `${esc(b.sorun)}<br><small>“${esc(b.alinti)}”</small>`,
      frActionsHTML(frRegister({ kaynak: 'atif', madde_id: b.atif_yapan_id, etiket: b.atif_yapan_etiket, aciklama: b.sorun }), [b.atif_yapan_id], { open: true }))).join('')
    : '<p class="fr-ok">✓ Kaldırılan ya da numarası kayan fıkra/bende yapılmış atıf yok.</p>'}</div>`);
  if (fr.llm_durumu === 'TAMAM') {
    sections.push(`<div class="fr-sec"><h4>Son metinlerin üst norm denetimi</h4>${verdicts.map((v) => `<div class="fr-item"><div><strong>${esc(v.etiket)}</strong> ${pill(...(FINAL_UYUM[v.kod] || [v.kod, '']))}<p>${esc(v.gerekce)}</p></div></div>`).join('')}</div>`);
    sections.push(`<div class="fr-sec"><h4>Değişen maddelerin birbiriyle tutarlılığı <span class="fr-count ${cons.length ? 'bad' : ''}">${cons.length}</span></h4>${cons.length
      ? `<p class="fr-hint">Bulguyu maddeyi değiştirmeden pakete not olarak ekleyebilir ya da ilgili maddeyi yeniden düzenletebilirsiniz.</p>` + cons.map((c) => {
        const labels = c.maddeler || [];
        const i = frRegister({ kaynak: 'tutarlilik', madde_id: (c.madde_idleri || [])[0] || '', etiket: labels.join(' ↔ '), aciklama: c.aciklama });
        return row(labels.join(' ↔ '), esc(c.aciklama), frActionsHTML(i, c.madde_idleri || [], { labels }));
      }).join('')
      : `<p class="fr-ok">✓ ${verdicts.length > 1 ? 'Değişen maddeler arasında çelişki bulunmadı.' : 'Tek madde değişti; karşılaştırılacak başka madde yok.'}</p>`}</div>`);
  }
  const keptIds = Object.keys(S?.review_kept || {});
  // "Tümünü düzenle": kalsın denmemiş, değiştirilebilir ve bu rapordan sonra düzenlenmemiş maddeler
  const batchable = rel.filter((m) => !S?.review_kept?.[m.madde_id] && !isLockedId(m.madde_id)
    && !(S?.full_check_stale && S.package_decisions?.[m.madde_id]?.son_kontrol));
  ui.relBatch = batchable.map((m) => ({ madde_id: m.madde_id, gerekce: m.gerekce || '', etiket: m.etiket || '', kaynak: 'ilgili' }));
  const batchBtn = batchable.length > 1 && !(S?.review_queue || []).length
    ? `<button class="btn btn-primary btn-sm fr-batch" data-act="reviewBatch">Tümünü düzenle (${batchable.length})</button>` : '';
  sections.push(`<div class="fr-sec"><h4>Atıfı olmayan ama ilgili maddeler <span class="fr-count ${rel.length ? 'bad' : ''}">${rel.length}</span>${batchBtn}</h4>${rel.length
    ? `<p class="fr-hint">"Maddeyi aç" ile metne bakıp "Değiştir" ya da "Kalsın" diyebilirsiniz.</p>` + rel.map((m) => row(`${m.etiket} — ${m.baslik}`, `${esc(m.gerekce)}<br><small>Benzediği değişiklik: ${esc(m.degisen_etiket)}</small>`,
      frActionsHTML(frRegister({ kaynak: 'ilgili', madde_id: m.madde_id, etiket: m.etiket, baslik: m.baslik, aciklama: m.gerekce }), [m.madde_id], { open: true, keep: true }))).join('')
    : `<p class="fr-ok">✓ ${fr.aday_sayisi ? `Anlamsal aramada ${fr.aday_sayisi} benzer madde incelendi; gözden geçirilmesi gereken çıkmadı.` : 'Atıf grafı dışında benzer madde bulunmadı.'}</p>`}
    ${keptIds.length ? `<p class="fr-hint" style="margin-top:6px">"Kalsın" dediğiniz maddeler (tekrar önerilmez): ${keptIds.map((id) => `${esc(S.review_kept[id].etiket || id)} <a class="text-link" data-act="frUnkeep" data-arg="${esc(id)}">geri al</a>`).join(' · ')}</p>` : ''}</div>`);
  const staleNote = S?.full_check_stale ? '<div class="banner amber" style="margin:0 0 10px">Bu rapor son düzeltmelerinizden önce hazırlandı. "✓ Düzenlendi" işaretli maddeler değişti; düzenlemeleri bitirince üstteki "Son kontrolü yenile" ile raporu güncelleyin.</div>' : '';
  return `<div class="card fr-card"><div class="card-head"><div><h3>Son kontrol</h3><div class="card-sub">Son metinler yapay zekâ ile yeniden okundu, atıflar kural ile tarandı${fr.sure_sn ? ` · ${String(fr.sure_sn).replace('.', ',')} sn` : ''}</div></div></div>
    ${staleNote}${llmNote}${fr.genel_degerlendirme ? `<p class="fr-summary">${esc(fr.genel_degerlendirme)}</p>` : ''}${sections.join('')}</div>`;
}

/* ---- Etkileşimli son kontrol (08.12.2026) ----
   Her bulguda: "Değişiklik paketine ekle" (madde değişmez, Word çıktısına not düşer),
   "Maddeyi düzenle" (onay aşamasına dönülür, yalnızca o madde LLM'e yeniden yazdırılır) ve
   "Maddeyi aç" (ortada tekli önizleme; altında "Değiştir / Kalsın"). Düğmeler bulguyu sıra numarasıyla
   (ui.frItems) gösterir; liste her rapor çiziminde yeniden kurulur. */
function frRegister(it) {
  it.anahtar = `${it.kaynak}|${it.madde_id || it.etiket || ''}|${String(it.aciklama || '').slice(0, 160)}`;
  ui.frItems.push(it);
  return ui.frItems.length - 1;
}
function frHasNote(it) { return (S?.review_notes || []).some((n) => n.anahtar === it.anahtar); }
function frActionsHTML(i, ids, opts = {}) {
  const it = ui.frItems[i];
  const btns = [];
  const editable = (ids || []).filter((id) => id && !isLockedId(id));
  if (opts.keep && it.madde_id && S?.review_kept?.[it.madde_id]) {
    return `<div class="fr-actions">${pill('Kalsın dendi', '')}<button class="btn btn-ghost btn-sm" data-act="frUnkeep" data-arg="${esc(it.madde_id)}">Geri al</button></div>`;
  }
  if (opts.open && it.madde_id) btns.push(`<button class="btn btn-outline btn-sm" data-act="frOpen" data-arg="${i}">Maddeyi aç</button>`);
  btns.push(frHasNote(it)
    ? `<button class="btn btn-ghost btn-sm" data-act="frNote" data-arg="${i}" title="Notu paketten çıkar">✓ Pakette · çıkar</button>`
    : `<button class="btn btn-outline btn-sm" data-act="frNote" data-arg="${i}">Değişiklik paketine ekle</button>`);
  editable.forEach((id) => {
    const name = (opts.labels || [])[(ids || []).indexOf(id)] || '';
    // Bu rapordan sonra son kontrolde düzenlenip onaylanan madde
    const edited = S?.full_check_stale && S.package_decisions?.[id]?.son_kontrol;
    if (edited) btns.unshift(pill(editable.length > 1 && name ? `✓ ${name} düzenlendi` : '✓ Düzenlendi', 'green'));
    const lbl = editable.length > 1 ? `${name || 'Maddeyi'} ${edited ? 'tekrar ' : ''}düzenle` : (edited ? 'Tekrar düzenle' : 'Maddeyi düzenle');
    btns.push(`<button class="btn btn-primary btn-sm" data-act="frEdit" data-arg="${i}|${esc(id)}">${esc(lbl)}</button>`);
  });
  return `<div class="fr-actions">${btns.join('')}</div>`;
}

function reviewPreviewHTML() {
  const p = ui.reviewPreview;
  if (!p) return '';
  const doc = docIdForMadde(p.madde_id);
  const full = doc ? ui.docCache[doc.mevzuat_id] : null;
  if (doc && !full) setTimeout(() => ensureDoc(doc.mevzuat_id), 0);
  const arts = full ? full.maddeler || [] : [];
  const m = arts.find((a) => a.madde_id === p.madde_id);
  const dec = S.package_decisions?.[p.madde_id];
  const approvedTxt = dec?.decision === 'ONAYLANDI' ? dec.proposed_text : null;
  const changed = {};
  Object.values(S.package_decisions || {}).forEach((d) => { if (d.decision === 'ONAYLANDI' && d.madde_id !== p.madde_id && d.proposed_text) changed[d.madde_id] = d.proposed_text; });
  const focus = m ? `<div class="focus-card left" id="focus-main"><div class="focus-top"><span class="focus-chip">${approvedTxt ? 'Pakette onaylanan hâli' : 'Yürürlükteki hâli'}</span></div>
    ${m.bolum ? `<div class="pdf-bolum">${esc(m.bolum)}</div>` : ''}<div class="pdf-art-title">${esc(articleTitle(m))}</div>
    <div class="pdf-art-body">${esc(approvedTxt || m.tam_metin || '')}</div></div>` : '';
  const body = full
    ? viewerHTML('main', esc(full.mevzuat_adi), approvedTxt ? pill('Bu pakette değişti', 'green') : '', docPageHTML(full.mevzuat_adi, arts, p.madde_id, focus, { changed }))
    : '<div class="empty"><span class="spinner"></span><p>Belge yükleniyor...</p></div>';
  const locked = isLockedId(p.madde_id);
  return `<div class="card review-preview" id="reviewPreview">
    <div class="card-head"><div><div class="mini-label">Son kontrol · madde önizleme</div><h3>${esc(p.etiket || p.madde_id)}${p.baslik ? ` — ${esc(p.baslik)}` : ''}</h3>
      ${p.aciklama ? `<div class="card-sub">${esc(p.aciklama)}</div>` : ''}</div><button class="close" data-act="frClose" title="Önizlemeyi kapat">×</button></div>
    <div class="single-view">${body}</div>
    <div class="decision-bar">${locked
      ? '<div><strong>Bu madde üst normdur</strong><div class="card-sub">Kanun ve YÖK düzenlemeleri değiştirilemez; isterseniz bulguyu pakete not olarak ekleyin.</div></div>'
      : `<div><strong>Bu madde değiştirilsin mi?</strong><div class="card-sub">"Değiştir" derseniz proje onay aşamasına döner; yalnızca bu madde yapay zekâya yeniden yazdırılır ve sonucu onayınıza sunulur. Onaylarsanız sonuç çıktılara eklenir.</div></div>
      <div class="actions"><button class="btn btn-outline btn-sm" data-act="frKeep" data-arg="${p.i}">Kalsın</button>
      <button class="btn btn-primary" data-act="frEdit" data-arg="${p.i}|${esc(p.madde_id)}">Değiştir</button></div>`}</div></div>`;
}

// Onay aşamasında, açık son kontrol düzeltmesinin üstteki bilgi kartı
function reviewEditCardHTML(isReviewArticle) {
  const r = S.review_edit;
  return `<div class="card review-edit-card" id="reviewEditCard"><div><div class="mini-label">Son kontrol düzeltmesi</div>
    <strong>${esc(r.etiket)}</strong><div class="card-sub">${isReviewArticle
      ? 'Proje onay aşamasına döndü. Yalnızca bu madde yeniden yazıldı; yeni taslağı onaylarsanız ikinci değişiklik kaydedilir, onaylamazsanız önceki hâli kalır.'
      : 'Bu maddenin düzeltmesi onayınızı bekliyor.'}</div>
    ${reviewQueueNoteHTML()}</div>
    <div class="actions">${(S.review_queue || []).length ? '<button class="btn btn-ghost btn-sm" data-act="reviewBatchCancel">Kalanları iptal et</button>' : ''}
    ${isReviewArticle ? '' : `<button class="btn btn-primary btn-sm" data-act="openArticle" data-arg="${esc(r.madde_id)}">Maddeye dön</button>`}</div></div>`;
}
function reviewQueueNoteHTML() {
  const q = S.review_queue || [];
  if (!q.length) return '';
  const ready = new Set(S.review_prefetched || []), running = new Set(S.review_prefetching || []);
  const tag = (x) => ready.has(x.madde_id) ? ' <span class="prefetch-tag ready">hazır ✓</span>'
    : running.has(x.madde_id) ? ' <span class="prefetch-tag">arka planda yazılıyor…</span>' : '';
  return `<div class="card-sub" style="margin-top:4px"><strong>Toplu düzenleme:</strong> siz bu maddeye karar verirken sıradakiler arka planda yazılır; karar verince sıradaki madde kendiliğinden açılır. Sırada ${q.length} madde var: ${q.map((x) => esc(x.etiket || x.madde_id) + tag(x)).join(', ')}.</div>`;
}
function reviewDecisionBarHTML() {
  const r = S.review_edit;
  const curVer = S.comparison_view?.current_version || {};
  const redWall = curVer.conflict_level === 'BLOKLAYICI_KIRMIZI_DUVAR';
  const sub = !r.draft_ready
    ? 'Düzeltme taslağı henüz yok. Yeni taslak isteyebilir ya da önceki hâlinde bırakabilirsiniz.'
    : redWall
      ? `Yeni taslak üst norm denetiminde Kırmızı Duvar'a takıldı${curVer.ihlal_edilen_ust_norm_id ? ` (${esc(curVer.ihlal_edilen_ust_norm_id)})` : ''}; onaylanamaz. Metni elle düzeltin, yeni taslak isteyin ya da önceki hâli kalsın deyin.`
      : `Onaylarsanız bu metin pakete yazılır${r.had_decision ? ' ve ilk değişikliğin yerini alır' : ''}. Onaylamazsanız ${r.had_decision ? 'ilk değişiklik' : 'yürürlükteki metin'} kalır.`;
  return `<div class="decision-bar"><div><strong>Son kontrol düzeltmesi için kararınız</strong><div class="card-sub">${sub}</div></div>
    <div class="actions"><button class="btn btn-danger-outline btn-sm" data-act="reviewDecide" data-arg="0">Önceki hâli kalsın</button>
    <button class="btn btn-success" data-act="reviewDecide" data-arg="1" ${r.draft_ready && !redWall ? '' : 'disabled'}>✓ Düzeltmeyi onayla</button></div></div>
    <div class="review-redraft"><label for="reviewNote">Taslakta neyi değiştirelim? <span>Yorumunuz mevcut taslağın üzerine uygulanır; boş bırakırsanız taslak aynı konu için yeniden yazılır.</span></label>
      <div class="review-redraft-row"><textarea id="reviewNote" class="input" rows="2" placeholder="Örn. 2. fıkraya dokunma, yalnızca eşiği 2,50 yap; &quot;sınamalı&quot; ifadesini koru.">${esc(ui.reviewNote || '')}</textarea>
      <button class="btn btn-primary btn-sm" data-act="reviewRedraft">↻ Yeni taslak iste</button></div></div>`;
}

async function reviewEdit(it, id) {
  const res = await busy('Düzeltme taslağı hazırlanıyor...', 'Proje onay aşamasına döndü; yalnızca bu madde yeniden yazılıyor ve üst norm denetiminden geçiriliyor',
    () => api('/api/review_edit', { madde_id: id, gerekce: it.aciklama || '', kaynak: it.kaynak || '', talimat: it.talimat || '' }));
  if (!res) { ui.reviewBatchActive = false; return; }  // hata: toplu düzenleme duraklar ("Devam et" ile sürer)
  ui.reviewPreview = null; ui.manual = false; ui.dismissedBanner = null;
  S = res; ui.scrollTarget = { sel: ['#reviewEditCard', '#wsHead'], always: true, also: '#focus-right' };
  navigate('editor'); render();
  maybePrefetchReview();
}
// Toplu düzenleme: kullanıcı açık maddeye karar verirken sıradaki maddelerin taslakları arka planda
// (bekleme ekranı olmadan) tek tek önceden yazılır. Yorumla yeni taslak isteği bununla aynı anda çalışır.
function maybePrefetchReview() {
  if (!ui.reviewBatchActive || ui.reviewPrefetching || !S) return;
  if (ui.reviewPrefetchPauseUntil && Date.now() < ui.reviewPrefetchPauseUntil) return;
  const done = new Set([...(S.review_prefetched || []), ...(S.review_prefetching || [])]);
  const active = S.review_edit && S.review_edit.madde_id;
  // Sunucuyla aynı kural: açık düzeltme yokken sıranın ilk maddesini ön plan açar
  const candidates = (S.review_queue || []).slice(S.review_edit ? 0 : 1);
  if (!candidates.some((q) => !done.has(q.madde_id) && q.madde_id !== active)) return;
  ui.reviewPrefetching = true;
  (async () => {
    let ok = false;
    try {
      const data = await api('/api/review_prefetch', {});
      // Yalnızca önbellek alanları alınır: ön planda süren bir işlemin durumunun üzerine yazılmaz
      if (data && S) { S.review_prefetched = data.review_prefetched || []; S.review_prefetching = data.review_prefetching || []; render(); }
      ok = true;
    } catch (_) {
      ui.reviewPrefetchPauseUntil = Date.now() + 15000;  // sessizce durur; madde açılınca normal yoldan yazılır
    } finally { ui.reviewPrefetching = false; }
    if (ok) maybePrefetchReview();
  })();
}
// Toplu düzenleme: açık düzeltme yokken ve bütün kararlar verilmişken sıradaki madde açılır
function maybeNextReview() {
  if (!ui.reviewBatchActive || ui.reviewStarting || !S || S.review_edit || !S.all_cascade_completed) return;
  if (!(S.review_queue || []).length) { ui.reviewBatchActive = false; return; }
  ui.reviewStarting = true;
  setTimeout(async () => {
    const next = (S.review_queue || [])[0];
    try { if (next) await reviewEdit({ aciklama: next.gerekce, kaynak: next.kaynak }, next.madde_id); } finally { ui.reviewStarting = false; }
  }, 0);
}
async function reviewDecide(accept) {
  const res = await busy(accept ? 'Düzeltme onaylanıyor...' : 'Önceki hâline dönülüyor...', '', () => api('/api/review_decision', { accept }));
  if (!res) return;
  ui.manual = false; ui.dismissedBanner = null;
  // Sıradaki düzeltme açılacaksa reviewEdit yönlendirir; değilse "Bitir ve indir" kartına ya da bağlı maddelere
  ui.scrollTarget = (res.review_queue || []).length ? null : res.all_cascade_completed ? { sel: '#doneCard', always: true } : ['#dominoPanel', '#wsHead'];
  applyState(res);
  // Son kontrol kendiliğinden yenilenmez: kullanıcı düzenlemeleri bitirip "Son kontrolü yenile"ye basar
  if ((res.review_queue || []).length) { maybeNextReview(); return; }
  if (accept) toast(res.full_check_stale ? 'Düzeltme kaydedildi. Düzenlemeleri bitirince "Son kontrolü yenile"ye basın.' : 'Düzeltme kaydedildi.', 'success');
}

/* ---- Son kontrol raporu (proje ekranının 6. adımında gösterilir) ---- */
function checkReportHTML(r) {
  ui.frItems = [];
  const warnings = r.cross_check_warnings || [];
  const items = r.comparison_items || [];
  const docs = r.modified_documents_preview || [];
  const gm = r.transitional_article_proposal || {};
  const tabs = [['cross', 'Sonuç', warnings.length + finalReviewIssues(r.final_review)], ['docs', 'Değişen belgeler', ''], ['gm', 'Geçiş hükmü', gm.is_approved ? '✓' : ''], ['senate', 'Senato özeti', '']];
  let body = '';
  if (ui.checkTab === 'cross') {
    body = `${warnings.length ? warnings.map((w) => `<div class="banner amber"><div style="display:flex;justify-content:space-between;gap:12px;align-items:flex-start"><div><h4>${esc(w.alt_mevzuat_adi)} — ${esc(w.alt_madde_no)}</h4>${w.uyari_tipi === 'ONAYLANMAYAN_ALT_MADDE' ? (w.otomatik ? `Ön değerlendirmede değişiklik gerekmediği için mevcut metin otomatik korundu${w.gerekce ? `: ${esc(w.gerekce)}` : '.'}` : 'Bu maddede mevcut metni korudunuz; ana değişiklikle çelişmediğinden emin olun.') : 'Bu madde henüz ana değişikliğe göre gözden geçirilmedi.'}</div>
      ${frActionsHTML(frRegister({ kaynak: 'bagli', madde_id: w.alt_madde_id, etiket: shortDoc(`${w.alt_mevzuat_adi} ${w.alt_madde_no}`), aciklama: w.aciklama || '' }), [w.alt_madde_id], { open: true })}</div></div>`).join('') : '<div class="banner green">✓ Bağlı maddelerde eksik kalan bir şey görünmüyor.</div>'}
      ${finalReviewHTML(r.final_review)}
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
  const reviewCount = warnings.length + auditProblems.length + (consistencyWarn ? 1 : 0) + finalReviewIssues(r.final_review);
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
   YÖNETİCİ PANELİ (yalnızca yönetici rolü)
   Külliyat, kullanıcılar, projelerin aşama dağılımı, oturumlar ve teknik bilgiler.
   ===================================================================== */
const STAGE_COLOR = { tamamlandi: 'var(--st-done)', bagli: 'var(--st-cascade)', duzenleme: 'var(--st-edit)', baslandi: 'var(--st-start)' };
const EVENT_LABEL = { GIRIS: 'Giriş', GIRIS_BASARISIZ: 'Başarısız giriş', GIRIS_ENGELLENDI: 'Giriş engellendi', CIKIS: 'Çıkış', KAYIT: 'Kayıt', KAYIT_BASARISIZ: 'Kayıt başarısız', KAYIT_REDDEDILDI: 'Kayıt reddedildi', SIFRE_DEGISTI: 'Şifre değişti', OTURUM_KAPATILDI: 'Oturum kapatıldı', HESAP_PASIF: 'Hesap pasif', HESAP_AKTIF: 'Hesap aktif', DEMO_HESAP: 'Demo hesap' };

async function loadAdmin() {
  ui.adminLoading = true;
  try { ui.admin = await api('/api/admin/overview'); ui.adminError = ''; } catch (err) { ui.adminError = err.message; }
  ui.adminLoading = false;
  if (ui.page === 'admin') render();
}

function donutSVG(parts, total) {
  const R = 62, r = 40, C = 80;
  if (!total) return `<svg class="donut" viewBox="0 0 160 160"><circle cx="${C}" cy="${C}" r="${(R + r) / 2}" fill="none" stroke="#eef0f2" stroke-width="${R - r}"/><text x="${C}" y="${C + 5}" text-anchor="middle" font-size="13" fill="#7b828c">Proje yok</text></svg>`;
  let a0 = -Math.PI / 2;
  const gap = parts.filter((p) => p.count).length > 1 ? 0.025 : 0;
  const pt = (rad, a) => `${(C + rad * Math.cos(a)).toFixed(2)} ${(C + rad * Math.sin(a)).toFixed(2)}`;
  const paths = parts.filter((p) => p.count).map((p) => {
    const sweep = (p.count / total) * Math.PI * 2;
    if (sweep >= Math.PI * 2 - 1e-6) {
      return `<circle cx="${C}" cy="${C}" r="${(R + r) / 2}" fill="none" stroke="${STAGE_COLOR[p.key]}" stroke-width="${R - r}"><title>${esc(p.label)}: ${p.count}</title></circle>`;
    }
    const s = a0 + gap / 2, e = a0 + sweep - gap / 2;
    a0 += sweep;
    const large = e - s > Math.PI ? 1 : 0;
    return `<path d="M ${pt(R, s)} A ${R} ${R} 0 ${large} 1 ${pt(R, e)} L ${pt(r, e)} A ${r} ${r} 0 ${large} 0 ${pt(r, s)} Z" fill="${STAGE_COLOR[p.key]}"><title>${esc(p.label)}: ${p.count} proje (%${Math.round((p.count / total) * 100)})</title></path>`;
  }).join('');
  return `<svg class="donut" viewBox="0 0 160 160" role="img" aria-label="Projelerin aşamalara göre dağılımı">${paths}
    <text x="${C}" y="${C + 2}" text-anchor="middle" font-size="26" font-weight="750" fill="#1f252d">${total}</text>
    <text x="${C}" y="${C + 20}" text-anchor="middle" font-size="11" fill="#7b828c">proje</text></svg>`;
}

/* ---- Model Ayarları (yalnızca yönetici): model, düşünme, eş madde, domino, sohbet, bağlantı ayarları ---- */
async function loadLlmSettings() {
  ui.llmLoading = true;
  try { ui.llmSettings = await api('/api/admin/model_settings'); ui.llmError = ''; } catch (err) { ui.llmError = err.message; }
  ui.llmLoading = false;
  if (ui.page === 'llm') render();
}
function llmSettingItem(key) {
  for (const g of ui.llmSettings?.groups || []) { const it = g.settings.find((x) => x.key === key); if (it) return it; }
  return null;
}
async function saveLlmSetting(key, value) {
  if (ui.llmSaving) return;
  const it = llmSettingItem(key);
  ui.llmSaving = true;
  try {
    ui.llmSettings = await api('/api/admin/model_settings', { key, value });

    toast(value === null ? `${it?.label || key}: varsayılana döndü` : `${it?.label || key}: kaydedildi`);
  } catch (err) { toast(err.message, 'error'); }
  ui.llmSaving = false;
  if (ui.page === 'llm') render();
}
async function resetLlmSettings() {
  if (!(await confirmBox('Bütün ayarlar varsayılana dönsün mü?', 'Panelden yapılan bütün değişiklikler silinir; .env dosyasındaki ve koddaki varsayılan değerler geçerli olur.', 'Varsayılana döndür'))) return;
  try { ui.llmSettings = await api('/api/admin/model_settings/reset', {}); toast('Bütün ayarlar varsayılana döndü'); } catch (err) { toast(err.message, 'error'); }
  if (ui.page === 'llm') render();
}
function llmFmt(it, v) { return `${v}${it.unit ? ' ' + it.unit : ''}`; }
function llmControlHTML(it) {
  const dis = ui.llmSaving ? 'disabled' : '';
  if (it.type === 'bool') {
    return `<button class="switch ${it.value ? 'on' : ''}" role="switch" aria-checked="${it.value}" aria-label="${esc(it.label)}" data-act="llmToggle" data-arg="${esc(it.key)}" ${dis}><i></i></button>`;
  }
  if (it.type === 'select') {
    return `<select class="input llm-select" data-llm-key="${esc(it.key)}" ${dis}>${it.options.map((o) => `<option value="${esc(o.value)}" ${o.value === it.value ? 'selected' : ''}>${esc(o.label)}</option>`).join('')}</select>`;
  }
  return `<div class="llm-range"><input type="range" min="${it.min}" max="${it.max}" step="${it.step || 1}" value="${it.value}" data-llm-key="${esc(it.key)}" aria-label="${esc(it.label)}" ${dis}>
    <b id="llmVal-${esc(it.key)}">${esc(llmFmt(it, it.value))}</b></div>
    <div class="llm-range-ends"><span>${esc(llmFmt(it, it.min))}</span><span>${esc(llmFmt(it, it.max))}</span></div>`;
}
function renderLlmSettings(v) {
  if (!isAdmin()) { navigate('chat'); return; }
  const d = ui.llmSettings;
  if (!d) {
    if (!ui.llmLoading) loadLlmSettings();
    v.innerHTML = ui.llmError
      ? `<div class="card empty"><h3>Ayarlar yüklenemedi</h3><p>${esc(ui.llmError)}</p><button class="btn btn-primary" data-act="llmReload">Tekrar dene</button></div>`
      : '<div class="empty"><span class="spinner"></span><p>Ayarlar yükleniyor...</p></div>';
    return;
  }
  const defLabel = (it) => it.type === 'bool' ? (it.default_value ? 'açık' : 'kapalı')
    : it.type === 'select' ? (it.options.find((o) => o.value === it.default_value)?.value || it.default_value) : llmFmt(it, it.default_value);
  v.innerHTML = `
  <div class="page-head"><div><h1>Model Ayarları</h1><p>Dil modelinin ve yapay zekâ adımlarının nasıl çalışacağını buradan ayarlayın. Değişiklikler kaydedildiği anda,
    bir sonraki istekten itibaren bütün kullanıcılar için geçerli olur; sunucuyu yeniden başlatmak gerekmez. Yalnızca yönetici hesapları görebilir.</p></div>
    <button class="btn btn-secondary" data-act="llmResetAll">Tümünü varsayılana döndür</button></div>
  ${d.groups.map((g) => `<div class="admin-card llm-group"><h3>${esc(g.title)}</h3>
    ${g.settings.map((it) => `<div class="llm-row">
      <div class="llm-text"><b>${esc(it.label)}</b><p>${esc(it.desc)}</p>
        <small>Varsayılan: ${esc(defLabel(it))}${it.changed ? ` · <a class="text-link" data-act="llmDefault" data-arg="${esc(it.key)}">varsayılana dön</a>` : ''}</small></div>
      <div class="llm-control">${llmControlHTML(it)}</div></div>`).join('')}</div>`).join('')}`;
}

function renderAdmin(v) {
  if (!isAdmin()) { navigate('chat'); return; }
  const d = ui.admin;
  if (!d) {
    if (!ui.adminLoading) loadAdmin();
    v.innerHTML = ui.adminError
      ? `<div class="card empty"><h3>Panel yüklenemedi</h3><p>${esc(ui.adminError)}</p><button class="btn btn-primary" data-act="adminRefresh">Tekrar dene</button></div>`
      : '<div class="empty"><span class="spinner"></span><p>Sistem bilgileri toplanıyor...</p></div>';
    return;
  }
  const c = d.corpus, p = d.projects, sys = d.system;
  const byKey = Object.fromEntries(p.by_stage.map((x) => [x.key, x.count]));
  const stat = (label, value, sub) => `<div class="admin-stat"><span>${esc(label)}</span><b>${esc(value)}</b><small>${esc(sub)}</small></div>`;
  const LVL_SHORT = { 1: 'kanun', 2: 'YÖK / CB düzenlemesi', 3: 'yönetmelik', 4: 'yönerge / esas' };
  const levels = Object.entries(c.by_level).sort().map(([k, n]) => `${n} ${LVL_SHORT[k] || k}`).join(' · ');
  const stageBar = (u) => {
    const tot = u.project_count;
    if (!tot) return '<span style="color:var(--muted)">—</span>';
    return `<div class="stage-bar" title="${p.by_stage.map((s) => `${s.label}: ${u.projects_by_stage[s.key]}`).join(' · ')}">${p.by_stage.filter((s) => u.projects_by_stage[s.key]).map((s) => `<i style="flex:${u.projects_by_stage[s.key]};background:${STAGE_COLOR[s.key]}"></i>`).join('')}</div>`;
  };
  const users = d.users.map((u) => `<tr>
      <td>${u.online ? '<span class="online-dot" title="Açık oturumu var"></span>' : ''}<strong>${esc(u.full_name)}</strong><br><small style="color:var(--muted)">${esc(u.email)}</small></td>
      <td>${u.role === 'yonetici' ? pill('Yönetici', 'red') : pill('Kullanıcı', '')}${u.is_active ? '' : ' ' + pill('Pasif', 'amber')}</td>
      <td class="num">${u.project_count}</td>
      <td>${stageBar(u)}</td>
      <td class="num">${u.chat_count}</td>
      <td><small>${esc((u.last_login_at || '-').replace('T', ' ').slice(0, 16))}</small></td>
      <td><small>${esc((u.created_at || '').slice(0, 10))}</small></td></tr>`).join('');
  const recent = p.recent.map((r) => `<tr><td><small style="color:var(--muted)">${esc(r.project_id)}</small> ${esc(r.name)}</td><td>${esc(r.owner)}</td>
      <td><span style="display:inline-flex;align-items:center;gap:6px"><i style="width:9px;height:9px;border-radius:3px;background:${STAGE_COLOR[r.group]};display:inline-block"></i>${esc(p.by_stage.find((s) => s.key === r.group)?.label || '')}</span></td>
      <td><small>${esc(r.updated_at)}</small></td></tr>`).join('');
  const events = d.events.map((e) => `<tr><td><small>${esc((e.ts || '').replace('T', ' ').slice(5, 16))}</small></td><td>${esc(EVENT_LABEL[e.event] || e.event)}</td><td><small>${esc(e.email || '-')}</small></td><td><small>${esc(e.ip || '-')}</small></td></tr>`).join('');
  v.innerHTML = `
  <div class="page-head"><div><h1>Yönetici Paneli</h1><p>Sistemin teknik özeti. Yalnızca yönetici hesapları görebilir.</p></div>
    <button class="btn btn-secondary" data-act="adminRefresh">↻ Yenile</button></div>
  <div class="admin-grid">
    ${stat('Mevzuat belgesi', c.document_count, `${c.article_count} madde · ${c.raw_file_count} kaynak dosya`)}
    ${stat('Kullanıcı', d.user_count, `${d.admin_count} yönetici · ${d.open_session_count} açık oturum`)}
    ${stat('Proje', p.total, `${byKey.tamamlandi || 0} tamamlandı · ${(byKey.duzenleme || 0) + (byKey.bagli || 0)} sürüyor`)}
    ${stat('Sohbet', d.chat_count, 'tüm kullanıcılarda kayıtlı sohbet')}
  </div>
  <div class="admin-row">
    <div class="admin-card"><h3>Projelerin aşamaları</h3>
      <div class="donut-wrap">${donutSVG(p.by_stage, p.total)}
        <div class="donut-legend">${p.by_stage.map((s) => `<div><i style="background:${STAGE_COLOR[s.key]}"></i><span>${esc(s.label)}<small>${s.count} proje</small></span></div>`).join('')}</div></div></div>
    <div class="admin-card"><h3>Son çalışılan projeler</h3>
      <table class="admin-table"><thead><tr><th>Proje</th><th>Sahibi</th><th>Aşama</th><th>Son</th></tr></thead><tbody>${recent || '<tr><td colspan="4">Henüz proje yok.</td></tr>'}</tbody></table></div>
  </div>
  <div class="admin-card" style="margin-bottom:16px"><h3>Kullanıcılar</h3>
    <table class="admin-table"><thead><tr><th>Ad / e-posta</th><th>Yetki</th><th style="text-align:right">Proje</th><th>Aşamalar</th><th style="text-align:right">Sohbet</th><th>Son giriş</th><th>Kayıt</th></tr></thead><tbody>${users}</tbody></table></div>
  <div class="admin-row">
    <div class="admin-card"><h3>Teknik bilgiler</h3><div class="kv">
      <span>Dil modeli</span><b>${esc(sys.model_llm)} · <a class="text-link" href="#/llm">Model Ayarları →</a></b>
      <span>Gömme modeli</span><b>${esc(sys.model_embedding)}</b>
      <span>Sıralama modeli</span><b>${esc(sys.model_reranker)}</b>
      <span>Belge seviyeleri</span><b>${esc(levels)}</b>
      <span>Değiştirilemez belge</span><b>${c.locked_count} (Kanun, YÖK, Cumhurbaşkanlığı)</b>
      <span>Atıf bağlantısı</span><b>${c.edge_count}</b>
      <span>Kullanıcı verisi</span><b>${sys.user_data_mb} MB</b>
      <span>Python / sistem</span><b>${esc(sys.python)} · ${esc(sys.platform)}</b>
      <span>Sunucu çalışma süresi</span><b>${sys.uptime_min} dk</b></div></div>
    <div class="admin-card"><h3>Son oturum olayları</h3>
      <table class="admin-table"><thead><tr><th>Zaman</th><th>Olay</th><th>E-posta</th><th>IP</th></tr></thead><tbody>${events || '<tr><td colspan="4">Kayıt yok.</td></tr>'}</tbody></table></div>
  </div>`;
}

/* =====================================================================
   MEVZUAT KÜTÜPHANESİ
   ===================================================================== */
function renderLibrary(v) {
  if (ui.libDoc) { renderLibraryDoc(v); return; }
  v.innerHTML = `
  <div class="page-head"><div><div class="eyebrow">KURUMSAL KAYNAKLAR</div><h1>Mevzuat Kütüphanesi</h1>
    <p>Mevzuat belgelerini okuyun ve arayın.</p></div></div>
  <div class="legend lib-legend">${[1, 2, 3, 4].map(lvl).join('')}<span class="lvl">🔒 Üst norm, değiştirilemez</span></div>
  <div class="card"><div class="searchbar"><input id="libSearch" class="input" placeholder="Mevzuat adında ara..." value="${esc(ui.libSearch)}">
    <select id="libLevel" class="input" style="max-width:220px"><option value="">Tüm norm seviyeleri</option>${[1, 2, 3, 4].map((l) => `<option value="${l}" ${String(ui.libLevel) === String(l) ? 'selected' : ''}>${esc(LEVEL[l])}</option>`).join('')}</select></div>
    <div id="libRows">${libRowsHTML()}</div></div>`;
}
function libRowsHTML() {
  const q = trLower(ui.libSearch);
  const rows = (CORPUS.documents || []).filter((d) => (!q || trLower(d.mevzuat_adi).includes(q)) && (!ui.libLevel || String(d.norm_seviyesi) === String(ui.libLevel)));
  return rows.map((d) => {
    const locked = !!d.degistirilemez;
    return `<div class="list-row"><span class="lvl lvl-${d.norm_seviyesi}" title="${esc(LEVEL[d.norm_seviyesi] || '')}"><i></i></span>
      <div class="row-main"><strong>${esc(d.mevzuat_adi)}</strong><small>${d.article_count} madde${locked ? ' · 🔒' : ''}</small></div>
      <div class="actions"><button class="btn btn-outline btn-sm" data-act="libOpen" data-arg="${esc(d.mevzuat_id)}">İncele</button></div></div>`;
  }).join('') || '<div class="empty">Aramanızla eşleşen belge yok.</div>';
}
function renderLibraryDoc(v) {
  const d = ui.libDoc;
  const locked = (d.maddeler || []).length && isLockedId(d.maddeler[0].madde_id);
  v.innerHTML = `
  <div class="page-head"><div><div class="eyebrow"><button class="text-link" data-act="libBack">← Kütüphane</button> / BELGE</div><h1>${esc(d.mevzuat_adi)}</h1>
    <p>${d.article_count} madde</p></div>
    <div class="actions">${lvl(d.norm_seviyesi)}${locked ? pill('Üst norm · değiştirilemez', 'amber') : ''}</div></div>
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
    ui.scrollTarget = resultTarget();
    applyState(res);
    return true;
  });
  if (!ok) render();
}

async function decide(decision) {
  const isPrimary = !S.primary_approved || S.active_madde_id === S.primary_madde_id;
  // Ana madde için "Değişiklikten vazgeç" kaldırıldı (07.12.2026); yalnızca bağlı maddelerde orijinal korunabilir
  if (decision === 'ONAYLANMADI' && isPrimary) return;
  // Uyum önerisi hazırlanırken "orijinal metni koru" denirse o maddenin isteği bırakılır, diğerleri sürer
  if (decision === 'ONAYLANMADI' && !isPrimary) ui.adaptControllers[S.active_madde_id]?.abort();
  const res = await busy(decision === 'ONAYLANDI' ? 'Onaylanıyor...' : 'Karar kaydediliyor...', '', () => api('/api/decision', { decision }));
  if (!res) return;
  ui.manual = false;
  ui.dismissedBanner = null;
  ui.scrollTarget = res.all_cascade_completed ? '#doneCard' : ['#dominoPanel', '#wsHead'];
  applyState(res);
  if (decision === 'ONAYLANDI') toast('Karar kaydedildi.', 'success');
}

async function openArticleAnywhere(maddeId) {
  const res = await busy('Madde açılıyor...', '', () => api('/api/open_article', { madde_id: maddeId }));
  if (res) {
    ui.manual = false; ui.quote = ''; S = res;
    ui.scrollTarget = landingTarget();
    navigate('editor'); render(); maybeRunCascade();
  }
}

/* Bağlı maddeler için arka planda uyum taslağı üretimi.
   - Aynı anda en fazla 2 madde işlenir; biri bitince sıradaki başlar.
   - Başarısız olan madde bir daha otomatik denenmez (H14), "tekrar dene" ile yeniden başlatılır.
   - Öneri hazırlanırken kullanıcı "Orijinal metni koru" derse o maddenin isteği iptal edilir
     (AbortController); sunucu da gelen sonucu karar verilmiş madde için yok sayar. */
const CASCADE_CONCURRENCY = 2;
function maybeRunCascade() {
  maybePrefetchReview();
  if (!S || !S.primary_approved) return;
  maybeNextReview();
  // 0) Eş madde taraması: ana madde onaylanınca, bağlı maddelerden önce aynı değişikliği alması gereken maddeler aranır
  if (S.peer_phase === 'ARANIYOR') {
    if (!ui.peerSearching && !S.peer_searching && !ui.peerSearchFailed) runPeerSearch();
    return;
  }
  // 1) Hızlı ön eleme: bekleyen maddeler için tek çağrıda "değişiklik gerekiyor mu?" sorulur
  const untriaged = (S.cascade_queue || []).filter(needsTriage);
  if (untriaged.length && !ui.triageFailed) {
    if (!ui.triaging && !S.cascade_triaging) runTriage();
    return; // ön eleme bitmeden taslak üretimine başlanmaz
  }
  const slots = CASCADE_CONCURRENCY - ui.adaptingIds.size;
  if (slots <= 0) return;
  (S.cascade_queue || [])
    .filter((i) => !i.has_draft && !i.is_adapting && !ui.adaptingIds.has(i.madde_id) && !ui.adaptFailures.has(i.madde_id)
      && (i.triage === 'GEREKLI' || (ui.triageFailed && i.triage == null))
      && !['ONAYLANDI', 'ONAYLANMADI', 'ONERI'].includes(i.status))
    .slice(0, slots)
    .forEach(runCascadeAdaptation);
}

async function runPeerSearch() {
  ui.peerSearching = true;
  if (ui.page === 'editor') render();
  try {
    const data = await api('/api/peer_search', {});
    if (data) S = data;
  } catch (err) {
    if (err.message !== 'Oturum kapandı.') { ui.peerSearchFailed = true; toast(`Eş madde taraması yapılamadı: ${err.message}`, 'error'); }
  } finally {
    ui.peerSearching = false;
  }
  if (ME) { if (['editor', 'projects'].includes(ui.page)) render(); maybeRunCascade(); }
}

async function peerDecide(id, accept) {
  if (ui.peerDeciding) return;
  ui.peerDeciding = true; render();
  try {
    const data = await api('/api/peer_decision', { madde_id: id, accept });
    if (data) { S = data; ui.scrollTarget = landingTarget(); }
  } catch (err) { toast(err.message, 'error'); }
  ui.peerDeciding = false;
  if (ME) { if (['editor', 'projects'].includes(ui.page)) render(); maybeRunCascade(); }
}

async function runTriage() {
  ui.triaging = true;
  if (ui.page === 'editor') render();
  try {
    const data = await api('/api/triage_cascade', {});
    if (data) S = data;
  } catch (err) {
    if (err.message !== 'Oturum kapandı.') {
      // Ön eleme yapılamazsa eski akışa dönülür: bütün bağlı maddeler için taslak hazırlanır
      ui.triageFailed = true;
      toast(`Ön değerlendirme yapılamadı; bütün bağlı maddeler için uyum taslağı hazırlanacak. ${err.message}`, 'error');
    }
  } finally {
    ui.triaging = false;
  }
  if (ME) { if (['editor', 'projects'].includes(ui.page)) render(); maybeRunCascade(); }
}

async function runCascadeAdaptation(item) {
  const id = item.madde_id;
  const ctl = new AbortController();
  ui.adaptControllers[id] = ctl;
  ui.adaptingIds.add(id);
  if (ui.page === 'editor') render();
  try {
    const data = await api('/api/adapt_cascade_article', { madde_id: id }, undefined, ctl.signal);
    if (!ctl.signal.aborted) {
      S = data;
      if (ui.page === 'editor' && S.active_madde_id === id && !ui.scrollTarget) ui.scrollTarget = { sel: '#focus-right', scroll: false };
    }
  } catch (err) {
    if (!ctl.signal.aborted && err.message !== 'Oturum kapandı.') {
      ui.adaptFailures.add(id);
      toast(`${item.mevzuat_adi} ${item.madde_no}: uyum taslağı üretilemedi. ${err.message}`, 'error');
    }
  } finally {
    ui.adaptingIds.delete(id);
    delete ui.adaptControllers[id];
  }
  if (ME) { if (['editor', 'projects'].includes(ui.page)) render(); maybeRunCascade(); }
}

const ACTIONS = {
  go: (page) => navigate(page),
  reload: () => location.reload(),
  adminRefresh: () => { ui.admin = null; ui.adminError = ''; render(); },
  peerYes: (id) => peerDecide(id, true),
  peerNo: (id) => peerDecide(id, false),
  llmToggle: (key) => { const it = llmSettingItem(key); if (it) saveLlmSetting(key, !it.value); },
  llmDefault: (key) => saveLlmSetting(key, null),
  llmReload: () => { ui.llmSettings = null; ui.llmError = ''; render(); },
  llmResetAll: () => resetLlmSettings(),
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
    // Açık proje kendi klasöründe kayıtlı; yeni proje her zaman yeni bir kimlikle açılır
    const res = await busy('Yeni proje açılıyor...', '', () => api('/api/projects/new', {}));
    if (res) { Object.assign(ui, { cmd: '', quote: '', manual: false, articleSearch: '', dismissedBanner: null, reviewPreview: null }); ui.adaptFailures.clear(); ui.triageFailed = false; S = res; ui.scrollTarget = landingTarget(); navigate('editor'); render(); }
  },
  openProject: async (id) => {
    const r = await busy('Proje açılıyor...', 'Değişiklikler ve kararlar yükleniyor', () => api('/api/projects/open', { project_id: id }));
    if (r) { Object.assign(ui, { cmd: '', quote: '', manual: false, articleSearch: '', dismissedBanner: null, reviewPreview: null }); ui.adaptFailures.clear(); ui.triageFailed = false; S = r; ui.scrollTarget = landingTarget(); navigate('editor'); render(); maybeRunCascade(); }
  },
  renameProject: (id) => {
    const pr = (S.projects || []).find((x) => x.project_id === id);
    if (!pr) return;
    const auto = pr.overview?.auto_label || '';
    openModal(`<div class="modal-head"><h2>${esc(id)} · Proje adı</h2><button class="close" data-act="closeModal">×</button></div>
      <input id="renameInput" class="input" maxlength="120" value="${esc(pr.name)}" autocomplete="off" aria-label="Proje adı">
      <p class="field-hint">${auto ? `Boş bırakırsanız otomatik ad verilir: <b>${esc(auto)}</b>` : 'Boş bırakırsanız ad, seçilen belge ve maddeye göre otomatik verilir.'}</p>
      <div class="modal-foot"><button class="btn btn-outline" data-act="closeModal">Vazgeç</button>
      <button class="btn btn-primary" data-act="saveRename" data-arg="${esc(id)}">Kaydet</button></div>`);
    const inp = $('#renameInput'); if (inp) inp.select();
  },
  saveRename: async (id) => {
    const inp = $('#renameInput');
    if (!inp) return;
    const name = inp.value.trim();
    const pr = (S.projects || []).find((x) => x.project_id === id);
    closeModal();
    if (pr && name === pr.name) return;
    try {
      const r = await api('/api/projects/rename', { project_id: id, name });
      if (r) { S = r; render(); toast(name ? 'Proje adı değiştirildi.' : 'Proje adı otomatiğe döndü.', 'success'); }
    } catch (err) { toast(err.message, 'error'); }
  },
  deleteProject: async (id) => {
    const pr = (S.projects || []).find((x) => x.project_id === id);
    const yes = await confirmBox(`${id} silinsin mi?`, `"${pr ? pr.name : id}" projesindeki tüm değişiklikler ve kararlar kalıcı olarak silinecek.`, 'Sil', true);
    if (!yes) return;
    const r = await busy('Siliniyor...', '', () => api('/api/projects/delete', { project_id: id }));
    if (r) { S = r; render(); }
  },
  toggleExamples: () => { ui.showExamples = !ui.showExamples; render(); },
  selectDoc: async (id) => {
    const res = await busy('Belge açılıyor...', '', () => api('/api/select_document', { mevzuat_id: id || null }));
    if (res) { ui.articleSearch = ''; ui.dismissedBanner = null; S = res; ui.scrollTarget = landingTarget(); navigate('editor'); render(); }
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
  undo: async () => { const r = await busy('Önceki hâline dönülüyor...', '', () => api('/api/undo', {})); if (r) { ui.scrollTarget = { sel: '#focus-right', scroll: false }; applyState(r); } },
  toggleManual: () => { ui.manual = !ui.manual; render(); if (ui.manual) $('#manualText')?.focus(); },
  saveManual: async () => {
    const text = $('#manualText')?.value || '';
    const note = $('#manualNote')?.value || '';
    const r = await busy('Elle düzenleme denetleniyor...', 'Üst normlara uygunluk kontrol ediliyor', () => api('/api/manual_edit', { new_text: text, note }));
    if (r) { if (r.last_turn?.turn_action !== 'RED_WALL_BLOCKED') ui.manual = false; ui.dismissedBanner = null; ui.scrollTarget = resultTarget(); applyState(r); }
  },
  decide: (d) => decide(d),
  frNote: async (i) => {
    const it = ui.frItems[Number(i)];
    if (!it) return;
    const res = await busy('Kaydediliyor...', '', () => api('/api/review_note', { anahtar: it.anahtar, aciklama: it.aciklama, etiket: it.etiket, madde_id: it.madde_id || '', kaynak: it.kaynak, remove: frHasNote(it) }));
    if (res) { S = res; render(); toast(res.last_turn?.status_message || (frHasNote(it) ? 'Not pakete eklendi; yukarıdaki "İndir" kartında görünür.' : 'Not paketten çıkarıldı.'), 'success'); }
  },
  noteRemove: async (i) => {
    const n = (S.review_notes || [])[Number(i)];
    if (!n) return;
    const res = await busy('Kaydediliyor...', '', () => api('/api/review_note', { anahtar: n.anahtar, remove: true }));
    if (res) { S = res; render(); }
  },
  frOpen: (i) => {
    const it = ui.frItems[Number(i)];
    if (!it || !it.madde_id) return;
    ui.reviewPreview = { ...it, i: Number(i) };
    ui.reviewReturnY = window.scrollY;
    ui.scrollTarget = '#reviewPreview';
    render();
  },
  frClose: () => {
    const y = ui.reviewReturnY;
    ui.reviewPreview = null; ui.reviewReturnY = null;
    render();
    if (y != null) { ui.revealUntil = Date.now() + 900; window.scrollTo({ top: y, behavior: REDUCED_MOTION ? 'auto' : 'smooth' }); }
  },
  frKeep: async (i) => {
    const it = ui.frItems[Number(i)];
    if (!it) return;
    const res = await busy('Kaydediliyor...', '', () => api('/api/review_keep', { madde_id: it.madde_id, etiket: it.etiket || '', gerekce: it.aciklama || '' }));
    if (res) { const y = ui.reviewReturnY; ui.reviewPreview = null; ui.reviewReturnY = null; S = res; render(); if (y != null) window.scrollTo({ top: y, behavior: REDUCED_MOTION ? 'auto' : 'smooth' }); toast('Madde değiştirilmeyecek.', 'success'); }
  },
  frUnkeep: async (id) => {
    const res = await busy('Kaydediliyor...', '', () => api('/api/review_keep', { madde_id: id, undo: true }));
    if (res) { S = res; render(); }
  },
  frEdit: (arg) => {
    const [i, id] = String(arg).split('|');
    const it = ui.frItems[Number(i)];
    if (it && id) reviewEdit(it, id);
  },
  reviewRedraft: async () => {
    const r = S.review_edit;
    if (!r) return;
    const note = ($('#reviewNote')?.value || '').trim();
    ui.reviewNote = note;
    await reviewEdit({ aciklama: r.gerekce, kaynak: r.kaynak, talimat: note }, r.madde_id);
    if (S.review_edit?.madde_id === r.madde_id && S.last_turn?.turn_action === 'REVIEW_DRAFT_READY') { ui.reviewNote = ''; render(); }
  },
  reviewDecide: (a) => reviewDecide(a === '1'),
  reviewBatch: async () => {
    const items = ui.relBatch || [];
    if (!items.length) return;
    const yes = await confirmBox('Tümü düzenlensin mi?', `${items.length} madde sırayla yapay zekâya yeniden yazdırılacak. Her taslak için ayrı ayrı "Onayla" ya da "Önceki hâli kalsın" diyeceksiniz; istediğiniz an kalanları iptal edebilirsiniz.`, 'Başlat');
    if (!yes) return;
    const res = await busy('Sıra hazırlanıyor...', '', () => api('/api/review_batch', { items }));
    if (!res) return;
    S = res; ui.reviewPreview = null; ui.reviewBatchActive = true; ui.reviewPrefetchPauseUntil = 0; render(); maybeNextReview(); maybePrefetchReview();
  },
  reviewNext: () => { ui.reviewBatchActive = true; ui.reviewPrefetchPauseUntil = 0; maybeNextReview(); maybePrefetchReview(); },
  reviewBatchCancel: async () => {
    const res = await busy('İptal ediliyor...', '', () => api('/api/review_batch', { items: [] }));
    if (res) { ui.reviewBatchActive = false; S = res; render(); toast('Toplu düzenleme iptal edildi.', 'success'); }
  },
  retryAdapt: (id) => { ui.adaptFailures.delete(id); reveal('#wsHead'); maybeRunCascade(); },
  forceAdapt: async (id) => {
    const res = await busy('Madde açılıyor...', '', () => api('/api/cascade_force_adapt', { madde_id: id }));
    if (res) { S = res; ui.scrollTarget = { sel: '#wsHead', always: true }; render(); maybeRunCascade(); }
  },

  openGraph: () => openGraphModal(),
  graphReset: () => { ui.graphFocus = null; drawGraph(); },
  graphEdit: async (maddeId) => {
    const doc = docIdForMadde(maddeId);
    if (!doc) return;
    closeModal();
    const res = await busy('Madde hazırlanıyor...', '', () => api('/api/projects/start_article', { madde_id: maddeId }));
    if (res) { Object.assign(ui, { cmd: '', quote: '', manual: false, articleSearch: '' }); ui.dismissedBanner = `${res.last_turn?.turn_action}|${res.last_turn?.status_message}`; S = res; ui.scrollTarget = landingTarget(); navigate('editor'); render(); }
  },
  runCheck: async () => {
    const r = await busy('Son kontrol yapılıyor...', 'Son metinler üst normlarla ve birbirleriyle karşılaştırılıyor, atıflar taranıyor', () => api('/api/full_legislation_check', {}));
    if (r) { ui.checkTab = 'cross'; S = r; ui.scrollTarget = '#checkReport'; navigate('editor'); render(); toast('Kontrol tamamlandı.', 'success'); }
  },
  checkTab: (t) => { ui.checkTab = t; ui.reviewPreview = null; render(); },
  approveGm: async (mevzuatId) => {
    const body = { mevzuat_id: mevzuatId, gecici_madde_no: $('#gmNo').value, gecici_madde_text: $('#gmText').value, rationale: $('#gmRationale').value };
    if (!body.gecici_madde_text.trim()) { toast('Geçici madde metni boş olamaz.', 'error'); return; }
    const r = await busy('Geçici madde ekleniyor...', 'Çıktılar güncelleniyor', () => api('/api/approve_transitional_article', body));
    if (r) { S = r; render(); toast('Geçici madde pakete eklendi.', 'success'); }
  },

  libOpen: async (id) => {
    const doc = await busy('Belge yükleniyor...', '', () => api(`/api/library/document?mevzuat_id=${encodeURIComponent(id)}`));
    if (doc) {
      ui.libReturn = { y: ui.libDoc ? 0 : window.scrollY, id };
      ui.libDoc = doc; ui.libArticleSearch = ''; ui.scrollTarget = { focus: '#libArticleSearch', scroll: false, flash: false }; render(); window.scrollTo(0, 0);
    }
  },
  libBack: () => {
    const back = ui.libReturn;
    ui.libDoc = null; ui.libReturn = null;
    render();
    if (back) {
      window.scrollTo(0, back.y);
      const btn = document.querySelector(`[data-act="libOpen"][data-arg="${CSS.escape(back.id)}"]`);
      if (btn) { reveal({ sel: btn.closest('.list-row') || btn, block: 'nearest' }); btn.focus({ preventScroll: true }); }
    }
  },
  editArticle: async (maddeId) => {
    const res = await busy('Madde hazırlanıyor...', '', () => api('/api/projects/start_article', { madde_id: maddeId }));
    if (res) { ui.dismissedBanner = `${res.last_turn?.turn_action}|${res.last_turn?.status_message}`; S = res; ui.scrollTarget = landingTarget(); navigate('editor'); render(); }
  },

  chatSend: () => chatSend($('#chatInput')?.value || ''),
  chatAskExample: (q) => chatSend(q),
  chatNew: () => { Object.assign(ui.chat, { convId: null, conv: null, draft: '', focusIdx: null, focusLabel: null, openSources: new Set(), followLive: false }); render(); },
  chatOpen: async (id) => {
    const r = await busy('Sohbet açılıyor...', '', () => api(`/api/chat/conversations/${encodeURIComponent(id)}`));
    if (r) { Object.assign(ui.chat, { conv: r.conversation, convId: id, focusIdx: null, focusLabel: null, scrollBottom: true, openSources: new Set(), followLive: false }); render(); }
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
  chatToggleSources: (i) => {
    const k = Number(i);
    if (ui.chat.openSources.has(k)) ui.chat.openSources.delete(k);
    else { ui.chat.openSources.add(k); ui.scrollTarget = { sel: `#srcList-${k}`, block: 'nearest', flash: false }; }
    render();
  },
  chatOpenInLibrary: async (id) => { closeModal(); ui.libDoc = null; navigate('library'); await ACTIONS.libOpen(id); },
  chatStartDraft: (i) => chatStartDraft(i),
  chatDecline: (i) => {
    const msgs = ui.chat.conv?.messages || [];
    const lastAssistant = msgs.map((m, k) => (m.role === 'assistant' ? k : -1)).filter((k) => k >= 0).pop();
    if (Number(i) === lastAssistant) chatSend('Hayır, şimdilik denemeyelim.');
    else { const p = msgs[Number(i)]?.proposal; if (p) { p.status = 'REDDEDILDI'; render(); } }
  },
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
  if (e.target.dataset.llmKey && e.target.type === 'range') {
    const it = llmSettingItem(e.target.dataset.llmKey);
    const out = document.getElementById(`llmVal-${e.target.dataset.llmKey}`);
    if (it && out) out.textContent = llmFmt(it, e.target.value);
    return;
  }
  if (id === 'cmdInput') ui.cmd = e.target.value;
  else if (id === 'chatInput') ui.chat.draft = e.target.value;
  else if (id === 'articleSearch') { ui.articleSearch = e.target.value; const list = $('#articleList'); if (list) list.innerHTML = articleListHTML(S.selected_document_view?.maddeler || [], S.preselected_madde_id); }
  else if (id === 'libSearch') { ui.libSearch = e.target.value; $('#libRows').innerHTML = libRowsHTML(); }
  else if (id === 'libArticleSearch') { ui.libArticleSearch = e.target.value; const d = ui.libDoc; $('#libArticles').innerHTML = libArticlesHTML(d, (d.maddeler || []).length && isLockedId(d.maddeler[0].madde_id)); }
});
document.addEventListener('change', (e) => {
  if (e.target.id === 'libLevel') { ui.libLevel = e.target.value; $('#libRows').innerHTML = libRowsHTML(); }
  else if (e.target.dataset.llmKey) {
    // Model Ayarları: kaydırma çubuğu bırakıldığında / listeden seçim yapıldığında kaydedilir
    const it = llmSettingItem(e.target.dataset.llmKey);
    if (it) saveLlmSetting(it.key, it.type === 'int' ? Number(e.target.value) : e.target.value);
  }
});
document.addEventListener('keydown', (e) => {
  if (e.target.id === 'cmdInput' && e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); runPrompt(e.target.value); }
  if (e.target.id === 'reviewNote' && e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); ACTIONS.reviewRedraft(); }
  if (e.target.id === 'chatInput' && e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); chatSend(e.target.value); }
  if (e.target.id === 'renameInput' && e.key === 'Enter' && !e.isComposing) { e.preventDefault(); ACTIONS.saveRename(e.target.closest('.modal')?.querySelector('[data-act="saveRename"]')?.dataset.arg); }
  if (e.key === 'Tab' && $('#modalRoot').innerHTML) trapModalTab(e);
  if (e.key === 'Escape' && $('#modalRoot').innerHTML) { if (confirmResolver) { const r = confirmResolver; confirmResolver = null; r(false); } else closeModal(); }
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
