const byId = (id) => document.getElementById(id);
const bridge = window.AstrBotPluginView || window.AstrBotPluginPage;
const homeTab = byId('tab-home');
const manageTab = byId('tab-manage');
const settingsTab = byId('tab-settings');
const newButton = byId('new-report');
const refreshButton = byId('refresh-reports');
const reportList = byId('report-list');
const draftDialog = byId('new-report-dialog');
const draftForm = byId('report-form');
const draftFields = byId('draft-fields');
const messageSource = byId('message-source');
const groupFilter = byId('group-filter');
const groupOptions = byId('group-options');
const rangeKind = byId('range-kind');
const rangeDays = byId('range-days');
const rangeStart = byId('range-start');
const rangeEnd = byId('range-end');
const previewButton = byId('preview-report');
const generateButton = byId('generate-report');
const detailDialog = byId('report-detail-dialog');
const settingsForm = byId('settings-form');
const settingsFields = byId('settings-fields');
const providerInput = byId('provider-id');
const promptInput = byId('prompt');
const saveButton = byId('save-settings');
const manageForm = byId('manage-form');
const manageFields = byId('manage-fields');
const manageSource = byId('manage-source');
const manageGroup = byId('manage-group');
const manageStart = byId('manage-start');
const manageEnd = byId('manage-end');
const manageQuery = byId('manage-query');
const managedMessages = byId('managed-messages');
const manageExport = byId('manage-export');
const cleanupForm = byId('cleanup-form');
const cleanupFields = byId('cleanup-fields');
const cleanupDialog = byId('cleanup-dialog');
const cleanupPreviewButton = byId('cleanup-preview');
const cleanupConfirmButton = byId('cleanup-confirm');
const cleanupMode = byId('cleanup-mode');
const cleanupBefore = byId('cleanup-before');
const cleanupStart = byId('cleanup-start');
const cleanupEnd = byId('cleanup-end');
const tabs = [homeTab, manageTab, byId('tab-auto'), settingsTab];
const autoTabs = [byId('tab-auto-config'), byId('tab-auto-logs'), byId('tab-auto-issues'), byId('tab-auto-live'), byId('tab-auto-replay')];

const statusLabels = { running: '生成中', completed: '已完成', failed: '生成失败' };
function coverageExplanation(source) {
  return source === 'astrbot'
    ? 'AstrBot 历史需要事先启用消息持久化并已有留存记录，旧记录可能按配置滚动删除，无法确认所选时段的完整性；时间按入库时间统计。引用 astrbot-<id> 中的 id 是 AstrBot 核心数据库记录 ID，不是平台消息 ID。所选来源为空或不可用时不会自动切换来源。'
    : '插件归档仅反映本插件已知的采集时段，不保证包含群内全部历史消息；所选来源为空或不可用时不会自动切换来源。';
}

