#!/usr/bin/env python3
"""Сборщик входящих на сервере Антона: ТОЛЬКО ЧТЕНИЕ hh, Kwork, FL.ru.

- Ничего не отправляет на сайты, не логинится, капчу не трогает.
- Куки получает от расширения Chrome «Сборщик входящих» (зашифровано AES-GCM общим ключом),
  дальше сам их обновляет по Set-Cookie. Нет кук или сайт выкинул — событие «НУЖЕН АНТОН».
- Новые события пишет в /var/lib/sborshik/inbox.txt и будит облачного Claude комментарием в PR #6
  репозитория antoshka-maker/proby. Тексты в комментарии зашифрованы тем же ключом (репозиторий публичный).
- Telegram с сервера заблокирован: раз в 5 минут днём запускает на GitHub проверку tg-watch.
- Только стандартная библиотека + python3-cryptography. Память ограничена systemd (MemoryMax).
"""
import base64, datetime as dt, gzip, html, json, os, random, re, sys, threading, time, traceback, uuid
import urllib.request, urllib.error, urllib.parse
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives import hashes, serialization

VERSION = '1.11'
ETC = os.environ.get('SB_ETC', '/etc/sborshik')
VAR = os.environ.get('SB_VAR', '/var/lib/sborshik')
CFG = json.load(open(os.path.join(ETC, 'config.json')))
KEY = base64.b64decode(open(os.path.join(ETC, 'klyuch.txt')).read().strip())
GH_TOKEN = CFG['gh_token']
REPO = CFG.get('repo', 'antoshka-maker/proby')
PR = int(CFG.get('pr', 6))
LISTEN = CFG.get('listen', ['0.0.0.0', 8787])
UA_DEFAULT = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'

STATE_F = os.path.join(VAR, 'state.json')
COOK_F = os.path.join(VAR, 'cookies.json')
INBOX_F = os.path.join(VAR, 'inbox.txt')
LOG_F = os.path.join(VAR, 'log.txt')
PRIV_F = os.path.join(VAR, 'priv.pem')          # закрытый ключ сервера: только он расшифрует куки из GitHub
KOD_D = os.path.join(VAR, 'kod')                # сюда сервер сам кладёт свою новую версию (zapusk.py запускает её)
BOX = os.environ.get('SB_BOX', 'sborshik-kuki')                          # ветка-почтовый ящик: kuki.txt и pochta.txt от расширения, pub.txt от сервера
CODE_BRANCH = 'claude/project-thread-zhjtys'

MSK = dt.timezone(dt.timedelta(hours=3))
PAUSE = 3 * 3600
CAP = {'hh': 900, 'kwork': 500, 'fl': 500}
UNANS_MIN, UNANS_MAX_H = 10, 6
NO_REPLY_NEEDED = re.compile(r'не готовы|к сожалению|отказ|не можем пригласить|общение завершено|желаем (вам )?удачи|успехов в (дальнейш|поиск)|всё зафиксировал|вс[её] записал|передал ваши ответы|ответы уже у|закрыли|вакансия (уже )?(закрыта|не актуальна)|спасибо за работу', re.I)
SITE_DOMAINS = {'hh': ['hh.ru'], 'kwork': ['kwork.ru'], 'fl': ['fl.ru']}
SITE_NAME = {'hh': 'hh', 'kwork': 'Kwork', 'fl': 'FL.ru'}

lock = threading.RLock()


def log(msg):
    line = f'{dt.datetime.now(MSK):%d.%m %H:%M:%S} {msg}'
    print(line, flush=True)
    try:
        with open(LOG_F, 'a') as f: f.write(line + '\n')
        if os.path.getsize(LOG_F) > 2_000_000:
            os.replace(LOG_F, LOG_F + '.1')
    except Exception: pass


def load(path, default):
    try:
        with open(path) as f: return json.load(f)
    except Exception: return default


def save(path, obj):
    tmp = path + '.tmp'
    with open(tmp, 'w') as f: json.dump(obj, f, ensure_ascii=False)
    os.chmod(tmp, 0o600); os.replace(tmp, path)


def now(): return time.time()
def msk(): return dt.datetime.now(MSK)
def fmt_ts(ts): return dt.datetime.fromtimestamp(ts, MSK).strftime('%d.%m %H:%M')
def fmt_iso(iso):
    try: return fmt_ts(dt.datetime.fromisoformat(iso.replace('Z', '+00:00')).timestamp())
    except Exception: return str(iso)[:16]
def iso_ts(iso):
    try: return dt.datetime.fromisoformat(str(iso).replace('Z', '+00:00')).timestamp()
    except Exception: return 0
def cut(s, n): return re.sub(r'\s+', ' ', str(s or '')).strip()[:n]
def active():
    m = msk(); return m.hour >= 8 or (m.hour == 0 and m.minute < 30)
def rnd(a, b): return random.uniform(a, b) * 60


def enc(obj):
    n = os.urandom(12)
    return base64.b64encode(n + AESGCM(KEY).encrypt(n, json.dumps(obj, ensure_ascii=False).encode(), None)).decode()


def dec(b64):
    raw = base64.b64decode(b64)
    return json.loads(AESGCM(KEY).decrypt(raw[:12], raw[12:], None))


# ---------- ящик в GitHub: расширение шифрует открытым ключом сервера (ECDH P-256 + HKDF-SHA256 + AES-GCM) ----------
def priv_key():
    if not os.path.exists(PRIV_F):
        k = ec.generate_private_key(ec.SECP256R1())
        fd = os.open(PRIV_F, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'wb') as f:
            f.write(k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        log('создан новый ключ сервера')
    return serialization.load_pem_private_key(open(PRIV_F, 'rb').read(), None)


def pub_b64():
    return base64.b64encode(priv_key().public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)).decode()


def unseal(b64):
    raw = base64.b64decode(b64)
    epk = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), raw[:65])
    shared = priv_key().exchange(ec.ECDH(), epk)
    k = HKDF(algorithm=hashes.SHA256(), length=32, salt=b'', info=b'sborshik-v1').derive(shared)
    return json.loads(AESGCM(k).decrypt(raw[65:77], raw[77:], None))


class Stop(Exception):
    def __init__(self, kind, msg): super().__init__(msg); self.kind = kind


# ---------- куки ----------
COOK = load(COOK_F, {})   # {site: {'ts': .., 'ua': .., 'list': [{name, value, domain, path, exp}]}}


def cookie_header(site, host):
    c = COOK.get(site) or {}
    out = {}
    t = now()
    for k in c.get('list', []):
        d = k.get('domain', '').lstrip('.')
        if not (host == d or host.endswith('.' + d)): continue
        if k.get('exp') and k['exp'] < t: continue
        out[k['name']] = k['value']
    return '; '.join(f'{a}={b}' for a, b in out.items())


