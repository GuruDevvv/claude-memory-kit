#!/usr/bin/env node
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { execFileSync, spawn } = require('node:child_process');

const claudeDir = path.join(os.homedir(), '.claude');
const codexDir = path.join(os.homedir(), '.codex');
const kit = require(path.join(__dirname, 'kit.js'));
const configLib = require(path.join(__dirname, 'config.js'));
// Общий конфиг важнее папки Codex: Antigravity — отдельный харнес, а не приложение к Codex.
const configPath = process.argv[2] || process.env.MEMORY_KIT_ANTIGRAVITY_CONFIG ||
  configLib.configPath(path.join(__dirname, '..')) || path.join(codexDir, 'memory-kit.json');
const config = JSON.parse(fs.readFileSync(configPath, 'utf8').replace(/^\uFEFF/, ''));

/** Уход за памятью: у Antigravity событие Stop, хук конца хода сам ничего не пересобирает. */
function spawnUpkeep() {
  try {
    const kit = config.kit_dir || path.join(os.homedir(), '.claude');
    const script = path.join(String(kit), 'scripts', 'upkeep.py');
    if (!fs.existsSync(script)) return;
    const child = spawn(process.env.DSH_PYTHON || 'python', [script], {
      detached: true, stdio: 'ignore', windowsHide: true,
      env: { ...process.env, MEMORY_KIT_CONFIG: configPath },
    });
    child.unref();
  } catch {
    // уход не должен мешать концу хода
  }
}

function projectFor(cwd) {
  const project = kit.projectDir(config, cwd);
  if (!kit.samePath(project, cwd) || fs.existsSync(path.join(project, 'HANDOFF.md'))) {
    return project;
  }
  try {
    return execFileSync('git', ['rev-parse', '--show-toplevel'], {
      cwd, encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'], timeout: 1500, windowsHide: true,
    }).trim() || project;
  } catch {
    return project;
  }
}

function sessionRules(project) {
  const sources = [
    config.agent_rules,
    config.rules,
    path.join(os.homedir(), '.agent-memory', 'RULES.md'),
    path.join(claudeDir, 'CLAUDE.md'),
  ].filter(Boolean);
  const found = sources.find(candidate => {
    try {
      return fs.statSync(candidate).isFile();
    } catch {
      return false;
    }
  });
  if (!found) throw new Error('Memory Kit: ни RULES.md, ни CLAUDE.md не найдены');
  const rules = fs.readFileSync(found, 'utf8');
  const stop = /^## Завершение сессии[^\r\n]*[\r\n]+([\s\S]*?)(?=^## |(?![\s\S]))/m.exec(rules);
  if (!stop) throw new Error('Memory Kit closing instructions are missing from CLAUDE.md');
  return [
    'Здесь действует общий порядок закрытия сессии Memory Kit для Antigravity.',
    `Текущий проект: ${project}`,
    `Записка проекта: ${path.join(project, 'HANDOFF.md')}`,
    `Общий журнал этого проекта: ${kit.journalFile(config, project)}`,
    'На отдельное сообщение «стоп» выполни порядок ниже. Если шаг заблокирован правами или недоступен, назови его и причину в итоговом отчёте. Действуют обычные права доступа Antigravity.',
    stop[1].trim(),
  ].join('\n\n');
}

function recentTurn(transcriptPath) {
  if (!transcriptPath) return [];
  let fd;
  try {
    fd = fs.openSync(transcriptPath, 'r');
    const size = fs.fstatSync(fd).size;
    const tail = Buffer.alloc(Math.min(size, 600_000));
    fs.readSync(fd, tail, 0, tail.length, size - tail.length);
    const turn = [];
    for (const line of tail.toString('utf8').trimEnd().split('\n').reverse()) {
      try {
        const row = JSON.parse(line);
        turn.unshift(row);
        if (row.type === 'USER_INPUT' && row.source === 'USER_EXPLICIT') return turn;
      } catch {
        // The transcript can end with a partially written line.
      }
    }
    return [];
  } catch {
    return [];
  } finally {
    if (fd !== undefined) fs.closeSync(fd);
  }
}

function checkStop(event, project) {
  const stopWords = config.stop_words || ['стоп', 'всё', 'все', 'завершай', 'пока', 'stop'];
  const input = String(event.lastUserInput || '').trim().toLowerCase().replace(/[.!…]+$/, '');
  if (!stopWords.includes(input) || event.continuationActive ||
      event.fullyIdle === false || event.terminationReason !== 'NO_TOOL_CALL') {
    return { decision: 'allow' };
  }

  const turn = recentTurn(event.transcriptPath);
  const started = Date.parse(turn[0]?.created_at);
  const needsAttention = [];
  const note = path.join(project, 'HANDOFF.md');
  const journal = kit.journalFile(config, project);
  for (const file of [note, journal]) {
    try {
      const { mtimeMs } = fs.statSync(file);
      if (Number.isFinite(started) && mtimeMs < started) needsAttention.push(`Обнови ${file}.`);
    } catch {
      needsAttention.push(`Создай ${file}.`);
    }
  }
  try {
    if (fs.readFileSync(note, 'utf8').length > (config.handoff_max || 5000)) {
      needsAttention.push('Сократи HANDOFF.md до 5 000 знаков.');
    }
  } catch {
    // Missing notes are already included above.
  }
  const finalMessage = turn.filter(row => row.type === 'PLANNER_RESPONSE' && !row.tool_calls?.length).at(-1);
  if (!/^##[ \t]+Промпт[ \t]*$/imu.test(finalMessage?.content || '')) {
    needsAttention.push('В итоговом ответе добавь раздел «## Промпт».');
  }
  return needsAttention.length ? {
    decision: 'continue',
    reason: [sessionRules(project), 'Проверка Memory Kit ещё видит незавершённые шаги:', ...needsAttention].join('\n'),
  } : { decision: 'allow' };
}

if (process.argv[3] === '--context') {
  kit.loadConfig = () => ({
    ...config,
    tool: 'antigravity',
    sync_on_start: false,
    start_max_chars: 0,
    index_in_rules: false,
    inject_project_index: Boolean(config.projects_dir),
    kit_dir: undefined,
  });
  require('./session-start-context.js');
} else {
  const event = JSON.parse(fs.readFileSync(0, 'utf8'));
  const cwd = event.cwd || event.workspacePaths?.[0];
  if (!cwd || !path.isAbsolute(cwd)) {
    console.log(JSON.stringify(event.hookEventName === 'Stop' ? { decision: 'allow' } : {}));
  } else {
    const project = projectFor(cwd);
    if (event.hookEventName === 'SessionStart') {
      const result = execFileSync(process.execPath, [__filename, configPath, '--context'], {
        cwd: project, encoding: 'utf8', timeout: 5000, windowsHide: true,
      });
      const { additionalContext } = JSON.parse(result).hookSpecificOutput;
      const systemMessage = sessionRules(project) + '\n\n' + additionalContext;
      console.log(JSON.stringify({ injectSteps: [{ systemMessage: { systemMessage } }] }));
    } else if (event.hookEventName === 'Stop') {
      spawnUpkeep();
      console.log(JSON.stringify(checkStop(event, project)));
    }
  }
}
