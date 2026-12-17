#!/usr/bin/env python3
"""Новые фото из папки камеры -> Telegram-чат, от своего аккаунта (Telethon).

Запуск:   python foto_v_tg.py          работа
          python foto_v_tg.py chats    список чатов с id
          python foto_v_tg.py on|off   включить / выключить отправку

Управление из чата (пишете туда сами, с любого устройства):
  /podpis текст   новая подпись к фото (/podpis без текста - без подписи)
  /foto_off       выключить отправку (фото, снятые в это время, не уйдут)
  /foto_on        включить
  /foto           что сейчас: вкл/выкл и подпись

Рядом со скриптом лежат:
  config.ini      api_id, api_hash, чат, папка
  nastroyki.json  вкл/выкл и подпись
  akkaunt.session вход в аккаунт. НИКОМУ НЕ ОТПРАВЛЯТЬ
  metka.txt       последнее отправленное фото
  log.txt         журнал
"""
import asyncio
import configparser
import fcntl
import json
import os
import re
import sys
import time

from telethon import TelegramClient, errors, events

DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(DIR, "config.ini")
STATE = os.path.join(DIR, "nastroyki.json")
SESSION = os.path.join(DIR, "akkaunt")
METKA = os.path.join(DIR, "metka.txt")
LOG = os.path.join(DIR, "log.txt")
LOCK = os.path.join(DIR, ".lock")

DEFAULT_CHAT = "@anton_claude_home_bot"
EXT = (".jpg", ".jpeg", ".png")
INTERVAL = 10           # сек между проверками папки
WAIT_WRITE = 2          # сек ждать, пока камера допишет файл
MAX_PHOTO = 10 * 1024 * 1024  # больше 10 МБ -> документом

CMD = re.compile(r"^/(podpis|foto_on|foto_off|foto)(?:@\w+)?(?:[ \n]+(.*))?$",
                 re.S | re.I)
MARK = "\n\u2014 "      # так скрипт помечает свой ответ под командой


def log(msg):
    line = time.strftime("%d.%m %H:%M:%S ") + msg
    print(line, flush=True)
    try:
        if os.path.exists(LOG) and os.path.getsize(LOG) > 1_000_000:
            os.replace(LOG, LOG + ".old")  # журнал не растёт бесконечно
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


# ---------- настройки ----------

def load_config():
    cfg = configparser.ConfigParser(interpolation=None)
    if os.path.exists(CONFIG):
        cfg.read(CONFIG, encoding="utf-8")
    if not cfg.has_section("tg"):
        cfg.add_section("tg")
    s = cfg["tg"]
    changed = False
    for key, question in [("api_id", "api_id (цифры с my.telegram.org): "),
                          ("api_hash", "api_hash (с my.telegram.org): ")]:
        if not s.get(key, "").strip():
            if not sys.stdin.isatty():
                log(f"В config.ini нет '{key}'. Запусти скрипт вручную в Termux.")
                sys.exit(2)
            s[key] = input(question).strip()
            changed = True
    for key, val in [("chat", DEFAULT_CHAT),
                     ("folder", "/storage/emulated/0/DCIM/Camera")]:
        if not s.get(key, "").strip():
            s[key] = val
            changed = True
    if changed:
        with open(CONFIG, "w", encoding="utf-8") as f:
            cfg.write(f)
        os.chmod(CONFIG, 0o600)
    return s


def load_state():
    st = {"on": True, "caption": "", "cmd_id": 0}
    try:
        with open(STATE, encoding="utf-8") as f:
            st.update(json.load(f))
    except (OSError, ValueError):
        pass
    return st


def save_state(st):
    tmp = STATE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=1)
    os.replace(tmp, STATE)


def status_text(st):
    cap = st["caption"] if st["caption"] else "(без подписи)"
    return ("Фото: ВКЛ" if st["on"] else "Фото: ВЫКЛ") + f"\nПодпись: {cap}"


def apply_command(st, name, arg):
    """Меняет st, возвращает ответ для пометки под командой."""
    name = name.lower()
    if name == "podpis":
        st["caption"] = (arg or "").strip()
        return "подпись сохранена" if st["caption"] else "подпись убрана"
    if name == "foto_on":
        st["on"] = True
        return "отправка включена"
    if name == "foto_off":
        st["on"] = False
        return "отправка выключена"
    return status_text(st)


def parse_command(text):
    if not text:
        return None
    text = text.split(MARK, 1)[0].strip()  # отрезаем свою прошлую пометку
    m = CMD.match(text)
    return (m.group(1), m.group(2)) if m else None


# ---------- папка и метка ----------

def scan(folder):
    """Готовые фото в папке: [(mtime_ns, имя)], по порядку."""
    out = []
    with os.scandir(folder) as it:
        for e in it:
            n = e.name
            # .pending-..., .trashed-... - служебные файлы Android
            if n.startswith(".") or not n.lower().endswith(EXT):
                continue
            try:
                if e.is_file():
                    out.append((e.stat().st_mtime_ns, n))
            except OSError:
                pass
    out.sort()
    return out


def read_metka():
    try:
        with open(METKA, encoding="utf-8") as f:
            t, name = f.read().rstrip("\n").split("\t", 1)
            return (int(t), name)
    except (OSError, ValueError):
        return None


