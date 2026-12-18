"use strict";

const $ = (id) => document.getElementById(id);
const JSON_HEADERS = { "Content-Type": "application/json" };

const state = {
  accounts: [],
  savedSessions: [],
  channels: [],
  filterAccount: "",
  currentChannel: null,
  pendingSession: null,
  pendingPhones: {},
  telegramAppAttemptId: null,
  telegramAppPhone: "",
  telegramAppProgressPoll: null,
  telegramAppProgressPhase: "",
  telegramAppProgressRetryable: false,
  connectPoll: null,
  bootSynced: false,
  contentChannelId: null,
  contentChannelTimezone: "Asia/Shanghai",
  contentMode: "list",
  contentList: [],
  contentListLoaded: false,
  contentThemes: [],
  contentCampaign: null,
  postsChannelId: null,
  postsRequestSeq: 0,
  postTrafficPost: null,
  postTrafficChannelId: null,
  detailAboutChannelId: null,
  detailAbout: null,
  detailPhotoUrl: null,
  fieldKind: null,
  fieldTarget: "channel",
  avatarTarget: "channel",
  avatarObjectUrl: null,
  bots: [],
  currentBot: null,
  botPhotoUrl: null,
  botToken: null,
  botAccountFilter: "",
  telegramLoginConfig: null,
  telegramLoginAllowedIds: [],
  botDescriptionPhotoUrl: null,
  botPictureObjectUrl: null,
  botPictureFile: null,
  adsTokens: [],
  adsOverview: null,
  clones: [],
  cloneThemes: [],
  cloneCipherEnabled: true,
  cloneMaxGlobal: 0,
  cloneMaxPerUser: 0,
  cloneEditorMode: "",
  cloneEditId: null,
  clonesLoaded: false,
  botClones: {},
  trafficSites: [],
  trafficServices: [],
  trafficOrders: [],
  trafficTab: "records",
  trafficOrderFilter: "once",
  trafficOrderServiceFilter: "",
  trafficLoaded: false,
  trafficTarget: null,
  trafficTargetSeq: 0,
  portalAdmin: null,
  portalAdminLoaded: false,
  portalAdminUsers: [],
  portalAdminTab: "users",
  portalUserSearch: "",
  portalAdminLinks: [],
  portalAdminOrders: [],
  portalShareAd: null,
  portalTransferAd: null,
  portalTransferQuote: null,
  portalTransferRequest: 0,
  portalTransferNoteAuto: "",
  portalBalanceUser: null,
  portalLinksUser: null,
  portalLinkPreview: null,
  portalAssignedLinks: [],
  portalLinksExpanded: false,
  accountType: "telegram",
  accountTypeLoaded: { telegram: true, ads: false, ai: false },
  adsTab: "list",
  adsDetailOpen: false,
  adsTokenEditing: null,
  adsAccountTabFilter: "",
  adsAccountTabStatus: "",
  viewLoaded: {},
  viewLoading: {},
  adsAccountFilter: "",
  adsStatusFilter: "",
  adsBudgetAd: null,
  adsEditContentLocked: false,
  currentAd: null,
  adsAdPreviewSeq: 0,
  adsCreatePhotoFile: null,
  adsCreatePhotoObjectUrl: null,
  adsCreatePromoteChannel: null,
  adsCreatePromoteError: null,
  adsCreateTargetChannels: [],
  adsCreateTargetErrors: [],
  adsCreateChannelsLoading: false,
  adsCreateChannelResolveTimer: null,
  adsCreateChannelResolveSeq: 0,
  aiConfig: null,
  aiConfigProvider: "",
  aiProvider: "",
  aiTarget: null,
  aiVariation: 0,
  aiGeneration: null,
  aiGenerating: false,
  aiRequestSeq: 0,
  avatarFile: null,
};

const STATUS_LABELS = {
  authorized: "已连接",
  awaiting_code: "待验证码",
  awaiting_password: "待两步验证",
  connecting: "连接中",
  saved: "已保存",
  no_session: "缺少登录会话",
  missing_credentials: "缺少 API 凭据",
  expired: "会话失效",
  error: "异常",
  disconnected: "未连接",
  draft: "草稿",
  active: "运行中",
  paused: "已暂停",
  blocked: "已阻塞",
  archived: "已归档",
};

const STATUS_CLASSES = {
  authorized: "ok",
  awaiting_code: "warn",
  awaiting_password: "warn",
  connecting: "warn",
  saved: "muted",
  no_session: "danger",
  missing_credentials: "danger",
  expired: "danger",
  error: "danger",
  disconnected: "muted",
  draft: "muted",
  active: "ok",
  paused: "warn",
  blocked: "danger",
  archived: "muted",
};

function toast(message, kind = "info") {
  const element = $("toast");
  element.textContent = message;
  element.dataset.kind = kind;
  element.hidden = false;
  window.clearTimeout(toast.timer);
  toast.timer = window.setTimeout(() => {
    element.hidden = true;
  }, 6000);
}

async function api(path, options = {}) {
  let response;
  try {
    response = await fetch(path, {
      credentials: "same-origin",
      ...options,
    });
  } catch (error) {
    throw new Error("无法连接工具服务，请确认服务仍在运行");
  }
  let payload = null;
  try {
    payload = await response.json();
  } catch (error) {
    payload = null;
  }
  if (response.status === 401) {
    window.location.replace("/tgadmin/login");
  }
  if (!payload || payload.ok !== true) {
    const error = new Error(
      payload?.error?.message || `请求失败（HTTP ${response.status}）`
    );
    error.code = payload?.error?.code;
    error.status = response.status;
    error.details = payload?.error?.details;
    throw error;
  }
  return payload.data;
}

function withBusy(form, busy) {
  const button = form.querySelector('button[type="submit"]');
  if (!button) return;
  if (busy) {
    if (!button.dataset.label) button.dataset.label = button.textContent;
    button.textContent = "处理中…";
    button.disabled = true;
  } else {
    button.textContent = button.dataset.label || button.textContent;
    button.disabled = false;
  }
}

function setBusyButton(button, busy, busyText) {
  if (!button) return;
  if (busy) {
    if (!button.dataset.label) button.dataset.label = button.textContent;
    button.textContent = busyText || "处理中…";
    button.disabled = true;
  } else {
    button.textContent = button.dataset.label || button.textContent;
    button.disabled = false;
  }
}

function makeIconButton(iconId, label) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "icon-btn";
  button.title = label;
  button.setAttribute("aria-label", label);
  const icon = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  icon.setAttribute("class", "ui-icon");
  icon.setAttribute("aria-hidden", "true");
  const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
  use.setAttribute("href", `#${iconId}`);
  icon.append(use);
  button.append(icon);
  return button;
}

function setIconBusy(button, busy) {
  if (!button) return;
  button.disabled = busy;
  button.classList.toggle("is-busy", busy);
  button.setAttribute("aria-busy", busy ? "true" : "false");
}

function showView(name, load = true) {
  for (const view of document.querySelectorAll(".view")) {
    view.hidden = view.id !== `view-${name}`;
  }
  for (const link of document.querySelectorAll(".side-link")) {
    const active =
      link.dataset.view === name ||
      (name === "bot-detail" && link.dataset.view === "bots") ||
      (name === "detail" && link.dataset.view === "channels") ||
      (name === "create" && link.dataset.view === "channels");
    link.classList.toggle("active", active);
  }
  if (name === "create") {
    renderCreateAccountSelect();
  }
  if (name === "content" && load) {
    showContentList();
  }
  const loader = load ? viewLoader(name) : null;
  if (
    loader &&
    !state.viewLoaded[name] &&
    !state.viewLoading[name]
  ) {
    state.viewLoading[name] = true;
    Promise.resolve()
      .then(loader)
      .catch((error) => toast(error.message, "error"))
      .finally(() => {
        state.viewLoading[name] = false;
        state.viewLoaded[name] = true;
      });
  }
  window.scrollTo({ top: 0, behavior: "smooth" });
}

function accountTypeMeta() {
  const authorized = state.accounts.filter(
    (account) => account.status === "authorized"
  ).length;
  $("account-type-telegram-meta").textContent = state.accounts.length
    ? `${authorized}/${state.accounts.length} 个账号在线`
    : "登录、连接与频道权限";
  const adsMeta = $("account-type-ads-meta");
  if (state.accountTypeLoaded.ads) {
    adsMeta.textContent = state.adsTokens.length
      ? `${state.adsTokens.length} 个 API Token`
      : "还没有投流 Token";
  } else {
    adsMeta.textContent = "Telegram Ads API Token";
  }
  const aiMeta = $("account-type-ai-meta");
  if (state.accountTypeLoaded.ai && state.aiConfig) {
    const configured = Object.values(state.aiConfig.providers || {}).filter(
      (item) => item.configured
    ).length;
    aiMeta.textContent = `${configured}/2 个生图服务已配置`;
  } else {
    aiMeta.textContent = "CogView / Seedream Token";
  }
}

function showAccountType(type) {
  state.accountType = type;
  for (const card of document.querySelectorAll("[data-account-type]")) {
    const active = card.dataset.accountType === type;
    card.classList.toggle("active", active);
    card.setAttribute("aria-selected", active ? "true" : "false");
  }
  for (const panel of document.querySelectorAll(".account-type-panel")) {
    panel.hidden = panel.id !== `account-panel-${type}`;
  }
  accountTypeMeta();
  if (type === "ads" && !state.accountTypeLoaded.ads) {
    $("account-type-ads-meta").textContent = "正在加载投流账号…";
    void loadAdsTokens(true).then(() => {
      state.accountTypeLoaded.ads = true;
      accountTypeMeta();
    });
  }
  if (type === "ai" && !state.accountTypeLoaded.ai) {
    $("account-type-ai-meta").textContent = "正在加载生图配置…";
    void loadAiConfig().then(() => {
      state.accountTypeLoaded.ai = true;
      accountTypeMeta();
    });
  }
}

async function loadAccountsView() {
  renderAccountsList();
  showAccountType(state.accountType || "telegram");
}

function viewLoader(name) {
  if (name === "channels") return () => loadChannels();
  if (name === "accounts") return () => loadAccountsView();
  if (name === "auth-login") return () => loadAuthLoginView();
  if (name === "content") return () => loadContentHome();
  if (name === "bots") return () => loadBots();
  if (name === "clones") return () => loadClones();
  if (name === "traffic") return () => loadTraffic();
  if (name === "ads") return () => loadAds();
  if (name === "users") return () => loadPortalAdmin();
  return null;
}

function statusLabel(status) {
  return STATUS_LABELS[status] || status;
}

function statusClass(status) {
  return STATUS_CLASSES[status] || "muted";
}

function fmtTime(value) {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleString("zh-CN", { hour12: false });
}

function displayName(account) {
  return (account && (account.display_name || account.session_name)) || "—";
}

function memberText(channel) {
  const members = channel.accounts || [];
  if (!members.length) return "—";
  const names = members.map((member) => member.display_name || member.session_name);
  if (names.length <= 4) return names.join("、");
  return `${names.slice(0, 4).join("、")} 等 ${names.length} 个`;
}

function renderAccountChips() {
  const container = $("account-chips");
  container.replaceChildren();
  if (!state.accounts.length) {
    const hint = document.createElement("span");
    hint.className = "muted";
    hint.textContent = "还没有账号，点击“添加账号”开始。";
    container.append(hint);
    return;
  }
  for (const account of state.accounts) {
    const chip = document.createElement("button");
    chip.type = "button";
    chip.className = "chip";
    if (state.filterAccount === account.session_name) chip.classList.add("active");
    const dot = document.createElement("span");
    dot.className = `dot ${statusClass(account.status)}`;
    const name = document.createElement("span");
    name.className = "chip-name";
    name.textContent = account.display_name || account.session_name;
    const status = document.createElement("span");
    status.className = "chip-status";
    status.textContent = statusLabel(account.status);
    chip.append(dot, name, status);
    chip.addEventListener("click", () => {
      state.filterAccount = account.session_name;
      $("account-filter").value = account.session_name;
      showView("channels");
      void loadChannels();
    });
    container.append(chip);
  }
}

function renderAccountFilter() {
  const select = $("account-filter");
  select.replaceChildren();
  const all = document.createElement("option");
  all.value = "";
  all.textContent = "全部账号";
  select.add(all);
  for (const account of state.accounts) {
    const option = document.createElement("option");
    option.value = account.session_name;
    option.textContent = `${account.display_name || account.session_name}（${statusLabel(
      account.status
    )}）`;
    select.add(option);
  }
  if (state.filterAccount && !state.accounts.some(
    (account) => account.session_name === state.filterAccount
  )) {
    state.filterAccount = "";
  }
  select.value = state.filterAccount;
}

function renderCreateAccountSelect() {
  const select = $("create-account");
  select.replaceChildren();
  const authorized = state.accounts.filter((account) => account.status === "authorized");
  if (!authorized.length) {
    const option = document.createElement("option");
    option.value = "";
    option.textContent = "（没有已连接账号，请先在账号管理里添加/连接）";
    select.add(option);
    select.disabled = true;
  } else {
    select.disabled = false;
    for (const account of authorized) {
      const option = document.createElement("option");
      option.value = account.session_name;
      option.textContent = `${account.display_name || account.session_name}`;
      select.add(option);
    }
  }
  const submit = $("create-form").querySelector('button[type="submit"]');
  if (submit) submit.disabled = !authorized.length;
}

function accountActionButton(label, className, handler) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = className || "ghost";
  button.textContent = label;
  button.addEventListener("click", handler);
  return button;
}

function renderAccountsList() {
  const container = $("accounts-list");
  container.replaceChildren();
  if (!state.accounts.length) {
    const empty = document.createElement("div");
    empty.className = "empty";
    empty.textContent = "还没有账号。点击上方“添加账号”登录第一个 Telegram 账号。";
    container.append(empty);
    accountTypeMeta();
    return;
  }
  for (const account of state.accounts) {
    const row = document.createElement("div");
    row.className = "account-row";

    const info = document.createElement("div");
    info.className = "account-info";
    const title = document.createElement("div");
    title.className = "account-title";
    const dot = document.createElement("span");
    dot.className = `dot ${statusClass(account.status)}`;
    const name = document.createElement("strong");
    name.textContent = account.display_name || account.session_name;
    const badge = document.createElement("span");
    badge.className = `status-badge ${statusClass(account.status)}`;
    badge.textContent = statusLabel(account.status);
    title.append(dot, name, badge);
    info.append(title);

    const metaParts = [`会话名 ${account.session_name}`];
    if (account.username) metaParts.push(`@${account.username}`);
    if (account.tg_user_id) metaParts.push(`ID ${account.tg_user_id}`);
    if (account.phone_masked) metaParts.push(account.phone_masked);
    if (account.api_id) metaParts.push(`API ID ${account.api_id}`);
    metaParts.push(account.has_credentials ? "API 已保存" : "缺少 API 凭据");
    if (account.has_2fa === true) metaParts.push("已开启 2FA");
    else if (account.has_2fa === false) metaParts.push("未开启 2FA");
    if (account.last_sync_at) metaParts.push(`上次同步 ${fmtTime(account.last_sync_at)}`);
    const meta = document.createElement("div");
    meta.className = "account-meta muted";
    meta.textContent = metaParts.join(" · ");
    info.append(meta);

    if (account.error) {
      const error = document.createElement("div");
      error.className = "account-error";
      error.textContent = account.error;
      info.append(error);
    }
    if (account.wait_seconds) {
      const wait = document.createElement("div");
      wait.className = "account-error";
      wait.textContent = `Telegram 限流：请等待约 ${account.wait_seconds} 秒`;
      info.append(wait);
    }

    const actions = document.createElement("div");
    actions.className = "account-actions";

    if (account.status === "authorized") {
      actions.append(
        accountActionButton("断开连接", "ghost", () => {
          void disconnectAccount(account.session_name);
        }),
        accountActionButton("删除会话", "ghost danger-text", () => {
          void removeAccount(account.session_name);
        })
      );
    } else if (account.status === "saved") {
      actions.append(
        accountActionButton("连接", "primary", () => {
          void connectAccount(account.session_name);
        }),
        accountActionButton("删除会话", "ghost danger-text", () => {
          void removeAccount(account.session_name);
        })
      );
    } else if (account.status === "awaiting_code") {
      actions.append(
        accountActionButton("继续验证", "primary", () => {
          openPending(account.session_name);
        }),
        accountActionButton("取消登录", "ghost danger-text", () => {
          void cancelPending(account.session_name);
        })
      );
    } else if (account.status === "awaiting_password") {
      actions.append(
        accountActionButton("继续验证", "primary", () => {
          openPending(account.session_name);
        }),
        accountActionButton("取消登录", "ghost danger-text", () => {
          void cancelPending(account.session_name);
        })
      );
    } else if (account.status === "connecting") {
      const connecting = document.createElement("span");
      connecting.className = "muted";
      connecting.textContent = "正在连接…";
      actions.append(connecting);
    } else {
      actions.append(
        accountActionButton("重新登录", "primary", () => {
          startRelogin(account.session_name);
        })
      );
      if (account.session_file || account.is_active) {
        actions.append(
          accountActionButton("删除会话", "ghost danger-text", () => {
            void removeAccount(account.session_name);
          })
        );
      }
    }

    row.append(info, actions);
    container.append(row);
  }
  accountTypeMeta();
}

function scheduleConnectPoll() {
  window.clearTimeout(state.connectPoll);
  if (state.accounts.some((account) => account.status === "connecting")) {
    state.connectPoll = window.setTimeout(async () => {
      try {
        await loadAccounts();
        await loadChannels(true);
        if (
          !state.bootSynced &&
          state.accounts.some((account) => account.status === "authorized") &&
          state.channels.length === 0
        ) {
          state.bootSynced = true;
          await syncChannels(true);
        }
      } catch (error) {
        // Keep polling; the next account refresh may resolve it.
      }
    }, 2000);
  }
}

async function loadAccounts() {
  const data = await api("/api/accounts");
  state.accounts = data.accounts || [];
  state.savedSessions = data.saved_sessions || [];
  renderAccountChips();
  renderAccountFilter();
  renderCreateAccountSelect();
  renderAccountsList();
  scheduleConnectPoll();
  return data;
}

async function loadChannels(silent = false) {
  try {
    const filter = state.filterAccount;
    const query = filter ? `?account=${encodeURIComponent(filter)}` : "";
    const data = await api(`/api/channels${query}`);
    state.channels = data.channels || [];
    renderChannels();
  } catch (error) {
    if (!silent) toast(error.message, "error");
  }
}

async function refreshChannelItem(channel, button) {
  setIconBusy(button, true);
  try {
    const data = await api(`/api/channels/${channel.id}/refresh`, {
      method: "POST",
    });
    const updated = data.channel;
    const index = state.channels.findIndex((item) => item.id === updated.id);
    if (index >= 0) {
      state.channels[index] = { ...state.channels[index], ...updated };
    }
    if (state.currentChannel && state.currentChannel.id === updated.id) {
      applyChannelDetail(updated);
    }
    renderChannels();
    const warnings = data.warnings || [];
    toast(
      warnings.length
        ? `频道资料已刷新，${warnings.length} 项警告`
        : "频道资料已刷新"
    );
  } catch (error) {
    toast(error.message, "error");
  } finally {
    setIconBusy(button, false);
  }
}

function renderChannels() {
  const authorized = state.accounts.filter(
    (account) => account.status === "authorized"
  ).length;
  $("channels-summary").textContent = `${state.channels.length} 个频道 · ${authorized} 个账号在线`;

  const empty = $("channels-empty");
  const table = $("channels-table");
  const body = $("channels-body");
  body.replaceChildren();

  if (!state.channels.length) {
    table.hidden = true;
    empty.hidden = false;
    if (!state.accounts.length) {
      empty.textContent = "还没有账号。请先添加并登录 Telegram 账号。";
    } else if (!authorized) {
      empty.textContent = "账号还没有连接或同步。请等待连接完成，或点击“刷新 / 同步”。";
    } else {
      empty.textContent = "还没有频道。可以创建频道，或点击“刷新 / 同步”。";
    }
    return;
  }

  empty.hidden = true;
  table.hidden = false;
  for (const channel of state.channels) {
    const row = document.createElement("tr");

    const titleCell = document.createElement("td");
    titleCell.dataset.label = "频道";
    const title = document.createElement("div");
    title.className = "cell-title";
    title.textContent = channel.title || String(channel.id);
    const sub = document.createElement("div");
    sub.className = "cell-sub";
    sub.textContent = channel.username
      ? `https://t.me/${channel.username} · ID ${channel.id}`
      : `ID ${channel.id} · 未设公开链接`;
    titleCell.append(title, sub);

    const kindCell = document.createElement("td");
    kindCell.dataset.label = "类型";
    kindCell.textContent = channel.kind === "supergroup" ? "超级群组" : "频道";

    const creatorCell = document.createElement("td");
    creatorCell.dataset.label = "创建者";
    if (channel.creator) {
      creatorCell.textContent =
        (channel.creator.display_name || channel.creator.session_name) +
        (channel.creator_source === "inferred" ? "（推断）" : "");
    } else {
      creatorCell.textContent = "未知/外部";
      creatorCell.className = "muted";
    }

    const ownerCell = document.createElement("td");
    ownerCell.dataset.label = "当前所有者";
    if (channel.owner) {
      ownerCell.textContent = channel.owner.display_name || channel.owner.session_name;
    } else {
      ownerCell.textContent = "外部/未管理";
      ownerCell.className = "muted";
    }

    const membersCell = document.createElement("td");
    membersCell.dataset.label = "管理账号";
    membersCell.textContent = memberText(channel);

    const statusCell = document.createElement("td");
    statusCell.dataset.label = "状态";
    if (channel.transferred_to_username) {
      statusCell.textContent = `已转让给 @${channel.transferred_to_username}`;
      statusCell.className = "warn-text";
    } else if (channel.owner) {
      statusCell.textContent = "管理中";
      statusCell.className = "ok-text";
    } else {
      statusCell.textContent = "无管理所有者";
      statusCell.className = "muted";
    }

    const actionCell = document.createElement("td");
    actionCell.dataset.label = "操作";
    const actionRow = document.createElement("div");
    actionRow.className = "row-actions-inline";
    const detail = document.createElement("button");
    detail.type = "button";
    detail.className = "ghost small";
    detail.textContent = "详情";
    detail.addEventListener("click", () => {
      void showDetail(channel.id);
    });
    const content = document.createElement("button");
    content.type = "button";
    content.className = "ghost small";
    content.title = "定时内容";
    content.setAttribute("aria-label", "定时内容");
    const contentFull = document.createElement("span");
    contentFull.className = "desktop-label";
    contentFull.textContent = "定时内容";
    const contentShort = document.createElement("span");
    contentShort.className = "mobile-label";
    contentShort.textContent = "定时";
    content.append(contentFull, contentShort);
    const posts = document.createElement("button");
    posts.type = "button";
    posts.className = "ghost small";
    posts.title = "查看最近帖子";
    posts.setAttribute("aria-label", "查看最近帖子");
    const postsFull = document.createElement("span");
    postsFull.className = "desktop-label";
    postsFull.textContent = "最近帖子";
    const postsShort = document.createElement("span");
    postsShort.className = "mobile-label";
    postsShort.textContent = "帖子";
    posts.append(postsFull, postsShort);
    posts.addEventListener("click", () => {
      openChannelPosts(channel);
    });
    content.addEventListener("click", () => {
      openContentForChannel(channel.id);
    });
    const refresh = makeIconButton("icon-refresh", "刷新该频道资料");
    refresh.addEventListener("click", () => {
      void refreshChannelItem(channel, refresh);
    });
    const trafficButton = document.createElement("button");
    trafficButton.type = "button";
    trafficButton.className = "ghost small";
    trafficButton.textContent = "引流";
    trafficButton.title = "查看该频道的引流记录";
    trafficButton.addEventListener("click", () => {
      openTrafficTargetDialog({
        kind: "channel",
        id: channel.id,
        title: channel.title || String(channel.id),
        username: channel.username || "",
        meta: `频道 ID ${channel.id}`,
      });
    });
    actionRow.append(detail, trafficButton, posts, content, refresh);
    actionCell.append(actionRow);

    row.append(
      titleCell,
      kindCell,
      creatorCell,
      ownerCell,
      membersCell,
      statusCell,
      actionCell
    );
    body.append(row);
  }
}

// ---- recent posts -------------------------------------------------------

const POSTS_LIMIT = 10;

function openChannelPosts(channel) {
  state.postsChannelId = channel.id;
  state.postsRequestSeq += 1;
  const title = channel.title || String(channel.id);
  $("posts-title").textContent = title;
  const initials = (title.trim()[0] || "T").toUpperCase();
  $("posts-avatar-fallback").textContent = initials;
  const parts = [
    channel.username ? `@${channel.username}` : `ID ${channel.id}`,
    `最近 ${POSTS_LIMIT} 条帖子`,
  ];
  $("posts-subtitle").textContent = parts.join(" · ");
  $("posts-body").replaceChildren();
  const dialog = $("posts-dialog");
  if (!dialog.open) dialog.showModal();
  void loadChannelPosts(channel.id);
}

async function loadChannelPosts(channelId) {
  const seq = ++state.postsRequestSeq;
  const body = $("posts-body");
  const refresh = $("posts-refresh");
  body.replaceChildren(
    makeEl("p", "tg-posts-status", "正在读取最近帖子…")
  );
  setBusyButton(refresh, true, "读取中…");
  try {
    const data = await api(
      `/api/channels/${channelId}/posts?limit=${POSTS_LIMIT}`
    );
    if (seq !== state.postsRequestSeq || !$("posts-dialog").open) return;
    renderChannelPosts(data.posts || []);
  } catch (error) {
    if (seq !== state.postsRequestSeq || !$("posts-dialog").open) return;
    if (error.status === 401) return;
    const wrap = document.createElement("div");
    wrap.className = "tg-posts-error";
    wrap.append(makeEl("p", "", error.message || "读取帖子失败"));
    const retry = makeEl("button", "ghost small", "重试");
    retry.type = "button";
    retry.addEventListener("click", () => {
      void loadChannelPosts(channelId);
    });
    wrap.append(retry);
    body.replaceChildren(wrap);
  } finally {
    if (seq === state.postsRequestSeq) setBusyButton(refresh, false);
  }
}

function renderChannelPosts(posts) {
  const body = $("posts-body");
  body.replaceChildren();
  if (!posts.length) {
    body.append(
      makeEl("p", "tg-posts-empty", "这个频道还没有可读取的帖子。")
    );
    return;
  }
  for (const post of posts) body.append(renderPostCard(post));
}

function renderPostCard(post) {
  const card = document.createElement("article");
  card.className = "tg-post";
  const bubble = document.createElement("div");
  bubble.className = "tg-post-bubble";

  const media = Array.isArray(post.media) ? post.media : [];
  if (media.length) bubble.append(renderPostMedia(media, post.url));

  if (post.text_html) {
    const text = document.createElement("div");
    text.className = "tg-post-text";
    text.innerHTML = post.text_html;
    hardenPostLinks(text);
    bubble.append(text);
  }

  const meta = document.createElement("div");
  meta.className = "tg-post-meta";
  const date = fmtPostDate(post.date);
  if (date) meta.append(makeEl("span", "", date));
  if (post.views !== null && post.views !== undefined) {
    meta.append(makeEl("span", "", `${fmtNumber(post.views)} 次浏览`));
  }
  if (post.forwards) {
    meta.append(
      makeEl("span", "", `${fmtNumber(post.forwards)} 次转发`)
    );
  }
  if (post.edited) meta.append(makeEl("span", "tg-post-edit", "已编辑"));
  const orderedQuantity = Number(post.traffic_quantity || 0);
  if (orderedQuantity > 0) {
    meta.append(
      makeEl(
        "span",
        "tg-post-traffic-badge",
        `已下单 ${fmtNumber(orderedQuantity)}`
      )
    );
  }
  const orderButton = makeEl(
    "button",
    "primary small tg-post-order-btn",
    "引流下单"
  );
  orderButton.type = "button";
  orderButton.addEventListener("click", () =>
    void openPostTrafficDialog(post)
  );
  meta.append(orderButton);
  if (isPostUrl(post.url)) {
    const link = document.createElement("a");
    link.className = "tg-post-open";
    link.href = post.url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.textContent = "在 Telegram 打开";
    meta.append(link);
  }
  bubble.append(meta);
  card.append(bubble);
  return card;
}

function postOrderLinks(post) {
  if (Array.isArray(post.order_links) && post.order_links.length) {
    return post.order_links.filter(
      (link) => typeof link === "string" && link.trim()
    );
  }
  return post.url ? [post.url] : [];
}

function postTrafficSubtitle(post, links) {
  const idPart = post.id ? `帖子 #${post.id}` : "帖子";
  if (links.length > 1) {
    return `${idPart} · 多图，将下单第一张和最后一张图`;
  }
  return `${idPart} · 将下单当前帖子`;
}

function renderPostTrafficServices() {
  const select = $("post-traffic-service");
  const submit = $("post-traffic-submit");
  select.replaceChildren();
  if (!state.trafficServices.length) {
    select.append(new Option("没有可下单的服务，请先配置", ""));
    select.disabled = true;
    $("post-traffic-hint").textContent =
      "请先在“引流 → 服务配置”添加上游网站和下单服务。";
    submit.disabled = true;
    return;
  }
  for (const service of state.trafficServices) {
    const label = `${service.site_name || "网站"} · ${service.title}（≥${service.min_quantity}）`;
    select.append(new Option(label, String(service.id)));
  }
  select.disabled = false;
  submit.disabled = false;
  updatePostTrafficMinHint();
}

function updatePostTrafficMinHint() {
  const id = Number($("post-traffic-service").value || 0);
  const service = state.trafficServices.find((item) => item.id === id);
  if (!service) {
    $("post-traffic-hint").textContent = "";
    return;
  }
  $("post-traffic-hint").textContent =
    `服务 ID ${service.service_id} · 最少数量 ${service.min_quantity} · 一次性下单`;
  const quantity = $("post-traffic-quantity");
  if (Number(quantity.value || 0) < service.min_quantity) {
    quantity.value = String(service.min_quantity);
  }
  quantity.min = String(service.min_quantity);
}

async function openPostTrafficDialog(post) {
  const links = postOrderLinks(post);
  if (!links.length) {
    toast("该帖子没有可下单的链接", "error");
    return;
  }
  state.postTrafficPost = post;
  state.postTrafficChannelId = state.postsChannelId;
  $("post-traffic-subtitle").textContent = postTrafficSubtitle(post, links);
  $("post-traffic-links").textContent = `下单链接：${links.join("、")}`;
  const result = $("post-traffic-result");
  result.hidden = true;
  result.textContent = "";
  result.classList.remove("error");
  $("post-traffic-form").reset();
  $("post-traffic-quantity").value = "100";
  const dialog = $("post-traffic-dialog");
  if (!dialog.open) dialog.showModal();
  if (!state.trafficLoaded) await loadTraffic();
  if (!dialog.open || state.postTrafficPost !== post) return;
  renderPostTrafficServices();
}

async function submitPostTrafficOrder(event) {
  event.preventDefault();
  const post = state.postTrafficPost;
  if (!post) return;
  const serviceRowId = Number($("post-traffic-service").value || 0);
  const quantity = Number($("post-traffic-quantity").value || 0);
  const links = postOrderLinks(post);
  if (!serviceRowId || !links.length || quantity < 1) {
    toast("请选择服务并填写数量", "error");
    return;
  }
  const button = $("post-traffic-submit");
  const result = $("post-traffic-result");
  setBusyButton(button, true, "下单中…");
  result.hidden = true;
  result.classList.remove("error");
  try {
    const data = await api("/api/traffic/post-orders", {
      method: "POST",
      headers: JSON_HEADERS,
      body: JSON.stringify({
        service_row_id: serviceRowId,
        quantity,
        channel_id: Number(state.postTrafficChannelId),
        post_id: Number(post.id),
        links,
      }),
    });
    const orders = Array.isArray(data.orders) ? data.orders : [];
    const failed = orders.filter((order) => order.status === "failed");
    const submitted = orders.some((order) => order.status !== "failed");
    state.trafficLoaded = false;
    if (submitted && state.postsChannelId) {
      void loadChannelPosts(state.postsChannelId);
    }
    if (!failed.length) {
      toast("下单成功");
      $("post-traffic-dialog").close();
    } else {
      const detail = failed
        .map((order) => order.last_error || "上游网站返回错误")
        .join("；");
      showResult(result, `下单失败：${detail}`, true);
    }
  } catch (error) {
    showResult(result, error.message, true);
  } finally {
    setBusyButton(button, false);
  }
}

function renderPostMedia(media, postUrl) {
  const container = document.createElement("div");
  if (media.length === 1) {
    container.className = "tg-post-media is-single";
    container.append(renderMediaItem(media[0], postUrl, true));
    return container;
  }
  const gridKinds = media.every(
    (item) => item.kind === "photo" || item.kind === "video" || item.kind === "gif"
  );
  if (gridKinds) {
    const countClass =
      media.length === 2
        ? "count-2"
        : media.length === 3
          ? "count-3"
          : "count-many";
    container.className = `tg-post-media tg-post-album ${countClass}`;
    for (const item of media.slice(0, 10)) {
      container.append(renderMediaItem(item, postUrl, false));
    }
    return container;
  }
  container.className = "tg-post-media tg-post-media-stack";
  for (const item of media) {
    container.append(renderMediaItem(item, postUrl, false));
  }
  return container;
}

function renderMediaItem(item, postUrl, single) {
  const kind = item.kind || "document";
  if (kind === "document") return renderDocumentRow(item);
  const tile = document.createElement(postUrl ? "a" : "div");
  tile.className = "tg-post-media-item";
  if (kind === "sticker") tile.classList.add("is-sticker");
  if (single) tile.classList.add("is-single");
  if (postUrl) {
    tile.href = postUrl;
    tile.target = "_blank";
    tile.rel = "noopener noreferrer";
  }
  if (item.has_thumb) {
    const image = document.createElement("img");
    image.loading = "lazy";
    image.decoding = "async";
    image.alt =
      kind === "video" ? "视频" : kind === "sticker" ? "贴纸" : "图片";
    image.src = postThumbUrl(
      state.postsChannelId,
      item.message_id
    );
    if (item.width) image.width = item.width;
    if (item.height) image.height = item.height;
    image.addEventListener("error", () => {
      image.replaceWith(
        makeEl("div", "tg-post-media-fallback", "缩略图不可用")
      );
    });
    tile.append(image);
  } else {
    tile.append(makeEl("div", "tg-post-media-fallback", "无法预览"));
  }
  if (kind === "video" || kind === "gif") {
    tile.append(
      makeEl("span", "tg-post-play", kind === "gif" ? "GIF" : "▶")
    );
    if (item.duration) {
      tile.append(
        makeEl("span", "tg-post-duration", fmtDuration(item.duration))
      );
    }
  }
  return tile;
}

function renderDocumentRow(item) {
  const row = document.createElement("div");
  row.className = "tg-post-doc";
  row.append(makeEl("span", "tg-post-doc-icon", "📎"));
  const info = document.createElement("div");
  info.className = "tg-post-doc-info";
  info.append(
    makeEl("div", "tg-post-doc-name", item.file_name || "文件")
  );
  const details = [item.mime_type, fmtBytes(item.size)]
    .filter(Boolean)
    .join(" · ");
  if (details) {
    info.append(makeEl("div", "tg-post-doc-meta muted", details));
  }
  row.append(info);
  return row;
}

function hardenPostLinks(container) {
  for (const link of container.querySelectorAll("a")) {
    const href = link.getAttribute("href") || "";
    if (!/^(https?:|tg:|mailto:)/i.test(href)) {
      link.removeAttribute("href");
      continue;
    }
    link.target = "_blank";
    link.rel = "noopener noreferrer";
  }
}

function isPostUrl(url) {
  return typeof url === "string" && /^https:\/\/t\.me\//.test(url);
}

function postThumbUrl(channelId, messageId) {
  return `/api/channels/${channelId}/posts/${messageId}/thumb`;
}

function fmtPostDate(value) {
  if (!value) return "";
  const date = new Date(Number(value) * 1000);
  if (Number.isNaN(date.getTime())) return "";
  const options = {
    month: "numeric",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  };
  if (date.getFullYear() !== new Date().getFullYear()) {
    options.year = "numeric";
  }
  return date.toLocaleString("zh-CN", options);
}

function fmtDuration(value) {
  const total = Math.max(0, Math.round(Number(value) || 0));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const seconds = total % 60;
  const pad = (number) => String(number).padStart(2, "0");
  return hours
    ? `${hours}:${pad(minutes)}:${pad(seconds)}`
    : `${minutes}:${pad(seconds)}`;
}

function fmtBytes(value) {
  const size = Number(value) || 0;
  if (!size) return "";
  const units = ["B", "KB", "MB", "GB"];
  let index = 0;
  let current = size;
  while (current >= 1024 && index < units.length - 1) {
    current /= 1024;
    index += 1;
  }
  return `${current.toFixed(index ? 1 : 0)} ${units[index]}`;
}

async function syncChannels(silent = false) {
  const buttons = [$("sync-all"), $("refresh-channels")];
  buttons.forEach((button) => setBusyButton(button, true, "同步中…"));
  try {
    const data = await api("/api/accounts/sync", { method: "POST" });
    await loadAccounts();
    await loadChannels(true);
    const errors = data.errors || {};
    const names = Object.keys(errors);
    if (names.length) {
      const details = names
        .slice(0, 3)
        .map((name) => `${name}: ${errors[name]}`)
        .join("；");
      toast(`同步完成，${names.length} 个账号失败：${details}`, "error");
    } else if (!silent) {
      toast("频道同步完成");
    }
    return data;
  } catch (error) {
    toast(error.message, "error");
    return null;
  } finally {
    buttons.forEach((button) => setBusyButton(button, false));
  }
}

function applyChannelDetail(channel) {
  state.currentChannel = channel;
  if (channel.about_updated_at) {
    state.detailAboutChannelId = channel.id;
    state.detailAbout = channel.about || "";
  } else {
    state.detailAboutChannelId = null;
    state.detailAbout = null;
  }
}

async function showDetail(channelId) {
  try {
    const channel = await api(`/api/channels/${channelId}`);
    applyChannelDetail(channel);
    state.detailPhotoUrl = null;
    const avatar = $("detail-avatar");
    avatar.hidden = true;
    avatar.removeAttribute("src");
    $("detail-avatar-placeholder").hidden = false;
    renderDetail(true);
    showView("detail");
  } catch (error) {
    toast(error.message, "error");
  }
}

function renderDetail(resetForms = false) {
  const channel = state.currentChannel;
  if (!channel) return;
  const title = channel.title || String(channel.id);
  $("detail-title").textContent = title;
  $("detail-name-value").textContent = title;

  const metaParts = [
    channel.username ? `@${channel.username}` : null,
    `ID ${channel.id}`,
    channel.kind === "supergroup" ? "超级群组" : "广播频道",
    channel.updated_at ? `更新于 ${fmtTime(channel.updated_at)}` : null,
  ].filter(Boolean);
  $("detail-meta").textContent = metaParts.join(" · ");

  const linkEl = $("detail-link-value");
  linkEl.replaceChildren();
  if (channel.username) {
    const link = document.createElement("a");
    link.href = `https://t.me/${channel.username}`;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.textContent = `t.me/${channel.username}`;
    linkEl.append(link);
    linkEl.className = "tg-setting-value";
  } else {
    linkEl.textContent = "未设置";
    linkEl.className = "tg-setting-value muted";
  }

  const aboutEl = $("detail-about-value");
  if (state.detailAboutChannelId === channel.id && state.detailAbout !== null) {
    aboutEl.textContent = state.detailAbout || "未设置";
    aboutEl.className = state.detailAbout
      ? "tg-setting-value"
      : "tg-setting-value muted";
  } else if (!channel.owner_connected) {
    aboutEl.textContent = "所有者账号未连接，连接后可读取";
    aboutEl.className = "tg-setting-value muted";
  } else {
    aboutEl.textContent = "读取中…";
    aboutEl.className = "tg-setting-value muted";
  }

  const creator = channel.creator;
  $("detail-creator").textContent = creator
    ? `${creator.display_name || creator.session_name}${
        channel.creator_source === "inferred" ? "（推断）" : ""
      }`
    : "未知/外部";
  $("detail-owner").textContent = channel.owner
    ? channel.owner.display_name || channel.owner.session_name
    : "外部/未管理";
  $("detail-members").textContent = memberText(channel);

  const badge = $("detail-badge");
  if (channel.transferred_to_username) {
    badge.textContent = `已转让给 @${channel.transferred_to_username}`;
    badge.className = "badge warn";
  } else if (channel.owner) {
    badge.textContent = `所有者：${channel.owner.display_name || channel.owner.session_name}`;
    badge.className = "badge ok";
  } else {
    badge.textContent = "无管理所有者";
    badge.className = "badge muted";
  }

  $("detail-transferred").textContent = channel.transferred_at
    ? `${channel.transferred_to_username ? "@" + channel.transferred_to_username : "外部用户"} · ${fmtTime(
        channel.transferred_at
      )}`
    : "—";

  const warning = $("detail-warning");
  if (!channel.owner) {
    warning.hidden = false;
    warning.textContent =
      "当前没有已管理的账号是该频道所有者，只能查看历史，无法修改或转让。";
  } else if (!channel.owner_connected) {
    warning.hidden = false;
    warning.textContent = `所有者账号 ${channel.owner.display_name || channel.owner.session_name} 当前未连接；操作时会尝试自动连接。`;
  } else {
    warning.hidden = true;
  }

  const canOperate = Boolean(channel.can_edit && channel.owner);
  $("detail-transfer-open").disabled = !canOperate;
  $("transfer-submit").disabled = !canOperate;

  const passwordInput = $("transfer-password");
  passwordInput.required = Boolean(channel.owner_has_2fa);
  passwordInput.placeholder = channel.owner_has_2fa
    ? "该账号已开启 2FA，必须填写"
    : "未开启 2FA 可留空";

  if (resetForms) {
    $("transfer-target").value = "";
    $("transfer-password").value = "";
    $("transfer-confirm").checked = false;
    $("transfer-result").hidden = true;
  }

  void loadDetailExtras(channel);
}

async function loadDetailExtras(channel) {
  if (!channel) return;
  const aboutReady =
    state.detailAboutChannelId === channel.id && state.detailAbout !== null;
  if (!aboutReady) {
    if (channel.owner_connected) {
      void loadDetailAbout(channel.id);
    } else {
      const aboutEl = $("detail-about-value");
      aboutEl.textContent = "所有者账号未连接，连接后可读取";
      aboutEl.className = "tg-setting-value muted";
    }
  }
  const avatarKnown = channel.avatar_available === true;
  if (avatarKnown || (channel.avatar_available == null && channel.owner_connected)) {
    loadDetailAvatar(channel.id);
  } else {
    const image = $("detail-avatar");
    image.hidden = true;
    image.removeAttribute("src");
    $("detail-avatar-placeholder").hidden = false;
    state.detailPhotoUrl = null;
  }
}

async function loadDetailAbout(channelId) {
  try {
    const data = await api(`/api/channels/${channelId}/about`);
    if (!state.currentChannel || state.currentChannel.id !== channelId) return;
    state.detailAboutChannelId = channelId;
    state.detailAbout = data.about || "";
    const element = $("detail-about-value");
    element.textContent = data.about || "未设置";
    element.className = data.about
      ? "tg-setting-value"
      : "tg-setting-value muted";
  } catch (error) {
    if (!state.currentChannel || state.currentChannel.id !== channelId) return;
    const element = $("detail-about-value");
    element.textContent = "无法读取简介";
    element.className = "tg-setting-value muted";
  }
}

function loadDetailAvatar(channelId) {
  const image = $("detail-avatar");
  const placeholder = $("detail-avatar-placeholder");
  const url = `/api/channels/${channelId}/photo?t=${Date.now()}`;
  state.detailPhotoUrl = url;
  image.onload = () => {
    image.hidden = false;
    placeholder.hidden = true;
  };
  image.onerror = () => {
    image.hidden = true;
    image.removeAttribute("src");
    placeholder.hidden = false;
    state.detailPhotoUrl = null;
  };
  image.src = url;
}

function openAddAccount() {
  state.pendingSession = null;
  $("login-panel-title").textContent = "添加 Telegram 账号";
  $("add-account-panel").hidden = false;
  $("add-account-form").hidden = false;
  $("verify-code-form").hidden = true;
  $("verify-password-form").hidden = true;
  $("new-session").readOnly = false;
  $("new-session").value = "";
  $("new-phone").value = "";
  $("new-api-id").value = "";
  $("new-api-hash").value = "";
  $("new-api-id").required = true;
  $("new-api-hash").required = true;
  $("add-account-panel").scrollIntoView({ behavior: "smooth", block: "start" });
  $("new-phone").focus();
}

function startRelogin(sessionName) {
  const account = state.accounts.find(
    (item) => item.session_name === sessionName
  );
  state.pendingSession = null;
  $("login-panel-title").textContent = `重新登录：${sessionName}`;
  $("add-account-panel").hidden = false;
  $("add-account-form").hidden = false;
  $("verify-code-form").hidden = true;
  $("verify-password-form").hidden = true;
  $("new-session").readOnly = true;
  $("new-session").value = sessionName;
  $("new-phone").value = "";
  $("new-api-id").value = account?.api_id ? String(account.api_id) : "";
  $("new-api-hash").value = "";
  $("new-api-id").required = !account?.api_id;
  $("new-api-hash").required = !account?.has_credentials;
  $("add-account-panel").scrollIntoView({ behavior: "smooth", block: "start" });
  $("new-phone").focus();
}

function openPending(sessionName) {
  const account = state.accounts.find(
    (item) => item.session_name === sessionName
  );
  if (!account) {
    toast("找不到该账号，请刷新", "error");
    return;
  }
  state.pendingSession = sessionName;
  $("add-account-panel").hidden = false;
  $("add-account-form").hidden = true;
  $("verify-password-form").hidden = account.status !== "awaiting_password";
  $("verify-code-form").hidden = account.status !== "awaiting_code";
  $("login-panel-title").textContent = `验证账号：${account.display_name || sessionName}`;
  $("add-account-panel").scrollIntoView({ behavior: "smooth", block: "start" });
  if (account.status === "awaiting_code") {
    $("verify-code-hint").textContent = account.phone_masked
      ? `验证码已发送到 ${account.phone_masked}。`
      : "验证码已发送。";
    $("verify-code").value = "";
    $("verify-code").focus();
  } else if (account.status === "awaiting_password") {
    $("verify-password").value = "";
    $("verify-password").focus();
  }
}

function showCodeForm(account) {
  $("add-account-form").hidden = true;
  $("verify-password-form").hidden = true;
  $("verify-code-form").hidden = false;
  $("verify-code-hint").textContent = account?.phone_masked
    ? `验证码已发送到 ${account.phone_masked}。`
    : "验证码已发送。";
  $("verify-code").value = "";
  $("verify-code").focus();
}

function showPasswordForm() {
  $("add-account-form").hidden = true;
  $("verify-code-form").hidden = true;
  $("verify-password-form").hidden = false;
  $("verify-password").value = "";
  $("verify-password").focus();
}

function closeLoginPanel() {
  $("add-account-panel").hidden = true;
  state.pendingSession = null;
}

function telegramAppCredentialRow(label, value) {
  const row = document.createElement("div");
  row.className = "row wrap";
  const name = document.createElement("strong");
  name.textContent = label;
  const code = document.createElement("code");
  code.className = "bot-token-result";
  code.textContent = String(value);
  const copy = document.createElement("button");
  copy.type = "button";
  copy.className = "ghost small";
  copy.textContent = "复制";
  copy.addEventListener("click", () => void copyText(String(value)));
  row.append(name, code, copy);
  return row;
}

function renderTelegramAppResult(data) {
  const box = $("telegram-app-result");
  box.replaceChildren();
  box.hidden = false;
  const note = document.createElement("p");
  note.className = "muted small-text";
  const reused = data.status === "existing" || data.reused;
  note.textContent = reused
    ? "这是本站已保存的 API 凭据，同一手机号不会重复注册；应用注册信息只保存不展示。"
    : "API 应用已创建，凭据已保存到本机数据库；应用注册信息不会展示，请妥善保管 API Hash。";
  box.append(note);
  if (data.saved === false) {
    const warning = document.createElement("p");
    warning.className = "warn-text small-text";
    warning.textContent = "凭据未能写入本机数据库，请立即复制保存；下次可能需要重新注册。";
    box.append(warning);
  }
  box.append(
    telegramAppCredentialRow("API ID", data.api_id),
    telegramAppCredentialRow("API Hash", data.api_hash)
  );
  const actions = document.createElement("div");
  actions.className = "row wrap";
  const fill = document.createElement("button");
  fill.type = "button";
  fill.className = "ghost";
  fill.textContent = "填入添加账号表单";
  fill.addEventListener("click", () => {
    openAddAccount();
    if (state.telegramAppPhone) $("new-phone").value = state.telegramAppPhone;
    $("new-api-id").value = String(data.api_id);
    $("new-api-hash").value = String(data.api_hash);
    $("new-session").focus();
  });
  actions.append(fill);
  box.append(actions);
}

function resetTelegramAppCodeForm() {
  state.telegramAppAttemptId = null;
  $("telegram-app-code-form").hidden = true;
  $("telegram-app-form").hidden = false;
  $("telegram-app-code").value = "";
  $("telegram-app-code-hint").textContent = "";
}

async function cancelTelegramApp() {
  const attemptId = state.telegramAppAttemptId;
  resetTelegramAppCodeForm();
  if (!attemptId) return;
  try {
    await api("/api/telegram-apps/cancel", {
      method: "POST",
      headers: JSON_HEADERS,
      body: JSON.stringify({ attempt_id: attemptId }),
    });
  } catch (error) {
    // The attempt will also expire server-side; cancellation is best-effort.
  }
}

const TELEGRAM_APP_PROGRESS_PHASES = [
  "code_sent",
  "logging_in",
  "loading_apps",
  "creating_app",
  "saving",
];

function telegramAppProgressIndex(phase) {
  if (phase === "done") return TELEGRAM_APP_PROGRESS_PHASES.length;
  if (phase === "reading_app" || phase === "waiting_telegram") return 3;
  const index = TELEGRAM_APP_PROGRESS_PHASES.indexOf(phase);
  return index >= 0 ? index : 0;
}

function updateTelegramAppProgress(phase) {
  state.telegramAppProgressPhase = phase;
  const steps = document.querySelectorAll("#telegram-app-progress-steps li");
  const active = telegramAppProgressIndex(phase);
  steps.forEach((step, index) => {
    step.classList.toggle("done", phase === "done" || index < active);
    step.classList.toggle("active", phase !== "done" && index === active);
    step.classList.remove("error");
  });
  const note = $("telegram-app-progress-note");
  note.classList.remove("danger-text");
  if (phase === "done") note.textContent = "完成";
  else if (phase === "expired") note.textContent = "验证已过期，请重新获取验证码。";
  else note.textContent = "";
}

function showTelegramAppProgress(phase, note = "") {
  $("telegram-app-progress").hidden = false;
  $("telegram-app-progress-title").textContent = "正在注册 Telegram API 应用";
  $("telegram-app-progress-close").hidden = true;
  updateTelegramAppProgress(phase);
  if (note) $("telegram-app-progress-note").textContent = note;
}

function showTelegramAppProgressError(message) {
  stopTelegramAppProgressPolling();
  $("telegram-app-progress").hidden = false;
  $("telegram-app-progress-title").textContent = "注册未完成";
  const steps = document.querySelectorAll("#telegram-app-progress-steps li");
  const active = telegramAppProgressIndex(state.telegramAppProgressPhase);
  steps.forEach((step, index) => {
    step.classList.toggle("done", index < active);
    step.classList.remove("active");
    step.classList.toggle("error", index === active);
  });
  const note = $("telegram-app-progress-note");
  note.textContent = message;
  note.classList.add("danger-text");
  $("telegram-app-progress-close").hidden = false;
}

function hideTelegramAppProgress() {
  stopTelegramAppProgressPolling();
  $("telegram-app-progress").hidden = true;
  $("telegram-app-progress-close").hidden = true;
  const note = $("telegram-app-progress-note");
  note.textContent = "";
  note.classList.remove("danger-text");
}

async function pollTelegramAppProgress(attemptId) {
  try {
    const data = await api(
      `/api/telegram-apps/status?attempt_id=${encodeURIComponent(attemptId)}`
    );
    if (data && data.phase) updateTelegramAppProgress(data.phase);
  } catch (error) {
    // The verify request reports the real error; polling is best-effort.
  }
}

function startTelegramAppProgressPolling(attemptId) {
  stopTelegramAppProgressPolling();
  void pollTelegramAppProgress(attemptId);
  state.telegramAppProgressPoll = window.setInterval(() => {
    void pollTelegramAppProgress(attemptId);
  }, 900);
}

function stopTelegramAppProgressPolling() {
  if (state.telegramAppProgressPoll) {
    window.clearInterval(state.telegramAppProgressPoll);
    state.telegramAppProgressPoll = null;
  }
}

async function startTelegramApp(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const phone = $("telegram-app-phone").value.trim();
  if (!phone) {
    toast("请先填写手机号", "error");
    return;
  }
  state.telegramAppPhone = phone;
  $("telegram-app-result").hidden = true;
  showTelegramAppProgress(
    "code_sent",
    "正在启动浏览器并发送 Telegram 验证码，请勿关闭当前页面…"
  );
  withBusy(form, true);
  try {
    const data = await api("/api/telegram-apps/start", {
      method: "POST",
      headers: JSON_HEADERS,
      body: JSON.stringify({ phone }),
    });
    hideTelegramAppProgress();
    if (data.status === "existing") {
      resetTelegramAppCodeForm();
      renderTelegramAppResult(data);
      toast("已返回之前保存的 API 凭据");
      return;
    }
    state.telegramAppAttemptId = data.attempt_id;
    $("telegram-app-form").hidden = true;
    $("telegram-app-result").hidden = true;
    $("telegram-app-code-form").hidden = false;
    $("telegram-app-code-hint").textContent =
      `验证码已发送到 ${data.phone_masked || "该手机号"} 的 Telegram，请查看已登录的 Telegram 客户端。`;
    $("telegram-app-code").value = "";
    $("telegram-app-code").focus();
    toast("验证码已发送到 Telegram");
  } catch (error) {
    hideTelegramAppProgress();
    toast(error.message, "error");
  } finally {
    withBusy(form, false);
  }
}

async function verifyTelegramApp(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const attemptId = state.telegramAppAttemptId;
  const code = $("telegram-app-code").value.trim();
  if (!attemptId) {
    toast("验证已过期，请重新获取验证码", "error");
    resetTelegramAppCodeForm();
    return;
  }
  if (!code) {
    toast("请输入 Telegram 验证码", "error");
    return;
  }
  state.telegramAppProgressRetryable = false;
  showTelegramAppProgress("logging_in");
  startTelegramAppProgressPolling(attemptId);
  withBusy(form, true);
  try {
    const data = await api("/api/telegram-apps/verify", {
      method: "POST",
      headers: JSON_HEADERS,
      body: JSON.stringify({ attempt_id: attemptId, code }),
    });
    stopTelegramAppProgressPolling();
    updateTelegramAppProgress("done");
    window.setTimeout(() => hideTelegramAppProgress(), 500);
    resetTelegramAppCodeForm();
    renderTelegramAppResult(data);
    toast(data.reused ? "已读取已有的 API 凭据" : "API 应用已创建");
  } catch (error) {
    const retryable =
      error.code === "TELEGRAM_APP_CODE_INVALID" ||
      error.code === "TELEGRAM_APP_NETWORK";
    state.telegramAppProgressRetryable = retryable;
    $("telegram-app-code").value = "";
    showTelegramAppProgressError(error.message);
  } finally {
    withBusy(form, false);
  }
}

async function connectAccount(sessionName) {
  try {
    await api("/api/accounts/connect", {
      method: "POST",
      headers: JSON_HEADERS,
      body: JSON.stringify({ session_name: sessionName }),
    });
    await loadAccounts();
    await syncChannels(true);
    toast(`已连接 ${sessionName}`);
  } catch (error) {
    toast(error.message, "error");
    await loadAccounts();
  }
}

async function disconnectAccount(sessionName) {
  if (!window.confirm("断开后本进程不再使用该账号，但会保留会话，稍后可重新连接。继续？")) {
    return;
  }
  try {
    await api("/api/accounts/disconnect", {
      method: "POST",
      headers: JSON_HEADERS,
      body: JSON.stringify({
        session_name: sessionName,
        delete_session: false,
        force: false,
      }),
    });
    await loadAccounts();
    await loadChannels(true);
    toast("已断开连接");
  } catch (error) {
    toast(error.message, "error");
  }
}

async function removeAccount(sessionName) {
  if (!window.confirm(`确定删除账号 ${sessionName} 的本机会话？`)) return;
  try {
    await api("/api/accounts/disconnect", {
      method: "POST",
      headers: JSON_HEADERS,
      body: JSON.stringify({
        session_name: sessionName,
        delete_session: true,
        force: false,
      }),
    });
    await loadAccounts();
    await loadChannels(true);
    toast("已删除会话");
  } catch (error) {
    if (error.code === "ACCOUNT_OWNS_CHANNELS") {
      if (
        !window.confirm(
          `${error.message}\n\n仍然强制移除？频道会保留创建者历史，但不再有管理账号。`
        )
      ) {
        return;
      }
      try {
        await api("/api/accounts/disconnect", {
          method: "POST",
          headers: JSON_HEADERS,
          body: JSON.stringify({
            session_name: sessionName,
            delete_session: true,
            force: true,
          }),
        });
        await loadAccounts();
        await loadChannels(true);
        toast("已强制移除账号");
      } catch (forceError) {
        toast(forceError.message, "error");
      }
    } else {
      toast(error.message, "error");
    }
  }
}

async function cancelPending(sessionName) {
  if (!window.confirm("取消这次登录并清理本机该会话？")) return;
  try {
    await api("/api/accounts/disconnect", {
      method: "POST",
      headers: JSON_HEADERS,
      body: JSON.stringify({
        session_name: sessionName,
        delete_session: true,
        force: true,
      }),
    });
    delete state.pendingPhones[sessionName];
    closeLoginPanel();
    await loadAccounts();
    toast("已取消登录");
  } catch (error) {
    toast(error.message, "error");
  }
}

async function submitTransfer(event) {
  event.preventDefault();
  const channel = state.currentChannel;
  if (!channel) return;
  const form = event.currentTarget;
  const target = $("transfer-target").value.trim();
  const password = $("transfer-password").value;
  if (!target) {
    toast("请输入目标 @username", "error");
    return;
  }
  if (!$("transfer-confirm").checked) {
    toast("请先勾选不可撤销确认", "error");
    return;
  }
  if (
    !window.confirm(
      `确认把「${channel.title || channel.id}」转让给 ${target}？此操作不可撤销。`
    )
  ) {
    return;
  }
  withBusy(form, true);
  try {
    const data = await api(`/api/channels/${channel.id}/transfer`, {
      method: "POST",
      headers: JSON_HEADERS,
      body: JSON.stringify({ target, password: password || null }),
    });
    const targetText = data.target.username
      ? `@${data.target.username}`
      : String(data.target.id);
    await loadAccounts();
    await loadChannels(true);
    await refreshCurrentDetail();
    showResult($("transfer-result"), `${data.message} 目标：${targetText}`, false);
    toast("转让请求已执行");
    $("transfer-target").value = "";
    $("transfer-password").value = "";
    $("transfer-confirm").checked = false;
  } catch (error) {
    toast(error.message, "error");
    $("transfer-password").value = "";
    if (error.code === "TRANSFER_PROMOTED_BUT_FAILED") {
      await refreshCurrentDetail();
    }
    showResult($("transfer-result"), error.message, true);
  } finally {
    withBusy(form, false);
    if (state.currentChannel && !$("view-detail").hidden) {
      renderDetail(false);
    }
  }
}

function showResult(element, message, isError) {
  element.hidden = false;
  element.textContent = message;
  element.classList.toggle("error", Boolean(isError));
}

async function refreshCurrentDetail() {
  if (!state.currentChannel) return;
  try {
    const channel = await api(`/api/channels/${state.currentChannel.id}`);
    applyChannelDetail(channel);
    renderDetail();
  } catch (error) {
    // The channel may have become unavailable after transfer; keep the list.
  }
}

// ---- content & campaigns ------------------------------------------------

const CAMPAIGN_REASON_LABELS = {
  permission_missing: "发送账号没有该频道的发帖权限，或频道不可访问。",
  sender_auth_expired: "发送账号的会话已失效，请重新登录后恢复。",
  unknown_delivery: "上次发送结果不明，已暂停；请到频道人工核对。",
  no_content: "该主题没有可用内容了。",
  channel_not_managed: "频道已不在频道工具中，请先同步频道。",
  migration_review_required: "旧 Bot 计划已暂停，请检查内容后手动恢复。",
  bot_runtime_retired: "旧 Bot 运行时已停用。",
};

async function openContentForChannel(channelId) {
  const id = Number(channelId);
  state.contentChannelId = id;
  showView("content", false);
  showContentList();
  try {
    const data = await api(
      `/api/tool/campaigns?tool_channel_id=${encodeURIComponent(id)}`
    );
    if (data.campaign) {
      await openContentWorkspace(id);
      return;
    }
    const confirmed = window.confirm(
      "这个频道还没有定时内容，是否现在创建？"
    );
    if (confirmed) {
      await openContentWorkspace(id);
    } else {
      await loadContentHome(true);
    }
  } catch (error) {
    if (error.status !== 401) toast(error.message, "error");
    await loadContentHome(true);
  }
}

function renderContentChannelSelect() {
  const select = $("content-channel");
  select.replaceChildren();
  if (!state.channels.length) {
    select.append(new Option("没有可管理的频道", ""));
    select.disabled = true;
    return;
  }
  select.disabled = false;
  for (const channel of state.channels) {
    const title = channel.title || `ID ${channel.id}`;
    const label = channel.username ? `${title} (@${channel.username})` : title;
    select.append(new Option(label, String(channel.id)));
  }
  const wanted = Number(state.contentChannelId || 0);
  const target = state.channels.some((channel) => Number(channel.id) === wanted)
    ? wanted
    : Number(state.channels[0].id);
  select.value = String(target);
  state.contentChannelId = target;
}

function campaignFrequencyText(campaign) {
  if (campaign.frequency_type === "interval_days") {
    return `每隔 ${campaign.frequency_value} 天`;
  }
  if (campaign.frequency_type === "weekly") {
    return `每周 ${campaign.frequency_value} 次`;
  }
  return `每月 ${campaign.frequency_value} 次`;
}

function showContentList() {
  state.contentMode = "list";
  $("content-list-panel").hidden = false;
  $("content-workspace").hidden = true;
  $("preview-panel").hidden = true;
}

function renderCampaignList() {
  const body = $("campaign-list-body");
  const table = $("campaign-list-table");
  const empty = $("content-list-empty");
  body.replaceChildren();
  if (!state.contentList.length) {
    table.hidden = true;
    empty.hidden = false;
    empty.textContent =
      "还没有定时任务。请到频道列表点击“定时内容”创建。";
    return;
  }
  empty.hidden = true;
  table.hidden = false;
  for (const campaign of state.contentList) {
    const row = document.createElement("tr");
    const channelCell = document.createElement("td");
    channelCell.dataset.label = "频道";
    channelCell.append(
      makeEl("div", "cell-title", campaign.channel_title || "未命名频道")
    );
    if (campaign.channel_username) {
      channelCell.append(
        makeEl("div", "cell-sub", `@${campaign.channel_username}`)
      );
    }
    row.append(channelCell);

    const topicCell = makeEl("td", null, campaign.topic_name || "—");
    topicCell.dataset.label = "主题";
    row.append(topicCell);

    const statusCell = document.createElement("td");
    statusCell.dataset.label = "状态";
    statusCell.append(
      makeEl(
        "span",
        `status-badge ${statusClass(campaign.status)}`,
        statusLabel(campaign.status)
      )
    );
    row.append(statusCell);

    const frequencyCell = makeEl(
      "td", null, campaignFrequencyText(campaign)
    );
    frequencyCell.dataset.label = "频率";
    row.append(frequencyCell);

    const nextCell = makeEl(
      "td",
      null,
      campaign.next_run_at ? fmtTime(campaign.next_run_at) : "—"
    );
    nextCell.dataset.label = "下次发送";
    row.append(nextCell);

    const actionCell = document.createElement("td");
    actionCell.dataset.label = "操作";
    const manage = makeEl("button", "ghost small", "管理");
    manage.type = "button";
    manage.addEventListener("click", () =>
      void openContentWorkspace(campaign.tool_channel_id)
    );
    const remove = makeEl("button", "ghost small danger-text", "删除");
    remove.type = "button";
    remove.addEventListener("click", () =>
      void deleteCampaignFromList(campaign, remove)
    );
    actionCell.append(manage, remove);
    row.append(actionCell);
    body.append(row);
  }
}

async function loadContentHome(force = false) {
  if (state.contentListLoaded && !force) {
    showContentList();
    return;
  }
  showContentList();
  const button = $("content-list-refresh");
  setBusyButton(button, true, "加载中…");
  try {
    const data = await api("/api/tool/campaigns/list");
    state.contentList = data.campaigns || [];
    state.contentListLoaded = true;
    renderCampaignList();
  } catch (error) {
    state.contentList = [];
    state.contentListLoaded = false;
    renderCampaignList();
    $("content-list-empty").textContent =
      error.status === 503
        ? error.message
        : error.message || "加载定时任务失败";
  } finally {
    setBusyButton(button, false);
  }
}

async function openContentWorkspace(channelId) {
  state.contentChannelId = Number(channelId);
  state.contentMode = "workspace";
  $("content-list-panel").hidden = true;
  $("content-workspace").hidden = false;
  renderContentChannelSelect();
  await loadContentWorkspace();
}

async function deleteCampaignFromList(campaign, button) {
  if (
    !window.confirm(
      `删除「${campaign.channel_title || campaign.tool_channel_id}」的定时内容？\n\n` +
        "删除后该频道不会再自动发送，历史发送记录会保留。"
    )
  ) {
    return;
  }
  setBusyButton(button, true, "删除中…");
  try {
    await api(`/api/tool/campaigns/${encodeURIComponent(campaign.id)}`, {
      method: "DELETE",
    });
    toast("定时内容已删除");
    state.contentCampaign = null;
    state.contentListLoaded = false;
    await loadContentHome(true);
  } catch (error) {
    toast(error.message, "error");
  } finally {
    setBusyButton(button, false);
  }
}

async function loadContentWorkspace() {
  const banner = $("content-unavailable");
  banner.hidden = true;
  $("preview-panel").hidden = true;
  $("content-items").hidden = true;
  $("content-items").replaceChildren();

  if (!state.channels.length) {
    await loadChannels(true);
  }
  renderContentChannelSelect();
  const channelId = Number($("content-channel").value || 0);
  if (!channelId) {
    $("themes-table").hidden = true;
    $("themes-empty").hidden = false;
    $("themes-empty").textContent = "没有可管理的频道。请先同步频道。";
    $("campaign-panel").hidden = true;
    $("campaign-form").hidden = true;
    $("campaign-empty").hidden = false;
    $("campaign-empty").textContent = "没有可管理的频道。";
    return;
  }
  state.contentChannelId = channelId;

  try {
    await loadThemes(channelId);
    await loadCampaign(channelId);
  } catch (error) {
    if (error.status === 503) {
      banner.textContent = error.message;
      banner.hidden = false;
      $("themes-table").hidden = true;
      $("themes-empty").hidden = false;
      $("themes-empty").textContent = "内容服务不可用。";
      $("campaign-panel").hidden = true;
      $("campaign-form").hidden = true;
      $("campaign-empty").hidden = false;
      $("campaign-empty").textContent = error.message;
    } else if (error.status !== 401) {
      toast(error.message, "error");
    }
  }
}

async function loadThemes(channelId) {
  const data = await api(
    `/api/tool/themes?tool_channel_id=${encodeURIComponent(channelId)}`
  );
  state.contentChannelTimezone =
    (data.channel && data.channel.timezone) || "Asia/Shanghai";
  state.contentThemes = data.themes || [];
  renderThemes();
}

function renderThemes() {
  const body = $("themes-body");
  const empty = $("themes-empty");
  const table = $("themes-table");
  body.replaceChildren();

  if (!state.contentThemes.length) {
    table.hidden = true;
    empty.hidden = false;
    empty.textContent = "没有可用的主题内容。请先导入主题内容。";
    return;
  }
  empty.hidden = true;
  table.hidden = false;

  for (const theme of state.contentThemes) {
    const row = document.createElement("tr");

    const nameCell = document.createElement("td");
    nameCell.dataset.label = "主题";
    const name = document.createElement("div");
    name.className = "cell-title";
    name.textContent = theme.name;
    const description = document.createElement("div");
    description.className = "cell-sub";
    description.textContent = theme.description || "";
    nameCell.append(name, description);

    const scopeCell = document.createElement("td");
    scopeCell.dataset.label = "来源";
    scopeCell.textContent = theme.scope === "global" ? "全局" : "频道";

    const versionCell = document.createElement("td");
    versionCell.dataset.label = "版本";
    if (theme.versions && theme.versions.length) {
      const select = document.createElement("select");
      select.className = "version-select";
      for (const version of theme.versions) {
        select.append(
          new Option(
            `${version.name}（${version.status}）`,
            String(version.id)
          )
        );
      }
      if (theme.version_id) {
        select.value = String(theme.version_id);
      }
      versionCell.append(select);
    } else {
      versionCell.textContent = "—";
    }

    const countCell = document.createElement("td");
    countCell.dataset.label = "可用内容";
    countCell.textContent = String(theme.approved_count || 0);

    const actionCell = document.createElement("td");
    actionCell.dataset.label = "操作";
    const button = document.createElement("button");
    button.type = "button";
    button.className = "ghost small";
    button.textContent = "查看内容";
    button.disabled = !(theme.versions && theme.versions.length);
    button.addEventListener("click", () => {
      const select = versionCell.querySelector("select");
      const versionId = select ? Number(select.value) : theme.version_id;
      if (versionId) {
        void loadVersionItems(versionId, theme.name);
      }
    });
    actionCell.append(button);

    row.append(nameCell, scopeCell, versionCell, countCell, actionCell);
    body.append(row);
  }
}

async function loadVersionItems(versionId, themeName) {
  const container = $("content-items");
  container.hidden = false;
  container.replaceChildren();
  const title = document.createElement("h4");
  title.textContent = `${themeName} · 内容`;
  container.append(title);
  try {
    const data = await api(
      `/api/tool/versions/${encodeURIComponent(versionId)}/items?limit=20`
    );
    title.textContent = `${themeName} · ${data.version.name}`;
    if (!data.items.length) {
      const empty = document.createElement("p");
      empty.className = "muted";
      empty.textContent = "该版本没有内容。";
      container.append(empty);
      return;
    }
    for (const item of data.items) {
      const card = document.createElement("article");
      card.className = "content-item";
      const meta = document.createElement("div");
      meta.className = "content-item-meta";
      meta.textContent = `#${item.seq} · ${item.status}` + (item.button ? " · 带按钮" : "");
      const text = document.createElement("p");
      text.className = "content-item-text";
      text.textContent = item.text;
      card.append(meta, text);
      if (item.asset_ids && item.asset_ids.length) {
        const thumbs = document.createElement("div");
        thumbs.className = "content-thumbs";
        for (const assetId of item.asset_ids) {
          const image = document.createElement("img");
          image.loading = "lazy";
          image.src = `/api/tool/assets/${assetId}/image`;
          image.alt = "内容图片";
          thumbs.append(image);
        }
        card.append(thumbs);
      }
      container.append(card);
    }
  } catch (error) {
    if (error.status !== 401) toast(error.message, "error");
  }
}

async function loadCampaign(channelId) {
  const data = await api(
    `/api/tool/campaigns?tool_channel_id=${encodeURIComponent(channelId)}`
  );
  if (!data.campaign) {
    $("campaign-timezone").value = state.contentChannelTimezone;
  }
  renderCampaign(data.campaign);
}

function campaignSummary(campaign) {
  const frequency =
    campaign.frequency_type === "interval_days"
      ? `每隔 ${campaign.frequency_value} 天`
      : campaign.frequency_type === "weekly"
        ? `每周 ${campaign.frequency_value} 次`
        : `每月 ${campaign.frequency_value} 次`;
  const timing = campaign.strict_mode
    ? `严格 ${campaign.strict_time}`
    : `时间窗 ${campaign.window_start}–${campaign.window_end}`;
  const next = campaign.next_run_at
    ? ` · 下次 ${fmtTime(campaign.next_run_at)}`
    : "";
  return `${frequency} · ${timing} · ${campaign.timezone}${next}`;
}

function renderCampaign(campaign) {
  const panel = $("campaign-panel");
  const form = $("campaign-form");
  const empty = $("campaign-empty");
  $("preview-panel").hidden = true;

  if (!campaign) {
    state.contentCampaign = null;
    panel.hidden = true;
    empty.hidden = true;
    form.hidden = false;
    $("themes-section").hidden = true;
    $("content-detail-columns").classList.add("is-creating");
    $("campaign-deliveries").replaceChildren();
    renderCampaignForm();
    return;
  }

  state.contentCampaign = campaign;
  $("themes-section").hidden = false;
  $("content-detail-columns").classList.remove("is-creating");
  panel.hidden = false;
  empty.hidden = true;
  form.hidden = true;

  const badge = $("campaign-status");
  badge.textContent = statusLabel(campaign.status);
  badge.className = `badge ${statusClass(campaign.status)}`;
  $("campaign-summary").textContent = campaignSummary(campaign);

  const reason = $("campaign-reason");
  if (campaign.blocked_reason) {
    reason.hidden = false;
    reason.textContent =
      CAMPAIGN_REASON_LABELS[campaign.blocked_reason] ||
      `已阻塞：${campaign.blocked_reason}`;
  } else {
    reason.hidden = true;
    reason.textContent = "";
  }

  const active = campaign.status === "active";
  $("campaign-pause").disabled = !active;
  $("campaign-resume").disabled = !(
    campaign.status === "paused" ||
    campaign.status === "blocked" ||
    campaign.status === "draft"
  );
  $("campaign-send-now").disabled = !active;
  $("campaign-send-now").title = active ? "" : "请先恢复计划";
  void loadDeliveries(campaign.id);
}

function renderCampaignForm() {
  const select = $("campaign-topic");
  const submit = $("campaign-form").querySelector('button[type="submit"]');
  select.replaceChildren();
  const usable = state.contentThemes.filter(
    (theme) => theme.version_id && theme.approved_count > 0
  );
  if (!usable.length) {
    select.append(new Option("没有可用内容", ""));
    select.disabled = true;
    if (submit) submit.disabled = true;
    return;
  }
  select.disabled = false;
  for (const theme of usable) {
    select.append(
      new Option(`${theme.name}（${theme.approved_count} 条）`, String(theme.topic_id))
    );
  }
  if (submit) submit.disabled = false;
}

async function loadDeliveries(campaignId) {
  const container = $("campaign-deliveries");
  try {
    const data = await api(
      `/api/tool/campaigns/${encodeURIComponent(campaignId)}/deliveries?limit=20`
    );
    renderDeliveries(container, data.deliveries || []);
  } catch (error) {
    if (error.status !== 401) toast(error.message, "error");
  }
}

function renderDeliveries(container, deliveries) {
  container.replaceChildren();
  if (!deliveries.length) {
    const empty = document.createElement("p");
    empty.className = "muted";
    empty.textContent = "还没有发送记录。";
    container.append(empty);
    return;
  }
  const table = document.createElement("table");
  const head = document.createElement("tr");
  for (const label of ["时间", "结果", "消息 ID", "错误"]) {
    const cell = document.createElement("th");
    cell.textContent = label;
    head.append(cell);
  }
  const thead = document.createElement("thead");
  thead.append(head);
  table.append(thead);

  const tbody = document.createElement("tbody");
  for (const delivery of deliveries) {
    const row = document.createElement("tr");
    const time = document.createElement("td");
    time.dataset.label = "时间";
    time.textContent = fmtTime(delivery.created_at);
    const status = document.createElement("td");
    status.dataset.label = "结果";
    status.textContent = delivery.status === "sent" ? "成功" : "失败";
    status.className = delivery.status === "sent" ? "ok-text" : "danger-text";
    const message = document.createElement("td");
    message.dataset.label = "消息 ID";
    message.textContent = delivery.message_id
      ? String(delivery.message_id)
      : "—";
    const error = document.createElement("td");
    error.dataset.label = "错误";
    error.className = "cell-sub";
    error.textContent =
      delivery.error_description || delivery.error_code || "—";
    row.append(time, status, message, error);
    tbody.append(row);
  }
  table.append(tbody);
  container.append(table);
}

async function previewCampaign() {
  const campaign = state.contentCampaign;
  if (!campaign) return;
  try {
    const data = await api(
      `/api/tool/campaigns/${encodeURIComponent(campaign.id)}/preview`
    );
    const body = $("preview-body");
    body.replaceChildren();
    const caption = document.createElement("div");
    caption.className = "preview-caption";
    caption.textContent = data.caption || "";
    body.append(caption);
    if (data.media && data.media.length) {
      const thumbs = document.createElement("div");
      thumbs.className = "content-thumbs";
      for (const media of data.media) {
        const image = document.createElement("img");
        image.src = media.url;
        image.alt = "预览图片";
        thumbs.append(image);
      }
      body.append(thumbs);
    }
    if (data.button) {
      const link = document.createElement("a");
      link.href = data.button.url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.className = "button-preview";
      link.textContent = data.button.label;
      body.append(link);
    }
    $("preview-panel").hidden = false;
    $("preview-panel").scrollIntoView({ behavior: "smooth", block: "nearest" });
  } catch (error) {
    if (error.status !== 401) toast(error.message, "error");
  }
}

async function changeCampaignState(action) {
  const campaign = state.contentCampaign;
  if (!campaign) return;
  try {
    await api(
      `/api/tool/campaigns/${encodeURIComponent(campaign.id)}/${action}`,
      { method: "POST" }
    );
    toast(action === "pause" ? "定时内容已暂停" : "定时内容已恢复");
    state.contentListLoaded = false;
    await loadCampaign(state.contentChannelId);
  } catch (error) {
    if (error.status !== 401) toast(error.message, "error");
  }
}

async function submitCampaign(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const topicId = Number($("campaign-topic").value || 0);
  if (!topicId) {
    toast("请选择有可用内容的主题", "error");
    return;
  }
  const payload = {
    tool_channel_id: state.contentChannelId,
    topic_id: topicId,
    frequency_type: $("campaign-frequency").value,
    frequency_value: Number($("campaign-value").value),
    jitter_days: Number($("campaign-jitter").value),
    strict_mode: $("campaign-strict").checked,
    strict_time: $("campaign-strict-time").value,
    window_start: $("campaign-window-start").value,
    window_end: $("campaign-window-end").value,
    timezone: $("campaign-timezone").value.trim(),
    catchup_hours: Number($("campaign-catchup").value),
    min_gap_minutes: Number($("campaign-min-gap").value),
    max_per_day: Number($("campaign-max-per-day").value),
  };
  withBusy(form, true);
  try {
    await api("/api/tool/campaigns", {
      method: "POST",
      headers: JSON_HEADERS,
      body: JSON.stringify(payload),
    });
    toast("定时内容已创建并启用");
    state.contentListLoaded = false;
    await loadCampaign(state.contentChannelId);
  } catch (error) {
    if (error.status !== 401) toast(error.message, "error");
  } finally {
    withBusy(form, false);
  }
}

async function deleteCurrentCampaign(button) {
  const campaign = state.contentCampaign;
  if (!campaign) return;
  if (
    !window.confirm(
      `删除「${campaign.channel_title || campaign.tool_channel_id || campaign.channel_id}」的定时内容？\n\n` +
        "删除后不会再自动发送，历史发送记录会保留。"
    )
  ) {
    return;
  }
  setBusyButton(button, true, "删除中…");
  try {
    await api(`/api/tool/campaigns/${encodeURIComponent(campaign.id)}`, {
      method: "DELETE",
    });
    toast("定时内容已删除");
    state.contentCampaign = null;
    state.contentListLoaded = false;
    showContentList();
    await loadContentHome(true);
  } catch (error) {
    toast(error.message, "error");
  } finally {
    setBusyButton(button, false);
  }
}

async function sendNow() {
  const campaign = state.contentCampaign;
  if (!campaign) return;
  if (!window.confirm("立即向频道发送下一条内容？")) return;
  const button = $("campaign-send-now");
  button.disabled = true;
  try {
    const data = await api(
      `/api/tool/campaigns/${encodeURIComponent(campaign.id)}/send-now`,
      { method: "POST" }
    );
    const plan = data.plan;
    if (plan.status === "sent") {
      toast("发送成功");
    } else if (plan.status === "planned") {
      toast(`发送失败，已安排重试：${plan.last_error || "未知原因"}`, "warn");
    } else {
      toast(
        `发送结果：${plan.status}` +
          (plan.last_error ? ` · ${plan.last_error}` : ""),
        plan.status === "failed" ? "error" : "info"
      );
    }
    await loadCampaign(state.contentChannelId);
  } catch (error) {
    if (error.status !== 401) toast(error.message, "error");
  } finally {
    const current = $("campaign-send-now");
    if (current) {
      current.disabled = !(
        state.contentCampaign && state.contentCampaign.status === "active"
      );
    }
  }
}

async function loadTelegramLoginConfig() {
  try {
    const data = await api("/api/auth/telegram/config");
    state.telegramLoginConfig = data;
    renderTelegramLoginConfig();
  } catch (error) {
    $("telegram-login-result").hidden = false;
    $("telegram-login-result").textContent = error.message;
  }
}

function telegramLoginBotLabel(data) {
  if (!data.configured) return "";
  const username = data.bot_username ? `@${data.bot_username}` : "机器人";
  return data.bot_id ? `${username} · ID ${data.bot_id}` : username;
}

function renderTelegramLoginAllowedIds() {
  const box = $("telegram-login-allowed-box");
  const input = $("telegram-login-allowed");
  if (!box || !input) return;
  for (const tag of box.querySelectorAll(".tag")) tag.remove();
  for (const id of state.telegramLoginAllowedIds) {
    const tag = document.createElement("span");
    tag.className = "tag";
    const label = document.createElement("span");
    label.textContent = id;
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "tag-remove";
    remove.setAttribute("aria-label", `删除用户 ${id}`);
    remove.textContent = "×";
    remove.addEventListener("click", (event) => {
      event.stopPropagation();
      state.telegramLoginAllowedIds = state.telegramLoginAllowedIds.filter(
        (item) => item !== id
      );
      renderTelegramLoginAllowedIds();
      input.focus();
    });
    tag.append(label, remove);
    box.insertBefore(tag, input);
  }
}

function setTelegramLoginAllowedIds(values) {
  const ids = [];
  for (const value of values || []) {
    const text = String(value).trim();
    if (/^\d+$/.test(text) && Number(text) > 0 && !ids.includes(text)) {
      ids.push(text);
    }
  }
  ids.sort((a, b) => Number(a) - Number(b));
  state.telegramLoginAllowedIds = ids;
  renderTelegramLoginAllowedIds();
}

function commitTelegramLoginAllowedIds(raw) {
  if (!raw || !raw.trim()) return;
  const next = [...state.telegramLoginAllowedIds];
  let changed = false;
  for (const part of raw.split(/[\s,，]+/)) {
    const text = part.trim();
    if (!text) continue;
    if (!/^\d+$/.test(text) || Number(text) <= 0) continue;
    if (next.includes(text)) continue;
    if (next.length >= 50) {
      toast("最多允许 50 个 Telegram 用户 ID", "error");
      break;
    }
    next.push(text);
    changed = true;
  }
  next.sort((a, b) => Number(a) - Number(b));
  state.telegramLoginAllowedIds = next;
  if (changed) renderTelegramLoginAllowedIds();
  $("telegram-login-allowed").value = "";
}

function bindTelegramLoginAllowedInput() {
  const input = $("telegram-login-allowed");
  const box = $("telegram-login-allowed-box");
  if (!input || !box) return;
  input.addEventListener("keydown", (event) => {
    if (
      event.key === "Enter" ||
      event.key === "," ||
      event.key === "，" ||
      event.key === " "
    ) {
      event.preventDefault();
      commitTelegramLoginAllowedIds(input.value);
    } else if (event.key === "Backspace" && !input.value) {
      state.telegramLoginAllowedIds.pop();
      renderTelegramLoginAllowedIds();
    }
  });
  input.addEventListener("paste", (event) => {
    const text = event.clipboardData?.getData("text") || "";
    if (!text) return;
    event.preventDefault();
    commitTelegramLoginAllowedIds(`${input.value} ${text}`);
  });
  input.addEventListener("input", () => {
    if (/[\s,，]/.test(input.value)) {
      commitTelegramLoginAllowedIds(input.value);
    }
  });
  input.addEventListener("blur", () => {
    commitTelegramLoginAllowedIds(input.value);
  });
  box.addEventListener("click", (event) => {
    if (event.target !== input && !event.target.closest(".tag-remove")) {
      input.focus();
    }
  });
}

function renderTelegramLoginConfig() {
  const data = state.telegramLoginConfig;
  if (!data) return;
  const tokenInput = $("telegram-login-token");
  tokenInput.value = "";
  tokenInput.placeholder = data.configured
    ? `${telegramLoginBotLabel(data)} 已配置，留空保持不变`
    : "123456789:AA...（从 BotFather 获取）";
  setTelegramLoginAllowedIds(data.allowed_ids || []);
  $("telegram-login-token-state").textContent = data.configured
    ? `当前登录机器人：${telegramLoginBotLabel(data)}${
        data.legacy ? "（旧版机器人选择，保存新 Token 后会替换）" : ""
      }`
    : "尚未配置登录机器人 Token";

  const badge = $("telegram-login-badge");
  if (data.active) {
    badge.textContent = "已启用";
  } else if (data.configured) {
    badge.textContent = "待填写允许的用户 ID";
  } else {
    badge.textContent = "未启用";
  }
  badge.classList.toggle("ok", Boolean(data.active));
  badge.classList.toggle("warn", !data.active);
  $("telegram-login-note").textContent = data.active
    ? "默认登录页只显示 Telegram 授权登录；密码入口保留在 /tgadmin/passwd_login。需要在 BotFather 用 /setdomain 将域名设置为 CHANNEL_TOOL_PUBLIC_URL 的域名。"
    : data.configured
      ? "请确认已在 BotFather 执行 /setdomain 并设置 CHANNEL_TOOL_PUBLIC_URL；填写允许用户 ID 后启用，密码登录会自动关闭。"
      : "请先在 BotFather 执行 /setdomain 并设置 CHANNEL_TOOL_PUBLIC_URL；启用后密码登录会自动关闭。";
}

async function loadAuthLoginView() {
  await loadTelegramLoginConfig();
}

async function saveTelegramLoginConfig() {
  commitTelegramLoginAllowedIds($("telegram-login-allowed").value);
  const button = $("telegram-login-save");
  const token = $("telegram-login-token").value.trim();
  setBusyButton(button, true, "保存中…");
  $("telegram-login-result").hidden = true;
  try {
    const data = await api("/api/auth/telegram/config", {
      method: "POST",
      headers: JSON_HEADERS,
      body: JSON.stringify({
        bot_token: token || null,
        allowed_ids: state.telegramLoginAllowedIds.join(", "),
      }),
    });
    state.telegramLoginConfig = data;
    renderTelegramLoginConfig();
    toast(
      data.active
        ? "已启用 Telegram 登录"
        : "已保存；填写 Token 和允许用户后启用"
    );
  } catch (error) {
    showResult($("telegram-login-result"), error.message, true);
  } finally {
    setBusyButton(button, false);
  }
}

async function clearTelegramLoginToken() {
  if (!window.confirm("清除登录机器人 Token？清除后将恢复密码登录。")) return;
  const button = $("telegram-login-clear");
  setBusyButton(button, true, "清除中…");
  $("telegram-login-result").hidden = true;
  try {
    const data = await api("/api/auth/telegram/config", {
      method: "POST",
      headers: JSON_HEADERS,
      body: JSON.stringify({ clear_token: true }),
    });
    state.telegramLoginConfig = data;
    renderTelegramLoginConfig();
    toast("已清除 Token，密码登录已恢复");
  } catch (error) {
    showResult($("telegram-login-result"), error.message, true);
  } finally {
    setBusyButton(button, false);
  }
}

async function boot() {
  try {
    await Promise.all([loadAccounts(), loadChannels(true)]);
    state.viewLoaded.channels = true;
    if (
      state.accounts.some((account) => account.status === "authorized") &&
      state.channels.length === 0
    ) {
      state.bootSynced = true;
      await syncChannels(true);
    }
  } catch (error) {
    if (error.status !== 401) toast(error.message, "error");
  }
}

// ---- auth ---------------------------------------------------------------

$("logout-web").addEventListener("click", async () => {
  try {
    await api("/api/auth/logout", { method: "POST" });
  } catch (error) {
    // The cookie is cleared locally even if the server call fails.
  }
  window.location.replace("/tgadmin/login");
});

// ---- mobile menu --------------------------------------------------------

const mobileMenuToggle = $("mobile-menu-toggle");
const mobileSidebar = $("sidebar");
const mobileMenuBackdrop = $("mobile-menu-backdrop");

function setMobileMenu(open) {
  mobileSidebar.classList.toggle("open", open);
  mobileMenuBackdrop.hidden = !open;
  mobileMenuToggle.setAttribute("aria-expanded", open ? "true" : "false");
  mobileMenuToggle.setAttribute("aria-label", open ? "关闭菜单" : "打开菜单");
  document.body.classList.toggle("mobile-menu-open", open);
}

mobileMenuToggle.addEventListener("click", () => {
  setMobileMenu(!mobileSidebar.classList.contains("open"));
});
mobileMenuBackdrop.addEventListener("click", () => setMobileMenu(false));
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") setMobileMenu(false);
});
window.addEventListener("resize", () => {
  if (window.innerWidth > 900) setMobileMenu(false);
});

// ---- tabs / navigation --------------------------------------------------

for (const link of document.querySelectorAll(".side-link")) {
  link.addEventListener("click", () => {
    showView(link.dataset.view);
    setMobileMenu(false);
  });
}
$("go-create").addEventListener("click", () => {
  loadAccounts()
    .then(() => showView("create"))
    .catch((error) => toast(error.message, "error"));
});
$("back-from-create").addEventListener("click", () => showView("channels"));
$("detail-back").addEventListener("click", () => {
  showView("channels");
  void loadChannels();
});

// ---- content & campaigns navigation -------------------------------------

$("content-channel").addEventListener("change", () => {
  state.contentChannelId = Number($("content-channel").value || 0) || null;
  void loadContentWorkspace();
});
$("content-refresh").addEventListener("click", () => {
  void loadContentWorkspace();
});
$("campaign-form").addEventListener("submit", submitCampaign);
$("campaign-pause").addEventListener("click", () => {
  void changeCampaignState("pause");
});
$("campaign-resume").addEventListener("click", () => {
  void changeCampaignState("resume");
});
$("campaign-preview").addEventListener("click", () => {
  void previewCampaign();
});
$("campaign-send-now").addEventListener("click", () => {
  void sendNow();
});
$("campaign-history").addEventListener("click", () => {
  if (state.contentCampaign) void loadDeliveries(state.contentCampaign.id);
});
$("campaign-delete").addEventListener("click", () => {
  void deleteCurrentCampaign($("campaign-delete"));
});
$("content-list-refresh").addEventListener("click", () => {
  void loadContentHome(true);
});
$("content-workspace-back").addEventListener("click", () => {
  showContentList();
  if (!state.contentListLoaded) void loadContentHome();
});
$("preview-close").addEventListener("click", () => {
  $("preview-panel").hidden = true;
});

// ---- filters / sync -----------------------------------------------------

$("account-filter").addEventListener("change", () => {
  state.filterAccount = $("account-filter").value;
  renderAccountChips();
  void loadChannels();
});
$("refresh-channels").addEventListener("click", () => {
  void syncChannels(false);
});
$("sync-all").addEventListener("click", () => {
  void syncChannels(false);
});
$("sync-bots").addEventListener("click", () => {
  void syncBots();
});

async function syncBots() {
  const button = $("sync-bots");
  setBusyButton(button, true, "同步中…");
  try {
    const data = await api("/api/bots/sync", { method: "POST" });
    state.bots = data.bots || [];
    renderBots();
    if (data.errors && data.errors.length) {
      toast(
        `机器人同步完成：${data.synced} 个成功，${data.skipped} 个跳过，` +
          `${data.errors.length} 个失败`
      );
    } else {
      toast(
        `机器人同步完成：${data.synced} 个成功，${data.skipped} 个跳过`
      );
    }
  } catch (error) {
    toast(error.message, "error");
  } finally {
    setBusyButton(button, false);
  }
}
bindTelegramLoginAllowedInput();
$("telegram-login-form").addEventListener("submit", (event) => {
  event.preventDefault();
  void saveTelegramLoginConfig();
});
$("telegram-login-clear").addEventListener("click", () => {
  void clearTelegramLoginToken();
});
$("refresh-accounts").addEventListener("click", () => {
  if (state.accountType === "ads") {
    void loadAdsTokens().then(() => {
      state.accountTypeLoaded.ads = true;
      accountTypeMeta();
    });
  } else if (state.accountType === "ai") {
    void loadAiConfig().then(() => {
      state.accountTypeLoaded.ai = true;
      accountTypeMeta();
    });
  } else {
    void loadAccounts();
  }
});

for (const card of document.querySelectorAll("[data-account-type]")) {
  card.addEventListener("click", () => {
    showAccountType(card.dataset.accountType);
  });
}

// ---- add account --------------------------------------------------------

$("add-account-open").addEventListener("click", openAddAccount);
$("close-login-panel").addEventListener("click", closeLoginPanel);
$("telegram-app-form").addEventListener("submit", (event) => {
  void startTelegramApp(event);
});
$("telegram-app-code-form").addEventListener("submit", (event) => {
  void verifyTelegramApp(event);
});
$("telegram-app-code-cancel").addEventListener("click", () => {
  void cancelTelegramApp();
});
$("telegram-app-progress-close").addEventListener("click", () => {
  const retryable = state.telegramAppProgressRetryable;
  hideTelegramAppProgress();
  if (retryable) {
    $("telegram-app-code").value = "";
    $("telegram-app-code").focus();
  } else {
    resetTelegramAppCodeForm();
  }
});

$("add-account-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const sessionName = $("new-session").value.trim();
  const phone = $("new-phone").value.trim();
  const apiIdRaw = $("new-api-id").value.trim();
  const apiHash = $("new-api-hash").value.trim();
  withBusy(form, true);
  try {
    const data = await api("/api/accounts/send_code", {
      method: "POST",
      headers: JSON_HEADERS,
      body: JSON.stringify({
        session_name: sessionName,
        phone,
        api_id: apiIdRaw ? Number(apiIdRaw) : null,
        api_hash: apiHash || null,
      }),
    });
    state.pendingSession = sessionName;
    state.pendingPhones[sessionName] = phone;
    const account = data.accounts.find(
      (item) => item.session_name === sessionName
    );
    await loadAccounts();
    if (account && account.status === "awaiting_password") {
      showPasswordForm();
    } else {
      showCodeForm(account);
    }
    toast("验证码已发送");
  } catch (error) {
    toast(error.message, "error");
  } finally {
    withBusy(form, false);
  }
});

$("verify-code-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const sessionName = state.pendingSession;
  if (!sessionName) {
    toast("请先从账号列表选择要验证的账号", "error");
    return;
  }
  withBusy(form, true);
  try {
    const data = await api("/api/accounts/verify_code", {
      method: "POST",
      headers: JSON_HEADERS,
      body: JSON.stringify({
        session_name: sessionName,
        code: $("verify-code").value.trim(),
      }),
    });
    const account = data.accounts.find(
      (item) => item.session_name === sessionName
    );
    await loadAccounts();
    if (account && account.status === "awaiting_password") {
      showPasswordForm();
      toast("请输入 Telegram 两步验证密码");
    } else if (account && account.status === "authorized") {
      delete state.pendingPhones[sessionName];
      closeLoginPanel();
      toast("登录成功");
      await syncChannels(true);
    } else {
      toast("验证完成，请查看账号状态");
    }
  } catch (error) {
    $("verify-code").value = "";
    toast(error.message, "error");
    await loadAccounts();
  } finally {
    withBusy(form, false);
  }
});

$("verify-password-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const sessionName = state.pendingSession;
  if (!sessionName) {
    toast("请先从账号列表选择要验证的账号", "error");
    return;
  }
  withBusy(form, true);
  try {
    const data = await api("/api/accounts/verify_password", {
      method: "POST",
      headers: JSON_HEADERS,
      body: JSON.stringify({
        session_name: sessionName,
        password: $("verify-password").value,
      }),
    });
    const account = data.accounts.find(
      (item) => item.session_name === sessionName
    );
    await loadAccounts();
    if (account && account.status === "authorized") {
      delete state.pendingPhones[sessionName];
      closeLoginPanel();
      toast("登录成功");
      await syncChannels(true);
    } else {
      toast("验证完成，请查看账号状态");
    }
  } catch (error) {
    $("verify-password").value = "";
    toast(error.message, "error");
    await loadAccounts();
  } finally {
    withBusy(form, false);
  }
});

$("resend-code").addEventListener("click", async () => {
  const sessionName = state.pendingSession;
  const phone = sessionName ? state.pendingPhones[sessionName] : null;
  if (!sessionName || !phone) {
    toast("找不到原始手机号；请取消登录后重新添加", "error");
    return;
  }
  try {
    const data = await api("/api/accounts/send_code", {
      method: "POST",
      headers: JSON_HEADERS,
      body: JSON.stringify({ session_name: sessionName, phone }),
    });
    const account = data.accounts.find(
      (item) => item.session_name === sessionName
    );
    await loadAccounts();
    showCodeForm(account);
    toast("验证码已重新发送");
  } catch (error) {
    toast(error.message, "error");
  }
});

$("cancel-pending").addEventListener("click", () => {
  if (state.pendingSession) void cancelPending(state.pendingSession);
});
$("cancel-pending-2").addEventListener("click", () => {
  if (state.pendingSession) void cancelPending(state.pendingSession);
});

// ---- create -------------------------------------------------------------

$("create-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const account = $("create-account").value;
  const title = $("create-title").value.trim();
  const about = $("create-about").value.trim();
  const kind = $("create-kind").value;
  if (!account) {
    toast("请先选择已连接账号", "error");
    return;
  }
  withBusy(form, true);
  try {
    const data = await api("/api/channels/create", {
      method: "POST",
      headers: JSON_HEADERS,
      body: JSON.stringify({ account, title, about, kind }),
    });
    showResult($("create-result"), `${data.message} 频道 ID：${data.id}`, false);
    toast("频道创建成功");
    $("create-title").value = "";
    $("create-about").value = "";
    await loadAccounts();
    await loadChannels(true);
    if (data.persisted !== false) {
      await showDetail(data.id);
    }
  } catch (error) {
    toast(error.message, "error");
  } finally {
    withBusy(form, false);
  }
});

// ---- channel detail dialogs ---------------------------------------------

const FIELD_META = {
  title: {
    dialog: "修改频道名称",
    label: "频道名称",
    maxlength: 128,
    placeholder: "频道名称",
    hint: "1–128 个字符。",
    multiline: false,
  },
  about: {
    dialog: "修改频道简介",
    label: "频道简介",
    maxlength: 255,
    placeholder: "频道简介",
    hint: "最多 255 个字符；留空不会清空现有简介。",
    multiline: true,
  },
  username: {
    dialog: "修改公开链接",
    label: "公开链接",
    maxlength: 128,
    placeholder: "my_channel 或 @my_channel",
    hint: "5–32 位字母、数字或下划线，必须以字母开头。可先检查是否可用。",
    multiline: false,
  },
};

const BOT_FIELD_META = {
  name: {
    dialog: "修改机器人名称",
    label: "机器人名称",
    maxlength: 64,
    placeholder: "机器人名称",
    hint: "1–64 个字符。",
    multiline: false,
  },
  description: {
    dialog: "修改落地页简介",
    label: "落地页简介",
    maxlength: 512,
    placeholder: "用户打开机器人时看到的介绍",
    hint: "0–512 个字符；留空可以清除落地页简介。",
    multiline: true,
  },
  short_description: {
    dialog: "修改机器人关于信息",
    label: "关于（资料页 About）",
    maxlength: 120,
    placeholder: "资料页里显示的简短介绍",
    hint: "0–120 个字符；留空可以清除。",
    multiline: true,
  },
};

function canEditChannel() {
  return Boolean(
    state.currentChannel &&
      state.currentChannel.can_edit &&
      state.currentChannel.owner
  );
}

function openFieldDialog(kind) {
  const channel = state.currentChannel;
  const meta = FIELD_META[kind];
  if (!channel || !meta || !canEditChannel()) {
    toast("当前频道没有可用的所有者账号，无法修改", "error");
    return;
  }
  state.fieldTarget = "channel";
  state.fieldKind = kind;
  $("field-dialog-title").textContent = meta.dialog;
  $("field-label-text").textContent = meta.label;
  const input = $("field-input");
  const textarea = $("field-textarea");
  input.hidden = meta.multiline;
  textarea.hidden = !meta.multiline;
  input.maxLength = meta.maxlength;
  textarea.maxLength = meta.maxlength;
  input.placeholder = meta.placeholder;

  const value =
    kind === "title"
      ? channel.title || ""
      : kind === "about"
        ? state.detailAbout || ""
        : channel.username || "";
  input.value = meta.multiline ? "" : value;
  textarea.value = meta.multiline ? value : "";

  $("field-link-tools").hidden = kind !== "username";
  $("field-check-result").textContent = "";
  $("field-check-result").className = "muted small-text";
  $("field-hint").textContent = meta.hint;
  $("field-save").disabled = false;
  $("field-dialog").showModal();
  window.setTimeout(() => (meta.multiline ? textarea : input).focus(), 50);
}

function closeFieldDialog() {
  $("field-dialog").close();
}

function openBotFieldDialog(kind) {
  const bot = state.currentBot;
  const meta = BOT_FIELD_META[kind];
  if (!bot || !meta) return;
  if (bot.transferred) {
    toast("该机器人已经转让，不能再修改", "error");
    return;
  }
  state.fieldTarget = "bot";
  state.fieldKind = kind;
  $("field-dialog-title").textContent = meta.dialog;
  $("field-label-text").textContent = meta.label;
  const input = $("field-input");
  const textarea = $("field-textarea");
  input.hidden = meta.multiline;
  textarea.hidden = !meta.multiline;
  input.maxLength = meta.maxlength;
  textarea.maxLength = meta.maxlength;
  input.placeholder = meta.placeholder;
  const value = bot[kind] || "";
  input.value = meta.multiline ? "" : value;
  textarea.value = meta.multiline ? value : "";
  $("field-link-tools").hidden = true;
  $("field-check-result").textContent = "";
  $("field-check-result").className = "muted small-text";
  $("field-hint").textContent = meta.hint;
  $("field-save").disabled = false;
  $("field-dialog").showModal();
  window.setTimeout(() => (meta.multiline ? textarea : input).focus(), 50);
}

async function checkFieldLink() {
  const channel = state.currentChannel;
  const value = $("field-input").value.trim();
  const result = $("field-check-result");
  if (!channel || !value) {
    toast("请先输入公开链接", "error");
    return;
  }
  const button = $("field-check-link");
  setBusyButton(button, true, "检查中…");
  result.textContent = "";
  result.className = "muted small-text";
  try {
    const data = await api(`/api/channels/${channel.id}/check_username`, {
      method: "POST",
      headers: JSON_HEADERS,
      body: JSON.stringify({ username: value }),
    });
    if (data.current) {
      result.textContent = "这是频道当前的公开链接";
      result.className = "muted small-text";
    } else if (data.available) {
      result.textContent = `@${data.username} 可用`;
      result.className = "ok-text small-text";
    } else {
      result.textContent = `@${data.username} 已被占用`;
      result.className = "danger-text small-text";
    }
  } catch (error) {
    result.textContent = error.message;
    result.className = "danger-text small-text";
  } finally {
    setBusyButton(button, false);
  }
}

function openLinkCheck() {
  if (!canEditChannel()) {
    toast("当前频道没有可用的所有者账号，无法检查", "error");
    return;
  }
  openFieldDialog("username");
  void checkFieldLink();
}

function setAvatarPreview(src) {
  const image = $("avatar-preview");
  const placeholder = $("avatar-preview-placeholder");
  image.onload = () => {
    image.hidden = false;
    placeholder.hidden = true;
  };
  image.onerror = () => {
    image.hidden = true;
    image.removeAttribute("src");
    placeholder.hidden = false;
  };
  if (src) {
    image.src = src;
    image.hidden = false;
    placeholder.hidden = true;
  } else {
    image.removeAttribute("src");
    image.hidden = true;
    placeholder.hidden = false;
  }
}

function openAvatarDialog() {
  const channel = state.currentChannel;
  if (!channel || !canEditChannel()) {
    toast("当前频道没有可用的所有者账号，无法修改", "error");
    return;
  }
  state.avatarTarget = "channel";
  state.avatarObjectUrl = null;
  state.avatarFile = null;
  $("avatar-dialog-title").textContent = "频道头像";
  $("avatar-hint").textContent =
    "JPEG / PNG / WebP，≤10 MB。选择后先预览，点击“保存头像”才会上传。";
  $("avatar-file").accept = "image/jpeg,image/png,image/webp";
  $("avatar-file").value = "";
  $("avatar-result").hidden = true;
  const detailImage = $("detail-avatar");
  const preview =
    !detailImage.hidden && detailImage.src
      ? detailImage.src
      : state.detailPhotoUrl;
  setAvatarPreview(preview);
  $("avatar-dialog").showModal();
}

function openBotAvatarDialog() {
  const bot = state.currentBot;
  if (!bot) return;
  if (bot.transferred) {
    toast("该机器人已经转让，不能再修改", "error");
    return;
  }
  state.avatarTarget = "bot";
  state.avatarObjectUrl = null;
  state.avatarFile = null;
  $("avatar-dialog-title").textContent = "机器人头像";
  $("avatar-hint").textContent =
    "必须是 JPG，≤10 MB，建议 512×512 正方形。选择后先预览，保存后才会更新。";
  $("avatar-file").accept = "image/jpeg";
  $("avatar-file").value = "";
  $("avatar-result").hidden = true;
  setAvatarPreview(botAvatarFallback());
  $("avatar-dialog").showModal();
}

function closeAvatarDialog() {
  releaseAvatarObjectUrl();
  state.avatarFile = null;
  $("avatar-dialog").close();
}

function releaseAvatarObjectUrl() {
  if (state.avatarObjectUrl) {
    URL.revokeObjectURL(state.avatarObjectUrl);
    state.avatarObjectUrl = null;
  }
}

function avatarFallbackPreview() {
  if (state.avatarTarget === "bot") return botAvatarFallback();
  const detailImage = $("detail-avatar");
  return !detailImage.hidden && detailImage.src
    ? detailImage.src
    : state.detailPhotoUrl;
}

function handleAvatarFile() {
  if (state.avatarObjectUrl) {
    URL.revokeObjectURL(state.avatarObjectUrl);
    state.avatarObjectUrl = null;
  }
  const file = $("avatar-file").files[0];
  state.avatarFile = file || null;
  if (!file) {
    setAvatarPreview(avatarFallbackPreview());
    return;
  }
  const isBot = state.avatarTarget === "bot";
  const allowed = isBot
    ? ["image/jpeg"]
    : ["image/jpeg", "image/png", "image/webp"];
  if (file.type && !allowed.includes(file.type)) {
    toast(isBot ? "机器人头像必须是 JPG" : "仅支持 JPEG / PNG / WebP", "error");
    $("avatar-file").value = "";
    state.avatarFile = null;
    setAvatarPreview(avatarFallbackPreview());
    return;
  }
  if (file.size > 10 * 1024 * 1024) {
    toast(
      isBot ? "机器人头像不能超过 10 MB" : "头像不能超过 10 MB",
      "error"
    );
    $("avatar-file").value = "";
    state.avatarFile = null;
    setAvatarPreview(avatarFallbackPreview());
    return;
  }
  state.avatarObjectUrl = URL.createObjectURL(file);
  setAvatarPreview(state.avatarObjectUrl);
}

async function saveAvatar() {
  const file = state.avatarFile || $("avatar-file").files[0];
  if (!file) {
    toast("请选择图片", "error");
    return;
  }
  const target = state.avatarTarget;
  const owner = target === "bot" ? state.currentBot : state.currentChannel;
  if (!owner) return;
  const button = $("avatar-save");
  setBusyButton(button, true, "上传中…");
  const payload = new FormData();
  payload.append("photo", file);
  try {
    if (target === "bot") {
      const data = await api(`/api/bots/${owner.id}/edit`, {
        method: "POST",
        body: payload,
      });
      state.currentBot = data.bot;
      toast("机器人头像已更新");
      closeAvatarDialog();
      renderBotDetail();
      // The uploaded bytes were persisted locally, so the avatar can be
      // reloaded even when the owner account is offline.
      loadBotPhoto(data.bot);
      await loadBots(true);
    } else {
      await api(`/api/channels/${owner.id}/edit`, {
        method: "POST",
        body: payload,
      });
      toast("头像已更新");
      closeAvatarDialog();
      await loadChannels(true);
      await refreshCurrentDetail();
    }
  } catch (error) {
    showResult($("avatar-result"), error.message, true);
  } finally {
    setBusyButton(button, false);
  }
}

function openTransferDialog() {
  const channel = state.currentChannel;
  if (!channel || !canEditChannel()) {
    toast("当前频道没有可用的所有者账号，无法转让", "error");
    return;
  }
  $("transfer-target").value = "";
  $("transfer-password").value = "";
  $("transfer-confirm").checked = false;
  $("transfer-result").hidden = true;
  const passwordInput = $("transfer-password");
  passwordInput.required = Boolean(channel.owner_has_2fa);
  passwordInput.placeholder = channel.owner_has_2fa
    ? "该账号已开启 2FA，必须填写"
    : "未开启 2FA 可留空";
  $("transfer-dialog").showModal();
}

function closeTransferDialog() {
  $("transfer-dialog").close();
}

$("detail-name-edit").addEventListener("click", () => openFieldDialog("title"));
$("detail-about-edit").addEventListener("click", () => openFieldDialog("about"));
$("detail-link-edit").addEventListener("click", () => openFieldDialog("username"));
$("detail-link-check").addEventListener("click", openLinkCheck);
$("detail-avatar-edit").addEventListener("click", openAvatarDialog);
$("detail-avatar-row-edit").addEventListener("click", openAvatarDialog);
$("detail-transfer-open").addEventListener("click", openTransferDialog);

$("field-dialog-close").addEventListener("click", closeFieldDialog);
$("field-cancel").addEventListener("click", closeFieldDialog);
$("field-check-link").addEventListener("click", () => void checkFieldLink());
$("field-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const target = state.fieldTarget;
  const meta = target === "bot" ? BOT_FIELD_META[state.fieldKind] : FIELD_META[state.fieldKind];
  const owner = target === "bot" ? state.currentBot : state.currentChannel;
  if (!owner || !meta) return;
  const input = meta.multiline ? $("field-textarea") : $("field-input");
  const value = input.value.trim();
  const allowEmpty = target === "bot" && state.fieldKind !== "name";
  if (!value && !allowEmpty) {
    toast(`${meta.label}不能为空`, "error");
    return;
  }
  const payload = new FormData();
  payload.append(state.fieldKind, value);
  const form = event.currentTarget;
  withBusy(form, true);
  try {
    if (target === "bot") {
      const data = await api(`/api/bots/${owner.id}/edit`, {
        method: "POST",
        body: payload,
      });
      state.currentBot = data.bot;
      toast(`${meta.label}已更新`);
      closeFieldDialog();
      renderBotDetail();
      await loadBots(true);
    } else {
      await api(`/api/channels/${owner.id}/edit`, {
        method: "POST",
        body: payload,
      });
      toast(`${meta.label}已更新`);
      closeFieldDialog();
      await loadChannels(true);
      await refreshCurrentDetail();
    }
  } catch (error) {
    if (error.status !== 401) toast(error.message, "error");
  } finally {
    withBusy(form, false);
  }
});

$("avatar-dialog-close").addEventListener("click", closeAvatarDialog);
$("avatar-cancel").addEventListener("click", closeAvatarDialog);
$("avatar-dialog").addEventListener("close", () => {
  releaseAvatarObjectUrl();
  state.avatarFile = null;
});
$("avatar-file").addEventListener("change", handleAvatarFile);
$("avatar-save").addEventListener("click", () => void saveAvatar());

$("transfer-dialog-close").addEventListener("click", closeTransferDialog);
$("transfer-cancel").addEventListener("click", closeTransferDialog);

$("transfer-form").addEventListener("submit", submitTransfer);

$("posts-close").addEventListener("click", () => $("posts-dialog").close());
$("posts-refresh").addEventListener("click", () => {
  if (state.postsChannelId) void loadChannelPosts(state.postsChannelId);
});
$("posts-dialog").addEventListener("close", () => {
  state.postsRequestSeq += 1;
  state.postsChannelId = null;
  setBusyButton($("posts-refresh"), false);
});

$("post-traffic-close").addEventListener("click", () => {
  $("post-traffic-dialog").close();
});
$("post-traffic-cancel").addEventListener("click", () => {
  $("post-traffic-dialog").close();
});
$("post-traffic-dialog").addEventListener("close", () => {
  state.postTrafficPost = null;
  state.postTrafficChannelId = null;
  setBusyButton($("post-traffic-submit"), false);
  const result = $("post-traffic-result");
  result.hidden = true;
  result.textContent = "";
  result.classList.remove("error");
});
$("post-traffic-service").addEventListener(
  "change",
  updatePostTrafficMinHint
);
$("post-traffic-form").addEventListener("submit", submitPostTrafficOrder);

// ---- managed bots -------------------------------------------------------

function botAvatarFallback() {
  const image = $("bot-detail-avatar");
  if (image && !image.hidden && image.getAttribute("src")) {
    return image.src;
  }
  return state.botPhotoUrl;
}

function releaseBotObjectUrl() {
  if (state.botPhotoUrl && state.botPhotoUrl.startsWith("blob:")) {
    URL.revokeObjectURL(state.botPhotoUrl);
  }
  state.botPhotoUrl = null;
}

function releaseBotDescriptionObjectUrl() {
  if (
    state.botDescriptionPhotoUrl &&
    state.botDescriptionPhotoUrl.startsWith("blob:")
  ) {
    URL.revokeObjectURL(state.botDescriptionPhotoUrl);
  }
  state.botDescriptionPhotoUrl = null;
}

function releaseBotPictureObjectUrl() {
  if (
    state.botPictureObjectUrl &&
    state.botPictureObjectUrl.startsWith("blob:")
  ) {
    URL.revokeObjectURL(state.botPictureObjectUrl);
  }
  state.botPictureObjectUrl = null;
}

function botMetaText(bot) {
  const parts = [];
  if (bot.username) parts.push(`@${bot.username}`);
  if (bot.bot_id) parts.push(`Bot ID ${bot.bot_id}`);
  parts.push(`所有者 ${bot.owner_session}`);
  return parts.join(" · ");
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    toast("已复制到剪贴板");
  } catch (error) {
    window.prompt("复制下面的 token", text);
  }
}

async function loadBots(silent = false) {
  try {
    const [data] = await Promise.all([
      api("/api/bots"),
      fetchCloneData().catch(() => null),
    ]);
    state.bots = data.bots || [];
    renderBots();
  } catch (error) {
    if (!silent) toast(error.message, "error");
  }
}

async function refreshBotItem(bot, button) {
  setIconBusy(button, true);
  try {
    const data = await api(`/api/bots/${bot.id}/refresh`, {
      method: "POST",
    });
    const updated = data.bot;
    const index = state.bots.findIndex((item) => item.id === updated.id);
    if (index >= 0) {
      state.bots[index] = { ...state.bots[index], ...updated };
    }
    if (state.currentBot && state.currentBot.id === updated.id) {
      state.currentBot = { ...state.currentBot, ...updated };
      renderBotDetail();
      loadBotPhoto(state.currentBot);
      loadBotDescriptionPicture(state.currentBot);
    }
    renderBots();
    const warnings = data.warnings || [];
    toast(
      warnings.length
        ? `机器人资料已刷新，${warnings.length} 项警告`
        : "机器人资料已刷新"
    );
  } catch (error) {
    toast(error.message, "error");
  } finally {
    setIconBusy(button, false);
  }
}

function renderBotAccountFilter() {
  const select = $("bot-account-filter");
  const previous = state.botAccountFilter || select.value;
  select.replaceChildren();
  const all = new Option("全部账号", "");
  select.append(all);
  for (const account of state.accounts) {
    const label = account.display_name || account.session_name;
    select.append(
      new Option(`${label}（${statusLabel(account.status)}）`, account.session_name)
    );
  }
  if (
    previous &&
    !state.accounts.some((account) => account.session_name === previous)
  ) {
    state.botAccountFilter = "";
    select.value = "";
  } else {
    select.value = previous || "";
    state.botAccountFilter = select.value;
  }
}

function renderBots() {
  const container = $("bots-list");
  const empty = $("bots-empty");
  container.replaceChildren();
  renderBotAccountFilter();
  const authorized = state.accounts.filter(
    (account) => account.status === "authorized"
  ).length;
  const bots = state.botAccountFilter
    ? state.bots.filter(
        (bot) => bot.owner_session === state.botAccountFilter
      )
    : state.bots;
  if (!bots.length) {
    empty.hidden = false;
    empty.textContent = state.botAccountFilter
      ? "该账号下还没有机器人。"
      : authorized
        ? "还没有机器人。点击“创建机器人”通过 BotFather 创建。"
        : "还没有机器人。创建前需要先在“账号”里登录并连接一个账号。";
    return;
  }
  empty.hidden = true;
  for (const bot of bots) {
    container.append(renderBotCard(bot));
  }
}

function renderBotCard(bot) {
  const card = document.createElement("div");
  card.className = "bot-card";

  const placeholder = document.createElement("div");
  placeholder.className = "bot-card-avatar bot-card-avatar-placeholder";
  placeholder.innerHTML =
    '<svg class="ui-icon" aria-hidden="true"><use href="#icon-bots"></use></svg>';
  const showAvatar =
    !bot.transferred &&
    (bot.avatar_available === true ||
      (bot.avatar_available == null && bot.owner_connected));
  if (showAvatar) {
    const image = document.createElement("img");
    image.className = "bot-card-avatar";
    image.alt = `${bot.name} 头像`;
    image.loading = "lazy";
    image.src = `/api/bots/${bot.id}/photo?t=${Date.now()}`;
    image.onerror = () => image.replaceWith(placeholder);
    card.append(image);
  } else {
    card.append(placeholder);
  }

  const body = document.createElement("div");
  body.className = "bot-card-body";
  const name = document.createElement("span");
  name.className = "bot-card-name";
  name.textContent = bot.name || "未命名机器人";
  const meta = document.createElement("span");
  meta.className = "bot-card-meta";
  const suffix = bot.transferred
    ? " · 已转让"
    : bot.owner_connected
      ? ""
      : " · 所有者未连接";
  meta.textContent = `@${bot.username}${suffix}`;
  body.append(name, meta);

  const actions = document.createElement("div");
  actions.className = "bot-card-actions";
  const button = document.createElement("button");
  button.type = "button";
  button.className = "tg-edit-btn";
  button.textContent = bot.transferred ? "查看" : "管理";
  button.addEventListener("click", () => void showBotDetail(bot.id));
  actions.append(button);

  const cloned = state.botClones[bot.username];
  const cloneButton = document.createElement("button");
  cloneButton.type = "button";
  cloneButton.className = "ghost";
  cloneButton.textContent = bot.transferred
    ? "已转让"
    : cloned
      ? "已克隆"
      : "克隆";
  cloneButton.disabled = Boolean(bot.transferred || cloned);
  if (cloned) cloneButton.title = "一个机器人只能克隆一次";
  if (!bot.transferred && !cloned) {
    cloneButton.addEventListener("click", () => void openCloneFromBot(bot));
  }
  actions.append(cloneButton);

  const refreshButton = makeIconButton("icon-refresh", "刷新该机器人资料");
  refreshButton.disabled = Boolean(bot.transferred);
  if (!bot.transferred) {
    refreshButton.addEventListener("click", () => {
      void refreshBotItem(bot, refreshButton);
    });
  }
  const trafficButton = document.createElement("button");
  trafficButton.type = "button";
  trafficButton.className = "ghost";
  trafficButton.textContent = "引流";
  trafficButton.title = "查看该机器人的引流记录";
  trafficButton.addEventListener("click", () => {
    openTrafficTargetDialog({
      kind: "bot",
      id: bot.id,
      title: bot.name || `@${bot.username}`,
      username: bot.username || "",
      meta: bot.bot_id ? `Bot ID ${bot.bot_id}` : "",
    });
  });
  actions.append(trafficButton, refreshButton);
  card.append(body, actions);
  return card;
}

function renderBotOwnerOptions() {
  const select = $("bot-owner-session");
  const previous = select.value;
  select.replaceChildren();
  const authorized = state.accounts.filter(
    (account) => account.status === "authorized"
  );
  if (!authorized.length) {
    const option = document.createElement("option");
    option.value = "";
    option.textContent = "没有已连接账号，请先登录账号";
    select.append(option);
    return;
  }
  for (const account of authorized) {
    const option = document.createElement("option");
    option.value = account.session_name;
    option.textContent = `${displayName(account)} (@${account.session_name})`;
    select.append(option);
  }
  if (authorized.some((account) => account.session_name === previous)) {
    select.value = previous;
  }
}

async function openBotCreate() {
  try {
    await loadAccounts();
  } catch (error) {
    // Keep the form usable with the account list we already have.
  }
  renderBotOwnerOptions();
  $("bot-create-result").hidden = true;
  $("bot-create-result").replaceChildren();
  $("bot-create-panel").hidden = false;
  $("bot-create-name").focus();
}

function closeBotCreate() {
  $("bot-create-panel").hidden = true;
  $("bot-create-result").hidden = true;
  $("bot-create-result").replaceChildren();
}

function showCreateTokenResult(data) {
  const result = $("bot-create-result");
  result.hidden = false;
  result.classList.remove("error");
  result.replaceChildren();

  const message = document.createElement("p");
  message.textContent =
    data.warning ||
    `机器人 @${data.username} 已创建成功。token 是敏感凭据，请妥善保存。`;
  if (data.warning) message.className = "danger-text";
  result.append(message);

  if (!data.token) return;
  const token = document.createElement("code");
  token.className = "bot-token-result";
  token.textContent = data.token;
  result.append(token);

  const row = document.createElement("div");
  row.className = "row wrap";
  const copy = document.createElement("button");
  copy.type = "button";
  copy.className = "ghost";
  copy.textContent = "复制 token";
  copy.addEventListener("click", () => void copyText(data.token));
  const manage = document.createElement("button");
  manage.type = "button";
  manage.className = "ghost";
  manage.textContent = "管理该机器人";
  manage.addEventListener("click", () => {
    closeBotCreate();
    void showBotDetail(data.id);
  });
  row.append(copy, manage);
  result.append(row);
}

async function showBotDetail(botId) {
  state.currentBot = null;
  state.botToken = null;
  releaseBotObjectUrl();
  releaseBotDescriptionObjectUrl();
  releaseBotPictureObjectUrl();
  showView("bot-detail");
  $("bot-detail-name").textContent = "加载中…";
  $("bot-detail-meta").textContent = "";
  $("bot-detail-badge").hidden = true;
  $("bot-detail-warning").hidden = true;
  try {
    const bot = await api(`/api/bots/${botId}`);
    state.currentBot = bot;
    renderBotDetail();
    loadBotPhoto(bot);
    loadBotDescriptionPicture(bot);
  } catch (error) {
    toast(error.message, "error");
    showView("bots");
  }
}

function renderBotDetail() {
  const bot = state.currentBot;
  if (!bot) return;
  $("bot-detail-name").textContent = bot.name || "未命名机器人";
  $("bot-detail-meta").textContent = botMetaText(bot);
  $("bot-name-value").textContent = bot.name || "—";
  $("bot-description-value").textContent = bot.description || "未设置";
  $("bot-about-value").textContent = bot.short_description || "未设置";

  const badge = $("bot-detail-badge");
  badge.hidden = false;
  if (bot.transferred) {
    badge.textContent = "已转让";
    badge.className = "badge danger";
  } else if (bot.owner_connected) {
    badge.textContent = "所有者已连接";
    badge.className = "badge ok";
  } else {
    badge.textContent = "所有者未连接";
    badge.className = "badge warn";
  }

  const locked = Boolean(bot.transferred);
  for (const id of [
    "bot-name-edit",
    "bot-description-edit",
    "bot-about-edit",
    "bot-photo-edit",
    "bot-avatar-edit",
    "bot-picture-edit",
    "bot-token-reveal",
    "bot-token-copy",
    "bot-token-regenerate",
    "bot-transfer-open",
  ]) {
    $(id).disabled = locked;
  }
  $("bot-picture-edit").disabled = locked || !bot.owner_connected;

  $("bot-token-value").textContent = bot.transferred
    ? "已转让，旧 token 不再显示"
    : state.botToken || "••••••••••••••••";

  const warnings = [];
  if (bot.transferred) {
    warnings.push("该机器人已经转让，工具不再修改资料或读取头像/落地页图。");
  } else {
    if (!bot.owner_connected) {
      warnings.push(
        "所有者账号当前未连接：无法读取或修改落地页图，也无法通过 BotFather 重新生成 token 或转让；机器人头像等 Bot API 资料修改仍可用。"
      );
    }
    if (bot.owner_has_2fa === false) {
      warnings.push("所有者账号未开启两步验证，无法转让机器人。");
    }
  }
  $("bot-detail-warning").hidden = !warnings.length;
  $("bot-detail-warning").textContent = warnings.join(" ");
}

function loadBotPhoto(bot) {
  const image = $("bot-detail-avatar");
  const placeholder = $("bot-detail-avatar-placeholder");
  releaseBotObjectUrl();
  image.onload = () => {
    image.hidden = false;
    placeholder.hidden = true;
  };
  image.onerror = () => {
    image.hidden = true;
    image.removeAttribute("src");
    placeholder.hidden = false;
    state.botPhotoUrl = null;
  };
  const unavailable =
    !bot ||
    bot.transferred ||
    bot.avatar_available === false ||
    (bot.avatar_available == null && !bot.owner_connected);
  if (unavailable) {
    image.removeAttribute("src");
    image.hidden = true;
    placeholder.hidden = false;
    return;
  }
  const url = `/api/bots/${bot.id}/photo?t=${Date.now()}`;
  state.botPhotoUrl = url;
  image.src = url;
  image.hidden = false;
  placeholder.hidden = true;
}

function loadBotDescriptionPicture(bot) {
  const image = $("bot-description-image");
  const placeholder = $("bot-description-placeholder");
  releaseBotDescriptionObjectUrl();
  image.onload = () => {
    image.hidden = false;
    placeholder.hidden = true;
  };
  image.onerror = () => {
    image.hidden = true;
    image.removeAttribute("src");
    placeholder.hidden = false;
    state.botDescriptionPhotoUrl = null;
  };
  const unavailable =
    !bot ||
    bot.transferred ||
    bot.description_picture_available === false ||
    (bot.description_picture_available == null && !bot.owner_connected);
  if (unavailable) {
    image.removeAttribute("src");
    image.hidden = true;
    placeholder.hidden = false;
    return;
  }
  const url = `/api/bots/${bot.id}/description_photo?t=${Date.now()}`;
  state.botDescriptionPhotoUrl = url;
  image.src = url;
  image.hidden = false;
  placeholder.hidden = true;
}

async function revealBotToken() {
  const bot = state.currentBot;
  if (!bot || bot.transferred) return;
  const button = $("bot-token-reveal");
  setBusyButton(button, true, "读取中…");
  try {
    const data = await api(`/api/bots/${bot.id}/token`);
    state.botToken = data.token;
    $("bot-token-value").textContent = data.token;
  } catch (error) {
    toast(error.message, "error");
  } finally {
    setBusyButton(button, false);
  }
}

async function copyBotToken() {
  const bot = state.currentBot;
  if (!bot || bot.transferred) return;
  const button = $("bot-token-copy");
  setBusyButton(button, true, "读取中…");
  try {
    let token = state.botToken;
    if (!token) {
      const data = await api(`/api/bots/${bot.id}/token`);
      token = data.token;
      state.botToken = token;
      $("bot-token-value").textContent = token;
    }
    await copyText(token);
  } catch (error) {
    toast(error.message, "error");
  } finally {
    setBusyButton(button, false);
  }
}

async function regenerateBotToken() {
  const bot = state.currentBot;
  if (!bot || bot.transferred) return;
  if (
    !window.confirm(
      "重新生成 token 会让旧 token 立即失效；使用旧 token 的程序会停止工作。继续吗？"
    )
  ) {
    return;
  }
  const button = $("bot-token-regenerate");
  setBusyButton(button, true, "生成中…");
  try {
    const data = await api(`/api/bots/${bot.id}/regenerate_token`, {
      method: "POST",
    });
    state.currentBot = data.bot;
    state.botToken = data.token;
    renderBotDetail();
    await loadBots(true);
    $("bot-token-value").textContent = data.token;
    toast("新 token 已生成，旧 token 已失效");
  } catch (error) {
    toast(error.message, "error");
  } finally {
    setBusyButton(button, false);
  }
}

function setBotPicturePreview(src) {
  const image = $("bot-picture-preview");
  const placeholder = $("bot-picture-placeholder");
  image.onload = () => {
    image.hidden = false;
    placeholder.hidden = true;
  };
  image.onerror = () => {
    image.hidden = true;
    image.removeAttribute("src");
    placeholder.hidden = false;
  };
  if (src) {
    image.src = src;
    image.hidden = false;
    placeholder.hidden = true;
  } else {
    image.removeAttribute("src");
    image.hidden = true;
    placeholder.hidden = false;
  }
}

function cropDescriptionPicture(file) {
  return new Promise((resolve, reject) => {
    const objectUrl = URL.createObjectURL(file);
    const image = new Image();
    image.onload = () => {
      URL.revokeObjectURL(objectUrl);
      const sourceWidth = image.naturalWidth || image.width;
      const sourceHeight = image.naturalHeight || image.height;
      if (!sourceWidth || !sourceHeight) {
        reject(new Error("无法读取图片尺寸"));
        return;
      }
      if (sourceWidth < 640 || sourceHeight < 360) {
        toast("原图小于 640×360，会自动放大，可能变模糊", "warn");
      }
      const targetWidth = 640;
      const targetHeight = 360;
      const sourceRatio = sourceWidth / sourceHeight;
      const targetRatio = targetWidth / targetHeight;
      let sx = 0;
      let sy = 0;
      let sw = sourceWidth;
      let sh = sourceHeight;
      if (sourceRatio > targetRatio) {
        sw = Math.round(sourceHeight * targetRatio);
        sx = Math.round((sourceWidth - sw) / 2);
      } else {
        sh = Math.round(sourceWidth / targetRatio);
        sy = Math.round((sourceHeight - sh) / 2);
      }
      const canvas = document.createElement("canvas");
      canvas.width = targetWidth;
      canvas.height = targetHeight;
      const context = canvas.getContext("2d");
      if (!context) {
        reject(new Error("当前浏览器不支持图片裁剪"));
        return;
      }
      context.fillStyle = "#ffffff";
      context.fillRect(0, 0, targetWidth, targetHeight);
      context.drawImage(image, sx, sy, sw, sh, 0, 0, targetWidth, targetHeight);
      canvas.toBlob(
        (blob) => {
          if (!blob) {
            reject(new Error("生成 640×360 图片失败"));
            return;
          }
          resolve(
            new File([blob], "bot-description.jpg", { type: "image/jpeg" })
          );
        },
        "image/jpeg",
        0.92
      );
    };
    image.onerror = () => {
      URL.revokeObjectURL(objectUrl);
      reject(new Error("无法读取这张图片"));
    };
    image.src = objectUrl;
  });
}

function openBotPictureDialog() {
  const bot = state.currentBot;
  if (!bot) return;
  if (bot.transferred) {
    toast("该机器人已经转让，不能再修改落地页图", "error");
    return;
  }
  if (!bot.owner_connected) {
    toast("所有者账号未连接，无法通过 BotFather 修改落地页图", "error");
    return;
  }
  state.botPictureFile = null;
  releaseBotPictureObjectUrl();
  $("bot-picture-file").value = "";
  $("bot-picture-result").hidden = true;
  const detailImage = $("bot-description-image");
  const preview =
    !detailImage.hidden && detailImage.getAttribute("src")
      ? detailImage.src
      : state.botDescriptionPhotoUrl;
  setBotPicturePreview(preview);
  $("bot-picture-dialog").showModal();
}

function closeBotPictureDialog() {
  releaseBotPictureObjectUrl();
  state.botPictureFile = null;
  $("bot-picture-file").value = "";
  $("bot-picture-dialog").close();
}

async function handleBotPictureFile() {
  const input = $("bot-picture-file");
  const file = input.files[0];
  releaseBotPictureObjectUrl();
  if (!file) {
    state.botPictureFile = null;
    const detailImage = $("bot-description-image");
    setBotPicturePreview(
      !detailImage.hidden && detailImage.getAttribute("src")
        ? detailImage.src
        : state.botDescriptionPhotoUrl
    );
    return;
  }
  if (!file.type.startsWith("image/")) {
    toast("请选择图片文件", "error");
    input.value = "";
    return;
  }
  if (file.size > 10 * 1024 * 1024) {
    toast("落地页图原图不能超过 10 MB", "error");
    input.value = "";
    return;
  }
  const save = $("bot-picture-save");
  input.disabled = true;
  save.disabled = true;
  try {
    const cropped = await cropDescriptionPicture(file);
    state.botPictureFile = cropped;
    state.botPictureObjectUrl = URL.createObjectURL(cropped);
    setBotPicturePreview(state.botPictureObjectUrl);
  } catch (error) {
    toast(error.message, "error");
    input.value = "";
    state.botPictureFile = null;
    setBotPicturePreview(state.botDescriptionPhotoUrl);
  } finally {
    input.disabled = false;
    save.disabled = false;
  }
}

async function saveBotPicture() {
  const bot = state.currentBot;
  const file = state.botPictureFile;
  if (!bot || !file) {
    toast("请选择落地页图图片", "error");
    return;
  }
  const button = $("bot-picture-save");
  setBusyButton(button, true, "上传中…");
  try {
    const payload = new FormData();
    payload.append("photo", file);
    const data = await api(`/api/bots/${bot.id}/description_photo`, {
      method: "POST",
      body: payload,
    });
    state.currentBot = data.bot;
    toast("落地页图已更新");
    closeBotPictureDialog();
    renderBotDetail();
    loadBotDescriptionPicture(data.bot);
    await loadBots(true);
  } catch (error) {
    showResult($("bot-picture-result"), error.message, true);
  } finally {
    setBusyButton(button, false);
  }
}

async function clearBotPicture() {
  const bot = state.currentBot;
  if (!bot) return;
  if (!window.confirm("确定移除当前机器人的落地页图？")) return;
  const button = $("bot-picture-clear");
  setBusyButton(button, true, "移除中…");
  try {
    const data = await api(
      `/api/bots/${bot.id}/description_photo/clear`,
      { method: "POST" }
    );
    state.currentBot = data.bot;
    toast("落地页图已移除");
    closeBotPictureDialog();
    renderBotDetail();
    releaseBotDescriptionObjectUrl();
    const image = $("bot-description-image");
    image.removeAttribute("src");
    image.hidden = true;
    $("bot-description-placeholder").hidden = false;
    await loadBots(true);
  } catch (error) {
    showResult($("bot-picture-result"), error.message, true);
  } finally {
    setBusyButton(button, false);
  }
}

function openBotTransferDialog() {
  const bot = state.currentBot;
  if (!bot) return;
  if (bot.transferred) {
    toast("该机器人已经转让", "error");
    return;
  }
  if (bot.owner_has_2fa === false) {
    toast("所有者账号未开启两步验证，无法转让；请先在 Telegram 开启 2FA", "error");
    return;
  }
  $("bot-transfer-target").value = "";
  $("bot-transfer-password").value = "";
  $("bot-transfer-confirm").checked = false;
  $("bot-transfer-result").hidden = true;
  $("bot-transfer-dialog").showModal();
}

function closeBotTransferDialog() {
  $("bot-transfer-dialog").close();
}

async function submitBotTransfer(event) {
  event.preventDefault();
  const bot = state.currentBot;
  if (!bot) return;
  const form = event.currentTarget;
  const target = $("bot-transfer-target").value.trim();
  const password = $("bot-transfer-password").value;
  if (!target) {
    toast("请输入目标 @username", "error");
    return;
  }
  if (!password) {
    toast("请输入所有者账号的两步验证密码", "error");
    return;
  }
  if (!$("bot-transfer-confirm").checked) {
    toast("请先勾选不可撤销确认", "error");
    return;
  }
  if (
    !window.confirm(
      `确认把机器人「${bot.name}」(@${bot.username}) 转让给 ${target}？此操作不可撤销。`
    )
  ) {
    return;
  }
  withBusy(form, true);
  try {
    const data = await api(`/api/bots/${bot.id}/transfer`, {
      method: "POST",
      headers: JSON_HEADERS,
      body: JSON.stringify({ target, password }),
    });
    state.currentBot = data.bot;
    state.botToken = null;
    renderBotDetail();
    loadBotPhoto(data.bot);
    await loadBots(true);
    showResult($("bot-transfer-result"), data.message, false);
    toast("机器人已转让");
    $("bot-transfer-password").value = "";
    $("bot-transfer-confirm").checked = false;
  } catch (error) {
    $("bot-transfer-password").value = "";
    showResult($("bot-transfer-result"), error.message, true);
    toast(error.message, "error");
  } finally {
    withBusy(form, false);
  }
}

$("bots-refresh").addEventListener("click", () => void loadBots());
$("bot-account-filter").addEventListener("change", (event) => {
  state.botAccountFilter = event.currentTarget.value;
  renderBots();
});
$("bot-create-open").addEventListener("click", openBotCreate);
$("bot-create-close").addEventListener("click", closeBotCreate);
$("bot-create-cancel").addEventListener("click", closeBotCreate);
$("bot-detail-back").addEventListener("click", () => {
  state.currentBot = null;
  state.botToken = null;
  releaseBotObjectUrl();
  releaseBotDescriptionObjectUrl();
  releaseBotPictureObjectUrl();
  showView("bots");
});
$("bot-name-edit").addEventListener("click", () => openBotFieldDialog("name"));
$("bot-description-edit").addEventListener("click", () =>
  openBotFieldDialog("description")
);
$("bot-about-edit").addEventListener("click", () =>
  openBotFieldDialog("short_description")
);
$("bot-photo-edit").addEventListener("click", openBotAvatarDialog);
$("bot-avatar-edit").addEventListener("click", openBotAvatarDialog);
$("bot-picture-edit").addEventListener("click", openBotPictureDialog);
$("bot-picture-dialog-close").addEventListener("click", closeBotPictureDialog);
$("bot-picture-cancel").addEventListener("click", closeBotPictureDialog);
$("bot-picture-file").addEventListener("change", () => void handleBotPictureFile());
$("bot-picture-save").addEventListener("click", () => void saveBotPicture());
$("bot-picture-clear").addEventListener("click", () => void clearBotPicture());
$("bot-picture-dialog").addEventListener("close", () => {
  releaseBotPictureObjectUrl();
  state.botPictureFile = null;
  $("bot-picture-file").value = "";
});
$("bot-token-reveal").addEventListener("click", () => void revealBotToken());
$("bot-token-copy").addEventListener("click", () => void copyBotToken());
$("bot-token-regenerate").addEventListener("click", () => void regenerateBotToken());
$("bot-transfer-open").addEventListener("click", openBotTransferDialog);
$("bot-transfer-dialog-close").addEventListener("click", closeBotTransferDialog);
$("bot-transfer-cancel").addEventListener("click", closeBotTransferDialog);
$("bot-transfer-form").addEventListener("submit", submitBotTransfer);

$("bot-create-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const owner = $("bot-owner-session").value;
  const name = $("bot-create-name").value.trim();
  const username = $("bot-create-username").value.trim().replace(/^@/, "");
  const result = $("bot-create-result");
  if (!owner) {
    toast("请先登录并连接一个账号", "error");
    return;
  }
  if (!name) {
    toast("请输入机器人名称", "error");
    return;
  }
  if (!/^(?=.{5,32}$)[A-Za-z][A-Za-z0-9_]*bot$/i.test(username)) {
    toast("username 必须以字母开头、以 bot 结尾，只含字母/数字/下划线", "error");
    return;
  }
  result.hidden = false;
  result.classList.remove("error");
  result.textContent = "正在通过 BotFather 创建机器人，请稍候…";
  withBusy(form, true);
  try {
    const data = await api("/api/bots", {
      method: "POST",
      headers: JSON_HEADERS,
      body: JSON.stringify({
        owner_session: owner,
        name,
        username,
      }),
    });
    await loadBots(true);
    showCreateTokenResult(data);
    toast("机器人已创建");
    $("bot-create-form").reset();
    renderBotOwnerOptions();
  } catch (error) {
    result.hidden = false;
    result.classList.add("error");
    result.textContent = error.message;
    toast(error.message, "error");
  } finally {
    withBusy(form, false);
  }
});

// ---- Telegram Ads -------------------------------------------------------

function makeEl(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined && text !== null) element.textContent = String(text);
  return element;
}

function adsStatusClass(status) {
  if (status === "active") return "ok";
  if (status === "in_review" || status === "ready_for_review") return "warn";
  if (status === "declined") return "danger";
  return "muted";
}

function adsStatusCategory(ad) {
  if (ad.status === "declined") return "declined";
  if (["in_review", "ready_for_review", "creating"].includes(ad.status)) {
    return "review";
  }
  if (["completed", "deleted", "failed", "revoked"].includes(ad.status)) {
    return "ended";
  }
  if (ad.status === "active" && !ad.is_paused) {
    return Number(ad.remaining_budget || 0) <= 0.01 ? "paused" : "active";
  }
  if (
    ad.status === "active" ||
    ["paused", "on_hold", "stopped"].includes(ad.status)
  ) {
    return "paused";
  }
  return ad.status || "";
}

function adsDisplayStatus(ad) {
  if (ad.status === "active" && ad.is_paused) {
    return { label: "已暂停", className: "muted" };
  }
  return {
    label: ad.status_label || ad.status || "未知",
    className: adsStatusClass(ad.status),
  };
}

function adsContentLocked(ad) {
  return ["active", "paused", "on_hold", "stopped"].includes(ad.status);
}

function adsStatusBadge(ad) {
  const status = adsDisplayStatus(ad);
  return makeEl(
    "span",
    `status-badge ${status.className}`,
    status.label
  );
}

function fmtNumber(value) {
  return Number(value || 0).toLocaleString("zh-CN");
}

function fmtMoney(value, currency) {
  return `${Number(value || 0).toLocaleString("zh-CN", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })} ${currency || ""}`.trim();
}

function fmtMoneyMap(values) {
  const entries = Object.entries(values || {});
  if (!entries.length) return "—";
  return entries
    .map(([currency, value]) => fmtMoney(value, currency))
    .join(" + ");
}

function fmtUnixSeconds(value) {
  if (!value) return "—";
  const date = new Date(Number(value) * 1000);
  if (Number.isNaN(date.getTime())) return "—";
  return date.toLocaleString("zh-CN", { hour12: false });
}

function adsTokenName(token) {
  return token.label || token.account_title || `Token #${token.id}`;
}

function renderAdsEmpty(message) {
  state.adsDetailOpen = false;
  $("ads-dashboard").hidden = true;
  $("ads-table-card").hidden = true;
  $("ads-ad-panel").hidden = true;
  const empty = $("ads-empty");
  empty.hidden = false;
  empty.textContent = message;
}

function applyAdsTab() {
  const tab = state.adsTab || "list";
  for (const button of document.querySelectorAll(
    ".ads-tab[data-ads-tab]"
  )) {
    const active = button.dataset.adsTab === tab;
    button.classList.toggle("active", active);
    button.setAttribute("aria-selected", active ? "true" : "false");
  }
  $("ads-panel-list").hidden = tab !== "list";
  $("ads-panel-accounts").hidden = tab !== "accounts";
  $("ads-table-card").hidden = state.adsDetailOpen || tab !== "list";
}

function showAdsTab(tab) {
  state.adsTab = tab;
  applyAdsTab();
}

function closeAdDetailPanel() {
  state.adsDetailOpen = false;
  $("ads-ad-panel").hidden = true;
  $("ads-ad-edit-form").hidden = true;
  $("ads-ad-actions").hidden = false;
  $("ads-ad-detail").hidden = false;
  $("ads-ad-result").hidden = true;
  $("ads-ad-edit-result").hidden = true;
  if (state.adsOverview) {
    $("ads-dashboard").hidden = false;
    applyAdsTab();
  }
}

function showAdsError(message) {
  state.adsOverview = null;
  state.adsDetailOpen = false;
  $("ads-errors").replaceChildren();
  $("ads-errors").hidden = true;
  renderAdsEmpty(message);
  $("ads-service-note").hidden = false;
  $("ads-service-note").textContent = message;
}

async function loadAdsTokens(silent = false) {
  try {
    const data = await api("/api/ads/tokens");
    state.adsTokens = data.tokens || [];
    renderAdsTokens();
  } catch (error) {
    if (!silent) toast(error.message, "error");
  }
}

async function loadAds(refresh = false) {
  $("ads-service-note").hidden = true;
  const button = $("ads-refresh");
  setBusyButton(button, true, "刷新中…");
  const query = new URLSearchParams();
  if (refresh) query.set("refresh", "true");
  const selected = $("ads-account-filter").value;
  if (selected) query.set("accounts", selected);
  const suffix = query.toString() ? `?${query.toString()}` : "";
  try {
    const data = await api(`/api/ads/overview${suffix}`);
    state.adsOverview = data;
    state.adsAccountFilter = selected;
    if (!data.accounts.length) {
      renderAdsErrors(data.errors || []);
      renderAdsEmpty(
        data.errors.length
          ? "没有可用的投流账号；请到“账号”页检查 Ads API Token。"
          : "还没有投流账号。请到“账号”页添加 Telegram Ads API Token。"
      );
      return;
    }
    renderAdsDashboard();
  } catch (error) {
    showAdsError(error.message);
  } finally {
    setBusyButton(button, false);
  }
}

function renderAdsTokens() {
  const list = $("ads-token-list");
  list.replaceChildren();
  if (!state.adsTokens.length) {
    list.append(
      makeEl(
        "p",
        "muted",
        "还没有投流账号。点击“添加 API Token”后，可在这里统一管理。"
      )
    );
    accountTypeMeta();
    return;
  }
  for (const token of state.adsTokens) {
    const item = makeEl("div", "ads-token-item");
    const body = makeEl("div", "ads-token-body");
    body.append(makeEl("span", "ads-token-name", adsTokenName(token)));
    const metaParts = [];
    if (token.account_title) metaParts.push(token.account_title);
    if (token.account_id) metaParts.push(token.account_id);
    if (token.currency) metaParts.push(token.currency);
    if (token.last_checked_at) metaParts.push(`检查于 ${fmtTime(token.last_checked_at)}`);
    body.append(makeEl("span", "ads-token-meta", metaParts.join(" · ") || "等待首次检查"));
    if (token.last_error) {
      body.append(makeEl("span", "ads-token-meta ads-token-error", token.last_error));
    }
    const actions = makeEl("div", "ads-token-actions");
    const edit = makeEl("button", "ghost small", "修改");
    edit.type = "button";
    edit.addEventListener("click", () => openAdsTokenDialog(token));
    const remove = makeEl("button", "ghost small danger-text", "删除");
    remove.type = "button";
    remove.addEventListener("click", () => void deleteAdsToken(token));
    actions.append(edit, remove);
    item.append(body, actions);
    list.append(item);
  }
  accountTypeMeta();
}

async function deleteAdsToken(token) {
  if (!window.confirm(`删除投流账号「${adsTokenName(token)}」的 API token？`)) {
    return;
  }
  try {
    await api(`/api/ads/tokens/${token.id}`, { method: "DELETE" });
    state.adsOverview = null;
    state.viewLoaded.ads = false;
    toast("已删除投流账号");
    await loadAdsTokens();
  } catch (error) {
    toast(error.message, "error");
  }
}

function renderAdsAccountFilter(accounts) {
  const select = $("ads-account-filter");
  const previous = select.value || state.adsAccountFilter;
  select.replaceChildren();
  const all = makeEl("option", null, "全部账号");
  all.value = "";
  select.append(all);
  for (const account of accounts) {
    const shortId = account.account_id.slice(-6);
    const option = makeEl(
      "option",
      null,
      `${account.title} · ${account.currency || "—"} · ${shortId}`
    );
    option.value = account.account_id;
    select.append(option);
  }
  if (accounts.some((account) => account.account_id === previous)) {
    select.value = previous;
    state.adsAccountFilter = previous;
  } else {
    select.value = "";
    state.adsAccountFilter = "";
  }
}

function addMetric(container, label, value, sub) {
  const card = makeEl("div", "metric-card");
  card.append(makeEl("span", "metric-label", label));
  card.append(makeEl("span", "metric-value", value));
  if (sub) card.append(makeEl("span", "metric-sub", sub));
  container.append(card);
}

function renderAdsAccountTabFilters(accounts) {
  const select = $("ads-account-tab-filter");
  const previous = state.adsAccountTabFilter || select.value;
  select.replaceChildren();
  select.append(new Option("全部账号", ""));
  for (const account of accounts) {
    const shortId = account.account_id.slice(-6);
    select.append(
      new Option(
        `${account.title} · ${account.currency || "—"} · ${shortId}`,
        account.account_id
      )
    );
  }
  if (
    previous &&
    !accounts.some((account) => account.account_id === previous)
  ) {
    state.adsAccountTabFilter = "";
    select.value = "";
  } else {
    select.value = previous || "";
    state.adsAccountTabFilter = select.value;
  }
  $("ads-account-tab-status").value = state.adsAccountTabStatus || "";
}

function buildAdsAccountOverview() {
  const overview = state.adsOverview;
  if (!overview) return null;
  const accountFilter = state.adsAccountTabFilter;
  const statusFilter = state.adsAccountTabStatus;
  const reviewStatuses = new Set([
    "in_review",
    "declined",
    "ready_for_review",
    "on_hold",
  ]);
  const accounts = (overview.accounts || []).filter(
    (account) => !accountFilter || account.account_id === accountFilter
  );
  const accountIds = new Set(accounts.map((account) => account.account_id));
  const ads = (overview.ads || []).filter(
    (ad) =>
      accountIds.has(ad.account_id) &&
      (!statusFilter || ad.status === statusFilter)
  );
  const statusCounts = {};
  const spentByCurrency = {};
  const remainingByCurrency = {};
  const balanceByCurrency = {};
  let views = 0;
  let clicks = 0;
  let opens = 0;
  let actions = 0;
  let reviewCount = 0;
  for (const account of accounts) {
    const currency = account.currency || "";
    balanceByCurrency[currency] =
      (balanceByCurrency[currency] || 0) + Number(account.remaining_budget || 0);
  }
  for (const ad of ads) {
    const currency = ad.currency || "";
    statusCounts[ad.status] = (statusCounts[ad.status] || 0) + 1;
    if (reviewStatuses.has(ad.status)) reviewCount += 1;
    views += Number(ad.views || 0);
    clicks += Number(ad.clicks || 0);
    opens += Number(ad.opens || 0);
    actions += Number(ad.actions || 0);
    spentByCurrency[currency] =
      (spentByCurrency[currency] || 0) + Number(ad.spent_budget || 0);
    remainingByCurrency[currency] =
      (remainingByCurrency[currency] || 0) +
      Number(ad.remaining_budget || 0);
  }
  return {
    ...overview,
    accounts,
    ads,
    summary: {
      account_count: overview.accounts?.length || 0,
      selected_account_count: accounts.length,
      ad_count: ads.length,
      review_count: reviewCount,
      status_counts: statusCounts,
      views,
      clicks,
      opens,
      actions,
      spent_by_currency: spentByCurrency,
      balance_by_currency: balanceByCurrency,
      remaining_by_currency: remainingByCurrency,
    },
  };
}

function renderAdsAccountDashboard() {
  const overview = buildAdsAccountOverview();
  if (!overview) return;
  renderAdsSummary(overview);
  renderAdsAccounts(overview.accounts);
}

function renderAdsSummary(overview) {
  const summary = overview.summary;
  const counts = summary.status_counts || {};
  const container = $("ads-summary");
  container.replaceChildren();
  addMetric(
    container,
    "广告账号",
    fmtNumber(summary.selected_account_count),
    `共 ${fmtNumber(summary.account_count)} 个可管理账号`
  );
  addMetric(
    container,
    "广告",
    fmtNumber(summary.ad_count),
    `投放中 ${fmtNumber(counts.active || 0)}`
  );
  addMetric(
    container,
    "审核 / 异常",
    fmtNumber(summary.review_count),
    `审核中 ${fmtNumber(counts.in_review || 0)} · 未通过 ${fmtNumber(
      counts.declined || 0
    )}`
  );
  addMetric(container, "浏览", fmtNumber(summary.views));
  addMetric(container, "点击", fmtNumber(summary.clicks));
  addMetric(container, "转化", fmtNumber(summary.actions));
  addMetric(container, "花费", fmtMoneyMap(summary.spent_by_currency));
  addMetric(
    container,
    "账户余额",
    fmtMoneyMap(summary.balance_by_currency),
    "账号可用余额"
  );
  addMetric(
    container,
    "广告余额",
    fmtMoneyMap(summary.remaining_by_currency),
    "已分配到广告的剩余预算"
  );
}

function renderAdsAccounts(accounts) {
  const container = $("ads-account-summary");
  container.replaceChildren();
  for (const account of accounts) {
    const card = makeEl("div", "ads-account-card");
    card.append(makeEl("span", "ads-account-title", account.title));
    card.append(
      makeEl(
        "span",
        "ads-account-meta",
        `${account.token_label} · ${account.currency || "—"} · ${
          account.is_primary ? "主账号" : "关联账号"
        }`
      )
    );
    card.append(
      makeEl(
        "span",
        "ads-account-meta",
        `账户余额 ${fmtMoney(account.remaining_budget, account.currency)} · 已花费 ${fmtMoney(
          account.spent_budget,
          account.currency
        )} · 已分配广告预算 ${fmtMoney(account.ads_budget, account.currency)}`
      )
    );
    container.append(card);
  }
}

function renderAdsErrors(errors) {
  const container = $("ads-errors");
  container.replaceChildren();
  container.hidden = !errors.length;
  for (const error of errors) {
    const box = makeEl("div", "banner warn");
    const subject =
      error.account_title || error.token_label || `Token #${error.token_id}`;
    box.textContent = `${subject}：${error.message}`;
    container.append(box);
  }
}

function adsNeedsBudget(ad) {
  if (ad.transferred_order_id) return false;
  return (
    ["active", "paused"].includes(adsStatusCategory(ad)) &&
    Number(ad.remaining_budget || 0) <= 0.01
  );
}

function renderAdsTable() {
  const body = $("ads-table-body");
  body.replaceChildren();
  const allAds = (state.adsOverview && state.adsOverview.ads) || [];
  const ads = state.adsStatusFilter
    ? allAds.filter(
        (ad) => adsStatusCategory(ad) === state.adsStatusFilter
      )
    : allAds;
  for (const button of document.querySelectorAll("[data-ads-status-filter]")) {
    const active = button.dataset.adsStatusFilter === state.adsStatusFilter;
    button.classList.toggle("active", active);
    button.setAttribute("aria-selected", active ? "true" : "false");
  }
  $("ads-table-count").textContent = `显示 ${ads.length} / ${allAds.length} 条`;
  if (!ads.length) {
    const row = document.createElement("tr");
    const cell = document.createElement("td");
    cell.colSpan = 10;
    cell.className = "muted empty-cell";
    cell.textContent = allAds.length ? "当前筛选没有广告" : "还没有广告数据";
    row.append(cell);
    body.append(row);
    return;
  }
  for (const ad of ads) {
    const row = document.createElement("tr");
    const needsBudget = adsNeedsBudget(ad);
    if (needsBudget) row.classList.add("ads-needs-budget");

    const accountCell = document.createElement("td");
    accountCell.dataset.label = "账号";
    accountCell.append(makeEl("div", "cell-title", ad.account_title));
    if (ad.currency) {
      accountCell.append(makeEl("div", "cell-sub", ad.currency));
    }
    row.append(accountCell);

    const adCell = document.createElement("td");
    adCell.dataset.label = "广告";
    adCell.append(makeEl("div", "cell-title", ad.title || "未命名广告"));
    adCell.append(makeEl("div", "cell-sub", `#${ad.ad_id}`));
    if (ad.transferred) {
      adCell.append(
        makeEl(
          "div",
          "cell-sub",
          `已转让给 ${transferredUserLabel(ad.transferred_user)}`
        )
      );
    }
    if (needsBudget) {
      adCell.append(
        makeEl("div", "cell-sub ads-budget-flag", "预算已用完，请追加预算")
      );
    }
    row.append(adCell);

    const statusCell = document.createElement("td");
    statusCell.dataset.label = "状态";
    statusCell.append(adsStatusBadge(ad));
    row.append(statusCell);

    const reviewCell = document.createElement("td");
    reviewCell.dataset.label = "审核";
    const reviewReason = [ad.decline_reason?.text, ad.decline_reason?.description]
      .filter(Boolean)
      .join(" · ");
    if (ad.status === "declined") {
      const reviewButton = makeEl("button", "tg-edit-btn", "查看原因");
      reviewButton.type = "button";
      reviewButton.addEventListener("click", () => openAdDetail(ad));
      reviewCell.append(reviewButton);
    } else if (ad.status === "in_review") {
      reviewCell.append(makeEl("span", "muted small-text", "审核中"));
    } else if (ad.status === "ready_for_review") {
      reviewCell.append(makeEl("span", "muted small-text", "待提交"));
    } else if (ad.status === "on_hold") {
      reviewCell.append(makeEl("span", "muted small-text", "已搁置"));
    } else if (ad.status === "active") {
      reviewCell.append(makeEl("span", "muted small-text", "已通过"));
    } else {
      reviewCell.append(makeEl("span", "muted small-text", "—"));
    }
    if (reviewReason) reviewCell.title = reviewReason;
    row.append(reviewCell);

    const viewsCell = makeEl("td", null, fmtNumber(ad.views));
    viewsCell.dataset.label = "浏览";
    row.append(viewsCell);
    const clicksCell = makeEl("td", null, fmtNumber(ad.clicks));
    clicksCell.dataset.label = "点击";
    row.append(clicksCell);
    const spentCell = makeEl(
      "td", null, fmtMoney(ad.spent_budget, ad.currency)
    );
    spentCell.dataset.label = "花费";
    row.append(spentCell);
    const remainingCell = makeEl(
      "td", null, fmtMoney(ad.remaining_budget, ad.currency)
    );
    remainingCell.dataset.label = "余额";
    row.append(remainingCell);
    const cpmCell = makeEl("td", null, fmtMoney(ad.cpm, ad.currency));
    cpmCell.dataset.label = "CPM";
    row.append(cpmCell);

    const actionCell = document.createElement("td");
    actionCell.dataset.label = "操作";
    const actionRow = makeEl("div", "ads-row-actions");
    const detail = makeEl("button", "tg-edit-btn", "详情");
    detail.type = "button";
    detail.addEventListener("click", () => openAdDetail(ad));
    actionRow.append(detail);
    const similar = makeEl("button", "tg-edit-btn", "创建相似");
    similar.type = "button";
    similar.addEventListener("click", () => void openAdsCreateFromAd(ad));
    actionRow.append(similar);
    if (needsBudget) {
      const budget = makeEl("button", "tg-edit-btn", "增加预算");
      budget.type = "button";
      budget.addEventListener("click", () => openAdsBudgetDialog(ad));
      actionRow.append(budget);
    }
    if (!ad.transferred_order_id) {
      if (ad.status === "active" && !ad.is_paused) {
        const pause = makeEl("button", "tg-edit-btn danger-text", "暂停");
        pause.type = "button";
        pause.addEventListener("click", () =>
          void runAdAction(ad, "pause", pause)
        );
        actionRow.append(pause);
      } else if (ad.status === "active" && ad.is_paused) {
        const resume = makeEl("button", "tg-edit-btn", "恢复");
        resume.type = "button";
        resume.addEventListener("click", () =>
          void runAdAction(ad, "resume", resume)
        );
        actionRow.append(resume);
      }
    }
    actionCell.append(actionRow);
    row.append(actionCell);
    body.append(row);
  }
}

function renderAdsDashboard() {
  const overview = state.adsOverview;
  if (!overview) return;
  $("ads-empty").hidden = true;
  $("ads-dashboard").hidden = state.adsDetailOpen;
  renderAdsAccountFilter(overview.accounts || []);
  renderAdsAccountTabFilters(overview.accounts || []);
  renderAdsAccountDashboard();
  renderAdsErrors(overview.errors || []);
  renderAdsTable();
  applyAdsTab();
  $("ads-fetched").textContent = overview.fetched_at
    ? `数据时间：${fmtTime(overview.fetched_at)}`
    : "";
}

function openAdsTokenDialog(token = null) {
  const form = $("ads-token-form");
  form.reset();
  state.adsTokenEditing = token || null;
  const editing = Boolean(token);
  $("ads-token-title").textContent = editing
    ? "修改 Telegram Ads API Token"
    : "添加 Telegram Ads API Token";
  $("ads-token-value-label").textContent = editing
    ? "API Token（留空则保持不变）"
    : "API Token";
  const input = $("ads-token-value");
  input.required = !editing;
  input.placeholder = editing ? "留空则保持当前 Token" : "";
  if (editing) $("ads-token-label").value = token.label || "";
  $("ads-token-result").hidden = true;
  $("ads-token-dialog").showModal();
  window.setTimeout(() => $("ads-token-value").focus(), 50);
}

function closeAdsTokenDialog() {
  $("ads-token-value").value = "";
  state.adsTokenEditing = null;
  $("ads-token-dialog").close();
}

async function submitAdsToken(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const token = $("ads-token-value").value.trim();
  const label = $("ads-token-label").value.trim();
  const editing = state.adsTokenEditing;
  if (!token && !editing) {
    toast("请输入 Ads API token", "error");
    return;
  }
  withBusy(form, true);
  try {
    await api(
      editing ? `/api/ads/tokens/${editing.id}` : "/api/ads/tokens",
      {
        method: editing ? "PUT" : "POST",
        headers: JSON_HEADERS,
        body: JSON.stringify({ token, label }),
      }
    );
    const wasEditing = Boolean(editing);
    closeAdsTokenDialog();
    state.adsOverview = null;
    state.viewLoaded.ads = false;
    toast(wasEditing ? "投流账号已更新" : "投流账号已添加");
    await loadAdsTokens();
  } catch (error) {
    showResult($("ads-token-result"), error.message, true);
  } finally {
    withBusy(form, false);
  }
}

function sanitizeExternalUrl(value) {
  return /^(https?:\/\/|tg:\/\/)/i.test(value || "") ? value : "";
}

function addAdField(container, label, value) {
  const field = makeEl("div", "ads-ad-field");
  field.append(makeEl("span", "label", label));
  field.append(makeEl("span", null, value));
  container.append(field);
}

function adsAdPhotoSrc(ad) {
  const url = ad && ad.photo && ad.photo.photo_url;
  if (!url) return "";
  return `/api/ads/ad_photo?url=${encodeURIComponent(url)}`;
}

function renderAdPreview(ad, promote, note) {
  const box = $("ads-ad-preview");
  const text = String(ad.text || "").trim();
  const url = String(ad.promote_url || "").trim();
  const ready = Boolean(text && url);
  box.hidden = !ready;
  if (!ready) return;

  const imageSrc = adsAdPhotoSrc(ad);
  const image = $("ads-ad-preview-image");
  if (imageSrc) {
    image.onload = () => {
      image.hidden = false;
    };
    image.onerror = () => {
      image.hidden = true;
      image.removeAttribute("src");
      $("ads-ad-preview-note").textContent =
        "广告图片加载失败，预览仅包含文案和链接。";
    };
    image.src = imageSrc;
    image.hidden = false;
  } else {
    image.onerror = null;
    image.hidden = true;
    image.removeAttribute("src");
  }

  const handle = promoteHandleFromUrl(url);
  const kind = promote
    ? promote.kind || "channel"
    : isBotPromoteUrl(url)
      ? "bot"
      : isTelegramChannelLink(url)
        ? "channel"
        : "site";
  const title =
    (promote && (promote.title || promote.channel)) ||
    handle ||
    "推广频道";

  const avatar = $("ads-ad-preview-avatar");
  const avatarImage = $("ads-ad-preview-avatar-image");
  const avatarFallback = $("ads-ad-preview-avatar-fallback");
  const showAvatar = !imageSrc && Boolean(promote) && kind !== "site";
  avatar.hidden = !showAvatar;
  if (showAvatar) {
    const avatarSrc = adsChannelPhotoSrc(promote);
    avatarFallback.textContent = title.slice(0, 1) || "TG";
    avatarImage.onload = () => {
      avatarImage.hidden = false;
      avatarFallback.hidden = true;
    };
    avatarImage.onerror = () => {
      avatarImage.hidden = true;
      avatarImage.removeAttribute("src");
      avatarFallback.hidden = false;
    };
    if (avatarSrc) {
      avatarImage.src = avatarSrc;
      avatarImage.hidden = false;
      avatarFallback.hidden = true;
    } else {
      avatarImage.hidden = true;
      avatarImage.removeAttribute("src");
      avatarFallback.hidden = false;
    }
  } else {
    avatarImage.hidden = true;
    avatarImage.removeAttribute("src");
  }

  $("ads-ad-preview-chat").classList.toggle("is-bot", kind === "bot");
  $("ads-ad-preview-title").textContent = title;
  $("ads-ad-preview-text").textContent = text;
  const cta = $("ads-ad-preview-url");
  cta.textContent =
    kind === "bot"
      ? "VIEW BOT"
      : kind === "site"
        ? "VIEW SITE"
        : "VIEW CHANNEL";
  const defaultNote = imageSrc
    ? "按官方 API 返回的广告图片和文案还原；实际展示以 Telegram 为准。"
    : kind === "site"
      ? "推广链接不是 Telegram 频道/机器人，预览仅展示文案和链接。"
      : promote
        ? "官方 API 未返回自定义广告图片，这里用推广频道头像和文案预览；实际展示以 Telegram 为准。"
        : "官方 API 未返回广告图片，预览仅包含文案和链接。";
  $("ads-ad-preview-note").textContent = note || defaultNote;
}

async function hydrateAdPreview(ad, seq) {
  const url = String(ad.promote_url || "").trim();
  if (!url || !ad.account_id) {
    renderAdPreview(ad, null, "");
    return;
  }
  try {
    const data = await api("/api/ads/channels/resolve", {
      method: "POST",
      headers: JSON_HEADERS,
      body: JSON.stringify({
        account_id: ad.account_id,
        promote_url: url,
        channels: "",
      }),
    });
    if (seq !== state.adsAdPreviewSeq) return;
    renderAdPreview(ad, data.promote || null, "");
  } catch (error) {
    if (seq !== state.adsAdPreviewSeq) return;
    renderAdPreview(
      ad,
      null,
      "推广频道信息解析失败，预览仅包含文案和链接。"
    );
  }
}

function openAdsBudgetDialog(ad) {
  state.adsBudgetAd = ad;
  $("ads-budget-form").reset();
  $("ads-budget-result").hidden = true;
  $("ads-budget-ad").textContent =
    `${ad.title || `广告 #${ad.ad_id}`} · #${ad.ad_id} · ${
      ad.account_title || ad.account_id
    }`;
  const metrics = $("ads-budget-metrics");
  metrics.replaceChildren();
  addMetric(metrics, "当前剩余", fmtMoney(ad.remaining_budget, ad.currency));
  addMetric(metrics, "已花费", fmtMoney(ad.spent_budget, ad.currency));
  addMetric(metrics, "CPM", fmtMoney(ad.cpm, ad.currency));
  $("ads-budget-dialog").showModal();
  window.setTimeout(() => $("ads-budget-amount").focus(), 50);
}

function closeAdsBudgetDialog() {
  state.adsBudgetAd = null;
  $("ads-budget-dialog").close();
}

async function submitAdsBudget(event) {
  event.preventDefault();
  const ad = state.adsBudgetAd;
  if (!ad) return;
  const amount = Number($("ads-budget-amount").value);
  if (!Number.isFinite(amount) || amount <= 0) {
    showResult($("ads-budget-result"), "追加金额必须大于 0", true);
    return;
  }
  const form = $("ads-budget-form");
  const button = form.querySelector('button[type="submit"]');
  setBusyButton(button, true, "追加中…");
  try {
    await api(
      `/api/ads/accounts/${encodeURIComponent(ad.account_id)}/ads/${ad.ad_id}/budget`,
      {
        method: "POST",
        headers: JSON_HEADERS,
        body: JSON.stringify({ amount }),
      }
    );
    closeAdsBudgetDialog();
    toast(`已追加 ${fmtMoney(amount, ad.currency)} 预算`);
    await loadAds(true);
  } catch (error) {
    showResult($("ads-budget-result"), error.message, true);
  } finally {
    setBusyButton(button, false);
  }
}

function openAdDetail(ad) {
  state.currentAd = ad;
  state.adsDetailOpen = true;
  const previewSeq = ++state.adsAdPreviewSeq;
  $("ads-ad-panel").hidden = false;
  $("ads-dashboard").hidden = true;
  $("ads-ad-edit-form").hidden = true;
  $("ads-ad-actions").hidden = false;
  $("ads-ad-detail").hidden = false;
  $("ads-ad-edit-result").hidden = true;
  $("ads-ad-dialog-title").textContent = ad.title || `广告 #${ad.ad_id}`;
  $("ads-ad-result").hidden = true;
  renderAdPreview(ad, null, "正在解析推广频道信息…");
  void hydrateAdPreview(ad, previewSeq);
  const detail = $("ads-ad-detail");
  detail.replaceChildren();

  const head = makeEl("div", "row between wrap");
  head.append(makeEl("span", "muted", `#${ad.ad_id}`));
  head.append(adsStatusBadge(ad));
  if (ad.transferred) {
    head.append(
      makeEl(
        "span",
        "muted",
        `已转让给 ${transferredUserLabel(ad.transferred_user)}`
      )
    );
  }
  detail.append(head);

  const grid = makeEl("div", "ads-ad-grid");
  addAdField(grid, "CPM", fmtMoney(ad.cpm, ad.currency));
  addAdField(grid, "浏览", fmtNumber(ad.views));
  addAdField(grid, "点击", fmtNumber(ad.clicks));
  addAdField(grid, "打开", fmtNumber(ad.opens));
  addAdField(grid, "转化", fmtNumber(ad.actions));
  addAdField(grid, "花费", fmtMoney(ad.spent_budget, ad.currency));
  addAdField(grid, "余额", fmtMoney(ad.remaining_budget, ad.currency));
  addAdField(
    grid,
    "日花费 / 日预算",
    `${ad.daily_spent_budget === null ? "—" : fmtMoney(
      ad.daily_spent_budget,
      ad.currency
    )} / ${
      ad.daily_budget_limit === null
        ? "—"
        : fmtMoney(ad.daily_budget_limit, ad.currency)
    }`
  );
  addAdField(grid, "创建时间", fmtUnixSeconds(ad.created_date));
  addAdField(grid, "开始时间", fmtUnixSeconds(ad.activate_date));
  addAdField(grid, "结束时间", fmtUnixSeconds(ad.deactivate_date));
  detail.append(grid);

  if (ad.text) {
    detail.append(makeEl("div", "ads-ad-text", ad.text));
  }

  const url = sanitizeExternalUrl(ad.promote_url);
  if (url) {
    const field = makeEl("div", "ads-ad-field");
    field.append(makeEl("span", "label", "推广链接"));
    const link = makeEl("a", null, ad.promote_url);
    link.href = url;
    link.target = "_blank";
    link.rel = "noreferrer";
    field.append(link);
    detail.append(field);
  } else if (ad.promote_url) {
    detail.append(makeEl("div", "ads-ad-field", ad.promote_url));
  }

  if (ad.decline_reason) {
    const reason = [ad.decline_reason.text, ad.decline_reason.description]
      .filter(Boolean)
      .join("\n");
    if (reason) {
      detail.append(makeEl("div", "label", "审核意见"));
      detail.append(makeEl("div", "ads-ad-reason", reason));
    }
  }

  const actions = $("ads-ad-actions");
  actions.replaceChildren();
  if (ad.transferred_order_id) {
    actions.append(
      makeEl(
        "span",
        "muted",
        `已转让给 ${transferredUserLabel(
          ad.transferred_user
        )}，请让用户在用户中心操作；如需收回请到共享/转让订单列表操作。`
      )
    );
    $("ads-ad-panel").scrollIntoView({ behavior: "smooth", block: "start" });
    return;
  }
  if (ad.status === "active" && !ad.is_paused) {
    const pause = makeEl("button", "ghost danger-text", "暂停投放");
    pause.type = "button";
    pause.addEventListener("click", () =>
      void runAdAction(ad, "pause", pause)
    );
    actions.append(pause);
  }
  if (ad.is_paused) {
    const resume = makeEl("button", "ghost", "恢复投放");
    resume.type = "button";
    resume.addEventListener("click", () =>
      void runAdAction(ad, "resume", resume)
    );
    actions.append(resume);
  }
  if (ad.status === "ready_for_review") {
    const submit = makeEl("button", "primary", "提交审核");
    submit.type = "button";
    submit.addEventListener("click", () =>
      void runAdAction(ad, "submit_review", submit)
    );
    actions.append(submit);
  }
  if (["active", "paused"].includes(adsStatusCategory(ad))) {
    const budget = makeEl("button", "ghost", "增加预算");
    budget.type = "button";
    budget.addEventListener("click", () => openAdsBudgetDialog(ad));
    actions.append(budget);
  }
  const share = makeEl("button", "ghost", "共享（只读）");
  share.type = "button";
  share.addEventListener("click", () => void openPortalShareDialog(ad));
  actions.append(share);
  if (ad.status !== "active" || ad.is_paused) {
    const transfer = makeEl("button", "primary", "转让给用户");
    transfer.type = "button";
    transfer.addEventListener("click", () => void openPortalTransferDialog(ad));
    actions.append(transfer);
  } else {
    actions.append(makeEl("span", "muted small-text", "暂停投放后可转让给用户"));
  }
  const similar = makeEl("button", "ghost", "创建相似广告");
  similar.type = "button";
  similar.addEventListener("click", () =>
    void openAdsCreateFromAd(ad)
  );
  actions.append(similar);
  const canEdit = [
    "active",
    "ready_for_review",
    "on_hold",
    "declined",
    "stopped",
  ].includes(ad.status);
  if (canEdit) {
    const edit = makeEl("button", "ghost", "编辑广告");
    edit.type = "button";
    edit.addEventListener("click", () => openAdEditForm(ad));
    actions.append(edit);
    const remove = makeEl("button", "ghost danger-text", "删除广告");
    remove.type = "button";
    remove.addEventListener("click", () =>
      void deleteAdAction(ad, remove)
    );
    actions.append(remove);
  }
  $("ads-ad-panel").scrollIntoView({ behavior: "smooth", block: "start" });
}

async function openAdEditForm(ad) {
  await ensurePortalAdminLoaded();
  const factor = portalOrderFactor();
  $("ads-ad-edit-form").hidden = false;
  $("ads-ad-actions").hidden = true;
  $("ads-ad-detail").hidden = true;
  $("ads-ad-edit-result").hidden = true;
  $("ads-ad-edit-title").value = ad.title || "";
  $("ads-ad-edit-text").value = ad.text || "";
  $("ads-ad-edit-url").value = ad.promote_url || "";
  const contentLocked = adsContentLocked(ad);
  state.adsEditContentLocked = contentLocked;
  for (const field of ["ads-ad-edit-text", "ads-ad-edit-url"]) {
    $(field).disabled = contentLocked;
    $(field).required = !contentLocked;
  }
  $("ads-ad-edit-note").textContent = contentLocked
    ? "审核通过后仅支持修改标题、CPM 和每日展示次数；文案、推广链接、图片和目标频道已锁定。"
    : "图片、目标频道等参数创建后不能修改；保存修改后再提交审核。";
  $("ads-ad-edit-cpm").value = ad.cpm ? String(ad.cpm / factor) : "";
  $("ads-ad-edit-frequency").value =
    ad.impression_frequency ? String(ad.impression_frequency) : "";
  const photo = $("ads-ad-edit-photo");
  const placeholder = $("ads-ad-edit-photo-placeholder");
  const photoSrc = adsAdPhotoSrc(ad);
  if (photoSrc) {
    photo.onload = () => {
      photo.hidden = false;
      placeholder.hidden = true;
    };
    photo.onerror = () => {
      photo.hidden = true;
      photo.removeAttribute("src");
      placeholder.hidden = false;
    };
    photo.src = photoSrc;
    photo.hidden = false;
    placeholder.hidden = true;
  } else {
    photo.hidden = true;
    photo.removeAttribute("src");
    placeholder.hidden = false;
  }
  $("ads-ad-edit-form").scrollIntoView({ behavior: "smooth", block: "nearest" });
  $("ads-ad-edit-title").focus();
}

function closeAdEditForm() {
  $("ads-ad-edit-form").hidden = true;
  $("ads-ad-actions").hidden = false;
  $("ads-ad-detail").hidden = false;
  $("ads-ad-edit-result").hidden = true;
}

async function submitAdEdit(event) {
  event.preventDefault();
  const ad = state.currentAd;
  if (!ad) return;
  const title = $("ads-ad-edit-title").value.trim();
  const text = $("ads-ad-edit-text").value.trim();
  const promoteUrl = $("ads-ad-edit-url").value.trim();
  const cpm = Number($("ads-ad-edit-cpm").value);
  const frequency = $("ads-ad-edit-frequency").value;
  const contentLocked = state.adsEditContentLocked;
  if (!title || (!contentLocked && (!text || !promoteUrl))) {
    toast(
      contentLocked
        ? "请填写广告标题"
        : "请填写标题、文案和推广链接",
      "error"
    );
    return;
  }
  if (/[\r\n]/.test(title)) {
    toast("广告标题不能包含换行", "error");
    return;
  }
  if (!contentLocked && /[\r\n]/.test(text)) {
    toast("广告文案不能包含换行，请使用空格代替", "error");
    return;
  }
  if (!contentLocked && !/^(https?:\/\/|tg:\/\/)/i.test(promoteUrl)) {
    toast("推广链接必须以 https://、http:// 或 tg:// 开头", "error");
    return;
  }
  if (!Number.isFinite(cpm) || cpm <= 0) {
    toast("CPM 必须大于 0", "error");
    return;
  }
  const form = $("ads-ad-edit-form");
  const button = form.querySelector('button[type="submit"]');
  setBusyButton(button, true, "保存中…");
  try {
    const payload = {
      title,
      cpm,
      pricing_scale: "user",
      impression_frequency: frequency ? Number(frequency) : null,
    };
    if (!contentLocked) {
      payload.text = text;
      payload.promote_url = promoteUrl;
    }
    const updated = await api(
      `/api/ads/accounts/${encodeURIComponent(ad.account_id)}/ads/${ad.ad_id}/edit`,
      {
        method: "POST",
        headers: JSON_HEADERS,
        body: JSON.stringify(payload),
      }
    );
    toast(
      contentLocked
        ? "广告已更新"
        : "广告已更新，可重新提交审核"
    );
    $("ads-ad-edit-form").hidden = true;
    await loadAds(true);
    openAdDetail(updated);
  } catch (error) {
    showResult($("ads-ad-edit-result"), error.message, true);
  } finally {
    setBusyButton(button, false);
  }
}

async function openAdsCreateFromAd(ad) {
  closeAdDetailPanel();
  await openAdsCreateDialog();
  await ensurePortalAdminLoaded();
  const factor = portalOrderFactor();
  const select = $("ads-create-account");
  if (
    Array.from(select.options).some(
      (option) => option.value === ad.account_id
    )
  ) {
    select.value = ad.account_id;
  }
  updateAdsCreateCurrency();
  $("ads-create-title").value = ad.title || "";
  $("ads-create-text").value = ad.text || "";
  $("ads-create-url").value = ad.promote_url || "";
  $("ads-create-cpm").value = ad.cpm
    ? String(ad.cpm / factor)
    : "";
  $("ads-create-status").value = "draft";
  updateAdsCreateTextCount();
  updateAdsCreatePreview();
  scheduleAdsCreateChannelResolve();
  toast(
    "已带入标题、文案、推广链接和 CPM，并设为 On Hold；" +
      "请重新填写目标频道并选择图片"
  );
  $("ads-create-channels").focus();
}

function removeAdFromOverview(ad) {
  const overview = state.adsOverview;
  if (!overview) return;
  const matches = (item) =>
    item.account_id === ad.account_id && item.ad_id === ad.ad_id;
  overview.ads = (overview.ads || []).filter((item) => !matches(item));
  overview.review = (overview.review || []).filter((item) => !matches(item));
  const summary = overview.summary;
  if (summary) {
    summary.ad_count = Math.max(0, Number(summary.ad_count || 0) - 1);
    if (summary.status_counts) {
      summary.status_counts[ad.status] = Math.max(
        0,
        Number(summary.status_counts[ad.status] || 0) - 1
      );
    }
    if (
      ["in_review", "ready_for_review", "declined", "on_hold"].includes(
        ad.status
      )
    ) {
      summary.review_count = Math.max(0, Number(summary.review_count || 0) - 1);
    }
  }
  renderAdsDashboard();
}

async function deleteAdAction(ad, button) {
  const budget = Number(ad.remaining_budget || 0);
  const budgetText =
    budget > 0
      ? `\n剩余预算 ${fmtMoney(budget, ad.currency)} 会先退回广告账号余额。`
      : "";
  if (
    !window.confirm(
      `确认从 Telegram Ads 服务器删除「${ad.title || ad.ad_id}」？\n\n` +
        "广告会同时从本工具列表移除，操作不可恢复。" +
        budgetText
    )
  ) {
    return;
  }
  setBusyButton(button, true, "删除中…");
  try {
    const result = await api(
      `/api/ads/accounts/${encodeURIComponent(ad.account_id)}/ads/${ad.ad_id}/delete`,
      { method: "POST" }
    );
    toast(
      result.returned_budget > 0
        ? `广告已删除，${fmtMoney(result.returned_budget, result.currency)} 已退回账号`
        : "广告已删除"
    );
    closeAdDetailPanel();
    removeAdFromOverview(ad);
    await loadAds(true);
  } catch (error) {
    showResult($("ads-ad-result"), error.message, true);
  } finally {
    setBusyButton(button, false);
  }
}

async function runAdAction(ad, action, button) {
  if (
    action === "submit_review" &&
    !window.confirm(`确认把「${ad.title || ad.ad_id}」提交 Telegram 审核？`)
  ) {
    return;
  }
  setBusyButton(button, true, "处理中…");
  try {
    await api(
      `/api/ads/accounts/${encodeURIComponent(ad.account_id)}/ads/${ad.ad_id}/${action}`,
      { method: "POST" }
    );
    const messages = {
      pause: "广告已暂停",
      resume: "广告已恢复",
      submit_review: "广告已提交审核",
    };
    toast(messages[action] || "操作成功");
    closeAdDetailPanel();
    await loadAds(true);
  } catch (error) {
    showResult($("ads-ad-result"), error.message, true);
  } finally {
    setBusyButton(button, false);
  }
}

// ---- clone bots ---------------------------------------------------------

function cloneStatusLabel(status) {
  return (
    {
      running: "运行中",
      stopped: "已停止",
      conflict: "启动冲突",
      invalid: "Token 失效",
    }[status] || status || "未知"
  );
}

function cloneStatusClass(status) {
  if (status === "running") return "ok";
  if (status === "conflict") return "warn";
  if (status === "invalid") return "danger";
  return "muted";
}

function cloneThemeLabel(key) {
  const theme = state.cloneThemes.find((item) => item.key === key);
  return theme ? theme.label : key;
}

function renderCloneThemeOptions(selected = []) {
  const container = $("clone-theme-options");
  container.replaceChildren();
  if (!state.cloneThemes.length) {
    container.append(
      makeEl("span", "muted small-text", "没有可用主题，请检查 CLONE_CONTENT_DIR。")
    );
    return;
  }
  const chosen = new Set(selected);
  for (const theme of state.cloneThemes) {
    const label = makeEl("label", "clone-theme-option");
    const input = document.createElement("input");
    input.type = "checkbox";
    input.name = "clone-theme";
    input.value = theme.key;
    input.checked = chosen.has(theme.key);
    const text = makeEl("span", null, `${theme.label} · ${theme.post_count} 条`);
    label.append(input, text);
    container.append(label);
  }
}

function selectedCloneThemes() {
  return Array.from(
    document.querySelectorAll('input[name="clone-theme"]:checked')
  ).map((input) => input.value);
}

async function openCloneFromBot(bot) {
  if (bot.transferred) {
    toast("该机器人已经转让，不能克隆", "error");
    return;
  }
  if (state.botClones[bot.username]) {
    toast("这个机器人已经创建过克隆；一个机器人只能克隆一次", "error");
    return;
  }
  let token = "";
  try {
    const data = await api(`/api/bots/${encodeURIComponent(bot.id)}/token`);
    token = data.token || "";
  } catch (error) {
    toast(error.message, "error");
    return;
  }
  if (!token) {
    toast("无法读取机器人 token，请确认所有者账号已连接", "error");
    return;
  }
  showView("clones", false);
  await loadClones();
  openCloneEditor("create");
  $("clone-token").value = token;
  toast(`已带入 @${bot.username} 的 token，请选择主题`);
}

function openCloneEditor(mode, clone) {
  state.cloneEditorMode = mode;
  state.cloneEditId = clone ? clone.id : null;
  $("clone-form").reset();
  $("clone-result").hidden = true;
  $("clone-editor").hidden = false;
  $("clone-token").required = mode === "create";
  $("clone-token-field").hidden = mode !== "create";
  $("clone-auto-start-field").hidden = mode !== "create";
  $("clone-edit-bot").hidden = mode === "create";
  if (mode === "create") {
    $("clone-editor-title").textContent = "创建克隆机器人";
    $("clone-editor-subtitle").textContent =
      "验证 BotFather token 后保存到 PostgreSQL，可选择立即启动。";
    $("clone-submit").textContent = "创建";
    delete $("clone-submit").dataset.label;
    renderCloneThemeOptions([]);
    $("clone-token").focus();
  } else {
    $("clone-editor-title").textContent = "编辑克隆主题";
    $("clone-editor-subtitle").textContent =
      "保存后如克隆正在运行，会自动重启以应用新主题。";
    $("clone-submit").textContent = "保存主题";
    delete $("clone-submit").dataset.label;
    $("clone-edit-bot").textContent = `@${clone.bot_username} · ${clone.bot_name}`;
    renderCloneThemeOptions(clone.theme_keys || []);
  }
  $("clone-editor").scrollIntoView({ behavior: "smooth", block: "nearest" });
}

function closeCloneEditor() {
  state.cloneEditorMode = "";
  state.cloneEditId = null;
  $("clone-editor").hidden = true;
  $("clone-result").hidden = true;
}

function renderClones() {
  const container = $("clones-list");
  const empty = $("clones-empty");
  container.replaceChildren();
  if (!state.clones.length) {
    empty.hidden = false;
    empty.textContent = state.cloneCipherEnabled
      ? "还没有克隆机器人。点击“创建克隆”粘贴 BotFather token。"
      : "克隆机器人服务尚未就绪，请检查 CLONE_TOKEN_KEY、DATABASE_URL 和克隆内容目录。";
    return;
  }
  empty.hidden = true;
  for (const clone of state.clones) {
    const card = makeEl("div", "clone-card");
    const head = makeEl("div", "clone-card-head");
    const identity = makeEl("div", "clone-identity");
    const cloneAvatar = makeEl("div", "clone-avatar");
    cloneAvatar.innerHTML =
      '<svg class="ui-icon" aria-hidden="true"><use href="#icon-clone"></use></svg>';
    identity.append(cloneAvatar);
    const info = makeEl("div");
    info.append(makeEl("strong", "clone-title", clone.bot_name || "克隆机器人"));
    info.append(makeEl("span", "clone-handle", `@${clone.bot_username}`));
    identity.append(info);
    head.append(identity);
    head.append(
      makeEl(
        "span",
        `status-badge ${cloneStatusClass(clone.status)}`,
        clone.running ? "运行中" : cloneStatusLabel(clone.status)
      )
    );
    card.append(head);

    const themes = makeEl("div", "clone-themes");
    for (const key of clone.theme_keys || []) {
      themes.append(makeEl("span", "clone-theme-chip", cloneThemeLabel(key)));
    }
    card.append(themes);

    const meta = makeEl("div", "clone-meta");
    meta.append(makeEl("span", null, `创建者 ${clone.owner?.name || "—"}`));
    meta.append(
      makeEl(
        "span",
        null,
        clone.started_at ? `启动 ${fmtTime(clone.started_at)}` : "尚未启动"
      )
    );
    card.append(meta);
    if (clone.last_error) {
      card.append(makeEl("div", "clone-error", clone.last_error));
    }

    const actions = makeEl("div", "clone-card-actions");
    if (clone.running) {
      const stop = makeEl("button", "ghost", "停止");
      stop.type = "button";
      stop.addEventListener("click", () => void stopClone(clone, stop));
      actions.append(stop);
    } else {
      const start = makeEl(
        "button",
        "primary",
        clone.status === "conflict" || clone.status === "invalid"
          ? "重试启动"
          : "启动"
      );
      start.type = "button";
      start.disabled = !state.cloneCipherEnabled;
      start.addEventListener("click", () => void startClone(clone, start));
      actions.append(start);
    }
    const edit = makeEl("button", "ghost", "主题");
    edit.type = "button";
    edit.addEventListener("click", () => openCloneEditor("edit", clone));
    actions.append(edit);
    const remove = makeEl("button", "ghost danger-text", "删除");
    remove.type = "button";
    remove.addEventListener("click", () => void deleteClone(clone, remove));
    actions.append(remove);
    card.append(actions);
    container.append(card);
  }
}

async function fetchCloneData() {
  const data = await api("/api/clones");
  state.clones = data.clones || [];
  state.cloneThemes = data.themes || [];
  state.cloneCipherEnabled = Boolean(data.cipher_enabled);
  state.cloneMaxGlobal = Number(data.max_global || 0);
  state.cloneMaxPerUser = Number(data.max_per_user || 0);
  state.botClones = Object.fromEntries(
    state.clones.map((clone) => [clone.bot_username, clone])
  );
  return data;
}

async function loadClones(force = false) {
  if (state.clonesLoaded && !force) return;
  const button = $("clones-refresh");
  setBusyButton(button, true, "加载中…");
  const note = $("clone-note");
  note.hidden = true;
  try {
    await fetchCloneData();
    state.clonesLoaded = true;
    state.viewLoaded.bots = false;
    renderClones();
    if (state.cloneEditorMode) {
      const selected =
        state.cloneEditorMode === "edit" && state.cloneEditId
          ? (state.clones.find((item) => item.id === state.cloneEditId)?.theme_keys || [])
          : selectedCloneThemes();
      renderCloneThemeOptions(selected);
    }
    if (!state.cloneCipherEnabled) {
      note.hidden = false;
      note.textContent =
        "未配置 CLONE_TOKEN_KEY，无法创建或启动克隆；已有克隆只能查看和删除。";
    } else if (state.cloneMaxGlobal && state.clones.length >= state.cloneMaxGlobal) {
      note.hidden = false;
      note.textContent = `全局克隆数量已达上限（${state.cloneMaxGlobal}）。`;
    }
  } catch (error) {
    state.clones = [];
    state.clonesLoaded = false;
    renderClones();
    note.hidden = false;
    note.textContent = error.message;
  } finally {
    setBusyButton(button, false);
  }
}

async function startClone(clone, button) {
  setBusyButton(button, true, "启动中…");
  try {
    await api(`/api/clones/${encodeURIComponent(clone.id)}/start`, {
      method: "POST",
    });
    toast(`@${clone.bot_username} 已启动`);
    await loadClones(true);
  } catch (error) {
    showResult($("clone-result"), error.message, true);
    toast(error.message, "error");
    await loadClones(true);
  } finally {
    setBusyButton(button, false);
  }
}

async function stopClone(clone, button) {
  setBusyButton(button, true, "停止中…");
  try {
    await api(`/api/clones/${encodeURIComponent(clone.id)}/stop`, {
      method: "POST",
    });
    toast(`@${clone.bot_username} 已停止`);
    await loadClones(true);
  } catch (error) {
    toast(error.message, "error");
  } finally {
    setBusyButton(button, false);
  }
}

async function deleteClone(clone, button) {
  if (
    !window.confirm(
      `删除克隆机器人 @${clone.bot_username}？\n\n` +
        "会停止轮询并删除 PostgreSQL 中的 token 和配置，操作不可恢复。"
    )
  ) {
    return;
  }
  setBusyButton(button, true, "删除中…");
  try {
    await api(`/api/clones/${encodeURIComponent(clone.id)}`, {
      method: "DELETE",
    });
    toast(`@${clone.bot_username} 已删除`);
    closeCloneEditor();
    await loadClones(true);
  } catch (error) {
    toast(error.message, "error");
  } finally {
    setBusyButton(button, false);
  }
}

// ---- traffic / third-party orders --------------------------------------

const TRAFFIC_STATUS_LABELS = {
  scheduled: "已排期",
  submitted: "已下单",
  failed: "下单失败",
  completed: "已完成",
  cancelled: "已取消",
};

function trafficStatusLabel(status) {
  return TRAFFIC_STATUS_LABELS[status] || status || "未知";
}

function trafficStatusClass(status) {
  if (status === "submitted" || status === "completed") return "ok";
  if (status === "scheduled") return "warn";
  if (status === "failed") return "danger";
  return "muted";
}

function showTrafficTab(tab) {
  state.trafficTab = tab;
  for (const button of document.querySelectorAll("[data-traffic-tab]")) {
    const active = button.dataset.trafficTab === tab;
    button.classList.toggle("active", active);
    button.setAttribute("aria-selected", active ? "true" : "false");
  }
  $("traffic-panel-records").hidden = tab !== "records";
  $("traffic-panel-order").hidden = tab !== "order";
  $("traffic-panel-config").hidden = tab !== "config";
}

function renderTrafficServiceOptions() {
  const select = $("traffic-service");
  const previous = select.value;
  select.replaceChildren();
  if (!state.trafficServices.length) {
    select.append(new Option("没有可下单的服务，请先配置", ""));
    select.disabled = true;
    $("traffic-min-hint").textContent =
      "请先在“服务配置”添加上游网站和下单服务。";
    $("traffic-order-form").querySelector("button[type=submit]").disabled = true;
    return;
  }
  for (const service of state.trafficServices) {
    const label = `${service.site_name || "网站"} · ${service.title}（≥${service.min_quantity}）`;
    select.append(new Option(label, String(service.id)));
  }
  select.disabled = false;
  if (
    previous &&
    state.trafficServices.some((service) => String(service.id) === previous)
  ) {
    select.value = previous;
  }
  $("traffic-order-form").querySelector("button[type=submit]").disabled = false;
  updateTrafficMinHint();
}

function updateTrafficMinHint() {
  const id = Number($("traffic-service").value || 0);
  const service = state.trafficServices.find((item) => item.id === id);
  if (!service) {
    $("traffic-min-hint").textContent = "";
    return;
  }
  $("traffic-min-hint").textContent =
    `服务 ID ${service.service_id} · 最少数量 ${service.min_quantity}`;
  const quantity = $("traffic-quantity");
  if (Number(quantity.value || 0) < service.min_quantity) {
    quantity.value = String(service.min_quantity);
  }
  quantity.min = String(service.min_quantity);
}

function showTrafficOrderFilter(filter) {
  state.trafficOrderFilter = filter === "recurring" ? "recurring" : "once";
  renderTrafficOrders();
}

function renderTrafficOrderServiceFilter() {
  const select = $("traffic-order-service-filter");
  const previous = state.trafficOrderServiceFilter;
  const options = new Map();
  for (const service of state.trafficServices) {
    const key = String(service.id);
    const site = service.site_name ? `${service.site_name} · ` : "";
    options.set(
      key,
      `${site}${service.title} · #${service.service_id}`
    );
  }
  for (const order of state.trafficOrders) {
    const key = String(order.service_row_id || "");
    if (!key || options.has(key)) continue;
    const site = order.site_name ? `${order.site_name} · ` : "";
    options.set(
      key,
      `${site}${order.service_title || "服务"} · #${order.service_id || ""}`
    );
  }
  select.replaceChildren(new Option("全部服务", ""));
  for (const [value, label] of options) {
    select.append(new Option(label, value));
  }
  if (previous && options.has(previous)) {
    select.value = previous;
  } else {
    state.trafficOrderServiceFilter = "";
    select.value = "";
  }
}

function renderTrafficOrders() {
  const body = $("traffic-orders-body");
  const table = $("traffic-orders-table");
  const empty = $("traffic-orders-empty");
  const filter =
    state.trafficOrderFilter === "recurring" ? "recurring" : "once";
  const serviceFilter = state.trafficOrderServiceFilter;
  for (const button of document.querySelectorAll(
    "[data-traffic-order-filter]"
  )) {
    const active = button.dataset.trafficOrderFilter === filter;
    button.classList.toggle("active", active);
    button.setAttribute("aria-selected", active ? "true" : "false");
  }
  const kindOrders = state.trafficOrders.filter(
    (order) => (order.kind === "recurring" ? "recurring" : "once") === filter
  );
  const orders = serviceFilter
    ? kindOrders.filter(
        (order) => String(order.service_row_id || "") === serviceFilter
      )
    : kindOrders;
  body.replaceChildren();
  $("traffic-order-count").textContent =
    orders.length === state.trafficOrders.length
      ? `${orders.length} 条`
      : `${orders.length} / ${state.trafficOrders.length} 条`;
  if (!orders.length) {
    table.hidden = true;
    empty.hidden = false;
    if (!state.trafficOrders.length) {
      empty.textContent = "还没有下单记录。";
    } else if (!kindOrders.length) {
      empty.textContent =
        filter === "recurring"
          ? "没有周期下单记录。"
          : "没有一次性下单记录。";
    } else if (serviceFilter) {
      empty.textContent = "所选服务暂无下单记录。";
    } else {
      empty.textContent =
        filter === "recurring"
          ? "没有周期下单记录。"
          : "没有一次性下单记录。";
    }
    return;
  }
  empty.hidden = true;
  table.hidden = false;
  for (const order of orders) body.append(buildTrafficOrderRow(order));
}

function buildTrafficOrderRow(order, allowCancel = true) {
  const row = document.createElement("tr");
  const serviceCell = makeEl("td");
  serviceCell.dataset.label = "服务";
  serviceCell.append(
    makeEl("div", "cell-title", order.service_title || "服务")
  );
  serviceCell.append(
    makeEl(
      "div",
      "cell-sub",
      `${order.site_name || "网站"} · #${order.service_id}`
    )
  );
  row.append(serviceCell);

  const linkCell = makeEl("td");
  linkCell.dataset.label = "目标";
  const link = sanitizeExternalUrl(order.target_link);
  const linkEl = link
    ? makeEl("a", "cell-link", order.target_link)
    : makeEl("span", null, order.target_link);
  if (link) {
    linkEl.href = link;
    linkEl.target = "_blank";
    linkEl.rel = "noreferrer";
  }
  linkCell.append(linkEl);
  row.append(linkCell);

  const qtyCell = makeEl("td", null, fmtNumber(order.quantity));
  qtyCell.dataset.label = "数量";
  row.append(qtyCell);

  const kindCell = makeEl(
    "td",
    null,
    order.kind === "recurring"
      ? `周期 · ${order.days} 天 ${order.daily_time || ""}`
      : "一次性"
  );
  kindCell.dataset.label = "类型";
  row.append(kindCell);

  const statusCell = document.createElement("td");
  statusCell.dataset.label = "状态";
  const badge = makeEl(
    "span",
    `status-badge ${trafficStatusClass(order.status)}`,
    trafficStatusLabel(order.status)
  );
  if (order.last_error) badge.title = order.last_error;
  statusCell.append(badge);
  if (order.kind === "recurring") {
    statusCell.append(
      makeEl(
        "div",
        "cell-sub",
        order.status === "scheduled"
          ? `剩余 ${order.remaining_days} 天`
          : order.external_order_id
            ? `订单 ${order.external_order_id}`
            : ""
      )
    );
  } else if (order.external_order_id) {
    statusCell.append(
      makeEl("div", "cell-sub", `订单 ${order.external_order_id}`)
    );
  }
  row.append(statusCell);

  const nextCell = makeEl(
    "td",
    null,
    order.next_run_at ? fmtTime(order.next_run_at) : "—"
  );
  nextCell.dataset.label = "下次下单";
  row.append(nextCell);

  if (allowCancel) {
    const actionCell = document.createElement("td");
    actionCell.dataset.label = "操作";
    if (order.status === "scheduled") {
      const cancel = makeEl("button", "ghost danger-text small", "取消");
      cancel.type = "button";
      cancel.addEventListener("click", () =>
        void cancelTrafficOrder(order, cancel)
      );
      actionCell.append(cancel);
    }
    row.append(actionCell);
  }
  return row;
}

function trafficTargetSubtitle(target, count) {
  const parts = [];
  const username = String(target.username || "").replace(/^@/, "");
  if (username) parts.push(`@${username}`);
  if (target.meta) parts.push(target.meta);
  if (count === undefined) parts.push("正在读取…");
  else if (count !== null) parts.push(`${count} 条引流记录`);
  return parts.join(" · ");
}

function openTrafficTargetDialog(target) {
  state.trafficTarget = target;
  $("traffic-target-title").textContent = `${target.title || "未命名"} · 引流记录`;
  $("traffic-target-subtitle").textContent = trafficTargetSubtitle(target, undefined);
  $("traffic-target-body").replaceChildren(
    makeEl("p", "tg-posts-status", "正在读取引流记录…")
  );
  const dialog = $("traffic-target-dialog");
  if (!dialog.open) dialog.showModal();
  void loadTrafficTargetOrders();
}

async function loadTrafficTargetOrders() {
  const target = state.trafficTarget;
  if (!target) return;
  const seq = ++state.trafficTargetSeq;
  const body = $("traffic-target-body");
  const refresh = $("traffic-target-refresh");
  body.replaceChildren(makeEl("p", "tg-posts-status", "正在读取引流记录…"));
  $("traffic-target-subtitle").textContent = trafficTargetSubtitle(target, undefined);
  setBusyButton(refresh, true, "读取中…");
  try {
    const base = target.kind === "bot" ? "bots" : "channels";
    const data = await api(`/api/${base}/${encodeURIComponent(target.id)}/traffic`);
    if (seq !== state.trafficTargetSeq || !$("traffic-target-dialog").open) return;
    const orders = data.orders || [];
    $("traffic-target-subtitle").textContent = trafficTargetSubtitle(target, orders.length);
    renderTrafficTargetOrders(orders);
  } catch (error) {
    if (seq !== state.trafficTargetSeq || !$("traffic-target-dialog").open) return;
    if (error.status === 401) return;
    $("traffic-target-subtitle").textContent = trafficTargetSubtitle(target, null);
    const wrap = makeEl("div", "tg-posts-error");
    wrap.append(makeEl("p", "", error.message || "读取引流记录失败"));
    const retry = makeEl("button", "ghost small", "重试");
    retry.type = "button";
    retry.addEventListener("click", () => void loadTrafficTargetOrders());
    wrap.append(retry);
    body.replaceChildren(wrap);
  } finally {
    if (seq === state.trafficTargetSeq) setBusyButton(refresh, false);
  }
}

function renderTrafficTargetOrders(orders) {
  const body = $("traffic-target-body");
  body.replaceChildren();
  if (!orders.length) {
    const label = state.trafficTarget?.kind === "bot" ? "机器人" : "频道";
    body.append(
      makeEl("p", "tg-posts-empty", `当前${label}还没有引流记录。`)
    );
    return;
  }
  const wrap = makeEl("div", "table-wrap responsive-table");
  const table = makeEl("table", "data-table");
  const thead = document.createElement("thead");
  const headRow = document.createElement("tr");
  for (const label of ["服务", "目标", "数量", "类型", "状态", "下次下单"]) {
    headRow.append(makeEl("th", null, label));
  }
  thead.append(headRow);
  table.append(thead);
  const tbody = document.createElement("tbody");
  for (const order of orders) tbody.append(buildTrafficOrderRow(order, false));
  table.append(tbody);
  wrap.append(table);
  body.append(wrap);
}

function renderTrafficConfig() {
  const sites = $("traffic-sites-list");
  sites.replaceChildren();
  if (!state.trafficSites.length) {
    sites.append(makeEl("p", "muted small-text", "还没有上游网站。"));
  }
  for (const site of state.trafficSites) {
    const row = makeEl("div", "traffic-config-row");
    const info = makeEl("div", "traffic-config-info");
    info.append(makeEl("strong", null, site.name));
    info.append(
      makeEl(
        "span",
        "muted small-text",
        `${site.base_url}${site.api_path} · Token ${site.token_set ? "已配置" : "未配置"}`
      )
    );
    if (site.balance_error) {
      info.append(
        makeEl("span", "muted small-text danger-text", `余额：${site.balance_error}`)
      );
    } else if (site.balance !== null && site.balance !== undefined) {
      info.append(
        makeEl(
          "span",
          "muted small-text",
          `余额：${site.balance}${site.balance_currency ? ` ${site.balance_currency}` : ""}`
        )
      );
    }
    const remove = makeEl("button", "ghost danger-text small", "删除");
    remove.type = "button";
    remove.addEventListener("click", () =>
      void deleteTrafficSite(site, remove)
    );
    row.append(info, remove);
    sites.append(row);
  }

  const siteSelect = $("traffic-service-site");
  const previous = siteSelect.value;
  siteSelect.replaceChildren();
  if (!state.trafficSites.length) {
    siteSelect.append(new Option("请先添加上游网站", ""));
    siteSelect.disabled = true;
  } else {
    siteSelect.disabled = false;
    for (const site of state.trafficSites) {
      siteSelect.append(new Option(site.name, String(site.id)));
    }
    if (
      previous &&
      state.trafficSites.some((site) => String(site.id) === previous)
    ) {
      siteSelect.value = previous;
    }
  }

  const services = $("traffic-services-list");
  services.replaceChildren();
  if (!state.trafficServices.length) {
    services.append(makeEl("p", "muted small-text", "还没有下单服务。"));
  }
  for (const service of state.trafficServices) {
    const row = makeEl("div", "traffic-config-row");
    const info = makeEl("div", "traffic-config-info");
    info.append(makeEl("strong", null, service.title));
    info.append(
      makeEl(
        "span",
        "muted small-text",
        `${service.site_name} · 服务 ID ${service.service_id} · 最少 ${service.min_quantity}`
      )
    );
    const remove = makeEl("button", "ghost danger-text small", "删除");
    remove.type = "button";
    remove.addEventListener("click", () =>
      void deleteTrafficService(service, remove)
    );
    row.append(info, remove);
    services.append(row);
  }
}

function renderTrafficBalance() {
  const box = $("traffic-balance");
  if (!state.trafficSites.length) {
    box.hidden = true;
    box.textContent = "";
    return;
  }
  const parts = [];
  const errors = [];
  for (const site of state.trafficSites) {
    if (site.balance_error || site.balance === null || site.balance === undefined) {
      parts.push(`${site.name} 余额查询失败`);
      if (site.balance_error) errors.push(`${site.name}：${site.balance_error}`);
      continue;
    }
    const balance = Number(site.balance);
    const value = Number.isFinite(balance)
      ? balance.toLocaleString("zh-CN", {
          minimumFractionDigits: 2,
          maximumFractionDigits: 2,
        })
      : String(site.balance);
    parts.push(
      `${site.name} 余额 ${value}${site.balance_currency ? ` ${site.balance_currency}` : ""}`
    );
  }
  box.hidden = false;
  box.textContent = parts.join(" · ");
  box.title = errors.join("\n");
}

function renderTraffic() {
  renderTrafficBalance();
  renderTrafficServiceOptions();
  renderTrafficOrderServiceFilter();
  renderTrafficOrders();
  renderTrafficConfig();
}

async function loadTraffic(force = false) {
  if (state.trafficLoaded && !force) return;
  const button = $("traffic-refresh");
  setBusyButton(button, true, "加载中…");
  const note = $("traffic-note");
  note.hidden = true;
  try {
    const data = await api("/api/traffic");
    state.trafficSites = data.sites || [];
    state.trafficServices = data.services || [];
    state.trafficOrders = data.orders || [];
    state.trafficLoaded = true;
    renderTraffic();
  } catch (error) {
    state.trafficSites = [];
    state.trafficServices = [];
    state.trafficOrders = [];
    state.trafficLoaded = false;
    renderTraffic();
    note.hidden = false;
    note.textContent = error.message;
  } finally {
    setBusyButton(button, false);
  }
}

async function submitTrafficOrder(event) {
  event.preventDefault();
  const serviceRowId = Number($("traffic-service").value || 0);
  const link = $("traffic-link").value.trim();
  const quantity = Number($("traffic-quantity").value || 0);
  const kind = $("traffic-kind").value;
  if (!serviceRowId || !link || quantity < 1) {
    toast("请选择服务并填写目标链接和数量", "error");
    return;
  }
  const form = $("traffic-order-form");
  const button = form.querySelector("button[type=submit]");
  setBusyButton(button, true, kind === "once" ? "下单中…" : "创建中…");
  $("traffic-order-result").hidden = true;
  try {
    const order = await api("/api/traffic/orders", {
      method: "POST",
      headers: JSON_HEADERS,
      body: JSON.stringify({
        service_row_id: serviceRowId,
        target_link: link,
        quantity,
        kind,
        days: kind === "recurring" ? Number($("traffic-days").value || 1) : 1,
        daily_time: $("traffic-time").value || "10:00",
      }),
    });
    if (order.status === "failed") {
      showResult(
        $("traffic-order-result"),
        `下单失败：${order.last_error || "上游网站返回错误"}`,
        true
      );
    } else {
      toast(
        order.kind === "recurring"
          ? "周期下单任务已创建"
          : "下单成功"
      );
      $("traffic-order-result").hidden = true;
    }
    state.trafficOrderFilter =
      order.kind === "recurring" ? "recurring" : "once";
    state.trafficOrderServiceFilter = "";
    state.trafficLoaded = false;
    await loadTraffic(true);
    showTrafficTab("records");
  } catch (error) {
    showResult($("traffic-order-result"), error.message, true);
  } finally {
    setBusyButton(button, false);
  }
}

async function cancelTrafficOrder(order, button) {
  if (!window.confirm("取消这个周期下单任务？已下单的订单不会被撤销。")) {
    return;
  }
  setBusyButton(button, true, "取消中…");
  try {
    await api(`/api/traffic/orders/${encodeURIComponent(order.id)}`, {
      method: "DELETE",
    });
    toast("周期任务已取消");
    state.trafficLoaded = false;
    await loadTraffic(true);
  } catch (error) {
    toast(error.message, "error");
  } finally {
    setBusyButton(button, false);
  }
}

async function submitTrafficSite(event) {
  event.preventDefault();
  const form = $("traffic-site-form");
  const button = form.querySelector("button[type=submit]");
  setBusyButton(button, true, "添加中…");
  $("traffic-site-result").hidden = true;
  try {
    await api("/api/traffic/sites", {
      method: "POST",
      headers: JSON_HEADERS,
      body: JSON.stringify({
        name: $("traffic-site-name").value.trim(),
        base_url: $("traffic-site-url").value.trim(),
        token: $("traffic-site-token").value.trim(),
        api_path: $("traffic-site-path").value.trim() || "/api/v2",
      }),
    });
    form.reset();
    $("traffic-site-path").value = "/api/v2";
    toast("上游网站已添加");
    state.trafficLoaded = false;
    await loadTraffic(true);
  } catch (error) {
    showResult($("traffic-site-result"), error.message, true);
  } finally {
    setBusyButton(button, false);
  }
}

async function deleteTrafficSite(site, button) {
  if (
    !window.confirm(
      `删除上游网站「${site.name}」？其下服务和未执行的周期任务会一并取消。`
    )
  ) {
    return;
  }
  setBusyButton(button, true, "删除中…");
  try {
    await api(`/api/traffic/sites/${encodeURIComponent(site.id)}`, {
      method: "DELETE",
    });
    toast("上游网站已删除");
    state.trafficLoaded = false;
    await loadTraffic(true);
  } catch (error) {
    toast(error.message, "error");
  } finally {
    setBusyButton(button, false);
  }
}

async function submitTrafficService(event) {
  event.preventDefault();
  const form = $("traffic-service-form");
  const button = form.querySelector("button[type=submit]");
  setBusyButton(button, true, "添加中…");
  $("traffic-service-result").hidden = true;
  try {
    await api("/api/traffic/services", {
      method: "POST",
      headers: JSON_HEADERS,
      body: JSON.stringify({
        site_id: Number($("traffic-service-site").value || 0),
        title: $("traffic-service-title").value.trim(),
        service_id: $("traffic-service-id").value.trim(),
        min_quantity: Number($("traffic-service-min").value || 1),
      }),
    });
    form.reset();
    $("traffic-service-min").value = "1";
    toast("下单服务已添加");
    state.trafficLoaded = false;
    await loadTraffic(true);
  } catch (error) {
    showResult($("traffic-service-result"), error.message, true);
  } finally {
    setBusyButton(button, false);
  }
}

async function deleteTrafficService(service, button) {
  if (
    !window.confirm(
      `删除服务「${service.title}」？未执行的周期任务会取消。`
    )
  ) {
    return;
  }
  setBusyButton(button, true, "删除中…");
  try {
    await api(`/api/traffic/services/${encodeURIComponent(service.id)}`, {
      method: "DELETE",
    });
    toast("下单服务已删除");
    state.trafficLoaded = false;
    await loadTraffic(true);
  } catch (error) {
    toast(error.message, "error");
  } finally {
    setBusyButton(button, false);
  }
}

// ---- create Telegram Ads campaign ---------------------------------------

function releaseAdsCreatePhoto() {
  if (
    state.adsCreatePhotoObjectUrl &&
    state.adsCreatePhotoObjectUrl.startsWith("blob:")
  ) {
    URL.revokeObjectURL(state.adsCreatePhotoObjectUrl);
  }
  state.adsCreatePhotoObjectUrl = null;
  state.adsCreatePhotoFile = null;
  const input = $("ads-create-photo");
  if (input) input.value = "";
}

function setAdsCreatePhotoPreview(src) {
  const image = $("ads-create-photo-preview");
  const placeholder = $("ads-create-photo-placeholder");
  if (!image || !placeholder) return;
  if (src) {
    image.src = src;
    image.hidden = false;
    placeholder.hidden = true;
  } else {
    image.removeAttribute("src");
    image.hidden = true;
    placeholder.hidden = false;
  }
}

function selectedAdsCreateAccount() {
  const accountId = $("ads-create-account").value;
  const accounts = (state.adsOverview && state.adsOverview.accounts) || [];
  return accounts.find((account) => account.account_id === accountId) || null;
}

function updateAdsCreateCurrency() {
  const account = selectedAdsCreateAccount();
  const currency = (account && account.currency) || "账号币种";
  $("ads-create-currency").textContent = currency;
  $("ads-create-budget-currency").textContent = currency;
}

function updateAdsCreateTextCount() {
  const value = $("ads-create-text").value || "";
  $("ads-create-text-count").textContent = `${value.length} / 160`;
}

function adsChannelPhotoSrc(channel) {
  if (!channel || !channel.photo_url) return "";
  if (channel.photo_url.startsWith("data:")) return channel.photo_url;
  return `/api/ads/channel_photo?url=${encodeURIComponent(channel.photo_url)}`;
}

function adsChannelAvatar(channel, fallbackText) {
  const avatar = makeEl("span", "ads-channel-avatar");
  const fallback = makeEl("span", null, fallbackText || "TG");
  avatar.append(fallback);
  const src = adsChannelPhotoSrc(channel);
  if (src) {
    const image = makeEl("img");
    image.alt = "";
    image.hidden = true;
    image.onload = () => {
      image.hidden = false;
      fallback.hidden = true;
    };
    image.onerror = () => {
      image.remove();
      fallback.hidden = false;
    };
    image.src = src;
    avatar.append(image);
  }
  return avatar;
}

function adsChannelChip(channel) {
  const chip = makeEl("div", "ads-channel-chip");
  const fallback = channel.title || channel.channel || "TG";
  const copy = makeEl("span", "ads-channel-copy");
  copy.append(makeEl("strong", null, channel.title || channel.channel || "频道"));
  if (channel.username) {
    copy.append(makeEl("span", null, `@${channel.username}`));
  } else if (channel.channel) {
    copy.append(makeEl("span", null, channel.channel));
  }
  chip.append(adsChannelAvatar(channel, fallback.slice(0, 1)), copy);
  return chip;
}

function adsChannelErrorChip(error) {
  const chip = makeEl("div", "ads-channel-chip error");
  const copy = makeEl("span", "ads-channel-copy");
  copy.append(makeEl("strong", null, error.channel || "频道"));
  copy.append(makeEl("span", null, error.message || "无法解析"));
  chip.append(adsChannelAvatar(null, "!"), copy);
  return chip;
}

function isTelegramChannelLink(value) {
  return (
    Boolean(value) &&
    (/^@[A-Za-z][A-Za-z0-9_]*$/.test(value) ||
      /^(?:https?:\/\/)?(?:www\.)?(?:t\.me|telegram\.me|telegram\.dog)\//i.test(
        value
      ))
  );
}

function promoteHandleFromUrl(value) {
  const match = String(value || "").match(
    /(?:^@|(?:t\.me|telegram\.me|telegram\.dog)\/)([A-Za-z][A-Za-z0-9_]*)/i
  );
  return match ? `@${match[1]}` : "";
}

function isBotPromoteUrl(value) {
  const handle = promoteHandleFromUrl(value);
  return Boolean(handle && handle.toLowerCase().endsWith("bot"));
}

function renderAdsCreateChannels() {
  const promoteBox = $("ads-create-promote-channel");
  const promoteUrl = $("ads-create-url").value.trim();
  promoteBox.replaceChildren();
  promoteBox.hidden = true;
  promoteBox.classList.remove("error");

  if (promoteUrl && state.adsCreateChannelsLoading) {
    promoteBox.hidden = false;
    promoteBox.textContent = "正在解析推广链接…";
  } else if (state.adsCreatePromoteError) {
    promoteBox.hidden = false;
    promoteBox.classList.add("error");
    promoteBox.textContent = state.adsCreatePromoteError.message;
  } else if (state.adsCreatePromoteChannel) {
    promoteBox.hidden = false;
    promoteBox.append(adsChannelChip(state.adsCreatePromoteChannel));
  } else if (promoteUrl && !isTelegramChannelLink(promoteUrl)) {
    promoteBox.hidden = false;
    promoteBox.textContent = "非 t.me 频道链接不解析头像；广告仍可使用网站链接。";
  }

  const status = $("ads-create-channels-status");
  const list = $("ads-create-channels-list");
  const channelsValue = $("ads-create-channels").value.trim();
  status.replaceChildren();
  status.classList.remove("error");
  list.replaceChildren();
  status.hidden = true;
  list.hidden = true;
  if (!channelsValue) return;

  if (state.adsCreateChannelsLoading) {
    status.hidden = false;
    status.textContent = "正在解析目标频道…";
    return;
  }
  if (state.adsCreateTargetErrors.length) {
    status.hidden = false;
    status.classList.add("error");
    status.textContent = `有 ${state.adsCreateTargetErrors.length} 个目标频道无法解析：`;
  } else if (state.adsCreateTargetChannels.length) {
    status.hidden = false;
    status.textContent = `已解析 ${state.adsCreateTargetChannels.length} 个目标频道：`;
  }
  if (
    state.adsCreateTargetChannels.length ||
    state.adsCreateTargetErrors.length
  ) {
    list.hidden = false;
    for (const channel of state.adsCreateTargetChannels) {
      list.append(adsChannelChip(channel));
    }
    for (const error of state.adsCreateTargetErrors) {
      list.append(adsChannelErrorChip(error));
    }
  }
}

function updateAdsCreatePreview() {
  updateAdsCreateTextCount();
  const text = $("ads-create-text").value.trim();
  const url = $("ads-create-url").value.trim();
  // The preview mirrors the promoted channel/bot, so it only depends on the
  // ad text and promotion URL.  Target-channel eligibility is separate.
  const ready = Boolean(text && url);
  const card = $("ads-create-preview-card");
  card.hidden = !ready;
  if (!ready) return;

  const hasPhoto = Boolean(state.adsCreatePhotoObjectUrl);
  const image = $("ads-create-preview-image");
  if (hasPhoto) {
    image.src = state.adsCreatePhotoObjectUrl;
    image.hidden = false;
  } else {
    image.removeAttribute("src");
    image.hidden = true;
  }

  const avatar = $("ads-create-preview-avatar");
  const avatarImage = $("ads-create-preview-avatar-image");
  const avatarFallback = $("ads-create-preview-avatar-fallback");
  const showUserpic =
    !hasPhoto &&
    $("ads-create-picture-toggle").checked &&
    isTelegramChannelLink(url);
  avatar.hidden = !showUserpic;
  if (showUserpic) {
    const channel = state.adsCreatePromoteChannel;
    const src = adsChannelPhotoSrc(channel);
    const title = (channel && channel.title) || "TG";
    avatarFallback.textContent = title.slice(0, 1);
    avatarImage.onload = () => {
      avatarImage.hidden = false;
      avatarFallback.hidden = true;
    };
    avatarImage.onerror = () => {
      avatarImage.hidden = true;
      avatarImage.removeAttribute("src");
      avatarFallback.hidden = false;
    };
    if (src) {
      avatarImage.src = src;
      avatarImage.hidden = false;
      avatarFallback.hidden = true;
    } else {
      avatarImage.hidden = true;
      avatarImage.removeAttribute("src");
      avatarFallback.hidden = false;
    }
  } else {
    avatarImage.hidden = true;
    avatarImage.removeAttribute("src");
  }

  const promote = state.adsCreatePromoteChannel;
  const handle = promoteHandleFromUrl(url);
  const kind = promote
    ? promote.kind || "channel"
    : isBotPromoteUrl(url)
      ? "bot"
      : isTelegramChannelLink(url)
        ? "channel"
        : "site";
  const title =
    (promote && (promote.title || promote.channel)) ||
    handle ||
    "推广频道";
  $("ads-create-preview-chat").classList.toggle("is-bot", kind === "bot");
  $("ads-create-preview-title").textContent = title;
  $("ads-create-preview-text").textContent = text;
  const cta = $("ads-create-preview-url");
  cta.textContent =
    kind === "bot"
      ? "VIEW BOT"
      : kind === "site"
        ? "VIEW SITE"
        : "VIEW CHANNEL";
  cta.hidden = false;
}

function resetAdsCreateChannels() {
  if (state.adsCreateChannelResolveTimer) {
    window.clearTimeout(state.adsCreateChannelResolveTimer);
    state.adsCreateChannelResolveTimer = null;
  }
  state.adsCreateChannelResolveSeq += 1;
  state.adsCreatePromoteChannel = null;
  state.adsCreatePromoteError = null;
  state.adsCreateTargetChannels = [];
  state.adsCreateTargetErrors = [];
  state.adsCreateChannelsLoading = false;
  renderAdsCreateChannels();
  updateAdsCreatePreview();
}

function scheduleAdsCreateChannelResolve() {
  if (state.adsCreateChannelResolveTimer) {
    window.clearTimeout(state.adsCreateChannelResolveTimer);
  }
  state.adsCreateChannelResolveSeq += 1;
  const promoteUrl = $("ads-create-url").value.trim();
  const channels = $("ads-create-channels").value.trim();
  if (!promoteUrl && !channels) {
    resetAdsCreateChannels();
    return;
  }
  state.adsCreatePromoteChannel = null;
  state.adsCreatePromoteError = null;
  state.adsCreateTargetChannels = [];
  state.adsCreateTargetErrors = [];
  state.adsCreateChannelsLoading = true;
  renderAdsCreateChannels();
  updateAdsCreatePreview();
  state.adsCreateChannelResolveTimer = window.setTimeout(
    () => void resolveAdsCreateChannels(),
    550
  );
}

async function resolveAdsCreateChannels() {
  state.adsCreateChannelResolveTimer = null;
  const account = selectedAdsCreateAccount();
  const promoteUrl = $("ads-create-url").value.trim();
  const channels = $("ads-create-channels").value.trim();
  const seq = state.adsCreateChannelResolveSeq;
  if (!promoteUrl && !channels) {
    resetAdsCreateChannels();
    return;
  }
  if (!account) {
    state.adsCreateChannelsLoading = false;
    renderAdsCreateChannels();
    updateAdsCreatePreview();
    return;
  }
  state.adsCreateChannelsLoading = true;
  renderAdsCreateChannels();
  updateAdsCreatePreview();
  try {
    const data = await api("/api/ads/channels/resolve", {
      method: "POST",
      headers: JSON_HEADERS,
      body: JSON.stringify({
        account_id: account.account_id,
        promote_url: promoteUrl,
        channels,
      }),
    });
    if (seq !== state.adsCreateChannelResolveSeq) return;
    state.adsCreatePromoteChannel = data.promote || null;
    state.adsCreatePromoteError = data.promote_error || null;
    state.adsCreateTargetChannels = data.targets || [];
    state.adsCreateTargetErrors = data.target_errors || [];
  } catch (error) {
    if (seq !== state.adsCreateChannelResolveSeq) return;
    state.adsCreatePromoteChannel = null;
    state.adsCreatePromoteError = null;
    state.adsCreateTargetChannels = [];
    const body = { channel: channels || promoteUrl, code: error.code, message: error.message };
    state.adsCreateTargetErrors = channels ? [body] : [];
    state.adsCreatePromoteError = channels ? null : body;
  } finally {
    if (seq === state.adsCreateChannelResolveSeq) {
      state.adsCreateChannelsLoading = false;
      renderAdsCreateChannels();
      updateAdsCreatePreview();
    }
  }
}

function renderAdsCreateAccounts(accounts) {
  const select = $("ads-create-account");
  select.replaceChildren();
  for (const account of accounts) {
    const option = makeEl(
      "option",
      null,
      `${account.title} · ${account.currency || "—"} · ${account.account_id.slice(-6)}`
    );
    option.value = account.account_id;
    select.append(option);
  }
}

async function openAdsCreateDialog() {
  if (!state.adsOverview) {
    await loadAds();
  }
  await ensurePortalAdminLoaded();
  updateAdsCreateFactorHint();
  const accounts = (state.adsOverview && state.adsOverview.accounts) || [];
  if (!accounts.length) {
    toast("请先添加有效的 Ads API token，或先刷新投流账号", "error");
    return;
  }
  releaseAdsCreatePhoto();
  $("ads-create-form").reset();
  renderAdsCreateAccounts(accounts);
  $("ads-create-result").hidden = true;
  $("ads-create-photo").disabled = false;
  setAdsCreatePhotoPreview(null);
  resetAdsCreateChannels();
  updateAdsCreateCurrency();
  updateAdsCreatePreview();
  $("ads-create-panel").hidden = false;
  $("ads-table-wrap").hidden = true;
  $("ads-create-open").hidden = true;
  $("ads-create-panel").scrollIntoView({ behavior: "smooth", block: "start" });
}

function closeAdsCreateDialog() {
  if (state.adsCreateChannelResolveTimer) {
    window.clearTimeout(state.adsCreateChannelResolveTimer);
    state.adsCreateChannelResolveTimer = null;
  }
  state.adsCreateChannelResolveSeq += 1;
  state.adsCreateChannelsLoading = false;
  releaseAdsCreatePhoto();
  $("ads-create-panel").hidden = true;
  $("ads-table-wrap").hidden = false;
  $("ads-create-open").hidden = false;
}

async function handleAdsCreatePhoto() {
  const input = $("ads-create-photo");
  const file = input.files[0];
  releaseAdsCreatePhoto();
  if (!file) {
    setAdsCreatePhotoPreview(null);
    updateAdsCreatePreview();
    return;
  }
  if (!file.type.startsWith("image/")) {
    toast("请选择图片文件", "error");
    input.value = "";
    updateAdsCreatePreview();
    return;
  }
  if (file.size > 10 * 1024 * 1024) {
    toast("广告原图不能超过 10 MB", "error");
    input.value = "";
    updateAdsCreatePreview();
    return;
  }
  const submit = $("ads-create-submit");
  input.disabled = true;
  submit.disabled = true;
  try {
    const cropped = await cropDescriptionPicture(file);
    state.adsCreatePhotoFile = cropped;
    state.adsCreatePhotoObjectUrl = URL.createObjectURL(cropped);
    setAdsCreatePhotoPreview(state.adsCreatePhotoObjectUrl);
    updateAdsCreatePreview();
  } catch (error) {
    toast(error.message, "error");
    input.value = "";
    setAdsCreatePhotoPreview(null);
    updateAdsCreatePreview();
  } finally {
    input.disabled = false;
    submit.disabled = false;
  }
}

async function submitAdsCreate(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const account = selectedAdsCreateAccount();
  if (!account) {
    toast("请选择广告账号", "error");
    return;
  }
  const title = $("ads-create-title").value.trim();
  const text = $("ads-create-text").value.trim();
  const url = $("ads-create-url").value.trim();
  const channels = $("ads-create-channels").value.trim();
  const cpm = Number($("ads-create-cpm").value);
  const budget = Number($("ads-create-budget").value);
  const createStatus = $("ads-create-status").value;
  const isPaused = createStatus !== "active";
  const submitForReview = createStatus !== "draft";
  const showUserpic =
    $("ads-create-picture-toggle").checked &&
    !state.adsCreatePhotoFile &&
    isTelegramChannelLink(url);
  if (!title || !text || !url || !channels) {
    toast("请填写标题、文案、推广链接和目标频道", "error");
    return;
  }
  if (/[\r\n]/.test(title)) {
    toast("广告标题不能包含换行", "error");
    return;
  }
  if (/[\r\n]/.test(text)) {
    toast("广告文案不能包含换行，请使用空格代替", "error");
    return;
  }
  if (!/^(https?:\/\/|tg:\/\/)/i.test(url)) {
    toast("推广链接必须以 https://、http:// 或 tg:// 开头", "error");
    return;
  }
  if (new TextEncoder().encode(title).length > 128) {
    toast("广告标题不能超过 128 字节（约 42 个汉字）", "error");
    return;
  }
  if (text.length > 160) {
    toast("广告文案不能超过 160 个字符", "error");
    return;
  }
  if (!Number.isFinite(cpm) || cpm <= 0) {
    toast("CPM 必须大于 0", "error");
    return;
  }
  if (!Number.isFinite(budget) || budget < 0) {
    toast("初始预算不能为负数", "error");
    return;
  }
  if (submitForReview && budget <= 0) {
    toast("要提交审核，初始预算必须大于 0", "error");
    return;
  }
  if (state.adsCreateChannelsLoading) {
    toast("正在解析目标频道，请稍候", "error");
    return;
  }
  if (state.adsCreateTargetErrors.length) {
    toast(state.adsCreateTargetErrors[0].message, "error");
    return;
  }
  if (!state.adsCreateTargetChannels.length) {
    toast("请填写并等待目标频道解析完成", "error");
    return;
  }
  await ensurePortalAdminLoaded();
  const factor = portalOrderFactor();
  const upstreamCpm = cpm * factor;
  const upstreamBudget = budget * factor;
  const actionText =
    createStatus === "active"
      ? "创建广告、划拨初始预算并提交 Telegram 审核"
      : createStatus === "on_hold"
        ? "创建 On Hold 广告、提交审核（审核通过后保持暂停）"
        : "创建广告（暂不提交审核）";
  if (
    !window.confirm(
      `${actionText}？\n账号：${account.title}\n用户价预算：${budget} → 实际下单：${upstreamBudget} ${account.currency || ""}\n用户价 CPM：${cpm} → 实际下单：${upstreamCpm}\n${
        state.adsCreatePhotoFile
          ? "图片：自定义 640×360 图片"
          : showUserpic
            ? "图片：推广频道/机器人头像"
            : "图片：不显示"
      }\n目标频道：${state.adsCreateTargetChannels.length} 个`
    )
  ) {
    return;
  }
  const payload = new FormData();
  payload.append("title", title);
  payload.append("text", text);
  payload.append("promote_url", url);
  payload.append("channels", channels);
  payload.append("cpm", String(cpm));
  payload.append("initial_budget", String(budget));
  payload.append("pricing_scale", "user");
  payload.append("is_paused", isPaused ? "true" : "false");
  payload.append("submit_for_review", submitForReview ? "true" : "false");
  payload.append("show_userpic", showUserpic ? "true" : "false");
  const frequency = $("ads-create-frequency").value;
  if (frequency) payload.append("impression_frequency", frequency);
  if (state.adsCreatePhotoFile) {
    payload.append("photo", state.adsCreatePhotoFile);
  }
  withBusy(form, true);
  try {
    const ad = await api(
      `/api/ads/accounts/${encodeURIComponent(account.account_id)}/ads`,
      { method: "POST", body: payload }
    );
    closeAdsCreateDialog();
    toast(`投流已创建：${ad.status_label || ad.status || "已创建"}`);
    await loadAds(true);
  } catch (error) {
    showResult($("ads-create-result"), error.message, true);
  } finally {
    withBusy(form, false);
  }
}


// ---- AI image generation -------------------------------------------------

const AI_TARGETS = {
  bot_avatar: {
    label: "机器人头像",
    size: "512x512",
    width: 512,
    height: 512,
    aspect: "1:1",
    note: "圆形显示",
  },
  channel_avatar: {
    label: "频道头像",
    size: "512x512",
    width: 512,
    height: 512,
    aspect: "1:1",
    note: "圆形显示",
  },
  bot_landing: {
    label: "机器人落地页图",
    size: "640x360",
    width: 640,
    height: 360,
    aspect: "16:9",
    note: "16:9",
  },
  ad_photo: {
    label: "推广图",
    size: "640x360",
    width: 640,
    height: 360,
    aspect: "16:9",
    note: "16:9",
  },
};

const AI_STYLES = {
  avatar: [
    ["logo", "极简徽标"],
    ["letter", "文字徽章"],
    ["3d", "3D 图标"],
    ["mascot", "卡通 IP"],
    ["geometric", "几何抽象"],
    ["guochao", "国潮印章"],
    ["neon", "霓虹符号"],
    ["gradient", "渐变徽章"],
    ["line", "单线极简"],
    ["clay", "黏土质感"],
    ["pixel", "像素图标"],
    ["watercolor", "水彩手绘"],
    ["anime", "二次元"],
    ["sticker", "贴纸风"],
    ["metallic", "金属徽章"],
  ],
  banner: [
    ["tech", "科技未来"],
    ["minimal", "简约高级"],
    ["3d", "3D 质感"],
    ["neon", "霓虹赛博"],
    ["guochao", "国潮东方"],
    ["photo", "写实摄影"],
    ["illustration", "手绘插画"],
    ["flat", "扁平插画"],
    ["gradient", "渐变玻璃"],
    ["ink", "水墨国风"],
    ["retro", "复古海报"],
    ["pixel", "像素风"],
    ["clay", "黏土 3D"],
    ["luxury", "黑金轻奢"],
    ["anime", "二次元"],
    ["watercolor", "水彩手绘"],
    ["isometric", "等距 3D"],
  ],
};

const AI_LAYOUTS = {
  avatar: [
    ["center", "居中徽标"],
    ["ring", "文字环绕"],
    ["stacked", "图形在上"],
    ["monogram", "单字徽章"],
    ["badge", "徽章底板"],
    ["orbit", "星环环绕"],
    ["offset", "对角错位"],
    ["grid", "网格分区"],
  ],
  banner: [
    ["center", "居中聚焦"],
    ["left", "左文右图"],
    ["right", "右文左图"],
    ["top", "上文下图"],
    ["bottom", "上图下文"],
    ["diagonal", "对角动势"],
    ["emblem", "徽章居中"],
    ["frame", "画框构图"],
    ["split", "左右分屏"],
    ["band", "底部横幅"],
    ["corner", "角落标题"],
  ],
};

function aiMode(target) {
  return AI_TARGETS[target]?.aspect === "1:1" ? "avatar" : "banner";
}

function renderAiChoices(target, style, layout, showText = true) {
  const mode = aiMode(target);
  const allowText = mode !== "avatar" || showText;
  const styleOptions = AI_STYLES[mode].filter(
    ([value]) => allowText || value !== "letter"
  );
  const layoutOptions = AI_LAYOUTS[mode].filter(
    ([value]) => allowText || !["ring", "monogram"].includes(value)
  );
  for (const [containerId, name, options, selected] of [
    ["ai-image-style-options", "ai-style", styleOptions, style],
    ["ai-image-layout-options", "ai-layout", layoutOptions, layout],
  ]) {
    const container = $(containerId);
    const chosen = options.some(([value]) => value === selected)
      ? selected
      : options[0][0];
    container.replaceChildren();
    for (const [value, label] of options) {
      const item = makeEl("label", "ai-chip");
      const input = document.createElement("input");
      input.type = "radio";
      input.name = name;
      input.value = value;
      input.checked = value === chosen;
      item.append(input, makeEl("span", null, label));
      container.append(item);
    }
  }
}

function aiDefaultTitle(target) {
  let value = "";
  if (target === "bot_avatar" || target === "bot_landing") {
    const bot = state.currentBot;
    value = (bot && (bot.name || bot.username)) || "";
  } else if (target === "channel_avatar") {
    const channel = state.currentChannel;
    value = (channel && (channel.title || channel.username)) || "";
  } else {
    const promote = state.adsCreatePromoteChannel;
    value =
      (promote && (promote.title || promote.channel)) ||
      promoteHandleFromUrl(
        $("ads-create-url") ? $("ads-create-url").value : ""
      ).replace(/^@/, "") ||
      "";
  }
  return String(value).slice(0, 30);
}

async function loadAiConfig() {
  try {
    state.aiConfig = await api("/api/ai/config");
    $("ai-config-result").hidden = true;
    renderAiConfig();
    if ($("ai-image-dialog").open) {
      renderAiProviderOptions();
      updateAiConfigHint();
    }
  } catch (error) {
    showResult($("ai-config-result"), error.message, true);
    if ($("ai-image-dialog").open && !state.aiConfig) {
      $("ai-image-status").textContent = "AI 服务不可用，请检查服务日志或 SQLite 数据库。";
    }
  }
}

function aiProviderItems() {
  const config = state.aiConfig;
  return Object.values(config?.providers || {});
}

function aiProviderItem(provider) {
  return (state.aiConfig?.providers || {})[provider] || null;
}

function renderAiConfig() {
  const config = state.aiConfig;
  if (!config) return;
  const items = aiProviderItems();
  const providerSelect = $("ai-config-provider");
  const previous =
    state.aiConfigProvider || providerSelect.value || config.default_provider;
  providerSelect.replaceChildren();
  for (const item of items) {
    const option = makeEl(
      "option",
      null,
      `${item.label}${item.configured ? "" : "（未配置）"}`
    );
    option.value = item.provider;
    providerSelect.append(option);
  }
  const chosen = items.some((item) => item.provider === previous)
    ? previous
    : config.default_provider || items[0]?.provider || "";
  providerSelect.value = chosen;
  state.aiConfigProvider = chosen;

  const statusList = $("ai-config-status-list");
  statusList.replaceChildren();
  for (const item of items) {
    const badge = makeEl(
      "span",
      `badge ${item.configured ? "ok" : "warn"}`,
      `${item.label} · ${item.configured ? "已配置" : "未配置"}`
    );
    statusList.append(badge);
  }
  updateAiConfigProviderView();
  accountTypeMeta();
  if ($("ai-image-dialog").open) renderAiProviderOptions();
}

function updateAiConfigProviderView() {
  const provider = $("ai-config-provider").value;
  const item = aiProviderItem(provider);
  if (!item) return;
  state.aiConfigProvider = provider;
  const badge = $("ai-config-badge");
  badge.textContent = item.configured ? "已配置" : "未配置";
  badge.classList.toggle("ok", Boolean(item.configured));
  badge.classList.toggle("warn", !item.configured);
  $("ai-config-token-label").textContent = `${item.label} API Token`;
  $("ai-config-token").placeholder = `粘贴 ${item.label} 的 API Token`;
  const model = item.model || "—";
  const source = $("ai-config-source");
  if (item.source === "database") {
    source.textContent = `Token 来源：本机保存 · 模型 ${model}`;
  } else if (item.source === "environment") {
    source.textContent = `Token 来源：环境变量 · 模型 ${model}`;
  } else {
    source.textContent = `尚未配置 Token · 模型 ${model}`;
  }
  const link = $("ai-config-token-link");
  if (item.token_url) link.href = item.token_url;
  const activationLink = $("ai-config-activation-link");
  const activationNote = $("ai-config-note");
  const activationUrl = item.activation_url || "";
  activationLink.hidden = !activationUrl;
  activationNote.hidden = !activationUrl;
  if (activationUrl) activationLink.href = activationUrl;
  $("ai-config-clear").disabled = item.source !== "database";
}

function renderAiProviderOptions() {
  const select = $("ai-image-provider");
  if (!select) return;
  const items = aiProviderItems().filter((item) => item.configured);
  const previous = state.aiProvider;
  select.replaceChildren();
  if (!items.length) {
    const option = makeEl("option", null, "未配置生图服务");
    option.value = "";
    select.append(option);
    select.disabled = true;
    state.aiProvider = "";
    updateAiTextControls();
    return;
  }
  for (const item of items) {
    const option = makeEl("option", null, item.label);
    option.value = item.provider;
    select.append(option);
  }
  const defaultProvider = state.aiConfig?.default_provider;
  const chosen = items.some((item) => item.provider === previous)
    ? previous
    : items.some((item) => item.provider === defaultProvider)
      ? defaultProvider
      : items[0].provider;
  select.value = chosen;
  select.disabled = items.length <= 1 || state.aiGenerating;
  state.aiProvider = chosen;
  updateAiTextControls();
}

async function submitAiConfig(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const provider = $("ai-config-provider").value;
  const item = aiProviderItem(provider);
  const token = $("ai-config-token").value.trim();
  if (!item) {
    toast("请选择生图服务", "error");
    return;
  }
  if (!token) {
    toast(`请输入 ${item.label} 的 API Token`, "error");
    return;
  }
  const button = $("ai-config-form").querySelector('button[type="submit"]');
  setBusyButton(button, true, "保存中…");
  try {
    state.aiConfig = await api("/api/ai/config", {
      method: "POST",
      headers: JSON_HEADERS,
      body: JSON.stringify({ provider, token }),
    });
    $("ai-config-token").value = "";
    $("ai-config-result").hidden = true;
    renderAiConfig();
    if ($("ai-image-dialog").open) {
      renderAiProviderOptions();
      updateAiConfigHint();
    }
    toast(`${item.label} Token 已保存`);
  } catch (error) {
    showResult($("ai-config-result"), error.message, true);
  } finally {
    setBusyButton(button, false);
  }
}

async function clearAiConfig() {
  const provider = $("ai-config-provider").value;
  const item = aiProviderItem(provider);
  if (!item || item.source !== "database") return;
  if (!window.confirm(`清除本机保存的 ${item.label} Token？`)) return;
  const button = $("ai-config-clear");
  setBusyButton(button, true, "清除中…");
  try {
    state.aiConfig = await api(
      `/api/ai/config?provider=${encodeURIComponent(provider)}`,
      { method: "DELETE" }
    );
    $("ai-config-result").hidden = true;
    renderAiConfig();
    if ($("ai-image-dialog").open) {
      renderAiProviderOptions();
      updateAiConfigHint();
    }
    toast(`已清除 ${item.label} Token`);
  } catch (error) {
    showResult($("ai-config-result"), error.message, true);
  } finally {
    setBusyButton(button, false);
    const current = aiProviderItem($("ai-config-provider").value);
    if (current) button.disabled = current.source !== "database";
  }
}

function setAiImagePreview(src) {
  const image = $("ai-image-preview");
  const placeholder = $("ai-image-placeholder");
  image.onload = () => {
    image.hidden = false;
    placeholder.hidden = true;
  };
  image.onerror = () => {
    image.hidden = true;
    image.removeAttribute("src");
    placeholder.hidden = false;
  };
  if (src) {
    image.src = src;
    image.hidden = false;
    placeholder.hidden = true;
  } else {
    image.removeAttribute("src");
    image.hidden = true;
    placeholder.hidden = false;
  }
}

function aiSelectedColor() {
  const custom = document.querySelector(
    'input[name="ai-color"][value="custom"]'
  );
  if (custom && custom.checked) return $("ai-image-custom-color").value;
  const checked = document.querySelector('input[name="ai-color"]:checked');
  return checked ? checked.value : "auto";
}

function updateAiConfigHint() {
  if (state.aiGenerating || state.aiGeneration) return;
  const status = $("ai-image-status");
  if (!state.aiConfig) {
    status.textContent = "正在检查 AI 配置…";
    return;
  }
  const provider = $("ai-image-provider").value;
  const item = aiProviderItem(provider);
  if (!item || !item.configured) {
    status.textContent =
      "尚未选择可用的生图服务，请到 账号管理 → AI 生图 保存 Token。";
  } else {
    status.textContent = "";
  }
}

function updateAiTextControls() {
  const isAvatar = aiMode(state.aiTarget) === "avatar";
  const showText = $("ai-image-show-text").checked;
  const provider = $("ai-image-provider")?.value || state.aiProvider;
  const isSeedream = provider === "seedream";
  $("ai-image-show-text-label").textContent = isAvatar
    ? "在头像中显示品牌文字"
    : "在图片中显示大标题和小标题";
  $("ai-image-title-label").textContent = isAvatar
    ? "品牌文字"
    : "大标题";
  $("ai-image-title-field").hidden = !showText;
  $("ai-image-subtitle-field").hidden = !showText || isAvatar;
  $("ai-image-title").required = showText;
  $("ai-image-subtitle").required = false;
  $("ai-image-title-grid").classList.toggle(
    "is-single",
    !showText || isAvatar
  );
  if (!showText) {
    $("ai-image-text-note").textContent = isAvatar
      ? "默认生成纯图形 Logo，不显示文字。请在“画面内容”里描述图形元素，例如茶壶、叶子、圆形徽章。"
      : "生成无文字主视觉，标题不在图片中显示。可在“画面内容”里描述主体和场景。";
  } else if (isSeedream) {
    $("ai-image-text-note").textContent =
      "Seedream 会直接在图片中绘制标题文字；中文仍可能出错，可以多次生成或切换到 CogView 后用网页排版。";
  } else {
    $("ai-image-text-note").textContent =
      "CogView 只生成无文字画面；标题由网页排版，中文笔画准确。请在“画面内容”里描述主体或图标元素。";
  }
  if (state.aiTarget) {
    const selectedStyle = (
      document.querySelector('input[name="ai-style"]:checked') || {}
    ).value;
    const selectedLayout = (
      document.querySelector('input[name="ai-layout"]:checked') || {}
    ).value;
    renderAiChoices(
      state.aiTarget,
      selectedStyle || (isAvatar ? "logo" : "tech"),
      selectedLayout || "center",
      showText
    );
  }
}

function openAiImageDialog(target) {
  const info = AI_TARGETS[target];
  if (!info) return;
  state.aiTarget = target;
  state.aiVariation = 0;
  state.aiGeneration = null;
  state.aiGenerating = false;
  state.aiRequestSeq += 1;
  $("ai-image-form").reset();
  const mode = aiMode(target);
  const isAvatar = mode === "avatar";
  $("ai-image-target").value = target;
  $("ai-image-target-label").textContent =
    `${info.label} · ${info.size.replace("x", "×")} · ${info.note}`;
  $("ai-image-show-text").checked = !isAvatar;
  $("ai-image-title").maxLength = isAvatar ? 12 : 30;
  $("ai-image-title").placeholder = isAvatar
    ? "例如：同城茶社（2–6 个字最佳）"
    : "例如：同城喝茶交流";
  $("ai-image-extra").placeholder = isAvatar
    ? "例如：茶壶图标、茶叶、圆形徽章、极简线条、留白"
    : "例如：城市夜景、茶文化、霓虹光效、人物剪影、留出左侧空间";
  const title = aiDefaultTitle(target);
  $("ai-image-title").value = isAvatar ? title.slice(0, 12) : title;
  $("ai-image-size-hint").textContent = isAvatar
    ? "最终输出 512×512 JPG，圆形显示；默认不显示文字。每次生成会消耗所选服务的额度。"
    : "最终输出 640×360 JPG；生成后会自动缩放并居中裁剪。每次生成会消耗所选服务的额度。";
  $("ai-image-style-legend").textContent = isAvatar ? "头像风格" : "图片风格";
  $("ai-image-layout-legend").textContent = isAvatar ? "构图" : "布局";
  state.aiProvider = state.aiConfig?.default_provider || "";
  if (state.aiConfig) renderAiProviderOptions();
  renderAiChoices(
    target,
    isAvatar ? "logo" : "tech",
    "center",
    !isAvatar
  );
  updateAiTextControls();
  $("ai-image-frame").classList.toggle("is-banner", info.aspect !== "1:1");
  $("ai-image-prompt-wrap").hidden = true;
  $("ai-image-prompt").textContent = "";
  $("ai-image-use").disabled = true;
  $("ai-image-regenerate").disabled = true;
  $("ai-image-result").hidden = true;
  $("ai-image-status").textContent = "";
  setAiImagePreview(null);
  $("ai-image-dialog").showModal();
  void loadAiConfig();
}

function closeAiImageDialog() {
  state.aiRequestSeq += 1;
  $("ai-image-dialog").close();
}

async function generateAiImage() {
  const target = state.aiTarget;
  const info = AI_TARGETS[target];
  if (!info) return;
  const isAvatar = aiMode(target) === "avatar";
  const showText = $("ai-image-show-text").checked;
  const title = $("ai-image-title").value.trim();
  const provider = $("ai-image-provider").value;
  const providerItem = aiProviderItem(provider);
  if (showText && !title) {
    toast(isAvatar ? "请填写品牌文字，或取消显示文字" : "请填写大标题，或取消文字排版", "error");
    $("ai-image-title").focus();
    return;
  }
  if (!providerItem || !providerItem.configured) {
    showResult(
      $("ai-image-result"),
      "尚未选择可用的生图服务，请到 账号管理 → AI 生图 保存 Token。",
      true
    );
    return;
  }
  const layout = (
    document.querySelector('input[name="ai-layout"]:checked') || {}
  ).value || "center";
  const themeColor = aiSelectedColor();
  const payload = {
    provider,
    target,
    title: showText ? title : "",
    subtitle:
      showText && !isAvatar
        ? $("ai-image-subtitle").value.trim()
        : "",
    theme_color: themeColor,
    style: (
      document.querySelector('input[name="ai-style"]:checked') || {}
    ).value || (isAvatar ? "logo" : "tech"),
    layout,
    extra: $("ai-image-extra").value.trim(),
    show_text: showText,
    variation: state.aiVariation,
  };
  const generate = $("ai-image-generate");
  const regenerate = $("ai-image-regenerate");
  const use = $("ai-image-use");
  const originalLabel = generate.textContent;
  const seq = state.aiRequestSeq + 1;
  state.aiRequestSeq = seq;
  state.aiGenerating = true;
  $("ai-image-provider").disabled = true;
  generate.disabled = true;
  generate.textContent = "生成中…";
  regenerate.disabled = true;
  use.disabled = true;
  $("ai-image-result").hidden = true;
  $("ai-image-status").textContent =
    `正在调用 ${providerItem.label || provider}，约需 10–60 秒…`;
  try {
    const data = await api("/api/ai/generate", {
      method: "POST",
      headers: JSON_HEADERS,
      body: JSON.stringify(payload),
    });
    if (seq !== state.aiRequestSeq || state.aiTarget !== target) return;
    let previewUrl = data.data_url;
    try {
      previewUrl = await composeAiImage(
        data.data_url,
        info,
        {
          textMode: data.text_mode,
          title: showText ? title : "",
          subtitle:
            showText && !isAvatar
              ? $("ai-image-subtitle").value.trim()
              : "",
          layout,
          themeColor,
          showText,
          isAvatar,
        }
      );
    } catch (error) {
      toast("图片已生成，但排版预览失败，已使用原始图片", "warn");
    }
    if (seq !== state.aiRequestSeq || state.aiTarget !== target) return;
    data.data_url = previewUrl;
    data.media_type = "image/jpeg";
    data.size = info.size;
    state.aiGeneration = data;
    setAiImagePreview(data.data_url);
    $("ai-image-prompt").textContent = data.prompt || "";
    $("ai-image-prompt-wrap").hidden = !data.prompt;
    $("ai-image-status").textContent =
      `已生成 · ${data.provider_label || providerItem.label} · ${String(data.size || "").replace("x", "×")}`;
    use.disabled = false;
    regenerate.disabled = false;
    if (window.matchMedia("(max-width: 900px)").matches) {
      const panel = $("ai-image-preview").closest(".ai-image-preview-panel");
      if (panel) panel.scrollIntoView({ behavior: "smooth", block: "center" });
    }
  } catch (error) {
    if (seq !== state.aiRequestSeq) return;
    showResult($("ai-image-result"), error.message, true);
    $("ai-image-status").textContent =
      error.code === "AI_NOT_CONFIGURED"
        ? "请先配置智谱 Token。"
        : "生成失败，可以调整选项后重试。";
    if (state.aiGeneration) {
      use.disabled = false;
      regenerate.disabled = false;
    }
    if (error.code === "AI_NOT_CONFIGURED") void loadAiConfig();
  } finally {
    if (seq === state.aiRequestSeq) {
      state.aiGenerating = false;
      $("ai-image-provider").disabled =
        aiProviderItems().filter((item) => item.configured).length <= 1;
      generate.disabled = false;
      generate.textContent = originalLabel;
    }
  }
}

function regenerateAiImage() {
  if (!state.aiTarget) return;
  state.aiVariation += 1;
  void generateAiImage();
}

function canvasAccent(color) {
  if (!/^#[0-9a-f]{6}$/i.test(color || "")) return "#ffffff";
  const red = parseInt(color.slice(1, 3), 16);
  const green = parseInt(color.slice(3, 5), 16);
  const blue = parseInt(color.slice(5, 7), 16);
  const luminance = (0.299 * red + 0.587 * green + 0.114 * blue) / 255;
  return luminance < 0.28 ? "#ffffff" : color;
}

function wrapCanvasText(context, text, maxWidth) {
  const characters = Array.from(text);
  const lines = [];
  let line = "";
  for (const character of characters) {
    const candidate = line + character;
    if (line && context.measureText(candidate).width > maxWidth) {
      lines.push(line);
      line = character;
    } else {
      line = candidate;
    }
  }
  if (line) lines.push(line);
  return lines;
}

function drawAiTextOverlay(context, width, height, options) {
  const { title, subtitle: subtitleText, layout, themeColor, isAvatar } = options;
  if (!title) return;
  const accent = canvasAccent(themeColor);
  const fontFamily =
    '"PingFang SC","Hiragino Sans GB","Microsoft YaHei","Noto Sans SC",sans-serif';

  if (isAvatar) {
    const gradient = context.createLinearGradient(0, height * 0.52, 0, height);
    gradient.addColorStop(0, "rgba(0,0,0,0)");
    gradient.addColorStop(1, "rgba(0,0,0,0.58)");
    context.fillStyle = gradient;
    context.fillRect(0, 0, width, height);
  } else if (layout === "left") {
    const gradient = context.createLinearGradient(0, 0, width, 0);
    gradient.addColorStop(0, "rgba(0,0,0,0.64)");
    gradient.addColorStop(0.52, "rgba(0,0,0,0.34)");
    gradient.addColorStop(0.78, "rgba(0,0,0,0)");
    context.fillStyle = gradient;
    context.fillRect(0, 0, width, height);
  } else if (layout === "split") {
    const gradient = context.createLinearGradient(0, 0, width * 0.62, 0);
    gradient.addColorStop(0, "rgba(0,0,0,0.82)");
    gradient.addColorStop(0.5, "rgba(0,0,0,0.58)");
    gradient.addColorStop(1, "rgba(0,0,0,0)");
    context.fillStyle = gradient;
    context.fillRect(0, 0, width, height);
  } else if (layout === "right") {
    const gradient = context.createLinearGradient(width, 0, width * 0.22, 0);
    gradient.addColorStop(0, "rgba(0,0,0,0.64)");
    gradient.addColorStop(0.48, "rgba(0,0,0,0.34)");
    gradient.addColorStop(1, "rgba(0,0,0,0)");
    context.fillStyle = gradient;
    context.fillRect(0, 0, width, height);
  } else if (layout === "top") {
    const gradient = context.createLinearGradient(0, 0, 0, height * 0.72);
    gradient.addColorStop(0, "rgba(0,0,0,0.66)");
    gradient.addColorStop(1, "rgba(0,0,0,0)");
    context.fillStyle = gradient;
    context.fillRect(0, 0, width, height);
  } else if (
    layout === "bottom" ||
    layout === "emblem" ||
    layout === "frame" ||
    layout === "corner"
  ) {
    const gradient = context.createLinearGradient(0, height, 0, height * 0.3);
    gradient.addColorStop(0, "rgba(0,0,0,0.7)");
    gradient.addColorStop(0.55, "rgba(0,0,0,0.32)");
    gradient.addColorStop(1, "rgba(0,0,0,0)");
    context.fillStyle = gradient;
    context.fillRect(0, 0, width, height);
  } else if (layout === "diagonal") {
    const gradient = context.createLinearGradient(
      0,
      height,
      width * 0.78,
      height * 0.25
    );
    gradient.addColorStop(0, "rgba(0,0,0,0.66)");
    gradient.addColorStop(1, "rgba(0,0,0,0)");
    context.fillStyle = gradient;
    context.fillRect(0, 0, width, height);
  } else {
    const gradient = context.createLinearGradient(0, 0, 0, height);
    gradient.addColorStop(0, "rgba(0,0,0,0.08)");
    gradient.addColorStop(0.5, "rgba(0,0,0,0.42)");
    gradient.addColorStop(1, "rgba(0,0,0,0.12)");
    context.fillStyle = gradient;
    context.fillRect(0, 0, width, height);
  }

  const maxTextWidth = isAvatar
    ? width * 0.78
    : layout === "left" ||
        layout === "right" ||
        layout === "split" ||
        layout === "diagonal" ||
        layout === "corner"
      ? width * 0.55
      : width * 0.82;
  let titleSize = Math.round(width * (isAvatar ? 0.1 : 0.072));
  let titleLines = [];
  while (titleSize >= 18) {
    context.font = `700 ${titleSize}px ${fontFamily}`;
    titleLines = wrapCanvasText(context, title, maxTextWidth);
    if (titleLines.length <= (isAvatar ? 2 : 2)) break;
    titleSize -= 2;
  }
  const subtitle = (subtitleText || "").trim();
  const subtitleSize = Math.round(width * 0.032);
  let subtitleLines = [];
  if (subtitle) {
    context.font = `500 ${subtitleSize}px ${fontFamily}`;
    subtitleLines = wrapCanvasText(context, subtitle, maxTextWidth).slice(0, 3);
  }
  const titleLineHeight = titleSize * 1.18;
  const subtitleLineHeight = subtitleSize * 1.35;
  const accentHeight = isAvatar ? 4 : 5;
  const accentGap = isAvatar ? 9 : 12;
  const subtitleGap = subtitleLines.length ? 9 : 0;
  const blockHeight =
    accentHeight +
    accentGap +
    titleLines.length * titleLineHeight +
    subtitleGap +
    subtitleLines.length * subtitleLineHeight;

  const bandHeight = Math.min(
    Math.round(height * 0.7),
    Math.max(
      Math.round(height * 0.36),
      Math.round(blockHeight + height * 0.07)
    )
  );
  if (!isAvatar && layout === "band") {
    context.fillStyle = "rgba(0,0,0,0.62)";
    context.fillRect(0, height - bandHeight, width, bandHeight);
    context.fillStyle = accent;
    context.fillRect(0, height - bandHeight, width, 4);
  }

  let x;
  let y;
  let align;
  if (isAvatar) {
    x = width / 2;
    y = height - blockHeight - height * 0.08;
    align = "center";
  } else if (layout === "right") {
    x = width * 0.94;
    y = (height - blockHeight) / 2;
    align = "right";
  } else if (layout === "left" || layout === "split") {
    x = width * 0.06;
    y = (height - blockHeight) / 2;
    align = "left";
  } else if (layout === "top") {
    x = width / 2;
    y = height * 0.1;
    align = "center";
  } else if (
    layout === "bottom" ||
    layout === "emblem" ||
    layout === "frame"
  ) {
    x = width / 2;
    y = height - blockHeight - height * 0.1;
    align = "center";
  } else if (layout === "band") {
    x = width / 2;
    y = height - bandHeight + (bandHeight - blockHeight) / 2;
    align = "center";
  } else if (layout === "corner") {
    x = width * 0.06;
    y = height - blockHeight - height * 0.1;
    align = "left";
  } else if (layout === "diagonal") {
    x = width * 0.06;
    y = height * 0.58;
    align = "left";
  } else {
    x = width / 2;
    y = (height - blockHeight) / 2;
    align = "center";
  }

  context.textAlign = align;
  context.textBaseline = "top";
  context.fillStyle = accent;
  const barWidth = isAvatar ? 42 : 48;
  const barX = align === "center" ? x - barWidth / 2 : x;
  context.fillRect(barX, y, barWidth, accentHeight);
  y += accentHeight + accentGap;

  context.shadowColor = "rgba(0,0,0,0.62)";
  context.shadowBlur = 10;
  context.shadowOffsetY = 2;
  context.fillStyle = "#ffffff";
  context.font = `700 ${titleSize}px ${fontFamily}`;
  for (const line of titleLines) {
    context.fillText(line, x, y);
    y += titleLineHeight;
  }
  if (subtitleLines.length) {
    y += subtitleGap;
    context.font = `500 ${subtitleSize}px ${fontFamily}`;
    context.fillStyle = "rgba(255,255,255,0.94)";
    for (const line of subtitleLines) {
      context.fillText(line, x, y);
      y += subtitleLineHeight;
    }
  }
  context.shadowColor = "transparent";
  context.shadowBlur = 0;
  context.shadowOffsetY = 0;
}

function composeAiImage(dataUrl, info, options) {
  return new Promise((resolve, reject) => {
    const image = new Image();
    image.onload = () => {
      const width = info.width;
      const height = info.height;
      const sourceWidth = image.naturalWidth || image.width;
      const sourceHeight = image.naturalHeight || image.height;
      if (!sourceWidth || !sourceHeight) {
        reject(new Error("无法读取生成图片的尺寸"));
        return;
      }
      const targetRatio = width / height;
      const sourceRatio = sourceWidth / sourceHeight;
      let sx = 0;
      let sy = 0;
      let sw = sourceWidth;
      let sh = sourceHeight;
      if (sourceRatio > targetRatio) {
        sw = Math.round(sourceHeight * targetRatio);
        sx = Math.round((sourceWidth - sw) / 2);
      } else {
        sh = Math.round(sourceWidth / targetRatio);
        sy = Math.round((sourceHeight - sh) / 2);
      }
      const canvas = document.createElement("canvas");
      canvas.width = width;
      canvas.height = height;
      const context = canvas.getContext("2d");
      if (!context) {
        reject(new Error("当前浏览器不支持图片处理"));
        return;
      }
      context.fillStyle = "#ffffff";
      context.fillRect(0, 0, width, height);
      context.drawImage(image, sx, sy, sw, sh, 0, 0, width, height);
      if (options.showText && options.textMode === "browser") {
        drawAiTextOverlay(context, width, height, options);
      }
      resolve(canvas.toDataURL("image/jpeg", 0.92));
    };
    image.onerror = () => reject(new Error("无法读取生成的图片"));
    image.src = dataUrl;
  });
}

function dataUrlToFile(dataUrl, name) {
  const comma = dataUrl.indexOf(",");
  if (comma < 0) throw new Error("生成的图片数据无效");
  const header = dataUrl.slice(0, comma);
  const match = header.match(/^data:([^;]+)/);
  const mediaType = (match && match[1]) || "image/png";
  const binary = atob(dataUrl.slice(comma + 1));
  const bytes = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index += 1) {
    bytes[index] = binary.charCodeAt(index);
  }
  return new File([bytes], name, { type: mediaType });
}

function cropSquareJpeg(file, size = 1024) {
  return new Promise((resolve, reject) => {
    const objectUrl = URL.createObjectURL(file);
    const image = new Image();
    image.onload = () => {
      URL.revokeObjectURL(objectUrl);
      const sourceWidth = image.naturalWidth || image.width;
      const sourceHeight = image.naturalHeight || image.height;
      const side = Math.min(sourceWidth, sourceHeight);
      if (!side) {
        reject(new Error("无法读取生成图片的尺寸"));
        return;
      }
      const canvas = document.createElement("canvas");
      canvas.width = size;
      canvas.height = size;
      const context = canvas.getContext("2d");
      if (!context) {
        reject(new Error("当前浏览器不支持图片处理"));
        return;
      }
      context.fillStyle = "#ffffff";
      context.fillRect(0, 0, size, size);
      context.drawImage(
        image,
        Math.round((sourceWidth - side) / 2),
        Math.round((sourceHeight - side) / 2),
        side,
        side,
        0,
        0,
        size,
        size
      );
      canvas.toBlob(
        (blob) => {
          if (!blob) {
            reject(new Error("生成头像 JPG 失败"));
            return;
          }
          resolve(new File([blob], "ai-avatar.jpg", { type: "image/jpeg" }));
        },
        "image/jpeg",
        0.92
      );
    };
    image.onerror = () => {
      URL.revokeObjectURL(objectUrl);
      reject(new Error("无法读取生成的图片"));
    };
    image.src = objectUrl;
  });
}

async function useAiGeneratedImage() {
  const data = state.aiGeneration;
  const target = state.aiTarget;
  if (!data || !target) return;
  const button = $("ai-image-use");
  setBusyButton(button, true, "应用中…");
  try {
    const file = dataUrlToFile(data.data_url, `ai-${target}.png`);
    if (target === "bot_avatar" || target === "channel_avatar") {
      const jpeg = await cropSquareJpeg(file, 512);
      state.avatarFile = jpeg;
      $("avatar-file").value = "";
      releaseAvatarObjectUrl();
      state.avatarObjectUrl = URL.createObjectURL(jpeg);
      setAvatarPreview(state.avatarObjectUrl);
      $("avatar-hint").textContent =
        "已应用 AI 生成头像。点击“保存头像”才会上传。";
      closeAiImageDialog();
      toast("已应用 AI 头像，请预览后保存");
    } else if (target === "bot_landing") {
      const cropped = await cropDescriptionPicture(file);
      state.botPictureFile = cropped;
      $("bot-picture-file").value = "";
      releaseBotPictureObjectUrl();
      state.botPictureObjectUrl = URL.createObjectURL(cropped);
      setBotPicturePreview(state.botPictureObjectUrl);
      closeAiImageDialog();
      toast("已应用 AI 落地页图，请预览后保存");
    } else if (target === "ad_photo") {
      const cropped = await cropDescriptionPicture(file);
      releaseAdsCreatePhoto();
      state.adsCreatePhotoFile = cropped;
      state.adsCreatePhotoObjectUrl = URL.createObjectURL(cropped);
      setAdsCreatePhotoPreview(state.adsCreatePhotoObjectUrl);
      updateAdsCreatePreview();
      closeAiImageDialog();
      toast("已应用 AI 推广图");
    }
  } catch (error) {
    showResult($("ai-image-result"), error.message, true);
  } finally {
    setBusyButton(button, false);
  }
}

$("ads-create-open").addEventListener("click", () => void openAdsCreateDialog());
$("ads-create-close").addEventListener("click", closeAdsCreateDialog);
$("ads-create-cancel").addEventListener("click", closeAdsCreateDialog);
$("ads-create-form").addEventListener("submit", submitAdsCreate);
$("ads-create-account").addEventListener("change", () => {
  updateAdsCreateCurrency();
  scheduleAdsCreateChannelResolve();
});
$("ads-create-text").addEventListener("input", updateAdsCreatePreview);
$("ads-create-url").addEventListener("input", scheduleAdsCreateChannelResolve);
$("ads-create-channels").addEventListener(
  "input",
  scheduleAdsCreateChannelResolve
);
$("ads-create-picture-toggle").addEventListener("change", () => {
  updateAdsCreatePreview();
});
$("ads-create-photo").addEventListener("change", () => void handleAdsCreatePhoto());

const adsCreatePanel = $("ads-create-panel");
if (adsCreatePanel && $("ads-table-card")) {
  $("ads-table-card").append(adsCreatePanel);
}

const adsAdPanel = $("ads-ad-panel");
if (adsAdPanel && $("view-ads")) {
  $("view-ads").append(adsAdPanel);
}

for (const button of document.querySelectorAll(
  ".ads-tab[data-ads-tab]"
)) {
  button.addEventListener("click", () => {
    showAdsTab(button.dataset.adsTab);
    if (!state.adsOverview) void loadAds();
  });
}
for (const button of document.querySelectorAll("[data-ads-status-filter]")) {
  button.addEventListener("click", () => {
    state.adsStatusFilter = button.dataset.adsStatusFilter || "";
    renderAdsTable();
  });
}
$("ads-ad-edit-form").addEventListener("submit", submitAdEdit);
$("ads-ad-edit-cancel").addEventListener("click", closeAdEditForm);
$("ads-budget-form").addEventListener("submit", submitAdsBudget);
$("ads-budget-close").addEventListener("click", closeAdsBudgetDialog);
$("ads-budget-cancel").addEventListener("click", closeAdsBudgetDialog);

$("ads-refresh").addEventListener("click", () => void loadAds(true));
$("ads-add-token-open").addEventListener("click", () => openAdsTokenDialog());
$("ads-token-dialog-close").addEventListener("click", closeAdsTokenDialog);
$("ads-token-cancel").addEventListener("click", closeAdsTokenDialog);
$("ads-token-form").addEventListener("submit", submitAdsToken);
$("ads-account-filter").addEventListener("change", (event) => {
  state.adsAccountFilter = event.currentTarget.value;
  void loadAds();
});
$("ads-account-tab-filter").addEventListener("change", (event) => {
  state.adsAccountTabFilter = event.currentTarget.value;
  renderAdsAccountDashboard();
});
$("ads-account-tab-status").addEventListener("change", (event) => {
  state.adsAccountTabStatus = event.currentTarget.value;
  renderAdsAccountDashboard();
});
$("ads-ad-dialog-close").addEventListener("click", closeAdDetailPanel);


$("avatar-ai-generate").addEventListener("click", () => {
  openAiImageDialog(
    state.avatarTarget === "bot" ? "bot_avatar" : "channel_avatar"
  );
});
$("bot-picture-ai-open").addEventListener("click", () => {
  openBotPictureDialog();
  if ($("bot-picture-dialog").open) {
    openAiImageDialog("bot_landing");
  }
});
$("bot-picture-ai-generate").addEventListener("click", () =>
  openAiImageDialog("bot_landing")
);
$("ads-create-photo-ai").addEventListener("click", () =>
  openAiImageDialog("ad_photo")
);
$("ai-image-close").addEventListener("click", closeAiImageDialog);
$("ai-image-cancel").addEventListener("click", closeAiImageDialog);
$("ai-image-form").addEventListener("submit", (event) => {
  event.preventDefault();
  void generateAiImage();
});
$("ai-image-show-text").addEventListener("change", updateAiTextControls);
$("ai-image-regenerate").addEventListener("click", regenerateAiImage);
$("ai-image-use").addEventListener("click", () => void useAiGeneratedImage());
$("ai-image-custom-color").addEventListener("input", () => {
  const custom = document.querySelector(
    'input[name="ai-color"][value="custom"]'
  );
  if (custom) custom.checked = true;
});
$("ai-config-form").addEventListener("submit", submitAiConfig);
$("ai-config-clear").addEventListener("click", () => void clearAiConfig());
$("ai-config-provider").addEventListener("change", updateAiConfigProviderView);
$("ai-image-provider").addEventListener("change", () => {
  state.aiProvider = $("ai-image-provider").value;
  state.aiGeneration = null;
  state.aiVariation = 0;
  setAiImagePreview(null);
  $("ai-image-prompt-wrap").hidden = true;
  $("ai-image-use").disabled = true;
  $("ai-image-regenerate").disabled = true;
  $("ai-image-result").hidden = true;
  updateAiConfigHint();
  updateAiTextControls();
});

async function submitCloneForm(event) {
  event.preventDefault();
  const mode = state.cloneEditorMode;
  const themes = selectedCloneThemes();
  if (!themes.length) {
    toast("请至少选择一个主题", "error");
    return;
  }
  const button = $("clone-submit");
  setBusyButton(button, true, mode === "create" ? "创建中…" : "保存中…");
  $("clone-result").hidden = true;
  try {
    if (mode === "create") {
      const token = $("clone-token").value.trim();
      if (!token) {
        toast("请粘贴 BotFather token", "error");
        return;
      }
      const clone = await api("/api/clones", {
        method: "POST",
        headers: JSON_HEADERS,
        body: JSON.stringify({
          token,
          themes,
          auto_start: $("clone-auto-start").checked,
        }),
      });
      closeCloneEditor();
      toast(
        clone.start_error
          ? `克隆已创建，但启动失败：${clone.start_error}`
          : `@${clone.bot_username} 已创建`,
        clone.start_error ? "warn" : "info"
      );
      await loadClones(true);
    } else {
      const clone = await api(
        `/api/clones/${encodeURIComponent(state.cloneEditId)}`,
        {
          method: "PATCH",
          headers: JSON_HEADERS,
          body: JSON.stringify({ themes }),
        }
      );
      closeCloneEditor();
      toast(`@${clone.bot_username} 主题已更新`);
      await loadClones(true);
    }
  } catch (error) {
    showResult($("clone-result"), error.message, true);
  } finally {
    setBusyButton(button, false);
  }
}

$("brand-home").addEventListener("click", () => showView("channels"));
for (const button of document.querySelectorAll("[data-traffic-tab]")) {
  button.addEventListener("click", () =>
    showTrafficTab(button.dataset.trafficTab)
  );
}
for (const button of document.querySelectorAll(
  "[data-traffic-order-filter]"
)) {
  button.addEventListener("click", () =>
    showTrafficOrderFilter(button.dataset.trafficOrderFilter)
  );
}
$("traffic-order-service-filter").addEventListener("change", (event) => {
  state.trafficOrderServiceFilter = event.currentTarget.value;
  renderTrafficOrders();
});
$("traffic-refresh").addEventListener("click", () => void loadTraffic(true));
$("traffic-target-close").addEventListener("click", () => $("traffic-target-dialog").close());
$("traffic-target-refresh").addEventListener("click", () => {
  if (state.trafficTarget) void loadTrafficTargetOrders();
});
$("traffic-target-dialog").addEventListener("close", () => {
  state.trafficTargetSeq += 1;
  state.trafficTarget = null;
  setBusyButton($("traffic-target-refresh"), false);
});
$("traffic-order-open").addEventListener("click", () =>
  showTrafficTab("order")
);
$("traffic-order-back").addEventListener("click", () =>
  showTrafficTab("records")
);
$("traffic-kind").addEventListener("change", () => {
  const recurring = $("traffic-kind").value === "recurring";
  $("traffic-recurring-fields").hidden = !recurring;
});
$("traffic-service").addEventListener("change", updateTrafficMinHint);
$("traffic-order-form").addEventListener("submit", submitTrafficOrder);
$("traffic-site-form").addEventListener("submit", submitTrafficSite);
$("traffic-service-form").addEventListener("submit", submitTrafficService);
$("clones-refresh").addEventListener("click", () => void loadClones(true));
$("clone-create-open").addEventListener("click", async () => {
  if (!state.clonesLoaded) await loadClones();
  openCloneEditor("create");
});
$("clone-editor-close").addEventListener("click", closeCloneEditor);
$("clone-editor-cancel").addEventListener("click", closeCloneEditor);
$("clone-form").addEventListener("submit", submitCloneForm);

function setupDialogInteractions() {
  for (const dialog of document.querySelectorAll("dialog")) {
    dialog.addEventListener("click", (event) => {
      if (event.target !== dialog) return;
      if (dialog.id === "ai-image-dialog" && state.aiGenerating) return;
      dialog.close();
    });
    dialog.addEventListener("toggle", () => {
      if (!dialog.open) return;
      window.setTimeout(() => {
        const target = dialog.querySelector(
          "input:not([type=hidden]):not([disabled]), textarea:not([disabled]), select:not([disabled])"
        );
        if (target && !dialog.contains(document.activeElement)) target.focus();
      }, 60);
    });
  }
}

setupDialogInteractions();
void boot();

// ---- user portal admin --------------------------------------------------

const PORTAL_STATUS_CLASSES = {
  active: "ok",
  in_review: "warn",
  ready_for_review: "warn",
  paused: "warn",
  on_hold: "muted",
  declined: "danger",
  failed: "danger",
  stopped: "muted",
  deleted: "muted",
  completed: "muted",
  revoked: "muted",
  creating: "warn",
};

function portalStatusBadge(status, label) {
  return makeEl(
    "span",
    `status-badge ${PORTAL_STATUS_CLASSES[status] || "muted"}`,
    label || status || "未知"
  );
}

function portalKindLabel(kind) {
  if (kind === "bot") return "机器人";
  if (kind === "user") return "用户";
  if (kind === "website") return "网站";
  return "频道";
}

function portalUserLabel(user) {
  if (!user) return "—";
  if (user.username) return `@${user.username}`;
  if (user.display_name) return user.display_name;
  return `ID ${user.tg_user_id}`;
}

async function loadPortalAdmin(force = false) {
  if (state.portalAdminLoaded && !force) {
    renderPortalAdmin();
    return;
  }
  try {
    const data = await api("/api/admin/portal/overview");
    state.portalAdmin = data;
    state.portalAdminUsers = data.users || [];
    state.portalAdminLinks = data.links || [];
    state.portalAdminOrders = data.recent_orders || [];
    state.portalAdminLoaded = true;
    renderPortalAdmin();
  } catch (error) {
    toast(error.message, "error");
  }
}

async function ensurePortalAdminLoaded() {
  if (!state.portalAdminLoaded) await loadPortalAdmin();
}

function portalOrderFactor() {
  const factor = Number(
    (state.portalAdmin && state.portalAdmin.order_factor) || 1
  );
  return Number.isFinite(factor) && factor > 0 ? factor : 1;
}

function updateAdsCreateFactorHint() {
  const hint = $("ads-create-factor-hint");
  if (!hint) return;
  hint.textContent = `实际下单金额 = 用户价 × ${fmtNumber(
    portalOrderFactor()
  )}（当前订单系数）`;
}

function portalSourceLabel(source) {
  if (source === "admin_transfer") return "管理员转让";
  if (source === "admin_share") return "管理员共享";
  return "用户创建";
}

function transferredUserLabel(value) {
  const text = String(value || "");
  if (!text) return "用户";
  return /^\d+$/.test(text) ? `ID ${text}` : `@${text}`;
}

function showPortalAdminTab(tab) {
  state.portalAdminTab = tab === "links" ? "links" : "users";
  for (const button of document.querySelectorAll("[data-portal-admin-tab]")) {
    const active = button.dataset.portalAdminTab === state.portalAdminTab;
    button.classList.toggle("active", active);
    button.setAttribute("aria-selected", active ? "true" : "false");
  }
  $("portal-admin-panel-users").hidden = state.portalAdminTab !== "users";
  $("portal-admin-panel-links").hidden = state.portalAdminTab !== "links";
}

function renderPortalAdmin() {
  const data = state.portalAdmin;
  if (!data) return;
  const stats = data.stats || {};
  const statsBox = $("portal-admin-stats");
  statsBox.replaceChildren();
  addMetric(statsBox, "用户数", fmtNumber(stats.user_count), "Telegram 授权用户");
  addMetric(
    statsBox,
    "用户余额",
    `${fmtNumber(Number(stats.balance_total_ton || 0))} TON`,
    "全部用户可用余额"
  );
  addMetric(statsBox, "订单数", fmtNumber(stats.order_count), "用户投流 + 共享投流");
  addMetric(statsBox, "进行中", fmtNumber(stats.active_order_count), "投放/审核/暂停");
  addMetric(
    statsBox,
    "订单总预算",
    `${fmtNumber(Number(stats.order_budget_total_ton || 0))} TON`,
    "按用户输入统计"
  );
  addMetric(
    statsBox,
    "实际消耗",
    `${fmtNumber(Number(stats.order_spent_total_ton || 0))} TON`,
    "Telegram Ads 同步数据"
  );

  renderPortalAdminLinks();
  renderPortalAdminUsers();
  renderPortalAdminOrders();
  showPortalAdminTab(state.portalAdminTab);
}

function renderPortalAdminLinks() {
  const container = $("portal-link-list");
  container.replaceChildren();
  if (!state.portalAdminLinks.length) {
    container.append(makeEl("p", "muted", "还没有配置推广链接。"));
    return;
  }
  for (const link of state.portalAdminLinks) {
    const item = makeEl("div", "ads-token-item");
    const body = makeEl("div", "ads-token-body");
    body.append(makeEl("span", "ads-token-name", link.title));
    body.append(
      makeEl(
        "span",
        "ads-token-meta",
        `${portalLinkMeta(link)} · ${link.user_count} 个用户可用`
      )
    );
    if (link.description) {
      body.append(makeEl("span", "ads-token-meta", link.description));
    }
    const actions = makeEl("div", "row end wrap");
    actions.append(
      portalStatusBadge(
        link.is_active ? "active" : "stopped",
        link.is_active ? "启用中" : "已停用"
      )
    );
    const toggle = makeEl("button", "ghost small", link.is_active ? "停用" : "启用");
    toggle.type = "button";
    toggle.addEventListener("click", async () => {
      try {
        await api(`/api/admin/portal/links/${link.id}`, {
          method: "PATCH",
          headers: JSON_HEADERS,
          body: JSON.stringify({ is_active: !link.is_active }),
        });
        await loadPortalAdmin(true);
        toast(link.is_active ? "链接已停用" : "链接已启用");
      } catch (error) {
        toast(error.message, "error");
      }
    });
    const remove = makeEl("button", "ghost small danger-text", "删除");
    remove.type = "button";
    remove.addEventListener("click", async () => {
      if (!window.confirm(`删除推广链接「${link.title}」？用户将无法再选择它。`)) {
        return;
      }
      try {
        await api(`/api/admin/portal/links/${link.id}`, { method: "DELETE" });
        await loadPortalAdmin(true);
        toast("推广链接已删除");
      } catch (error) {
        toast(error.message, "error");
      }
    });
    actions.append(toggle, remove);
    item.append(body, actions);
    container.append(item);
  }
}

function renderPortalAdminUsers() {
  const container = $("portal-user-list");
  container.replaceChildren();
  const query = state.portalUserSearch
    .trim()
    .replace(/^@/, "")
    .toLowerCase();
  const users = query
    ? state.portalAdminUsers.filter((user) => {
        const haystack = [
          user.username,
          user.display_name,
          user.first_name,
          user.last_name,
        ]
          .map((value) => String(value || "").toLowerCase())
          .join(" ");
        return haystack.includes(query);
      })
    : state.portalAdminUsers;
  if (!users.length) {
    container.append(
      makeEl(
        "p",
        "muted",
        query
          ? "没有匹配的用户。"
          : "还没有用户通过 Telegram 登录。把用户中心地址发给客户即可。"
      )
    );
    return;
  }
  const wrap = makeEl("div", "table-wrap responsive-table");
  const table = makeEl("table", "data-table");
  const thead = document.createElement("thead");
  const headRow = document.createElement("tr");
  for (const label of ["用户", "Telegram ID", "余额", "订单", "状态", "操作"]) {
    headRow.append(makeEl("th", null, label));
  }
  thead.append(headRow);
  const tbody = document.createElement("tbody");
  for (const user of users) {
    const row = document.createElement("tr");
    const userCell = document.createElement("td");
    userCell.dataset.label = "用户";
    userCell.append(makeEl("div", "cell-title", user.display_name || "Telegram 用户"));
    userCell.append(
      makeEl("div", "cell-sub", user.username ? `@${user.username}` : "未设置用户名")
    );
    row.append(userCell);
    row.append(makeEl("td", null, String(user.tg_user_id)));
    row.append(makeEl("td", null, `${fmtNumber(Number(user.balance_ton || 0))} TON`));
    row.append(makeEl("td", null, fmtNumber(user.order_count)));
    const statusCell = document.createElement("td");
    statusCell.append(
      portalStatusBadge(user.is_blocked ? "failed" : "active", user.is_blocked ? "已停用" : "正常")
    );
    row.append(statusCell);
    const actionCell = document.createElement("td");
    actionCell.dataset.label = "操作";
    const actions = makeEl("div", "row wrap");
    const balance = makeEl("button", "tg-edit-btn", "调整余额");
    balance.type = "button";
    balance.addEventListener("click", () => openPortalBalanceDialog(user));
    const links = makeEl("button", "tg-edit-btn", "分配链接");
    links.type = "button";
    links.addEventListener("click", () => void openPortalLinksDialog(user));
    const orders = makeEl("button", "tg-edit-btn", "查看订单");
    orders.type = "button";
    orders.addEventListener("click", () => void openPortalUserOrders(user));
    const block = makeEl(
      "button",
      user.is_blocked ? "tg-edit-btn" : "tg-edit-btn danger-text",
      user.is_blocked ? "启用账号" : "停用账号"
    );
    block.type = "button";
    block.addEventListener("click", async () => {
      const next = !user.is_blocked;
      if (next && !window.confirm(`停用 ${portalUserLabel(user)}？停用后无法登录用户中心。`)) {
        return;
      }
      try {
        await api(`/api/admin/portal/users/${user.id}/blocked`, {
          method: "POST",
          headers: JSON_HEADERS,
          body: JSON.stringify({ blocked: next }),
        });
        await loadPortalAdmin(true);
        toast(next ? "用户已停用" : "用户已启用");
      } catch (error) {
        toast(error.message, "error");
      }
    });
    actions.append(balance, links, orders, block);
    actionCell.append(actions);
    row.append(actionCell);
    tbody.append(row);
  }
  table.append(thead, tbody);
  wrap.append(table);
  container.append(wrap);
}

function renderPortalAdminOrders() {
  const container = $("portal-admin-orders");
  container.replaceChildren();
  if (!state.portalAdminOrders.length) {
    container.append(makeEl("p", "muted", "还没有用户投流订单。"));
    return;
  }
  const pending = state.portalAdmin?.reconciliation_orders || [];
  if (pending.length) {
    container.append(makeEl("h3", null, "待核对订单"));
    for (const order of pending) container.append(renderAdminOrderCard(order));
  }
  const table = makeEl("table", "data-table");
  const thead = document.createElement("thead");
  const headRow = document.createElement("tr");
  for (const label of ["用户", "订单名称", "状态", "预算", "消耗", "投放账号", "来源", "操作"]) {
    headRow.append(makeEl("th", null, label));
  }
  thead.append(headRow);
  const tbody = document.createElement("tbody");
  for (const order of state.portalAdminOrders) {
    const row = document.createElement("tr");
    const userCell = document.createElement("td");
    userCell.dataset.label = "用户";
    userCell.append(makeEl("div", "cell-title", order.owner_username ? `@${order.owner_username}` : `ID ${order.owner_tg_user_id}`));
    userCell.append(makeEl("div", "cell-sub", `用户 #${order.user_id}`));
    row.append(userCell);
    const adCell = document.createElement("td");
    adCell.dataset.label = "广告";
    adCell.append(makeEl("div", "cell-title", order.title || "未命名广告"));
    adCell.append(makeEl("div", "cell-sub", `#${order.ad_id || "—"} · ${order.link_title || "—"}`));
    row.append(adCell);
    const statusCell = document.createElement("td");
    statusCell.append(portalStatusBadge(order.status, order.status_label));
    row.append(statusCell);
    row.append(makeEl("td", null, `${fmtNumber(Number(order.budget_input || 0))} TON`));
    row.append(makeEl("td", null, `${fmtNumber(Number(order.spent_budget || 0))} TON`));
    const accountCell = document.createElement("td");
    accountCell.append(makeEl("div", "cell-sub", order.ads_account_title || order.ads_account_id || "—"));
    accountCell.append(makeEl("div", "cell-sub", order.ads_account_id || ""));
    row.append(accountCell);
    row.append(makeEl("td", null, portalSourceLabel(order.source)));
    const actionCell = document.createElement("td");
    actionCell.dataset.label = "操作";
    const detail = makeEl("button", "tg-edit-btn", "详情");
    detail.type = "button";
    detail.addEventListener("click", () => showPortalOrderDetail(order));
    actionCell.append(detail);
    if (
      order.source === "admin_share" ||
      order.source === "admin_transfer"
    ) {
      const revoke = makeEl("button", "tg-edit-btn danger-text", "收回");
      revoke.type = "button";
      revoke.addEventListener("click", async () => {
        const message =
          order.source === "admin_transfer"
            ? "收回该转让广告？将退还用户剩余预算，已消耗部分不退。"
            : "收回该共享投流？用户将立即失去查看权限。";
        if (!window.confirm(message)) return;
        try {
          await api(`/api/admin/portal/orders/${order.id}/revoke`, {
            method: "POST",
          });
          await loadPortalAdmin(true);
          await loadAds(true);
          toast("订单已收回");
        } catch (error) {
          toast(error.message, "error");
        }
      });
      actionCell.append(revoke);
    }
    row.append(actionCell);
    tbody.append(row);
  }
  table.append(thead, tbody);
  container.append(table);
}

function openPortalBalanceDialog(user) {
  state.portalBalanceUser = user;
  $("portal-balance-user").textContent = `${portalUserLabel(user)} · 当前余额 ${fmtNumber(Number(user.balance_ton || 0))} TON`;
  $("portal-balance-form").reset();
  $("portal-balance-result").hidden = true;
  $("portal-balance-dialog").showModal();
}

async function submitPortalBalance(event) {
  event.preventDefault();
  const user = state.portalBalanceUser;
  if (!user) return;
  const amount = $("portal-balance-amount").value.trim();
  const note = $("portal-balance-note").value.trim();
  const form = $("portal-balance-form");
  withBusy(form, true);
  try {
    const data = await api(`/api/admin/portal/users/${user.id}/balance`, {
      method: "POST",
      headers: JSON_HEADERS,
      body: JSON.stringify({ amount, note }),
    });
    showResult(
      $("portal-balance-result"),
      `调整完成，当前余额 ${fmtNumber(Number(data.user.balance_ton || 0))} TON`,
      false
    );
    await loadPortalAdmin(true);
  } catch (error) {
    showResult($("portal-balance-result"), error.message, true);
  } finally {
    withBusy(form, false);
  }
}

function portalLinkMeta(link) {
  const parts = [portalKindLabel(link.kind)];
  if (link.username) parts.push(`@${link.username}`);
  if (link.entity_id) parts.push(`ID ${link.entity_id}`);
  return parts.join(" · ");
}

function portalLinkSourceLabel(source) {
  if (source === "local_channel") return "本地频道库";
  if (source === "local_bot") return "本地机器人库";
  if (source === "ads_api") return "Ads API 解析";
  if (source === "telegram") return "Telegram 账号解析";
  if (source === "existing") return "链接库中已存在";
  return source || "未知";
}

function renderPortalAssignedLinks(links) {
  const box = $("portal-links-assigned");
  state.portalAssignedLinks = links;
  const total = links.length;
  const many = total > 4;
  if (!many) state.portalLinksExpanded = false;
  const visible = many && !state.portalLinksExpanded ? links.slice(0, 4) : links;
  $("portal-links-count").textContent = String(total);
  const toggle = $("portal-links-toggle");
  toggle.hidden = !many;
  toggle.textContent = state.portalLinksExpanded
    ? "收起"
    : `展开全部（${total}）`;
  box.replaceChildren();
  if (!visible.length) {
    box.append(makeEl("p", "muted small-text", "还没有分配投流链接。"));
    return;
  }
  for (const link of visible) {
    const row = makeEl("div", "portal-link-row");
    const body = makeEl("div", "portal-link-row-body");
    body.append(makeEl("strong", null, link.title || link.url || "投流链接"));
    body.append(makeEl("span", "muted small-text", portalLinkMeta(link)));
    const remove = makeEl("button", "ghost small danger-text", "删除");
    remove.type = "button";
    remove.addEventListener("click", async () => {
      if (!window.confirm(`从该用户删除「${link.title || link.url}」？`)) {
        return;
      }
      try {
        const detail = await api(
          `/api/admin/portal/users/${state.portalLinksUser.id}/links/${link.id}`,
          { method: "DELETE" }
        );
        renderPortalAssignedLinks(detail.assigned_links || []);
        await loadPortalAdmin(true);
        toast("链接已从该用户删除");
      } catch (error) {
        toast(error.message, "error");
      }
    });
    row.append(body, remove);
    box.append(row);
  }
}

async function openPortalLinksDialog(user) {
  try {
    const detail = await api(`/api/admin/portal/users/${user.id}`);
    state.portalLinksUser = detail.user;
    state.portalLinkPreview = null;
    state.portalLinksExpanded = false;
    $("portal-links-user").textContent = `${portalUserLabel(detail.user)} · 可分配多个投流链接`;
    $("portal-link-input").value = "";
    const preview = $("portal-link-preview");
    preview.hidden = true;
    preview.replaceChildren();
    preview.className = "result";
    $("portal-link-confirm").disabled = true;
    $("portal-links-result").hidden = true;
    renderPortalAssignedLinks(detail.assigned_links || []);
    $("portal-links-dialog").showModal();
  } catch (error) {
    toast(error.message, "error");
  }
}

async function parsePortalLink() {
  const button = $("portal-link-parse");
  const url = $("portal-link-input").value.trim();
  if (!url) {
    toast("请输入频道/机器人链接", "error");
    return;
  }
  setBusyButton(button, true, "解析中…");
  $("portal-link-confirm").disabled = true;
  try {
    const data = await api("/api/admin/portal/links/parse", {
      method: "POST",
      headers: JSON_HEADERS,
      body: JSON.stringify({ url }),
    });
    state.portalLinkPreview = data;
    const box = $("portal-link-preview");
    box.replaceChildren();
    box.className = "result";
    box.hidden = false;
    box.append(makeEl("strong", null, data.title || data.username || url));
    box.append(makeEl("div", null, `类型：${portalKindLabel(data.kind)}`));
    if (data.username) {
      box.append(makeEl("div", null, `用户名：@${data.username}`));
    }
    if (data.entity_id) {
      box.append(makeEl("div", null, `唯一 ID：${data.entity_id}`));
    }
    box.append(makeEl("div", null, `来源：${portalLinkSourceLabel(data.source)}`));
    if (data.exists) {
      box.append(makeEl("div", "muted small-text", "链接库中已存在，确认后直接分配给该用户。"));
    }
    $("portal-link-confirm").disabled = false;
  } catch (error) {
    const box = $("portal-link-preview");
    box.replaceChildren(document.createTextNode(error.message));
    box.className = "result error";
    box.hidden = false;
    toast(error.message, "error");
  } finally {
    setBusyButton(button, false);
  }
}

async function submitPortalLinks(event) {
  event.preventDefault();
  const user = state.portalLinksUser;
  if (!user) return;
  const url = $("portal-link-input").value.trim();
  if (!url) {
    showResult($("portal-links-result"), "请先输入链接并解析", true);
    return;
  }
  const form = $("portal-links-form");
  withBusy(form, true);
  try {
    const detail = await api(`/api/admin/portal/users/${user.id}/links`, {
      method: "POST",
      headers: JSON_HEADERS,
      body: JSON.stringify({ url }),
    });
    showResult($("portal-links-result"), "投流链接已分配给该用户", false);
    renderPortalAssignedLinks(detail.assigned_links || []);
    state.portalLinkPreview = null;
    $("portal-link-input").value = "";
    const preview = $("portal-link-preview");
    preview.hidden = true;
    preview.replaceChildren();
    $("portal-link-confirm").disabled = true;
    await loadPortalAdmin(true);
  } catch (error) {
    showResult($("portal-links-result"), error.message, true);
  } finally {
    withBusy(form, false);
  }
}

async function openPortalUserOrders(user) {
  try {
    const detail = await api(`/api/admin/portal/users/${user.id}`);
    $("portal-orders-title").textContent = `${portalUserLabel(detail.user)} 的投流`;
    const body = $("portal-orders-body");
    body.replaceChildren();
    body.append(
      makeEl(
        "p",
        "muted",
        `余额 ${fmtNumber(Number(detail.user.balance_ton || 0))} TON · ${detail.orders.length} 个订单`
      )
    );
    if (!detail.orders.length) {
      body.append(makeEl("p", "muted", "该用户还没有投流订单。"));
    } else {
      for (const order of detail.orders) {
        body.append(renderAdminOrderCard(order));
      }
    }
    if (detail.recharge_orders?.length) {
      body.append(makeEl("h3", null, "最近充值"));
      for (const recharge of detail.recharge_orders) {
        const row = makeEl("div", "toolbar-row");
        row.append(makeEl("span", null,
          `#${recharge.id} · ${recharge.pay_amount_usdt} USDT · ${recharge.status === "paid" ? "已入账" : "未入账"}`
        ));
        if (recharge.status !== "paid") {
          const button = makeEl("button", "ghost small", "补查链上记录");
          button.type = "button";
          button.addEventListener("click", async () => {
            button.disabled = true;
            try {
              const updated = await api(`/api/admin/portal/recharge/orders/${recharge.id}/rescan`, { method: "POST" });
              toast(updated.status === "paid" ? "已确认到账" : "未找到匹配的已确认转账");
              await openPortalUserOrders(user);
            } catch (error) {
              toast(error.message, "error");
            } finally {
              button.disabled = false;
            }
          });
          row.append(button);
        }
        body.append(row);
      }
    }
    if (!$("portal-orders-dialog").open) $("portal-orders-dialog").showModal();
  } catch (error) {
    toast(error.message, "error");
  }
}

function renderAdminOrderCard(order) {
  const card = makeEl("div", "ads-token-item");
  const body = makeEl("div", "ads-token-body");
  const title = makeEl("span", "ads-token-name", order.title || "未命名广告");
  title.append(makeEl("span", "muted small-text", ` · #${order.id}`));
  body.append(title);
  body.append(
    makeEl(
      "span",
      "ads-token-meta",
      `预算 ${fmtNumber(Number(order.budget_input || 0))} TON · CPM ${order.cpm_input} · 消耗 ${fmtNumber(Number(order.spent_budget || 0))} TON · 曝光 ${fmtNumber(order.views)}`
    )
  );
  body.append(
    makeEl(
      "span",
      "ads-token-meta",
      `投放账号：${order.ads_account_title || "—"}（${order.ads_account_id || "—"}）· ${portalSourceLabel(order.source)}`
    )
  );
  const actions = makeEl("div", "row end wrap");
  actions.append(portalStatusBadge(order.status, order.status_label));
  const detail = makeEl("button", "tg-edit-btn", "详情");
  detail.type = "button";
  detail.addEventListener("click", () => showPortalOrderDetail(order));
  actions.append(detail);
  if (
    order.source === "admin_share" ||
    order.source === "admin_transfer"
  ) {
    const revoke = makeEl("button", "tg-edit-btn danger-text", "收回");
    revoke.type = "button";
    revoke.addEventListener("click", async () => {
      const message =
        order.source === "admin_transfer"
          ? "收回该转让广告？将退还用户剩余预算，已消耗部分不退。"
          : "收回该共享投流？";
      if (!window.confirm(message)) return;
      try {
        await api(`/api/admin/portal/orders/${order.id}/revoke`, { method: "POST" });
        await loadPortalAdmin(true);
        await loadAds(true);
        $("portal-orders-dialog").close();
        toast("订单已收回");
      } catch (error) {
        toast(error.message, "error");
      }
    });
    actions.append(revoke);
  }
  card.append(body, actions);
  return card;
}

function showPortalOrderDetail(order) {
  $("portal-orders-title").textContent = `投流详情 · #${order.id}`;
  const body = $("portal-orders-body");
  body.replaceChildren();
  const grid = makeEl("div", "metric-grid");
  addMetric(grid, "用户", order.owner_username ? `@${order.owner_username}` : `ID ${order.owner_tg_user_id}`);
  addMetric(grid, "状态", order.status_label);
  addMetric(grid, "广告 ID", order.ad_id || "—");
  addMetric(grid, "投放账号", order.ads_account_title || "—", order.ads_account_id || "");
  addMetric(grid, "用户输入预算", `${fmtNumber(Number(order.budget_input || 0))} TON`);
  addMetric(grid, "下单预算", `${fmtNumber(Number(order.budget_ordered || 0))} TON`);
  addMetric(grid, "用户输入 CPM", order.cpm_input);
  addMetric(grid, "下单 CPM", order.cpm_ordered);
  const transferOrder = order.source === "admin_transfer";
  const transferFactor = Number(order.pricing_factor || 1) || 1;
  addMetric(
    grid,
    transferOrder ? "上游已消耗" : "已消耗",
    `${fmtNumber(Number(order.spent_budget || 0))} TON`
  );
  addMetric(
    grid,
    transferOrder ? "上游剩余预算" : "剩余预算",
    `${fmtNumber(Number(order.remaining_budget || 0))} TON`
  );
  addMetric(grid, "来源", portalSourceLabel(order.source));
  if (transferOrder) {
    addMetric(
      grid,
      "用户看到消耗",
      `${fmtNumber(Number(order.spent_budget || 0) / transferFactor)} TON`
    );
    addMetric(
      grid,
      "用户看到剩余",
      `${fmtNumber(Number(order.remaining_budget || 0) / transferFactor)} TON`
    );
    addMetric(
      grid,
      "转让价（仅剩余）",
      `${fmtNumber(Number(order.transfer_price_ton || 0))} TON`
    );
    addMetric(
      grid,
      "平台承担已消耗",
      `${fmtNumber(Number(order.platform_subsidy_ton || 0))} TON`
    );
    addMetric(grid, "转让系数", order.pricing_factor || "—");
    addMetric(grid, "转让时间", fmtTime(order.transferred_at));
  }
  addMetric(grid, "曝光", fmtNumber(order.views));
  addMetric(grid, "点击", fmtNumber(order.clicks));
  body.append(grid);
  if (order.target_type === "users") {
    const cfg = order.target_config || {};
    const labels = cfg.labels || {};
    const joinNames = (items) =>
      Array.isArray(items)
        ? items
            .map((item) =>
              item && typeof item === "object"
                ? item.name || item.code || item.id
                : item
            )
            .filter((item) => item !== undefined && item !== null && item !== "")
            .join("、")
        : "";
    const targetParts = [];
    const countries = joinNames(
      Array.isArray(labels.countries) && labels.countries.length
        ? labels.countries
        : cfg.country_codes
    );
    if (countries) targetParts.push(`国家/地区：${countries}`);
    const locations = joinNames(
      Array.isArray(cfg.locations) && cfg.locations.length
        ? cfg.locations
        : cfg.location_ids
    );
    if (locations) targetParts.push(`地区：${locations}`);
    const languages = joinNames(
      Array.isArray(labels.languages) && labels.languages.length
        ? labels.languages
        : cfg.language_codes
    );
    if (languages) targetParts.push(`语言：${languages}`);
    const topics = joinNames(
      Array.isArray(labels.topics) && labels.topics.length
        ? labels.topics
        : cfg.topic_ids
    );
    if (topics) targetParts.push(`兴趣：${topics}`);
    const excludeTopics = joinNames(
      Array.isArray(labels.exclude_topics) && labels.exclude_topics.length
        ? labels.exclude_topics
        : cfg.exclude_topic_ids
    );
    if (excludeTopics) targetParts.push(`排除兴趣：${excludeTopics}`);
    if (Array.isArray(cfg.channel_ids) && cfg.channel_ids.length) {
      targetParts.push(`频道受众：${cfg.channel_ids.join("、")}`);
    }
    if (Array.isArray(cfg.exclude_channel_ids) && cfg.exclude_channel_ids.length) {
      targetParts.push(`排除受众：${cfg.exclude_channel_ids.join("、")}`);
    }
    if (cfg.device) {
      const deviceLabels = {
        ios: "iOS",
        android: "Android",
        desktop: "桌面端",
        mobile: "移动端",
      };
      targetParts.push(`设备：${deviceLabels[cfg.device] || cfg.device}`);
    }
    if (cfg.political_channels_only) targetParts.push("仅在政治与事件类频道展示");
    if (cfg.exclude_political_channels) targetParts.push("不在政治与事件类频道展示");
    body.append(
      makeEl("p", "muted", `用户定向：${targetParts.join(" · ") || "已设置"}`)
    );
  } else if (order.target_type === "bots") {
    const cfg = order.target_config || {};
    const bots = Array.isArray(cfg.bots) && cfg.bots.length
      ? cfg.bots
      : (Array.isArray(cfg.bot_ids) ? cfg.bot_ids : []).map((name) => ({
          username: String(name || "").replace(/^@/, ""),
          title: String(name || "").replace(/^@/, ""),
        }));
    const names = bots
      .map((bot) => {
        const username = String(bot.username || bot.channel || "").replace(/^@/, "");
        return username
          ? `${bot.title || username} (@${username})`
          : bot.title || "";
      })
      .filter(Boolean);
    body.append(
      makeEl("p", "muted", `机器人定向：${names.join("、") || "已设置"}`)
    );
  } else if (Array.isArray(order.target_channels) && order.target_channels.length) {
    body.append(
      makeEl("p", "muted", `目标频道：${order.target_channels.join("、")}`)
    );
  }
  if (order.promote_url) {
    const link = makeEl("a", null, order.promote_url);
    link.href = order.promote_url;
    link.target = "_blank";
    link.rel = "noreferrer";
    body.append(link);
  }
  if (order.text) body.append(makeEl("p", null, order.text));
  if (order.decline_reason) {
    body.append(
      makeEl(
        "p",
        "muted",
        `审核意见：${[order.decline_reason.text, order.decline_reason.description].filter(Boolean).join(" · ")}`
      )
    );
  }
  if (order.error) body.append(makeEl("p", "danger-text", `错误：${order.error}`));
  if (order.shared_note) body.append(makeEl("p", "muted", `共享备注：${order.shared_note}`));
  const recovery = document.createElement("form");
  recovery.className = "toolbar-row";
  const actions = document.createElement("select");
  if (order.budget_pending) {
    actions.add(new Option("确认预算已追加", "budget_applied"));
    actions.add(new Option("确认追加未生效并退款", "budget_rejected"));
  } else if (["creating", "reconciling"].includes(order.status) && !order.ad_id) {
    actions.add(new Option("关联已创建的广告", "attach_ad"));
    actions.add(new Option("确认广告未创建并退款", "refund_creation"));
  } else if (order.delete_state || order.upstream_status === "missing") {
    if (["checking", "withdrawing"].includes(order.delete_state)) {
      actions.add(new Option("确认退回未执行，重新删除", "retry_withdrawal"));
      actions.add(new Option("确认预算已退回，继续删除", "resume_deletion"));
    }
    actions.add(new Option("确认广告已删除并结算退款", "close_deleted"));
  }
  if (actions.options.length && !["deleted", "failed", "revoked"].includes(order.status)) {
    const value = document.createElement("input");
    value.type = "number";
    value.step = "any";
    value.min = "0";
    const note = document.createElement("input");
    note.placeholder = "核对依据或流水号";
    note.title = "核对依据或流水号";
    note.required = true;
    note.minLength = 4;
    note.maxLength = 500;
    const syncValue = () => {
      value.hidden = !["attach_ad", "close_deleted", "resume_deletion"].includes(actions.value);
      value.required = !value.hidden;
      value.placeholder = actions.value === "attach_ad" ? "Telegram Ads 广告 ID" : "上游实际退回预算";
      value.title = value.placeholder;
    };
    actions.addEventListener("change", syncValue);
    syncValue();
    const submit = makeEl("button", "ghost small", "确认核对结果");
    submit.type = "submit";
    recovery.append(actions, value, note, submit);
    recovery.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (!window.confirm("确认已核对 Telegram Ads 后提交这笔订单的处理结果？")) return;
      submit.disabled = true;
      try {
        const data = {
          action: actions.value, note: note.value.trim(),
          ad_id: actions.value === "attach_ad" ? Number(value.value) : null,
          returned_budget: ["close_deleted", "resume_deletion"].includes(actions.value) ? value.value : null,
        };
        const updated = await api(`/api/admin/portal/orders/${order.id}/reconcile`, {
          method: "POST", body: data,
        });
        showPortalOrderDetail(updated);
        await loadPortalAdmin(true);
      } catch (error) {
        toast(error.message, "error");
      } finally {
        submit.disabled = false;
      }
    });
    body.append(recovery);
  }
  if (order.can_delete && order.source !== "admin_share" && !order.budget_pending) {
    const remove = makeEl("button", "ghost small", "删除投流并结算");
    remove.type = "button";
    remove.addEventListener("click", async () => {
      if (!window.confirm("确认删除此广告并将可退预算退回用户余额？")) return;
      remove.disabled = true;
      try {
        const data = await api(`/api/admin/portal/orders/${order.id}/delete`, { method: "POST" });
        showPortalOrderDetail(data.order);
        await loadPortalAdmin(true);
      } catch (error) {
        toast(error.message, "error");
      } finally {
        remove.disabled = false;
      }
    });
    body.append(remove);
  }
  if (!$("portal-orders-dialog").open) $("portal-orders-dialog").showModal();
}

async function openPortalShareDialog(ad) {
  if (!state.portalAdminLoaded) await loadPortalAdmin();
  const select = $("portal-share-user");
  select.replaceChildren();
  for (const user of state.portalAdminUsers) {
    if (user.is_blocked) continue;
    select.append(
      new Option(`${portalUserLabel(user)} · ${fmtNumber(Number(user.balance_ton || 0))} TON`, String(user.id))
    );
  }
  if (!select.options.length) {
    toast("还没有可用的 Telegram 用户，请让用户先登录用户中心", "error");
    return;
  }
  state.portalShareAd = ad;
  $("portal-share-ad").textContent = `${ad.title || "未命名广告"} · #${ad.ad_id} · ${ad.status_label || ad.status}`;
  $("portal-share-form").reset();
  $("portal-share-result").hidden = true;
  $("portal-share-dialog").showModal();
}

async function submitPortalShare(event) {
  event.preventDefault();
  const ad = state.portalShareAd;
  if (!ad) return;
  const form = $("portal-share-form");
  withBusy(form, true);
  try {
    await api("/api/admin/portal/orders/share", {
      method: "POST",
      headers: JSON_HEADERS,
      body: JSON.stringify({
        account_id: ad.account_id,
        ad_id: ad.ad_id,
        user_id: Number($("portal-share-user").value),
        note: $("portal-share-note").value.trim(),
      }),
    });
    showResult($("portal-share-result"), "共享成功，用户现在只能查看和复制该投流", false);
    await loadPortalAdmin(true);
    toast("投流已共享给用户");
  } catch (error) {
    showResult($("portal-share-result"), error.message, true);
  } finally {
    withBusy(form, false);
  }
}

async function openPortalTransferDialog(ad) {
  if (ad.status === "active" && !ad.is_paused) {
    toast("广告正在投放，请先暂停后再转让", "error");
    return;
  }
  await ensurePortalAdminLoaded();
  const form = $("portal-transfer-form");
  form.reset();
  state.portalTransferNoteAuto = "";
  const select = $("portal-transfer-user");
  select.replaceChildren();
  for (const user of state.portalAdminUsers) {
    if (user.is_blocked) continue;
    select.append(
      new Option(
        `${portalUserLabel(user)} · ${fmtNumber(Number(user.balance_ton || 0))} TON`,
        String(user.id)
      )
    );
  }
  if (!select.options.length) {
    toast("还没有可用的 Telegram 用户，请让用户先登录用户中心", "error");
    return;
  }
  state.portalTransferAd = ad;
  state.portalTransferQuote = null;
  state.portalTransferRequest += 1;
  $("portal-transfer-ad").textContent =
    `${ad.title || "未命名广告"} · #${ad.ad_id} · ${ad.status_label || ad.status}`;
  $("portal-transfer-result").hidden = true;
  const quoteBox = $("portal-transfer-quote");
  quoteBox.hidden = true;
  quoteBox.replaceChildren();
  $("portal-transfer-submit").disabled = true;
  setBusyButton($("portal-transfer-submit"), false);
  $("portal-transfer-dialog").showModal();
  await refreshPortalTransferQuote();
}

async function refreshPortalTransferQuote() {
  const ad = state.portalTransferAd;
  const userId = $("portal-transfer-user").value;
  if (!ad || !userId) return;
  const request = state.portalTransferRequest + 1;
  state.portalTransferRequest = request;
  const box = $("portal-transfer-quote");
  box.hidden = false;
  box.replaceChildren(makeEl("p", "muted", "正在计算转让价…"));
  $("portal-transfer-submit").disabled = true;
  try {
    const quote = await api(
      `/api/admin/portal/orders/transfer-quote?account_id=${encodeURIComponent(
        ad.account_id
      )}&ad_id=${ad.ad_id}&user_id=${userId}`
    );
    if (request !== state.portalTransferRequest) return;
    state.portalTransferQuote = quote;
    renderPortalTransferQuote(quote);
    $("portal-transfer-submit").disabled = !quote.can_transfer;
    $("portal-transfer-submit").textContent = quote.can_transfer
      ? `确认转让并扣 ${fmtNumber(Number(quote.transfer_price))} TON`
      : "当前不能转让";
  } catch (error) {
    if (request !== state.portalTransferRequest) return;
    state.portalTransferQuote = null;
    box.replaceChildren(makeEl("p", "danger-text", error.message));
    $("portal-transfer-submit").disabled = true;
    $("portal-transfer-submit").textContent = "当前不能转让";
  }
}

function renderPortalTransferQuote(quote) {
  const box = $("portal-transfer-quote");
  box.replaceChildren();
  const note = $("portal-transfer-note");
  if (note && (!note.value.trim() || note.value === state.portalTransferNoteAuto)) {
    const template =
      `管理员转让广告：广告价值 ${quote.budget_user} TON，` +
      "删除广告自动退费";
    state.portalTransferNoteAuto = template;
    note.value = template;
  }
  const grid = makeEl("div", "metric-grid");
  addMetric(grid, "用户价系数", quote.factor);
  addMetric(
    grid,
    "已消耗（平台承担）",
    `${fmtNumber(Number(quote.spent_user))} TON`
  );
  addMetric(
    grid,
    "剩余预算（用户支付）",
    `${fmtNumber(Number(quote.transfer_price))} TON`
  );
  addMetric(
    grid,
    "广告总预算（用户价）",
    `${fmtNumber(Number(quote.budget_user))} TON`
  );
  addMetric(
    grid,
    "用户当前余额",
    `${fmtNumber(Number(quote.user_balance))} TON`
  );
  addMetric(
    grid,
    "转让后余额",
    `${fmtNumber(Number(quote.balance_after))} TON`
  );
  box.append(grid);
  if (Number(quote.balance_after) < 0) {
    box.append(
      makeEl(
        "p",
        "danger-text",
        "用户余额不足，转让后余额会变成负数；确认后仍会扣费。"
      )
    );
  }
  box.append(
    makeEl(
      "p",
      "muted small-text",
      `上游已消耗 ${quote.spent_upstream}，上游剩余 ${quote.remaining_upstream}；转让只收取剩余预算。`
    )
  );
}

async function submitPortalTransfer(event) {
  event.preventDefault();
  const ad = state.portalTransferAd;
  const quote = state.portalTransferQuote;
  if (!ad || !quote || !quote.can_transfer) {
    toast("当前不能转让", "error");
    return;
  }
  const userId = Number($("portal-transfer-user").value);
  if (
    !window.confirm(
      `确认转让该广告？\n用户支付剩余预算：${fmtNumber(
        Number(quote.transfer_price)
      )} TON\n已消耗 ${fmtNumber(
        Number(quote.spent_user)
      )} TON 由平台承担\n转让后用户余额：${fmtNumber(
        Number(quote.balance_after)
      )} TON\n${
        Number(quote.balance_after) < 0 ? "注意：用户余额将为负数。\n" : ""
      }`
    )
  ) {
    return;
  }
  const form = $("portal-transfer-form");
  withBusy(form, true);
  try {
    const order = await api("/api/admin/portal/orders/transfer", {
      method: "POST",
      headers: JSON_HEADERS,
      body: JSON.stringify({
        account_id: ad.account_id,
        ad_id: ad.ad_id,
        user_id: userId,
        note: $("portal-transfer-note").value.trim(),
      }),
    });
    showResult(
      $("portal-transfer-result"),
      `转让成功：订单 #${order.id}，已扣用户 ${fmtNumber(
        Number(quote.transfer_price)
      )} TON；已消耗 ${fmtNumber(
        Number(quote.spent_user)
      )} TON 由平台承担。`,
      false
    );
    await loadPortalAdmin(true);
    await loadAds(true);
    toast("广告已转让给用户");
  } catch (error) {
    showResult($("portal-transfer-result"), error.message, true);
  } finally {
    withBusy(form, false);
  }
}

for (const button of document.querySelectorAll("[data-portal-admin-tab]")) {
  button.addEventListener("click", () =>
    showPortalAdminTab(button.dataset.portalAdminTab)
  );
}
$("portal-user-search").addEventListener("input", (event) => {
  state.portalUserSearch = event.currentTarget.value;
  renderPortalAdminUsers();
});
$("portal-admin-refresh").addEventListener("click", () => {
  state.portalAdminLoaded = false;
  void loadPortalAdmin(true);
});
$("portal-link-parse").addEventListener("click", () => void parsePortalLink());
$("portal-links-toggle").addEventListener("click", () => {
  state.portalLinksExpanded = !state.portalLinksExpanded;
  renderPortalAssignedLinks(state.portalAssignedLinks);
});
$("portal-link-input").addEventListener("input", () => {
  state.portalLinkPreview = null;
  $("portal-link-confirm").disabled = true;
  $("portal-link-preview").hidden = true;
});
$("portal-orders-sync").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  setBusyButton(button, true, "同步中…");
  try {
    const data = await api("/api/admin/portal/sync", { method: "POST" });
    await loadPortalAdmin(true);
    toast(`已同步 ${data.synced} 个投流订单`);
  } catch (error) {
    toast(error.message, "error");
  } finally {
    setBusyButton(button, false);
  }
});

for (const [closeId, dialogId] of [
  ["portal-balance-close", "portal-balance-dialog"],
  ["portal-balance-cancel", "portal-balance-dialog"],
  ["portal-links-close", "portal-links-dialog"],
  ["portal-links-cancel", "portal-links-dialog"],
  ["portal-orders-close", "portal-orders-dialog"],
  ["portal-share-close", "portal-share-dialog"],
  ["portal-share-cancel", "portal-share-dialog"],
  ["portal-transfer-close", "portal-transfer-dialog"],
  ["portal-transfer-cancel", "portal-transfer-dialog"],
]) {
  $(closeId).addEventListener("click", () => $(dialogId).close());
}
$("portal-balance-form").addEventListener("submit", submitPortalBalance);
$("portal-links-form").addEventListener("submit", submitPortalLinks);
$("portal-share-form").addEventListener("submit", submitPortalShare);
$("portal-transfer-user").addEventListener("change", () =>
  void refreshPortalTransferQuote()
);
$("portal-transfer-form").addEventListener("submit", submitPortalTransfer);