def merge_set_cookie(site, host, headers):
    sc = headers.get_all('Set-Cookie') or []
    if not sc: return
    c = COOK.setdefault(site, {'ts': 0, 'list': []})
    for h in sc:
        try:
            jar = SimpleCookie(); jar.load(h)
        except Exception: continue
        for name, m in jar.items():
            dom = m['domain'] or host
            exp = None
            if m['max-age']:
                try: exp = now() + int(m['max-age'])
                except ValueError: pass
            elif m['expires']:
                try: exp = dt.datetime.strptime(m['expires'], '%a, %d %b %Y %H:%M:%S GMT').replace(tzinfo=dt.timezone.utc).timestamp()
                except ValueError: pass
            lst = [k for k in c['list'] if not (k['name'] == name and k.get('domain', '').lstrip('.') == dom.lstrip('.'))]
            if exp is None or exp > now():
                lst.append({'name': name, 'value': m.value, 'domain': dom, 'path': m['path'] or '/', 'exp': exp})
            c['list'] = lst
    with lock: save(COOK_F, COOK)


# ---------- HTTP к сайтам ----------
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k): return None
OPENER = urllib.request.build_opener(NoRedirect)


def web(site, url, kind='json', st=None, extra=None, data=None):
    st = st if st is not None else {}
    today = msk().strftime('%Y-%m-%d')
    c = st.get('cnt') or {}
    if c.get('day') != today: c = {'day': today, 'n': 0}
    if c['n'] >= CAP[site]: raise Stop('cap', 'дневной лимит запросов')
    c['n'] += 1; st['cnt'] = c
    if not (COOK.get(site) or {}).get('list'): raise Stop('nocookie', 'нет кук: откройте Chrome с расширением, оно передаст их серверу')
    ua = (COOK.get(site) or {}).get('ua') or UA_DEFAULT
    for hop in range(5):
        host = urllib.parse.urlsplit(url).hostname
        h = {'User-Agent': ua, 'Accept-Language': 'ru-RU,ru;q=0.9,en;q=0.8', 'Accept-Encoding': 'gzip',
             'Cookie': cookie_header(site, host)}
        if kind == 'json': h.update({'Accept': 'application/json', 'X-Requested-With': 'XMLHttpRequest'})
        else: h['Accept'] = 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8'
        if extra: h.update(extra)
        req = urllib.request.Request(url, headers=h, data=data if hop == 0 else None)  # 1.5: data = POST (отправка)
        try:
            r = OPENER.open(req, timeout=25); code = r.status
        except urllib.error.HTTPError as e:
            r = e; code = e.code
        except Exception as e:
            raise Stop('net', 'нет сети: ' + cut(e, 120))
        merge_set_cookie(site, host, r.headers)
        if code in (301, 302, 303, 307, 308):
            loc = urllib.parse.urljoin(url, r.headers.get('Location', ''))
            if re.search(r'login|signin|/auth|captcha', urllib.parse.urlsplit(loc).path + urllib.parse.urlsplit(loc).query, re.I):
                raise Stop('auth', 'сайт отправил на вход или капчу')
            url = loc; continue
        body = r.read()
        if r.headers.get('Content-Encoding') == 'gzip': body = gzip.decompress(body)
        t = body.decode('utf-8', 'replace')
        if code == 401: raise Stop('auth', 'выход из аккаунта (401)')
        tail = (' ' + cut(re.sub(r'\s+', ' ', t), 160)) if data and code >= 400 else ''  # 1.6: при отправке видно, что ответил сайт
        if code in (403, 429): raise Stop('block', f'сайт ответил {code}{tail}')
        if code >= 400: raise Stop('http', f'сайт ответил {code}{tail}')
        if kind != 'json': return t
        try: return json.loads(t)
        except Exception:
            raise Stop('auth' if re.search(r'captcha|login|войти', t, re.I) else 'parse', 'не JSON от ' + urllib.parse.urlsplit(url).path)
    raise Stop('http', 'слишком много перенаправлений')


def unanswered(s, site, key, msg_id, ts, text, head, out):
    s.setdefault('unans', {})
    age = now() - ts
    if msk().hour < 8 or not ts or age < UNANS_MIN * 60 or age > UNANS_MAX_H * 3600: return
    if s['unans'].get(key) == msg_id or NO_REPLY_NEEDED.search(cut(text, 3000)): return
    s['unans'][key] = msg_id
    if len(s['unans']) > 200: s['unans'].pop(next(iter(s['unans'])))
    out.append(f'{site} | НЕ ОТВЕЧЕНО | {head} | входящее с {fmt_ts(ts)}, нашего ответа нет {round(age / 60)} мин | {cut(text, 200)}')


# ---------- hh ----------
CH = 'https://chatik.hh.ru/chatik/api/'
HH_EXTRA = {'Referer': 'https://hh.ru/', 'Origin': 'https://hh.ru'}


def hh_chats(s, out):
    j = web('hh', CH + 'chats?filterUnread=false&filterHasTextMessage=false', 'json', s, HH_EXTRA)
    items = (j.get('chats') or {}).get('items') or []
    di = j.get('chatsDisplayInfo') or {}
    if not items and 'found' not in (j.get('chats') or {}): raise Stop('parse', 'чаты: неожиданный ответ')
    first = 'chats' not in s; s.setdefault('chats', {})
    act = False
    for it in items:
        lm = it.get('lastMessage')
        if not lm: continue
        cid = str(it['id']); seen = s['chats'].get(cid, 0)
        if first or lm['id'] <= seen:
            s['chats'][cid] = max(seen, lm['id']); continue
        me = str(it.get('currentParticipantId'))
        d = di.get(cid) or di.get(it['id']) or {}
        head = f"{cut(d.get('subtitle'), 60)} «{cut(d.get('title'), 80)}» | чат {cid}"
        mine = str(lm.get('participantId')) == me
        # 1.4: всегда читаем новые сообщения чата целиком, чтобы наше сообщение не терялось,
        # если после него сразу ответил бот работодателя (чат ITS BEAUTY 04.12)
        allm = None
        try:
            cd = web('hh', CH + 'chat_data?chatId=' + cid, 'json', s, HH_EXTRA)
            allm = (((cd.get('chat') or {}).get('messages') or {}).get('items')) or None
        except Stop as e:
            if e.kind in ('auth', 'block'): raise
        blk = hh_write_block(cd) if allm else ''
        if blk: head += f' | ОТВЕТИТЬ В ЧАТ НЕЛЬЗЯ: {blk}'
        nw = [m for m in (allm or [lm]) if m['id'] > seen]
        nw.sort(key=lambda m: m['id'])
        if not seen: nw = nw[-10:]
        if not any(m['id'] == lm['id'] for m in nw): nw.append(lm)
        msgs = []
        for m in nw:
            if str(m.get('participantId')) == me:
                out.append(f"hh | НАШ ОТВЕТ | {head} | {fmt_iso(m.get('creationTime'))} | {cut(m.get('text'), 1000) or '(без текста)'}")
            else: msgs.append(m)
        if mine and msgs: out.append(f'hh | ЗАМЕТКА | {head} | в чате уже есть наш ответ после этих сообщений')
        if msgs: act = True
        for m in msgs:
            a = m.get('participantDisplay') or {}
            who = (a.get('name') or 'работодатель') + (' (бот)' if a.get('isBot') else '')
            typ = f" [{m['type']}]" if m.get('type') and m['type'] != 'SIMPLE' else ''
            out.append(f"hh | {'СООБЩЕНИЕ' if seen else 'НОВЫЙ ЧАТ'} | {head} | {fmt_iso(m.get('creationTime'))} | {who}{typ}: {cut(m.get('text'), 1500) or '(без текста)'}")
        s['chats'][cid] = lm['id']
    for it in items:
        lm = it.get('lastMessage')
        if not lm or str(lm.get('participantId')) == str(it.get('currentParticipantId')): continue
        d = di.get(str(it['id'])) or {}
        unanswered(s, 'hh', str(it['id']), lm['id'], iso_ts(lm.get('creationTime')), lm.get('text'),
                   f"{cut(d.get('subtitle'), 60)} «{cut(d.get('title'), 80)}» | чат {it['id']}", out)
    if len(s['chats']) > 300:
        for k in sorted(s['chats'], key=s['chats'].get)[:len(s['chats']) - 300]: del s['chats'][k]
    if first: out.append(f"hh | СТАРТ | сервер: чатов в базе {len(items)} из {(j.get('chats') or {}).get('found')}")
    return act


