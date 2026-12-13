// Проверка плагина без живого агента: поддельные ctx и agent, своя папка проекта.
// Запуск: node test-plugin.mjs
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import assert from 'node:assert';
import { apply } from './index.js';

const box = fs.mkdtempSync(path.join(os.tmpdir(), 'mkp-'));
const project = path.join(box, 'work', 'Demo');
const central = path.join(box, 'central');
fs.mkdirSync(project, { recursive: true });
fs.mkdirSync(path.join(central, 'projects'), { recursive: true });
const noteFile = path.join(project, 'HANDOFF.md');
const journalFile = path.join(central, 'projects', 'Demo.md');
fs.writeFileSync(noteFile, '# HANDOFF — Demo\nстарая записка\n');
fs.writeFileSync(journalFile, '# Журнал\n\n## [2026-01-01 10:00]\nстарая запись\n');
fs.writeFileSync(path.join(central, 'MEMORY.md'), '# Память\n\n## Всегда\n\n- правило\n');
const cfgPath = path.join(box, 'memory-kit.json');
const hookPath = path.join(box, 'session-start-context.js');
fs.writeFileSync(hookPath, 'process.stdout.write(JSON.stringify({hookSpecificOutput:{additionalContext:'
  + '"memory-kit: хуки работают\\n\\nСТУБ-КОНТЕКСТ: записка и журнал"}}));');
fs.writeFileSync(cfgPath, JSON.stringify({
  root: path.join(box, 'work'), central, projects_dir: path.join(box, 'projects'),
  hook: hookPath,
}));

function makeEnv() {
  const handlers = {};
  const ctx = { on: (name, fn) => { handlers[name] = fn; }, workingDirectory: { get: () => project } };
  apply(ctx, { config: cfgPath });
  const injected = [];
  const steered = [];
  const agent = {
    session: { id: 'probe' },
    inject: async m => injected.push(m),
    followup: async () => { throw new Error('должен использоваться steer'); },
    steer: async m => steered.push(m),
  };
  return { handlers, agent, injected, steered };
}

const human = text => ({ content: [{ type: 'text', text }], source: { kind: 'user' } });
const service = text => ({ content: [{ type: 'text', text }], source: { kind: 'memory-kit' } });

// 1. инъекция контекста
{
  const { handlers, agent, injected } = makeEnv();
  await handlers['agent/created']({ agent });
  assert.strictEqual(injected.length, 1);
  const m = injected[0];
  assert.strictEqual(m.role, 'user');
  assert.ok(m.id, 'у сообщения есть id');
  assert.ok(m.content[0].text.includes('СТУБ-КОНТЕКСТ'), 'контекст пришёл из хука');
  assert.ok(m.content[0].text.includes('хуки работают'), 'метка хуков сохранена: иначе правила дадут ложную тревогу');
  await handlers['agent/created']({ agent });
  assert.strictEqual(injected.length, 1, 'повторной инъекции нет');
}

// 2. «стоп» без обновления — одно напоминание, второе молчит
{
  const { handlers, agent, steered } = makeEnv();
  handlers['agent/inbox/claimed']({ agent, message: human('стоп') });
  await handlers['agent/turn-stopping']({ agent });
  assert.strictEqual(steered.length, 1);
  assert.strictEqual(steered[0].role, 'user');
  assert.ok(steered[0].id);
  assert.ok(steered[0].content[0].text.includes('HANDOFF.md'));
  await handlers['agent/turn-stopping']({ agent });
  assert.strictEqual(steered.length, 1, 'повтор молчит');
}

// 3. новое «стоп» после продолжения — снова напоминание (счётчик на просьбу, не на агента)
{
  const { handlers, agent, steered } = makeEnv();
  handlers['agent/inbox/claimed']({ agent, message: human('стоп') });
  await handlers['agent/turn-stopping']({ agent });
  assert.strictEqual(steered.length, 1);
  await new Promise(resolve => setTimeout(resolve, 5));
  handlers['agent/inbox/claimed']({ agent, message: human('стоп') });
  await handlers['agent/turn-stopping']({ agent });
  assert.strictEqual(steered.length, 2, 'вторая просьба закрытия снова проверяется');
}

