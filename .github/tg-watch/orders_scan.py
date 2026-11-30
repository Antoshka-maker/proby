"""Служебное: поиск заказов по медицине, биологии, переводам и учебным материалам.
Работает в той же сессии и в том же запуске, что и tg_watch.py (второго входа нет). Ничего не отправляет.
Печатает не более трёх строк «ORDER ...» с названием и ссылкой на публичный пост, текстов и контактов не печатает.
Состояние (только номера) лежит в том же state.json, ключи с префиксом o:."""
import datetime, html, re, time, urllib.request
from telethon.errors import FloodWaitError

CHANNELS = ["digitaltender", "workk_on"]
BOT = "FreelancerVacancii_Bot"
MED = re.compile(r'медицин|медик|биолог|анатом|физиолог|фармац|фармак|клиническ|генетик|микробиолог|биохим|иммунолог|патолог|терапевт|стоматолог|\bврач|здравоохран|больниц|пациент|болезн|лекарств|учебн\w+ (материал|пособи)|конспект|анки|егэ|олимпиад|научн\w+ (стать|текст|перевод)|перевод|переводчик|translat|медтекст', re.I)
BAD = re.compile(r'(написа|остав|разме|нужн)\w* отзыв|накрут|диплом|курсов\w+ работ|реферат|контрольн\w+ работ|антиплагиат|лидоген|холодн\w+ (звон|продаж)|\bsmm\b|таргет|\bseo\b|в штат|на постоянн|бухгалтер|юрист|китайск', re.I)
RSS = "https://www.fl.ru/rss/all.xml"

def _title(t):
    return re.sub(r'\s+', ' ', (t or '').strip().split('\n')[0])[:80]

def fl_orders(st, first):
    if not (5 <= datetime.datetime.now(datetime.timezone.utc).hour < 19): return []
    try:
        r = urllib.request.Request(RSS, headers={'User-Agent': 'Mozilla/5.0 (rss reader)'})
        s = urllib.request.urlopen(r, timeout=25).read().decode('utf-8', 'replace')
    except Exception:
        return []
    first = first or 'o:fl' not in st
    seen = set(st.get('o:fl', [])); out = []; ids = []
    for it in re.findall(r'<item>(.*?)</item>', s, re.S):
        g = lambda tag: html.unescape((re.search(r'<%s>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</%s>' % (tag, tag), it, re.S) or [None, ''])[1].strip())
        link = g('link'); m = re.search(r'/projects/(\d+)/', link)
        if not m: continue
        i = int(m.group(1)); ids.append(i)
        if i in seen: continue
        text = g('title') + ' ' + re.sub(r'\s+', ' ', g('description'))
        if not first and 'для всех' in g('title').lower() and MED.search(text) and not BAD.search(text):
            out.append(f"ORDER FL.ru #{i}: {_title(g('title'))} {link}")
    st['o:fl'] = sorted(seen | set(ids))[-600:]
    return out

async def tg_orders(c, st, first):
    now = time.time()
    if now < st.get('o:next', 0): return []
    st['o:next'] = now + 3600          # каналы не чаще раза в час: не ловить FloodWait
    if not (5 <= datetime.datetime.now(datetime.timezone.utc).hour < 19): return []
    out = []
    for ch in CHANNELS + [BOT]:
        k = 'o:' + ch; fresh = first or k not in st; last = st.get(k, 0); top = last
        try:
            async for m in c.iter_messages(ch, limit=40, min_id=last):
                top = max(top, m.id)
                t = (m.message or '').strip()
                if fresh or not t or m.out: continue
                if ch == "digitaltender" and "разовая" not in t: continue
                if MED.search(t) and not BAD.search(t):
                    link = f"https://t.me/{ch}/{m.id}" if ch != BOT else f"бот вакансий #{m.id}"
                    out.append(f"ORDER TG {ch}: {_title(t)} {link}")
        except FloodWaitError as e:
            st['o:next'] = now + e.seconds + 60; break
        except Exception:
            pass
        st[k] = top
    return out
