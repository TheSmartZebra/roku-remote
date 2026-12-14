/* Roku Remote web UI. Talks to the local bridge (roku-bridge), which talks to the TV. */
(() => {
  "use strict";
  const $ = (s, el = document) => el.querySelector(s);
  const $$ = (s, el = document) => [...el.querySelectorAll(s)];

  // ---------------------------------------------------------------- bridge
  const servedByBridge = location.protocol === "http:" && /^(127\.0\.0\.1|localhost|\[::1\])$/.test(location.hostname);
  const DEFAULT_BRIDGE = "http://127.0.0.1:8061";
  let bridge = servedByBridge ? location.origin : (localStorage.getItem("bridge") || DEFAULT_BRIDGE);

  async function api(path, body, { timeout = 15000, method } = {}) {
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), timeout);
    try {
      const res = await fetch(bridge + "/api/" + path, {
        method: method || (body === undefined ? "GET" : "POST"),
        headers: body === undefined ? { "X-Roku-Remote": "1" } : { "X-Roku-Remote": "1", "Content-Type": "application/json" },
        body: body === undefined ? undefined : JSON.stringify(body),
        signal: ctl.signal,
        cache: "no-store",
      });
      const ct = res.headers.get("content-type") || "";
      const data = ct.includes("json") ? await res.json() : await res.blob();
      if (!res.ok) {
        const err = new Error((data && data.error) || `Bridge error ${res.status}`);
        err.status = res.status; err.unreachable = !!(data && data.unreachable);
        throw err;
      }
      setConn("ok");
      return data;
    } catch (e) {
      if (e.name === "AbortError") e.message = "The bridge took too long to answer.";
      if (e instanceof TypeError || (e.name === "AbortError" && !e.status)) {
        e.bridgeDown = e instanceof TypeError;
        if (e.bridgeDown) setConn("down");
      } else if (e.unreachable) {
        setConn("tv");
      }
      throw e;
    } finally {
      clearTimeout(timer);
    }
  }

  // ------------------------------------------------------------- feedback
  let toastTimer;
  function toast(msg, isError = false) {
    const t = $("#toast");
    t.textContent = msg;
    t.classList.toggle("error", isError);
    t.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => t.classList.remove("show"), isError ? 5200 : 2400);
  }
  function fail(e) {
    if (e && e.bridgeDown) {
      toast("Can't reach the bridge on your PC. Is it running, and did you allow local network access? See Connection.", true);
      return;
    }
    toast((e && e.message) || String(e), true);
  }
  const buzz = () => navigator.vibrate && navigator.vibrate(8);
  function flash(el) { if (!el) return; el.classList.remove("flash"); void el.offsetWidth; el.classList.add("flash"); }

  let connState = "unknown";
  function setConn(state) {
    if (state === connState) return;
    connState = state;
    const dot = $("#connDot");
    dot.className = "dot " + ({ ok: "ok", tv: "warn", down: "bad" }[state] || "");
    if (state === "down") {
      $("#deviceName").textContent = "Bridge offline";
      $("#deviceSub").textContent = "Tap to set up";
      $("#setupBox").hidden = false;
    } else if (state === "tv") {
      $("#deviceName").textContent = "TV not answering";
      $("#deviceSub").textContent = "Off, asleep, or new IP";
    }
    if (state === "ok") $("#setupBox").hidden = servedByBridge;
  }

  // ------------------------------------------------------------ key queue
  // Presses go out strictly in order, so fast D-pad taps don't arrive shuffled.
  let chain = Promise.resolve();
  function press(keys, repeat = 1) {
    buzz();
    const job = chain.then(() => api("key", { keys, repeat }).then((r) => {
      if (r && r.volume !== undefined && /Volume/.test(String(keys))) showVolume(r.volume);
      return r;
    }));
    chain = job.catch(() => {});
    return job.catch(fail);
  }

  // Tap = one press; hold = repeat (for arrows and volume).
  function bindRepeat(el, fire) {
    let t1, t2, fired = false;
    const stop = () => { clearTimeout(t1); clearInterval(t2); };
    el.addEventListener("pointerdown", (ev) => {
      if (ev.button !== 0) return;
      fired = true; fire(); stop();
      t1 = setTimeout(() => { t2 = setInterval(fire, 160); }, 420);
    });
    ["pointerup", "pointerleave", "pointercancel", "blur"].forEach((n) => el.addEventListener(n, stop));
    el.addEventListener("click", (ev) => { if (!fired || ev.detail === 0) fire(); fired = false; });
    el.addEventListener("contextmenu", (e) => e.preventDefault());
  }

  // Tap = keypress; hold = keydown ... keyup (scrubbing with Rev/Fwd).
  function bindHold(el, key) {
    let timer, held = false, down = false;
    el.addEventListener("pointerdown", (ev) => {
      if (ev.button !== 0) return;
      down = true; held = false;
      timer = setTimeout(() => { held = true; buzz(); chain = chain.then(() => api("keydown", { key })).catch(fail); }, 380);
    });
    const end = () => {
      if (!down) return;
      down = false; clearTimeout(timer);
      if (held) chain = chain.then(() => api("keyup", { key })).catch(fail);
      else press(key);
    };
    el.addEventListener("pointerup", end);
    el.addEventListener("pointerleave", () => { if (held) end(); else { down = false; clearTimeout(timer); } });
    el.addEventListener("pointercancel", end);
    el.addEventListener("click", (ev) => { if (ev.detail === 0) press(key); });
    el.addEventListener("contextmenu", (e) => e.preventDefault());
  }

  $$("[data-key]").forEach((el) => {
    const key = el.dataset.key;
    if (el.hasAttribute("data-repeat")) bindRepeat(el, () => press(key));
    else el.addEventListener("click", () => { press(key); flash(el); });
  });
  $$("[data-hold]").forEach((el) => bindHold(el, el.dataset.hold));

  // --------------------------------------------------------------- status
  let status = null, statusAt = 0, polling = null, lastAppId = null;

  async function refreshStatus() {
    try {
      const s = await api("status", undefined, { timeout: 8000 });
      status = s; statusAt = performance.now();
      renderStatus();
    } catch (e) {
      status = null;
      renderStatus();
    }
  }

  function fmt(ms) {
    if (ms == null || isNaN(ms)) return "–:––";
    let s = Math.max(0, Math.round(ms / 1000));
    const h = Math.floor(s / 3600); s -= h * 3600;
    const m = Math.floor(s / 60); s -= m * 60;
    return h ? `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}` : `${m}:${String(s).padStart(2, "0")}`;
  }

  function livePosition() {
    const p = status && status.player;
    if (!p || p.position_ms == null) return null;
    if (p.state !== "play") return p.position_ms;
    return p.position_ms + (performance.now() - statusAt);
  }

  function renderStatus() {
    const s = status;
    if (!s) {
      $("#nowState").textContent = connState === "down" ? "Bridge offline" : "Not connected";
      $("#nowState").classList.remove("playing");
      return;
    }
    const d = s.device || {};
    $("#deviceName").textContent = d.name || d.model || "Roku";
    const power = d.power_mode === "PowerOn" ? "On" : d.power_mode ? "Standby" : "";
    $("#deviceSub").textContent = [d.model, power].filter(Boolean).join(" · ");
    $("#connDot").className = "dot " + (d.power_mode === "PowerOn" ? "ok" : "warn");
    if (!$("#tvHost").value && s.host) $("#tvHost").placeholder = s.host.replace(/^https?:\/\//, "").replace(/:8060$/, "");

    const app = s.active_app || {};
    const p = s.player || {};
    const onHome = !app.id || app.type === "home";
    const appName = onHome ? "Home screen" : app.name;
    $("#nowApp").textContent = d.power_mode && d.power_mode !== "PowerOn" ? "TV is off" : appName;
    const stateText = { play: "Playing", pause: "Paused", buffer: "Loading", close: onHome ? "Idle" : "Open", stop: "Stopped" }[p.state] || "Idle";
    $("#nowState").textContent = stateText;
    $("#nowState").classList.toggle("playing", p.state === "play");
    // These are <svg> elements, which have no .hidden property: use the attribute.
    $("#playIcon").toggleAttribute("hidden", p.state === "play");
    $("#pauseIcon").toggleAttribute("hidden", p.state !== "play");
    $("#exitBtn").hidden = onHome;
    $("#progress").classList.toggle("disabled", !p.duration_ms);

    if (app.id !== lastAppId) {
      lastAppId = app.id;
      const img = $("#nowIcon");
      if (!onHome && app.id) {
        iconUrl(app.id).then((u) => { if (u) { img.src = u; img.hidden = false; $("#nowIconPh").hidden = true; } });
      } else { img.hidden = true; $("#nowIconPh").hidden = false; }
      $$(".app").forEach((el) => el.classList.toggle("active", el.dataset.id === app.id));
    }
    if (s.volume !== undefined) showVolume(s.volume);
  }

  function tick() {
    const p = status && status.player;
    const pos = livePosition();
    const dur = p && p.duration_ms;
    $("#posTime").textContent = fmt(pos);
    $("#durTime").textContent = fmt(dur);
    $("#progressFill").style.width = dur && pos != null ? Math.min(100, (pos / dur) * 100) + "%" : "0%";
    requestAnimationFrame(tick);
  }

  function startPolling() {
    clearInterval(polling);
    refreshStatus();
    polling = setInterval(() => { if (!document.hidden) refreshStatus(); }, 2500);
  }
  document.addEventListener("visibilitychange", () => { if (!document.hidden) refreshStatus(); });

  // -------------------------------------------------------------- playback
  $("#playBtn").addEventListener("click", async () => {
    buzz();
    try {
      const want = status && status.player && status.player.state === "play" ? "pause" : "play";
      await api("playback", { action: status && status.player && status.player.state !== "close" ? want : "toggle" });
      refreshStatus();
    } catch (e) { fail(e); }
  });

  let seeking = false;
  async function seek(body, label) {
    if (seeking) return toast("Still seeking…");
    seeking = true;
    $("#seekHint").textContent = label + "…";
    try {
      const r = await api("seek", body, { timeout: 90000 });
      const off = r.off_by_s ? ` (${r.off_by_s > 0 ? "+" : ""}${r.off_by_s}s)` : "";
      $("#seekHint").textContent = `Now at ${r.now}${off}${r.resumed_from_pause ? " · resumed to skip" : ""}`;
      setTimeout(() => { $("#seekHint").textContent = ""; }, 6000);
      refreshStatus();
    } catch (e) { $("#seekHint").textContent = ""; fail(e); }
    finally { seeking = false; }
  }
  $$("[data-seek]").forEach((b) => b.addEventListener("click", () => {
    buzz();
    const n = Number(b.dataset.seek);
    seek({ seconds: n }, n < 0 ? `Back ${-n}s` : `Ahead ${n}s`);
  }));
  $("#gotoForm").addEventListener("submit", (e) => {
    e.preventDefault();
    const v = $("#gotoInput").value.trim();
    if (v) seek({ to: v }, `Going to ${v}`);
  });
  const prog = $("#progress");
  function progAt(ev) {
    const dur = status && status.player && status.player.duration_ms;
    if (!dur) return null;
    const r = prog.getBoundingClientRect();
    return Math.max(0, Math.min(1, (ev.clientX - r.left) / r.width)) * dur;
  }
  prog.addEventListener("mousemove", (ev) => {
    const t = progAt(ev);
    if (t == null) return;
    const h = $("#progressHover");
    h.textContent = fmt(t);
    h.style.left = ((ev.clientX - prog.getBoundingClientRect().left)) + "px";
  });
  prog.addEventListener("click", (ev) => {
    const t = progAt(ev);
    if (t != null) seek({ to: fmt(t) }, `Going to ${fmt(t)}`);
  });
  $("#exitBtn").addEventListener("click", () => api("exit", {}).then(refreshStatus).catch(fail));

  // ---------------------------------------------------------------- volume
  let knownVolume = null;
  function showVolume(v) {
    knownVolume = typeof v === "number" ? v : null;
    $("#volNum").textContent = knownVolume == null ? "?" : knownVolume;
    const sl = $("#volSlider");
    if (document.activeElement !== sl) sl.value = knownVolume ?? 0;
    sl.classList.toggle("unknown", knownVolume == null);
  }
  bindRepeat($("#volUp"), () => press("VolumeUp"));
  bindRepeat($("#volDown"), () => press("VolumeDown"));
  $("#muteBtn").addEventListener("click", () => { buzz(); api("volume", { mute: true }).then(() => toast("Mute toggled")).catch(fail); });
  const slider = $("#volSlider");
  slider.addEventListener("input", () => { $("#volNum").textContent = slider.value; });
  slider.addEventListener("change", async () => {
    const level = Number(slider.value);
    if (knownVolume == null && !confirm(`The remote doesn't know the TV's volume yet, so it will drop to 0 and count up to ${level} (silent for a moment). Tip: "TV shows…" avoids that. Continue?`)) {
      showVolume(knownVolume); return;
    }
    try {
      slider.disabled = true;
      const r = await api("volume", { set: level }, { timeout: 60000 });
      showVolume(r.volume);
    } catch (e) { fail(e); showVolume(knownVolume); }
    finally { slider.disabled = false; }
  });
  $("#calibBtn").addEventListener("click", async () => {
    const v = prompt("What volume number does the TV show right now? (0–100, blank to forget)", knownVolume ?? "");
    if (v === null) return;
    try {
      const r = await api("volume", { calibrate: v.trim() === "" ? -1 : Number(v) });
      showVolume(r.volume);
      toast(r.volume == null ? "Forgot the volume level" : `Volume set to ${r.volume} (nothing pressed)`);
    } catch (e) { fail(e); }
  });

  // ----------------------------------------------------------------- power
  $("#powerBtn").addEventListener("click", () => {
    buzz();
    const on = status && status.device && status.device.power_mode === "PowerOn";
    api("power", { state: on ? "off" : "on" }, { timeout: 20000 }).then((r) => { toast(r.note || (on ? "Turning off" : "Turning on")); refreshStatus(); }).catch(fail);
  });
  $$("[data-power]").forEach((b) => b.addEventListener("click", () => {
    buzz();
    api("power", { state: b.dataset.power }, { timeout: 20000 }).then((r) => { toast(r.note || `Turned ${b.dataset.power}`); refreshStatus(); }).catch(fail);
  }));

  // ------------------------------------------------------------------ apps
  const iconCache = new Map();
  function iconUrl(id) {
    if (!iconCache.has(id)) {
      iconCache.set(id, api("icon/" + encodeURIComponent(id), undefined, { timeout: 10000 })
        .then((blob) => (blob instanceof Blob && blob.size ? URL.createObjectURL(blob) : null))
        .catch(() => null));
    }
    return iconCache.get(id);
  }
  async function loadApps() {
    const box = $("#apps");
    try {
      // Inputs (tvin) have their own card, so only real apps go in the grid.
      const apps = (await api("apps")).filter((a) => a.type === "appl" || a.type === "");
      if (!apps.length) { box.innerHTML = '<div class="empty">No apps found.</div>'; return; }
      box.innerHTML = "";
      const sel = $("#deepApp");
      sel.innerHTML = "";
      for (const a of apps) {
        const b = document.createElement("button");
        b.className = "app"; b.dataset.id = a.id; b.title = `Open ${a.name}`;
        const ph = document.createElement("div");
        ph.className = "ph"; ph.textContent = a.name.slice(0, 1);
        const label = document.createElement("span");
        label.textContent = a.name;
        b.append(ph, label);
        b.addEventListener("click", () => launch(a));
        box.append(b);
        iconUrl(a.id).then((u) => { if (u) { const img = new Image(); img.alt = ""; img.src = u; ph.replaceWith(img); } });
        const o = document.createElement("option");
        o.value = a.id; o.textContent = a.name; sel.append(o);
        if (status && status.active_app && status.active_app.id === a.id) b.classList.add("active");
      }
    } catch (e) {
      box.innerHTML = '<div class="empty">Apps appear once the TV is connected.</div>';
    }
  }
  async function launch(a, contentId, mediaType) {
    buzz();
    toast(`Opening ${a.name}…`);
    try {
      const r = await api("launch", { app: a.id, contentId, mediaType }, { timeout: 30000 });
      toast(r.opened === false ? `${a.name} didn't open. The TV may be busy.` : `Opened ${a.name}`, r.opened === false);
      refreshStatus();
    } catch (e) { fail(e); }
  }
  $("#refreshApps").addEventListener("click", () => { iconCache.clear(); loadApps(); });
  $("#deepForm").addEventListener("submit", (e) => {
    e.preventDefault();
    const sel = $("#deepApp");
    const id = $("#deepId").value.trim();
    if (!sel.value || !id) return toast("Pick an app and enter a content ID", true);
    launch({ id: sel.value, name: sel.selectedOptions[0].textContent }, id, $("#deepType").value);
  });

  // ---------------------------------------------------------------- inputs
  $$("[data-input]").forEach((b) => b.addEventListener("click", () => {
    buzz();
    api("input", { source: b.dataset.input }).then(() => toast(`Switched to ${b.textContent}`)).catch(fail);
  }));
  $("#tuneForm").addEventListener("submit", (e) => {
    e.preventDefault();
    const ch = $("#tuneInput").value.trim();
    if (ch) api("tune", { channel: ch }).then(() => toast(`Tuned to ${ch}`)).catch(fail);
  });

  // ---------------------------------------------------------------- typing
  const typeInput = $("#typeInput");
  let liveSent = "";
  $("#typeForm").addEventListener("submit", (e) => {
    e.preventDefault();
    if ($("#liveType").checked) { press("Enter"); typeInput.value = ""; liveSent = ""; return; }
    const text = typeInput.value;
    if (!text) return;
    chain = chain.then(() => api("type", { text }, { timeout: 60000 }))
      .then(() => { toast(`Typed "${text}"`); typeInput.value = ""; })
      .catch(fail);
  });
  typeInput.addEventListener("input", () => {
    if (!$("#liveType").checked) return;
    const now = typeInput.value;
    let i = 0;
    while (i < now.length && i < liveSent.length && now[i] === liveSent[i]) i++;
    const dels = liveSent.length - i, add = now.slice(i);
    liveSent = now;
    if (dels > 0) press("Backspace", dels);
    if (add) chain = chain.then(() => api("type", { text: add })).catch(fail);
  });
  $("#liveType").addEventListener("change", () => { liveSent = typeInput.value = ""; typeInput.focus(); });

  // ------------------------------------------------------------- settings
  const sheet = $("#sheet"), backdrop = $("#sheetBackdrop");
  function openSheet() { sheet.hidden = backdrop.hidden = false; $("#bridgeUrl").value = bridge; }
  function closeSheet() { sheet.hidden = backdrop.hidden = true; }
  $("#settingsBtn").addEventListener("click", openSheet);
  $("#deviceChip").addEventListener("click", openSheet);
  $("#sheetClose").addEventListener("click", closeSheet);
  backdrop.addEventListener("click", closeSheet);
  $("#bridgeUrl").disabled = servedByBridge;
  $("#retryBtn").addEventListener("click", async () => {
    if (!servedByBridge) {
      const v = $("#bridgeUrl").value.trim().replace(/\/+$/, "") || DEFAULT_BRIDGE;
      bridge = v; localStorage.setItem("bridge", v);
    }
    connState = "unknown";
    try { await api("ping"); toast("Bridge connected"); boot(); } catch (e) { fail(e); }
  });
  $("#setTvBtn").addEventListener("click", async () => {
    const host = $("#tvHost").value.trim();
    if (!host) return;
    try { const r = await api("device", { host }, { timeout: 10000 }); toast(`Connected to ${r.name || r.model || host}`); boot(); }
    catch (e) { fail(e); }
  });
  $("#discoverBtn").addEventListener("click", async () => {
    const box = $("#found"), btn = $("#discoverBtn");
    btn.classList.add("busy"); btn.textContent = "Searching…"; box.innerHTML = "";
    try {
      const list = await api("discover", undefined, { timeout: 30000 });
      if (!list.length) box.innerHTML = '<p class="hint">No Rokus answered. Make sure the PC and TV are on the same network.</p>';
      for (const d of list) {
        const b = document.createElement("button");
        b.innerHTML = `<strong></strong><small></small>`;
        b.querySelector("strong").textContent = d.name || d.model || "Roku";
        b.querySelector("small").textContent = [d.host, d.model, d.error].filter(Boolean).join(" · ");
        b.addEventListener("click", () => { $("#tvHost").value = d.host; $("#setTvBtn").click(); });
        box.append(b);
      }
    } catch (e) { fail(e); }
    finally { btn.classList.remove("busy"); btn.textContent = "Find TVs on the network"; }
  });

  // -------------------------------------------------------------- keyboard
  const KEYMAP = {
    ArrowUp: "Up", ArrowDown: "Down", ArrowLeft: "Left", ArrowRight: "Right", Enter: "Select",
    Escape: "Back", Backspace: "Back", h: "Home", i: "Info", r: "InstantReplay", m: "VolumeMute",
    "+": "VolumeUp", "=": "VolumeUp", "-": "VolumeDown", _: "VolumeDown",
  };
  document.addEventListener("keydown", (e) => {
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    const tag = (e.target.tagName || "").toLowerCase();
    if (tag === "input" || tag === "select" || tag === "textarea") {
      if (e.key === "Escape") e.target.blur();
      return;
    }
    if (!sheet.hidden) { if (e.key === "Escape") closeSheet(); return; }
    if (e.key === " ") { e.preventDefault(); $("#playBtn").click(); return; }
    if (e.key === "[") { seek({ seconds: e.shiftKey ? -30 : -10 }, "Back"); return; }
    if (e.key === "]") { seek({ seconds: e.shiftKey ? 30 : 10 }, "Ahead"); return; }
    if (e.key === "{") { seek({ seconds: -30 }, "Back 30s"); return; }
    if (e.key === "}") { seek({ seconds: 30 }, "Ahead 30s"); return; }
    if (e.key === "/") { e.preventDefault(); typeInput.focus(); return; }
    if (e.key === "p") { $("#powerBtn").click(); return; }
    const k = KEYMAP[e.key] || KEYMAP[e.key.toLowerCase()];
    if (k) {
      e.preventDefault();
      press(k);
      const btn = $(`[data-key="${k}"]`);
      if (btn) flash(btn);
    }
  });

  // ------------------------------------------------------------------ boot
  async function boot() {
    try {
      await api("ping", undefined, { timeout: 4000 });
      $("#setupBox").hidden = servedByBridge;
    } catch (e) {
      if (e.bridgeDown) { renderStatus(); openSheet(); }
    }
    startPolling();
    loadApps();
  }
  if ("serviceWorker" in navigator && location.protocol === "https:") {
    navigator.serviceWorker.register("sw.js").catch(() => {});
  }
  requestAnimationFrame(tick);
  boot();
})();