function sourceLabel(source) {
  if (source === undefined || source === 'plugin') return '插件归档';
  return source === 'astrbot' ? 'AstrBot 历史' : '未知来源';
}
const dayMs = 86_400_000;
const zone = { timeZone: 'Asia/Shanghai' };
const dateFormat = new Intl.DateTimeFormat('zh-CN', { ...zone, year: 'numeric', month: '2-digit', day: '2-digit' });
const timeFormat = new Intl.DateTimeFormat('zh-CN', { ...zone, hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' });
const numberFormat = new Intl.NumberFormat('zh-CN');

let bootstrap = null;
let reports = null;
let refreshing = false;
let listVersion = 0;
let pollTimer;
let detail = null;
let saving = false;
let creating = false;
let draftVersion = 0;
let previewRequest = null;
let preview = null;
const selectedGroups = new Set();
let managedVersion = 0;
let managedRequest = null;
let managedPage = null;
let cleanupVersion = 0;
let cleanupRequest = null;
let cleanupPreview = null;
let cleanupDeleting = false;

function node(tag, className = '', text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text != null) element.textContent = text;
  return element;
}

function showMessage(id, text = '') {
  const element = byId(id);
  element.textContent = text;
  element.hidden = !text;
}

function errorMessage(error) {
  return error?.message || '发生未知错误，请重试。';
}

function formatMoment(value, seconds = false) {
  const date = value instanceof Date ? value : new Date(value);
  const clock = timeFormat.format(date);
  return `${dateFormat.format(date)} ${seconds ? clock : clock.slice(0, 5)}`;
}

function timeRange(start, end, compact = false) {
  const startDate = new Date(start);
  const endDate = new Date(end);
  const midnight = (date) => date.getMilliseconds() === 0 && timeFormat.format(date) === '00:00:00';
  if (midnight(startDate) && midnight(endDate) && endDate > startDate) {
    const firstDay = dateFormat.format(startDate);
    const lastDay = dateFormat.format(new Date(endDate.getTime() - 1));
    return firstDay === lastDay ? firstDay : `${firstDay} 至 ${lastDay}`;
  }
  return `${formatMoment(startDate, !compact)} 至 ${formatMoment(endDate, !compact)}${compact ? '' : '（不含结束时刻）'}`;
}

function textCount(count) {
  return `${numberFormat.format(count)} 条文本`;
}

function statusBadge(status) {
  return Object.hasOwn(statusLabels, status) ? node('span', `badge ${status}`, statusLabels[status]) : node('span', 'badge', '未知状态');
}

function providerLabel(report) {
  return report.provider_label || report.provider_id || '未指定模型';
}

function groupDisplay({ key, label }) {
  const fallback = key.replace(':', ' · ');
  if (!label || label === fallback || label === key) {
    label = bootstrap?.groups.find(group => group.key === key)?.label;
  }
  return label && label !== fallback && label !== key ? `${label}（${key}）` : key;
}

function groupLabels(groups) {
  return groups.map(groupDisplay).join('、');
}

function selectTab(active, focus = false) {
  for (const tab of tabs.includes(active) ? tabs : autoTabs) {
    const selected = tab === active;
    tab.setAttribute('aria-selected', String(selected));
    tab.tabIndex = selected ? 0 : -1;
    byId(tab.getAttribute('aria-controls')).hidden = !selected;
  }
  if (focus) active.focus();
  syncAutoPanel();
}

for (const tab of [...tabs, ...autoTabs]) {
  const list = tabs.includes(tab) ? tabs : autoTabs;
  tab.addEventListener('click', () => selectTab(tab));
  tab.addEventListener('keydown', (event) => {
    const destination = {
      Home: list[0],
      End: list[list.length - 1],
      ArrowLeft: list[(list.indexOf(tab) + list.length - 1) % list.length],
      ArrowRight: list[(list.indexOf(tab) + 1) % list.length],
    }[event.key];
    if (!destination) return;
    event.preventDefault();
    selectTab(destination, true);
  });
}

function renderReports(nextReports) {
  const focusedId = document.activeElement?.dataset.reportId;
  let focusedRow;
  const fragment = document.createDocumentFragment();
  for (const report of nextReports) {
    const row = node('button', 'report-row');
    row.type = 'button';
    row.dataset.reportId = report.id;
    row.setAttribute('aria-haspopup', 'dialog');
    const groups = node('span', 'report-groups', groupLabels(report.groups));
    const metadata = node('span', 'report-meta', [sourceLabel(report.source), timeRange(report.start, report.end, true), textCount(report.count), providerLabel(report)].join(' · '));
    const chevron = node('span', 'report-chevron');
    chevron.setAttribute('aria-hidden', 'true');
    row.append(groups, metadata, statusBadge(report.status), chevron);
    const item = node('li');
    item.append(row);
    fragment.append(item);
    if (row.dataset.reportId === focusedId) focusedRow = row;
  }
  reportList.replaceChildren(fragment);
  const counter = byId('report-count');
  counter.textContent = `${numberFormat.format(nextReports.length)} 份`;
  counter.hidden = false;
  byId('report-empty').hidden = nextReports.length !== 0;
  reportList.hidden = nextReports.length === 0;
  focusedRow?.focus({ preventScroll: true });
}

function updateReports(nextReports) {
  if (JSON.stringify(nextReports) !== JSON.stringify(reports)) {
    renderReports(nextReports);
    reports = nextReports;
  }
}

function schedulePoll() {
  clearTimeout(pollTimer);
  if (reports?.some((report) => report.status === 'running') || detail?.report?.status === 'running') {
    pollTimer = setTimeout(() => refreshReports(), 2500);
  }
}

async function refreshReports() {
  if (refreshing) return;
  refreshing = true;
  clearTimeout(pollTimer);
  const version = listVersion;
  try {
    const result = await bridge.apiGet('reports');
    if (version === listVersion) updateReports(result.reports);
    showMessage('report-error');
  } catch (error) {
    showMessage('report-error', `无法刷新报告记录：${errorMessage(error)}`);
  } finally {
    byId('report-loading').hidden = true;
    refreshing = false;
    if (detailDialog.open && detail && (!detail.report || detail.report.status === 'running')) {
      void fetchDetail(detail);
    }
    schedulePoll();
  }
}

refreshButton.addEventListener('click', () => { void refreshReports(); });

function renderCoverage(coverage, source) {
  if (!coverage.length) return node('p', 'hint', '没有可显示的覆盖记录。');
  const list = node('ul', 'coverage-list');
  for (const group of coverage) {
    const item = node('li', 'coverage-item');
    const title = node('div', 'coverage-heading');
    title.append(node('strong', '', groupDisplay(group)), node('span', 'hint', textCount(group.count)));
    title.append(group.partial === null
      ? node('span', 'badge', '完整性未知')
      : node('span', group.partial ? 'badge partial' : 'badge completed', group.partial ? '采集覆盖不完整' : '已知时段已覆盖'));
    item.append(title);
    if (group.started_at) item.append(node('p', 'coverage-note', `开始采集：${formatMoment(group.started_at, true)}`));
    if (group.first_at) item.append(node('p', 'coverage-note', `${source === 'astrbot' ? '所选时段内首条留存文本（入库时间）' : '首条归档文本'}：${formatMoment(group.first_at, true)}`));
    if (group.note) item.append(node('p', 'coverage-note', group.note));
    if (group.gaps?.length) {
      const gaps = node('details', 'coverage-gaps');
      const intervals = node('ul');
      for (const gap of group.gaps) {
        intervals.append(node('li', '', `${formatMoment(gap.start, true)} 至 ${formatMoment(gap.end, true)}（不含结束时刻）`));
      }
      gaps.append(node('summary', '', `${group.gaps.length} 段未采集时段`), intervals);
      item.append(gaps);
    }
    list.append(item);
  }
  return list;
}

function renderDetail(report) {
  const content = byId('detail-content');
  const summary = node('dl', 'detail-meta');
  for (const [label, value] of [
    ['消息来源', sourceLabel(report.source)],
    ['群组', report.groups.map((group, i) => `G${i + 1}：${groupDisplay(group)}`).join('；')],
    ['报告模型', providerLabel(report)],
    ['时间范围（北京时间）', timeRange(report.start, report.end)],
    ['创建时间', formatMoment(report.created_at)],
    ['使用的消息', textCount(report.count)],
  ]) {
    const field = node('div');
    field.append(node('dt', '', label), node('dd', '', value));
    summary.append(field);
  }

  const message = node('section', 'detail-section');
  if (report.status === 'completed') {
    const body = node('pre', 'report-text', report.body || '报告正文为空。');
    body.id = 'report-body';
    message.append(node('h3', '', '报告正文'), body);
  } else if (report.status === 'failed') {
    const failure = node('p', 'notice', report.error || '服务未提供失败详情。');
    failure.id = 'detail-error';
    message.append(node('h3', '', '失败原因'), failure);
  } else {
    message.append(node('p', 'feedback', '报告正在生成，完成后会自动更新。'));
  }

  const coverage = node('section', 'detail-section');
  coverage.append(node('h3', '', '消息覆盖'), node('p', 'hint', coverageExplanation(report.source)), renderCoverage(report.coverage, report.source));
  const prompt = node('details', 'detail-section prompt-snapshot');
  prompt.append(node('summary', '', '本次报告使用的提示词'), node('pre', 'report-text', report.prompt || '未提供提示词。'));
  const status = statusBadge(report.status);
  status.id = 'detail-status';
  status.setAttribute('role', 'status');
  content.className = 'detail-stack';
  content.replaceChildren(status, summary, message, coverage, prompt);
  content.hidden = false;
}

async function fetchDetail(view) {
  if (view.loading) return;
  view.loading = true;
  byId('retry-detail').disabled = true;
  try {
    const report = await bridge.apiGet(`reports/${encodeURIComponent(view.id)}`);
    if (detail !== view || !detailDialog.open) return;
    if (JSON.stringify(report) !== JSON.stringify(view.report)) renderDetail(report);
    view.report = report;
    if (!refreshing && report.status === 'running') schedulePoll();
    byId('detail-request-error').hidden = true;
  } catch (error) {
    if (detail === view && detailDialog.open) {
      byId('detail-request-message').textContent = `无法读取报告：${errorMessage(error)}`;
      byId('detail-request-error').hidden = false;
    }
  } finally {
    view.loading = false;
    if (detail === view && detailDialog.open) {
      byId('detail-loading').hidden = true;
      byId('retry-detail').disabled = false;
    }
  }
}

reportList.addEventListener('click', (event) => {
  const row = event.target.closest('.report-row');
  if (!row) return;
  detail = { id: row.dataset.reportId, report: null, loading: false, row };
  byId('detail-content').hidden = true;
  byId('detail-request-error').hidden = true;
  byId('detail-loading').hidden = false;
  detailDialog.showModal();
  detailDialog.querySelector('.dialog-body').scrollTop = 0;
  void fetchDetail(detail);
});

byId('close-report-detail').addEventListener('click', () => detailDialog.close());
byId('retry-detail').addEventListener('click', () => { if (detail) void fetchDetail(detail); });
detailDialog.addEventListener('close', () => {
  if (detail && !detail.row.isConnected) {
    const replacement = Array.from(reportList.querySelectorAll('.report-row')).find((row) => row.dataset.reportId === detail.id);
    (replacement || refreshButton).focus({ preventScroll: true });
  }
  detail = null;
});

function renderGroups() {
  const search = groupFilter.value.trim().toLocaleLowerCase('zh-CN');
  const fragment = document.createDocumentFragment();
  const groups = bootstrap.groups;
  let visibleCount = 0;
  for (const group of groups) {
    const name = groupDisplay(group);
    if (search && !`${name} ${group.key}`.toLocaleLowerCase('zh-CN').includes(search)) continue;
    const label = node('label', 'group-option');
    label.title = group.key;
    const box = node('input');
    box.type = 'checkbox';
    box.name = 'group';
    box.value = group.key;
    box.checked = selectedGroups.has(group.key);
    label.append(box, node('span', '', name));
    fragment.append(label);
    visibleCount += 1;
  }
  groupOptions.replaceChildren(fragment);
  groupOptions.scrollTop = 0;
  showMessage('group-empty', visibleCount ? '' : groups.length ? '没有符合搜索条件的群组。' : '尚未配置采集群。请在 AstrBot 的插件配置中添加采集群并重载插件。');
}

function providerAvailable() {
  return bootstrap?.models.some((model) => model.id === bootstrap.settings.provider_id);
}

function generationBlocker() {
  if (creating) return '正在提交报告，请稍候。';
  if (previewRequest) return '正在读取消息，预览完成后即可生成。';
  if (!providerAvailable()) return '尚未保存可用的报告模型，请先到配置页选择模型并保存。';
  if (!preview) return '请先选择群组和时间，并点击「预览覆盖」。';
  if (!preview.count) return '所选范围没有可分析的文本，请调整来源、群组或时间。';
  return '';
}

function updateDraftActions() {
  previewButton.disabled = !selectedGroups.size || Boolean(previewRequest) || creating;
  previewButton.textContent = previewRequest ? '预览中…' : '预览覆盖';
  const blocker = generationBlocker();
  generateButton.disabled = Boolean(blocker);
  generateButton.textContent = creating ? '提交中…' : '生成报告';
  generateButton.title = blocker || '按当前留存文本生成报告，不要求完整覆盖。';
  byId('generation-hint').textContent = blocker || `可以基于 ${textCount(preview.count)} 生成报告；完整性未知或覆盖不完整只作提示，不阻止生成。`;
  byId('configure-report-model').hidden = providerAvailable() || creating;
}

function invalidatePreview() {
  draftVersion += 1;
  preview = null;
  byId('preview-result').hidden = true;
  showMessage('draft-error');
  showMessage('draft-status');
  updateDraftActions();
}

function updateRangeFields() {
  const days = rangeKind.value === 'days';
  const dates = rangeKind.value === 'dates';
  byId('range-days-field').hidden = !days;
  byId('range-dates-fields').hidden = !dates;
  rangeDays.disabled = !days;
  rangeStart.disabled = !dates;
  rangeEnd.disabled = !dates;
}

newButton.addEventListener('click', () => {
  draftForm.reset();
  messageSource.value = 'plugin';
  byId('message-source-note').textContent = coverageExplanation(messageSource.value);
  selectedGroups.clear();
  previewRequest = null;
  invalidatePreview();
  updateRangeFields();
  renderGroups();
  byId('group-count').textContent = '已选 0 个群组';
  draftDialog.showModal();
  draftDialog.querySelector('.dialog-body').scrollTop = 0;
});

byId('close-new-report').addEventListener('click', () => draftDialog.close());
draftDialog.addEventListener('cancel', (event) => { if (creating) event.preventDefault(); });
byId('configure-report-model').addEventListener('click', () => {
  draftDialog.close();
  selectTab(settingsTab, true);
});
groupFilter.addEventListener('input', renderGroups);
messageSource.addEventListener('change', () => {
  byId('message-source-note').textContent = coverageExplanation(messageSource.value);
  invalidatePreview();
});
groupOptions.addEventListener('change', (event) => {
  const box = event.target;
  if (box.name !== 'group') return;
  if (box.checked) selectedGroups.add(box.value);
  else selectedGroups.delete(box.value);
  byId('group-count').textContent = `已选 ${selectedGroups.size} 个群组`;
  invalidatePreview();
});
rangeKind.addEventListener('change', () => { updateRangeFields(); invalidatePreview(); });
for (const input of [rangeDays, rangeStart, rangeEnd]) input.addEventListener('input', invalidatePreview);

function draftPayload() {
  if (!selectedGroups.size || !draftForm.reportValidity()) return null;
  const kind = rangeKind.value;
  const range = { kind };
  if (kind === 'days') range.days = rangeDays.valueAsNumber;
  if (kind === 'dates') {
    range.start = rangeStart.value;
    range.end = rangeEnd.value;
    const length = (rangeEnd.valueAsNumber - rangeStart.valueAsNumber) / dayMs + 1;
    if (length < 1 || length > 366) {
      showMessage('draft-error', length < 1 ? '结束日期不能早于开始日期。' : '自定义时间范围不能超过 366 天。');
      rangeEnd.focus();
      return null;
    }
  }
  return { source: messageSource.value, groups: [...selectedGroups], range };
}

previewButton.addEventListener('click', async () => {
  if (previewRequest || creating) return;
  const payload = draftPayload();
  if (!payload) return;
  invalidatePreview();
  const request = { version: draftVersion };
  previewRequest = request;
  updateDraftActions();
  showMessage('draft-status', '正在检查所选群组的消息覆盖…');
  try {
    const result = await bridge.apiPost('preview', payload);
    if (draftVersion !== request.version || !draftDialog.open) return;
    byId('preview-count').textContent = textCount(result.count);
    byId('preview-range').textContent = `${sourceLabel(result.source)} · ${timeRange(result.start, result.end)} · 北京时间`;
    showMessage('preview-note', result.count === 0 ? '所选来源、群组和时段没有留存文本，不能生成报告；不会自动切换来源。' : '');
    byId('preview-coverage').replaceChildren(node('p', 'hint', coverageExplanation(result.source)), renderCoverage(result.coverage, result.source));
    byId('preview-result').hidden = false;
    preview = { payload, count: result.count };
    showMessage('draft-status', `覆盖预览已更新：${textCount(result.count)}。`);
    byId('preview-result').scrollIntoView({ block: 'nearest' });
  } catch (error) {
    if (draftVersion === request.version && draftDialog.open) {
      showMessage('draft-error', `无法预览覆盖：${errorMessage(error)}`);
      showMessage('draft-status');
    }
  } finally {
    if (previewRequest === request) {
      previewRequest = null;
      updateDraftActions();
    }
  }
});

draftForm.addEventListener('submit', async (event) => {
  event.preventDefault();
  const blocker = generationBlocker();
  if (blocker) {
    showMessage('draft-error', blocker);
    return;
  }
  creating = true;
  draftFields.disabled = true;
  byId('close-new-report').disabled = true;
  updateDraftActions();
  showMessage('draft-error');
  showMessage('draft-status', '正在提交报告任务…');
  try {
    const report = await bridge.apiPost('reports', preview.payload);
    listVersion += 1;
    updateReports([report, ...(reports || []).filter(({ id }) => id !== report.id)]);
    byId('report-loading').hidden = true;
    showMessage('report-error');
    showMessage('home-notice', '报告已提交，请在记录列表查看进度。');
    draftDialog.close();
    schedulePoll();
  } catch (error) {
    showMessage('draft-error', `无法创建报告：${errorMessage(error)}`);
    showMessage('draft-status');
  } finally {
    creating = false;
    draftFields.disabled = false;
    byId('close-new-report').disabled = false;
    updateDraftActions();
  }
});

function renderSettings() {
  const { models, settings } = bootstrap;
  const available = providerAvailable();
  let placeholder = '请选择模型';
  if (!models.length) placeholder = '没有可用模型';
  else if (settings.provider_id && !available) placeholder = '已保存的模型不可用，请重新选择';
  const option = new Option(placeholder, '');
  option.disabled = true;
  providerInput.replaceChildren(option, ...models.map((model) => new Option(model.label || model.id, model.id)));
  providerInput.value = available ? settings.provider_id : '';
  providerInput.required = true;
  promptInput.value = settings.prompt;
  byId('model-help').textContent = models.length ? '从 AstrBot 中已经配置的聊天模型里选择。' : '请先在 AstrBot 中配置聊天模型，再重新打开此页面。';
  settingsFields.disabled = false;
  saveButton.disabled = !models.length || !providerInput.value;
}

settingsForm.addEventListener('input', () => {
  if (saving) return;
  saveButton.disabled = !providerInput.value;
  byId('settings-status').textContent = '';
  showMessage('settings-error');
});

settingsForm.addEventListener('submit', async (event) => {
  event.preventDefault();
  if (saving || !providerInput.value) return;
  const payload = { provider_id: providerInput.value, prompt: promptInput.value };
  saving = true;
  settingsFields.disabled = true;
  saveButton.disabled = true;
  showMessage('settings-error');
  byId('settings-status').textContent = '正在保存…';
  try {
    bootstrap.settings = await bridge.apiPost('settings', payload);
    providerInput.value = bootstrap.settings.provider_id;
    promptInput.value = bootstrap.settings.prompt;
    byId('settings-status').textContent = '配置已保存。';
  } catch (error) {
    showMessage('settings-error', `无法保存配置：${errorMessage(error)}`);
    byId('settings-status').textContent = '';
  } finally {
    saving = false;
    settingsFields.disabled = false;
    saveButton.disabled = !providerInput.value;
  }
});

function selectedManageGroup() {
  return bootstrap?.groups.find(({ key }) => key === manageGroup.value);
}

function updateManageActions() {
  manageFields.disabled = !bootstrap || cleanupDeleting;
  manageQuery.disabled = !selectedManageGroup() || Boolean(managedRequest) || cleanupDeleting;
  manageExport.disabled = !selectedManageGroup() || Boolean(managedRequest) || cleanupDeleting;
  manageQuery.textContent = managedRequest ? '查询中…' : '查询消息';
  byId('manage-prev').disabled = !managedPage?.previous.length || Boolean(managedRequest) || cleanupDeleting;
  byId('manage-next').disabled = !managedPage?.next || Boolean(managedRequest) || cleanupDeleting;
}

function resetManagedPages() {
  managedVersion += 1;
  managedRequest = null;
  managedPage = null;
  managedMessages.replaceChildren();
  managedMessages.hidden = true;
  byId('managed-empty').hidden = true;
  byId('manage-page').textContent = '尚未查询';
  byId('managed-result').setAttribute('aria-busy', 'false');
  showMessage('manage-error');
  showMessage('manage-status', '筛选条件已更新，请点击「查询消息」。');
  updateManageActions();
}

function renderManageGroups() {
  const previous = manageGroup.value;
  manageGroup.replaceChildren(new Option('请选择群组', ''), ...bootstrap.groups.map(group => new Option(groupDisplay(group), group.key)));
  manageGroup.value = bootstrap.groups.some(({ key }) => key === previous) ? previous : '';
  byId('manage-group-note').textContent = bootstrap.groups.length
    ? '仅显示当前获准监控的群组；每次浏览和清理均只针对一个群组。'
    : '当前没有获准监控的群组，请在 AstrBot 插件配置中设置采集群并重载插件。';
  resetManagedPages();
  invalidateCleanupPreview();
  updateCleanupControls();
}

function renderManagedMessages(messages, source) {
  const fragment = document.createDocumentFragment();
  for (const message of messages) {
    const item = node('li', 'managed-message');
    const heading = node('div', 'managed-message-heading');
    const stamp = node('time', 'managed-time', `${source === 'astrbot' ? '入库时间' : '消息时间'}：${formatMoment(message.at, true)}`);
    stamp.dateTime = message.at;
    heading.append(stamp, node('span', 'managed-role', `角色：${message.role || '未知'}`));
    item.append(heading, node('p', 'managed-meta', `发送者：${message.sender} · ID：${message.id}`), node('p', 'managed-text', message.text));
    if (message.reply_to != null) item.append(node('p', 'managed-reply', `回复引用：${message.reply_to}`));
    fragment.append(item);
  }
  managedMessages.replaceChildren(fragment);
  managedMessages.hidden = messages.length === 0;
  byId('managed-empty').hidden = messages.length !== 0;
}

async function fetchManagedPage(cursor = null, previous = []) {
  if (managedRequest || cleanupDeleting || !selectedManageGroup()) return;
  const request = { version: managedVersion };
  const payload = { source: manageSource.value, group: manageGroup.value, start: manageStart.value, end: manageEnd.value, cursor };
  managedRequest = request;
  updateManageActions();
  byId('managed-result').setAttribute('aria-busy', 'true');
  showMessage('manage-error');
  showMessage('manage-status', '正在读取留存消息…');
  try {
    const result = await bridge.apiPost('messages/query', payload);
    if (request.version !== managedVersion || managedRequest !== request) return;
    renderManagedMessages(result.messages, result.source);
    managedPage = { cursor, previous, next: result.next_cursor };
    byId('manage-page').textContent = `第 ${previous.length + 1} 页 · ${numberFormat.format(result.messages.length)} 条`;
    showMessage('manage-status', `${sourceLabel(result.source)} · ${result.label || result.group} · 本页 ${result.messages.length} 条${result.next_cursor ? '，可继续查看下一页。' : '，已到末页。'}`);
  } catch (error) {
    if (request.version === managedVersion && managedRequest === request) {
      showMessage('manage-error', `无法读取消息：${errorMessage(error)}`);
      showMessage('manage-status', managedPage ? '翻页失败，仍保留上次成功读取的页面，可重试翻页。' : '查询失败，请重试；不会自动切换来源。');
    }
  } finally {
    if (managedRequest === request) {
      managedRequest = null;
      byId('managed-result').setAttribute('aria-busy', 'false');
      updateManageActions();
    }
  }
}

function beginManagedQuery() {
  if (cleanupDeleting || !manageForm.reportValidity()) return;
  resetManagedPages();
  if (manageStart.value && manageEnd.value && manageStart.value > manageEnd.value) {
    showMessage('manage-error', '浏览结束日期不能早于开始日期。');
    manageEnd.focus();
    return;
  }
  void fetchManagedPage();
}

manageExport.addEventListener('click', async () => {
  if (!manageForm.reportValidity() || !selectedManageGroup() || managedRequest) return;
  if (manageStart.value && manageEnd.value && manageStart.value > manageEnd.value) {
    showMessage('manage-error', '浏览结束日期不能早于开始日期。');
    return;
  }
  manageExport.disabled = true;
  showMessage('manage-error');
  showMessage('manage-status', '正在准备 JSON 导出…');
  try {
    const result = await bridge.apiPost('messages/export', {
      source: manageSource.value, group: manageGroup.value,
      start: manageStart.value, end: manageEnd.value,
    });
    const blob = new Blob([JSON.stringify(result, null, 2)], { type: 'application/json;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = `messages-${manageGroup.value.replace(/[^a-zA-Z0-9_-]+/g, '_')}.json`;
    link.click();
    URL.revokeObjectURL(url);
    showMessage('manage-status', `已导出 ${numberFormat.format(result.messages.length)} 条消息。`);
  } catch (error) {
    showMessage('manage-error', `导出失败：${errorMessage(error)}`);
    showMessage('manage-status', '导出失败，请重试。');
  } finally {
    updateManageActions();
  }
});

function updateCleanupControls() {
  const plugin = manageSource.value === 'plugin';
  const group = selectedManageGroup();
  const dates = cleanupMode.value === 'dates';
  byId('cleanup-readonly').hidden = plugin;
  cleanupFields.hidden = !plugin;
  cleanupFields.disabled = !plugin || !group || Boolean(cleanupRequest) || cleanupDeleting;
  byId('cleanup-before-field').hidden = dates;
  byId('cleanup-dates-fields').hidden = !dates;
  cleanupBefore.disabled = dates;
  cleanupStart.disabled = !dates;
  cleanupEnd.disabled = !dates;
  byId('cleanup-scope').textContent = group
    ? `当前清理群组：${groupDisplay(group)}。上方浏览日期不会影响清理范围。`
    : '请先在上方单选一个群组。';
  cleanupPreviewButton.disabled = cleanupFields.disabled;
  cleanupPreviewButton.textContent = cleanupRequest ? '预览中…' : '预览清理数量';
}

function invalidateCleanupPreview() {
  cleanupVersion += 1;
  cleanupPreview = null;
  cleanupConfirmButton.disabled = true;
  showMessage('cleanup-error');
  showMessage('cleanup-status');
  if (cleanupDialog.open && !cleanupDeleting) cleanupDialog.close();
}

function cleanupPayload() {
  if (manageSource.value !== 'plugin' || !selectedManageGroup() || !cleanupForm.reportValidity()) return null;
  const payload = { source: 'plugin', group: manageGroup.value, mode: cleanupMode.value };
  if (cleanupMode.value === 'before') return { ...payload, before: cleanupBefore.value };
  if (cleanupStart.value > cleanupEnd.value) {
    showMessage('cleanup-error', '清理结束日期不能早于开始日期。');
    cleanupEnd.focus();
    return null;
  }
  return { ...payload, start: cleanupStart.value, end: cleanupEnd.value };
}

function cleanupSummaryItem(label, value) {
  const item = node('div');
  item.append(node('dt', '', label), node('dd', '', value));
  return item;
}

cleanupForm.addEventListener('submit', async (event) => {
  event.preventDefault();
  if (cleanupRequest || cleanupDeleting) return;
  const payload = cleanupPayload();
  if (!payload) return;
  invalidateCleanupPreview();
  const request = { version: cleanupVersion };
  cleanupRequest = request;
  updateCleanupControls();
  showMessage('cleanup-status', '正在预览清理数量，尚未删除任何消息…');
  try {
    const result = await bridge.apiPost('messages/cleanup/preview', payload);
    if (request.version !== cleanupVersion) return;
    const range = result.start
      ? `${formatMoment(result.start, true)}（含）至 ${formatMoment(result.end, true)}（不含）`
      : `${formatMoment(result.end, true)} 之前（不含此时刻；起点不限）`;
    byId('cleanup-summary').replaceChildren(
      cleanupSummaryItem('来源', '插件归档'),
      cleanupSummaryItem('群组', groupDisplay({ key: result.group, label: result.label })),
      cleanupSummaryItem('实际清理时间范围（北京时间）', range),
      cleanupSummaryItem('将永久删除', `${numberFormat.format(result.count)} 条消息`),
    );
    cleanupPreview = { token: result.token, version: request.version, count: result.count };
    cleanupConfirmButton.disabled = result.count === 0;
    showMessage('cleanup-dialog-error');
    showMessage('cleanup-dialog-status', result.count ? '核对以上范围和数量后，再确认永久删除。' : '此范围没有可清理消息，无需删除。');
    showMessage('cleanup-status', '预览完成，尚未删除任何消息。');
    cleanupDialog.showModal();
    byId('cleanup-cancel').focus();
  } catch (error) {
    if (request.version === cleanupVersion) {
      showMessage('cleanup-error', `无法预览清理范围：${errorMessage(error)}`);
      showMessage('cleanup-status', '请修正条件或重试预览。');
    }
  } finally {
    if (cleanupRequest === request) cleanupRequest = null;
    updateCleanupControls();
  }
});

cleanupConfirmButton.addEventListener('click', async () => {
  if (cleanupDeleting || !cleanupPreview?.count || cleanupPreview.version !== cleanupVersion || manageSource.value !== 'plugin') return;
  const token = cleanupPreview.token;
  cleanupPreview = null;
  cleanupDeleting = true;
  cleanupConfirmButton.disabled = true;
  byId('cleanup-cancel').disabled = true;
  cleanupDialog.setAttribute('aria-busy', 'true');
  updateManageActions();
  updateCleanupControls();
  showMessage('cleanup-dialog-error');
  showMessage('cleanup-dialog-status', '正在永久删除消息，请等待操作完成…');
  let succeeded = false;
  try {
    const result = await bridge.apiPost('messages/cleanup', { source: 'plugin', token, confirm: true });
    invalidatePreview();
    showMessage('draft-status', '归档消息已清理，请重新预览覆盖后再生成报告。');
    showMessage('cleanup-status', `已永久删除 ${numberFormat.format(result.deleted)} 条插件归档消息及该群全部自动回复日志、反馈与问题记录。已生成报告保留。`);
    clearAutoLogs();
    succeeded = true;
  } catch (error) {
    showMessage('cleanup-dialog-error', `清理未完成：${errorMessage(error)} 请取消并重新预览后再确认。`);
    showMessage('cleanup-dialog-status', '旧预览已失效，不能再次确认。');
    showMessage('cleanup-status', '清理未完成，需要重新预览。');
  } finally {
    cleanupDeleting = false;
    byId('cleanup-cancel').disabled = false;
    cleanupDialog.removeAttribute('aria-busy');
    updateManageActions();
    updateCleanupControls();
  }
  if (succeeded) {
    cleanupDialog.close();
    resetManagedPages();
    void fetchManagedPage();
  }
});

manageForm.addEventListener('submit', (event) => { event.preventDefault(); beginManagedQuery(); });
for (const input of [manageSource, manageGroup, manageStart, manageEnd]) {
  input.addEventListener(input.type === 'date' ? 'input' : 'change', () => {
    resetManagedPages();
    if (input === manageSource || input === manageGroup) {
      invalidateCleanupPreview();
      updateCleanupControls();
    }
    byId('manage-source-note').textContent = manageSource.value === 'astrbot'
      ? `${coverageExplanation('astrbot')} 此处展示所有持久化记录（含机器人消息及媒体占位文本），不解析或加载外部媒体。`
      : '插件归档仅展示留存文本；消息时间不代表完整采集覆盖。';
  });
}
byId('manage-prev').addEventListener('click', () => {
  if (!managedPage?.previous.length || managedRequest) return;
  const previous = managedPage.previous.slice();
  void fetchManagedPage(previous.pop(), previous);
});
byId('manage-next').addEventListener('click', () => {
  if (!managedPage?.next || managedRequest) return;
  void fetchManagedPage(managedPage.next, [...managedPage.previous, managedPage.cursor]);
});
cleanupMode.addEventListener('change', () => { invalidateCleanupPreview(); updateCleanupControls(); });
for (const input of [cleanupBefore, cleanupStart, cleanupEnd]) input.addEventListener('input', invalidateCleanupPreview);
byId('cleanup-cancel').addEventListener('click', () => { if (!cleanupDeleting) cleanupDialog.close(); });
cleanupDialog.addEventListener('cancel', (event) => { if (cleanupDeleting) event.preventDefault(); });
cleanupDialog.addEventListener('close', () => { cleanupPreview = null; cleanupConfirmButton.disabled = true; });

const autoForm = byId('auto-form');
const autoFields = byId('auto-fields');
const liveDialog = byId('auto-live-dialog');
const logForm = byId('auto-log-form');
const logList = byId('auto-log-list');
const replayForm = byId('auto-replay-form');
const liveTerminal = byId('auto-live-terminal');
const liveEmpty = byId('auto-live-empty');
let liveCursor = 0;
let liveTimer;
let livePrimed = false;
const modes = { off: '关闭', observe: '观察模式', live: '自动发送' };
const logModes = { ...modes, replay: '历史回放' };
const logActions = { FILTER: '初筛', IGNORE: '忽略', WAIT: '等待', ASK: '追问', ANSWER: '回答', ERROR: '错误' };
const logResults = {
  filtered: '已过滤', ignored: '已忽略', waiting: '等待中', sent: '已发送', observed: '仅观察',
  cancelled: '已取消', failed: '失败', limited: '已限流', processing: '处理中', interrupted: '已中断',
};
let autoReady = false;
let autoLoading = false;
let autoData = null;
let logPage = 0;
let logVersion = 0;
let replayTimer;
let replayBusy = false;
let issues = [];
let issuesLoading = false;
const issueStatuses = { OPEN: '未解决', NEED_INFO: '等待信息', WAIT_FEEDBACK: '等待反馈', RESOLVED: '已解决', EXPIRED: '已过期' };

function syncAutoPanel() {
  clearTimeout(replayTimer);
  clearTimeout(liveTimer);
  if (!autoReady || byId('auto-panel').hidden) return;
  if (!autoData) void loadAuto();
  else if (!byId('auto-logs').hidden && !logPage) void fetchAutoLogs(1);
  else if (!byId('auto-replay').hidden) void updateReplay();
  else if (!byId('auto-issues').hidden) void fetchIssues();
  else if (!byId('auto-live').hidden) startLiveLogs();
}

async function loadAuto() {
  if (autoLoading) return;
  autoLoading = true;
  byId('auto-load-error').hidden = true;
  byId('auto-current').textContent = '正在加载自动回复配置…';
  try {
    renderAuto(await bridge.apiGet('auto'));
    byId('auto-workspace').hidden = false;
  } catch (error) {
    byId('auto-current').textContent = '无法读取当前配置。';
    byId('auto-load-message').textContent = errorMessage(error);
    byId('auto-load-error').hidden = false;
  } finally {
    autoLoading = false;
  }
}

function addOptions(select, labels) {
  for (const [value, label] of Object.entries(labels)) select.add(new Option(label, value));
}

function setAutoField(field, value) {
  const control = byId(`auto-field-${field.key}`);
  if (field.type === 'groups') {
    for (const box of control.querySelectorAll('input')) box.checked = value.includes(box.value);
  } else if (typeof field.default === 'boolean') control.checked = value;
  else control.value = value;
}

function updateAutoMode() {
  const mode = autoForm.elements.mode.value;
  const help = byId('auto-mode-help');
  help.className = mode === 'live' ? 'notice advisory' : 'hint';
  help.textContent = {
    off: '不处理新的自动回复请求。',
    observe: '调用模型并记录判断和回复，消耗模型配额，但不向群里发送。',
    live: '保存后将使用模型配额，直接向所选群聊发送回复。',
  }[mode];
  for (const input of autoForm.querySelectorAll('select:not([name="mode"])')) input.required = mode !== 'off';
}

function autoEdited(event) {
  if (!event || event.target.name === 'mode') updateAutoMode();
  showMessage('auto-config-error');
  showMessage('auto-config-status', '有未保存的修改。');
}

function resetAutoFields(fields) {
  for (const field of fields) setAutoField(field, field.default);
  autoEdited();
  showMessage('auto-config-status', '表单已恢复默认值，尚未保存。');
}

function resetControl(fields, label, text) {
  const button = node('button', 'button auto-default', text);
  button.type = 'button';
  button.setAttribute('aria-label', `${label}：${text}`);
  button.addEventListener('click', () => resetAutoFields(fields));
  return button;
}

function renderAutoField(field) {
  const { key, label, type } = field;
  const id = `auto-field-${key}`;
  const wrapper = node('div', 'auto-field');
  const heading = node('div', 'auto-field-heading');
  const title = node(type === 'groups' ? 'span' : 'label', '', label);
  heading.append(title, resetControl([field], label, '恢复默认'));
  wrapper.append(heading);

  if (type === 'groups') {
    wrapper.classList.add('auto-wide');
    title.id = `${id}-label`;
    const group = node('div', 'group-options');
    group.id = id;
    group.setAttribute('role', 'group');
    group.setAttribute('aria-labelledby', title.id);
    for (const { key: value, label: name } of autoData.groups) {
      const option = node('label', 'group-option');
      const box = node('input');
      box.type = 'checkbox';
      box.name = key;
      box.value = value;
      option.append(box, node('span', '', groupDisplay({ key: value, label: name })));
      group.append(option);
    }
    wrapper.append(group);
    if (!autoData.groups.length) wrapper.append(node('p', 'hint', '请在 AstrBot 插件配置中添加采集群并重载插件。'));
    return wrapper;
  }

  const select = type === 'model' || type === 'mode';
  const control = node(select ? 'select' : type === 'textarea' ? 'textarea' : 'input');
  title.htmlFor = control.id = id;
  control.name = key;
  if (typeof field.default === 'boolean') {
    control.type = 'checkbox';
    title.prepend(control);
    return wrapper;
  }
  wrapper.append(control);
  if (type === 'model') {
    control.add(new Option(autoData.models.length ? '请选择模型' : '没有可用模型', ''));
    for (const model of autoData.models) control.add(new Option(model.label || model.id, model.id));
    const saved = autoData.settings[key];
    if (saved && !autoData.models.some(({ id }) => id === saved)) control.add(new Option(`${saved}（不可用）`, saved));
  } else if (type === 'mode') {
    addOptions(control, modes);
    const help = node('p');
    help.id = 'auto-mode-help';
    control.setAttribute('aria-describedby', help.id);
    wrapper.append(help);
  } else if (type === 'textarea') {
    wrapper.classList.add('auto-wide');
    control.rows = 8;
    control.required = Boolean(field.default);
  } else if (typeof field.default === 'number') {
    control.type = 'number';
    control.required = true;
    if (field.min != null) control.min = field.min;
    if (field.max != null) control.max = field.max;
    const range = [field.min != null ? `最小 ${field.min}` : '', field.max != null ? `最大 ${field.max}` : ''];
    const help = node('p', 'hint', [`默认 ${field.default}`, ...range].filter(Boolean).join(' · '));
    help.id = `${id}-range`;
    control.setAttribute('aria-describedby', help.id);
    wrapper.append(help);
  }
  return wrapper;
}

function renderIssue(issue) {
  const item = node('li', 'issue-item');
  const details = node('details', 'issue-details');
  details.open = true;
  const fallback = Array.isArray(issue.facts) && issue.facts.length ? issue.facts.slice(0, 2).join('；') : '尚未提取问题标题';
  const title = issue.title || issue.summary || fallback;
  const heading = node('summary', '', `${title} · ${issueStatuses[issue.status] || issue.status}`);
  const meta = node('div', 'issue-meta', `${groupDisplay({ key: issue.group, label: issue.group_label })} · Issue ${issue.id} · 更新时间 ${new Date(issue.at * 1000).toLocaleString('zh-CN', { hour12: false })}`);
  const body = node('div', 'issue-body');
  const appendField = (label, value) => {
    const row = node('div', 'issue-field');
    row.append(node('strong', '', label), node('span', '', Array.isArray(value) ? value.join('、') || '无' : String(value ?? '无')));
    body.append(row);
  };
  appendField('标题', title);
  appendField('提问者', issue.owner);
  appendField('参与者', issue.participants);
  appendField('活跃度', `${issue.activity ?? 0} / 100`);
  appendField('关联消息数', issue.message_count ?? issue.messages?.length ?? 0);
  appendField('处理者', issue.handler);
  appendField('等待状态', issue.waiting ? `等待：${issue.waiting_for || '未指定'}` : '否');
  appendField('最近机器人回复', issue.last_sent ? new Date(issue.last_sent * 1000).toLocaleString('zh-CN', { hour12: false }) : '无');
  appendField('最后活动', issue.at ? new Date(issue.at * 1000).toLocaleString('zh-CN', { hour12: false }) : '无');
  appendField('事实', issue.facts);
  appendField('已尝试', issue.attempts);
  appendField('关键词', issue.keywords);
  const messages = node('div', 'issue-messages');
  messages.append(node('h3', '', `关联消息（${issue.messages?.length || 0}）`));
  for (const message of issue.messages || []) {
    const row = node('div', 'issue-message');
    const role = message.bot ? '机器人' : (message.sender || '未知');
    const identity = `${role}${message.id ? ` · ${message.id}` : ''}${message.reply_to ? ` · 引用 ${message.reply_to}` : ''}`;
    row.append(node('span', 'issue-message-time', new Date(message.at * 1000).toLocaleTimeString('zh-CN', { hour12: false })), node('span', 'issue-message-sender', identity), node('span', '', message.text || '[非文本消息]'));
    messages.append(row);
  }
  details.append(meta, body, messages);
  item.append(details);
  return item;
}

async function fetchIssues() {
  if (issuesLoading || byId('auto-issues').hidden) return;
  issuesLoading = true;
  try {
    const data = await bridge.apiGet('auto/issues');
    issues = data.issues || data;
    const group = byId('auto-issue-group').value;
    const status = byId('auto-issue-status').value;
    const filtered = issues.filter(issue => (!group || issue.group === group) && (!status || issue.status === status));
    byId('auto-issue-list').replaceChildren(...filtered.map(renderIssue));
    byId('auto-issue-empty').hidden = filtered.length > 0;
  } finally {
    issuesLoading = false;
  }
}
function renderAuto(data) {
  const sections = new Map();
  for (const field of data.fields) {
    if (!sections.has(field.section)) sections.set(field.section, []);
    sections.get(field.section).push(field);
  }
  const expanded = new Set(Array.from(autoFields.querySelectorAll('details[open]'), (item) => item.dataset.section));
  const firstLoad = !autoData;
  autoData = data;
  autoFields.replaceChildren();
  for (const [section, fields] of sections) {
    const details = node('details', 'auto-section');
    details.open = firstLoad ? fields.some(({ type }) => ['groups', 'mode', 'model'].includes(type)) : expanded.has(section);
    details.dataset.section = section;
    const summary = node('summary', '', section);
    summary.append(node('span', 'hint', `${fields.length} 项`));
    const grid = node('div', 'auto-grid');
    for (const field of fields) grid.append(renderAutoField(field));
    details.append(summary, grid, resetControl(fields, section, '本组恢复默认'));
    autoFields.append(details);
  }
  for (const field of data.fields) setAutoField(field, data.settings[field.key] ?? field.default);
  updateAutoMode();
  showMessage('auto-config-status', firstLoad ? '' : '配置已保存。');
  byId('auto-current').textContent = `当前模式：${modes[data.settings.mode]} · 已选择 ${data.settings.groups.length} 个群组`;
  for (const [select, prompt] of [[byId('auto-issue-group'), '全部群组'], [byId('auto-replay-group'), '请选择群组']]) {
    const selected = select.value;
    select.replaceChildren(new Option(prompt, ''));
    for (const group of data.groups) select.add(new Option(groupDisplay(group), group.key));
    if (selected && data.groups.some(({ key }) => key === selected)) select.value = selected;
  }
  byId('auto-issue-status').replaceChildren(new Option('全部状态', ''));
  for (const [value, label] of Object.entries(issueStatuses)) byId('auto-issue-status').add(new Option(label, value));
  if (!byId('auto-issues').hidden) void fetchIssues();
  if (firstLoad) renderReplay(data.replay);
}

async function saveAuto(settings) {
  autoFields.disabled = byId('auto-save').disabled = byId('auto-reset').disabled = true;
  showMessage('auto-config-error');
  showMessage('auto-config-status', '正在保存…');
  try {
    renderAuto(await bridge.apiPost('auto', settings));
  } catch (error) {
    showMessage('auto-config-error', `保存失败：${errorMessage(error)}`);
    showMessage('auto-config-status', '修改尚未保存。');
  } finally {
    autoFields.disabled = byId('auto-save').disabled = byId('auto-reset').disabled = false;
  }
}

const liveLabels = { FILTER: 'FILTER', WAIT: 'WAIT', IGNORE: 'IGNORE', ASK: 'ASK', ANSWER: 'ANSWER', ERROR: 'ERROR' };
const liveResult = { filtered: 'filtered', processing: 'processing', ignored: 'ignored', waiting: 'waiting', sent: 'sent', observed: 'observed', cancelled: 'cancelled', failed: 'failed', limited: 'limited', interrupted: 'interrupted' };

function liveLine(log) {
  const line = node('div', `live-line live-${log.result || 'unknown'}`);
  const stamp = new Date(log.at * 1000).toLocaleTimeString('zh-CN', { hour12: false });
  const group = groupDisplay(autoData.groups.find(g => g.key === log.group) || { key: log.group });
  const reason = String(log.reason || liveResult[log.result] || '').replace(/\s+/g, ' ').trim();
  const messages = Array.isArray(log.messages) ? log.messages : [];
  const messageText = messages.map((item, index) => {
    const sender = item.sender ? `${item.sender}: ` : '';
    const text = String(item.text || '[非文本消息]').replace(/\s+/g, ' ').trim();
    return `${messages.length > 1 ? `${index + 1}. ` : ''}${sender}${text}`;
  }).join('  |  ');
  const message = messageText || '无对应消息正文';
  const messageCell = node('span', 'live-message', message);
  messageCell.title = message;
  line.append(
    node('span', 'live-time', stamp),
    node('span', 'live-group', group),
    node('span', 'live-action', liveLabels[log.action] || log.action || 'LOG'),
    node('span', 'live-result', liveResult[log.result] || log.result || ''),
    messageCell,
    node('span', 'live-reason', reason),
  );
  const routing = Array.isArray(log.routing) ? log.routing : [];
  const route = routing[0] || {};
  const calls = Array.isArray(log.calls) ? log.calls.map(call => call.stage).filter(Boolean).join('+') : '';
  const detail = node('div', 'live-detail');
  const detailParts = [];
  if (routing.length) {
    detailParts.push(`轻量筛选分数 ${route.score ?? 0}`);
    detailParts.push(`路径 ${route.path || 'unknown'}`);
    detailParts.push(`问题关联 ${route.issue || '无'} / ${route.match ?? 0}`);
    detailParts.push(`活跃度 ${route.activity ?? 0}`);
  }
  if (log.issue?.id) detailParts.push(`Issue ${log.issue.id}`);
  if (calls) detailParts.push(`模型 ${calls}`);
  detail.textContent = detailParts.length ? detailParts.join(' · ') : '无额外判断信息';
  line.append(detail);
  return line;
}

async function pollLiveLogs() {
  if (byId('auto-live').hidden || !autoData) return;
  try {
    const data = await bridge.apiPost('auto/live', { after: liveCursor });
    for (const log of data.logs || []) {
      liveCursor = Math.max(liveCursor, log.id);
      if (livePrimed) {
        liveEmpty.hidden = true;
        liveTerminal.append(liveLine(log));
      }
    }
    if (byId('auto-live-follow').checked && data.logs?.length) liveTerminal.scrollTop = liveTerminal.scrollHeight;
  } catch (error) {
    const line = node('div', 'live-line live-failed', `连接错误：${errorMessage(error)}`);
    liveTerminal.append(line);
  } finally {
    if (!byId('auto-live').hidden) liveTimer = setTimeout(pollLiveLogs, 1000);
  }
}

function startLiveLogs() {
  clearTimeout(liveTimer);
  if (!livePrimed) {
    livePrimed = true;
    liveTerminal.querySelectorAll('.live-line').forEach(line => line.remove());
    liveEmpty.hidden = false;
    // Prime the cursor without dumping historical records into the terminal.
    bridge.apiPost('auto/live', { after: 0 }).then((data) => {
      liveCursor = data.next || liveCursor;
      pollLiveLogs();
    }).catch(() => { pollLiveLogs(); });
    return;
  }
  pollLiveLogs();
}
byId('auto-live-clear').addEventListener('click', () => {
  liveTerminal.querySelectorAll('.live-line').forEach(line => line.remove());
  liveEmpty.hidden = false;
  livePrimed = true;
});
byId('auto-live-follow').addEventListener('change', () => {
  if (byId('auto-live-follow').checked) liveTerminal.scrollTop = liveTerminal.scrollHeight;
});
byId('auto-retry').addEventListener('click', loadAuto);
byId('auto-issues-refresh').addEventListener('click', () => { void fetchIssues(); });
byId('auto-issue-group').addEventListener('change', () => { void fetchIssues(); });
byId('auto-issue-status').addEventListener('change', () => { void fetchIssues(); });
byId('auto-reset').addEventListener('click', () => resetAutoFields(autoData.fields));
autoForm.addEventListener('input', autoEdited);
autoForm.addEventListener('invalid', (event) => { event.target.closest('details').open = true; }, true);
autoForm.addEventListener('submit', (event) => {
  event.preventDefault();
  const settings = {};
  for (const field of autoData.fields) {
    const control = byId(`auto-field-${field.key}`);
    if (field.type === 'groups') settings[field.key] = Array.from(control.querySelectorAll(':checked'), (box) => box.value);
    else if (typeof field.default === 'boolean') settings[field.key] = control.checked;
    else if (typeof field.default === 'number') settings[field.key] = control.valueAsNumber;
    else settings[field.key] = control.value;
  }
  if (settings.mode !== 'off' && !settings.groups.length) {
    showMessage('auto-config-error', '请至少选择一个自动回复群。');
    const group = byId('auto-field-groups');
    group.closest('details').open = true;
    group.querySelector('input')?.focus();
    return;
  }
  if (settings.mode !== 'live') {
    void saveAuto(settings);
    return;
  }
  byId('auto-live-groups').textContent = autoData.groups.filter(({ key }) => settings.groups.includes(key))
    .map(groupDisplay).join('、');
  liveDialog.returnValue = '';
  liveDialog.addEventListener('close', () => {
    if (liveDialog.returnValue === 'live') void saveAuto(settings);
  }, { once: true });
  liveDialog.showModal();
});

for (const [name, labels] of Object.entries({ mode: logModes, action: logActions, result: logResults })) {
  addOptions(logForm.elements[name], { '': '全部', ...labels });
}

function renderFeedback(log, badge) {
  const form = node('form', 'manage-actions');
  const label = node('label', 'field');
  const select = node('select');
  select.name = 'feedback';
  select.add(new Option('未标记', ''));
  for (const value of ['判断正确', '不应该回答', '应该回答但被忽略', '问题关联错误', '回答内容错误']) select.add(new Option(value, value));
  select.value = log.feedback || '';
  label.append(node('span', '', '人工反馈'), select);
  const save = node('button', 'button secondary', '保存反馈');
  const status = node('p', 'feedback');
  status.setAttribute('role', 'status');
  form.append(label, save, status);
  select.addEventListener('change', () => { status.textContent = '反馈尚未保存。'; });
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    save.disabled = select.disabled = true;
    status.textContent = '正在保存…';
    try {
      await bridge.apiPost('auto/feedback', { id: log.id, feedback: select.value });
      badge.textContent = select.value;
      badge.hidden = !select.value;
      status.textContent = '反馈已保存。';
    } catch (error) {
      status.textContent = `保存失败：${errorMessage(error)}`;
    } finally {
      save.disabled = select.disabled = false;
    }
  });
  return form;
}

const detailLabels = {
  reason: '判断理由', umo: '群会话', trigger: '触发方式', messages: '消息原文', context: '判断上下文',
  judge: '判断', answer: '回答', reply: '回复', issue: '关联问题', issue_id: '问题编号',
  before: '更新前', after: '更新后', usage: '模型用量', error: '错误信息', details: '处理详情',
  routing: '轻量筛选与问题关联', calls: '模型请求、输出与耗时', additional: '同批其他问题',
  reply_id: '回复消息 ID', target_id: '引用目标 ID',
};

function logDetails(log) {
  const content = node('div', 'detail-section');
  content.tabIndex = 0;
  content.append(node('h3', '', `判断记录 #${log.id}`));
  const entries = node('dl', 'auto-log-details');
  for (const [key, value] of Object.entries(log)) {
    if (['id', 'at', 'group', 'mode', 'action', 'result', 'feedback'].includes(key)) continue;
    const text = typeof value === 'string' ? value : JSON.stringify(value, null, 2);
    entries.append(node('dt', 'hint', detailLabels[key] ?? key), node('dd', 'report-text', text));
  }
  content.append(entries);
  return content;
}

function renderAutoLog(log) {
  const item = node('li');
  const details = node('details', 'auto-log');
  const summary = node('summary', '', `${logActions[log.action]} · ${logResults[log.result]}`);
  const badge = node('span', 'badge', log.feedback);
  badge.hidden = !log.feedback;
  const meta = `${formatMoment(log.at * 1000, true)} · ${logModes[log.mode]} · ${groupDisplay(autoData.groups.find(g => g.key === log.group) || { key: log.group })}`;
  summary.append(badge, node('span', 'managed-meta', meta), node('span', 'managed-meta', log.reason));
  details.append(summary);
  details.addEventListener('toggle', () => {
    details.append(logDetails(log), renderFeedback(log, badge));
  }, { once: true });
  item.append(details);
  return item;
}

function clearAutoLogs() {
  logVersion += 1;
  logPage = 0;
  logList.replaceChildren();
  byId('auto-log-prev').disabled = byId('auto-log-next').disabled = true;
  byId('auto-log-fields').disabled = byId('auto-log-query').disabled = false;
  byId('auto-log-page').textContent = '尚未查询';
  showMessage('auto-log-error');
  showMessage('auto-log-status', '点击「查询日志」查看记录。');
}

function datePayload(form, errorId) {
  const payload = Object.fromEntries(new FormData(form));
  if (payload.start && payload.end && payload.end < payload.start) {
    showMessage(errorId, '结束日期不能早于开始日期。');
    form.elements.end.focus();
    return null;
  }
  return payload;
}

async function fetchAutoLogs(page) {
  if (byId('auto-log-query').disabled) return;
  const filters = datePayload(logForm, 'auto-log-error');
  if (!filters) return;
  clearAutoLogs();
  const version = logVersion;
  byId('auto-log-fields').disabled = byId('auto-log-query').disabled = true;
  showMessage('auto-log-status', '正在查询…');
  try {
    const { logs, more } = await bridge.apiPost('auto/logs', { ...filters, page });
    if (version !== logVersion) return;
    logPage = page;
    logList.replaceChildren(...logs.map(renderAutoLog));
    byId('auto-log-prev').disabled = page === 1;
    byId('auto-log-next').disabled = !more;
    byId('auto-log-page').textContent = `第 ${page} 页`;
    showMessage('auto-log-status', logs.length ? `本页 ${logs.length} 条记录。` : '没有符合条件的判断记录。');
  } catch (error) {
    if (version !== logVersion) return;
    showMessage('auto-log-status');
    showMessage('auto-log-error', `查询失败：${errorMessage(error)}`);
  } finally {
    if (version === logVersion) byId('auto-log-fields').disabled = byId('auto-log-query').disabled = false;
  }
}

logForm.addEventListener('input', clearAutoLogs);
logForm.addEventListener('submit', (event) => { event.preventDefault(); void fetchAutoLogs(1); });
byId('auto-log-prev').addEventListener('click', () => { void fetchAutoLogs(logPage - 1); });
byId('auto-log-next').addEventListener('click', () => { void fetchAutoLogs(logPage + 1); });

function renderReplay(replay) {
  const running = Boolean(replay?.running);
  byId('auto-replay-fields').disabled = running;
  byId('auto-replay-start').hidden = running;
  byId('auto-replay-stop').hidden = !running;
  const status = replay ? `${running ? '正在回放' : '回放已结束'} · 已处理 ${numberFormat.format(replay.processed)} 条` : '暂无回放任务。';
  showMessage('auto-replay-status', status);
  showMessage('auto-replay-error', replay?.error);
  if (running && !byId('auto-panel').hidden && !byId('auto-replay').hidden) {
    replayTimer = setTimeout(() => { void updateReplay(); }, 3000);
  }
}

async function updateReplay(payload) {
  if (replayBusy) return;
  clearTimeout(replayTimer);
  replayBusy = true;
  const fields = byId('auto-replay-fields');
  const wasDisabled = fields.disabled;
  if (payload) fields.disabled = true;
  const buttons = replayForm.querySelectorAll('button:not(#auto-replay-logs)');
  for (const button of buttons) button.disabled = true;
  try {
    const replay = payload ? await bridge.apiPost('auto/replay', payload) : (await bridge.apiGet('auto')).replay;
    renderReplay(replay);
  } catch (error) {
    fields.disabled = wasDisabled;
    showMessage('auto-replay-error', `回放请求失败：${errorMessage(error)} 请刷新状态。`);
  } finally {
    replayBusy = false;
    for (const button of buttons) button.disabled = false;
  }
}

replayForm.addEventListener('submit', (event) => {
  event.preventDefault();
  const payload = datePayload(replayForm, 'auto-replay-error');
  if (payload) void updateReplay(payload);
});
byId('auto-replay-stop').addEventListener('click', () => { void updateReplay({ stop: true }); });
byId('auto-replay-refresh').addEventListener('click', () => { void updateReplay(); });
byId('auto-replay-logs').addEventListener('click', () => {
  clearAutoLogs();
  logForm.reset();
  logForm.elements.mode.value = 'replay';
  selectTab(byId('tab-auto-logs'), true);
});

async function loadBootstrap() {
  const banner = byId('connection-error');
  const retry = byId('retry-bootstrap');
  retry.disabled = true;
  try {
    bootstrap = await bridge.apiGet('bootstrap');
    renderSettings();
    renderManageGroups();
    banner.hidden = true;
    newButton.disabled = false;
  } catch (error) {
    byId('connection-message').textContent = `无法加载群组和配置：${errorMessage(error)}`;
    banner.hidden = false;
  } finally {
    retry.disabled = false;
  }
}

byId('retry-bootstrap').addEventListener('click', () => { void loadBootstrap(); });

try {
  if (!bridge) throw new Error('请从 AstrBot WebUI 的插件可视化视图打开此页面。');
  await bridge.ready();
  autoReady = true;
  syncAutoPanel();
  refreshButton.disabled = false;
  void loadBootstrap();
  void refreshReports();
} catch (error) {
  byId('report-loading').hidden = true;
  byId('connection-message').textContent = `无法连接到 AstrBot：${errorMessage(error)}`;
  byId('auto-current').textContent = '尚未连接到 AstrBot。';
  byId('retry-bootstrap').hidden = true;
  byId('connection-error').hidden = false;
}
