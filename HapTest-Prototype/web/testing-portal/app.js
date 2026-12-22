'use strict';
const $ = id => document.getElementById(id);
let state = { projects: [], runs: [], archivedReports: [], model: null }, selectedProject = '', selectedRecord = '', busy = false;
let reportKey = '', reportActions = [], reportChecks = [], stepIndex = -1, reportGeneration = 0;
let localDirty = false;
const visualSelections = new Map();
let followRepairRunId = '', modelIdDirty = false, modelOperation = '', modelFeedback = '', modelFeedbackError = false, lastModelCheck = null;
const defaultModel = 'gpt-5.4-2026-03-05';
const threeMode = 'three-device-pilot', dynamicMode = 'three-device-consistency';
function isDynamic(record) { return record?.testMode === dynamicMode; }
function isThree(record) { return [threeMode,dynamicMode].includes(record?.testMode); }
function renderMode() {
  const dynamic = $('test-mode').value === dynamicMode;
  const three = dynamic || $('test-mode').value === threeMode;
  const sequential = dynamic && $('execution-mode').value === 'sequential';
  $('execution-mode-field').hidden = !dynamic;
  $('execution-mode').disabled = busy || !!state.activeRunId;
  $('scope-text').textContent = three ? '三台真实API21设备：手机、平板、2in1。仅创建、保存、重开笔记；尚未接入模型修复。' : '固定API21手机八项Joplin业务任务。';
  $('test-disclosure').textContent = three ? '三端使用同一独立构建HAP，保留已有应用数据，新增唯一测试笔记。按业务步骤同步，三端分别保存真实截图。' : '手机八任务将重新安装应用并重置专用测试应用数据；每次运行独立保存证据。';
  $('device-details').textContent = three ? '复用已运行的三端配置；缺失时打开 Mate 70 Pro、HapTest_Tablet_API21、HapTest_PC_API21。核实实际API21、类型和端口后执行；遇到冲突报错，窗口保持打开。每次运行独立留证，同一时间只运行一个任务。' : '专用配置：HapTest_TestingFirst_API21；设备地址：127.0.0.1:15557。同一时间只运行一个测试任务。';
  document.querySelector('.model-panel').hidden = three || isThree(currentRecord());
  if (dynamic) { $('scope-text').textContent = '三端动态一致性探索：仅覆盖实际观测页面和控件，跳过未知或破坏性操作；不代表完整应用测试。'; $('test-disclosure').textContent = '同一独立构建HAP，动态生成检查点和冻结计划；仅安全导航，不自动修改业务数据。'; }
  if (sequential) {
    $('test-disclosure').textContent = '逐台分批采集：手机、平板、电脑轮流运行，当前实例关闭后再开下一台。共同安全路径、同源HAP与冻结计划保持一致；不是同时采集，不验证实时协同。';
    $('device-details').textContent = '逐台模式需要三种配置先处于关闭状态，不接管手动实例。每次仅启动一台并核实实际API21/类型/端口；完成后正常关闭本轮实例，关闭失败则停止，不强杀。已有数据保留，账号、网络和时间差异需审阅。';
  }
  renderLocal();
  $('test-mode').disabled = busy || !!state.activeRunId;
}
const phaseNames = { queued:'排队中', preparing:'准备源码', building:'构建应用', emulator:'准备模拟器', device:'准备设备', preparing_repair:'准备修复副本', installing:'安装应用', testing:'执行测试', awaiting_review:'等待人工审阅', awaiting_model_response:'旧版交接记录', model_generating:'GPT 生成修复', model_response_ready:'GPT 回复已保存', model_error:'GPT 调用失败', repair_started:'已建立修复复测', applying:'应用补丁', completed:'已完成', passed:'测试通过', error:'执行失败', interrupted:'运行中断' };
const checkNames = {'N01-create-save-reopen':'创建保存重开','N02-edit-restart':'编辑重启保留','N03-explicit-search':'标题正文搜索','N04-search-return-freshness':'返回搜索刷新','N05-delete-cancel':'取消删除','N06-delete-confirm':'确认删除清理','N07-trash-create-ownership':'回收站新建归属','N08-healthy-survival':'重启数据保留'};
const stages = [['preparing','准备'],['building','构建'],['emulator','设备'],['testing','测试'],['awaiting_review','审阅'],['model_generating','GPT 修复']];
function safeUrl(value) { if (!value || typeof value !== 'string') return ''; try { const url = new URL(value, location.origin); return url.origin === location.origin && !url.username && !url.password && (url.protocol === 'http:' || url.protocol === 'https:') ? url.href : ''; } catch { return ''; } }
function showError(error) { $('error-banner').textContent = error instanceof Error ? error.message : String(error); $('error-banner').hidden = false; }
async function api(path, options = {}) { const headers = new Headers(options.headers); if (options.method === 'POST') headers.set('X-HapTest-Token', state.csrfToken || ''); const response = await fetch(path, { ...options, headers, cache:'no-store' }); let result; try { result = await response.json(); } catch { throw new Error('本地服务没有返回有效数据，请检查服务日志。'); } if (!response.ok) throw new Error(result.error || `请求失败（${response.status}）`); return result; }
function post(path, body) { return api(path, { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body) }); }
function option(value, label) { const element = document.createElement('option'); element.value = value; element.textContent = label; return element; }
function currentRecord() { return selectedRecord.startsWith('archive:') ? state.archivedReports.find(item => `archive:${item.id}` === selectedRecord) : state.runs.find(item => item.id === selectedRecord); }
function hasPendingModelSettings() { return modelIdDirty || !!$('model-api-key').value; }
function usageSummary(usage) { if (!usage || typeof usage !== 'object') return ''; const values = [['input_tokens','prompt_tokens','输入'],['output_tokens','completion_tokens','输出'],['total_tokens','total_tokens','总计']].filter(([key,alias]) => (usage[key] ?? usage[alias]) != null).map(([key,alias,label]) => `${label} ${display(usage[key] ?? usage[alias])}`); return values.length ? `${values.join(' · ')} token` : display(usage); }
function renderModel() {
  const model = state.model;
  if (!modelIdDirty && document.activeElement !== $('model-id')) $('model-id').value = model?.model || defaultModel;
  const configured = !!model?.configured;
  let status = model ? (configured ? '已配置 · 尚未测试连接' : '未配置 API Key') : '正在读取配置…';
  if (configured && lastModelCheck && lastModelCheck.requestedModel === model.model) status = lastModelCheck.ok ? '已配置 · 上次连接测试通过' : '已配置 · 上次连接测试失败';
  if (modelOperation) status = ({ saving:'正在保存配置…', clearing:'正在清除密钥…', checking:'正在真实测试连接…' })[modelOperation];
  $('model-status').textContent = status;
  $('model-status').className = 'badge' + (!configured && model ? ' unconfigured' : configured && lastModelCheck?.ok === false ? ' error' : '');
  $('save-model-settings').disabled = busy || !model;
  $('clear-model-key').disabled = busy || !configured;
  $('check-model').disabled = busy || !configured || hasPendingModelSettings();
  $('check-model').title = hasPendingModelSettings() ? '请先保存输入的配置；测试使用本次服务已保存的模型和密钥。' : '向 OpenAI 发出一次真实的小型请求，按实际 token 计费。';
  $('model-api-key').disabled = busy;
  $('model-id').disabled = busy;
  $('model-feedback').textContent = hasPendingModelSettings() && !modelOperation ? '有未保存的配置。保存后可测试连接，并供下一次确认修复使用。' : modelFeedback || (configured ? '已保存配置；尚未因此发出 API 请求。连接测试由你手动触发。' : '请填写 API Key 并保存；没有密钥时无法调用 GPT 修复。');
  $('model-feedback').className = 'model-feedback muted' + (modelFeedbackError ? ' error' : '');
  $('model-service-details').textContent = model ? `提供方：${model.provider || '—'}\n官方端点：${model.endpoint || '—'}\n已保存模型：${model.model || '—'}\n最大输出：${model.maxOutputTokens ?? '—'} token · 超时：${model.timeoutSeconds ?? '—'} 秒\n密钥存储：${model.keyStorage || '—'}（密钥不会回传）` : '等待本地服务返回配置。';
}
function followRepairProgress() { if (!followRepairRunId) return; if (selectedRecord !== followRepairRunId) { followRepairRunId = ''; return; } const parent = state.runs.find(item => item.id === followRepairRunId); if (parent?.responseRunId && state.runs.some(item => item.id === parent.responseRunId)) { selectedRecord = parent.responseRunId; followRepairRunId = ''; reportKey = ''; } }
function pendingSettings(record) { return isDynamic(record) ? localDirty : hasPendingModelSettings(); }
function configuredModel(record) { return isDynamic(record) ? state.localModel?.configured : state.model?.configured; }
function downloadLink(id,value) { const url=safeUrl(value); $(id).hidden=!url; if(url) $(id).href=url; else $(id).removeAttribute('href'); }
function acceptanceLabel(record) {
 const acceptance=record?.acceptance;
 if(acceptance?.accepted===true) return '复测校验通过，仍需人工审阅';
 if(acceptance?.accepted===false) {
  const reason=acceptance.error || Object.entries(acceptance.guards || {}).filter(([,passed])=>passed===false).map(([name])=>name).join('、');
  return '复测校验未通过'+(reason ? `（${reason}）` : '');
 }
 return display(record?.acceptanceStatus || acceptance?.status || '尚未验证');
}
function renderLocal() {
 const model=state.localModel;
 $('local-panel').hidden=$('test-mode').value!==dynamicMode && !isDynamic(currentRecord());
 if(!localDirty) { $('local-provider').value=model?.provider || 'local'; $('local-endpoint').value=model?.endpoint || 'http://127.0.0.1:11435/api/chat'; $('local-protocol').value=model?.protocol || 'ollama'; $('local-model').value=model?.model || ''; $('local-vision').checked=!!model?.visionEnabled; $('local-timeout').value=model?.requestTimeoutSeconds ?? 180; $('relay-request-limit').value=model?.maxRequestsPerAction ?? 1; }
 const relay=$('local-provider').value==='deepseek-relay';
 $('relay-fields').hidden=!relay; $('relay-request-limit').disabled=!relay || busy;
 $('local-protocol').disabled=relay || busy; $('relay-api-key').disabled=!relay || busy;
 $('relay-clear-key').hidden=!relay; $('relay-clear-key').disabled=busy || localDirty || !model?.configured;
 $('local-saved-status').textContent=model ? `已保存：${model.provider==='deepseek-relay' ? 'DeepSeek中转（云端）' : '本地模型'} · ${model.model || '未选模型'} · ${model.configured ? '配置就绪，连接尚未由此验证' : '未配置完整，不能发送请求'}${model.provider==='deepseek-relay' ? ` · 每次最多${model.maxRequestsPerAction}请求；密钥仅服务内存` : ''}` : '等待服务配置';
 $('local-check').disabled=busy || localDirty || !model?.configured;
 document.querySelector('footer span').textContent = !$('local-panel').hidden ? `测试证据保存在本机；显式请求后相关源码或截图发送至${model?.provider === 'deepseek-relay' ? '指定DeepSeek中转站（云端计费）' : '已配置本地模型'}。视觉候选仍需人审。` : '历史手机模式可调用配置的云模型；确认前请核对报告与服务详情。';
 const project=state.projects.find(item=>item.id===selectedProject);
 $('preflight-info').textContent=project?.preflight ? `源码预检：${project.preflight.status}\n${(project.preflight.issues || []).map(issue=>`${issue.code}: ${issue.path || ''} ${issue.message}`).join('\n')}` : '等待源码预检';
 downloadLink('project-download',project?.sourceDownloadUrl);
 const record=currentRecord(); downloadLink('run-download',record?.sourceDownloadUrl);
 $('source-status').textContent=record ? `验收状态：${acceptanceLabel(record)}。下载源码不表示真实验收通过。` : '';
}
function renderProjects() { const select = $('project-select'); select.replaceChildren(); if (!state.projects.length) select.append(option('', '尚未载入项目')); for (const project of state.projects) select.append(option(project.id, project.name)); if (!state.projects.some(item => item.id === selectedProject)) selectedProject = state.projects.at(-1)?.id || ''; select.value = selectedProject; const project = state.projects.find(item => item.id === selectedProject); $('project-info').textContent = project ? `${project.supported ? '已适配' : '暂不支持'} · ${project.fileCount ?? '—'} 个文件\n${project.reason || project.bundle || ''}` : '上传 Harmony Stage 源码，或先载入示例。'; $('start-test').disabled = busy || ($('test-mode').value === dynamicMode && $('execution-mode').value === 'sequential' && !state.consistencyExecutionModes?.includes('sequential')) || ($('test-mode').value === dynamicMode && project?.preflight?.status !== 'ready') || !project?.supported || !!state.activeRunId; const active = state.runs.find(item => item.id === state.activeRunId); $('start-test').textContent = state.activeRunId ? (['model_generating','model_response_ready'].includes(active?.phase) ? (isDynamic(active) ? '模型修复正在进行…' : 'GPT 修复正在进行…') : '设备测试任务进行中…') : '开始测试 ↗'; $('source-zip').disabled = busy; $('load-sample').disabled = busy; }
function renderRecords() {
  const select = $('run-select'), mode = $('test-mode').value;
  select.replaceChildren(option('', '本模式尚无记录，可开始测试或选择历史记录'));
  for (const run of [...state.runs].reverse()) {
    const label = isDynamic(run) ? '动态一致性' : isThree(run) ? '旧三端固定试验' : '旧手机固定八项';
    select.append(option(run.id, `${label} · ${run.projectName || run.id} · ${phaseNames[run.phase] || run.phase}`));
  }
  for (const report of state.archivedReports) select.append(option(`archive:${report.id}`, report.name || `历史报告 · ${report.passed}/${report.total}`));
  if (!selectedRecord || !currentRecord()) {
    const matching = [...state.runs].reverse().filter(run => (run.testMode || 'phone') === mode);
    selectedRecord = matching.find(run => run.id === state.activeRunId)?.id || matching[0]?.id || '';
  }
  select.value = selectedRecord;
}
function normalizeChecks(checks) { if (Array.isArray(checks)) return checks; if (checks && typeof checks === 'object') return Object.entries(checks).map(([name, value]) => typeof value === 'object' && value !== null ? {name,...value} : { name, passed:value }); return []; }
function checkStatus(check) { const explicit = String(check.status ?? '').toLowerCase(); if (check.error || ['error','execution_error'].includes(explicit)) return 'error'; if (['unsupported','not_supported','skipped'].includes(explicit)) return 'unsupported'; if (['unknown','pending','incomplete','running','not_run'].includes(explicit)) return 'unknown'; const value = check.passed ?? check.pass ?? check.ok ?? check.success ?? check.status ?? check.result; if (value === true || ['pass','passed','ok','success'].includes(String(value).toLowerCase())) return 'pass'; if (value === false || ['fail','failed'].includes(String(value).toLowerCase())) return 'fail'; return 'unknown'; }
function display(value) { return value == null ? '' : typeof value === 'object' ? JSON.stringify(value) : String(value); }
function renderChecks(record) { const checks = isDynamic(record) ? normalizeChecks(record.checks) : normalizeChecks(record.checks).length ? normalizeChecks(record.checks) : reportChecks; $('checks-body').replaceChildren(); let passed = 0; for (const check of checks) { const row = document.createElement('tr'); const status = checkStatus(check); if (status === 'pass') passed++; const values = [(isDynamic(record) ? undefined : checkNames[check.id]) ?? check.name ?? check.title ?? check.id ?? check.check ?? '检查项', (isDynamic(record) ? {pass:'一致',fail:'存在差异',error:'无法比较',unsupported:'未探索',unknown:'无法比较'} : {pass:'通过',fail:'业务失败',error:'执行错误',unsupported:'不支持 / 未执行',unknown:'未完成 / 待确认'})[status], check.detail ?? check.details ?? check.message ?? check.reason ?? check.error ?? (Array.isArray(check.evidence) ? `${check.evidence.length} 份原始证据，见完整报告` : check.evidence) ?? '']; values.forEach((value,index) => { const cell = document.createElement('td'); cell.textContent = display(value); if (index === 0 && check.id) cell.title = check.id; if (index === 1) cell.className = status; row.append(cell); }); $('checks-body').append(row); } $('checks-empty').hidden = checks.length > 0; $('check-count').textContent = checks.length ? `${passed} / ${checks.length} ${isDynamic(record) ? '一致' : '通过'}` : ''; }
function screenshotFor(action, base) { const value = action.screenshotUrl ?? action.screenshot ?? action.screenshot_path ?? action.screenshotPath ?? action.image ?? action.png; if (typeof value !== 'string') return ''; try { return safeUrl(new URL(value.replaceAll('\\','/'), base).href); } catch { return ''; } }
function renderScreenshot() { const record = currentRecord(); if (!record) return; const action = reportActions[stepIndex]; const src = action?.resolvedScreenshot || safeUrl(record.latestScreenshotUrl); const img = $('step-image'); img.hidden = !src; $('screenshot-empty').hidden = !!src; if (src && img.getAttribute('src') !== src) img.src = src; if (!src) img.removeAttribute('src'); img.style.transform = $('flip-image').checked ? 'scaleY(-1)' : ''; $('raw-image-link').hidden = !src; if(src) $('raw-image-link').href = src; $('prev-step').disabled = stepIndex <= 0; $('next-step').disabled = stepIndex < 0 || stepIndex >= reportActions.length-1; $('step-count').textContent = reportActions.length ? `${stepIndex+1} / ${reportActions.length}` : record.actionsCount ? `${record.actionsCount} 次实际操作` : ''; $('step-label').textContent = action ? display(action.label ?? action.name ?? action.title ?? action.action ?? action.description ?? action.step ?? `步骤 ${stepIndex+1}`) : display(record.lastAction?.name ?? record.lastAction?.action ?? record.lastAction ?? ''); }
function renderReview(record, archived) {
  $('review-panel').hidden = archived;
  const canApprove = (!isThree(record) || isDynamic(record)) && !!record.canApprove && !['error','interrupted'].includes(record.phase);
  const canRetry = (!isThree(record) || isDynamic(record)) && !!record.canRetryModel;
  const unavailable = busy || !!state.activeRunId || !record.reportSha256 || pendingSettings(record);
  $('approve-report').hidden = !canApprove;
  $('approve-report').disabled = unavailable || !configuredModel(record);
  $('retry-model').hidden = !canRetry;
  $('retry-model').disabled = unavailable;
  $('repair-disclosure').hidden = !canApprove && !canRetry;
  $('open-retest').hidden = !record.responseRunId;
  $('open-retest').disabled = !state.runs.some(item => item.id === record.responseRunId);
  $('open-retest').title = record.responseRunId ? `复测轮：${record.responseRunId}` : '';
  let message = '测试运行期间持续保存证据；完成后在此审阅。';
  if (isThree(record)) message = '本轮仅验证真实手机、平板、2in1的创建、保存、重开笔记。请核对三端内容、原始截图与执行错误；尚未接入模型修复，本模式不发出GPT请求。';
  else if (record.responseRunId) message = '本轮已有修复后的复测记录。可打开新一轮查看实际进度、补丁验证和报告；本轮证据继续保留。';
  else if (record.phase === 'model_generating') message = '本轮报告已确认，本地服务正在调用 GPT 生成修复。收到补丁后将自动应用并复测，请等待实际结果。';
  else if (record.phase === 'model_response_ready') message = 'GPT 的实际回复已保存，本地服务正在衔接补丁应用与复测。';
  else if (record.phase === 'model_error') { const detail = record.modelError?.message || record.modelError?.error || record.modelError || record.error || record.stageMessage; message = `本次 GPT 修复未完成${detail ? `：${display(detail)}` : '，请查看执行日志'}\n不会自动重复请求；核对错误后可显式重试，重试可能再次计费。`; }
  else if (canApprove) message = !state.model?.configured ? '本轮存在业务检查失败。请先在上方配置 API Key，再核对报告并确认调用 GPT 修复。' : hasPendingModelSettings() ? '本轮存在业务检查失败。请先保存上方配置，再确认报告并调用 GPT 修复。' : `本轮存在业务检查失败。确认后将调用已保存的 ${state.model.model}，生成与本报告绑定的修复并自动复测。`;
  else if (record.phase === 'awaiting_model_response') message = '这是旧版人工交接记录，保留供历史查阅。当前工作台的新修复会在确认报告后自动调用已配置的 GPT API。';
  else if (['awaiting_review','passed','completed'].includes(record.phase)) message = '请核对本轮报告。全部检查通过时无需修复；执行错误需先排查运行环境。';
  else if (['error','interrupted'].includes(record.phase)) message = '本轮执行未完成，请查看实际错误与执行日志。未生成可批准的业务修复请求。';
  if (canRetry && !state.model?.configured) message += '\n当前未配置 API Key。服务可尝试恢复已保存的回复；如果需要新请求，会要求先配置密钥。';
  if (isDynamic(record)) message = '仅对实际探索状态比较三端观测；差异候选需要人工核对，不代表已确认业务缺陷。未知、破坏性或未探索状态见覆盖说明。本模式不发出模型请求。';
  if(isDynamic(record)) {
    message = record.responseRunId ? '修复后的复测记录已建立，请打开新一轮报告重新审阅。' : record.phase === 'model_error' ? `模型修复失败或弃权：${display(record.modelError || record.error || record.stageMessage)}。不会自动重复请求，可显式重试或恢复已保存回复。` : canApprove ? '请先核对实际差异与覆盖范围，再确认模型修复。未知、不完整或驱动失败不属于可修复应用缺陷；请先保存模型配置。' : '仅比较实际观测。空修改表示弃权，请核对覆盖范围和执行错误。';
    message = (record.executionMode === 'sequential' ? '逐台采集（非同时，不验证实时协同）。\n' : '三端并行采集。\n') + message;
    $('approve-report').textContent = '确认报告并调用模型修复'; $('retry-model').textContent = '重试 / 恢复模型修复（云端可能计费）';
    $('repair-disclosure').textContent = state.localModel?.provider==='deepseek-relay' ? `向指定DeepSeek中转站发送相关源码与证据，云端计费；本次最多${state.localModel.maxRequestsPerAction}个新请求，分批超限则首个请求前停止。复测保留原计划，每轮人审；失败不自动重试。` : '向已配置本地服务发送相关源码与证据；截图需启用视觉。复测保留原计划，每轮报告均需人工确认。失败不自动重试。';
  } else { $('approve-report').textContent = '确认报告并调用 GPT 修复'; $('retry-model').textContent = '重试 GPT 修复（可能再次计费）'; }
  $('review-message').textContent = message;
  const invocation = record.modelInvocation || record.invocation;
  const details = invocation && typeof invocation === 'object' ? [invocation.model || invocation.requestedModel ? `实际调用模型：${invocation.model || invocation.requestedModel}` : '', invocation.responseId ? `响应 ID：${invocation.responseId}` : '', invocation.usage ? `实际用量：${usageSummary(invocation.usage)}（金额未知）` : '', invocation.elapsedSeconds != null ? `请求耗时：${display(invocation.elapsedSeconds)} 秒` : ''].filter(Boolean).join('\n') : '';
  $('model-run-details').textContent = details;
  $('model-run-details').hidden = !details;
}
function renderThree(record) {
  const three = isThree(record);
  $('three-device-evidence').hidden = !three;
  $('phone-evidence').hidden = three;
  $('phone-evidence').parentElement.classList.toggle('three-checks', three);
  if (!three) return;
  $('three-device-scope').textContent = record.scope || '三端创建、保存、重开试验；尚未接入模型修复。';
  if (isDynamic(record)) {
    const omitted = record.coverage?.unexplored || [], points = record.steps?.length || 0;
    $('three-device-scope').textContent = `${record.scope || ''}\n已观察 ${points} 个检查点；${omitted.length} 项操作或路径未探索，不计为通过。`;
    if (omitted.length) {
      const details = document.createElement('details'), summary = document.createElement('summary'), list = document.createElement('ul');
      summary.textContent = '查看未探索项与原因'; details.append(summary, list);
      const reasons = {'depth bound':'达到探索深度上限','checkpoint bound':'达到检查点数量上限','unsafe':'可能修改数据或触发外部操作'};
      for (const item of omitted) { const row = document.createElement('li'); row.textContent = `${item.label || item.checkpoint || '未命名操作'}：${reasons[item.reason] || item.reason || '未具备可靠观测条件'}`; list.append(row); }
      $('three-device-scope').append(details);
    }
    if (record.planUrl) { const link=document.createElement('a'); link.href=safeUrl(record.planUrl); link.textContent='查看本轮检查计划'; $('three-device-scope').append(document.createElement('br'),link); }
  }
  const grid = $('three-device-grid'); grid.replaceChildren();
  for (const [role, label] of [['phone','手机'], ['tablet','平板'], ['2in1','电脑 / 2in1']]) {
    const device = record.threeDevices?.[role] || {};
    const card = document.createElement('section'), title = document.createElement('h3'), target = document.createElement('p'), content = document.createElement('pre');
    title.textContent = label; target.textContent = device.target || '等待实际设备观测'; target.className = 'muted';
    card.append(title, target);
    const url = safeUrl(device.screenshotUrl);
    if (url) { const link = document.createElement('a'), image = document.createElement('img'); link.href = url; link.target = '_blank'; link.rel = 'noopener'; image.src = url; image.alt = `${label}实际设备截图，垂直翻转预览`; image.addEventListener('error', () => { image.hidden = true; link.textContent = '截图暂时无法读取；打开原始证据'; }); link.append(image); card.append(link); }
    else { const empty = document.createElement('p'); empty.className = 'muted'; empty.textContent = '尚无实际截图'; card.append(empty); }
    content.textContent = device.finalContent ? JSON.stringify(device.finalContent, null, 2) : isDynamic(record) ? '实际探索证据与控件状态见完整报告。' : '等待重开后的实际标题与正文'; card.append(content); grid.append(card);
  }
  $('three-device-steps').replaceChildren();
  const names = {'install-start':'安装并启动', 'new-note':'创建笔记', 'same-title':'输入相同标题', 'same-body':'输入相同正文', 'save-return':'保存并返回', 'reopen-observe':'重开并观察'};
  for (const step of record.steps || []) { const item = document.createElement('li'); item.textContent = `${names[step.step] || step.step} · ${step.status === 'completed' ? '三端屏障完成' : step.status === 'error' ? '执行错误，已停止推进' : step.status || '等待'}`; $('three-device-steps').append(item); }
}
function renderLayout(record) {
  const layout = isDynamic(record) ? record.layout : null;
  $('layout-panel').hidden = !layout;
  if (!layout) return;
  const roles = {phone:'手机', tablet:'平板', '2in1':'电脑'}, counts = layout.counts || {};
  const states = {visible:'完整可见', 'partly-scrolled':'只露出一部分，需滚动', 'scrolled-out':'在屏幕外，需滚动', keyboard:'被软键盘遮住一部分', 'behind-keyboard':'被软键盘遮住', absent:'未出现', fault:'布局异常', unreadable:'边界无法读取'};
  const rules = {'outside-window':'超出窗口', clipped:'被裁切', collapsed:'塌缩', overlap:'与其他控件重叠', covered:'被遮挡'};
  $('layout-summary').textContent = `比较 ${layout.controls} 个控件：${counts.failed || 0} 项异常，${counts.review || 0} 项需人工判断${counts.error ? `，${counts.error} 项证据不足` : ''}。同一原因可能影响多个控件。`;
  const list = $('layout-findings'); list.replaceChildren();
  for (const finding of layout.findings || []) {
    const row = document.createElement('li');
    const where = finding.kind !== 'layout' ? finding.detail : Object.entries(roles).map(([role, name]) => {
      const item = finding.actual?.[role] || {}, hit = (item.findings || []).map(entry => rules[entry.rule] || entry.rule).join('、');
      return `${name}${hit || states[item.state] || item.state || '无记录'}`;
    }).join('；');
    row.textContent = `${finding.status === 'review' ? '待判断' : finding.status === 'error' ? '证据不足' : '异常'} · ${finding.page} · ${finding.label.slice(0, 60)}：${where}`;
    row.className = finding.status === 'failed' ? 'fail' : 'unknown';
    list.append(row);
  }
  $('layout-scope').textContent = layout.scope || '';
  $('layout-link').href = safeUrl(layout.url);
}
function renderVisual(record) {
  const panel = $('visual-review-panel');
  panel.hidden = !isDynamic(record);
  if (panel.hidden) return;
  const select = $('visual-checkpoint'), points = record.visualCheckpoints || [];
  const signature = JSON.stringify(points);
  if (select.dataset.signature !== signature) {
    const previous = select.value;
    select.replaceChildren(...points.map(point => option(point.id, point.label)));
    if (points.some(point => point.id === previous)) select.value = previous;
    select.dataset.signature = signature;
  }
  const settings = state.localModel || {};
  $('request-visual').disabled = busy || !!state.activeRunId || !state.visualReviewSupported || !record.canVisualReview || !settings.configured || !settings.visionEnabled || localDirty || !select.value;
  $('visual-feedback').textContent = !state.visualReviewSupported ? '当前服务尚未加载视觉复核功能；更新后端后可用。' : !settings.configured || !settings.visionEnabled ? '先保存支持视觉的模型设置并启用视觉输入。' : state.activeRunId ? '已有任务进行中，视觉请求与设备测试互斥。' : `只请求一次，复核选定检查点的三张原图；${settings.provider==='deepseek-relay' ? '发送至DeepSeek中转站，可能计费；' : ''}空候选不等于视觉通过，失败不会自动重试。`;
  const list = $('visual-results'); list.replaceChildren();
  for (const review of record.visualReviews || []) {
    const item = document.createElement('li');
    const result = review.result;
    item.textContent = `${review.checkpointId} · ${review.phase} · ${review.message || ''}`;
    if (result) {
      const summary = document.createElement('p');
      summary.textContent = result.findings.length ? `${result.findings.length}个待审阅候选，不代表已确认缺陷。` : '模型未提出候选；不证明没有视觉问题。';
      item.append(summary);
      if (result.readings?.length) {
        const readings = document.createElement('details'), title = document.createElement('summary');
        title.textContent = '模型读取文字：需对照原图，不代表已核实'; readings.append(title);
        for (const reading of result.readings) {
          const text = document.createElement('p');
          text.textContent = `${reading.anchor}：手机 ${reading.phone ?? '未读清'}；平板 ${reading.tablet ?? '未读清'}；电脑 ${reading['2in1'] ?? '未读清'}`;
          readings.append(text);
        }
        item.append(readings);
      }
      for (const finding of result.findings) {
        const description = document.createElement('p');
        description.textContent = `${finding.kind} · ${finding.anchor} · ${finding.affectedRoles.join('、')}：${finding.description} · 原图区域 ${JSON.stringify(finding.boxes)}`;
        item.append(description);
        if (review.canRepair) {
          const key = `${record.id}:${review.id}`, selected = visualSelections.get(key) || new Set();
          visualSelections.set(key, selected);
          const label = document.createElement('label'), checkbox = document.createElement('input');
          checkbox.type = 'checkbox'; checkbox.checked = selected.has(finding.id);
          checkbox.disabled = busy || !!state.activeRunId || localDirty;
          checkbox.addEventListener('change', () => { checkbox.checked ? selected.add(finding.id) : selected.delete(finding.id); renderVisual(currentRecord()); });
          label.append(checkbox, document.createTextNode('我已查看原图，确认此候选是需要修复的跨端差异'));
          item.append(label);
        }
      }
      if (review.canRepair) {
        const selected = visualSelections.get(`${record.id}:${review.id}`) || new Set();
        const repair = document.createElement('button'); repair.className = 'secondary';
        repair.textContent = '按已确认候选生成隔离补丁并复测';
        repair.disabled = busy || !!state.activeRunId || localDirty || !settings.configured || selected.size === 0;
        repair.addEventListener('click', () => action(async () => {
          await post(`/api/runs/${encodeURIComponent(record.id)}/approve`, {reportSha256:record.reportSha256,
            visual:{reviewId:review.id,candidateIds:[...selected]}});
          followRepairRunId = record.id;
        }));
        item.append(repair);
      }
      if (review.canConfirmFix) {
        const confirm = document.createElement('button'); confirm.className = 'secondary';
        confirm.textContent = '已检查复测三张原图，确认视觉差异已修复';
        confirm.disabled = busy || !!state.activeRunId;
        confirm.addEventListener('click', () => action(async () => {
          await post(`/api/runs/${encodeURIComponent(record.id)}/confirm-visual-fix`,
            {reportSha256:record.reportSha256,reviewId:review.id});
        }));
        item.append(confirm);
      }
      if (result.limitations.length) {
        const limitations = document.createElement('p'); limitations.textContent = '限制：'+result.limitations.join('；'); item.append(limitations);
      }
      const url = safeUrl(review.resultUrl);
      if (url) { const link = document.createElement('a'); link.href = url; link.textContent = '打开绑定证据的视觉报告'; link.target = '_blank'; link.rel = 'noopener'; item.append(link); }
    }
    list.append(item);
  }
}
function renderRun() {
  const record = currentRecord();
  $('empty-state').hidden = !!record;
  $('run-content').hidden = !record;
  if (!record) return;
  const archived = selectedRecord.startsWith('archive:');
  $('run-title').textContent = record.projectName || record.name || record.id;
  $('phase-badge').textContent = isDynamic(record) && ['model_generating','model_response_ready','model_error'].includes(record.phase) ? ({model_generating:'模型生成修复',model_response_ready:'模型回复已保存',model_error:'模型修复未完成'})[record.phase] : archived ? '历史报告' : phaseNames[record.phase] || record.phase || '未知状态';
  $('phase-badge').className = 'badge' + (['error','interrupted','model_error'].includes(record.phase) ? ' error' : '');
  $('stage-message').textContent = archived ? `${record.passed} / ${record.total} 项检查通过 · 已保存的真实测试证据` : record.stageMessage || '等待实际运行状态';
  const oldMode = !isDynamic(record) && $('test-mode').value === dynamicMode;
  $('historical-note').hidden = !archived && !oldMode;
  $('historical-note').textContent = oldMode ? '旧版固定用例记录，不能代表本轮动态一致性测试。' : '历史真实报告 · 不代表本次新运行的结果';
  $('stage-timeline').hidden = archived;
  $('stage-timeline').replaceChildren();
  let index = stages.findIndex(([key]) => key === record.phase);
  if (record.phase === 'installing' || record.phase === 'device') index = 2;
  if (record.phase === 'preparing_repair' || record.phase === 'applying') index = 0;
  if (record.phase === 'completed' || record.phase === 'passed') index = 4;
  if (['awaiting_model_response','model_error','model_response_ready'].includes(record.phase)) index = 5;
  if (record.responseRunId) index = stages.length;
  (isThree(record) && !isDynamic(record) ? stages.slice(0,5) : stages).forEach(([key,label], i) => { const li = document.createElement('li'); li.textContent = isDynamic(record) && key === 'model_generating' ? '模型修复' : label; li.className = i < index ? 'done' : i === index ? 'current' + (record.phase === 'model_error' ? ' error' : '') : ''; if(i === index) li.setAttribute('aria-current','step'); $('stage-timeline').append(li); });
  $('live-logs').textContent = Array.isArray(record.logTail) ? record.logTail.map(display).join('\n') || '暂无日志' : display(record.logTail) || '暂无日志';
  $('run-metadata').textContent = archived ? '历史存档，未启动新的设备测试。' : `运行：${record.id}${record.parentRunId ? ` · 上一轮：${record.parentRunId}` : ''}\n报告 SHA256：${record.reportSha256 || '报告生成后可见'}`;
  const url = safeUrl(record.reportUrl);
  $('report-details').hidden = !url;
  if (url) { $('report-link').href = url; const frameUrl = new URL(url); if(record.reportSha256) frameUrl.searchParams.set('report_sha256',record.reportSha256); const frameSource = frameUrl.href; if ($('report-frame').getAttribute('src') !== frameSource) $('report-frame').src = frameSource; } else $('report-frame').removeAttribute('src');
  renderChecks(record);
  renderMode();
  renderThree(record); renderLayout(record);
  renderReview(record,archived);
  renderVisual(record);
  renderScreenshot();
  loadReport(record);
}
async function loadReport(record) { const url = safeUrl(record.reportUrl); const key = `${selectedRecord}:${url}:${record.reportSha256 || ''}:${record.actionsCount || ''}`; if(key === reportKey) return; reportKey = key; const generation = ++reportGeneration; reportActions = []; reportChecks = []; stepIndex = -1; renderChecks(record); $('evidence-links').replaceChildren(); renderScreenshot(); if (!url) return; try { const jsonUrl = new URL('report.json',url); const response = await fetch(jsonUrl,{cache:'no-store'}); if(!response.ok) return; const data = await response.json(); if(generation !== reportGeneration) return; reportChecks = normalizeChecks(data.checks); reportActions = (Array.isArray(data.actions) ? data.actions : []).map(action => ({...action,resolvedScreenshot:screenshotFor(action,jsonUrl)})).filter(action => action.resolvedScreenshot); stepIndex = reportActions.length-1; for (const check of reportChecks) { for (const evidence of (Array.isArray(check.evidence) ? check.evidence : [])) { const href = safeUrl(new URL(evidence,jsonUrl).href); if(!href) continue; const li = document.createElement('li'), link = document.createElement('a'); link.href = href; link.target = '_blank'; link.rel = 'noopener'; link.textContent = `${check.id || check.name || '检查'} · ${evidence}`; li.append(link); $('evidence-links').append(li); } } for (const action of reportActions) { const li = document.createElement('li'), link = document.createElement('a'); link.href = action.resolvedScreenshot; link.target = '_blank'; link.rel = 'noopener'; link.textContent = display(action.label ?? action.name ?? action.action ?? action.description ?? `截图 ${$('evidence-links').children.length+1}`); li.append(link); $('evidence-links').append(li); } renderChecks(record); renderScreenshot(); } catch { /* Native report remains available even if supplementary JSON is unavailable. */ } }
async function refresh() { try { const next = await api('/api/state'); state = {...state,...next}; if(lastModelCheck && (!state.model?.configured || lastModelCheck.requestedModel !== state.model.model)) { lastModelCheck = null; modelFeedback = ''; modelFeedbackError = false; } $('connection').textContent = '● 本地服务已连接'; $('connection').style.color = 'var(--teal)'; followRepairProgress(); renderModel(); renderProjects(); renderRecords(); renderRun(); renderLocal(); } catch(error) { $('connection').textContent = '○ 本地服务暂时离线'; $('connection').style.color = 'var(--orange)'; showError(error); } }
async function action(task) { if(busy) return; busy = true; $('error-banner').hidden = true; renderModel(); renderProjects(); renderLocal(); if(currentRecord()) renderReview(currentRecord(),selectedRecord.startsWith('archive:')); try { await task(); await refresh(); } catch(error) { showError(error); } finally { busy = false; renderModel(); renderProjects(); renderLocal(); if(currentRecord()) renderReview(currentRecord(),selectedRecord.startsWith('archive:')); } }
$('model-settings').addEventListener('submit',event => { event.preventDefault(); action(async () => { modelOperation = 'saving'; renderModel(); try { const result = await post('/api/model/settings',{apiKey:$('model-api-key').value,model:$('model-id').value.trim()}); state.model = result.model; modelIdDirty = false; $('model-id').value = result.model.model; lastModelCheck = null; modelFeedbackError = false; modelFeedback = result.model.configured ? '配置已保存到本次服务，尚未验证连接。未因此发出 API 请求。' : '模型 ID 已保存；请配置 API Key 后再测试连接或确认修复。'; } catch(error) { modelFeedback = error.message; modelFeedbackError = true; throw error; } finally { $('model-api-key').value = ''; modelOperation = ''; renderModel(); } }); });
$('clear-model-key').addEventListener('click',() => action(async () => { modelOperation = 'clearing'; renderModel(); try { const result = await post('/api/model/settings',{clearKey:true}); state.model = result.model; lastModelCheck = null; modelFeedbackError = false; modelFeedback = result.model.configured ? '服务已处理清除请求；当前仍有可用密钥来源，请查看服务配置。' : '本次服务的密钥已清除。服务若使用环境变量启动，重启后会重新读取该变量。'; } catch(error) { modelFeedback = error.message; modelFeedbackError = true; throw error; } finally { $('model-api-key').value = ''; modelOperation = ''; renderModel(); } }));
$('check-model').addEventListener('click',() => { if(!state.model?.configured || hasPendingModelSettings()) return; const requestedModel = state.model.model; action(async () => { modelOperation = 'checking'; modelFeedbackError = false; modelFeedback = '正在向 OpenAI 发出一次真实的小型请求，请等待返回结果…'; renderModel(); try { const result = await post('/api/model/check',{}); const check = result.check ?? result; if(!check?.ok) throw new Error('连接测试未返回成功结果，请检查服务日志。'); lastModelCheck = {...check,requestedModel}; modelFeedbackError = false; modelFeedback = `本次连接测试通过 · 返回模型：${check.model || '未提供'}${check.responseId ? `\n响应 ID：${check.responseId}` : ''}${check.usage ? `\n实际用量：${usageSummary(check.usage)}（金额未知）` : '\n服务未返回用量，金额未知。'}`; } catch(error) { lastModelCheck = {ok:false,requestedModel}; modelFeedback = `连接测试失败：${error.message}`; modelFeedbackError = true; throw error; } finally { modelOperation = ''; renderModel(); } }); });
function modelInputChanged() { renderModel(); if(currentRecord()) renderReview(currentRecord(),selectedRecord.startsWith('archive:')); }
$('model-id').addEventListener('input',() => { modelIdDirty = $('model-id').value.trim() !== (state.model?.model || defaultModel); modelInputChanged(); });
$('model-api-key').addEventListener('input',modelInputChanged);
$('project-select').addEventListener('change',event => { selectedProject = event.target.value; renderProjects(); });
$('run-select').addEventListener('change',event => { selectedRecord = event.target.value; followRepairRunId = ''; reportKey = ''; renderRun(); });
$('source-zip').addEventListener('change',event => { const file = event.target.files[0]; if(!file) return; action(async () => { const result = await api('/api/projects',{method:'POST',headers:{'Content-Type':'application/zip','X-Filename':encodeURIComponent(file.name)},body:file}); selectedProject = result.project.id; }).finally(() => { event.target.value = ''; }); });
$('load-sample').addEventListener('click',() => action(async () => { const result = await post('/api/projects/sample',{}); selectedProject = result.project.id; }));
$('test-mode').addEventListener('change',() => { selectedRecord = ''; reportKey = ''; reportChecks = []; reportActions = []; reportGeneration++; renderRecords(); renderRun(); renderMode(); });
$('execution-mode').addEventListener('change',renderMode);
$('start-test').addEventListener('click',() => action(async () => { const result = await post('/api/runs',{projectId:selectedProject,testMode:$('test-mode').value,executionMode:$('test-mode').value===dynamicMode ? $('execution-mode').value : 'parallel'}); selectedRecord = result.run.id; }));
$('approve-report').addEventListener('click',() => { const record = currentRecord(); if(!record?.canApprove || !record.reportSha256 || !configuredModel(record) || pendingSettings(record)) return; action(async () => { await post(`/api/runs/${encodeURIComponent(record.id)}/approve`,{reportSha256:record.reportSha256}); if(selectedRecord === record.id) followRepairRunId = record.id; }); });
$('retry-model').addEventListener('click',() => { const record = currentRecord(); if(!record?.canRetryModel || !record.reportSha256 || pendingSettings(record)) return; action(async () => { await post(`/api/runs/${encodeURIComponent(record.id)}/retry-model`,{reportSha256:record.reportSha256}); if(selectedRecord === record.id) followRepairRunId = record.id; }); });
$('open-retest').addEventListener('click',() => { const record = currentRecord(); if(!record?.responseRunId || !state.runs.some(item => item.id === record.responseRunId)) return; selectedRecord = record.responseRunId; followRepairRunId = ''; reportKey = ''; renderRecords(); renderRun(); });
$('prev-step').addEventListener('click',() => { if(stepIndex>0) stepIndex--; renderScreenshot(); }); $('next-step').addEventListener('click',() => { if(stepIndex<reportActions.length-1) stepIndex++; renderScreenshot(); }); $('flip-image').addEventListener('change',renderScreenshot);
$('step-image').addEventListener('error',() => { $('step-image').hidden = true; $('screenshot-empty').hidden = false; $('screenshot-empty').textContent = '该截图暂时无法读取；请查看原始证据链接。'; });
$('request-visual').addEventListener('click',()=>{
  const record=currentRecord();
  if (!record || $('request-visual').disabled) return;
  action(async()=>{ await post(`/api/runs/${encodeURIComponent(record.id)}/visual-review`,{reportSha256:record.reportSha256,checkpointId:$('visual-checkpoint').value}); });
});
async function poll() { await refresh(); renderMode(); setTimeout(poll,2500); } poll();

