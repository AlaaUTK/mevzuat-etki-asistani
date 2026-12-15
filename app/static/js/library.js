/* library.js — Mevzuat Kütüphanesi.
   Ortak durum ve yardımcılar core.js'tedir; yükleme sırası index.html'dedir. */
'use strict';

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
