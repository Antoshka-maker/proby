// Gemini (gemini.google.com, подписка Антона): задания из папки расширения gemini-jobs/, по одному, в человеческом темпе.
// Режимы: gen (картинка по промпту и исходникам) и check (сравнить кадры, текстовый вердикт). Капчу и вход не трогает.
// Задание: gemini-jobs/queue.txt (по id в строке) + gemini-jobs/<id>/job.json {kind: gen|check, prompt, files, mode?: Чат|Задача, model?: Hydrogen|Neon|Carbon|Авто, reasoning?: Низкий|Средний|Высокий, tool?: «Создание изображений»}
// Результат: Загрузки/claude-sborshik-out/gemini/<id>/otvet.txt, картинки в Загрузках (Gemini_Generated_Image_*), событие «gemini | ГОТОВО».
// Устройство (1.24): вкладка Gemini фоновая, а в фоновой вкладке таймеры страницы засыпают. Поэтому все паузы ведёт сервис-воркер,
// а на странице выполняются только мгновенные действия gemAct (клик, вставка, проверка состояния).
const GEM_CAP = 25;                 // заданий в сутки
const GEM_GAP_MIN = 3, GEM_GAP_MAX = 8; // минут между заданиями
const GEM_MODE = 'now', GEM_IDLE_S = 180; // 'now' — сразу, окно без фокуса (нужен флаг Chrome --disable-backgrounding-occluded-windows); 'idle' — только когда Антон отошёл
const GEM_TIMEOUT = 12 * 60e3;      // одно задание не дольше 12 минут
const GEM_DIR = 'claude-sborshik-out/gemini/';

async function gemState() { return (await get('gem')) || { done: [], day: '', n: 0, nextAt: 0, pausedUntil: 0, cur: null }; }
async function gemSave(g) { await set({ gem: g }); }
async function extText(path) { const r = await fetch(chrome.runtime.getURL(path), { cache: 'no-store' }); if (!r.ok) throw new Error('нет ' + path); return r.text(); }
function b64(buf) { let s = ''; const a = new Uint8Array(buf); for (let i = 0; i < a.length; i += 0x8000) s += String.fromCharCode.apply(null, a.subarray(i, i + 0x8000)); return btoa(s); }
async function saveText(path, text) {
  const url = 'data:text/plain;charset=utf-8,' + encodeURIComponent('﻿' + text);
  const id = await chrome.downloads.download({ url, filename: path, conflictAction: 'overwrite', saveAs: false });
  setTimeout(() => chrome.downloads.erase({ id }).catch(() => {}), 5000);
}
const gsl = ms => new Promise(z => setTimeout(z, ms));
const gR = (a, b) => a + Math.random() * (b - a);

async function gemini() {
  const g = await gemState(); const now = Date.now();
  if (g.cur) { // задание идёт; если зависло (воркер перезапускался), закрыть
    if (now - g.cur.start > GEM_TIMEOUT) { const id = g.cur.id; try { await chrome.tabs.remove(g.cur.tab); } catch (e) {}
      const st = (await get('gemStep')) || '';
      g.cur = null; g.done.push(id); await gemSave(g); await gemFinish(id, { status: 'timeout', text: 'последний шаг: ' + (st.startsWith(id + ':') ? st.slice(id.length + 2) : 'нет'), images: 0 }); }
    return;
  }
  if (!active() || now < g.nextAt || now < g.pausedUntil) return;
  let ids; try { ids = (await extText('gemini-jobs/queue.txt')).split(/\s+/).filter(Boolean); } catch (e) { return; }
  const id = ids.find(x => !g.done.includes(x)); if (!id) return;
  const today = msk().toISOString().slice(0, 10); if (g.day !== today) { g.day = today; g.n = 0; }
  if (g.n >= GEM_CAP) return;
  // Gemini отправляет только из видимого окна. Режим 'idle' (по умолчанию): ждём, пока Антон отойдёт
  // (3+ мин без мыши и клавиатуры, экран не заблокирован), и выводим окно вперёд.
  const gm = (await get('gemMode')) || GEM_MODE;
  if (gm === 'idle') { const st = await new Promise(z => chrome.idle.queryState(GEM_IDLE_S, z)); if (st !== 'idle') { await set({ gemWait: 'жду, пока Антон отойдёт (' + st + ')' }); return; } }
  await set({ gemWait: '' });
  let job, files = [];
  try {
    job = JSON.parse(await extText(`gemini-jobs/${id}/job.json`));
    for (const f of job.files || []) {
      const r = await fetch(chrome.runtime.getURL(`gemini-jobs/${id}/${f}`)); if (!r.ok) throw new Error('нет файла ' + f);
      const type = r.headers.get('content-type') || (/\.png$/i.test(f) ? 'image/png' : 'image/jpeg');
      files.push({ name: f, type, data: b64(await r.arrayBuffer()) });
    }
  } catch (e) { g.done.push(id); await gemSave(g); await tg(`gemini | ОШИБКА | ${id} | задание не прочитано: ${e.message}`); return; }
  // Скрытая вкладка не отправляет запрос (Gemini ждёт отрисовки), поэтому — отдельное маленькое окно без фокуса.
  let tab;
  try { const w = await chrome.windows.create({ url: 'https://gemini.google.com/app#cj=1', focused: false, type: 'normal', width: 760, height: 900, left: 40, top: 20 }); tab = w.tabs[0]; }
  catch (e) { tab = await chrome.tabs.create({ url: 'https://gemini.google.com/app#cj=1', active: false }); }
  g.cur = { id, tab: tab.id, start: now }; g.n++; await gemSave(g); await set({ gemFiles: [], gemStep: '' });
  let r;
  try { r = await gemRun(id, tab.id, job, files); } catch (e) { r = { status: 'error', text: String(e && e.message || e), images: 0 }; }
  const g2 = await gemState(); if (!g2.cur || g2.cur.id !== id) return; // уже закрыто по таймауту
  for (let i = 0; i < 15; i++) { await gsl(2000); r.files = (await get('gemFiles')) || []; if (r.files.length >= (r.images || 0)) break; }
  g2.cur = null; g2.done.push(id); g2.done = g2.done.slice(-500); await gemSave(g2);
  setTimeout(() => chrome.tabs.remove(tab.id).catch(() => {}), 15000 + Math.random() * 15000);
  await gemFinish(id, r);
}

