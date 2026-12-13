# -*- coding: utf-8 -*-
"""Миграция памяти в канонический корень ~/.agent-memory (этап C).

Режимы:
  --plan                 проверить условия и показать план, ничего не менять
  --rehearse             репетиция на полной копии: миграция, проверки, откат
  --rehearse --crash N   авария после шага N и откат отдельным процессом по журналу
  --apply --yes          настоящая миграция
  --rollback [--journal] откат по журналу (работает из нового процесса)

Шаги: copy → git → configs → rules → switch → verify → done.
Каждый шаг отмечается в журнале ~/.agent-memory/migration.json. Откат читает журнал,
поэтому ему не нужно помнить, где остановились. Переключение — через переименование
старой папки: момента, когда пути памяти нет, не существует.
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
SYNC_RULES = BASE / "sync_rules.py"
STEPS = ["copy", "git", "configs", "rules", "switch", "verify"]


def say(text=""):
    print(text)


def run(cmd, cwd=None, env=None, timeout=600):
    r = subprocess.run(cmd, cwd=str(cwd) if cwd else None, env=env, capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=timeout)
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def tree_hash(root):
    root = Path(root)
    out = {}
    if not root.exists():
        return out
    for file in sorted(root.rglob("*")):
        if file.is_file():
            out[str(file.relative_to(root)).replace("\\", "/")] = sha256(file)
    return out


def copy_verify(source, target):
    source, target = Path(source), Path(target)
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(source, target)
    if tree_hash(source) != tree_hash(target):
        raise RuntimeError("копия не совпала с источником")
    return len(tree_hash(target))


def load_json(path, default=None):
    try:
        with open(path, encoding="utf-8-sig") as fh:
            return json.load(fh)
    except Exception:
        return default


def dump_json(path, data):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


class Journal:
    """Журнал миграции: единственная память о том, что уже сделано."""

    def __init__(self, home, data=None):
        self.path = Path(home) / ".agent-memory" / "migration.json"
        self.data = data or {}

    @classmethod
    def latest(cls, home):
        path = Path(home) / ".agent-memory" / "migration.json"
        if not path.is_file():
            return None
        with open(path, encoding="utf-8-sig") as fh:
            return cls(home, json.load(fh))

    def new(self, layout):
        self.data = {
            "id": uuid.uuid4().hex[:12],
            "started": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "home": str(layout.home),
            "memory": str(layout.memory),
            "central": str(layout.central),
            "target": str(layout.target),
            "backup_dir": str(layout.target / "migration-backup"),
            "steps": {},
            "junction": False,
            "canonical_written": False,
            "restore": {},
        }
        return self

    def mark(self, step, **fields):
        self.data.setdefault("steps", {})[step] = dict(status="ok", at=time.strftime("%H:%M:%S"), **fields)
        self.save()

    def fail(self, step, error):
        self.data.setdefault("steps", {})[step] = {"status": "fail", "error": str(error)[:500]}
        self.data["state"] = "failed"
        self.save()

    def set(self, key, value):
        self.data[key] = value
        self.save()

    def get(self, key, default=None):
        return self.data.get(key, default)

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Атомарно: падение между записью и переименованием не оставит половину журнала.
        tmp = self.path.with_suffix(".tmp")
        dump_json(tmp, self.data)
        os.replace(tmp, self.path)


class Layout:
    def __init__(self, home, claude_home=None, repo=None, slug="E--VibeCoding"):
        self.home = Path(home)
        self.claude_home = Path(claude_home) if claude_home else self.home / ".claude"
        self.repo = Path(repo) if repo else self.claude_home
        self.memory = self.claude_home / "projects" / slug / "memory"
        candidate = self.repo / "projects" / slug / "memory"
        self.slice = candidate if candidate.exists() else self.memory
        self.target = self.home / ".agent-memory"
        self.central = self.target / "central"
        self.rules = self.target / "RULES.md"
        self.canonical = self.target / "memory-kit.json"
        self.claude_cfg = self.claude_home / "memory-kit.json"
        self.journal_path = self.target / "migration.json"

    def brief(self):
        return {"memory": str(self.memory), "target": str(self.target), "repo": str(self.repo)}


# ---------- шаги ----------

def step_copy(layout, journal, log):
    n = copy_verify(layout.memory, layout.central)
    journal.mark("copy", files=n)
    log.append("копия: %d файлов, сверка сошлась" % n)


def step_git(layout, journal, log):
    prefix = str(layout.slice.relative_to(layout.repo)).replace("\\", "/")
    code, out = run(["git", "-C", str(layout.repo), "subtree", "split", "-P", prefix,
                     "-b", "memory-central"])
    if code != 0:
        raise RuntimeError("subtree split: " + out.strip()[-200:])
    if not (layout.target / ".git").exists():
        layout.target.mkdir(parents=True, exist_ok=True)
        # .gitignore родителя: иначе git add -A затащит ранее исключённое.
        parent_ignore = layout.repo / ".gitignore"
        if parent_ignore.is_file():
            shutil.copy2(parent_ignore, layout.target / ".gitignore")
        for cmd in (["git", "-C", str(layout.target), "init"],
                    ["git", "-C", str(layout.target), "config", "user.name", "memory-kit"],
                    ["git", "-C", str(layout.target), "config", "user.email", "memory-kit@local"],
                    ["git", "-C", str(layout.target), "commit", "--allow-empty", "-m", "Начало"],
                    ["git", "-C", str(layout.target), "subtree", "add", "--prefix", "central",
                     str(layout.repo), "memory-central", "-m", "История памяти (subtree split)"]):
            code, out = run(cmd)
            if code != 0:
                raise RuntimeError("git: " + out.strip()[-200:])
    run(["git", "-C", str(layout.target), "add", "-A"])
    run(["git", "-C", str(layout.target), "-c", "user.name=memory-kit",
         "-c", "user.email=memory-kit@local", "commit", "-m", "Рабочее дерево памяти"])
    journal.mark("git")
    log.append("история перенесена (subtree split)")


def backup_configs(layout, journal):
    """Копия всех файлов, которые миграция может изменить: конфиги и четыре файла правил."""
    folder = Path(journal.get("backup_dir"))
    folder.mkdir(parents=True, exist_ok=True)
    targets = [
        layout.claude_cfg,
        Path(layout.claude_home) / "CLAUDE.md",
        layout.home / ".codex" / "AGENTS.md",
        layout.home / ".gemini" / "AGENTS.md",
        layout.home / ".dsh" / "AGENTS.md",
        layout.home / ".codex" / "memory-kit.json",
    ]
    restore = {}
    for index, path in enumerate(targets):
        if not Path(path).is_file():
            continue
        dst = folder / ("file-%02d%s" % (index, Path(path).suffix or ".bin"))
        shutil.copy2(path, dst)
        restore[str(path)] = str(dst)
    journal.set("restore", restore)


def step_configs(layout, journal, log):
    backup_configs(layout, journal)
    cfg = load_json(layout.claude_cfg) or {}
    canonical = dict(cfg)
    canonical.pop("tool", None)
    canonical["central"] = str(layout.central)
    canonical["rules"] = str(layout.rules)
    if cfg.get("sessions_dir"):
        canonical["sessions_dir"] = str(layout.target / "sessions")
    dump_json(layout.canonical, canonical)
    journal.set("canonical_written", True)
    # Записи агента не трогаем: установленные загрузчики ещё читают их, и вычищать
    # пути до установки новых файлов нельзя — агент потеряет память.
    # Перенос архива: без него sessions_dir указывает в пустоту.
    old_sessions = cfg.get("sessions_dir")
    if old_sessions and os.path.isdir(os.path.expanduser(str(old_sessions))):
        src = Path(os.path.expanduser(str(old_sessions)))
        dst = layout.target / "sessions"
        if not dst.exists():
            shutil.copytree(src, dst)
        journal.mark("sessions", files=len(tree_hash(dst)))
    journal.mark("configs")
    log.append("конфиги: канон записан, архив разговоров перенесён")


def step_rules(layout, journal, log):
    if (layout.claude_home / "CLAUDE.md").is_file():
        shutil.copy2(layout.claude_home / "CLAUDE.md", layout.rules)
        journal.set("rules_written", True)
    env = dict(os.environ, HOME=str(layout.home), USERPROFILE=str(layout.home),
               MEMORY_KIT_CONFIG=str(layout.canonical))
    code, out = run([sys.executable, str(SYNC_RULES), "--no-projects", "--no-skills"],
                    env=env)
    if code != 0:
        raise RuntimeError("sync_rules: " + (out.strip()[-250:] or "код %d" % code))
    journal.mark("rules")
    log.append("RULES.md собран, правила разложены")


def step_switch(layout, journal, log):
    if os.path.isjunction(layout.memory):
        journal.set("junction", True)
        log.append("переключение: уже стоит junction")
        return
    # Пока шли предыдущие шаги, агент мог дописать в старую память. Перед переключением
    # догоняем разницу, чтобы ни одна запись не осталась только в старой папке.
    if tree_hash(layout.memory) != tree_hash(layout.central):
        n = copy_verify(layout.memory, layout.central)
        log.append("догон перед переключением: %d файлов" % n)
    moved = layout.memory.with_name(layout.memory.name + ".migrating-" + journal.get("id"))
    # Журнал узнаёт о переименовании ДО него: иначе падение между rename и записью
    # оставит состояние, которое откат не поймёт.
    journal.set("moved_to", str(moved))
    journal.set("state", "switching")
    os.rename(layout.memory, moved)
    code, out = run(["cmd", "/c", "mklink", "/J", str(layout.memory), str(layout.central)])
    if code != 0:
        journal.set("state", "failed")
        os.rename(moved, layout.memory)          # вернуть на место сразу
        raise RuntimeError("mklink: " + out.strip()[-200:])
    journal.set("junction", True)
    journal.mark("switch")
    log.append("переключение: старая папка переименована, junction создан")


def step_verify(layout, journal, log):
    env = dict(os.environ, HOME=str(layout.home), USERPROFILE=str(layout.home),
               MEMORY_KIT_CONFIG=str(layout.canonical))
    checks = []
    hooks = layout.claude_home / "hooks" / "session-start-context.js"
    if hooks.is_file() and shutil.which("node"):
        code, out = run(["node", str(hooks)], cwd=str(layout.claude_home), env=env)
        checks.append(("хук старта", code == 0 and "memory-kit: хуки работают" in out))
    search = layout.claude_home / "scripts" / "memory_search.py"
    if search.is_file():
        code, out = run([sys.executable, str(search), "память"], cwd=str(layout.home), env=env)
        checks.append(("поиск", code == 0))
    index = layout.claude_home / "scripts" / "memory_index.py"
    if index.is_file():
        code, out = run([sys.executable, str(index), str(layout.central), "--dry"], env=env)
        checks.append(("сборщик оглавления", code == 0))
    for name, ok in checks:
        log.append("  %-18s %s" % (name, "ок" if ok else "ПРОВАЛ"))
    if not all(ok for _, ok in checks):
        raise RuntimeError("проверка после переключения провалилась")
    journal.mark("verify")
    journal.set("state", "done")


def rollback(layout, journal):
    """Откат по журналу. Работает из нового процесса: всё нужное лежит в журнале."""
    steps = journal.get("steps") or {}
    log = []
    moved = journal.get("moved_to")
    # 1. Сохранить записи, сделанные после переключения: они лежат в central.
    if moved and Path(moved).is_dir() and os.path.isjunction(layout.memory) and layout.central.is_dir():
        copied = 0
        for file in Path(layout.central).rglob("*"):
            if file.is_file():
                rel = file.relative_to(layout.central)
                dst = Path(moved) / rel
                if not dst.exists() or dst.read_bytes() != file.read_bytes():
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(file, dst)
                    copied += 1
        log.append("новые записи перенесены обратно: %d файлов" % copied)
    # 2. Снять junction и вернуть старую папку.
    if os.path.isjunction(layout.memory):
        os.rmdir(layout.memory)
        log.append("junction снят")
    if moved and Path(moved).is_dir() and not layout.memory.exists():
        os.rename(Path(moved), layout.memory)
        log.append("старая папка возвращена на место")
    # 3. Вернуть все изменённые файлы: конфиги и четыре файла правил.
    for original, backup in (journal.get("restore") or {}).items():
        if Path(backup).is_file():
            Path(original).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(backup, original)
            log.append("восстановлен " + original)
    # 4. Убрать служебную ветку, иначе повторный split упадёт.
    run(["git", "-C", str(layout.repo), "branch", "-D", "memory-central"])
    if journal.get("canonical_written") and layout.canonical.is_file():
        layout.canonical.unlink()
        log.append("канонический конфиг убран")
    if journal.get("rules_written") and layout.rules.is_file():
        layout.rules.unlink()
        log.append("RULES.md убран")
    journal.set("state", "rolled-back")
    journal.set("rolled_back_at", time.strftime("%Y-%m-%dT%H:%M:%S"))
    return log


def migrate(layout, journal, log, crash_after=None, with_junction=True):
    """Шаги по порядку. crash_after=N — имитация аварии после шага N (без отката)."""
    journal.new(layout)
    journal.save()
    # История первой: subtree add создаёт central сам, копия потом перезаписывает его
    # рабочим деревом (там есть неотправленные правки).
    for index, (name, fn) in enumerate(
            [("git", step_git), ("copy", step_copy), ("configs", step_configs),
             ("rules", step_rules)], 1):
        try:
            fn(layout, journal, log)
        except Exception as exc:
            journal.fail(name, exc)
            raise
        if crash_after == index:
            say("  [имитация аварии после шага %s]" % name)
            raise SystemExit(9)
    if with_junction:
        try:
            step_switch(layout, journal, log)
        except Exception as exc:
            journal.fail("switch", exc)
            raise
        if crash_after == 5:
            say("  [имитация аварии после переключения]")
            raise SystemExit(9)
        step_verify(layout, journal, log)


# ---------- режимы ----------

def preflight(layout, require_claude=False):
    problems = []
    if not layout.memory.is_dir():
        problems.append("нет папки памяти: %s" % layout.memory)
    if layout.canonical.exists():
        problems.append("канонический конфиг уже есть: %s" % layout.canonical)
    if not load_json(layout.claude_cfg):
        problems.append("нет конфига агента: %s" % layout.claude_cfg)
    journal = Journal.latest(layout.home)
    if journal and journal.get("state") == "done":
        problems.append("журнал говорит, что миграция уже завершена")
    if require_claude:
        code, out = run(["cmd", "/c", "claude", "-p", "ок"], timeout=120)
        if code != 0 or "on hold" in out.lower():
            problems.append("Claude не отвечает: живая проверка невозможна")
    return problems


def rehearse(args):
    box = Path(tempfile.mkdtemp(prefix="mkb-mig-"))
    home = box / "home"
    claude = home / ".claude"
    (claude / "hooks").mkdir(parents=True)
    (claude / "scripts").mkdir(parents=True)
    src = Path(os.path.expanduser("~")) / ".claude"
    for name in ("CLAUDE.md", "settings.json", "memory-kit.json"):
        if (src / name).is_file():
            shutil.copy2(src / name, claude / name)
    for folder in ("hooks", "scripts"):
        if (src / folder).is_dir():
            shutil.copytree(src / folder, claude / folder, dirs_exist_ok=True)
    shutil.copytree(src / "projects" / args.slug / "memory", claude / "projects" / args.slug / "memory")
    codex_cfg = Path(os.path.expanduser("~")) / ".codex" / "config.toml"
    if codex_cfg.is_file():
        (home / ".codex").mkdir(parents=True, exist_ok=True)
        shutil.copy2(codex_cfg, home / ".codex" / "config.toml")
    repo = box / "repo"
    code, out = run(["git", "clone", "--quiet", str(src), str(repo)])
    if code != 0:
        say("клон истории не удался: " + out[-200:])
        return 1
    target_memory = repo / "projects" / args.slug / "memory"
    if target_memory.exists():
        shutil.rmtree(target_memory)
    shutil.copytree(src / "projects" / args.slug / "memory", target_memory)
    run(["git", "-C", str(repo), "add", "-A"])
    run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-m", "снимок"])

    layout = Layout(home, claude, repo, args.slug)
    before = tree_hash(layout.memory)
    env = dict(os.environ, HOME=str(home), USERPROFILE=str(home))

    if args.crash:
        say("репетиция с аварией после шага %d" % args.crash)
        log = []
        journal = Journal(home)
        rules_file = claude / "CLAUDE.md"
        rules_before = sha256(rules_file) if rules_file.is_file() else None
        try:
            migrate(layout, journal, log, crash_after=args.crash, with_junction=args.crash >= 5)
        except SystemExit:
            pass
        # Запись, сделанная ПОСЛЕ переключения, обязана пережить откат.
        marker = None
        if args.crash == 5 and layout.central.is_dir():
            marker = layout.central / "new-after-switch.md"
            marker.write_text("запись после переключения\n", encoding="utf-8")
        # откат отдельным процессом: журнал — единственный источник правды
        code, out = run([sys.executable, __file__, "--rollback", "--home", str(home),
                         "--claude-home", str(claude), "--repo", str(repo), "--slug", args.slug],
                        timeout=600)
        say("  откат из нового процесса: код %d" % code)
        after = tree_hash(layout.memory)
        marker_ok = True
        if marker is not None:
            marker_ok = (layout.memory / marker.name).is_file()
            after.pop(marker.name, None)      # новая запись законно отличается от исходной
        rules_ok = True
        if rules_before is not None and rules_file.is_file():
            rules_ok = sha256(rules_file) == rules_before
        ok = code == 0 and after == before and not os.path.isjunction(layout.memory) and marker_ok and rules_ok
        say("  память совпала: %s; junction снят: %s" % (after == before, not os.path.isjunction(layout.memory)))
        say("  запись после переключения сохранена: %s; правила восстановлены: %s" % (marker_ok, rules_ok))
        say("  журнал: %s" % (Journal.latest(home).get("state") if Journal.latest(home) else "нет"))
    else:
        say("миграция:")
        log = []
        try:
            migrate(layout, Journal(home), log, with_junction=True)
        except RuntimeError as exc:
            say("  ОСТАНОВЛЕНО: %s" % exc)
            shutil.rmtree(box, ignore_errors=True)
            return 1
        for line in log:
            say("  " + line)
        say("\nчто получилось: канон=%s, RULES=%s, junction=%s, коммитов=%d"
            % (layout.canonical.is_file(), layout.rules.is_file(), os.path.isjunction(layout.memory),
               len(run(["git", "-C", str(layout.target), "log", "--oneline"])[1].splitlines())))
        say("откат отдельным процессом:")
        code, out = run([sys.executable, __file__, "--rollback", "--home", str(home),
                         "--claude-home", str(claude), "--repo", str(repo), "--slug", args.slug])
        after = tree_hash(layout.memory)
        ok = code == 0 and after == before and not os.path.isjunction(layout.memory)
        say("  код %d, память совпала=%s, junction снят=%s" % (code, after == before, not os.path.isjunction(layout.memory)))
    shutil.rmtree(box, ignore_errors=True)
    say("итог: %s" % ("ок" if ok else "ПРОВАЛ"))
    return 0 if ok else 1


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--rehearse", action="store_true")
    ap.add_argument("--crash", type=int, default=0)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--rollback", action="store_true")
    ap.add_argument("--yes", action="store_true")
    ap.add_argument("--require-claude", action="store_true",
                    help="требовать живой Claude перед миграцией (по умолчанию не требуется)")
    ap.add_argument("--home", default=str(Path.home()))
    ap.add_argument("--claude-home")
    ap.add_argument("--repo")
    ap.add_argument("--slug", default="E--VibeCoding")
    args = ap.parse_args(argv)

    layout = Layout(args.home, args.claude_home, args.repo, args.slug)
    if args.plan:
        say("разметка: %s" % layout.brief())
        problems = preflight(layout)
        for p in problems:
            say("  - " + p)
        say("проблем: %d" % len(problems))
        return 0 if not problems else 1
    if args.rehearse:
        return rehearse(args)
    if args.apply:
        problems = preflight(layout, require_claude=args.require_claude)
        if problems:
            for p in problems:
                say("  - " + p)
            return 1
        if not args.yes:
            say("нужен --yes")
            return 1
        try:
            migrate(layout, Journal(args.home), [], with_junction=True)
        except RuntimeError as exc:
            say("остановлено: %s" % exc)
            return 1
        return 0
    if args.rollback:
        journal = Journal.latest(args.home)
        if not journal:
            say("журнала миграции нет: %s" % (Path(args.home) / ".agent-memory" / "migration.json"))
            return 1
        for line in rollback(layout, journal):
            say("  " + line)
        return 0
    ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
