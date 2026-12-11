"use strict";

(() => {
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
  void checkStatus();
})();
