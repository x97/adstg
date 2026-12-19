"use strict";

(() => {
  for (const type of ["gesturestart", "gesturechange", "gestureend"]) {
    document.addEventListener(
      type,
      (event) => event.preventDefault(),
      { passive: false }
    );
  }
  document.addEventListener(
    "touchmove",
    (event) => {
      if (event.touches.length > 1) event.preventDefault();
    },
    { passive: false }
  );

  const $ = (id) => document.getElementById(id);

  let telegram = window.Telegram?.WebApp;
  let telegramInApp = false;

  async function initTelegram() {
    let inTelegram = /tgWebApp(?:Data|Platform|Version)=/.test(location.hash);
    try {
      const stored = JSON.parse(sessionStorage.getItem("__telegram__initParams"));
      inTelegram ||= Boolean(stored?.tgWebAppData || stored?.tgWebAppPlatform);
    } catch {
      // The URL still identifies a fresh launch in storage-restricted clients.
    }
    if (!telegram && inTelegram) {
      await new Promise((resolve) => {
        const script = document.createElement("script");
        script.src = $("portal-script").dataset.src;
        script.onload = script.onerror = resolve;
        document.head.append(script);
      });
      telegram = window.Telegram?.WebApp;
    }
    telegramInApp = Boolean(
      telegram && (telegram.initData || (telegram.platform && telegram.platform !== "unknown"))
    );
    try {
      if (!telegram) return;
      telegram.ready();
      telegram.expand();
    } catch {
      // Older Telegram clients may not expose these helpers.
    }
  }

  function openTelegramLink(anchor) {
    if (!anchor) return;
    anchor.addEventListener("click", (event) => {
      const url = anchor.href || "";
      if (
        !telegramInApp ||
        typeof telegram.openTelegramLink !== "function" ||
        !/^https:\/\/(?:t\.me|telegram\.me)\//i.test(url)
      ) {
        return;
      }
      event.preventDefault();
      telegram.openTelegramLink(url);
    });
  }

  const STATUS_CLASS = {
    active: "status-active",
    paused: "status-paused",
    in_review: "status-review",
    ready_for_review: "status-review",
    on_hold: "status-paused",
    declined: "status-declined",
    failed: "status-failed",
    stopped: "status-stopped",
    deleted: "status-deleted",
    completed: "status-completed",
    revoked: "status-revoked",
    creating: "status-creating",
    reconciling: "status-review",
    unknown: "status-review",
  };

  const REVIEW_STATUSES = new Set([
    "in_review",
    "ready_for_review",
    "creating",
    "reconciling",
    "unknown",
  ]);
  const ENDED_STATUSES = new Set([
    "failed",
    "deleted",
    "completed",
    "revoked",
  ]);
  const EDITABLE_STATUSES = new Set([
    "in_review",
    "ready_for_review",
    "on_hold",
    "declined",
    "stopped",
    "paused",
  ]);

  const TX_KINDS = {
    recharge: { label: "余额充值", icon: "＋" },
    adjust: { label: "余额调整", icon: "±" },
    ai_image: { label: "AI 生图", icon: "✦" },
    link_purchase: { label: "推广链接开通", icon: "◎" },
    order: { label: "投流消费", icon: "↗" },
    refund: { label: "退款", icon: "↩" },
  };

  const DRAFT_KEY_PREFIX = "adstg:portal:create-draft:";
  const DRAFT_VERSION = 1;
  const DRAFT_PHOTO_LIMIT = 2_500_000;

  const state = {
    dashboard: null,
    config: null,
    user: null,
    balance: "0",
    links: [],
    linksLoaded: false,
    selectedLinkId: null,
    linkAddResult: null,
    linkAddBusy: false,
    resolvedTargets: [],
    targetErrors: [],
    targetMode: "channels",
    targetOptions: null,
    targetOptionsPromise: null,
    userTarget: {
      countries: [],
      locations: [],
      languages: [],
      topics: [],
      excludeTopics: [],
    },
    audienceTargets: [],
    audienceErrors: [],
    excludeAudienceTargets: [],
    excludeAudienceErrors: [],
    botTargets: [],
    botErrors: [],
    locationSearchTimer: null,
    locationSearchToken: 0,
    orders: [],
    ordersLoaded: false,
    ordersFilter: "all",
    transactionsLoaded: false,
    transactionsDays: 30,
    photoFile: null,
    photoUrl: "",
    photoIsObjectUrl: false,
    aiPricePaid: 0,
    generatedAI: null,
    aiGenerating: false,
    pendingAction: false,
    currentOrder: null,
    orderPageOrder: null,
    orderBudgetOrder: null,
    rechargeConfig: null,
    rechargeAmount: "",
    rechargePreviewTon: null,
    rechargeOrders: [],
    rechargeOrder: null,
    rechargeConfirmAmount: null,
    rechargeSubmitting: false,
    rechargePollTimer: null,
    rechargeCountdownTimer: null,
    confirmResolve: null,
    previewSticky: null,
    previewStickyOrigin: null,
    copySource: null,
    draftTimer: null,
    draftRestored: false,
    draftRestoring: false,
    draftPhotoDataUrl: "",
    draftPhotoSkipped: false,
  };

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  function append(parent, ...children) {
    for (const child of children) {
      if (child) parent.append(child);
    }
    return parent;
  }

  function api(path, options = {}) {
    const opts = { credentials: "same-origin", ...options };
    if (opts.body !== undefined && !(opts.body instanceof FormData)) {
      opts.headers = { "Content-Type": "application/json", ...(opts.headers || {}) };
      if (typeof opts.body !== "string") opts.body = JSON.stringify(opts.body);
    }
    return fetch(path, opts)
      .then(async (response) => {
        let payload = null;
        try {
          payload = await response.json();
        } catch (error) {
          payload = null;
        }
        if (response.status === 401) {
          window.location.replace("/portal/login");
          throw new Error("登录已过期，请重新登录");
        }
        if (!response.ok || !payload || payload.ok !== true) {
          const message =
            (payload && payload.error && payload.error.message) ||
            `请求失败（HTTP ${response.status}）`;
          throw new Error(message);
        }
        return payload.data;
      });
  }

  let toastTimer = null;
  function toast(message, type = "") {
    const box = $("portal-toast");
    box.textContent = message;
    box.className = `portal-toast ${type}`.trim();
    box.hidden = false;
    window.clearTimeout(toastTimer);
    toastTimer = window.setTimeout(() => {
      box.hidden = true;
    }, 4200);
  }

  function fmtMoney(value, maxDigits = 4) {
    const number = Number(value);
    if (!Number.isFinite(number)) return String(value || "0");
    return number.toLocaleString("zh-CN", {
      maximumFractionDigits: maxDigits,
      minimumFractionDigits: 0,
    });
  }

  function fmtInt(value) {
    const number = Number(value);
    if (!Number.isFinite(number)) return String(value || "0");
    return number.toLocaleString("zh-CN", { maximumFractionDigits: 0 });
  }

  function fmtTime(value) {
    if (!value) return "—";
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return String(value);
    return date.toLocaleString("zh-CN", { hour12: false });
  }

  function fmtDateShort(value) {
    if (!value) return "—";
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return String(value);
    return `${date.getMonth() + 1}月${date.getDate()}日 ${String(
      date.getHours()
    ).padStart(2, "0")}:${String(date.getMinutes()).padStart(2, "0")}`;
  }

  function safeUrl(value) {
    return /^(https?:\/\/|tg:\/\/)/i.test(String(value || "").trim())
      ? String(value).trim()
      : "";
  }

  function statusClass(status) {
    return STATUS_CLASS[status] || "status-completed";
  }

  function setBusyButton(button, busy, text) {
    if (!button) return;
    if (busy) {
      if (!button.dataset.label) button.dataset.label = button.textContent;
      button.disabled = true;
      if (text) button.textContent = text;
    } else {
      button.disabled = false;
      if (button.dataset.label) {
        button.textContent = button.dataset.label;
        delete button.dataset.label;
      }
    }
  }

  function showResult(node, message, isError = false) {
    if (!node) return;
    node.textContent = message;
    node.className = `portal-result ${isError ? "error" : "success"}`;
    node.hidden = false;
  }

  function hideResult(node) {
    if (node) node.hidden = true;
  }

  function setBalance(value) {
    state.balance = String(value || "0");
    const text = `${fmtMoney(state.balance)} TON`;
    $("header-balance").textContent = text;
    $("dashboard-balance").textContent = fmtMoney(state.balance);
    $("transactions-balance").textContent = text;
    const rechargeBalance = $("recharge-balance");
    if (rechargeBalance) rechargeBalance.textContent = text;
    $("cost-balance").textContent = text;
    updateCost();
  }

  function renderUser(user) {
    state.user = user;
    $("portal-user-name").textContent = user.display_name || "Telegram 用户";
    $("portal-user-handle").textContent = user.username
      ? `@${user.username}`
      : `ID ${user.tg_user_id}`;
    $("welcome-name").textContent = user.first_name || user.display_name || "投放伙伴";
    setBalance(user.balance_ton || "0");

    const avatar = $("portal-avatar");
    avatar.replaceChildren();
    const fallback = document.createElement("span");
    fallback.textContent = (user.first_name || user.username || "TG").slice(0, 1).toUpperCase();
    avatar.append(fallback);
    const photo = /^https:\/\/(?:t\.me|telegram\.me)\//i.test(
      user.photo_url || ""
    )
      ? user.photo_url
      : "";
    if (photo) {
      const image = new Image();
      image.alt = "";
      image.referrerPolicy = "no-referrer";
      image.onload = () => avatar.replaceChildren(image);
      image.src = photo;
    }
  }

  async function loadDashboard(showError = true) {
    try {
      const data = await api("/portal/api/dashboard");
      state.dashboard = data;
      state.config = data.config || state.config;
      renderUser(data.user);
      renderDashboard(data);
      updateCreateConfig();
      updateRechargeHint();
      return data;
    } catch (error) {
      if (showError) toast(error.message, "error");
      return null;
    }
  }

  function renderDashboard(data) {
    const stats = data.stats || {};
    $("dashboard-spent").textContent = `${fmtMoney(stats.spent_total_ton)} TON`;
    $("dashboard-budget").textContent = `${fmtMoney(stats.budget_total_ton)} TON`;
    $("dashboard-views").textContent = fmtInt(stats.views);
    $("stat-active").textContent = fmtInt(stats.active_count);
    $("stat-orders").textContent = fmtInt(stats.order_count);
    $("stat-views").textContent = fmtInt(stats.views);
    $("stat-clicks").textContent = fmtInt(stats.clicks);

    const ordersBox = $("dashboard-orders");
    ordersBox.replaceChildren();
    if (!data.recent_orders || !data.recent_orders.length) {
      ordersBox.append(el("p", "portal-empty", "还没有投流订单，创建第一笔投放吧。"));
    } else {
      for (const order of data.recent_orders) {
        const row = el("button", "dash-order");
        row.type = "button";
        row.addEventListener("click", () => void openOrderDialog(order.id));
        const main = el("div", "dash-order-main");
        main.append(el("strong", null, order.title || "未命名投流"));
        main.append(el("span", null, `${order.link_title || "推广链接"} · ${fmtMoney(order.budget_input)} TON`));
        const stats = el("div", "dash-order-stats");
        for (const [label, value] of [
          ["已消耗", `${fmtMoney(order.spent_budget)} TON`],
          ["剩余预算", `${fmtMoney(order.remaining_budget)} TON`],
          ["曝光", fmtInt(order.views)],
          ["点击", fmtInt(order.clicks)],
        ]) {
          const item = el("span", "dash-order-stat");
          item.append(el("em", null, label), el("b", null, value));
          stats.append(item);
        }
        main.append(stats);
        const side = el("div", "dash-order-side");
        side.append(el("span", `order-status ${statusClass(order.status)}`, order.status_label));
        side.append(el("em", null, fmtDateShort(order.created_at)));
        append(row, main, side);
        ordersBox.append(row);
      }
    }

    const txBox = $("dashboard-transactions");
    txBox.replaceChildren();
    if (!data.recent_transactions || !data.recent_transactions.length) {
      txBox.append(el("p", "portal-empty", "还没有资金变动记录。"));
    } else {
      for (const tx of data.recent_transactions) {
        txBox.append(renderDashboardTx(tx));
      }
    }
    window.requestAnimationFrame(() => setupTxToggles(txBox));
  }

  function appendTxDescription(main, description, metaText, prefix) {
    const desc = el("strong", `${prefix}-desc`, description);
    const meta = el("div", `${prefix}-meta`);
    meta.append(el("span", null, metaText));
    const more = el("button", `${prefix}-more`, "展开");
    more.type = "button";
    more.hidden = true;
    more.addEventListener("click", () => {
      const expanded = main.classList.toggle("expanded");
      more.textContent = expanded ? "收起" : "展开";
    });
    meta.append(more);
    main.append(desc, meta);
  }

  function setupTxToggles(root) {
    for (const desc of root.querySelectorAll(".dash-tx-desc, .tx-desc")) {
      const main = desc.parentElement;
      const more = main?.querySelector(".dash-tx-more, .tx-more");
      if (!main || !more || main.classList.contains("expanded")) continue;
      more.hidden = desc.scrollWidth <= desc.clientWidth + 1;
    }
  }

  function renderDashboardTx(tx) {
    const amount = Number(tx.amount_ton);
    const kind = TX_KINDS[tx.kind] || { label: tx.kind, icon: "·" };
    const row = el("div", "dash-tx");
    const icon = el("span", "dash-tx-icon", kind.icon);
    const main = el("div", "dash-tx-main");
    appendTxDescription(
      main,
      tx.description || kind.label,
      fmtTime(tx.created_at),
      "dash-tx"
    );
    const amountNode = el(
      "span",
      `dash-tx-amount ${amount >= 0 ? "amount-plus" : "amount-minus"}`,
      `${amount >= 0 ? "+" : ""}${fmtMoney(tx.amount_ton)} TON`
    );
    append(row, icon, main, amountNode);
    return row;
  }

  async function loadLinks(force = false) {
    if (state.linksLoaded && !force) {
      renderLinks();
      return;
    }
    try {
      const data = await api("/portal/api/links");
      state.links = data.links || [];
      state.linksLoaded = true;
      if (!state.links.some((link) => link.id === state.selectedLinkId)) {
        state.selectedLinkId = state.links.length ? state.links[0].id : null;
      }
      renderLinks();
    } catch (error) {
      toast(error.message, "error");
    }
  }

  function maxAdsPerLink() {
    return Number((state.config && state.config.max_ads_per_link) || 0);
  }

  function linkDisplayName(link) {
    return String((link && (link.title || link.username || link.id)) || "").trim();
  }

  function linkReachedAdLimit(link) {
    const maxAds = maxAdsPerLink();
    return Boolean(maxAds > 0 && link && Number(link.ad_count || 0) >= maxAds);
  }

  function linkAdLimitMessage(link) {
    const maxAds = maxAdsPerLink();
    const name = linkDisplayName(link);
    return name
      ? `该链接 ${name} 已创建 ${maxAds} 条广告达到上限，请删除一条该链接的广告再尝试`
      : `该链接已创建 ${maxAds} 条广告达到上限，请删除一条该链接的广告再尝试`;
  }

  function renderLinks() {
    const box = $("create-links");
    box.replaceChildren();
    $("create-links-empty").hidden = state.links.length > 0;
    if (!state.links.length) {
      $("create-link-detail").hidden = true;
      updateCost();
      return;
    }
    for (const link of state.links) {
      const card = el("label", "create-link");
      const input = document.createElement("input");
      input.type = "radio";
      input.name = "portal-link";
      input.value = String(link.id);
      input.checked = link.id === state.selectedLinkId;
      input.addEventListener("change", () => selectLink(link.id));
      const icon = el("span", "link-kind");
      icon.append(linkIcon(link.kind));
      const body = el("div", "create-link-body");
      body.append(el("strong", null, link.title || "推广链接"));
      body.append(el("span", null, `${kindLabel(link.kind)}${link.username ? ` · @${link.username}` : ""}`));
      body.append(el("small", null, link.entity_id
        ? `ID ${link.entity_id}`
        : "已开通链接"));
      const maxAds = maxAdsPerLink();
      if (maxAds > 0) {
        const reached = linkReachedAdLimit(link);
        body.append(
          el(
            "small",
            reached ? "link-limit-text" : null,
            reached
              ? `已创建 ${maxAds}/${maxAds} 条广告（已达上限）`
              : `已创建 ${Number(link.ad_count || 0)}/${maxAds} 条广告（不含已删除）`
          )
        );
      }
      const check = el("span", "create-link-check");
      append(card, input, icon, body, check);
      card.classList.toggle("selected", link.id === state.selectedLinkId);
      card.classList.toggle("full", linkReachedAdLimit(link));
      box.append(card);
    }
    renderLinkDetail();
    updatePreview();
  }

  function linkIcon(kind) {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    if (kind === "bot") path.setAttribute("d", "M9 4h6M12 4v4m-6 4h12a2 2 0 0 1 2 2v4a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2v-4a2 2 0 0 1 2-2Zm3 4h.01M15 12h.01");
    else if (kind === "website") path.setAttribute("d", "M12 3a9 9 0 1 1 0 18 9 9 0 0 1 0-18Zm-9 9h18M12 3c2.4 2.4 3.6 5.4 3.6 9s-1.2 6.6-3.6 9c-2.4-2.4-3.6-5.4-3.6-9S9.6 5.4 12 3Z");
    else path.setAttribute("d", "M4 6h16M4 12h10M4 18h7");
    svg.append(path);
    return svg;
  }

  function kindLabel(kind) {
    if (kind === "bot") return "Telegram 机器人";
    if (kind === "user") return "Telegram 用户";
    if (kind === "website") return "网站链接";
    return "Telegram 频道";
  }

  function selectLink(linkId) {
    state.selectedLinkId = linkId;
    for (const card of $("create-links").querySelectorAll(".create-link")) {
      const input = card.querySelector("input");
      const selected = Number(input.value) === Number(linkId);
      input.checked = selected;
      card.classList.toggle("selected", selected);
    }
    renderLinkDetail();
    updatePreview();
    updateCost();
    scheduleSaveDraft();
  }

  function selectedLink() {
    return state.links.find((link) => Number(link.id) === Number(state.selectedLinkId)) || null;
  }

  function renderLinkDetail() {
    const box = $("create-link-detail");
    const link = selectedLink();
    box.replaceChildren();
    if (!link) {
      box.hidden = true;
      return;
    }
    box.hidden = false;
    box.append(el("strong", null, "推广对象："));
    box.append(el("span", "channel-chip", kindLabel(link.kind)));
    if (link.username) {
      box.append(el("span", "channel-chip", `@${link.username}`));
    }
    if (link.entity_id) {
      box.append(el("span", "channel-chip", `ID ${link.entity_id}`));
    }
    if (link.description) {
      box.append(el("span", null, ` · ${link.description}`));
    }
    if (linkReachedAdLimit(link)) {
      box.append(
        el("p", "link-limit-warning", linkAdLimitMessage(link))
      );
    }
  }

  function linkPriceText() {
    const config = state.config || {};
    const price = Number(config.link_price_ton || 0);
    return price > 0 ? `${fmtMoney(config.link_price_ton)} TON` : "免费";
  }

  function openLinkAddDialog() {
    const dialog = $("link-add-dialog");
    const error = $("link-add-error");
    state.linkAddResult = null;
    state.linkAddBusy = false;
    $("link-add-price").textContent = linkPriceText();
    $("link-add-input").value = "";
    $("link-add-preview").hidden = true;
    error.hidden = true;
    error.textContent = "";
    const price = Number((state.config || {}).link_price_ton || 0);
    const confirm = $("link-add-confirm");
    confirm.disabled = true;
    confirm.textContent = price > 0 ? `确认开通（${linkPriceText()}）` : "确认开通";
    $("link-add-cancel").disabled = false;
    $("link-add-parse").disabled = false;
    $("link-add-close").disabled = false;
    if (!dialog.open) dialog.showModal();
    window.setTimeout(() => {
      if (dialog.open) $("link-add-input").focus();
    }, 0);
  }

  function closeLinkAddDialog() {
    if (state.linkAddBusy) return;
    const dialog = $("link-add-dialog");
    if (dialog.open) dialog.close();
  }

  function resetLinkAddPreview() {
    state.linkAddResult = null;
    $("link-add-preview").hidden = true;
    $("link-add-error").hidden = true;
    const confirm = $("link-add-confirm");
    const price = Number((state.config || {}).link_price_ton || 0);
    confirm.disabled = true;
    confirm.textContent = price > 0 ? `确认开通（${linkPriceText()}）` : "确认开通";
  }

  function renderLinkAddPreview(data) {
    const preview = $("link-add-preview");
    preview.hidden = false;
    $("link-add-kind").textContent = data.kind === "bot" ? "机器人" : "频道";
    $("link-add-title").textContent =
      data.title || data.username || data.url || "推广链接";
    const meta = [];
    if (data.username) meta.push(`@${data.username}`);
    if (data.entity_id) meta.push(`ID ${data.entity_id}`);
    $("link-add-meta").textContent = meta.join(" · ") || data.url || "";
    const feeNode = $("link-add-fee");
    const note = $("link-add-note");
    const price = Number(data.price_ton || 0);
    const feeText = price > 0 ? `${fmtMoney(data.price_ton)} TON` : "免费";
    note.classList.remove("warn");
    if (data.already_assigned) {
      feeNode.textContent = "已开通 · 无需支付";
      note.textContent =
        "该链接已在你的可用列表中，确认后将直接选中用于投流。";
    } else {
      feeNode.textContent = feeText;
      if (!data.can_afford) {
        const shortfall = Math.max(
          0,
          price - Number(data.balance_ton || 0)
        );
        note.textContent = `余额不足，还差 ${fmtMoney(shortfall)} TON，请先充值后再开通。`;
        note.classList.add("warn");
      } else {
        note.textContent =
          "确认后将立即从余额扣费并开通该链接，开通后即可选择用于投流。";
      }
    }
    $("link-add-balance").textContent = `${fmtMoney(data.balance_ton)} TON`;
    const confirm = $("link-add-confirm");
    confirm.textContent = data.already_assigned
      ? "使用该链接"
      : `确认开通（${feeText}）`;
    confirm.disabled = data.already_assigned ? false : !data.can_afford;
  }

  async function parseUserLink() {
    if (state.linkAddBusy) return;
    const input = $("link-add-input");
    const url = input.value.trim();
    const error = $("link-add-error");
    error.hidden = true;
    error.textContent = "";
    $("link-add-preview").hidden = true;
    state.linkAddResult = null;
    const confirm = $("link-add-confirm");
    confirm.disabled = true;
    confirm.textContent = Number((state.config || {}).link_price_ton || 0) > 0
      ? `确认开通（${linkPriceText()}）`
      : "确认开通";
    if (!url) {
      error.textContent = "请输入频道或机器人主页链接";
      error.hidden = false;
      return;
    }
    const button = $("link-add-parse");
    setBusyButton(button, true, "解析中…");
    try {
      const data = await api("/portal/api/links/parse", {
        method: "POST",
        body: { url },
      });
      state.linkAddResult = data;
      renderLinkAddPreview(data);
    } catch (err) {
      error.textContent = (err && err.message) || "链接解析失败，请稍后重试";
      error.hidden = false;
    } finally {
      setBusyButton(button, false);
    }
  }

  async function purchaseUserLink() {
    const result = state.linkAddResult;
    if (!result || state.linkAddBusy) return;
    const url = $("link-add-input").value.trim() || result.url || "";
    const error = $("link-add-error");
    error.hidden = true;
    error.textContent = "";
    const confirm = $("link-add-confirm");
    const cancel = $("link-add-cancel");
    const parseButton = $("link-add-parse");
    const closeButton = $("link-add-close");
    state.linkAddBusy = true;
    cancel.disabled = true;
    parseButton.disabled = true;
    closeButton.disabled = true;
    setBusyButton(
      confirm,
      true,
      result.already_assigned ? "处理中…" : "开通中…"
    );
    try {
      const data = await api("/portal/api/links/purchase", {
        method: "POST",
        body: { url },
      });
      const link = data && data.link;
      if (data && data.balance_ton !== undefined) {
        setBalance(data.balance_ton);
      }
      state.transactionsLoaded = false;
      state.linkAddBusy = false;
      $("link-add-dialog").close();
      if (link && link.id) {
        await loadLinks(true);
        if (state.links.some((item) => Number(item.id) === Number(link.id))) {
          selectLink(link.id);
        }
      }
      if (data && data.purchased) {
        const price = Number(data.price_ton || 0);
        toast(
          price > 0
            ? `推广链接已开通，已扣除 ${fmtMoney(data.price_ton)} TON`
            : "推广链接已开通",
          "success"
        );
      } else {
        toast("该链接已开通，可直接用于投流", "success");
      }
    } catch (err) {
      error.textContent = (err && err.message) || "开通失败，请稍后重试";
      error.hidden = false;
    } finally {
      state.linkAddBusy = false;
      setBusyButton(confirm, false);
      cancel.disabled = false;
      parseButton.disabled = false;
      closeButton.disabled = false;
    }
  }

  function targetKey(item) {
    return String(item.username || item.channel || "")
      .replace(/^@/, "")
      .toLowerCase();
  }

  function renderTargetChips() {
    const box = $("create-target-chips");
    box.replaceChildren();
    if (!state.resolvedTargets.length) {
      box.append(el("span", "target-empty", "还未解析目标频道"));
      return;
    }
    for (const target of state.resolvedTargets) {
      const chip = el("span", "target-chip");
      const main = el("span", "target-chip-main");
      main.append(el("strong", null, target.title || target.username || target.channel));
      main.append(el("small", null, target.username ? `@${target.username}` : target.channel));
      const remove = el("button", "target-chip-remove", "×");
      remove.type = "button";
      remove.title = `移除 ${target.title || target.username}`;
      remove.setAttribute("aria-label", `移除 ${target.title || target.username}`);
      remove.addEventListener("click", () => {
        state.resolvedTargets = state.resolvedTargets.filter(
          (item) => targetKey(item) !== targetKey(target)
        );
        renderTargetChips();
        scheduleSaveDraft();
      });
      chip.append(main, remove);
      box.append(chip);
    }
  }

  function showTargetError(messages) {
    const box = $("create-target-error");
    if (!messages || !messages.length) {
      box.hidden = true;
      box.textContent = "";
      return;
    }
    box.textContent = messages.join("\n");
    box.hidden = false;
  }

  async function parseTargets() {
    const input = $("create-targets");
    const button = $("create-targets-parse");
    const raw = input.value.trim();
    if (!raw) {
      showTargetError(["请先填写目标频道链接"]);
      return;
    }
    setBusyButton(button, true, "解析中…");
    showTargetError([]);
    try {
      const data = await api("/portal/api/targets/resolve", {
        method: "POST",
        body: { targets: raw },
      });
      const known = new Set(state.resolvedTargets.map(targetKey));
      const skipped = [];
      let accepted = 0;
      for (const channel of data.channels || []) {
        const key = targetKey(channel);
        if (!key || known.has(key)) continue;
        if (state.resolvedTargets.length >= 20) {
          skipped.push(channel);
          continue;
        }
        known.add(key);
        state.resolvedTargets.push(channel);
        accepted += 1;
      }
      const targetErrors = [...(data.errors || [])];
      if (skipped.length) {
        const names = skipped
          .map(
            (item) =>
              item.channel ||
              (item.username ? `@${item.username}` : "")
          )
          .filter(Boolean);
        targetErrors.push({
          channel: names.join("、"),
          message: "目标频道最多 20 个",
        });
      }
      state.targetErrors = targetErrors;
      renderTargetChips();
      const errors = targetErrors.map(
        (item) => `${item.channel}：${item.message}`
      );
      showTargetError(errors);
      const remainingChannels = [
        ...(data.errors || []).map((item) => item.channel),
        ...skipped
          .map(
            (item) =>
              item.channel ||
              (item.username ? `@${item.username}` : "")
          )
          .filter(Boolean),
      ];
      if (accepted) {
        input.value = remainingChannels.join("\n");
        toast(`已解析 ${accepted} 个目标频道`, "success");
      } else if (skipped.length) {
        input.value = remainingChannels.join("\n");
        toast("目标频道最多 20 个", "error");
      } else if (errors.length) {
        toast("频道解析失败，请检查链接", "error");
      }
      scheduleSaveDraft();
    } catch (error) {
      showTargetError([error.message]);
    } finally {
      setBusyButton(button, false);
    }
  }

  function resetTargets() {
    state.resolvedTargets = [];
    state.targetErrors = [];
    $("create-targets").value = "";
    renderTargetChips();
    showTargetError([]);
  }

  function selectedTargetChannels() {
    return state.resolvedTargets
      .map((item) => {
        const name = String(item.username || item.channel || "")
          .replace(/^@/, "")
          .trim();
        return name ? `@${name}` : "";
      })
      .filter(Boolean);
  }

  const USER_PICKER_CONFIG = {
    countries: {
      chips: "ms-countries-chips",
      input: "ms-countries-input",
      menu: "ms-countries-menu",
      stateKey: "countries",
      idField: "code",
      max: 8,
    },
    locations: {
      chips: "ms-locations-chips",
      input: "ms-locations-input",
      menu: "ms-locations-menu",
      stateKey: "locations",
      idField: "location_id",
      max: 20,
    },
    languages: {
      chips: "ms-languages-chips",
      input: "ms-languages-input",
      menu: "ms-languages-menu",
      stateKey: "languages",
      idField: "code",
      max: 8,
    },
    topics: {
      chips: "ms-topics-chips",
      input: "ms-topics-input",
      menu: "ms-topics-menu",
      stateKey: "topics",
      idField: "id",
      max: 20,
    },
    excludeTopics: {
      chips: "ms-excludeTopics-chips",
      input: "ms-excludeTopics-input",
      menu: "ms-excludeTopics-menu",
      stateKey: "excludeTopics",
      idField: "id",
      max: 20,
    },
  };

  function userPickerItems(picker) {
    const cfg = USER_PICKER_CONFIG[picker];
    return cfg ? state.userTarget[cfg.stateKey] || [] : [];
  }

  function pickerItemId(picker, item) {
    const cfg = USER_PICKER_CONFIG[picker];
    if (!cfg || !item) return "";
    return String(item[cfg.idField] ?? "");
  }

  function pickerItemLabel(picker, item) {
    const name = String(item.name || item.title || item.code || item.id || "");
    if (picker === "locations" && item.region) {
      return `${name} · ${item.region}`;
    }
    return name;
  }

  function targetOptionList(picker) {
    const options = state.targetOptions || {};
    if (picker === "countries") {
      return (options.countries || []).map((item) => ({
        id: item.code,
        name: item.name || item.code,
        sub: item.code,
      }));
    }
    if (picker === "languages") {
      return (options.languages || []).map((item) => ({
        id: item.code,
        name: item.name || item.code,
        sub: item.code,
      }));
    }
    if (picker === "topics" || picker === "excludeTopics") {
      return (options.topics || []).map((item) => ({
        id: item.id,
        name: item.name || String(item.id),
        sub: `#${item.id}`,
      }));
    }
    return [];
  }

  function closePickerMenu(picker) {
    const cfg = USER_PICKER_CONFIG[picker];
    if (!cfg) return;
    if (picker === "locations") {
      if (state.locationSearchTimer) {
        window.clearTimeout(state.locationSearchTimer);
        state.locationSearchTimer = null;
      }
      state.locationSearchToken = Number(state.locationSearchToken || 0) + 1;
    }
    const menu = $(cfg.menu);
    if (menu) {
      menu.hidden = true;
      menu.replaceChildren();
    }
  }

  function closeAllPickerMenus() {
    for (const picker of Object.keys(USER_PICKER_CONFIG)) {
      closePickerMenu(picker);
    }
  }

  function closeOtherPickerMenus(activePicker) {
    for (const picker of Object.keys(USER_PICKER_CONFIG)) {
      if (picker !== activePicker) closePickerMenu(picker);
    }
  }

  function isPickerMenuOpen(picker) {
    const cfg = USER_PICKER_CONFIG[picker];
    if (!cfg) return false;
    const menu = $(cfg.menu);
    return Boolean(menu && !menu.hidden);
  }

  function openPickerMenu(picker) {
    const cfg = USER_PICKER_CONFIG[picker];
    if (!cfg) return;
    const input = $(cfg.input);
    if (!input) return;
    if (picker === "locations" && input.disabled) return;
    closeOtherPickerMenus(picker);
    if (picker === "locations") {
      scheduleLocationSearch();
      return;
    }
    if (!state.targetOptions) {
      renderLocalPickerMenu(picker);
      void loadTargetOptions()
        .then(() => {
          if (isPickerMenuOpen(picker)) renderLocalPickerMenu(picker);
        })
        .catch(() => {});
      return;
    }
    renderLocalPickerMenu(picker);
  }

  function togglePickerMenu(picker) {
    if (isPickerMenuOpen(picker)) {
      closePickerMenu(picker);
      return;
    }
    openPickerMenu(picker);
  }

  function renderPickerChips(picker) {
    const cfg = USER_PICKER_CONFIG[picker];
    if (!cfg) return;
    const box = $(cfg.chips);
    if (!box) return;
    box.replaceChildren();
    for (const item of userPickerItems(picker)) {
      const chip = el("span", "ms-chip");
      const label = el("span", null, pickerItemLabel(picker, item));
      label.title = pickerItemLabel(picker, item);
      const remove = el("button", null, "×");
      remove.type = "button";
      remove.setAttribute("aria-label", `移除 ${pickerItemLabel(picker, item)}`);
      remove.addEventListener("click", () => {
        removePickerItem(picker, item);
      });
      chip.append(label, remove);
      box.append(chip);
    }
  }

  function renderAllUserPickers() {
    for (const picker of Object.keys(USER_PICKER_CONFIG)) {
      renderPickerChips(picker);
    }
    updateLocationsState();
    updateUserTargetSummary();
  }

  function showUserTargetError(messages) {
    const box = $("create-user-error");
    if (!box) return;
    if (!messages || !messages.length) {
      box.hidden = true;
      box.textContent = "";
      return;
    }
    box.textContent = messages.join("\n");
    box.hidden = false;
  }

  function userTargetSummaryParts() {
    const parts = [];
    const target = state.userTarget;
    const labels = (items, picker) =>
      items.map((item) => pickerItemLabel(picker, item)).filter(Boolean);
    if (target.countries.length) {
      parts.push(`国家/地区：${labels(target.countries, "countries").join("、")}`);
    }
    if (target.locations.length) {
      parts.push(`地区：${labels(target.locations, "locations").join("、")}`);
    }
    if (target.languages.length) {
      parts.push(`语言：${labels(target.languages, "languages").join("、")}`);
    }
    if (target.topics.length) {
      parts.push(`兴趣：${labels(target.topics, "topics").join("、")}`);
    }
    if (target.excludeTopics.length) {
      parts.push(
        `排除兴趣：${labels(target.excludeTopics, "excludeTopics").join("、")}`
      );
    }
    if (state.audienceTargets.length) {
      parts.push(`频道受众：${state.audienceTargets.length} 个`);
    }
    if (state.excludeAudienceTargets.length) {
      parts.push(`排除受众：${state.excludeAudienceTargets.length} 个`);
    }
    const deviceLabels = {
      "": "全部设备",
      ios: "iOS",
      android: "Android",
      desktop: "桌面端",
      mobile: "移动端",
    };
    const device = $("create-user-device") ? $("create-user-device").value : "";
    if (device) parts.push(`设备：${deviceLabels[device] || device}`);
    if ($("create-political-only") && $("create-political-only").checked) {
      parts.push("仅在政治与事件类频道展示");
    }
    if (
      $("create-exclude-political") &&
      $("create-exclude-political").checked
    ) {
      parts.push("不在政治与事件类频道展示");
    }
    return parts;
  }

  function updateUserTargetSummary() {
    const summary = $("create-user-summary");
    if (!summary) return;
    const parts = userTargetSummaryParts();
    summary.textContent = parts.length
      ? `当前用户定向：${parts.join("；")}`
      : "尚未设置用户定向条件";
  }

  function updateLocationsState() {
    const input = $("ms-locations-input");
    const hint = $("ms-locations-hint");
    if (!input || !hint) return;
    const countries = state.userTarget.countries;
    if (countries.length === 1) {
      input.disabled = false;
      input.placeholder = "搜索城市/地区（英文，至少 3 个字符）";
      hint.textContent = `在 ${countries[0].name || countries[0].code} 内搜索，最多 20 个`;
    } else {
      input.disabled = true;
      input.value = "";
      input.placeholder = "先选择 1 个国家/地区";
      hint.textContent =
        countries.length > 1
          ? "选择目标地区时只能保留 1 个国家/地区"
          : "先选择 1 个国家/地区后可搜索地区";
      closePickerMenu("locations");
    }
  }

  function onUserTargetChanged() {
    updateLocationsState();
    updateUserTargetSummary();
    scheduleSaveDraft();
  }

  function addPickerItem(picker, option) {
    const cfg = USER_PICKER_CONFIG[picker];
    if (!cfg) return;
    const items = userPickerItems(picker);
    const optionId = String(option.id);
    if (items.some((item) => pickerItemId(picker, item) === optionId)) return;
    if (items.length >= cfg.max) {
      toast(`最多选择 ${cfg.max} 个`, "error");
      return;
    }
    if (picker === "topics" || picker === "excludeTopics") {
      const otherKey = picker === "topics" ? "excludeTopics" : "topics";
      const other = state.userTarget[otherKey];
      if (other.some((item) => String(item.id) === optionId)) {
        toast("同一兴趣主题不能同时选择和排除", "error");
        return;
      }
      const total = state.userTarget.topics.length + state.userTarget.excludeTopics.length;
      if (total >= 20) {
        toast("兴趣主题与排除兴趣合计最多 20 个", "error");
        return;
      }
    }
    const item = { id: option.id, name: option.name };
    if (picker === "countries" || picker === "languages") {
      item.code = String(option.id);
    }
    items.push(item);
    if (picker === "countries") {
      if (state.userTarget.countries.length !== 1) {
        state.userTarget.locations = [];
        renderPickerChips("locations");
        closePickerMenu("locations");
      }
    }
    renderPickerChips(picker);
    onUserTargetChanged();
  }

  function removePickerItem(picker, item) {
    const cfg = USER_PICKER_CONFIG[picker];
    if (!cfg) return;
    const id = pickerItemId(picker, item);
    state.userTarget[cfg.stateKey] = userPickerItems(picker).filter(
      (entry) => pickerItemId(picker, entry) !== id
    );
    if (picker === "countries" && state.userTarget.countries.length !== 1) {
      state.userTarget.locations = [];
      renderPickerChips("locations");
    }
    renderPickerChips(picker);
    onUserTargetChanged();
  }

  function renderLocalPickerMenu(picker) {
    const cfg = USER_PICKER_CONFIG[picker];
    if (!cfg) return;
    const input = $(cfg.input);
    const menu = $(cfg.menu);
    if (!input || !menu) return;
    const query = input.value.trim().toLowerCase();
    const selected = new Set(
      userPickerItems(picker).map((item) => pickerItemId(picker, item))
    );
    const options = targetOptionList(picker).filter((option) => {
      if (selected.has(String(option.id))) return false;
      if (!query) return true;
      return (
        String(option.name).toLowerCase().includes(query) ||
        String(option.id).toLowerCase().includes(query)
      );
    });
    menu.replaceChildren();
    if (!state.targetOptions) {
      menu.append(el("div", "multi-select-empty", "正在加载选项…"));
      menu.hidden = false;
      return;
    }
    if (!options.length) {
      menu.append(el("div", "multi-select-empty", "没有匹配项"));
      menu.hidden = false;
      return;
    }
    for (const option of options.slice(0, 80)) {
      const button = el("button", "multi-select-option");
      button.type = "button";
      button.append(el("span", null, option.name));
      if (option.sub && option.sub !== option.name) {
        button.append(el("small", null, option.sub));
      }
      button.addEventListener("mousedown", (event) => event.preventDefault());
      button.addEventListener("click", (event) => {
        event.stopPropagation();
        addPickerItem(picker, option);
        const current = $(cfg.input);
        if (current) current.value = "";
        renderLocalPickerMenu(picker);
      });
      menu.append(button);
    }
    menu.hidden = false;
  }

  function renderLocationResults(locations) {
    const menu = $("ms-locations-menu");
    if (!menu) return;
    const selected = new Set(
      state.userTarget.locations.map((item) => String(item.location_id))
    );
    const available = (locations || []).filter(
      (item) => !selected.has(String(item.location_id))
    );
    menu.replaceChildren();
    if (!available.length) {
      menu.append(el("div", "multi-select-empty", "没有匹配的城市/地区"));
      menu.hidden = false;
      return;
    }
    for (const location of available) {
      const button = el("button", "multi-select-option");
      button.type = "button";
      button.append(el("span", null, location.name));
      const sub = [location.region, location.country_code]
        .filter(Boolean)
        .join(" · ");
      if (sub) button.append(el("small", null, sub));
      button.addEventListener("mousedown", (event) => event.preventDefault());
      button.addEventListener("click", () => {
        if (state.userTarget.locations.length >= 20) {
          toast("最多选择 20 个目标地区", "error");
          return;
        }
        state.userTarget.locations.push({
          location_id: location.location_id,
          name: location.name,
          country_code: location.country_code,
          ...(location.region ? { region: location.region } : {}),
        });
        renderPickerChips("locations");
        const input = $("ms-locations-input");
        if (input) {
          input.value = "";
          input.focus();
        }
        closePickerMenu("locations");
        onUserTargetChanged();
      });
      menu.append(button);
    }
    menu.hidden = false;
  }

  function scheduleLocationSearch() {
    if (state.locationSearchTimer) {
      window.clearTimeout(state.locationSearchTimer);
      state.locationSearchTimer = null;
    }
    const input = $("ms-locations-input");
    const menu = $("ms-locations-menu");
    if (!input || !menu) return;
    if (state.userTarget.countries.length !== 1) {
      closePickerMenu("locations");
      return;
    }
    const query = input.value.trim();
    if (query.length < 3) {
      menu.replaceChildren(
        el("div", "multi-select-empty", "请输入至少 3 个字符搜索城市/地区")
      );
      menu.hidden = false;
      return;
    }
    menu.replaceChildren(el("div", "multi-select-empty", "搜索中…"));
    menu.hidden = false;
    const country = state.userTarget.countries[0].code;
    const token = Number(state.locationSearchToken || 0) + 1;
    state.locationSearchToken = token;
    state.locationSearchTimer = window.setTimeout(async () => {
      try {
        const data = await api(
          `/portal/api/targets/locations?country=${encodeURIComponent(country)}` +
            `&q=${encodeURIComponent(query)}`
        );
        if (Number(state.locationSearchToken || 0) !== token) return;
        if ($("ms-locations-input").value.trim() !== query) return;
        if (
          state.userTarget.countries.length !== 1 ||
          state.userTarget.countries[0].code !== country
        ) {
          return;
        }
        renderLocationResults(data.locations || []);
      } catch (error) {
        if (Number(state.locationSearchToken || 0) !== token) return;
        menu.replaceChildren(el("div", "multi-select-empty", error.message));
        menu.hidden = false;
      }
    }, 350);
  }

  async function loadTargetOptions() {
    if (state.targetOptions) return state.targetOptions;
    if (state.targetOptionsPromise) return state.targetOptionsPromise;
    state.targetOptionsPromise = api("/portal/api/targets/options")
      .then((data) => {
        state.targetOptions = data || {
          countries: [],
          languages: [],
          topics: [],
        };
        showUserTargetError([]);
        renderAllUserPickers();
        return state.targetOptions;
      })
      .catch((error) => {
        showUserTargetError([`定向选项加载失败：${error.message}`]);
        throw error;
      })
      .finally(() => {
        state.targetOptionsPromise = null;
      });
    return state.targetOptionsPromise;
  }

  function setTargetMode(mode, options = {}) {
    const cleanup = options.restore === true;
    const clean =
      mode === "users" ? "users" : mode === "bots" ? "bots" : "channels";
    state.targetMode = clean;
    for (const tab of document.querySelectorAll("[data-target-tab]")) {
      const active = tab.dataset.targetTab === clean;
      tab.classList.toggle("active", active);
      if (!tab.disabled) {
        tab.setAttribute("aria-selected", active ? "true" : "false");
      }
    }
    const channelsPanel = $("target-panel-channels");
    const botsPanel = $("target-panel-bots");
    const usersPanel = $("target-panel-users");
    if (channelsPanel) channelsPanel.hidden = clean !== "channels";
    if (botsPanel) botsPanel.hidden = clean !== "bots";
    if (usersPanel) usersPanel.hidden = clean !== "users";
    const heading = $("create-target-heading");
    const subtitle = $("create-target-subtitle");
    if (heading && subtitle) {
      if (clean === "users") {
        heading.textContent = "用户定向";
        subtitle.textContent =
          "广告会展示给符合条件的目标用户，而不是只展示在指定频道";
      } else if (clean === "bots") {
        heading.textContent = "机器人定向";
        subtitle.textContent =
          "广告会展示在你指定的机器人对话中（机器人内横幅展示位）";
      } else {
        heading.textContent = "目标频道";
        subtitle.textContent = "广告会展示在你填写的 Telegram 公开频道中";
      }
    }
    if (clean === "users") {
      showUserTargetError([]);
      void loadTargetOptions().catch(() => {});
      updateLocationsState();
      updateUserTargetSummary();
    }
    if (!cleanup) scheduleSaveDraft();
  }

  function audienceConfig(kind) {
    if (kind === "exclude") {
      return {
        listKey: "excludeAudienceTargets",
        errorsKey: "excludeAudienceErrors",
        inputId: "create-exclude-audience-targets",
        buttonId: "create-exclude-audience-parse",
        chipsId: "create-exclude-audience-chips",
        errorId: "create-exclude-audience-error",
        forExcluding: true,
        label: "排除频道",
        emptyText: "还未解析排除频道",
      };
    }
    return {
      listKey: "audienceTargets",
      errorsKey: "audienceErrors",
      inputId: "create-audience-targets",
      buttonId: "create-audience-parse",
      chipsId: "create-audience-chips",
      errorId: "create-audience-error",
      forExcluding: false,
      label: "受众频道",
      emptyText: "还未解析受众频道",
    };
  }

  function renderAudienceChips(kind) {
    const cfg = audienceConfig(kind);
    const box = $(cfg.chipsId);
    if (!box) return;
    box.replaceChildren();
    const items = state[cfg.listKey] || [];
    if (!items.length) {
      box.append(el("span", "target-empty", cfg.emptyText));
      return;
    }
    for (const target of items) {
      const chip = el("span", "target-chip");
      const main = el("span", "target-chip-main");
      main.append(
        el("strong", null, target.title || target.username || target.channel)
      );
      main.append(
        el("small", null, target.username ? `@${target.username}` : target.channel)
      );
      const remove = el("button", "target-chip-remove", "×");
      remove.type = "button";
      remove.setAttribute(
        "aria-label",
        `移除 ${target.title || target.username}`
      );
      remove.addEventListener("click", () => {
        state[cfg.listKey] = (state[cfg.listKey] || []).filter(
          (item) => targetKey(item) !== targetKey(target)
        );
        renderAudienceChips(kind);
        updateUserTargetSummary();
        scheduleSaveDraft();
      });
      chip.append(main, remove);
      box.append(chip);
    }
  }

  function showAudienceError(kind, messages) {
    const cfg = audienceConfig(kind);
    const box = $(cfg.errorId);
    if (!box) return;
    if (!messages || !messages.length) {
      box.hidden = true;
      box.textContent = "";
      return;
    }
    box.textContent = messages.join("\n");
    box.hidden = false;
  }

  async function parseAudienceChannels(kind) {
    const cfg = audienceConfig(kind);
    const input = $(cfg.inputId);
    const button = $(cfg.buttonId);
    const raw = input.value.trim();
    if (!raw) {
      showAudienceError(kind, [`请先填写${cfg.label}链接`]);
      return;
    }
    setBusyButton(button, true, "解析中…");
    showAudienceError(kind, []);
    try {
      const data = await api("/portal/api/targets/resolve", {
        method: "POST",
        body: { targets: raw, for_excluding: cfg.forExcluding },
      });
      const list = state[cfg.listKey];
      const known = new Set(list.map(targetKey));
      const otherKey =
        kind === "exclude" ? "audienceTargets" : "excludeAudienceTargets";
      const otherNames = new Set(state[otherKey].map(targetKey));
      const overlap = [];
      const skipped = [];
      const maxAudienceChannels = 20;
      let accepted = 0;
      for (const channel of data.channels || []) {
        const key = targetKey(channel);
        if (!key) continue;
        if (otherNames.has(key)) {
          overlap.push(channel.channel || channel.username || key);
          continue;
        }
        if (known.has(key)) continue;
        if (
          list.length + (state[otherKey] || []).length >= maxAudienceChannels
        ) {
          skipped.push(channel);
          continue;
        }
        known.add(key);
        list.push(channel);
        accepted += 1;
      }
      state[cfg.errorsKey] = data.errors || [];
      renderAudienceChips(kind);
      const errors = (data.errors || []).map(
        (item) => `${item.channel}：${item.message}`
      );
      if (overlap.length) {
        errors.push(`以下频道已在另一组中：${overlap.join("、")}`);
      }
      if (skipped.length) {
        const names = skipped
          .map(
            (item) =>
              item.channel ||
              (item.username ? `@${item.username}` : "")
          )
          .filter(Boolean);
        errors.push(
          `${names.join("、")}：频道受众与排除频道合计最多 ${maxAudienceChannels} 个`
        );
      }
      showAudienceError(kind, errors);
      const remainingChannels = [
        ...(data.errors || []).map((item) => item.channel),
        ...skipped
          .map(
            (item) =>
              item.channel ||
              (item.username ? `@${item.username}` : "")
          )
          .filter(Boolean),
      ];
      if (accepted) {
        input.value = remainingChannels.join("\n");
        toast(`已解析 ${accepted} 个${cfg.label}`, "success");
      } else if (skipped.length) {
        input.value = remainingChannels.join("\n");
        toast(
          `频道受众与排除频道合计最多 ${maxAudienceChannels} 个`,
          "error"
        );
      } else if (errors.length) {
        toast("频道解析失败，请检查链接", "error");
      }
      updateUserTargetSummary();
      scheduleSaveDraft();
    } catch (error) {
      showAudienceError(kind, [error.message]);
    } finally {
      setBusyButton(button, false);
    }
  }

  function selectedAudienceChannels(kind) {
    const cfg = audienceConfig(kind);
    return (state[cfg.listKey] || [])
      .map((item) => {
        const name = String(item.username || item.channel || "")
          .replace(/^@/, "")
          .trim();
        return name ? `@${name}` : "";
      })
      .filter(Boolean);
  }

  function renderBotChips() {
    const box = $("create-bot-chips");
    if (!box) return;
    box.replaceChildren();
    if (!state.botTargets.length) {
      box.append(el("span", "target-empty", "还未解析目标机器人"));
      return;
    }
    for (const target of state.botTargets) {
      const chip = el("span", "target-chip");
      const main = el("span", "target-chip-main");
      main.append(
        el("strong", null, target.title || target.username || target.channel)
      );
      main.append(
        el(
          "small",
          null,
          target.username ? `@${target.username}` : target.channel
        )
      );
      const remove = el("button", "target-chip-remove", "×");
      remove.type = "button";
      remove.setAttribute(
        "aria-label",
        `移除 ${target.title || target.username}`
      );
      remove.addEventListener("click", () => {
        state.botTargets = state.botTargets.filter(
          (item) => targetKey(item) !== targetKey(target)
        );
        renderBotChips();
        scheduleSaveDraft();
      });
      chip.append(main, remove);
      box.append(chip);
    }
  }

  function showBotError(messages) {
    const box = $("create-bot-error");
    if (!box) return;
    if (!messages || !messages.length) {
      box.hidden = true;
      box.textContent = "";
      return;
    }
    box.textContent = messages.join("\n");
    box.hidden = false;
  }

  async function parseBots() {
    const input = $("create-bots");
    const button = $("create-bots-parse");
    const raw = input.value.trim();
    if (!raw) {
      showBotError(["请先填写目标机器人链接"]);
      return;
    }
    setBusyButton(button, true, "解析中…");
    showBotError([]);
    try {
      const data = await api("/portal/api/targets/resolve", {
        method: "POST",
        body: { targets: raw, kind: "bots" },
      });
      const known = new Set(state.botTargets.map(targetKey));
      const skipped = [];
      let accepted = 0;
      for (const bot of data.channels || []) {
        const key = targetKey(bot);
        if (!key || known.has(key)) continue;
        if (state.botTargets.length >= 20) {
          skipped.push(bot);
          continue;
        }
        known.add(key);
        state.botTargets.push(bot);
        accepted += 1;
      }
      const botErrors = [...(data.errors || [])];
      if (skipped.length) {
        const names = skipped
          .map(
            (item) =>
              item.channel ||
              (item.username ? `@${item.username}` : "")
          )
          .filter(Boolean);
        botErrors.push({
          channel: names.join("、"),
          message: "目标机器人最多 20 个",
        });
      }
      state.botErrors = botErrors;
      renderBotChips();
      const errors = botErrors.map(
        (item) => `${item.channel}：${item.message}`
      );
      showBotError(errors);
      const remainingBots = [
        ...(data.errors || []).map((item) => item.channel),
        ...skipped
          .map(
            (item) =>
              item.channel ||
              (item.username ? `@${item.username}` : "")
          )
          .filter(Boolean),
      ];
      if (accepted) {
        input.value = remainingBots.join("\n");
        toast(`已解析 ${accepted} 个目标机器人`, "success");
      } else if (skipped.length) {
        input.value = remainingBots.join("\n");
        toast("目标机器人最多 20 个", "error");
      } else if (errors.length) {
        toast("机器人解析失败，请检查链接", "error");
      }
      scheduleSaveDraft();
    } catch (error) {
      showBotError([error.message]);
    } finally {
      setBusyButton(button, false);
    }
  }

  function resetBotTargets() {
    state.botTargets = [];
    state.botErrors = [];
    const input = $("create-bots");
    if (input) input.value = "";
    renderBotChips();
    showBotError([]);
  }

  function selectedBotUsernames() {
    return state.botTargets
      .map((item) => {
        const name = String(item.username || item.channel || "")
          .replace(/^@/, "")
          .trim();
        return name ? `@${name}` : "";
      })
      .filter(Boolean);
  }

  function buildBotTargetConfig() {
    return { bot_ids: selectedBotUsernames() };
  }

  function applyBotTargetConfig(config) {
    resetBotTargets();
    if (!config || typeof config !== "object") return;
    const rawBots =
      Array.isArray(config.bots) && config.bots.length
        ? config.bots
        : Array.isArray(config.bot_ids)
          ? config.bot_ids.map((item) => ({
              username: String(item || "").replace(/^@/, ""),
              title: String(item || "").replace(/^@/, ""),
            }))
          : [];
    state.botTargets = rawBots
      .map((item) => {
        const username = String(
          item.username || item.channel || item.bot || ""
        )
          .replace(/^@/, "")
          .trim();
        return {
          bot: `@${username}`,
          channel: `@${username}`,
          bot_id: Number(item.bot_id || 0),
          username,
          title: String(item.title || username),
          photo_url: String(item.photo_url || ""),
        };
      })
      .filter((item) => item.username);
    renderBotChips();
  }

  function resetAudienceTargets() {
    state.audienceTargets = [];
    state.audienceErrors = [];
    state.excludeAudienceTargets = [];
    state.excludeAudienceErrors = [];
    $("create-audience-targets").value = "";
    $("create-exclude-audience-targets").value = "";
    renderAudienceChips("audience");
    renderAudienceChips("exclude");
    showAudienceError("audience", []);
    showAudienceError("exclude", []);
  }

  function resetUserTargetForm() {
    state.userTarget = {
      countries: [],
      locations: [],
      languages: [],
      topics: [],
      excludeTopics: [],
    };
    if (state.locationSearchTimer) {
      window.clearTimeout(state.locationSearchTimer);
      state.locationSearchTimer = null;
    }
    $("create-user-device").value = "";
    $("create-political-only").checked = false;
    $("create-exclude-political").checked = false;
    for (const [picker, cfg] of Object.entries(USER_PICKER_CONFIG)) {
      const input = $(cfg.input);
      if (input) input.value = "";
      closePickerMenu(picker);
    }
    resetAudienceTargets();
    showUserTargetError([]);
    renderAllUserPickers();
  }

  function buildUserTargetConfig() {
    return {
      country_codes: state.userTarget.countries.map((item) => item.code),
      location_ids: state.userTarget.locations.map(
        (item) => item.location_id
      ),
      language_codes: state.userTarget.languages.map((item) => item.code),
      topic_ids: state.userTarget.topics.map((item) => item.id),
      exclude_topic_ids: state.userTarget.excludeTopics.map((item) => item.id),
      channel_ids: selectedAudienceChannels("audience"),
      exclude_channel_ids: selectedAudienceChannels("exclude"),
      device: $("create-user-device").value,
      exclude_political_channels: $("create-exclude-political").checked,
      political_channels_only: $("create-political-only").checked,
    };
  }

  function applyUserTargetConfig(config) {
    resetUserTargetForm();
    if (!config || typeof config !== "object") return;
    const labels = config.labels || {};
    const countries = Array.isArray(labels.countries)
      ? labels.countries
      : (config.country_codes || []).map((code) => ({ code, name: code }));
    state.userTarget.countries = countries
      .filter((item) => item && item.code)
      .map((item) => ({ code: String(item.code), name: item.name || item.code }));
    const languages = Array.isArray(labels.languages)
      ? labels.languages
      : (config.language_codes || []).map((code) => ({ code, name: code }));
    state.userTarget.languages = languages
      .filter((item) => item && item.code)
      .map((item) => ({ code: String(item.code), name: item.name || item.code }));
    const topics = Array.isArray(labels.topics)
      ? labels.topics
      : (config.topic_ids || []).map((id) => ({ id, name: String(id) }));
    state.userTarget.topics = topics
      .filter((item) => item && item.id)
      .map((item) => ({ id: Number(item.id), name: item.name || String(item.id) }));
    const excludeTopics = Array.isArray(labels.exclude_topics)
      ? labels.exclude_topics
      : (config.exclude_topic_ids || []).map((id) => ({
          id,
          name: String(id),
        }));
    state.userTarget.excludeTopics = excludeTopics
      .filter((item) => item && item.id)
      .map((item) => ({ id: Number(item.id), name: item.name || String(item.id) }));
    state.userTarget.locations = Array.isArray(config.locations)
      ? config.locations
          .filter((item) => item && item.location_id)
          .map((item) => ({
            location_id: Number(item.location_id),
            name: item.name || String(item.location_id),
            country_code: item.country_code || "",
            ...(item.region ? { region: item.region } : {}),
          }))
      : (config.location_ids || []).map((id) => ({
          location_id: Number(id),
          name: String(id),
          country_code: "",
        }));
    const toChannel = (name) => {
      const clean = String(name || "").replace(/^@/, "").trim();
      return {
        channel: `@${clean}`,
        username: clean,
        title: clean,
      };
    };
    state.audienceTargets = (config.channel_ids || [])
      .map(toChannel)
      .filter((item) => item.username);
    state.excludeAudienceTargets = (config.exclude_channel_ids || [])
      .map(toChannel)
      .filter((item) => item.username);
    $("create-user-device").value = config.device || "";
    $("create-political-only").checked = Boolean(config.political_channels_only);
    $("create-exclude-political").checked = Boolean(
      config.exclude_political_channels
    );
    renderAllUserPickers();
    renderAudienceChips("audience");
    renderAudienceChips("exclude");
  }

  function updateCreateConfig() {
    const config = state.config;
    if (!config) return;
    $("ai-price-label").textContent = `AI 生图 ${fmtMoney(config.ai_price_ton, 3)} TON / 张`;
    const linkPrice = $("create-link-price");
    if (linkPrice) linkPrice.textContent = linkPriceText();
    const linkAddPrice = $("link-add-price");
    if (linkAddPrice) linkAddPrice.textContent = linkPriceText();
    $("ai-dialog-price").textContent = `${fmtMoney(config.ai_price_ton, 3)} TON`;
    $("ai-generate-price").textContent = `${fmtMoney(config.ai_price_ton, 3)} TON`;
    $("cpm-hint").textContent = `最低 ${fmtMoney(config.min_cpm_gram, 3)} ${config.currency} · 按千次展示计费`;
    $("budget-hint").textContent = `最低 ${fmtMoney(config.min_budget_gram)} TON · 消耗完自动停止`;
    $("create-cpm").min = String(config.min_cpm_gram || "0.1");
    $("create-budget").min = String(config.min_budget_gram || "1");
    const limitHint = $("create-links-limit-hint");
    if (limitHint) {
      const maxAds = maxAdsPerLink();
      limitHint.hidden = !(maxAds > 0);
      if (maxAds > 0) {
        limitHint.textContent = `每个推广链接最多创建 ${maxAds} 条广告（不含已删除），达到上限后请删除一条该链接的广告再尝试`;
      }
    }
    const contact = $("create-links-contact");
    if (contact) {
      const username = String(config.support_username || "").replace(/^@/, "");
      const url =
        config.support_url || (username ? `https://t.me/${username}` : "");
      if (url) {
        contact.href = url;
        contact.hidden = false;
      } else {
        contact.hidden = true;
      }
    }
    updateCost();
  }

  function currentBudget() {
    return Number($("create-budget").value);
  }

  function updateCost() {
    const budget = currentBudget();
    const hasBudget = Number.isFinite(budget) && budget > 0;
    $("cost-budget").textContent = hasBudget ? `${fmtMoney(budget)} TON` : "— TON";
    $("cost-image").textContent = state.aiPricePaid > 0
      ? `${fmtMoney(state.aiPricePaid, 3)} TON（已支付）`
      : "0 TON";
    $("cost-total").textContent = hasBudget ? `${fmtMoney(budget)} TON` : "— TON";
    $("cost-balance").textContent = `${fmtMoney(state.balance)} TON`;
    const warning = $("cost-warning");
    const balance = Number(state.balance);
    if (hasBudget && Number.isFinite(balance) && budget > balance) {
      warning.textContent = "余额不足，请点击充值联系客服后再提交。";
      warning.hidden = false;
    } else {
      warning.hidden = true;
    }
  }

  function avatarSrc(link) {
    if (!link) return "";
    const photo = String(link.photo_url || "");
    if (
      /^https:\/\/(?:t\.me|telegram\.me)\//i.test(photo) ||
      /^data:image\//i.test(photo)
    ) {
      return photo;
    }
    if (
      link.id &&
      (link.kind === "channel" || link.kind === "bot")
    ) {
      return `/portal/api/links/${link.id}/avatar`;
    }
    return "";
  }

  function updatePreview() {
    const text = $("create-text").value.trim();
    const link = selectedLink();
    // The ad title is an internal order label; Telegram Ads shows the
    // promoted channel/bot name instead, so the preview mirrors that name.
    const previewTitle = link
      ? link.title || link.username || "推广频道"
      : "推广频道";
    $("portal-preview-title").textContent = previewTitle;
    $("portal-preview-text").textContent = text;
    $("create-text-count").textContent = String($("create-text").value.length);

    const kind = link ? link.kind : "channel";
    $("portal-preview-chat").classList.toggle("is-bot", kind === "bot");
    $("portal-preview-chat").classList.toggle(
      "has-photo",
      Boolean(state.photoUrl)
    );
    const cta = $("portal-preview-cta");
    if (kind === "bot") cta.textContent = "VIEW BOT";
    else if (kind === "user") cta.textContent = "VIEW USER";
    else if (kind === "website") cta.textContent = "VIEW SITE";
    else cta.textContent = "VIEW CHANNEL";

    const imageBox = $("portal-preview-image");
    if (state.photoUrl) {
      imageBox.src = state.photoUrl;
      imageBox.hidden = false;
    } else {
      imageBox.hidden = true;
      imageBox.removeAttribute("src");
    }

    // Like the admin preview: with an image, no avatar; without an image the
    // promoted object's cached avatar is shown when "show userpic" is enabled.
    const showAvatar = !state.photoUrl && $("create-show-userpic").checked;
    const avatar = $("portal-preview-avatar");
    const avatarImage = $("portal-preview-avatar-image");
    const avatarFallback = $("portal-preview-avatar-fallback");
    avatar.hidden = !showAvatar;
    if (showAvatar) {
      const label = (link && (link.title || link.username)) || previewTitle;
      avatarFallback.textContent =
        String(label).trim().slice(0, 1).toUpperCase() || "TG";
      avatarFallback.hidden = false;
      const src = avatarSrc(link);
      if (src) {
        avatarImage.onload = () => {
          avatarImage.hidden = false;
          avatarFallback.hidden = true;
        };
        avatarImage.onerror = () => {
          avatarImage.hidden = true;
          avatarImage.removeAttribute("src");
          avatarFallback.hidden = false;
        };
        if (
          avatarImage.getAttribute("src") === src &&
          avatarImage.complete &&
          avatarImage.naturalWidth > 0
        ) {
          avatarImage.hidden = false;
          avatarFallback.hidden = true;
        } else {
          avatarImage.hidden = true;
          if (avatarImage.getAttribute("src") !== src) {
            avatarImage.src = src;
          }
        }
      } else {
        avatarImage.hidden = true;
        avatarImage.removeAttribute("src");
      }
    }
  }

  function setPhotoFile(file, previewUrl) {
    releasePhotoUrl();
    state.photoFile = file || null;
    state.photoUrl = previewUrl || "";
    state.photoIsObjectUrl = Boolean(previewUrl && previewUrl.startsWith("blob:"));
    $("create-photo-image").src = state.photoUrl;
    $("create-photo-preview").hidden = !state.photoUrl;
    $("create-photo-drop").hidden = Boolean(state.photoUrl);
    updatePreview();
    updateCost();
    if (!state.draftRestoring && !state.copySource) {
      void readDraftPhoto(file).then(() => saveDraft());
    }
  }

  function releasePhotoUrl() {
    if (state.photoIsObjectUrl && state.photoUrl) {
      URL.revokeObjectURL(state.photoUrl);
    }
    state.photoIsObjectUrl = false;
  }

  function clearPhoto() {
    releasePhotoUrl();
    state.photoFile = null;
    state.photoUrl = "";
    state.draftPhotoDataUrl = "";
    state.draftPhotoSkipped = false;
    $("create-photo-file").value = "";
    $("create-photo-image").removeAttribute("src");
    $("create-photo-preview").hidden = true;
    $("create-photo-drop").hidden = false;
    updatePreview();
    updateCost();
  }

  function loadImageElement(fileOrUrl) {
    return new Promise((resolve, reject) => {
      const url = typeof fileOrUrl === "string"
        ? fileOrUrl
        : URL.createObjectURL(fileOrUrl);
      const image = new Image();
      image.onload = () => {
        if (typeof fileOrUrl !== "string") URL.revokeObjectURL(url);
        resolve(image);
      };
      image.onerror = () => {
        if (typeof fileOrUrl !== "string") URL.revokeObjectURL(url);
        reject(new Error("无法读取图片"));
      };
      image.src = url;
    });
  }

  async function cropAdPhoto(file) {
    const image = await loadImageElement(file);
    const targetWidth = 640;
    const targetHeight = 360;
    const sourceRatio = image.width / image.height;
    const targetRatio = targetWidth / targetHeight;
    let sourceWidth = image.width;
    let sourceHeight = image.height;
    let sourceX = 0;
    let sourceY = 0;
    if (sourceRatio > targetRatio) {
      sourceWidth = Math.round(image.height * targetRatio);
      sourceX = Math.round((image.width - sourceWidth) / 2);
    } else {
      sourceHeight = Math.round(image.width / targetRatio);
      sourceY = Math.round((image.height - sourceHeight) / 2);
    }
    const canvas = document.createElement("canvas");
    canvas.width = targetWidth;
    canvas.height = targetHeight;
    const context = canvas.getContext("2d");
    context.fillStyle = "#0b1421";
    context.fillRect(0, 0, targetWidth, targetHeight);
    context.drawImage(
      image,
      sourceX,
      sourceY,
      sourceWidth,
      sourceHeight,
      0,
      0,
      targetWidth,
      targetHeight
    );
    const blob = await new Promise((resolve, reject) => {
      canvas.toBlob(
        (result) => (result ? resolve(result) : reject(new Error("图片裁剪失败"))),
        "image/jpeg",
        0.92
      );
    });
    return new File([blob], "ad-photo.jpg", { type: "image/jpeg" });
  }

  async function handlePhotoFile(file) {
    if (!file) return;
    if (!/^image\//i.test(file.type)) {
      toast("请选择 JPG / PNG 图片", "error");
      $("create-photo-file").value = "";
      return;
    }
    if (file.size > 10 * 1024 * 1024) {
      toast("图片不能超过 10 MB", "error");
      $("create-photo-file").value = "";
      return;
    }
    const input = $("create-photo-file");
    input.disabled = true;
    try {
      const cropped = await cropAdPhoto(file);
      const url = URL.createObjectURL(cropped);
      setPhotoFile(cropped, url);
      toast("图片已裁剪为 640×360");
    } catch (error) {
      toast(error.message, "error");
      input.value = "";
    } finally {
      input.disabled = false;
    }
  }

  function dataUrlToFile(dataUrl, name) {
    const [header, payload] = String(dataUrl || "").split(",", 2);
    if (!payload) throw new Error("生成的图片数据不完整");
    const mediaType = (header.match(/data:([^;]+)/) || [])[1] || "image/png";
    const binary = atob(payload);
    const bytes = new Uint8Array(binary.length);
    for (let index = 0; index < binary.length; index += 1) {
      bytes[index] = binary.charCodeAt(index);
    }
    return new File([bytes], name, { type: mediaType });
  }

  function aiImagePriceTon() {
    const price = Number((state.config && state.config.ai_price_ton) || 0);
    return Number.isFinite(price) ? price : 0;
  }

  function aiBalanceEnough() {
    const price = aiImagePriceTon();
    if (price <= 0) return true;
    const balance = Number(state.balance);
    return Number.isFinite(balance) && balance >= price;
  }

  function openAiBalanceDialog() {
    const price = aiImagePriceTon();
    const balance = Number(state.balance);
    const message = Number.isFinite(balance)
      ? `当前余额 ${fmtMoney(balance)} TON，AI 生图每张需要 ${fmtMoney(price, 3)} TON。请先充值后再生成。`
      : `AI 生图每张需要 ${fmtMoney(price, 3)} TON，请先充值后再生成。`;
    $("ai-balance-message").textContent = message;
    const dialog = $("ai-balance-dialog");
    if (!dialog.open) dialog.showModal();
  }

  function closeAiBalanceDialog() {
    const dialog = $("ai-balance-dialog");
    if (dialog.open) dialog.close();
  }

  function openAiDialog() {
    if (!state.config) {
      toast("配置加载中，请稍后再试", "error");
      return;
    }
    if (!state.config.ai_configured) {
      toast("AI 生图服务暂不可用，请上传图片或联系管理员", "error");
      return;
    }
    if (!aiBalanceEnough()) {
      openAiBalanceDialog();
      return;
    }
    $("ai-result").hidden = true;
    $("ai-loading").hidden = true;
    const preview = $("ai-preview-dialog");
    if (preview.open) preview.close();
    const link = selectedLink();
    if (!$("ai-title").value) {
      $("ai-title").value =
        (link && link.title) || $("create-title").value.trim() || "";
    }
    if (!$("ai-subtitle").value && link && link.description) {
      $("ai-subtitle").value = link.description;
    }
    $("ai-dialog").showModal();
  }

  function closeAiDialog() {
    if (state.aiGenerating) {
      toast("正在生成图片，请稍候", "error");
      return;
    }
    const dialog = $("ai-dialog");
    if (dialog.open) dialog.close();
  }

  function closeAiPreviewDialog() {
    const dialog = $("ai-preview-dialog");
    if (dialog.open) dialog.close();
  }

  async function generateAIImage() {
    const button = $("ai-generate");
    const loading = $("ai-loading");
    const style = document.querySelector('input[name="ai-style"]:checked');
    const scene = document.querySelector('input[name="ai-scene"]:checked');
    const title = $("ai-title").value.trim();
    if (!title) {
      showResult($("ai-result"), "请填写大标题", true);
      return;
    }
    if (!aiBalanceEnough()) {
      openAiBalanceDialog();
      return;
    }
    $("ai-result").hidden = true;
    state.aiGenerating = true;
    loading.hidden = false;
    $("ai-dialog").setAttribute("aria-busy", "true");
    setBusyButton(button, true, "生成中…");
    try {
      const data = await api("/portal/api/ai/generate", {
        method: "POST",
        body: {
          title,
          subtitle: $("ai-subtitle").value.trim(),
          style: style ? style.value : "tech",
          theme_color: $("ai-theme-color").value,
          layout: $("ai-layout").value,
          scene: scene ? scene.value : "auto",
          variation: Math.floor(Math.random() * 1000),
        },
      });
      state.generatedAI = data;
      $("ai-result-image").src = data.data_url;
      $("ai-result-price").textContent =
        `本次扣费 ${fmtMoney(data.price_ton, 3)} TON`;
      state.aiPricePaid += Number(data.price_ton || 0);
      setBalance(data.balance_ton || state.balance);
      state.transactionsLoaded = false;
      updateCost();
      const preview = $("ai-preview-dialog");
      if (!preview.open) preview.showModal();
    } catch (error) {
      if (/余额/.test(String(error.message || ""))) {
        openAiBalanceDialog();
      }
      showResult($("ai-result"), error.message, true);
    } finally {
      state.aiGenerating = false;
      loading.hidden = true;
      $("ai-dialog").removeAttribute("aria-busy");
      setBusyButton(button, false);
    }
  }

  async function useGeneratedImage() {
    const generated = state.generatedAI;
    if (!generated) return;
    const button = $("ai-preview-confirm");
    setBusyButton(button, true, "应用中…");
    try {
      const mediaType = String(generated.media_type || "image/jpeg");
      const extension = mediaType.includes("png") ? "png" : "jpg";
      const file = dataUrlToFile(
        generated.data_url,
        `ai-ad-photo.${extension}`
      );
      const cropped = await cropAdPhoto(file);
      setPhotoFile(cropped, URL.createObjectURL(cropped));
      closeAiPreviewDialog();
      const dialog = $("ai-dialog");
      if (dialog.open) dialog.close();
      toast("AI 广告图已应用", "success");
    } catch (error) {
      toast(error.message, "error");
    } finally {
      setBusyButton(button, false);
    }
  }

  function updateCreateStatus() {
    const onHold = $("create-status").value === "on_hold";
    const note = $("create-status-note");
    if (note) {
      note.textContent = onHold
        ? "提交后进入 Telegram 审核；审核通过后保持暂停，不会自动投放，可在订单中恢复。"
        : "提交后将自动进入 Telegram 审核。审核通过后开始投放。";
    }
    const submit = $("create-submit");
    if (submit) {
      submit.textContent = onHold ? "提交审核（On Hold）" : "提交投流";
    }
  }

  async function submitOrder(event) {
    event.preventDefault();
    const button = $("create-submit");
    hideResult($("create-result"));
    const link = selectedLink();
    const title = $("create-title").value.trim();
    const text = $("create-text").value.trim();
    const cpm = Number($("create-cpm").value);
    const budget = Number($("create-budget").value);
    const isPaused = $("create-status").value === "on_hold";
    const config = state.config || {};
    if (!link) {
      showResult($("create-result"), "请先选择一个推广链接", true);
      return;
    }
    if (linkReachedAdLimit(link)) {
      const message = linkAdLimitMessage(link);
      showResult($("create-result"), message, true);
      toast(message, "error");
      return;
    }
    if (!title) {
      showResult($("create-result"), "请填写订单名称", true);
      return;
    }
    if (!text) {
      showResult($("create-result"), "请填写广告文案", true);
      return;
    }
    if (/[\r\n]/.test(title)) {
      showResult(
        $("create-result"),
        "订单名称/广告标题不能包含换行",
        true
      );
      return;
    }
    if (/[\r\n]/.test(text)) {
      showResult(
        $("create-result"),
        "广告文案不能包含换行，请使用空格代替",
        true
      );
      return;
    }
    if (!/^(https?:\/\/|tg:\/\/)/i.test(String(link.url || "").trim())) {
      showResult(
        $("create-result"),
        "推广链接必须以 https://、http:// 或 tg:// 开头，请联系客服检查链接",
        true
      );
      return;
    }
    if (!Number.isFinite(cpm) || cpm < Number(config.min_cpm_gram || 0.1)) {
      showResult(
        $("create-result"),
        `CPM 不能低于 ${fmtMoney(config.min_cpm_gram || 0.1, 3)} ${config.currency || "Gram"}`,
        true
      );
      return;
    }
    if (!Number.isFinite(budget) || budget < Number(config.min_budget_gram || 1)) {
      showResult(
        $("create-result"),
        `初始预算不能低于 ${fmtMoney(config.min_budget_gram || 1)} TON`,
        true
      );
      return;
    }
    if (budget > Number(state.balance)) {
      showResult($("create-result"), "余额不足，请先联系客服充值", true);
      return;
    }
    const targetType =
      state.targetMode === "users"
        ? "users"
        : state.targetMode === "bots"
          ? "bots"
          : "channels";
    let targets = [];
    let targetConfig = null;
    if (targetType === "users") {
      showUserTargetError([]);
      if ($("create-audience-targets").value.trim()) {
        showResult(
          $("create-result"),
          "请先点击“解析受众频道”处理新填写的频道",
          true
        );
        return;
      }
      if ($("create-exclude-audience-targets").value.trim()) {
        showResult(
          $("create-result"),
          "请先点击“解析排除频道”处理新填写的频道",
          true
        );
        return;
      }
      if (!state.userTarget.countries.length) {
        const message = "请选择至少一个目标国家/地区";
        showUserTargetError([message]);
        showResult($("create-result"), message, true);
        return;
      }
      if (
        state.userTarget.locations.length &&
        state.userTarget.countries.length !== 1
      ) {
        const message = "选择目标地区时只能选择 1 个国家/地区";
        showUserTargetError([message]);
        showResult($("create-result"), message, true);
        return;
      }
      if (
        state.audienceTargets.length + state.excludeAudienceTargets.length >
        20
      ) {
        const message = "频道受众与排除频道合计最多 20 个";
        showUserTargetError([message]);
        showResult($("create-result"), message, true);
        return;
      }
      if (
        $("create-political-only").checked &&
        $("create-exclude-political").checked
      ) {
        const message = "不能同时选择仅在政治频道展示和排除政治频道";
        showUserTargetError([message]);
        showResult($("create-result"), message, true);
        return;
      }
      targetConfig = buildUserTargetConfig();
    } else if (targetType === "bots") {
      showBotError([]);
      if ($("create-bots").value.trim()) {
        showResult(
          $("create-result"),
          "请先点击“解析机器人”处理新填写的目标机器人",
          true
        );
        return;
      }
      if (!state.botTargets.length) {
        const message = "请填写并解析至少一个目标机器人";
        showBotError([message]);
        showResult($("create-result"), message, true);
        return;
      }
      if (state.botTargets.length > 20) {
        const message = "目标机器人最多 20 个";
        showBotError([message]);
        showResult($("create-result"), message, true);
        return;
      }
      targetConfig = buildBotTargetConfig();
    } else {
      targets = selectedTargetChannels();
      if ($("create-targets").value.trim()) {
        showResult($("create-result"), "请先点击“解析频道”处理新填写的目标频道", true);
        return;
      }
      if (!targets.length) {
        showResult($("create-result"), "请填写并解析至少一个目标频道", true);
        return;
      }
      if (targets.length > 20) {
        showResult($("create-result"), "目标频道最多 20 个", true);
        return;
      }
    }

    if (state.copySource) {
      const body = {
        link_id: link.id,
        title,
        cpm: String(cpm),
        budget: String(budget),
        target_type: targetType,
        target_config:
          targetType === "users" || targetType === "bots"
            ? JSON.stringify(targetConfig)
            : "{}",
        target_channels: targets.join("\n"),
        is_paused: isPaused,
      };
      const frequency = $("create-frequency").value;
      if (frequency) body.impression_frequency = Number(frequency);
      const path = `/portal/api/orders/from-shared/${state.copySource.id}`;
      setBusyButton(button, true, "提交中…");
      try {
        body.request_key = await createRequestKey(path, Object.entries(body));
        const data = await api(path, { method: "POST", body });
        if (!handleCreateResult(data)) return;
        state.copySource = null;
        resetCopyControls();
        clearCreateForm(false);
      } catch (error) {
        showResult($("create-result"), error.message, true);
        toast(error.message, "error");
      } finally {
        setBusyButton(button, false);
      }
      return;
    }

    const payload = new FormData();
    payload.append("link_id", String(link.id));
    payload.append("title", title);
    payload.append("text", text);
    payload.append("cpm", String(cpm));
    payload.append("budget", String(budget));
    payload.append("target_type", targetType);
    payload.append(
      "target_config",
      targetType === "users" || targetType === "bots"
        ? JSON.stringify(targetConfig)
        : "{}"
    );
    payload.append("target_channels", targets.join("\n"));
    payload.append("show_userpic", $("create-show-userpic").checked ? "true" : "false");
    payload.append("is_paused", isPaused ? "true" : "false");
    const frequency = $("create-frequency").value;
    if (frequency) payload.append("impression_frequency", frequency);
    if (state.photoFile) payload.append("photo", state.photoFile);

    setBusyButton(button, true, "提交中…");
    try {
      const path = "/portal/api/orders";
      payload.append("request_key", await createRequestKey(path, [...payload]));
      const data = await api(path, { method: "POST", body: payload });
      if (handleCreateResult(data)) clearCreateForm();
    } catch (error) {
      showResult($("create-result"), error.message, true);
      toast(error.message, "error");
    } finally {
      setBusyButton(button, false);
    }
  }

  const CREATE_REQUEST_STORAGE_KEY = "portal-create-request";

  async function createRequestKey(path, entries) {
    const fields = entries.map(([key, value]) => [
      key, value instanceof File ? [value.name, value.size, value.type, value.lastModified] : value,
    ]);
    const request = JSON.stringify([state.dashboard?.user?.id, path, fields]);
    const fingerprint = crypto.subtle
      ? Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(request)))).join(".")
      : request;
    let existing = state.createRequest;
    try {
      existing ||= JSON.parse(sessionStorage.getItem(CREATE_REQUEST_STORAGE_KEY));
    } catch {
      // The in-memory attempt still protects retries within this page.
    }
    if (existing?.fingerprint === fingerprint) return existing.key;
    const key = Array.from(crypto.getRandomValues(new Uint8Array(24)), (n) => n.toString(16).padStart(2, "0")).join("");
    state.createRequest = { key, fingerprint };
    try {
      if (crypto.subtle) sessionStorage.setItem(CREATE_REQUEST_STORAGE_KEY, JSON.stringify(state.createRequest));
    } catch {
      // Keep the current request available for retries even with storage disabled.
    }
    return key;
  }

  function handleCreateResult(data) {
    state.createRequest = null;
    try {
      sessionStorage.removeItem(CREATE_REQUEST_STORAGE_KEY);
    } catch {
      // The attempt is also held in memory while submitting.
    }
    const order = data.order;
    const pending = ["creating", "reconciling", "unknown", "ready_for_review"].includes(order.status);
    const message = `订单 #${order.id} · ${order.status_label}`;
    showResult($("create-result"), message, order.status === "failed");
    toast(message, pending ? "" : order.status === "failed" ? "error" : "success");
    applyOrderUpdate(data);
    if (order.status === "failed") return false;
    window.setTimeout(() => showPortalView("orders"), 600);
    return true;
  }

  function clearCreateForm(clearDraft = true) {
    if (state.draftTimer) {
      window.clearTimeout(state.draftTimer);
      state.draftTimer = null;
    }
    state.aiPricePaid = 0;
    state.generatedAI = null;
    $("create-title").value = "";
    $("create-text").value = "";
    $("create-cpm").value = "";
    $("create-budget").value = "";
    $("create-frequency").value = "";
    $("create-status").value = "active";
    updateCreateStatus();
    clearPhoto();
    resetTargets();
    resetUserTargetForm();
    resetBotTargets();
    setTargetMode("channels", { restore: true });
    updatePreview();
    updateCost();
    state.ordersLoaded = false;
    state.draftPhotoDataUrl = "";
    state.draftPhotoSkipped = false;
    if (clearDraft) clearCreateDraft();
  }

  function resetCopyControls() {
    $("create-text").readOnly = false;
    $("create-text").title = "";
    $("create-photo-clear").hidden = false;
    $("create-show-userpic").closest("label").hidden = false;
    $("create-copy-note").hidden = true;
  }

  function resetCopyMode(resetForm = true) {
    const active = Boolean(state.copySource);
    state.copySource = null;
    resetCopyControls();
    if (!active || !resetForm) return;
    clearCreateForm(false);
  }

  function draftKey() {
    const userId = state.user && state.user.id ? String(state.user.id) : "";
    return userId ? `${DRAFT_KEY_PREFIX}${userId}` : "";
  }

  function draftHasContent(draft) {
    const userTarget = draft.user_target || {};
    const hasUserTarget =
      (Array.isArray(userTarget.countries) && userTarget.countries.length) ||
      (Array.isArray(userTarget.locations) && userTarget.locations.length) ||
      (Array.isArray(userTarget.languages) && userTarget.languages.length) ||
      (Array.isArray(userTarget.topics) && userTarget.topics.length) ||
      (Array.isArray(userTarget.exclude_topics) &&
        userTarget.exclude_topics.length) ||
      (Array.isArray(userTarget.audience_targets) &&
        userTarget.audience_targets.length) ||
      (Array.isArray(userTarget.exclude_audience_targets) &&
        userTarget.exclude_audience_targets.length) ||
      Boolean(userTarget.device) ||
      Boolean(userTarget.political_only) ||
      Boolean(userTarget.exclude_political) ||
      Boolean(String(userTarget.audience_text || "").trim()) ||
      Boolean(String(userTarget.exclude_audience_text || "").trim());
    const hasBotTarget =
      (Array.isArray(draft.bot_targets) && draft.bot_targets.length > 0) ||
      Boolean(String(draft.bots_text || "").trim());
    return Boolean(
      draft.title ||
        draft.text ||
        draft.cpm ||
        draft.budget ||
        String(draft.targets_text || "").trim() ||
        (Array.isArray(draft.targets) && draft.targets.length) ||
        draft.target_mode === "users" ||
        draft.target_mode === "bots" ||
        hasUserTarget ||
        hasBotTarget ||
        draft.photo
    );
  }

  function draftSnapshot() {
    return {
      version: DRAFT_VERSION,
      saved_at: new Date().toISOString(),
      link_id: state.selectedLinkId,
      title: $("create-title").value.trim(),
      text: $("create-text").value.trim(),
      cpm: $("create-cpm").value.trim(),
      budget: $("create-budget").value.trim(),
      targets_text: $("create-targets").value,
      targets: state.resolvedTargets,
      target_mode: state.targetMode,
      bot_targets: state.botTargets,
      bots_text: $("create-bots").value,
      user_target: {
        countries: state.userTarget.countries,
        locations: state.userTarget.locations,
        languages: state.userTarget.languages,
        topics: state.userTarget.topics,
        exclude_topics: state.userTarget.excludeTopics,
        audience_targets: state.audienceTargets,
        exclude_audience_targets: state.excludeAudienceTargets,
        audience_text: $("create-audience-targets").value,
        exclude_audience_text: $("create-exclude-audience-targets").value,
        device: $("create-user-device").value,
        political_only: $("create-political-only").checked,
        exclude_political: $("create-exclude-political").checked,
      },
      frequency: $("create-frequency").value,
      status: $("create-status").value,
      show_userpic: $("create-show-userpic").checked,
      photo: state.draftPhotoDataUrl || "",
      photo_skipped: state.draftPhotoSkipped,
    };
  }

  function persistDraft(draft) {
    const key = draftKey();
    if (!key || state.copySource) return;
    try {
      if (!draftHasContent(draft)) {
        window.localStorage.removeItem(key);
        return;
      }
      window.localStorage.setItem(key, JSON.stringify(draft));
    } catch (error) {
      // Private mode or quota limits: keep the form usable without a draft.
    }
  }

  function saveDraft() {
    if (state.draftRestoring || state.copySource) return;
    persistDraft(draftSnapshot());
  }

  function scheduleSaveDraft() {
    if (state.draftRestoring || state.copySource) return;
    if (state.draftTimer) window.clearTimeout(state.draftTimer);
    state.draftTimer = window.setTimeout(() => {
      state.draftTimer = null;
      saveDraft();
    }, 350);
  }

  function clearCreateDraft() {
    const key = draftKey();
    if (!key) return;
    try {
      window.localStorage.removeItem(key);
    } catch (error) {
      // ignore storage errors
    }
  }

  function fileToDataUrl(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result || ""));
      reader.onerror = () => reject(reader.error || new Error("读取图片失败"));
      reader.readAsDataURL(file);
    });
  }

  async function readDraftPhoto(file) {
    if (!file) {
      state.draftPhotoDataUrl = "";
      state.draftPhotoSkipped = false;
      return;
    }
    try {
      const dataUrl = await fileToDataUrl(file);
      if (state.photoFile !== file) return;
      if (dataUrl.length <= DRAFT_PHOTO_LIMIT) {
        state.draftPhotoDataUrl = dataUrl;
        state.draftPhotoSkipped = false;
      } else {
        state.draftPhotoDataUrl = "";
        state.draftPhotoSkipped = true;
      }
    } catch (error) {
      if (state.photoFile !== file) return;
      state.draftPhotoDataUrl = "";
      state.draftPhotoSkipped = true;
    }
  }

  function restoreCreateDraft() {
    if (state.draftRestored) return;
    const key = draftKey();
    if (!key) return;
    state.draftRestored = true;
    let draft = null;
    try {
      const raw = window.localStorage.getItem(key);
      if (!raw) return;
      draft = JSON.parse(raw);
    } catch (error) {
      return;
    }
    if (!draft || draft.version !== DRAFT_VERSION) return;
    if (!draftHasContent(draft)) {
      try {
        window.localStorage.removeItem(key);
      } catch (error) {
        // ignore storage errors
      }
      return;
    }
    state.draftRestoring = true;
    try {
      state.selectedLinkId = draft.link_id || state.selectedLinkId;
      $("create-title").value = draft.title || "";
      $("create-text").value = draft.text || "";
      $("create-text-count").textContent = String($("create-text").value.length);
      $("create-cpm").value = draft.cpm || "";
      $("create-budget").value = draft.budget || "";
      $("create-targets").value = draft.targets_text || "";
      $("create-frequency").value = draft.frequency || "";
      $("create-status").value = draft.status === "on_hold" ? "on_hold" : "active";
      updateCreateStatus();
      $("create-show-userpic").checked = draft.show_userpic !== false;
      state.resolvedTargets = Array.isArray(draft.targets)
        ? draft.targets
        : [];
      state.targetErrors = [];
      renderTargetChips();
      showTargetError([]);
      const draftUser = draft.user_target && typeof draft.user_target === "object"
        ? draft.user_target
        : {};
      resetUserTargetForm();
      state.userTarget.countries = Array.isArray(draftUser.countries)
        ? draftUser.countries
            .filter((item) => item && item.code)
            .map((item) => ({
              code: String(item.code),
              name: item.name || String(item.code),
            }))
        : [];
      state.userTarget.locations = Array.isArray(draftUser.locations)
        ? draftUser.locations
            .filter((item) => item && item.location_id)
            .map((item) => ({
              location_id: Number(item.location_id),
              name: item.name || String(item.location_id),
              country_code: item.country_code || "",
              ...(item.region ? { region: item.region } : {}),
            }))
        : [];
      state.userTarget.languages = Array.isArray(draftUser.languages)
        ? draftUser.languages
            .filter((item) => item && item.code)
            .map((item) => ({
              code: String(item.code),
              name: item.name || String(item.code),
            }))
        : [];
      state.userTarget.topics = Array.isArray(draftUser.topics)
        ? draftUser.topics
            .filter((item) => item && item.id)
            .map((item) => ({
              id: Number(item.id),
              name: item.name || String(item.id),
            }))
        : [];
      state.userTarget.excludeTopics = Array.isArray(draftUser.exclude_topics)
        ? draftUser.exclude_topics
            .filter((item) => item && item.id)
            .map((item) => ({
              id: Number(item.id),
              name: item.name || String(item.id),
            }))
        : [];
      state.audienceTargets = Array.isArray(draftUser.audience_targets)
        ? draftUser.audience_targets
        : [];
      state.excludeAudienceTargets = Array.isArray(
        draftUser.exclude_audience_targets
      )
        ? draftUser.exclude_audience_targets
        : [];
      $("create-audience-targets").value = draftUser.audience_text || "";
      $("create-exclude-audience-targets").value =
        draftUser.exclude_audience_text || "";
      $("create-user-device").value = draftUser.device || "";
      $("create-political-only").checked = Boolean(draftUser.political_only);
      $("create-exclude-political").checked = Boolean(
        draftUser.exclude_political
      );
      renderAllUserPickers();
      renderAudienceChips("audience");
      renderAudienceChips("exclude");
      resetBotTargets();
      state.botTargets = Array.isArray(draft.bot_targets)
        ? draft.bot_targets.filter(
            (item) => item && (item.username || item.channel)
          )
        : [];
      $("create-bots").value = draft.bots_text || "";
      renderBotChips();
      setTargetMode(
        draft.target_mode === "users"
          ? "users"
          : draft.target_mode === "bots"
            ? "bots"
            : "channels",
        { restore: true }
      );
      if (
        state.links.some(
          (link) => Number(link.id) === Number(state.selectedLinkId)
        )
      ) {
        selectLink(state.selectedLinkId);
      } else {
        renderLinks();
      }
      if (draft.photo) {
        try {
          const file = dataUrlToFile(draft.photo, "draft-photo.jpg");
          state.draftPhotoDataUrl = draft.photo;
          state.draftPhotoSkipped = false;
          setPhotoFile(file, draft.photo);
        } catch (error) {
          clearPhoto();
        }
      } else {
        clearPhoto();
        state.draftPhotoSkipped = Boolean(draft.photo_skipped);
        if (draft.photo_skipped) {
          toast("草稿已恢复；原图片较大未能保存，请重新上传", "error");
        }
      }
      updatePreview();
      updateCost();
      toast("已恢复上次未提交的投流草稿", "success");
    } finally {
      state.draftRestoring = false;
    }
  }

  async function copySharedOrder(order) {
    closeOrderDialog();
    await showPortalView("create");
    state.copySource = order;
    $("create-copy-note").hidden = false;
    $("create-title").value = order.title || "";
    $("create-text").value = order.text || "";
    $("create-text-count").textContent = String($("create-text").value.length);
    $("create-text").readOnly = true;
    $("create-text").title = "复制订单的广告文案由官方样板决定，不能修改";
    $("create-cpm").value = order.cpm_input || "";
    $("create-budget").value = "";
    $("create-frequency").value = "";
    $("create-photo-clear").hidden = true;
    $("create-show-userpic").closest("label").hidden = true;
    if (order.photo_url) {
      setPhotoFile(null, order.photo_url);
      $("create-photo-clear").hidden = true;
      $("create-photo-drop").hidden = true;
    } else {
      clearPhoto();
      $("create-photo-drop").hidden = true;
    }
    resetTargets();
    resetUserTargetForm();
    resetBotTargets();
    setTargetMode("channels", { restore: true });
    const normalize = (value) =>
      String(value || "").trim().replace(/\/+$/, "").toLowerCase();
    const match = (state.links || []).find(
      (link) => normalize(link.url) === normalize(order.promote_url)
    );
    if (match) {
      selectLink(match.id);
    } else {
      state.selectedLinkId = null;
      renderLinks();
    }
    updatePreview();
    updateCost();
    $("create-title").focus();
    toast(
      match
        ? "已带入样板内容，请填写预算并设置投放目标"
        : "已带入样板内容，请选择推广链接、填写预算并设置投放目标",
      "success"
    );
  }

  async function prefillSimilarOrder(order) {
    closeOrderDialog();
    await showPortalView("create");
    state.copySource = null;
    $("create-copy-note").hidden = true;
    $("create-title").value = order.title || "";
    $("create-text").value = order.text || "";
    $("create-text-count").textContent = String($("create-text").value.length);
    $("create-text").readOnly = false;
    $("create-text").title = "";
    $("create-cpm").value = order.cpm_input || "";
    $("create-budget").value = "";
    $("create-frequency").value = [1, 2, 3, 4].includes(
      Number(order.impression_frequency)
    )
      ? String(order.impression_frequency)
      : "1";
    $("create-show-userpic").closest("label").hidden = false;
    $("create-status").value = order.hold_after_review ? "on_hold" : "active";
    $("create-status").dispatchEvent(new Event("change"));

    resetTargets();
    resetUserTargetForm();
    const orderTargetType =
      order.target_type === "users"
        ? "users"
        : order.target_type === "bots"
          ? "bots"
          : "channels";
    if (orderTargetType === "users") {
      applyUserTargetConfig(order.target_config || {});
      setTargetMode("users", { restore: true });
    } else if (orderTargetType === "bots") {
      applyBotTargetConfig(order.target_config || {});
      setTargetMode("bots", { restore: true });
    } else {
      const targets = (order.target_channels || [])
        .map((channel) => String(channel).replace(/^@/, "").trim())
        .filter(Boolean);
      state.resolvedTargets = targets.map((name) => ({
        channel: `@${name}`,
        username: name,
        title: name,
      }));
      renderTargetChips();
      setTargetMode("channels", { restore: true });
    }

    const normalize = (value) =>
      String(value || "").trim().replace(/\/+$/, "").toLowerCase();
    const match =
      (state.links || []).find(
        (link) => Number(link.id) === Number(order.link_id)
      ) ||
      (state.links || []).find(
        (link) => normalize(link.url) === normalize(order.promote_url)
      );
    if (match) {
      selectLink(match.id);
    } else {
      state.selectedLinkId = null;
      renderLinks();
    }

    if (order.photo_url) {
      $("create-photo-clear").hidden = false;
      try {
        const response = await fetch(order.photo_url, {
          credentials: "same-origin",
        });
        if (!response.ok) throw new Error("photo");
        const blob = await response.blob();
        const file = new File([blob], "similar-photo.jpg", {
          type: blob.type || "image/jpeg",
        });
        setPhotoFile(file, order.photo_url);
      } catch (error) {
        setPhotoFile(null, order.photo_url);
      }
    } else {
      $("create-photo-clear").hidden = true;
      clearPhoto();
    }
    updatePreview();
    updateCost();
    $("create-budget").focus();
    toast("已带入相似广告内容，请填写预算后提交审核", "success");
  }

  async function loadOrders(force = false) {
    if (state.ordersLoaded && !force) {
      renderOrders();
      return;
    }
    renderOrdersLoading();
    try {
      const data = await api("/portal/api/orders");
      state.orders = data.orders || [];
      state.ordersCursor = data.next_before_id;
      state.ordersLoaded = true;
      renderOrders();
    } catch (error) {
      if (!state.ordersLoaded) {
        $("orders-list").replaceChildren(
          el("div", "portal-empty", "加载失败，请点击“刷新数据”重试")
        );
      } else {
        renderOrders();
      }
      toast(error.message, "error");
    }
  }

  function renderOrdersLoading() {
    $("orders-more").hidden = true;
    const list = $("orders-list");
    $("orders-empty").hidden = true;
    const status = el("div", "orders-loading-status");
    status.setAttribute("role", "status");
    status.append(
      el("span", "orders-loading-spinner"),
      el("span", null, "正在加载投流列表…")
    );
    const nodes = [status];
    for (let index = 0; index < 3; index += 1) {
      const card = el("div", "order-card order-card-skeleton");
      card.setAttribute("aria-hidden", "true");
      const head = el("div", "skeleton-card-head");
      head.append(
        el("span", "skeleton-line skeleton-badge"),
        el("span", "skeleton-line skeleton-title"),
        el("span", "skeleton-line skeleton-pill")
      );
      card.append(head);
      const grid = el("div", "skeleton-card-grid");
      for (let cell = 0; cell < 5; cell += 1) {
        const metric = el("div", "skeleton-metric");
        metric.append(
          el("span", "skeleton-line skeleton-label"),
          el("span", "skeleton-line skeleton-value")
        );
        grid.append(metric);
      }
      card.append(grid);
      card.append(el("span", "skeleton-line skeleton-bar"));
      nodes.push(card);
    }
    list.replaceChildren(...nodes);
  }

  function filterOrders() {
    const filter = state.ordersFilter;
    return state.orders.filter((order) => {
      const status = order.status;
      if (filter === "active") return status === "active";
      if (filter === "paused") {
        return status === "paused" || status === "on_hold" || status === "stopped";
      }
      if (filter === "review") return REVIEW_STATUSES.has(status);
      if (filter === "declined") return status === "declined";
      if (filter === "ended") return ENDED_STATUSES.has(status);
      return true;
    });
  }

  function renderOrders() {
    const list = $("orders-list");
    list.replaceChildren();
    const orders = filterOrders();
    $("orders-more").hidden = !state.ordersCursor;
    $("orders-empty").hidden = orders.length > 0;
    if (!orders.length) {
      const empty = $("orders-empty");
      empty.querySelector("h2").textContent =
        state.ordersFilter === "all" ? "还没有投流订单" : "当前筛选下没有订单";
      return;
    }
    for (const order of orders) {
      list.append(renderOrderCard(order));
    }
  }

  function applyOrderUpdate(data) {
    if (!data.order) return;
    const index = state.orders.findIndex((order) => order.id === data.order.id);
    if (index >= 0) {
      if (data.removed) state.orders.splice(index, 1);
      else state.orders[index] = data.order;
    } else if (!data.removed) {
      state.orders.unshift(data.order);
    }
    renderOrders();
    if (data.balance_ton !== undefined) setBalance(data.balance_ton);
    void loadDashboard(false);
  }

  function renderOrderCard(order) {
    const targetType =
      order.target_type === "users"
        ? "users"
        : order.target_type === "bots"
          ? "bots"
          : "channels";
    const typeLabels = {
      channels: "频道投放",
      users: "用户定向",
      bots: "机器人定向",
    };
    const card = el(
      "article",
      `order-card order-target-${targetType}`
    );
    card.tabIndex = 0;
    card.setAttribute("role", "link");
    card.addEventListener("click", (event) => {
      if (event.target.closest("button, a, input, select, textarea")) return;
      void openOrderDialog(order.id);
    });
    card.addEventListener("keydown", (event) => {
      if (event.target !== card) return;
      if (event.key !== "Enter" && event.key !== " ") return;
      event.preventDefault();
      void openOrderDialog(order.id);
    });
    const head = el("div", "order-card-head");
    const titleBox = el("div", "order-card-title");
    titleBox.append(
      el(
        "span",
        `order-type-badge ${targetType}`,
        typeLabels[targetType]
      )
    );
    titleBox.append(el("h3", null, order.title || "未命名投流"));
    titleBox.append(
      el(
        "p",
        null,
        `${order.link_title || "推广链接"}${
          order.shared
            ? " · 官方共享"
            : order.transferred
              ? " · 管理员转让"
              : ""
        }${order.hold_after_review ? " · 审核后保持暂停" : ""} · ${
          order.promote_url || ""
        }`
      )
    );
    const needsBudget =
      !order.shared &&
      ["active", "paused", "on_hold", "stopped"].includes(order.status) &&
      Boolean(order.can_add_budget) &&
      Number(order.remaining_budget) <= 0.01;
    if (needsBudget) {
      card.classList.add("needs-budget");
      titleBox.append(
        el("span", "order-budget-flag", "预算已用完，请追加预算")
      );
    }
    const status = el("span", `order-status ${statusClass(order.status)}`, order.status_label);
    append(head, titleBox, status);
    card.append(head);

    const body = el("div", "order-card-body");
    const metrics = [
      ["总预算", `${fmtMoney(order.budget_input)} TON`],
      ["已消耗", `${fmtMoney(order.spent_budget)} TON`],
      ["剩余预算", `${fmtMoney(order.remaining_budget)} TON`],
      ["曝光", fmtInt(order.views)],
      ["点击", fmtInt(order.clicks)],
    ];
    for (const [label, value] of metrics) {
      const metric = el("div", "order-metric");
      metric.append(el("span", null, label));
      metric.append(el("strong", null, value));
      body.append(metric);
    }
    card.append(body);

    const budget = Number(order.budget_input);
    const spent = Number(order.spent_budget);
    if (budget > 0) {
      const percent = Math.min(100, Math.max(0, (spent / budget) * 100));
      const progress = el("div", "order-progress");
      const progressHead = el("div", "order-progress-head");
      progressHead.append(el("span", null, "预算消耗进度"));
      progressHead.append(el("span", null, `${percent.toFixed(1)}%`));
      const bar = el("div", "order-progress-bar");
      const fill = document.createElement("span");
      fill.style.width = `${percent}%`;
      bar.append(fill);
      append(progress, progressHead, bar);
      card.append(progress);
    }

    if (order.decline_reason && (order.decline_reason.text || order.decline_reason.description)) {
      card.append(
        el(
          "div",
          "order-decline",
          `审核意见：${[order.decline_reason.text, order.decline_reason.description]
            .filter(Boolean)
            .join(" · ")}`
        )
      );
    }
    if (order.status === "failed" && order.error) {
      card.append(el("div", "order-error", `失败原因：${order.error}`));
    }

    const actions = el("div", "order-actions");
    const similar = el("button", "portal-btn ghost small", "创建相似");
    similar.type = "button";
    similar.addEventListener("click", () => {
      if (order.shared) {
        void copySharedOrder(order);
      } else {
        void prefillSimilarOrder(order);
      }
    });
    actions.append(similar);
    if (order.shared) {
      if (order.can_remove_share) {
        const remove = el("button", "portal-btn danger small", "移除共享");
        remove.type = "button";
        remove.addEventListener("click", () =>
          void runOrderAction(order.id, "remove_share", remove)
        );
        actions.append(remove);
      }
    } else {
      if (order.can_add_budget) {
        const addBudget = el(
          "button",
          `portal-btn small ${needsBudget ? "primary" : "soft"}`,
          "追加预算"
        );
        addBudget.type = "button";
        addBudget.addEventListener("click", () =>
          openOrderBudgetDialog(order)
        );
        actions.append(addBudget);
      }
      if (order.status === "active") {
        const pause = el("button", "portal-btn ghost small", "暂停投放");
        pause.type = "button";
        pause.addEventListener("click", () => void runOrderAction(order.id, "pause", pause));
        actions.append(pause);
      }
      if (
        order.status === "paused" ||
        order.status === "on_hold" ||
        order.status === "stopped"
      ) {
        const resume = el("button", "portal-btn ghost small", "恢复投放");
        resume.type = "button";
        resume.addEventListener("click", () => void runOrderAction(order.id, "resume", resume));
        actions.append(resume);
      }
      if (order.status === "ready_for_review") {
        const submit = el("button", "portal-btn primary small", "提交审核");
        submit.type = "button";
        submit.addEventListener("click", () => void runOrderAction(order.id, "submit_review", submit));
        actions.append(submit);
      }
      if (order.can_delete) {
        const remove = el("button", "portal-btn danger small", "删除");
        remove.type = "button";
        remove.addEventListener("click", () => void runOrderAction(order.id, "delete", remove));
        actions.append(remove);
      }
    }
    card.append(actions);
    return card;
  }

  function confirmPortalAction({ title, message, detail = [], confirmText }) {
    return new Promise((resolve) => {
      state.confirmResolve = resolve;
      $("portal-confirm-title").textContent = title;
      $("portal-confirm-message").textContent = message;
      $("portal-confirm-ok").textContent = confirmText || "确认";
      const detailBox = $("portal-confirm-detail");
      detailBox.replaceChildren();
      for (const [label, value] of detail) {
        const row = el("div", "portal-confirm-detail-row");
        row.append(el("span", null, label), el("strong", null, value));
        detailBox.append(row);
      }
      detailBox.hidden = !detail.length;
      const dialog = $("portal-confirm-dialog");
      if (!dialog.open) dialog.showModal();
    });
  }

  function resolvePortalConfirm(value) {
    const resolve = state.confirmResolve;
    state.confirmResolve = null;
    const dialog = $("portal-confirm-dialog");
    if (dialog && dialog.open) dialog.close();
    if (resolve) resolve(Boolean(value));
  }

  async function runOrderAction(orderId, action, button) {
    if (state.pendingAction) return;
    if (action === "remove_share") {
      const ok = await confirmPortalAction({
        title: "移除共享投流？",
        message: "移除后该投流会从你的列表中消失，广告本身不会被删除，也不会产生退款。",
        confirmText: "确认移除",
      });
      if (!ok) return;
    } else if (action === "delete") {
      const order =
        state.orderPageOrder && Number(state.orderPageOrder.id) === Number(orderId)
          ? state.orderPageOrder
          : state.orders.find((item) => Number(item.id) === Number(orderId));
      const ok = await confirmPortalAction({
        title: "删除这条投流？",
        message:
          "删除后，Telegram Ads 实际退回的未消耗预算会退回你的余额。若广告仍在投放，请先暂停并等待至少 10 分钟再删除。",
        detail: order
          ? [
              ["投流", order.title || `订单 #${orderId}`],
              ["预计退款", order.estimated_refund_ton == null
                ? "待核对"
                : `${fmtMoney(order.estimated_refund_ton)} TON`],
            ]
          : [],
        confirmText: "确认删除",
      });
      if (!ok) return;
    }
    state.pendingAction = true;
    setBusyButton(button, true, "处理中…");
    try {
      const data = await api(`/portal/api/orders/${orderId}/${action}`, {
        method: "POST",
      });
      if (action === "remove_share") {
        toast("已从列表移除共享投流，广告仍由管理员管理", "success");
        closeOrderDialog();
      } else if (action === "delete") {
        const refund = Number(data.refund_ton || 0);
        toast(
          refund > 0
            ? `投流已删除，退款 ${fmtMoney(data.refund_ton, 4)} TON 已到账`
            : "投流已删除",
          "success"
        );
        setBalance(data.balance_ton || state.balance);
        state.transactionsLoaded = false;
        closeOrderDialog();
      } else {
        toast(data.order?.status_label || "操作已提交，等待 Telegram 更新");
      }
      applyOrderUpdate(data);
      if (state.orderPageOrder && state.orderPageOrder.id === orderId) {
        if (["delete", "remove_share"].includes(action)) {
          state.orderPageOrder = null;
          await showPortalView("orders");
        } else {
          await loadOrderPage(orderId, data.order);
        }
      } else if (
        !["delete", "remove_share", "refresh"].includes(action) &&
        $("order-dialog") &&
        $("order-dialog").open
      ) {
        await openOrderDialog(orderId);
      }
    } catch (error) {
      toast(error.message, "error");
    } finally {
      state.pendingAction = false;
      setBusyButton(button, false);
    }
  }

  function detailItem(label, value) {
    const item = el("div", "detail-item");
    item.append(el("span", null, label));
    item.append(el("strong", null, value));
    return item;
  }

  async function openOrderDialog(orderId) {
    await loadOrderPage(orderId);
  }

  function closeOrderDialog() {
    const dialog = $("order-dialog");
    if (dialog && dialog.open) dialog.close();
  }

  const BUDGET_ALLOWED_LABELS =
    "投放中、已暂停、已搁置、已停止、审核中、审核未通过、待提交审核";

  function budgetUnavailableMessage(order) {
    if (order.shared) {
      return "官方共享投流不能追加预算；如需自行管理，请让管理员转让。";
    }
    const label = order.status_label || order.status || "未知";
    return `当前状态：${label}；仅${BUDGET_ALLOWED_LABELS}状态的订单可追加预算。`;
  }

  function orderPagePermissions(order) {
    const status = String(order.status || "");
    const shared = Boolean(order.shared);
    const approved = new Set(["active", "paused", "on_hold", "stopped"]);
    const editable = new Set([
      "active",
      "paused",
      "on_hold",
      "stopped",
      "declined",
      "ready_for_review",
    ]);
    return {
      shared,
      approved: approved.has(status),
      basics: !shared && editable.has(status),
      text: !shared && (status === "declined" || status === "ready_for_review"),
      status:
        !shared &&
        ["active", "paused", "on_hold", "stopped"].includes(status),
      submit:
        !shared && ["ready_for_review", "declined"].includes(status),
      budget: !shared && Boolean(order.can_add_budget),
      delete: !shared && Boolean(order.can_delete),
      copy: shared && Boolean(order.can_copy),
      inReview: status === "in_review",
      terminal: ["deleted", "failed", "completed", "revoked", "creating"].includes(
        status
      ),
    };
  }

  async function loadOrderPage(orderId, updatedOrder = null) {
    try {
      const order = updatedOrder || await api(`/portal/api/orders/${orderId}`);
      state.orderPageOrder = order;
      const permissions = orderPagePermissions(order);
      if (permissions.text && order.link_id) {
        await loadLinks();
      }
      renderOrderPage(order);
      await showPortalView("order");
    } catch (error) {
      toast(error.message, "error");
    }
  }

  function setOrderFieldLocked(node, locked) {
    if (!node) return;
    node.disabled = locked;
  }

  function updateOrderPageTextCount() {
    const text = $("order-page-text").value;
    $("order-page-text-count").textContent = String(text.length);
  }

  function updateOrderPagePreview(order) {
    const linkTitle = order.link_title || "推广频道";
    $("order-preview-title").textContent = linkTitle;
    $("order-preview-text").textContent = order.text || "";
    $("order-preview-chat").classList.toggle(
      "has-photo",
      Boolean(order.photo_url)
    );
    const image = $("order-preview-image");
    if (order.photo_url) {
      image.src = order.photo_url;
      image.hidden = false;
    } else {
      image.hidden = true;
      image.removeAttribute("src");
    }
    const avatar = $("order-preview-avatar");
    const avatarImage = $("order-preview-avatar-image");
    const avatarFallback = $("order-preview-avatar-fallback");
    avatar.hidden = Boolean(order.photo_url);
    if (!order.photo_url) {
      avatarImage.hidden = true;
      avatarImage.removeAttribute("src");
      avatarFallback.textContent =
        String(linkTitle).trim().slice(0, 1).toUpperCase() || "TG";
      avatarFallback.hidden = false;
    }
    $("order-preview-cta").textContent = "VIEW CHANNEL";
    $("order-stat-views").textContent = fmtInt(order.views);
    $("order-stat-clicks").textContent = fmtInt(order.clicks);
    $("order-stat-spent").textContent = `${fmtMoney(order.spent_budget)} TON`;
    $("order-stat-remaining").textContent = `${fmtMoney(
      order.remaining_budget
    )} TON`;
  }

  function renderOrderPage(order) {
    const permissions = orderPagePermissions(order);
    $("order-page-title").textContent = order.title || "投流详情";
    $("order-page-subtitle").textContent = `${order.link_title || "推广链接"} · 订单 #${order.id}`;
    const transferNote = $("order-page-transfer-note");
    if (order.transferred) {
      transferNote.hidden = false;
      transferNote.textContent =
        `管理员转让广告：广告价值 ${fmtMoney(order.budget_input)} TON，删除广告自动退费。`;
    } else {
      transferNote.hidden = true;
      transferNote.textContent = "";
    }
    const statusEl = $("order-page-status");
    statusEl.className = `order-status ${statusClass(order.status)}`;
    statusEl.textContent = order.status_label || order.status;

    const linkBox = $("order-page-link");
    linkBox.replaceChildren();
    const linkTitle = el("strong", null, order.link_title || "推广链接");
    linkBox.append(linkTitle);
    if (order.promote_url) {
      const link = el("a", "portal-inline-link", order.promote_url);
      link.href = safeUrl(order.promote_url) || "#";
      link.target = "_blank";
      link.rel = "noreferrer";
      linkBox.append(link);
    }
    if (permissions.text && order.link_id) {
      const links = state.links || [];
      const currentId = Number(order.link_id);
      const select = el("select");
      select.id = "order-page-link-select";
      for (const link of links) {
        select.append(
          new Option(`${link.title || link.url} · ${link.url}`, String(link.id))
        );
      }
      if (!links.some((link) => Number(link.id) === currentId)) {
        select.append(
          new Option(
            `${order.link_title || "当前链接"}（当前）`,
            String(currentId)
          )
        );
      }
      select.value = String(currentId);
      const row = el("div", "order-link-select-row");
      row.append(el("span", "portal-label", "更换推广链接"), select);
      linkBox.append(row);
    }

    $("order-page-title-input").value = order.title || "";
    const textBox = $("order-page-text");
    textBox.value = order.text || "";
    updateOrderPageTextCount();
    $("order-page-cpm").value = order.cpm_input || "";
    const storedFrequency = Number(order.impression_frequency);
    $("order-page-frequency").value = [1, 2, 3, 4].includes(storedFrequency)
      ? String(storedFrequency)
      : "1";
    $("order-page-budget-value").textContent = `${fmtMoney(
      order.budget_input
    )} TON`;

    setOrderFieldLocked($("order-page-title-input"), !permissions.basics);
    setOrderFieldLocked($("order-page-cpm"), !permissions.basics);
    setOrderFieldLocked($("order-page-frequency"), !permissions.basics);
    setOrderFieldLocked($("order-page-text"), !permissions.text);
    $("order-page-text-lock").hidden = !(
      permissions.approved && !permissions.shared
    );

    const photoBox = $("order-page-photo-box");
    if (order.photo_url) {
      $("order-page-photo").src = order.photo_url;
      photoBox.hidden = false;
    } else {
      $("order-page-photo").removeAttribute("src");
      photoBox.hidden = true;
    }

    const targets = $("order-page-targets");
    const targetHeading = $("order-page-target-heading");
    const targetSubtitle = $("order-page-target-subtitle");
    const orderTargetType =
      order.target_type === "users"
        ? "users"
        : order.target_type === "bots"
          ? "bots"
          : "channels";
    targets.replaceChildren();
    const addTargetChip = (title, sub) => {
      const chip = el("span", "target-chip");
      const main = el("span", "target-chip-main");
      main.append(el("strong", null, title));
      if (sub) main.append(el("small", null, sub));
      chip.append(main);
      targets.append(chip);
    };
    if (orderTargetType === "users") {
      targetHeading.textContent = "用户定向";
      targetSubtitle.textContent = "用户定向创建后不可修改";
      const config =
        order.target_config && typeof order.target_config === "object"
          ? order.target_config
          : {};
      const labels = config.labels || {};
      const addGroup = (headingLabel, items) => {
        const values = Array.isArray(items) ? items : [];
        const names = values
          .map((item) =>
            item && typeof item === "object"
              ? item.name || item.code || item.id
              : item
          )
          .filter((item) => item !== undefined && item !== null && item !== "")
          .map(String);
        if (names.length) addTargetChip(headingLabel, names.join("、"));
      };
      addGroup(
        "国家/地区",
        Array.isArray(labels.countries) && labels.countries.length
          ? labels.countries
          : config.country_codes
      );
      addGroup(
        "目标地区",
        Array.isArray(config.locations) && config.locations.length
          ? config.locations
          : config.location_ids
      );
      addGroup(
        "用户语言",
        Array.isArray(labels.languages) && labels.languages.length
          ? labels.languages
          : config.language_codes
      );
      addGroup(
        "兴趣主题",
        Array.isArray(labels.topics) && labels.topics.length
          ? labels.topics
          : config.topic_ids
      );
      addGroup(
        "排除兴趣",
        Array.isArray(labels.exclude_topics) && labels.exclude_topics.length
          ? labels.exclude_topics
          : config.exclude_topic_ids
      );
      addGroup("目标频道受众", config.channel_ids);
      addGroup("排除频道受众", config.exclude_channel_ids);
      const deviceLabels = {
        ios: "iOS",
        android: "Android",
        desktop: "桌面端",
        mobile: "移动端",
      };
      if (config.device) {
        addTargetChip("设备类型", deviceLabels[config.device] || config.device);
      }
      if (config.political_channels_only) {
        addTargetChip("频道限制", "仅在政治与事件类频道展示");
      }
      if (config.exclude_political_channels) {
        addTargetChip("频道限制", "不在政治与事件类频道展示");
      }
      if (!targets.children.length) {
        targets.append(el("span", "portal-muted small", "未记录用户定向"));
      }
    } else if (orderTargetType === "bots") {
      targetHeading.textContent = "机器人定向";
      targetSubtitle.textContent = "机器人定向创建后不可修改";
      const config =
        order.target_config && typeof order.target_config === "object"
          ? order.target_config
          : {};
      const bots =
        Array.isArray(config.bots) && config.bots.length
          ? config.bots
          : (Array.isArray(config.bot_ids) ? config.bot_ids : []).map(
              (name) => ({
                username: String(name || "").replace(/^@/, ""),
                title: String(name || "").replace(/^@/, ""),
              })
            );
      for (const bot of bots) {
        const username = String(
          bot.username || bot.channel || bot.bot || ""
        ).replace(/^@/, "");
        const title = String(bot.title || username || "机器人");
        addTargetChip(title, username ? `@${username}` : "");
      }
      if (!targets.children.length) {
        targets.append(el("span", "portal-muted small", "未记录目标机器人"));
      }
    } else {
      targetHeading.textContent = "目标频道";
      targetSubtitle.textContent = "目标频道创建后不可修改";
      for (const target of order.target_channels || []) {
        addTargetChip(target, "");
      }
      if (!order.target_channels || !order.target_channels.length) {
        targets.append(el("span", "portal-muted small", "未记录目标频道"));
      }
    }

    $("order-page-pause-row").hidden = !(
      permissions.status && order.status === "active"
    );
    $("order-page-resume-row").hidden = !(
      permissions.status &&
      ["paused", "on_hold", "stopped"].includes(order.status)
    );
    $("order-page-submit").hidden = !permissions.submit;
    $("order-page-copy").hidden = !permissions.copy;
    $("order-page-status-actions").hidden =
      $("order-page-submit").hidden && $("order-page-copy").hidden;
    $("order-page-save").hidden = !permissions.basics;
    $("order-page-delete").hidden = !permissions.delete;
    $("order-page-save-row").hidden =
      !permissions.basics && !permissions.delete;
    $("order-page-budget").disabled = !permissions.budget;
    $("order-page-budget").title = permissions.budget
      ? "点击追加预算"
      : budgetUnavailableMessage(order);
    $("order-page-budget-sub").textContent = permissions.budget
      ? "＋ 点击追加预算"
      : "当前状态不可追加";
    const budgetHint = $("order-page-budget-hint");
    budgetHint.hidden = permissions.budget;
    budgetHint.textContent = permissions.budget
      ? ""
      : budgetUnavailableMessage(order);

    const lockNote = $("order-page-lock-note");
    if (permissions.shared) {
      lockNote.hidden = false;
      lockNote.textContent =
        "官方共享投流只能查看和复制；如需自行管理，请让管理员转让。";
    } else if (permissions.inReview) {
      lockNote.hidden = false;
      lockNote.textContent =
        "广告审核中，暂不可修改；可正常追加预算，审核结束后可修改 CPM、订单名称和每日展示次数。";
    } else if (permissions.approved) {
      lockNote.hidden = false;
      lockNote.textContent =
        "审核通过后仅支持修改 CPM、订单名称和每日展示次数；文案、链接、投放目标和图片已锁定。";
    } else if (order.status === "declined" || order.status === "ready_for_review") {
      lockNote.hidden = false;
      lockNote.textContent =
        "当前状态可以修改订单名称、文案、CPM 和每日展示次数；链接、投放目标和图片已锁定。";
    } else if (permissions.terminal) {
      lockNote.hidden = false;
      lockNote.textContent = "该订单已结束，只能查看。";
    } else {
      lockNote.hidden = true;
      lockNote.textContent = "";
    }
    $("order-page-result").hidden = true;
    updateOrderPagePreview(order);
  }

  function updateOrderBudgetCalc() {
    const order = state.orderBudgetOrder;
    if (!order) return;
    const current = Number(order.budget_input || 0);
    const add = Number($("order-budget-add").value || 0);
    const newTotal = current + add;
    const cpm = Number(order.cpm_input || 0);
    const views = cpm > 0 && add > 0 ? (add / cpm) * 1000 : 0;
    $("order-budget-current").textContent = `${fmtMoney(current)} TON`;
    $("order-budget-remaining").textContent = `${fmtMoney(
      order.remaining_budget
    )} TON`;
    $("order-budget-new").textContent =
      add > 0 ? `${fmtMoney(newTotal)} TON` : "—";
    $("order-budget-views").textContent =
      views > 0 ? `约 ${fmtInt(views)} 次` : "—";
    $("order-budget-balance").textContent = `${fmtMoney(state.balance)} TON`;
    const warning = $("order-budget-warning");
    const insufficient = add > Number(state.balance);
    warning.hidden = !(add > 0 && insufficient);
    if (insufficient) {
      warning.textContent = `余额不足：当前 ${fmtMoney(
        state.balance
      )} TON，本次追加 ${fmtMoney(add)} TON。`;
    }
    $("order-budget-submit").disabled = !(add > 0);
  }

  function openOrderBudgetDialog(order = state.orderPageOrder) {
    if (!order) return;
    const permissions = orderPagePermissions(order);
    if (!permissions.budget) {
      toast(budgetUnavailableMessage(order), "error");
      return;
    }
    state.orderBudgetOrder = order;
    $("order-budget-form").reset();
    $("order-budget-result").hidden = true;
    $("order-budget-add").value = "";
    updateOrderBudgetCalc();
    $("order-budget-dialog").showModal();
    $("order-budget-add").focus();
  }

  async function submitOrderBudget(event) {
    event.preventDefault();
    const order = state.orderBudgetOrder;
    if (!order) return;
    const current = Number(order.budget_input || 0);
    const add = Number($("order-budget-add").value || 0);
    if (!Number.isFinite(add) || add <= 0) {
      showResult($("order-budget-result"), "追加金额必须大于 0", true);
      return;
    }
    if (add > Number(state.balance)) {
      showResult($("order-budget-result"), "余额不足，请先联系客服充值", true);
      return;
    }
    const form = $("order-budget-form");
    const button = $("order-budget-submit");
    setBusyButton(button, true, "追加中…");
    try {
      const data = await api(`/portal/api/orders/${order.id}/budget`, {
        method: "POST",
        body: { budget: String(current + add) },
      });
      applyOrderUpdate(data);
      $("order-budget-dialog").close();
      state.orderBudgetOrder = null;
      toast(`预算已追加 ${fmtMoney(data.added_ton, 4)} TON`, "success");
      if (
        state.orderPageOrder &&
        Number(state.orderPageOrder.id) === Number(order.id)
      ) {
        await loadOrderPage(order.id, data.order);
      }
    } catch (error) {
      showResult($("order-budget-result"), error.message, true);
    } finally {
      setBusyButton(button, false);
    }
  }

  async function submitOrderPage(event) {
    event.preventDefault();
    const order = state.orderPageOrder;
    if (!order) return;
    const permissions = orderPagePermissions(order);
    if (!permissions.basics && !permissions.text) {
      toast("当前状态不能修改", "error");
      return;
    }
    const payload = {};
    const title = $("order-page-title-input").value.trim();
    const text = $("order-page-text").value.trim();
    const cpm = $("order-page-cpm").value.trim();
    const frequency = $("order-page-frequency").value;
    if (permissions.basics && title !== (order.title || "")) {
      payload.title = title;
    }
    if (permissions.text && text !== (order.text || "")) {
      payload.text = text;
    }
    if (permissions.basics && cpm !== String(order.cpm_input || "")) {
      payload.cpm = cpm;
    }
    const storedFrequency = Number(order.impression_frequency);
    const currentFrequency = [1, 2, 3, 4].includes(storedFrequency)
      ? String(storedFrequency)
      : "1";
    if (permissions.basics && frequency !== currentFrequency) {
      payload.impression_frequency = Number(frequency);
    }
    if (permissions.text) {
      const linkSelect = $("order-page-link-select");
      if (linkSelect) {
        const selected = Number(linkSelect.value);
        if (selected && selected !== Number(order.link_id || 0)) {
          payload.link_id = selected;
        }
      }
    }
    if (!Object.keys(payload).length) {
      showResult($("order-page-result"), "没有需要保存的修改", true);
      return;
    }
    if (payload.text !== undefined && /[\r\n]/.test(payload.text)) {
      showResult(
        $("order-page-result"),
        "广告文案不能包含换行，请使用空格代替",
        true
      );
      return;
    }
    if (payload.cpm !== undefined && !(Number(payload.cpm) > 0)) {
      showResult($("order-page-result"), "CPM 必须大于 0", true);
      return;
    }
    const button = $("order-page-save");
    setBusyButton(button, true, "保存中…");
    try {
      const data = await api(`/portal/api/orders/${order.id}/edit`, {
        method: "POST",
        body: payload,
      });
      toast("修改已保存并同步到 Telegram", "success");
      applyOrderUpdate(data);
      await loadOrderPage(order.id, data.order);
    } catch (error) {
      showResult($("order-page-result"), error.message, true);
    } finally {
      setBusyButton(button, false);
    }
  }

  function renderOrderDialog(order, editMode = false) {
    $("order-dialog-title").textContent = order.title || "投流详情";
    $("order-dialog-subtitle").textContent = `${order.link_title || "推广链接"} · 订单 #${order.id}`;
    const body = $("order-dialog-body");
    body.replaceChildren();

    const banner = el("div", "detail-banner");
    const bannerTitle = el("strong", null, order.status_label);
    banner.append(bannerTitle);
    if (order.shared) {
      banner.append(
        el(
          "p",
          null,
          "官方共享投流：你可以查看和复制。广告的编辑、暂停和删除由创建者操作。"
        )
      );
    } else if (order.transferred) {
      banner.append(
        el(
          "p",
          null,
          `管理员转让：本次仅支付剩余预算 ${fmtMoney(
            order.transfer_price_ton
          )} TON；已消耗 ${fmtMoney(
            order.platform_subsidy_ton
          )} TON 由平台承担。`
        )
      );
    }
    if (order.status === "active") {
      banner.append(el("p", null, "广告正在 Telegram 广告位投放，数据会定期同步。"));
    } else if (order.status === "paused" || order.status === "on_hold") {
      banner.append(
        el(
          "p",
          null,
          order.status === "on_hold"
            ? "广告处于 On Hold，点击恢复投放即可开始；如果仍在审核中，会等审核完成后再投放。"
            : "广告已暂停。恢复后将重新进入投放；删除前请保持暂停至少 10 分钟。"
        )
      );
    } else if (order.status === "in_review" || order.status === "ready_for_review") {
      banner.append(el("p", null, "广告正在等待 Telegram 审核，审核通过后自动开始投放。"));
    } else if (order.status === "declined") {
      banner.append(el("p", null, "广告未通过审核，请根据审核意见修改后重新提交。"));
    } else if (order.status === "failed") {
      banner.append(el("p", null, "订单创建失败，已自动退回预算。你可以重新创建投流。"));
    } else {
      banner.append(el("p", null, "该订单已结束。"));
    }
    if (order.hold_after_review) {
      banner.append(
        el(
          "p",
          null,
          order.status === "in_review" || order.status === "ready_for_review"
            ? "该订单为 On Hold：审核通过后将保持暂停，不会自动投放。"
            : "该订单为 On Hold：审核通过后不会自动投放，点击恢复投放即可开始。"
        )
      );
    }
    if (!order.shared && order.locked_content) {
      banner.append(
        el("p", null, "该订单复制自官方样板，广告文案和图片不可修改。")
      );
    }
    body.append(banner);

    if (order.photo_url) {
      const photo = document.createElement("img");
      photo.className = "detail-photo";
      photo.alt = "广告图片";
      photo.src = order.photo_url;
      body.append(photo);
    }

    const grid = el("div", "detail-grid");
    grid.append(detailItem("总预算", `${fmtMoney(order.budget_input)} TON`));
    grid.append(detailItem("CPM", `${fmtMoney(order.cpm_input, 3)} ${order.currency || "Gram"}`));
    grid.append(detailItem("已消耗", `${fmtMoney(order.spent_budget)} TON`));
    grid.append(detailItem("剩余预算", `${fmtMoney(order.remaining_budget)} TON`));
    grid.append(detailItem("曝光", fmtInt(order.views)));
    grid.append(detailItem("点击", fmtInt(order.clicks)));
    grid.append(detailItem("创建时间", fmtTime(order.created_at)));
    grid.append(detailItem("最近同步", fmtTime(order.last_synced_at)));
    if (order.transferred) {
      grid.append(
        detailItem("转让价（仅剩余）", `${fmtMoney(order.transfer_price_ton)} TON`)
      );
      grid.append(
        detailItem(
          "平台承担已消耗",
          `${fmtMoney(order.platform_subsidy_ton)} TON`
        )
      );
      grid.append(detailItem("转让时间", fmtTime(order.transferred_at)));
    }
    body.append(grid);

    if (order.promote_url) {
      const section = el("div", "detail-section");
      section.append(el("h3", null, "推广链接"));
      const url = safeUrl(order.promote_url);
      if (url) {
        const link = el("a", "detail-text", order.promote_url);
        link.href = url;
        link.target = "_blank";
        link.rel = "noreferrer";
        section.append(link);
      } else {
        section.append(el("div", "detail-text", order.promote_url));
      }
      body.append(section);
    }

    if (order.text) {
      const section = el("div", "detail-section");
      section.append(el("h3", null, "广告文案"));
      section.append(el("div", "detail-text", order.text));
      body.append(section);
    }

    if (order.decline_reason && (order.decline_reason.text || order.decline_reason.description)) {
      body.append(
        el(
          "div",
          "order-decline",
          `审核意见：${[order.decline_reason.text, order.decline_reason.description]
            .filter(Boolean)
            .join(" · ")}`
        )
      );
    }
    if (order.error) {
      body.append(el("div", "order-error", `错误信息：${order.error}`));
    }

    const actions = el("div", "detail-actions");
    if (order.shared) {
      if (order.can_copy) {
        const copy = el(
          "button", "portal-btn primary small", "以此创建相似投放"
        );
        copy.type = "button";
        copy.addEventListener("click", () => void copySharedOrder(order));
        actions.append(copy);
      }
      if (order.can_remove_share) {
        const remove = el("button", "portal-btn danger small", "移除共享");
        remove.type = "button";
        remove.addEventListener("click", () =>
          void runOrderAction(order.id, "remove_share", remove)
        );
        actions.append(remove);
      }
    } else {
      if (order.status === "active") {
        const pause = el("button", "portal-btn ghost small", "暂停投放");
        pause.type = "button";
        pause.addEventListener("click", () => void runOrderAction(order.id, "pause", pause));
        actions.append(pause);
      }
      if (
        order.status === "paused" ||
        order.status === "on_hold" ||
        order.status === "stopped"
      ) {
        const resume = el("button", "portal-btn ghost small", "恢复投放");
        resume.type = "button";
        resume.addEventListener("click", () => void runOrderAction(order.id, "resume", resume));
        actions.append(resume);
      }
      if (order.status === "ready_for_review") {
        const submit = el("button", "portal-btn primary small", "提交审核");
        submit.type = "button";
        submit.addEventListener("click", () => void runOrderAction(order.id, "submit_review", submit));
        actions.append(submit);
      }
      if (EDITABLE_STATUSES.has(order.status)) {
        const editLabel = order.locked_content
          ? "编辑订单名称 / CPM"
          : "编辑订单名称 / 文案 / CPM";
        const edit = el("button", "portal-btn ghost small", editLabel);
        edit.type = "button";
        edit.addEventListener("click", () => renderOrderDialog(order, true));
        actions.append(edit);
      }
    }
    const refresh = el("button", "portal-btn ghost small", "刷新数据");
    refresh.type = "button";
    refresh.addEventListener("click", () => void runOrderAction(order.id, "refresh", refresh));
    actions.append(refresh);
    if (!order.shared && order.can_delete) {
      const remove = el("button", "portal-btn danger small", "删除投流");
      remove.type = "button";
      remove.addEventListener("click", () => void runOrderAction(order.id, "delete", remove));
      actions.append(remove);
    }
    body.append(actions);

    if (!order.shared && order.can_add_budget) {
      const section = el("div", "detail-section budget-section");
      section.append(el("h3", null, "追加预算"));
      section.append(
        el(
          "p",
          "detail-text",
          "追加预算不会重新提交审核。若广告因预算耗尽停止且未被暂停，追加后会自动恢复投放；手动暂停的广告仍需手动恢复。"
        )
      );
      const form = el("form", "budget-form");
      const input = inputEl(
        "number", order.budget_input || "", null, "0.01"
      );
      input.min = String(Number(order.budget_input) + 0.01);
      input.placeholder = "新的总预算";
      const button = el("button", "portal-btn primary small", "追加预算");
      button.type = "submit";
      form.append(portalField("新的总预算 (Gram)", input), button);
      form.addEventListener("submit", async (event) => {
        event.preventDefault();
        const newBudget = Number(input.value);
        const currentBudget = Number(order.budget_input);
        if (!Number.isFinite(newBudget) || newBudget <= currentBudget) {
          toast("新的总预算必须大于当前预算", "error");
          return;
        }
        setBusyButton(button, true, "提交中…");
        try {
          const data = await api(`/portal/api/orders/${order.id}/budget`, {
            method: "POST",
            body: { budget: String(newBudget) },
          });
          toast(
            `预算已追加 ${fmtMoney(data.added_ton, 4)} TON，不会重新审核`,
            "success"
          );
          applyOrderUpdate(data);
          await loadOrderPage(order.id, data.order);
        } catch (error) {
          toast(error.message, "error");
        } finally {
          setBusyButton(button, false);
        }
      });
      section.append(form);
      body.append(section);
    }

    if (editMode && !order.shared && EDITABLE_STATUSES.has(order.status)) {
      if (order.locked_content) {
        const locked = el("div", "detail-section");
        locked.append(
          el("h3", null, "广告文案（复制自官方样板，不可修改）")
        );
        locked.append(el("div", "detail-text", order.text || ""));
        body.append(locked);
      }
      const form = el("form", "edit-form");
      const gridBox = el("div", "edit-grid");
      const titleField = portalField(
        "订单名称", inputEl("text", order.title || "", 128)
      );
      const cpmField = portalField(
        "CPM (Gram)",
        inputEl("number", order.cpm_input || "", null, "0.001")
      );
      gridBox.append(titleField);
      if (!order.locked_content) {
        gridBox.append(
          portalField("广告文案", textareaEl(order.text || "", 160))
        );
      }
      gridBox.append(cpmField);
      const titleInput = titleField.querySelector("input");
      const textInput = gridBox.querySelector("textarea");
      const cpmInput = cpmField.querySelector("input");
      const submit = el("button", "portal-btn primary small", "保存修改");
      submit.type = "submit";
      form.append(gridBox, submit);
      form.addEventListener("submit", async (event) => {
        event.preventDefault();
        const titleValue = titleInput.value.trim();
        const textValue = textInput ? textInput.value.trim() : "";
        if (/[\r\n]/.test(titleValue)) {
          toast("订单名称/广告标题不能包含换行", "error");
          return;
        }
        if (/[\r\n]/.test(textValue)) {
          toast("广告文案不能包含换行，请使用空格代替", "error");
          return;
        }
        setBusyButton(submit, true, "保存中…");
        try {
          const payload = {
            title: titleValue,
            cpm: cpmInput.value.trim(),
          };
          if (textInput) payload.text = textValue;
          const data = await api(`/portal/api/orders/${order.id}/edit`, {
            method: "POST",
            body: payload,
          });
          toast("修改已保存并同步到 Telegram", "success");
          applyOrderUpdate(data);
          await loadOrderPage(order.id, data.order);
        } catch (error) {
          toast(error.message, "error");
        } finally {
          setBusyButton(submit, false);
        }
      });
      body.append(form);
    }
  }

  function portalField(label, control) {
    const wrapper = el("label", "portal-field");
    wrapper.append(el("span", "portal-label", label));
    wrapper.append(control);
    return wrapper;
  }

  function inputEl(type, value, maxLength, step) {
    const input = document.createElement("input");
    input.type = type;
    input.value = value;
    if (maxLength) input.maxLength = maxLength;
    if (step) input.step = step;
    if (type === "number") input.min = "0.1";
    return input;
  }

  function textareaEl(value, maxLength) {
    const textarea = document.createElement("textarea");
    textarea.rows = 3;
    textarea.value = value;
    textarea.maxLength = maxLength;
    return textarea;
  }

  async function loadTransactions(force = false) {
    if (state.transactionsLoaded && !force) return;
    try {
      const data = await api(
        `/portal/api/transactions?days=${state.transactionsDays}`
      );
      state.transactionsLoaded = true;
      const list = $("transactions-list");
      list.replaceChildren();
      if (!data.transactions || !data.transactions.length) {
        list.append(
          el(
            "p",
            "portal-empty",
            state.transactionsDays > 0
              ? "当前时间范围内没有资金变动记录。"
              : "还没有资金变动记录。"
          )
        );
        return;
      }
      for (const tx of data.transactions) {
        list.append(renderTransactionRow(tx));
      }
      window.requestAnimationFrame(() => setupTxToggles(list));
    } catch (error) {
      toast(error.message, "error");
    }
  }

  function renderTransactionRow(tx) {
    const amount = Number(tx.amount_ton);
    const kind = TX_KINDS[tx.kind] || { label: tx.kind, icon: "·" };
    const row = el("div", "tx-row");
    const icon = el("span", `tx-icon ${amount >= 0 ? "plus" : "minus"}`, kind.icon);
    const main = el("div", "tx-main");
    appendTxDescription(
      main,
      tx.description || kind.label,
      `${kind.label} · ${fmtTime(tx.created_at)}${tx.order_id ? ` · 订单 #${tx.order_id}` : ""}`,
      "tx"
    );
    const side = el("div", "tx-side");
    side.append(
      el(
        "strong",
        amount >= 0 ? "amount-plus" : "amount-minus",
        `${amount >= 0 ? "+" : ""}${fmtMoney(tx.amount_ton, 4)} TON`
      )
    );
    side.append(el("span", null, `余额 ${fmtMoney(tx.balance_after_ton)} TON`));
    append(row, icon, main, side);
    return row;
  }

  async function showPortalView(name) {
    if (name !== "order") state.orderPageOrder = null;
    if (name !== "recharge") stopRechargeTimers();
    if (name === "create" && !state.config) {
      await loadDashboard(false);
    }
    for (const view of document.querySelectorAll(".portal-view")) {
      view.hidden = view.id !== `pv-${name}`;
    }
    const fab = $("preview-fab");
    if (fab) fab.hidden = !["create", "order"].includes(name);
    for (const tab of document.querySelectorAll(".portal-tab")) {
      tab.classList.toggle("active", tab.dataset.portalView === name);
    }
    if (name === "dashboard") {
      await loadDashboard(false);
    } else if (name === "recharge") {
      await loadRecharge();
    } else if (name === "create") {
      await loadLinks(true);
      updateCreateConfig();
      updatePreview();
      updateCost();
      renderTargetChips();
    } else if (name === "orders") {
      await loadOrders();
    } else if (name === "transactions") {
      await loadTransactions();
    }
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  function showTooltip(dot) {
    const tooltip = $("portal-tooltip");
    tooltip.textContent = dot.dataset.tip || "";
    tooltip.hidden = false;
    const rect = dot.getBoundingClientRect();
    const margin = 10;
    const width = tooltip.offsetWidth;
    const height = tooltip.offsetHeight;
    let left = rect.left + rect.width / 2 - width / 2;
    left = Math.max(margin, Math.min(left, window.innerWidth - width - margin));
    let top = rect.bottom + 8;
    if (top + height > window.innerHeight - margin) {
      top = Math.max(margin, rect.top - height - 8);
    }
    tooltip.style.left = `${Math.round(left)}px`;
    tooltip.style.top = `${Math.round(top)}px`;
  }

  function hideTooltip() {
    $("portal-tooltip").hidden = true;
  }

  function rechargeStatusLabel(status) {
    return (
      { pending: "等待支付", paid: "已到账", expired: "已过期" }[status] ||
      status
    );
  }

  function updateRechargeHint() {
    const hint = $("balance-hint");
    if (!hint) return;
    const enabled = Boolean(
      state.config &&
        state.config.recharge &&
        state.config.recharge.enabled
    );
    hint.textContent = enabled
      ? "Gram 与 TON 1:1 计价 · 支持 USDT（TRC20）自动充值"
      : "Gram 与 TON 1:1 计价 · 在线充值暂未开放，请联系客服充值";
  }

  function updateRechargeSupportLinks() {
    const config = state.config || {};
    const username = String(config.support_username || "").replace(/^@/, "");
    const url =
      config.support_url || (username ? `https://t.me/${username}` : "");
    const support = $("recharge-support");
    const contact = $("recharge-contact");
    const empty = $("recharge-empty");
    if (username) {
      support.textContent = `客服：@${username}`;
      support.hidden = false;
      contact.hidden = false;
      contact.href = url;
      empty.hidden = true;
    } else {
      support.hidden = true;
      contact.hidden = true;
      contact.removeAttribute("href");
      empty.hidden = false;
    }
    const help = $("recharge-help-contact");
    if (help) {
      help.href = url || "#";
      help.hidden = !url;
      help.textContent = username ? `联系客服 @${username}` : "联系客服";
    }
  }

  function renderRechargeFallback() {
    updateRechargeSupportLinks();
    $("recharge-auto").hidden = true;
    $("recharge-manual").hidden = false;
    $("recharge-help").hidden = false;
    $("recharge-subtitle").textContent = "在线充值暂未开放，请联系客服充值。";
    stopRechargeTimers();
  }

  function syncRechargeSelectedButton() {
    for (const button of document.querySelectorAll(".recharge-amount-btn")) {
      button.classList.toggle(
        "selected",
        button.dataset.amount === state.rechargeAmount
      );
    }
  }

  function estimateRechargeTon(amount) {
    const config = state.rechargeConfig || {};
    const rate = Number(config.rate_ton_per_usdt || 0);
    const value = Number(amount);
    if (
      !Number.isFinite(rate) ||
      rate <= 0 ||
      !Number.isFinite(value) ||
      value <= 0
    ) {
      return null;
    }
    return Number((value * rate).toFixed(9));
  }

  function showRechargeError(message) {
    const error = $("recharge-error");
    if (!error) return;
    if (!message) {
      error.hidden = true;
      error.textContent = "";
      return;
    }
    error.textContent = message;
    error.hidden = false;
  }

  function updateRechargePreview(overrideTon = null) {
    const box = $("recharge-preview");
    if (!box) return;
    const amount = Number(state.rechargeAmount);
    let ton = null;
    if (
      overrideTon !== null &&
      overrideTon !== undefined &&
      Number.isFinite(Number(overrideTon))
    ) {
      ton = Number(overrideTon);
    } else {
      ton = estimateRechargeTon(state.rechargeAmount);
    }
    if (ton === null || !Number.isFinite(ton) || ton <= 0) {
      box.hidden = true;
      return;
    }
    $("recharge-preview-ton").textContent = `${fmtMoney(ton, 9)} TON`;
    $("recharge-preview-detail").textContent =
      Number.isFinite(amount) && amount > 0
        ? `${fmtMoney(amount, 2)} USDT`
        : "";
    box.hidden = false;
  }

  function openRechargeConfirm(amount) {
    const raw = String(amount ?? "").trim();
    const config = state.rechargeConfig || {};
    showRechargeError("");
    if (!raw) {
      showRechargeError("请输入充值金额");
      return;
    }
    const numeric = Number(raw);
    if (!Number.isFinite(numeric) || numeric <= 0 || !Number.isInteger(numeric)) {
      showRechargeError("充值金额只能输入整数");
      return;
    }
    const value = String(numeric);
    state.rechargeAmount = value;
    syncRechargeSelectedButton();
    updateRechargePreview();
    const min = Number(config.min_usdt || 0);
    const max = Number(config.max_usdt || 0);
    if (min > 0 && numeric < min) {
      showRechargeError(`最低充值 ${config.min_usdt} USDT`);
      return;
    }
    if (max > 0 && numeric > max) {
      showRechargeError(`最高充值 ${config.max_usdt} USDT`);
      return;
    }
    const ton = estimateRechargeTon(value);
    if (ton === null) {
      showRechargeError("汇率暂未更新，请稍后再试");
      return;
    }
    const rate = String(config.rate_ton_per_usdt || "").trim();
    state.rechargeConfirmAmount = value;
    $("recharge-confirm-base").textContent = `${value} USDT`;
    $("recharge-confirm-ton").textContent = `${fmtMoney(ton, 9)} TON`;
    $("recharge-confirm-rate").textContent = rate
      ? `1 USDT = ${rate} TON`
      : "—";
    $("recharge-confirm-ttl").textContent = config.ttl_minutes
      ? `${config.ttl_minutes} 分钟`
      : "—";
    const error = $("recharge-confirm-error");
    error.hidden = true;
    error.textContent = "";
    $("recharge-confirm-ok").disabled = false;
    $("recharge-confirm-ok").textContent = "确认充值";
    $("recharge-confirm-cancel").disabled = false;
    const dialog = $("recharge-confirm-dialog");
    if (!dialog.open) dialog.showModal();
  }

  function submitRechargeCustom() {
    const input = $("recharge-custom-input");
    const value = String(input.value || "").replace(/[^\d]/g, "");
    if (value !== input.value) input.value = value;
    openRechargeConfirm(value);
  }

  function renderRechargeHistory(orders) {
    const box = $("recharge-orders-history");
    if (!box) return;
    box.replaceChildren();
    const recent = (orders || []).slice(0, 5);
    if (!recent.length) return;
    box.append(el("p", "recharge-history-title", "最近充值"));
    for (const order of recent) {
      const row = el("div", "recharge-history-row");
      row.append(
        el(
          "span",
          null,
          `${order.base_amount_usdt} USDT → ${fmtMoney(order.ton_amount)} TON`
        ),
        el(
          "em",
          `recharge-history-status status-${order.status}`,
          rechargeStatusLabel(order.status)
        )
      );
      box.append(row);
    }
  }

  function stopRechargeTimers() {
    window.clearInterval(state.rechargePollTimer);
    window.clearInterval(state.rechargeCountdownTimer);
    state.rechargePollTimer = null;
    state.rechargeCountdownTimer = null;
  }

  function updateRechargeCountdown() {
    const order = state.rechargeOrder;
    const node = $("recharge-order-countdown");
    if (!node) return;
    if (!order || order.status !== "pending") {
      node.textContent = "";
      return;
    }
    const expires = new Date(order.expires_at).getTime();
    const left = Number.isFinite(expires)
      ? Math.max(0, Math.floor((expires - Date.now()) / 1000))
      : 0;
    if (left <= 0) {
      node.textContent = "即将过期";
      return;
    }
    const minutes = Math.floor(left / 60);
    const seconds = left % 60;
    node.textContent = `剩余 ${minutes}:${String(seconds).padStart(2, "0")}`;
  }

  async function pollRechargeOrder() {
    const order = state.rechargeOrder;
    if (!order || order.status !== "pending") return;
    try {
      const data = await api(`/portal/api/recharge/orders/${order.id}`);
      const updated = data && data.order;
      if (!updated) return;
      if (updated.status !== "pending") {
        state.rechargeOrder = updated;
        showRechargeOrder(updated);
        if (updated.status === "paid") {
          toast("充值已到账，TON 余额已更新", "success");
          await loadDashboard(false);
        }
      }
    } catch (error) {
      // Transient polling errors are retried by the next tick.
    }
  }

  function startRechargeTimers() {
    stopRechargeTimers();
    if (!state.rechargeOrder || state.rechargeOrder.status !== "pending") return;
    updateRechargeCountdown();
    state.rechargeCountdownTimer = window.setInterval(
      updateRechargeCountdown,
      1000
    );
    state.rechargePollTimer = window.setInterval(
      () => void pollRechargeOrder(),
      5000
    );
  }

  function showRechargeOrder(order) {
    state.rechargeOrder = order;
    const status = String(order.status || "pending");
    const box = $("recharge-order");
    box.hidden = false;
    const statusNode = $("recharge-order-status");
    statusNode.textContent =
      status === "pending"
        ? "等待支付"
        : rechargeStatusLabel(status);
    statusNode.className = `recharge-status ${status}`;
    $("recharge-order-id").textContent = `#${order.id}`;
    $("recharge-order-pay").textContent = `${order.pay_amount_usdt} USDT`;
    $("recharge-order-ton").textContent = `${fmtMoney(order.ton_amount, 9)} TON`;
    $("recharge-order-address").textContent = order.wallet_address || "";
    $("recharge-copy").disabled = status !== "pending";
    $("recharge-new-order").hidden = status === "pending";
    state.rechargeAmount = String(
      order.base_amount_usdt || state.rechargeAmount || ""
    );
    syncRechargeSelectedButton();
    updateRechargePreview(order.ton_amount);
    if (status === "pending") {
      startRechargeTimers();
    } else {
      stopRechargeTimers();
      updateRechargeCountdown();
    }
  }

  function renderRecharge(config, orders) {
    const enabled = Boolean(config && config.enabled);
    if (!enabled) {
      renderRechargeFallback();
      return;
    }
    state.rechargeConfig = config;
    $("recharge-auto").hidden = false;
    $("recharge-manual").hidden = true;
    updateRechargeSupportLinks();
    $("recharge-subtitle").textContent = "USDT（TRC20）自动充值 TON";
    const rate = String(config.rate_ton_per_usdt || "").trim();
    $("recharge-rate").textContent = rate
      ? `1 USDT = ${rate} TON`
      : "暂未更新";
    $("recharge-rate-updated").textContent = config.rate_updated_at
      ? `更新于 ${fmtTime(config.rate_updated_at)}`
      : "";
    const presets = $("recharge-presets");
    presets.replaceChildren();
    for (const amount of config.presets || []) {
      const button = el("button", "recharge-amount-btn");
      button.type = "button";
      button.dataset.amount = String(amount);
      const ton = estimateRechargeTon(amount);
      button.append(
        el("strong", null, `${amount} USDT`),
        el("span", null, ton === null ? "—" : `约 ${fmtMoney(ton)} TON`)
      );
      button.addEventListener("click", () => openRechargeConfirm(amount));
      presets.append(button);
    }
    const input = $("recharge-custom-input");
    input.placeholder = `自定义金额（${config.min_usdt || 1}-${config.max_usdt || 10000} 整数 USDT）`;
    input.value = "";
    state.rechargeOrders = orders || [];
    renderRechargeHistory(state.rechargeOrders);
    const active = state.rechargeOrders.find(
      (order) => order.status === "pending"
    );
    if (active) {
      showRechargeOrder(active);
    } else {
      state.rechargeOrder = null;
      state.rechargeAmount = "";
      state.rechargePreviewTon = null;
      syncRechargeSelectedButton();
      updateRechargePreview();
      $("recharge-order").hidden = true;
      stopRechargeTimers();
    }
  }

  async function loadRecharge() {
    const error = $("recharge-error");
    if (error) error.hidden = true;
    try {
      const data = await api("/portal/api/recharge");
      const config = data.config || {};
      if (state.config) state.config.recharge = config;
      renderRecharge(config, data.orders || []);
      updateRechargeHint();
    } catch (error) {
      renderRechargeFallback();
    }
  }

  async function confirmRechargeOrder() {
    const amount = state.rechargeConfirmAmount;
    if (!amount || state.rechargeSubmitting) return;
    const ok = $("recharge-confirm-ok");
    const cancel = $("recharge-confirm-cancel");
    const error = $("recharge-confirm-error");
    error.hidden = true;
    error.textContent = "";
    state.rechargeSubmitting = true;
    ok.disabled = true;
    cancel.disabled = true;
    ok.textContent = "创建订单中…";
    try {
      const data = await api("/portal/api/recharge/orders", {
        method: "POST",
        body: { amount_usdt: amount },
      });
      const order = data && data.order;
      if (!order) throw new Error("创建订单失败，请稍后重试");
      state.rechargeOrders = [
        order,
        ...state.rechargeOrders.filter((item) => item.id !== order.id),
      ];
      state.rechargeAmount = String(order.base_amount_usdt || amount);
      state.rechargeConfirmAmount = null;
      $("recharge-custom-input").value = "";
      $("recharge-confirm-dialog").close();
      showRechargeOrder(order);
      renderRechargeHistory(state.rechargeOrders);
    } catch (err) {
      error.textContent = (err && err.message) || "创建订单失败，请稍后重试";
      error.hidden = false;
    } finally {
      state.rechargeSubmitting = false;
      ok.disabled = false;
      cancel.disabled = false;
      ok.textContent = "确认充值";
    }
  }

  async function copyRechargeAddress() {
    const address = String(
      (state.rechargeOrder && state.rechargeOrder.wallet_address) || ""
    );
    if (!address) return;
    let copied = false;
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(address);
        copied = true;
      }
    } catch (error) {
      copied = false;
    }
    if (!copied) {
      try {
        const proxy = document.createElement("textarea");
        proxy.value = address;
        proxy.style.position = "fixed";
        proxy.style.opacity = "0";
        document.body.append(proxy);
        proxy.select();
        copied = document.execCommand("copy");
        proxy.remove();
      } catch (error) {
        copied = false;
      }
    }
    toast(copied ? "收款地址已复制" : "复制失败，请手动选择地址复制", copied ? "success" : "error");
  }

  function openPreviewDialog() {
    const dialog = $("preview-dialog");
    const body = $("preview-dialog-body");
    const visibleView = Array.from(
      document.querySelectorAll(".portal-view")
    ).find((view) => !view.hidden);
    const sticky = visibleView
      ? visibleView.querySelector(".preview-sticky")
      : null;
    if (sticky && !body.contains(sticky)) {
      state.previewSticky = sticky;
      state.previewStickyOrigin = sticky.parentElement;
      body.append(sticky);
    }
    if (!dialog.open) dialog.showModal();
  }

  function restorePreviewSticky() {
    if (state.previewSticky && state.previewStickyOrigin) {
      state.previewStickyOrigin.append(state.previewSticky);
    }
    state.previewSticky = null;
    state.previewStickyOrigin = null;
  }

  function closePreviewDialog() {
    const dialog = $("preview-dialog");
    if (dialog.open) dialog.close();
    restorePreviewSticky();
  }

  function bindEvents() {
    document.addEventListener("click", (event) => {
      const nav = event.target.closest("[data-portal-view]");
      if (nav) {
        event.preventDefault();
        void showPortalView(nav.dataset.portalView);
        return;
      }
      const info = event.target.closest(".info-dot");
      if (info) {
        event.preventDefault();
        showTooltip(info);
        return;
      }
      if (!event.target.closest("#portal-tooltip")) {
        hideTooltip();
      }
    });

    $("portal-logout").addEventListener("click", async () => {
      try {
        await api("/portal/api/auth/logout", { method: "POST" });
      } catch (error) {
        /* The cookie is cleared locally either way. */
      }
      window.location.replace("/");
    });

    $("portal-user-chip").addEventListener("click", () => {
      if (state.user) {
        toast(
          `${state.user.display_name} · Telegram ID ${state.user.tg_user_id}`,
          ""
        );
      }
    });

    $("create-title").addEventListener("input", () => {
      updatePreview();
      scheduleSaveDraft();
    });
    $("create-text").addEventListener("input", () => {
      $("create-text-count").textContent = String($("create-text").value.length);
      updatePreview();
      scheduleSaveDraft();
    });
    $("create-cpm").addEventListener("input", () => {
      updateCost();
      scheduleSaveDraft();
    });
    $("create-budget").addEventListener("input", () => {
      updateCost();
      scheduleSaveDraft();
    });
    $("create-frequency").addEventListener("change", scheduleSaveDraft);
    $("create-status").addEventListener("change", () => {
      updateCreateStatus();
      scheduleSaveDraft();
    });
    updateCreateStatus();
    $("create-show-userpic").addEventListener("change", () => {
      updatePreview();
      scheduleSaveDraft();
    });
    $("create-photo-file").addEventListener("change", (event) => {
      const file = event.target.files && event.target.files[0];
      if (file) void handlePhotoFile(file);
    });
    $("create-photo-clear").addEventListener("click", () => {
      clearPhoto();
      scheduleSaveDraft();
    });
    $("create-ai-open").addEventListener("click", openAiDialog);
    openTelegramLink($("create-links-contact"));
    openTelegramLink($("recharge-contact"));
    openTelegramLink($("recharge-help-contact"));
    $("create-form").addEventListener("submit", submitOrder);
    $("create-copy-exit").addEventListener("click", () => resetCopyMode(true));

    $("order-page-back").addEventListener("click", () => {
      state.orderPageOrder = null;
      void showPortalView("orders");
    });
    $("order-page-form").addEventListener("submit", submitOrderPage);
    $("order-page-text").addEventListener("input", () => {
      updateOrderPageTextCount();
      if (state.orderPageOrder) {
        updateOrderPagePreview({
          ...state.orderPageOrder,
          text: $("order-page-text").value,
        });
      }
    });
    $("order-page-budget").addEventListener("click", () =>
      openOrderBudgetDialog()
    );
    $("order-page-pause").addEventListener("click", (event) => {
      if (!state.orderPageOrder) return;
      void runOrderAction(
        state.orderPageOrder.id,
        "pause",
        event.currentTarget
      );
    });
    $("order-page-resume").addEventListener("click", (event) => {
      if (!state.orderPageOrder) return;
      void runOrderAction(
        state.orderPageOrder.id,
        "resume",
        event.currentTarget
      );
    });
    $("order-page-submit").addEventListener("click", (event) => {
      if (!state.orderPageOrder) return;
      void runOrderAction(
        state.orderPageOrder.id,
        "submit_review",
        event.currentTarget
      );
    });
    $("order-page-copy").addEventListener("click", () => {
      if (state.orderPageOrder) void copySharedOrder(state.orderPageOrder);
    });
    $("order-page-delete").addEventListener("click", (event) => {
      if (!state.orderPageOrder) return;
      void runOrderAction(
        state.orderPageOrder.id,
        "delete",
        event.currentTarget
      );
    });
    $("order-budget-add").addEventListener("input", updateOrderBudgetCalc);
    $("order-budget-form").addEventListener("submit", submitOrderBudget);
    $("order-budget-dialog").addEventListener("close", () => {
      state.orderBudgetOrder = null;
    });
    for (const id of ["order-budget-close", "order-budget-cancel"]) {
      $(id).addEventListener("click", () => $("order-budget-dialog").close());
    }
    $("create-targets-parse").addEventListener("click", () => void parseTargets());
    $("create-targets").addEventListener("input", () => {
      showTargetError([]);
      scheduleSaveDraft();
    });

    for (const tab of document.querySelectorAll("[data-target-tab]")) {
      if (tab.disabled) continue;
      tab.addEventListener("click", () => {
        setTargetMode(tab.dataset.targetTab);
      });
    }
    for (const [picker, cfg] of Object.entries(USER_PICKER_CONFIG)) {
      const input = $(cfg.input);
      if (!input) continue;
      input.addEventListener("mousedown", () => {
        input.dataset.pointerFocus = "1";
      });
      input.addEventListener("focus", () => {
        if (input.dataset.pointerFocus === "1") {
          delete input.dataset.pointerFocus;
          return;
        }
        openPickerMenu(picker);
      });
      input.addEventListener("input", () => {
        openPickerMenu(picker);
      });
      input.addEventListener("click", () => {
        delete input.dataset.pointerFocus;
        togglePickerMenu(picker);
      });
      input.addEventListener("keydown", (event) => {
        if (event.key === "Escape") {
          closePickerMenu(picker);
          return;
        }
        if (event.key === "Enter") {
          event.preventDefault();
          const menu = $(cfg.menu);
          const first = menu ? menu.querySelector(".multi-select-option") : null;
          if (first) first.click();
        }
      });
    }
    document.addEventListener("click", (event) => {
      if (event.target.closest(".multi-select-menu")) return;
      if (event.target.closest(".multi-select input")) return;
      closeAllPickerMenus();
    });
    $("create-audience-parse").addEventListener("click", () => {
      void parseAudienceChannels("audience");
    });
    $("create-exclude-audience-parse").addEventListener("click", () => {
      void parseAudienceChannels("exclude");
    });
    $("create-audience-targets").addEventListener("input", () => {
      showAudienceError("audience", []);
      scheduleSaveDraft();
    });
    $("create-exclude-audience-targets").addEventListener("input", () => {
      showAudienceError("exclude", []);
      scheduleSaveDraft();
    });
    $("create-bots-parse").addEventListener("click", () => void parseBots());
    $("create-bots").addEventListener("input", () => {
      showBotError([]);
      scheduleSaveDraft();
    });
    $("create-user-device").addEventListener("change", () => {
      updateUserTargetSummary();
      scheduleSaveDraft();
    });
    $("create-political-only").addEventListener("change", () => {
      if ($("create-political-only").checked) {
        $("create-exclude-political").checked = false;
      }
      updateUserTargetSummary();
      scheduleSaveDraft();
    });
    $("create-exclude-political").addEventListener("change", () => {
      if ($("create-exclude-political").checked) {
        $("create-political-only").checked = false;
      }
      updateUserTargetSummary();
      scheduleSaveDraft();
    });

    for (const button of document.querySelectorAll("[data-open-recharge]")) {
      button.addEventListener("click", () => {
        void showPortalView("recharge");
      });
    }
    $("create-link-add").addEventListener("click", openLinkAddDialog);
    $("link-add-parse").addEventListener("click", () => void parseUserLink());
    $("link-add-input").addEventListener("input", resetLinkAddPreview);
    $("link-add-input").addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        void parseUserLink();
      }
    });
    $("link-add-form").addEventListener("submit", (event) => {
      event.preventDefault();
      if (state.linkAddResult) {
        void purchaseUserLink();
      } else {
        void parseUserLink();
      }
    });
    const linkAddDialog = $("link-add-dialog");
    $("link-add-close").addEventListener("click", closeLinkAddDialog);
    $("link-add-cancel").addEventListener("click", closeLinkAddDialog);
    linkAddDialog.addEventListener("cancel", (event) => {
      if (state.linkAddBusy) event.preventDefault();
    });
    linkAddDialog.addEventListener("click", (event) => {
      if (event.target === linkAddDialog) closeLinkAddDialog();
    });
    linkAddDialog.addEventListener("close", () => {
      state.linkAddResult = null;
      state.linkAddBusy = false;
    });
    $("recharge-custom-submit").addEventListener("click", () => {
      submitRechargeCustom();
    });
    $("recharge-custom-input").addEventListener("keydown", (event) => {
      if ([".", ",", "e", "E", "+", "-"].includes(event.key)) {
        event.preventDefault();
      }
    });
    $("recharge-custom-input").addEventListener("input", (event) => {
      const input = event.currentTarget;
      const digits = String(input.value || "").replace(/[^\d]/g, "");
      if (digits !== input.value) input.value = digits;
      state.rechargeAmount = digits;
      syncRechargeSelectedButton();
      updateRechargePreview();
      const error = $("recharge-error");
      if (error) error.hidden = true;
    });
    $("recharge-custom-input").addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        submitRechargeCustom();
      }
    });
    $("recharge-copy").addEventListener("click", () => {
      void copyRechargeAddress();
    });
    $("recharge-new-order").addEventListener("click", () => {
      stopRechargeTimers();
      state.rechargeOrder = null;
      state.rechargeAmount = "";
      state.rechargePreviewTon = null;
      $("recharge-order").hidden = true;
      $("recharge-custom-input").value = "";
      syncRechargeSelectedButton();
      updateRechargePreview();
      const error = $("recharge-error");
      if (error) error.hidden = true;
    });

    const rechargeConfirmDialog = $("recharge-confirm-dialog");
    const closeRechargeConfirm = () => {
      if (state.rechargeSubmitting) return;
      if (rechargeConfirmDialog.open) rechargeConfirmDialog.close();
    };
    $("recharge-confirm-close").addEventListener("click", closeRechargeConfirm);
    $("recharge-confirm-cancel").addEventListener("click", closeRechargeConfirm);
    $("recharge-confirm-ok").addEventListener("click", () => {
      void confirmRechargeOrder();
    });
    rechargeConfirmDialog.addEventListener("cancel", (event) => {
      if (state.rechargeSubmitting) event.preventDefault();
    });
    rechargeConfirmDialog.addEventListener("click", (event) => {
      if (event.target === rechargeConfirmDialog) closeRechargeConfirm();
    });
    rechargeConfirmDialog.addEventListener("close", () => {
      state.rechargeConfirmAmount = null;
    });

    $("portal-confirm-cancel").addEventListener("click", () =>
      resolvePortalConfirm(false)
    );
    $("portal-confirm-ok").addEventListener("click", () =>
      resolvePortalConfirm(true)
    );
    $("portal-confirm-dialog").addEventListener("cancel", (event) => {
      event.preventDefault();
      resolvePortalConfirm(false);
    });
    $("portal-confirm-dialog").addEventListener("close", () => {
      if (state.confirmResolve) resolvePortalConfirm(false);
    });

    $("preview-fab").addEventListener("click", openPreviewDialog);
    $("preview-dialog-close").addEventListener("click", closePreviewDialog);
    $("preview-dialog").addEventListener("close", restorePreviewSticky);

    $("ai-balance-close").addEventListener("click", closeAiBalanceDialog);
    $("ai-balance-cancel").addEventListener("click", closeAiBalanceDialog);
    $("ai-balance-recharge").addEventListener("click", () => {
      closeAiBalanceDialog();
      void showPortalView("recharge");
    });
    $("ai-balance-dialog").addEventListener("click", (event) => {
      if (event.target === $("ai-balance-dialog")) {
        closeAiBalanceDialog();
      }
    });
    $("ai-dialog-close").addEventListener("click", closeAiDialog);
    $("ai-dialog").addEventListener("cancel", (event) => {
      if (state.aiGenerating) event.preventDefault();
    });
    $("ai-generate").addEventListener("click", () => void generateAIImage());
    $("ai-preview-close").addEventListener("click", closeAiPreviewDialog);
    $("ai-preview-regenerate").addEventListener("click", closeAiPreviewDialog);
    $("ai-preview-confirm").addEventListener(
      "click", () => void useGeneratedImage()
    );
    $("ai-preview-dialog").addEventListener("close", () => {
      state.generatedAI = null;
      $("ai-result-image").removeAttribute("src");
      $("ai-result-price").textContent = "";
    });

    $("order-dialog-close").addEventListener("click", closeOrderDialog);
    $("orders-more").addEventListener("click", async (event) => {
      const button = event.currentTarget;
      const cursor = state.ordersCursor;
      setBusyButton(button, true, "加载中…");
      try {
        const query = new URLSearchParams({ before_id: cursor });
        const data = await api("/portal/api/orders?" + query);
        if (cursor !== state.ordersCursor) return;
        const known = new Set(state.orders.map((order) => order.id));
        state.orders.push(...(data.orders || []).filter((order) => !known.has(order.id)));
        state.ordersCursor = data.next_before_id;
        renderOrders();
      } catch (error) {
        toast(error.message, "error");
      } finally {
        setBusyButton(button, false);
      }
    });
    $("orders-refresh").addEventListener("click", (event) => {
      const button = event.currentTarget;
      setBusyButton(button, true, "刷新中…");
      state.ordersLoaded = false;
      loadOrders(true).finally(() => setBusyButton(button, false));
      void loadDashboard(false);
    });
    for (const button of document.querySelectorAll("[data-order-filter]")) {
      button.addEventListener("click", () => {
        state.ordersFilter = button.dataset.orderFilter;
        for (const item of document.querySelectorAll("[data-order-filter]")) {
          item.classList.toggle("active", item === button);
        }
        renderOrders();
      });
    }
    $("transactions-range").addEventListener("change", (event) => {
      state.transactionsDays = Number(event.currentTarget.value) || 0;
      state.transactionsLoaded = false;
      void loadTransactions(true);
    });
    $("transactions-refresh").addEventListener("click", (event) => {
      const button = event.currentTarget;
      setBusyButton(button, true, "刷新中…");
      state.transactionsLoaded = false;
      loadTransactions(true).finally(() => setBusyButton(button, false));
      void loadDashboard(false);
    });

    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape") hideTooltip();
    });
    window.addEventListener("scroll", hideTooltip, { passive: true });
    window.addEventListener("resize", () => {
      hideTooltip();
      window.requestAnimationFrame(() => setupTxToggles(document));
    });
  }

  async function init() {
    void initTelegram();
    bindEvents();
    renderTargetChips();
    renderAllUserPickers();
    renderAudienceChips("audience");
    renderAudienceChips("exclude");
    renderBotChips();
    setTargetMode("channels", { restore: true });
    const [data] = await Promise.all([loadDashboard(), loadLinks()]);
    if (data) {
      restoreCreateDraft();
    }
  }

  window.addEventListener("beforeunload", () => {
    saveDraft();
    if (state.photoIsObjectUrl && state.photoUrl) {
      URL.revokeObjectURL(state.photoUrl);
    }
  });
  window.addEventListener("pagehide", saveDraft);
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") saveDraft();
  });

  void init();
})();
