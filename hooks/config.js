/**
 * Один загрузчик настроек memory-kit для хуков на Node.
 *
 * Порядок поиска:
 *   1. путь из переменной MEMORY_KIT_CONFIG;
 *   2. канонический ~/.agent-memory/memory-kit.json;
 *   3. <папка агента>/memory-kit.json (старая раскладка).
 *
 * Нет файла — load() вернёт null: вызывающий решает, молчать или сказать.
 */
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

function candidates(base) {
  const out = [];
  const env = process.env.MEMORY_KIT_CONFIG;
  if (env) out.push(env.replace(/^~(?=[\\/]|$)/, os.homedir()));
  out.push(path.join(os.homedir(), '.agent-memory', 'memory-kit.json'));
  if (base) out.push(path.join(base, 'memory-kit.json'));
  return out;
}

function configPath(base) {
  for (const candidate of candidates(base)) {
    try {
      if (fs.statSync(candidate).isFile()) return candidate;
    } catch {
      // Нет файла — пробуем следующий.
    }
  }
  return null;
}

function load(base) {
  const paths = candidates(base).filter(candidate => {
    try {
      return fs.statSync(candidate).isFile();
    } catch {
      return false;
    }
  });
  if (!paths.length) return null;
  let merged = null;
  // candidates идут от высшего приоритета к низшему: накладываем снизу вверх,
  // чтобы MEMORY_KIT_CONFIG и канон перекрывали настройки папки агента.
  for (const found of paths.slice().reverse()) {
    let data;
    try {
      // PowerShell и Блокнот на Windows пишут BOM; JSON.parse на нём падает, хуки молча глохнут.
      data = JSON.parse(fs.readFileSync(found, 'utf8').replace(/^\uFEFF/, ''));
    } catch {
      continue;
    }
    if (!data || typeof data !== 'object' || Array.isArray(data)) continue;
    // Общий конфиг — база, настройки агента ложатся поверх (у Codex свой лимит старта).
    merged = merged ? merge(merged, data) : data;
  }
  return merged;
}

function merge(base, over) {
  if (base && over && typeof base === 'object' && typeof over === 'object'
      && !Array.isArray(base) && !Array.isArray(over)) {
    const out = { ...base };
    for (const [key, value] of Object.entries(over)) {
      out[key] = base[key] && value && typeof base[key] === 'object' && typeof value === 'object'
        && !Array.isArray(base[key]) && !Array.isArray(value) ? merge(base[key], value) : value;
    }
    return out;
  }
  return over;
}

module.exports = { candidates, configPath, load };
