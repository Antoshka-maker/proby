// Kwork и FL.ru: ТОЛЬКО ЧТЕНИЕ списков диалогов, раз в 3-5 минут днём. Ничего не отправляет.
// Новое = id последнего сообщения больше виденного и автор не мы (флаг «прочитано» сайта не используется).
const OTHER_MIN = 3, OTHER_MAX = 5, OTHER_CAP = 500;
const SITES = {
  kwork: { name: 'Kwork', fn: passKwork },
  fl: { name: 'FL.ru', fn: passFl },
  gmail: { name: 'Gmail', fn: passGmail },
};
async function web(site, url, json) {
  const today = msk().toISOString().slice(0, 10);
  let c = (await get('cnt_' + site)) || { day: today, n: 0 };
  if (c.day !== today) c = { day: today, n: 0 };
  if (c.n >= OTHER_CAP) throw new Stop('cap', 'дневной лимит запросов');
  c.n++; await set({ ['cnt_' + site]: c });
  let r;
  try { r = await fetch(url, { credentials: 'include', cache: 'no-store', headers: json ? { 'X-Requested-With': 'XMLHttpRequest', Accept: 'application/json' } : {} }); }
  catch (e) { throw new Stop('net', 'нет сети: ' + e.message); }
  if (/login|signin|auth|captcha/i.test(new URL(r.url).pathname) || r.status === 401) throw new Stop('auth', 'выход из аккаунта или капча');
  if (r.status === 403 || r.status === 429) throw new Stop('block', 'сайт ответил ' + r.status);
  if (!r.ok) throw new Stop('http', 'сайт ответил ' + r.status);
  const t = await r.text();
  if (!json) return t;
  try { return JSON.parse(t); } catch (e) { throw new Stop(/captcha|login|войти/i.test(t) ? 'auth' : 'parse', 'не JSON от ' + new URL(url).pathname); }
}
function jsonAfter(h, key) { // вырезать JSON-значение после «key =» с учётом строк и скобок
  const k = h.indexOf(key); if (k < 0) return null;
  let i = h.indexOf('=', k) + 1; while (/\s/.test(h[i])) i++;
  const open = h[i], close = open === '[' ? ']' : '}'; let d = 0, j = i, inS = false, esc = false;
  for (; j < h.length; j++) { const ch = h[j];
    if (inS) { if (esc) esc = false; else if (ch === '\\') esc = true; else if (ch === '"') inS = false; continue; }
    if (ch === '"') inS = true; else if (ch === open) d++; else if (ch === close) { d--; if (!d) break; } }
  return JSON.parse(h.slice(i, j + 1));
}
const when = ms => fmt(new Date(ms).toISOString());
// Сторож ответов: входящее, на которое через 10 минут в чате нет нашего ответа -> одно событие «НЕ ОТВЕЧЕНО» (днём 08-24 МСК).
const UNANS_MIN = 10, UNANS_MAX_H = 6;
const NO_REPLY_NEEDED = /не готовы|к сожалению|отказ|не можем пригласить|общение завершено|желаем (вам )?удачи|успехов в (дальнейш|поиск)|всё зафиксировал|вс[её] записал|передал ваши ответы|ответы уже у|закрыли|вакансия (уже )?(закрыта|не актуальна)|спасибо за работу/i;
function unanswered(s, site, key, msgId, timeMs, text, head, out) {
  s.unans = s.unans || {};
  const age = Date.now() - timeMs, h = msk().getUTCHours();
  if (h < 8 || !timeMs || age < UNANS_MIN * 60e3 || age > UNANS_MAX_H * 3600e3) return;
  if (s.unans[key] === msgId || NO_REPLY_NEEDED.test(cut(text, 3000))) return;
  s.unans[key] = msgId;
  const ks = Object.keys(s.unans); if (ks.length > 200) delete s.unans[ks[0]];
  out.push(`${site} | НЕ ОТВЕЧЕНО | ${head} | входящее с ${fmt(new Date(timeMs).toISOString())}, нашего ответа нет ${Math.round(age / 60e3)} мин | ${cut(text, 200)}`);
}


