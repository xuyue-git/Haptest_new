'use strict';
const $ = id => document.getElementById(id);
const roles = {phone: '手机', tablet: '平板', '2in1': '电脑'};
let state = null, chosen = '', busy = false, shown = '';

function element(tag, text, name) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (name) node.className = name;
  return node;
}
function fail(message) {
  for (const id of ['error-banner', 'approve-error']) { $(id).textContent = message || ''; $(id).hidden = !message; }
}

async function post(path, body) {
  const response = await fetch(path, {method: 'POST', headers: {'Content-Type': 'application/json', 'X-HapTest-Token': state.csrfToken}, body: JSON.stringify(body)});
  const value = await response.json();
  if (!response.ok) throw new Error(value.error || '操作失败');
  return value;
}
async function action(work) {
  if (busy) return;
  busy = true; fail(''); render();
  try { await work(); await load(); } catch (error) { fail(error.message); } finally { busy = false; render(); }
}

function seen(text) {
  return text.replace(/off screen, its scroll container hides (\d+)px on the right/, '在屏幕外，要滑动才能看到')
    .replace(/cut off by (\d+)px on the right/, '右侧被截掉 $1 像素').replace('fully visible', '完整可见').replace('not on the page', '看不到');
}
function problem(row) {
  const role = roles[row.device] || '';
  if (row.task) return `功能测试没有通过：${row.task}`;
  if (row.buttons && /between/.test(row.observed)) return `${role}：按钮紧贴在一起，修改前的间距是 ${(row.observed.match(/first edit: (\d+)px/) || [])[1]} 像素`;
  if (row.buttons) return `${role}：按钮没有保持在一行`;
  if (row.button) return `${role}：“${row.button}” ${seen(row.observed)}`;
  return `“${row.control}” 出现新的布局问题`;
}

function renderRound(run, round) {
  const box = element('section', undefined, 'round');
  box.append(element('h3', round.number ? `第 ${round.number} 次修改` : '修改前'));
  const list = element('ul');
  if (round.number && round.usable === false) list.append(element('li', `回复不能用：${round.reason || ''}`));
  if (round.built === false) list.append(element('li', '编译失败'));
  for (const row of round.problems || []) list.append(element('li', problem(row)));
  if (round.problems && !round.problems.length) list.append(element('li', '布局检查和三端功能测试都通过'));
  if (list.childElementCount) box.append(list);
  if (round.edits.length) {
    const details = element('details'); details.append(element('summary', `改了 ${round.edits.length} 处代码`));
    for (const edit of round.edits) { const pair = element('div', undefined, 'change'); pair.append(element('pre', edit.old), element('pre', edit.new || '（删除）')); details.append(pair); }
    box.append(details);
  }
  if (round.pictures.length) {
    const shots = element('div', undefined, 'shots');
    for (const role of round.pictures) {
      const figure = element('figure'), image = element('img');
      image.src = `/repair-loop/${run.id}/${round.number}/${role}.png`; image.alt = `${roles[role]}编辑页上半部分截图`;
      const link = element('a'); link.href = image.src; link.target = '_blank'; link.rel = 'noopener'; link.append(image);
      figure.append(link, element('figcaption', `${roles[role]}（点击放大）`)); shots.append(figure);
    }
    box.append(shots);
  }
  return box;
}

