// Сборщик входящих hh: ТОЛЬКО ЧТЕНИЕ. Ничего не отправляет на hh, не логинится, капчу не трогает.
// Куки не читает и не пересылает: браузер сам прикладывает их к запросам к hh.ru.
importScripts('config.js'); // CFG = {token, chatId}; token пустой = Telegram выключен
const VERSION = '1.41';
// 1.41: убран конфликт имени b64 с gemini.js (1.40 не стартовал). 1.40: куки и Gmail-события серверу через GitHub (cookies.js), Tailscale не нужен. 1.39: hh, Kwork, FL.ru читает сервер Антона. Расширение только передаёт ему куки (cookies.js), Gmail-события отправляет серверу, в GitHub не пингует.
const SERVER_MODE = true;
// Вывод: файл Загрузки/claude-sborshik-out/hh-inbox.txt (облако читает его через доступ к папке Загрузки).
// Telegram из Chrome Антона без VPN недоступен, поэтому основной канал файл.
const CH = 'https://chatik.hh.ru/chatik/api/';
const DAY_CAP = 900;          // запросов к hh в сутки, не больше (список чатов раз в 1-2 мин днём ~ 600)
const PAUSE_MS = 3 * 3600e3;  // пауза после капчи/выхода/403/429
const MIN_GAP = 1, MAX_GAP = 2.2; // минут между проходами (Антон 27.11: проверять чаты ежеминутно)
const NEG_EVERY = 30 * 60e3; // страница откликов не чаще раза в 30 мин
const ACT_MIN = 1, ACT_MAX = 2, ACT_HOLD = 45; // идёт переписка: раз в 2-4 мин, пока работодатель писал за последние 45 мин

const get = k => chrome.storage.local.get(k).then(o => o[k]);
const set = o => chrome.storage.local.set(o);
const msk = (d = new Date()) => new Date(d.getTime() + 3 * 3600e3); // поля UTC = МСК
const fmt = iso => { const d = msk(new Date(iso)); const p = n => String(n).padStart(2, '0');
  return `${p(d.getUTCDate())}.${p(d.getUTCMonth() + 1)} ${p(d.getUTCHours())}:${p(d.getUTCMinutes())}`; };
const active = () => { const d = msk(); const h = d.getUTCHours(); return h >= 8 || (h === 0 && d.getUTCMinutes() < 30); };
const rnd = (a, b) => (a + Math.random() * (b - a)) * 60e3;
const cut = (s, n) => (s || '').replace(/\s+/g, ' ').trim().slice(0, n);

class Stop extends Error { constructor(kind, msg) { super(msg); this.kind = kind; } }

async function hh(url, json = true) {
  const today = msk().toISOString().slice(0, 10);
  let c = (await get('cnt')) || { day: today, n: 0 };
  if (c.day !== today) c = { day: today, n: 0 };
  if (c.n >= DAY_CAP) throw new Stop('cap', 'дневной лимит запросов');
  c.n++; await set({ cnt: c });
  let r;
  try { r = await fetch(url, { credentials: 'include', redirect: 'follow', cache: 'no-store' }); }
  catch (e) { throw new Stop('net', 'нет сети: ' + e.message); }
  if (/account\/login|\/captcha|login\?/.test(r.url) || r.status === 401) throw new Stop('auth', 'выход из аккаунта или капча');
  if (r.status === 403 || r.status === 429) throw new Stop('block', 'hh ответил ' + r.status);
  if (!r.ok) throw new Stop('http', 'hh ответил ' + r.status);
  const t = await r.text();
  if (!json) return t;
  try { return JSON.parse(t); } catch (e) { throw new Stop(/captcha|login/i.test(t) ? 'auth' : 'parse', 'не JSON от ' + new URL(url).pathname); }
}

