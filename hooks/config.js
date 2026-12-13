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
  const found = configPath(base);
  if (!found) return null;
  try {
    // PowerShell и Блокнот на Windows пишут BOM; JSON.parse на нём падает, хуки молча глохнут.
    return JSON.parse(fs.readFileSync(found, 'utf8').replace(/^\uFEFF/, ''));
  } catch {
    return null;
  }
}

module.exports = { candidates, configPath, load };