def hh_negotiations(s, out):
    t = web('hh', 'https://hh.ru/applicant/negotiations', 'html', s)
    m = re.search(r'id="HH-Lux-InitialState"[^>]*>([\s\S]*?)</template>', t)
    if not m:
        cap = re.search(r'captcha|капч', t, re.I)
        raise Stop('auth' if cap else 'parse', 'капча на странице откликов' if cap else 'отклики: нет HH-Lux-InitialState')
    raw = m.group(1)
    try: S = json.loads(raw)
    except Exception:
        try: S = json.loads(html.unescape(raw))
        except Exception: raise Stop('parse', 'отклики: JSON не разобран')
    tot = (S.get('applicantNegotiationsCounters') or {}).get('total') or {}
    names = {}
    for v in ((S.get('vacanciesShort') or {}).get('vacanciesList') or []):
        names[v.get('vacancyId')] = f"{cut((v.get('company') or {}).get('visibleName'), 50)} «{cut(v.get('name'), 80)}»"
    RU = {'RESPONSE': 'отклик', 'INVITATION': 'приглашение', 'INTERVIEW': 'собеседование', 'DISCARD': 'отказ', 'HIRED': 'выход на работу', 'OFFER': 'оффер'}
    first = 'topics' not in s; s.setdefault('topics', {})
    for tp in ((S.get('applicantNegotiations') or {}).get('topicList') or []):
        tid = str(tp.get('id')); old = s['topics'].get(tid); new = tp.get('lastState')
        if not first and old and old != new:
            out.append(f"hh | СТАТУС | {names.get(tp.get('vacancyId'), 'вакансия ' + str(tp.get('vacancyId')))} | {fmt_iso(tp.get('lastModified'))} | {RU.get(old, old)} → {RU.get(new, new)} | чат {tp.get('chatId')}")
        s['topics'][tid] = new
    keys = ['invitation', 'interview', 'discard', 'hired', 'all']
    if s.get('cnt_neg') and any((tot.get(k) or 0) != (s['cnt_neg'].get(k) or 0) for k in keys):
        out.append('hh | СЧЁТЧИКИ | ' + ', '.join(f"{k} {s['cnt_neg'].get(k) or 0}→{tot.get(k) or 0}" for k in keys))
    s['cnt_neg'] = {k: tot.get(k) or 0 for k in keys}


def pass_hh(s, out):
    t = now()
    act = hh_chats(s, out)
    if act: s['activeUntil'] = t + 45 * 60
    in_talk = t < s.get('activeUntil', 0)
    if not in_talk and t - s.get('negAt', 0) > 30 * 60:
        hh_negotiations(s, out); s['negAt'] = t
    s['nextAt'] = t + (rnd(2, 4) if in_talk else rnd(1, 2.2))


# ---------- Kwork ----------
def json_after(h, key):
    k = h.find(key)
    if k < 0: return None
    i = h.find('=', k) + 1
    while h[i].isspace(): i += 1
    op = h[i]; cl = ']' if op == '[' else '}'
    d = 0; ins = esc = False; j = i
    while j < len(h):
        ch = h[j]
        if ins:
            if esc: esc = False
            elif ch == '\\': esc = True
            elif ch == '"': ins = False
        elif ch == '"': ins = True
        elif ch == op: d += 1
        elif ch == cl:
            d -= 1
            if not d: break
        j += 1
    return json.loads(h[i:j + 1])


def pass_kwork(s, out):
    h = web('kwork', 'https://kwork.ru/inbox', 'html', s)
    try: lst = json_after(h, 'chatList')
    except Exception: lst = None
    if lst is None:
        raise Stop('auth' if re.search(r'captcha|recaptcha.*challenge', h, re.I) else 'parse', 'Kwork: нет списка диалогов (chatList)')
    lst = lst if isinstance(lst, list) else list(lst.values())
    first = 'seen' not in s; s.setdefault('seen', {})
    for d in lst:
        lm = d.get('lastMessage') or d
        mid = int(lm.get('MID') or d.get('MID') or 0); key = str(d.get('username') or d.get('USERID'))
        seen = s['seen'].get(key, 0)
        if first or mid <= seen:
            s['seen'][key] = max(seen, mid); continue
        s['seen'][key] = mid
        ours = str(lm.get('MSGFROM') or d.get('MSGFROM')) == str(d.get('member_id'))
        out.append(f"kwork | {'НАШ ОТВЕТ' if ours else 'СООБЩЕНИЕ'} | {d.get('username')} | {fmt_ts(int(lm.get('time') or d.get('time') or 0))} | kwork.ru/inbox/{d.get('username')} | {cut(lm.get('message') or d.get('message'), 1500)}")
    for d in lst:
        lm = d.get('lastMessage') or d
        if str(lm.get('MSGFROM') or d.get('MSGFROM')) != str(d.get('member_id')):
            unanswered(s, 'kwork', str(d.get('username')), int(lm.get('MID') or d.get('MID') or 0), int(lm.get('time') or d.get('time') or 0),
                       lm.get('message') or d.get('message'), f"{d.get('username')} | kwork.ru/inbox/{d.get('username')}", out)
    if first: out.append(f'kwork | СТАРТ | сервер: диалогов в базе {len(lst)}')
    s['nextAt'] = now() + rnd(3, 5)


# ---------- FL.ru ----------
def fl_ts(tm):
    if isinstance(tm, str): return iso_ts(tm)
    tm = tm or 0
    return tm / 1000 if tm > 1e11 else tm