async function tg(text) { // событие -> журнал -> файл
  const log = (await get('log')) || { seq: 0, items: [] };
  for (const part of text.split('\n\n')) { log.seq++; log.items.push(`#${log.seq} ${part}`); }
  log.items = log.items.slice(-300); await set({ log }); await flush(true);
  // счётчики и старт модулей пишем в файл, но Claude ради них не будим
  if (text.split('\n\n').every(p => /^\w+ \| (СЧЁТЧИКИ|СТАРТ) \|/.test(p))) { const q = (await get('pingedSeq')) || 0, parts = text.split('\n\n').length; if (q >= log.seq - parts) { await set({ pingedSeq: log.seq }); return; } }
  if (SERVER_MODE) { await toServer(text.split('\n\n').filter(p => /^gmail \| /.test(p) && !/\| (СТАРТ|СЧЁТЧИКИ) \|/.test(p))); await set({ pingedSeq: log.seq }); return; }
  await ping(log.seq);
}
// Флажок «есть новое» для облака: коммит одного числа в ветку sborshik-ping репозитория antoshka-maker/proby.
// Текстов переписки там нет, только номер события и время. Токен (fine-grained, только proby, Contents RW) хранится в расширении.
let pingChain = Promise.resolve();
function ping(seq) { pingChain = pingChain.then(() => ping1(seq)).catch(() => {}); return pingChain; } // по одному, без гонок
async function ping1(seq) {
  const token = await get('ghToken'); if (!token) return;
  if (((await get('pingedSeq')) || 0) >= seq) return;
  const R = 'https://api.github.com/repos/antoshka-maker/proby', B = 'sborshik-ping', F = 'sborshik-ping.txt';
  const h = { Authorization: 'Bearer ' + token, Accept: 'application/vnd.github+json', 'Content-Type': 'application/json' };
  try {
    let r = await fetch(`${R}/git/ref/heads/${B}`, { headers: h, cache: 'no-store' });
    if (r.status === 404) { // ветки нет: создать от основной
      const repo = await (await fetch(R, { headers: h })).json();
      const base = await (await fetch(`${R}/git/ref/heads/${repo.default_branch}`, { headers: h })).json();
      await fetch(`${R}/git/refs`, { method: 'POST', headers: h, body: JSON.stringify({ ref: 'refs/heads/' + B, sha: base.object.sha }) });
    }
    for (let a = 0; a < 4; a++) { // 409/422 = sha устарел (кэш или гонка): перечитать и повторить
      r = await fetch(`${R}/contents/${F}?ref=${B}&t=${Date.now()}`, { headers: h, cache: 'no-store' });
      const sha = r.ok ? (await r.json()).sha : undefined;
      const body = { message: 'ping', branch: B, content: btoa(`${seq} ${new Date().toISOString()}\n`), ...(sha ? { sha } : {}) };
      r = await fetch(`${R}/contents/${F}`, { method: 'PUT', headers: h, body: JSON.stringify(body) });
      if (r.ok || (r.status !== 409 && r.status !== 422)) break;
      await new Promise(z => setTimeout(z, 2000 + a * 3000));
    }
    if (r.ok) await set({ pingedSeq: seq });
    await set({ ghStatus: r.ok ? 'ok ' + fmt(new Date().toISOString()) : 'ошибка ' + r.status });
  } catch (e) { await set({ ghStatus: 'нет связи с GitHub' }); }
}
async function pingCatchUp() { if (SERVER_MODE) return; const log = (await get('log')) || { seq: 0 }; if (log.seq > ((await get('pingedSeq')) || 0)) await ping(log.seq); }
async function flush(dirty) {
  const st = (await get('st')) || {};
  if (!dirty && Date.now() - ((await get('fileAt')) || 0) < 3600e3) return; // файл пишем при новом и раз в час (пульс)
  const log = (await get('log')) || { seq: 0, items: [] };
  const head = `Сборщик ${VERSION} | обновлено ${fmt(new Date().toISOString())} МСК | последний проход ${st.lastOk ? fmt(new Date(st.lastOk).toISOString()) : 'нет'} | проходов ${st.n || 0} | частый режим до ${st.activeUntil > Date.now() ? fmt(new Date(st.activeUntil).toISOString()) : 'нет'} | ошибка: ${st.lastErr || 'нет'} | ${await othersHead()} | ${await gemHead()} | github: ${(await get('ghStatus')) || 'нет токена'} | пауза до ${st.pausedUntil > Date.now() ? fmt(new Date(st.pausedUntil).toISOString()) : 'нет'}\n`;
  const body = head + log.items.join('\n\n') + '\n';
  const url = 'data:text/plain;charset=utf-8,' + encodeURIComponent('﻿' + body);
  try {
    if (chrome.downloads.setUiOptions) await chrome.downloads.setUiOptions({ enabled: false }).catch(() => {});
    const id = await chrome.downloads.download({ url, filename: 'claude-sborshik-out/hh-inbox.txt', conflictAction: 'overwrite', saveAs: false });
    setTimeout(() => chrome.downloads.erase({ id }).catch(() => {}), 5000); // не засорять историю загрузок
    await set({ fileAt: Date.now() }); // отдельный ключ: не затирать состояние прохода
  } catch (e) { badge('F', '#c80'); }
  if (chrome.downloads.setUiOptions) setTimeout(() => chrome.downloads.setUiOptions({ enabled: true }).catch(() => {}), 8000);
}
async function selfUpdate() { // распакованное расширение: новые файлы в папке -> перезагрузка
  try { const v = (await (await fetch(chrome.runtime.getURL('ver.txt'), { cache: 'no-store' })).text()).trim();
    if (v && v !== VERSION) chrome.runtime.reload(); } catch (e) {}
}
function badge(t, color) { chrome.action.setBadgeText({ text: t || '' }); if (color) chrome.action.setBadgeBackgroundColor({ color }); }

