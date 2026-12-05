# Запуск сборщика: если сервер сам скачал новую версию (/var/lib/sborshik/kod), запускает её;
# после 3 неудачных стартов подряд удаляет её и возвращается к установленной (/opt/sborshik).
import os, runpy, sys
KOD = '/var/lib/sborshik/kod'
f = os.path.join(KOD, 'sborshik_srv.py'); c = os.path.join(KOD, 'sboi')
path = '/opt/sborshik/sborshik_srv.py'
if os.path.exists(f):
    try: n = int(open(c).read().strip() or 0)
    except Exception: n = 0
    if n >= 3:
        for x in (f, c):
            try: os.remove(x)
            except Exception: pass
        with open('/var/lib/sborshik/log.txt', 'a') as lg: lg.write('zapusk: новая версия падала 3 раза, откат на установленную\n')
    else:
        with open(c, 'w') as o: o.write(str(n + 1))
        path = f
sys.argv[0] = path
runpy.run_path(path, run_name='__main__')
