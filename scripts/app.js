const $ = id => document.getElementById(id);
const form = $("form");
const button = $("submit");
const status = $("status");
const itemsBox = $("items");
const worksBox = $("works");
const mediaType = $("media_type");
const imageLimit = $("image_limit");
const videoLimit = $("video_limit");
const perPostLimit = $("per_post_limit");
const maxPosts = $("max_posts");

const platformLabels = {
  douyin: "抖音", weibo: "微博", x: "X", xhs: "小红书",
  bilibili: "B站", instagram: "Instagram", other: "自定义网页"
};

// "其他平台" treats a directly pasted page as one gallery: its own images
// only answer to the total cap, while the per-post cap keeps followed
// detail pages bounded. Reflect that in the form hint as the platform flips.
const perPostHintTexts = {
  other: "其他平台按图库页处理：所有图片只受“图片总上限”约束，本项不参与，无需设置。"
};
const perPostHint = $("per_post_hint");
const defaultPerPostHint = perPostHint ? perPostHint.textContent : "";
function syncPerPostHint() {
  const platform = document.querySelector('input[name="platform"]:checked');
  const isOther = Boolean(platform && platform.value === "other");
  if (perPostHint) {
    perPostHint.textContent = (platform && perPostHintTexts[platform.value]) || defaultPerPostHint;
  }
  if (perPostLimit) perPostLimit.disabled = isOther;
}

const webLoginRow = $("web_login_row");
const webLoginButton = $("web_login");
const webLoginStatus = $("web_login_status");
const queryInput = $("query");
let webLoginPoll = null;

function looksLikeSiteUrl(value) {
  return /^(https?:\/\/|www\.)/i.test((value || "").trim());
}

function syncWebLoginRow() {
  const platform = document.querySelector('input[name="platform"]:checked');
  const visible = Boolean(platform && platform.value === "other" && looksLikeSiteUrl(queryInput.value));
  if (webLoginRow) webLoginRow.hidden = !visible;
}

if (webLoginButton) webLoginButton.addEventListener("click", async () => {
  const url = queryInput.value.trim();
  webLoginButton.disabled = true;
  if (webLoginStatus) webLoginStatus.textContent = "正在打开浏览器，请在窗口里登录站点；完成后关闭浏览器窗口即可保存。";
  try {
    const response = await fetch("/api/web-login", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({url})
    });
    const data = await response.json();
    if (data.ok === false) {
      if (webLoginStatus) webLoginStatus.textContent = data.message || "请先填写完整网址。";
      webLoginButton.disabled = false;
      return;
    }
    webLoginPoll = setInterval(async () => {
      try {
        const statusResponse = await fetch(`/api/web-login?url=${encodeURIComponent(url)}`);
        const statusData = await statusResponse.json();
        if (webLoginStatus) webLoginStatus.textContent = statusData.message || "";
        if (["saved", "failed", "invalid"].includes(statusData.state)) {
          clearInterval(webLoginPoll);
          webLoginPoll = null;
          webLoginButton.disabled = false;
          if (statusData.state === "saved" && webLoginStatus) {
            webLoginStatus.textContent = "已保存站点登录状态。重新运行采集即可获取登录后的内容。";
          }
        }
      } catch (error) { /* transient poll errors keep polling */ }
    }, 2000);
  } catch (error) {
    webLoginButton.disabled = false;
    if (webLoginStatus) webLoginStatus.textContent = `站点登录启动失败：${error}`;
  }
});
queryInput.addEventListener("input", syncWebLoginRow);
syncWebLoginRow();

// Where the bundled browser extension lives, for the one-time install; and
// whether it has been heard from, for the message shown while waiting.
async function extensionState() {
  try {
    return await (await fetch("/api/extension")).json();
  } catch (error) {
    return null;
  }
}

extensionState().then(state => {
  if (state && $("extension_path")) $("extension_path").textContent = state.extension;
});

