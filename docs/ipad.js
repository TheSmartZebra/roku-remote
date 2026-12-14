/* Loader for the "iPad link" (a data: URL). Safari won't let an https:// page talk to
 * http:// devices on the home network, but a page opened from a data: link has no https
 * origin, so it can. This builds the remote inside that page from the files on GitHub. */
(async () => {
  const base = document.baseURI;
  try {
    const html = await (await fetch(base + "index.html", { cache: "no-store" })).text();
    const doc = new DOMParser().parseFromString(html, "text/html");
    doc.querySelectorAll("script").forEach((s) => s.remove());
    const css = document.createElement("link");
    css.rel = "stylesheet"; css.href = base + "style.css";
    await new Promise((r) => { css.onload = css.onerror = r; document.head.append(css); });
    for (const m of doc.head.querySelectorAll('meta[name="theme-color"], meta[name="color-scheme"]')) document.head.append(m);
    document.body.innerHTML = doc.body.innerHTML;
    document.body.className = doc.body.className;
    const s = document.createElement("script");
    s.src = base + "app.js";
    document.body.append(s);
  } catch (e) {
    document.body.innerHTML = '<p style="font:16px system-ui;color:#ddd;padding:24px">Couldn\'t load the remote. Check your internet connection and reload.</p>';
  }
})();
