#!/usr/bin/env python3
"""Служебное: смотрит личные чаты и группу «Работа» аккаунта, ничего не отправляет и не отмечает прочитанным.
Печатает в stdout одну строку «WAKE ...», если появилось новое входящее от человека или входящее без ответа 10+ минут.
Текстов, имён и ников не печатает: репозиторий публичный. Состояние (только номера сообщений) читает и пишет в state.json."""
import asyncio, base64, datetime, json, os, re, struct, sys
from telethon import TelegramClient
from telethon.sessions import MemorySession
from telethon.crypto import AuthKey
from telethon.tl.types import User
from telethon.network.connection.tcpobfuscated import ConnectionTcpObfuscated
import websockets
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import orders_scan

GROUP_RABOTA = -5415292808
MSK = datetime.timedelta(hours=3)
SKIP_UNANS = {'trichaptum_biforme', 'chernikaveronikatapi', 'amandadesign', 'galeon_z', 'botfather'}
BOTFATHER = 93372553  # 25.12: ответ BotFather (одобрение Serverless и т.п.) тоже будит, остальные боты по-прежнему мимо
NO_REPLY = re.compile(r'не актуальна|закрыли|закрыта|к сожалению|спасибо за работу|всего доброго|до свидания|удачи', re.I)

def _shape(v):  # для диагностики: длина и классы символов, без самих значений
    return f"длина {len(v)}, цифр {sum(ch.isdigit() for ch in v)}, пробелов/переносов {sum(ch.isspace() for ch in v)}, '=' {v.count('=')}"

# Ключи могли вставить с пробелами, переносами, кавычками, «ИМЯ=» или перепутанными местами: берём по формату
_raw = {k: os.environ.get(k, "") for k in ("TG_API_ID", "TG_API_HASH", "TG_SESSION")}
_both = _raw["TG_API_ID"] + " " + _raw["TG_API_HASH"]
_id = re.findall(r"(?<![0-9a-fA-F])\d{5,10}(?![0-9a-fA-F])", _both)
_hash = re.findall(r"(?<![0-9a-fA-F])[0-9a-fA-F]{32}(?![0-9a-fA-F])", _both)
_sess = re.findall(r"1[A-Za-z0-9+/=_-]{300,}", re.sub(r"\s+", "", _raw["TG_SESSION"]))
if not (_id and _hash and _sess):
    print("ОШИБКА СЕКРЕТОВ: " + "; ".join(f"{k}: {_shape(v)}" for k, v in _raw.items()))
    sys.exit(1)
api_id, api_hash = int(_id[0]), _hash[0].lower()

# Сессия из веб-версии Telegram: адрес вида venus.web.telegram.org понимает только WebSocket
class WsIO:
    def __init__(self, ws): self.ws = ws; self.buf = bytearray(); self.out = []
    async def readexactly(self, n):
        while len(self.buf) < n:
            try: self.buf += await self.ws.recv()
            except websockets.ConnectionClosed: raise asyncio.IncompleteReadError(bytes(self.buf), n)
        d = bytes(self.buf[:n]); del self.buf[:n]; return d
    def write(self, data): self.out.append(bytes(data))
    async def drain(self):
        out, self.out = self.out, []
        if out: await self.ws.send(b"".join(out))
    def close(self): self._t = asyncio.ensure_future(self.ws.close())
    async def wait_closed(self): await self._t

class WsConn(ConnectionTcpObfuscated):
    async def _connect(self, timeout=None, ssl=None):
        ws = await asyncio.wait_for(websockets.connect(f"wss://{self._ip}/apiws", subprotocols=["binary"], max_size=None, ping_interval=None), timeout)
        self._reader = self._writer = WsIO(ws)
        self._codec = self.packet_codec(self); self._init_conn(); await self._writer.drain()

def session():
    raw = base64.urlsafe_b64decode(_sess[0][1:].replace("+", "-").replace("/", "_") + "==")
    dc = raw[0]; n = struct.unpack(">H", raw[1:3])[0]; ip = raw[3:3 + n].decode(); key = raw[5 + n:]
    assert len(key) == 256
    s = MemorySession(); s.set_dc(dc, ip, 443); s.auth_key = AuthKey(key); return s

async def scan(c, st, first):
    new_n = unans_n = bf_n = 0
    now = datetime.datetime.now(datetime.timezone.utc)
    async for d in c.iter_dialogs(limit=40):
        e, m = d.entity, d.message
        if m is None: continue
        if isinstance(e, User):
            if e.id == BOTFATHER:
                key = str(d.id)
                if first or key not in st:  # первый раз только запоминаем место, старое не будит
                    st[key] = m.id; continue
                if m.id > st[key]:
                    bf_n += len([x async for x in c.iter_messages(e, min_id=st[key], limit=20) if not x.out])
                    st[key] = m.id
                continue
            if e.bot or e.is_self or e.id == 777000: continue
        elif d.id != GROUP_RABOTA:
            continue
        key = str(d.id); last = st.get(key, 0)
        if isinstance(e, User) and not m.out and (e.username or '').lower() not in SKIP_UNANS and st.get('u' + key) != m.id:
            age = (now - m.date).total_seconds() / 60
            if 10 <= age <= 360 and (now + MSK).hour >= 8 and not NO_REPLY.search(m.message or ''):
                st['u' + key] = m.id; unans_n += 1
        if first or m.id <= last:
            st[key] = max(last, m.id); continue
        new = [x async for x in c.iter_messages(e, min_id=last, limit=20) if not x.out]
        st[key] = m.id; new_n += len(new)
    return new_n, unans_n, bf_n

async def main():
    path = sys.argv[1]
    first = not os.path.exists(path); st = {} if first else json.load(open(path))
    c = TelegramClient(session(), api_id, api_hash, connection=WsConn, connection_retries=3); await c.connect()
    orders = []
    try:
        new_n, unans_n, bf_n = await scan(c, st, first)
        try:
            orders = orders_scan.fl_orders(st, first) + await orders_scan.tg_orders(c, st, first)
        except Exception:
            pass
    finally:
        await c.disconnect()
    json.dump(st, open(path, 'w'))
    if new_n or unans_n:
        print(f"WAKE новых входящих: {new_n}, без ответа 10+ мин: {unans_n}")
    if bf_n:
        print(f"WAKE BotFather: {bf_n}")
    for line in orders[:3]:
        print(line)

asyncio.run(main())
