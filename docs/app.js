/* Roku Remote web UI.
 *
 * Two ways to reach the TV:
 *  - Direct: the page sends ECP commands straight to http://<tv>:8060. Browsers allow this from
 *    an HTTPS page only with Local Network Access (Chrome/Edge/Brave) and the user's permission,
 *    and the TV sends no CORS headers, so replies can't be read: commands work, status doesn't.
 *  - Bridge: a small program on the PC (roku-bridge) relays commands and reads replies.
 */
(() => {
  "use strict";
  const $ = (s, el = document) => el.querySelector(s);
  const $$ = (s, el = document) => [...el.querySelectorAll(s)];
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const params = new URLSearchParams(location.search);

  // ------------------------------------------------------------- settings
  const servedByBridge = location.protocol === "http:" && /^(127\.0\.0\.1|localhost|\[::1\])$/.test(location.hostname)
    && location.port !== "" && !params.has("mode");
  const DEFAULT_BRIDGE = "http://127.0.0.1:8061";
  const ls = {
    get: (k, d = null) => { try { const v = localStorage.getItem(k); return v === null ? d : v; } catch { return d; } },
    set: (k, v) => { try { v === null ? localStorage.removeItem(k) : localStorage.setItem(k, v); } catch {} },
  };
  let mode = params.get("mode") || (servedByBridge ? "bridge" : ls.get("mode", "direct"));
  let bridge = servedByBridge ? location.origin : ls.get("bridge", DEFAULT_BRIDGE);
  // Opened from the "iPad link" (a data: URL): no https origin, no storage, TV baked into the link.
  const linkMode = location.protocol === "data:";
  let tvIp = params.get("tv") || (linkMode && window.ROKU_TV) || ls.get("tvIp", "");

  // Common Roku app IDs, for direct mode (which can't read the installed list).
  const COMMON_APPS = [
    ["12", "Netflix", "#b8262b"], ["837", "YouTube", "#c4302b"], ["13", "Prime Video", "#1f6f9e"],
    ["291097", "Disney+", "#1c3f8f"], ["2285", "Hulu", "#2a9d5a"], ["593099", "Peacock", "#3b3b3b"],
    ["61322", "Max", "#2f3ea8"], ["31440", "Paramount+", "#1c4fb8"], ["551012", "Apple TV", "#333"],
    ["151908", "The Roku Channel", "#5a2d91"], ["41468", "Tubi", "#d04b16"], ["74519", "Pluto TV", "#3a3a3a"],
    ["195316", "YouTube TV", "#b52a26"], ["46041", "Sling TV", "#1f6dba"], ["22297", "Spotify", "#1a9e4b"],
    ["13535", "Plex", "#b8860b"], ["34376", "ESPN", "#a3181d"], ["2595", "Crunchyroll", "#d96a1c"],
  ];
  const customApps = () => { try { return JSON.parse(ls.get("customApps", "[]")); } catch { return []; } };

  // ---------------------------------------------------------- feedback
  let toastTimer;
  function toast(msg, isError = false) {
    const t = $("#toast");
    t.textContent = msg;
    t.classList.toggle("error", isError);
    t.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => t.classList.remove("show"), isError ? 5600 : 2400);
  }
  function fail(e) {
    if (e && e.code === "notv") { toast("Set your TV's address first (Connection).", true); openSheet(); return; }
    if (e && e.code === "unreachable") {
      toast(mode === "direct"
        ? (linkMode
          ? "Couldn't reach the TV. Check its address, that you're on the TV's Wi-Fi, and Settings → Apps → Safari → Local Network is on."
          : "Couldn't reach the TV. Check its address, that this browser may access your local network, and that you're on the TV's Wi-Fi.")
        : "Can't reach the bridge on your PC. Is it running, and did you allow local network access?", true);
      return;
    }
    toast((e && e.message) || String(e), true);
  }
  const buzz = () => navigator.vibrate && navigator.vibrate(8);
  function flash(el) { if (!el) return; el.classList.remove("flash"); void el.offsetWidth; el.classList.add("flash"); }
  const err = (code, message) => Object.assign(new Error(message || code), { code });

  function setConn(state, name, sub) {
    $("#connDot").className = "dot " + ({ ok: "ok", warn: "warn", bad: "bad" }[state] || "");
    if (name !== undefined) $("#deviceName").textContent = name;
    if (sub !== undefined) $("#deviceSub").textContent = sub;
  }

  // ===================================================== bridge backend
  async function api(path, body, { timeout = 15000 } = {}) {
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), timeout);
    try {
      let res;
      try {
        res = await fetch(bridge + "/api/" + path, {
          method: body === undefined ? "GET" : "POST",
          headers: body === undefined ? { "X-Roku-Remote": "1" } : { "X-Roku-Remote": "1", "Content-Type": "application/json" },
          body: body === undefined ? undefined : JSON.stringify(body),
          signal: ctl.signal, cache: "no-store",
        });
      } catch (e) {
        throw err("unreachable", e.name === "AbortError" ? "The bridge took too long to answer." : "Can't reach the bridge.");
      }
      const ct = res.headers.get("content-type") || "";
      const data = ct.includes("json") ? await res.json() : await res.blob();
      if (!res.ok) throw Object.assign(new Error((data && data.error) || `Bridge error ${res.status}`), { status: res.status });
      return data;
    } finally { clearTimeout(timer); }
  }

  const Bridge = {
    name: "bridge",
    readable: true,
    ping: () => api("ping", undefined, { timeout: 4000 }),
    status: () => api("status", undefined, { timeout: 8000 }),
    apps: () => api("apps"),
    icon: (id) => api("icon/" + encodeURIComponent(id), undefined, { timeout: 10000 })
      .then((b) => (b instanceof Blob && b.size ? URL.createObjectURL(b) : null)).catch(() => null),
    key: (keys, repeat = 1) => api("key", { keys, repeat }),
    keydown: (key) => api("keydown", { key }),
    keyup: (key) => api("keyup", { key }),
    type: (text) => api("type", { text }, { timeout: 60000 }),
    launch: (id, contentId, mediaType) => api("launch", { app: id, contentId, mediaType }, { timeout: 30000 }),
    exit: () => api("exit", {}),
    playback: (action) => api("playback", { action }),
    seek: (body) => api("seek", body, { timeout: 90000 }),
    volume: (body) => api("volume", body, { timeout: 60000 }),
    power: (state) => api("power", { state }, { timeout: 20000 }),
    input: (source) => api("input", { source }),
    tune: (channel) => api("tune", { channel }),
    discover: () => api("discover", undefined, { timeout: 30000 }),
    setDevice: (host) => api("device", { host }, { timeout: 10000 }),
  };

  // ===================================================== direct backend
  const isLoopback = (h) => /^(127\.|localhost$|\[?::1\]?$)/.test(h);
  const isPrivate = (h) => /^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|169\.254\.)/.test(h) || /\.local$/i.test(h) || isLoopback(h);

  function normHost(v) {
    let h = String(v || "").trim().replace(/^https?:\/\//i, "").replace(/\/.*$/, "");
    let port = "8060";
    const m = h.match(/^(.*?):(\d+)$/);
    if (m && !h.includes("]")) { h = m[1]; port = m[2]; }
    return h ? { host: h, port } : null;
  }

  function tvBase() {
    const t = normHost(tvIp);
    if (!t) throw err("notv");
    return { url: `http://${t.host}:${t.port}`, space: isLoopback(t.host) ? "loopback" : "local" };
  }

  // A request the TV receives. mode "no-cors" means we can't read the answer, but the
  // promise resolves once the TV has answered and rejects if it couldn't be reached.
  async function ecp(method, path, { timeout = 6000 } = {}) {
    const b = tvBase();
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), timeout);
    try {
      await fetch(b.url + path, {
        method, mode: "no-cors", cache: "no-store", credentials: "omit", referrerPolicy: "no-referrer",
        targetAddressSpace: b.space, signal: ctl.signal,
      });
    } catch (e) {
      throw err("unreachable", e.name === "AbortError" ? "The TV didn't answer in time." : "Couldn't reach the TV.");
    } finally { clearTimeout(timer); }
  }

  // Try to actually read a reply (only works if the TV ever sends CORS headers).
  async function ecpRead(path) {
    const b = tvBase();
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), 4000);
    try {
      const r = await fetch(b.url + path, { mode: "cors", cache: "no-store", credentials: "omit", referrerPolicy: "no-referrer", targetAddressSpace: b.space, signal: ctl.signal });
      if (!r.ok) return null;
      return new DOMParser().parseFromString(await r.text(), "text/xml");
    } catch { return null; } finally { clearTimeout(timer); }
  }

  const enc = (s) => encodeURIComponent(s);
  const keyPath = (k) => (k.startsWith("Lit_") ? "Lit_" + enc(k.slice(4)) : enc(k));
  const ALIASES = { ok: "Select", options: "Info", mute: "VolumeMute", replay: "InstantReplay" };
  const volKey = () => "vol:" + (tvIp || "");
  const volumeLike = (k) => k === "VolumeUp" || k === "VolumeDown";

  const Direct = {
    name: "direct",
    readable: false,   // flipped to true if the TV ever answers a CORS read
    async ping() {
      await ecp("GET", "/", { timeout: 5000 });
      const doc = await ecpRead("/query/device-info");
      Direct.readable = !!doc;
      return { ok: true };
    },
    async status() {
      const out = { host: tvIp, volume: Direct.knownVolume() };
      if (!Direct.readable) { await ecp("GET", "/", { timeout: 5000 }); out.blind = true; return out; }
      const di = await ecpRead("/query/device-info");
      if (!di) { out.blind = true; return out; }
      const t = (doc, tag) => (doc.querySelector(tag)?.textContent || "").trim();
      out.device = { name: t(di, "friendly-device-name"), model: t(di, "friendly-model-name") || t(di, "model-name"), power_mode: t(di, "power-mode") };
      const aa = await ecpRead("/query/active-app");
      const app = aa && aa.querySelector("app");
      if (app) out.active_app = { id: app.getAttribute("id") || "", name: app.textContent.trim(), type: app.getAttribute("type") || "" };
      const mp = await ecpRead("/query/media-player");
      const pl = mp && mp.querySelector("player");
      if (pl) {
        const ms = (tag) => { const m = (mp.querySelector(tag)?.textContent || "").match(/\d+/); return m ? Number(m[0]) : undefined; };
        out.player = { state: pl.getAttribute("state"), position_ms: ms("position"), duration_ms: ms("duration") };
      }
      return out;
    },
    async apps() {
      if (Direct.readable) {
        const doc = await ecpRead("/query/apps");
        if (doc) return [...doc.querySelectorAll("app")].map((a) => ({ id: a.getAttribute("id"), name: a.textContent.trim(), type: a.getAttribute("type") || "" }));
      }
      return [...COMMON_APPS.map(([id, name, color]) => ({ id, name, type: "appl", color })),
        ...customApps().map((a) => ({ ...a, type: "appl", custom: true }))];
    },
    icon: async () => null,  // images from the TV are blocked on a secure page
    async key(keys, repeat = 1) {
      const list = (Array.isArray(keys) ? keys : String(keys).split(/[\s,]+/)).filter(Boolean).map((k) => ALIASES[k.toLowerCase()] || k);
      const sent = [];
      for (let r = 0; r < Math.max(1, Math.min(100, repeat)); r++) {
        for (const k of list) {
          if (sent.length) await sleep(volumeLike(k) ? 60 : 140);
          await ecp("POST", "/keypress/" + keyPath(k));
          sent.push(k);
          Direct.trackVolume(k);
        }
      }
      return { pressed: sent, volume: Direct.knownVolume() };
    },
    keydown: (k) => ecp("POST", "/keydown/" + keyPath(k)),
    keyup: (k) => ecp("POST", "/keyup/" + keyPath(k)),
    async type(text) {
      for (const ch of text) { await ecp("POST", "/keypress/Lit_" + enc(ch)); await sleep(70); }
      return { typed: text.length };
    },
    async launch(id, contentId, mediaType) {
      const q = new URLSearchParams();
      if (contentId) q.set("contentId", contentId);
      if (mediaType) q.set("mediaType", mediaType);
      if (contentId) {
        // Deep-linking into an app that's already open makes the TV answer 503, and we can't
        // see which app is open, so go Home first.
        await ecp("POST", "/keypress/Home");
        await sleep(2500);
      }
      await ecp("POST", `/launch/${enc(id)}${q.toString() ? "?" + q : ""}`);
      return { opened: null };
    },
    async exit() { await ecp("POST", "/keypress/Home"); return {}; },
    async playback(action) {
      if (action === "stop") return ecp("POST", "/keypress/Back");
      return ecp("POST", "/keypress/Play");   // Play toggles; we can't see the state
    },
    async seek({ seconds }) {
      if (seconds == null) throw new Error("Going to an exact time needs the bridge (direct mode can't read the position).");
      const n = Math.max(1, Math.min(30, Math.round(Math.abs(seconds) / 10)));
      const k = seconds < 0 ? "InstantReplay" : "Right";
      for (let i = 0; i < n; i++) { if (i) await sleep(600); await ecp("POST", "/keypress/" + k); }
      return { presses: n, approx: true, now: null };
    },
    knownVolume() { const v = ls.get(volKey()); return v === null ? null : Number(v); },
    setKnown(v) { ls.set(volKey(), v == null ? null : String(Math.max(0, Math.min(100, v)))); },
    trackVolume(k) {
      const v = Direct.knownVolume();
      if (v == null) return;
      if (k === "VolumeUp") Direct.setKnown(v + 1);
      if (k === "VolumeDown") Direct.setKnown(v - 1);
    },
    async volume(body) {
      if ("calibrate" in body) { Direct.setKnown(body.calibrate == null || body.calibrate < 0 ? null : body.calibrate); return { volume: Direct.knownVolume() }; }
      if (body.mute) { await ecp("POST", "/keypress/VolumeMute"); return { volume: Direct.knownVolume() }; }
      if ("set" in body) {
        const target = Math.max(0, Math.min(100, Number(body.set)));
        const known = Direct.knownVolume();
        if (known != null) {
          const d = target - known;
          if (d) await Direct.key(d > 0 ? "VolumeUp" : "VolumeDown", Math.abs(d));
        } else {
          for (let i = 0; i < 100; i++) { await ecp("POST", "/keypress/VolumeDown"); await sleep(30); }
          await sleep(400);
          for (let i = 0; i < target; i++) { await ecp("POST", "/keypress/VolumeUp"); await sleep(100); }
          Direct.setKnown(target);
        }
        return { volume: Direct.knownVolume() };
      }
      return { volume: Direct.knownVolume() };
    },
    async power(state) {
      await ecp("POST", "/keypress/" + ({ on: "PowerOn", off: "PowerOff" }[state] || "Power"));
      return {};
    },
    input: (source) => ecp("POST", "/keypress/" + ({ hdmi1: "InputHDMI1", hdmi2: "InputHDMI2", hdmi3: "InputHDMI3", hdmi4: "InputHDMI4", av1: "InputAV1", tuner: "InputTuner" }[source])),
    tune: (ch) => ecp("POST", "/launch/tvinput.dtv?ch=" + enc(ch)),
  };

  let R = mode === "bridge" ? Bridge : Direct;

  // ------------------------------------------------------------ key queue
  // Presses go out strictly in order, so fast D-pad taps don't arrive shuffled.
  let chain = Promise.resolve();
  function queue(fn) {
    const job = chain.then(fn);
    chain = job.catch(() => {});
    return job;
  }
  function press(keys, repeat = 1) {
    buzz();
    return queue(() => R.key(keys, repeat)).then((r) => {
      if (r && /Volume/.test(String(keys))) showVolume(r.volume);
      return r;
    }).catch(fail);
  }

  // Tap = one press; hold = repeat (arrows, volume).
  function bindRepeat(el, fire) {
    let t1, t2, fired = false;
    const stop = () => { clearTimeout(t1); clearInterval(t2); };
    el.addEventListener("pointerdown", (ev) => {
      if (ev.button !== 0) return;
      fired = true; fire(); stop();
      t1 = setTimeout(() => { t2 = setInterval(fire, 170); }, 420);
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
      timer = setTimeout(() => { held = true; buzz(); queue(() => R.keydown(key)).catch(fail); }, 380);
    });
    const end = () => {
      if (!down) return;
      down = false; clearTimeout(timer);
      if (held) queue(() => R.keyup(key)).catch(fail);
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

  // -------------------------------------------------------------- status
  let status = null, statusAt = 0, polling = null, lastAppId;

  async function refreshStatus() {
    try {
      status = await R.status();
      statusAt = performance.now();
    } catch (e) {
      status = null;
      if (e.code === "notv") setConn("", "No TV set", "Tap to connect");
      else setConn("bad", R === Direct ? "TV not reachable" : "Bridge offline", "Tap to fix");
    }
    renderStatus();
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
    return p.state === "play" ? p.position_ms + (performance.now() - statusAt) : p.position_ms;
  }

  function renderStatus() {
    const s = status;
    const blind = !!(s && s.blind);
    $(".now").classList.toggle("blind", blind || !s);
    $("#blindNote").hidden = !blind;
    if (!s) {
      $("#nowState").textContent = "Not connected";
      $("#nowState").classList.remove("playing");
      $("#nowApp").textContent = "—";
      return;
    }
    if (s.volume !== undefined) showVolume(s.volume);
    if (blind) {
      setConn("ok", "Roku TV", `${normHost(tvIp)?.host || ""} · direct`);
      $("#nowState").textContent = "Connected";
      $("#nowState").classList.remove("playing");
      $("#nowApp").textContent = "Your TV";
      $("#playIcon").toggleAttribute("hidden", false);
      $("#pauseIcon").toggleAttribute("hidden", true);
      $("#exitBtn").hidden = false;
      return;
    }
    const d = s.device || {};
    const power = d.power_mode === "PowerOn" ? "On" : d.power_mode ? "Standby" : "";
    setConn(d.power_mode === "PowerOn" ? "ok" : "warn", d.name || d.model || "Roku",
      [d.model, power, R === Direct ? "direct" : ""].filter(Boolean).join(" · "));
    const app = s.active_app || {};
    const p = s.player || {};
    const onHome = !app.id || app.type === "home";
    $("#nowApp").textContent = d.power_mode && d.power_mode !== "PowerOn" ? "TV is off" : onHome ? "Home screen" : app.name;
    $("#nowState").textContent = { play: "Playing", pause: "Paused", buffer: "Loading", close: onHome ? "Idle" : "Open", stop: "Stopped" }[p.state] || "Idle";
    $("#nowState").classList.toggle("playing", p.state === "play");
    // <svg> elements have no .hidden property, so set the attribute.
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
    // Direct mode only learns "reachable or not", so it checks less often.
    polling = setInterval(() => { if (!document.hidden) refreshStatus(); }, R === Direct && !Direct.readable ? 15000 : 2500);
  }
  document.addEventListener("visibilitychange", () => { if (!document.hidden) refreshStatus(); });

  // ------------------------------------------------------------- playback
  $("#playBtn").addEventListener("click", async () => {
    buzz();
    try {
      const st = status && status.player && status.player.state;
      await queue(() => R.playback(st && st !== "close" ? (st === "play" ? "pause" : "play") : "toggle"));
      if (R.readable) refreshStatus();
    } catch (e) { fail(e); }
  });

  let seeking = false;
  async function seek(body, label) {
    if (seeking) return toast("Still skipping…");
    seeking = true;
    $("#seekHint").textContent = label + "…";
    try {
      const r = await queue(() => R.seek(body));
      if (r.approx) $("#seekHint").textContent = `${label}: pressed ${r.presses}× (about 10 s each)`;
      else {
        const off = r.off_by_s ? ` (${r.off_by_s > 0 ? "+" : ""}${r.off_by_s}s)` : "";
        $("#seekHint").textContent = `Now at ${r.now}${off}${r.resumed_from_pause ? " · resumed to skip" : ""}`;
      }
      setTimeout(() => { $("#seekHint").textContent = ""; }, 6000);
      if (R.readable) refreshStatus();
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
    h.style.left = (ev.clientX - prog.getBoundingClientRect().left) + "px";
  });
  prog.addEventListener("click", (ev) => {
    const t = progAt(ev);
    if (t != null) seek({ to: fmt(t) }, `Going to ${fmt(t)}`);
  });
  $("#exitBtn").addEventListener("click", () => queue(() => R.exit()).then(() => R.readable && refreshStatus()).catch(fail));

  // --------------------------------------------------------------- volume
  let knownVolume = null;
  function showVolume(v) {
    knownVolume = typeof v === "number" && !isNaN(v) ? v : null;
    $("#volNum").textContent = knownVolume == null ? "?" : knownVolume;
    const sl = $("#volSlider");
    if (document.activeElement !== sl) sl.value = knownVolume ?? 0;
    sl.classList.toggle("unknown", knownVolume == null);
  }
  bindRepeat($("#volUp"), () => press("VolumeUp"));
  bindRepeat($("#volDown"), () => press("VolumeDown"));
  $("#muteBtn").addEventListener("click", () => { buzz(); queue(() => R.volume({ mute: true })).then(() => toast("Mute toggled")).catch(fail); });
  const slider = $("#volSlider");
  slider.addEventListener("input", () => { $("#volNum").textContent = slider.value; });
  slider.addEventListener("change", async () => {
    const level = Number(slider.value);
    if (knownVolume == null && !confirm(`The remote doesn't know the TV's volume yet, so it will drop to 0 and count up to ${level} (silent for a moment). Tip: "TV shows…" avoids that. Continue?`)) {
      showVolume(knownVolume); return;
    }
    try {
      slider.disabled = true;
      const r = await queue(() => R.volume({ set: level }));
      showVolume(r.volume);
    } catch (e) { fail(e); showVolume(knownVolume); }
    finally { slider.disabled = false; }
  });
  $("#calibBtn").addEventListener("click", async () => {
    const v = prompt("What volume number does the TV show right now? (0–100, blank to forget)", knownVolume ?? "");
    if (v === null) return;
    const n = v.trim() === "" ? -1 : Number(v);
    if (isNaN(n) || n > 100) { toast("Enter a number from 0 to 100.", true); return; }
    try {
      const r = await R.volume({ calibrate: n });
      showVolume(r.volume);
      toast(r.volume == null ? "Forgot the volume level" : `Volume noted as ${r.volume} (nothing pressed)`);
    } catch (e) { fail(e); }
  });

  // ---------------------------------------------------------------- power
  $("#powerBtn").addEventListener("click", () => {
    buzz();
    const pm = status && status.device && status.device.power_mode;
    const state = pm ? (pm === "PowerOn" ? "off" : "on") : "toggle";
    queue(() => R.power(state)).then((r) => { toast((r && r.note) || ({ on: "Turning on", off: "Turning off", toggle: "Power pressed" }[state])); if (R.readable) refreshStatus(); }).catch(fail);
  });
  $$("[data-power]").forEach((b) => b.addEventListener("click", () => {
    buzz();
    queue(() => R.power(b.dataset.power)).then((r) => { toast((r && r.note) || `Turning ${b.dataset.power}`); if (R.readable) refreshStatus(); }).catch(fail);
  }));

  // ----------------------------------------------------------------- apps
  const iconCache = new Map();
  function iconUrl(id) {
    if (!iconCache.has(id)) iconCache.set(id, R.icon(id));
    return iconCache.get(id);
  }
  async function loadApps() {
    const box = $("#apps");
    try {
      const apps = (await R.apps()).filter((a) => a.type === "appl" || a.type === "");
      if (!apps.length) { box.innerHTML = '<div class="empty">No apps found.</div>'; return; }
      box.innerHTML = "";
      const sel = $("#deepApp");
      sel.innerHTML = "";
      for (const a of apps) {
        const b = document.createElement("button");
        b.className = "app"; b.dataset.id = a.id; b.title = `Open ${a.name}`;
        const ph = document.createElement("div");
        ph.className = "ph"; ph.textContent = a.name.replace(/^The /, "").slice(0, 1);
        if (a.color) ph.style.background = `linear-gradient(135deg, ${a.color}, #15171b 140%)`;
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
      const r = await queue(() => R.launch(a.id, contentId, mediaType));
      if (r && r.opened === false) toast(`${a.name} didn't open. The TV may be busy.`, true);
      else toast(r && r.opened === null ? `Sent: open ${a.name}. If nothing happens, it isn't installed.` : `Opened ${a.name}`);
      if (R.readable) refreshStatus();
    } catch (e) { fail(e); }
  }
  $("#refreshApps").addEventListener("click", () => { iconCache.clear(); loadApps(); });
  $("#deepForm").addEventListener("submit", (e) => {
    e.preventDefault();
    const sel = $("#deepApp");
    const id = $("#deepId").value.trim();
    if (!sel.value || !id) { toast("Pick an app and enter a content ID", true); return; }
    launch({ id: sel.value, name: sel.selectedOptions[0].textContent }, id, $("#deepType").value);
  });

  function renderCustomApps() {
    const box = $("#customApps");
    box.innerHTML = "";
    for (const a of customApps()) {
      const c = document.createElement("span");
      c.className = "chip";
      c.textContent = a.name + " ";
      const id = document.createElement("b"); id.textContent = a.id;
      const x = document.createElement("button"); x.textContent = "✕"; x.setAttribute("aria-label", "Remove " + a.name);
      x.addEventListener("click", () => {
        ls.set("customApps", JSON.stringify(customApps().filter((y) => y.id !== a.id)));
        renderCustomApps(); loadApps();
      });
      c.append(id, x);
      box.append(c);
    }
  }
  $("#addAppForm").addEventListener("submit", (e) => {
    e.preventDefault();
    const name = $("#addAppName").value.trim(), id = $("#addAppId").value.trim();
    if (!name || !/^[\w.]+$/.test(id)) { toast("Enter a name and a Roku app ID (numbers, like 12).", true); return; }
    ls.set("customApps", JSON.stringify([...customApps().filter((a) => a.id !== id), { id, name }]));
    $("#addAppName").value = $("#addAppId").value = "";
    renderCustomApps(); loadApps();
    toast(`Added ${name}`);
  });

  // --------------------------------------------------------------- inputs
  $$("[data-input]").forEach((b) => b.addEventListener("click", () => {
    buzz();
    queue(() => R.input(b.dataset.input)).then(() => toast(`Switched to ${b.textContent}`)).catch(fail);
  }));
  $("#tuneForm").addEventListener("submit", (e) => {
    e.preventDefault();
    const ch = $("#tuneInput").value.trim();
    if (ch) queue(() => R.tune(ch)).then(() => toast(`Tuned to ${ch}`)).catch(fail);
  });

  // --------------------------------------------------------------- typing
  const typeInput = $("#typeInput");
  let liveSent = "";
  $("#typeForm").addEventListener("submit", (e) => {
    e.preventDefault();
    if ($("#liveType").checked) { press("Enter"); typeInput.value = ""; liveSent = ""; return; }
    const text = typeInput.value;
    if (!text) return;
    queue(() => R.type(text)).then(() => { toast(`Typed "${text}"`); typeInput.value = ""; }).catch(fail);
  });
  typeInput.addEventListener("input", () => {
    if (!$("#liveType").checked) return;
    const now = typeInput.value;
    let i = 0;
    while (i < now.length && i < liveSent.length && now[i] === liveSent[i]) i++;
    const dels = liveSent.length - i, add = now.slice(i);
    liveSent = now;
    if (dels > 0) press("Backspace", dels);
    if (add) queue(() => R.type(add)).catch(fail);
  });
  $("#liveType").addEventListener("change", () => { liveSent = typeInput.value = ""; typeInput.focus(); });

  // ------------------------------------------------------------- settings
  const sheet = $("#sheet"), backdrop = $("#sheetBackdrop");
  function showMode() {
    $$("[data-mode]").forEach((b) => b.classList.toggle("on", b.dataset.mode === mode));
    $("#directBox").hidden = mode !== "direct";
    $("#bridgeBox").hidden = mode !== "bridge";
  }
  function openSheet() {
    sheet.hidden = backdrop.hidden = false;
    $("#bridgeUrl").value = bridge;
    $("#tvIp").value = tvIp;
    showMode();
  }
  function closeSheet() { sheet.hidden = backdrop.hidden = true; }
  $("#settingsBtn").addEventListener("click", openSheet);
  $("#deviceChip").addEventListener("click", openSheet);
  $("#sheetClose").addEventListener("click", closeSheet);
  backdrop.addEventListener("click", closeSheet);
  $$("[data-mode]").forEach((b) => b.addEventListener("click", () => {
    mode = b.dataset.mode;
    if (!servedByBridge) ls.set("mode", mode);
    R = mode === "bridge" ? Bridge : Direct;
    showMode();
    boot(false);
  }));
  $("#bridgeUrl").disabled = servedByBridge;

  // iPad link: a tiny data: page that loads this remote from GitHub (see ipad.js).
  const SITE = "https://thesmartzebra.github.io/roku-remote/";
  function ipadLink(host) {
    const page = '<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">'
      + `<title>Roku Remote</title><base href="${SITE}"><body style="background:#0b0c0e">`
      + `<script>window.ROKU_TV=${JSON.stringify(host)}</script><script src="ipad.js"></script>`;
    return "data:text/html;charset=utf-8," + encodeURIComponent(page);
  }
  $("#ipadLinkNote").hidden = !linkMode;
  $("#ipadMake").hidden = linkMode;
  $("#ipadCopy").addEventListener("click", async () => {
    const t = normHost($("#tvIp").value || tvIp);
    if (!t || !isPrivate(t.host)) { toast("Enter the TV's address first (like 192.168.1.3).", true); $("#tvIp").focus(); return; }
    const link = ipadLink(t.port === "8060" ? t.host : `${t.host}:${t.port}`);
    const box = $("#ipadLink");
    box.value = link; box.hidden = false;
    try { await navigator.clipboard.writeText(link); toast("Copied. Paste it into Safari's address bar."); }
    catch { box.select(); toast("Select the link below and copy it.", true); }
  });

  // Direct: connect / find
  async function connectTv(value) {
    const t = normHost(value);
    if (!t) { toast("Enter the TV's IP address.", true); return; }
    if (!isPrivate(t.host)) { toast("That isn't a home-network address (it should look like 192.168.x.x or 10.x.x.x).", true); return; }
    tvIp = t.port === "8060" ? t.host : `${t.host}:${t.port}`;
    ls.set("tvIp", tvIp);
    $("#tvIp").value = tvIp;
    toast("Connecting… allow local network access if the browser asks.");
    try {
      await Direct.ping();
      toast(Direct.readable ? "Connected, with live status" : "Connected to the TV");
      closeSheet();
    } catch (e) { fail(e); }
    boot(false);
  }
  $("#tvSave").addEventListener("click", () => connectTv($("#tvIp").value));
  $("#tvIp").addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); connectTv($("#tvIp").value); } });

  // Browsers can't do SSDP, so "Find my TV" knocks on port 8060 across likely home subnets.
  // It only sends a plain GET of each address's root page and keeps the ones that answer.
  let scanning = false;
  $("#scanBtn").addEventListener("click", async () => {
    if (scanning) { scanning = false; return; }
    scanning = true;
    const btn = $("#scanBtn"), box = $("#found");
    btn.textContent = "Stop";
    box.innerHTML = "";
    $("#scanBox").hidden = false;
    $("#scanFill").style.width = "0%";
    const known = normHost(tvIp);
    const subnets = [...new Set([known && /^\d+\.\d+\.\d+\.\d+$/.test(known.host) ? known.host.split(".").slice(0, 3).join(".") : null,
      "192.168.1", "192.168.0", "10.0.0", "192.168.86", "192.168.68", "10.0.1", "192.168.2", "192.168.8", "192.168.50", "172.16.0"].filter(Boolean))];
    const hits = [];
    let done = 0;
    const total = subnets.length * 254;
    try {
      $("#scanText").textContent = "Allow local network access if the browser asks…";
      // One request first so the permission prompt shows before the sweep.
      await fetch(`http://${subnets[0]}.1:8060/`, { mode: "no-cors", targetAddressSpace: "local", signal: AbortSignal.timeout(15000) }).catch(() => {});
      for (const net of subnets) {
        if (!scanning) break;
        $("#scanText").textContent = `Checking ${net}.x…`;
        const hosts = Array.from({ length: 254 }, (_, i) => `${net}.${i + 1}`);
        const worker = async () => {
          while (hosts.length && scanning) {
            const h = hosts.shift();
            try {
              await fetch(`http://${h}:8060/`, { mode: "no-cors", cache: "no-store", credentials: "omit", referrerPolicy: "no-referrer", targetAddressSpace: "local", signal: AbortSignal.timeout(1500) });
              hits.push(h);
              addFound(h);
            } catch {}
            done++;
            $("#scanFill").style.width = (100 * done / total).toFixed(1) + "%";
          }
        };
        await Promise.all(Array.from({ length: 40 }, worker));
        if (hits.length) break;   // found something on this subnet; stop there
      }
      $("#scanFill").style.width = "100%";
      $("#scanText").textContent = hits.length
        ? `Found ${hits.length} device${hits.length > 1 ? "s" : ""} answering on the Roku port. Tap one to use it.`
        : "No Roku found. Check that you allowed local network access and are on the TV's Wi-Fi, or type its IP.";
    } finally {
      scanning = false;
      btn.textContent = "Find my TV";
    }
  });
  function addFound(h) {
    const b = document.createElement("button");
    b.innerHTML = "<strong></strong><small>answers on port 8060 (Roku)</small>";
    b.querySelector("strong").textContent = h;
    b.addEventListener("click", () => connectTv(h));
    $("#found").append(b);
  }

  // Bridge: connect / pick TV / discover
  $("#retryBtn").addEventListener("click", async () => {
    if (!servedByBridge) {
      bridge = $("#bridgeUrl").value.trim().replace(/\/+$/, "") || DEFAULT_BRIDGE;
      ls.set("bridge", bridge);
    }
    try { await Bridge.ping(); toast("Bridge connected"); closeSheet(); boot(false); } catch (e) { fail(e); }
  });
  $("#setTvBtn").addEventListener("click", async () => {
    const host = $("#tvHost").value.trim();
    if (!host) return;
    try { const r = await Bridge.setDevice(host); toast(`Connected to ${r.name || r.model || host}`); boot(false); }
    catch (e) { fail(e); }
  });
  $("#discoverBtn").addEventListener("click", async () => {
    const box = $("#foundBridge"), btn = $("#discoverBtn");
    btn.classList.add("busy"); btn.textContent = "Searching…"; box.innerHTML = "";
    try {
      const list = await Bridge.discover();
      if (!list.length) box.innerHTML = '<p class="hint">No Rokus answered.</p>';
      for (const d of list) {
        const b = document.createElement("button");
        b.innerHTML = "<strong></strong><small></small>";
        b.querySelector("strong").textContent = d.name || d.model || "Roku";
        b.querySelector("small").textContent = [d.host, d.model, d.error].filter(Boolean).join(" · ");
        b.addEventListener("click", () => { $("#tvHost").value = d.host; $("#setTvBtn").click(); });
        box.append(b);
      }
    } catch (e) { fail(e); }
    finally { btn.classList.remove("busy"); btn.textContent = "Find TVs (via bridge)"; }
  });

  // ------------------------------------------------------------- keyboard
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

  // ----------------------------------------------------------------- boot
  async function boot(openOnProblem = true) {
    lastAppId = undefined;
    iconCache.clear();
    if (R === Direct) {
      if (!tvIp) {
        setConn("", "No TV set", "Tap to connect");
        renderStatus();
        loadApps();
        if (openOnProblem) openSheet();
        return;
      }
      try { await Direct.ping(); } catch {}
    } else {
      try { await Bridge.ping(); } catch (e) {
        if (servedByBridge && mode === "bridge") {
          // Served from a plain local web server, not the bridge: fall back to direct mode.
          mode = "direct";
          R = Direct;
          return boot(openOnProblem);
        }
        if (e.code === "unreachable") { renderStatus(); if (openOnProblem) openSheet(); }
      }
    }
    startPolling();
    loadApps();
  }
  if ("serviceWorker" in navigator && location.protocol === "https:") {
    navigator.serviceWorker.register("sw.js").catch(() => {});
  }
  renderCustomApps();
  requestAnimationFrame(tick);
  boot();
})();
