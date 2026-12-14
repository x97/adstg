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

  const MESSAGES = {
    TELEGRAM_LOGIN_NOT_CONFIGURED: "管理员尚未配置 Telegram 登录机器人，请联系客服。",
    TELEGRAM_LOGIN_INVALID: "Telegram 登录校验失败，请重试。",
    TELEGRAM_LOGIN_EXPIRED: "Telegram 登录已过期，请重新登录。",
    TELEGRAM_LOGIN_FORBIDDEN: "该 Telegram 用户未被允许登录。",
    TELEGRAM_LOGIN_TOKEN_INVALID: "Telegram 登录机器人 Token 无效，请联系管理员。",
    PORTAL_USER_BLOCKED: "该账号已被停用，请联系管理员。",
    INVALID_REQUEST: "登录数据不完整，请重试。",
  };

  const params = new URLSearchParams(window.location.search);
  const errorCode = params.get("telegram_error");
  const errorBox = document.getElementById("portal-auth-error");
  if (errorCode && errorBox) {
    errorBox.textContent = MESSAGES[errorCode] || "登录失败，请稍后重试。";
    errorBox.hidden = false;
  }

  const configBox = document.getElementById("portal-auth-config");
  const webappBox = document.getElementById("portal-webapp-login");
  const loginButton = document.getElementById("portal-tg-login");
  const webappHint = document.getElementById("portal-webapp-hint");

  const showAuthError = (message) => {
    if (!errorBox) return;
    errorBox.textContent = message;
    errorBox.hidden = false;
  };

  const telegram = window.Telegram && window.Telegram.WebApp;
  const initData =
    telegram && typeof telegram.initData === "string"
      ? telegram.initData.trim()
      : "";
  if (telegram) {
    try {
      telegram.ready();
      telegram.expand();
    } catch (error) {
      /* Older Telegram clients may not expose these helpers. */
    }
  }
  if (
    !initData &&
    telegram &&
    telegram.platform &&
    telegram.platform !== "unknown" &&
    webappHint
  ) {
    webappHint.textContent =
      "已检测到 Telegram 环境，但没有收到小程序登录数据。" +
      "请从机器人菜单按钮或小程序入口打开，而不是聊天里的普通链接。";
    webappHint.hidden = false;
  }

  const loginWithWebApp = async () => {
    if (!webappBox || !loginButton) return;
    webappBox.hidden = false;
    loginButton.hidden = true;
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
        window.location.replace("/portal");
        return;
      }
      const code = payload?.error?.code || "";
      showAuthError(
        MESSAGES[code] ||
          payload?.error?.message ||
          "Telegram 自动登录失败，请点击下方按钮重试。"
      );
    } catch (error) {
      showAuthError("网络异常，Telegram 自动登录失败，请点击下方按钮重试。");
    }
    webappBox.hidden = true;
    loginButton.hidden = false;
  };

  const checkStatus = async () => {
    try {
      const response = await fetch("/portal/api/auth/status", {
        credentials: "same-origin",
        headers: { Accept: "application/json" },
      });
      const payload = await response.json();
      if (!response.ok || payload?.ok !== true) return;
      const data = payload.data || {};
      if (data.authenticated) {
        window.location.replace("/portal");
        return;
      }
      if (data.telegram_configured === false && configBox) {
        configBox.textContent =
          "Telegram 登录尚未启用，请联系管理员配置登录机器人。";
        configBox.hidden = false;
      }
    } catch (error) {
      /* The login page still works if the status probe fails. */
    }
  };
  if (initData) {
    void loginWithWebApp();
  } else {
    void checkStatus();
  }
})();
