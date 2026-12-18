(() => {
  const fail = (code) => {
    location.replace(
      "/tgadmin/login?telegram_error=" +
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
    const fragment = new URLSearchParams(location.hash.slice(1));
    const encoded = fragment.get("tgAuthResult");
    if (!encoded) {
      const query = new URLSearchParams(location.search);
      if (query.get("hash")) {
        location.replace("/api/auth/telegram/callback?" + query.toString());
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
      const response = await fetch("/api/auth/telegram/complete?" + new URLSearchParams({
        state: new URLSearchParams(location.search).get("state") || "",
      }), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ data: payload }),
      });
      if (!response.ok) {
        const body = await response.json().catch(() => null);
        fail(body?.error?.code);
        return;
      }
      location.replace("/tgadmin");
    } catch (error) {
      fail("TELEGRAM_LOGIN_INVALID");
    }
  };

  void run();
})();
