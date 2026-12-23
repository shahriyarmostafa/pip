(() => {
  "use strict";

  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const THINKING_PHASES = ["Reading window...", "Planning...", "Checking steps..."];
  const AVATAR_FALLBACK_STATE = "idle";

  const el = {
    body: document.body,
    root: document.getElementById("hud-root"),
    avatarBtn: document.getElementById("avatar-btn"),
    avatarA: document.getElementById("avatar-img-a"),
    avatarB: document.getElementById("avatar-img-b"),
    avatarFallback: document.getElementById("avatar-fallback"),
    popover: document.getElementById("avatar-popover"),
    packList: document.getElementById("avatar-pack-list"),
    micBtn: document.getElementById("mic-btn"),
    goalInput: document.getElementById("goal-input"),
    waveCanvas: document.getElementById("wave-canvas"),
    ticker: document.getElementById("status-ticker"),
    stopBtn: document.getElementById("stop-btn"),
    textOnlyBtn: document.getElementById("text-only-btn"),
    muteBtn: document.getElementById("mute-btn"),
    muteIconOn: document.getElementById("mute-icon-on"),
    muteIconOff: document.getElementById("mute-icon-off"),
    budgetBtn: document.getElementById("budget-btn"),
    drawer: document.getElementById("drawer"),
    cardPrivacy: document.getElementById("card-privacy"),
    privacyDismissBtn: document.getElementById("privacy-dismiss-btn"),
    cardConfirm: document.getElementById("card-confirm"),
    confirmModel: document.getElementById("confirm-model"),
    confirmMessage: document.getElementById("confirm-message"),
    confirmReasons: document.getElementById("confirm-reasons"),
    confirmAllowBtn: document.getElementById("confirm-allow-btn"),
    confirmCancelBtn: document.getElementById("confirm-cancel-btn"),
    cardElevated: document.getElementById("card-elevated"),
    elevatedMessage: document.getElementById("elevated-message"),
    elevatedResumeBtn: document.getElementById("elevated-resume-btn"),
    elevatedCancelBtn: document.getElementById("elevated-cancel-btn"),
    cardNotice: document.getElementById("card-notice"),
    noticeBadge: document.getElementById("notice-badge"),
    noticeMessage: document.getElementById("notice-message"),
    noticeDismissBtn: document.getElementById("notice-dismiss-btn"),
    cardLog: document.getElementById("card-log"),
    tabLog: document.getElementById("tab-log"),
    tabAudit: document.getElementById("tab-audit"),
    logPanel: document.getElementById("log-panel"),
    auditPanel: document.getElementById("audit-panel"),
    clearBtn: document.getElementById("clear-btn"),
    quitBtn: document.getElementById("quit-btn"),
  };

  const state = {
    hud: "idle",
    activeAvatar: "sakura",
    avatars: {},
    packs: [],
    activeLayer: "a",
    currentAvatarUrl: null,
    count: 0,
    limit: 50,
    textOnly: false,
    muted: false,
    showPrivacy: false,
    logOpen: false,
    popoverOpen: false,
    activeTab: "log",
    logs: [],
    thinkingTimer: null,
    thinkingIdx: 0,
    doneTimer: null,
    waveRaf: null,
    wavePhase: 0,
    micHeld: false,
    lastResizeHeight: 0,
  };

  function api() {
    return window.pywebview && window.pywebview.api ? window.pywebview.api : null;
  }

  function callApi(name, ...args) {
    const target = api();
    if (!target || typeof target[name] !== "function") {
      return Promise.resolve(null);
    }
    try {
      return Promise.resolve(target[name](...args)).catch(() => null);
    } catch (_) {
      return Promise.resolve(null);
    }
  }

  function syncWindowHeight() {
    requestAnimationFrame(() => {
      const h = Math.ceil(el.root.getBoundingClientRect().height) + 8;
      const clamped = Math.max(82, Math.min(460, h));
      if (clamped !== state.lastResizeHeight) {
        state.lastResizeHeight = clamped;
        callApi("resize_window", clamped);
      }
    });
  }

  function updateDrawerVisibility() {
    const anyCard =
      !el.cardPrivacy.classList.contains("hidden") ||
      !el.cardConfirm.classList.contains("hidden") ||
      !el.cardElevated.classList.contains("hidden") ||
      !el.cardNotice.classList.contains("hidden") ||
      !el.cardLog.classList.contains("hidden");
    el.drawer.classList.toggle("hidden", !anyCard);
    syncWindowHeight();
  }

  /* Avatar crossfade (rock-steady frame, crisp 180ms opacity-only swap) */
  function resolveAvatarUrl(hudState) {
    const key = hudState === "error" ? "blocked" : hudState;
    return state.avatars[key] || state.avatars[AVATAR_FALLBACK_STATE] || null;
  }

  function applyAvatarForState(hudState) {
    const url = resolveAvatarUrl(hudState);
    if (url === state.currentAvatarUrl && (url || el.avatarFallback.classList.contains("is-hidden") === false)) {
      return;
    }
    state.currentAvatarUrl = url;

    if (!url) {
      el.avatarA.classList.remove("is-visible");
      el.avatarB.classList.remove("is-visible");
      el.avatarFallback.classList.remove("is-hidden");
      return;
    }

    const incoming = state.activeLayer === "a" ? el.avatarB : el.avatarA;
    const outgoing = state.activeLayer === "a" ? el.avatarA : el.avatarB;
    incoming.onload = () => {
      if (state.currentAvatarUrl !== url) return;
      incoming.classList.add("is-visible");
      outgoing.classList.remove("is-visible");
      el.avatarFallback.classList.add("is-hidden");
      state.activeLayer = incoming === el.avatarA ? "a" : "b";
    };
    incoming.onerror = () => {
      if (state.currentAvatarUrl !== url) return;
      incoming.classList.remove("is-visible");
      if (!outgoing.classList.contains("is-visible")) {
        el.avatarFallback.classList.remove("is-hidden");
      }
    };
    incoming.src = url;
  }

  function renderPackList() {
    el.packList.textContent = "";
    if (!state.packs.length) {
      const empty = document.createElement("div");
      empty.className = "empty-hint";
      empty.textContent = "No packs";
      el.packList.appendChild(empty);
      return;
    }
    for (const pack of state.packs) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "pack-item" + (pack.id === state.activeAvatar ? " is-active" : "");
      btn.setAttribute("role", "menuitem");

      if (pack.preview) {
        const img = document.createElement("img");
        img.className = "pack-thumb";
        img.src = pack.preview;
        img.alt = "";
        img.draggable = false;
        btn.appendChild(img);
      } else {
        const dot = document.createElement("div");
        dot.className = "pack-thumb";
        btn.appendChild(dot);
      }

      const label = document.createElement("span");
      label.textContent = pack.label || pack.id;
      btn.appendChild(label);

      btn.addEventListener("click", async () => {
        const res = await callApi("set_avatar", pack.id);
        if (res && res.ok) {
          state.activeAvatar = res.active_avatar;
          state.avatars = res.avatars || {};
          state.currentAvatarUrl = null;
          applyAvatarForState(state.hud);
          renderPackList();
        }
        togglePopover(false);
      });
      el.packList.appendChild(btn);
    }
  }

  function togglePopover(force) {
    state.popoverOpen = typeof force === "boolean" ? force : !state.popoverOpen;
    el.popover.classList.toggle("hidden", !state.popoverOpen);
    el.avatarBtn.setAttribute("aria-expanded", String(state.popoverOpen));
    syncWindowHeight();
  }

  /* Reactive 60fps <canvas> listening waveform */
  function startWave() {
    if (state.waveRaf !== null) return;
    const ctx = el.waveCanvas.getContext("2d");
    const w = el.waveCanvas.width;
    const h = el.waveCanvas.height;
    const bars = 18;
    const gap = 3;
    const barW = Math.max(2, (w - gap * (bars - 1)) / bars);

    const draw = () => {
      ctx.clearRect(0, 0, w, h);
      state.wavePhase += reducedMotion ? 0 : 0.14;
      for (let i = 0; i < bars; i++) {
        const envelope = Math.sin(((i + 0.5) / bars) * Math.PI);
        const mod = reducedMotion
          ? 0.55
          : 0.35 + 0.65 * Math.abs(Math.sin(state.wavePhase + i * 0.52));
        const bh = Math.max(3, Math.round(envelope * mod * (h - 4)));
        const x = i * (barW + gap);
        const y = (h - bh) / 2;
        ctx.fillStyle = "rgba(56, 189, 248, 0.92)";
        ctx.fillRect(x, y, barW, bh);
      }
      if (state.hud === "listening" && !reducedMotion) {
        state.waveRaf = requestAnimationFrame(draw);
      } else {
        state.waveRaf = null;
      }
    };
    draw();
  }

  function stopWave() {
    if (state.waveRaf !== null) {
      cancelAnimationFrame(state.waveRaf);
      state.waveRaf = null;
    }
  }

  function startThinkingPhases() {
    if (state.thinkingTimer !== null) return;
    state.thinkingIdx = 0;
    el.goalInput.placeholder = THINKING_PHASES[0];
    if (reducedMotion) return;
    state.thinkingTimer = setInterval(() => {
      state.thinkingIdx = (state.thinkingIdx + 1) % THINKING_PHASES.length;
      el.goalInput.placeholder = THINKING_PHASES[state.thinkingIdx];
    }, 1500);
  }

  function stopThinkingPhases() {
    if (state.thinkingTimer !== null) {
      clearInterval(state.thinkingTimer);
      state.thinkingTimer = null;
    }
    el.goalInput.placeholder = "Ask Skydive...";
  }

  function setHudState(next) {
    if (state.doneTimer !== null) {
      clearTimeout(state.doneTimer);
      state.doneTimer = null;
    }
    state.hud = next || "idle";
    el.body.setAttribute("data-state", state.hud);
    applyAvatarForState(state.hud);

    const running = state.hud === "thinking" || state.hud === "acting" || state.hud === "confirm";
    el.stopBtn.classList.toggle("hidden", !running);

    if (state.hud === "listening") {
      startWave();
    } else {
      stopWave();
    }

    if (state.hud === "thinking") {
      startThinkingPhases();
    } else {
      stopThinkingPhases();
    }

    if (state.hud !== "confirm") {
      el.cardConfirm.classList.add("hidden");
      el.cardElevated.classList.add("hidden");
    }

    if (state.hud === "done") {
      state.doneTimer = setTimeout(() => setHudState("idle"), 2400);
    }

    updateDrawerVisibility();
  }

  function updateBudget(count, limit) {
    if (typeof count === "number") state.count = count;
    if (typeof limit === "number" && limit > 0) state.limit = limit;
    el.budgetBtn.textContent = `${state.count}/${state.limit}`;
  }

  function appendLog(tag, text) {
    state.logs.push({ tag: tag || "step", text: text || "" });
    if (state.logs.length > 40) state.logs.shift();
    el.logPanel.textContent = "";
    for (const item of state.logs.slice().reverse()) {
      const row = document.createElement("div");
      row.className = "log-row";
      const badge = document.createElement("span");
      badge.className = "log-tag";
      badge.textContent = item.tag;
      const body = document.createElement("span");
      body.textContent = item.text;
      row.appendChild(badge);
      row.appendChild(body);
      el.logPanel.appendChild(row);
    }
  }

  async function refreshAudit() {
    const entries = await callApi("get_recent_audit", 20);
    el.auditPanel.textContent = "";
    if (!Array.isArray(entries) || !entries.length) {
      const empty = document.createElement("div");
      empty.className = "empty-hint";
      empty.textContent = "No audit entries.";
      el.auditPanel.appendChild(empty);
      return;
    }
    for (const entry of entries.slice().reverse()) {
      const line = document.createElement("div");
      line.className = "audit-line";
      line.textContent = JSON.stringify(entry);
      el.auditPanel.appendChild(line);
    }
  }

  function showNotice(kind, badgeText, message) {
    el.cardNotice.classList.remove("hidden", "card-amber", "card-rose");
    el.noticeBadge.classList.remove("badge-amber", "badge-rose");
    if (kind === "amber") {
      el.cardNotice.classList.add("card-amber");
      el.noticeBadge.classList.add("badge-amber");
    } else {
      el.cardNotice.classList.add("card-rose");
      el.noticeBadge.classList.add("badge-rose");
    }
    el.noticeBadge.textContent = badgeText;
    el.noticeMessage.textContent = message;
    updateDrawerVisibility();
  }

  function applyToggleState(btn, pressed) {
    btn.setAttribute("aria-pressed", String(Boolean(pressed)));
  }

  function updateMuteIcons() {
    applyToggleState(el.muteBtn, state.muted);
    el.muteIconOn.classList.toggle("hidden", state.muted);
    el.muteIconOff.classList.toggle("hidden", !state.muted);
  }

  function handleEvent(evt) {
    if (!evt || typeof evt !== "object") return;
    if (typeof evt.count === "number" || typeof evt.limit === "number") {
      updateBudget(evt.count, evt.limit);
    }

    switch (evt.type) {
      case "state":
        setHudState(evt.state);
        break;
      case "draft":
        if (typeof evt.text === "string" && evt.text.trim()) {
          el.goalInput.value = evt.text;
          el.goalInput.focus();
        }
        break;
      case "step": {
        const label = evt.action || "step";
        const detail = evt.message || evt.speak || evt.thought || label;
        el.ticker.textContent = detail;
        appendLog(label, detail);
        break;
      }
      case "confirm": {
        el.cardElevated.classList.add("hidden");
        el.cardConfirm.classList.remove("hidden");
        el.confirmModel.textContent = evt.model || "";
        el.confirmMessage.textContent = evt.speak || evt.thought || "Confirm proposed actions:";
        el.confirmReasons.textContent = "";
        for (const r of evt.reasons || []) {
          const li = document.createElement("li");
          li.textContent = r;
          el.confirmReasons.appendChild(li);
        }
        setHudState("confirm");
        break;
      }
      case "elevated":
        el.cardConfirm.classList.add("hidden");
        el.cardElevated.classList.remove("hidden");
        el.elevatedMessage.textContent = evt.message || `Elevated window detected: ${evt.window || ""}`;
        setHudState("confirm");
        break;
      case "blocked":
        showNotice("amber", "Blocked", evt.reason || "Protected window paused.");
        appendLog("blocked", evt.reason || evt.window || "Blocked");
        setHudState("blocked");
        break;
      case "budget":
        showNotice("amber", "Daily Cap", evt.message || "Daily free request limit reached.");
        appendLog("budget", evt.message || "Limit reached");
        setHudState("blocked");
        break;
      case "error":
        showNotice("rose", "Error", evt.message || "Something went wrong.");
        appendLog("error", evt.message || "Error");
        setHudState("error");
        break;
      case "done":
        appendLog(evt.aborted ? "stopped" : "done", evt.message || "Done");
        if (evt.ask_user && evt.message) {
          showNotice("amber", "Question", evt.message);
        }
        setHudState(evt.aborted ? "idle" : "done");
        break;
      default:
        break;
    }
  }

  window.__onSkydiveEvent = handleEvent;

  /* Wire UI interactions */
  el.avatarBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    togglePopover();
  });

  document.addEventListener("click", (e) => {
    if (state.popoverOpen && !el.popover.contains(e.target) && !el.avatarBtn.contains(e.target)) {
      togglePopover(false);
    }
  });

  el.goalInput.addEventListener("keydown", async (e) => {
    if (e.key === "Enter") {
      const text = el.goalInput.value.trim();
      if (!text) return;
      el.cardNotice.classList.add("hidden");
      appendLog("goal", text);
      el.goalInput.value = "";
      await callApi("submit_goal", text);
    } else if (e.key === "Escape" && state.popoverOpen) {
      togglePopover(false);
    }
  });

  const startMic = () => {
    if (state.micHeld) return;
    state.micHeld = true;
    callApi("mic_start");
  };

  const stopMic = () => {
    if (!state.micHeld) return;
    state.micHeld = false;
    callApi("mic_stop");
  };

  el.micBtn.addEventListener("pointerdown", startMic);
  el.micBtn.addEventListener("pointerup", stopMic);
  el.micBtn.addEventListener("pointercancel", stopMic);
  el.micBtn.addEventListener("pointerleave", stopMic);

  el.stopBtn.addEventListener("click", () => callApi("stop"));

  el.textOnlyBtn.addEventListener("click", async () => {
    const res = await callApi("toggle_text_only");
    if (res && typeof res.text_only === "boolean") {
      state.textOnly = res.text_only;
      applyToggleState(el.textOnlyBtn, state.textOnly);
    }
  });

  el.muteBtn.addEventListener("click", async () => {
    const res = await callApi("toggle_mute");
    if (res && typeof res.muted === "boolean") {
      state.muted = res.muted;
      updateMuteIcons();
    }
  });

  el.budgetBtn.addEventListener("click", async () => {
    state.logOpen = !state.logOpen;
    el.cardLog.classList.toggle("hidden", !state.logOpen);
    el.budgetBtn.classList.toggle("is-open", state.logOpen);
    el.budgetBtn.setAttribute("aria-expanded", String(state.logOpen));
    if (state.logOpen && state.activeTab === "audit") {
      await refreshAudit();
    }
    updateDrawerVisibility();
  });

  el.tabLog.addEventListener("click", () => {
    state.activeTab = "log";
    el.tabLog.classList.add("is-active");
    el.tabAudit.classList.remove("is-active");
    el.logPanel.classList.remove("hidden");
    el.auditPanel.classList.add("hidden");
    updateDrawerVisibility();
  });

  el.tabAudit.addEventListener("click", async () => {
    state.activeTab = "audit";
    el.tabAudit.classList.add("is-active");
    el.tabLog.classList.remove("is-active");
    el.auditPanel.classList.remove("hidden");
    el.logPanel.classList.add("hidden");
    await refreshAudit();
    updateDrawerVisibility();
  });

  el.confirmAllowBtn.addEventListener("click", () => {
    el.cardConfirm.classList.add("hidden");
    callApi("allow_action");
    updateDrawerVisibility();
  });

  el.confirmCancelBtn.addEventListener("click", () => {
    el.cardConfirm.classList.add("hidden");
    callApi("cancel_action");
    updateDrawerVisibility();
  });

  el.elevatedResumeBtn.addEventListener("click", () => {
    el.cardElevated.classList.add("hidden");
    callApi("resume_elevated");
    updateDrawerVisibility();
  });

  el.elevatedCancelBtn.addEventListener("click", () => {
    el.cardElevated.classList.add("hidden");
    callApi("cancel_action");
    updateDrawerVisibility();
  });

  el.privacyDismissBtn.addEventListener("click", () => {
    state.showPrivacy = false;
    el.cardPrivacy.classList.add("hidden");
    callApi("dismiss_privacy_notice");
    updateDrawerVisibility();
  });

  el.noticeDismissBtn.addEventListener("click", () => {
    el.cardNotice.classList.add("hidden");
    updateDrawerVisibility();
  });

  el.clearBtn.addEventListener("click", () => {
    state.logs = [];
    el.logPanel.textContent = "";
    const empty = document.createElement("div");
    empty.className = "empty-hint";
    empty.textContent = "Session cleared.";
    el.logPanel.appendChild(empty);
    callApi("clear_session");
  });

  el.quitBtn.addEventListener("click", () => callApi("quit_app"));

  async function init() {
    const initial = await callApi("get_initial_state");
    if (!initial) {
      updateDrawerVisibility();
      return;
    }
    state.activeAvatar = initial.active_avatar || "sakura";
    state.avatars = initial.avatars || {};
    state.packs = Array.isArray(initial.avatar_packs) ? initial.avatar_packs : [];
    state.textOnly = Boolean(initial.text_only);
    state.muted = Boolean(initial.muted);
    state.showPrivacy = Boolean(initial.show_privacy_notice);

    updateBudget(initial.count || 0, initial.limit || 50);
    applyToggleState(el.textOnlyBtn, state.textOnly);
    updateMuteIcons();
    renderPackList();
    el.cardPrivacy.classList.toggle("hidden", !state.showPrivacy);
    setHudState(initial.state || "idle");
  }

  if (window.pywebview && window.pywebview.api) {
    init();
  } else {
    window.addEventListener("pywebviewready", init, { once: true });
  }
})();