let webSyncPoll = null;
if ($("web_sync")) $("web_sync").addEventListener("click", async () => {
  const url = queryInput.value.trim();
  const button = $("web_sync");
  const statusLine = $("web_login_status");
  button.disabled = true;
  if (webSyncPoll) { clearInterval(webSyncPoll); webSyncPoll = null; }
  if (statusLine) statusLine.textContent = "正在从本机浏览器读取该站点的登录 Cookie…";
  const askedAt = Date.now() / 1000;
  try {
    const response = await fetch("/api/web-login/sync", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({url})
    });
    const data = await response.json();
    if (statusLine) {
      statusLine.textContent = data.message || (data.ok ? "同步完成。" : "同步失败。");
      if (data.state === "saved") {
        statusLine.textContent = "已同步浏览器登录状态。重新运行采集即可获取登录后的内容。";
      }
    }
    if (!data.extension_needed || !statusLine) return;
    // The browser is open and keeps its cookie file to itself; its extension
    // hands the session over instead. Keep polling so the result shows up
    // here without the user coming back to click anything.
    const state = await extensionState();
    statusLine.textContent = "浏览器正在运行，直接读取它的 Cookie 被占用：请在浏览器里点“采集器登录同步”扩展 → “同步到采集器”，这里会自动显示结果。"
      + (state && state.seen ? "" : "（还没检测到扩展：先按下方说明安装一次。）");
    webSyncPoll = setInterval(async () => {
      if (Date.now() / 1000 - askedAt > 300) { clearInterval(webSyncPoll); webSyncPoll = null; }
      try {
        const statusResponse = await fetch(`/api/web-login?url=${encodeURIComponent(url)}`);
        const statusData = await statusResponse.json();
        if (statusData.imported_at && statusData.imported_at >= askedAt) {
          clearInterval(webSyncPoll); webSyncPoll = null;
          if (statusLine) {
            statusLine.textContent = `已从浏览器导入 ${statusData.imported_count} 条站点 Cookie。重新运行采集即可获取登录后的内容。`;
          }
        }
      } catch (error) { /* transient poll errors keep polling */ }
    }, 2000);
  } catch (error) {
    if (statusLine) statusLine.textContent = `同步失败：${error.message || error}`;
  } finally {
    button.disabled = false;
  }
});
document.querySelectorAll('input[name="platform"]').forEach(radio => {
  radio.addEventListener("change", syncPerPostHint);
});
syncPerPostHint();

const accountCards = [...document.querySelectorAll(".account[data-platform]")];
const loginStates = new Map();
const loginStateLabels = {
  login_required: "未登录", opening: "打开窗口", waiting: "等待确认",
  verifying: "同步中", saving: "保存中", cancelling: "正在取消",
  cancelled: "已取消", timeout: "已超时", failed: "需重试",
  completed: "已登录", logged_in: "已登录"
};

function renderLogin(data) {
  const card = accountCards.find(row => row.dataset.platform === data.platform);
  if (!card) return;
  loginStates.set(data.platform, data);
  card.dataset.state = data.state;
  card.querySelector(".account-state").textContent = loginStateLabels[data.state] || "待处理";
  card.querySelector(".account-status").textContent = data.state === "login_required"
    ? "尚未保存登录会话。"
    : data.message || "请点击登录。";
  const start = card.querySelector(".start-login");
  start.disabled = Boolean(data.active);
  start.textContent = data.active ? "等待登录…" : data.session_available ? "重新登录" : data.login_label || "登录";
  const cancel = card.querySelector(".cancel-login");
  cancel.hidden = !data.active;
  cancel.disabled = data.state === "cancelling" || data.state === "saving";
}

async function refreshLogins() {
  try {
    const response = await fetch("/api/login", {cache: "no-store"});
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const data = await response.json();
    data.platforms.forEach(renderLogin);
  } catch (_) {
    accountCards.forEach(card => {
      card.querySelector(".account-status").textContent = "暂时无法读取登录状态，请确认应用正在运行。";
      card.querySelector(".start-login").disabled = false;
    });
  }
}