async function passKwork(s, out) {
  const h = await web('kwork', 'https://kwork.ru/inbox', false);
  let list; try { list = jsonAfter(h, 'chatList'); } catch (e) { list = null; }
  if (!list) throw new Stop(/captcha|recaptcha.*challenge/i.test(h) && !/chatList/.test(h) ? 'auth' : 'parse', 'Kwork: нет списка диалогов (chatList)');
  list = Array.isArray(list) ? list : Object.values(list);
  const first = !s.seen; s.seen = s.seen || {};
  for (const d of list) {
    const lm = d.lastMessage || d; const mid = +(lm.MID || d.MID || 0); const key = d.username || d.USERID;
    const seen = s.seen[key] || 0;
    if (first || mid <= seen) { s.seen[key] = Math.max(seen, mid); continue; }
    s.seen[key] = mid;
    if (String(lm.MSGFROM || d.MSGFROM) === String(d.member_id)) continue; // последнее сообщение наше
    out.push(`kwork | СООБЩЕНИЕ | ${d.username} | ${when((lm.time || d.time) * 1000)} | kwork.ru/inbox/${d.username} | ${cut(lm.message || d.message, 1500)}`);
  }
  for (const d of list) { const lm = d.lastMessage || d;
    if (String(lm.MSGFROM || d.MSGFROM) !== String(d.member_id)) unanswered(s, 'kwork', d.username, +(lm.MID || d.MID || 0), (lm.time || d.time) * 1000, lm.message || d.message, `${d.username} | kwork.ru/inbox/${d.username}`, out); }
  if (first) out.push(`kwork | СТАРТ | диалогов в базе ${list.length}`);
}

async function passFl(s, out) {
  const first = !s.seen; s.seen = s.seen || {};
  const feeds = [
    ['offer', 'https://www.fl.ru/projects/offers/?limit=20&dialogues=1&deleted=1&sort=lastMessage&offset=0', 'offer_id'],
    ['order', 'https://www.fl.ru/api/orders/?limit=20&offset=0&sort=lastMessage', 'order_id'],
  ];
  let total = 0;
  for (const [kind, url, link] of feeds) {
    const j = await web('fl', url, true);
    const items = j.items || []; const msgs = j.messages || []; total += items.length;
    if (!Array.isArray(items)) throw new Stop('parse', 'FL: неожиданный ответ ' + kind);
    const byId = {}; for (const it of items) byId[it.id] = it;
    const projects = {}; for (const p of (j.projects || [])) projects[p.id] = p;
    const lastBy = {};
    for (const m of msgs) { const it = byId[m[link]]; if (it && (!lastBy[it.id] || m.id > lastBy[it.id].id)) lastBy[it.id] = m; }
    for (const [iid, m] of Object.entries(lastBy)) { const it = byId[iid];
      const me = kind === 'offer' ? (it.author && it.author.id) : ((it.freelancers && it.freelancers[0] && it.freelancers[0].id));
      if (String(m.from_id) !== String(me)) unanswered(s, 'fl', kind + iid, m.id, new Date(m.time).getTime(), m.text, `«${cut(it.title || (projects[it.project_id] || {}).title || 'проект ' + it.project_id, 80)}» | ${kind === 'order' ? 'www.fl.ru/messages/orders' : 'www.fl.ru/messages/'}`, out); }
    for (const m of msgs) {
      const it = byId[m[link]]; if (!it) continue;
      const me = kind === 'offer' ? (it.author && it.author.id) : ((it.freelancers && it.freelancers[0] && it.freelancers[0].id));
      const key = kind + it.id; const seen = s.seen[key] || 0;
      if (first || m.id <= seen) { s.seen[key] = Math.max(seen, m.id); continue; }
      s.seen[key] = m.id;
      if (String(m.from_id) === String(me)) continue;
      const p = projects[it.project_id] || {}; const who = kind === 'order' ? (it.author && (it.author.username || it.author.full_name)) : (p.author && (p.author.username || (p.author.profile_url || '').split('/users/')[1] || '').replace('/', ''));
      const title = it.title || p.title || ('проект ' + it.project_id);
      const href = kind === 'order' ? 'www.fl.ru/messages/orders' : 'www.fl.ru/messages/';
      out.push(`fl | ${kind === 'order' ? 'СДЕЛКА' : 'СООБЩЕНИЕ'} | ${cut(who || 'заказчик', 40)} «${cut(title, 80)}» | ${when(m.time)} | ${href} | ${cut(m.text, 1500) || (m.files && m.files.length ? '[файл]' : '(без текста)')}`);
    }
  }
  if (first) out.push(`fl | СТАРТ | диалогов и сделок в базе ${total}`);
}

// Gmail xalexander4329: Atom-лента непрочитанных входящих (только чтение, письма не помечаются прочитанными).
const MY_MAIL = 'xalexander4329@gmail.com';
const xdec = t => (t || '').replace(/<!\[CDATA\[([\s\S]*?)\]\]>/g, '$1').replace(/&#(\d+);/g, (_, n) => String.fromCharCode(+n)).replace(/&#x([0-9a-f]+);/gi, (_, n) => String.fromCharCode(parseInt(n, 16)))
  .replace(/&quot;/g, '"').replace(/&apos;/g, "'").replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&nbsp;/g, ' ').replace(/&amp;/g, '&');
