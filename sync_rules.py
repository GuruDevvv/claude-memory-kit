# -*- coding: utf-8 -*-
"""Правила для всех харнесов из одного источника.

Что делает:
  * читает RULES.md (канонический свод правил) и раскладывает его копии туда,
    откуда каждый харнес берёт инструкции;
  * у Codex дописывает оглавление общей памяти (он не читает его сам) и следит
    за лимитом project_doc_max_bytes из ~/.codex/config.toml;
  * у Antigravity вырезает раздел «Завершение сессии»: его уже подкладывает хук
    antigravity.cjs, иначе правило приходит дважды;
  * у DSH оставляет приложение с особенностями харнеса;
  * переносит навыки в общий корень и держит пары CLAUDE.md <-> AGENTS.md в проектах.

Запуск:
  python sync_rules.py               # обновить всё, что разошлось
  python sync_rules.py --check       # только показать расхождения, код 1 если есть
  python sync_rules.py --dry-run     # напечатать план, ничего не писать
  python sync_rules.py --only codex  # один харнес

Настройки: обычный memory-kit.json (канон: ~/.agent-memory/memory-kit.json).
Ключи: rules, harnesses, skills, root, central.
"""
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import uuid
from pathlib import Path

_HERE = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.dirname(_HERE) if os.path.basename(_HERE) == "scripts" else _HERE
sys.path.insert(0, os.path.join(BASE, "scripts"))
import kitconfig  # noqa: E402

HOME = os.path.expanduser("~")

DEFAULT_HARNESSES = {
    "claude": {"dir": ".claude", "file": "CLAUDE.md"},
    "codex": {"dir": ".codex", "file": "AGENTS.md", "index": True},
    "gemini": {"dir": ".gemini", "file": "AGENTS.md", "strip_closing": True},
    "dsh": {"dir": ".dsh", "file": "AGENTS.md", "appendix": True},
}
CLOSING_HEADING = re.compile(r"(?m)^##\s+Завершение сессии[^\r\n]*\r?\n")
DSH_APPENDIX = """

<!-- memory-kit: приложение DSH, правится генератором sync_rules.py -->
## Приложение: DSH

Не дублируй в `~/.agents/AGENTS.md`. Плагины и права `desktop` и `dsh-tui` раздельны; память пиши только при доступе.

### Уточнение до изменения результата

Если трактовки меняют результат, сверяй запрос, требования, тесты и историю; код сам не доказательство. Неясно — один вопрос о результате; при необходимости пример и свой вариант. До ответа только чтение и безопасные проверки: без правок, делегирования и действий с последствиями. Нет формы — спроси в чате и остановись. Пропуск не согласие. Ясно — действуй.

### Оркестрация

- Sol 6.2 Medium ведёт и принимает сам. Terra и Flash вне обычной цепочки.
- Крупная приёмка с дорогой ошибкой: после самопроверки Astra 6.3, с явного согласия. Одно ревью всей сдачи: пропуски, пробелы в тестах, блокеры.
- Риск вне тестов: Carbon Low — факты без своего вывода; проси существенный сбой и воспроизведение. Sol проверяет замечания до правок. Без второго ревью по умолчанию.
"""
BACKUP_ROOT = Path(HOME) / ".agent-memory" / "backups" / "rules-sync"
SKIP_DIRS = {
    ".git", ".hg", ".svn", ".claude", ".codex", ".agents", ".idea", ".vscode",
    "node_modules", ".venv", "venv", "env", "__pycache__", ".pytest_cache",
    ".mypy_cache", ".ruff_cache", ".next", ".nuxt", ".cache", "site-packages",
    "_archive", "_arhiv", "archive", "archives", "архив", "_backup", "backup",
    "backups", "tmp", "temp", "_tmp", "_shots", "output", "dist", "build",
    "drafts", "students", "vendor", ".worktrees", "worktrees",
}


def load_config():
    return kitconfig.load(BASE, {}) or {}


def expand(value):
    return os.path.abspath(os.path.expanduser(str(value)))


def rules_source(cfg):
    return expand(cfg.get("rules") or os.path.join(HOME, ".agent-memory", "RULES.md"))


def harnesses(cfg):
    """Слить умолчания с настройками: harnesses: {"codex": {"dir": "..."} }."""
    custom = cfg.get("harnesses") or {}
    out = {}
    for name, spec in DEFAULT_HARNESSES.items():
        merged = dict(spec)
        merged.update(custom.get(name) or {})
        out[name] = merged
    return out


def codex_max_bytes(cfg):
    """Лимит Codex: project_doc_max_bytes из config.toml, иначе 32768 (умолчание Codex)."""
    spec = harnesses(cfg).get("codex", {})
    limit = spec.get("max_bytes")
    if limit:
        return int(limit)
    path = os.path.join(expand(os.path.join(HOME, spec.get("dir", ".codex"))), "config.toml")
    try:
        with open(path, encoding="utf-8") as fh:
            found = re.search(r"(?m)^\s*project_doc_max_bytes\s*=\s*(\d+)", fh.read())
        if found:
            return int(found.group(1))
    except OSError:
        pass
    return 32768