async function requestLogin(card, cancel = false) {
  const platform = card.dataset.platform;
  card.querySelector(cancel ? ".cancel-login" : ".start-login").disabled = true;
  try {
    const response = await fetch(cancel ? "/api/login/cancel" : "/api/login", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({platform, force: Boolean(loginStates.get(platform)?.session_available)})
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error?.message || `HTTP ${response.status}`);
    renderLogin(data);
  } catch (error) {
    card.querySelector(".account-status").textContent = `无法操作登录：${error.message || error}`;
    card.querySelector(".start-login").disabled = false;
    card.querySelector(".cancel-login").disabled = false;
  }
}

accountCards.forEach(card => {
  card.querySelector(".start-login").addEventListener("click", () => requestLogin(card));
  card.querySelector(".cancel-login").addEventListener("click", () => requestLogin(card, true));
});

async function pollLogins() {
  await refreshLogins();
  setTimeout(pollLogins, [...loginStates.values()].some(value => value.active) ? 1000 : 5000);
}
pollLogins();

function appendLog(entry) {
  const labels = {info: "信息", success: "成功", warning: "提醒", error: "错误"};
  const level = labels[entry.level] ? entry.level : "info";
  const row = document.createElement("div");
  row.className = `log-line log-${level}`;
  const badge = document.createElement("span");
  badge.className = "log-level";
  badge.textContent = labels[level];
  const content = document.createElement("div");
  const message = document.createElement("div");
  message.textContent = entry.message || "";
  content.appendChild(message);
  if (entry.action) {
    const action = document.createElement("div");
    action.className = "log-action";
    action.textContent = `处理建议：${entry.action}`;
    content.appendChild(action);
  }
  row.append(badge, content);
  status.appendChild(row);
  status.scrollTop = status.scrollHeight;
}

function renderLogEntries(entries) {
  status.innerHTML = "";
  const safeEntries = Array.isArray(entries) && entries.length ? entries : [
    {level: "error", message: "任务没有返回可读取的运行日志。", action: "重试一次；仍然失败时请重启桌面版。"}
  ];
  safeEntries.forEach(appendLog);
}

function renderTaskReport(report, fallbackData = {}) {
  status.classList.remove("task-active");
  if (report && Array.isArray(report.logs)) {
    renderLogEntries(report.logs);
    return;
  }
  const rawError = fallbackData && fallbackData.error;
  const message = typeof rawError === "string" ? rawError : rawError && rawError.message;
  renderLogEntries([{
    level: "error",
    message: message ? `任务失败：${message}` : "任务失败，服务器没有返回详细原因。",
    action: "检查账号或网址、平台登录状态和网络连接后重试。"
  }]);
}

const stageLabels = {
  queued: "等待启动", preparing: "准备任务", resolving: "确认账号",
  retrieving: "检索并翻页", filtering: "筛选内容", downloading: "下载文件",
  finalizing: "整理结果", completed: "已完成", failed: "失败"
};

const stopReasonLabels = {
  target_reached: "候选内容已达到目标，已停止翻页。",
  post_limit_reached: "已达到最多检索作品数，分页结束。",
  source_exhausted: "平台未返回下一页游标，已翻到当前可读取的末页。",
  cursor_stalled: "下一页游标重复，为避免循环已停止翻页。",
  pagination_error: "后续分页读取失败，已保留已经取得的内容。"
};

