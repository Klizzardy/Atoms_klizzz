/* Atoms 工作台 —— 对话优先的前端。vanilla JS，轮询 Flask API。 */

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

/* 页面可能挂在 /atoms/ 这类子路径下，所有接口都按当前页面地址生成，
   不能写死根路径 /api，否则会打到主站上去。 */
const API_BASE = new URL("api/", document.baseURI);
function apiUrl(path) {
  return new URL(String(path).replace(/^\/?api\//, ""), API_BASE).toString();
}

const STATUS_TEXT = {
  queued: "排队中",
  running: "生成中",
  succeeded: "已完成",
  failed: "失败",
  cancelled: "已停止",
};

const HOME_EXAMPLES = [
  ["摩旅费用计算器", "做一个摩旅费用计算器，可输入总里程、百公里油耗、油价、过路费和住宿费，实时计算总费用和每公里成本，并列出各项费用。"],
  ["个人博客首页", "做一个个人博客首页，包含简介、文章列表和标签筛选。用示例文章填充列表，点击文章可读详情，并能回到首页。"],
  ["航班里程记录表", "做一个航班里程记录表，可添加和删除记录，字段包括日期、出发机场、到达机场和里程。实时汇总总里程，并在当前浏览器保存记录。"],
];
const WORKSPACE_KEY = "atmos:workspace:v1";
const THEME_KEY = "atmos:theme";

function applyTheme(theme, persist = true) {
  const next = theme === "light" ? "light" : "dark";
  document.documentElement.dataset.theme = next;
  document.documentElement.style.colorScheme = next;
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute("content", next === "light" ? "#f7f4ef" : "#08090c");
  const btn = $("#themeToggle");
  if (btn) {
    const label = next === "light" ? "切换到深色主题" : "切换到浅色主题";
    btn.setAttribute("aria-label", label);
    btn.title = label;
  }
  if (persist) {
    try { localStorage.setItem(THEME_KEY, next); } catch (e) { /* ignore */ }
  }
}

function toggleTheme() {
  applyTheme(document.documentElement.dataset.theme === "light" ? "dark" : "light");
}

const ICON_CHECK =
  '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><circle cx="8" cy="8" r="6.2"/><path d="M5 8.3l2 2 4-4.2"/></svg>';
const ICON_X =
  '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><circle cx="8" cy="8" r="6.2"/><path d="M5.8 5.8l4.4 4.4M10.2 5.8l-4.4 4.4"/></svg>';
const ICON_CLOCK =
  '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><circle cx="8" cy="8" r="6.2"/><path d="M8 4.6V8l2.4 1.4"/></svg>';
const ICON_CHEV =
  '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M4 6l4 4 4-4"/></svg>';

function activityIcon(status) {
  if (status === "failed" || status === "cancelled") return ICON_X;
  if (status === "queued" || status === "running" || status === "stopping") return ICON_CLOCK;
  return ICON_CHECK;
}

const state = {
  projects: [],
  selectedProjectId: null,
  project: null,
  versions: [],
  favoritesOnly: false,
  jobs: [],
  previewVersionId: null,
  baseVersionId: null,
  detailError: "",
  mode: "chat",
  tab: "preview",
  device: "desktop",
  timer: null,
  draftProject: false,
  openActivities: new Set(),
  feedSig: "",
  queue: [],
  flushing: false,
  access: null,
  sourceHtml: "",
  sourceLineCount: 0,
  localChats: [],
};

const projectDrafts = new Map();
const originJobs = new Map();
const deletingProjects = new Set();
const submittingProjects = new Set();
const stoppingJobs = new Set();
const activities = new Map(); // job public_id -> {after, events, seen, loadedStatus, pending, error}

let projectListRequest = 0;
let detailRequest = 0;
let projectsMarkup = "";
let retryRequest = 0;
let diffRequest = 0;
let sourceKey = null;
let sourceToken = 0;
let originRequest = 0;
let homeProjectsMarkup = "";

/* ------------------------------ helpers ------------------------------ */

async function api(path, opts = {}) {
  const options = { credentials: "same-origin", ...opts };
  if (opts.body && typeof opts.body !== "string") {
    options.body = JSON.stringify(opts.body);
    options.headers = { "Content-Type": "application/json", ...(opts.headers || {}) };
  }
  const res = await fetch(apiUrl(path), options);
  const ct = res.headers.get("content-type") || "";
  const data = ct.includes("application/json") ? await res.json() : await res.text();
  if (!res.ok) {
    const msg = (data && data.error) || `请求失败 (HTTP ${res.status})`;
    const err = Object.assign(new Error(msg), { status: res.status, data });
    err.needInvite = Boolean(data && data.need_invite);
    throw err;
  }
  return data;
}

function escapeHtml(s) {
  return String(s ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function fmtTime(iso) {
  if (!iso) return "—";
  return String(iso).replace("T", " ").slice(5, 16);
}

function fmtClock(iso) {
  if (!iso) return "";
  return String(iso).replace("T", " ").slice(11, 16);
}

function dayLabel(iso) {
  const s = String(iso || "").replace("T", " ");
  const [y, m, d] = s.slice(0, 10).split("-");
  if (!y) return "";
  return `${y}年${Number(m)}月${Number(d)}日`;
}

function fmtBytes(n) {
  if (!n && n !== 0) return "";
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / 1024 / 1024).toFixed(2)} MB`;
}

function localIso(d = new Date()) {
  const p = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ` +
    `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

let toastTimer = null;
function toast(msg, isError = false) {
  const el = $("#toast");
  el.textContent = msg;
  el.classList.toggle("error", isError);
  el.classList.remove("hidden");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.add("hidden"), isError ? 7000 : 3200);
}

function activeJob() {
  return state.jobs.find((j) => j.status === "queued" || j.status === "running") || null;
}

function isStopping(job) {
  return !!job && (stoppingJobs.has(job.public_id) || (job.status === "running" && !!job.stop_requested_at));
}

function currentBase() {
  return state.baseVersionId ?? state.project?.current_version_id ?? null;
}

function chosenVersion() {
  if (!state.versions.length) return null;
  const id = state.previewVersionId ?? state.project?.current_version_id;
  return state.versions.find((v) => v.id === id)
    || state.versions.find((v) => v.id === state.project?.current_version_id)
    || state.versions[0];
}

function isMobileLayout() {
  return window.matchMedia("(max-width: 860px)").matches;
}

function isWideLayout() {
  return window.matchMedia("(min-width: 1101px)").matches;
}

/* ------------------------------ projects ------------------------------ */

function readSaved(key) {
  try { return JSON.parse(localStorage.getItem(key) ?? "null"); }
  catch (_err) { return null; }
}

function writeSaved(key, value) {
  try {
    if (value === null) localStorage.removeItem(key);
    else {
      const encoded = JSON.stringify(value);
      if (localStorage.getItem(key) !== encoded) localStorage.setItem(key, encoded);
    }
  } catch (_err) {
    // The current workspace still works if browser storage is unavailable.
  }
}

function chatKey() {
  return state.selectedProjectId || (state.draftProject ? "__draft__" : null);
}

function loadLocalChats() {
  const key = chatKey();
  const saved = key ? readSaved(`atmos:chats:${key}`) : null;
  state.localChats = Array.isArray(saved)
    ? saved.filter((item) => item && typeof item.prompt === "string"
      && typeof item.reply === "string").slice(-50)
    : [];
}

function saveLocalChats() {
  const key = chatKey();
  if (!key) return;
  writeSaved(`atmos:chats:${key}`, state.localChats.slice(-50));
}

function addLocalChat(prompt, reply) {
  state.localChats.push({ prompt, reply, at: localIso() });
  state.localChats = state.localChats.slice(-50);
  saveLocalChats();
  render();
}

function localChatMarkup(chat) {
  const time = escapeHtml(fmtClock(chat.at) || "刚刚");
  return `
    <div class="turn user-turn">
      <div class="bubble">${escapeHtml(chat.prompt)}</div>
      <span class="turn-time">${time}</span>
    </div>
    <div class="turn agent-turn">
      <div class="agent-head">
        <span class="avatar">A</span>
        <span class="agent-name">Atoms</span>
        <span class="agent-role">构建助手</span>
        <time class="agent-time">${time}</time>
      </div>
      <div class="agent-body">
        <div class="chat-reply">${escapeHtml(chat.reply)}</div>
      </div>
    </div>`;
}

function draftFor(key) {
  const draft = projectDrafts.get(key) ?? readSaved(`atmos:draft:${key}`);
  return { prompt: typeof draft?.prompt === "string" ? draft.prompt : "", base: Number(draft?.base) || null };
}

function forgetDraft(key) {
  projectDrafts.delete(key);
  writeSaved(`atmos:draft:${key}`, null);
}

async function loadProjects() {
  const request = ++projectListRequest;
  const data = await api("/api/projects");
  if (request !== projectListRequest) return;
  state.projects = data.projects || [];
  renderProjects();
}

function reloadProjects() {
  loadProjects().catch((err) => toast(err.message, true));
}

function renderProjects() {
  const count = state.projects.length;
  $("#projectCount").textContent = count ? `${count}` : "";
  $("#projectEmpty").classList.toggle("hidden", count > 0);
  if (state.draftProject) renderHome();

  const markup = state.projects
    .map((p) => {
      const active = !state.draftProject && state.selectedProjectId === p.id;
      const st = p.last_job_status || "";
      const title = escapeHtml(p.title);
      const deleting = deletingProjects.has(p.id);
      return `
        <li class="project-item ${active ? "active" : ""}" data-pid="${escapeHtml(p.id)}">
          <button type="button" class="project-open" ${active ? 'aria-current="true"' : ""}>
            <span class="pi-top">
              <span class="pi-title" title="${title}">${title}</span>
              <span class="dot ${escapeHtml(st)}" title="${escapeHtml(STATUS_TEXT[st] || "尚无任务")}"></span>
            </span>
            <span class="pi-sub">
              <span>${p.version_count ? `v${p.current_version_no} · ${p.version_count} 版` : "尚无版本"}</span>
              <span>${fmtTime(p.updated_at)}</span>
            </span>
          </button>
          <button type="button" class="project-del" title="删除应用" aria-label="删除应用 ${title}"
            ${deleting ? "disabled" : ""}>×</button>
        </li>`;
    })
    .join("");

  if (markup === projectsMarkup) return;
  const focused = document.activeElement;
  const item = focused && $("#projectList").contains(focused)
    ? focused.closest(".project-item") : null;
  projectsMarkup = markup;
  $("#projectList").innerHTML = markup;
  if (item) {
    const sel = focused.matches(".project-del") ? ".project-del" : ".project-open";
    $("#projectList").querySelector(`[data-pid="${CSS.escape(item.dataset.pid)}"] ${sel}`)
      ?.focus({ preventScroll: true });
  }
}

async function selectProject(pid) {
  if (!pid) {
    startNewProject();
    return;
  }
  if (state.selectedProjectId !== pid || state.draftProject) {
    stopPoll();
    saveDraft();
    const draft = draftFor(pid);
    const view = readSaved(`atmos:view:${pid}`);
    state.selectedProjectId = pid;
    state.draftProject = false;
    state.project = null;
    state.versions = [];
    state.favoritesOnly = false;
    $("#versionEditor").close();
    state.jobs = [];
    state.previewVersionId = Number(view?.version) || null;
    state.baseVersionId = draft?.base ?? null;
    state.detailError = "";
    sourceKey = null;
    ++sourceToken;
    state.sourceHtml = "";
    state.sourceLineCount = 0;
    state.openActivities.clear();
    originJobs.clear();
    ++originRequest;
    state.feedSig = "";
    loadLocalChats();
    $("#promptInput").value = draft?.prompt ?? "";
    ++retryRequest;
    $("#diffDialog").close();
    $("#replaceDialog").close();
    ++replaceRequest;
    loadQueue(pid);
    setTab(view?.tab === "source" ? "source" : "preview");
    writeSaved(WORKSPACE_KEY, pid);
    closeMobileRail();
    render();
    autoGrowPrompt();
  }
  await refreshDetail(pid);
}

async function deleteProject(pid) {
  const project = state.projects.find((p) => p.id === pid);
  if (!project || deletingProjects.has(pid)) return;
  const ongoing = ["queued", "running"].includes(project.last_job_status)
    ? "\n已开始的云端生成可能仍会继续。" : "";
  if (!confirm(`删除「${project.title}」？应用、版本历史和任务记录将永久删除。${ongoing}`)) return;

  deletingProjects.add(pid);
  renderProjects();
  try {
    await api(`/api/projects/${pid}`, { method: "DELETE" });
  } catch (err) {
    if (err.status !== 404) {
      deletingProjects.delete(pid);
      renderProjects();
      toast(`删除失败：${err.message}`, true);
      return;
    }
  }

  deletingProjects.delete(pid);
  ++projectListRequest;
  const index = state.projects.findIndex((p) => p.id === pid);
  state.projects = state.projects.filter((p) => p.id !== pid);
  const next = state.projects[index] ?? state.projects[index - 1] ?? state.projects[0];
  if (state.selectedProjectId === pid) {
    await selectProject(next?.id ?? null);
  } else {
    renderProjects();
  }
  forgetDraft(pid);
  writeSaved(`atmos:view:${pid}`, null);
  toast(`已删除「${project.title}」`);
  reloadProjects();
}

/* ------------------------------ detail ------------------------------ */

async function refreshDetail(pid = state.selectedProjectId) {
  if (!pid || pid !== state.selectedProjectId) return;
  const request = ++detailRequest;
  try {
    const data = await api(`/api/projects/${pid}`);
    if (request !== detailRequest || pid !== state.selectedProjectId) return;
    const prevLast = state.jobs[0];
    const previousCurrent = state.project?.current_version_id ?? null;
    const followingCurrent = state.previewVersionId === previousCurrent;

    state.project = data.project;
    state.versions = data.versions || [];
    state.jobs = data.jobs || [];
    state.detailError = "";

    const listed = state.projects.find((p) => p.id === data.project.id);
    if (listed) {
      Object.assign(listed, data.project);
      renderProjects();
    }

    if (followingCurrent || !state.versions.some((v) => v.id === state.previewVersionId)) {
      state.previewVersionId = state.project.current_version_id;
    }

    const nowLast = state.jobs[0];
    if (prevLast && nowLast && prevLast.public_id === nowLast.public_id
      && prevLast.status !== nowLast.status && nowLast.status === "succeeded") {
      toast("新版本已生成");
    }

    render();
    schedulePoll();
    if (!activeJob()) flushQueue();
  } catch (err) {
    if (request !== detailRequest || pid !== state.selectedProjectId) return;
    if (!state.project) {
      state.detailError = err.message;
      renderChat();
    }
    toast(err.message, true);
    if (activeJob()) {
      stopPoll();
      state.timer = setTimeout(() => refreshDetail(), 4000);
    } else {
      stopPoll();
    }
  }
}

function schedulePoll() {
  stopPoll();
  if (activeJob()) state.timer = setTimeout(() => refreshDetail(), 2000);
}

function stopPoll() {
  if (state.timer) {
    clearTimeout(state.timer);
    state.timer = null;
  }
}

/* ------------------------------ render ------------------------------ */

function render() {
  renderHome();
  renderHomeChat();
  renderHeader();
  renderAccess();
  renderChat();
  renderComposer();
  renderQueue();
  renderViewer();
  renderVersions();
  syncActivities();
}

function renderHeader() {
  const name = state.draftProject ? "新应用" : state.project?.title || "";
  const el = $("#currentProjectName");
  el.textContent = name;
  el.classList.toggle("hidden", !name);
  $("#historyBtn").disabled = !state.versions.length;
}

function renderAccess() {
  const btn = $("#inviteBtn");
  if (!btn) return;
  const access = state.access;
  if (access && access.tier === "invited") {
    btn.textContent = "已解锁";
    btn.title = access.label ? `邀请码：${access.label}（不限次生成）` : "已解锁，不限次生成";
    btn.classList.add("is-invited");
    return;
  }
  const remaining = Number.isInteger(access?.anon_remaining) ? access.anon_remaining : null;
  btn.textContent = remaining === null ? "匿名体验"
    : remaining > 0 ? `匿名 ${remaining} 次` : "额度用完";
  btn.title = "点击输入邀请码，解锁不限次生成";
  btn.classList.remove("is-invited");
}

function openInviteDialog(message = "") {
  const dialog = $("#inviteDialog");
  const status = $("#inviteStatus");
  status.textContent = message || "";
  status.classList.toggle("is-error", Boolean(message));
  if (!dialog.open) dialog.showModal();
  $("#inviteInput").focus();
}

function maybePromptInvite(err) {
  if (err && err.needInvite) openInviteDialog(err.message);
}

async function refreshMe() {
  try {
    state.access = await api("/api/me");
    renderAccess();
  } catch (_err) {
    // Header keeps the anonymous label; the main request surfaces the error.
  }
}

async function submitInvite(event) {
  event.preventDefault();
  const input = $("#inviteInput");
  const status = $("#inviteStatus");
  const code = input.value.trim();
  if (!code) {
    status.textContent = "请输入邀请码";
    status.classList.add("is-error");
    return;
  }
  const btn = $("#inviteSubmit");
  btn.disabled = true;
  status.textContent = "正在验证…";
  status.classList.remove("is-error");
  try {
    const data = await api("/api/invite", { method: "POST", body: { code } });
    state.access = { tier: "invited", label: data.label, anon_remaining: null, anon_enabled: true };
    renderAccess();
    $("#inviteDialog").close();
    input.value = "";
    toast(`已解锁${data.label ? `（${data.label}）` : ""}`);
    await refreshMe();
    if (state.project && !activeJob()) flushQueue();
  } catch (err) {
    status.textContent = err.message;
    status.classList.add("is-error");
  } finally {
    btn.disabled = false;
  }
}

function renderHome() {
  const home = state.draftProject;
  $("#workspace").classList.toggle("is-home", home);
  $(".mode-switch").classList.toggle("hidden", home);
  $("#homeView").classList.toggle("hidden", !home);
  $("#feedScroll").classList.toggle("hidden", home);
  const dock = $("#composerDock");
  const target = home ? $("#homeComposerSlot") : $("#chatView");
  if (dock.parentElement !== target) target.append(dock);
  if (!home) return;
  const examples = $("#homeExamples");
  if (!examples.childElementCount) {
    examples.innerHTML = HOME_EXAMPLES.map(([title], index) =>
      `<li><button class="chip" type="button" data-example="${index}">${escapeHtml(title)}</button></li>`).join("");
  }
  const markup = state.projects.slice(0, 4).map((project) => `
    <li><button type="button" class="home-project" data-home-project="${escapeHtml(project.id)}">
      <strong>${escapeHtml(project.title)}</strong>
      <span>${project.current_version_no ? `当前 v${project.current_version_no}` : "尚无版本"}
        ${project.last_job_status ? ` · ${escapeHtml(STATUS_TEXT[project.last_job_status] || "")}` : ""}</span>
    </button></li>`).join("");
  if (markup !== homeProjectsMarkup) {
    $("#homeProjects").innerHTML = markup;
    homeProjectsMarkup = markup;
  }
  $("#homeRecent").classList.toggle("hidden", !markup);
}

function renderHomeChat() {
  const wrap = $("#homeChat");
  if (!wrap) return;
  const show = state.draftProject && state.localChats.length > 0;
  wrap.classList.toggle("hidden", !show);
  wrap.innerHTML = show ? state.localChats.map(localChatMarkup).join("") : "";
  const examples = document.querySelector(".home-examples");
  if (examples) examples.classList.toggle("hidden", show);
  if (show) {
    $("#homeRecent").classList.add("hidden");
    wrap.scrollTop = wrap.scrollHeight;
  }
}

function feedJobs() {
  const recent = state.jobs.map((job) => originJobs.get(job.public_id) ?? job);
  const known = new Set(recent.map((job) => job.public_id));
  const older = [...originJobs.values()].filter((job) => !known.has(job.public_id))
    .sort((a, b) => (b.created_at || "").localeCompare(a.created_at || ""));
  return [...recent, ...older];
}

function findJob(jid) {
  return originJobs.get(jid) ?? state.jobs.find((job) => job.public_id === jid);
}

function feedSignature() {
  const p = state.project;
  const jobs = feedJobs().map((j) => [
    j.public_id, j.status, isStopping(j), j.has_replacement, j.result_version_id || "", j.base_version_id || "",
    j.prompt, j.error || "", j.note || "",
  ].join(":")).join("|");
  const versions = state.versions.map((v) =>
    [v.id, v.version_no, v.summary || "", v.source_project_title, v.source_version_no].join(":")
  ).join("|");
  const chats = state.localChats.map((c) => [c.prompt, c.reply, c.at].join(":")).join("|");
  return [
    state.selectedProjectId || "draft", state.draftProject ? "1" : "0",
    state.detailError || "", p?.current_version_id || "", p?.title || "", jobs, versions, chats,
  ].join("::");
}

function renderChat(forceStick = false) {
  const feed = $("#chatFeed");
  const scroll = $("#feedScroll");
  const sig = feedSignature();
  if (sig !== state.feedSig) {
    const stick = state.mode === "chat" && (forceStick || isNearBottom(scroll));
    state.feedSig = sig;
    feed.innerHTML = buildFeed();
    restoreActivities();
    if (stick) {
      scroll.scrollTop = scroll.scrollHeight;
      requestAnimationFrame(() => { scroll.scrollTop = scroll.scrollHeight; });
    }
  }
  updateScrollButton();
}

function isNearBottom(scroll = $("#feedScroll")) {
  return scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight < 120;
}

function scrollToBottom(smooth = false) {
  const scroll = $("#feedScroll");
  if (smooth) scroll.scrollTo({ top: scroll.scrollHeight, behavior: "smooth" });
  else scroll.scrollTop = scroll.scrollHeight;
}

function updateScrollButton() {
  const show = !state.draftProject && !isNearBottom();
  $("#scrollBottomBtn").classList.toggle("hidden", !show || state.mode !== "chat");
}

function buildFeed() {
  if (state.draftProject) return "";

  if (!state.project) {
    if (state.detailError) {
      return emptyChatMarkup({ title: "应用加载失败", sub: `${state.detailError}。可以重新点选左侧应用重试。` });
    }
    if (state.selectedProjectId) {
      return emptyChatMarkup({ title: "正在加载应用…", sub: "" });
    }
    return emptyChatMarkup({
      title: "选择一个应用",
      sub: "从左侧选一个应用继续，或点右上角「+ 新建」开始。",
    });
  }

  const copyOrigin = state.versions.find((v) => v.source_project_title && v.source_version_no);
  const sourceText = copyOrigin ? `复制自 ${copyOrigin.source_project_title} v${copyOrigin.source_version_no}` : "";
  if (!state.jobs.length && !state.localChats.length) {
    return emptyChatMarkup({
      title: state.project.title,
      sub: copyOrigin
        ? `${sourceText}。可以预览副本 v${copyOrigin.version_no}，或在下方描述要修改什么。`
        : "这个应用还没有生成记录。在下面描述你想做的内容，第一条消息会开始构建。",
    });
  }

  const entries = [
    ...feedJobs().map((job) => ({ at: job.created_at, job })),
    ...state.localChats.map((chat) => ({ at: chat.at, chat })),
  ].sort((a, b) => String(a.at || "").localeCompare(String(b.at || "")));
  const parts = sourceText ? [`<p class="copy-origin">${escapeHtml(sourceText)}</p>`] : [];
  let lastDay = "";
  for (const entry of entries) {
    const day = String(entry.at || "").slice(0, 10);
    if (day && day !== lastDay) {
      lastDay = day;
      parts.push(`<div class="day-divider">${escapeHtml(dayLabel(entry.at))}</div>`);
    }
    parts.push(entry.job ? turnMarkup(entry.job) : localChatMarkup(entry.chat));
  }
  return parts.join("");
}

function emptyChatMarkup({ title, sub }) {
  return `
    <div class="empty-chat">
      <div class="empty-logo">A</div>
      <h2 class="empty-title">${escapeHtml(title)}</h2>
      ${sub ? `<p class="empty-sub">${escapeHtml(sub)}</p>` : ""}
    </div>`;
}

function turnMarkup(job) {
  const result = state.versions.find((v) => v.id === job.result_version_id) || null;
  const active = job.status === "queued" || job.status === "running";
  const stopping = isStopping(job);
  const activityStatus = stopping ? "stopping" : job.status;
  const open = active || state.openActivities.has(job.public_id);
  return `
    <div class="turn user-turn" data-origin-jid="${escapeHtml(job.public_id)}" tabindex="-1">
      <div class="bubble">${escapeHtml(job.prompt)}</div>
      <span class="turn-time">${escapeHtml(fmtClock(job.created_at) || "刚刚")}</span>
    </div>
    <div class="turn agent-turn" data-jid="${escapeHtml(job.public_id)}">
      <div class="agent-head">
        <span class="avatar">A</span>
        <span class="agent-name">Atoms</span>
        <span class="agent-role">构建助手</span>
        <time class="agent-time">${escapeHtml(fmtClock(job.created_at))}</time>
      </div>
      <div class="agent-body">
        <div class="activity-card ${open ? "open" : ""} is-${escapeHtml(activityStatus)}" data-jid="${escapeHtml(job.public_id)}">
          <button type="button" class="activity-toggle" aria-expanded="${open}">
            <span class="activity-icon">${activityIcon(activityStatus)}</span>
            <span class="activity-label">${escapeHtml(activityBaseLabel(job))}</span>
            <span class="chev">${ICON_CHEV}</span>
          </button>
          <div class="activity-panel">
            <div class="activity-inner">
              <ol class="activity-list"></ol>
              <ol class="activity-list activity-live"></ol>
              <div class="activity-empty"></div>
            </div>
          </div>
        </div>
        ${job.status === "succeeded" && result ? versionCardMarkup(job, result) : ""}
        ${job.status === "failed" && job.error ? `
          <div class="error-card">
            <div class="error-title">生成失败</div>
            <div class="error-text">${escapeHtml(job.error)}</div>
          </div>` : ""}
        ${job.note ? `<div class="note-line">${escapeHtml(job.note)}</div>` : ""}
        ${stopping ? `<div class="note-line">${job.has_replacement ? "确认停止后将发送替换需求。" : "正在确认旧任务已经停止。"}</div>` : ""}
        ${job.status === "queued" && !stopping ? '<div class="note-line">等待 worker 领取任务…</div>' : ""}
        ${job.status === "running" && !stopping ? '<div class="note-line">生成完成后会自动写入新版本。</div>' : ""}
        <div class="msg-actions">
          ${job.base_version_id && job.status !== "queued" && job.status !== "running"
            ? '<button type="button" class="msg-action" data-act="revert">↩ 回退到生成前</button>' : ""}
          <button type="button" class="msg-action" data-act="copy">复制需求</button>
          ${active && !stopping ? '<button type="button" class="msg-action danger" data-act="stop">停止生成</button><button type="button" class="msg-action" data-act="replace">编辑后重发</button>' : ""}
          ${result ? '<button type="button" class="msg-action" data-act="preview">预览</button>' : ""}
          ${result ? '<button type="button" class="msg-action" data-act="continue">继续修改</button>' : ""}
          ${job.status === "failed" || job.status === "cancelled" ? '<button type="button" class="msg-action" data-act="retry">编辑后重试</button>' : ""}
          ${job.status === "failed" && job.has_replacement ? '<button type="button" class="msg-action" data-act="recover">取回替换需求</button>' : ""}
        </div>
      </div>
    </div>`;
}

function activityBaseLabel(job) {
  if (isStopping(job)) return "正在停止";
  if (job.status === "cancelled") return "已停止";
  if (job.status === "queued") return "排队中";
  if (job.status === "running") return "正在生成";
  if (job.status === "failed") return "生成失败";
  return "生成完成";
}

function versionCardMarkup(job, v) {
  const current = v.id === state.project?.current_version_id;
  const base = state.versions.find((item) => item.id === job.base_version_id);
  return `
    <div class="version-card" data-vid="${v.id}">
      <div class="version-top">
        <span class="version-name">版本 ${v.version_no}</span>
        ${current ? '<span class="version-badge">当前</span>' : ""}
      </div>
      ${v.summary ? `<div class="version-summary">${escapeHtml(v.summary)}</div>` : ""}
      <div class="version-meta">v${v.version_no} · ${fmtBytes(v.size_bytes)} · ${escapeHtml(fmtTime(v.created_at))}</div>
      <div class="version-actions">
        <button type="button" class="vbtn ${current ? "primary" : ""}" data-vact="open">打开预览</button>
        ${base ? `<button type="button" class="vbtn" data-vact="diff">对比基线 v${base.version_no}</button>` : ""}
        <button type="button" class="vbtn" data-vact="download">下载</button>
        ${current ? "" : '<button type="button" class="vbtn" data-vact="restore">设为当前</button>'}
      </div>
    </div>`;
}

function renderComposer() {
  const input = $("#promptInput");
  const hasContext = !!state.project || state.draftProject;
  input.placeholder = state.draftProject
    ? "描述你想做的应用…"
    : state.project
      ? "描述要修改什么，Enter 发送…"
      : "先选择一个应用，或新建一个";

  const job = activeJob();
  $("#composerHint").textContent = !hasContext
    ? ""
    : job
      ? isStopping(job) ? "正在停止 · 可继续编辑草稿" : "任务进行中 · 新消息会排队"
      : "Enter 发送 · Shift+Enter 换行";

  renderBaseSelect();
  updateSendState();
}

function renderBaseSelect() {
  const sel = $("#baseVersionSelect");
  const current = state.project?.current_version_id;
  $("#baseVersionLabel").classList.toggle("hidden", !state.versions.length);
  sel.classList.toggle("hidden", !state.versions.length);
  if (!state.project || !state.versions.length) {
    sel.disabled = true;
    if (sel.innerHTML !== '<option value="">尚无版本</option>') {
      sel.innerHTML = '<option value="">尚无版本</option>';
    }
    sel.value = "";
    return;
  }
  if (!state.versions.some((v) => v.id === state.baseVersionId)) {
    state.baseVersionId = null;
  }
  const options = [
    `<option value="">当前 v${state.project.current_version_no}</option>`,
    ...state.versions.filter((v) => v.id !== current || v.id === state.baseVersionId).map(
      (v) => `<option value="${v.id}">${v.id === current ? "固定" : "历史"} v${v.version_no}</option>`
    ),
  ].join("");
  if (sel.innerHTML !== options) sel.innerHTML = options;
  sel.value = String(state.baseVersionId ?? "");
  sel.disabled = deletingProjects.has(state.project.id);
}

function updateSendState() {
  const input = $("#promptInput");
  const can = (!!state.project || state.draftProject)
    && !deletingProjects.has(state.project?.id)
    && !submittingProjects.has(state.project?.id || "draft") && !isStopping(activeJob());
  $("#sendBtn").disabled = !can || !input.value.trim();
}

/* ------------------------------ activity ------------------------------ */

function activityView(jid) {
  let view = activities.get(jid);
  if (!view) {
    view = { after: "0", events: [], live: [], keys: new Set(), seen: new Set(),
      loadedStatus: null, pending: false, error: false };
    activities.set(jid, view);
  }
  return view;
}

function activityCardFor(jid) {
  return $(`#chatFeed .activity-card[data-jid="${CSS.escape(jid)}"]`);
}

function restoreActivities() {
  $$("#chatFeed .activity-card").forEach((card) => {
    const jid = card.dataset.jid;
    const open = state.openActivities.has(jid);
    card.classList.toggle("open", open);
    card.querySelector(".activity-toggle")?.setAttribute("aria-expanded", String(open));
    paintActivity(jid);
  });
}

function paintActivity(jid) {
  const card = activityCardFor(jid);
  if (!card) return;
  const job = findJob(jid);
  if (!job) return;
  const view = activityView(jid);
  const label = card.querySelector(".activity-label");
  const count = view.events.length;
  label.innerHTML = escapeHtml(activityBaseLabel(job))
    + (count ? ` · <span class="activity-count">${count} 步</span>` : "");

  card.className = `activity-card ${state.openActivities.has(jid) ? "open" : ""} is-${isStopping(job) ? "stopping" : job.status}`;
  card.querySelector(".activity-toggle")?.setAttribute(
    "aria-expanded", String(state.openActivities.has(jid))
  );

  const list = card.querySelector(".activity-list");
  const live = card.querySelector(".activity-live");
  const empty = card.querySelector(".activity-empty");
  if (!list || !empty) return;
  const rendered = Number(list.dataset.count || "0");
  if (rendered > view.events.length) {
    list.replaceChildren();
    list.dataset.count = "0";
  }
  const start = Number(list.dataset.count || "0");
  const opened = Array.from(live.querySelectorAll("details[open]"), (el) => el.closest("li").dataset.eventKey);
  for (let i = start; i < view.events.length; i += 1) {
    list.insertAdjacentHTML("beforeend", eventMarkup(view.events[i]));
  }
  list.dataset.count = String(view.events.length);
  const liveMarkup = view.live.filter((ev) => !view.keys.has(ev.key)).map(eventMarkup).join("");
  if (live.dataset.markup !== liveMarkup) {
    live.dataset.markup = liveMarkup;
    live.innerHTML = liveMarkup;
    for (const key of opened) {
      const details = card.querySelector(`[data-event-key="${CSS.escape(key)}"] details`);
      if (details) details.open = true;
    }
  }
  let msg = "";
  if (!count && !live.firstElementChild) {
    if (view.error) msg = "活动暂不可用，收起后重新展开可重试。";
    else if (!view.pending && view.loadedStatus === null) msg = "正在读取活动…";
    else if (job.status === "queued") msg = "等待 worker 领取任务";
    else if (job.status === "running") msg = "等待活动更新…";
    else msg = "本轮没有可显示的活动记录";
  }
  empty.textContent = state.openActivities.has(jid) ? msg : "";
  empty.classList.toggle("hidden", !msg);
}

function eventMarkup(ev) {
  const time = escapeHtml(String(ev.created_at || "").slice(11, 19));
  const attrs = `data-event-key="${escapeHtml(ev.key || ev.id || "")}"`;
  if (ev.kind === "reasoning") {
    return `<li class="activity-event is-reasoning" ${attrs}>
      <time class="event-time">${time}</time>
      <details><summary>Agent 思考输出</summary><p>${escapeHtml(ev.text)}</p></details>
    </li>`;
  }
  return `<li class="activity-event" ${attrs}>
    <time class="event-time">${time}</time>
    <div class="event-text">${escapeHtml(ev.text)}</div>
  </li>`;
}

async function loadActivity(jid, force = false) {
  const view = activityView(jid);
  const job = findJob(jid);
  if (!job || view.pending) return;
  const pid = state.selectedProjectId;
  const active = job.status === "queued" || job.status === "running";
  if (!force && !active && view.loadedStatus === job.status) return;

  const stick = state.mode === "chat" && isNearBottom();
  view.pending = true;
  view.error = false;
  try {
    let more;
    do {
      const data = await api(`/api/jobs/${jid}/events?after=${view.after}`);
      for (const ev of data.events || []) {
        if (view.seen.has(ev.id)) continue;
        view.seen.add(ev.id);
        if (ev.key) view.keys.add(ev.key);
        view.events.push(ev);
        view.after = ev.id;
      }
      view.live = active ? data.live || [] : [];
      more = data.has_more && (data.events || []).length > 0;
    } while (more);
    view.loadedStatus = job.status;
  } catch (_err) {
    view.error = true;
  } finally {
    view.pending = false;
  }
  if (pid !== state.selectedProjectId) return;
  const keepAtBottom = stick && isNearBottom();
  paintActivity(jid);
  if (keepAtBottom) {
    scrollToBottom(false);
  }
  const latest = findJob(jid);
  if (latest && latest.status !== job.status) loadActivity(jid);
}

function syncActivities() {
  const active = activeJob();
  if (active && !state.openActivities.has(active.public_id)) {
    state.openActivities.add(active.public_id);
    activityCardFor(active.public_id)?.classList.add("open");
  }
  for (const job of feedJobs()) {
    const open = state.openActivities.has(job.public_id);
    if (!open) continue;
    loadActivity(job.public_id);
  }
}

function toggleActivity(jid) {
  if (state.openActivities.has(jid)) {
    state.openActivities.delete(jid);
    const card = activityCardFor(jid);
    card?.classList.remove("open");
    card?.querySelector(".activity-toggle")?.setAttribute("aria-expanded", "false");
  } else {
    state.openActivities.add(jid);
    const card = activityCardFor(jid);
    card?.classList.add("open");
    card?.querySelector(".activity-toggle")?.setAttribute("aria-expanded", "true");
    const job = findJob(jid);
    if (job) loadActivity(jid, true);
  }
}

/* ------------------------------ viewer ------------------------------ */

const DIAGNOSTIC_LABELS = { runtime: "运行错误", promise: "未处理的 Promise", resource: "脚本加载失败" };
let previewDiagnostics = null;

function resetPreviewDiagnostics() {
  previewDiagnostics = null;
  $("#previewDiagnostics").close();
  renderPreviewDiagnostics();
}

function renderPreviewDiagnostics() {
  const button = $("#previewDiagnosticsBtn");
  const entries = previewDiagnostics?.entries ?? [];
  button.classList.toggle("hidden", state.tab !== "preview" || !chosenVersion());
  button.classList.toggle("has-errors", !!entries.length);
  button.textContent = entries.length ? `预览错误 ${entries.length}` : "预览错误";
  const dialog = $("#previewDiagnostics");
  if (!dialog.open) return;
  $("#diagnosticsTitle").textContent = `v${previewDiagnostics?.versionNo ?? chosenVersion()?.version_no ?? ""} 的预览错误`;
  $("#diagnosticsEmpty").classList.toggle("hidden", !!entries.length);
  const list = $("#diagnosticsList");
  const focused = list.contains(document.activeElement) ? document.activeElement.dataset.error : null;
  list.innerHTML = entries.map((entry, index) => `
    <li>
      <span class="muted">${escapeHtml(DIAGNOSTIC_LABELS[entry.kind])}${entry.place ? ` · ${escapeHtml(entry.place)}` : ""}${entry.count > 1 ? ` · 重复 ${entry.count} 次` : ""}</span>
      <p>${escapeHtml(entry.message)}</p>
      <button class="tool-btn" type="button" data-error="${index}">带到对话</button>
    </li>`).join("");
  if (focused != null) list.querySelector(`[data-error="${focused}"]`)?.focus({ preventScroll: true });
}

function diagnosticText(value, limit) {
  if (typeof value !== "string") return "";
  return value.slice(0, limit).replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f]/g, "")
    .replace(/(https?:\/\/[^\s?#"'<>]+)[?#][^\s"'<>]+/gi, "$1")
    .replace(/(\bBearer\s+|\b(?:api[_ -]?key|access[_ -]?token|password|secret[_ -]?key)\s*[:=]\s*["']?)[^\s"'<>]+/gi, "$1[已隐藏]")
    .trim();
}

function acceptPreviewDiagnostic(event) {
  const session = previewDiagnostics;
  const data = event.data;
  if (!session || event.source !== $("#previewFrame").contentWindow || event.origin !== "null"
    || session.pid !== state.selectedProjectId || session.versionId !== chosenVersion()?.id
    || data?.type !== "atmos:preview-error" || data.channel !== session.channel
    || !Object.hasOwn(DIAGNOSTIC_LABELS, data.kind) || session.received >= 80) return;
  session.received += 1;
  const message = diagnosticText(data.message, 600);
  if (!message) return;
  const source = diagnosticText(data.source, 100);
  const coordinate = (value) => Number.isSafeInteger(value) && value > 0 && value <= 10000000;
  const place = [source, coordinate(data.line) ? `第 ${data.line} 行` : "",
    coordinate(data.column) ? `第 ${data.column} 列` : ""].filter(Boolean).join(" · ");
  const previous = session.entries.find((entry) => entry.kind === data.kind && entry.message === message && entry.place === place);
  if (previous) previous.count += 1;
  else if (session.entries.length < 20) session.entries.push({ kind: data.kind, message, place, count: 1 });
  renderPreviewDiagnostics();
}

function draftPreviewDiagnostic(index) {
  const session = previewDiagnostics;
  const entry = session?.entries[index];
  if (!entry || session.pid !== state.selectedProjectId || session.versionId !== chosenVersion()?.id) return;
  const prompt = [
    `请修复 v${session.versionNo} 的预览错误。`,
    `${DIAGNOSTIC_LABELS[entry.kind]}：${entry.message}`,
    entry.place ? `报错位置：${entry.place}` : "",
    "复现步骤（请补充）：",
  ].filter(Boolean).join("\n");
  const input = $("#promptInput");
  if (input.value.trim() && input.value !== prompt && !confirm("用这条预览错误替换当前草稿？")) return;
  input.value = prompt;
  state.baseVersionId = session.versionId;
  saveDraft();
  $("#previewDiagnostics").close();
  setMode("chat");
  renderComposer();
  autoGrowPrompt();
  input.focus();
  input.setSelectionRange(prompt.length, prompt.length);
}

function setMode(mode) {
  state.mode = mode;
  const wide = isWideLayout();
  $("#chatView").classList.toggle("hidden", !wide && mode !== "chat");
  $("#previewView").classList.toggle("hidden", !wide && mode !== "preview");
  $$(".mode-btn").forEach((btn) => {
    const active = btn.dataset.mode === mode;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-selected", String(active));
  });
  if (wide) {
    renderViewer();
    updateScrollButton();
    return;
  }
  if (mode === "preview") renderViewer();
  else {
    updateScrollButton();
    renderChat();
    requestAnimationFrame(() => { scrollToBottom(false); updateScrollButton(); });
  }
}

function setTab(tab) {
  state.tab = tab;
  $$(".vtab[data-tab]").forEach((btn) => {
    const active = btn.dataset.tab === tab;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-pressed", String(active));
  });
  renderViewer();
}

function renderPreview(v) {
  const shell = $("#previewShell");
  const frame = $("#previewFrame");
  const source = $("#sourceView");
  const showSource = state.tab === "source";
  if (previewDiagnostics && (previewDiagnostics.pid !== state.project?.id || previewDiagnostics.versionId !== v?.id)) {
    resetPreviewDiagnostics();
  }
  shell.classList.toggle("hidden", !v || showSource);
  source.classList.toggle("hidden", !v || !showSource);
  if (!v) return;

  if (showSource) {
    loadSource(state.project.id, v.id);
    return;
  }

  shell.classList.toggle("is-mobile", state.device === "mobile");
  const key = `${state.project.id}:${v.id}`;
  if (frame.dataset.key !== key) {
    frame.dataset.key = key;
    shell.classList.add("loading");
    const channel = Array.from(crypto.getRandomValues(new Uint8Array(16)),
      (value) => value.toString(16).padStart(2, "0")).join("");
    previewDiagnostics = { channel, pid: state.project.id, versionId: v.id, versionNo: v.version_no, received: 0, entries: [] };
    const url = new URL(apiUrl(`/api/projects/${state.project.id}/versions/${v.id}/raw`));
    url.searchParams.set("diagnostics", channel);
    frame.src = url.toString();
    clearTimeout(renderPreview.timer);
    renderPreview.timer = setTimeout(() => shell.classList.remove("loading"), 12000);
  }
}

function renderViewer() {
  const v = chosenVersion();
  const p = state.project;
  const current = p?.current_version_id;
  const hasV = !!v;

  $("#viewerEmpty").classList.toggle("hidden", hasV);
  $("#deviceBtn").disabled = !hasV;
  $("#refreshBtn").disabled = !hasV;
  $("#downloadBtn").disabled = !hasV;
  $("#restoreBtn").disabled = !hasV || v.id === current;
  $("#restoreBtn").classList.toggle("hidden", !hasV || v.id === current);
  $("#viewerMenu").classList.toggle("hidden", !hasV);
  if (!hasV) $("#viewerMenu").open = false;
  $("#openTabBtn").setAttribute("aria-disabled", hasV ? "false" : "true");
  $("#deviceBtn").setAttribute("aria-pressed", String(state.device === "mobile"));
  $("#previewVersionLabel").textContent = v ? `查看 v${v.version_no}` : "";
  $("#currentVersionLabel").textContent = hasV && p.current_version_no ? `当前 v${p.current_version_no}` : "";

  if (hasV) {
    $("#openTabBtn").href = apiUrl(`/api/projects/${p.id}/versions/${v.id}/raw`);
    writeSaved(`atmos:view:${p.id}`, { version: v.id, tab: state.tab });
  } else {
    $("#openTabBtn").removeAttribute("href");
  }

  if (state.mode === "preview" || isWideLayout()) renderPreview(v);
  renderPreviewDiagnostics();
  refreshSourceTools();

  const job = activeJob();
  const failed = state.jobs[0]?.status === "failed";
  const status = $("#stageJobStatus");
  status.className = `stage-status ${job ? `status-${job.status}` : failed ? "status-failed" : ""}`;
  status.textContent = isStopping(job) ? "正在停止"
    : job ? STATUS_TEXT[job.status]
    : state.jobs[0]?.status === "cancelled" ? "已停止"
    : failed ? "上次生成失败" : "";
  $("#viewerStop").classList.toggle("hidden", !job || isStopping(job));

  $("#stageFootNote").textContent = v
    ? `v${v.version_no} · ${fmtBytes(v.size_bytes)} · ${fmtTime(v.created_at)}`
    : "";
}

function invalidatePreview() {
  resetPreviewDiagnostics();
  const frame = $("#previewFrame");
  delete frame.dataset.key;
  frame.removeAttribute("src");
  sourceKey = null;
  ++sourceToken;
  state.sourceHtml = "";
  state.sourceLineCount = 0;
  $("#sourceCode").textContent = "";
  $("#previewShell").classList.remove("loading");
  refreshSourceTools();
}

function refreshSourceTools() {
  const copyBtn = $("#copySourceBtn");
  const lineCount = $("#sourceLineCount");
  const inSource = state.tab === "source" && !!chosenVersion();
  if (copyBtn) {
    copyBtn.classList.toggle("hidden", !inSource);
    copyBtn.disabled = !state.sourceHtml;
    copyBtn.title = state.sourceHtml ? "复制当前版本的全部源码" : "源码还在加载";
  }
  if (lineCount) {
    const show = inSource && !!state.sourceHtml;
    lineCount.classList.toggle("hidden", !show);
    lineCount.textContent = show ? `共 ${state.sourceLineCount} 行` : "";
  }
}

function renderSourceCode(html) {
  const code = $("#sourceCode");
  const lines = String(html ?? "").replace(/\r\n/g, "\n").split("\n");
  const fragment = document.createDocumentFragment();
  for (const line of lines) {
    const row = document.createElement("span");
    row.className = "source-line";
    const text = document.createElement("span");
    text.className = "line-text";
    text.textContent = line || "​";
    row.append(text);
    fragment.append(row);
  }
  code.replaceChildren(fragment);
  state.sourceLineCount = lines.length;
}

async function loadSource(pid, vid) {
  const key = `${pid}:${vid}`;
  if (key === sourceKey) return;
  sourceKey = key;
  const token = ++sourceToken;
  const code = $("#sourceCode");
  state.sourceHtml = "";
  state.sourceLineCount = 0;
  code.textContent = "正在加载源码…";
  refreshSourceTools();
  try {
    const data = await api(`/api/projects/${pid}/versions/${vid}`);
    if (token === sourceToken) {
      const html = data.version.html || "";
      state.sourceHtml = html;
      renderSourceCode(html);
      refreshSourceTools();
    }
  } catch (err) {
    if (token !== sourceToken) return;
    sourceKey = null;
    state.sourceHtml = "";
    state.sourceLineCount = 0;
    code.textContent = `源码加载失败：${err.message}。可点击「源码」重试。`;
    refreshSourceTools();
  }
}

/* ------------------------------ versions drawer ------------------------------ */

let versionsMarkup = "";
const versionMetadataPending = new Set();
let versionEditorTarget = null;

function versionEndpoint(pid, vid) {
  return `/api/projects/${pid}/versions/${vid}`;
}

function renderVersions() {
  const list = $("#versionList");
  const currentId = state.project?.current_version_id;
  const visible = state.favoritesOnly ? state.versions.filter((v) => v.is_favorite) : state.versions;
  $("#favoritesFilter").setAttribute("aria-pressed", String(state.favoritesOnly));
  const empty = $("#versionEmpty");
  empty.classList.toggle("hidden", visible.length > 0);
  empty.textContent = state.favoritesOnly ? "还没有收藏的版本。" : "生成成功后，每个版本都会留在这里。";
  const markup = visible.map((v) => {
    const active = v.id === (state.previewVersionId ?? currentId);
    const recentJob = state.jobs.find((job) => job.result_version_id === v.id);
    const base = state.versions.find((item) => item.id === (v.base_version_id ?? recentJob?.base_version_id));
    const starAction = v.is_favorite ? "取消收藏" : "收藏";
    return `
      <li class="version-item ${active ? "active" : ""}" data-vid="${v.id}">
        <div class="vi-top">
          <span class="vi-no ${v.id === currentId ? "current" : ""}">v${v.version_no}</span>
          <span class="vi-info">
            <span class="vi-time">${escapeHtml(fmtTime(v.created_at))} · ${fmtBytes(v.size_bytes)}</span>
            <button type="button" class="vbtn vi-favorite" data-vact="favorite" aria-label="${starAction} v${v.version_no}"
              title="${starAction}" aria-pressed="${!!v.is_favorite}" ${versionMetadataPending.has(v.id) ? "disabled" : ""}>
              ${v.is_favorite ? "★" : "☆"}
            </button>
          </span>
        </div>
        ${v.summary ? `<div class="vi-summary">${escapeHtml(v.summary)}</div>` : ""}
        ${base ? `<div class="vi-base">基于 v${base.version_no}</div>` : ""}
        ${v.source_project_title ? `<div class="vi-base">复制自 ${escapeHtml(v.source_project_title)} v${v.source_version_no}</div>` : ""}
        ${v.user_note ? `<p class="vi-note">${escapeHtml(v.user_note)}</p>` : ""}
        <div class="vi-actions">
          <button type="button" class="vbtn" data-vact="open">预览</button>
          ${v.job_public_id || recentJob ? '<button type="button" class="vbtn" data-vact="origin">查看原需求</button>' : ""}
          ${base ? `<button type="button" class="vbtn" data-vact="diff" data-base="${base.id}">对比基线</button>` : ""}
          <button type="button" class="vbtn" data-vact="download">下载</button>
          <button type="button" class="vbtn" data-vact="note">${v.user_note ? "编辑备注" : "添加备注"}</button>
          <button type="button" class="vbtn" data-vact="copy">从此版本新建</button>
          ${v.id === currentId ? "" : '<button type="button" class="vbtn" data-vact="restore">设为当前</button>'}
        </div>
      </li>`;
  }).join("");
  if (markup === versionsMarkup) return;
  const focused = document.activeElement;
  const focusedRow = list.contains(focused) && focused.closest("[data-vid]");
  versionsMarkup = markup;
  list.innerHTML = markup;
  if (focusedRow && focused.dataset.vact) {
    const target = list.querySelector(`[data-vid="${focusedRow.dataset.vid}"] [data-vact="${focused.dataset.vact}"]`);
    if (target && !target.disabled) target.focus({ preventScroll: true });
    else if (!target) $("#favoritesFilter").focus({ preventScroll: true });
  }
}

async function saveVersionMetadata(pid, version, changes) {
  if (versionMetadataPending.has(version.id)) return false;
  versionMetadataPending.add(version.id);
  try {
    const metadata = await api(versionEndpoint(pid, version.id), { method: "PATCH", body: changes });
    if (pid === state.selectedProjectId) {
      const current = state.versions.find((item) => item.id === version.id);
      if (current) Object.assign(current, metadata);
      await refreshDetail(pid);
    }
    return true;
  } finally {
    versionMetadataPending.delete(version.id);
    if (pid === state.selectedProjectId) renderVersions();
  }
}

function openVersionEditor(action, version) {
  versionEditorTarget = { action, version, pid: state.selectedProjectId };
  const copying = action === "copy";
  const submit = $("#versionEditorSubmit");
  $("#versionEditorTitle").textContent = copying ? `从 v${version.version_no} 新建应用` : `编辑 v${version.version_no} 的备注`;
  $("#versionNoteField").classList.toggle("hidden", copying);
  $("#versionCopyField").classList.toggle("hidden", !copying);
  $("#versionEditorStatus").textContent = "";
  submit.textContent = copying ? "新建应用" : "保存备注";
  submit.disabled = false;
  const input = copying ? $("#versionCopyName") : $("#versionNote");
  const name = ` · v${version.version_no} 副本`;
  input.value = copying ? [...state.project.title].slice(0, 200 - name.length).join("") + name : version.user_note || "";
  $("#versionEditor").showModal();
  input.focus();
  if (copying) input.select();
}

async function submitVersionEditor(event) {
  event.preventDefault();
  const target = versionEditorTarget;
  const submit = $("#versionEditorSubmit");
  const status = $("#versionEditorStatus");
  if (!target || submit.disabled || target.pid !== state.selectedProjectId) return;
  const copying = target.action === "copy";
  const input = copying ? $("#versionCopyName") : $("#versionNote");
  const value = input.value.trim();
  const count = [...value].length;
  if (copying ? count < 1 || count > 200 : count > 1000) {
    status.textContent = copying ? "请输入 1 到 200 字的副本名称。" : "版本备注最多 1000 字。";
    input.focus();
    return;
  }
  submit.disabled = true;
  status.textContent = copying ? "正在复制版本…" : "正在保存备注…";
  try {
    if (copying) {
      const { project } = await api(`${versionEndpoint(target.pid, target.version.id)}/copy`, {
        method: "POST", body: { title: value },
      });
      state.projects = [project, ...state.projects.filter((p) => p.id !== project.id)];
      renderProjects();
      if (versionEditorTarget === target && target.pid === state.selectedProjectId) {
        $("#versionEditor").close();
        closeDrawer();
        setMode("chat");
        await selectProject(project.id);
        toast("已从选中版本创建副本");
      }
    } else if (await saveVersionMetadata(target.pid, target.version, { user_note: value })) {
      if (versionEditorTarget === target) {
        $("#versionEditor").close();
        toast("版本备注已保存");
      }
    } else if (versionEditorTarget === target) {
      status.textContent = "此版本有操作正在保存，请稍后重试。";
    }
  } catch (err) {
    if (versionEditorTarget === target) status.textContent = err.message;
  } finally {
    if (versionEditorTarget === target) submit.disabled = false;
  }
}

async function showVersionOrigin(version) {
  const jid = version.job_public_id ?? state.jobs.find((job) => job.result_version_id === version.id)?.public_id;
  if (!jid) return;
  const pid = state.selectedProjectId;
  const request = ++originRequest;
  try {
    if (!originJobs.has(jid)) {
      const { job } = await api(`/api/jobs/${jid}`);
      if (request !== originRequest || pid !== state.selectedProjectId) return;
      if (job.result_version_id !== version.id) return;
      originJobs.set(jid, { ...job, public_id: job.id });
    }
    state.previewVersionId = version.id;
    setTab("preview");
    setMode("chat");
    closeDrawer();
    render();
    requestAnimationFrame(() => {
      if (request !== originRequest || pid !== state.selectedProjectId) return;
      const turn = $(`[data-origin-jid="${CSS.escape(jid)}"]`);
      turn?.focus({ preventScroll: true });
      turn?.scrollIntoView({ block: "center" });
    });
  } catch (err) {
    if (request === originRequest && pid === state.selectedProjectId) toast(err.message, true);
  }
}

function openDrawer() {
  renderVersions();
  $("#historyDrawer").classList.add("open");
  $("#historyDrawer").setAttribute("aria-hidden", "false");
  $("#drawerScrim").classList.remove("hidden");
}

function closeDrawer() {
  $("#historyDrawer").classList.remove("open");
  $("#historyDrawer").setAttribute("aria-hidden", "true");
  $("#drawerScrim").classList.add("hidden");
}

/* ------------------------------ queue ------------------------------ */

function queueKey() {
  return state.selectedProjectId || (state.draftProject ? "draft" : null);
}

function loadQueue(pid) {
  state.queue = [];
  const key = pid || "draft";
  try {
    const raw = localStorage.getItem(`atmos:queue:${key}`);
    const arr = JSON.parse(raw || "[]");
    if (Array.isArray(arr)) {
      state.queue = arr
        .filter((item) => item && typeof item.prompt === "string" && item.prompt.trim())
        .map((item) => ({
          id: item.id || qid(), prompt: item.prompt,
          base: Number.isSafeInteger(item.base) && item.base > 0 ? item.base : null,
        }));
    }
  } catch (_err) {
    state.queue = [];
  }
}

function saveQueue() {
  const key = queueKey();
  if (!key) return;
  try {
    localStorage.setItem(`atmos:queue:${key}`, JSON.stringify(state.queue));
  } catch (_err) {
    /* storage full or blocked: queue still works this session */
  }
}

function qid() {
  return Date.now().toString(36) + Math.random().toString(36).slice(2, 6);
}

let queueMarkup = "";

function renderQueue() {
  const wrap = $("#queueWrap");
  const list = $("#queueList");
  const n = state.queue.length;
  wrap.classList.toggle("hidden", !n);
  $("#queueCount").textContent = n ? `${n} 条` : "";
  const markup = state.queue.map((item, i) => `
    <li class="queue-item" data-qid="${item.id}">
      <span class="q-index">${i + 1}</span>
      <span class="q-text" title="${escapeHtml(item.prompt)}">${escapeHtml(item.prompt)}</span>
      <span class="q-actions">
        <button type="button" class="q-btn" data-qact="up" title="上移" ${i === 0 ? "disabled" : ""}>↑</button>
        <button type="button" class="q-btn" data-qact="down" title="下移" ${i === n - 1 ? "disabled" : ""}>↓</button>
        <button type="button" class="q-btn" data-qact="edit" title="编辑">✎</button>
        <button type="button" class="q-btn del" data-qact="del" title="删除">×</button>
      </span>
    </li>`).join("");
  if (markup === queueMarkup) return;
  queueMarkup = markup;
  list.innerHTML = markup;
}

function addToQueue(prompt) {
  state.queue.push({ id: qid(), prompt, base: state.baseVersionId });
  saveQueue();
  renderQueue();
}

function handleQueueAction(e) {
  const btn = e.target.closest("[data-qact]");
  if (!btn) return;
  const item = btn.closest("[data-qid]");
  const id = item?.dataset.qid;
  const index = state.queue.findIndex((q) => q.id === id);
  if (index < 0) return;
  const act = btn.dataset.qact;
  if (act === "up" && index > 0) {
    [state.queue[index - 1], state.queue[index]] = [state.queue[index], state.queue[index - 1]];
  } else if (act === "down" && index < state.queue.length - 1) {
    [state.queue[index + 1], state.queue[index]] = [state.queue[index], state.queue[index + 1]];
  } else if (act === "del") {
    state.queue.splice(index, 1);
  } else if (act === "edit") {
    const input = $("#promptInput");
    if (input.value.trim() && input.value !== state.queue[index].prompt
      && !confirm("用这条排队消息替换输入框里的草稿？")) return;
    input.value = state.queue[index].prompt;
    state.baseVersionId = state.queue[index].base ?? null;
    state.queue.splice(index, 1);
    saveDraft();
    renderBaseSelect();
    autoGrowPrompt();
    updateSendState();
    input.focus();
  }
  saveQueue();
  renderQueue();
}

async function flushQueue() {
  if (state.flushing || state.draftProject) return;
  const pid = state.selectedProjectId;
  if (!pid || !state.project || activeJob() || !state.queue.length) return;
  if (state.jobs[0]?.status === "failed" && state.jobs[0].stop_requested_at) return;
  if (submittingProjects.has(pid)) return;
  state.flushing = true;
  const item = state.queue.shift();
  const queue = state.queue;
  saveQueue();
  renderQueue();
  try {
    const data = await postJob(pid, item.prompt, item.base ?? state.project.current_version_id);
    if (data.chat) {
      handleChatReply(data, item.prompt);
      return;
    }
    await refreshMe();
    await refreshDetail(pid);
  } catch (err) {
    if (pid === state.selectedProjectId) {
      state.queue.unshift(item);
      saveQueue();
      renderQueue();
      maybePromptInvite(err);
      toast(err.message, true);
    } else {
      try {
        localStorage.setItem(`atmos:queue:${pid}`, JSON.stringify([item, ...queue]));
      } catch (_err) {
        // Storage can be unavailable in private browsing.
      }
    }
  } finally {
    state.flushing = false;
  }
}

/* ------------------------------ submit ------------------------------ */

function handleChatReply(data, prompt) {
  const key = chatKey();
  if (key) clearSubmittedDraft(key, prompt);
  addLocalChat(prompt, data.reply || "我是 Atoms，请直接描述你想做的应用。");
  $("#promptInput").focus();
  scrollToBottom(true);
}

async function postJob(pid, prompt, base) {
  const data = await api(`/api/projects/${pid}/jobs`, {
    method: "POST",
    body: { prompt, base_version_id: base },
  });
  if (data.chat) return data;
  if (state.selectedProjectId === pid) {
    const placeholder = {
      public_id: data.job_id,
      kind: base == null ? "generate" : "modify",
      prompt,
      base_version_id: base,
      status: "queued",
      error: null,
      note: null,
      result_version_id: null,
      created_at: localIso(),
    };
    if (!state.jobs.some((j) => j.public_id === data.job_id)) {
      state.jobs.unshift(placeholder);
      state.openActivities.add(data.job_id);
      render();
    }
  }
  return data;
}

async function submitPrompt() {
  const input = $("#promptInput");
  const prompt = input.value.trim();
  if (!prompt) {
    toast("先写下需求", true);
    input.focus();
    return;
  }
  if (deletingProjects.has(state.project?.id)
    || submittingProjects.has(state.project?.id || "draft") || isStopping(activeJob())) return;

  if (state.draftProject) {
    await createDraftProject(prompt);
    return;
  }
  if (!state.project) {
    toast("先选择一个应用", true);
    return;
  }
  if (activeJob()) {
    addToQueue(prompt);
    input.value = "";
    saveDraft();
    autoGrowPrompt();
    updateSendState();
    toast("已加入队列，当前任务完成后自动发送");
    scrollToBottom(true);
    return;
  }

  const pid = state.project.id;
  submittingProjects.add(pid);
  updateSendState();
  renderComposer();
  try {
    const data = await postJob(pid, prompt, currentBase());
    if (data.chat) {
      handleChatReply(data, prompt);
      return;
    }
    clearSubmittedDraft(pid, prompt);
    await refreshMe();
    if (state.selectedProjectId === pid) scrollToBottom(true);
    toast("已提交，正在生成新版本");
    await refreshDetail(pid);
  } catch (err) {
    maybePromptInvite(err);
    toast(err.message, true);
  } finally {
    submittingProjects.delete(pid);
    renderComposer();
  }
  reloadProjects();
}

async function createDraftProject(prompt) {
  submittingProjects.add("draft");
  updateSendState();
  try {
    const data = await api("/api/projects", { method: "POST", body: { prompt } });
    if (data.chat) {
      handleChatReply(data, prompt);
      return;
    }
    clearSubmittedDraft("__draft__", prompt);
    try { localStorage.removeItem("atmos:chats:__draft__"); } catch (_err) { /* ignore */ }
    state.localChats = [];
    state.projects = [data.project, ...state.projects.filter((p) => p.id !== data.project.id)];
    renderProjects();
    await refreshMe();
    if (state.draftProject) await selectProject(data.project.id);
    toast("已开始生成，稍等片刻");
    reloadProjects();
  } catch (err) {
    maybePromptInvite(err);
    toast(err.message, true);
  } finally {
    submittingProjects.delete("draft");
    renderComposer();
  }
}

/* ------------------------------ actions ------------------------------ */

async function restoreVersion(vid, opts = {}) {
  const pid = state.project?.id;
  if (!pid || deletingProjects.has(pid)) return;
  const v = state.versions.find((x) => x.id === vid);
  if (!v) return;
  const message = opts.confirm
    || `把 v${v.version_no} 设为当前版本？之后的修改默认基于它。`;
  if (!confirm(message)) return;
  try {
    const data = await api(`/api/projects/${pid}/versions/${vid}/restore`, { method: "POST" });
    if (state.project?.id === pid) {
      state.project.current_version_id = data.current_version_id;
      state.project.current_version_no = data.version_no;
      state.baseVersionId = null;
      saveDraft();
      state.previewVersionId = data.current_version_id;
      render();
      invalidatePreview();
      toast(`已切换到 v${v.version_no}`);
      await refreshDetail(pid);
    }
    reloadProjects();
  } catch (err) {
    if (state.selectedProjectId === pid) toast(err.message, true);
  }
}

function downloadVersion(v) {
  if (!v || !state.project) return;
  window.location.href = apiUrl(`/api/projects/${state.project.id}/versions/${v.id}/download`);
}

async function showDiff(baseId, resultId) {
  const pid = state.selectedProjectId;
  const base = state.versions.find((v) => v.id === baseId);
  const result = state.versions.find((v) => v.id === resultId);
  if (!pid || !base || !result) return;
  const request = ++diffRequest;
  const dialog = $("#diffDialog");
  const status = $("#diffStatus");
  const code = $("#diffLines");
  $("#diffTitle").textContent = `v${base.version_no} 与 v${result.version_no} 的源码差异`;
  code.classList.add("hidden");
  code.replaceChildren();
  status.textContent = "正在比较两个版本…";
  if (!dialog.open) dialog.showModal();
  try {
    const data = await api(`/api/projects/${pid}/versions/${result.id}/diff?base=${base.id}`);
    if (request !== diffRequest || !dialog.open || pid !== state.selectedProjectId) return;
    status.textContent = data.truncated ? "差异过长，当前只显示部分内容。"
      : data.lines.length ? "" : "两版源码相同。";
    const fragment = document.createDocumentFragment();
    for (const line of data.lines) {
      const row = document.createElement("span");
      if (line.startsWith("+")) row.className = "diff-add";
      if (line.startsWith("-")) row.className = "diff-remove";
      if (line.startsWith("@@")) row.className = "diff-context";
      row.textContent = line || " ";
      fragment.append(row);
    }
    code.append(fragment);
    code.classList.toggle("hidden", !data.lines.length);
  } catch (err) {
    if (request === diffRequest && dialog.open && pid === state.selectedProjectId) {
      status.textContent = err.message;
    }
  }
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    toast("已复制");
  } catch (_err) {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    try {
      document.execCommand("copy");
      toast("已复制");
    } catch (_e) {
      toast("复制失败，请手动选择文本", true);
    }
    ta.remove();
  }
}

let retryPromptRequest = 0;
async function fillJobPrompt(job, replacement = false) {
  const request = ++retryPromptRequest;
  const pid = state.selectedProjectId;
  try {
    const data = await api(`/api/jobs/${job.public_id}`);
    if (request !== retryPromptRequest || pid !== state.selectedProjectId || !state.project) return;
    const input = $("#promptInput");
    const prompt = replacement ? data.job.replacement_prompt : data.job.prompt;
    if (typeof prompt !== "string") return;
    if (input.value.trim() && input.value !== prompt
      && !confirm("用这条任务的需求替换当前草稿？")) return;
    input.value = prompt;
    state.baseVersionId = replacement ? data.job.replacement_base_version_id : data.job.base_version_id;
    saveDraft();
    setMode("chat");
    renderComposer();
    autoGrowPrompt();
    updateSendState();
    input.focus();
  } catch (err) {
    if (request === retryPromptRequest && pid === state.selectedProjectId) toast(err.message, true);
  }
}

async function requestStop(job, replacement) {
  const pid = state.selectedProjectId;
  if (isStopping(job)) return;
  stoppingJobs.add(job.public_id);
  render();
  try {
    const data = await api(`/api/jobs/${job.public_id}/stop`, {
      method: "POST", body: replacement || {},
    });
    if (pid === state.selectedProjectId) {
      const active = state.jobs.find((item) => item.public_id === job.public_id);
      if (active && (active.status === "queued" || active.status === "running")) {
        if (data.status === "stopping") {
          active.status = "running";
          active.stop_requested_at = localIso();
          active.has_replacement = !!replacement;
        } else {
          active.status = "cancelled";
        }
      }
      await refreshDetail(pid);
      reloadProjects();
    }
    return data;
  } finally {
    stoppingJobs.delete(job.public_id);
    if (pid === state.selectedProjectId) render();
  }
}

function stopFromView(job) {
  requestStop(job).catch((err) => {
    maybePromptInvite(err);
    toast(err.message, true);
    refreshDetail();
  });
}

let replaceRequest = 0;
let replaceTarget = null;

async function editReplacement(job) {
  const pid = state.selectedProjectId;
  const request = ++replaceRequest;
  const dialog = $("#replaceDialog");
  replaceTarget = { job, pid };
  $("#replacePrompt").value = "";
  $("#replaceSubmit").disabled = true;
  $("#replaceStatus").textContent = "正在读取原需求…";
  $("#replaceBase").innerHTML = state.versions.length
    ? state.versions.map((v) => `<option value="${v.id}">v${v.version_no}${v.id === state.project.current_version_id ? "（当前版本）" : ""}</option>`).join("")
    : '<option value="">首版生成</option>';
  if (!dialog.open) dialog.showModal();
  try {
    const data = await api(`/api/jobs/${job.public_id}`);
    if (request !== replaceRequest || pid !== state.selectedProjectId || !dialog.open) return;
    $("#replacePrompt").value = data.job.prompt;
    $("#replaceBase").value = String(data.job.base_version_id ?? state.project.current_version_id ?? "");
    $("#replaceSubmit").disabled = false;
    $("#replaceStatus").textContent = "";
    $("#replacePrompt").focus();
  } catch (err) {
    if (request === replaceRequest && dialog.open) $("#replaceStatus").textContent = err.message;
  }
}

async function submitReplacement(event) {
  event.preventDefault();
  const target = replaceTarget;
  const input = $("#replacePrompt");
  const button = $("#replaceSubmit");
  const status = $("#replaceStatus");
  const dialog = $("#replaceDialog");
  const prompt = input.value.trim();
  if (!target || button.disabled || state.selectedProjectId !== target.pid) return;
  if (!prompt || [...prompt].length > 8000) {
    status.textContent = "请输入 1 到 8000 字的新需求。";
    return;
  }
  button.disabled = true;
  status.textContent = "正在提交停止请求…";
  try {
    const data = await requestStop(target.job, { prompt, base_version_id: Number($("#replaceBase").value) || null });
    await refreshMe();
    if (data && replaceTarget === target && dialog.open) dialog.close();
  } catch (err) {
    if (replaceTarget === target && dialog.open) status.textContent = err.message;
  } finally {
    if (replaceTarget === target) button.disabled = false;
  }
}

function keepReplacementDraft() {
  const draft = $("#replacePrompt").value;
  if (!draft.trim() || replaceTarget?.pid !== state.selectedProjectId) return;
  const input = $("#promptInput");
  if (input.value.trim() && input.value !== draft && !confirm("用这条需求替换当前草稿？")) return;
  input.value = draft;
  state.baseVersionId = Number($("#replaceBase").value) || null;
  saveDraft();
  $("#replaceDialog").close();
  renderComposer();
  autoGrowPrompt();
  input.focus();
}

function handleFeedAction(e) {
  const toggle = e.target.closest(".activity-toggle");
  if (toggle) {
    const jid = toggle.closest(".activity-card")?.dataset.jid;
    if (jid) toggleActivity(jid);
    return;
  }

  const vbtn = e.target.closest("[data-vact]");
  if (vbtn) {
    const card = vbtn.closest("[data-vid]");
    const turn = vbtn.closest("[data-jid]");
    const v = state.versions.find((x) => x.id === Number(card?.dataset.vid));
    const job = findJob(turn?.dataset.jid);
    if (!v) return;
    const act = vbtn.dataset.vact;
    if (act === "open") {
      state.previewVersionId = v.id;
      setMode("preview");
      render();
    } else if (act === "download") {
      downloadVersion(v);
    } else if (act === "restore") {
      restoreVersion(v.id);
    } else if (act === "diff" && job) {
      showDiff(job.base_version_id, v.id);
    }
    return;
  }

  const msgBtn = e.target.closest("[data-act]");
  if (!msgBtn) return;
  const turn = msgBtn.closest("[data-jid]");
  const job = findJob(turn?.dataset.jid);
  if (!job) return;
  const result = state.versions.find((v) => v.id === job.result_version_id);
  switch (msgBtn.dataset.act) {
    case "revert": {
      const base = state.versions.find((v) => v.id === job.base_version_id);
      if (!base) return;
      restoreVersion(base.id, {
        confirm: `回退到生成前的 v${base.version_no}？\n之后仍可在版本历史里找回这些版本。`,
      });
      break;
    }
    case "copy":
      copyText(job.prompt);
      break;
    case "preview":
      if (!result) return;
      state.previewVersionId = result.id;
      setMode("preview");
      render();
      break;
    case "continue":
      if (!result) return;
      state.baseVersionId = result.id;
      saveDraft();
      setMode("chat");
      renderComposer();
      $("#promptInput").focus();
      break;
    case "retry":
      fillJobPrompt(job);
      break;
    case "recover":
      fillJobPrompt(job, true);
      break;
    case "stop":
      stopFromView(job);
      break;
    case "replace":
      editReplacement(job);
      break;
  }
}

/* ------------------------------ layout / nav ------------------------------ */

const SPLIT_KEY = "atoms:chat-width:v2";

function applyChatWidth(px) {
  const main = document.querySelector(".main");
  if (!main) return null;
  const rect = main.getBoundingClientRect();
  const minChat = 340;
  const minPreview = 420;
  const handle = 7;
  const maxChat = Math.max(minChat, rect.width - minPreview - handle);
  const width = Math.round(Math.min(Math.max(px, minChat), maxChat));
  main.style.setProperty("--chat-width", `${width}px`);
  return width;
}

function initSplitter() {
  const splitter = $("#mainSplitter");
  const main = document.querySelector(".main");
  if (!splitter || !main) return;

  const saved = Number(localStorage.getItem(SPLIT_KEY));
  if (Number.isFinite(saved) && saved > 0) {
    requestAnimationFrame(() => applyChatWidth(saved));
  }

  let dragging = false;
  const stop = () => {
    if (!dragging) return;
    dragging = false;
    splitter.classList.remove("dragging");
    document.body.classList.remove("resizing");
    const raw = parseFloat(getComputedStyle(main).getPropertyValue("--chat-width"));
    if (Number.isFinite(raw) && raw > 0) {
      localStorage.setItem(SPLIT_KEY, String(Math.round(raw)));
    }
  };

  splitter.addEventListener("pointerdown", (e) => {
    if (!isWideLayout()) return;
    dragging = true;
    splitter.classList.add("dragging");
    document.body.classList.add("resizing");
    splitter.setPointerCapture(e.pointerId);
    e.preventDefault();
  });
  splitter.addEventListener("pointermove", (e) => {
    if (!dragging) return;
    const rect = main.getBoundingClientRect();
    applyChatWidth(e.clientX - rect.left);
  });
  splitter.addEventListener("pointerup", stop);
  splitter.addEventListener("pointercancel", stop);
  splitter.addEventListener("lostpointercapture", stop);
  splitter.addEventListener("dblclick", () => {
    main.style.removeProperty("--chat-width");
    localStorage.removeItem(SPLIT_KEY);
  });
  splitter.addEventListener("keydown", (e) => {
    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
    e.preventDefault();
    const rect = main.getBoundingClientRect();
    const raw = parseFloat(getComputedStyle(main).getPropertyValue("--chat-width"));
    const current = Number.isFinite(raw) && raw > 0 ? raw : rect.width / 3;
    const width = applyChatWidth(current + (e.key === "ArrowRight" ? 24 : -24));
    if (width) localStorage.setItem(SPLIT_KEY, String(width));
  });
}

function syncWideLayout() {
  const main = document.querySelector(".main");
  if (!main) return;
  if (isWideLayout()) {
    $("#chatView").classList.remove("hidden");
    $("#previewView").classList.remove("hidden");
    const raw = parseFloat(getComputedStyle(main).getPropertyValue("--chat-width"));
    if (Number.isFinite(raw) && raw > 0) applyChatWidth(raw);
    renderViewer();
  } else {
    setMode(state.mode);
  }
}

const RAIL_KEY = "atoms:rail-width";
const RAIL_MIN = 96;
const RAIL_MAX = 420;

function defaultRailWidth() {
  return window.innerWidth <= 1180 ? 232 : 264;
}

function railMaxWidth() {
  const ws = $("#workspace");
  if (!ws) return RAIL_MAX;
  const width = ws.getBoundingClientRect().width;
  return isWideLayout()
    ? Math.min(RAIL_MAX, Math.max(220, width - 780))
    : Math.min(360, Math.max(220, width - 360));
}

function applyRailWidth(px) {
  const ws = $("#workspace");
  if (!ws) return null;
  const width = Math.round(Math.min(Math.max(px, RAIL_MIN), railMaxWidth()));
  ws.style.setProperty("--rail-width", `${width}px`);
  ws.classList.toggle("rail-narrow", width < 140);
  return width;
}

function persistRailWidth() {
  const ws = $("#workspace");
  if (!ws) return;
  const raw = parseFloat(ws.style.getPropertyValue("--rail-width"));
  if (Number.isFinite(raw) && raw >= RAIL_MIN) {
    localStorage.setItem(RAIL_KEY, String(Math.round(raw)));
  }
}

function collapseRailByDrag() {
  const ws = $("#workspace");
  ws.classList.remove("rail-resizing");
  ws.classList.add("rail-animating", "rail-off");
  ws.classList.remove("rail-narrow");
  ws.style.setProperty("--rail-width", `${defaultRailWidth()}px`);
  syncRailToggle();
  setTimeout(() => ws.classList.remove("rail-animating"), 320);
}

function initRailResizer() {
  const ws = $("#workspace");
  const handle = $("#railResizer");
  if (!ws || !handle) return;

  const saved = Number(localStorage.getItem(RAIL_KEY));
  if (Number.isFinite(saved) && saved >= RAIL_MIN) {
    requestAnimationFrame(() => {
      const width = applyRailWidth(saved);
      if (width) localStorage.setItem(RAIL_KEY, String(width));
    });
  }

  let dragging = false;
  const stop = () => {
    if (!dragging) return;
    dragging = false;
    handle.classList.remove("dragging");
    ws.classList.remove("rail-resizing");
    persistRailWidth();
  };

  handle.addEventListener("pointerdown", (e) => {
    if (isMobileLayout() || ws.classList.contains("rail-off")) return;
    dragging = true;
    handle.classList.add("dragging");
    ws.classList.add("rail-resizing");
    handle.setPointerCapture(e.pointerId);
    e.preventDefault();
  });
  handle.addEventListener("pointermove", (e) => {
    if (!dragging) return;
    const rect = ws.getBoundingClientRect();
    const raw = e.clientX - rect.left;
    if (raw < RAIL_MIN) {
      dragging = false;
      handle.classList.remove("dragging");
      collapseRailByDrag();
      return;
    }
    applyRailWidth(raw);
  });
  handle.addEventListener("pointerup", stop);
  handle.addEventListener("pointercancel", stop);
  handle.addEventListener("lostpointercapture", stop);
  handle.addEventListener("dblclick", () => {
    ws.style.removeProperty("--rail-width");
    ws.classList.remove("rail-narrow");
    localStorage.removeItem(RAIL_KEY);
  });
  handle.addEventListener("keydown", (e) => {
    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
    e.preventDefault();
    const rail = $("#projectRail");
    const current = rail ? Math.round(rail.getBoundingClientRect().width) : defaultRailWidth();
    const next = current + (e.key === "ArrowRight" ? 24 : -24);
    if (next < RAIL_MIN) {
      collapseRailByDrag();
      return;
    }
    const width = applyRailWidth(next);
    if (width) localStorage.setItem(RAIL_KEY, String(width));
  });
}

function syncRailToggle() {
  const workspace = $("#workspace");
  const toggle = $("#railToggle");
  if (!workspace || !toggle) return;
  if (isMobileLayout()) {
    const open = workspace.classList.contains("rail-open");
    toggle.classList.toggle("is-open", open);
    toggle.classList.remove("is-collapsed");
    toggle.setAttribute("aria-expanded", String(open));
  } else {
    const off = workspace.classList.contains("rail-off");
    toggle.classList.toggle("is-collapsed", off);
    toggle.classList.remove("is-open");
    toggle.setAttribute("aria-expanded", String(!off));
  }
  const handle = $("#railResizer");
  if (handle) {
    handle.tabIndex = (isMobileLayout() || workspace.classList.contains("rail-off")) ? -1 : 0;
  }
}

function toggleRail() {
  const workspace = $("#workspace");
  if (isMobileLayout()) {
    const open = !workspace.classList.contains("rail-open");
    workspace.classList.toggle("rail-open", open);
    $("#railScrim").classList.toggle("hidden", !open);
  } else {
    const off = !workspace.classList.contains("rail-off");
    if (!off) {
      const raw = parseFloat(workspace.style.getPropertyValue("--rail-width"));
      if (!Number.isFinite(raw) || raw < RAIL_MIN) {
        workspace.style.setProperty("--rail-width", `${defaultRailWidth()}px`);
      }
    }
    workspace.classList.add("rail-animating");
    workspace.classList.toggle("rail-off", off);
    setTimeout(() => workspace.classList.remove("rail-animating"), 320);
  }
  syncRailToggle();
}

function closeMobileRail() {
  if (!isMobileLayout()) return;
  $("#workspace").classList.remove("rail-open");
  $("#railScrim").classList.add("hidden");
  syncRailToggle();
}

function startNewProject({ focus = true } = {}) {
  $("#replaceDialog").close();
  $("#versionEditor").close();
  ++replaceRequest;
  saveDraft();
  stopPoll();
  state.selectedProjectId = null;
  state.draftProject = true;
  state.project = null;
  state.versions = [];
  state.favoritesOnly = false;
  state.jobs = [];
  state.previewVersionId = null;
  state.baseVersionId = null;
  state.detailError = "";
  state.openActivities.clear();
  originJobs.clear();
  ++originRequest;
  state.feedSig = "";
  loadLocalChats();
  $("#promptInput").value = draftFor("__draft__").prompt;
  writeSaved(WORKSPACE_KEY, "__draft__");
  loadQueue("draft");
  setMode("chat");
  closeMobileRail();
  closeDrawer();
  render();
  autoGrowPrompt();
  if (focus) $("#promptInput").focus();
}

function saveDraft() {
  const key = state.selectedProjectId || (state.draftProject ? "__draft__" : null);
  if (!key) return;
  const draft = { prompt: $("#promptInput").value, base: state.baseVersionId };
  if (!draft.prompt && !draft.base) {
    forgetDraft(key);
    return;
  }
  projectDrafts.set(key, draft);
  writeSaved(`atmos:draft:${key}`, draft);
}

function clearSubmittedDraft(key, prompt) {
  const active = state.selectedProjectId || (state.draftProject ? "__draft__" : null);
  const input = $("#promptInput");
  if (active === key) {
    if (input.value.trim() !== prompt) return;
    input.value = "";
    autoGrowPrompt();
    updateSendState();
    saveDraft();
  } else {
    const draft = draftFor(key);
    if (draft.prompt.trim() !== prompt) return;
    if (!draft.base) forgetDraft(key);
    else {
      draft.prompt = "";
      projectDrafts.set(key, draft);
      writeSaved(`atmos:draft:${key}`, draft);
    }
  }
}

function autoGrowPrompt() {
  const el = $("#promptInput");
  el.style.height = "auto";
  el.style.height = `${Math.min(el.scrollHeight, 200)}px`;
}

/* ------------------------------ events ------------------------------ */

function bindEvents() {
  window.addEventListener("message", acceptPreviewDiagnostic);
  $("#previewDiagnosticsBtn").addEventListener("click", () => {
    $("#previewDiagnostics").showModal();
    renderPreviewDiagnostics();
  });
  $("#diagnosticsList").addEventListener("click", (event) => {
    const button = event.target.closest("[data-error]");
    if (button) draftPreviewDiagnostic(Number(button.dataset.error));
  });
  $("#themeToggle").addEventListener("click", toggleTheme);
  $("#versionEditorForm").addEventListener("submit", submitVersionEditor);
  $("#versionEditorClose").addEventListener("click", () => {
    if (!$("#versionEditorSubmit").disabled) $("#versionEditor").close();
  });
  $("#versionEditor").addEventListener("cancel", (event) => {
    if ($("#versionEditorSubmit").disabled) event.preventDefault();
  });
  $("#favoritesFilter").addEventListener("click", () => {
    state.favoritesOnly = !state.favoritesOnly;
    renderVersions();
  });
  $("#inviteBtn").addEventListener("click", () => openInviteDialog());
  const railInvite = $("#inviteBtnRail");
  if (railInvite) railInvite.addEventListener("click", () => openInviteDialog());
  $("#inviteClose").addEventListener("click", () => $("#inviteDialog").close());
  $("#inviteForm").addEventListener("submit", submitInvite);
  $("#replaceForm").addEventListener("submit", submitReplacement);
  $("#replaceClose").addEventListener("click", () => $("#replaceDialog").close());
  $("#replaceKeep").addEventListener("click", keepReplacementDraft);
  $("#viewerStop").addEventListener("click", () => {
    const job = activeJob();
    if (job) stopFromView(job);
  });
  $("#projectList").addEventListener("click", (e) => {
    const item = e.target.closest(".project-item");
    if (!item) return;
    if (e.target.closest(".project-del")) {
      e.stopPropagation();
      deleteProject(item.dataset.pid);
    } else if (e.target.closest(".project-open")) {
      selectProject(item.dataset.pid);
    }
  });

  $("#railToggle").addEventListener("click", toggleRail);
  $("#railScrim").addEventListener("click", closeMobileRail);
  initSplitter();
  initRailResizer();

  $$(".mode-btn").forEach((btn) =>
    btn.addEventListener("click", () => setMode(btn.dataset.mode))
  );

  $$(".vtab[data-tab]").forEach((btn) =>
    btn.addEventListener("click", () => setTab(btn.dataset.tab))
  );

  $("#chatFeed").addEventListener("click", handleFeedAction);
  $("#homeView").addEventListener("click", (e) => {
    const project = e.target.closest("[data-home-project]");
    if (project) {
      selectProject(project.dataset.homeProject);
      return;
    }
    const chip = e.target.closest("[data-example]");
    if (!chip) return;
    const input = $("#promptInput");
    const prompt = HOME_EXAMPLES[Number(chip.dataset.example)]?.[1];
    if (!prompt || (input.value.trim() && input.value !== prompt && !confirm("用这个示例替换当前草稿？"))) return;
    input.value = prompt;
    saveDraft();
    autoGrowPrompt();
    updateSendState();
    input.focus();
  });

  $("#sendBtn").addEventListener("click", submitPrompt);
  $("#promptInput").addEventListener("input", () => {
    saveDraft();
    autoGrowPrompt();
    updateSendState();
  });
  $("#promptInput").addEventListener("keydown", (e) => {
    if (e.isComposing) return;
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      submitPrompt();
    }
  });

  $("#baseVersionSelect").addEventListener("change", (e) => {
    state.baseVersionId = e.target.value ? Number(e.target.value) : null;
    saveDraft();
    renderBaseSelect();
  });

  $("#queueList").addEventListener("click", handleQueueAction);

  $("#scrollBottomBtn").addEventListener("click", () => scrollToBottom(true));
  $("#feedScroll").addEventListener("scroll", updateScrollButton, { passive: true });

  $("#deviceBtn").addEventListener("click", () => {
    state.device = state.device === "mobile" ? "desktop" : "mobile";
    renderViewer();
  });
  $("#refreshBtn").addEventListener("click", () => {
    invalidatePreview();
    renderPreview(chosenVersion());
  });
  $("#downloadBtn").addEventListener("click", () => downloadVersion(chosenVersion()));
  $("#copySourceBtn").addEventListener("click", () => {
    if (!state.sourceHtml) {
      toast("源码还在加载", true);
      return;
    }
    copyText(state.sourceHtml);
  });
  document.addEventListener("click", (e) => {
    const menu = $("#viewerMenu");
    if (!menu.contains(e.target) || e.target.closest(".viewer-menu-items")) menu.open = false;
  });
  $("#restoreBtn").addEventListener("click", () => {
    const v = chosenVersion();
    if (v) restoreVersion(v.id);
  });

  $("#previewFrame").addEventListener("load", () => {
    $("#previewShell").classList.remove("loading");
  });

  $("#historyBtn").addEventListener("click", openDrawer);
  $("#drawerClose").addEventListener("click", closeDrawer);
  $("#drawerScrim").addEventListener("click", closeDrawer);

  $("#versionList").addEventListener("click", (e) => {
    const btn = e.target.closest("[data-vact]");
    const row = e.target.closest("[data-vid]");
    if (!row) return;
    const v = state.versions.find((x) => x.id === Number(row.dataset.vid));
    if (!v) return;
    if (btn) {
      e.stopPropagation();
      if (btn.dataset.vact === "open") {
        state.previewVersionId = v.id;
        setMode("preview");
        closeDrawer();
        render();
      } else if (btn.dataset.vact === "download") {
        downloadVersion(v);
      } else if (btn.dataset.vact === "restore") {
        restoreVersion(v.id);
      } else if (btn.dataset.vact === "origin") {
        showVersionOrigin(v);
      } else if (btn.dataset.vact === "diff") {
        closeDrawer();
        showDiff(Number(btn.dataset.base), v.id);
      } else if (btn.dataset.vact === "note" || btn.dataset.vact === "copy") {
        openVersionEditor(btn.dataset.vact, v);
      } else if (btn.dataset.vact === "favorite") {
        const pid = state.selectedProjectId;
        saveVersionMetadata(pid, v, { is_favorite: !v.is_favorite })
          .catch((err) => { if (pid === state.selectedProjectId) toast(err.message, true); });
      }
      return;
    }
    state.previewVersionId = v.id;
    setMode("preview");
    closeDrawer();
    render();
  });

  $("#newProjectBtn").addEventListener("click", () => startNewProject());

  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if ($("#versionEditor").open || $("#previewDiagnostics").open) return;
    if ($("#viewerMenu").open) {
      $("#viewerMenu").open = false;
      $("#viewerMenu summary").focus();
      return;
    }
    if ($("#historyDrawer").classList.contains("open")) closeDrawer();
    else closeMobileRail();
  });

  window.addEventListener("resize", () => {
    if (isMobileLayout()) {
      $("#workspace").classList.remove("rail-off");
    } else {
      $("#workspace").classList.remove("rail-open");
      $("#railScrim").classList.add("hidden");
    }
    if (!isMobileLayout()) {
      const ws = $("#workspace");
      const raw = parseFloat(ws.style.getPropertyValue("--rail-width"));
      if (Number.isFinite(raw) && raw > 0) applyRailWidth(raw);
    }
    syncRailToggle();
    syncWideLayout();
    updateScrollButton();
  });

  window.addEventListener("focus", () => {
    refreshMe();
    if (state.project && !activeJob()) refreshDetail();
  });
}

/* ------------------------------ boot ------------------------------ */

(async function boot() {
  /* 模板由 Flask 缓存：服务重启前可能仍是旧 DOM，直接给出可读提示而不是静默报错 */
  if (!$("#chatFeed") || !$("#previewView") || !$("#projectRail")
    || !$("#inviteBtn") || !$("#inviteForm") || !$("#versionEditor")
    || !$("#themeToggle") || !$("#copySourceBtn") || !$("#previewDiagnostics")
    || !$("#homeChat")) {
    document.body.innerHTML = `
      <div style="min-height:100vh;display:grid;place-items:center;background:#0a0a0a;color:#ededed;
        font:14px/1.7 -apple-system,'Segoe UI','Microsoft YaHei',sans-serif;text-align:center;padding:24px">
        <div>
          <div style="font-size:16px;font-weight:600;margin-bottom:8px">前端已更新</div>
          <div style="color:#a3a3a3">当前页面模板还是旧版本。请重启 Flask 服务后刷新页面。</div>
        </div>
      </div>`;
    return;
  }
  bindEvents();
  applyTheme(document.documentElement.dataset.theme || "dark", false);
  syncRailToggle();
  syncWideLayout();
  try {
    state.access = await api("/api/me");
    renderAccess();
    await loadProjects();
    const recent = readSaved(WORKSPACE_KEY);
    if (state.projects.some((p) => p.id === recent)) {
      await selectProject(recent);
    } else {
      startNewProject({ focus: false });
    }
  } catch (err) {
    $("#connState").innerHTML = "<i style='background:#e5747c'></i>连接异常";
    toast(`初始化失败：${err.message}`, true);
    render();
  }
})();
