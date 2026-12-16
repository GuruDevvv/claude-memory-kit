# -*- coding: utf-8 -*-
"""Проверка sync_rules.py на песочнице: свой домашний каталог, свой корень проектов.

Запуск из папки набора: python tests/test_sync_rules.py
"""
import io
import json
import os
import subprocess
import sys
import tempfile

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SYNC = os.path.join(KIT, "sync_rules.py")
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
results = []


def check(name, ok, detail=""):
    results.append(ok)
    print(("OK   " if ok else "FAIL ") + name + (("  [" + detail + "]") if detail and not ok else ""))


def write(path, text, bom=False):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    data = text.encode("utf-8")
    if bom:
        data = b"\xef\xbb\xbf" + data
    with open(path, "wb") as fh:
        fh.write(data)


def make_box(rules_text):
    box = tempfile.mkdtemp(prefix="mks_")
    home, root = os.path.join(box, "home"), os.path.join(box, "work")
    os.makedirs(root)
    config = {"root": root.replace("\\", "/"),
              "central": (home + "/.agent-memory/central"),
              "projects_dir": (home + "/.claude/projects")}
    write(os.path.join(home, ".agent-memory", "memory-kit.json"), json.dumps(config, ensure_ascii=False))
    write(os.path.join(home, ".agent-memory", "RULES.md"), rules_text)
    write(os.path.join(home, ".agent-memory", "central", "MEMORY.md"), "# Оглавление\n- правило\n")
    return box, home, root


def run(home, *args):
    env = dict(os.environ, USERPROFILE=home, HOME=home, PYTHONIOENCODING="utf-8")
    r = subprocess.run([sys.executable, SYNC] + list(args), capture_output=True, text=True,
                       encoding="utf-8", errors="replace", env=env)
    return r.returncode, r.stdout + r.stderr


RULES = ("# Правила\nМАРКЕР-ПРАВИЛ\n\n## Завершение сессии (ОБЯЗАТЕЛЬНО)\n\nРИТУАЛ-МАРКЕР\n\n"
         "## Дальше\n\nПосле.\n")


def read(path):
    with io.open(path, encoding="utf-8-sig") as fh:
        return fh.read()


# 1. раскладка правил и особенности харнесов
box, home, root = make_box(RULES)
code, out = run(home)
check("первый запуск без ошибок", code == 0, out[-300:])
claude, codex = os.path.join(home, ".claude", "CLAUDE.md"), os.path.join(home, ".codex", "AGENTS.md")
gemini, dsh = os.path.join(home, ".gemini", "AGENTS.md"), os.path.join(home, ".dsh", "AGENTS.md")
check("правила разложены во все четыре харнеса", all(os.path.isfile(p) for p in (claude, codex, gemini, dsh)))
check("Claude: правила и ритуал", "МАРКЕР-ПРАВИЛ" in read(claude) and "РИТУАЛ-МАРКЕР" in read(claude))
check("Codex: правила, ритуал и оглавление",
      "МАРКЕР-ПРАВИЛ" in read(codex) and "РИТУАЛ-МАРКЕР" in read(codex) and "Оглавление общей памяти" in read(codex))
check("Antigravity: ритуал вырезан (его даёт хук)", "МАРКЕР-ПРАВИЛ" in read(gemini) and "РИТУАЛ-МАРКЕР" not in read(gemini))
check("DSH: приложение харнеса", "Приложение: DSH" in read(dsh) and "МАРКЕР-ПРАВИЛ" in read(dsh))
clarification = "Уточнение до изменения результата"
check("Правило уточнения есть один раз только в DSH",
      read(dsh).count(clarification) == 1
      and "До ответа только чтение и безопасные проверки: без правок" in read(dsh)
      and "Пропуск не согласие" in read(dsh)
      and all(clarification not in read(p) for p in (claude, codex, gemini)))
check("Правило оркестрации есть один раз только в DSH",
      read(dsh).count("### Оркестрация") == 1
      and all(fragment in read(dsh) for fragment in (
          "Sol 6.2 Medium", "Terra и Flash вне обычной цепочки", "Astra 6.3, с явного согласия",
          "Carbon Low", "Sol проверяет замечания до правок"))
      and all("### Оркестрация" not in read(p) for p in (claude, codex, gemini)))

code, out = run(home, "--check")
check("повторный запуск чист", code == 0, out[-300:])

# 2. проектные пары
write(os.path.join(root, "Demo", "CLAUDE.md"), "# Demo\nправила демо\n")
code, out = run(home)
check("пара CLAUDE.md -> AGENTS.md создана", os.path.isfile(os.path.join(root, "Demo", "AGENTS.md")))

# 3. обёртка @AGENTS.md не затирает настоящие правила
write(os.path.join(root, "Wrapped", "AGENTS.md"), "# Настоящие правила\nЖИВЫЕ-ПРАВИЛА\n")
write(os.path.join(root, "Wrapped", "CLAUDE.md"), "@AGENTS.md\n")
code, out = run(home)
check("обёртка @AGENTS.md сохранила правила", "ЖИВЫЕ-ПРАВИЛА" in read(os.path.join(root, "Wrapped", "AGENTS.md")),
      read(os.path.join(root, "Wrapped", "AGENTS.md"))[:120])
check("обёртка @AGENTS.md не перезаписана копией",
      read(os.path.join(root, "Wrapped", "CLAUDE.md")).strip() == "@AGENTS.md")

# 4. лимит Codex проверяется до записи
box2, home2, root2 = make_box(RULES)
cfg_path = os.path.join(home2, ".agent-memory", "memory-kit.json")
cfg = json.loads(read(cfg_path))
cfg["harnesses"] = {"codex": {"max_bytes": 10}}
write(cfg_path, json.dumps(cfg, ensure_ascii=False))
code, out = run(home2)
check("превышение лимита Codex — ошибка", code == 3, out[-200:])
check("при превышении лимита не пишется ничего", not os.path.exists(os.path.join(home2, ".codex", "AGENTS.md")))

# 5. конфиг с BOM читается
box3, home3, root3 = make_box(RULES)
cfg_path = os.path.join(home3, ".agent-memory", "memory-kit.json")
cfg = json.loads(read(cfg_path))
write(cfg_path, json.dumps(cfg, ensure_ascii=False), bom=True)
code, out = run(home3)
check("конфиг с BOM читается", code == 0 and os.path.isfile(os.path.join(home3, ".dsh", "AGENTS.md")), out[-200:])

# 6. --only не трогает остальное
box4, home4, root4 = make_box(RULES)
write(os.path.join(root4, "OnlyProject", "CLAUDE.md"), "x")
code, out = run(home4, "--only", "dsh")
check("--only dsh: только dsh",
      code == 0 and os.path.isfile(os.path.join(home4, ".dsh", "AGENTS.md"))
      and not os.path.exists(os.path.join(home4, ".claude", "CLAUDE.md")))
check("--only dsh: проектные пары не тронуты", not os.path.isfile(os.path.join(root4, "OnlyProject", "AGENTS.md")))

# 7. junction не обходится
box5, home5, root5 = make_box(RULES)
outside = os.path.join(box5, "outside")
write(os.path.join(outside, "CLAUDE.md"), "внешние правила")
link = os.path.join(root5, "Linked")
made = subprocess.run(["cmd", "/c", "mklink", "/J", link, outside], capture_output=True).returncode == 0
code, out = run(home5)
check("junction не обходится", made and not os.path.isfile(os.path.join(outside, "AGENTS.md")))

print("\nитого: %d из %d" % (sum(1 for x in results if x), len(results)))
sys.exit(0 if all(results) else 1)