function renderTaskProgress(task) {
  status.classList.add("task-active");
  const elapsed = Number(task.elapsed_seconds || 0).toFixed(1);
  const entries = [{
    level: task.state === "failed" ? "error" : "info",
    message: `${stageLabels[task.stage] || "处理中"} · 已运行 ${elapsed} 秒 · ${task.message || "后台任务正在运行。"}`
  }];
  entries.push({
    level: "info",
    message: `本次进度：已读取 ${task.pages_fetched || 0} 页，检查 ${task.posts_fetched || 0} 个作品，找到 ${task.images_found || 0} 张图片、${task.videos_found || 0} 个视频。`
  });
  if (task.stop_reason && stopReasonLabels[task.stop_reason]) {
    entries.push({
      level: ["cursor_stalled", "pagination_error"].includes(task.stop_reason) ? "warning" : "info",
      message: stopReasonLabels[task.stop_reason]
    });
  }
  if (task.stage === "downloading" || task.download_total || task.download_completed) {
    entries.push({
      level: "info",
      message: `下载进度：已处理 ${task.download_completed || 0} 个候选（候选池最多 ${task.download_total || 0} 个），新下载 ${task.downloaded || 0}，已存在 ${task.existing || 0}，重复 ${task.duplicate || 0}，失败 ${task.failed || 0}。`
    });
  }
  const activity = Array.isArray(task.activity) ? task.activity.slice(-7) : [];
  activity.forEach(entry => entries.push({
    level: entry.level || "info",
    message: `[${Number(entry.elapsed_seconds || 0).toFixed(1)} 秒] ${entry.message}`
  }));
  renderLogEntries(entries);
  status.classList.add("task-active");
}

const wait = milliseconds => new Promise(resolve => setTimeout(resolve, milliseconds));

async function waitForTask(taskId) {
  while (true) {
    await wait(850);
    const response = await fetch(`/api/tasks/${encodeURIComponent(taskId)}`, {cache: "no-store"});
    if (!response.ok) throw new Error(`无法读取任务进度（HTTP ${response.status}）`);
    const task = await response.json();
    renderTaskProgress(task);
    if (task.state === "completed" || task.state === "failed") return task.result || {};
  }
}

function updateDownloadSummary() {
  const count = input => input.value || "—";
  const limits = [];
  if (mediaType.value !== "videos") {
    limits.push(`最多 ${count(imageLimit)} 张图片（每个作品最多 ${count(perPostLimit)} 张）`);
  }
  if (mediaType.value !== "images") {
    limits.push(`最多 ${count(videoLimit)} 个视频`);
  }
  const notes = [`本次目标：${limits.join("，")}。数量是目标上限，完成日志会说明实际数量和不足原因。`];
  const imageTarget = Number(imageLimit.value);
  const capacity = Number(maxPosts.value) * Number(perPostLimit.value);
  if (mediaType.value !== "videos" && imageTarget > 0 && capacity > 0 && imageTarget > capacity) {
    notes.push(`当前设置理论最多取得 ${capacity} 张图片；请增加“最多检索作品数”或“每个作品最多张数”。`);
  }
  $("download_summary").textContent = notes.join(" ");
}

function syncMediaLimits() {
  const imagesSelected = mediaType.value !== "videos";
  const videosSelected = mediaType.value !== "images";
  $("image_settings").disabled = !imagesSelected;
  $("video_settings").disabled = !videosSelected;
  imageLimit.required = imagesSelected;
  perPostLimit.required = imagesSelected;
  videoLimit.required = videosSelected;
  updateDownloadSummary();
}

// The collection that has just finished: where its files went is what the
// picture choice works on.
let lastResult = null;
let lastPlatform = null;

function folderOfRecord(record) {
  const parts = String((record && record.path) || "").split(/[\\/]+/);
  if (parts.length < 3) return null;
  return ["images", "videos"].includes(parts[parts.length - 2])
    ? parts.slice(0, -2).join("\\")
    : parts.slice(0, -1).join("\\");
}

function pickerFolder(work) {
  const saved = record => record.path && ["downloaded", "existing"].includes(record.status);
  const downloads = (lastResult && lastResult.downloads) || [];
  const mine = downloads.find(record => saved(record) && String(record.post_id || "") === String(work.work_id));
  if (mine) return folderOfRecord(mine);
  // A work with nothing saved this time still belongs to the folder its
  // account's other files went to.
  const creator = String((work.items && work.items[0] && work.items[0].creator_id) || "");
  const sibling = creator && downloads.find(record => saved(record) && String(record.creator_id || "") === creator);
  return sibling ? folderOfRecord(sibling) : null;
}