async function gemRun(id, tabId, job, files) {
  const act = async (a, arg) => { const [x] = await chrome.scripting.executeScript({ target: { tabId }, world: 'MAIN', func: gemAct, args: [a, arg === undefined ? null : arg] }); return x && x.result; };
  const step = s => set({ gemStep: id + ': ' + s });
  // 1. страница загрузилась, есть поле ввода
  let p = null;
  for (let i = 0; i < 40; i++) { await gsl(1500); const t = await chrome.tabs.get(tabId).catch(() => null); if (!t) return { status: 'error', text: 'вкладку закрыли', images: 0 };
    if (t.status !== 'complete') continue; try { p = await act('probe'); } catch (e) { p = null; } if (p && (p.ed || p.auth || p.captcha)) break; }
  if (!p) return { status: 'error', text: 'страница Gemini не открылась', images: 0 };
  if (p.auth) return { status: 'auth', text: p.url, images: 0 };
  if (p.captcha || !p.ed) return { status: 'captcha', text: p.text, images: 0 };
  if (p.real === 'hidden') { await gsl(5000); const p2 = await act('probe'); if (p2 && p2.real === 'hidden') return { status: 'hidden', text: 'окно Gemini скрыто другими окнами, Chrome его не рисует', images: 0 }; }
  await step('страница открыта (' + p.real + ')'); await gsl(gR(2000, 5000));
  // 2. режим, модель, рассуждения, инструмент
  const warn = []; let upHow = '';
  const pick = async (menu, how, text) => { if (!(await act('openMenu', menu))) return false; await gsl(gR(900, 1600)); const ok = await act('pickItem', { how, text }); await gsl(gR(800, 1400)); return ok; };
  if (job.mode && !(await act('mode', job.mode))) warn.push('режим ' + job.mode + ' не найден'); else await gsl(gR(800, 1500));
  if (job.model && !(await pick('Выбор режима', 'includes', job.model))) warn.push('модель ' + job.model + ' не найдена');
  if (job.reasoning && !(await pick('Выбор режима', 'startsWith', job.reasoning))) warn.push('уровень ' + job.reasoning + ' не найден');
  if (job.tool && !(await pick('Загрузка и инструменты', 'startsWith', job.tool))) warn.push('инструмент ' + job.tool + ' не найден');
  await step('настройки: ' + (warn.join('; ') || 'ок'));
  // 3. картинки
  if (files.length) {
    // вставка как из буфера (без меню), запасной путь — поле выбора файла
    let s = null;
    for (const how of ['uploadPaste', 'upload']) {
      let u = await act(how, files);
      if (u === 'noinput') { await act('openMenu', 'Загрузка и инструменты'); await gsl(gR(900, 1500)); u = await act(how, files); await act('closeMenu'); }
      if (u !== true) continue;
      for (let i = 0; i < 30; i++) { await gsl(1500); s = await act('uploadState'); if (s.n >= files.length && !s.busy) break; }
      if (s && s.n >= files.length) { upHow = how; break; }
      if (s && s.n > 0) break; // часть прикрепилась — второй способ даст дубли
    }
    await step(`картинки: ${s && s.n} из ${files.length} (${upHow || 'не вышло'})${s && s.busy ? ', ещё грузятся' : ''}`);
    if (!s || s.n < files.length) return { status: 'error', text: `картинки не прикрепились (${s && s.n} из ${files.length}): ` + JSON.stringify(await act('diag')), images: 0 };
    await gsl(gR(1500, 4000));
  }
  // 4. промпт: короткий посимвольно, длинный вставкой
  if (job.prompt.length > 300) { await gsl(gR(2000, 5000)); await act('paste', job.prompt); }
  else { await act('clear'); for (const ch of job.prompt) { await act('typeChar', ch); await gsl(/[.,!?;:]/.test(ch) ? gR(300, 1100) : gR(40, 160)); } }
  const len = await act('textLen'); await step(`промпт: ${len} из ${job.prompt.length} знаков`);
  if (len < job.prompt.length * 0.8) return { status: 'error', text: `промпт не вставился (${len} из ${job.prompt.length})`, images: 0 };
  await gsl(gR(1000, 3000));
  // 5. отправка и ожидание ответа
  const before = await act('status'); const d0 = await act('diag');
  const sent = await act('send'); if (sent !== true) return { status: 'error', text: 'отправка: ' + sent + ' ' + JSON.stringify(d0), images: 0 };
  const gone = d => d.uq > d0.uq || d.edLen === 0;
  let d1 = null, how = 'click';
  for (let i = 0; i < 30; i++) { await gsl(3000); d1 = await act('diag'); if (gone(d1)) { how = 'click ' + (i + 1) * 3 + 'с'; break; } }
  if (!gone(d1)) { how = 'enter'; await act('enter'); await gsl(8000); d1 = await act('diag'); }
  const winInfo = async () => { try { const t = await chrome.tabs.get(tabId); const w = await chrome.windows.get(t.windowId); return `окно ${w.state}, фокус ${w.focused}, ${w.width}x${w.height}`; } catch (e) { return 'окно ?'; } };
  if (!gone(d1)) return { status: 'error', text: 'запрос не ушёл (клик и Enter, ' + (await winInfo()) + '): до ' + JSON.stringify(d0) + ' после ' + JSON.stringify(d1), images: 0 };
  await step('отправлено (' + how + ', ' + d0.vis + ')');
  let seenStop = false, idle = 0, st = null;
  for (let i = 0; i < 200; i++) { await gsl(2500); st = await act('status');
    if (st.stop) { seenStop = true; idle = 0; continue; }
    if (st.responses > before.responses && (seenStop || i > 4)) { if (++idle >= 3) break; } }
  const res = await act('result'); const d2 = await act('diag');
  if (!res.text && !res.imgs) return { status: 'error', text: 'пустой ответ: ' + JSON.stringify(d2), images: 0 };
  await step('ответ получен, картинок ' + res.imgs);
  if (!res.imgs && /лимит|limit|попробуйте позже|try again later/i.test(res.text) && res.text.length < 500 && job.kind === 'gen') return { status: 'quota', text: res.text, images: 0 };
  // 6. картинки полного размера
  let n = 0; for (let k = 0; k < res.imgs; k++) { await gsl(gR(2000, 5000)); if (await act('download', k)) { n++; await gsl(6000); } }
  return { status: 'ok', text: (warn.length ? '[' + warn.join('; ') + '] ' : '') + '[' + (st && st.mode || '') + '] [отправка ' + how + ', ' + d0.vis + (files.length ? ', картинки ' + upHow : '') + '] ' + (res.text || (res.imgs ? '' : '(пустой ответ)')), images: n };
}