// --- чаты: один запрос списка, текст только для чатов с новым сообщением работодателя ---
async function passChats(st, out) {
  const j = await hh(CH + 'chats?filterUnread=false&filterHasTextMessage=false');
  const items = (j.chats && j.chats.items) || [], di = j.chatsDisplayInfo || {};
  if (!items.length && !(j.chats && 'found' in j.chats)) throw new Stop('parse', 'чаты: неожиданный ответ');
  const first = !st.chats; st.chats = st.chats || {};
  for (const it of items) {
    const lm = it.lastMessage; if (!lm) continue;
    const seen = st.chats[it.id] || 0;
    if (first || lm.id <= seen) { st.chats[it.id] = Math.max(seen, lm.id); continue; }
    const me = String(it.currentParticipantId);
    const d = di[it.id] || {};
    const head = `${cut(d.subtitle, 60)} «${cut(d.title, 80)}» | чат ${it.id}`;
    const mine = String(lm.participantId) === me;
    if (mine && !seen) { st.chats[it.id] = lm.id; continue; } // наш новый отклик, ничего нового от них
    let msgs = mine ? [] : [lm];
    if (seen) { // забираем все новые сообщения, а не только последнее
      try { const cd = await hh(CH + 'chat_data?chatId=' + it.id);
        const all = (cd.chat && cd.chat.messages && cd.chat.messages.items) || [];
        const nw = all.filter(m => m.id > seen && String(m.participantId) !== me);
        if (nw.length || mine) msgs = nw;
      } catch (e) { if (e.kind === 'auth' || e.kind === 'block') throw e; }
    }
    if (mine && msgs.length) out.push(`hh | ЗАМЕТКА | ${head} | в чате уже есть наш ответ после этих сообщений`);
    if (msgs.length) st.activeUntil = Math.max(st.activeUntil || 0, Date.now() + ACT_HOLD * 60e3);
    for (const m of msgs) {
      const a = m.participantDisplay || {};
      const who = (a.name || 'работодатель') + (a.isBot ? ' (бот)' : '');
      const typ = m.type && m.type !== 'SIMPLE' ? ` [${m.type}]` : '';
      out.push(`hh | ${seen ? 'СООБЩЕНИЕ' : 'НОВЫЙ ЧАТ'} | ${head} | ${fmt(m.creationTime)} | ${who}${typ}: ${cut(m.text, 1500) || '(без текста)'}`);
    }
    st.chats[it.id] = lm.id;
  }
  for (const it of items) { const lm = it.lastMessage; if (!lm || String(lm.participantId) === String(it.currentParticipantId)) continue;
    const d = di[it.id] || {}; unanswered(st, 'hh', String(it.id), lm.id, new Date(lm.creationTime).getTime(), lm.text, `${cut(d.subtitle, 60)} «${cut(d.title, 80)}» | чат ${it.id}`, out); }
  const ids = Object.keys(st.chats); // держим память компактной
  if (ids.length > 300) for (const k of ids.sort((a, b) => st.chats[a] - st.chats[b]).slice(0, ids.length - 300)) delete st.chats[k];
  if (first) out.push(`hh | СТАРТ | сборщик запущен, чатов в базе ${items.length} из ${j.chats.found}`);
}

// --- отклики: счётчики и статусы, раз в ~час ---
async function passNegotiations(st, out) {
  const html = await hh('https://hh.ru/applicant/negotiations', false);
  const m = html.match(/id="HH-Lux-InitialState"[^>]*>([\s\S]*?)<\/template>/);
  if (!m) throw new Stop(/captcha|капч/i.test(html) ? 'auth' : 'parse', /captcha|капч/i.test(html) ? 'капча на странице откликов' : 'отклики: нет HH-Lux-InitialState');
  // в сыром HTML JSON закодирован сущностями (&#34; &#39; &amp; ...), раскодируем целиком
  const dec = x => x.replace(/&#(\d+);/g, (_, d) => String.fromCodePoint(+d)).replace(/&#x([0-9a-f]+);/gi, (_, h) => String.fromCodePoint(parseInt(h, 16)))
    .replace(/&quot;/g, '"').replace(/&apos;/g, "'").replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&amp;/g, '&');
  let S; try { S = JSON.parse(m[1]); } catch (e) {
    try { S = JSON.parse(dec(m[1])); } catch (e2) { throw new Stop('parse', 'отклики: JSON не разобран'); } }
  const tot = (S.applicantNegotiationsCounters || {}).total || {};
  const names = {}; for (const v of ((S.vacanciesShort || {}).vacanciesList || [])) names[v.vacancyId] = `${cut(v.company && v.company.visibleName, 50)} «${cut(v.name, 80)}»`;
  const RU = { RESPONSE: 'отклик', INVITATION: 'приглашение', INTERVIEW: 'собеседование', DISCARD: 'отказ', HIRED: 'выход на работу', OFFER: 'оффер' };
  const first = !st.topics; st.topics = st.topics || {};
  for (const t of ((S.applicantNegotiations || {}).topicList || [])) {
    const old = st.topics[t.id];
    if (!first && old && old !== t.lastState)
      out.push(`hh | СТАТУС | ${names[t.vacancyId] || 'вакансия ' + t.vacancyId} | ${fmt(t.lastModified)} | ${RU[old] || old} → ${RU[t.lastState] || t.lastState} | чат ${t.chatId}`);
    st.topics[t.id] = t.lastState;
  }
  const keys = ['invitation', 'interview', 'discard', 'hired', 'all'];
  if (st.cnt && keys.some(k => (tot[k] || 0) !== (st.cnt[k] || 0)))
    out.push('hh | СЧЁТЧИКИ | ' + keys.map(k => `${k} ${st.cnt[k] || 0}→${tot[k] || 0}`).join(', '));
  st.cnt = Object.fromEntries(keys.map(k => [k, tot[k] || 0]));
}