function renderWorks(works) {
  worksBox.innerHTML = "";
  if (!Array.isArray(works) || works.length === 0) {
    const empty = document.createElement("p");
    empty.className = "hint";
    empty.textContent = "本次没有新的作品。已下载作品会在下一次刷新时自动跳过。";
    worksBox.appendChild(empty);
    return;
  }
  const labels = {image: "图片作品", video: "视频作品", mixed: "图文/视频混合作品"};
  works.forEach(work => {
    const row = document.createElement("div");
    row.className = "work-row";
    const title = document.createElement("span");
    title.className = "work-title";
    title.textContent = work.title || work.work_id || "未命名作品";
    title.title = work.title || work.work_id || "未命名作品";
    const meta = document.createElement("span");
    meta.className = "work-meta";
    const kind = labels[work.media_type] || "作品";
    meta.textContent = `${kind} · ${work.media_count || 0} 个媒体`;
    // A photo post often holds more pictures than were saved; Douyin is the
    // one platform whose single work can be read back picture by picture.
    const folder = lastPlatform === "douyin" && work.media_type !== "video"
      && /^\d{10,}$/.test(String(work.work_id)) && pickerFolder(work);
    if (folder) {
      const pick = document.createElement("button");
      pick.type = "button";
      pick.className = "pick";
      pick.textContent = "选择图片";
      pick.title = "查看这个作品的全部图片，选择保留哪些";
      pick.addEventListener("click", () => openPicker(row, work, folder));
      meta.prepend(pick);
    }
    row.append(title, meta);
    worksBox.appendChild(row);
  });
}

async function postJson(path, body) {
  const response = await fetch(path, {
    method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify(body)
  });
  let data = null;
  try { data = await response.json(); } catch (_error) { data = null; }
  if (!response.ok || !data || data.ok === false) {
    const rawError = data && data.error;
    throw new Error((rawError && rawError.message) || rawError || `请求失败（HTTP ${response.status}）`);
  }
  return data;
}

async function openPicker(row, work, folder) {
  const open = worksBox.querySelector(".picker");
  if (open) open.remove();
  const panel = document.createElement("div");
  panel.className = "picker";
  const loading = document.createElement("p");
  loading.className = "hint";
  loading.textContent = "正在读取这个作品的全部图片…";
  panel.appendChild(loading);
  row.after(panel);
  let data;
  try {
    data = await postJson("/api/work/images", {post_id: work.work_id, folder});
  } catch (error) {
    loading.textContent = `读取失败：${error.message || error}`;
    return;
  }
  renderPicker(panel, work, folder, data.items, "");
}

