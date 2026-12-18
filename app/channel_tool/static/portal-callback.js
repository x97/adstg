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

  const fail = (code) => {
    window.location.replace(
      "/portal/login?telegram_error=" +
        encodeURIComponent(code || "TELEGRAM_LOGIN_INVALID")
    );
  };

  const decode = (encoded) => {
    let value = encoded.replace(/-/g, "+").replace(/_/g, "/");
    while (value.length % 4) value += "=";
    const bytes = Uint8Array.from(atob(value), (char) => char.charCodeAt(0));
    return JSON.parse(new TextDecoder().decode(bytes));
  };

  const run = async () => {
    const fragment = new URLSearchParams(window.location.hash.slice(1));
    const encoded = fragment.get("tgAuthResult");
    if (!encoded) {
      const query = new URLSearchParams(window.location.search);
      if (query.get("hash")) {
        window.location.replace(
          "/portal/api/auth/telegram/callback?" + query.toString()
        );
        return;
      }
      fail("TELEGRAM_LOGIN_INVALID");
      return;
    }

    let payload;
    try {
      payload = decode(encoded);
    } catch (error) {
      fail("TELEGRAM_LOGIN_INVALID");
      return;
    }
    if (!payload || typeof payload !== "object" || Array.isArray(payload)) {
      fail("TELEGRAM_LOGIN_INVALID");
      return;
    }

    try {
      const response = await fetch("/portal/api/auth/telegram/complete?" + new URLSearchParams({
        state: new URLSearchParams(location.search).get("state") || "",
      }), {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ data: payload }),
      });
      if (!response.ok) {
        const body = await response.json().catch(() => null);
        fail(body?.error?.code);
        return;
      }
      window.location.replace("/portal");
    } catch (error) {
      fail("TELEGRAM_LOGIN_INVALID");
    }
  };

  void run();
})();