// 4. обновлена только записка — напоминание называет журнал
{
  const { handlers, agent, steered } = makeEnv();
  handlers['agent/inbox/claimed']({ agent, message: human('стоп') });
  fs.appendFileSync(noteFile, '\nдописано\n');
  await handlers['agent/turn-stopping']({ agent });
  assert.strictEqual(steered.length, 1);
  assert.ok(steered[0].content[0].text.includes('Demo.md'), 'назван журнал');
  assert.ok(!steered[0].content[0].text.includes('HANDOFF.md,'), 'записка не названа');
}

// 5. обновлены оба файла — молчание
{
  const { handlers, agent, steered } = makeEnv();
  handlers['agent/inbox/claimed']({ agent, message: human('стоп') });
  fs.appendFileSync(noteFile, '\nещё\n');
  fs.appendFileSync(journalFile, '\n\n## [2026-01-02]\nновая\n');
  await handlers['agent/turn-stopping']({ agent });
  assert.strictEqual(steered.length, 0);
}

// 6. служебное сообщение не считается просьбой человека
{
  const { handlers, agent, steered } = makeEnv();
  handlers['agent/inbox/claimed']({ agent, message: human('покажи файлы') });
  handlers['agent/inbox/claimed']({ agent, message: service('стоп') });
  await handlers['agent/turn-stopping']({ agent });
  assert.strictEqual(steered.length, 0, 'служебный текст не запускает закрытие');
}

// 7. пустая просьба не оставляет старую команду активной
{
  const { handlers, agent, steered } = makeEnv();
  handlers['agent/inbox/claimed']({ agent, message: human('стоп') });
  handlers['agent/inbox/claimed']({ agent, message: human('') });
  await handlers['agent/turn-stopping']({ agent });
  assert.strictEqual(steered.length, 0);
}

// 8. отмена (signal.aborted) — молчание
{
  const { handlers, agent, steered } = makeEnv();
  handlers['agent/inbox/claimed']({ agent, message: human('стоп') });
  await handlers['agent/turn-stopping']({ agent, signal: { aborted: true } });
  assert.strictEqual(steered.length, 0);
}

// 9. похожие фразы не считаются закрытием
for (const phrase of ['всё понял, делай дальше', 'Все тесты зелёные?', 'Пока не трогай прод', 'стоп, эту ветку не удаляй']) {
  const { handlers, agent, steered } = makeEnv();
  handlers['agent/inbox/claimed']({ agent, message: human(phrase) });
  await handlers['agent/turn-stopping']({ agent });
  assert.strictEqual(steered.length, 0, 'ложное срабатывание на: ' + phrase);
}

// 9b. команда узнаётся по смыслу и внутри фразы, а разговор о слове — нет (13.12.2026)
for (const phrase of ['спасибо, дальше сам — стоп', 'Стоп, дальше я сам', 'всё, завершаем сессию', 'хватит на сегодня']) {
  const { handlers, agent, steered } = makeEnv();
  handlers['agent/inbox/claimed']({ agent, message: human(phrase) });
  await handlers['agent/turn-stopping']({ agent });
  assert.strictEqual(steered.length, 1, 'должно закрывать сессию: ' + phrase);
}
for (const phrase of ['когда я пишу стоп в ответе, он должен срабатывать', 'у меня стоп-слово не срабатывает']) {
  const { handlers, agent, steered } = makeEnv();
  handlers['agent/inbox/claimed']({ agent, message: human(phrase) });
  await handlers['agent/turn-stopping']({ agent });
  assert.strictEqual(steered.length, 0, 'разговор о слове не закрывает сессию: ' + phrase);
}

// 10. задание подагента (agent-message) закрытием не считается
{
  const { handlers, agent, steered } = makeEnv();
  handlers['agent/inbox/claimed']({ agent, message: { content: [{ type: 'text', text: 'стоп' }], source: { kind: 'agent-message' } } });
  await handlers['agent/turn-stopping']({ agent });
  assert.strictEqual(steered.length, 0, 'подагент не закрывает сессию');
}

console.log('OK  все проверки плагина прошли');
fs.rmSync(box, { recursive: true, force: true });