function renderPicker(panel, work, folder, items, message) {
  panel.innerHTML = "";
  const note = document.createElement("p");
  note.className = "hint";
  const savedCount = items.filter(item => item.saved).length;
  note.textContent = `这个作品共 ${items.length} 张图片，已保存 ${savedCount} 张。勾选的是要保留的：`
    + "取消勾选的文件会移到回收站，新勾选的会补下载到同一文件夹。";
  const grid = document.createElement("div");
  grid.className = "picker-grid";
  const keep = new Map(items.map(item => [item.media_index, Boolean(item.saved)]));
  items.forEach(item => {
    const cell = document.createElement("label");
    cell.className = "picker-item" + (item.saved ? "" : " off");
    const box = document.createElement("input");
    box.type = "checkbox";
    box.checked = Boolean(item.saved);
    const image = document.createElement("img");
    image.loading = "lazy";
    image.alt = `第 ${item.media_index} 张`;
    const previewQuery = new URLSearchParams({url: item.image_url});
    if (item.permalink) previewQuery.set("referer", item.permalink);
    image.src = `/api/image?${previewQuery.toString()}`;
    const caption = document.createElement("span");
    caption.textContent = `第 ${item.media_index} 张 · ${item.saved ? "已保存" : "未下载"}`;
    cell.append(box, image, caption);
    cell.addEventListener("change", () => {
      keep.set(item.media_index, box.checked);
      cell.classList.toggle("off", !box.checked);
      refreshSave();
    });
    grid.appendChild(cell);
  });
  const actions = document.createElement("div");
  actions.className = "picker-actions";
  const save = document.createElement("button");
  save.type = "button";
  const cancel = document.createElement("button");
  cancel.type = "button";
  cancel.className = "secondary";
  cancel.textContent = "取消";
  cancel.addEventListener("click", () => panel.remove());
  const statusLine = document.createElement("span");
  statusLine.className = "picker-status";
  statusLine.textContent = message;
  const changes = () => ({
    remove: items.filter(item => item.saved && !keep.get(item.media_index)).length,
    add: items.filter(item => !item.saved && keep.get(item.media_index)).length,
  });
  function refreshSave() {
    const {remove, add} = changes();
    save.textContent = remove || add
      ? `保存我的选择（移到回收站 ${remove} 张，补下载 ${add} 张）`
      : "保存我的选择";
    save.disabled = !(remove || add);
  }
  save.addEventListener("click", async () => {
    const boxes = [...grid.querySelectorAll("input")];
    save.disabled = true;
    cancel.disabled = true;
    boxes.forEach(input => { input.disabled = true; });
    statusLine.textContent = "正在处理…";
    try {
      const result = await postJson("/api/work/select", {
        post_id: work.work_id, folder,
        keep: [...keep].filter(([, on]) => on).map(([index]) => index)
      });
      syncDownloads(result);
      const text = `已按你的选择调整《${work.title || work.work_id}》：移到回收站 ${result.removed} 张，补下载 ${result.added} 张`
        + (result.failed ? `，${result.failed} 张没能下载（${(result.errors || [])[0] || "原因未知"}），可再保存一次重试` : "") + "。";
      appendLog({level: result.failed ? "warning" : "success", message: text});
      renderPicker(panel, work, folder, result.items, text);
    } catch (error) {
      statusLine.textContent = `保存失败：${error.message || error}`;
      save.disabled = false;
      cancel.disabled = false;
      boxes.forEach(input => { input.disabled = false; });
    }
  });
  actions.append(save, cancel, statusLine);
  panel.append(note, grid, actions);
  refreshSave();
}

function syncDownloads(result) {
  // The finished collection's file list is what the page works from: keep it true.
  if (!lastResult) return;
  const others = (lastResult.downloads || []).filter(record => String(record.post_id || "") !== String(result.post_id));
  lastResult.downloads = others.concat(result.items.filter(item => item.saved).map(item => ({
    post_id: result.post_id, media_index: item.media_index, path: item.saved, status: "downloaded",
  })));
}

function renderItems(items) {
  itemsBox.innerHTML = "";
  (items || []).forEach(item => {
    const card = document.createElement("div");
    card.className = "item";
    if (item.media_type === "image") {
      const image = document.createElement("img");
      const previewQuery = new URLSearchParams({url: item.image_url});
      if (item.permalink) previewQuery.set("referer", item.permalink);
      image.src = `/api/image?${previewQuery.toString()}`;
      image.loading = "lazy";
      image.alt = item.title || item.author || "图片预览";
      card.appendChild(image);
    } else {
      const video = document.createElement("p");
      video.textContent = "视频文件";
      card.appendChild(video);
    }
    const text = document.createElement("p");
    text.textContent = item.title || item.author || item.platform || "";
    const link = document.createElement("a");
    link.href = item.permalink || item.image_url;
    link.target = "_blank";
    link.textContent = "打开原帖";
    text.appendChild(document.createElement("br"));
    text.appendChild(link);
    card.appendChild(text);
    itemsBox.appendChild(card);
  });
}

