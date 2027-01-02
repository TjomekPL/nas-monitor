const REFRESH_MS = 20000;
const STATUSBAR_REFRESH_MS = 2000;
const t = (key, params) => window.i18n.t(key, params);
const localeForLang = () => (window.i18n.currentLanguage() === "pl" ? "pl-PL" : "en-US");

function apiErrorMessage(data, res) {
  if (data && data.error_code) return window.i18n.errorText(data.error_code, data.error_context);
  return t("msg.httpError", { status: res.status });
}

function warningsText(warnings) {
  if (!warnings || !warnings.length) return "";
  return warnings.map((w) => window.i18n.warningText(w.code, w.context)).join(" ");
}

// --------------------------------------------------------------------
// Toast notifications - non-blocking, unlike window.alert() which
// freezes the whole JS event loop (including the 20s polling timers)
// until dismissed. A held-open alert let overdue polls pile up and fire
// in a burst on dismiss, which is exactly what caused a visible flash of
// stale data right after closing one.
// --------------------------------------------------------------------

function showToast(message, isError) {
  let container = document.getElementById("toast-container");
  if (!container) {
    container = document.createElement("div");
    container.id = "toast-container";
    document.body.appendChild(container);
  }
  const toast = document.createElement("div");
  toast.className = "toast" + (isError ? " toast-error" : "");
  toast.textContent = message;
  container.appendChild(toast);
  setTimeout(() => toast.classList.add("visible"), 10);
  setTimeout(() => {
    toast.classList.remove("visible");
    setTimeout(() => toast.remove(), 300);
  }, 4500);
}

// --------------------------------------------------------------------
// In-app confirm dialog - replaces window.confirm() everywhere. Native
// confirm() is a browser-chrome prompt, not part of the page's own DOM;
// firing one while another <dialog> is still open (a routine occurrence
// here - e.g. confirming a delete from within an edit form) is exactly
// the kind of situation that made a password manager extension flag
// this page as possibly interfering with it. A <dialog> stacked on a
// <dialog> is a normal, well-supported pattern and doesn't involve any
// browser-native prompt at all.
// --------------------------------------------------------------------

const confirmDialogEl = document.getElementById("confirm-dialog");
const confirmForm = document.getElementById("confirm-form");
const confirmMessageEl = document.getElementById("confirm-message");
const confirmCancelBtn = document.getElementById("confirm-cancel");
const confirmOkBtn = document.getElementById("confirm-ok");

let confirmResolve = null;

function settleConfirm(value) {
  if (confirmResolve) {
    const resolve = confirmResolve;
    confirmResolve = null;
    resolve(value);
  }
}

// danger=true gives the OK button the same red treatment as other
// destructive actions in the app, so a delete confirm looks like one.
function confirmDialog(message, { danger = false } = {}) {
  return new Promise((resolve) => {
    confirmResolve = resolve;
    confirmMessageEl.textContent = message;
    confirmOkBtn.classList.toggle("danger", danger);
    confirmDialogEl.showModal();
  });
}

confirmForm.addEventListener("submit", () => {
  settleConfirm(true);
  confirmDialogEl.close();
});
confirmCancelBtn.addEventListener("click", () => {
  confirmDialogEl.close();
  settleConfirm(false);
});
// Covers Esc and any other way the dialog closes without going through
// the two explicit buttons above.
confirmDialogEl.addEventListener("close", () => settleConfirm(false));

// --------------------------------------------------------------------
// Theme toggle (light/dark) - the inline script in <head> already applied
// any saved choice before first paint; this just wires up the button and
// falls back to the OS preference when nothing has been explicitly chosen.
// --------------------------------------------------------------------

const SUN_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></svg>';
const MOON_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M20 14.5A8.5 8.5 0 1 1 9.5 4a7 7 0 0 0 10.5 10.5Z"/></svg>';

const themeToggleBtn = document.getElementById("theme-toggle");

function currentTheme() {
  const explicit = document.documentElement.getAttribute("data-theme");
  if (explicit === "light" || explicit === "dark") return explicit;
  return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}

function applyThemeIcon() {
  themeToggleBtn.innerHTML = currentTheme() === "dark" ? SUN_ICON : MOON_ICON;
}

themeToggleBtn.addEventListener("click", () => {
  const next = currentTheme() === "dark" ? "light" : "dark";
  document.documentElement.setAttribute("data-theme", next);
  localStorage.setItem("nas-monitor-theme", next);
  applyThemeIcon();
});

applyThemeIcon();

// --------------------------------------------------------------------
// Title glow easter egg - lightsaber-style, ignites at random moments
// while the tab is open (not on every load - the point is that it's a
// surprise, not a fixed decoration). Dark theme always glows red;
// light theme picks green/blue/purple at random each time.
// --------------------------------------------------------------------

const appTitle = document.getElementById("app-title");
const TITLE_GLOWS = {
  red: { core: "#fff", mid: "#ff3b3b", out: "#ff0000" },
  green: { core: "#eafff0", mid: "#3ddc6a", out: "#1fb851" },
  blue: { core: "#eaf4ff", mid: "#4fa3ff", out: "#2b7fe0" },
  purple: { core: "#fdf2ff", mid: "#c13bf5", out: "#8a0fd1" },
};

function glowShadow(c) {
  return `0 0 5px ${c.core}, 0 0 14px ${c.mid}, 0 0 30px ${c.mid}, 0 0 55px ${c.out}, 0 0 95px ${c.out}`;
}

function randomBetween(minMs, maxMs) {
  return minMs + Math.random() * (maxMs - minMs);
}

function igniteTitle() {
  const isDark = currentTheme() === "dark";
  const key = isDark ? "red" : ["green", "blue", "purple"][Math.floor(Math.random() * 3)];
  const c = TITLE_GLOWS[key];

  appTitle.style.transition = "text-shadow 0.2s ease-out, color 0.2s ease-out";
  appTitle.style.color = c.out;
  appTitle.style.textShadow = glowShadow(c);

  setTimeout(() => {
    appTitle.style.transition = "text-shadow 1.8s ease-in, color 1.8s ease-in";
    appTitle.style.textShadow = "";
    appTitle.style.color = "";
    // Clearing the inline color lets CSS (which tracks the current
    // theme) take back over. Freezing a captured getComputedStyle()
    // value here instead was the actual bug - it looked fine until the
    // theme was switched afterward, at which point the title stayed
    // stuck at whichever color the OLD theme had, occasionally landing
    // on dark-on-dark or light-on-light and going nearly invisible.
  }, 2500);
}

function scheduleNextGlow() {
  setTimeout(() => {
    igniteTitle();
    scheduleNextGlow();
  }, randomBetween(4 * 60 * 1000, 15 * 60 * 1000));
}

// First ignition is sooner (so it's not a 15-minute wait to ever see it)
// but still never on the very first paint - that would just be a static
// decoration, not a surprise.
setTimeout(igniteTitle, randomBetween(45 * 1000, 4 * 60 * 1000));
scheduleNextGlow();

// --------------------------------------------------------------------
// Language toggle - cycles through every language that has a loaded
// dictionary (currently PL/EN; adding a language automatically makes it
// part of the cycle, see nas_monitor/static/i18n/).
// --------------------------------------------------------------------

const langToggleBtn = document.getElementById("lang-toggle");

function applyLangLabel() {
  langToggleBtn.textContent = window.i18n.currentLanguage().toUpperCase();
}

langToggleBtn.addEventListener("click", () => {
  const langs = window.i18n.availableLanguages();
  const idx = langs.indexOf(window.i18n.currentLanguage());
  const next = langs[(idx + 1) % langs.length];
  window.i18n.setLanguage(next);
});

window.i18n.onLanguageChange(() => {
  applyLangLabel();
  rerenderEverything();
  renderGlances();
  renderRemoteMounts();
  renderTasks();
});

applyLangLabel();

// --------------------------------------------------------------------
// Auth: redirect to the login page if a session expires mid-use (any
// API call coming back 401), and the account settings dialog (change
// password, session duration, logout).
// --------------------------------------------------------------------

const nativeFetch = window.fetch.bind(window);
window.fetch = async (...args) => {
  const res = await nativeFetch(...args);
  if (res.status === 401 && !String(args[0]).startsWith("/login")) {
    window.location.href = "/login";
  }
  return res;
};

const accountToggleBtn = document.getElementById("account-toggle");
const accountDialog = document.getElementById("account-dialog");
const accountLoggedInAs = document.getElementById("account-logged-in-as");
const accountDialogClose = document.getElementById("account-dialog-close");
const changePasswordForm = document.getElementById("change-password-form");
const changePasswordError = document.getElementById("change-password-error");
const sessionDurationForm = document.getElementById("session-duration-form");
const sessionDurationSelect = document.getElementById("session-duration-select");
const sessionDurationCustomLabel = document.getElementById("session-duration-custom-label");
const sessionDurationCustomInput = document.getElementById("session-duration-custom");
const sessionDurationError = document.getElementById("session-duration-error");
const uiScaleSelect = document.getElementById("ui-scale-select");
const uiScaleError = document.getElementById("ui-scale-error");
const logoutBtn = document.getElementById("logout-btn");

function applyUiScale(scale) {
  const s = String(scale);
  if (s === "80" || s === "120") {
    document.documentElement.setAttribute("data-ui-scale", s);
  } else {
    document.documentElement.removeAttribute("data-ui-scale"); // 100 = the unconditional html{zoom} base rule in style.css applies (the new comfortable default)
  }
  localStorage.setItem("nas-monitor-ui-scale", s);
}

async function openAccountDialog() {
  changePasswordForm.reset();
  changePasswordError.textContent = "";
  sessionDurationError.textContent = "";
  uiScaleError.textContent = "";
  try {
    const res = await nativeFetch("/api/auth/status");
    const data = await res.json();
    accountLoggedInAs.textContent = data.username ? t("ui.accountDialog.loggedInAs", { username: data.username }) : "";
    const minutes = data.session_duration_minutes;
    const presetValues = ["5", "15", "30", "60", "720", "1440", "10080"];
    if (minutes === null || minutes === undefined) {
      sessionDurationSelect.value = "";
    } else if (presetValues.includes(String(minutes))) {
      sessionDurationSelect.value = String(minutes);
    } else {
      sessionDurationSelect.value = "custom";
      sessionDurationCustomInput.value = Math.round(minutes / 60);
    }
    sessionDurationCustomLabel.style.display = sessionDurationSelect.value === "custom" ? "block" : "none";
    // The server is authoritative (persists across browsers/devices,
    // same as session duration) - the head-script/localStorage copy is
    // only a same-browser cache to avoid a flash of the wrong size
    // before this fetch can complete. Reconcile the two here.
    const uiScale = data.ui_scale || 100;
    uiScaleSelect.value = String(uiScale);
    applyUiScale(uiScale);
  } catch (err) {
    // status fetch failing shouldn't block opening the dialog - the
    // forms below will just surface their own errors on submit
  }
  accountDialog.showModal();
}

accountToggleBtn.addEventListener("click", openAccountDialog);
accountDialogClose.addEventListener("click", () => accountDialog.close());

sessionDurationSelect.addEventListener("change", () => {
  sessionDurationCustomLabel.style.display = sessionDurationSelect.value === "custom" ? "block" : "none";
});

uiScaleSelect.addEventListener("change", async () => {
  uiScaleError.textContent = "";
  const scale = uiScaleSelect.value;
  applyUiScale(scale); // immediate, same-tab feedback - no reason to wait on the network round trip
  try {
    const res = await fetch("/api/auth/ui-scale", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ scale: parseInt(scale, 10) }),
    });
    const data = await res.json();
    if (!res.ok || !data.success) {
      uiScaleError.textContent = apiErrorMessage(data, res);
    }
  } catch (err) {
    uiScaleError.textContent = t("msg.connectionErrorDetail", { detail: err.message });
  }
});

changePasswordForm.addEventListener("submit", async (ev) => {
  ev.preventDefault();
  changePasswordError.textContent = "";

  const currentPassword = document.getElementById("current-password").value;
  const newPassword = document.getElementById("new-password").value;
  const confirmPassword = document.getElementById("new-password-confirm").value;

  if (newPassword !== confirmPassword) {
    changePasswordError.textContent = t("ui.accountDialog.passwordMismatch");
    return;
  }

  try {
    const res = await fetch("/api/auth/change-password", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ current_password: currentPassword, new_password: newPassword }),
    });
    const data = await res.json();
    if (!res.ok || !data.success) {
      changePasswordError.textContent = apiErrorMessage(data, res);
      return;
    }
    changePasswordForm.reset();
    showToast(t("ui.accountDialog.passwordChanged"));
  } catch (err) {
    changePasswordError.textContent = t("msg.connectionErrorDetail", { detail: err.message });
  }
});

sessionDurationForm.addEventListener("submit", async (ev) => {
  ev.preventDefault();
  sessionDurationError.textContent = "";

  let minutes = null;
  if (sessionDurationSelect.value === "custom") {
    const customHours = parseInt(sessionDurationCustomInput.value, 10);
    if (!customHours || customHours <= 0) {
      sessionDurationError.textContent = window.i18n.errorText("auth.invalid_session_duration");
      return;
    }
    minutes = customHours * 60;
  } else if (sessionDurationSelect.value !== "") {
    minutes = parseInt(sessionDurationSelect.value, 10);
  }

  try {
    const res = await fetch("/api/auth/session-duration", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ minutes }),
    });
    const data = await res.json();
    if (!res.ok || !data.success) {
      sessionDurationError.textContent = apiErrorMessage(data, res);
      return;
    }
    showToast(t("ui.accountDialog.sessionDurationSaved"));
  } catch (err) {
    sessionDurationError.textContent = t("msg.connectionErrorDetail", { detail: err.message });
  }
});

logoutBtn.addEventListener("click", async () => {
  try {
    await fetch("/logout", { method: "POST" });
  } catch (err) {
    // fall through to redirect regardless - worst case the session
    // just expires naturally server-side
  }
  window.location.href = "/login";
});

// --------------------------------------------------------------------
// Tabs
// --------------------------------------------------------------------

const tabButtons = document.querySelectorAll(".tab-btn");
const tabPanels = document.querySelectorAll(".tab-panel");

const tabRefreshFns = {
  disks: () => refresh(),
  users: () => loadUsers(),
  groups: () => loadGroups(),
  certs: () => loadSshKeys(),
  shares: () => loadShares(),
  remote: () => loadRemoteMounts(),
  tasks: () => loadTasks(),
  network: () => { loadNetwork(); loadGlances(); },
  updates: () => { checkForUpdate(); checkForSystemUpdate(); },
  log: () => loadLog(),
};

function activateTab(name, { refresh: shouldRefresh = false } = {}) {
  let matched = false;
  tabButtons.forEach((btn) => {
    const isMatch = btn.dataset.tab === name;
    btn.classList.toggle("active", isMatch);
    if (isMatch) matched = true;
  });
  tabPanels.forEach((panel) => panel.classList.toggle("active", panel.dataset.tab === name));
  if (matched) {
    localStorage.setItem("nas-monitor-tab", name);
    // Every tab otherwise only refreshes on its own independent timer -
    // without this, data changed from a DIFFERENT tab (e.g. adding
    // someone to a group while editing a user) wouldn't show up here
    // until that timer's next cycle, up to REFRESH_MS later. Only wired
    // to actual clicks, not the initial page-load restore below - each
    // tab's own load*() call further down the file already handles its
    // first load, and calling it from here instead would run before
    // that load function's own dialog-guard consts are even declared.
    if (shouldRefresh) {
      const refreshFn = tabRefreshFns[name];
      if (refreshFn) refreshFn();
    }
  }
}

tabButtons.forEach((btn) => {
  btn.addEventListener("click", () => activateTab(btn.dataset.tab, { refresh: true }));
});

activateTab(localStorage.getItem("nas-monitor-tab") || tabButtons[0].dataset.tab);

const raidContainer = document.getElementById("raid-container");
const diskCardsTabContainer = document.getElementById("disk-cards-container");
const lastUpdatedEl = document.getElementById("last-updated");
const connDot = document.getElementById("conn-dot");

const raidTemplate = document.getElementById("raid-card-template");
const diskTemplate = document.getElementById("disk-card-template");

function fmtTemp(c) {
  return c === null || c === undefined ? "\u2013" : `${c}\u00b0C`;
}

function fmtHours(h) {
  if (h === null || h === undefined) return "\u2013";
  const days = Math.floor(h / 24);
  return t("msg.hoursDays", { hours: h, days });
}

// IEC binary units (KiB/MiB/GiB/TiB - factor of 1024), matching
// monitor.py's _human_size() on the backend - both compute the exact
// same way, this just needs its own implementation since it runs in
// the browser, not Python.
function formatBytesIec(bytes) {
  if (bytes === null || bytes === undefined) return "\u2013";
  const units = ["B", "KiB", "MiB", "GiB", "TiB", "PiB"];
  let size = bytes;
  let i = 0;
  while (size >= 1024 && i < units.length - 1) {
    size /= 1024;
    i++;
  }
  return i === 0 ? `${Math.round(size)} ${units[i]}` : `${size.toFixed(1)} ${units[i]}`;
}

// One shared usage-bar renderer for both the disk cards and the RAID
// array cards - same "usage" shape from the backend either way (see
// monitor.get_filesystem_usage()), so this never needs to know which
// kind of card it's being used in.
function renderUsageBar(container, usage) {
  if (!usage || !usage.mounted || !usage.total_bytes) {
    container.innerHTML = "";
    return;
  }
  const pct = Math.round((usage.used_bytes / usage.total_bytes) * 100);
  const level = pct >= 90 ? "critical" : pct >= 80 ? "warning" : "ok";
  container.innerHTML = `
    <div class="usage-bar-track"><div class="usage-bar-fill ${level}" style="width:${Math.min(pct, 100)}%"></div></div>
    <div class="usage-bar-label">${t("ui.usageBar.label", { used: formatBytesIec(usage.used_bytes), total: formatBytesIec(usage.total_bytes), percent: pct })}</div>
  `;
}

// Anything that comes from the system (disk model/label/serial, mount points, interface data...)
// can be attacker-controlled (a USB stick with a crafted label), so it is escaped before it is put into innerHTML.
function escapeHtml(value) {
  return String(value === null || value === undefined ? "" : value)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}

function emptyState(container, text) {
  container.innerHTML = `<p class="empty-state">${escapeHtml(text)}</p>`;
}

let lastRaidData = [];
let lastDisksData = [];

// ---- RAID sync progress ------------------------------------------------
let prevSyncing = null; // Map(array name -> action) from the previous refresh
let syncPollTimer = null;

function raidIsSyncing(a) {
  return (a.progress_percent !== null && a.progress_percent !== undefined) || !!a.progress_waiting;
}

function syncActionName(action) {
  const key = `ui.raidCard.action_${action}`;
  const text = t(key);
  return text === key ? action : text;
}

function formatEtaMinutes(min) {
  if (min < 1) return "<1 min";
  if (min < 60) return `${Math.round(min)} min`;
  return `${Math.floor(min / 60)} h ${Math.round(min % 60)} min`;
}

// "Synchronizacja 34.5%" + a bar + "do końca ok. 12 min · 85 MiB/s".
function buildSyncProgress(arr) {
  const frag = document.createDocumentFragment();
  const action = syncActionName(arr.progress_action || "resync");
  const text = document.createElement("span");
  if (arr.progress_percent === null || arr.progress_percent === undefined) {
    text.textContent = `${action}: ${t("ui.raidCard.syncWaiting")}`;
    frag.appendChild(text);
    return frag;
  }
  text.textContent = `${action} ${arr.progress_percent.toFixed(1)}%`;
  frag.appendChild(text);
  const bar = document.createElement("div");
  bar.className = "sync-bar" + (arr.progress_action === "recovery" ? " recovery" : "");
  const fill = document.createElement("div");
  fill.className = "sync-bar-fill";
  fill.style.width = `${Math.min(100, Math.max(0, arr.progress_percent))}%`;
  bar.appendChild(fill);
  frag.appendChild(bar);
  const bits = [];
  if (arr.progress_finish_min !== null && arr.progress_finish_min !== undefined) bits.push(t("ui.raidCard.syncEta", { time: formatEtaMinutes(arr.progress_finish_min) }));
  if (arr.progress_speed_kib) bits.push(`${formatBytesIec(arr.progress_speed_kib * 1024)}/s`);
  if (bits.length) {
    const detail = document.createElement("small");
    detail.className = "sync-detail";
    detail.textContent = bits.join(" · ");
    frag.appendChild(detail);
  }
  return frag;
}

// Polls fast (3 s) only while something is actually syncing, and says
// so once when an array settles - initial syncs of small arrays are
// over well inside the normal 20 s refresh and would otherwise never
// be seen at all.
function trackSyncing(raid) {
  const now = new Map(raid.filter(raidIsSyncing).map((a) => [a.name, a.progress_action || "resync"]));
  let finished = false;
  if (prevSyncing) {
    for (const name of prevSyncing.keys()) {
      if (!now.has(name) && raid.some((a) => a.name === name)) {
        showToast(t("msg.syncFinished", { array: name }));
        finished = true;
      }
    }
  }
  prevSyncing = now;
  if (finished) loadRawDisks();
  if (now.size && !syncPollTimer) {
    syncPollTimer = setTimeout(async () => {
      syncPollTimer = null;
      await refresh();
      await loadRawDisks();
    }, 3000);
  }
}

function renderRaid(arrays) {
  raidContainer.innerHTML = "";
  if (!arrays.length) {
    emptyState(raidContainer, t("msg.empty.raid"));
    return;
  }
  const ordered = applyCardOrder("raid-cards", arrays, (a) => a.name);
  for (const arr of ordered) {
    const node = raidTemplate.content.cloneNode(true);
    window.i18n.applyTranslations(node);
    const article = node.querySelector(".card");
    article.dataset.cardId = arr.name;
    article.draggable = true;
    node.querySelector(".badge").classList.add(arr.health || "unknown");
    node.querySelector(".name").textContent = arr.name;
    node.querySelector(".level").textContent = (arr.level || "").toUpperCase();
    const stateEl = node.querySelector(".state");
    stateEl.textContent = arr.array_state || (arr.active ? "active" : "inactive");
    // mdadm's own array_state string can itself contain "recovering" as
    // a substring (e.g. "clean, degraded, recovering") independently of
    // progress_action - covers that path too, not just the dedicated
    // progress row below.
    stateEl.classList.toggle("recovery-active", /recover/i.test(arr.array_state || ""));
    node.querySelector(".path").textContent = arr.path;
    const devices = (arr.devices || []).map((d) => d.device).filter(Boolean).sort();
    node.querySelector(".devices").textContent = devices.length ? devices.join(", ") : (arr.num_devices ? t("msg.diskCount", { count: arr.num_devices }) : "\u2013");
    renderUsageBar(node.querySelector(".usage-bar"), arr.usage);

    if (arr.is_degraded) {
      const banner = node.querySelector(".degraded-banner");
      banner.textContent = t("ui.raidCard.degradedWarning");
      banner.classList.add("visible");
    }

    const progressRow = node.querySelector(".progress-row");
    if (raidIsSyncing(arr)) {
      progressRow.classList.add("visible");
      node.querySelector(".progress-label").textContent = t("ui.raidCard.progress");
      const progressEl = node.querySelector(".progress");
      progressEl.replaceChildren(buildSyncProgress(arr));
      // "recovery" specifically (not "resync"/"reshape"/"check") means
      // the array was actually missing a member and is rebuilding onto
      // a replacement right now - a genuinely more urgent moment than a
      // routine initial sync, worth calling out in red rather than the
      // default text color (his explicit ask).
      progressEl.classList.toggle("recovery-active", arr.progress_action === "recovery");
      // Same signal on the health dot itself: blinking while an actual
      // recovery is in progress, not just sitting there orange and easy
      // to miss during the exact window that matters most.
      node.querySelector(".badge").classList.toggle("recovering", arr.progress_action === "recovery");
    } else if (arr.usage && arr.usage.mounted && arr.usage.fstype) {
      // Nothing actually syncing right now - this slot would otherwise
      // just sit empty (his explicit ask), so it shows the array's
      // filesystem type instead, which isn't shown anywhere else on
      // this card (only in the separate management table below).
      progressRow.classList.add("visible");
      node.querySelector(".progress-label").textContent = t("ui.raidCard.filesystem");
      node.querySelector(".progress").textContent = arr.usage.fstype;
    }

    if (arr.error) {
      const err = node.querySelector(".error");
      err.textContent = arr.error;
      err.classList.add("visible");
    }

    raidContainer.appendChild(node);
  }
  wireCardDragging(raidContainer, "raid-cards");
}

function buildDiskCard(disk) {
  const node = diskTemplate.content.cloneNode(true);
  window.i18n.applyTranslations(node);
  const article = node.querySelector(".card");
  article.dataset.cardId = disk.name;
  // Never draggable - it always belongs first, dragging it anywhere
  // else would just get silently undone by the sort above on the
  // next render.
  article.draggable = !disk.is_boot_disk;
  if (disk.is_boot_disk) article.classList.add("boot-disk");
  node.querySelector(".badge").classList.add(disk.health || "unknown");
  node.querySelector(".name").textContent = disk.path;
  node.querySelector(".model").textContent = disk.model || "";
  node.querySelector(".size").textContent = disk.size;
  node.querySelector(".serial").textContent = disk.serial;
  renderUsageBar(node.querySelector(".usage-bar"), disk.usage);

  const smart = disk.smart || {};
  node.querySelector(".temp").textContent = fmtTemp(smart.temperature_c);
  node.querySelector(".hours").textContent = fmtHours(smart.power_on_hours);

  if (smart.error) {
    const err = node.querySelector(".error");
    err.textContent = smart.error;
    err.classList.add("visible");
  }

  // No actions here on purpose - the Podsumowanie tab is pure
  // monitoring (his design: cards for overview, the Dyski i macierze
  // table for management). Unmount lives only in that table's rows
  // now, not duplicated here too.
  return node;
}

function renderDisks(disks, container, dragKey = "disks") {
  container.innerHTML = "";
  if (!disks.length) {
    emptyState(container, t("msg.empty.disks"));
    return;
  }
  const ordered = applyCardOrder(dragKey, disks, (d) => d.name);
  // The system disk always leads, regardless of any saved order (his
  // explicit ask) - a stable sort just moves it to the front without
  // disturbing anyone else's relative (possibly user-reordered)
  // position.
  ordered.sort((a, b) => (b.is_boot_disk ? 1 : 0) - (a.is_boot_disk ? 1 : 0));
  for (const disk of ordered) {
    container.appendChild(buildDiskCard(disk));
  }
  wireCardDragging(container, dragKey);
}

// --------------------------------------------------------------------
// Card drag-and-drop reordering (Podsumowanie tab) - native HTML5 drag
// events, no library. Reordering is scoped to whichever container the
// drag started in (each container carries its own [data-drag-section]
// and only listens to drops of cards already inside it), so a card can
// never be dragged from one section into another - there's only one
// section (disks) today, but this is the boundary that matters once a
// network/shares section is added later.
// --------------------------------------------------------------------

const cardOrderCache = {};

function applyCardOrder(section, items, idFn) {
  const saved = cardOrderCache[section];
  if (!saved || !saved.length) return items;
  const byId = new Map(items.map((item) => [idFn(item), item]));
  const ordered = [];
  for (const id of saved) {
    if (byId.has(id)) {
      ordered.push(byId.get(id));
      byId.delete(id);
    }
  }
  // anything not in the saved order (new since it was last saved) goes
  // after everything that is, in whatever order the API returned it
  for (const item of items) {
    if (byId.has(idFn(item))) ordered.push(item);
  }
  return ordered;
}

async function loadCardOrder(section) {
  try {
    const res = await fetch(`/api/layout/${encodeURIComponent(section)}`);
    const data = await res.json();
    cardOrderCache[section] = data.order || [];
  } catch (err) {
    cardOrderCache[section] = [];
  }
}

async function saveCardOrder(section, order) {
  cardOrderCache[section] = order;
  try {
    await fetch(`/api/layout/${encodeURIComponent(section)}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ order }),
    });
  } catch (err) {
    // Not user-visible on purpose - a failed save just means the next
    // render falls back to natural order again; nothing was lost, and
    // surfacing a toast for a drag-and-drop reorder would be noisy.
  }
}

let draggedCard = null;

function wireCardDragging(container, section) {
  if (container.dataset.dragWired) return;
  container.dataset.dragWired = "true";

  container.addEventListener("dragstart", (ev) => {
    const card = ev.target.closest(".card");
    if (!card || card.parentElement !== container) return;
    draggedCard = card;
    card.classList.add("dragging");
    ev.dataTransfer.effectAllowed = "move";
  });

  container.addEventListener("dragend", () => {
    if (draggedCard) draggedCard.classList.remove("dragging");
    draggedCard = null;
  });

  container.addEventListener("dragover", (ev) => {
    if (!draggedCard) return;
    ev.preventDefault();
    const target = ev.target.closest(".card");
    if (!target || target === draggedCard || target.parentElement !== container) return;
    const rect = target.getBoundingClientRect();
    let before = (ev.clientY - rect.top) < rect.height / 2;
    // The boot-disk card is pinned first and never itself draggable,
    // but nothing stopped some OTHER card from being dropped ahead of
    // it mid-drag - visually bumping it out of first place until the
    // next natural re-render silently put it back (real report: it
    // "wasn't staying pinned" during interactive reordering). Simplest
    // fix: refuse the "before" placement specifically against the
    // boot-disk card, so nothing can ever land ahead of it at all.
    if (target.classList.contains("boot-disk")) before = false;
    container.insertBefore(draggedCard, before ? target : target.nextSibling);
  });

  container.addEventListener("drop", (ev) => {
    if (!draggedCard) return;
    ev.preventDefault();
    const order = Array.from(container.querySelectorAll(".card")).map((el) => el.dataset.cardId);
    saveCardOrder(section, order);
  });
}

// Same drag-and-drop pattern as the card reordering above, but for
// whole <section> blocks within a tab (his explicit ask: the "Dyski i
// macierze" tab's two sections - the RAID cards and the management
// table - should be reorderable relative to each other too, not just
// cards within one of them). Reuses the exact same generic
// save/loadCardOrder + /api/layout/<section> plumbing - a "section" to
// that backend is just an arbitrary string key, it was never
// specifically about cards.
let draggedSection = null;

function wireSectionDragging(container, layoutKey, { horizontal = false } = {}) {
  if (container.dataset.dragWired) return;
  container.dataset.dragWired = "true";

  container.addEventListener("dragstart", (ev) => {
    const section = ev.target.closest("section[data-section-id]");
    if (!section || section.parentElement !== container) return;
    // Only when the section itself is what's being dragged - a card
    // inside it has its own drag handling and must not also reorder
    // the sections around it.
    if (ev.target !== section) return;
    draggedSection = section;
    section.classList.add("dragging");
    ev.dataTransfer.effectAllowed = "move";
  });

  container.addEventListener("dragend", () => {
    if (draggedSection) draggedSection.classList.remove("dragging");
    draggedSection = null;
  });

  container.addEventListener("dragover", (ev) => {
    if (!draggedSection) return;
    ev.preventDefault();
    const target = ev.target.closest("section[data-section-id]");
    if (!target || target === draggedSection || target.parentElement !== container) return;
    const rect = target.getBoundingClientRect();
    const before = horizontal
      ? (ev.clientX - rect.left) < rect.width / 2
      : (ev.clientY - rect.top) < rect.height / 2;
    container.insertBefore(draggedSection, before ? target : target.nextSibling);
  });

  container.addEventListener("drop", (ev) => {
    if (!draggedSection) return;
    ev.preventDefault();
    const order = Array.from(container.querySelectorAll("section[data-section-id]")).map((el) => el.dataset.sectionId);
    saveCardOrder(layoutKey, order);
  });
}

async function applySavedSectionOrder(container, layoutKey) {
  await loadCardOrder(layoutKey);
  const saved = cardOrderCache[layoutKey];
  if (!saved || !saved.length) return; // no saved preference yet - the HTML's own order (table first) is the default
  for (const id of saved) {
    const el = container.querySelector(`section[data-section-id="${id}"]`);
    if (el) container.appendChild(el); // moves it to the end, in saved order
  }
}

async function unmountDisk(disk) {
  // Proactive check, using already-loaded lastSharesData - his
  // explicit expectation: confirming should DELETE the dependent
  // share(s) (Samba definition + access group only, files preserved -
  // same as any other share delete) and THEN unmount, not just fail a
  // second time after a separate manual cleanup step. The backend
  // independently re-verifies this (see app.py's
  // _shares_blocking_unmount) before actually deleting anything - a
  // stale/missing lastSharesData here only means the warning text
  // might be incomplete, never that something gets deleted without
  // the server's own check agreeing first.
  const blocking = disk.mount_point
    ? lastSharesData
        .filter((s) => s.path === disk.mount_point || s.path.startsWith(disk.mount_point + "/"))
        .map((s) => s.name)
    : [];

  let message = t("msg.confirmUnmountDisk", { name: disk.name });
  if (blocking.length) {
    message += " " + t("msg.unmountWillDeleteShares", { shares: blocking.join(", ") });
  }

  if (!(await confirmDialog(message, { danger: true }))) return;
  try {
    const res = await fetch(`/api/disks/${encodeURIComponent(disk.name)}/unmount`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ delete_blocking_shares: blocking.length > 0 }),
    });
    const data = await res.json();
    if (!res.ok || !data.success) {
      showToast(apiErrorMessage(data, res), true);
      return;
    }
    const deleted = data.deleted_shares || [];
    showToast(deleted.length ? t("msg.unmountedDiskWithShares", { name: disk.name, shares: deleted.join(", ") }) : t("msg.unmountedDisk", { name: disk.name }));
    if (data.warnings && data.warnings.length) {
      showToast(warningsText(data.warnings), true);
    }
    if (deleted.length) await loadShares();
    await refresh();
    await loadRawDisks();
  } catch (err) {
    showToast(t("msg.connectionErrorDetail", { detail: err.message }), true);
  }
}

async function deleteRaidArray(array) {
  // Same proactive share-warning approach as unmountDisk - the array
  // is about to be destroyed regardless, so a share still pointing at
  // it gets called out up front rather than the request just failing
  // a second time after a separate manual cleanup step.
  const blocking = array.mount_point
    ? lastSharesData
        .filter((s) => s.path === array.mount_point || s.path.startsWith(array.mount_point + "/"))
        .map((s) => s.name)
    : [];

  let message = t("msg.confirmDeleteRaidArray", { name: array.name });
  if (blocking.length) {
    message += " " + t("msg.deleteArrayWillDeleteShares", { shares: blocking.join(", ") });
  }

  if (!(await confirmDialog(message, { danger: true }))) return;
  try {
    const res = await fetch(`/api/raid/${encodeURIComponent(array.name)}/delete`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ delete_blocking_shares: blocking.length > 0 }),
    });
    const data = await res.json();
    if (!res.ok || !data.success) {
      showToast(apiErrorMessage(data, res), true);
      return;
    }
    const deleted = data.deleted_shares || [];
    showToast(deleted.length ? t("msg.deletedRaidArrayWithShares", { name: array.name, shares: deleted.join(", ") }) : t("msg.deletedRaidArray", { name: array.name }));
    if (data.warnings && data.warnings.length) {
      showToast(warningsText(data.warnings), true);
    }
    if (deleted.length) await loadShares();
    await refresh();
    await loadRawDisks();
  } catch (err) {
    showToast(t("msg.connectionErrorDetail", { detail: err.message }), true);
  }
}

const healthAlertBanner = document.getElementById("health-alert-banner");

function renderHealthAlert(arrays, disks) {
  const criticalArrays = arrays.filter((a) => a.health === "critical").map((a) => a.name);
  const warningArrays = arrays.filter((a) => a.health === "warning").map((a) => a.name);
  const criticalDisks = disks.filter((d) => d.health === "critical").map((d) => d.name);
  const warningDisks = disks.filter((d) => d.health === "warning").map((d) => d.name);

  if (criticalArrays.length || criticalDisks.length) {
    healthAlertBanner.className = "health-alert crit";
    healthAlertBanner.textContent = t("ui.healthAlert.critical", {
      items: [...criticalArrays, ...criticalDisks].join(", "),
    });
  } else if (warningArrays.length || warningDisks.length) {
    healthAlertBanner.className = "health-alert warn";
    healthAlertBanner.textContent = t("ui.healthAlert.warning", {
      items: [...warningArrays, ...warningDisks].join(", "),
    });
  } else {
    healthAlertBanner.style.display = "none";
    return;
  }
  healthAlertBanner.style.display = "block";
}

async function refresh() {
  if (addUserDialog.open) return; // avoid DOM churn while a password field is focused
  try {
    const res = await fetch("/api/status");
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    lastRaidData = data.raid || [];
    lastDisksData = data.disks || [];
    renderRaid(lastRaidData);
    renderSummaryStorage();
    if (diskCardsTabContainer) renderDisks(lastDisksData, diskCardsTabContainer, "disks-tab-cards");
    renderHealthAlert(lastRaidData, lastDisksData);
    trackSyncing(lastRaidData);
    lastUpdatedEl.textContent = t("msg.lastUpdated", { time: new Date().toLocaleTimeString(localeForLang(), { hour12: false }) });
    connDot.classList.remove("stale");
  } catch (err) {
    connDot.classList.add("stale");
    lastUpdatedEl.textContent = t("msg.connectionError", { detail: err.message });
  }
}

// --------------------------------------------------------------------
// Raw disks - unmounted, not part of any RAID array. Format/wipe live
// here; disks with a real mounted filesystem show as cards above
// instead (see renderDisks) once they're actually in use.
// --------------------------------------------------------------------

const rawDisksContainer = document.getElementById("raw-disks-container");
const diskActionDialog = document.getElementById("disk-action-dialog");
const diskActionForm = document.getElementById("disk-action-form");
const diskActionTitle = document.getElementById("disk-action-title");
const diskActionDevice = document.getElementById("disk-action-device");
const diskActionFsRow = document.getElementById("disk-action-fs-row");
const diskActionFsSelect = document.getElementById("disk-action-fs");
const diskActionLabelRow = document.getElementById("disk-action-label-row");
const diskActionLabelInput = document.getElementById("disk-action-label-input");
const diskActionAutomountRow = document.getElementById("disk-action-automount-row");
const diskActionAutomountCheckbox = document.getElementById("disk-action-automount");
const diskActionWarning = document.getElementById("disk-action-warning");
const diskActionConfirmRow = document.getElementById("disk-action-confirm-row");
const diskActionConfirmLabel = document.getElementById("disk-action-confirm-label");
const diskActionConfirmInput = document.getElementById("disk-action-confirm-input");
const diskActionError = document.getElementById("disk-action-error");
const diskActionCancel = document.getElementById("disk-action-cancel");
const diskActionSubmitBtn = document.getElementById("disk-action-submit");
let diskActionState = null; // { device, name, kind: "format" | "wipe" }

function renderRawDisks(disks) {
  rawDisksContainer.innerHTML = "";
  if (!disks.length) {
    emptyState(rawDisksContainer, t("msg.empty.rawDisks"));
    return;
  }
  const table = document.createElement("table");
  table.innerHTML = `<thead><tr><th>${t("ui.rawDisks.colName")}</th><th>${t("ui.rawDisks.colLabel")}</th><th>${t("ui.rawDisks.colSize")}</th><th>${t("ui.rawDisks.colModel")}</th><th>${t("ui.rawDisks.colSerial")}</th><th>${t("ui.rawDisks.colFstype")}</th><th>${t("ui.rawDisks.colStatus")}</th><th></th></tr></thead>`;
  const tbody = document.createElement("tbody");

  // Arrays first, each immediately followed by its own member disks
  // (indented) - his explicit want, so a member's relationship to its
  // array is visible at a glance instead of being scattered through
  // the table in whatever order lsblk happened to report disks.
  // Everything else (standalone disks, and any member whose array
  // isn't in this same list for some reason) keeps its original
  // relative order at the end.
  const arrays = disks.filter((d) => d.transport === "raid");
  const arrayNamesAll = new Set(arrays.map((a) => a.name));
  const membersByArray = new Map();
  for (const d of disks) {
    if (d.is_raid_member && d.raid_array && arrayNamesAll.has(d.raid_array)) {
      if (!membersByArray.has(d.raid_array)) membersByArray.set(d.raid_array, []);
      membersByArray.get(d.raid_array).push(d);
    }
  }
  // RAID0/linear have no redundancy at all - mdadm itself can never
  // hot-remove a live member from either (no degraded state to fall
  // back to, only "every member present" or "the whole array gone"),
  // and there's nothing a Repair/replace-a-failed-disk action could
  // mean for them either. Detach/Repair are only offered for levels
  // where they can actually succeed - his real report: clicking
  // Detach on a RAID0 member failed with mdadm's raw "Device or
  // resource busy", a dead end the UI shouldn't have offered in the
  // first place. The backend (raid_mutate.NON_REDUNDANT_LEVELS)
  // rejects these regardless, in case this table isn't the caller.
  const NON_REDUNDANT_LEVELS = new Set(["raid0", "linear"]);
  const levelByArray = new Map(arrays.map((a) => [a.name, (a.level || "").toLowerCase()]));
  const syncByArray = new Map(arrays.filter((a) => a.is_syncing).map((a) => [a.name, a]));
  // Only TOP-LEVEL arrays start their own group - an array that is
  // itself a member of a parent array (nested RAID: two RAID0s
  // mirrored into a RAID1 on top is a real, supported case now) gets
  // placed once, recursively, under whichever array it's nested in -
  // never also as a separate top-level row of its own.
  const topLevelArrays = arrays.filter((a) => !(a.is_raid_member && a.raid_array && arrayNamesAll.has(a.raid_array)));
  const arrayNames = new Set(topLevelArrays.map((a) => a.name));
  const ordered = [];
  const placed = new Set();
  // System disk goes first, unconditionally, before arrays or anything
  // else - real report: it was still ending up below every RAID array
  // (and their indented members), since the array-placement loop below
  // ran first and this push only happened afterward.
  const bootDisk = disks.find((d) => d.is_boot_disk);
  if (bootDisk) ordered.push(bootDisk);
  function placeArrayAndMembers(arr) {
    if (placed.has(arr.name)) return; // guards against a malformed/cyclic mdadm report
    placed.add(arr.name);
    ordered.push(arr);
    for (const member of membersByArray.get(arr.name) || []) {
      if (member.transport === "raid") placeArrayAndMembers(member);
      else ordered.push(member);
    }
  }
  for (const arr of topLevelArrays) placeArrayAndMembers(arr);
  for (const d of disks) {
    if (d.transport === "raid") continue;
    if (d.is_boot_disk) continue; // already placed first, above
    if (d.is_raid_member && d.raid_array && arrayNamesAll.has(d.raid_array)) continue; // already placed under its array above
    ordered.push(d);
  }

  for (const d of ordered) {
    const row = document.createElement("tr");
    const isMember = d.is_raid_member && d.raid_array && arrayNamesAll.has(d.raid_array);
    if (d.is_boot_disk) row.className = "disk-row-boot";
    else if (isMember) row.className = "disk-row-member";
    else if (d.transport === "raid") row.className = "disk-row-array";
    row.innerHTML = `
      <td class="mono">${escapeHtml(d.name)}</td>
      <td>${escapeHtml(d.label || "")}</td>
      <td>${escapeHtml(d.size)}</td>
      <td>${escapeHtml(d.model)}${d.transport === "usb" ? ` <span class="pill pill-warn">USB</span>` : ""}</td>
      <td class="mono">${escapeHtml(d.serial)}</td>
      <td class="mono">${d.fstype ? escapeHtml(d.fstype) : t("ui.rawDisks.fstypeNone")}</td>
    `;

    const statusCell = document.createElement("td");
    const actions = document.createElement("td");
    actions.className = "row-actions";

    if (d.is_boot_disk) {
      // The system disk needs to be visible here (his explicit ask -
      // this table should be a genuinely complete picture of every
      // disk in the box) but must never be unmountable from here -
      // format_disk/wipe_disk/unmount_disk each independently refuse
      // it regardless of what this row offers, but showing an Unmount
      // button that can only ever fail would just be confusing. Plain
      // info text instead, plus the same health-check every other
      // disk gets.
      statusCell.innerHTML = `<span class="pill pill-neutral">${t("ui.rawDisks.statusBootDisk")}</span> <span class="mono">${escapeHtml(d.mount_point || "")}</span>`;
      addCheckStatusButton(actions, d);
    } else if (isMember) {
      // A member disk's own Format/Wipe/Mount never make sense (its
      // filesystem-shaped content is the array's, not something to
      // manage on its own) - and swapping it out is now handled
      // entirely through the array's own "Napraw" dialog, not a
      // standalone action here (his explicit call: a per-member
      // "Detach" invited pulling a disk before a replacement was even
      // lined up - everything now goes through one guided flow).
      statusCell.innerHTML = `<span class="pill pill-neutral">${t("ui.rawDisks.statusRaidMember", { array: escapeHtml(d.raid_array) })}</span>`;
    } else if (d.is_raid_member) {
      // Fallback for the rare case a member's own array didn't come
      // back in this same list (detection hiccup) - no action makes
      // sense without knowing which array to operate on.
      statusCell.innerHTML = `<span class="pill pill-neutral">${t("ui.rawDisks.statusRaidMemberUnknownArray")}</span>`;
    } else if (d.mounted) {
      statusCell.innerHTML = `<span class="pill pill-ok">${t("ui.rawDisks.statusMounted")}</span> <span class="mono">${escapeHtml(d.mount_point || "")}</span>`;
      addCheckStatusButton(actions, d);
      // Unmount is offered regardless of where the disk happens to be
      // mounted - not just under /srv/ (a real report: a desktop
      // session's own automounter had put a USB drive at
      // /media/<user>/<label>, which used to leave it with no action
      // at all here). The boot disk gets its own branch above instead
      // of reaching this one.
      if (d.mount_point) {
        const unmountBtn = document.createElement("button");
        unmountBtn.type = "button";
        unmountBtn.className = "link-btn";
        unmountBtn.textContent = t("ui.diskCard.unmountBtn");
        unmountBtn.addEventListener("click", () => unmountDisk(d));
        actions.appendChild(unmountBtn);
      }
    } else if (d.fstype) {
      statusCell.innerHTML = `<span class="pill pill-warn">${t("ui.rawDisks.statusUnmounted")}</span>`;
      addCheckStatusButton(actions, d);

      const mountBtn = document.createElement("button");
      mountBtn.type = "button";
      mountBtn.className = "link-btn";
      mountBtn.textContent = t("ui.rawDisks.mountBtn");
      mountBtn.addEventListener("click", () => openDiskActionDialog(d, "mount"));
      actions.appendChild(mountBtn);

      // Format is offered here too, not just on genuinely-blank disks -
      // format_disk() already handles wiping over an existing
      // filesystem correctly (that was the whole point of the
      // wipefs+force-flag saga), so there's no technical reason a disk
      // that already has some filesystem should be forced through a
      // separate Wipe step first just to reach the Format button. A
      // real question, not an oversight he was right to check on.
      const formatBtn2 = document.createElement("button");
      formatBtn2.type = "button";
      formatBtn2.className = "link-btn";
      formatBtn2.textContent = t("ui.rawDisks.formatBtn");
      formatBtn2.addEventListener("click", () => openDiskActionDialog(d, "format"));
      actions.appendChild(formatBtn2);

      const wipeBtn2 = document.createElement("button");
      wipeBtn2.type = "button";
      wipeBtn2.className = "link-btn danger";
      wipeBtn2.textContent = t("ui.rawDisks.wipeBtn");
      wipeBtn2.addEventListener("click", () => openDiskActionDialog(d, "wipe"));
      actions.appendChild(wipeBtn2);
    } else {
      statusCell.innerHTML = `<span class="pill pill-neutral">${t("ui.rawDisks.statusFree")}</span>`;
      addCheckStatusButton(actions, d);

      const formatBtn = document.createElement("button");
      formatBtn.type = "button";
      formatBtn.className = "link-btn";
      formatBtn.textContent = t("ui.rawDisks.formatBtn");
      formatBtn.addEventListener("click", () => openDiskActionDialog(d, "format"));
      actions.appendChild(formatBtn);

      // Wipe on a genuinely free device is normally a safe no-op
      // (nothing to clear), offered mainly so a device that WAS
      // formatted through some other path still has an explicit way
      // to be cleared - but a freshly-created array still finishing
      // its OWN initial sync is guaranteed to have nothing to wipe yet
      // (real report: it looked like a premature/confusing option
      // right after creation, same reasoning as Repair above).
      if (!(d.transport === "raid" && d.is_syncing)) {
        const wipeBtn = document.createElement("button");
        wipeBtn.type = "button";
        wipeBtn.className = "link-btn danger";
        wipeBtn.textContent = t("ui.rawDisks.wipeBtn");
        wipeBtn.addEventListener("click", () => openDiskActionDialog(d, "wipe"));
        actions.appendChild(wipeBtn);
      }
    }

    if (d.transport === "raid" && !isMember) {
      // Repair - adding a disk to replace a missing/failed member, or
      // preemptively pulling one that's showing early trouble (see
      // the guided dialog's own "Usuń" action) - meaningless for
      // RAID0/linear (see NON_REDUNDANT_LEVELS above: neither can ever
      // be "missing one disk but still running"), and not shown while
      // the array is still finishing its OWN initial build either
      // (real report: it appeared right after creation, before the
      // array had even had a chance to develop anything worth
      // repairing) - deliberately available regardless of the array's
      // format/mount state otherwise. Not offered at all when this
      // array is itself nested inside a parent array (isMember above
      // already gave it the member-only Detach action instead -
      // repairing/deleting a nested array independently of its parent
      // would leave that parent in an inconsistent state).
      if (!NON_REDUNDANT_LEVELS.has(levelByArray.get(d.name)) && !d.is_syncing) {
        const repairBtn = document.createElement("button");
        repairBtn.type = "button";
        repairBtn.className = "link-btn";
        repairBtn.textContent = t("ui.rawDisks.repairBtn");
        repairBtn.addEventListener("click", () => openRaidRepairModal(d));
        actions.appendChild(repairBtn);
      }

      // Delete - full teardown (his explicit ask): stop the array and
      // free every member disk for reuse, not just unmount it. Offered
      // regardless of mount state, same as Repair above - deleting an
      // already-unmounted-but-never-formatted array is just as valid a
      // case as deleting a mounted one.
      const deleteArrBtn = document.createElement("button");
      deleteArrBtn.type = "button";
      deleteArrBtn.className = "link-btn danger";
      deleteArrBtn.textContent = t("ui.rawDisks.deleteArrayBtn");
      deleteArrBtn.addEventListener("click", () => deleteRaidArray(d));
      actions.appendChild(deleteArrBtn);
    }

    // A syncing array (and each of its members) says so right in its
    // status cell, ahead of whatever else the row shows.
    const syncInfo = d.transport === "raid" ? (d.is_syncing ? d : null) : (d.raid_array ? syncByArray.get(d.raid_array) : null);
    if (syncInfo) {
      const label = syncInfo.progress_percent !== null && syncInfo.progress_percent !== undefined
        ? t("ui.rawDisks.statusSyncing", { action: syncActionName(syncInfo.progress_action || "resync"), percent: syncInfo.progress_percent.toFixed(0) })
        : t("ui.rawDisks.statusSyncingWaiting", { action: syncActionName(syncInfo.progress_action || "resync") });
      statusCell.insertAdjacentHTML("afterbegin", `<span class="pill pill-warn">${label}</span> `);
    }
    row.appendChild(statusCell);
    row.appendChild(actions);
    tbody.appendChild(row);
  }
  table.appendChild(tbody);
  rawDisksContainer.appendChild(table);
}

const raidRepairDialog = document.getElementById("raid-repair-dialog");
const raidRepairTitle = document.getElementById("raid-repair-title");
const raidRepairDegradedBanner = document.getElementById("raid-repair-degraded-banner");
const raidRepairMembers = document.getElementById("raid-repair-members");
const raidRepairError = document.getElementById("raid-repair-error");
const raidRepairClose = document.getElementById("raid-repair-close");

// One dedicated, guided dialog for everything related to swapping a
// disk in a redundant array (his explicit ask, after the previous
// inline-<select>-next-to-the-button picker silently did nothing on
// pick for him, and after he pointed out that a per-member "Detach"
// button sitting directly in the raw-disks table invited exactly the
// wrong workflow - pulling a disk before a replacement is lined up.
// Everything now goes through this one screen: current members each
// get a "Wymień" (replace) action that does detach-then-add as one
// guided flow with visible status at each step, and a degraded array
// (a member already gone) gets a direct "Dodaj" for the missing slot
// instead. A real create-from-scratch wizard with a visual layout is
// a separate, bigger project he floated - not attempted here, this is
// scoped to the recovery/repair side only.
async function openRaidRepairModal(array) {
  raidRepairTitle.textContent = t("ui.raidRepairDialog.titleFor", { array: array.name });
  raidRepairError.textContent = "";
  await renderRaidRepairMembers(array.name);
  raidRepairDialog.showModal();
}

async function renderRaidRepairMembers(arrayName) {
  raidRepairMembers.innerHTML = `<p class="field-hint">${t("ui.raidRepairDialog.loading")}</p>`;
  await fetchManageableDisks();
  const disks = lastManageableDisksData || [];
  const members = disks.filter((d) => d.is_raid_member && d.raid_array === arrayName);
  const freeDisks = disks.filter((d) => !d.fstype && !d.mounted && !d.is_raid_member && d.transport !== "raid");
  const arrInfo = (lastRaidData || []).find((a) => a.name === arrayName);

  raidRepairMembers.innerHTML = "";

  if (arrInfo && arrInfo.is_degraded && arrInfo.expected_devices) {
    const missing = Math.max(0, arrInfo.expected_devices - (arrInfo.working_devices || 0));
    if (missing > 0) {
      raidRepairDegradedBanner.style.display = "block";
      raidRepairDegradedBanner.textContent = t("ui.raidRepairDialog.missingDisks", {
        missing, working: arrInfo.working_devices, expected: arrInfo.expected_devices,
      });
      raidRepairMembers.appendChild(buildRaidRepairAddRow(arrayName, freeDisks));
    }
  } else {
    raidRepairDegradedBanner.style.display = "none";
  }

  if (!members.length && (!arrInfo || !arrInfo.is_degraded)) {
    raidRepairMembers.appendChild(Object.assign(document.createElement("p"), {
      className: "field-hint", textContent: t("ui.raidRepairDialog.noMembers"),
    }));
    return;
  }

  for (const member of members) {
    raidRepairMembers.appendChild(buildRaidRepairMemberRow(arrayName, member, freeDisks));
  }
}

function buildRaidRepairAddRow(arrayName, freeDisks) {
  const row = document.createElement("div");
  row.className = "raid-repair-row";
  const label = document.createElement("span");
  label.textContent = t("ui.raidRepairDialog.addMissingLabel");
  row.appendChild(label);
  row.appendChild(buildRaidRepairPicker(freeDisks, async (device, statusEl) => {
    const confirmed = await confirmDialog(t("msg.confirmRepairRaid", { array: arrayName, device }), { danger: true });
    if (!confirmed) return;
    statusEl.textContent = t("ui.raidRepairDialog.adding", { device });
    const result = await raidApiCall(`/api/raid/${encodeURIComponent(arrayName)}/add`, { device });
    if (!result.success) {
      raidRepairError.textContent = apiErrorMessage(result.data, result.res);
      return;
    }
    statusEl.textContent = t("ui.raidRepairDialog.done");
    await refresh();
    await loadRawDisks();
    await renderRaidRepairMembers(arrayName);
  }));
  return row;
}

function buildRaidRepairMemberRow(arrayName, member, freeDisks) {
  const row = document.createElement("div");
  row.className = "raid-repair-row";
  const label = document.createElement("span");
  label.className = "mono";
  label.textContent = `${member.name} - ${member.size}, ${member.model}`;
  row.appendChild(label);

  const replaceBtn = document.createElement("button");
  replaceBtn.type = "button";
  replaceBtn.className = "link-btn";
  replaceBtn.textContent = t("ui.raidRepairDialog.replaceBtn");
  row.appendChild(replaceBtn);

  const removeBtn = document.createElement("button");
  removeBtn.type = "button";
  removeBtn.className = "link-btn danger";
  removeBtn.textContent = t("ui.raidRepairDialog.removeBtn");
  row.appendChild(removeBtn);

  // Pulling a disk NOW without a replacement lined up yet (his real
  // scenario: a disk showing early SMART warnings, but the actual
  // replacement won't arrive until tomorrow) - leaves the array
  // running degraded on its remaining members, same as any other
  // detach, just without the immediate "Wymień" pairing. Still only
  // reachable from inside this guided dialog, with full array context
  // and a confirmation - not a bare button sitting on the raw-disks
  // table (his earlier, explicit objection to that).
  removeBtn.addEventListener("click", async () => {
    const confirmed = await confirmDialog(t("msg.confirmDetachRaidMember", { device: member.name, array: arrayName }), { danger: true });
    if (!confirmed) return;
    removeBtn.disabled = true;
    replaceBtn.disabled = true;
    const status = document.createElement("span");
    status.className = "field-hint";
    status.textContent = t("ui.raidRepairDialog.detaching", { device: member.name });
    row.appendChild(status);
    const detachResult = await raidApiCall(`/api/raid/${encodeURIComponent(arrayName)}/detach`, { device: member.path });
    if (!detachResult.success) {
      raidRepairError.textContent = apiErrorMessage(detachResult.data, detachResult.res);
      removeBtn.disabled = false;
      replaceBtn.disabled = false;
      status.remove();
      return;
    }
    if (detachResult.data.warnings && detachResult.data.warnings.length) {
      showToast(warningsText(detachResult.data.warnings), true);
    }
    await refresh();
    await loadRawDisks();
    await renderRaidRepairMembers(arrayName);
  });

  replaceBtn.addEventListener("click", () => {
    replaceBtn.style.display = "none";
    removeBtn.style.display = "none";
    const picker = buildRaidRepairPicker(freeDisks, async (device, statusEl) => {
      const confirmed = await confirmDialog(t("msg.confirmReplaceRaidMember", { old: member.name, array: arrayName, device }), { danger: true });
      if (!confirmed) return;
      statusEl.textContent = t("ui.raidRepairDialog.detaching", { device: member.name });
      const detachResult = await raidApiCall(`/api/raid/${encodeURIComponent(arrayName)}/detach`, { device: member.path });
      if (!detachResult.success) {
        raidRepairError.textContent = apiErrorMessage(detachResult.data, detachResult.res);
        return;
      }
      if (detachResult.data.warnings && detachResult.data.warnings.length) {
        showToast(warningsText(detachResult.data.warnings), true);
      }
      statusEl.textContent = t("ui.raidRepairDialog.adding", { device });
      const addResult = await raidApiCall(`/api/raid/${encodeURIComponent(arrayName)}/add`, { device });
      if (!addResult.success) {
        raidRepairError.textContent = apiErrorMessage(addResult.data, addResult.res);
        return;
      }
      statusEl.textContent = t("ui.raidRepairDialog.done");
      await refresh();
      await loadRawDisks();
      await renderRaidRepairMembers(arrayName);
    });
    row.appendChild(picker);
  });

  return row;
}

function buildRaidRepairPicker(freeDisks, onConfirm) {
  const wrap = document.createElement("span");
  wrap.className = "raid-repair-picker";

  if (!freeDisks.length) {
    const hint = document.createElement("span");
    hint.className = "field-hint";
    hint.textContent = t("msg.noFreeDisksForRepair");
    wrap.appendChild(hint);
    return wrap;
  }

  const select = document.createElement("select");
  const placeholder = document.createElement("option");
  placeholder.value = "";
  placeholder.textContent = t("ui.shareDialog.pickPlaceholder");
  placeholder.disabled = true;
  placeholder.selected = true;
  select.appendChild(placeholder);
  for (const disk of freeDisks) {
    const opt = document.createElement("option");
    opt.value = disk.path;
    opt.textContent = `${disk.name} - ${disk.size}, ${disk.model}`;
    select.appendChild(opt);
  }
  wrap.appendChild(select);

  const confirmBtn = document.createElement("button");
  confirmBtn.type = "button";
  confirmBtn.className = "btn-primary";
  confirmBtn.textContent = t("ui.raidRepairDialog.confirmBtn");
  wrap.appendChild(confirmBtn);

  const statusEl = document.createElement("span");
  statusEl.className = "field-hint";
  wrap.appendChild(statusEl);

  confirmBtn.addEventListener("click", async () => {
    if (!select.value) return;
    confirmBtn.disabled = true;
    select.disabled = true;
    await onConfirm(select.value, statusEl);
  });

  return wrap;
}

async function raidApiCall(url, body) {
  try {
    const res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await res.json();
    return { success: res.ok && data.success, data, res };
  } catch (err) {
    // res stays null on a genuine network failure (fetch itself threw,
    // never got an HTTP response) - apiErrorMessage() falls back to
    // res.status in that case, which would crash on null, so this
    // supplies a synthetic response the same shape it expects instead.
    return { success: false, data: {}, res: { status: 0 } };
  }
}

raidRepairClose.addEventListener("click", () => raidRepairDialog.close());

const addRaidBtn = document.getElementById("add-raid-btn");
const raidCreateDialogEl = document.getElementById("raid-create-dialog");
const raidCreateForm = document.getElementById("raid-create-form");
const raidCreateErrorHint = document.getElementById("raid-create-error-hint");
const raidCreateUsbWarning = document.getElementById("raid-create-usb-warning");
const raidCreateError = document.getElementById("raid-create-error");
const raidCreateCancelBtn = document.getElementById("raid-create-cancel");
const raidCreateSubmitBtn = document.getElementById("raid-create-submit");
const wizBackBtn = document.getElementById("wiz-back");
const wizNextBtn = document.getElementById("wiz-next");
const wizDisksEl = document.getElementById("wiz-disks");
const wizLevelsEl = document.getElementById("wiz-levels");
const wizSparesEl = document.getElementById("wiz-spares");
const wizDiagramEl = document.getElementById("wiz-diagram");
const wizFactsEl = document.getElementById("wiz-facts");
const wizSummaryEl = document.getElementById("wiz-summary");

// Mirrors raid_mutate.MIN_DEVICES_FOR_LEVEL / REDUNDANT_CREATE_LEVELS /
// NON_REDUNDANT_LEVELS - kept in sync manually (small, stable tables).
// The backend enforces every rule here regardless; the wizard only
// uses them to grey out what can't work, instead of letting the server
// reject it after the fact.
const RAID_MIN_DEVICES = { "0": 2, "1": 2, "4": 3, "5": 3, "6": 4, "10": 4 };
const RAID_LEVEL_ORDER = ["0", "1", "5", "6", "10", "4"];
const RAID_REDUNDANT_LEVELS = new Set(["1", "4", "5", "6", "10"]);
const NON_REDUNDANT_RAID_LEVELS = new Set(["raid0", "linear"]);

const wiz = { step: 1, free: [], selected: new Set(), level: null, spares: new Set(), previewLevel: null };

function wizDisk(path) {
  return wiz.free.find((d) => d.path === path);
}

function wizSelectedDisks() {
  return wiz.free.filter((d) => wiz.selected.has(d.path));
}

// Capacity / redundancy maths for one level over the selected disks
// (every member counts as the SMALLEST one - mdadm does the same).
function wizRaidInfo(level, disks) {
  const n = disks.length;
  const sizes = disks.map((d) => d.size_bytes || 0);
  const min = n ? Math.min(...sizes) : 0;
  const raw = sizes.reduce((a, b) => a + b, 0);
  let usable = 0;
  let tolerance = 0;
  if (level === "0") { usable = min * n; tolerance = 0; }
  else if (level === "1") { usable = min; tolerance = n - 1; }
  else if (level === "4" || level === "5") { usable = min * (n - 1); tolerance = 1; }
  else if (level === "6") { usable = min * (n - 2); tolerance = 2; }
  else if (level === "10") { usable = Math.floor((min * n) / 2); tolerance = 1; }
  return { n, min, raw, usable: Math.max(usable, 0), tolerance, maxTolerance: level === "10" ? Math.floor(n / 2) : tolerance };
}

// Why a level can't be used with the current selection (null = usable).
function wizLevelBlocker(level, disks) {
  if (disks.length < RAID_MIN_DEVICES[level]) return t("ui.raidWizard.needMin", { n: RAID_MIN_DEVICES[level] });
  const hasArray = disks.some((d) => d.transport === "raid");
  if (hasArray && level !== "0" && level !== "1") return t("ui.raidWizard.nestedOnly");
  if (level === "0" && disks.some((d) => d.transport === "raid" && NON_REDUNDANT_RAID_LEVELS.has((d.level || "").toLowerCase()))) {
    return t("ui.raidWizard.pointlessStripe");
  }
  return null;
}

// ---- live diagram ---------------------------------------------------
const SVG_NS = "http://www.w3.org/2000/svg";
function svgEl(name, attrs, text) {
  const el = document.createElementNS(SVG_NS, name);
  for (const [k, v] of Object.entries(attrs || {})) el.setAttribute(k, v);
  if (text !== undefined) el.textContent = text;
  return el;
}

// Which block sits on disk `i` in stripe row `r`: {kind, label}.
function wizBlock(level, n, r, i) {
  if (level === "0") return { kind: "data", label: String(r * n + i + 1) };
  if (level === "1") return { kind: i === 0 ? "data" : "mirror", label: String(r + 1) };
  if (level === "4") return i === n - 1 ? { kind: "parity", label: "P" } : { kind: "data", label: String(r * (n - 1) + i + 1) };
  if (level === "5" || level === "6") {
    const p = (((n - 1 - r) % n) + n) % n;
    const q = (p + 1) % n;
    if (i === p) return { kind: "parity", label: "P" };
    if (level === "6" && i === q) return { kind: "parity", label: "Q" };
    let k = 0;
    for (let j = 0; j < i; j++) if (j !== p && !(level === "6" && j === q)) k++;
    const per = n - (level === "6" ? 2 : 1);
    return { kind: "data", label: String(r * per + k + 1) };
  }
  if (level === "10") {
    const s = r * n + i;
    return { kind: s % 2 === 0 ? "data" : "mirror", label: String(Math.floor(s / 2) + 1) };
  }
  return { kind: "data", label: "" };
}

// Number of stripe rows drawn. Even on purpose: RAID10 over an odd disk
// count repeats its mirror pattern every 2 rows, so any even count shows
// the whole pattern.
const WIZ_ROWS = 6;
// How many consecutive data chunks make up one sample "file" (colour).
const WIZ_CHUNKS_PER_FILE = 3;
const WIZ_FILE_COLORS = 4;

const wizViz = { sig: "", failed: new Set(), reveal: null, timer: null };

function wizStopAnim() {
  if (wizViz.timer) { clearInterval(wizViz.timer); wizViz.timer = null; }
  wizViz.reveal = null;
}

function wizEffectiveLevel() {
  return wiz.previewLevel || wiz.level;
}

// Status of the block at (row r, disk i) given the failed disks:
// alive | recoverable (rebuilt from a copy or from parity) | lost.
function wizBlockStatus(level, n, r, i, failed) {
  if (!failed.has(i)) return "alive";
  const f = failed.size;
  if (level === "0") return "lost";
  if (level === "4" || level === "5") return f <= 1 ? "recoverable" : "lost";
  if (level === "6") return f <= 2 ? "recoverable" : "lost";
  // 1 and 10: recoverable if any other block holding the same chunk survives.
  const me = wizBlock(level, n, r, i);
  for (let rr = 0; rr < WIZ_ROWS; rr++) {
    for (let ii = 0; ii < n; ii++) {
      if (rr === r && ii === i) continue;
      const b = wizBlock(level, n, rr, ii);
      if (b.kind !== "parity" && b.label === me.label && !failed.has(ii)) return "recoverable";
    }
  }
  return "lost";
}

function wizBlockDescription(level, b, diskName) {
  if (b.kind === "parity") return t("ui.raidWizard.animParity", { p: b.label, disk: diskName });
  if (b.kind === "mirror") return t("ui.raidWizard.animMirror", { n: b.label, disk: diskName });
  return t("ui.raidWizard.animData", { n: b.label, disk: diskName });
}

function wizPlayAnimation() {
  if (wizViz.timer) { wizStopAnim(); wizRenderDiagram(); return; }
  const n = wizSelectedDisks().length;
  const total = WIZ_ROWS * n;
  wizViz.failed.clear();
  wizViz.reveal = 0;
  wizViz.timer = setInterval(() => {
    wizViz.reveal += 1;
    if (wizViz.reveal > total) { wizStopAnim(); }
    wizRenderDiagram();
  }, 280);
  wizRenderDiagram();
}

function wizRenderDiagram() {
  const disks = wizSelectedDisks();
  const spares = Array.from(wiz.spares).map(wizDisk).filter(Boolean);
  const level = wizEffectiveLevel();
  wizDiagramEl.innerHTML = "";
  if (!disks.length) {
    wizStopAnim();
    const p = document.createElement("p");
    p.className = "field-hint wiz-viz-empty";
    p.textContent = t("ui.raidWizard.diagramEmpty");
    wizDiagramEl.appendChild(p);
    return;
  }

  // A different disk set or level invalidates any simulated failure / animation.
  const sig = `${level}|${disks.map((d) => d.path).join(",")}`;
  if (sig !== wizViz.sig) { wizViz.sig = sig; wizViz.failed.clear(); wizStopAnim(); }

  const n = disks.length;
  const cols = n + spares.length;
  const gap = 8;
  const colW = Math.max(26, Math.min(54, Math.floor((330 - gap * (cols - 1)) / cols)));
  const rowH = 24;
  const top = 8;
  const headH = rowH * WIZ_ROWS + 14;
  const width = cols * colW + (cols - 1) * gap;
  const height = top + headH + 34;
  const svg = svgEl("svg", { viewBox: `0 0 ${width} ${height}`, class: "wiz-svg", role: "img", width: String(Math.min(width, 340)) });

  let anyLost = false;
  let usedParity = false;
  let usedCopy = false;
  let currentCaption = "";

  disks.concat(spares).forEach((d, idx) => {
    const x = idx * (colW + gap);
    const isSpare = idx >= n;
    const isFailed = !isSpare && wizViz.failed.has(idx);
    const bodyCls = "wiz-disk-body" + (isSpare ? " wiz-disk-spare" : "") + (isFailed ? " wiz-disk-failed" : "");
    svg.appendChild(svgEl("rect", { x, y: top, width: colW, height: headH, rx: 7, class: bodyCls }));

    if (isSpare) {
      svg.appendChild(svgEl("text", { x: x + colW / 2, y: top + headH / 2 + 3, "text-anchor": "middle", class: "wiz-blk-text-muted" }, t("ui.raidWizard.spareTag")));
    } else if (level) {
      for (let r = 0; r < WIZ_ROWS; r++) {
        const b = wizBlock(level, n, r, idx);
        const order = r * n + idx;
        const by = top + 7 + r * rowH;
        const shown = wizViz.reveal === null || order < wizViz.reveal;
        const isNew = wizViz.reveal !== null && order === wizViz.reveal - 1;
        let cls = `wiz-blk wiz-blk-${b.kind}`;
        let textCls = `wiz-blk-text wiz-blk-text-${b.kind}`;
        const attrs = { x: x + 4, y: by, width: colW - 8, height: rowH - 4, rx: 4 };
        if (b.kind !== "parity") {
          const num = parseInt(b.label, 10) || 1;
          const fileIdx = Math.floor((num - 1) / WIZ_CHUNKS_PER_FILE) % WIZ_FILE_COLORS;
          attrs.style = `--c: var(--wiz-f${fileIdx})`;
        }
        if (!shown) {
          cls = "wiz-blk wiz-blk-empty";
          textCls = "wiz-blk-text wiz-blk-text-empty";
        } else if (isFailed) {
          const st = wizBlockStatus(level, n, r, idx, wizViz.failed);
          if (st === "lost") { cls += " wiz-blk-lost"; textCls += " wiz-blk-text-lost"; anyLost = true; }
          else { cls += " wiz-blk-rec"; textCls += " wiz-blk-text-rec"; if (b.kind === "parity" || level === "4" || level === "5" || level === "6") usedParity = true; else usedCopy = true; }
        }
        if (isNew) {
          cls += " wiz-blk-new";
          currentCaption = wizBlockDescription(level, b, d.name);
        }
        svg.appendChild(svgEl("rect", { ...attrs, class: cls }));
        if (shown) svg.appendChild(svgEl("text", { x: x + colW / 2, y: by + (rowH - 4) / 2 + 4, "text-anchor": "middle", class: textCls }, b.label));
      }
      if (isFailed) {
        svg.appendChild(svgEl("line", { x1: x + 5, y1: top + 5, x2: x + colW - 5, y2: top + headH - 5, class: "wiz-x" }));
        svg.appendChild(svgEl("line", { x1: x + colW - 5, y1: top + 5, x2: x + 5, y2: top + headH - 5, class: "wiz-x" }));
      }
      // Whole column is the click target for "fail this disk".
      const hit = svgEl("rect", { x, y: top, width: colW, height: headH + 30, fill: "transparent", class: "wiz-hit", tabindex: "0", role: "button" });
      hit.setAttribute("aria-label", t("ui.raidWizard.failToggle", { disk: d.name }));
      const toggle = () => {
        if (wizViz.timer) wizStopAnim();
        if (wizViz.failed.has(idx)) wizViz.failed.delete(idx); else wizViz.failed.add(idx);
        wizRenderDiagram();
      };
      hit.addEventListener("click", toggle);
      hit.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); toggle(); } });
      svg.appendChild(hit);
    }
    const name = (d.name || "").slice(0, Math.max(4, Math.floor(colW / 7)));
    svg.appendChild(svgEl("text", { x: x + colW / 2, y: top + headH + 14, "text-anchor": "middle", class: "wiz-disk-name" }, name));
    svg.appendChild(svgEl("text", { x: x + colW / 2, y: top + headH + 27, "text-anchor": "middle", class: "wiz-disk-size" }, (d.size || "").replace(" ", "")));
  });
  wizDiagramEl.appendChild(svg);

  if (!level) return;

  // Controls: animate a write / restore failed disks.
  const controls = document.createElement("div");
  controls.className = "wiz-viz-controls";
  const play = document.createElement("button");
  play.type = "button";
  play.className = "wiz-viz-btn";
  play.textContent = wizViz.timer ? t("ui.raidWizard.stopBtn") : t("ui.raidWizard.playBtn");
  play.addEventListener("click", wizPlayAnimation);
  controls.appendChild(play);
  if (wizViz.failed.size) {
    const reset = document.createElement("button");
    reset.type = "button";
    reset.className = "wiz-viz-btn";
    reset.textContent = t("ui.raidWizard.resetBtn");
    reset.addEventListener("click", () => { wizViz.failed.clear(); wizRenderDiagram(); });
    controls.appendChild(reset);
  }
  wizDiagramEl.appendChild(controls);

  // One status line: current write step, or the failure verdict, or a hint.
  const status = document.createElement("p");
  status.className = "wiz-viz-status";
  if (wizViz.timer) {
    status.textContent = currentCaption || t("ui.raidWizard.animStart");
  } else if (wizViz.failed.size) {
    if (anyLost) {
      status.textContent = t("ui.raidWizard.verdictLost");
      status.classList.add("bad");
    } else {
      const how = usedParity ? t("ui.raidWizard.howRebuildParity") : t("ui.raidWizard.howRebuildCopy");
      status.textContent = t("ui.raidWizard.verdictOk", { how });
      status.classList.add("good");
    }
  } else {
    status.textContent = t("ui.raidWizard.hintFail");
  }
  wizDiagramEl.appendChild(status);

  const legend = document.createElement("div");
  legend.className = "wiz-legend";
  const kinds = ["data"];
  if (["4", "5", "6"].includes(level)) kinds.push("parity");
  if (["1", "10"].includes(level)) kinds.push("mirror");
  for (const k of kinds) {
    const s = document.createElement("span");
    s.innerHTML = `<i class="wiz-swatch wiz-blk-${k}" style="--c: var(--wiz-f0)"></i>`;
    s.append(t(`ui.raidWizard.legend_${k}`));
    legend.appendChild(s);
  }
  wizDiagramEl.appendChild(legend);

  const how = document.createElement("p");
  how.className = "wiz-how";
  how.textContent = t(`ui.raidWizard.how_${level}`);
  wizDiagramEl.appendChild(how);
}

function wizRenderFacts() {
  wizFactsEl.innerHTML = "";
  const level = wizEffectiveLevel();
  const disks = wizSelectedDisks();
  if (!level || !disks.length) return;
  const info = wizRaidInfo(level, disks);
  const rows = [
    [t("ui.raidWizard.factUsable"), formatBytesIec(info.usable)],
    [t("ui.raidWizard.factRaw"), formatBytesIec(info.raw)],
    [t("ui.raidWizard.factEfficiency"), info.raw ? `${Math.round((info.usable / info.raw) * 100)}%` : "-"],
    [t("ui.raidWizard.factTolerance"),
      info.tolerance === 0 ? t("ui.raidWizard.toleranceNone")
        : level === "10" ? t("ui.raidWizard.tolerance10", { min: info.tolerance, max: info.maxTolerance })
        : String(info.tolerance)],
  ];
  if (wiz.spares.size) rows.push([t("ui.raidWizard.factSpares"), String(wiz.spares.size)]);
  for (const [k, v] of rows) {
    const li = document.createElement("li");
    const a = document.createElement("span");
    a.textContent = k;
    const b = document.createElement("strong");
    b.textContent = v;
    li.append(a, b);
    wizFactsEl.appendChild(li);
  }
}

// ---- step bodies ----------------------------------------------------
function wizDiskCard(disk, checked, onToggle) {
  const label = document.createElement("label");
  label.className = "wiz-disk" + (checked ? " selected" : "");
  const cb = document.createElement("input");
  cb.type = "checkbox";
  cb.checked = checked;
  cb.addEventListener("change", () => {
    label.classList.toggle("selected", cb.checked);
    onToggle(cb.checked);
  });
  const name = document.createElement("strong");
  name.textContent = disk.name;
  const size = document.createElement("span");
  size.textContent = disk.size;
  const meta = document.createElement("small");
  const tags = [];
  if (disk.transport === "usb") tags.push("USB");
  if (disk.transport === "raid") tags.push(t("ui.raidCreateDialog.arrayTag"));
  meta.textContent = [disk.model, ...tags].filter(Boolean).join(" · ");
  label.append(cb, name, size, meta);
  return label;
}

function wizRenderDisks() {
  wizDisksEl.innerHTML = "";
  for (const disk of wiz.free) {
    wizDisksEl.appendChild(wizDiskCard(disk, wiz.selected.has(disk.path), (on) => {
      if (on) wiz.selected.add(disk.path); else wiz.selected.delete(disk.path);
      wiz.spares.delete(disk.path);
      if (wiz.level && wizLevelBlocker(wiz.level, wizSelectedDisks())) wiz.level = null;
      wizRefresh();
    }));
  }
  raidCreateUsbWarning.style.display = wizSelectedDisks().some((d) => d.transport === "usb") ? "block" : "none";
}

function wizRenderLevels() {
  wizLevelsEl.innerHTML = "";
  const disks = wizSelectedDisks();
  for (const lvl of RAID_LEVEL_ORDER) {
    const blocker = wizLevelBlocker(lvl, disks);
    const card = document.createElement("button");
    card.type = "button";
    card.className = "wiz-level" + (wiz.level === lvl ? " selected" : "") + (blocker ? " disabled" : "");
    card.disabled = !!blocker;
    const head = document.createElement("strong");
    head.textContent = `RAID ${lvl}`;
    const desc = document.createElement("span");
    desc.textContent = t(`ui.raidWizard.levelDesc_${lvl}`);
    card.append(head, desc);
    const foot = document.createElement("small");
    if (blocker) {
      foot.textContent = blocker;
    } else {
      const info = wizRaidInfo(lvl, disks);
      foot.textContent = t("ui.raidWizard.levelFoot", { usable: formatBytesIec(info.usable), tol: info.tolerance });
    }
    card.appendChild(foot);
    card.addEventListener("click", () => {
      wiz.level = lvl;
      if (!RAID_REDUNDANT_LEVELS.has(lvl)) wiz.spares.clear();
      wizRefresh();
    });
    if (!blocker) {
      const preview = (lvl2) => () => { wiz.previewLevel = lvl2; wizRenderDiagram(); wizRenderFacts(); };
      const unpreview = () => { wiz.previewLevel = null; wizRenderDiagram(); wizRenderFacts(); };
      card.addEventListener("mouseenter", preview(lvl));
      card.addEventListener("focus", preview(lvl));
      card.addEventListener("mouseleave", unpreview);
      card.addEventListener("blur", unpreview);
    }
    wizLevelsEl.appendChild(card);
  }
}

function wizRenderOptions() {
  const redundant = RAID_REDUNDANT_LEVELS.has(wiz.level);
  document.getElementById("wiz-bitmap-block").style.display = redundant ? "" : "none";
  const spareHint = document.getElementById("wiz-spare-hint");
  wizSparesEl.innerHTML = "";
  const candidates = wiz.free.filter((d) => !wiz.selected.has(d.path) && d.transport !== "raid");
  if (!redundant) {
    spareHint.textContent = t("ui.raidWizard.spareUnsupported");
  } else if (!candidates.length) {
    spareHint.textContent = t("ui.raidWizard.spareNone");
  } else {
    spareHint.textContent = t("ui.raidWizard.spareHint");
    for (const disk of candidates) {
      wizSparesEl.appendChild(wizDiskCard(disk, wiz.spares.has(disk.path), (on) => {
        if (on) wiz.spares.add(disk.path); else wiz.spares.delete(disk.path);
        wizRefresh();
      }));
    }
  }
  document.getElementById("wiz-fs-row").style.display = document.getElementById("wiz-format").checked ? "" : "none";
}

function wizRenderSummary() {
  wizSummaryEl.innerHTML = "";
  const disks = wizSelectedDisks();
  if (!wiz.level || !disks.length) return;
  const info = wizRaidInfo(wiz.level, disks);
  const redundant = RAID_REDUNDANT_LEVELS.has(wiz.level);
  const rows = [
    [t("ui.raidWizard.sumLevel"), `RAID ${wiz.level}`],
    [t("ui.raidWizard.sumDisks"), disks.map((d) => d.name).join(", ")],
  ];
  if (wiz.spares.size) rows.push([t("ui.raidWizard.sumSpares"), Array.from(wiz.spares).map((p) => (wizDisk(p) || {}).name).join(", ")]);
  rows.push([t("ui.raidWizard.factUsable"), formatBytesIec(info.usable)]);
  const label = document.getElementById("wiz-label").value.trim();
  if (label) rows.push([t("ui.raidWizard.sumName"), label]);
  if (redundant) rows.push([t("ui.raidWizard.bitmapLabel"), document.getElementById("wiz-bitmap").checked ? t("ui.raidWizard.yes") : t("ui.raidWizard.no")]);
  rows.push([t("ui.raidWizard.sumFs"), document.getElementById("wiz-format").checked ? document.getElementById("wiz-fs").value : t("ui.raidWizard.sumNoFs")]);
  for (const [k, v] of rows) {
    const dt = document.createElement("dt");
    dt.textContent = k;
    const dd = document.createElement("dd");
    dd.textContent = v;
    wizSummaryEl.append(dt, dd);
  }
}

function wizStepValid(step) {
  if (step === 1) return wiz.selected.size >= 2;
  if (step === 2) return !!wiz.level && !wizLevelBlocker(wiz.level, wizSelectedDisks());
  return true;
}

function wizRefresh() {
  wiz.previewLevel = null;
  for (const sec of raidCreateForm.querySelectorAll(".wiz-main > section")) {
    sec.style.display = Number(sec.dataset.step) === wiz.step ? "" : "none";
  }
  for (const li of document.querySelectorAll("#wiz-steps li")) {
    const n = Number(li.dataset.step);
    li.classList.toggle("active", n === wiz.step);
    li.classList.toggle("done", n < wiz.step);
  }
  wizRenderDisks();
  if (wiz.step === 2) wizRenderLevels();
  if (wiz.step === 3) wizRenderOptions();
  if (wiz.step === 4) wizRenderSummary();
  wizRenderDiagram();
  wizRenderFacts();
  wizBackBtn.style.display = wiz.step > 1 ? "" : "none";
  wizNextBtn.style.display = wiz.step < 4 ? "" : "none";
  wizNextBtn.disabled = !wizStepValid(wiz.step);
  raidCreateSubmitBtn.style.display = wiz.step === 4 ? "" : "none";
  raidCreateSubmitBtn.disabled = !(wiz.step === 4 && document.getElementById("wiz-confirm").checked);
}

wizNextBtn.addEventListener("click", () => {
  if (!wizStepValid(wiz.step)) return;
  wiz.step += 1;
  wizRefresh();
});
wizBackBtn.addEventListener("click", () => {
  if (wiz.step > 1) wiz.step -= 1;
  wizRefresh();
});
document.getElementById("wiz-format").addEventListener("change", wizRefresh);
document.getElementById("wiz-bitmap").addEventListener("change", wizRefresh);
document.getElementById("wiz-confirm").addEventListener("change", wizRefresh);

addRaidBtn.addEventListener("click", async () => {
  raidCreateError.textContent = "";
  await fetchManageableDisks();
  // Only genuinely free disks are offered - a disk with a filesystem,
  // already mounted, or already a RAID member needs an explicit Wipe
  // first, same as any other destructive disk operation in this tool.
  // A free, STABLE array (no filesystem, not mounted, not mid-sync, not
  // degraded) is offered too - nested RAID is a supported mdadm pattern
  // and an array is just another block device to mdadm --create.
  wiz.free = (lastManageableDisksData || []).filter(
    (d) => !d.fstype && !d.mounted && !d.is_raid_member && !d.is_boot_disk && !(d.transport === "raid" && (d.is_syncing || d.is_degraded))
  );
  wiz.step = 1;
  wiz.selected = new Set();
  wiz.spares = new Set();
  wiz.level = null;
  document.getElementById("wiz-label").value = "";
  document.getElementById("wiz-bitmap").checked = true;
  document.getElementById("wiz-format").checked = true;
  document.getElementById("wiz-confirm").checked = false;
  raidCreateErrorHint.style.display = wiz.free.length ? "none" : "block";
  wizRefresh();
  raidCreateDialogEl.showModal();
});

raidCreateCancelBtn.addEventListener("click", () => raidCreateDialogEl.close());
raidCreateDialogEl.addEventListener("close", wizStopAnim);

raidCreateForm.addEventListener("submit", async (ev) => {
  ev.preventDefault();
  if (wiz.step !== 4 || !document.getElementById("wiz-confirm").checked) return;
  const devices = wizSelectedDisks().map((d) => d.path);
  const level = wiz.level;
  if (!devices.length || !level) return;
  const redundant = RAID_REDUNDANT_LEVELS.has(level);
  const payload = {
    devices,
    level,
    spares: redundant ? Array.from(wiz.spares) : [],
    bitmap: redundant && document.getElementById("wiz-bitmap").checked,
    label: document.getElementById("wiz-label").value.trim(),
    filesystem: document.getElementById("wiz-format").checked ? document.getElementById("wiz-fs").value : "",
  };

  raidCreateError.textContent = "";
  raidCreateSubmitBtn.disabled = true;
  try {
    const res = await fetch("/api/raid/create", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok || !data.success) {
      raidCreateError.textContent = apiErrorMessage(data, res);
      raidCreateSubmitBtn.disabled = false;
      return;
    }
    raidCreateDialogEl.close();
    showToast(t("msg.raidCreated", { name: data.name }));
    if (data.warnings && data.warnings.length) showToast(warningsText(data.warnings), true);
    await refresh();
    await loadRawDisks();
  } catch (err) {
    raidCreateError.textContent = t("msg.connectionErrorDetail", { detail: err.message });
    raidCreateSubmitBtn.disabled = false;
  }
});

async function loadRawDisks() {
  if (diskActionDialog.open) return;
  try {
    const res = await fetch("/api/disks/manageable");
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    renderRawDisks(data.disks || []);
  } catch (err) {
    emptyState(rawDisksContainer, t("msg.connectionErrorDetail", { detail: err.message }));
  }
}

function addCheckStatusButton(actions, d) {
  // Real report: this used to only be offered on genuinely free,
  // unformatted disks - a mounted or formatted-but-unmounted disk (by
  // far the common real-world state) had no way to check its SMART
  // health at all, for a disk OR an array. Offered everywhere now,
  // dispatching by transport inside checkRawDiskStatus already
  // (array vs plain disk).
  const checkBtn = document.createElement("button");
  checkBtn.type = "button";
  checkBtn.className = "link-btn";
  checkBtn.textContent = t("ui.rawDisks.checkBtn");
  checkBtn.addEventListener("click", () => checkRawDiskStatus(d, checkBtn));
  actions.appendChild(checkBtn);
}

// Real ask: besides temperature, what else can this show? The
// underlying attributes (reallocated/pending sectors, uncorrectable
// errors, command timeouts, the drive's own overall PASSED/FAILED
// self-assessment) were already being collected server-side the whole
// time (monitor.get_smart_health) - just never actually surfaced
// anywhere in the UI beyond a bare temperature. Shared between a
// single disk and a whole array's member list so both get the same
// depth of detail, not just the array's aggregated view.
const _SMART_ATTR_LABELS = {
  reallocated_sectors: "reallocatedSectors",
  reported_uncorrect: "reportedUncorrect",
  command_timeout: "commandTimeout",
  pending_sectors: "pendingSectors",
  offline_uncorrectable: "offlineUncorrectable",
  media_errors: "mediaErrors",
  percentage_used: "percentageUsed",
  critical_warning: "criticalWarning",
  unsafe_shutdowns: "unsafeShutdowns",
};
// These specific attributes being non-zero is itself the actual
// warning signal (a healthy drive reads 0 on all of them) - shown in
// the crit color rather than plain text so a real problem doesn't
// just blend into a wall of neutral numbers.
const _SMART_ATTR_BAD_ABOVE_ZERO = new Set([
  "reallocated_sectors", "reported_uncorrect", "command_timeout",
  "pending_sectors", "offline_uncorrectable", "media_errors", "critical_warning",
]);

function renderSmartDetail(container, data) {
  container.innerHTML = "";
  if (!data.available) {
    container.appendChild(Object.assign(document.createElement("p"), {
      className: "field-hint", textContent: data.error || t("ui.rawDisks.smartUnavailable", { name: data.name || "" }),
    }));
    return;
  }
  const dl = document.createElement("dl");
  dl.className = "facts";

  const addRow = (label, value, bad) => {
    const row = document.createElement("div");
    const dt = document.createElement("dt");
    dt.textContent = label;
    const dd = document.createElement("dd");
    dd.textContent = value;
    if (bad) dd.style.color = "var(--crit)";
    row.appendChild(dt);
    row.appendChild(dd);
    dl.appendChild(row);
  };

  if (data.passed !== null && data.passed !== undefined) {
    addRow(t("ui.smartDetail.overallHealth"), data.passed ? t("ui.smartDetail.passed") : t("ui.smartDetail.failed"), !data.passed);
  }
  if (data.temperature_c != null) addRow(t("ui.smartDetail.temperature"), t("ui.rawDisks.smartTemp", { temp: data.temperature_c }).trim());
  if (data.power_on_hours != null) addRow(t("ui.smartDetail.powerOnHours"), fmtHours(data.power_on_hours));

  const attrs = data.attributes || {};
  for (const [key, i18nKey] of Object.entries(_SMART_ATTR_LABELS)) {
    const value = attrs[key];
    if (value === null || value === undefined) continue;
    const bad = _SMART_ATTR_BAD_ABOVE_ZERO.has(key) && Number(value) > 0;
    addRow(t(`ui.smartDetail.${i18nKey}`), String(value), bad);
  }

  if (dl.children.length === 0) {
    container.appendChild(Object.assign(document.createElement("p"), {
      className: "field-hint", textContent: t("ui.rawDisks.smartUnavailable", { name: data.name || "" }),
    }));
    return;
  }
  container.appendChild(dl);
}

async function checkRawDiskStatus(disk, button) {
  if (disk.transport === "raid") {
    await checkRaidSmart(disk, button);
    return;
  }
  const originalText = button.textContent;
  button.disabled = true;
  button.textContent = t("ui.rawDisks.checking");
  try {
    const res = await fetch(`/api/disks/${encodeURIComponent(disk.name)}/smart`);
    const data = await res.json();
    raidSmartTitle.textContent = t("ui.smartDetail.titleFor", { name: disk.name });
    renderSmartDetail(raidSmartMembers, { ...data, name: disk.name });
    raidSmartDialog.showModal();
  } catch (err) {
    showToast(t("msg.connectionErrorDetail", { detail: err.message }), true);
  } finally {
    button.disabled = false;
    button.textContent = originalText;
  }
}

const raidSmartDialog = document.getElementById("raid-smart-dialog");
const raidSmartTitle = document.getElementById("raid-smart-title");
const raidSmartMembers = document.getElementById("raid-smart-members");
const raidSmartClose = document.getElementById("raid-smart-close");

// An array device itself has no S.M.A.R.T. data of its own - smartctl
// only ever knows about physical disks - so "Sprawdź stan" on an
// array used to just fail with a flat "no SMART data for md0" (his
// real report). This shows per-member temperature/health instead,
// which is the information actually being asked for, in a small
// dedicated dialog (his explicit ask) rather than a single-line toast
// that can't hold more than one disk's worth of info.
async function checkRaidSmart(array, button) {
  const originalText = button.textContent;
  button.disabled = true;
  button.textContent = t("ui.rawDisks.checking");
  try {
    const res = await fetch(`/api/raid/${encodeURIComponent(array.name)}/smart`);
    const data = await res.json();
    raidSmartTitle.textContent = t("ui.raidSmartDialog.titleFor", { array: array.name });
    raidSmartMembers.innerHTML = "";
    if (!data.available || !data.members || !data.members.length) {
      raidSmartMembers.appendChild(Object.assign(document.createElement("p"), {
        className: "field-hint", textContent: t("ui.rawDisks.smartUnavailable", { name: array.name }),
      }));
    } else {
      for (const member of data.members) {
        const wrap = document.createElement("div");
        wrap.className = "raid-repair-row";
        wrap.style.flexDirection = "column";
        wrap.style.alignItems = "stretch";
        const heading = document.createElement("span");
        heading.className = "mono";
        heading.style.fontWeight = "700";
        heading.textContent = member.name;
        wrap.appendChild(heading);
        const detail = document.createElement("div");
        renderSmartDetail(detail, member);
        wrap.appendChild(detail);
        raidSmartMembers.appendChild(wrap);
      }
    }
    raidSmartDialog.showModal();
  } catch (err) {
    showToast(t("msg.connectionErrorDetail", { detail: err.message }), true);
  } finally {
    button.disabled = false;
    button.textContent = originalText;
  }
}

raidSmartClose.addEventListener("click", () => raidSmartDialog.close());

function openDiskActionDialog(disk, kind) {
  diskActionState = { device: disk.path, name: disk.name, kind };
  diskActionError.textContent = "";
  diskActionConfirmInput.value = "";
  diskActionLabelInput.value = "";
  diskActionAutomountCheckbox.checked = true;
  diskActionDevice.textContent = `${disk.name} (${disk.size}, ${disk.model})`;

  if (kind === "format") {
    diskActionTitle.textContent = t("ui.diskActionDialog.formatTitle");
    diskActionFsRow.style.display = "block";
    diskActionLabelRow.style.display = "block";
    diskActionAutomountRow.style.display = "flex";
    diskActionConfirmRow.style.display = "block";
    diskActionWarning.textContent = t("ui.diskActionDialog.formatWarning");
    diskActionSubmitBtn.textContent = t("ui.diskActionDialog.formatBtn");
    diskActionSubmitBtn.classList.add("danger");
  } else if (kind === "mount") {
    // Non-destructive - never touches the disk's contents - so no
    // typed-disk-name confirmation (that's specifically for the
    // destructive actions) and no danger styling. The label IS
    // required here though, unlike format: his explicit preference
    // over the serial-number fallback (v0.13.6) - rather than every
    // un-labeled mount silently defaulting to something, this dialog
    // makes choosing one part of the action.
    diskActionTitle.textContent = t("ui.diskActionDialog.mountTitle");
    diskActionFsRow.style.display = "none";
    diskActionLabelRow.style.display = "block";
    diskActionAutomountRow.style.display = "none";
    diskActionConfirmRow.style.display = "none";
    diskActionWarning.textContent = "";
    diskActionSubmitBtn.textContent = t("ui.diskActionDialog.mountBtn");
    diskActionSubmitBtn.classList.remove("danger");
  } else {
    diskActionTitle.textContent = t("ui.diskActionDialog.wipeTitle");
    diskActionFsRow.style.display = "none";
    diskActionLabelRow.style.display = "none";
    diskActionAutomountRow.style.display = "none";
    diskActionConfirmRow.style.display = "block";
    diskActionWarning.textContent = t("ui.diskActionDialog.wipeWarning");
    diskActionSubmitBtn.textContent = t("ui.diskActionDialog.wipeBtn");
    diskActionSubmitBtn.classList.add("danger");
  }
  // No USB warning here (format/wipe of a single disk) - the real risk
  // (weaker I/O error handling, port stability) is specific to USB
  // disks *in a RAID array*, where one drive's hiccup can degrade the
  // whole array. A lone USB drive being formatted for ordinary
  // standalone use is completely normal and doesn't need a caveat -
  // that warning belongs in the RAID creation flow instead.
  diskActionConfirmLabel.textContent = t("ui.diskActionDialog.confirmLabel", { name: disk.name });
  diskActionSubmitBtn.disabled = !diskActionCanSubmit();
  diskActionDialog.showModal();
}

function diskActionCanSubmit() {
  if (!diskActionState) return false;
  const { name, kind } = diskActionState;
  // Label is purely cosmetic now (v0.14.4) - never required, since it
  // no longer determines the mount path (always /srv/<serial>).
  if (kind === "mount") return true;
  const nameConfirmed = diskActionConfirmInput.value.trim() === name;
  if (kind === "format") return nameConfirmed;
  return nameConfirmed; // wipe
}

diskActionConfirmInput.addEventListener("input", () => {
  diskActionSubmitBtn.disabled = !diskActionCanSubmit();
});

diskActionLabelInput.addEventListener("input", () => {
  diskActionSubmitBtn.disabled = !diskActionCanSubmit();
});

diskActionCancel.addEventListener("click", () => diskActionDialog.close());

diskActionForm.addEventListener("submit", async (ev) => {
  ev.preventDefault();
  if (!diskActionCanSubmit()) return;
  const { name, kind } = diskActionState;
  diskActionError.textContent = "";
  diskActionSubmitBtn.disabled = true;
  try {
    let url, body;
    if (kind === "format") {
      url = `/api/disks/${encodeURIComponent(name)}/format`;
      body = { filesystem: diskActionFsSelect.value, label: diskActionLabelInput.value.trim(), auto_mount: diskActionAutomountCheckbox.checked };
    } else if (kind === "mount") {
      url = `/api/disks/${encodeURIComponent(name)}/mount`;
      body = { label: diskActionLabelInput.value.trim() };
    } else {
      url = `/api/disks/${encodeURIComponent(name)}/wipe`;
      body = undefined;
    }
    const res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: body ? JSON.stringify(body) : undefined,
    });
    const data = await res.json();
    if (!res.ok || !data.success) {
      diskActionError.textContent = apiErrorMessage(data, res);
      diskActionSubmitBtn.disabled = false;
      return;
    }
    diskActionDialog.close();
    if (kind === "format") {
      const successMsg = t("ui.diskActionDialog.formatSuccess", { name });
      const mountMsg = data.mount_point ? " " + t("ui.diskActionDialog.mountedAt", { path: data.mount_point }) : "";
      const warnMsg = data.warnings && data.warnings.length ? " " + warningsText(data.warnings) : "";
      showToast(successMsg + mountMsg + warnMsg, Boolean(warnMsg));
    } else if (kind === "mount") {
      showToast(t("msg.mountedDisk", { name, path: data.mount_point }));
    } else {
      showToast(t("ui.diskActionDialog.wipeSuccess", { name }));
    }
    await loadRawDisks();
    await refresh();
  } catch (err) {
    diskActionError.textContent = t("msg.connectionErrorDetail", { detail: err.message });
    diskActionSubmitBtn.disabled = false;
  }
});

// --------------------------------------------------------------------
// Users
// --------------------------------------------------------------------

const usersContainer = document.getElementById("users-container");
const userRowTemplate = document.getElementById("user-row-template");
const addUserDialog = document.getElementById("add-user-dialog");
const addUserForm = document.getElementById("add-user-form");
const addUserBtn = document.getElementById("add-user-btn");
const addUserCancel = document.getElementById("add-user-cancel");
const addUserError = document.getElementById("add-user-error");
const groupsChecklist = document.getElementById("groups-checklist");
const dialogTitle = document.getElementById("user-dialog-title");
const usernameLabel = document.getElementById("username-label");
const passwordLabel = document.getElementById("password-label");
const usernameInput = document.getElementById("new-username");
const usernamePreview = document.getElementById("username-preview");
const passwordInput = document.getElementById("new-password");
const submitBtn = document.getElementById("add-user-submit");

let knownGroups = [];
let editingUsername = null; // null = create mode, otherwise the account being edited

function renderUsers(usersList) {
  usersContainer.innerHTML = "";
  if (!usersList.length) {
    emptyState(usersContainer, t("msg.empty.users"));
    return;
  }
  const table = document.createElement("table");
  table.innerHTML = `<thead><tr><th>${t("ui.users.colUser")}</th><th>${t("ui.users.colSmb")}</th><th>${t("ui.users.colGroups")}</th><th></th></tr></thead>`;
  const tbody = document.createElement("tbody");
  for (const u of usersList) {
    const row = userRowTemplate.content.cloneNode(true);
    window.i18n.applyTranslations(row);
    const displayName = u.display_name || u.username;
    const nameEl = row.querySelector(".display-name");
    nameEl.textContent = displayName;
    // The system account name almost always differs from the display
    // name (Polish characters and capitalization get normalized away),
    // so showing it as a permanent second line was really "always show
    // it" in practice - useful when troubleshooting (SSH, file
    // ownership, smbpasswd), not useful to see on every page load.
    nameEl.title = t("msg.accountLabel", { username: u.username });

    const smbPill = row.querySelector(".smb-cell .pill");
    if (!u.has_smb) {
      smbPill.textContent = t("msg.no");
      smbPill.classList.add("pill-neutral");
    } else if (u.smb_disabled) {
      smbPill.textContent = t("ui.users.smbDisabledPill");
      smbPill.classList.add("pill-warn");
    } else {
      smbPill.textContent = t("msg.yes");
      smbPill.classList.add("pill-ok");
    }

    row.querySelector(".groups").textContent = u.groups && u.groups.length ? u.groups.join(", ") : "\u2013";

    row.querySelector(".edit-btn").addEventListener("click", () => openUserDialog("edit", u));

    const toggleActiveBtn = row.querySelector(".toggle-active-btn");
    if (!u.has_smb) {
      toggleActiveBtn.remove();
    } else if (u.smb_disabled) {
      toggleActiveBtn.textContent = t("ui.users.enableBtn");
      toggleActiveBtn.addEventListener("click", () => enableUser(u.username, displayName));
    } else {
      toggleActiveBtn.textContent = t("ui.users.disableBtn");
      toggleActiveBtn.addEventListener("click", () => disableUser(u.username, displayName));
    }

    row.querySelector(".delete-btn").addEventListener("click", () => deleteUser(u.username, displayName));

    tbody.appendChild(row);
  }
  table.appendChild(tbody);
  usersContainer.appendChild(table);
}

function renderGroupsChecklist(groups, checkedNames) {
  knownGroups = groups;
  const checked = new Set(checkedNames || []);
  groupsChecklist.innerHTML = "";
  if (!groups.length) {
    const p = document.createElement("p");
    p.className = "empty-state";
    p.textContent = t("ui.addUserDialog.noGroupsHint");
    groupsChecklist.appendChild(p);
    return;
  }
  for (const g of groups) {
    const label = document.createElement("label");
    label.className = "inline";
    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.value = g.name;
    cb.name = "group";
    cb.checked = checked.has(g.name);
    label.appendChild(cb);
    label.append(` ${g.name}`);
    groupsChecklist.appendChild(label);
  }
}

let lastKnownGroupsData = [];
let lastKnownUsersData = [];

async function loadUsers() {
  if (addUserDialog.open) return; // don't rebuild the table under an open form
  try {
    const res = await fetch("/api/users");
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    lastKnownUsersData = data.users || [];
    renderUsers(lastKnownUsersData);
    lastKnownGroupsData = data.groups || [];
    renderGroupsChecklist(lastKnownGroupsData);
    // The shares summary lists every known user (see
    // renderPermissionsSummary) - loadShares() and loadUsers() poll on
    // independent timers, so whichever finishes first would otherwise
    // render with a stale/empty user list until its own next 20s cycle.
    // Re-render shares here too, using whatever share data is already
    // available, so it's never more than one of these two calls behind.
    if (lastSharesData.length) renderShares(lastSharesData);
  } catch (err) {
    emptyState(usersContainer, t("msg.loadErrorUsers", { detail: err.message }));
  }
}

function updateUsernamePreview() {
  if (editingUsername) return; // preview only makes sense while naming a new account
  const raw = usernameInput.value.trim();
  if (!raw) {
    usernamePreview.textContent = "";
    return;
  }
  const resolved = raw.toLowerCase();
  usernamePreview.textContent = resolved === raw
    ? ""
    : t("ui.addUserDialog.accountPreview", { account: resolved, raw });
}
usernameInput.addEventListener("input", updateUsernamePreview);

function openUserDialog(mode, user) {
  addUserForm.reset();
  addUserError.textContent = "";
  usernamePreview.textContent = "";

  if (mode === "edit") {
    editingUsername = user.username;
    dialogTitle.textContent = t("ui.addUserDialog.titleEdit", { name: user.display_name || user.username });
    usernameLabel.querySelector(".label-text").textContent = t("ui.addUserDialog.usernameLabelEdit");
    usernameInput.value = user.display_name || user.username;
    usernameInput.disabled = false; // still editable - it's just the display name now
    usernamePreview.textContent = t("ui.addUserDialog.accountFixedPreview", { account: user.username });
    passwordLabel.querySelector(".label-text").textContent = t("ui.addUserDialog.passwordLabelEdit");
    passwordInput.required = false;
    passwordInput.placeholder = t("ui.addUserDialog.passwordPlaceholderEdit");
    renderGroupsChecklist(lastKnownGroupsData, user.groups);
    submitBtn.textContent = t("ui.addUserDialog.saveBtn");
  } else {
    editingUsername = null;
    dialogTitle.textContent = t("ui.addUserDialog.titleNew");
    usernameLabel.querySelector(".label-text").textContent = t("ui.addUserDialog.usernameLabelNew");
    usernameInput.disabled = false;
    passwordLabel.querySelector(".label-text").textContent = t("ui.addUserDialog.passwordLabelNew");
    passwordInput.required = true;
    passwordInput.placeholder = "";
    renderGroupsChecklist(lastKnownGroupsData);
    submitBtn.textContent = t("ui.addUserDialog.createBtn");
  }

  addUserDialog.showModal();
}

addUserBtn.addEventListener("click", () => openUserDialog("create"));
addUserCancel.addEventListener("click", () => addUserDialog.close());

addUserForm.addEventListener("submit", async (ev) => {
  ev.preventDefault();
  addUserError.textContent = "";

  const nameField = usernameInput.value.trim();
  const password = passwordInput.value;
  const newGroupName = document.getElementById("new-group-name").value.trim();

  const groups = Array.from(groupsChecklist.querySelectorAll("input[name='group']:checked")).map((cb) => cb.value);
  if (newGroupName) groups.push(newGroupName);

  let confirmMsg, url, body;
  if (editingUsername) {
    confirmMsg = t("msg.confirmSaveUser", { name: editingUsername });
    url = `/api/users/${encodeURIComponent(editingUsername)}/update`;
    body = { display_name: nameField, groups, password };
  } else {
    const resolvedAccount = nameField.toLowerCase();
    const accountNote = resolvedAccount !== nameField ? t("msg.accountNote", { account: resolvedAccount }) : "";
    confirmMsg = t("msg.confirmCreateUser", { name: nameField, note: accountNote });
    url = "/api/users/create";
    body = { username: nameField, password, groups };
  }
  if (!(await confirmDialog(confirmMsg))) return;

  submitBtn.disabled = true;
  try {
    const res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await res.json();
    if (!res.ok || !data.success) {
      let text = apiErrorMessage(data, res);
      if (data.note_code) text += " " + window.i18n.noteText(data.note_code);
      addUserError.textContent = text;
      return;
    }
    addUserDialog.close();
    await loadUsers();
    await loadSshKeys();
  } catch (err) {
    addUserError.textContent = t("msg.connectionErrorDetail", { detail: err.message });
  } finally {
    submitBtn.disabled = false;
  }
});

async function disableUser(username, displayName) {
  if (!(await confirmDialog(t("msg.confirmDisableUser", { name: displayName })))) return;
  try {
    const res = await fetch(`/api/users/${encodeURIComponent(username)}/disable`, { method: "POST" });
    const data = await res.json();
    if (!res.ok || !data.success) {
      showToast(apiErrorMessage(data, res), true);
      return;
    }
    await loadUsers();
  } catch (err) {
    showToast(t("msg.connectionErrorDetail", { detail: err.message }), true);
  }
}

async function enableUser(username, displayName) {
  try {
    const res = await fetch(`/api/users/${encodeURIComponent(username)}/enable`, { method: "POST" });
    const data = await res.json();
    if (!res.ok || !data.success) {
      showToast(apiErrorMessage(data, res), true);
      return;
    }
    await loadUsers();
  } catch (err) {
    showToast(t("msg.connectionErrorDetail", { detail: err.message }), true);
  }
}

async function deleteUser(username, displayName) {
  const confirmed = await confirmDialog(t("msg.confirmDeleteUser", { name: displayName, username }), { danger: true });
  if (!confirmed) return;
  try {
    const res = await fetch(`/api/users/${encodeURIComponent(username)}/delete`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ remove_home: false }),
    });
    const data = await res.json();
    if (!res.ok || !data.success) {
      showToast(apiErrorMessage(data, res), true);
      return;
    }
    if (data.note_code) showToast(window.i18n.noteText(data.note_code), true);
    await loadUsers();
    await loadSshKeys();
  } catch (err) {
    showToast(t("msg.connectionErrorDetail", { detail: err.message }), true);
  }
}

// --------------------------------------------------------------------
// Groups (general system groups - NOT <share>_access groups, which
// stay auto-managed from the Shares tab and never appear here)
// --------------------------------------------------------------------

const groupsContainer = document.getElementById("groups-container");
const groupRowTemplate = document.getElementById("group-row-template");
const addGroupBtn = document.getElementById("add-group-btn");
const groupDialog = document.getElementById("group-dialog");
const groupForm = document.getElementById("group-form");
const groupCancel = document.getElementById("group-cancel");
const groupError = document.getElementById("group-error");
const groupNameInput = document.getElementById("new-group-dialog-name");
const groupSubmitBtn = document.getElementById("group-submit");

const groupMembersDialog = document.getElementById("group-members-dialog");
const groupMembersForm = document.getElementById("group-members-form");
const groupMembersCancel = document.getElementById("group-members-cancel");
const groupMembersError = document.getElementById("group-members-error");
const groupMembersGroupName = document.getElementById("group-members-group-name");
const groupMembersChecklist = document.getElementById("group-members-checklist");
const groupMembersSubmitBtn = document.getElementById("group-members-submit");
let editingGroupName = null;

// Members are shown as chips: x removes one directly, "+ Add" swaps in
// a picker of the users NOT yet in the group. Both go through the same
// members endpoint the Edit dialog uses (it applies only the diff).
let isEditingGroupMember = false; // keeps loadGroups() from rebuilding the table under an open picker

async function setGroupMembers(groupName, usernames) {
  try {
    const res = await fetch(`/api/groups/${encodeURIComponent(groupName)}/members`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ usernames }),
    });
    const data = await res.json();
    if (!res.ok || !data.success) {
      showToast(apiErrorMessage(data, res), true);
    }
  } catch (err) {
    showToast(t("msg.connectionErrorDetail", { detail: err.message }), true);
  }
  isEditingGroupMember = false;
  await loadGroups();
  await loadUsers();
}

function memberDisplayName(username) {
  const u = lastKnownUsersData.find((x) => x.username === username);
  return (u && u.display_name) || username;
}

function renderMemberChips(cell, group) {
  cell.textContent = "";
  const members = group.members || [];
  const wrap = document.createElement("div");
  wrap.className = "member-chips";
  if (!members.length) {
    const none = document.createElement("span");
    none.className = "member-none";
    none.textContent = t("ui.groups.noMembers");
    wrap.appendChild(none);
  }
  for (const username of members) {
    const chip = document.createElement("span");
    chip.className = "member-chip";
    chip.title = username;
    const label = document.createElement("span");
    label.textContent = memberDisplayName(username);
    const x = document.createElement("button");
    x.type = "button";
    x.className = "member-chip-x";
    x.textContent = "\u00d7";
    x.title = t("ui.groups.removeMemberTitle", { user: username });
    x.setAttribute("aria-label", x.title);
    x.addEventListener("click", () => setGroupMembers(group.name, members.filter((m) => m !== username)));
    chip.append(label, x);
    wrap.appendChild(chip);
  }
  const candidates = lastKnownUsersData.filter((u) => !members.includes(u.username));
  if (candidates.length) {
    const add = document.createElement("button");
    add.type = "button";
    add.className = "member-chip member-chip-add";
    add.textContent = t("ui.groups.addMemberBtn");
    add.addEventListener("click", () => {
      isEditingGroupMember = true;
      const select = document.createElement("select");
      select.className = "member-picker";
      const placeholder = document.createElement("option");
      placeholder.value = "";
      placeholder.textContent = t("ui.groups.pickUser");
      select.appendChild(placeholder);
      for (const u of candidates) {
        const opt = document.createElement("option");
        opt.value = u.username;
        opt.textContent = u.display_name || u.username;
        select.appendChild(opt);
      }
      select.addEventListener("change", () => {
        if (select.value) setGroupMembers(group.name, members.concat(select.value));
      });
      select.addEventListener("blur", () => {
        // Picker abandoned without choosing: put the "+ Add" chip back.
        if (!select.value) { isEditingGroupMember = false; select.replaceWith(add); }
      });
      add.replaceWith(select);
      select.focus();
    });
    wrap.appendChild(add);
  }
  cell.appendChild(wrap);
}

function renderGroups(groupsList) {
  groupsContainer.innerHTML = "";
  if (!groupsList.length) {
    emptyState(groupsContainer, t("msg.empty.groups"));
    return;
  }
  const table = document.createElement("table");
  table.innerHTML = `<thead><tr><th>${t("ui.groups.colName")}</th><th>${t("ui.groups.colMembers")}</th><th></th></tr></thead>`;
  const tbody = document.createElement("tbody");
  for (const g of groupsList) {
    const row = groupRowTemplate.content.cloneNode(true);
    window.i18n.applyTranslations(row);
    row.querySelector(".display-name").textContent = g.name;
    renderMemberChips(row.querySelector(".members"), g);
    row.querySelector(".edit-members-btn").addEventListener("click", () => openGroupMembersDialog(g));
    row.querySelector(".delete-btn").addEventListener("click", () => deleteGroup(g));
    tbody.appendChild(row);
  }
  table.appendChild(tbody);
  groupsContainer.appendChild(table);
}

async function loadGroups() {
  if (groupDialog.open || groupMembersDialog.open || isEditingGroupMember) return;
  try {
    const res = await fetch("/api/groups");
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    renderGroups(data.groups || []);
  } catch (err) {
    emptyState(groupsContainer, t("msg.loadErrorGroups", { detail: err.message }));
  }
}

addGroupBtn.addEventListener("click", () => {
  groupForm.reset();
  groupError.textContent = "";
  groupDialog.showModal();
});
groupCancel.addEventListener("click", () => groupDialog.close());

groupForm.addEventListener("submit", async (ev) => {
  ev.preventDefault();
  groupError.textContent = "";
  const name = groupNameInput.value.trim();

  // Validated here first, before the confirm dialog even shows - a
  // real report: an obviously-invalid name (bad characters) still
  // triggered "create group X?" and only rejected it *after*
  // confirming, which reads backwards. The browser's own pattern
  // attribute on the input should normally catch this before the
  // submit event even fires, but checking again here doesn't rely on
  // that alone holding in every browser/path a submit can happen -
  // it's the same regex the server itself enforces.
  if (!/^[a-z_][a-z0-9_-]{0,31}$/.test(name)) {
    groupError.textContent = t("err.users.invalid_group_name", { group: name });
    return;
  }

  if (!(await confirmDialog(t("msg.confirmCreateGroup", { name })))) return;

  groupSubmitBtn.disabled = true;
  try {
    const res = await fetch("/api/groups/create", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name }),
    });
    const data = await res.json();
    if (!res.ok || !data.success) {
      groupError.textContent = apiErrorMessage(data, res);
      return;
    }
    groupDialog.close();
    await loadGroups();
    await loadUsers(); // the new group should show up in the user-edit checklist too
  } catch (err) {
    groupError.textContent = t("msg.connectionErrorDetail", { detail: err.message });
  } finally {
    groupSubmitBtn.disabled = false;
  }
});

async function deleteGroup(group) {
  // Proactive warning, same reasoning as unmountDisk's: deleting a
  // user is comparatively painless (their access just goes away, see
  // remove_user_from_all_shares's cleanup), but deleting a GROUP that
  // still has members and/or share grants takes everyone in it down
  // at once - worth surfacing before the confirm, not just letting
  // groupdel silently drop it. Uses already-loaded data (lastSharesData)
  // as a convenience only - the backend doesn't hard-block this (unlike
  // disk unmount) since losing group-based access is a normal,
  // reversible consequence of deleting a group, not a data-integrity
  // risk the way a dangling share mount point would be.
  const name = group.name;
  let message = t("msg.confirmDeleteGroup", { name });
  const memberCount = (group.members || []).length;
  const affectedShares = lastSharesData
    .filter((s) => s.group_grants && Object.prototype.hasOwnProperty.call(s.group_grants, name))
    .map((s) => s.name);
  if (memberCount || affectedShares.length) {
    message += " " + t("msg.deleteGroupWarning", {
      count: memberCount,
      shares: affectedShares.length ? affectedShares.join(", ") : t("msg.deleteGroupWarningNoShares"),
    });
  }

  if (!(await confirmDialog(message, { danger: true }))) return;
  try {
    const res = await fetch(`/api/groups/${encodeURIComponent(name)}/delete`, { method: "POST" });
    const data = await res.json();
    if (!res.ok || !data.success) {
      showToast(apiErrorMessage(data, res), true);
      return;
    }
    await loadGroups();
    await loadUsers();
  } catch (err) {
    showToast(t("msg.connectionErrorDetail", { detail: err.message }), true);
  }
}

function openGroupMembersDialog(group) {
  editingGroupName = group.name;
  groupMembersError.textContent = "";
  groupMembersGroupName.textContent = group.name;
  const currentMembers = new Set(group.members || []);
  groupMembersChecklist.innerHTML = "";
  if (!lastKnownUsersData.length) {
    const p = document.createElement("p");
    p.className = "empty-state";
    p.textContent = t("ui.groupMembersDialog.noUsersHint");
    groupMembersChecklist.appendChild(p);
  } else {
    for (const u of lastKnownUsersData) {
      const label = document.createElement("label");
      label.className = "inline";
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.value = u.username;
      cb.name = "member";
      cb.checked = currentMembers.has(u.username);
      label.appendChild(cb);
      label.append(` ${u.display_name || u.username}`);
      groupMembersChecklist.appendChild(label);
    }
  }
  groupMembersDialog.showModal();
}

groupMembersCancel.addEventListener("click", () => groupMembersDialog.close());

groupMembersForm.addEventListener("submit", async (ev) => {
  ev.preventDefault();
  groupMembersError.textContent = "";
  const usernames = Array.from(groupMembersChecklist.querySelectorAll('input[name="member"]:checked')).map((cb) => cb.value);

  groupMembersSubmitBtn.disabled = true;
  try {
    const res = await fetch(`/api/groups/${encodeURIComponent(editingGroupName)}/members`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ usernames }),
    });
    const data = await res.json();
    if (!res.ok || !data.success) {
      groupMembersError.textContent = apiErrorMessage(data, res);
      return;
    }
    groupMembersDialog.close();
    await loadGroups();
    await loadUsers();
  } catch (err) {
    groupMembersError.textContent = t("msg.connectionErrorDetail", { detail: err.message });
  } finally {
    groupMembersSubmitBtn.disabled = false;
  }
});

loadGroups();
setInterval(loadGroups, REFRESH_MS);

// --------------------------------------------------------------------
// Shares
// --------------------------------------------------------------------

const sharesContainer = document.getElementById("shares-container");
const shareRowTemplate = document.getElementById("share-row-template");
const shareDialog = document.getElementById("share-dialog");
const shareForm = document.getElementById("share-form");
const addShareBtn = document.getElementById("add-share-btn");
const shareCancel = document.getElementById("share-cancel");
const shareError = document.getElementById("share-error");
const shareDialogTitle = document.getElementById("share-dialog-title");
const shareNameInput = document.getElementById("share-name");
const sharePathPreview = document.getElementById("share-path-preview");
const shareLocationRow = document.getElementById("share-location-row");
const shareLocationSelect = document.getElementById("share-location");
const shareRecoverableDirsRow = document.getElementById("share-recoverable-dirs-row");
const shareRecoverableDirsHint = document.getElementById("share-recoverable-dirs-hint");
const shareRecoverableDirsList = document.getElementById("share-recoverable-dirs-list");
const shareCommentInput = document.getElementById("share-comment");
const sharePermissionsList = document.getElementById("share-permissions-list");
const shareGroupGrantsList = document.getElementById("share-group-grants-list");
const shareAddPersonBtn = document.getElementById("share-add-person-btn");
const shareAddGroupBtn = document.getElementById("share-add-group-btn");
const shareSubmitBtn = document.getElementById("share-submit");

let editingShareName = null;
let lastSharesData = [];

function summarizeGrantedAccess(permissions, groupGrants) {
  const groupEntries = Object.entries(groupGrants || {}).map(
    ([group, level]) => `@${group} (${level === "rw" ? t("ui.shares.permSummaryRw") : t("ui.shares.permSummaryRo")})`
  );
  const userEntries = Object.entries(permissions || {}).map(([user, level]) => {
    const u = lastKnownUsersData.find((x) => x.username === user);
    const label = u ? (u.display_name || u.username) : user;
    return `${label} (${level === "rw" ? t("ui.shares.permSummaryRw") : t("ui.shares.permSummaryRo")})`;
  });
  const entries = [...groupEntries, ...userEntries];
  return entries.length ? entries.join(", ") : t("ui.shares.noAccess");
}

function renderPermissionsSummary(container, permissions, groupGrants) {
  container.innerHTML = "";
  const perms = permissions || {};
  const grants = groupGrants || {};

  function levelInfo(level) {
    if (level === "rw") return { text: t("ui.shares.permSummaryRw"), cls: "perm-rw" };
    if (level === "ro") return { text: t("ui.shares.permSummaryRo"), cls: "perm-ro" };
    return { text: t("ui.shares.permSummaryNa"), cls: "perm-na" };
  }

  function appendTag(label, level) {
    const info = levelInfo(level);
    const span = document.createElement("span");
    span.className = `perm-tag ${info.cls}`;
    span.textContent = `${label} (${info.text})`;
    container.appendChild(span);
  }

  for (const [group, level] of Object.entries(grants)) {
    appendTag(`@${group}`, level);
  }
  // Only people/groups with an explicit entry show here - matches the
  // create/edit dialog's own "+Add" lists (only shows who was
  // consciously granted something), not every known user tagged NA.
  for (const [username, level] of Object.entries(perms)) {
    const u = lastKnownUsersData.find((x) => x.username === username);
    appendTag(u ? (u.display_name || u.username) : username, level);
  }

  if (!container.children.length) {
    container.textContent = t("ui.shares.noAccess");
  }
}

function groupNameForShare(sharePath) {
  // Longest-prefix match against known share locations (system /srv
  // plus any disk/array currently mounted under it) - whichever
  // location's path the share's own path actually falls under. The
  // system disk ("/srv" itself) only counts as a match when the share
  // is a DIRECT child (no extra path segment in between) - otherwise
  // "/srv" as a bare prefix would wrongly swallow every nested,
  // disk-backed path too (a real bug this fix caught: a share under
  // an unrecognized disk's own subdirectory was matching "/srv" as a
  // prefix and showing as the system disk).
  let best = null;
  for (const loc of lastShareLocationsData) {
    const isMatch = sharePath === loc.path || sharePath.startsWith(loc.path + "/");
    if (!isMatch) continue;
    if (loc.disk === null) {
      const remainder = sharePath.slice(loc.path.length + 1);
      if (remainder.includes("/")) continue; // nested deeper than a direct child - not really "the system disk"
    }
    if (!best || loc.path.length > best.path.length) best = loc;
  }
  if (best && best.disk) return { name: best.label || best.disk, warning: false };
  if (best) return { name: t("ui.shares.groupSystemDisk"), warning: false };

  // No mounted location matched at all. Before assuming this is just
  // an unrecognized path, check whether the raw identifier segment
  // actually matches a REAL disk this tool knows about that's simply
  // not mounted right now (list_share_locations only ever includes
  // MOUNTED locations, by design - it has to, for creating new shares
  // - but that means it can't distinguish "never existed" from
  // "exists, just currently unmounted"). A real report: shares were
  // silently still pointing at a disk that had gone unmounted, likely
  // from outside this tool entirely (a USB drive not ready at boot is
  // a common way this happens) - nothing on this tab said so before.
  const relative = sharePath.startsWith("/srv/") ? sharePath.slice(5) : sharePath;
  const segments = relative.split("/").filter(Boolean);
  if (segments.length > 1) {
    const identifier = segments[0];
    const knownDisk = lastManageableDisksData.find((d) => d.serial === identifier || d.name === identifier);
    if (knownDisk && !knownDisk.mounted) {
      return { name: t("ui.shares.groupDiskUnmounted", { disk: knownDisk.label || knownDisk.name }), warning: true };
    }
    return { name: identifier, warning: false };
  }
  return { name: t("ui.shares.groupSystemDisk"), warning: false };
}

function renderShareQuota(el, q) {
  if (!q || !q.limit_bytes) return;
  const used = q.used_bytes || 0;
  const pct = Math.min(100, Math.round((used / q.limit_bytes) * 100));
  el.style.display = "block";
  el.querySelector(".share-quota-text").textContent = t("ui.shares.quotaLine", {
    used: formatBytesIec(used),
    limit: formatBytesIec(q.limit_bytes),
  });
  const fill = el.querySelector(".usage-bar-fill");
  fill.style.width = pct + "%";
  fill.classList.add(pct >= 90 ? "warning" : "ok");
}

function buildShareTable(shares) {
  const table = document.createElement("table");
  table.className = "share-group-table";
  // Fixed, identical column proportions across every group's table -
  // otherwise each <table> auto-sizes its own columns from its own
  // rows (a real report: SDA's single-row table and KOTY's six-row
  // one, with much more Access-tag content, ended up with visibly
  // different Share/Comment widths even with no long comment anywhere
  // - it was never really about comment length, auto layout just
  // reacts to whatever's widest in that specific table).
  table.innerHTML = `
    <colgroup>
      <col style="width: 30%;">
      <col style="width: 14%;">
      <col style="width: 42%;">
      <col style="width: 14%;">
    </colgroup>
    <thead><tr><th>${t("ui.shares.colShare")}</th><th>${t("ui.shares.colComment")}</th><th>${t("ui.shares.colAccess")}</th><th></th></tr></thead>`;
  const tbody = document.createElement("tbody");
  for (const sh of shares) {
    const row = shareRowTemplate.content.cloneNode(true);
    window.i18n.applyTranslations(row);
    const shareLabel = (sh.display_name || sh.name) + (sh.managed ? "" : t("ui.shares.notManagedSuffix"));
    const shareNameEl = row.querySelector(".display-name");
    shareNameEl.textContent = shareLabel;
    shareNameEl.title = shareLabel;
    const pathEl = row.querySelector(".path");
    pathEl.textContent = sh.path;
    pathEl.title = sh.path;
    const commentEl = row.querySelector(".comment");
    commentEl.textContent = sh.comment || "\u2013";
    if (sh.comment) commentEl.title = sh.comment;
    renderPermissionsSummary(row.querySelector(".share-users"), sh.permissions, sh.group_grants);
    renderShareQuota(row.querySelector(".share-quota"), sh.quota);

    const editBtn = row.querySelector(".edit-btn");
    const deleteBtn = row.querySelector(".delete-btn");
    if (sh.managed) {
      editBtn.addEventListener("click", () => openShareDialog("edit", sh));
      deleteBtn.addEventListener("click", () => deleteShare(sh.name));
    } else {
      // shares defined directly in the main smb.conf (not by this tool)
      // aren't safe to rewrite through the managed-file mechanism
      editBtn.remove();
      deleteBtn.remove();
    }

    tbody.appendChild(row);
  }
  table.appendChild(tbody);
  return table;
}

const SHARE_GROUP_COLLAPSE_THRESHOLD = 5;

function renderShares(sharesList) {
  sharesContainer.innerHTML = "";
  if (!sharesList.length) {
    emptyState(sharesContainer, t("msg.empty.shares"));
    return;
  }

  // Grouped by backing disk/array (his want) - a group only gets a
  // collapse toggle once it's actually big enough to be worth
  // collapsing (>5 shares); smaller groups just show as a plain
  // heading + table, no affordance to hide something that short.
  const groups = new Map();
  for (const sh of sharesList) {
    const { name, warning } = groupNameForShare(sh.path);
    if (!groups.has(name)) groups.set(name, { shares: [], warning: false });
    const g = groups.get(name);
    g.shares.push(sh);
    g.warning = g.warning || warning;
  }

  for (const [groupName, { shares, warning }] of groups) {
    const section = document.createElement("section");
    section.className = "share-group";
    const headingText = `${groupName} (${shares.length})`;

    if (shares.length > SHARE_GROUP_COLLAPSE_THRESHOLD) {
      const details = document.createElement("details");
      details.open = true;
      const summary = document.createElement("summary");
      summary.textContent = headingText;
      if (warning) summary.classList.add("share-group-warning");
      details.appendChild(summary);
      details.appendChild(buildShareTable(shares));
      section.appendChild(details);
    } else {
      const heading = document.createElement("h3");
      heading.textContent = headingText;
      if (warning) heading.classList.add("share-group-warning");
      section.appendChild(heading);
      section.appendChild(buildShareTable(shares));
    }

    sharesContainer.appendChild(section);
  }
}

function grantLabels() {
  // No "none" here on purpose - unlike the old always-show-everyone
  // list, a row's mere presence in this list now means "has access";
  // removing it (see the × per row) is how you take access away, not
  // selecting a "none" option out of a select that no longer offers one.
  return { ro: t("ui.shares.permRo"), rw: t("ui.shares.permRw") };
}

function makeShareGrantRow({ key, datasetAttr, label, sublabel, defaultLevel, selectClass, onRemove }) {
  const row = document.createElement("div");
  row.className = "permission-row";
  row.dataset.key = key;

  const info = document.createElement("div");
  info.className = "permission-info";
  const name = document.createElement("span");
  name.className = "permission-user";
  name.textContent = label;
  name.title = label;
  info.appendChild(name);
  if (sublabel) {
    const warn = document.createElement("span");
    warn.className = "field-hint";
    warn.style.color = "var(--warn)";
    warn.textContent = sublabel;
    info.appendChild(warn);
  }
  row.appendChild(info);

  const select = document.createElement("select");
  select.dataset[datasetAttr] = key;
  select.className = `permission-select ${selectClass}`;
  for (const [value, optLabel] of Object.entries(grantLabels())) {
    const opt = document.createElement("option");
    opt.value = value;
    opt.textContent = optLabel;
    select.appendChild(opt);
  }
  select.value = defaultLevel;
  row.appendChild(select);

  const removeBtn = document.createElement("button");
  removeBtn.type = "button";
  removeBtn.className = "link-btn danger remove-grant-btn";
  removeBtn.textContent = "\u00d7";
  removeBtn.title = t("ui.shareDialog.removeBtn");
  removeBtn.addEventListener("click", () => {
    row.remove();
    if (onRemove) onRemove();
  });
  row.appendChild(removeBtn);

  return row;
}

// Shared "+Add" behaviour for both the people list and the groups list:
// clicking the button doesn't just add the alphabetically-next
// candidate (a real report - every click silently added "whoever's
// next" with no way to pick a specific person) - it swaps the button
// for an inline <select> of everyone not already in the list, and
// adding happens on choosing one. keyFn/labelFn/sublabelFn let this
// same logic serve both users (keyed by username) and groups (keyed
// keyed by name) without duplicating it.
function wireShareGrantAdder({ addBtn, listContainer, candidatesFn, keyFn, labelFn, sublabelFn, datasetAttr, selectClass }) {
  function currentKeys() {
    return new Set(Array.from(listContainer.querySelectorAll(".permission-row")).map((r) => r.dataset.key));
  }
  function remaining() {
    const already = currentKeys();
    return candidatesFn().filter((c) => !already.has(keyFn(c)));
  }
  function refresh() {
    const left = remaining();
    addBtn.style.display = left.length ? "inline-block" : "none";
    return left;
  }
  function addRow(candidate) {
    const row = makeShareGrantRow({
      key: keyFn(candidate),
      datasetAttr,
      label: labelFn(candidate),
      sublabel: sublabelFn ? sublabelFn(candidate) : "",
      defaultLevel: "ro",
      selectClass,
      onRemove: refresh,
    });
    listContainer.appendChild(row);
    refresh();
  }

  addBtn.addEventListener("click", () => {
    const picker = document.createElement("select");
    picker.className = "grant-picker";

    function fillOptions() {
      const left = remaining();
      picker.innerHTML = "";
      const placeholder = document.createElement("option");
      placeholder.value = "";
      placeholder.textContent = t("ui.shareDialog.pickPlaceholder");
      placeholder.disabled = true;
      placeholder.selected = true;
      picker.appendChild(placeholder);
      for (const c of left) {
        const opt = document.createElement("option");
        opt.value = keyFn(c);
        opt.textContent = labelFn(c);
        picker.appendChild(opt);
      }
      return left;
    }

    function closePicker() {
      if (picker.isConnected) picker.remove();
      addBtn.style.display = "inline-block";
    }

    const initial = fillOptions();
    if (!initial.length) return;

    // Reverted back to this exact shape (his call, third time around):
    // a single, plain <select> - visually consistent with every other
    // dropdown in the app, unlike a native <select multiple> listbox
    // (tried in between - functional, but genuinely uglier, doesn't
    // theme well). Stays open across picks: each choice adds a row and
    // immediately refills the same dropdown with whoever's left,
    // closing on its own once nobody remains or the user clicks away.
    picker.addEventListener("change", () => {
      const left = remaining();
      const chosen = left.find((c) => keyFn(c) === picker.value);
      if (chosen) addRow(chosen);
      const stillLeft = fillOptions();
      if (!stillLeft.length) {
        closePicker();
      } else {
        picker.focus();
      }
    });
    picker.addEventListener("blur", closePicker);
    addBtn.insertAdjacentElement("afterend", picker);
    addBtn.style.display = "none";
    picker.focus();
  });

  return { refresh };
}

function populateSharePermissionsList(existingPermissions) {
  const current = existingPermissions || {};
  sharePermissionsList.innerHTML = "";
  for (const u of lastKnownUsersData) {
    if (!(u.username in current)) continue;
    const displayName = u.display_name || u.username;
    const sublabel = u.has_smb ? "" : t("ui.shares.noSmbPasswordHint");
    sharePermissionsList.appendChild(
      makeShareGrantRow({
        key: u.username,
        datasetAttr: "username",
        label: displayName,
        sublabel,
        defaultLevel: current[u.username],
        selectClass: "",
        onRemove: () => sharePersonAdder.refresh(),
      })
    );
  }
  sharePersonAdder.refresh();
}

const sharePersonAdder = wireShareGrantAdder({
  addBtn: shareAddPersonBtn,
  listContainer: sharePermissionsList,
  candidatesFn: () => lastKnownUsersData,
  keyFn: (u) => u.username,
  labelFn: (u) => u.display_name || u.username,
  sublabelFn: (u) => (u.has_smb ? "" : t("ui.shares.noSmbPasswordHint")),
  datasetAttr: "username",
  selectClass: "",
});

function collectSharePermissions() {
  const permissions = {};
  sharePermissionsList.querySelectorAll(".permission-select").forEach((select) => {
    permissions[select.dataset.username] = select.value;
  });
  return permissions;
}

function populateShareGroupGrantsList(existingGrants) {
  const current = existingGrants || {};
  shareGroupGrantsList.innerHTML = "";
  for (const g of lastKnownGroupsData) {
    if (!(g.name in current)) continue;
    shareGroupGrantsList.appendChild(
      makeShareGrantRow({
        key: g.name,
        datasetAttr: "group",
        label: g.name,
        sublabel: "",
        defaultLevel: current[g.name],
        selectClass: "group-grant-select",
        onRemove: () => shareGroupAdder.refresh(),
      })
    );
  }
  shareGroupAdder.refresh();
}

const shareGroupAdder = wireShareGrantAdder({
  addBtn: shareAddGroupBtn,
  listContainer: shareGroupGrantsList,
  candidatesFn: () => lastKnownGroupsData,
  keyFn: (g) => g.name,
  labelFn: (g) => g.name,
  datasetAttr: "group",
  selectClass: "group-grant-select",
});

function collectShareGroupGrants() {
  const grants = {};
  shareGroupGrantsList.querySelectorAll(".group-grant-select").forEach((select) => {
    grants[select.dataset.group] = select.value;
  });
  return grants;
}

let lastManageableDisksData = [];

async function fetchManageableDisks() {
  try {
    const res = await fetch("/api/disks/manageable");
    const data = await res.json();
    lastManageableDisksData = data.disks || [];
  } catch (err) {
    lastManageableDisksData = [];
  }
  return lastManageableDisksData;
}

async function loadShares() {
  if (shareDialog.open) return;
  try {
    const res = await fetch("/api/shares");
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    lastSharesData = data.shares || [];
    // Both kept fresh for grouping/warnings - mount state/labels can
    // change between polls (his real report: shares were still
    // pointing at a disk that had gone unmounted - possibly from
    // outside this tool entirely, e.g. a USB drive not ready in time
    // at boot - and nothing on this tab said so).
    await fetchShareLocations();
    await fetchManageableDisks();
    renderShares(lastSharesData);
  } catch (err) {
    emptyState(sharesContainer, t("msg.loadErrorShares", { detail: err.message }));
  }
}

const POLISH_DIACRITICS = { "ą": "a", "ć": "c", "ę": "e", "ł": "l", "ń": "n", "ó": "o", "ś": "s", "ź": "z", "ż": "z" };

const SHARE_NAME_MAX_LENGTH = 25; // groupadd's own 32-char ceiling minus "_access" (7 chars) - a longer technical name would make access_group_name(name) invalid, rejected deep inside group setup with no hint the *name* was ever the problem (a real report)

function sanitizeShareName(raw) {
  // Auto-corrects as you type instead of just rejecting on submit - a
  // real report: he typed a name with a space and a Polish diacritic
  // ("Wiesława"), and the space made it invalid while the "ł" was
  // silently dropped with no explanation once it reached the strict
  // [a-z0-9_-] pattern share names are limited to (Samba/smb.conf
  // compatibility reasons, kept as-is here - this only makes typing
  // toward a valid name smoother, not widens what's ultimately
  // accepted). Spaces become underscores (his explicit ask); Polish
  // diacritics transliterate to their closest plain letter rather than
  // vanishing invisibly; anything else still not in the allowed set
  // is dropped; must still start with a letter, same as the server.
  let s = raw.toLowerCase().replace(/[ąćęłńóśźż]/g, (ch) => POLISH_DIACRITICS[ch] || ch);
  s = s.replace(/\s+/g, "_");
  s = s.replace(/[^a-z0-9_-]/g, "");
  s = s.replace(/^[^a-z]+/, "");
  return s.slice(0, SHARE_NAME_MAX_LENGTH);
}

// Field itself stays exactly as typed (his correction - my first
// attempt rewrote the input live, which wasn't what he meant at all):
// only the *preview* below it shows the sanitized technical name.
// sanitizeShareName is also what actually gets submitted (see the
// submit handler) - the field is for typing comfort, not the name
// Samba/the filesystem ultimately sees.
shareNameInput.addEventListener("input", updateSharePathPreview);

function updateSharePathPreview() {
  if (editingShareName) return; // path is fixed once created - see openShareDialog's pathPreviewFixed, never recomputed from the (now editable) display-name field
  const raw = sanitizeShareName(shareNameInput.value);
  if (!raw) {
    sharePathPreview.textContent = "";
    return;
  }
  if (!shareLocationSelect.value) {
    // No disk-backed location available at all (nothing mounted under
    // /srv yet) - the system disk is never a fallback (his explicit
    // call), so there's genuinely nowhere to preview a path for yet.
    sharePathPreview.textContent = t("ui.shareDialog.noLocationAvailable");
    return;
  }
  sharePathPreview.textContent = t("ui.shareDialog.pathPreview", { path: `${shareLocationSelect.value}/${raw}` });
}
shareLocationSelect.addEventListener("change", () => {
  updateSharePathPreview();
  loadRecoverableDirectories();
});

const RECOVERABLE_MAX_LEAF = 15;
// A small buffer above the leaf threshold before bucketing kicks in
// at all - his call: 15 items and 19 items don't feel meaningfully
// different to scan by eye, so grouping only 4 over threshold just
// adds a click for no real benefit. Only the flat-vs-bucketed
// decision uses this; once bucketing has actually started, each
// individual bucket still targets RECOVERABLE_MAX_LEAF on its own
// (no buffer at that point - keeping this simple for now, per his
// note that the deeper mechanism can be refined later if it matters).
const RECOVERABLE_LEAF_BUFFER = 5;
const RECOVERABLE_MAX_BUTTONS = 8;

function recoverableRangeLabel(a, b) {
  // Grows the shown prefix until the two boundary names actually
  // differ (capped for readability), instead of always comparing just
  // the first letter - a real report: at deeper recursion levels,
  // sub-ranges often share their first letter with each other AND with
  // the parent range that just got clicked into (e.g. "A" and "A-B"
  // inside an "A-B" bucket), which looks like nothing changed even
  // though the actual folders are different. One shared letter isn't
  // enough to tell two sub-ranges apart once you're this deep.
  const CAP = 10;
  let n = 1;
  while (
    n < CAP &&
    n < Math.min(a.length, b.length) &&
    a.slice(0, n).toLowerCase() === b.slice(0, n).toLowerCase()
  ) {
    n++;
  }
  const ai = a.slice(0, n).toUpperCase();
  const bi = b.slice(0, n).toUpperCase();
  return ai === bi ? ai : `${ai}\u2013${bi}`;
}

// Splits a sorted name list into a tree of ≤15-item leaves, grouped by
// up to 8 alphabetical ranges per level (recursing into any range
// that's still too big) - his call, after trying it live in a widget
// first: a flat wall of chips stopped being usable well before
// hundreds of folders, and boundaries computed from the ACTUAL sorted
// data (not a fixed A-M/N-Z split) avoid one enormous bucket when
// names cluster unevenly (e.g. many folders starting with the same
// letter).
function buildRecoverableTree(items) {
  if (items.length <= RECOVERABLE_MAX_LEAF + RECOVERABLE_LEAF_BUFFER) return { leaf: true, items };
  const groupCount = Math.min(RECOVERABLE_MAX_BUTTONS, Math.ceil(items.length / RECOVERABLE_MAX_LEAF));
  const size = Math.ceil(items.length / groupCount);
  const groups = [];
  for (let i = 0; i < items.length; i += size) {
    const chunk = items.slice(i, i + size);
    groups.push({ label: recoverableRangeLabel(chunk[0], chunk[chunk.length - 1]), items: chunk });
  }
  return { leaf: false, groups };
}

function renderRecoverableLevel(node, breadcrumb) {
  shareRecoverableDirsList.innerHTML = "";

  if (breadcrumb.length) {
    const crumbRow = document.createElement("div");
    crumbRow.className = "chip-breadcrumb";
    const backBtn = document.createElement("button");
    backBtn.type = "button";
    backBtn.className = "link-btn";
    backBtn.textContent = t("ui.shareDialog.recoverableDirsBack");
    backBtn.addEventListener("click", () => {
      breadcrumb.pop();
      renderRecoverableLevel(breadcrumb.length ? breadcrumb[breadcrumb.length - 1].node : recoverableRoot, breadcrumb);
    });
    crumbRow.appendChild(backBtn);
    const path = document.createElement("span");
    path.className = "field-hint";
    path.textContent = breadcrumb.map((b) => b.label).join(" \u203a ");
    crumbRow.appendChild(path);
    shareRecoverableDirsList.appendChild(crumbRow);
  }

  if (node.leaf) {
    const wrap = document.createElement("div");
    wrap.className = "chip-list";
    for (const dir of node.items) {
      const chip = document.createElement("button");
      chip.type = "button";
      chip.className = "chip";
      chip.textContent = dir;
      chip.addEventListener("click", () => {
        shareNameInput.value = dir;
        updateSharePathPreview();
        shareNameInput.focus();
      });
      wrap.appendChild(chip);
    }
    shareRecoverableDirsList.appendChild(wrap);
    return;
  }

  const wrap = document.createElement("div");
  wrap.className = "chip-list";
  for (const g of node.groups) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "chip";
    btn.textContent = `${g.label} (${g.items.length})`;
    btn.addEventListener("click", () => {
      const childNode = buildRecoverableTree(g.items);
      breadcrumb.push({ label: g.label, node: childNode });
      renderRecoverableLevel(childNode, breadcrumb);
    });
    wrap.appendChild(btn);
  }
  shareRecoverableDirsList.appendChild(wrap);
}

let recoverableRoot = null;

async function loadRecoverableDirectories() {
  shareRecoverableDirsRow.style.display = "none";
  shareRecoverableDirsList.innerHTML = "";
  shareRecoverableDirsHint.textContent = t("ui.shareDialog.recoverableDirsHint");
  const path = shareLocationSelect.value;
  if (!path) return;
  try {
    const res = await fetch(`/api/shares/locations/directories?path=${encodeURIComponent(path)}`);
    const data = await res.json();
    const dirs = data.directories || [];
    if (!dirs.length) return;

    if (data.truncated) {
      shareRecoverableDirsHint.textContent = t("ui.shareDialog.recoverableDirsTruncated", { count: dirs.length });
    } else {
      shareRecoverableDirsHint.textContent = t("ui.shareDialog.recoverableDirsHintCount", { count: dirs.length });
    }
    recoverableRoot = buildRecoverableTree(dirs);
    renderRecoverableLevel(recoverableRoot, []);
    shareRecoverableDirsRow.style.display = "block";
  } catch (err) {
    // Purely a convenience picker - a failed fetch just means nothing
    // shows here, never blocks typing a name by hand as usual.
  }
}

let lastShareLocationsData = [];

async function fetchShareLocations() {
  try {
    const res = await fetch("/api/shares/locations");
    const data = await res.json();
    lastShareLocationsData = data.locations || [];
  } catch (err) {
    lastShareLocationsData = [];
  }
  return lastShareLocationsData;
}

async function loadShareLocations() {
  shareLocationSelect.innerHTML = "";
  const locations = await fetchShareLocations();
  // System disk is never offered as a share location at all (his
  // explicit call) - only genuinely disk-backed entries. If nothing
  // else is mounted yet, the select is simply empty and the create
  // form's own validation (name/location both required) stops
  // submission until a real disk is connected and mounted.
  for (const loc of locations) {
    if (!loc.disk) continue;
    const opt = document.createElement("option");
    opt.value = loc.path;
    opt.textContent = t(loc.label ? "ui.shareDialog.locationDiskLabeled" : "ui.shareDialog.locationDisk", {
      path: loc.path, disk: loc.disk, fstype: loc.fstype || "?", label: loc.label || "",
    });
    shareLocationSelect.appendChild(opt);
  }
  updateSharePathPreview();
  await loadRecoverableDirectories();
}

const shareQuotaValue = document.getElementById("share-quota-value");
const shareQuotaUnit = document.getElementById("share-quota-unit");
const shareQuotaHint = document.getElementById("share-quota-hint");
const shareQuotaCmd = document.getElementById("share-quota-enable-cmd");
let shareQuotaEditable = false;
let shareQuotaOriginalBytes = null;
const QUOTA_UNITS = { GiB: 1024 ** 3, TiB: 1024 ** 4 };

function quotaEnableCommands(q) {
  const mp = q.mount_point || "/srv/...";
  const dev = q.device || "/dev/...";
  const lines = ["sudo systemctl stop smbd", `sudo umount ${mp}`];
  if (q.fstype === "xfs") {
    lines.unshift("# " + t("ui.shareDialog.quotaXfsFstabNote"));
  } else {
    lines.push(`sudo tune2fs -O quota,project -Q usrquota,grpquota,prjquota ${dev}`);
  }
  lines.push(`sudo mount ${mp}`, "sudo systemctl start smbd");
  return lines.join("\n");
}

function setupShareQuotaField(mode, share) {
  const q = mode === "edit" && share ? share.quota : null;
  shareQuotaCmd.style.display = "none";
  shareQuotaOriginalBytes = null;
  shareQuotaValue.value = "";
  shareQuotaUnit.value = "TiB";
  let editable = true;
  let hint = t("ui.shareDialog.quotaHintCreate");

  if (q && q.state === "ready") {
    hint = t("ui.shareDialog.quotaHintReady");
    if (q.limit_bytes) {
      shareQuotaOriginalBytes = q.limit_bytes;
      const unit = q.limit_bytes % QUOTA_UNITS.TiB === 0 ? "TiB" : "GiB";
      shareQuotaUnit.value = unit;
      shareQuotaValue.value = String(Math.round((q.limit_bytes / QUOTA_UNITS[unit]) * 100) / 100);
    }
  } else if (q && q.state === "needs_enable") {
    editable = false;
    hint = t("ui.shareDialog.quotaNeedsEnable", { mount_point: q.mount_point || "" });
    shareQuotaCmd.textContent = quotaEnableCommands(q);
    shareQuotaCmd.style.display = "block";
  } else if (q && q.state === "unsupported") {
    editable = false;
    if (q.reason === "btrfs_subvolume") hint = t("ui.shareDialog.quotaUnsupportedBtrfs");
    else if (q.reason === "tools_missing") hint = t("ui.shareDialog.quotaUnsupportedTools");
    else if (q.reason === "mount_unknown") hint = t("ui.shareDialog.quotaUnsupportedUnknown");
    else hint = t("ui.shareDialog.quotaUnsupportedFilesystem", { fstype: q.fstype || "?" });
  }
  shareQuotaEditable = editable;
  shareQuotaValue.disabled = !editable;
  shareQuotaUnit.disabled = !editable;
  shareQuotaHint.textContent = hint;
}

// null = no limit; NaN = something typed that isn't a positive number
function readShareQuotaBytes() {
  const raw = shareQuotaValue.value.trim();
  if (raw === "") return null;
  const n = Number(raw);
  if (!Number.isFinite(n) || n <= 0) return NaN;
  return Math.round(n * QUOTA_UNITS[shareQuotaUnit.value]);
}

function openShareDialog(mode, share) {
  shareForm.reset();
  shareError.textContent = "";
  populateSharePermissionsList(mode === "edit" ? share.permissions : undefined);
  populateShareGroupGrantsList(mode === "edit" ? share.group_grants : undefined);

  if (mode === "edit") {
    editingShareName = share.name;
    shareDialogTitle.textContent = t("ui.shareDialog.titleEdit", { name: share.display_name || share.name });
    // Editable now (unlike the technical name/path) - his want:
    // renaming what Explorer/Finder/Dolphin show for a share is just a
    // smb.conf section-header rewrite, not a file move, so there's no
    // reason to lock it the way the path genuinely has to be.
    shareNameInput.value = share.display_name || share.name;
    shareNameInput.disabled = !share.managed;
    shareLocationRow.style.display = "none"; // location is fixed at creation - see smb_shares.create_share's docstring on why
    shareRecoverableDirsRow.style.display = "none";
    sharePathPreview.textContent = t("ui.shareDialog.pathPreviewFixed", { path: share.path });
    shareCommentInput.value = share.comment || "";
    shareSubmitBtn.textContent = t("ui.shareDialog.saveBtn");
  } else {
    editingShareName = null;
    shareDialogTitle.textContent = t("ui.shareDialog.titleNew");
    shareNameInput.disabled = false;
    shareLocationRow.style.display = "block";
    sharePathPreview.textContent = "";
    shareSubmitBtn.textContent = t("ui.shareDialog.createBtn");
    loadShareLocations();
  }

  setupShareQuotaField(mode, share);
  shareDialog.showModal();
}

addShareBtn.addEventListener("click", () => openShareDialog("create"));
shareCancel.addEventListener("click", () => shareDialog.close());

shareForm.addEventListener("submit", async (ev) => {
  ev.preventDefault();
  shareError.textContent = "";

  const comment = shareCommentInput.value.trim();
  const permissions = collectSharePermissions();
  const groupGrants = collectShareGroupGrants();

  let url, body, confirmMsg, quotaTargetName;
  const summary = summarizeGrantedAccess(permissions, groupGrants);
  const wantedQuota = shareQuotaEditable ? readShareQuotaBytes() : shareQuotaOriginalBytes;
  if (Number.isNaN(wantedQuota)) {
    shareError.textContent = t("ui.shareDialog.quotaInvalid");
    return;
  }
  if (editingShareName) {
    quotaTargetName = editingShareName;
    const displayName = shareNameInput.value.trim();
    confirmMsg = t("msg.confirmSaveShare", { name: displayName || editingShareName, summary });
    url = `/api/shares/${encodeURIComponent(editingShareName)}/update`;
    body = { comment, permissions, group_grants: groupGrants, display_name: displayName };
  } else {
    const displayName = shareNameInput.value.trim();
    const name = sanitizeShareName(shareNameInput.value);
    // Validated before the confirm dialog even shows (same fix as
    // group creation, v0.13.4) - shareNameInput itself now holds the
    // free-form display name (v0.14.9/v0.14.10), so this checks the
    // separately-computed technical `name`, catching the empty-after-
    // sanitizing case (e.g. a name that was nothing but spaces/
    // disallowed characters once stripped down to the technical form).
    if (!/^[a-z][a-z0-9_-]{0,24}$/.test(name)) {
      shareError.textContent = t("err.shares.invalid_name", { name });
      return;
    }
    quotaTargetName = name;
    confirmMsg = t("msg.confirmCreateShare", { name: displayName || name, summary });
    url = "/api/shares/create";
    body = { name, display_name: displayName, comment, permissions, group_grants: groupGrants, base_path: shareLocationSelect.value || "" };
  }
  if (!(await confirmDialog(confirmMsg))) return;

  shareSubmitBtn.disabled = true;
  try {
    const res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await res.json();
    if (!res.ok || !data.success) {
      shareError.textContent = apiErrorMessage(data, res);
      return;
    }
    if (data.share && data.share.warnings && data.share.warnings.length) {
      showToast(warningsText(data.share.warnings), true);
    }
    // The limit is its own operation (and needs the directory to exist,
    // so on create it can only come after). A failure here must not read
    // as "the share wasn't saved" - it was - so it's a warning toast.
    if (shareQuotaEditable && wantedQuota !== shareQuotaOriginalBytes) {
      try {
        const qres = await fetch(`/api/shares/${encodeURIComponent(quotaTargetName)}/quota`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ limit_bytes: wantedQuota }),
        });
        const qdata = await qres.json();
        if (!qres.ok || !qdata.success) showToast(apiErrorMessage(qdata, qres), true);
      } catch (err) {
        showToast(t("msg.connectionErrorDetail", { detail: err.message }), true);
      }
    }
    shareDialog.close();
    await loadShares();
  } catch (err) {
    shareError.textContent = t("msg.connectionErrorDetail", { detail: err.message });
  } finally {
    shareSubmitBtn.disabled = false;
  }
});

async function deleteShare(name) {
  const match = lastSharesData.find((s) => s.name === name);
  const shownName = (match && match.display_name) || name;
  deleteShareNameEl.textContent = shownName;
  deleteShareFilesCheckbox.checked = false;
  deleteShareFilesWarning.style.display = "none";
  deleteShareError.textContent = "";
  deleteShareDialogEl.showModal();

  const proceed = await new Promise((resolve) => {
    deleteShareResolve = resolve;
  });
  if (!proceed) return;

  const deleteFiles = deleteShareFilesCheckbox.checked;
  if (deleteFiles) {
    // A second, explicit confirmation specifically for the
    // irreversible part (his ask) - the checkbox itself only decides
    // WHAT gets deleted; this is the actual "are you sure" for the
    // part that can't be undone, kept separate from the (already
    // reversible-ish, files stay) plain share deletion above.
    const reallySure = await confirmDialog(t("msg.confirmDeleteShareFiles", { name: shownName }), { danger: true });
    if (!reallySure) return;
  }

  try {
    const res = await fetch(`/api/shares/${encodeURIComponent(name)}/delete`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ delete_files: deleteFiles }),
    });
    const data = await res.json();
    if (!res.ok || !data.success) {
      showToast(apiErrorMessage(data, res), true);
      return;
    }
    if (data.share && data.share.warnings && data.share.warnings.length) {
      showToast(warningsText(data.share.warnings), true);
    }
    await loadShares();
  } catch (err) {
    showToast(t("msg.connectionErrorDetail", { detail: err.message }), true);
  }
}

const deleteShareDialogEl = document.getElementById("delete-share-dialog");
const deleteShareForm = document.getElementById("delete-share-form");
const deleteShareNameEl = document.getElementById("delete-share-name");
const deleteShareFilesCheckbox = document.getElementById("delete-share-files-checkbox");
const deleteShareFilesWarning = document.getElementById("delete-share-files-warning");
const deleteShareError = document.getElementById("delete-share-error");
const deleteShareCancelBtn = document.getElementById("delete-share-cancel");
let deleteShareResolve = null;

function settleDeleteShare(result) {
  if (deleteShareResolve) {
    const r = deleteShareResolve;
    deleteShareResolve = null;
    r(result);
  }
}

deleteShareFilesCheckbox.addEventListener("change", () => {
  deleteShareFilesWarning.style.display = deleteShareFilesCheckbox.checked ? "block" : "none";
});
deleteShareForm.addEventListener("submit", () => {
  settleDeleteShare(true);
  deleteShareDialogEl.close();
});
deleteShareCancelBtn.addEventListener("click", () => {
  deleteShareDialogEl.close();
  settleDeleteShare(false);
});
deleteShareDialogEl.addEventListener("close", () => settleDeleteShare(false));

// --------------------------------------------------------------------
// SSH keys ("Certyfikaty")
// --------------------------------------------------------------------

const sshKeysContainer = document.getElementById("ssh-keys-container");
const sshKeyRowTemplate = document.getElementById("ssh-key-row-template");
const deployKeyDialog = document.getElementById("deploy-key-dialog");
const deployKeyForm = document.getElementById("deploy-key-form");
const deployKeyTitle = document.getElementById("deploy-key-title");
const deployKeyCancel = document.getElementById("deploy-key-cancel");
const deployKeyError = document.getElementById("deploy-key-error");
const deployHostInput = document.getElementById("deploy-host");
const deployDisplayNameInput = document.getElementById("deploy-display-name");
const deployRemoteUserInput = document.getElementById("deploy-remote-user");
const deployPasswordInput = document.getElementById("deploy-password");
const deployKeySubmitBtn = document.getElementById("deploy-key-submit");

const removeDeploymentDialog = document.getElementById("remove-deployment-dialog");
const removeDeploymentForm = document.getElementById("remove-deployment-form");
const removeDeploymentTitle = document.getElementById("remove-deployment-title");
const removeDeploymentCancel = document.getElementById("remove-deployment-cancel");
const removeDeploymentError = document.getElementById("remove-deployment-error");
const removeDeploymentPasswordInput = document.getElementById("remove-deployment-password");
const removeDeploymentSubmitBtn = document.getElementById("remove-deployment-submit");

let deployingKeyForUsername = null;
let removingDeployment = null; // { username, host, remote_user }
let lastSshKeysData = [];

function renderSshKeys(keysList) {
  sshKeysContainer.innerHTML = "";
  // The backend always returns exactly one entry here now (the
  // dedicated sync account, auto-created on first load) - no filtering
  // needed, unlike the old per-user model this replaced.
  const visibleKeys = keysList.filter((k) => !k.error_code);
  if (!visibleKeys.length) {
    emptyState(sshKeysContainer, t("msg.empty.sshKeys"));
    return;
  }
  const table = document.createElement("table");
  table.innerHTML = `<thead><tr><th>${t("ui.certs.colUser")}</th><th>${t("ui.certs.colKey")}</th><th>${t("ui.certs.colSentTo")}</th><th></th></tr></thead>`;
  const tbody = document.createElement("tbody");
  for (const k of visibleKeys) {
    const row = sshKeyRowTemplate.content.cloneNode(true);
    window.i18n.applyTranslations(row);
    const u = lastKnownUsersData.find((x) => x.username === k.username);
    const keyLabel = (u && (u.display_name || u.username)) || k.username;
    const keyNameEl = row.querySelector(".display-name");
    keyNameEl.textContent = keyLabel;
    keyNameEl.title = keyLabel;

    const pill = row.querySelector(".key-cell .pill");
    pill.textContent = k.has_key ? t("ui.certs.keyPresent") : t("ui.certs.keyAbsent");
    pill.classList.add(k.has_key ? "pill-ok" : "pill-neutral");

    const depCell = row.querySelector(".deployments-cell");
    const deployments = k.deployments || [];
    if (!deployments.length) {
      depCell.textContent = "\u2013";
    } else {
      for (const dep of deployments) {
        const pillEl = document.createElement("span");
        pillEl.className = "deployment-pill " + (dep.is_current ? "current" : "stale");
        pillEl.title = dep.is_current
          ? t("ui.certs.deploymentCurrentTitle", { user: dep.remote_user, host: dep.host })
          : t("ui.certs.deploymentStaleTitle", { user: dep.remote_user, host: dep.host });
        const label = document.createElement("span");
        label.textContent = dep.display_name;
        pillEl.appendChild(label);
        const removeBtn = document.createElement("button");
        removeBtn.type = "button";
        removeBtn.textContent = "\u00d7";
        removeBtn.title = t("ui.certs.removeFromDeviceTitle");
        removeBtn.addEventListener("click", () => openRemoveDeploymentDialog(k.username, dep));
        pillEl.appendChild(removeBtn);
        depCell.appendChild(pillEl);
      }
    }

    const generateBtn = row.querySelector(".generate-btn");
    const deployBtn = row.querySelector(".deploy-btn");
    const deleteBtn = row.querySelector(".delete-key-btn");

    if (k.has_key) {
      generateBtn.remove();
      deployBtn.addEventListener("click", () => openDeployDialog(k.username));
      deleteBtn.addEventListener("click", () => deleteSshKey(k.username));
    } else {
      deployBtn.remove();
      deleteBtn.remove();
      // The list is already filtered to has_key || can_login, so
      // reaching here (no key) means can_login is guaranteed true.
      generateBtn.addEventListener("click", () => generateSshKey(k.username));
    }

    tbody.appendChild(row);
  }
  table.appendChild(tbody);
  sshKeysContainer.appendChild(table);
}

async function loadSshKeys() {
  if (deployKeyDialog.open || removeDeploymentDialog.open) return;
  try {
    const res = await fetch("/api/ssh-keys");
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    lastSshKeysData = data.keys || [];
    renderSshKeys(lastSshKeysData);
  } catch (err) {
    emptyState(sshKeysContainer, t("msg.loadErrorSshKeys", { detail: err.message }));
  }
}

async function generateSshKey(username) {
  if (!(await confirmDialog(t("msg.confirmGenerateKey", { username })))) return;
  try {
    const res = await fetch(`/api/ssh-keys/${encodeURIComponent(username)}/generate`, { method: "POST" });
    const data = await res.json();
    if (!res.ok || !data.success) {
      showToast(apiErrorMessage(data, res), true);
      return;
    }
    await loadSshKeys();
  } catch (err) {
    showToast(t("msg.connectionErrorDetail", { detail: err.message }), true);
  }
}

async function deleteSshKey(username) {
  if (!(await confirmDialog(t("msg.confirmDeleteKey", { username }), { danger: true }))) return;
  try {
    const res = await fetch(`/api/ssh-keys/${encodeURIComponent(username)}/delete`, { method: "POST" });
    const data = await res.json();
    if (!res.ok || !data.success) {
      showToast(apiErrorMessage(data, res), true);
      return;
    }
    await loadSshKeys();
  } catch (err) {
    showToast(t("msg.connectionErrorDetail", { detail: err.message }), true);
  }
}

function openDeployDialog(username) {
  deployKeyForm.reset();
  deployKeyError.textContent = "";
  deployingKeyForUsername = username;
  deployKeyTitle.textContent = t("ui.deployKeyDialog.titleTarget", { username });
  deployKeyDialog.showModal();
}

deployKeyCancel.addEventListener("click", () => deployKeyDialog.close());

deployKeyForm.addEventListener("submit", async (ev) => {
  ev.preventDefault();
  deployKeyError.textContent = "";

  const remoteHost = deployHostInput.value.trim();
  const displayName = deployDisplayNameInput.value.trim();
  const remoteUser = deployRemoteUserInput.value.trim();
  const remotePassword = deployPasswordInput.value;

  if (!(await confirmDialog(t("msg.confirmDeployKey", { user: remoteUser, host: remoteHost })))) return;

  deployKeySubmitBtn.disabled = true;
  try {
    const res = await fetch(`/api/ssh-keys/${encodeURIComponent(deployingKeyForUsername)}/deploy`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        remote_host: remoteHost,
        remote_user: remoteUser,
        remote_password: remotePassword,
        display_name: displayName,
      }),
    });
    const data = await res.json();
    if (!res.ok || !data.success) {
      deployKeyError.textContent = apiErrorMessage(data, res);
      return;
    }
    deployKeyDialog.close();
    showToast(t("msg.keyDeployed"));
    await loadSshKeys();
  } catch (err) {
    deployKeyError.textContent = t("msg.connectionErrorDetail", { detail: err.message });
  } finally {
    deployKeySubmitBtn.disabled = false;
  }
});

function openRemoveDeploymentDialog(username, deployment) {
  removeDeploymentForm.reset();
  removeDeploymentError.textContent = "";
  removingDeployment = { username, host: deployment.host, remote_user: deployment.remote_user };
  removeDeploymentTitle.textContent = t("ui.removeDeploymentDialog.titleTarget", { user: deployment.remote_user, host: deployment.host });
  removeDeploymentDialog.showModal();
}

removeDeploymentCancel.addEventListener("click", () => removeDeploymentDialog.close());

removeDeploymentForm.addEventListener("submit", async (ev) => {
  ev.preventDefault();
  removeDeploymentError.textContent = "";

  const password = removeDeploymentPasswordInput.value;
  const { username, host, remote_user } = removingDeployment;

  if (!(await confirmDialog(t("msg.confirmRemoveDeployment", { user: remote_user, host }), { danger: true }))) return;

  removeDeploymentSubmitBtn.disabled = true;
  try {
    const res = await fetch(`/api/ssh-keys/${encodeURIComponent(username)}/deployments/remove`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ remote_host: host, remote_user, remote_password: password }),
    });
    const data = await res.json();
    if (!res.ok || !data.success) {
      removeDeploymentError.textContent = apiErrorMessage(data, res);
      return;
    }
    removeDeploymentDialog.close();
    await loadSshKeys();
  } catch (err) {
    removeDeploymentError.textContent = t("msg.connectionErrorDetail", { detail: err.message });
  } finally {
    removeDeploymentSubmitBtn.disabled = false;
  }
});

loadShares();
setInterval(loadShares, REFRESH_MS);

// --------------------------------------------------------------------
// Network ("Sieć") - read-only detection for now
// --------------------------------------------------------------------

const networkContainer = document.getElementById("network-container");
let lastNetworkData = null;
let isEditingHostname = false;

function formatIfaceType(type) {
  if (!type || !type.kind) return "";
  const kindLabel = t(`net.kind.${type.kind}`);
  if (!type.bus) return kindLabel;
  return `${kindLabel}, ${t(`net.bus.${type.bus}`)}`;
}

function ifaceStateLabel(iface) {
  if (iface.state !== "up" && iface.effective_up) return t("ui.network.stateAssumedUp");
  return iface.state;
}

function renderNetwork(data) {
  networkContainer.innerHTML = "";

  const summary = document.createElement("div");
  summary.className = "cards";

  const overview = document.createElement("div");
  overview.className = "card";
  overview.innerHTML = `
    <div class="card-head"><span class="name">${t("ui.network.overviewCardTitle")}</span></div>
    <dl class="facts">
      <div>
        <dt>${t("ui.network.hostname")}</dt>
        <dd>
          <span class="hostname-display mono">${escapeHtml(data.hostname || "\u2013")}</span>
          <button type="button" class="link-btn hostname-edit-btn">${t("ui.network.editHostnameBtn")}</button>
        </dd>
      </div>
      <div><dt>${t("ui.network.managedBy")}</dt><dd>${t(`net.backend.${data.backend}`)}</dd></div>
    </dl>
    <div class="hostname-edit-row" style="display:none;">
      <input type="text" class="hostname-input mono" maxlength="63" />
      <div class="dialog-actions">
        <button type="button" class="hostname-cancel-btn">${t("ui.network.cancelHostnameBtn")}</button>
        <button type="button" class="btn-primary hostname-save-btn">${t("ui.network.saveHostnameBtn")}</button>
      </div>
    </div>
    <p class="form-error hostname-error"></p>
  `;
  summary.appendChild(overview);
  networkContainer.appendChild(summary);

  const hostnameDisplay = overview.querySelector(".hostname-display");
  const hostnameEditBtn = overview.querySelector(".hostname-edit-btn");
  const hostnameEditRow = overview.querySelector(".hostname-edit-row");
  const hostnameInput = overview.querySelector(".hostname-input");
  const hostnameSaveBtn = overview.querySelector(".hostname-save-btn");
  const hostnameCancelBtn = overview.querySelector(".hostname-cancel-btn");
  const hostnameError = overview.querySelector(".hostname-error");

  hostnameEditBtn.addEventListener("click", () => {
    isEditingHostname = true;
    hostnameInput.value = data.hostname || "";
    hostnameDisplay.style.display = "none";
    hostnameEditBtn.style.display = "none";
    hostnameEditRow.style.display = "block";
    hostnameError.textContent = "";
    hostnameInput.focus();
  });
  hostnameCancelBtn.addEventListener("click", () => {
    isEditingHostname = false;
    hostnameDisplay.style.display = "";
    hostnameEditBtn.style.display = "";
    hostnameEditRow.style.display = "none";
    hostnameError.textContent = "";
  });
  hostnameSaveBtn.addEventListener("click", async () => {
    const newHostname = hostnameInput.value.trim();
    if (!newHostname) return;
    hostnameSaveBtn.disabled = true;
    hostnameError.textContent = "";
    try {
      const res = await fetch("/api/network/hostname", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ hostname: newHostname }),
      });
      const resData = await res.json();
      if (!res.ok || !resData.success) {
        hostnameError.textContent = apiErrorMessage(resData, res);
        return;
      }
      if (resData.warnings && resData.warnings.length) {
        showToast(warningsText(resData.warnings), true);
      }
      showToast(t("msg.hostnameChanged", { hostname: resData.hostname }));
      isEditingHostname = false;
      await loadNetwork();
    } catch (err) {
      hostnameError.textContent = t("msg.connectionErrorDetail", { detail: err.message });
    } finally {
      hostnameSaveBtn.disabled = false;
    }
  });

  if (data.error_code) {
    const err = document.createElement("p");
    err.className = "error visible";
    err.textContent = window.i18n.errorText(data.error_code, data.error_context);
    networkContainer.appendChild(err);
  }

  if (!data.interfaces || !data.interfaces.length) {
    emptyState(networkContainer, t("msg.empty.networkInterfaces"));
    return;
  }

  const ifaceCards = document.createElement("div");
  ifaceCards.className = "cards";
  for (const iface of data.interfaces) {
    const card = document.createElement("div");
    card.className = "card";
    const addrLines = (iface.addresses || []).map((a) => escapeHtml(`${a.address}/${a.prefixlen}`)).join("<br>");
    const maskLines = (iface.addresses || []).map((a) => escapeHtml(a.netmask)).join("<br>");
    const dnsLine = escapeHtml((iface.dns_servers || []).join(", "));
    const typeLabel = formatIfaceType(iface.type);
    card.innerHTML = `
      <div class="card-head">
        <span class="badge ${iface.effective_up ? 'ok' : 'unknown'}"></span>
        <span class="name mono">${escapeHtml(iface.name)}</span>
        <span class="level">${typeLabel ? `(${escapeHtml(typeLabel)})` : ""} ${escapeHtml(ifaceStateLabel(iface))}</span>
      </div>
      <dl class="facts">
        <div><dt>${t("ui.network.ip")}</dt><dd class="mono">${addrLines || "\u2013"}</dd></div>
        <div><dt>${t("ui.network.netmask")}</dt><dd class="mono">${maskLines || "\u2013"}</dd></div>
        <div><dt>${t("ui.network.gateway")}</dt><dd class="mono">${escapeHtml(iface.gateway || "\u2013")}</dd></div>
        <div><dt>${t("ui.network.dnsServers")}</dt><dd class="mono">${dnsLine || "\u2013"}</dd></div>
        <div><dt>${t("ui.network.mac")}</dt><dd class="mono">${escapeHtml(iface.mac || "\u2013")}</dd></div>
      </dl>
    `;
    ifaceCards.appendChild(card);

    if (data.backend === "networkmanager" || data.backend === "ifupdown") {
      const editBtn = document.createElement("button");
      editBtn.type = "button";
      editBtn.className = "link-btn";
      editBtn.style.marginTop = "10px";
      editBtn.textContent = t("ui.network.editBtn");
      editBtn.addEventListener("click", () => openNetworkEditDialog(iface));
      card.appendChild(editBtn);
    }
  }
  networkContainer.appendChild(ifaceCards);
}

async function loadNetwork() {
  if (networkEditDialog.open) return;
  // Real report: this poll rebuilds the Overview card from scratch on
  // every tick, which kept silently closing the hostname edit field
  // mid-type - same class of bug the dialog-open check above already
  // guards against, just for an inline (non-<dialog>) edit affordance
  // instead.
  if (isEditingHostname) return;
  try {
    const res = await fetch("/api/network");
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    lastNetworkData = data;
    renderNetwork(data);
    if (data.pending_change) {
      showPendingBanner(data.pending_change.token, data.pending_change.created_at);
    } else {
      hidePendingBanner();
    }
  } catch (err) {
    emptyState(networkContainer, t("msg.loadErrorNetwork", { detail: err.message }));
  }
}

// loadNetwork() is invoked once all the dialog element refs below exist -
// see the bottom of this section. It references networkEditDialog, which
// isn't declared yet at this point in the file.

// --------------------------------------------------------------------
// Network settings edit dialog + the 30s auto-revert confirm banner.
// The whole point of the banner is that confirmation is a courtesy, not
// the actual safety mechanism - the real revert timer lives server-side
// (see network_mutate.py) and fires regardless of whether this tab, or
// any tab, is even open. The banner is re-derived from the server's
// pending_change on every loadNetwork() poll (not just right after
// applying), so it reappears correctly even after a plain page reload
// mid-window, from this browser or another one.
// --------------------------------------------------------------------

const networkEditDialog = document.getElementById("network-edit-dialog");
const networkEditForm = document.getElementById("network-edit-form");
const networkEditTitle = document.getElementById("network-edit-title");
const networkEditCancel = document.getElementById("network-edit-cancel");
const networkEditError = document.getElementById("network-edit-error");
const networkEditIp = document.getElementById("network-edit-ip");
const networkEditPrefix = document.getElementById("network-edit-prefix");
const networkEditGateway = document.getElementById("network-edit-gateway");
const networkEditDns = document.getElementById("network-edit-dns");
const networkEditSubmit = document.getElementById("network-edit-submit");

const networkPendingBanner = document.getElementById("network-pending-banner");
const networkPendingCountdown = document.getElementById("network-pending-countdown");
const networkPendingConfirmBtn = document.getElementById("network-pending-confirm-btn");

let editingInterface = null;
let editingOldIp = null;
let pendingChangeTimer = null;
let pendingChangeToken = null;

function openNetworkEditDialog(iface) {
  networkEditForm.reset();
  networkEditError.textContent = "";
  editingInterface = iface.name;
  const addr = (iface.addresses || [])[0];
  editingOldIp = addr ? addr.address : null;
  networkEditTitle.textContent = t("ui.networkEditDialog.title", { interface: iface.name });
  networkEditIp.value = addr ? addr.address : "";
  networkEditPrefix.value = addr ? addr.prefixlen : "";
  networkEditGateway.value = iface.gateway || "";
  networkEditDns.value = (iface.dns_servers || []).join(", ");
  networkEditDialog.showModal();
}

networkEditCancel.addEventListener("click", () => networkEditDialog.close());

networkEditForm.addEventListener("submit", async (ev) => {
  ev.preventDefault();
  networkEditError.textContent = "";

  const ip = networkEditIp.value.trim();
  const prefixlen = parseInt(networkEditPrefix.value, 10);
  const gateway = networkEditGateway.value.trim();
  const dns = networkEditDns.value.split(",").map((s) => s.trim()).filter(Boolean);

  networkEditSubmit.disabled = true;
  try {
    const res = await fetch(`/api/network/${encodeURIComponent(editingInterface)}/apply`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ip, prefixlen, gateway, dns }),
    });
    const data = await res.json();
    if (!res.ok || !data.success) {
      networkEditError.textContent = apiErrorMessage(data, res);
      return;
    }
    networkEditDialog.close();

    // Only follow the browser to the new address if this tab is
    // actually connected via the address that just changed - editing
    // some other interface than the one you're browsing through
    // shouldn't yank you anywhere.
    if (window.location.hostname === editingOldIp) {
      window.location.href = `http://${data.new_host}/`;
      return;
    }
    await loadNetwork();
  } catch (err) {
    networkEditError.textContent = t("msg.connectionErrorDetail", { detail: err.message });
  } finally {
    networkEditSubmit.disabled = false;
  }
});

function hidePendingBanner() {
  clearInterval(pendingChangeTimer);
  pendingChangeTimer = null;
  pendingChangeToken = null;
  networkPendingBanner.style.display = "none";
}

function showPendingBanner(token, createdAtIso) {
  pendingChangeToken = token;
  networkPendingBanner.style.display = "flex";

  function computeRemaining() {
    if (!createdAtIso) return 30;
    const elapsed = (Date.now() - new Date(createdAtIso).getTime()) / 1000;
    return Math.max(0, Math.round(30 - elapsed));
  }

  networkPendingCountdown.textContent = computeRemaining();
  clearInterval(pendingChangeTimer);
  pendingChangeTimer = setInterval(() => {
    const remaining = computeRemaining();
    if (remaining <= 0) {
      hidePendingBanner();
      loadNetwork();
      return;
    }
    networkPendingCountdown.textContent = remaining;
  }, 1000);
}

networkPendingConfirmBtn.addEventListener("click", async () => {
  if (!pendingChangeToken) return;
  networkPendingConfirmBtn.disabled = true;
  try {
    const res = await fetch("/api/network/confirm", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ token: pendingChangeToken }),
    });
    const data = await res.json();
    if (!res.ok || !data.success) {
      showToast(apiErrorMessage(data, res), true);
      return;
    }
    hidePendingBanner();
    showToast(t("msg.networkChangeConfirmed"));
    await loadNetwork();
  } catch (err) {
    showToast(t("msg.connectionErrorDetail", { detail: err.message }), true);
  } finally {
    networkPendingConfirmBtn.disabled = false;
  }
});

loadNetwork();
setInterval(loadNetwork, REFRESH_MS);

// --------------------------------------------------------------------
// Log operacji - collapsed-by-default entries; full raw message only
// shown once expanded, with a copy button. Time-range filter + a
// configurable retention cap (persisted server-side).
// --------------------------------------------------------------------

const logContainer = document.getElementById("log-container");
const logEntryTemplate = document.getElementById("log-entry-template");
const logClearBtn = document.getElementById("log-clear-btn");
const logFilterSince = document.getElementById("log-filter-since");
const logFilterUntil = document.getElementById("log-filter-until");
const logFilterClearBtn = document.getElementById("log-filter-clear-btn");
const logMaxEntriesInput = document.getElementById("log-max-entries");

const expandedLogIds = new Set();
let lastLogEvents = [];

function localInputToIso(value) {
  // <input type="datetime-local"> gives local time with no offset
  // (e.g. "2026-08-02T10:30"); interpret it as local and convert to a
  // real UTC ISO timestamp so it compares correctly against stored
  // event timestamps.
  if (!value) return null;
  const d = new Date(value);
  if (isNaN(d.getTime())) return null;
  return d.toISOString();
}

function fmtLogTime(iso) {
  try {
    // 24h always, regardless of UI language - his explicit call ("let
    // the Americans suffer"), not left to whatever hour12 convention
    // the resolved locale would otherwise default to.
    return new Date(iso).toLocaleString(localeForLang(), {
      day: "2-digit",
      month: "2-digit",
      year: "numeric",
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    });
  } catch {
    return iso;
  }
}

function logEntrySummary(ev) {
  // Older, pre-i18n entries persisted a plain "summary" string directly
  // (before the log started storing params for interpolation) - shown
  // verbatim, since there's no code to re-translate it from. category/
  // action existed in BOTH schemas, so params is the only reliable
  // marker of "this is a new-style entry" (new entries always have it,
  // even as an empty object; old entries never have the key at all).
  if (ev.params !== undefined) {
    return window.i18n.logSummary(ev.category, ev.action, ev.status, ev.params || {});
  }
  return ev.summary || "";
}

function logEntryDetail(ev) {
  const raw = (ev.message || "").trim();
  if (!raw) return t("ui.log.noDetail");
  // A failure's message is the underlying error_code (his explicit
  // ask: the expanded view used to show nothing at all here) - the
  // same code the rest of the app already translates into readable
  // text everywhere else, so this does the same instead of showing a
  // bare technical string like "raid.pointless_stripe_of_stripe" to
  // someone who explicitly isn't a programmer. Anything that isn't a
  // recognized error code (a handful of older/manual entries, or a
  // literal command/output string some call sites still pass) falls
  // back to showing the raw text as-is - errorText() itself already
  // degrades to a generic "unknown error" string rather than throwing
  // when a code isn't recognized, so this only prefers the translated
  // form when it actually resolved to something more specific than that.
  if (ev.status === "failure" && /^[a-z_]+\.[a-z_]+$/.test(raw)) {
    const translated = window.i18n.errorText(raw, ev.error_context);
    if (translated && translated !== t("err._unknown")) return translated;
  }
  return raw;
}

function renderLog(events) {
  logContainer.innerHTML = "";
  if (!events.length) {
    emptyState(logContainer, t("msg.empty.log"));
    return;
  }
  for (const ev of events) {
    const node = logEntryTemplate.content.cloneNode(true);
    window.i18n.applyTranslations(node);
    const article = node.querySelector(".log-entry");
    const isOk = ev.status === "success";
    const pill = node.querySelector(".status-pill");
    pill.classList.add(isOk ? "pill-ok" : "pill-crit");
    pill.textContent = isOk ? t("ui.log.statusSuccess") : t("ui.log.statusFailure");
    const summaryText = logEntrySummary(ev);
    node.querySelector(".log-summary").textContent = summaryText;
    node.querySelector(".log-time").textContent = fmtLogTime(ev.timestamp);

    const messageEl = node.querySelector(".log-message");
    messageEl.textContent = logEntryDetail(ev);

    if (expandedLogIds.has(ev.id)) article.classList.add("expanded");

    node.querySelector(".log-entry-head").addEventListener("click", () => {
      const nowExpanded = article.classList.toggle("expanded");
      if (nowExpanded) expandedLogIds.add(ev.id);
      else expandedLogIds.delete(ev.id);
    });

    node.querySelector(".log-copy-btn").addEventListener("click", async (e) => {
      e.stopPropagation();
      try {
        await navigator.clipboard.writeText(`${summaryText}\n${fmtLogTime(ev.timestamp)}\n\n${messageEl.textContent}`);
        showToast(t("msg.copiedToClipboard"));
      } catch {
        showToast(t("msg.copyFailed"), true);
      }
    });

    logContainer.appendChild(node);
  }
}

async function loadLog() {
  try {
    const params = new URLSearchParams();
    const since = localInputToIso(logFilterSince.value);
    const until = localInputToIso(logFilterUntil.value);
    if (since) params.set("since", since);
    if (until) params.set("until", until);

    const res = await fetch(`/api/log?${params.toString()}`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    lastLogEvents = data.events || [];
    renderLog(lastLogEvents);
    if (document.activeElement !== logMaxEntriesInput) {
      logMaxEntriesInput.value = data.max_entries;
    }
  } catch (err) {
    emptyState(logContainer, t("msg.loadErrorLog", { detail: err.message }));
  }
}

logFilterSince.addEventListener("change", loadLog);
logFilterUntil.addEventListener("change", loadLog);

logFilterClearBtn.addEventListener("click", () => {
  logFilterSince.value = "";
  logFilterUntil.value = "";
  loadLog();
});

logClearBtn.addEventListener("click", async () => {
  if (!(await confirmDialog(t("msg.logClearConfirm"), { danger: true }))) return;
  try {
    const res = await fetch("/api/log/clear", { method: "POST" });
    const data = await res.json();
    if (!res.ok || !data.success) throw new Error(apiErrorMessage(data, res));
    expandedLogIds.clear();
    await loadLog();
  } catch (err) {
    showToast(t("msg.logClearFailed", { detail: err.message }), true);
  }
});

logMaxEntriesInput.addEventListener("change", async () => {
  const value = parseInt(logMaxEntriesInput.value, 10);
  if (!value || value < 10 || value > 1000) {
    showToast(t("msg.logMaxEntriesInvalid"), true);
    await loadLog();
    return;
  }
  try {
    const res = await fetch("/api/log/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ max_entries: value }),
    });
    const data = await res.json();
    if (!res.ok || !data.success) throw new Error(apiErrorMessage(data, res));
    showToast(t("msg.logMaxEntriesSaved"));
    await loadLog();
  } catch (err) {
    showToast(t("msg.logMaxEntriesSaveFailed", { detail: err.message }), true);
  }
});

loadLog();
setInterval(loadLog, REFRESH_MS);

// --------------------------------------------------------------------
// Re-render every section's cached data with the newly selected
// language - called once by the i18n language-change listener above.
// Static markup (data-i18n elements already in the DOM) is retranslated
// by window.i18n.setLanguage() itself before this runs.
// --------------------------------------------------------------------

function rerenderEverything() {
  renderRaid(lastRaidData);
  renderSummaryStorage();
  if (diskCardsTabContainer) renderDisks(lastDisksData, diskCardsTabContainer, "disks-tab-cards");
  // Live cards carry translated titles/axis text - rebuild them.
  summaryEls.system.innerHTML = "";
  summaryEls.network.innerHTML = "";
  renderSummaryLive();
  loadRawDisks(); // not cache-driven like the others - has no lastX variable of its own, a fresh fetch is cheap and guarantees correctness
  renderUsers(lastKnownUsersData);
  renderGroupsChecklist(lastKnownGroupsData);
  renderShares(lastSharesData);
  renderSshKeys(lastSshKeysData);
  if (lastNetworkData) renderNetwork(lastNetworkData);
  renderLog(lastLogEvents);
  if (lastUpdateCheck) renderUpdateInfo(lastUpdateCheck);
  if (lastSystemUpdateCheck) renderSystemUpdateInfo(lastSystemUpdateCheck);
  updatesConsoleEl.dataset.placeholder = t("ui.updates.consoleIdle");
}

// --------------------------------------------------------------------
// Statusbar - CPU/disk/network, polled independently of everything
// else above (much shorter interval) since it lives outside <main> and
// stays visible across every tab.
// --------------------------------------------------------------------

// --------------------------------------------------------------------
// Summary tab: three fixed sections (Storage / System / Network).
// Section order is draggable; cards reorder only inside their own
// section; right-click on a section title (or its ... button) opens a
// checklist of everything that section could show. Order and hidden
// items are stored server-side via the generic /api/layout/<key> list
// store, like the card order always was.
// History for the charts is in memory only (ring buffer, ~5 min at the
// statusbar's 2 s poll) - a service restart or page reload starts it
// empty, nothing is written to disk.
// --------------------------------------------------------------------

const SUMMARY_HISTORY_MAX = 150;
const SUMMARY_HIDDEN_KEY = "summary-hidden";
const summaryHistory = { cpu: [], mem: [], nets: {} };
let summaryNetNames = [];
let summaryLiveUnavailable = false;
let lastSummaryLive = null;

const summaryEls = {
  storage: document.getElementById("summary-storage"),
  system: document.getElementById("summary-system"),
  network: document.getElementById("summary-network"),
};
const summaryMenuEl = document.getElementById("summary-menu");

function summaryHiddenSet() {
  return new Set(cardOrderCache[SUMMARY_HIDDEN_KEY] || []);
}

function pushHistory(arr, value) {
  arr.push(value);
  if (arr.length > SUMMARY_HISTORY_MAX) arr.shift();
}

// Hand-rolled SVG line chart. series: [{values, cls}], values newest
// last, right-aligned so a fresh history grows in from the right edge.
// fixedMax: 100 for percentages; otherwise scaled to the visible peak
// with a floor so an idle line doesn't zoom into noise.
function lineChartSvg(series, { fixedMax = null, floorMax = 1 } = {}) {
  const W = 300;
  const H = 64;
  const step = W / (SUMMARY_HISTORY_MAX - 1);
  const peak = Math.max(floorMax, ...series.map((s) => Math.max(0, ...s.values)));
  const max = fixedMax || peak * 1.1;
  let out = `<svg class="chart" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img">`;
  out += `<line class="chart-grid" x1="0" y1="${H / 2}" x2="${W}" y2="${H / 2}"/>`;
  series.forEach((s, idx) => {
    if (!s.values.length) return;
    const n = s.values.length;
    const pts = s.values.map((v, i) => {
      const x = W - (n - 1 - i) * step;
      const y = H - Math.min(v / max, 1) * (H - 2) - 1;
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    });
    if (idx === 0) {
      const firstX = W - (n - 1) * step;
      out += `<polygon class="chart-area ${s.cls}" points="${firstX.toFixed(1)},${H} ${pts.join(" ")} ${W},${H}"/>`;
    }
    out += `<polyline class="chart-line ${s.cls}" points="${pts.join(" ")}"/>`;
  });
  return out + "</svg>";
}

function chartAxisHtml() {
  return `<div class="chart-axis"><span>${t("ui.summary.chartStart")}</span><span>${t("ui.summary.chartNow")}</span></div>`;
}

function buildLiveCard(id, title) {
  const art = document.createElement("article");
  art.className = "card live-card";
  art.dataset.cardId = id;
  art.draggable = true;
  art.innerHTML =
    `<div class="card-head"><span class="name"></span><span class="live-val"></span></div>` +
    `<div class="chart-wrap"></div>${chartAxisHtml()}`;
  art.querySelector(".name").textContent = title;
  return art;
}

// Keep a column's cards in `ids` order without recreating the ones that
// already exist (they update every 2 s; rebuilding would also cancel a
// drag in progress).
function reconcileCards(container, ids, create) {
  container.querySelectorAll(":scope > .empty-state").forEach((e) => e.remove());
  const existing = new Map();
  container.querySelectorAll(":scope > .card").forEach((el) => existing.set(el.dataset.cardId, el));
  for (const [id, el] of existing) if (!ids.includes(id)) el.remove();
  ids.forEach((id, i) => {
    const el = existing.get(id) || create(id);
    const at = container.children[i];
    if (at !== el) container.insertBefore(el, at || null);
  });
  if (!ids.length) emptyState(container, t("ui.summary.nothingShown"));
}

function summaryOrderedIds(key, ids) {
  const fake = ids.map((id) => ({ id }));
  return applyCardOrder(key, fake, (x) => x.id).map((x) => x.id);
}

function summaryAllItems(section) {
  if (section === "system") {
    return [{ id: "sys:cpu", label: t("ui.summary.cpuTitle") }, { id: "sys:mem", label: t("ui.summary.memTitle") }];
  }
  if (section === "network") {
    return summaryNetNames.map((n) => ({ id: `net:${n}`, label: n }));
  }
  const items = [];
  for (const a of lastRaidData) items.push({ id: `raid:${a.name}`, label: `${a.path || a.name} (${(a.level || "").toUpperCase()})` });
  for (const d of lastDisksData) items.push({ id: `disk:${d.name}`, label: `${d.path || d.name}${d.model ? " - " + d.model : ""}` });
  return items;
}

function renderSummaryStorage() {
  if (draggedCard || !summaryEls.storage) return;
  const container = summaryEls.storage;
  const hidden = summaryHiddenSet();
  const entries = [];
  for (const a of lastRaidData) if (!hidden.has(`raid:${a.name}`)) entries.push({ id: `raid:${a.name}`, kind: "raid", data: a });
  for (const d of lastDisksData) if (!hidden.has(`disk:${d.name}`)) entries.push({ id: `disk:${d.name}`, kind: "disk", data: d });
  const ordered = applyCardOrder("summary-storage", entries, (e) => e.id);
  // The system disk always leads, as it always did.
  ordered.sort((a, b) => (b.data.is_boot_disk ? 1 : 0) - (a.data.is_boot_disk ? 1 : 0));

  container.innerHTML = "";
  if (!ordered.length) {
    emptyState(container, summaryAllItems("storage").length ? t("ui.summary.nothingShown") : t("msg.empty.disks"));
    return;
  }
  for (const e of ordered) {
    const node = e.kind === "disk" ? buildDiskCard(e.data) : buildSummaryRaidCard(e.data);
    const card = e.kind === "disk" ? node.querySelector(".card") : node;
    card.dataset.cardId = e.id;
    container.appendChild(node);
  }
}

// Compact, monitoring-only array card (management stays in the Disks
// and arrays tab).
function buildSummaryRaidCard(arr) {
  const art = document.createElement("article");
  art.className = "card";
  art.draggable = true;
  art.innerHTML =
    `<div class="card-head"><span class="badge"></span><span class="name"></span><span class="level pill"></span></div>` +
    `<dl class="facts"><div><dt>${t("ui.raidCard.state")}</dt><dd class="state"></dd></div></dl>` +
    `<div class="usage-bar"></div><div class="sync-slot"></div>`;
  art.querySelector(".badge").classList.add(arr.health || "unknown");
  art.querySelector(".name").textContent = arr.path || arr.name;
  art.querySelector(".level").textContent = (arr.level || "").toUpperCase();
  art.querySelector(".state").textContent = arr.array_state || (arr.active ? "active" : "inactive");
  renderUsageBar(art.querySelector(".usage-bar"), arr.usage);
  if (raidIsSyncing(arr)) {
    art.querySelector(".sync-slot").appendChild(buildSyncProgress(arr));
    art.querySelector(".badge").classList.toggle("recovering", arr.progress_action === "recovery");
  }
  return art;
}

function renderSummaryLive() {
  if (!summaryEls.system) return;
  const hidden = summaryHiddenSet();
  const sysIds = summaryOrderedIds("summary-system", ["sys:cpu", "sys:mem"].filter((id) => !hidden.has(id)));
  if (!draggedCard) {
    reconcileCards(summaryEls.system, sysIds, (id) => buildLiveCard(id, id === "sys:cpu" ? t("ui.summary.cpuTitle") : t("ui.summary.memTitle")));
    const netIds = summaryOrderedIds("summary-network", summaryNetNames.map((n) => `net:${n}`).filter((id) => !hidden.has(id)));
    reconcileCards(summaryEls.network, netIds, (id) => buildLiveCard(id, id.slice(4)));
  }

  const setCard = (container, id, valueHtml, chartHtml) => {
    const el = container.querySelector(`:scope > .card[data-card-id="${CSS.escape(id)}"]`);
    if (!el) return;
    el.querySelector(".live-val").innerHTML = valueHtml;
    el.querySelector(".chart-wrap").innerHTML = chartHtml;
  };
  const d = lastSummaryLive;
  const dash = "\u2013";
  if (summaryLiveUnavailable || !d) {
    const txt = summaryLiveUnavailable ? t("ui.statusbar.unavailable") : dash;
    setCard(summaryEls.system, "sys:cpu", txt, "");
    setCard(summaryEls.system, "sys:mem", txt, "");
    return;
  }
  setCard(summaryEls.system, "sys:cpu", `${d.cpu_percent.toFixed(1)}%`,
    lineChartSvg([{ values: summaryHistory.cpu, cls: "s-cpu" }], { fixedMax: 100 }));
  setCard(summaryEls.system, "sys:mem", `${d.mem_percent.toFixed(1)}% <span class="live-sub">${d.mem_used_gib} / ${d.mem_total_gib} GiB</span>`,
    lineChartSvg([{ values: summaryHistory.mem, cls: "s-mem" }], { fixedMax: 100 }));
  for (const name of summaryNetNames) {
    const info = (d.net_interfaces || {})[name];
    const h = summaryHistory.nets[name] || { up: [], down: [] };
    setCard(summaryEls.network, `net:${name}`,
      `<span class="up">\u2191 ${formatRate(info && info.up)}</span> <span class="sep">/</span> <span class="down">\u2193 ${formatRate(info && info.down)}</span>`,
      lineChartSvg([{ values: h.down, cls: "s-down" }, { values: h.up, cls: "s-up" }], { floorMax: 10 * 1024 }));
  }
}

function updateSummaryLive(data) {
  summaryLiveUnavailable = false;
  lastSummaryLive = data;
  pushHistory(summaryHistory.cpu, data.cpu_percent);
  pushHistory(summaryHistory.mem, data.mem_percent);
  const nics = data.net_interfaces || {};
  summaryNetNames = Object.keys(nics).sort();
  for (const name of summaryNetNames) {
    const h = (summaryHistory.nets[name] = summaryHistory.nets[name] || { up: [], down: [] });
    pushHistory(h.up, nics[name].up_bps);
    pushHistory(h.down, nics[name].down_bps);
  }
  renderSummaryLive();
}

function updateSummaryUnavailable() {
  summaryLiveUnavailable = true;
  renderSummaryLive();
}

// ---- show/hide checklist -------------------------------------------------

let summaryMenuSection = null;

function closeSummaryMenu() {
  summaryMenuEl.hidden = true;
  summaryMenuSection = null;
}

function openSummaryMenu(section, x, y) {
  summaryMenuSection = section;
  const items = summaryAllItems(section);
  const hidden = summaryHiddenSet();
  summaryMenuEl.innerHTML = "";
  const title = document.createElement("div");
  title.className = "summary-menu-title";
  title.textContent = t("ui.summary.menuTitle");
  summaryMenuEl.appendChild(title);
  if (!items.length) {
    const p = document.createElement("p");
    p.className = "empty-state";
    p.textContent = t("ui.summary.menuEmpty");
    summaryMenuEl.appendChild(p);
  }
  for (const item of items) {
    const label = document.createElement("label");
    label.className = "inline";
    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.checked = !hidden.has(item.id);
    cb.addEventListener("change", () => {
      const now = summaryHiddenSet();
      if (cb.checked) now.delete(item.id); else now.add(item.id);
      saveCardOrder(SUMMARY_HIDDEN_KEY, Array.from(now));
      if (section === "storage") renderSummaryStorage(); else renderSummaryLive();
    });
    label.append(cb, ` ${item.label}`);
    summaryMenuEl.appendChild(label);
  }
  summaryMenuEl.hidden = false;
  const rect = summaryMenuEl.getBoundingClientRect();
  summaryMenuEl.style.left = `${Math.max(8, Math.min(x, window.innerWidth - rect.width - 8))}px`;
  summaryMenuEl.style.top = `${Math.max(8, Math.min(y, window.innerHeight - rect.height - 8))}px`;
}

document.querySelectorAll("[data-summary-title]").forEach((h2) => {
  h2.addEventListener("contextmenu", (ev) => {
    ev.preventDefault();
    openSummaryMenu(h2.dataset.summaryTitle, ev.clientX, ev.clientY);
  });
});
document.querySelectorAll("[data-summary-menu]").forEach((btn) => {
  btn.addEventListener("click", (ev) => {
    ev.stopPropagation();
    const r = btn.getBoundingClientRect();
    openSummaryMenu(btn.dataset.summaryMenu, r.left, r.bottom + 4);
  });
});
document.addEventListener("click", (ev) => {
  if (!summaryMenuEl.hidden && !summaryMenuEl.contains(ev.target)) closeSummaryMenu();
});
document.addEventListener("keydown", (ev) => {
  if (ev.key === "Escape") closeSummaryMenu();
});

function initSummary() {
  const sections = document.getElementById("summary-sections");
  wireSectionDragging(sections, "summary-sections", { horizontal: true });
  wireCardDragging(summaryEls.storage, "summary-storage");
  wireCardDragging(summaryEls.system, "summary-system");
  wireCardDragging(summaryEls.network, "summary-network");
  applySavedSectionOrder(sections, "summary-sections");
  renderSummaryLive();
}

function formatRate(rate) {
  if (!rate) return "\u2013";
  const val = Number.isInteger(rate.value) ? rate.value : rate.value.toFixed(1);
  return `${val} <span class="unit">${rate.unit}</span>`;
}

async function loadStatusbar() {
  const dot = document.getElementById("statusbar-dot");
  // The same fetch also feeds the Summary tab's live cards and charts
  // (see updateSummaryLive) - one request, not two.
  try {
    const res = await fetch("/api/system-stats");
    const data = await res.json();
    if (!data.available) {
      // Keep the plain "unavailable" text in all four value boxes - they
      // have fixed reserved widths (see CSS) sized for short numbers, so
      // splicing the longer error detail into one of them would just get
      // clipped. The detail goes in a title tooltip instead.
      const detail = data.error_code ? window.i18n.errorText(data.error_code) : "";
      for (const id of ["stat-cpu-val", "stat-mem-val", "stat-disk-val", "stat-net-val"]) {
        const el = document.getElementById(id);
        el.textContent = t("ui.statusbar.unavailable");
        el.title = detail;
      }
      updateSummaryUnavailable();
      if (dot) dot.style.background = "var(--crit)";
      return;
    }
    document.getElementById("stat-cpu-val").textContent = `${data.cpu_percent.toFixed(1)}%`;
    document.getElementById("stat-cpu-val").title = "";
    const memEl = document.getElementById("stat-mem-val");
    memEl.textContent = `${data.mem_percent.toFixed(1)}%`;
    memEl.title = `${data.mem_used_gib} / ${data.mem_total_gib} GiB`;
    const diskEl = document.getElementById("stat-disk-val");
    diskEl.title = "";
    diskEl.innerHTML =
      `<span class="up">R ${formatRate(data.disk_read)}</span><span class="sep">/</span><span class="down">W ${formatRate(data.disk_write)}</span>`;
    const netEl = document.getElementById("stat-net-val");
    netEl.title = "";
    netEl.innerHTML =
      `<span class="up">\u2191 ${formatRate(data.net_up)}</span><span class="sep">/</span><span class="down">\u2193 ${formatRate(data.net_down)}</span>`;
    if (dot) dot.style.background = "var(--ok)";

    updateSummaryLive(data);
  } catch (err) {
    if (dot) dot.style.background = "var(--crit)";
  }
}

// --------------------------------------------------------------------
// Updates tab - system (apt) packages and nas-monitor itself. Both
// kinds install in a detached background process on the server; the
// console below tails their log (system-update.log / self-update.log)
// by byte offset, so each poll only fetches what's new. The statusbar
// "System / Aplikacja" segment shows the result of the same checks and
// opens this tab on click. Each check does a real `apt-get update` /
// `git fetch`, so - unlike the rest of the statusbar - they're not
// polled continuously (see UPDATE_CHECK_INTERVAL_MS below).
// --------------------------------------------------------------------

const updateStatusTextEl = document.getElementById("update-status-text");
const updateErrorEl = document.getElementById("update-error");
const updateApplyBtn = document.getElementById("update-apply-btn");
const systemUpdateStatusTextEl = document.getElementById("system-update-status-text");
const systemUpdateErrorEl = document.getElementById("system-update-error");
const systemUpdateSelectedBtn = document.getElementById("system-update-selected-btn");
const systemUpdateAllBtn = document.getElementById("system-update-all-btn");
const systemUpdateSelectAll = document.getElementById("system-update-select-all");
const systemUpdateTableWrap = document.getElementById("system-update-table-wrap");
const systemUpdateTbody = document.getElementById("system-update-tbody");
const updatesRebootBanner = document.getElementById("updates-reboot-banner");

async function rebootSystem(force) {
  if (!force && !(await confirmDialog(t("ui.updates.rebootConfirm"), { danger: true }))) return;
  try {
    const res = await fetch("/api/system/reboot", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ force: force === true }) });
    const data = await res.json();
    if (res.ok && data.success) {
      showToast(t("msg.rebootStarted"));
      return;
    }
    if (data.error_code === "system_update.tasks_running" && !force) {
      if (await confirmDialog(t("ui.updates.rebootTasksRunning", { tasks: (data.error_context || {}).tasks || "" }), { danger: true })) await rebootSystem(true);
      return;
    }
    showToast(apiErrorMessage(data, res), true);
  } catch (err) {
    showToast(t("msg.connectionErrorDetail", { detail: err.message }), true);
  }
}
document.getElementById("updates-reboot-btn").addEventListener("click", () => rebootSystem(false));
document.getElementById("updates-reboot-link").addEventListener("click", () => rebootSystem(false));
const updatesRecheckBtn = document.getElementById("updates-recheck-btn");
const updatesConsoleEl = document.getElementById("updates-console");
const updatesConsoleStatusEl = document.getElementById("updates-console-status");
const statusbarVersionBtn = document.getElementById("statusbar-version-btn");
const statusbarAppVal = document.getElementById("statusbar-app-val");
const statusbarSystemVal = document.getElementById("statusbar-system-val");

updatesConsoleEl.dataset.placeholder = t("ui.updates.consoleIdle");
const CONSOLE_MAX_CHARS = 200000;
const CONSOLE_POLL_MS = 1500;

let lastUpdateCheck = null;
let lastSystemUpdateCheck = null;
let updatesBusy = false; // an install (system or app) is in progress
let consoleKind = null; // "system" | "app" while the console is tailing a log
let consoleOffset = 0;
let consoleTimer = null;
let consoleFailures = 0;
const selectedPackages = new Set();

function consoleAppend(text, reset) {
  if (reset) updatesConsoleEl.textContent = "";
  if (!text) return;
  const atBottom = updatesConsoleEl.scrollHeight - updatesConsoleEl.scrollTop - updatesConsoleEl.clientHeight < 40;
  let content = updatesConsoleEl.textContent + text;
  if (content.length > CONSOLE_MAX_CHARS) content = content.slice(content.length - CONSOLE_MAX_CHARS);
  updatesConsoleEl.textContent = content;
  if (atBottom) updatesConsoleEl.scrollTop = updatesConsoleEl.scrollHeight;
}

function stopConsolePoll() {
  if (consoleTimer) clearTimeout(consoleTimer);
  consoleTimer = null;
}

function startConsole(kind, { clear = true } = {}) {
  stopConsolePoll();
  consoleKind = kind;
  consoleOffset = 0;
  consoleFailures = 0;
  if (clear) updatesConsoleEl.textContent = "";
  const title = kind === "system" ? t("ui.updates.consoleSystemTitle") : t("ui.updates.consoleAppTitle");
  updatesConsoleStatusEl.textContent = `${title} - ${t("ui.updates.consoleRunning")}`;
  updatesConsoleStatusEl.classList.add("update-pending");
  consoleTimer = setTimeout(pollConsole, 400);
}

async function pollConsole() {
  consoleTimer = null;
  const kind = consoleKind;
  if (!kind) return;
  const url = kind === "system" ? "/api/system-update/progress" : "/api/update/progress";
  try {
    const res = await fetch(`${url}?offset=${consoleOffset}`);
    const data = await res.json();
    consoleFailures = 0;
    consoleAppend(data.chunk, data.reset);
    consoleOffset = data.next_offset || 0;
    if (kind === "system" && data.done && !data.chunk) {
      finishSystemUpdate(data);
      return;
    }
    if (kind === "app" && data.done && !data.chunk) {
      finishAppUpdate(data);
      return;
    }
  } catch (err) {
    consoleFailures += 1;
    if (kind === "app" && consoleFailures >= 2) {
      // install.sh restarts the service as its last step - the poll
      // failing is the expected sign it's happening. Keep polling: once
      // the service answers again the rest of the log (and the verdict
      // line) is still there to read.
      updatesConsoleStatusEl.textContent = t("ui.updates.consoleConnectionLost");
    }
  }
  consoleTimer = setTimeout(pollConsole, CONSOLE_POLL_MS);
}

function finishAppUpdate(data) {
  stopConsolePoll();
  consoleKind = null;
  if (data.exit_code === 0) {
    updatesConsoleStatusEl.textContent = t("ui.updates.consoleAppDone");
    updatesConsoleStatusEl.classList.remove("update-pending");
    // new JS/HTML only arrive with a reload; leave the console readable first
    setTimeout(() => window.location.reload(), 4000);
    return;
  }
  updatesBusy = false;
  updatesConsoleStatusEl.textContent = t("ui.updates.consoleDoneFail", { code: data.exit_code === null ? "?" : data.exit_code });
  syncUpdateButtons();
}

function finishSystemUpdate(data) {
  stopConsolePoll();
  consoleKind = null;
  updatesBusy = false;
  updatesConsoleStatusEl.classList.toggle("update-pending", !!data.reboot_required);
  if (data.exit_code === 0) {
    updatesConsoleStatusEl.textContent = data.reboot_required ? t("ui.updates.consoleDoneReboot") : t("ui.updates.consoleDoneOk");
  } else {
    updatesConsoleStatusEl.textContent = t("ui.updates.consoleDoneFail", { code: data.exit_code === null ? "?" : data.exit_code });
  }
  selectedPackages.clear();
  checkForSystemUpdate();
}

function syncUpdateButtons() {
  const data = lastSystemUpdateCheck;
  const packages = data && data.packages ? data.packages : [];
  const selected = packages.filter((p) => selectedPackages.has(p.name)).length;
  systemUpdateSelectedBtn.textContent = t("ui.updates.installSelectedBtn", { count: selected });
  systemUpdateSelectedBtn.style.display = packages.length ? "" : "none";
  systemUpdateSelectedBtn.disabled = updatesBusy || selected === 0;
  systemUpdateAllBtn.textContent = t("ui.updates.installAllBtn", { count: packages.length });
  systemUpdateAllBtn.style.display = packages.length ? "inline-block" : "none";
  systemUpdateAllBtn.disabled = updatesBusy;
  systemUpdateSelectAll.checked = packages.length > 0 && selected === packages.length;
  systemUpdateSelectAll.indeterminate = selected > 0 && selected < packages.length;
  systemUpdateSelectAll.disabled = updatesBusy;
  systemUpdateSelectAll.setAttribute("aria-label", t("ui.updates.selectAll"));
  systemUpdateTbody.querySelectorAll("input[type=checkbox]").forEach((cb) => (cb.disabled = updatesBusy));
  updatesRecheckBtn.disabled = updatesBusy;
  const app = lastUpdateCheck;
  if (app && app.update_available) updateApplyBtn.disabled = updatesBusy;
}

function renderUpdateInfo(data) {
  lastUpdateCheck = data;
  updateErrorEl.textContent = "";
  if (!data.git_managed) {
    statusbarAppVal.textContent = "\u2013";
    updateStatusTextEl.textContent = t("ui.updates.notGitManaged");
    updateStatusTextEl.classList.remove("update-pending");
    updateApplyBtn.style.display = "none";
    return;
  }

  if (data.error_code) {
    statusbarAppVal.textContent = data.current_version || "\u2013";
    updateStatusTextEl.textContent = "\u2013";
    updateErrorEl.textContent = window.i18n.errorText(data.error_code, data.error_context);
    updateApplyBtn.style.display = "none";
    return;
  }

  if (data.update_available) {
    statusbarAppVal.textContent = t("ui.statusbar.updateAvailable");
    statusbarAppVal.classList.add("update-pending");
    updateStatusTextEl.textContent = t("ui.updates.updateAvailableStatus", { version: data.latest_version || "?" }) +
      (data.current_version ? ` (${t("ui.updates.appCurrent")}: ${data.current_version})` : "");
    updateStatusTextEl.classList.add("update-pending");
    updateApplyBtn.style.display = "inline-block";
    updateApplyBtn.textContent = t("ui.updates.applyAppBtn", { version: data.latest_version || "?" });
    updateApplyBtn.disabled = updatesBusy;
  } else {
    statusbarAppVal.textContent = data.current_version || "\u2013";
    statusbarAppVal.classList.remove("update-pending");
    updateStatusTextEl.textContent = t("ui.updates.upToDate", { version: data.current_version || "?" });
    updateStatusTextEl.classList.remove("update-pending");
    updateApplyBtn.style.display = "none";
  }
}

async function checkForUpdate() {
  try {
    const res = await fetch("/api/update/check");
    renderUpdateInfo(await res.json());
  } catch (err) {
    updateErrorEl.textContent = t("err._unknown");
  }
}

async function applyUpdate() {
  updatesBusy = true;
  syncUpdateButtons();
  updateErrorEl.textContent = "";
  try {
    const res = await fetch("/api/update/apply", { method: "POST" });
    const data = await res.json();
    if (!data.success) {
      updateErrorEl.textContent = window.i18n.errorText(data.error_code, data.error_context);
      updatesBusy = false;
      syncUpdateButtons();
      return;
    }
    updateStatusTextEl.textContent = t("ui.updates.applyingApp");
    startConsole("app");
  } catch (err) {
    updateErrorEl.textContent = t("err._unknown");
    updatesBusy = false;
    syncUpdateButtons();
  }
}

updateApplyBtn.addEventListener("click", applyUpdate);
statusbarVersionBtn.addEventListener("click", () => activateTab("updates", { refresh: true }));

function renderPackageRows(packages) {
  systemUpdateTbody.textContent = "";
  for (const pkg of packages) {
    const tr = document.createElement("tr");
    const tdCheck = document.createElement("td");
    tdCheck.className = "col-check";
    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.checked = selectedPackages.has(pkg.name);
    cb.setAttribute("aria-label", pkg.name);
    cb.addEventListener("change", () => {
      if (cb.checked) selectedPackages.add(pkg.name);
      else selectedPackages.delete(pkg.name);
      syncUpdateButtons();
    });
    tdCheck.appendChild(cb);

    const tdName = document.createElement("td");
    const nameEl = document.createElement("span");
    nameEl.className = "mono";
    nameEl.textContent = pkg.name;
    tdName.appendChild(nameEl);
    if (pkg.security) {
      const tag = document.createElement("span");
      tag.className = "updates-security-tag";
      tag.textContent = t("ui.updates.securityTag");
      tdName.appendChild(tag);
    }

    const tdOld = document.createElement("td");
    tdOld.className = "mono updates-version";
    tdOld.textContent = pkg.old_version || "\u2013";
    const tdNew = document.createElement("td");
    tdNew.className = "mono updates-version";
    tdNew.textContent = pkg.new_version || "\u2013";

    tr.append(tdCheck, tdName, tdOld, tdNew);
    systemUpdateTbody.appendChild(tr);
  }
}

function renderSystemUpdateInfo(data) {
  lastSystemUpdateCheck = data;
  systemUpdateErrorEl.textContent = "";
  if (data.error_code) {
    systemUpdateErrorEl.textContent = window.i18n.errorText(data.error_code, data.error_context);
    systemUpdateStatusTextEl.textContent = "\u2013";
    systemUpdateTableWrap.style.display = "none";
    systemUpdateAllBtn.style.display = "none";
    systemUpdateSelectedBtn.style.display = "none";
    statusbarSystemVal.textContent = "\u2013";
    return;
  }
  const packages = data.packages || [];
  const names = new Set(packages.map((p) => p.name));
  for (const name of [...selectedPackages]) if (!names.has(name)) selectedPackages.delete(name);
  updatesRebootBanner.style.display = data.reboot_required ? "block" : "none";
  systemUpdateTableWrap.style.display = packages.length ? "block" : "none";
  renderPackageRows(packages);

  // Statusbar: shown whenever a check has actually completed, not only
  // when there's something to act on, so "up to date" reads as a real
  // status rather than looking like the feature is simply missing.
  if (data.update_available) {
    statusbarSystemVal.textContent = t("ui.statusbar.updateAvailable");
    statusbarSystemVal.classList.add("update-pending");
    systemUpdateStatusTextEl.textContent = t("ui.updates.systemAvailable", { count: data.count });
    systemUpdateStatusTextEl.classList.add("update-pending");
  } else {
    statusbarSystemVal.textContent = data.reboot_required
      ? t("ui.statusbar.systemRebootRequired")
      : t("ui.statusbar.systemUpToDate");
    statusbarSystemVal.classList.toggle("update-pending", !!data.reboot_required);
    systemUpdateStatusTextEl.textContent = t("ui.updates.systemUpToDate");
    systemUpdateStatusTextEl.classList.remove("update-pending");
  }

  // An install started earlier (another tab, or before a page reload)
  // is still going: pick the console back up instead of showing idle.
  if (data.running && !updatesBusy) {
    updatesBusy = true;
    startConsole("system");
  }
  syncUpdateButtons();
}

async function checkForSystemUpdate() {
  systemUpdateErrorEl.textContent = "";
  try {
    const res = await fetch("/api/system-update/check");
    renderSystemUpdateInfo(await res.json());
  } catch (err) {
    systemUpdateErrorEl.textContent = t("err._unknown");
  }
}

async function applySystemUpdate(packages) {
  const count = packages ? packages.length : (lastSystemUpdateCheck && lastSystemUpdateCheck.count) || 0;
  if (!(await confirmDialog(t("msg.confirmApplySystemUpdate", { count }), { danger: true }))) return;
  updatesBusy = true;
  syncUpdateButtons();
  systemUpdateErrorEl.textContent = "";
  try {
    const res = await fetch("/api/system-update/apply", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(packages ? { packages } : {}),
    });
    const data = await res.json();
    if (!data.success) {
      systemUpdateErrorEl.textContent = window.i18n.errorText(data.error_code, data.error_context);
      updatesBusy = false;
      syncUpdateButtons();
      return;
    }
    startConsole("system");
  } catch (err) {
    systemUpdateErrorEl.textContent = t("err._unknown");
    updatesBusy = false;
    syncUpdateButtons();
  }
}

systemUpdateSelectedBtn.addEventListener("click", () => {
  const packages = ((lastSystemUpdateCheck && lastSystemUpdateCheck.packages) || [])
    .map((p) => p.name)
    .filter((name) => selectedPackages.has(name));
  if (packages.length) applySystemUpdate(packages);
});
systemUpdateAllBtn.addEventListener("click", () => applySystemUpdate(null));
systemUpdateSelectAll.addEventListener("change", () => {
  const packages = (lastSystemUpdateCheck && lastSystemUpdateCheck.packages) || [];
  selectedPackages.clear();
  if (systemUpdateSelectAll.checked) packages.forEach((p) => selectedPackages.add(p.name));
  renderPackageRows(packages);
  syncUpdateButtons();
});
updatesRecheckBtn.addEventListener("click", () => {
  systemUpdateStatusTextEl.textContent = t("ui.updates.checking");
  checkForUpdate();
  checkForSystemUpdate();
});

// Kick off polling now that everything above is declared.
loadUsers();
setInterval(loadUsers, REFRESH_MS);
loadSshKeys();
setInterval(loadSshKeys, REFRESH_MS);
Promise.all([
  loadCardOrder("disks"),
  loadCardOrder("summary-storage"),
  loadCardOrder("summary-system"),
  loadCardOrder("summary-network"),
  loadCardOrder(SUMMARY_HIDDEN_KEY),
]).then(() => {
  initSummary();
  refresh();
  setInterval(refresh, REFRESH_MS);
});
loadRawDisks();
setInterval(loadRawDisks, REFRESH_MS);
loadStatusbar();
setInterval(loadStatusbar, STATUSBAR_REFRESH_MS);

// Reconcile the UI scale with the server's persisted value once on
// load - the head-script/localStorage copy only avoids a flash of the
// wrong size before this can complete (see applyUiScale).
fetch("/api/auth/status").then((r) => r.json()).then((data) => {
  if (data && data.ui_scale) applyUiScale(data.ui_scale);
}).catch(() => {});

const disksTabPanel = document.querySelector('.tab-panel[data-tab="disks"]');
if (disksTabPanel) {
  wireSectionDragging(disksTabPanel, "disks-tab-sections");
  applySavedSectionOrder(disksTabPanel, "disks-tab-sections");
}

// App and system update checks both run on their own periodic timer,
// unified to the same model (his explicit ask - the app check used to
// also re-run every time the account dialog opened, on top of this
// same interval, which read as redundant and noisy alongside the
// system check's already-periodic behavior). Opening the Updates tab
// also fires an immediate fresh check on top of this (see
// tabRefreshFns) - this interval only governs how often the
// statusbar refreshes itself in the background, unattended. 6h (his
// explicit preference, revised from an initial 30 min): neither GitHub
// releases nor apt's package index change often enough to justify
// checking more frequently than that just to keep the statusbar current.
const UPDATE_CHECK_INTERVAL_MS = 6 * 60 * 60 * 1000;
checkForUpdate();
setInterval(checkForUpdate, UPDATE_CHECK_INTERVAL_MS);
checkForSystemUpdate();
setInterval(checkForSystemUpdate, UPDATE_CHECK_INTERVAL_MS);


// --------------------------------------------------------------------
// Docker tab - only exists when the Docker socket answers: the tab
// button stays hidden otherwise (and is hidden again if Docker goes
// away while the panel is open). Listing + start/stop/restart/pause/
// resume + log tail; creating/removing containers is left to compose
// and Portainer on purpose.
// --------------------------------------------------------------------

const dockerTabBtn = document.getElementById("docker-tab-btn");
const dockerContainerEl = document.getElementById("docker-container");
const dockerLogsDialog = document.getElementById("docker-logs-dialog");
const dockerLogsTitle = document.getElementById("docker-logs-title");
const dockerLogsPre = document.getElementById("docker-logs-pre");
const dockerLogsError = document.getElementById("docker-logs-error");
const DOCKER_HTTPS_PORTS = new Set([443, 8443, 9443]);
let lastDockerSignature = "";
let lastDockerData = null;
let dockerLogsContainer = null;

function dockerStateLabel(state) {
  switch (state) {
    case "running": return t("ui.docker.stateRunning");
    case "exited": return t("ui.docker.stateExited");
    case "paused": return t("ui.docker.statePaused");
    case "restarting": return t("ui.docker.stateRestarting");
    case "created": return t("ui.docker.stateCreated");
    case "dead": return t("ui.docker.stateDead");
    default: return state || "?";
  }
}

function dockerButtonsFor(state) {
  if (state === "running") return ["pause", "restart", "stop"];
  if (state === "paused") return ["unpause", "stop"];
  if (state === "restarting") return ["stop"];
  return ["start"];
}

function dockerActionLabel(action) {
  switch (action) {
    case "start": return t("ui.docker.startBtn");
    case "stop": return t("ui.docker.stopBtn");
    case "restart": return t("ui.docker.restartBtn");
    case "pause": return t("ui.docker.pauseBtn");
    default: return t("ui.docker.unpauseBtn");
  }
}

async function dockerAction(container, action) {
  if (action === "stop" || action === "restart") {
    const key = action === "stop" ? "msg.confirmDockerStop" : "msg.confirmDockerRestart";
    let message = t(key, { name: container.name });
    if (/portainer/i.test(container.name) || /portainer/i.test(container.image)) {
      message += "\n\n" + t("msg.confirmDockerPortainer");
    }
    if (!(await confirmDialog(message, { danger: true }))) return;
  }
  try {
    const res = await fetch(`/api/docker/containers/${encodeURIComponent(container.id)}/${action}`, { method: "POST" });
    const data = await res.json();
    if (!res.ok || !data.success) showToast(apiErrorMessage(data, res), true);
  } catch (err) {
    showToast(t("msg.connectionErrorDetail", { detail: err.message }), true);
  }
  lastDockerSignature = "";
  loadDocker();
}

function buildDockerPorts(container) {
  const wrap = document.createElement("div");
  wrap.className = "docker-ports";
  if (!container.ports.length) {
    const none = document.createElement("span");
    none.className = "field-hint";
    none.textContent = container.host_network ? t("ui.docker.hostNetwork") : t("ui.docker.noPorts");
    wrap.appendChild(none);
    return wrap;
  }
  for (const port of container.ports) {
    if (port.type !== "tcp") {
      const plain = document.createElement("span");
      plain.className = "docker-port mono";
      plain.textContent = `:${port.public}/${port.type}`;
      wrap.appendChild(plain);
      continue;
    }
    const scheme = DOCKER_HTTPS_PORTS.has(port.public) ? "https" : "http";
    const link = document.createElement("a");
    link.className = "docker-port mono";
    link.href = `${scheme}://${window.location.hostname}:${port.public}`;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.textContent = `:${port.public}`;
    wrap.appendChild(link);
  }
  return wrap;
}

function renderDocker(data) {
  dockerContainerEl.textContent = "";
  if (!data.containers.length) {
    emptyState(dockerContainerEl, t("ui.docker.empty"));
    return;
  }
  const table = document.createElement("table");
  table.className = "docker-table";
  table.innerHTML = `<thead><tr><th>${t("ui.docker.colContainer")}</th><th>${t("ui.docker.colState")}</th><th>${t("ui.docker.colPorts")}</th><th></th></tr></thead>`;
  const tbody = document.createElement("tbody");
  for (const c of data.containers) {
    const tr = document.createElement("tr");

    const tdName = document.createElement("td");
    const nameEl = document.createElement("div");
    nameEl.className = "docker-name";
    nameEl.textContent = c.name;
    const imageEl = document.createElement("div");
    imageEl.className = "mono sub";
    imageEl.textContent = c.project ? `${c.image} \u00b7 ${c.project}` : c.image;
    tdName.append(nameEl, imageEl);

    const tdState = document.createElement("td");
    const stateEl = document.createElement("span");
    stateEl.className = "docker-state";
    stateEl.dataset.state = c.state;
    stateEl.textContent = dockerStateLabel(c.state);
    const statusEl = document.createElement("div");
    statusEl.className = "sub";
    statusEl.textContent = c.status;
    tdState.append(stateEl, statusEl);

    const tdPorts = document.createElement("td");
    tdPorts.appendChild(buildDockerPorts(c));

    const tdActions = document.createElement("td");
    tdActions.className = "docker-actions-cell";
    for (const action of dockerButtonsFor(c.state)) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "link-btn" + (action === "stop" ? " danger" : "");
      btn.textContent = dockerActionLabel(action);
      btn.addEventListener("click", () => dockerAction(c, action));
      tdActions.appendChild(btn);
    }
    const logsBtn = document.createElement("button");
    logsBtn.type = "button";
    logsBtn.className = "link-btn";
    logsBtn.textContent = t("ui.docker.logsBtn");
    logsBtn.addEventListener("click", () => openDockerLogs(c));
    tdActions.appendChild(logsBtn);

    tr.append(tdName, tdState, tdPorts, tdActions);
    tbody.appendChild(tr);
  }
  table.appendChild(tbody);
  dockerContainerEl.appendChild(table);
}

async function loadDocker() {
  let data;
  try {
    const res = await fetch("/api/docker/containers");
    data = await res.json();
  } catch (err) {
    return; // transient - keep what's on screen
  }
  const wasHidden = dockerTabBtn.style.display === "none";
  dockerTabBtn.style.display = data.available ? "" : "none";
  if (!data.available) {
    if (dockerTabBtn.classList.contains("active")) activateTab(tabButtons[0].dataset.tab);
    lastDockerSignature = "";
    return;
  }
  // Restoring the remembered tab happens before this first answer:
  // if it was Docker, go back to it now that the button exists.
  if (wasHidden && localStorage.getItem("nas-monitor-tab") === "docker") activateTab("docker");
  const signature = JSON.stringify(data);
  if (signature === lastDockerSignature) return; // don't rebuild the rows under the mouse
  lastDockerSignature = signature;
  lastDockerData = data;
  renderDocker(data);
}

async function loadDockerLogs() {
  if (!dockerLogsContainer) return;
  dockerLogsError.textContent = "";
  try {
    const res = await fetch(`/api/docker/containers/${encodeURIComponent(dockerLogsContainer.id)}/logs?tail=300`);
    const data = await res.json();
    if (!res.ok || !data.success) {
      dockerLogsError.textContent = apiErrorMessage(data, res);
      return;
    }
    dockerLogsPre.textContent = data.logs || t("ui.docker.logsEmpty");
    dockerLogsPre.scrollTop = dockerLogsPre.scrollHeight;
  } catch (err) {
    dockerLogsError.textContent = t("msg.connectionErrorDetail", { detail: err.message });
  }
}

function openDockerLogs(container) {
  dockerLogsContainer = container;
  dockerLogsTitle.textContent = t("ui.docker.logsTitle", { name: container.name });
  dockerLogsPre.textContent = "";
  dockerLogsDialog.showModal();
  loadDockerLogs();
}

document.getElementById("docker-logs-refresh").addEventListener("click", loadDockerLogs);
document.getElementById("docker-logs-close").addEventListener("click", () => dockerLogsDialog.close());

tabRefreshFns.docker = () => {
  lastDockerSignature = "";
  loadDocker();
};
window.i18n.onLanguageChange(() => {
  if (lastDockerData) renderDocker(lastDockerData);
});
loadDocker();
setInterval(loadDocker, REFRESH_MS);


// --------------------------------------------------------------------
// Alerts tab - the engine itself lives on the server (nas_monitor/
// alerts.py) and keeps running with the panel closed; this is its
// window: the active alerts, the history, the settings (including
// SMTP) and the routine health jobs (scrub + smartd). The tab badge and
// the banner under the header stay current from anywhere in the panel.
// Alert texts come from i18n templates filled with the alert's params;
// everything is inserted with textContent - names of containers,
// mounts and shares are not trusted markup.
// --------------------------------------------------------------------

const alertsTabBtnEl = document.querySelector('.tab-btn[data-tab="alerts"]');
const alertsTabBadge = document.getElementById("alerts-tab-badge");
const alertsBannerEl = document.getElementById("alerts-banner");
const alertsStatusLine = document.getElementById("alerts-status-line");
const alertsEngineBanner = document.getElementById("alerts-engine-banner");
const alertsSendBanner = document.getElementById("alerts-send-banner");
const alertsActiveEl = document.getElementById("alerts-active");
const alertsHistoryEl = document.getElementById("alerts-history");
const alertsForm = document.getElementById("alerts-config-form");
const alertsConfigError = document.getElementById("alerts-config-error");
const alertsCheckBtn = document.getElementById("alerts-check-btn");
const alertsSaveBtn = document.getElementById("alerts-save-btn");
const alertsTestBtn = document.getElementById("alerts-test-btn");
let lastAlertsData = null;
let lastAlertsListSignature = "";
let alertsFormDirty = false;
let alertsPasswordSet = false;

function alertSeverityLabel(severity) {
  if (severity === "critical") return t("ui.alerts.sevCritical");
  if (severity === "warning") return t("ui.alerts.sevWarning");
  return t("ui.alerts.sevInfo");
}

function alertParams(alert) {
  const params = {};
  for (const [key, value] of Object.entries(alert.params || {})) {
    params[key] = value === null || value === undefined ? "?" : value;
  }
  params.subject = alert.subject || "";
  if ("free_bytes" in params) params.free = formatBytesIec(params.free_bytes);
  if ("used_bytes" in params) params.used = formatBytesIec(params.used_bytes);
  if ("limit_bytes" in params) params.limit = formatBytesIec(params.limit_bytes);
  return params;
}

function alertText(alert) {
  return t("ui.alerts.kind." + alert.kind, alertParams(alert));
}

async function alertsPost(url, body) {
  const options = { method: "POST" };
  if (body !== undefined) {
    options.headers = { "Content-Type": "application/json" };
    options.body = JSON.stringify(body);
  }
  const res = await fetch(url, options);
  let data = {};
  try {
    data = await res.json();
  } catch (err) {
    data = {};
  }
  return { res, data, ok: res.ok && data.success !== false };
}

function renderAlertsActive(data) {
  alertsActiveEl.textContent = "";
  if (!data.active.length) {
    emptyState(alertsActiveEl, t("ui.alerts.activeEmpty"));
    return;
  }
  for (const alert of data.active) {
    const row = document.createElement("div");
    row.className = "alert-row" + (alert.acked ? " acked" : "");
    row.dataset.severity = alert.severity;

    const dot = document.createElement("span");
    dot.className = "alert-dot";

    const body = document.createElement("div");
    body.className = "alert-body";
    const text = document.createElement("div");
    text.className = "alert-text";
    text.textContent = alertText(alert);
    const sub = document.createElement("div");
    sub.className = "sub";
    const parts = [alertSeverityLabel(alert.severity), t("ui.alerts.since", { time: fmtLogTime(alert.since) })];
    if (alert.acked) parts.push(t("ui.alerts.acked"));
    sub.textContent = parts.join(" \u00b7 ");
    body.append(text, sub);

    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "link-btn";
    btn.textContent = alert.acked ? t("ui.alerts.unackBtn") : t("ui.alerts.ackBtn");
    btn.addEventListener("click", () => ackAlert(alert, !alert.acked));

    row.append(dot, body, btn);
    alertsActiveEl.appendChild(row);
  }
}

function alertEventLabel(event) {
  if (event === "resolved") return t("ui.alerts.eventResolved");
  if (event === "reminder") return t("ui.alerts.eventReminder");
  return t("ui.alerts.eventRaised");
}

function renderAlertsHistory(data) {
  alertsHistoryEl.textContent = "";
  if (!data.history.length) {
    emptyState(alertsHistoryEl, t("ui.alerts.historyEmpty"));
    return;
  }
  const table = document.createElement("table");
  table.className = "alerts-table";
  table.innerHTML = `<thead><tr><th>${t("ui.alerts.colTime")}</th><th>${t("ui.alerts.colEvent")}</th><th>${t("ui.alerts.colDetails")}</th><th>${t("ui.alerts.colMail")}</th></tr></thead>`;
  const tbody = document.createElement("tbody");
  for (const entry of data.history) {
    const tr = document.createElement("tr");
    const tdTime = document.createElement("td");
    tdTime.className = "nowrap";
    tdTime.textContent = fmtLogTime(entry.ts);
    const tdEvent = document.createElement("td");
    const badge = document.createElement("span");
    badge.className = "alert-event";
    badge.dataset.event = entry.event;
    badge.dataset.severity = entry.severity;
    badge.textContent = alertEventLabel(entry.event);
    tdEvent.appendChild(badge);
    const tdText = document.createElement("td");
    tdText.textContent = alertText(entry);
    const tdMail = document.createElement("td");
    tdMail.className = "nowrap";
    const notified = [];
    if (entry.emailed === true || entry.emailed === false) {
      notified.push(`${t("ui.alerts.channelEmail")}: ${entry.emailed ? t("ui.alerts.mailSent") : t("ui.alerts.mailPending")}`);
    }
    if (entry.pushed === true || entry.pushed === false) {
      notified.push(`${t("ui.alerts.channelPush")}: ${entry.pushed ? t("ui.alerts.mailSent") : t("ui.alerts.mailPending")}`);
    }
    tdMail.textContent = notified.length ? notified.join(", ") : t("ui.alerts.mailNone");
    tr.append(tdTime, tdEvent, tdText, tdMail);
    tbody.appendChild(tr);
  }
  table.appendChild(tbody);
  alertsHistoryEl.appendChild(table);
}

function renderAlertsStatus(data) {
  if (!data.enabled) {
    alertsStatusLine.textContent = t("ui.alerts.engineOff");
  } else if (!data.last_check) {
    alertsStatusLine.textContent = t("ui.alerts.lastCheckNever");
  } else {
    alertsStatusLine.textContent = t("ui.alerts.lastCheck", { time: fmtLogTime(data.last_check) });
  }

  let engineMessage = "";
  if (data.enabled && data.engine_stale) engineMessage = t("ui.alerts.engineStale");
  else if (data.engine_error) engineMessage = t("ui.alerts.engineError", { detail: data.engine_error });
  alertsEngineBanner.textContent = engineMessage;
  alertsEngineBanner.style.display = engineMessage ? "flex" : "none";

  const sendError = (data.send && data.send.last_error) || (data.send_ntfy && data.send_ntfy.last_error);
  if (sendError) {
    alertsSendBanner.textContent = t("ui.alerts.sendError", {
      error: window.i18n.errorText(sendError.code, sendError.context),
      count: data.outbox,
    });
    alertsSendBanner.style.display = "flex";
  } else {
    alertsSendBanner.style.display = "none";
  }
}

function updateAlertsIndicators(data) {
  const open = data.active.filter((a) => !a.acked && a.severity !== "info");
  const critical = open.filter((a) => a.severity === "critical").length;
  if (open.length) {
    alertsTabBadge.textContent = String(open.length);
    alertsTabBadge.dataset.severity = critical ? "critical" : "warning";
    alertsTabBadge.style.display = "";
  } else {
    alertsTabBadge.style.display = "none";
  }
  if (critical) {
    alertsBannerEl.className = "health-alert crit alerts-banner";
    alertsBannerEl.textContent = t("ui.alertsBanner.critical", { count: critical });
    alertsBannerEl.style.display = "block";
  } else if (open.length) {
    alertsBannerEl.className = "health-alert warn alerts-banner";
    alertsBannerEl.textContent = t("ui.alertsBanner.warning", { count: open.length });
    alertsBannerEl.style.display = "block";
  } else {
    alertsBannerEl.style.display = "none";
  }
}

function applyAlertsOverview(data) {
  lastAlertsData = data;
  updateAlertsIndicators(data);
  renderAlertsStatus(data);
  const signature = JSON.stringify([data.active, data.history]);
  if (signature === lastAlertsListSignature) return; // don't rebuild rows under the mouse
  lastAlertsListSignature = signature;
  renderAlertsActive(data);
  renderAlertsHistory(data);
}

async function loadAlerts() {
  try {
    const res = await fetch("/api/alerts");
    if (!res.ok) return;
    applyAlertsOverview(await res.json());
  } catch (err) {
    // transient - keep what's on screen
  }
}

async function ackAlert(alert, ack) {
  try {
    const { res, data, ok } = await alertsPost("/api/alerts/ack", { key: alert.key, ack });
    if (!ok) showToast(apiErrorMessage(data, res), true);
  } catch (err) {
    showToast(t("msg.connectionErrorDetail", { detail: err.message }), true);
  }
  loadAlerts();
}

alertsBannerEl.addEventListener("click", () => activateTab("alerts", { refresh: true }));

alertsCheckBtn.addEventListener("click", async () => {
  alertsCheckBtn.disabled = true;
  try {
    const res = await fetch("/api/alerts/check", { method: "POST" });
    if (res.ok) applyAlertsOverview(await res.json());
  } catch (err) {
    showToast(t("msg.connectionErrorDetail", { detail: err.message }), true);
  } finally {
    alertsCheckBtn.disabled = false;
  }
});

document.getElementById("alerts-history-clear-btn").addEventListener("click", async () => {
  if (!(await confirmDialog(t("msg.confirmAlertsHistoryClear"), { danger: true }))) return;
  try {
    await alertsPost("/api/alerts/history/clear");
  } catch (err) {
    showToast(t("msg.connectionErrorDetail", { detail: err.message }), true);
  }
  loadAlerts();
});

// ---- settings form ------------------------------------------------------

const ALERT_FIELDS = {
  enabled: document.getElementById("alerts-enabled"),
  spaceWarn: document.getElementById("alerts-space-warn"),
  tempWarn: document.getElementById("alerts-temp-warn"),
  repeat: document.getElementById("alerts-repeat"),
  services: document.getElementById("alerts-services"),
  emailEnabled: document.getElementById("alerts-email-enabled"),
  host: document.getElementById("alerts-email-host"),
  port: document.getElementById("alerts-email-port"),
  security: document.getElementById("alerts-email-security"),
  username: document.getElementById("alerts-email-username"),
  password: document.getElementById("alerts-email-password"),
  passwordClear: document.getElementById("alerts-email-password-clear"),
  from: document.getElementById("alerts-email-from"),
  to: document.getElementById("alerts-email-to"),
  language: document.getElementById("alerts-language"),
  ntfyEnabled: document.getElementById("alerts-ntfy-enabled"),
  ntfyServer: document.getElementById("alerts-ntfy-server"),
  ntfyTopic: document.getElementById("alerts-ntfy-topic"),
  ntfyToken: document.getElementById("alerts-ntfy-token"),
  ntfyTokenClear: document.getElementById("alerts-ntfy-token-clear"),
};
const alertsNtfyTokenHint = document.getElementById("alerts-ntfy-token-hint");
const alertsNtfyTokenClearRow = document.getElementById("alerts-ntfy-token-clear-row");
let alertsNtfyTokenSet = false;

function updateAlertsNtfyTokenHint() {
  alertsNtfyTokenHint.textContent = alertsNtfyTokenSet ? t("ui.alerts.ntfyTokenSetHint") : "";
  alertsNtfyTokenClearRow.style.display = alertsNtfyTokenSet ? "" : "none";
}

// A long random topic name is the only "password" of a public ntfy.sh topic.
function randomNtfyTopic() {
  const alphabet = "abcdefghijklmnopqrstuvwxyz0123456789";
  const bytes = new Uint8Array(20);
  crypto.getRandomValues(bytes);
  return "nas-" + Array.from(bytes, (b) => alphabet[b % alphabet.length]).join("");
}
const alertsPasswordHint = document.getElementById("alerts-password-hint");
const alertsPasswordClearRow = document.getElementById("alerts-password-clear-row");

function updateAlertsPasswordHint() {
  alertsPasswordHint.textContent = alertsPasswordSet ? t("ui.alerts.passwordSetHint") : "";
  alertsPasswordClearRow.style.display = alertsPasswordSet ? "" : "none";
}

function fillAlertsForm(cfg) {
  ALERT_FIELDS.enabled.checked = !!cfg.enabled;
  alertsForm.querySelectorAll("input[data-rule]").forEach((input) => {
    input.checked = !!cfg.rules[input.dataset.rule];
  });
  ALERT_FIELDS.spaceWarn.value = cfg.space_warn_percent;
  ALERT_FIELDS.tempWarn.value = cfg.temp_warn_c;
  ALERT_FIELDS.repeat.value = cfg.repeat_hours;
  ALERT_FIELDS.services.value = (cfg.services || []).join(", ");
  const email = cfg.email || {};
  ALERT_FIELDS.emailEnabled.checked = !!email.enabled;
  ALERT_FIELDS.host.value = email.host || "";
  ALERT_FIELDS.port.value = email.port || 587;
  ALERT_FIELDS.security.value = email.security || "starttls";
  ALERT_FIELDS.username.value = email.username || "";
  ALERT_FIELDS.password.value = "";
  ALERT_FIELDS.passwordClear.checked = false;
  ALERT_FIELDS.from.value = email.from || "";
  ALERT_FIELDS.to.value = (email.to || []).join(", ");
  ALERT_FIELDS.language.value = cfg.language || "pl";
  alertsPasswordSet = !!email.password_set;
  updateAlertsPasswordHint();
  const ntfy = cfg.ntfy || {};
  ALERT_FIELDS.ntfyEnabled.checked = !!ntfy.enabled;
  ALERT_FIELDS.ntfyServer.value = ntfy.server || "https://ntfy.sh";
  ALERT_FIELDS.ntfyTopic.value = ntfy.topic || "";
  ALERT_FIELDS.ntfyToken.value = "";
  ALERT_FIELDS.ntfyTokenClear.checked = false;
  alertsNtfyTokenSet = !!ntfy.token_set;
  updateAlertsNtfyTokenHint();
}

function splitList(text) {
  return text.split(/[,;\s]+/).map((part) => part.trim()).filter(Boolean);
}

function readAlertsForm() {
  const rules = {};
  alertsForm.querySelectorAll("input[data-rule]").forEach((input) => {
    rules[input.dataset.rule] = input.checked;
  });
  const email = {
    enabled: ALERT_FIELDS.emailEnabled.checked,
    host: ALERT_FIELDS.host.value.trim(),
    port: Number(ALERT_FIELDS.port.value),
    security: ALERT_FIELDS.security.value,
    username: ALERT_FIELDS.username.value.trim(),
    from: ALERT_FIELDS.from.value.trim(),
    to: splitList(ALERT_FIELDS.to.value),
  };
  // The server never sends the password back: an empty field means "keep".
  if (ALERT_FIELDS.password.value) email.password = ALERT_FIELDS.password.value;
  if (ALERT_FIELDS.passwordClear.checked) email.clear_password = true;
  const ntfy = {
    enabled: ALERT_FIELDS.ntfyEnabled.checked,
    server: ALERT_FIELDS.ntfyServer.value.trim(),
    topic: ALERT_FIELDS.ntfyTopic.value.trim(),
  };
  if (ALERT_FIELDS.ntfyToken.value) ntfy.token = ALERT_FIELDS.ntfyToken.value;
  if (ALERT_FIELDS.ntfyTokenClear.checked) ntfy.clear_token = true;
  return {
    enabled: ALERT_FIELDS.enabled.checked,
    language: ALERT_FIELDS.language.value,
    rules,
    space_warn_percent: Number(ALERT_FIELDS.spaceWarn.value),
    temp_warn_c: Number(ALERT_FIELDS.tempWarn.value),
    repeat_hours: Number(ALERT_FIELDS.repeat.value),
    services: splitList(ALERT_FIELDS.services.value),
    email,
    ntfy,
  };
}

async function loadAlertsConfig({ force = false } = {}) {
  if (alertsFormDirty && !force) return; // never overwrite what's being typed
  try {
    const res = await fetch("/api/alerts/config");
    const data = await res.json();
    if (res.ok && data.success) fillAlertsForm(data.config);
  } catch (err) {
    // transient
  }
}

async function saveAlertsConfig() {
  alertsConfigError.textContent = "";
  try {
    const { res, data, ok } = await alertsPost("/api/alerts/config", readAlertsForm());
    if (!ok) {
      alertsConfigError.textContent = apiErrorMessage(data, res);
      return false;
    }
    alertsFormDirty = false;
    fillAlertsForm(data.config);
    showToast(t("msg.alertsSaved"));
    loadAlerts();
    return true;
  } catch (err) {
    alertsConfigError.textContent = t("msg.connectionErrorDetail", { detail: err.message });
    return false;
  }
}

alertsForm.addEventListener("input", () => { alertsFormDirty = true; });
alertsForm.addEventListener("change", () => { alertsFormDirty = true; });
alertsForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  alertsSaveBtn.disabled = true;
  try {
    await saveAlertsConfig();
  } finally {
    alertsSaveBtn.disabled = false;
  }
});

const alertsNtfyTestBtn = document.getElementById("alerts-ntfy-test-btn");

async function saveAndTestAlerts(button, channel) {
  alertsTestBtn.disabled = alertsNtfyTestBtn.disabled = true;
  try {
    if (!(await saveAlertsConfig())) return;
    const { res, data, ok } = await alertsPost("/api/alerts/test", { channel });
    if (!ok) {
      alertsConfigError.textContent = apiErrorMessage(data, res);
      return;
    }
    showToast(t(channel === "ntfy" ? "msg.alertsTestSentPush" : "msg.alertsTestSent"));
    loadAlerts();
  } catch (err) {
    alertsConfigError.textContent = t("msg.connectionErrorDetail", { detail: err.message });
  } finally {
    alertsTestBtn.disabled = alertsNtfyTestBtn.disabled = false;
  }
}

alertsTestBtn.addEventListener("click", () => saveAndTestAlerts(alertsTestBtn, "email"));
alertsNtfyTestBtn.addEventListener("click", () => saveAndTestAlerts(alertsNtfyTestBtn, "ntfy"));
document.getElementById("alerts-ntfy-generate-btn").addEventListener("click", () => {
  ALERT_FIELDS.ntfyTopic.value = randomNtfyTopic();
  alertsFormDirty = true;
});

// ---- Remote mounts (SMB / NFS / SSHFS) -----------------------------------

const remoteContainer = document.getElementById("remote-container");
const remoteDialog = document.getElementById("remote-dialog");
const remoteForm = document.getElementById("remote-form");
const remoteError = document.getElementById("remote-error");
const remoteSubmit = document.getElementById("remote-submit");
const remoteEl = (id) => document.getElementById("remote-" + id);
let remoteMountsData = [];
let remoteEditingId = null;
let remoteMountpointTouched = false;

async function remoteApi(method, url, body) {
  const options = { method };
  if (body !== undefined) {
    options.headers = { "Content-Type": "application/json" };
    options.body = JSON.stringify(body);
  }
  const res = await fetch(url, options);
  let data = {};
  try {
    data = await res.json();
  } catch (err) {
    data = {};
  }
  return { res, data, ok: res.ok && data.success !== false };
}

async function loadRemoteMounts() {
  if (remoteDialog.open) return;
  try {
    const res = await fetch("/api/remote-mounts");
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    remoteMountsData = data.mounts || [];
    renderRemoteMounts();
  } catch (err) {
    emptyState(remoteContainer, t("msg.loadErrorRemote", { detail: err.message }));
  }
}

function remoteSourceText(m) {
  if (m.protocol === "smb") return `//${m.host}/${m.remote_path}`;
  if (m.protocol === "nfs") return `${m.host}:${m.remote_path}`;
  return `${m.ssh_user}@${m.host}:${m.remote_path}`;
}

function remoteCell(tr, text, { title = false, className = "" } = {}) {
  const td = document.createElement("td");
  td.textContent = text;
  if (title) td.title = text;
  if (className) td.className = className;
  tr.appendChild(td);
  return td;
}

function renderRemoteMounts() {
  remoteContainer.innerHTML = "";
  if (!remoteMountsData.length) {
    emptyState(remoteContainer, t("msg.empty.remote"));
    return;
  }
  const table = document.createElement("table");
  table.className = "share-group-table remote-table";
  table.innerHTML = `<thead><tr><th>${t("ui.remote.colName")}</th><th>${t("ui.remote.colSource")}</th><th>${t("ui.remote.colMountpoint")}</th><th>${t("ui.remote.colStatus")}</th><th></th></tr></thead>`;
  const tbody = document.createElement("tbody");
  for (const m of remoteMountsData) {
    const tr = document.createElement("tr");
    remoteCell(tr, m.name, { title: true });
    remoteCell(tr, `${m.protocol.toUpperCase()} · ${remoteSourceText(m)}`, { title: true, className: "mono" });
    remoteCell(tr, m.mountpoint, { title: true, className: "mono" });

    const status = document.createElement("td");
    const badge = document.createElement("span");
    badge.className = "remote-status " + (m.mounted ? "up" : (m.auto ? "down" : "idle"));
    badge.textContent = m.mounted ? t("ui.remote.mounted") : t("ui.remote.notMounted");
    status.appendChild(badge);
    if (m.mounted && m.usage) {
      const usage = document.createElement("div");
      usage.className = "sub";
      usage.textContent = t("ui.remote.usage", { used: formatBytesIec(m.usage.used_bytes), total: formatBytesIec(m.usage.total_bytes) });
      status.appendChild(usage);
    }
    tr.appendChild(status);

    const actions = document.createElement("td");
    actions.className = "remote-actions";
    const addButton = (label, handler, danger) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "link-btn" + (danger ? " danger" : "");
      b.textContent = label;
      b.addEventListener("click", handler);
      actions.appendChild(b);
    };
    addButton(m.mounted ? t("ui.remote.unmountBtn") : t("ui.remote.mountBtn"), () => remoteToggleMount(m));
    addButton(t("ui.remote.editBtn"), () => openRemoteDialog(m));
    addButton(t("ui.remote.deleteBtn"), () => deleteRemoteMount(m), true);
    tr.appendChild(actions);
    tbody.appendChild(tr);
  }
  table.appendChild(tbody);
  remoteContainer.appendChild(table);
}

function remoteToast(data, okMessage) {
  if (data.mount_error) {
    showToast(t("msg.remoteSavedNotMounted", { detail: window.i18n.errorText(data.mount_error.error_code, data.mount_error.error_context) }), true);
  } else if (data.tasks_updated && data.tasks_updated.length) {
    showToast(t("msg.remoteSavedTasksMoved", { tasks: data.tasks_updated.join(", ") }));
  } else {
    showToast(okMessage);
  }
}

async function remoteToggleMount(m) {
  const action = m.mounted ? "unmount" : "mount";
  try {
    const { res, data, ok } = await remoteApi("POST", `/api/remote-mounts/${m.id}/${action}`);
    if (!ok) {
      showToast(apiErrorMessage(data, res), true);
    } else {
      showToast(t(m.mounted ? "msg.remoteUnmounted" : "msg.remoteMounted", { name: m.name }));
    }
  } catch (err) {
    showToast(t("msg.connectionErrorDetail", { detail: err.message }), true);
  }
  loadRemoteMounts();
}

async function deleteRemoteMount(m) {
  if (!(await confirmDialog(t("msg.confirmRemoteDelete", { name: m.name }), { danger: true }))) return;
  try {
    const { res, data, ok } = await remoteApi("DELETE", `/api/remote-mounts/${m.id}`);
    if (!ok) {
      showToast(apiErrorMessage(data, res), true);
    } else {
      showToast(t("msg.remoteDeleted", { name: m.name }));
    }
  } catch (err) {
    showToast(t("msg.connectionErrorDetail", { detail: err.message }), true);
  }
  loadRemoteMounts();
}

function remoteSlug(name) {
  return name.toLowerCase()
    .replace(/[ąćęłńóśźż]/g, (ch) => POLISH_DIACRITICS[ch] || ch)
    .replace(/[^a-z0-9_-]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 30);
}

function updateRemoteProtocolFields() {
  const protocol = remoteEl("protocol").value;
  remoteEl("smb-fields").style.display = protocol === "smb" ? "" : "none";
  remoteEl("ssh-fields").style.display = protocol === "sshfs" ? "" : "none";
  const labelKey = { smb: "ui.remote.pathLabelSmb", nfs: "ui.remote.pathLabelNfs", sshfs: "ui.remote.pathLabelSsh" }[protocol];
  remoteEl("path-label").textContent = t(labelKey);
  remoteEl("path").placeholder = { smb: "backup", nfs: "/export/backup", sshfs: "/home/user/backup" }[protocol];
  updateRemoteBrowseVisibility();
}

function openRemoteDialog(m) {
  remoteEditingId = m ? m.id : null;
  remoteError.textContent = "";
  remoteMountpointTouched = Boolean(m);
  remoteEl("dialog-title").textContent = t(m ? "ui.remote.editTitle" : "ui.remote.addTitle");
  remoteEl("name").value = m ? m.name : "";
  remoteEl("protocol").value = m ? m.protocol : "smb";
  remoteEl("protocol").disabled = Boolean(m);
  remoteEl("host").value = m ? m.host : "";
  remoteEl("path").value = m ? m.remote_path : "";
  remoteEl("mountpoint").value = m ? m.mountpoint : "";
  remoteEl("auto").checked = m ? m.auto : true;
  remoteEl("readonly").checked = m ? m.read_only : false;
  remoteEl("smb-user").value = m ? (m.smb_user || "") : "";
  remoteEl("smb-password").value = "";
  remoteEl("smb-password-clear").checked = false;
  remoteEl("smb-password-clear-row").style.display = m && m.password_set ? "" : "none";
  remoteEl("smb-password-hint").textContent = m && m.password_set ? t("ui.remote.smbPasswordSetHint") : "";
  remoteEl("smb-domain").value = m ? (m.smb_domain || "") : "";
  remoteEl("smb-version").value = m && m.smb_version ? m.smb_version : "auto";
  remoteEl("ssh-user").value = m ? (m.ssh_user || "") : "";
  remoteEl("ssh-port").value = m && m.ssh_port ? m.ssh_port : 22;
  remoteEl("ssh-key-user").value = m && m.ssh_key_user ? m.ssh_key_user : "nas-sync";
  updateRemoteProtocolFields();
  resetRemoteBrowse();
  remoteDialog.showModal();
}

function readRemoteForm() {
  const protocol = remoteEl("protocol").value;
  const body = {
    name: remoteEl("name").value,
    protocol,
    host: remoteEl("host").value,
    remote_path: remoteEl("path").value,
    mountpoint: remoteEl("mountpoint").value,
    auto: remoteEl("auto").checked,
    read_only: remoteEl("readonly").checked,
  };
  if (protocol === "smb") {
    body.smb_user = remoteEl("smb-user").value;
    body.smb_domain = remoteEl("smb-domain").value;
    body.smb_version = remoteEl("smb-version").value;
    body.password = remoteEl("smb-password").value;
    body.clear_password = remoteEl("smb-password-clear").checked;
  } else if (protocol === "sshfs") {
    body.ssh_user = remoteEl("ssh-user").value;
    body.ssh_port = Number(remoteEl("ssh-port").value);
    body.ssh_key_user = remoteEl("ssh-key-user").value;
  }
  return body;
}

remoteEl("protocol").addEventListener("change", () => { updateRemoteProtocolFields(); resetRemoteBrowse(); });
remoteEl("host").addEventListener("input", resetRemoteBrowse);

function resetRemoteBrowse() {
  remoteEl("share-row").style.display = "none";
  remoteEl("share-select").innerHTML = "";
  remoteEl("browse-status").textContent = "";
  remoteEl("browse-status").classList.remove("error");
}

function updateRemoteBrowseVisibility() {
  const protocol = remoteEl("protocol").value;
  document.getElementById("remote-browse-block").style.display = protocol === "sshfs" ? "none" : "";
  remoteEl("share-label").textContent = t(protocol === "nfs" ? "ui.remote.exportPick" : "ui.remote.sharePick");
}

remoteEl("browse-btn").addEventListener("click", async () => {
  resetRemoteBrowse();
  const status = remoteEl("browse-status");
  const protocol = remoteEl("protocol").value;
  const host = remoteEl("host").value.trim();
  if (!host) {
    status.classList.add("error");
    status.textContent = t("ui.remote.browseNeedHost");
    remoteEl("host").focus();
    return;
  }
  const body = { protocol, host };
  if (protocol === "smb") {
    body.smb_user = remoteEl("smb-user").value;
    body.smb_domain = remoteEl("smb-domain").value;
    body.smb_version = remoteEl("smb-version").value;
    body.password = remoteEl("smb-password").value;
    if (remoteEditingId) body.mount_id = remoteEditingId;
  }
  const btn = remoteEl("browse-btn");
  btn.disabled = true;
  status.textContent = t("ui.remote.browseLoading");
  try {
    const { res, data, ok } = await remoteApi("POST", "/api/remote-mounts/discover", body);
    if (!ok) {
      status.classList.add("error");
      status.textContent = apiErrorMessage(data, res);
      return;
    }
    if (!data.shares.length) {
      status.textContent = t("ui.remote.browseNone");
      return;
    }
    const select = remoteEl("share-select");
    const placeholder = document.createElement("option");
    placeholder.value = "";
    placeholder.textContent = t("ui.remote.browseChoose", { count: data.shares.length });
    select.appendChild(placeholder);
    for (const share of data.shares) {
      const opt = document.createElement("option");
      opt.value = share.name;
      opt.textContent = share.comment ? `${share.name} - ${share.comment}` : share.name;
      select.appendChild(opt);
    }
    const current = remoteEl("path").value.split("/")[0];
    if (protocol === "smb" && data.shares.some((x) => x.name === current)) select.value = current;
    if (protocol === "nfs" && data.shares.some((x) => x.name === remoteEl("path").value)) select.value = remoteEl("path").value;
    status.textContent = "";
    remoteEl("share-row").style.display = "";
  } catch (err) {
    status.classList.add("error");
    status.textContent = t("msg.connectionErrorDetail", { detail: err.message });
  } finally {
    btn.disabled = false;
  }
});

remoteEl("share-select").addEventListener("change", () => {
  const value = remoteEl("share-select").value;
  if (!value) return;
  remoteEl("path").value = value;
  if (!remoteEl("name").value.trim()) {
    const base = value.replace(/^\/+/, "").split("/").pop();
    const fullHost = remoteEl("host").value.trim();
    // an IP address says nothing as a name prefix; a host name's first label does
    const isIp = /^\d{1,3}(\.\d{1,3}){3}$/.test(fullHost) || fullHost.includes(":");
    const host = isIp ? "" : fullHost.split(".")[0];
    remoteEl("name").value = (host ? `${host}-${base}` : base).slice(0, 40);
    remoteEl("name").dispatchEvent(new Event("input"));
  }
});
remoteEl("mountpoint").addEventListener("input", () => { remoteMountpointTouched = true; });
remoteEl("name").addEventListener("input", () => {
  if (remoteMountpointTouched) return;
  const slug = remoteSlug(remoteEl("name").value);
  remoteEl("mountpoint").value = slug ? `/srv/remote/${slug}` : "";
});
remoteEl("cancel").addEventListener("click", () => remoteDialog.close());
document.getElementById("add-remote-btn").addEventListener("click", () => openRemoteDialog(null));

remoteForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  remoteError.textContent = "";
  remoteSubmit.disabled = true;
  try {
    const editing = remoteEditingId !== null;
    const { res, data, ok } = await remoteApi(editing ? "PUT" : "POST", editing ? `/api/remote-mounts/${remoteEditingId}` : "/api/remote-mounts", readRemoteForm());
    if (!ok) {
      remoteError.textContent = apiErrorMessage(data, res);
      return;
    }
    remoteDialog.close();
    remoteToast(data, t("msg.remoteSaved"));
    loadRemoteMounts();
  } catch (err) {
    remoteError.textContent = t("msg.connectionErrorDetail", { detail: err.message });
  } finally {
    remoteSubmit.disabled = false;
  }
});

// ---- Scheduled tasks ---------------------------------------------------------

const tasksContainer = document.getElementById("tasks-container");
const taskDialog = document.getElementById("task-dialog");
const taskForm = document.getElementById("task-form");
const taskError = document.getElementById("task-error");
const taskSubmit = document.getElementById("task-submit");
const taskHistoryDialog = document.getElementById("task-history-dialog");
const taskEl = (id) => document.getElementById("task-" + id);
const TASK_DEFAULT_TIMEOUT = { rsync: 720, rsync_set: 1440, command: 60, system: 10 };
let tasksData = [];
let tasksMounts = [];
let taskEditingId = null;

async function loadTasks() {
  if (taskDialog.open || taskHistoryDialog.open || pathPicker.open) return;
  try {
    const res = await fetch("/api/tasks");
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    tasksData = data.tasks || [];
    tasksMounts = data.remote_mounts || [];
    renderTasks();
    fillTaskLiveSelect();
  } catch (err) {
    emptyState(tasksContainer, t("msg.loadErrorTasks", { detail: err.message }));
  }
}

function pad2(n) { return String(n).padStart(2, "0"); }

function taskScheduleText(s) {
  const time = `${pad2(s.hour ?? 0)}:${pad2(s.minute ?? 0)}`;
  if (s.type === "once") return t("ui.tasks.sched.once", { date: s.date, time });
  if (s.type === "hourly") return t("ui.tasks.sched.hourly", { minute: pad2(s.minute) });
  if (s.type === "daily") return t("ui.tasks.sched.daily", { time });
  if (s.type === "weekly") return t("ui.tasks.sched.weekly", { day: t("ui.tasks.wd" + s.weekday), time });
  return t("ui.tasks.sched.monthly", { day: s.day, time });
}

function taskSummaryText(task) {
  if (task.kind === "rsync_set") {
    const ep = task.remote.endpoint;
    const n = task.items.length;
    return t("ui.tasks.summarySet", { host: `${ep.protocol}://${ep.host}`, count: n, dir: task.remote.side === "source" ? "\u2192 NAS" : "NAS \u2192" });
  }
  if (task.kind === "rsync") {
    let source = task.source;
    let dest = task.dest;
    const ep = task.remote && task.remote.endpoint;
    if (ep) {
      const where = `${ep.protocol}://${ep.host}/${ep.remote_path.replace(/^\/+/, "")}`;
      if (task.remote.side === "source") source = where + task.source; else dest = where + task.dest;
    }
    const base = t("ui.tasks.summaryRsync", { source, dest });
    return task.remote && !ep ? base + " " + t("ui.tasks.summaryRemote") : base;
  }
  if (task.kind === "command") return task.command.length > 70 ? task.command.slice(0, 70) + "\u2026" : task.command;
  if (task.action === "scrub") return t("ui.tasks.summaryScrub", { array: task.array });
  if (task.action === "smart_test") return t("ui.tasks.summarySmart", { device: task.device, test: t(task.test === "long" ? "ui.tasks.testLong" : "ui.tasks.testShort") });
  return t("ui.tasks.action.reboot");
}

function formatTaskTime(iso) {
  if (!iso) return "\u2013";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString(localeForLang());
}

function taskStatusBadge(status) {
  const badge = document.createElement("span");
  badge.className = "remote-status " + (status === "ok" ? "up" : (status === "running" || status === "skipped" ? "idle" : "down"));
  badge.textContent = t("ui.tasks.status." + status);
  return badge;
}

function renderTasks() {
  tasksContainer.innerHTML = "";
  if (!tasksData.length) {
    emptyState(tasksContainer, t("msg.empty.tasks"));
    return;
  }
  const table = document.createElement("table");
  table.className = "share-group-table remote-table";
  table.innerHTML = `<thead><tr><th>${t("ui.tasks.colName")}</th><th>${t("ui.tasks.colSchedule")}</th><th>${t("ui.tasks.colLast")}</th><th>${t("ui.tasks.colNext")}</th><th></th></tr></thead>`;
  const tbody = document.createElement("tbody");
  for (const task of tasksData) {
    const tr = document.createElement("tr");

    const nameTd = document.createElement("td");
    nameTd.textContent = task.name;
    if (!task.enabled) {
      const tag = document.createElement("span");
      tag.className = "sub";
      const spent = task.schedule.type === "once" && task.last_run;
      tag.textContent = " \u00b7 " + t(spent ? "ui.tasks.onceDoneTag" : "ui.tasks.disabledTag");
      nameTd.appendChild(tag);
    }
    const what = document.createElement("div");
    what.className = "sub";
    what.textContent = `${t("ui.tasks.kind." + task.kind)}: ${taskSummaryText(task)}`;
    what.title = what.textContent;
    nameTd.appendChild(what);
    tr.appendChild(nameTd);

    remoteCell(tr, taskScheduleText(task.schedule));

    const lastTd = document.createElement("td");
    const last = task.running ? { status: "running" } : task.last_run;
    if (last) {
      lastTd.appendChild(taskStatusBadge(last.status));
      const sub = document.createElement("div");
      sub.className = "sub";
      sub.textContent = last.reason ? t("ui.tasks.reason." + last.reason) : formatTaskTime(last.finished || last.started);
      lastTd.appendChild(sub);
    } else {
      lastTd.textContent = t("ui.tasks.never");
    }
    tr.appendChild(lastTd);

    remoteCell(tr, task.next_run || "\u2013");

    const actions = document.createElement("td");
    actions.className = "remote-actions";
    const addButton = (label, handler, danger) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "link-btn" + (danger ? " danger" : "");
      b.textContent = label;
      b.addEventListener("click", handler);
      actions.appendChild(b);
    };
    addButton(task.running ? t("ui.tasks.stopBtn") : t("ui.tasks.runBtn"), () => taskAction(task, task.running ? "stop" : "run"));
    addButton(t("ui.tasks.liveBtn"), () => showTaskLive(task.id));
    if ((task.kind === "rsync" || task.kind === "rsync_set") && !task.running) addButton(t("ui.tasks.verifyBtn"), () => openTaskVerify(task));
    addButton(t("ui.tasks.historyBtn"), () => openTaskHistory(task));
    addButton(task.enabled ? t("ui.tasks.disableBtn") : t("ui.tasks.enableBtn"), () => taskSetEnabled(task, !task.enabled));
    addButton(t("ui.tasks.editBtn"), () => openTaskDialog(task));
    addButton(t("ui.tasks.deleteBtn"), () => deleteTask(task), true);
    tr.appendChild(actions);
    tbody.appendChild(tr);
  }
  table.appendChild(tbody);
  tasksContainer.appendChild(table);
}

async function taskCall(method, url, body, okMessage) {
  try {
    const { res, data, ok } = await remoteApi(method, url, body);
    if (!ok) {
      showToast(apiErrorMessage(data, res), true);
      return null;
    }
    if (okMessage) showToast(okMessage);
    return data;
  } catch (err) {
    showToast(t("msg.connectionErrorDetail", { detail: err.message }), true);
    return null;
  } finally {
    loadTasks();
  }
}

async function taskAction(task, action) {
  if (action === "run") showTaskLive(task.id);
  return taskCall("POST", `/api/tasks/${task.id}/${action}`, undefined, t(action === "run" ? "msg.taskStarted" : "msg.taskStopped", { name: task.name }));
}

function taskSetEnabled(task, enabled) {
  return taskCall("POST", `/api/tasks/${task.id}/enabled`, { enabled }, t(enabled ? "msg.taskEnabled" : "msg.taskDisabled", { name: task.name }));
}

async function deleteTask(task) {
  if (!(await confirmDialog(t("msg.confirmTaskDelete", { name: task.name }), { danger: true }))) return;
  await taskCall("DELETE", `/api/tasks/${task.id}`, undefined, t("msg.taskDeleted", { name: task.name }));
}

async function openTaskHistory(task) {
  document.getElementById("task-history-title").textContent = t("ui.tasks.historyTitle", { name: task.name });
  const body = document.getElementById("task-history-body");
  body.textContent = "";
  try {
    const res = await fetch(`/api/tasks/${task.id}/history`);
    const data = await res.json();
    if (!res.ok || !data.success) throw new Error(apiErrorMessage(data, res));
    if (!data.runs.length) {
      body.textContent = t("ui.tasks.historyEmpty");
    }
    for (const run of data.runs) {
      const details = document.createElement("details");
      const summary = document.createElement("summary");
      summary.appendChild(taskStatusBadge(run.status));
      const when = document.createElement("span");
      when.textContent = " " + formatTaskTime(run.started) + (run.reason ? " \u00b7 " + t("ui.tasks.reason." + run.reason) : "");
      summary.appendChild(when);
      details.appendChild(summary);
      if (run.mode) {
        const mode = document.createElement("div");
        mode.className = "sub";
        mode.textContent = t("ui.tasks.verify.mode." + run.mode);
        details.appendChild(mode);
      }
      if (run.items && run.items.length) {
        const ul = document.createElement("ul");
        ul.className = "task-item-results";
        for (const it of run.items) {
          const li = document.createElement("li");
          li.textContent = `${it.name}: ${t("ui.tasks.status." + it.status)}` + (it.reason ? ` (${t("ui.tasks.reason." + it.reason)})` : "");
          ul.appendChild(li);
        }
        details.appendChild(ul);
      }
      const pre = document.createElement("pre");
      pre.className = "mono updates-console";
      pre.textContent = run.output || "";
      details.appendChild(pre);
      body.appendChild(details);
    }
    const first = body.querySelector("details");
    if (first) first.open = true;
  } catch (err) {
    body.textContent = err.message;
  }
  taskHistoryDialog.showModal();
}

// ---- on-demand verification (checksums) ----
const taskVerifyDialog = document.getElementById("task-verify-dialog");
let taskVerifyTask = null;

function openTaskVerify(task) {
  taskVerifyTask = task;
  document.getElementById("task-verify-title").textContent = t("ui.tasks.verify.title", { name: task.name });
  const row = document.getElementById("task-verify-item-row");
  const select = document.getElementById("task-verify-item");
  select.textContent = "";
  row.style.display = task.kind === "rsync_set" ? "" : "none";
  if (task.kind === "rsync_set") {
    const all = document.createElement("option");
    all.value = "";
    all.textContent = t("ui.tasks.verify.allItems");
    select.appendChild(all);
    for (const item of task.items) {
      const opt = document.createElement("option");
      opt.value = item.id;
      opt.textContent = item.remote_path + (item.subpath ? "/" + item.subpath.replace(/^\/+/, "") : "");
      select.appendChild(opt);
    }
  }
  taskVerifyDialog.showModal();
}

async function startTaskVerify(mode) {
  const task = taskVerifyTask;
  if (!task) return;
  if (mode === "repair" && !(await confirmDialog(t("ui.tasks.verify.confirmRepair"), { danger: true }))) return;
  const item = task.kind === "rsync_set" ? document.getElementById("task-verify-item").value || null : null;
  taskVerifyDialog.close();
  showTaskLive(task.id);
  await taskCall("POST", `/api/tasks/${task.id}/verify`, { mode, item }, t("msg.taskVerifyStarted", { name: task.name }));
}

document.getElementById("task-verify-cancel").addEventListener("click", () => taskVerifyDialog.close());
document.getElementById("task-verify-check").addEventListener("click", () => startTaskVerify("check"));
document.getElementById("task-verify-repair").addEventListener("click", () => startTaskVerify("repair"));

document.getElementById("task-history-close").addEventListener("click", () => taskHistoryDialog.close());

function taskLocationMode() {
  return taskEl("kind").value === "rsync" ? taskEl("location-mode").value : "local";
}

function updateTaskKindFields() {
  const kind = taskEl("kind").value;
  taskEl("rsync-fields").style.display = kind === "rsync" ? "" : "none";
  taskEl("command-fields").style.display = kind === "command" ? "" : "none";
  taskEl("system-fields").style.display = kind === "system" ? "" : "none";
  const action = taskEl("action").value;
  taskEl("array-row").style.display = action === "scrub" ? "" : "none";
  taskEl("device-row").style.display = action === "smart_test" ? "" : "none";
  taskEl("test-row").style.display = action === "smart_test" ? "" : "none";
  const mode = taskLocationMode();
  const endpoint = mode !== "local";
  const isSet = mode.startsWith("set_");
  taskEl("set-block").style.display = isSet ? "" : "none";
  taskDialog.classList.toggle("task-dialog-wide", isSet);
  for (const id of ["ep-path-row", "source-row", "dest-row", "delete-block"]) taskEl(id).style.display = isSet ? "none" : "";
  taskEl("endpoint-fields").style.display = endpoint ? "" : "none";
  taskEl("remote-enabled-row").style.display = endpoint ? "none" : "";
  taskEl("remote-mount-row").style.display = endpoint ? "none" : "";
  const wakeOn = endpoint || taskEl("remote-enabled").checked;
  taskEl("remote-fields").style.display = wakeOn ? "" : "none";
  taskEl("shutdown-fields").style.display = taskEl("shutdown").checked ? "" : "none";
  // which side holds a folder on the remote machine instead of a local path
  for (const side of ["source", "dest"]) {
    const remoteSide = mode === side || mode === "set_" + side;
    taskEl(side + "-browse").style.display = remoteSide ? "none" : "";
    taskEl(side + "-label").textContent = t(remoteSide ? "ui.tasks.subpathLabel" : (side === "source" ? "ui.tasks.sourceLabel" : "ui.tasks.destLabel"));
    taskEl(side).placeholder = remoteSide ? "/folder" : (side === "source" ? "/srv/dane" : "/srv/kopie");
  }
  const proto = taskEl("ep-protocol").value;
  taskEl("ep-smb").style.display = proto === "smb" ? "" : "none";
  taskEl("ep-ssh").style.display = proto === "sshfs" ? "" : "none";
  taskEl("ep-browse-block").style.display = proto === "sshfs" ? "none" : "";
  taskEl("ep-path-label").textContent = t({ smb: "ui.remote.pathLabelSmb", nfs: "ui.remote.pathLabelNfs", sshfs: "ui.remote.pathLabelSsh" }[proto]);
  taskEl("ep-share-label").textContent = t(proto === "nfs" ? "ui.remote.exportPick" : "ui.remote.sharePick");
}

function updateTaskScheduleFields() {
  const type = taskEl("schedule-type").value;
  taskEl("date-row").style.display = type === "once" ? "" : "none";
  if (type === "once" && !taskEl("date").value) {
    const d = new Date(Date.now() + 86400000);
    taskEl("date").value = `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
  }
  taskEl("weekday-row").style.display = type === "weekly" ? "" : "none";
  taskEl("day-row").style.display = type === "monthly" ? "" : "none";
  taskEl("time-row").style.display = type === "hourly" ? "none" : "";
  taskEl("minute-row").style.display = type === "hourly" ? "" : "none";
}

function fillTaskMountSelect(selectedId) {
  const select = taskEl("remote-mount");
  select.innerHTML = "";
  if (!tasksMounts.length) {
    const opt = document.createElement("option");
    opt.value = "";
    opt.textContent = t("ui.tasks.remoteNoMounts");
    select.appendChild(opt);
    return;
  }
  for (const m of tasksMounts) {
    const opt = document.createElement("option");
    opt.value = m.id;
    opt.textContent = `${m.name} (${m.host}, ${m.protocol.toUpperCase()})`;
    select.appendChild(opt);
  }
  if (selectedId) select.value = selectedId;
}

function prefillTaskSshFromMount() {
  const m = tasksMounts.find((x) => x.id === taskEl("remote-mount").value);
  if (m && m.protocol === "sshfs") {
    if (!taskEl("ssh-user").value && m.ssh_user) taskEl("ssh-user").value = m.ssh_user;
    if (m.ssh_port) taskEl("ssh-port").value = m.ssh_port;
    if (m.ssh_key_user) taskEl("ssh-key-user").value = m.ssh_key_user;
  }
}

function openTaskDialog(task) {
  taskEditingId = task ? task.id : null;
  taskError.textContent = "";
  taskEl("dialog-title").textContent = t(task ? "ui.tasks.editTitle" : "ui.tasks.addTitle");
  taskEl("name").value = task ? task.name : "";
  taskEl("kind").value = task ? (task.kind === "rsync_set" ? "rsync" : task.kind) : "rsync";
  taskEl("kind").disabled = Boolean(task);
  // an existing task keeps its shape: a set stays a set, a single copy cannot become one
  for (const opt of taskEl("location-mode").options) {
    opt.disabled = Boolean(task) && opt.value.startsWith("set_") !== (task.kind === "rsync_set");
  }
  taskEl("enabled").checked = task ? task.enabled : true;
  const s = task ? task.schedule : { type: "daily", hour: 2, minute: 0 };
  taskEl("schedule-type").value = s.type;
  taskEl("time").value = `${pad2(s.hour ?? 2)}:${pad2(s.minute ?? 0)}`;
  taskEl("minute").value = s.minute ?? 0;
  taskEl("weekday").value = s.weekday ?? 0;
  taskEl("day").value = s.day ?? 1;
  taskEl("date").value = s.date || "";
  taskEl("timeout").value = task ? task.timeout_minutes : TASK_DEFAULT_TIMEOUT.rsync;
  taskEl("source").value = task && task.kind === "rsync" ? task.source : "";
  taskEl("dest").value = task && task.kind === "rsync" ? task.dest : "";
  taskEl("delete").checked = Boolean(task && task.delete);
  taskEl("excludes").value = task && task.excludes ? task.excludes.join("\n") : "";
  const r = task && task.remote;
  const ep = r && r.endpoint ? r.endpoint : null;
  const isSetTask = Boolean(task && task.kind === "rsync_set");
  taskEl("location-mode").value = ep ? (isSetTask ? "set_" + r.side : r.side) : "local";
  taskItems = isSetTask ? task.items.map((i) => ({ ...i, excludes: [...i.excludes] })) : [];
  taskDiscovered = [];
  taskEl("set-base").value = "";
  taskEl("set-stop").checked = Boolean(isSetTask && task.stop_on_error);
  renderTaskItems();
  taskEl("ep-protocol").value = ep ? ep.protocol : "smb";
  taskEl("ep-host").value = ep ? ep.host : "";
  taskEl("ep-path").value = ep && ep.remote_path ? ep.remote_path : "";
  taskEl("ep-smb-user").value = ep ? (ep.smb_user || "") : "";
  taskEl("ep-smb-password").value = "";
  taskEl("ep-smb-password-clear").checked = false;
  taskEl("ep-smb-password-clear-row").style.display = ep && ep.password_set ? "" : "none";
  taskEl("ep-smb-password-hint").textContent = ep && ep.password_set ? t("ui.remote.smbPasswordSetHint") : "";
  taskEl("ep-smb-domain").value = ep ? (ep.smb_domain || "") : "";
  taskEl("ep-smb-version").value = ep && ep.smb_version ? ep.smb_version : "auto";
  taskEl("ep-ssh-user").value = ep ? (ep.ssh_user || "") : "";
  taskEl("ep-ssh-port").value = ep && ep.ssh_port ? ep.ssh_port : 22;
  taskEl("ep-ssh-key-user").value = ep && ep.ssh_key_user ? ep.ssh_key_user : "nas-sync";
  resetTaskBrowse();
  taskEl("remote-enabled").checked = Boolean(r && !ep);
  fillTaskMountSelect(r && !ep ? r.mount_id : null);
  taskEl("mac").value = r ? r.mac : "";
  taskEl("boot-timeout").value = r ? r.boot_timeout : 300;
  taskEl("shutdown").checked = r ? r.shutdown : true;
  taskEl("ssh-user").value = r && r.ssh_user ? r.ssh_user : "";
  taskEl("ssh-port").value = r && r.ssh_port ? r.ssh_port : 22;
  taskEl("ssh-key-user").value = r && r.ssh_key_user ? r.ssh_key_user : "nas-sync";
  taskEl("shutdown-system").value = r && r.shutdown_system ? r.shutdown_system : "linux";
  taskEl("shutdown-command").value = r && r.shutdown_command ? r.shutdown_command : "systemctl poweroff";
  taskEl("command").value = task && task.kind === "command" ? task.command : "";
  taskEl("action").value = task && task.kind === "system" ? task.action : "scrub";
  taskEl("array").value = task && task.array ? task.array : "";
  taskEl("device").value = task && task.device ? task.device : "";
  taskEl("test").value = task && task.test ? task.test : "short";
  updateTaskKindFields();
  updateTaskScheduleFields();
  taskDialog.showModal();
}

function readTaskForm() {
  const kind = taskEl("kind").value;
  const type = taskEl("schedule-type").value;
  const schedule = { type };
  if (type === "hourly") {
    schedule.minute = Number(taskEl("minute").value);
  } else {
    const [h, m] = (taskEl("time").value || "00:00").split(":");
    schedule.hour = Number(h);
    schedule.minute = Number(m);
    if (type === "once") schedule.date = taskEl("date").value;
    if (type === "weekly") schedule.weekday = Number(taskEl("weekday").value);
    if (type === "monthly") schedule.day = Number(taskEl("day").value);
  }
  const body = {
    name: taskEl("name").value,
    kind,
    enabled: taskEl("enabled").checked,
    schedule,
    timeout_minutes: Number(taskEl("timeout").value),
  };
  if (kind === "rsync" && taskLocationMode().startsWith("set_")) {
    body.kind = "rsync_set";
    const mode = taskLocationMode();
    const protocol = taskEl("ep-protocol").value;
    const endpoint = { protocol, host: taskEl("ep-host").value.trim() };
    if (protocol === "smb") {
      endpoint.smb_user = taskEl("ep-smb-user").value;
      endpoint.smb_domain = taskEl("ep-smb-domain").value;
      endpoint.smb_version = taskEl("ep-smb-version").value;
      endpoint.password = taskEl("ep-smb-password").value;
      endpoint.clear_password = taskEl("ep-smb-password-clear").checked;
    } else if (protocol === "sshfs") {
      endpoint.ssh_user = taskEl("ep-ssh-user").value;
      endpoint.ssh_port = Number(taskEl("ep-ssh-port").value);
      endpoint.ssh_key_user = taskEl("ep-ssh-key-user").value;
    }
    const remote = { side: mode.slice(4), endpoint, mac: taskEl("mac").value, boot_timeout: Number(taskEl("boot-timeout").value), shutdown: taskEl("shutdown").checked };
    if (remote.shutdown) {
      remote.ssh_user = taskEl("ssh-user").value;
      remote.ssh_port = Number(taskEl("ssh-port").value);
      remote.ssh_key_user = taskEl("ssh-key-user").value;
      remote.shutdown_system = taskEl("shutdown-system").value;
      remote.shutdown_command = taskEl("shutdown-command").value.trim();
    }
    body.remote = remote;
    body.items = taskItems.map((i) => ({ id: i.id, remote_path: i.remote_path, subpath: i.subpath, local: i.local, delete: i.delete, enabled: i.enabled, excludes: i.excludes }));
    body.stop_on_error = taskEl("set-stop").checked;
  } else if (kind === "rsync") {
    body.source = taskEl("source").value;
    body.dest = taskEl("dest").value;
    body.delete = taskEl("delete").checked;
    body.excludes = taskEl("excludes").value.split("\n").map((x) => x.trim()).filter(Boolean);
    const mode = taskLocationMode();
    if (mode !== "local") {
      const protocol = taskEl("ep-protocol").value;
      const endpoint = { protocol, host: taskEl("ep-host").value.trim(), remote_path: taskEl("ep-path").value };
      if (protocol === "smb") {
        endpoint.smb_user = taskEl("ep-smb-user").value;
        endpoint.smb_domain = taskEl("ep-smb-domain").value;
        endpoint.smb_version = taskEl("ep-smb-version").value;
        endpoint.password = taskEl("ep-smb-password").value;
        endpoint.clear_password = taskEl("ep-smb-password-clear").checked;
      } else if (protocol === "sshfs") {
        endpoint.ssh_user = taskEl("ep-ssh-user").value;
        endpoint.ssh_port = Number(taskEl("ep-ssh-port").value);
        endpoint.ssh_key_user = taskEl("ep-ssh-key-user").value;
      }
      const remote = { side: mode, endpoint, mac: taskEl("mac").value, boot_timeout: Number(taskEl("boot-timeout").value), shutdown: taskEl("shutdown").checked };
      if (remote.shutdown) {
        remote.ssh_user = taskEl("ssh-user").value;
        remote.ssh_port = Number(taskEl("ssh-port").value);
        remote.ssh_key_user = taskEl("ssh-key-user").value;
        remote.shutdown_system = taskEl("shutdown-system").value;
        remote.shutdown_command = taskEl("shutdown-command").value.trim();
      }
      body.remote = remote;
    } else if (taskEl("remote-enabled").checked) {
      const remote = {
        mount_id: taskEl("remote-mount").value,
        mac: taskEl("mac").value,
        boot_timeout: Number(taskEl("boot-timeout").value),
        shutdown: taskEl("shutdown").checked,
      };
      if (remote.shutdown) {
        remote.ssh_user = taskEl("ssh-user").value;
        remote.ssh_port = Number(taskEl("ssh-port").value);
        remote.ssh_key_user = taskEl("ssh-key-user").value;
        remote.shutdown_system = taskEl("shutdown-system").value;
        remote.shutdown_command = taskEl("shutdown-command").value.trim();
      }
      body.remote = remote;
    } else {
      body.remote = null;
    }
  } else if (kind === "command") {
    body.command = taskEl("command").value;
  } else {
    body.action = taskEl("action").value;
    if (body.action === "scrub") body.array = taskEl("array").value.trim();
    if (body.action === "smart_test") {
      body.device = taskEl("device").value.trim();
      body.test = taskEl("test").value;
    }
  }
  return body;
}

taskEl("kind").addEventListener("change", () => {
  if (taskEditingId === null) taskEl("timeout").value = TASK_DEFAULT_TIMEOUT[taskEl("kind").value];
  updateTaskKindFields();
});
taskEl("action").addEventListener("change", updateTaskKindFields);
taskEl("location-mode").addEventListener("change", () => {
  if (taskEditingId === null) taskEl("timeout").value = TASK_DEFAULT_TIMEOUT[taskLocationMode().startsWith("set_") ? "rsync_set" : "rsync"];
  updateTaskKindFields();
  prefillTaskSshFromEndpoint();
});
taskEl("ep-protocol").addEventListener("change", () => { updateTaskKindFields(); resetTaskBrowse(); prefillTaskSshFromEndpoint(); });
taskEl("ep-host").addEventListener("input", resetTaskBrowse);

function resetTaskBrowse() {
  taskEl("ep-share-row").style.display = "none";
  taskEl("ep-share-select").innerHTML = "";
  taskEl("ep-browse-status").textContent = "";
  taskEl("ep-browse-status").classList.remove("error");
}

function prefillTaskSshFromEndpoint() {
  // the machine we log in to for the shutdown is the one we mount: offer its SSH login as the default
  if (taskEl("ep-protocol").value === "sshfs") {
    if (!taskEl("ssh-user").value) taskEl("ssh-user").value = taskEl("ep-ssh-user").value;
    taskEl("ssh-port").value = taskEl("ep-ssh-port").value || 22;
    taskEl("ssh-key-user").value = taskEl("ep-ssh-key-user").value || "nas-sync";
  }
}

taskEl("ep-browse-btn").addEventListener("click", async () => {
  resetTaskBrowse();
  const status = taskEl("ep-browse-status");
  const protocol = taskEl("ep-protocol").value;
  const host = taskEl("ep-host").value.trim();
  if (!host) {
    status.classList.add("error");
    status.textContent = t("ui.remote.browseNeedHost");
    taskEl("ep-host").focus();
    return;
  }
  const body = { protocol, host };
  if (protocol === "smb") {
    body.smb_user = taskEl("ep-smb-user").value;
    body.smb_domain = taskEl("ep-smb-domain").value;
    body.smb_version = taskEl("ep-smb-version").value;
    body.password = taskEl("ep-smb-password").value;
    if (taskEditingId) body.task_id = taskEditingId;
  }
  const btn = taskEl("ep-browse-btn");
  btn.disabled = true;
  status.textContent = t("ui.remote.browseLoading");
  try {
    const { res, data, ok } = await remoteApi("POST", "/api/remote-mounts/discover", body);
    if (!ok) {
      status.classList.add("error");
      status.textContent = apiErrorMessage(data, res);
      return;
    }
    if (!data.shares.length) {
      status.textContent = t("ui.remote.browseNone");
      return;
    }
    taskDiscovered = data.shares.map((x) => x.name);
    const select = taskEl("ep-share-select");
    const placeholder = document.createElement("option");
    placeholder.value = "";
    placeholder.textContent = t("ui.remote.browseChoose", { count: data.shares.length });
    select.appendChild(placeholder);
    for (const share of data.shares) {
      const opt = document.createElement("option");
      opt.value = share.name;
      opt.textContent = share.comment ? `${share.name} - ${share.comment}` : share.name;
      select.appendChild(opt);
    }
    const current = taskEl("ep-path").value;
    if (data.shares.some((x) => x.name === current)) select.value = current;
    status.textContent = "";
    taskEl("ep-share-row").style.display = "";
  } catch (err) {
    status.classList.add("error");
    status.textContent = t("msg.connectionErrorDetail", { detail: err.message });
  } finally {
    btn.disabled = false;
  }
});

taskEl("ep-share-select").addEventListener("change", () => {
  if (taskEl("ep-share-select").value) taskEl("ep-path").value = taskEl("ep-share-select").value;
});

// ---- task set: one server, a table of shares ----
let taskItems = [];
let taskDiscovered = [];

function slugShare(name) {
  return (name || "").replace(/^\/+|\/+$/g, "").replace(/[^A-Za-z0-9._-]+/g, "_") || "share";
}

function addTaskItem(remotePath) {
  const base = taskEl("set-base").value.trim().replace(/\/+$/, "");
  taskItems.push({ id: "", remote_path: remotePath, subpath: "", local: remotePath && base ? `${base}/${slugShare(remotePath)}` : base, delete: false, enabled: true, excludes: [] });
  renderTaskItems();
}

function renderTaskItems() {
  const box = taskEl("set-items");
  box.textContent = "";
  if (!taskItems.length) {
    const p = document.createElement("p");
    p.className = "field-hint";
    p.textContent = t("ui.tasks.set.empty");
    box.appendChild(p);
    return;
  }
  const table = document.createElement("table");
  table.className = "share-group-table task-set-table";
  const head = document.createElement("thead");
  const hr = document.createElement("tr");
  for (const key of ["colOn", "colShare", "colSubpath", "colLocal", "colMirror", "colExcludes", ""]) {
    const th = document.createElement("th");
    th.textContent = key ? t("ui.tasks.set." + key) : "";
    hr.appendChild(th);
  }
  head.appendChild(hr);
  table.appendChild(head);
  const tbody = document.createElement("tbody");
  taskItems.forEach((item, idx) => {
    const tr = document.createElement("tr");
    const cell = (node) => { const td = document.createElement("td"); td.appendChild(node); tr.appendChild(td); return td; };
    const text = (value, field, placeholder) => {
      const input = document.createElement("input");
      input.type = "text";
      input.value = value;
      input.placeholder = placeholder || "";
      input.autocomplete = "off";
      input.spellcheck = false;
      input.addEventListener("input", () => { item[field] = input.value; });
      return input;
    };
    const on = document.createElement("input");
    on.type = "checkbox";
    on.checked = item.enabled;
    on.addEventListener("change", () => { item.enabled = on.checked; });
    cell(on);
    cell(text(item.remote_path, "remote_path", "share"));
    cell(text(item.subpath, "subpath", "/folder"));
    const localInput = text(item.local, "local", "/srv/kopie/share");
    const localTd = cell(localInput);
    const browse = document.createElement("button");
    browse.type = "button";
    browse.className = "link-btn";
    browse.textContent = t("ui.tasks.browseBtn");
    browse.addEventListener("click", () => openPathPicker(localInput));
    localTd.appendChild(browse);
    const mirror = document.createElement("input");
    mirror.type = "checkbox";
    mirror.checked = item.delete;
    mirror.addEventListener("change", () => { item.delete = mirror.checked; });
    cell(mirror);
    const ex = document.createElement("textarea");
    ex.rows = 1;
    ex.spellcheck = false;
    ex.value = item.excludes.join("\n");
    ex.addEventListener("input", () => { item.excludes = ex.value.split("\n").map((x) => x.trim()).filter(Boolean); });
    cell(ex);
    const del = document.createElement("button");
    del.type = "button";
    del.className = "link-btn danger";
    del.textContent = t("ui.tasks.set.removeRow");
    del.addEventListener("click", () => { taskItems.splice(idx, 1); renderTaskItems(); });
    cell(del);
    tbody.appendChild(tr);
  });
  table.appendChild(tbody);
  box.appendChild(table);
}

taskEl("set-add-selected").addEventListener("click", () => {
  const chosen = taskEl("ep-share-select").value;
  if (chosen) addTaskItem(chosen);
  else {
    taskEl("ep-browse-status").classList.add("error");
    taskEl("ep-browse-status").textContent = t("ui.tasks.set.pickFirst");
  }
});
taskEl("set-add-all").addEventListener("click", () => {
  for (const name of taskDiscovered) if (!taskItems.some((i) => i.remote_path === name)) addTaskItem(name);
});
taskEl("set-add-empty").addEventListener("click", () => addTaskItem(""));
taskEl("set-base-browse").addEventListener("click", () => openPathPicker(taskEl("set-base")));
taskEl("remote-enabled").addEventListener("change", () => { updateTaskKindFields(); prefillTaskSshFromMount(); });
taskEl("shutdown").addEventListener("change", updateTaskKindFields);

// ---- shutdown wizard: key, install, sudo, test (POST /api/remote-power/setup) ----
const WIZARD_SYSTEMS = {
  omv: { user: "root", command: "systemctl poweroff", autoSudo: true },
  truenas_scale: { user: "admin", command: "systemctl poweroff", autoSudo: false },
  truenas_core: { user: "root", command: "shutdown -p now", autoSudo: false },
  linux: { user: "root", command: "systemctl poweroff", autoSudo: true },
};
const wizEl = (id) => document.getElementById("sdw-" + id);
const wizardDialog = document.getElementById("shutdown-wizard-dialog");

taskEl("shutdown-system").addEventListener("change", () => {
  const defaults = WIZARD_SYSTEMS[taskEl("shutdown-system").value];
  if (!defaults) return;
  taskEl("ssh-user").value = defaults.user;
  taskEl("shutdown-command").value = defaults.command;
});

function taskRemoteHost() {
  if (taskLocationMode() !== "local") return taskEl("ep-host").value.trim();
  const m = tasksMounts.find((x) => x.id === taskEl("remote-mount").value);
  return m ? m.host : "";
}

function wizardCurrent() {
  return {
    host: taskRemoteHost(),
    port: Number(taskEl("ssh-port").value) || 22,
    user: taskEl("ssh-user").value.trim() || "root",
    system: taskEl("shutdown-system").value,
    command: taskEl("shutdown-command").value.trim() || "systemctl poweroff",
  };
}

function openShutdownWizard() {
  const cur = wizardCurrent();
  wizEl("target").textContent = cur.host ? `${cur.user}@${cur.host}:${cur.port}  ·  ${t("ui.tasks.system_" + cur.system)}  ·  ${cur.command}` : "";
  wizEl("error").textContent = cur.host ? "" : t("ui.tasks.wizNeedHost");
  wizEl("run").disabled = !cur.host;
  wizEl("password").value = "";
  wizEl("steps").innerHTML = "";
  wizEl("result").textContent = "";
  wizEl("result").classList.remove("error");
  wizEl("manual").style.display = "none";
  wizEl("sudo-row").style.display = WIZARD_SYSTEMS[cur.system].autoSudo && cur.user !== "root" ? "" : "none";
  wizardDialog.showModal();
}

function renderWizardSteps(steps) {
  const list = wizEl("steps");
  list.innerHTML = "";
  for (const step of steps) {
    const li = document.createElement("li");
    li.className = step.ok === true ? "ok" : step.ok === false ? "fail" : "skip";
    const mark = document.createElement("span");
    mark.className = "sdw-mark";
    mark.textContent = step.ok === true ? "✓" : step.ok === false ? "✗" : "–";
    li.appendChild(mark);
    li.appendChild(document.createTextNode(t("ui.tasks.wizStep_" + step.id)));
    const detail = step.id === "key" && step.ok ? t("ui.tasks.wizKey_" + step.detail) : step.id === "deploy" && step.ok === null ? t("ui.tasks.wizDeploySkipped") : step.detail;
    if (detail) {
      const d = document.createElement("span");
      d.className = "sdw-detail";
      d.textContent = detail;
      li.appendChild(d);
    }
    list.appendChild(li);
  }
}

async function runShutdownWizard() {
  const cur = wizardCurrent();
  const body = { ...cur, password: wizEl("password").value, install_sudo: wizEl("sudo").checked };
  wizEl("password").value = "";          // the password is sent once and never kept in the page
  wizEl("error").textContent = "";
  wizEl("result").textContent = t("ui.tasks.wizRunning");
  wizEl("result").classList.remove("error");
  wizEl("manual").style.display = "none";
  wizEl("steps").innerHTML = "";
  wizEl("run").disabled = true;
  try {
    const res = await fetch("/api/remote-power/setup", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const data = await res.json();
    if (!res.ok) {
      wizEl("result").textContent = "";
      wizEl("error").textContent = apiErrorMessage(data, res);
      return;
    }
    renderWizardSteps(data.steps || []);
    if (data.success) {
      wizEl("result").textContent = t("ui.tasks.wizDone");
      taskEl("ssh-user").value = cur.user;
    } else {
      wizEl("result").textContent = t("ui.tasks.wizManual");
      wizEl("result").classList.add("error");
    }
    if (data.manual || (data.steps || []).some((s) => s.ok === false)) {
      wizEl("hint").textContent = t("ui.tasks.wizHint_" + cur.system);
      wizEl("key").value = data.public_key || "";
      wizEl("manual").style.display = data.public_key ? "" : "none";
    }
  } catch (err) {
    wizEl("result").textContent = "";
    wizEl("error").textContent = t("msg.connectionErrorDetail", { detail: err.message });
  } finally {
    wizEl("run").disabled = false;
  }
}

taskEl("wizard-btn").addEventListener("click", openShutdownWizard);
wizEl("run").addEventListener("click", runShutdownWizard);
wizEl("close").addEventListener("click", () => { wizEl("password").value = ""; wizardDialog.close(); });
wizardDialog.addEventListener("close", () => { wizEl("password").value = ""; });
wizEl("copy").addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText(wizEl("key").value);
    showToast(t("ui.tasks.wizCopied"));
  } catch (err) {
    wizEl("key").select();
  }
});

taskEl("remote-mount").addEventListener("change", prefillTaskSshFromMount);
taskEl("schedule-type").addEventListener("change", updateTaskScheduleFields);
taskEl("cancel").addEventListener("click", () => taskDialog.close());
document.getElementById("add-task-btn").addEventListener("click", () => openTaskDialog(null));

taskEl("wake-test-btn").addEventListener("click", async () => {
  taskError.textContent = "";
  try {
    const { res, data, ok } = await remoteApi("POST", "/api/tasks/wake", { mac: taskEl("mac").value });
    if (!ok) {
      taskError.textContent = apiErrorMessage(data, res);
      return;
    }
    showToast(t("msg.taskWakeSent", { count: data.sent }));
  } catch (err) {
    taskError.textContent = t("msg.connectionErrorDetail", { detail: err.message });
  }
});

taskForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  taskError.textContent = "";
  taskSubmit.disabled = true;
  try {
    const editing = taskEditingId !== null;
    const { res, data, ok } = await remoteApi(editing ? "PUT" : "POST", editing ? `/api/tasks/${taskEditingId}` : "/api/tasks", readTaskForm());
    if (!ok) {
      taskError.textContent = apiErrorMessage(data, res);
      return;
    }
    taskDialog.close();
    showToast(t("msg.taskSaved"));
    loadTasks();
  } catch (err) {
    taskError.textContent = t("msg.connectionErrorDetail", { detail: err.message });
  } finally {
    taskSubmit.disabled = false;
  }
});

// ---- Live preview of running tasks ------------------------------------------------

const taskLive = {
  open: false, taskId: null, offset: 0, timer: null, busy: false, wasRunning: false,
};
try { taskLive.open = localStorage.getItem("nasTaskLiveOpen") === "1"; } catch (e) { /* storage is optional */ }
const taskLiveConsole = document.getElementById("task-live-console");
const taskLiveStatus = document.getElementById("task-live-status");
const taskLiveSelect = document.getElementById("task-live-select");
const TASK_LIVE_MAX_CHARS = 300000;

function fillTaskLiveSelect() {
  const previous = taskLive.taskId;
  taskLiveSelect.innerHTML = "";
  for (const task of tasksData) {
    const opt = document.createElement("option");
    opt.value = task.id;
    opt.textContent = task.running ? `\u25b6 ${task.name}` : task.name;
    taskLiveSelect.appendChild(opt);
  }
  const running = tasksData.find((x) => x.running);
  let wanted = tasksData.some((x) => x.id === previous) ? previous : (running ? running.id : (tasksData[0] ? tasksData[0].id : null));
  // nothing chosen by hand yet and something is running: follow it
  if (!taskLive.chosen && running) wanted = running.id;
  selectTaskLive(wanted, false);
  applyTaskLiveOpen();
}

function selectTaskLive(id, byHand) {
  if (byHand) taskLive.chosen = true;
  taskLiveSelect.value = id || "";
  if (id === taskLive.taskId) return;
  taskLive.taskId = id;
  taskLive.offset = 0;
  taskLive.wasRunning = false;
  taskLiveConsole.textContent = "";
  taskLiveStatus.textContent = "";
  pollTaskLive();
}

function applyTaskLiveOpen() {
  document.getElementById("task-live-body").style.display = taskLive.open ? "" : "none";
  document.getElementById("task-live-toggle").textContent = t(taskLive.open ? "ui.tasks.liveHide" : "ui.tasks.liveShow");
  if (taskLive.open && !taskLive.timer) {
    taskLive.timer = setInterval(pollTaskLive, 1500);
    pollTaskLive();
  } else if (!taskLive.open && taskLive.timer) {
    clearInterval(taskLive.timer);
    taskLive.timer = null;
  }
}

function setTaskLiveOpen(open) {
  taskLive.open = open;
  try { localStorage.setItem("nasTaskLiveOpen", open ? "1" : "0"); } catch (e) { /* optional */ }
  applyTaskLiveOpen();
}

function showTaskLive(id) {
  selectTaskLive(id, true);
  setTaskLiveOpen(true);
  document.getElementById("task-live-card").scrollIntoView({ block: "nearest" });
}

async function pollTaskLive() {
  if (!taskLive.open || !taskLive.taskId || taskLive.busy) return;
  const panel = document.querySelector('.tab-panel[data-tab="tasks"]');
  if (document.hidden || !panel || !panel.classList.contains("active")) return;
  taskLive.busy = true;
  const id = taskLive.taskId;
  try {
    const res = await fetch(`/api/tasks/${id}/live?offset=${taskLive.offset}`);
    if (id !== taskLive.taskId) return;
    if (!res.ok) {
      taskLiveStatus.textContent = "";
      return;
    }
    const data = await res.json();
    if (data.reset) taskLiveConsole.textContent = "";
    if (data.text) {
      const el = taskLiveConsole;
      const atBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 40;
      el.textContent += data.text;
      if (el.textContent.length > TASK_LIVE_MAX_CHARS) el.textContent = el.textContent.slice(-TASK_LIVE_MAX_CHARS);
      if (atBottom) el.scrollTop = el.scrollHeight;
    }
    taskLive.offset = data.offset;
    taskLiveStatus.textContent = data.running ? t("ui.tasks.status.running") : (taskLiveConsole.textContent ? t("ui.tasks.liveFinished") : t("ui.tasks.liveNothing"));
    if (taskLive.wasRunning !== data.running) {
      taskLive.wasRunning = data.running;
      loadTasks();
    }
  } catch (err) {
    taskLiveStatus.textContent = "";
  } finally {
    taskLive.busy = false;
  }
}

document.getElementById("task-live-toggle").addEventListener("click", () => setTaskLiveOpen(!taskLive.open));
taskLiveSelect.addEventListener("change", () => selectTaskLive(taskLiveSelect.value, true));

// ---- Directory picker (rsync source / destination) ----------------------------

const pathPicker = document.getElementById("path-picker-dialog");
let pickerTarget = null;
let pickerCurrent = "/";

function pickerShortcutButton(label, path, title) {
  const b = document.createElement("button");
  b.type = "button";
  b.className = "link-btn";
  b.textContent = label;
  if (title) b.title = title;
  b.addEventListener("click", () => pickerLoad(path));
  return b;
}

async function pickerLoad(path) {
  const err = document.getElementById("picker-error");
  const warn = document.getElementById("picker-warn");
  const note = document.getElementById("picker-note");
  err.textContent = "";
  try {
    const res = await fetch("/api/fs/browse?path=" + encodeURIComponent(path));
    const data = await res.json();
    if (!res.ok || !data.success) {
      err.textContent = apiErrorMessage(data, res);
      return false;
    }
    pickerCurrent = data.path;
    document.getElementById("picker-path").value = data.path;
    warn.textContent = data.remote && !data.remote.mounted ? t("ui.tasks.pickerRemoteDown", { name: data.remote.name }) : "";
    note.textContent = data.truncated ? t("ui.tasks.pickerTruncated", { count: data.dirs.length }) : "";
    const list = document.getElementById("picker-list");
    list.innerHTML = "";
    const addRow = (label, target, cls) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "picker-row" + (cls ? " " + cls : "");
      b.textContent = label;
      b.addEventListener("click", () => pickerLoad(target));
      list.appendChild(b);
    };
    if (data.parent !== null) addRow(t("ui.tasks.pickerUp"), data.parent, "up");
    for (const d of data.dirs) addRow("\ud83d\udcc1 " + d.name, d.path);
    if (!data.dirs.length) {
      const empty = document.createElement("p");
      empty.className = "field-hint";
      empty.textContent = t("ui.tasks.pickerEmpty");
      list.appendChild(empty);
    }
    return true;
  } catch (e) {
    err.textContent = t("msg.connectionErrorDetail", { detail: e.message });
    return false;
  }
}

async function openPathPicker(input) {
  pickerTarget = typeof input === "string" ? taskEl(input) : input;
  const shortcuts = document.getElementById("picker-shortcuts");
  shortcuts.innerHTML = "";
  shortcuts.appendChild(pickerShortcutButton("/srv", "/srv"));
  // remote disks mounted outside /srv (set up before everything moved there) stay reachable
  for (const m of tasksMounts) {
    if (!m.mountpoint.startsWith("/srv/")) shortcuts.appendChild(pickerShortcutButton(m.name, m.mountpoint, m.mountpoint));
  }
  document.getElementById("picker-error").textContent = "";
  // start at the typed path, walking up to the nearest folder that exists
  let start = (pickerTarget.value || "").trim() || "/srv";
  pathPicker.showModal();
  while (!(await pickerLoad(start)) && start !== "/srv") {
    const parent = start.replace(/\/[^/]*\/?$/, "") || "/";
    start = parent.startsWith("/srv") ? parent : "/srv";
  }
  document.getElementById("picker-error").textContent = "";
}

taskEl("source-browse").addEventListener("click", () => openPathPicker("source"));
taskEl("dest-browse").addEventListener("click", () => openPathPicker("dest"));
document.getElementById("picker-open").addEventListener("click", () => pickerLoad(document.getElementById("picker-path").value.trim() || "/srv"));
document.getElementById("picker-path").addEventListener("keydown", (e) => {
  if (e.key === "Enter") { e.preventDefault(); pickerLoad(e.target.value.trim() || "/srv"); }
});
document.getElementById("picker-cancel").addEventListener("click", () => pathPicker.close());
document.getElementById("picker-select").addEventListener("click", () => {
  pickerTarget.value = pickerCurrent;
  pathPicker.close();
  pickerTarget.dispatchEvent(new Event("input"));
});

// ---- Homarr integration (Glances-compatible API) ------------------------

const glancesForm = document.getElementById("glances-form");
const glancesEnabled = document.getElementById("glances-enabled");
const glancesPassword = document.getElementById("glances-password");
const glancesPasswordHint = document.getElementById("glances-password-hint");
const glancesPasswordClearRow = document.getElementById("glances-password-clear-row");
const glancesPasswordClear = document.getElementById("glances-password-clear");
const glancesUrlLine = document.getElementById("glances-url-line");
const glancesError = document.getElementById("glances-error");
const glancesSaveBtn = document.getElementById("glances-save-btn");
let glancesConfig = null;
let glancesDirty = false;

function renderGlances() {
  if (!glancesConfig) return;
  glancesEnabled.checked = glancesConfig.enabled;
  glancesPassword.value = "";
  glancesPasswordClear.checked = false;
  glancesPasswordClearRow.style.display = glancesConfig.password_set ? "" : "none";
  glancesPasswordHint.textContent = glancesConfig.password_set
    ? t("ui.glances.passwordSetHint", { user: glancesConfig.username })
    : t("ui.glances.passwordNoneHint");
  glancesUrlLine.textContent = t("ui.glances.urlLine", { url: `http://${location.hostname}:${glancesConfig.port}` });
}

async function loadGlances({ force = false } = {}) {
  if (glancesDirty && !force) return;
  try {
    const res = await fetch("/api/glances");
    const data = await res.json();
    if (res.ok && data.success) {
      glancesConfig = data.config;
      renderGlances();
    }
  } catch (err) {
    // transient
  }
}

glancesForm.addEventListener("input", () => { glancesDirty = true; });
glancesForm.addEventListener("change", () => { glancesDirty = true; });
glancesForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  glancesError.textContent = "";
  glancesSaveBtn.disabled = true;
  try {
    const { res, data, ok } = await alertsPost("/api/glances/config", {
      enabled: glancesEnabled.checked,
      password: glancesPassword.value,
      clear_password: glancesPasswordClear.checked,
    });
    if (!ok) {
      glancesError.textContent = apiErrorMessage(data, res);
      return;
    }
    glancesDirty = false;
    glancesConfig = data.config;
    renderGlances();
    showToast(t("msg.glancesSaved"));
  } catch (err) {
    glancesError.textContent = t("msg.connectionErrorDetail", { detail: err.message });
  } finally {
    glancesSaveBtn.disabled = false;
  }
});

loadGlances();

// ---- routine health jobs: scrub + smartd --------------------------------

const healthScrubStatus = document.getElementById("health-scrub-status");
const healthScrubEnableBtn = document.getElementById("health-scrub-enable-btn");
const healthScrubArrays = document.getElementById("health-scrub-arrays");
const healthSmartdStatus = document.getElementById("health-smartd-status");
const healthSmartdHint = document.getElementById("health-smartd-hint");
const healthSmartdApplyBtn = document.getElementById("health-smartd-apply-btn");
const healthSmartdRestoreBtn = document.getElementById("health-smartd-restore-btn");
let lastHealthData = null;
let lastHealthSignature = "";

function scrubStateLabel(array) {
  switch (array.action) {
    case "idle": return t("ui.alerts.scrubIdle");
    case "check": return array.percent !== null && array.percent !== undefined
      ? t("ui.alerts.scrubRunning", { percent: array.percent })
      : t("ui.alerts.scrubRunningNoPct");
    case "recover": return t("ui.alerts.actionRecover");
    case "resync": return t("ui.alerts.actionResync");
    case "reshape": return t("ui.alerts.actionReshape");
    case "repair": return t("ui.alerts.actionRepair");
    default: return array.action || "?";
  }
}

async function healthPost(url, okKey, params) {
  try {
    const { res, data, ok } = await alertsPost(url);
    if (ok) showToast(t(okKey, params));
    else showToast(apiErrorMessage(data, res), true);
  } catch (err) {
    showToast(t("msg.connectionErrorDetail", { detail: err.message }), true);
  }
  lastHealthSignature = "";
  loadHealth();
}

async function scrubControl(array, action) {
  if (action === "start" && !(await confirmDialog(t("msg.confirmScrubStart", { array: array.name })))) return;
  await healthPost(
    `/api/health-schedule/scrub/${encodeURIComponent(array.name)}/${action}`,
    action === "start" ? "msg.scrubStarted" : "msg.scrubStopped",
    { array: array.name },
  );
}

function renderScrubArrays(scrub) {
  healthScrubArrays.textContent = "";
  if (!scrub.arrays.length) {
    emptyState(healthScrubArrays, t("ui.alerts.scrubNoArrays"));
    return;
  }
  const table = document.createElement("table");
  table.className = "alerts-table";
  table.innerHTML = `<thead><tr><th>${t("ui.alerts.colArray")}</th><th>${t("ui.alerts.colLevel")}</th><th>${t("ui.alerts.colScrubState")}</th><th>${t("ui.alerts.colLastScrub")}</th><th>${t("ui.alerts.colMismatch")}</th><th></th></tr></thead>`;
  const tbody = document.createElement("tbody");
  for (const array of scrub.arrays) {
    const tr = document.createElement("tr");
    const cells = [array.name, array.level, scrubStateLabel(array)];
    cells.push(array.last_finished ? fmtLogTime(array.last_finished) : t("ui.alerts.scrubNever"));
    cells.push(array.supported ? (array.mismatch_cnt === null || array.mismatch_cnt === undefined ? "\u2013" : String(array.mismatch_cnt)) : t("ui.alerts.scrubUnsupported"));
    for (const text of cells) {
      const td = document.createElement("td");
      td.textContent = text;
      tr.appendChild(td);
    }
    const tdAction = document.createElement("td");
    tdAction.className = "docker-actions-cell";
    if (array.supported && (array.action === "idle" || array.action === "check" || array.action === "repair")) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "link-btn";
      const starting = array.action === "idle";
      btn.textContent = starting ? t("ui.alerts.scrubStartBtn") : t("ui.alerts.scrubStopBtn");
      btn.addEventListener("click", () => scrubControl(array, starting ? "start" : "stop"));
      tdAction.appendChild(btn);
    }
    tr.appendChild(tdAction);
    tbody.appendChild(tr);
  }
  table.appendChild(tbody);
  healthScrubArrays.appendChild(table);
}

function renderHealth(data) {
  const scrub = data.scrub;
  let scrubText;
  if (scrub.method === "systemd") {
    scrubText = scrub.next_run ? t("ui.alerts.scrubSystemd", { next: scrub.next_run }) : t("ui.alerts.scrubSystemdNoNext");
  } else if (scrub.method === "cron") {
    scrubText = t("ui.alerts.scrubCron");
  } else {
    scrubText = scrub.can_enable ? t("ui.alerts.scrubNone") : t("ui.alerts.scrubNoScheduler");
  }
  healthScrubStatus.textContent = scrubText;
  healthScrubEnableBtn.style.display = scrub.method === "none" && scrub.can_enable ? "" : "none";
  renderScrubArrays(scrub);

  const smartd = data.smartd;
  if (!smartd.installed) {
    healthSmartdStatus.textContent = t("ui.alerts.smartdMissing");
    healthSmartdHint.textContent = "";
  } else {
    healthSmartdStatus.textContent = smartd.active ? t("ui.alerts.smartdActive") : t("ui.alerts.smartdInactive");
    healthSmartdHint.textContent = smartd.managed
      ? t("ui.alerts.smartdManaged")
      : t("ui.alerts.smartdUnmanaged") + " " + t("ui.alerts.smartdApplyHint");
  }
  healthSmartdApplyBtn.style.display = smartd.installed && smartd.service && !smartd.managed ? "" : "none";
  healthSmartdRestoreBtn.style.display = smartd.managed && smartd.backup_exists ? "" : "none";
}

async function loadHealth() {
  try {
    const res = await fetch("/api/health-schedule");
    if (!res.ok) return;
    const data = await res.json();
    const signature = JSON.stringify(data);
    if (signature === lastHealthSignature) return;
    lastHealthSignature = signature;
    lastHealthData = data;
    renderHealth(data);
  } catch (err) {
    // transient
  }
}

healthScrubEnableBtn.addEventListener("click", () => healthPost("/api/health-schedule/scrub/enable", "msg.scrubScheduleEnabled"));
healthSmartdApplyBtn.addEventListener("click", async () => {
  if (!(await confirmDialog(t("msg.confirmSmartdApply")))) return;
  await healthPost("/api/health-schedule/smartd/apply", "msg.smartdApplied");
});
healthSmartdRestoreBtn.addEventListener("click", async () => {
  if (!(await confirmDialog(t("msg.confirmSmartdRestore")))) return;
  await healthPost("/api/health-schedule/smartd/restore", "msg.smartdRestored");
});

tabRefreshFns.alerts = () => {
  lastAlertsListSignature = "";
  lastHealthSignature = "";
  loadAlerts();
  loadHealth();
  loadAlertsConfig();
};
window.i18n.onLanguageChange(() => {
  if (lastAlertsData) {
    lastAlertsListSignature = "";
    applyAlertsOverview(lastAlertsData);
  }
  if (lastHealthData) renderHealth(lastHealthData);
  updateAlertsPasswordHint();
});
loadAlerts();
loadHealth();
loadAlertsConfig();
setInterval(loadAlerts, REFRESH_MS);
// The health view shells out to systemctl a few times: only poll it while
// its tab is actually on screen.
setInterval(() => {
  if (alertsTabBtnEl.classList.contains("active")) loadHealth();
}, REFRESH_MS);