def closing_section(text):
    """Раздел «Завершение сессии» целиком: от заголовка до следующего ## или до конца."""
    match = re.search(r"(?m)^##\s+Завершение сессии[^\r\n]*\r?\n([\s\S]*?)(?=^##\s|\Z)", text)
    return match.group(0) if match else ""


def strip_closing(text):
    section = closing_section(text)
    return text.replace(section, "", 1) if section else text


def memory_index(cfg):
    central = cfg.get("central")
    if not central:
        return ""
    path = os.path.join(expand(central), "MEMORY.md")
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    except OSError:
        return ""


def render(cfg, name, text):
    spec = harnesses(cfg).get(name) or {}
    body = text
    if spec.get("strip_closing"):
        body = strip_closing(body).rstrip() + "\n"
    if spec.get("index"):
        index = memory_index(cfg)
        if index and cfg.get("central"):
            central = expand(cfg["central"]).replace("\\", "/")
            body = (body.rstrip()
                    + "\n\n<!-- дальше дописывает sync_rules.py -->\n# Оглавление общей памяти\n\n"
                    + "Ссылки в оглавлении идут от папки `%s`.\n\n" % central
                    + index)
    if spec.get("appendix"):
        body = body.rstrip() + "\n" + DSH_APPENDIX
    return body.encode("utf-8")


def target_path(cfg, name):
    spec = harnesses(cfg)[name]
    return os.path.join(expand(os.path.join(HOME, spec["dir"])), spec["file"])


def replace_with_backup(dst, want, have):
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if have is not None:
        key = hashlib.sha256(str(dst.resolve()).casefold().encode("utf-8")).hexdigest()
        folder = BACKUP_ROOT / key
        folder.mkdir(parents=True, exist_ok=True)
        backup = folder / (hashlib.sha256(have).hexdigest() + ".md")
        if not backup.exists():
            backup.write_bytes(have)
        (folder / "source.txt").write_text(str(dst), encoding="utf-8")
    # Одна попытка с уникальным именем. tempfile.mkstemp на папке без прав делает
    # до 10 000 повторов и висит минутами — проверено на запрете записи.
    tmp = os.path.join(str(dst.parent), ".rules-sync-%s.tmp" % uuid.uuid4().hex)
    try:
        with open(tmp, "xb") as fh:
            fh.write(want)
        os.replace(tmp, dst)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


# ---------- навыки и проектные пары ----------

def skill_sync(cfg, check, dry):
    """Навыки из папки Claude раскладываются в общие корни навыков."""
    spec = cfg.get("skills") or {}
    source = Path(expand(spec.get("source") or os.path.join(HOME, ".claude", "skills")))
    targets = [Path(expand(t)) for t in
               (spec.get("targets") or [os.path.join(HOME, ".agents", "skills"),
                                        os.path.join(HOME, ".codex", "skills")])]
    if not source.is_dir():
        return 0
    drift = 0
    for skill in sorted(source.iterdir()):
        if not skill.is_dir() or not (skill / "SKILL.md").is_file():
            continue
        for root, dirs, files in os.walk(skill):
            root = Path(root)
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not (root / d).is_symlink()]
            for filename in files:
                if filename in {".env", ".DS_Store", "desktop.ini", "Thumbs.db"}:
                    continue
                origin = root / filename
                if origin.is_symlink() or not origin.is_file():
                    continue
                want = origin.read_bytes()
                for target in targets:
                    if not target.is_dir():
                        continue          # второго корня навыков может не быть (нет Codex)
                    dst = target / skill.name / origin.relative_to(skill)
                    try:
                        have = dst.read_bytes()
                    except OSError:
                        have = None
                    if have == want:
                        continue
                    drift += 1
                    print(("разошлось: " if check else "обновлено: ") + str(dst))
                    if not check and not dry:
                        replace_with_backup(dst, want, have)
    return drift


def project_pairs(cfg):
    root = cfg.get("root")
    if not root or not os.path.isdir(expand(root)):
        return []
    root = Path(expand(root))
    containers = set(cfg.get("containers") or ["_lab", "_other", "_archive"])
    out = []
    def scan_error(error):
        raise error  # сбой обхода не должен выглядеть как «всё чисто»

    for current, dirs, files in os.walk(root, onerror=scan_error, followlinks=False):
        names = {name.casefold(): name for name in files}
        current_path = Path(current)
        container = current_path == root or current_path.name in containers
        if not container and ("claude.md" in names or "agents.md" in names
                              or ".git" in dirs or ".git" in names):
            dirs[:] = []
        dirs[:] = sorted(d for d in dirs if d.casefold() not in SKIP_DIRS
                         and not (current_path / d).is_symlink()
                         and not os.path.isjunction(current_path / d))
        if "claude.md" in names or "agents.md" in names:
            src = current_path / names.get("claude.md", "CLAUDE.md")
            dst = current_path / names.get("agents.md", "AGENTS.md")
            if src.is_symlink() or dst.is_symlink():
                raise ValueError("Instruction symlink: %s" % current)
            # CLAUDE.md = "@AGENTS.md" — это обёртка-импорт чужого репозитория (MindeMap).
            # Правила живут в AGENTS.md, и перезаписывать обёртку копией нельзя: так чужие
            # инструкции теряют вид, который ожидает их хозяин. Не трогаем.
            if src.exists() and src.read_text(encoding="utf-8-sig").strip() == "@AGENTS.md":
                continue
            # Проект живёт только с AGENTS.md (Codex-only): заводим ему CLAUDE.md один раз.
            if not src.exists():
                if not dst.is_file():
                    raise FileNotFoundError(dst)
                out.append((dst, src))
            else:
                if any(line.strip() in ("@AGENTS.md", "@./AGENTS.md")
                       for line in src.read_text(encoding="utf-8-sig").splitlines()):
                    raise ValueError("Mixed AGENTS import requires manual merge: %s" % src)
                out.append((src, dst))
    return out