def pass_fl(s, out):
    first = 'seen' not in s; s.setdefault('seen', {})
    feeds = [('offer', 'https://www.fl.ru/projects/offers/?limit=20&dialogues=1&deleted=1&sort=lastMessage&offset=0', 'offer_id'),
             ('order', 'https://www.fl.ru/api/orders/?limit=20&offset=0&sort=lastMessage', 'order_id')]
    total = 0
    for kind, url, link in feeds:
        j = web('fl', url, 'json', s, {'Referer': 'https://www.fl.ru/messages/'})
        items = j.get('items') or []; msgs = j.get('messages') or []
        if not isinstance(items, list): raise Stop('parse', 'FL: неожиданный ответ ' + kind)
        total += len(items)
        by = {str(it['id']): it for it in items}
        projects = {str(p['id']): p for p in (j.get('projects') or [])}
        def me_of(it):
            if kind == 'offer': return str((it.get('author') or {}).get('id'))
            fr = it.get('freelancers') or [{}]; return str((fr[0] or {}).get('id'))
        last = {}
        for m in msgs:
            it = by.get(str(m.get(link)))
            if it and (str(it['id']) not in last or m['id'] > last[str(it['id'])]['id']): last[str(it['id'])] = m
        for iid, m in last.items():
            it = by[iid]
            if str(m.get('from_id')) != me_of(it):
                title = it.get('title') or (projects.get(str(it.get('project_id'))) or {}).get('title') or f"проект {it.get('project_id')}"
                unanswered(s, 'fl', kind + iid, m['id'], fl_ts(m.get('time')),
                           m.get('text'), f"«{cut(title, 80)}» | {'www.fl.ru/messages/orders' if kind == 'order' else 'www.fl.ru/messages/'}", out)
        for m in msgs:
            it = by.get(str(m.get(link)))
            if not it: continue
            key = kind + str(it['id']); seen = s['seen'].get(key, 0)
            if first or m['id'] <= seen:
                s['seen'][key] = max(seen, m['id']); continue
            s['seen'][key] = m['id']
            ours = str(m.get('from_id')) == me_of(it)
            p = projects.get(str(it.get('project_id'))) or {}
            if kind == 'order': who = (it.get('author') or {}).get('username') or (it.get('author') or {}).get('full_name')
            else: who = (p.get('author') or {}).get('username')
            title = it.get('title') or p.get('title') or f"проект {it.get('project_id')}"
            ts = fl_ts(m.get('time'))
            txt = cut(m.get('text'), 1500) or ('[файл]' if m.get('files') else '(без текста)')
            out.append(f"fl | {'НАШ ОТВЕТ' if ours else 'СДЕЛКА' if kind == 'order' else 'СООБЩЕНИЕ'} | {cut(who or 'заказчик', 40)} «{cut(title, 80)}» | {fmt_ts(ts)} | {'www.fl.ru/messages/orders' if kind == 'order' else 'www.fl.ru/messages/'} | {txt}")
    if first: out.append(f'fl | СТАРТ | сервер: диалогов и сделок в базе {total}')
    s['nextAt'] = now() + rnd(3, 5)


SITES = {'hh': pass_hh, 'kwork': pass_kwork, 'fl': pass_fl}


