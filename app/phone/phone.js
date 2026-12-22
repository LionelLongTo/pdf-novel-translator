'use strict';
// Trang đọc trên điện thoại: danh sách sách (#/) và chế độ đọc (#/b/<id>). Vị trí đọc lưu ở máy tính.
const $ = (id) => document.getElementById(id);
const el = (tag, props = {}, ...children) => {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
};

async function api(path, options) {
  let res;
  try {
    res = await fetch(`api/books${path}`, options);
  } catch {
    throw new Error('Không kết nối được máy tính. Hãy kiểm tra NovelTrans đang mở và điện thoại cùng Wi-Fi.');
  }
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body?.detail || 'Có lỗi xảy ra.');
  return body;
}

const message = (text, retry) => {
  const box = el('div', { className: 'message' }, text);
  if (retry) box.append(el('button', { textContent: 'Thử lại', onclick: retry }));
  return box;
};

/* ---------------------------------------------------------------- danh sách */
async function showLibrary() {
  closeBook();
  $('reader').hidden = true;
  $('library').hidden = false;
  document.title = 'NovelTrans';
  if (!$('books').children.length) $('books').replaceChildren(message('Đang tải...'));
  try {
    const books = await api('');
    if (!books.length) return $('books').replaceChildren(message('Chưa có cuốn nào được dịch.'));
    $('books').replaceChildren(...books.map((b) => {
      const info = [
        b.finished ? null : `Đã dịch ${b.translated_percent}%`,
        b.read_percent === null ? 'Chưa đọc' : `Đã đọc ${b.read_percent}%`
      ].filter(Boolean).join(' · ');
      const open = el('a', { className: 'book-open', href: `#/b/${b.id}` }, el('strong', { textContent: b.title }), el('span', { textContent: info }));
      if (b.read_percent !== null) {
        const fill = el('i');
        fill.style.width = `${b.read_percent}%`;
        open.append(el('div', { className: 'meter' }, fill));
      }
      const card = el('div', { className: `book ${b.finished ? '' : 'partial'}` }, open);
      if (b.finished) {
        card.append(el('div', { className: 'book-files' }, ...['PDF', 'EPUB'].map((kind) =>
          el('a', { href: `api/books/${b.id}/${kind.toLowerCase()}`, textContent: `↓ ${kind}`, ariaLabel: `Tải ${kind} ${b.title}` }))));
      }
      return card;
    }));
  } catch (e) {
    $('books').replaceChildren(message(e.message, showLibrary));
  }
}

/* ---------------------------------------------------------------- đọc truyện */
let book = null;       // { id, nodes, index (đoạn đã lưu), stamp (thời điểm của vị trí đã biết) }
let saveTimer = null;

// *nghiêng* và **đậm** -> thẻ HTML, phần còn lại luôn là chữ thuần
function inline(text) {
  return text.split(/(\*\*[^*\n]+\*\*|\*(?!\s)[^*\n]+\*)/g).map((part) => {
    if (/^\*\*[^*\n]+\*\*$/.test(part)) return el('strong', { textContent: part.slice(2, -2) });
    if (/^\*(?!\s)[^*\n]+\*$/.test(part)) return el('em', { textContent: part.slice(1, -1) });
    return part;
  });
}

const KINDS = { h: ['h2', ''], sec: ['div', 'sec'], brk: ['div', 'brk'], toc: ['div', 'toc-line'] };
function blockNode(block, i) {
  const [tag, className] = KINDS[block.type] || ['p', ''];
  const node = el(tag, { className }, ...(block.type === 'brk' ? ['✦ ✦ ✦'] : inline(block.text)));
  node.dataset.i = i;
  return node;
}

async function openBook(id) {
  closeBook();
  $('library').hidden = true;
  $('reader').hidden = false;
  $('title').textContent = '';
  $('percent').textContent = '';
  $('article').replaceChildren(message('Đang tải...'));
  try {
    const [data, position] = await Promise.all([api(`/${id}`), api(`/${id}/position`).catch(() => null)]);
    if (location.hash !== `#/b/${id}`) return;
    const nodes = data.blocks.map(blockNode);
    const head = [el('h1', { textContent: data.title })];
    if (data.translated_chunks < data.total_chunks) {
      head.push(el('p', { className: 'note', textContent: `Sách đang dịch: có ${data.translated_chunks}/${data.total_chunks} phần để đọc.` }));
    }
    $('article').replaceChildren(...head, ...nodes, el('p', { className: 'note', textContent: '— Hết phần đã dịch —' }));
    $('title').textContent = document.title = data.title;
    const chapters = nodes.filter((n) => n.tagName === 'H2');
    $('toc').replaceChildren(...chapters.map((n) => {
      const item = el('button', { textContent: n.textContent.replace(/\n/g, ' · '), onclick: () => { togglePanel(null); goTo(+n.dataset.i); } });
      item.dataset.i = n.dataset.i;
      return item;
    }));
    $('btn-toc').hidden = !chapters.length;
    book = { id, nodes, index: position?.index ?? 0, stamp: position?.updated_at ?? null };
    if (position) goTo(position.index); else scrollTo(0, 0);
    showPercent();
  } catch (e) {
    $('article').replaceChildren(message(e.message, () => openBook(id)));
  }
}