def write_metka(key):
    tmp = METKA + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(f"{key[0]}\t{key[1]}\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, METKA)  # атомарно: метка не бьётся при выключении


def newest(folder):
    files = scan(folder)
    return (files[-1] if files else (time.time_ns(), "")), len(files)


def parse_chat(chat):
    chat = chat.strip()
    try:
        return int(chat)
    except ValueError:
        return chat


# ---------- отправка ----------

async def wait_written(path):
    """2 сек паузы и проверка, что размер больше не растёт."""
    size = -1
    for _ in range(15):
        await asyncio.sleep(WAIT_WRITE)
        try:
            new = os.path.getsize(path)
        except OSError:
            return False
        if new == size and new > 0:
            return True
        size = new
    return size > 0


async def send(client, chat, path, caption):
    big = os.path.getsize(path) > MAX_PHOTO
    while True:
        try:
            try:
                await client.send_file(chat, path, caption=caption,
                                       force_document=big)
            except (errors.PhotoInvalidDimensionsError,
                    errors.PhotoSaveFileInvalidError,
                    errors.PhotoExtInvalidError,
                    errors.ImageProcessFailedError):
                # 200 Мп и прочее, что Telegram не берёт как фото
                await client.send_file(chat, path, caption=caption,
                                       force_document=True)
                big = True
            return "отправлено документом" if big else "отправлено фото"
        except errors.FloodWaitError as e:
            log(f"FloodWait: жду {e.seconds} сек")
            await asyncio.sleep(e.seconds + 1)


async def list_chats(client):
    async for d in client.iter_dialogs():
        un = getattr(d.entity, "username", None)
        print(f"{d.id}\t{'@' + un if un else ''}\t{d.name}")


async def main():
    arg = sys.argv[1].lower() if len(sys.argv) > 1 else ""
    if arg in ("on", "off"):
        # для кнопок Termux:Widget; работающий скрипт подхватит за 10 сек
        st = load_state()
        st["on"] = arg == "on"
        save_state(st)
        print(status_text(st))
        return

    lock = open(LOCK, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log("Скрипт уже запущен, второй экземпляр не нужен")
        return

    s = load_config()
    client = TelegramClient(SESSION, int(s["api_id"]), s["api_hash"],
                            device_model="Termux", connection_retries=None,
                            retry_delay=5, auto_reconnect=True)
    await client.connect()
    if not await client.is_user_authorized():
        if not sys.stdin.isatty():
            log("Нет входа в аккаунт. Запусти скрипт вручную в Termux.")
            return
        await client.start()  # спросит номер, код, облачный пароль
    if os.path.exists(SESSION + ".session"):
        os.chmod(SESSION + ".session", 0o600)
    me = await client.get_me()
    log(f"Вход: {me.first_name} @{me.username}")

    if arg == "chats":
        await list_chats(client)
        await client.disconnect()
        return

    await client.get_dialogs()  # кэш чатов, чтобы находился id
    try:
        chat = await client.get_input_entity(parse_chat(s["chat"]))
    except Exception as e:
        log(f"Чат '{s['chat']}' не найден ({e}). "
            "Откройте его в Telegram или посмотрите: python foto_v_tg.py chats")
        return
    folder = s["folder"]
    st = load_state()

    async def handle(msg):
        nonlocal st
        cmd = parse_command(msg.raw_text)
        if not cmd or msg.id <= st["cmd_id"]:
            return
        st = load_state()  # вдруг меняли кнопкой
        reply = apply_command(st, *cmd)
        st["cmd_id"] = msg.id
        save_state(st)
        log(f"Команда /{cmd[0]}: {reply.splitlines()[0]}")
        try:
            base = (msg.raw_text or "").split(MARK, 1)[0]
            await msg.edit(base + MARK + reply)
        except Exception as e:
            log(f"Не смог пометить команду: {e}")

    # команды, данные пока скрипт не работал
    try:
        missed = [m async for m in client.iter_messages(chat, limit=30,
                                                        from_user="me")]
        for m in reversed(missed):
            await handle(m)
    except Exception as e:
        log(f"Не прочитал старые команды: {e}")

    @client.on(events.NewMessage(chats=chat, outgoing=True))
    async def on_cmd(event):
        await handle(event.message)

    metka = read_metka()
    if metka is None:
        metka, n = newest(folder)
        write_metka(metka)
        log(f"Первый запуск: старые фото ({n}) не отправляю")
    log(f"Слежу за {folder}, каждые {INTERVAL} сек. {status_text(st)}")

    fails = {}
    last_err = None
    was_on = st["on"]
    while True:
        try:
            st = load_state()
            if not st["on"]:
                # выключено: снятое сейчас не копим, сдвигаем метку
                top, _ = newest(folder)
                if top > metka:
                    metka = top
                    write_metka(metka)
                was_on = False
            else:
                if not was_on:
                    log("Отправка включена")
                was_on = True
                new = [k for k in scan(folder) if k > metka]
                for key in new:
                    path = os.path.join(folder, key[1])
                    if not await wait_written(path):
                        continue  # файл пропал (удалили) - пропускаем
                    st = load_state()
                    if not st["on"]:
                        break  # выключили, пока ждали
                    try:
                        kind = await send(client, chat, path,
                                          st["caption"] or None)
                    except errors.RPCError as e:
                        # Telegram отказал именно этому файлу (не сеть)
                        fails[key] = fails.get(key, 0) + 1
                        if fails[key] < 5:
                            raise
                        kind = f"не ушло, пропускаю после 5 отказов: {e}"
                    metka = key
                    write_metka(metka)
                    log(f"{key[1]}: {kind}")
            last_err = None
        except Exception as e:
            # нет интернета и т.п.: метка не сдвинута, повторим позже
            err = f"{type(e).__name__}: {e}"
            if err != last_err:  # одну и ту же ошибку не пишем каждые 10 сек
                log(f"Ошибка: {err}. Повторяю каждые {INTERVAL} сек")
            last_err = err
        await asyncio.sleep(INTERVAL)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