async function gemFinish(id, r) {
  const g = await gemState();
  g.nextAt = Date.now() + rnd(GEM_GAP_MIN, GEM_GAP_MAX);
  let ev;
  if (r.status === 'auth' || r.status === 'captcha' || r.status === 'quota' || r.status === 'hidden') {
    g.pausedUntil = Date.now() + (r.status === 'quota' ? 12 * 3600e3 : PAUSE_MS);
    g.done = g.done.filter(x => x !== id); // задание повторится после паузы
    if (r.status === 'hidden') g.n = Math.max(0, g.n - 1); // в Gemini ничего не ушло
    ev = `gemini | НУЖЕН АНТОН | ${id} | ${r.status === 'quota' ? 'Gemini пишет про лимит подписки, молчу 12 часов' : r.status === 'hidden' ? 'окно Gemini скрыто, Chrome его не рисует: нужен флаг --disable-backgrounding-occluded-windows в ярлыке Chrome, молчу 3 часа' : 'Gemini просит вход или капчу, молчу 3 часа. Открой gemini.google.com в Chrome'} | ${cut(r.text, 300)}`;
    badge('!', '#d00');
  } else ev = `gemini | ${r.status === 'ok' ? 'ГОТОВО' : 'ОШИБКА ' + r.status} | ${id} | картинок ${r.images}${(r.files || []).length ? ' (Загрузки: ' + r.files.join(', ') + ')' : ''} | ${GEM_DIR}${id}/otvet.txt | ${cut(r.text, 600)}`;
  await gemSave(g);
  await saveText(`${GEM_DIR}${id}/otvet.txt`, `статус: ${r.status}\nкартинок: ${r.images}\nфайлы в Загрузках: ${(r.files || []).join(', ') || 'нет'}\nвремя: ${fmt(new Date().toISOString())} МСК\n\n${r.text || ''}\n`);
  await tg(ev);
}