let running = false;
async function pass(force) {
  if (SERVER_MODE) return; // hh читает сервер
  if (running) return; running = true;
  try { await pass2(force); } finally { running = false; }
}
async function pass2(force) {
  const st = (await get('st')) || {};
  const now = Date.now();
  if (!force && (now < (st.nextAt || 0) || !active())) return;
  if (!force && now < (st.pausedUntil || 0)) return;
  const act = () => Date.now() < (st.activeUntil || 0);
  st.nextAt = now + (act() ? rnd(ACT_MIN, ACT_MAX) : rnd(MIN_GAP, MAX_GAP));
  const out = [];
  try {
    await passChats(st, out);
    st.n = (st.n || 0) + 1;
    if (force || (!act() && now - (st.negAt || 0) > NEG_EVERY)) { await passNegotiations(st, out); st.negAt = now; } // в переписке только список чатов
    if (act()) st.nextAt = Date.now() + rnd(ACT_MIN, ACT_MAX);
    st.netErr = 0; st.lastOk = now; st.alerted = null; st.lastErr = null;
    badge(null);
  } catch (e) {
    if (!(e instanceof Stop)) e = new Stop('parse', String(e && e.message || e));
    st.lastErr = `${fmt(new Date().toISOString())} ${e.kind}: ${e.message}`;
    if (e.kind === 'auth' || e.kind === 'block') {
      st.pausedUntil = now + PAUSE_MS;
      out.push(`hh | НУЖЕН АНТОН | ${e.message}. Сборщик молчит 3 часа. Зайди на hh.ru в Chrome, реши капчу или войди`);
      badge('!', '#d00');
    } else if (e.kind === 'net') {
      st.netErr = (st.netErr || 0) + 1;
      if (st.netErr === 3) out.push(`hh | НЕТ СЕТИ | 3 прохода подряд не достучался до hh: ${e.message}`);
    } else if (st.alerted !== e.kind + e.message) {
      st.alerted = e.kind + e.message; out.push(`hh | ОШИБКА | ${e.kind}: ${e.message}`); badge('?', '#c80');
    }
  }
  await set({ st });
  if (out.length) await tg(out.join('\n\n'));
}

importScripts('others.js');
importScripts('cookies.js');
importScripts('gemini.js');

chrome.runtime.onInstalled.addListener(async () => {
  chrome.alarms.create('tick', { periodInMinutes: 1 });
  const q = (await get('outbox')) || []; // то, что не ушло в Telegram в версии 1.0
  if (q.length) { await set({ outbox: [] }); await tg(q.join('\n\n')); }
  try { // уже открытая страница нового токена GitHub: забрать токен без перезагрузки страницы
    const tabs = await chrome.tabs.query({ url: 'https://github.com/settings/personal-access-tokens*' });
    for (const t of tabs) chrome.scripting.executeScript({ target: { tabId: t.id }, files: ['gh-token.js'] }).catch(() => {});
  } catch (e) {}
  await pushCookies(true); await pass(true); await others(true); await flush(true); // после установки/обновления сразу свежая шапка
});
chrome.runtime.onStartup.addListener(() => chrome.alarms.create('tick', { periodInMinutes: 1 }));
chrome.alarms.onAlarm.addListener(a => { if (a.name === 'tick') { selfUpdate(); flush(false); pass(false); others(false); pingCatchUp(); gemini(); pushCookies(false); } });
chrome.runtime.onMessage.addListener((m, _, reply) => { // из окошка по клику на значок
  if (m === 'now') pushCookies(true).then(() => pass(true)).then(() => others(true)).then(() => flush(true)).then(() => reply('ok'));
  if (m === 'ping') get('log').then(l => ping((l && l.seq) || 0)).then(() => get('ghStatus')).then(reply);
  return true;
});
