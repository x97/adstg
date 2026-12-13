"use strict";

// Reload an open page or Telegram Mini App when the server's frontend
// version changes.  The server injects <meta name="app-version"> and serves
// /version with a hash of the landing/portal static files.
(() => {
  const ALREADY_RELOADED_KEY = "adstg:version-reload";
  const meta = document.querySelector('meta[name="app-version"]');
  let baseline = meta ? String(meta.content || "").trim() : "";
  let checking = false;
  let reloading = false;

  function readReloaded() {
    try {
      return window.sessionStorage.getItem(ALREADY_RELOADED_KEY) || "";
    } catch (error) {
      return "";
    }
  }

  function rememberReload(version) {
    try {
      window.sessionStorage.setItem(ALREADY_RELOADED_KEY, version);
    } catch (error) {
      /* Private browsing may disable sessionStorage. */
    }
  }

  function reload(version) {
    if (reloading || readReloaded() === version) return;
    reloading = true;
    rememberReload(version);
    try {
      const url = new URL(window.location.href);
      // Keep the Telegram WebApp hash (initData) and all other parameters.
      url.searchParams.set("_v", version);
      window.location.replace(url.toString());
    } catch (error) {
      window.location.reload();
    }
  }

  async function check(force) {
    if (checking) return;
    if (!force && document.visibilityState === "hidden") return;
    checking = true;
    try {
      const response = await fetch("/version", {
        cache: "no-store",
        credentials: "same-origin",
        headers: { Accept: "application/json" },
      });
      if (!response.ok) return;
      const payload = await response.json();
      const version = String(payload && payload.version ? payload.version : "");
      if (!version) return;
      if (!baseline) {
        // Pages served before versioning started have no meta tag; adopt
        // the current version and watch for the next change.
        baseline = version;
        return;
      }
      if (version !== baseline) reload(version);
    } catch (error) {
      /* Offline, or the server is restarting; retry on the next event. */
    } finally {
      checking = false;
    }
  }

  function checkWhenVisible() {
    if (document.visibilityState === "visible") void check(true);
  }

  document.addEventListener("visibilitychange", checkWhenVisible);
  window.addEventListener("focus", checkWhenVisible);
  window.addEventListener("pageshow", (event) => {
    if (event.persisted) void check(true);
  });

  const telegram = window.Telegram && window.Telegram.WebApp;
  if (telegram && typeof telegram.onEvent === "function") {
    try {
      telegram.onEvent("activated", () => void check(true));
    } catch (error) {
      /* Older Telegram clients may not expose event handlers. */
    }
  }

  window.setInterval(() => {
    if (document.visibilityState === "visible") void check(false);
  }, 60000);

  void check(true);
})();
