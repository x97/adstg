"use strict";

(() => {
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