// Картинки полного размера остаются в Загрузках под именем Gemini_Generated_Image_*.jpg; имена пишем в otvet.txt.
// (onDeterminingFilename не используем: он ломает имена файлов самого сборщика.)
chrome.downloads.onChanged.addListener(d => {
  if (!d.filename || !d.filename.current || !/Gemini_Generated_Image/i.test(d.filename.current)) return;
  gemState().then(g => { if (!g.cur) return; return get('gemFiles').then(f => set({ gemFiles: (f || []).concat(d.filename.current.split(/[\\/]/).pop()) })); });
});

// После перезагрузки расширения работа задания обрывается: закрываем вкладку и ставим задание заново.
chrome.runtime.onInstalled.addListener(async () => {
  const g = await gemState(); if (!g.cur) return;
  try { await chrome.tabs.remove(g.cur.tab); } catch (e) {}
  g.n = Math.max(0, g.n - 1); g.cur = null; g.nextAt = Date.now() + 60e3; await gemSave(g);
});

async function gemHead() { const g = await gemState();
  return `Gemini: сегодня ${g.day === msk().toISOString().slice(0, 10) ? g.n : 0}/${GEM_CAP}${g.cur ? ', идёт ' + g.cur.id : ''}${(await get('gemWait')) ? ', ' + (await get('gemWait')) : ''}${g.pausedUntil > Date.now() ? ', пауза до ' + fmt(new Date(g.pausedUntil).toISOString()) : ''}`; }