# ---------- GitHub: побудка и запуск проверки Telegram ----------
def gh(method, path, body=None, etag=None, raw=False, want_etag=False):
    h = {'Authorization': 'Bearer ' + GH_TOKEN, 'Accept': 'application/vnd.github.raw' if raw else 'application/vnd.github+json',
         'X-GitHub-Api-Version': '2022-11-28', 'User-Agent': 'sborshik-srv'}
    if etag: h['If-None-Match'] = etag
    if body is not None: h['Content-Type'] = 'application/json'
    req = urllib.request.Request('https://api.github.com' + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            t = r.read(); res = t.decode('utf-8', 'replace') if raw else (json.loads(t) if t else None)
            return (r.status, res, r.headers.get('ETag')) if want_etag else (r.status, res)
    except urllib.error.HTTPError as e:
        return (e.code, None, etag) if want_etag else (e.code, None)
    except Exception as e:
        return (0, str(e), etag) if want_etag else (0, str(e))


def box_get(name, st):
    """Файл из ветки-ящика; None, если не менялся (ETag, такие запросы не тратят лимит GitHub)."""
    tags = st.setdefault('etag', {})
    code, txt, tag = gh('GET', f'/repos/{REPO}/contents/{name}?ref={BOX}', etag=tags.get(name), raw=True, want_etag=True)
    if code == 200:
        tags[name] = tag; return txt
    if code not in (304, 404): st['boxErr'] = f'{name}: {code} {fmt_ts(now())}'
    return None


def publish_pub(st):
    """Открытый ключ сервера в ветку-ящик (pub.txt); если токену нельзя писать файлы, то комментарием в PR."""
    pub = pub_b64()
    if st.get('pubDone') == pub and now() < st.get('pubCheck', 0): return
    st['pubCheck'] = now() + 6 * 3600
    code, cur = gh('GET', f'/repos/{REPO}/contents/pub.txt?ref={BOX}', raw=True)
    if code == 200 and (cur or '').strip() == pub:
        st['pubDone'] = pub; return
    code, ref = gh('GET', f'/repos/{REPO}/git/ref/heads/{BOX}')
    if code == 404:
        _, repo = gh('GET', f'/repos/{REPO}')
        _, base = gh('GET', f"/repos/{REPO}/git/ref/heads/{(repo or {}).get('default_branch', 'main')}")
        gh('POST', f'/repos/{REPO}/git/refs', {'ref': 'refs/heads/' + BOX, 'sha': ((base or {}).get('object') or {}).get('sha')})
    code, meta = gh('GET', f'/repos/{REPO}/contents/pub.txt?ref={BOX}')
    body = {'message': 'ключ сервера', 'branch': BOX, 'content': base64.b64encode((pub + '\n').encode()).decode()}
    if code == 200 and meta: body['sha'] = meta.get('sha')
    code, _ = gh('PUT', f'/repos/{REPO}/contents/pub.txt', body)
    if code in (200, 201):
        st['pubDone'] = pub; log('открытый ключ выложен в ветку ' + BOX); return
    if st.get('pubComment') != pub:
        c2, _ = gh('POST', f'/repos/{REPO}/issues/{PR}/comments', {'body': f'сборщик-ключ: {pub}\n(открытый ключ сервера сборщика, действий не нужно)'})
        if c2 == 201:
            st['pubComment'] = st['pubDone'] = pub; log(f'pub.txt не записать ({code}), ключ выложен комментарием')


def apply_cookies(obj):
    with lock:
        for site, lst in (obj.get('cookies') or {}).items():
            if site not in SITE_DOMAINS or not lst: continue
            COOK[site] = {'ts': now(), 'ua': obj.get('ua') or UA_DEFAULT,
                          'list': [{'name': k['name'], 'value': k['value'], 'domain': k.get('domain', ''), 'path': k.get('path', '/'),
                                    'exp': k.get('expirationDate')} for k in lst]}
            ST.setdefault('sites', {}).setdefault(site, {}).pop('pausedUntil', None)  # свежие куки: можно пробовать сразу
            ST['sites'][site].pop('nocookieSaid', None)
        save(COOK_F, COOK)
    log('куки от расширения: ' + ', '.join(f"{k}:{len(v or [])}" for k, v in (obj.get('cookies') or {}).items()))


def poll_box(st):
    t = now()
    if t < st.get('boxNext', 0): return
    st['boxNext'] = t + 120
    try: publish_pub(st)
    except Exception as e: st['boxErr'] = 'ключ: ' + cut(e, 150)
    txt = box_get('kuki.txt', st)
    if txt:
        try:
            obj = unseal(txt.strip())
            if obj.get('at', 0) > st.get('kukiAt', 0):
                st['kukiAt'] = obj['at']; apply_cookies(obj)
        except Exception as e: st['boxErr'] = 'kuki: ' + cut(e, 150)
    txt = box_get('pochta.txt', st)
    if txt:
        try:
            seen = st.setdefault('pochtaSeen', [])
            for it in json.loads(txt):
                if it.get('id') in seen: continue
                seen.append(it.get('id'))
                obj = unseal(it['s'])
                if t - obj.get('at', 0) / 1000 > 2 * 86400: continue
                QUEUE.extend(cut(x, 2000) for x in (obj.get('items') or [])[:20])
            st['pochtaSeen'] = seen[-200:]
        except Exception as e: st['boxErr'] = 'pochta: ' + cut(e, 150)
    txt = box_get('komandy.txt', st)
    if txt:
        try: run_commands(txt, st)
        except Exception as e: st['boxErr'] = 'komandy: ' + cut(e, 150)
    try: poll_cmd_comments(st)
    except Exception as e: st['boxErr'] = 'команды: ' + cut(e, 150)


def self_update(st):
    """Раз в 6 ч сверяет свой код с веткой; новая версия кладётся в kod/ и сервер перезапускается (zapusk.py, откат после 3 сбоев)."""
    t = now()
    if t < st.get('updNext', 0): return
    st['updNext'] = t + 3600  # 1.6: раз в час, чтобы исправления доезжали без Антона
    code, txt = gh('GET', f'/repos/{REPO}/contents/sborshik-server/sborshik_srv.py?ref={urllib.parse.quote(CODE_BRANCH, safe="")}', raw=True)
    if code != 200 or not txt or 'def main' not in txt: return
    if txt == open(os.path.abspath(__file__), encoding='utf-8').read(): return
    try: compile(txt, 'sborshik_srv.py', 'exec')
    except SyntaxError as e: log('обновление не скомпилировалось: ' + cut(e, 150)); return
    os.makedirs(KOD_D, exist_ok=True)
    with open(os.path.join(KOD_D, 'sborshik_srv.py.tmp'), 'w', encoding='utf-8') as f: f.write(txt)
    os.replace(os.path.join(KOD_D, 'sborshik_srv.py.tmp'), os.path.join(KOD_D, 'sborshik_srv.py'))
    with open(os.path.join(KOD_D, 'sboi'), 'w') as f: f.write('0')
    m = re.search(r"VERSION = '([^']+)'", txt)
    log(f"самообновление {VERSION} -> {m.group(1) if m else '?'}, перезапуск")
    with lock: save(STATE_F, ST)
    os._exit(0)


# ---------- 1.5: отправка сообщений по команде из облака ----------
# Облако кладёт в ветку-ящик komandy.txt: JSON-список {"id", "e"}, где e = enc({"site","chat","text","at"}) общим ключом.
# Без ключа команду не подделать. Итог отправки приходит в облако событием ОТПРАВЛЕНО / НЕ ОТПРАВЛЕНО.
def cookie_val(site, name, host):
    """Значение куки так же, как её отправит cookie_header для этого хоста (при дублях берётся последняя)."""
    v = ''
    for k in (COOK.get(site) or {}).get('list', []):
        d = k.get('domain', '').lstrip('.')
        if k['name'] == name and (host == d or host.endswith('.' + d)) and not (k.get('exp') and k['exp'] < now()):
            v = urllib.parse.unquote(k['value'])
    return v


def parse_reply(t):
    try: return json.loads(t)
    except Exception: return {'_text': cut(t, 200)}


def hh_write_block(cd):
    """1.11: причина, по которой в чат hh писать нельзя (работодатель отключил ответы и т.п.), или ''."""
    wp = ((cd or {}).get('chat') or {}).get('writePossibility') or {}
    if not wp or wp.get('name') in (None, 'ENABLED', 'POSSIBLE') or not (wp.get('writeDisabledReasons') or wp.get('writeDisabledReason')): return ''
    why = wp.get('writeDisabledReason') or ','.join(wp.get('writeDisabledReasons') or [])
    return {'DISABLED_BY_EMPLOYER': 'работодатель отключил ответы соискателей в этом чате'}.get(why, why) + f" ({wp.get('name')})"


def send_hh(chat, text, st):
    try: blk = hh_write_block(web('hh', CH + 'chat_data?chatId=' + str(int(chat)), 'json', st, HH_EXTRA))
    except Stop: blk = ''
    if blk: raise Stop('send', 'писать в чат нельзя: ' + blk + '. Ответить можно только другим путём (контакты в вакансии или сообщении)')
    body = json.dumps({'chatId': int(chat), 'idempotencyKey': str(uuid.uuid4()), 'text': text}, ensure_ascii=False).encode()
    h = dict(HH_EXTRA); h.update({'Content-Type': 'application/json', 'Accept': 'application/json', 'X-Requested-With': 'XMLHttpRequest', 'X-Xsrftoken': cookie_val('hh', '_xsrf', 'chatik.hh.ru'), 'X-hhtmSource': 'app',
                                 'Referer': f'https://hh.ru/chat/{int(chat)}'})
    r = parse_reply(web('hh', CH + 'send?hhtmSourceLabel=chat&hhtmSource=chat_hh_page', 'text', st, h, body))
    if isinstance(r, dict) and (r.get('errors') or r.get('error')): raise Stop('send', cut(r, 200))
    return r


def send_kwork(user, text, st):
    page = web('kwork', 'https://kwork.ru/inbox/' + urllib.parse.quote(user), 'html', st)
    tok = re.search(r'window\.csrftoken\s*=\s*"([^"]+)"', page)
    uid = re.search(r'window\.conversationUserId\s*=\s*(\d+)', page)
    if not tok or not uid: raise Stop('parse', 'Kwork: нет csrftoken или id собеседника на странице диалога')
    fields = [('message_body', text), ('submg', '1'), ('msgto', uid.group(1)), ('want_id', 'undefined'), ('message_id', 'undefined'),
              ('allowDialog', 'undefined'), ('quoteId', '0'), ('csrftoken', tok.group(1)), ('message_type', 'undefined'),
              ('messageKey', ''.join(random.choice('abcdefghijklmnopqrstuvwxyz0123456789') for _ in range(8))), ('isMobile', 'false')]
    b = '----WebKitFormBoundary' + ''.join(random.choice('abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789') for _ in range(16))
    body = ''.join(f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n' for k, v in fields) + f'--{b}--\r\n'
    h = {'Accept': 'application/json, text/javascript, */*; q=0.01', 'X-Requested-With': 'XMLHttpRequest', 'Content-Type': 'multipart/form-data; boundary=' + b, 'Origin': 'https://kwork.ru', 'Referer': 'https://kwork.ru/inbox/' + urllib.parse.quote(user)}
    r = parse_reply(web('kwork', 'https://kwork.ru/sendmessage', 'text', st, h, body.encode()))
    if isinstance(r, dict) and r.get('success') is False: raise Stop('send', cut(r, 200))
    return r


def send_fl(path, text, st):
    m = re.fullmatch(r'projects/(\d+)/offers/(\d+)', path or '')
    if not m: raise Stop('send', 'FL.ru: чат нужен в виде projects/<проект>/offers/<отклик>')
    x = cookie_val('fl', 'XSRF-TOKEN', 'www.fl.ru')
    h = {'Content-Type': 'application/json', 'Accept': 'application/json', 'X-CSRF-TOKEN': x, 'X-XSRF-TOKEN': x, 'Origin': 'https://www.fl.ru',
         'Referer': f'https://www.fl.ru/messages/?dialogId={m.group(2)}&dialogType=offer'}
    r = parse_reply(web('fl', f'https://www.fl.ru/{path}/messages/', 'text', st, h, json.dumps({'text': text}, ensure_ascii=False).encode()))
    if isinstance(r, dict) and (r.get('errors') or r.get('error')): raise Stop('send', cut(r, 200))
    return r


def poll_cmd_comments(st):
    """Команды комментарием в PR: «сборщик-команда: <enc>» (облако пишет файлы в ветки не может, комментарии может).
    Выполненный комментарий сервер удаляет, чтобы PR не засорялся."""
    since = st.get('cmdSince') or dt.datetime.fromtimestamp(now() - 86400, dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    path = f'/repos/{REPO}/issues/{PR}/comments?since={since}&per_page=100'
    tags = st.setdefault('etag', {})
    code, lst, tag = gh('GET', path, etag=tags.get('cmd'), want_etag=True)
    if code != 200 or not isinstance(lst, list): return
    tags['cmd'] = tag
    items = []
    for c in lst:
        m = re.match(r'\s*сборщик-команда:\s*([A-Za-z0-9+/=]+)', c.get('body') or '')
        if m: items.append({'id': 'c' + str(c['id']), 'e': m.group(1), 'cid': c['id']})
    if items:
        run_commands(json.dumps(items), st)
        for it in items: gh('DELETE', f"/repos/{REPO}/issues/comments/{it['cid']}")
    if lst: st['cmdSince'] = max(c.get('updated_at') or since for c in lst)


SENDERS = {'hh': send_hh, 'kwork': send_kwork, 'fl': send_fl}


def run_commands(txt, st):
    done = st.setdefault('cmdDone', [])
    for it in json.loads(txt):
        cid = str(it.get('id'))
        if cid in done: continue
        done.append(cid); st['cmdDone'] = done[-300:]
        with lock: save(STATE_F, ST)  # до отправки: при сбое лучше не отправить, чем отправить дважды
        try: c = dec(it['e'])
        except Exception:
            QUEUE.append(f'сервер | НЕ ОТПРАВЛЕНО | команда {cut(cid, 40)} не расшифрована, пропущена'); continue
        site, chat, text = c.get('site'), str(c.get('chat') or ''), str(c.get('text') or '')
        if site == 'status':  # 1.9: состояние сервера из облака, без ssh Антона
            try: tail = open(LOG_F, encoding='utf-8', errors='replace').read().splitlines()[-12:]
            except Exception: tail = []
            QUEUE.append('сервер | СОСТОЯНИЕ | ' + status_line() + ' | журнал: ' + ' / '.join(cut(x, 200) for x in tail)); continue
        if now() - c.get('at', 0) > 86400 or site not in SENDERS or not chat or not text.strip():
            QUEUE.append(f'{site} | НЕ ОТПРАВЛЕНО | {cut(chat, 60)} | команда устарела или неполная'); continue
        s = st.setdefault('sites', {}).setdefault(site, {})
        try:
            r = SENDERS[site](chat, text, s)
            QUEUE.append(f'{site} | ОТПРАВЛЕНО | {cut(chat, 60)} | {fmt_ts(now())} | {cut(text, 300)} | ответ сайта: {cut(json.dumps(r, ensure_ascii=False), 150)}')
            log(f'отправлено {site} {cut(chat, 60)}')
        except Stop as e:
            QUEUE.append(f'{site} | НЕ ОТПРАВЛЕНО | {cut(chat, 60)} | {e.kind}: {cut(e, 200)} | {cut(text, 100)}')
        except Exception as e:
            log(traceback.format_exc())
            QUEUE.append(f'{site} | НЕ ОТПРАВЛЕНО | {cut(chat, 60)} | сбой кода: {cut(e, 200)}')


# ---------- 1.8: лента заказов FL.ru (RSS без входа) ----------
FL_RSS = 'https://www.fl.ru/rss/all.xml'
FL_RSS_CAT = re.compile(r'^\s*(Тексты|Переводы)\b|нейминг|excel|скрипт|парсинг|парсер|бот|олиграф', re.I)
FL_RSS_BAD = re.compile(r'(написа|остав|разме|нужн)\w* отзыв|отзыв\w* (на|для) |накрут|диплом|курсов\w+ работ|дипломн|реферат|контрольн\w+ работ|антиплагиат|менеджер\w* по|оператор\w* (чата|call|колл)|лидоген|холодн\w+ (звон|продаж)|\bsmm\b|таргет|яндекс.?директ|\bseo\b|продвижени|\b1[сc]\b|битрикс|bitrix|wordpress|тильд|tilda|в штат|на постоянн|бухгалтер|юрист|монтаж[её]р\w* за|без ии\b|без нейро|\bчит(ы|ов|а)?\b|антибан|взлом|обход (защит|блокир|капч|бан)|прокач\w+ ак|тайн\w+ покупател|рабоч\w+ документаци|проект\w* вентиляц|вместо \w+ ии|китайск', re.I)  # как в fl/storozh/storozh.py
FL_RSS_EXTRA_BAD = re.compile(r'звон|обзвон|телефонн\w+ переговор|прода[жв]|привлечени\w+ клиент', re.I)


def fl_rss(st, out):
    """Раз в 8–12 мин днём: новые заказы «для всех» в наших рубриках, без стоп-слов. Первый проход молча запоминает ленту."""
    t = now()
    if t < st.get('rssNext', 0): return
    st['rssNext'] = t + rnd(8, 12)
    try:
        req = urllib.request.Request(FL_RSS, headers={'User-Agent': UA_DEFAULT, 'Accept-Encoding': 'gzip'})
        r = OPENER.open(req, timeout=25); body = r.read()
        if r.headers.get('Content-Encoding') == 'gzip': body = gzip.decompress(body)
        x = body.decode('utf-8', 'replace')
    except Exception as e:
        st['rssErr'] = f'{fmt_ts(t)} {cut(e, 100)}'; return
    st.pop('rssErr', None)
    items = []
    for it in re.findall(r'<item>(.*?)</item>', x, re.S):
        g = lambda tag: (re.search(r'<%s>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</%s>' % (tag, tag), it, re.S) or [None, ''])[1].strip()
        m = re.search(r'/projects/(\d+)/', g('link'))
        if m: items.append({'id': int(m.group(1)), 'title': html.unescape(g('title')), 'cat': html.unescape(g('category')),
                            'date': g('pubDate'), 'desc': html.unescape(re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', g('description')))), 'link': g('link')})
    if not items: return
    seen = st.get('rssSeen')
    if seen is None:
        st['rssSeen'] = sorted(i['id'] for i in items)[-400:]; return
    seen = set(seen)
    for i in sorted(items, key=lambda i: i['id']):
        if i['id'] in seen: continue
        seen.add(i['id'])
        low = (i['title'] + ' ' + i['desc']).lower()
        if 'для всех' not in i['title'].lower() or not FL_RSS_CAT.search(i['cat']): continue
        if FL_RSS_BAD.search(low) or FL_RSS_EXTRA_BAD.search(low): continue
        try: ts = fmt_ts(dt.datetime.strptime(i['date'], '%a, %d %b %Y %H:%M:%S GMT').replace(tzinfo=dt.timezone.utc).timestamp())
        except Exception: ts = i['date']
        out.append(f"fl | НОВЫЙ ЗАКАЗ | [{cut(i['cat'], 60)}] {cut(i['title'], 150)} | {ts} | {i['link']} | {cut(i['desc'], 600)}")
    st['rssSeen'] = sorted(seen)[-400:]


# ---------- 1.10: лента заказов Kwork (биржа kwork.ru/projects, с куками) ----------
KW_CATS = {'235', '75', '74', '73', '35', '303', '41', '27', '113'}  # тексты, переводы, ИИ-тексты, скрипты/боты, полиграфия, базы данных
KW_TITLE = re.compile(r'нейминг|придума\w* (название|имя|слоган)|excel|эксел|гугл.?таблиц|google.?sheets|парс|скрипт|телеграм.?бот|бот\w* для', re.I)


def kwork_feed(st, out):
    """Раз в 8–12 мин днём: 2 первые страницы биржи (сортировка по свежести), новые проекты наших рубрик без стоп-слов.
    Первый проход молча запоминает ленту. Отдельный счётчик запросов, чтобы не съесть лимит чтения сообщений."""
    t = now()
    if t < st.get('kwNext', 0) or not (COOK.get('kwork') or {}).get('list'): return
    st['kwNext'] = t + rnd(8, 12)
    fs = st.setdefault('kwFeed', {})
    items = []
    try:
        for page in (1, 2):
            j = web('kwork', 'https://kwork.ru/projects', 'json', fs,
                    {'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8', 'Origin': 'https://kwork.ru', 'Referer': 'https://kwork.ru/projects'},
                    urllib.parse.urlencode({'c': 'all', 'page': page}).encode())
            items += (((j or {}).get('data') or {}).get('pagination') or {}).get('data') or []
    except Stop as e:
        st['kwErr'] = f'{fmt_ts(t)} {e.kind}: {cut(e, 100)}'; return
    st.pop('kwErr', None)
    if not items: return
    seen = st.get('kwSeen')
    if seen is None:
        st['kwSeen'] = sorted(int(i['id']) for i in items if i.get('id'))[-400:]; return
    seen = set(seen)
    for i in sorted(items, key=lambda i: int(i.get('id') or 0)):
        iid = int(i.get('id') or 0)
        if not iid or iid in seen: continue
        seen.add(iid)
        try: created = dt.datetime.strptime(i.get('date_create') or '', '%Y-%m-%d %H:%M:%S').replace(tzinfo=MSK).timestamp()
        except Exception: created = t
        if t - created > 86400: continue  # старый проект, просто поднятый наверх
        title, desc = str(i.get('name') or ''), re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', html.unescape(str(i.get('description') or ''))))
        if str(i.get('category_id')) not in KW_CATS and not KW_TITLE.search(title): continue
        low = (title + ' ' + desc).lower()
        if FL_RSS_BAD.search(low) or FL_RSS_EXTRA_BAD.search(low): continue
        try: price = f"{int(float(i.get('priceLimit') or 0))}–{int(float(i.get('possiblePriceLimit') or 0))} ₽"
        except Exception: price = '?'
        out.append(f"kwork | НОВЫЙ ЗАКАЗ | [рубрика {i.get('category_id')}] {cut(title, 150)} | {fmt_ts(created)} | {price}, откликов {i.get('kwork_count')}, осталось {cut(i.get('timeLeft'), 20)} | https://kwork.ru/projects/{iid}/view | {cut(desc, 600)}")
    st['kwSeen'] = sorted(seen)[-400:]


def wake(events, st):
    """Комментарий в PR #6: открыто только площадка и тип, тексты зашифрованы."""
    kinds = []
    for e in events:
        k = ' '.join(x.strip() for x in e.split('|')[:2])
        if k not in kinds: kinds.append(k)
    body = (f"сборщик-сервер: {len(events)} соб. ({', '.join(kinds)[:300]}). Тексты: python3 /mnt/project-files/sborshik/server/novoe_server.py\n"
            f"<!--enc:{enc({'v': 1, 'items': events, 'at': now()})}-->")
    code, _ = gh('POST', f'/repos/{REPO}/issues/{PR}/comments', {'body': body})
    st['gh'] = f"{'ok' if code == 201 else 'ошибка ' + str(code)} {fmt_ts(now())}"
    return code == 201


def tg_kick(st):
    t = now(); m = msk()
    if not (8 <= m.hour < 24): return
    if t < st.get('tgNext', 0): return
    st['tgNext'] = t + 120  # 1.9: было 5 мин, второе сообщение Елены 07.12 пришло после ответа Антона
    if t < st.get('tgPausedUntil', 0): return
    wf = CFG.get('tg_workflow', 'tg-watch.yml')
    # если три последних запуска упали (например, пустые секреты), не плодим падения: пауза 6 ч и одно событие
    code, j = gh('GET', f'/repos/{REPO}/actions/workflows/{wf}/runs?per_page=3&event=workflow_dispatch')
    runs = (j or {}).get('workflow_runs') or [] if code == 200 else []
    if len(runs) == 3 and all(r.get('conclusion') == 'failure' for r in runs):
        st['tgPausedUntil'] = t + 6 * 3600
        return 'tg | НУЖЕН АНТОН | проверка Telegram на GitHub (tg-watch) падает 3 раза подряд, скорее всего пустые секреты TG_*. Запуски на паузе 6 ч'
    code, _ = gh('POST', f'/repos/{REPO}/actions/workflows/{wf}/dispatches', {'ref': 'main'})
    st['tg'] = f"{'ok' if code == 204 else 'ошибка ' + str(code)} {fmt_ts(t)}"


# ---------- приём кук и событий от расширения ----------
class H(BaseHTTPRequestHandler):
    server_version = 'sb'
    def log_message(self, *a): pass
    def do_GET(self):
        if self.path == '/h':
            self._send(200, b'ok')
        else:
            self._send(404, b'')
    def do_POST(self):
        try:
            n = int(self.headers.get('Content-Length') or 0)
            if n <= 0 or n > 400_000: return self._send(413, b'')
            obj = dec(self.rfile.read(n).decode().strip())
            if abs(now() - obj.get('at', 0) / 1000) > 900: return self._send(409, b'old')
            if self.path == '/c':
                apply_cookies(obj)
                return self._send(200, b'ok')
            if self.path == '/e':  # события от расширения (Gmail), уже готовые строки
                items = [cut(x, 2000) for x in (obj.get('items') or [])][:20]
                if items: QUEUE.extend(items)
                return self._send(200, b'ok')
            self._send(404, b'')
        except Exception as e:
            log('приём: ' + cut(e, 200)); self._send(400, b'')
    def _send(self, code, body):
        self.send_response(code); self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)


QUEUE = []
ST = load(STATE_F, {'seq': 0, 'sites': {}})


def append_inbox(events):
    with open(INBOX_F, 'a') as f:
        for e in events:
            ST['seq'] = ST.get('seq', 0) + 1
            f.write(f"#{ST['seq']} {fmt_ts(now())} {e}\n\n")
    try:
        if os.path.getsize(INBOX_F) > 3_000_000: os.replace(INBOX_F, INBOX_F + '.1')
    except Exception: pass


def tick():
    out = []
    t = now()
    sites = ST.setdefault('sites', {})
    force = os.path.exists(os.path.join(VAR, 'sejchas'))  # 1.3: touch /var/lib/sborshik/sejchas = проход сейчас, даже ночью
    if force:
        try: os.remove(os.path.join(VAR, 'sejchas'))
        except Exception: pass
        log('разовый проход по флагу sejchas')
    if not active() and not force:  # 1.7: ночью сессия FL.ru протухает без запросов (401 в 08:00 два дня подряд), держим её живой
        fs = sites.setdefault('fl', {})
        if t >= fs.get('keepAt', 0) and t >= fs.get('pausedUntil', 0) and (COOK.get('fl') or {}).get('list'):
            fs['keepAt'] = t + rnd(35, 50)
            try: web('fl', 'https://www.fl.ru/projects/offers/?limit=1&dialogues=1&deleted=1&sort=lastMessage&offset=0', 'json', fs)
            except Stop as e:
                if e.kind == 'auth': log('FL.ru: ночью сессия уже не живая: ' + str(e))
            except Exception: pass
    if active() or force:
        try: fl_rss(ST, out)
        except Exception as e: log('rss: ' + cut(e, 200))
        try: kwork_feed(ST, out)
        except Exception as e: log('kwork лента: ' + cut(e, 200))
        for site, fn in SITES.items():
            s = sites.setdefault(site, {})
            if not force and (t < s.get('nextAt', 0) or t < s.get('pausedUntil', 0)): continue
            try:
                fn(s, out); s['lastOk'] = t; s['lastErr'] = None; s['alerted'] = None; s['netErr'] = 0
            except Stop as e:
                s['lastErr'] = f'{fmt_ts(t)} {e.kind}: {e}'
                s['nextAt'] = t + rnd(3, 5)
                if e.kind in ('auth', 'block'):
                    s['pausedUntil'] = t + PAUSE
                    out.append(f'{site} | НУЖЕН АНТОН | {SITE_NAME[site]}: {e}. Сервер молчит по этому сайту 3 часа. Откройте сайт в Chrome (войдите или решите капчу), расширение передаст свежие куки')
                elif e.kind == 'nocookie':
                    s['nextAt'] = t + 600
                    if not s.get('nocookieSaid'):
                        s['nocookieSaid'] = 1
                        out.append(f'{site} | НУЖЕН АНТОН | {SITE_NAME[site]}: {e}')
                elif e.kind == 'net':
                    s['netErr'] = s.get('netErr', 0) + 1
                    if s['netErr'] == 3: out.append(f'{site} | НЕТ СЕТИ | {e}')
                elif s.get('alerted') != e.kind + str(e):
                    s['alerted'] = e.kind + str(e); out.append(f'{site} | ОШИБКА | {e.kind}: {e}')
            except Exception as e:
                s['lastErr'] = f'{fmt_ts(t)} код: {cut(e, 200)}'; s['nextAt'] = t + 600
                log(traceback.format_exc())
                if s.get('alerted') != 'code' + cut(e, 100):
                    s['alerted'] = 'code' + cut(e, 100); out.append(f'{site} | ОШИБКА | сбой кода: {cut(e, 200)}')
    if force: log('после прохода: ' + status_line() + ' | событий: ' + str(len(out)))
    w = tg_kick(ST)
    if w: out.append(w)
    poll_box(ST)
    while QUEUE: out.append(QUEUE.pop(0))
    if out:
        append_inbox(out)
        quiet = all(re.match(r'^\w+ \| (СЧЁТЧИКИ|СТАРТ) \|', e) for e in out)
        pend = ST.setdefault('pending', [])
        pend.extend(out)
        if not quiet or len(pend) > 30:
            if wake(pend, ST): ST['pending'] = []
            else: ST['pending'] = pend[-60:]
    elif ST.get('pending') and any(not re.match(r'^\w+ \| (СЧЁТЧИКИ|СТАРТ) \|', e) for e in ST['pending']):
        if wake(ST['pending'], ST): ST['pending'] = []   # повтор после сбоя GitHub
    ST['tick'] = t
    with lock: save(STATE_F, ST)
    try:  # дошли до конца прохода: новая версия рабочая, счётчик сбоев zapusk.py в ноль
        if os.path.abspath(__file__).startswith(KOD_D) and open(os.path.join(KOD_D, 'sboi')).read().strip() != '0':
            with open(os.path.join(KOD_D, 'sboi'), 'w') as f: f.write('0')
    except Exception: pass
    self_update(ST)


def status_line():
    parts = [f'сервер {VERSION} {fmt_ts(now())}']
    for site in SITES:
        s = ST.get('sites', {}).get(site, {}); c = COOK.get(site) or {}
        parts.append(f"{site}: ok {fmt_ts(s['lastOk']) if s.get('lastOk') else 'нет'}, куки {fmt_ts(c['ts']) if c.get('ts') else 'нет'}"
                     + (f", ошибка {s['lastErr']}" if s.get('lastErr') else '') + (', пауза' if s.get('pausedUntil', 0) > now() else ''))
    parts.append(f"github {ST.get('gh', '-')}, tg-запуск {ST.get('tg', '-')}, куки из ящика {fmt_ts(ST['kukiAt'] / 1000) if ST.get('kukiAt') else 'нет'}"
                 + (f", ящик: {ST['boxErr']}" if ST.get('boxErr') else '') + f", ключ {'выложен' if ST.get('pubDone') else 'не выложен'}"
                 + (f", rss: {ST['rssErr']}" if ST.get('rssErr') else '') + (f", лента kwork: {ST['kwErr']}" if ST.get('kwErr') else ''))
    return ' | '.join(parts)


def main():
    os.makedirs(VAR, exist_ok=True)
    if len(sys.argv) > 1 and sys.argv[1] == 'proverka':
        # разовая проверка входа на сайты в любое время суток; состояние службы не трогает
        global save
        save = lambda path, obj: None
        for site, fn in SITES.items():
            o = []
            try:
                fn({}, o)
                print(f"{SITE_NAME[site]}: вход работает. " + ' / '.join(x.split(' | ', 2)[-1] for x in o if '| СТАРТ |' in x))
            except Stop as e: print(f"{SITE_NAME[site]}: {e.kind}: {e}")
            except Exception as e: print(f"{SITE_NAME[site]}: сбой {cut(e, 200)}")
        print(status_line()); return
    if len(sys.argv) > 1 and sys.argv[1] == 'pub':
        print(pub_b64()); return
    if len(sys.argv) > 1 and sys.argv[1] == 'status':
        print(status_line()); return
    if len(sys.argv) > 1 and sys.argv[1] == 'test-wake':
        print('комментарий:', wake(['сервер | ПРОВЕРКА | сборщик-сервер установлен, это пробная побудка'], ST)); return
    srv = ThreadingHTTPServer((LISTEN[0], int(LISTEN[1])), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    log(f'старт {VERSION}, слушаю {LISTEN}')
    while True:
        try: tick()
        except Exception: log(traceback.format_exc())
        time.sleep(30)


if __name__ == '__main__':
    main()
