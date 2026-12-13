# -*- coding: utf-8 -*-
"""Один загрузчик настроек memory-kit для скриптов и хуков.

Порядок поиска:
  1. путь из переменной MEMORY_KIT_CONFIG;
  2. канонический ~/.agent-memory/memory-kit.json;
  3. <папка агента>/memory-kit.json (старая раскладка).

Папка агента — родитель папки scripts или hooks, откуда запущен файл.
Нет файла — load() возвращает default, а load_or_none() возвращает None:
вызывающий решает, молчать или сказать.
"""
import json
import os


def base_dir(file_path):
    """Папка агента (или корень набора) для файла внутри scripts/ или hooks/."""
    return os.path.dirname(os.path.dirname(os.path.abspath(file_path)))


def candidates(base):
    out = []
    env = os.environ.get("MEMORY_KIT_CONFIG")
    if env:
        out.append(os.path.expanduser(env))
    out.append(os.path.join(os.path.expanduser("~"), ".agent-memory", "memory-kit.json"))
    if base:
        out.append(os.path.join(base, "memory-kit.json"))
    return out


def config_path(base):
    for path in candidates(base):
        if os.path.isfile(path):
            return path
    return None


def load(base, default=None):
    paths = [path for path in candidates(base) if os.path.isfile(path)]
    if not paths:
        return default
    merged = None
    # candidates идут от высшего приоритета к низшему, поэтому накладываем снизу вверх:
    # первый файл — база, последний (MEMORY_KIT_CONFIG) — победитель.
    for path in reversed(paths):
        try:
            # utf-8-sig: Блокнот и PowerShell любят писать BOM, а json.load на нём падает.
            with open(path, encoding="utf-8-sig") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            continue            # битый файл пропускаем, как это делает JS-загрузчик
        if not isinstance(data, dict):
            continue
        merged = data if merged is None else _merge(merged, data)
    return merged


def _merge(base, over):
    if isinstance(base, dict) and isinstance(over, dict):
        out = dict(base)
        for key, value in over.items():
            if isinstance(base.get(key), dict) and isinstance(value, dict):
                out[key] = _merge(base[key], value)
            else:
                out[key] = value
        return out
    return over


def load_or_none(base):
    try:
        return load(base)
    except Exception:
        return None


def norm(path):
    """Ключ сравнения путей: физический адрес и нижний регистр.

    Junction (NTFS) и симлинк на Windows не меняют строку пути, поэтому простое
    сравнение abspath даёт дубли: память находится и по старому, и по новому адресу.
    """
    try:
        return os.path.normcase(os.path.realpath(path))
    except Exception:
        return os.path.normcase(os.path.abspath(path))