// ---- мгновенные действия на странице gemini.google.com (без таймеров: в фоновой вкладке они засыпают) ----
function gemAct(a, arg) {
  const q = s => [...document.querySelectorAll(s)];
  const lab = b => b.getAttribute('aria-label') || b.innerText || '';
  const btn = s => q('button').find(b => lab(b).includes(s));
  const ed = document.querySelector('rich-textarea .ql-editor');
  const qc = ed && ed.closest('.ql-container'); const qq = qc && qc.__quill;
  const closeMenu = () => { document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })); document.querySelector('.cdk-overlay-backdrop')?.click(); };
  const setText = t => { ed.replaceChildren(...t.split('\n').map(l => { const p = document.createElement('p'); if (l) p.textContent = l; else p.appendChild(document.createElement('br')); return p; }));
    ed.dispatchEvent(new InputEvent('input', { bubbles: true, inputType: 'insertText', data: t.slice(-1) })); };
  const mkDT = fs => { const dt = new DataTransfer();
    for (const f of fs) { const bin = atob(f.data); const u = new Uint8Array(bin.length); for (let i = 0; i < bin.length; i++) u[i] = bin.charCodeAt(i); dt.items.add(new File([u], f.name, { type: f.type })); }
    return dt; };
  switch (a) {
    case 'probe': { const t = (document.body && document.body.innerText || '').slice(0, 300);
      return { url: location.href, ed: !!ed, vis: document.visibilityState, real: window.__cjReal ? (window.__cjReal() ? 'hidden' : 'visible') : document.visibilityState, auth: /accounts\.google\.com/.test(location.host) || /signin/.test(location.pathname),
        captcha: !ed && /необычн|unusual|робот|robot|captcha/i.test(t), text: t }; }
    case 'mode': { const b = q('button').find(x => x.innerText.trim() === arg); if (b) b.click(); return !!b; }
    case 'openMenu': { const b = btn(arg); if (b) b.click(); return !!b; }
    case 'pickItem': { const it = q('[role=menuitem],[role=menuitemradio],[role=menuitemcheckbox],.mat-mdc-menu-item,.cdk-overlay-container button')
        .find(e => arg.how === 'includes' ? e.innerText.includes(arg.text) : e.innerText.trim().startsWith(arg.text));
      if (it) it.click(); else closeMenu(); return !!it; }
    case 'closeMenu': closeMenu(); return true;
    case 'upload': { const inp = q('input[type=file]').find(i => /image/.test(i.accept)); if (!inp) return 'noinput';
      const dt = mkDT(arg); inp.files = dt.files; inp.dispatchEvent(new Event('change', { bubbles: true })); return true; }
    case 'uploadPaste': { if (!ed) return 'noeditor'; ed.dispatchEvent(new ClipboardEvent('paste', { clipboardData: mkDT(arg), bubbles: true, cancelable: true })); return true; }
    case 'uploadState': return { n: q('uploader-file-preview').length, busy: q('uploader-file-preview mat-progress-spinner, uploader-file-preview .loading, uploader-file-preview mat-spinner').length > 0 };
    case 'clear': if (qq) qq.setText('', 'user'); else if (ed) setText(''); return true;
    case 'typeChar': { if (qq) { qq.insertText(Math.max(0, qq.getLength() - 1), arg, 'user'); return 'q'; } if (!ed) return false; ed.focus(); const was = ed.innerText.replace(/\n$/, '').length;
      if (arg === '\n') document.execCommand('insertParagraph'); else document.execCommand('insertText', false, arg);
      if (ed.innerText.replace(/\n$/, '').length <= was && arg !== '\n') setText(ed.innerText.replace(/\n$/, '') + arg); return true; }
    case 'paste': { if (qq) { qq.setText(arg, 'user'); return 'q'; } if (!ed) return false; ed.focus(); document.execCommand('selectAll'); document.execCommand('insertText', false, arg);
      if (ed.innerText.trim().length < arg.length / 2) setText(arg); return true; }
    case 'textLen': return qq ? qq.getText().trim().length : ed ? ed.innerText.trim().length : 0;
    case 'enter': { if (!ed) return false; ed.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true, cancelable: true })); return true; }
    case 'diag': { const sb = q('button').find(x => (x.getAttribute('aria-label') || '') === 'Отправить сообщение');
      const snack = q('snack-bar-container, mat-snack-bar-container, .mat-mdc-snack-bar-label, [role=alert], [role=dialog]').map(e => e.innerText.trim().slice(0, 150)).filter(Boolean);
      return { url: location.href, vis: document.visibilityState + (window.__cjReal ? (window.__cjReal() ? '/скрыта' : '/видна') : '/без подмены'), uq: q('user-query').length, mr: q('model-response').length, edLen: ed ? ed.innerText.trim().length : -1, ql: qq ? qq.getText().trim().length : -1, foc: document.hasFocus(), animDone: window.__cjAnim || 0, obs: window.__cjObs || 0, anim: document.getAnimations ? document.getAnimations().filter(x => x.playState === 'running').length : -1, err: (window.__cjErr || []).slice(-6), net: (window.__cjNet || []).slice(-6),
        send: sb ? (sb.disabled ? 'disabled' : 'enabled') : 'none', prev: q('uploader-file-preview').length, snack, chips: q('.cdk-overlay-container').map(e => e.innerText.trim().slice(0, 80)).filter(Boolean) }; }
    case 'send': { const b = q('button').find(x => (x.getAttribute('aria-label') || '') === 'Отправить сообщение'); if (!b) return 'нет кнопки'; if (b.disabled || b.getAttribute('aria-disabled') === 'true') return 'кнопка неактивна'; b.click(); return true; }
    case 'status': { const m = btn('Выбор режима'); return { stop: q('button').some(b => /Остановить|Stop/.test(b.getAttribute('aria-label') || '')), responses: q('model-response').length, mode: m ? m.getAttribute('aria-label') : '' }; }
    case 'result': { const mr = q('model-response').pop(); const mc = mr && mr.querySelector('message-content');
      return { text: mc ? mc.innerText.trim() : '', imgs: mr ? (mr.querySelectorAll('single-image.generated-image').length || mr.querySelectorAll('generated-image').length) : 0 }; }
    case 'download': { const mr = q('model-response').pop(); const bs = mr ? [...mr.querySelectorAll('button')].filter(x => /полном размере/.test(x.getAttribute('aria-label') || '')) : [];
      if (bs[arg]) { bs[arg].click(); return true; } return false; }
  }
  return null;
}
