"use strict";

(() => {
  const LOGOUT_FLAG = "adstg_portal_logged_out";
  const splash = document.getElementById("mini-login-splash");
  const splashStatus = document.getElementById("mini-login-status");
  const splashError = document.getElementById("mini-login-error");
  const splashContinue = document.getElementById("mini-login-continue");
  const telegram = window.Telegram && window.Telegram.WebApp;
  const initData =
    telegram && typeof telegram.initData === "string"
      ? telegram.initData.trim()
      : "";
  const params = new URLSearchParams(window.location.search);
  const urlLoggedOut = params.get("logout") === "1";
  if (urlLoggedOut) {
    try {
      window.history.replaceState(
        null,
        "",
        window.location.pathname + window.location.hash
      );
    } catch (error) {
      /* Keep the current URL if the history API is unavailable. */
    }
  }
  let storedLoggedOut = false;
  try {
    storedLoggedOut =
      window.sessionStorage.getItem(LOGOUT_FLAG) === "1";
  } catch (error) {
    /* Private browsing may disable sessionStorage. */
  }
  const loggedOut = urlLoggedOut || storedLoggedOut;

  function dismissSplash() {
    document.documentElement.classList.remove("tg-mini-app");
    if (splash) splash.hidden = true;
  }

  function showSplashError(message) {
    if (splashStatus) splashStatus.textContent = "自动登录失败";
    if (splashError) {
      splashError.textContent = message;
      splashError.hidden = false;
    }
    if (splashContinue) splashContinue.hidden = false;
  }

  async function loginFromTelegram() {
    if (splash) {
      document.documentElement.classList.add("tg-mini-app");
      splash.hidden = false;
    }
    try {
      const response = await fetch("/portal/api/auth/telegram/webapp", {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
          Accept: "application/json",
        },
        body: JSON.stringify({ init_data: initData }),
      });
      const payload = await response.json().catch(() => null);
      if (response.ok && payload?.ok === true) {
        try {
          window.sessionStorage.removeItem(LOGOUT_FLAG);
        } catch (error) {
          /* Ignore storage failures after a successful login. */
        }
        window.location.replace("/portal");
        return;
      }
      showSplashError(
        payload?.error?.message ||
          "Telegram 自动登录失败，请稍后重试。"
      );
    } catch (error) {
      showSplashError("网络异常，无法自动登录，请检查网络后重试。");
    }
  }

  if (telegram) {
    try {
      telegram.ready();
      telegram.expand();
    } catch (error) {
      /* Older Telegram clients may not expose these helpers. */
    }
  }

  const autoLogin = Boolean(initData) && !loggedOut;
  if (autoLogin) {
    void loginFromTelegram();
  } else {
    dismissSplash();
  }
  if (splashContinue) {
    splashContinue.addEventListener("click", dismissSplash);
  }

  const actions = document.querySelector(".nav-actions");
  if (!actions) return;

  function userInitial(user) {
    const label =
      user.first_name || user.display_name || user.username || "TG";
    return String(label).trim().slice(0, 1).toUpperCase() || "TG";
  }

  function buildUserChip(user) {
    const chip = document.createElement("a");
    chip.className = "landing-user";
    chip.href = "/portal";
    chip.title = "进入用户中心";

    const avatar = document.createElement("span");
    avatar.className = "landing-avatar";
    const fallback = document.createElement("span");
    fallback.textContent = userInitial(user);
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

    const meta = document.createElement("span");
    meta.className = "landing-user-meta";
    const name = document.createElement("strong");
    name.textContent = user.display_name || user.first_name || "Telegram 用户";
    const handle = document.createElement("small");
    handle.textContent = user.username
      ? `@${user.username}`
      : `ID ${user.tg_user_id}`;
    meta.append(name, handle);
    chip.append(avatar, meta);
    return chip;
  }

  fetch("/portal/api/auth/status", { credentials: "same-origin" })
    .then((response) => (response.ok ? response.json() : null))
    .then((payload) => {
      if (!payload || payload.ok !== true) return;
      const data = payload.data || {};
      const user = data.user;
      if (!data.authenticated || !user || !actions.isConnected) return;

      const enter = document.createElement("a");
      enter.className = "btn btn-primary";
      enter.href = "/portal";
      enter.textContent = "进入用户中心";
      actions.replaceChildren(buildUserChip(user), enter);

      for (const selector of [
        ".hero-actions .btn-primary",
        ".cta-inner .btn-primary",
      ]) {
        const button = document.querySelector(selector);
        if (button) button.textContent = "进入用户中心";
      }
    })
    .catch(() => {
      /* Logged-out visitors keep the default login actions. */
    });
})();