def sync_projects(cfg, check, dry):
    drift = 0
    for src, dst in project_pairs(cfg):
        try:
            want = src.read_bytes()
        except OSError as exc:
            print("sync_rules: проектные правила не прочитаны: %s (%s)" % (src, type(exc).__name__))
            continue
        try:
            have = dst.read_bytes()
        except OSError:
            have = None          # файла ещё нет — это не ошибка, а первая синхронизация
        if have == want:
            continue
        drift += 1
        print(("разошлось: " if check else "обновлено: ") + str(dst))
        if not check and not dry:
            replace_with_backup(dst, want, have)
    return drift


def main(argv):
    check = "--check" in argv
    dry = "--dry-run" in argv
    no_projects = "--no-projects" in argv
    no_skills = "--no-skills" in argv
    only = None
    for i, arg in enumerate(argv):
        if arg == "--only" and i + 1 < len(argv):
            only = argv[i + 1]
    cfg = load_config()
    if not cfg:
        # Без настроек пути к памяти неизвестны: тихо разложить «правила без оглавления» нельзя.
        print("sync_rules: не найдены настройки memory-kit.json (канон или папка агента)")
        return 2
    # DSH читает и ~/.dsh/AGENTS.md, и ~/.agents/AGENTS.md. Второй не создаём сами,
    # но если он появился и непуст — контекст удвоится. Переименовывать чужие правила
    # без спроса нельзя, поэтому останавливаемся и говорим прямо.
    stray = os.path.join(os.path.expanduser("~"), ".agents", "AGENTS.md")
    try:
        if os.path.getsize(stray) > 0:
            print("sync_rules: найден непустой %s — DSH читает его вместе с ~/.dsh/AGENTS.md." % stray)
            print("Убери или очисти этот файл: правила продублируются. Автоматически не трогаю.")
            return 4
    except OSError:
        pass
    source = rules_source(cfg)
    try:
        text = Path(source).read_text(encoding="utf-8")
    except OSError:
        print("sync_rules: нет источника правил: %s" % source)
        return 2

    drift = 0
    limit = codex_max_bytes(cfg)
    plan = {}
    for name in harnesses(cfg):
        if only and name != only:
            continue
        plan[name] = render(cfg, name, text)

    # Лимит проверяется до записи: иначе останутся новые правила при ошибке и несинхронизированные навыки.
    if "codex" in plan and len(plan["codex"]) > limit:
        print("sync_rules: AGENTS.md Codex %d байт > лимита %d — подними project_doc_max_bytes"
              % (len(plan["codex"]), limit))
        return 3
    if "codex" in plan:
        # Codex складывает глобальный файл с корневым AGENTS.md. Превышение суммы
        # не доказано как обрезка (замер 13.12: 140 КБ загрузились целиком), но
        # предупредить дешевле, чем ловить пропавший хвост правил.
        root_rules = os.path.join(expand(cfg.get("root") or ""), "AGENTS.md") if cfg.get("root") else ""
        total = len(plan["codex"]) + (os.path.getsize(root_rules) if root_rules and os.path.exists(root_rules) else 0)
        if total > limit:
            print("sync_rules: предупреждение — цепочка Codex %d байт > %d (глобальный + корневой). "
                  "Обрезка не подтверждена, но проверь хвост правил." % (total, limit))

    for name, want in plan.items():
        dst = target_path(cfg, name)
        try:
            have = Path(dst).read_bytes()
        except OSError:
            have = None
        if have == want:
            continue
        drift += 1
        print(("разошлось: " if check else "обновлено: ") + dst)
        if not check and not dry:
            replace_with_backup(dst, want, have)

    if only or no_projects:
        pass
    else:
        drift += sync_projects(cfg, check, dry)
    # Навыки — не область Memory Kit (ревью 13.12): их раскладка осталась за старым
    # sync_agents.py, пока он не снят. Включается явным флагом --skills.
    if "--skills" in argv and not only:
        drift += skill_sync(cfg, check, dry)

    if drift and check:
        print("sync_rules: расхождений %d" % drift)
        return 1
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except Exception as exc:              # хук не имеет права ронять работу
        sys.stderr.write("sync_rules: %s\n" % type(exc).__name__)
        sys.exit(1)