const tagv = (x, t) => { const m = x.match(new RegExp('<' + t + '[^>]*>([\\s\\S]*?)</' + t + '>')); return m ? xdec(m[1]).trim() : ''; };
function mailNoise(from, subj, sum) {
  if (/ваш код|код подтвержд|код для|verification code|one-time code/i.test(subj + ' ' + (sum || ''))) return true; // одноразовые коды не выносим из почты
  if (/[@.](google\.com|proton\.me|protonmail\.\w+|x\.ai|grok\.com|youtube\.com|github\.com)>?\s*$/i.test(from)) return true;
  if (/kwork/i.test(from) && !/сообщени|заказ/i.test(subj)) return true;   // новости Kwork
  if (/kwork/i.test(from) && /Новое сообщение на Kwork/i.test(subj)) return true; // уже ловит модуль kwork
  if (/free-lance|fl\.ru/i.test(from) && (/вход|код|подтвер[дж]/i.test(subj) || /сообщение в сделке/i.test(subj))) return true; // сделки ловит модуль fl
  if (/habr/i.test(from) && /аккаунт|вход|код|подтвер[дж]/i.test(subj)) return true;
  if (from.toLowerCase() === MY_MAIL && /^\[/.test(subj)) return true;      // наши дубли Антону
  return false;
}
async function passGmail(s, out) {
  let x = null, u = s.u;
  for (const i of (u === undefined ? [0, 1, 2, 3, 4] : [u])) {
    const t = await web('gmail', `https://mail.google.com/mail/u/${i}/feed/atom`, false);
    if (t.toLowerCase().includes(MY_MAIL)) { x = t; s.u = i; break; }
  }
  if (!x) { delete s.u; throw new Stop('parse', 'в Chrome нет входа в ' + MY_MAIL + ' или лента не открылась'); }
  const entries = x.split('<entry>').slice(1);
  const first = !s.seen; const seen = new Set(s.seen || []);
  for (const e of entries.reverse()) {
    const id = tagv(e, 'id'); if (!id || seen.has(id)) continue; seen.add(id);
    if (first) continue;
    const subj = tagv(e, 'title'), from = tagv(e, 'email'), name = tagv(e, 'name');
    if (mailNoise(from, subj, tagv(e, 'summary'))) continue;
    const ts = tagv(e, 'issued') || tagv(e, 'modified');
    out.push(`gmail | ПИСЬМО | ${cut(name || from, 60)} <${from}> | ${ts ? fmt(new Date(ts).toISOString()) : ''} | «${cut(subj, 150)}» | ${cut(tagv(e, 'summary'), 400)} (полный текст: Gmail-коннектор)`);
  }
  s.seen = [...seen].slice(-300);
  if (first) out.push(`gmail | СТАРТ | непрочитанных в ленте ${entries.length}`);
}

let othersRunning = false;
async function others(force) {
  if (othersRunning) return; othersRunning = true;
  const out = [];
  try {
    const all = (await get('st2')) || {}; const now = Date.now();
    for (const [id, S] of Object.entries(SITES)) {
      if (SERVER_MODE && id !== 'gmail') continue; // Kwork и FL.ru читает сервер
      const s = all[id] = all[id] || {};
      if (!force && (now < (s.nextAt || 0) || !active() || now < (s.pausedUntil || 0))) continue;
      s.nextAt = now + rnd(OTHER_MIN, OTHER_MAX);
      try { await S.fn(s, out); s.lastOk = now; s.lastErr = null; s.alerted = null; s.netErr = 0; }
      catch (e) {
        if (!(e instanceof Stop)) e = new Stop('parse', String(e && e.message || e));
        s.lastErr = `${fmt(new Date().toISOString())} ${e.kind}: ${e.message}`;
        if (e.kind === 'auth' || e.kind === 'block') { s.pausedUntil = now + PAUSE_MS; out.push(`${id} | НУЖЕН АНТОН | ${S.name}: ${e.message}. Молчу 3 часа. Зайди на сайт в Chrome, реши капчу или войди`); badge('!', '#d00'); }
        else if (e.kind === 'net') { s.netErr = (s.netErr || 0) + 1; if (s.netErr === 3) out.push(`${id} | НЕТ СЕТИ | ${e.message}`); }
        else if (s.alerted !== e.kind + e.message) { s.alerted = e.kind + e.message; out.push(`${id} | ОШИБКА | ${e.kind}: ${e.message}`); }
      }
    }
    await set({ st2: all });
  } finally { othersRunning = false; }
  if (out.length) await tg(out.join('\n\n'));
}
async function othersHead() {
  const all = (await get('st2')) || {};
  return Object.entries(SITES).map(([id, S]) => { const s = all[id] || {};
    return `${S.name}: ${s.lastOk ? fmt(new Date(s.lastOk).toISOString()) : 'нет'}${s.lastErr ? ' (ошибка ' + s.lastErr + ')' : ''}${s.pausedUntil > Date.now() ? ' пауза' : ''}`; }).join(', ');
}