$('local-settings').addEventListener('input',()=>{localDirty=true;renderLocal();if(currentRecord()){renderReview(currentRecord(),false);renderVisual(currentRecord());}});
$('local-provider').addEventListener('change',()=>{localDirty=true;const relay=$('local-provider').value==='deepseek-relay';$('local-endpoint').value=relay?'https://diandiangpt.top/v1/chat/completions':'http://127.0.0.1:11435/api/chat';$('local-protocol').value=relay?'openai-compatible':'ollama';$('local-model').value=relay?'DeepSeek-V4.1-Flash':'';$('local-vision').checked=false;$('relay-api-key').value='';$('local-feedback').textContent='提供方已切换，尚未保存或发出请求。';renderLocal();});
$('local-settings').addEventListener('submit',event=>{event.preventDefault();action(async()=>{const payload={provider:$('local-provider').value,endpoint:$('local-endpoint').value.trim(),protocol:$('local-protocol').value,model:$('local-model').value.trim(),visionEnabled:$('local-vision').checked,requestTimeoutSeconds:Number($('local-timeout').value)};if(payload.provider==='deepseek-relay'){payload.apiKey=$('relay-api-key').value;payload.maxRequestsPerAction=Number($('relay-request-limit').value);}try{const result=await post('/api/local-model/settings',payload);state.localModel=result.localModel;localDirty=false;$('local-feedback').textContent='配置已保存，尚未发出推理请求；连接测试需要手动点击。';}finally{$('relay-api-key').value='';renderLocal();}});});
$('relay-clear-key').addEventListener('click',()=>action(async()=>{const result=await post('/api/local-model/settings',{clearKey:true});state.localModel=result.localModel;$('relay-api-key').value='';$('local-feedback').textContent='中转密钥已清除，未发出推理请求。';renderLocal();}));
$('local-check').addEventListener('click',()=>action(async()=>{const result=await post('/api/local-model/check',{});$('local-feedback').textContent=display(result.check || result);}));
