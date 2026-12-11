(() => {
  const ERROR_MESSAGES = {
    TELEGRAM_LOGIN_NOT_CONFIGURED: "尚未配置 Telegram 登录机器人",
    TELEGRAM_LOGIN_INVALID: "Telegram 登录校验失败，请重试",
    TELEGRAM_LOGIN_EXPIRED: "Telegram 登录已过期，请重试",
    TELEGRAM_LOGIN_FORBIDDEN: "该 Telegram 用户未被允许登录",
    TELEGRAM_LOGIN_TOKEN_INVALID: "Telegram 登录机器人 Token 无效",
    INVALID_REQUEST: "Telegram 返回的数据不完整，请重试",
    PASSWORD_LOGIN_DISABLED: "密码登录已关闭",
  };

  const params = new URLSearchParams(window.location.search);
  const errorCode = params.get("telegram_error");
  const errorBox = document.getElementById("auth-error");
  if (errorCode && errorBox) {
    errorBox.textContent =
      ERROR_MESSAGES[errorCode] || "Telegram 登录失败，请重试";
    errorBox.hidden = false;
  }

  const form = document.getElementById("passwd-form");
  if (!form) return;

  const input = document.getElementById("passwd-password");
  const result = document.getElementById("passwd-result");
  const button = form.querySelector('button[type="submit"]');

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!input || !button) return;
    const label = button.textContent;
    button.disabled = true;
    button.textContent = "登录中…";
    if (result) result.hidden = true;
    try {
      const response = await fetch("/api/auth/login", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ password: input.value }),
      });
      let payload = null;
      try {
        payload = await response.json();
      } catch (error) {
        payload = null;
      }
      if (!response.ok || payload?.ok !== true) {
        throw new Error(
          payload?.error?.message || `登录失败（HTTP ${response.status}）`
        );
      }
      window.location.replace("/tgadmin");
    } catch (error) {
      if (result) {
        result.textContent = error.message;
        result.hidden = false;
      }
      button.disabled = false;
      button.textContent = label;
      input.focus();
      input.select();
    }
  });
})();
