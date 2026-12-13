import crypto from 'node:crypto';
import { execFileSync, spawn } from 'node:child_process';
import fs from 'node:fs';
import { createRequire } from 'node:module';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

export const name = 'memory-kit';

export const inject = ['workingDirectory', 'agents'];

const CONTAINERS = ['_lab', '_other', '_archive'];
const STOP_WORDS = ['стоп', 'stop', 'всё', 'все', 'завершай', 'завершаем', 'заканчивай', 'пока'];
const MAX_NUDGES = 1;
const HOOK_TIMEOUT_MS = 15000;

const injected = new WeakSet();
const lastPrompt = new WeakMap();
const nudgeState = new WeakMap();
const LOG = path.join(os.tmpdir(), 'memory-kit-plugin.log');

// «Стоп» распознаём тем же кодом, что хуки набора (hooks/stop-intent.js): у DSH и Claude
// поведение должно совпадать. Плагин живёт в наборе, поэтому хуки лежат рядом.
const requireCjs = createRequire(import.meta.url);
let stopIntent = null;
for (const candidate of [
  // Сначала файл рядом с плагином (набор обновляем здесь), потом копия в папке агента.
  path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', 'hooks', 'stop-intent.js'),
  path.join(os.homedir(), '.claude', 'hooks', 'stop-intent.js'),
]) {
  try {
    stopIntent = requireCjs(candidate).isStopIntent;
    break;
  } catch {
    // нет файла — пробуем следующий путь, в крайнем случае останется точное совпадение
  }
}

/** Диагностика без содержимого памяти: только события, длины и имена ошибок. */
function log(...parts) {
  try {
    try {
      const stat = fs.statSync(LOG);
      if (stat.size > 256 * 1024) fs.renameSync(LOG, LOG + '.1');
    } catch {
      // лог ещё не создан
    }
    fs.appendFileSync(LOG, new Date().toISOString() + ' ' + parts.join(' ') + '\n');
  } catch {
    // лог не должен ломать работу
  }
}

function readJson(file) {
  try {
    return JSON.parse(fs.readFileSync(file, 'utf8').replace(/^\uFEFF/, ''));
  } catch {
    return null;
  }
}

function readText(file) {
  try {
    return fs.readFileSync(file, 'utf8');
  } catch {
    return '';
  }
}

function hashOf(file) {
  try {
    return crypto.createHash('sha256').update(fs.readFileSync(file)).digest('hex');
  } catch {
    return null;
  }
}

function findConfig(explicit) {
  const candidates = [
    explicit,
    process.env.MEMORY_KIT_CONFIG,
    path.join(os.homedir(), '.agent-memory', 'memory-kit.json'),
    path.join(os.homedir(), '.claude', 'memory-kit.json'),
    path.join(os.homedir(), '.codex', 'memory-kit.json'),
  ].filter(Boolean);
  for (const file of candidates) {
    const data = readJson(file);
    if (data) return { data, file };
  }
  return null;
}

/** Сообщение человека, а не служебная вставка плагина или харнеса. */
function isHumanMessage(message) {
  try {
    const kind = message && message.source && message.source.kind;
    // Только человек. Подагент получает задание как agent-message и закрывать сессию не вправе.
    return !kind || kind === 'user';
  } catch {
    return false;
  }
}

function messageText(message) {
  try {
    return (message.content || [])
      .filter(block => block && block.type === 'text')
      .map(block => block.text || '')
      .join(' ')
      .trim();
  } catch {
    return '';
  }
}

/** Журнал проекта: свой адрес из journal_path (строка или словарь), иначе central/projects. */
function journalPath(cfg, project) {
  const name = path.basename(project);
  let custom = cfg.journal_path;
  if (custom && typeof custom === 'object' && !Array.isArray(custom)) custom = custom[name];
  if (!custom) return path.join(String(cfg.central), 'projects', name + '.md');
  const resolved = String(custom).split('{project}').join(name)
    .replace(/^~(?=[\\/]|$)/, os.homedir());
  return path.resolve(project, resolved);
}

