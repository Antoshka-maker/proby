#!/usr/bin/env python3
"""Новые фото из папки камеры -> Telegram-чат, от своего аккаунта (Telethon).

Запуск:   python foto_v_tg.py          работа
          python foto_v_tg.py chats    список чатов с id (чтобы найти нужный)

Рядом со скриптом лежат:
  config.ini      api_id, api_hash, чат, подпись, папка (создаётся при первом запуске)
  akkaunt.session вход в аккаунт. НИКОМУ НЕ ОТПРАВЛЯТЬ
  metka.txt       последнее отправленное фото
  log.txt         журнал
"""
import asyncio
import configparser
import fcntl
import os
import sys
import time

from telethon import TelegramClient, errors

DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(DIR, "config.ini")
SESSION = os.path.join(DIR, "akkaunt")
METKA = os.path.join(DIR, "metka.txt")
LOG = os.path.join(DIR, "log.txt")
LOCK = os.path.join(DIR, ".lock")

EXT = (".jpg", ".jpeg", ".png")
INTERVAL = 10           # сек между проверками папки
WAIT_WRITE = 2          # сек ждать, пока камера допишет файл
MAX_PHOTO = 10 * 1024 * 1024  # больше 10 МБ -> документом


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


def load_config(only_login=False):
    cfg = configparser.ConfigParser(interpolation=None)
    if os.path.exists(CONFIG):
        cfg.read(CONFIG, encoding="utf-8")
    if not cfg.has_section("tg"):
        cfg.add_section("tg")
    s = cfg["tg"]
    need = [
        ("api_id", "api_id (цифры с my.telegram.org): "),
        ("api_hash", "api_hash (с my.telegram.org): "),
        ("chat", "Чат (@username, ссылка t.me/... или id): "),
        ("caption", "Подпись к фото: "),
    ]
    changed = False
    if only_login:
        need = need[:2]
    for key, question in need:
        if not s.get(key, "").strip():
            if not sys.stdin.isatty():
                log(f"В config.ini нет '{key}'. Запусти скрипт вручную в Termux.")
                sys.exit(2)
            s[key] = input(question).strip()
            changed = True
    if not s.get("folder", "").strip():
        s["folder"] = "/storage/emulated/0/DCIM/Camera"
        changed = True
    if changed:
        with open(CONFIG, "w", encoding="utf-8") as f:
            cfg.write(f)
        os.chmod(CONFIG, 0o600)
    return s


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


def parse_chat(chat):
    chat = chat.strip()
    try:
        return int(chat)
    except ValueError:
        return chat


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
    lock = open(LOCK, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log("Скрипт уже запущен, второй экземпляр не нужен")
        return

    only_chats = len(sys.argv) > 1 and sys.argv[1] == "chats"
    s = load_config(only_chats)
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

    if only_chats:
        await list_chats(client)
        await client.disconnect()
        return

    await client.get_dialogs()  # кэш чатов, чтобы находился id
    try:
        chat = await client.get_input_entity(parse_chat(s["chat"]))
    except Exception as e:
        log(f"Чат '{s['chat']}' не найден ({e}). Посмотри: python foto_v_tg.py chats")
        return
    folder = s["folder"]
    caption = s["caption"].replace("\\n", "\n")

    metka = read_metka()
    if metka is None:
        files = scan(folder)
        metka = files[-1] if files else (time.time_ns(), "")
        write_metka(metka)
        log(f"Первый запуск: старые фото ({len(files)}) не отправляю")
    log(f"Слежу за {folder}, каждые {INTERVAL} сек")

    fails = {}
    last_err = None
    while True:
        try:
            new = [k for k in scan(folder) if k > metka]
            for key in new:
                path = os.path.join(folder, key[1])
                if not await wait_written(path):
                    continue  # файл пропал (удалили) - пропускаем
                try:
                    kind = await send(client, chat, path, caption)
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
