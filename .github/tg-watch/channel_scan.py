"""Служебное: замена ежедневного просмотра каналов вакансий (дизайн, графика, тексты, сценарии, презентации).
Работает в той же сессии и в том же запуске, что и tg_watch.py, ничего не отправляет и не отмечает прочитанным.
Печатает не более трёх строк «ORDER ...» только с названием поста (первая строка до 70 знаков), без текстов, контактов и ссылок на закрытый канал.
Состояние (только номера сообщений): ключи с префиксом v: в том же state.json."""
import datetime, re, time
from telethon.errors import FloodWaitError
from telethon.tl.functions.messages import CheckChatInviteRequest

INVITE = 'wb7b3iWb-DY3MTFi'          # «Визуалон», только посты «Актуальна»
FEEDS = {1726888692: 'бот вакансий', -1001451211985: 'Koteyka_Freelancer'}
KEY = re.compile(r'дизайн|график|копирайт|текст|сценарист|статьи|перевод|превью|логотип|баннер|шапк|хайлайт|иллюстр|обложк|карточк|макет|медицин|биолог|презентац|3D|3д|фигурк|репетитор|олимпиад', re.I)
STOP = re.compile(r'выезд|ретуш|аватар|таргет|продажник|звонк|моушн|монтаж|\bai\b|ии-|нейросет|\bsmm\b', re.I)

def _title(t):
    s = re.sub(r'^[^\wА-Яа-я#]+', '', (t or '').strip().split('\n')[0])
    return re.sub(r'\s+', ' ', s)[:70]

async def channel_orders(c, st, first):
    now = time.time()
    if now < st.get('v:next', 0): return []
    st['v:next'] = now + 3600
    if not (5 <= datetime.datetime.now(datetime.timezone.utc).hour < 19): return []
    out = []
    try:
        ch = (await c(CheckChatInviteRequest(INVITE))).chat
        fresh = first or 'v:viz' not in st; last = st.get('v:viz', 0); top = last
        async for m in c.iter_messages(ch, limit=30, min_id=last):
            top = max(top, m.id); t = (m.text or '').strip()
            if fresh or m.out or 'Актуальна' not in t: continue
            if not STOP.search(t) and KEY.search(t):
                out.append(f"ORDER Визуалон: {_title(t.split('Актуальна', 1)[-1])}")
        st['v:viz'] = top
    except FloodWaitError as e:
        st['v:next'] = now + e.seconds + 60; return out
    except Exception:
        pass
    try:
        async for d in c.iter_dialogs(limit=200):
            if d.id not in FEEDS: continue
            k = f'v:{d.id}'; fresh = first or k not in st; last = st.get(k, 0); top = last
            async for m in c.iter_messages(d.entity, limit=40, min_id=last):
                top = max(top, m.id); t = (m.text or '').strip()
                if fresh or m.out or not t: continue
                if KEY.search(t) and not STOP.search(t):
                    out.append(f"ORDER {FEEDS[d.id]}: {_title(t)}")
            st[k] = top
    except FloodWaitError as e:
        st['v:next'] = now + e.seconds + 60
    except Exception:
        pass
    return out