/** Уход за памятью: у DSH нет хука конца хода, оглавление пересобирает отдельный процесс. */
function spawnUpkeep(cfg, configFile) {
  try {
    const kit = cfg.kit_dir || path.join(os.homedir(), '.claude');
    const script = path.join(String(kit), 'scripts', 'upkeep.py');
    if (!fs.existsSync(script)) return;
    const env = { ...process.env };
    if (configFile) env.MEMORY_KIT_CONFIG = configFile;
    const child = spawn(process.env.DSH_PYTHON || 'python', [script], {
      detached: true, stdio: 'ignore', windowsHide: true, env,
    });
    child.unref();
  } catch {
    // уход не должен мешать сессии
  }
}

/**
 * «стоп», «СТОП!», «спасибо, дальше сам — стоп», «завершаем» — но не «покажи» и не
 * «слово «стоп» должно срабатывать»: команда узнаётся по смыслу, разговор о слове — нет.
 */
function isStopCommand(text) {
  if (stopIntent) {
    try {
      return stopIntent(text);
    } catch {
      // проверка не имеет права ломать сессию: ниже запасной путь
    }
  }
  const clean = String(text || '').toLowerCase().replace(/ё/g, 'е').trim();
  const bare = clean.replace(/[.!…,;:\s]+$/g, '').trim();
  return STOP_WORDS.includes(bare);
}

/** Ближайший HANDOFF.md. Контейнеры и корень проектов проектами не считаются. */
function findProject(cwd, root, containers) {
  const skip = new Set((containers || CONTAINERS).map(n => String(n).toLowerCase()));
  let dir = path.resolve(cwd);
  const start = dir;
  if (skip.has(path.basename(start).toLowerCase())) return null;
  for (let i = 0; i < 12; i += 1) {
    if (dir !== start && skip.has(path.basename(dir).toLowerCase())) break;
    if (root && path.resolve(dir) === path.resolve(root) && dir !== start) break;
    if (fs.existsSync(path.join(dir, 'HANDOFF.md'))) return dir;
    const up = path.dirname(dir);
    if (up === dir) break;
    dir = up;
  }
  return null;
}

/**
 * Контекст собирает хук набора, а не плагин: одна реализация на все харнесы.
 * Это тот же путь, что у Antigravity — адаптер оборачивает вывод session-start-context.js.
 */
function hookContext(cwd, cfg, configFile) {
  const candidates = [
    cfg.hook,
    path.join(os.homedir(), '.claude', 'hooks', 'session-start-context.js'),
    cfg.kit_dir ? path.join(String(cfg.kit_dir), 'hooks', 'session-start-context.js') : null,
  ].filter(Boolean);
  const hook = candidates.find(file => fs.existsSync(file));
  if (!hook) return '';
  const env = { ...process.env };
  if (configFile) env.MEMORY_KIT_CONFIG = configFile;
  try {
    const out = execFileSync(process.execPath, [hook], {
      cwd, env, encoding: 'utf8', timeout: HOOK_TIMEOUT_MS, windowsHide: true,
      stdio: ['ignore', 'pipe', 'ignore'],
    });
    const parsed = JSON.parse(out);
    // Метку «memory-kit: хуки работают» не вырезаем: в правилах есть приказ предупредить,
    // если её нет в контексте. Без метки каждая сессия начиналась бы с ложной тревоги.
    return (parsed.hookSpecificOutput && parsed.hookSpecificOutput.additionalContext) || '';
  } catch {
    return '';
  }
}

function message(id, text) {
  return {
    id,
    role: 'user',
    content: [{ type: 'text', text }],
    source: { kind: 'memory-kit' },
  };
}

/** Запомнить просьбу человека и снимок файлов на этот момент. */
function recordPrompt(agent, text, ctx, config) {
  if (!text) {
    lastPrompt.delete(agent);
    return;
  }
  const entry = { text, at: Date.now(), before: null };
  try {
    const found = findConfig(config.config);
    const cwd = found ? ctx.workingDirectory.get(agent.session) : null;
    const project = found && cwd ? findProject(cwd, found.data.root, found.data.containers) : null;
        if (project && found.data.central) {
          entry.before = {
            note: hashOf(path.join(project, 'HANDOFF.md')),
            journal: hashOf(journalPath(found.data, project)),
          };
    }
  } catch {
    entry.before = null;
  }
  lastPrompt.set(agent, entry);
}