function render() {
  if (!state) return;
  const run = state.run;
  $('detect').disabled = busy || Boolean(run && run.running);
  $('detect').textContent = run ? '重新检测' : '开始检测';
  const select = $('run-select');
  if (select.options.length !== state.runs.length || (select.options[0] || {}).value !== state.runs[0]) select.replaceChildren(...state.runs.map(name => new Option(name, name)));
  if (run) select.value = run.id;
  $('found').hidden = !(run && run.found);
  if (run && run.found) $('found-list').replaceChildren(...run.found.map(row => element('li', `“${row.button}”：` + Object.entries(roles).map(([role, name]) => `${name}${seen(row[role])}`).join('，'))));
  $('approve-panel').hidden = !run || !run.plan || Boolean(run.outcome) || run.rehearsal || run.running;
  if (run && run.plan) {
    const plan = run.plan, again = Boolean(run.approval);
    $('limits').textContent = `发送到 ${new URL(plan.endpoint).host}，模型 ${plan.model}。每次最多输出 ${plan.maxOutputTokens.toLocaleString()} token，不发送截图，第一次请求 ${plan.firstBodyBytes.toLocaleString()} 字节。没有收到回答时会停下，不自动重发。`;
    $('first-request').textContent = run.firstRequest.messages.map(m => `[${m.role}]\n${m.role === 'user' ? JSON.stringify(JSON.parse(m.content), null, 1).replaceAll('\\n', '\n') : m.content}`).join('\n\n');
    $('acceptance').replaceChildren(...(plan.acceptance || []).map(text => element('li', text)));
    $('requests').disabled = again; if (again) $('requests').value = String(run.approval.maxRequests);
    $('approve').textContent = again ? `继续（已用 ${run.requests} 次，共批准 ${run.approval.maxRequests} 次）` : '批准并开始';
  }
  $('approve').disabled = busy;
  $('key-state').textContent = state.keyReady ? '本次服务里已有 Key，可以留空' : '还没有填写 Key';
  $('progress-panel').hidden = !run || (!run.progress.length && !run.stopped);
  if (!run) return;
  const last = run.progress[run.progress.length-1];
  const outcome = run.outcome && {repaired: '已修好', 'budget-used': '次数用完，没有修好', abstained: '模型没有给出修改', 'needs-person': '需要人判断'}[run.outcome.status];
  $('badge').textContent = (run.rehearsal ? '离线演练 · ' : '') + (outcome || (run.running ? '运行中' : run.stopped ? '已停止' : '等待'));
  $('now').textContent = run.running && last ? `${last.text}（已发送 ${run.requests} 次请求）` : run.stopped && !run.outcome ? `停止原因：${run.stopped.error}` : last ? last.text : '';
  $('rehearsal-note').hidden = !run.rehearsal;
  $('hold-row').hidden = !run.running || !run.approval;
  $('hold').textContent = run.hold ? '取消停止，继续发送' : '停在下一次请求之前';
  $('log').replaceChildren(...run.progress.map(row => element('li', `${new Date(row.at).toLocaleTimeString('zh-CN')}　${row.text}`)));
  const now = JSON.stringify([run.id, run.rounds]);
  if (now !== shown) { shown = now; $('rounds').replaceChildren(...run.rounds.map(round => renderRound(run, round))); }
}

async function load() {
  const response = await fetch('/api/repair-loop' + (chosen ? '?run=' + chosen : ''));
  const value = await response.json();
  if (!response.ok) throw new Error(value.error);
  state = value; $('connection').textContent = '本地服务已连接'; render();
}

$('detect').addEventListener('click', () => action(async () => { chosen = (await post('/api/repair-loop/detect', {})).id; }));
$('run-select').addEventListener('change', event => { chosen = event.target.value; action(async () => {}); });
$('hold').addEventListener('click', () => action(() => post('/api/repair-loop/hold', {run: state.run.id, on: !state.run.hold})));
$('approve-form').addEventListener('submit', event => {
  event.preventDefault();
  const key = $('api-key').value.trim(); $('api-key').value = '';
  if (!key && !state.keyReady) { fail('Key 是空的，没有开始，也没有发送请求。请先把 Key 粘贴到上面的框里（Ctrl+V）。'); $('api-key').focus(); return; }
  action(async () => {
    if (key) await post('/api/local-model/settings', {provider: 'deepseek-relay', apiKey: key});
    await post('/api/repair-loop/approve', {run: state.run.id, firstBodySHA256: state.run.plan.firstBodySHA256, maxRequests: Number($('requests').value)});
  });
});
async function poll() {
  if (!busy) { try { await load(); } catch (error) { $('connection').textContent = '本地服务未连接'; } }
  setTimeout(poll, 4000);
}
poll();