function closeBook() {
  flush();
  book = null;
  togglePanel(null);
  $('jump').hidden = true;
  $('bar').classList.remove('away');
}

const goTo = (index) => book?.nodes[Math.min(index, book.nodes.length - 1)]?.scrollIntoView();

// Đoạn đầu tiên còn thấy được trên màn hình (các đoạn xếp từ trên xuống nên tìm nhị phân)
function currentIndex() {
  const top = $('bar').offsetHeight + 12;
  let low = 0, high = book.nodes.length - 1;
  while (low < high) {
    const mid = (low + high) >> 1;
    if (book.nodes[mid].getBoundingClientRect().bottom > top) high = mid; else low = mid + 1;
  }
  return low;
}

const percent = () => {
  const max = document.documentElement.scrollHeight - innerHeight;
  return max > 0 ? Math.min(100, Math.max(0, Math.round((scrollY / max) * 100))) : 100;
};
const showPercent = () => { $('percent').textContent = `${percent()}%`; };

function flush() {
  clearTimeout(saveTimer);
  if (!saveTimer || !book) return;
  saveTimer = null;
  const target = book, index = currentIndex();
  if (index === target.index) return;
  target.index = index;
  api(`/${target.id}/position`, {
    method: 'PUT', keepalive: true, headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ index, percent: percent() })
  }).then((p) => { target.stamp = p.updated_at; }, () => { target.index = -1; }); // lỗi mạng: lần cuộn sau lưu lại
}

// Mở lại điện thoại sau khi đã đọc tiếp trên máy tính: mời nhảy tới chỗ mới
async function checkOtherDevice() {
  const target = book;
  if (!target) return;
  const p = await api(`/${target.id}/position`).catch(() => null);
  if (!p || target !== book || p.device === 'phone' || p.updated_at === target.stamp) return;
  target.stamp = p.updated_at;
  if (Math.abs(p.index - currentIndex()) < 2) return;
  $('jump').textContent = `Đọc tiếp chỗ đang đọc trên máy tính (${p.percent}%)`;
  $('jump').hidden = false;
  $('jump').onclick = () => { $('jump').hidden = true; goTo(p.index); };
}

let lastY = 0;
addEventListener('scroll', () => {
  if (!book) return;
  const y = scrollY;
  if (Math.abs(y - lastY) > 12) {
    $('bar').classList.toggle('away', y > lastY && y > 80 && $('toc').hidden && $('settings').hidden);
    lastY = y;
  }
  showPercent();
  clearTimeout(saveTimer);
  saveTimer = setTimeout(flush, 800);
}, { passive: true });

document.addEventListener('visibilitychange', () => {
  if (document.hidden) flush(); else checkOtherDevice();
});
addEventListener('pagehide', flush);

/* ---------------------------------------------------------------- cài đặt */
function togglePanel(name) {
  for (const id of ['toc', 'settings']) $(id).hidden = id !== name || !$(id).hidden;
  if (name === 'toc' && book && !$('toc').hidden) {
    const now = currentIndex();
    const items = [...$('toc').children];
    const active = items.filter((n) => +n.dataset.i <= now).pop();
    items.forEach((n) => n.classList.toggle('on', n === active));
    active?.scrollIntoView({ block: 'center' });
  }
}

const store = {
  get: (key) => { try { return localStorage.getItem(key); } catch { return null; } },
  set: (key, value) => { try { localStorage.setItem(key, value); } catch { /* chế độ ẩn danh */ } }
};
let fontSize = +store.get('font') || 18;
function setFont(size) {
  const keep = book ? currentIndex() : null;
  fontSize = Math.min(30, Math.max(14, size));
  $('article').style.fontSize = `${fontSize}px`;
  $('font-size').textContent = `${fontSize}px`;
  store.set('font', fontSize);
  if (keep !== null) goTo(keep);
}
function setTheme(theme) {
  document.documentElement.dataset.theme = theme;
  store.set('theme', theme);
  for (const b of $('themes').children) b.classList.toggle('on', b.dataset.theme === theme);
}

$('btn-toc').onclick = () => togglePanel('toc');
$('btn-settings').onclick = () => togglePanel('settings');
$('font-minus').onclick = () => setFont(fontSize - 1);
$('font-plus').onclick = () => setFont(fontSize + 1);
$('themes').onclick = (e) => e.target.dataset.theme && setTheme(e.target.dataset.theme);
$('article').onclick = () => {
  if (String(getSelection())) return;
  if (!$('toc').hidden || !$('settings').hidden) togglePanel(null);
  else $('bar').classList.toggle('away');
};

setFont(fontSize);
setTheme(store.get('theme') || (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'cream'));
history.scrollRestoration = 'manual';
const route = () => {
  const match = location.hash.match(/^#\/b\/([\w-]+)$/);
  if (match) openBook(match[1]); else showLibrary();
};
addEventListener('hashchange', route);
route();