export function apply(ctx, config = {}) {
  ctx.on('agent/created', async ({ agent }) => {
    try {
      if (!agent || injected.has(agent)) return;
      const found = findConfig(config.config);
      if (!found) return;
      let cwd;
      try {
        cwd = ctx.workingDirectory.get(agent.session);
      } catch {
        return;
      }
      if (!cwd) return;
      const context = hookContext(cwd, found.data, found.file).trim();
      log('created', String(agent.session && agent.session.id).slice(0, 8), cwd,
        'context=' + context.length);
      if (!context) return;
      injected.add(agent);
      await agent.inject(message('memory-kit-context-' + Date.now().toString(36), context));
    } catch (error) {
      log('error-created', error && error.name);
      // Память не должна мешать сессии.
    }
  });

  // Запоминаем только просьбы человека: служебные вставки не должны ни стирать,
  // ни подделывать команду закрытия.
  ctx.on('agent/inbox/claimed', ({ agent, message: claimed }) => {
    try {
      if (!isHumanMessage(claimed)) return;
      const text = messageText(claimed);
      log('claimed', 'kind=' + (claimed && claimed.source && claimed.source.kind),
        'len=' + text.length, 'stop=' + isStopCommand(text));
      recordPrompt(agent, text, ctx, config);
    } catch (error) {
      log('error-claimed', error && error.name);
      // Наблюдение не мешает приёму сообщений.
    }
  });

  // Просьба человека приходит и не через очередь (у подагента — сразу в шаг),
  // поэтому основной источник — событие сессии.
  ctx.on('session/event', (_session, event) => {
    try {
      const type = event && event.type;
      if (type === 'user/message') {
        const data = event.data || {};
        const inner = data.message || data;
        if (!isHumanMessage(inner)) return;
        const text = messageText(inner);
        if (!text) return; // служебные вставки и пустые просьбы команду закрытия не меняют
        log('user-message', 'kind=' + (inner.source && inner.source.kind),
          'len=' + text.length, 'stop=' + isStopCommand(text));
        const agent = ctx.agents.get(_session.id);
        if (agent) recordPrompt(agent, text, ctx, config);
      }
    } catch (error) {
      log('error-session-event', error && error.name);
    }
  });

  ctx.on('agent/turn-stopping', async ({ agent, signal }) => {
    try {
      if (!agent || (signal && signal.aborted)) return;
      const last = lastPrompt.get(agent);
      log('stopping', 'state=' + Boolean(last), 'before=' + Boolean(last && last.before),
        'stop=' + Boolean(last && isStopCommand(last.text)));
      // Уход за памятью запускаем в любом ходу: правки могли быть и без «стопа».
      const upkeepCfg = findConfig(config.config);
      if (upkeepCfg) spawnUpkeep(upkeepCfg.data, upkeepCfg.file);
      if (!last || !last.before || !isStopCommand(last.text)) return;
      const found = findConfig(config.config);
      if (!found) return;
      let cwd;
      try {
        cwd = ctx.workingDirectory.get(agent.session);
      } catch {
        return;
      }
      const project = cwd ? findProject(cwd, found.data.root, found.data.containers) : null;
      if (!project || !found.data.central) return;
      const note = path.join(project, 'HANDOFF.md');
      const journal = journalPath(found.data, project);
      const noteChanged = hashOf(note) !== last.before.note;
      const journalChanged = hashOf(journal) !== last.before.journal;
      log('compare', 'note=' + noteChanged, 'journal=' + journalChanged);
      if (noteChanged && journalChanged) return;

      const guard = nudgeState.get(agent);
      const key = String(last.at);
      const made = guard && guard.key === key ? guard.count : 0;
      if (made >= MAX_NUDGES) return;

      const missing = [];
      if (!noteChanged) missing.push(note);
      if (!journalChanged) missing.push(journal);
      await agent.steer(message('memory-kit-stop-' + key,
        'Memory Kit: сессию закрывают, но не обновлено: ' + missing.join(', ') + '. '
        + 'Обнови записку проекта и допиши запись в журнал, затем ответь коротко, что сделано. '
        + 'Если запись недоступна — назови причину.'));
      // Счётчик растёт только после успешной отправки: сбой не съедает попытку.
      nudgeState.set(agent, { key, count: made + 1 });
      log('nudged', key);
    } catch (error) {
      log('error-stopping', error && error.name);
      // Проверка не имеет права ломать конец хода.
    }
  });
}
