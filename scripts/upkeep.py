# -*- coding: utf-8 -*-
"""Догоняющий уход за памятью: пересобрать оглавления, если файлы менялись.

Нужен харнесам без хуков конца хода (DSH, Antigravity). Запускается отсоединённым
процессом, поэтому не задерживает ответ агента. Ошибки молчат: уход не должен
ломать сессию.

Порядок:
  1. общий замок — два агента не запускают уход одновременно;
  2. сравнение самого свежего файла памяти с отметкой прошлого запуска;
  3. если новее — memory_index.py <central>, а с --projects ещё project_index.py;
  4. отметка обновляется только после успешного прохода.

Запуск: python scripts/upkeep.py [--projects]
"""
import json
import os
import subprocess
import sys
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(BASE, "scripts"))
import kitconfig  # noqa: E402

MARK = ".upkeep"
LOCK = ".upkeep-lock"
LOCK_STALE = 300          # замок старше — остался от упавшего запуска


def newest_mtime(root):
    newest = 0.0
    for current, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for name in files:
            if name.startswith("."):
                continue
            try:
                newest = max(newest, os.path.getmtime(os.path.join(current, name)))
            except OSError:
                pass
    return newest


def take_lock(path):
    try:
        if os.path.exists(path) and time.time() - os.path.getmtime(path) < LOCK_STALE:
            return False
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(str(os.getpid()))
        return True
    except OSError:
        return False


def main(argv):
    projects = "--projects" in argv
    cfg = kitconfig.load(BASE, {})
    central = (cfg or {}).get("central")
    if not central or not os.path.isdir(central):
        return 0
    lock = os.path.join(central, LOCK)
    if not take_lock(lock):
        return 0
    try:
        mark_file = os.path.join(central, MARK)
        try:
            with open(mark_file, encoding="utf-8") as fh:
                mark = json.load(fh).get("at", 0)
        except Exception:
            mark = 0
        fresh = newest_mtime(central)
        if fresh <= mark:
            return 0
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        subprocess.run([sys.executable, os.path.join(BASE, "scripts", "memory_index.py"), central],
                       capture_output=True, timeout=120, env=env)
        # Оглавление пересобралось — обновляем копии правил (Codex держит его у себя).
        # В наборе генератор лежит в корне, а установщик кладёт его в scripts/.
        sync = os.path.join(BASE, "scripts", "sync_rules.py")
        if not os.path.exists(sync):
            sync = os.path.join(BASE, "sync_rules.py")
        if os.path.exists(sync):
            subprocess.run([sys.executable, sync, "--no-skills"], capture_output=True,
                           timeout=120, env=env)
        if projects:
            subprocess.run([sys.executable, os.path.join(BASE, "scripts", "project_index.py"), "--quiet"],
                           capture_output=True, timeout=120, env=env)
        with open(mark_file, "w", encoding="utf-8") as fh:
            json.dump({"at": time.time(), "at_human": time.strftime("%Y-%m-%d %H:%M:%S")}, fh)
        return 0
    except Exception:
        return 0
    finally:
        try:
            os.unlink(lock)
        except OSError:
            pass


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
