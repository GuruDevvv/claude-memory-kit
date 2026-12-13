# -*- coding: utf-8 -*-
"""Проверка общего загрузчика настроек: приоритет источников и битый JSON.

Запуск: python tests/test_config.py
"""
import io
import json
import os
import subprocess
import sys
import tempfile

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(KIT, "scripts"))
import kitconfig  # noqa: E402

results = []


def check(name, ok, detail=""):
    results.append(ok)
    print(("OK   " if ok else "FAIL ") + name + ("  [" + detail + "]" if detail and not ok else ""))


def write(path, data, bom=False):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
    if bom:
        raw = b"\xef\xbb\xbf" + raw
    with open(path, "wb") as fh:
        fh.write(raw)


box = tempfile.mkdtemp(prefix="mkc_")
home, agent = os.path.join(box, "home"), os.path.join(box, "home", ".claude")
os.makedirs(agent)

# Порядок: папка агента (низ) -> канон (середина) -> MEMORY_KIT_CONFIG (верх).
write(os.path.join(agent, "memory-kit.json"),
      {"central": "AGENT", "start_max_chars": 5800, "guards": [{"key": "a"}]})
write(os.path.join(home, ".agent-memory", "memory-kit.json"),
      {"central": "CANON", "projects_dir": "CANON_PROJECTS", "metrics": False})

saved_home = os.environ.get("HOME")
saved_user = os.environ.get("USERPROFILE")
saved_cfg = os.environ.get("MEMORY_KIT_CONFIG")
os.environ["HOME"] = home
os.environ["USERPROFILE"] = home
os.environ.pop("MEMORY_KIT_CONFIG", None)

cfg = kitconfig.load(agent)
check("канон перекрывает папку агента", cfg.get("central") == "CANON", str(cfg.get("central")))
check("особенности агента сохраняются", cfg.get("start_max_chars") == 5800)
check("ключи канона добавились", cfg.get("projects_dir") == "CANON_PROJECTS")
check("общий ключ не потерян", bool(cfg.get("metrics") is False))

env_cfg = os.path.join(box, "explicit.json")
write(env_cfg, {"central": "ENV"})
os.environ["MEMORY_KIT_CONFIG"] = env_cfg
cfg = kitconfig.load(agent)
check("MEMORY_KIT_CONFIG перекрывает всё", cfg.get("central") == "ENV", str(cfg.get("central")))

# Бом в каноне читается
write(os.path.join(home, ".agent-memory", "memory-kit.json"),
      {"central": "CANON_BOM", "projects_dir": "P"}, bom=True)
os.environ.pop("MEMORY_KIT_CONFIG", None)
cfg = kitconfig.load(agent)
check("BOM не мешает", cfg.get("central") == "CANON_BOM", str(cfg.get("central")))

# Битый канон пропускается, остаётся конфиг агента
with open(os.path.join(home, ".agent-memory", "memory-kit.json"), "w", encoding="utf-8") as fh:
    fh.write("{битый")
cfg = kitconfig.load(agent)
check("битый файл пропускается", cfg.get("central") == "AGENT", str(cfg.get("central")))

# JS-загрузчик ведёт себя так же
js = subprocess.run(["node", "-e",
                     "const c=require(process.argv[1]);const d=c.load(process.argv[2]);"
                     "process.stdout.write(JSON.stringify(d))",
                     os.path.join(KIT, "hooks", "config.js"), agent],
                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                    env=dict(os.environ, USERPROFILE=home, HOME=home))
try:
    data = json.loads(js.stdout)
except ValueError:
    data = {}
check("JS: битый файл пропускается", data.get("central") == "AGENT", js.stdout[:200])
check("JS: особенности агента на месте", data.get("start_max_chars") == 5800)

if saved_home is not None:
    os.environ["HOME"] = saved_home
if saved_user is not None:
    os.environ["USERPROFILE"] = saved_user
if saved_cfg is not None:
    os.environ["MEMORY_KIT_CONFIG"] = saved_cfg

print("\nитого: %d из %d" % (sum(1 for x in results if x), len(results)))
sys.exit(0 if all(results) else 1)
