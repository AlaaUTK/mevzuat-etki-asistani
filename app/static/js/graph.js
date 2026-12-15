/* graph.js — İlişki haritası penceresi.
   Ortak durum ve yardımcılar core.js'tedir; yükleme sırası index.html'dedir. */
'use strict';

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