mediaType.addEventListener("change", syncMediaLimits);
[imageLimit, videoLimit, perPostLimit, maxPosts].forEach(input => input.addEventListener("input", updateDownloadSummary));
syncMediaLimits();

form.addEventListener("submit", async event => {
  event.preventDefault();
  if (!form.reportValidity()) return;
  button.disabled = true;
  const originalButtonText = button.textContent;
  button.textContent = "正在采集…";
  itemsBox.innerHTML = "";
  renderWorks([]);
  const platform = document.querySelector('input[name="platform"]:checked').value;
  const mediaTypeValue = mediaType.value;
  const imageLimitValue = mediaTypeValue !== "videos" ? Number(imageLimit.value) : null;
  const videoLimitValue = mediaTypeValue !== "images" ? Number(videoLimit.value) : null;
  const maxResults = (imageLimitValue || 0) + (videoLimitValue || 0);
  const body = {
    query: $("query").value,
    platforms: [platform],
    max_results: maxResults,
    media_type: mediaTypeValue,
    image_limit: imageLimitValue,
    video_limit: videoLimitValue,
    per_post_limit: mediaTypeValue !== "videos" ? Number(perPostLimit.value) : null,
    max_posts: Number($("max_posts").value),
    download: true,
    content_query: $("content_query").value || null,
    filter_mode: $("filter_mode").value,
    quality_mode: $("quality_mode").value
  };
  const targets = [];
  if (imageLimitValue) targets.push(`${imageLimitValue} 张图片`);
  if (videoLimitValue) targets.push(`${videoLimitValue} 个视频`);
  // Walk enough posts to actually hold the requested media count; galleries
  // carry several images per post, so the default 20 posts cannot fill 100.
  const perPost = mediaTypeValue !== "videos" ? Math.max(1, Number(perPostLimit.value) || 3) : 1;
  const neededPosts = mediaTypeValue === "videos"
    ? (videoLimitValue || 0)
    : mediaTypeValue === "images"
      ? Math.ceil((imageLimitValue || 0) / perPost)
      : Math.ceil((imageLimitValue || 0) / perPost) + (videoLimitValue || 0);
  const expandedPosts = Math.min(500, Math.max(body.max_posts, neededPosts + Math.max(5, Math.ceil(neededPosts / 4))));
  const expandedNotice = expandedPosts > body.max_posts;
  if (expandedNotice) {
    body.max_posts = expandedPosts;
    $("max_posts").value = expandedPosts;
  }
  renderLogEntries([
    {level: "info", message: `开始采集${platformLabels[platform] || platform}，目标为 ${targets.join("、")}。`},
    ...(expandedNotice ? [{level: "warning", message: `目标数量需要更多作品，已自动把“最多检索作品数”扩展到 ${expandedPosts}。`}] : []),
    {level: "info", message: `本次最多检查 ${body.max_posts} 个作品，请稍候。`}
  ]);
  try {
    const response = await fetch("/api/search", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(body)
    });
    let data;
    try {
      data = await response.json();
    } catch (_error) {
      throw new Error(`服务器返回内容无法读取（HTTP ${response.status}）`);
    }
    if (!response.ok) {
      const rawError = data && data.error;
      throw new Error((rawError && rawError.message) || rawError || `请求失败（HTTP ${response.status}）`);
    }
    if (response.status === 202 && data.task_id) {
      renderTaskProgress(data);
      data = await waitForTask(data.task_id);
    }
    renderTaskReport(data.task_report, data);
    lastResult = data;
    lastPlatform = platform;
    renderWorks(data.works);
    renderItems(data.items);
  } catch (error) {
    renderLogEntries([{
      level: "error",
      message: `无法连接到桌面采集服务：${error.message || error}`,
      action: "确认桌面版仍在运行，并检查网络连接后重试。"
    }]);
  } finally {
    button.disabled = false;
    button.textContent = originalButtonText;
  }
});
