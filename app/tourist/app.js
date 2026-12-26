(() => {
  const TOKEN_KEY = "automusic_account_token";
  const DEST_KEY = "automusic_dest_id";
  const JOURNEY_KEY = "automusic_journey_id";

  let destId = localStorage.getItem(DEST_KEY) || "";
  let destination = null;
  let journey = null;
  let selectedRoute = null;
  let selectedMood = null;
  let selectedGender = "female";
  let selectedSinger = null;
  let singerCatalog = [];
  let activeSlot = null;
  let activeRole = "rhythm";
  let composeBusy = false;
  let soundUploading = false;
  let recordingStarting = false;
  let retryLyricsMode = "compose";
  let composePollId = 0;

  const SOUND_STAGES = {
    rhythm: {
      step: "第一關", title: "🥁 找到你的節奏", name: "節奏",
      lead: "拍拍手、敲敲桌子，或拿起身邊的樂器，創造一段屬於你的節奏吧！",
      examples: ["拍拍手", "敲桌子", "踏踏腳", "敲擊樂器"],
      hint: "請盡量錄下聲音本身，避免錄到談話。",
    },
    melody: {
      step: "第二關", title: "🎵 找到你的旋律", name: "旋律",
      lead: "輕輕哼唱一段旋律，或是用樂器演奏幾個喜歡的音吧！",
      examples: ["哼唱", "空靈鼓", "吹口哨", "樂器演奏"],
      hint: "可以哼唱旋律，請避免錄到談話。",
    },
    environment: {
      step: "第三關", title: "🌿 找到環境的聲音", name: "環境聲",
      lead: "仔細聽聽身邊的聲音，有沒有什麼有趣的聲音想放進歌曲裡？",
      examples: ["流水聲", "風吹聲", "搖晃水瓶", "揉紙聲"],
      hint: "請錄下身邊的聲音，避免錄到談話。",
    },
  };
  const SOUND_ORDER = ["rhythm", "melody", "environment"];
  let mediaRecorder = null;
  let chunks = [];
  let lastBlob = null;
  let recording = false;
  let recStream = null;
  let recAudioCtx = null;
  let recAnalyser = null;
  let recProcessor = null;
  let recSource = null;
  let recMute = null;
  let pcmChunks = [];
  let recStartedAt = 0;
  let recTimerId = null;
  let recRafId = 0;
  let recSampleRate = 44100;

  const $ = (id) => document.getElementById(id);
  const screens = {
    hub: $("screen-hub"),
    intro: $("screen-intro"),
    nickname: $("screen-nickname"),
    collect: $("screen-collect"),
    story: $("screen-story"),
    mood: $("screen-mood"),
    compose: $("screen-compose"),
    voice: $("screen-voice"),
    result: $("screen-result"),
  };

  const STEP_ORDER = ["route", "rhythm", "melody", "environment", "story", "mood", "compose", "voice", "result"];
  const LANDING = new Set(["hub", "intro"]);

  function hasCompleteLyrics(meta = journey) {
    const ly = meta?.lyrics;
    return !!ly && ly.source === "lm_studio" && window.TravelLyrics.complete(ly) && !meta.lyrics_stale;
  }

  function sameLyrics(a, b) {
    if (!a || !b) return false;
    const keys = new Set([...Object.keys(a), ...Object.keys(b)]);
    return [...keys].every((k) => JSON.stringify(a[k]) === JSON.stringify(b[k]));
  }

  function isConfirmed(meta = journey) {
    return hasCompleteLyrics(meta) && sameLyrics(meta.confirmed_lyrics, meta.lyrics);
  }

  function show(name) {
    if (name === "voice" && journey && journey.status !== "finalizing" && !journey.final_file && !isConfirmed()) {
      showComposeFromMeta();
      return;
    }
    Object.values(screens).forEach((el) => el && el.classList.remove("active"));
    if (screens[name]) screens[name].classList.add("active");
    document.body.classList.toggle("is-flow", !LANDING.has(name));
    const rail = $("stepRail");
    if (rail) {
      const idx = STEP_ORDER.indexOf(name === "collect" ? activeRole : name);
      rail.querySelectorAll("li").forEach((li) => {
        const step = li.dataset.step;
        const si = STEP_ORDER.indexOf(step);
        li.classList.toggle("done", idx >= 0 && si < idx);
        li.classList.toggle("active", si === idx);
        if (si === idx) li.setAttribute("aria-current", "step");
        else li.removeAttribute("aria-current");
      });
    }
    window.scrollTo({ top: 0, behavior: "smooth" });
    if (["hub", "nickname", "collect", "story", "mood"].includes(name)) {
      const now = Date.now();
      if (now - lastVisitorPrewarm > 180000) {
        lastVisitorPrewarm = now;
        fetch("/api/journey-prewarm", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" })
          .catch(() => {});
      }
    }
  }
  let lastVisitorPrewarm = 0;

  function iconSvg(kind) {
    const icons = {
      wave: '<path d="M2 12c3-6 5 6 8 0s5 6 8 0 5 6 8 0" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>',
      map: '<path d="M9 4l6 2 6-2v14l-6 2-6-2-6 2V6l6-2z" fill="none" stroke="currentColor" stroke-width="1.8"/><path d="M9 4v14M15 6v14" fill="none" stroke="currentColor" stroke-width="1.8"/>',
      music: '<path d="M9 18V6l10-2v12" fill="none" stroke="currentColor" stroke-width="2"/><circle cx="7" cy="18" r="2.5"/><circle cx="17" cy="16" r="2.5"/>',
      heart: '<path d="M12 20s-7-4.5-7-10a4 4 0 017-2 4 4 0 017 2c0 5.5-7 10-7 10z" fill="none" stroke="currentColor" stroke-width="1.8"/>',
      spark: '<path d="M12 2v4M12 18v4M4.9 4.9l2.8 2.8M16.3 16.3l2.8 2.8M2 12h4M18 12h4M4.9 19.1l2.8-2.8M16.3 7.7l2.8-2.8" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/><circle cx="12" cy="12" r="2.2" fill="currentColor"/>',
    };
    return `<div class="choice-icon" aria-hidden="true"><svg viewBox="0 0 24 24">${icons[kind] || icons.map}</svg></div>`;
  }

  function token() {
    return localStorage.getItem(TOKEN_KEY) || "";
  }

  function authHeaders(extra = {}) {
    const h = { ...extra };
    const t = token();
    if (t) h["X-Account-Token"] = t;
    return h;
  }

  async function api(path, opts = {}) {
    const res = await fetch(path, {
      ...opts,
      headers: {
        ...(opts.body instanceof FormData ? {} : { "Content-Type": "application/json" }),
        ...authHeaders(opts.headers || {}),
      },
    });
    const text = await res.text();
    let data = null;
    try { data = text ? JSON.parse(text) : null; } catch { data = { detail: text }; }
    if (!res.ok) {
      const detail = (data && data.detail) || text || res.statusText;
      throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
    }
    return data;
  }

  function setStatus(el, msg, isError) {
    if (!el) return;
    el.textContent = msg || "";
    el.classList.toggle("error", !!isError);
  }

  function renderChips(container, items, onPick) {
    container.innerHTML = "";
    items.forEach((label) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "chip";
      b.textContent = label;
      b.addEventListener("click", () => {
        container.querySelectorAll(".chip").forEach((c) => c.classList.remove("selected"));
        b.classList.add("selected");
        onPick(label);
      });
      container.appendChild(b);
    });
  }

  let currentAccount = null;
  let authPromise = null;
  let introActive = false;
  let nicknameBusy = false;

  function introKey() {
    return currentAccount?.id ? `automusic_intro_seen_${currentAccount.id}` : "";
  }

  function hasSeenIntro() {
    const key = introKey();
    return !!key && localStorage.getItem(key) === "1";
  }

  function updateHubActions() {
    const logged = !!token() && !!currentAccount;
    const seen = logged && hasSeenIntro();
    $("btnStartDirect").hidden = !seen;
    $("btnStartExperience").textContent = seen ? "再看一次開場動畫" : "開始體驗";
    $("btnStartExperience").className = seen ? "secondary" : "primary scene-primary";
    $("btnStartDirect").className = "primary scene-primary";
    const cta = $("btnStartExperience").parentElement;
    if (seen) cta.insertBefore($("btnStartDirect"), $("btnStartExperience"));
    const id = localStorage.getItem(JOURNEY_KEY);
    $("btnResumeJourney").hidden = !(logged && id && resumableJourney === id);
  }
  let resumableJourney = null;

  async function initHub() {
    $("brandMark").textContent = "蘇澳拾音";
    document.title = "蘇澳拾音｜現在，換你當音樂家！";
    await authPromise;
    updateHubActions();
    show("hub");
  }

  async function loadStation() {
    destId = destId || "suao";
    destination = await api(`/api/destinations/${destId}`);
    $("brandMark").textContent = "蘇澳拾音";
    document.title = "蘇澳拾音｜現在，換你當音樂家！";
  }

  function nicknameKey() {
    return currentAccount?.id ? `automusic_nickname_${currentAccount.id}` : "";
  }

  async function openNickname() {
    show("nickname");
    setStatus($("nicknameStatus"), "");
    if (!currentAccount) {
      authPromise = refreshAuthState();
      await authPromise;
    }
    const key = nicknameKey();
    $("musicianName").value = journey?.nickname
      || (key && localStorage.getItem(key))
      || currentAccount?.display_name
      || "";
  }

  function playIntroVideo() {
    const video = $("introVideo");
    if (!video.getAttribute("src")) video.src = video.dataset.src;
    $("introStatus").hidden = true;
    try {
      const promise = video.play();
      if (promise) promise.catch((err) => {
        if (!introActive || err.name === "AbortError") return;
        $("introStatus").textContent = "動畫暫時無法播放，可以按「重新播放」或「略過動畫」。";
        $("introStatus").hidden = false;
      });
    } catch (_) {
      $("introStatus").textContent = "動畫暫時無法播放，可以略過動畫進入遊戲。";
      $("introStatus").hidden = false;
    }
  }

  function beginNewExperience() {
    composePollId += 1;
    journey = null;
    selectedRoute = null;
    selectedMood = null;
    destId = "suao";
    destination = null;
    localStorage.setItem(DEST_KEY, destId);
  }

  function finishIntro(remember = true) {
    if (!introActive) return;
    introActive = false;
    const video = $("introVideo");
    video.pause();
    video.removeAttribute("src");
    video.load();
    if (remember) {
      const markSeen = () => {
        if (introKey()) localStorage.setItem(introKey(), "1");
        updateHubActions();
      };
      if (currentAccount) markSeen();
      else Promise.resolve(authPromise).then(markSeen);
    }
    updateHubActions();
    openNickname();
  }

  $("introVideo").addEventListener("ended", () => finishIntro(true));
  $("introVideo").addEventListener("error", () => {
    if (!introActive) return;
    $("introStatus").textContent = "動畫載入失敗，可以按「重新播放」或「略過動畫」。";
    $("introStatus").hidden = false;
  });
  $("btnSkipIntro").addEventListener("click", () => finishIntro(true));
  $("btnIntroMute").addEventListener("click", () => {
    const video = $("introVideo");
    video.muted = !video.muted;
    $("btnIntroMute").textContent = video.muted ? "開啟聲音" : "靜音";
    $("btnIntroMute").setAttribute("aria-pressed", String(video.muted));
  });
  $("btnIntroReplay").addEventListener("click", () => {
    const video = $("introVideo");
    if (video.error || !video.getAttribute("src")) {
      video.src = video.dataset.src;
      video.load();
    } else {
      video.currentTime = 0;
    }
    playIntroVideo();
  });

  function requireLogin() {
    if (token()) return true;
    location.href = `/login?next=${encodeURIComponent("/")}`;
    return false;
  }

  $("btnStartExperience").addEventListener("click", () => {
    if (!requireLogin()) return;
    beginNewExperience();
    introActive = true;
    const video = $("introVideo");
    video.muted = false;
    video.defaultMuted = false;
    $("btnIntroMute").textContent = "靜音";
    $("btnIntroMute").setAttribute("aria-pressed", "false");
    video.src = video.dataset.src;
    show("intro");
    // Start synchronously within the click to allow audible playback on mobile.
    playIntroVideo();
  });

  $("btnStartDirect").addEventListener("click", () => {
    if (!requireLogin()) return;
    beginNewExperience();
    openNickname();
  });

  $("btnResumeJourney").addEventListener("click", async () => {
    const id = localStorage.getItem(JOURNEY_KEY);
    if (!id) return;
    try {
      await resumeJourney(id);
    } catch (e) {
      setStatus($("hubStatus"), e.message || "無法開啟上次的創作", true);
    }
  });

  $("btnNicknameBack").addEventListener("click", () => {
    if (nicknameBusy) return;
    if (journey?.id) resumableJourney = journey.id;
    updateHubActions();
    show("hub");
  });

  $("nicknameForm").addEventListener("submit", async (event) => {
    event.preventDefault();
    if (nicknameBusy || !requireLogin()) return;
    const nickname = $("musicianName").value.trim();
    if (!nickname) {
      setStatus($("nicknameStatus"), "請輸入你的名字或暱稱", true);
      $("musicianName").focus();
      return;
    }
    nicknameBusy = true;
    $("btnNicknameNext").disabled = true;
    setStatus($("nicknameStatus"), "正在保存…");
    try {
      destId = journey?.destination || destId || "suao";
      if (!destination || destination.id !== destId) await loadStation();
      if (journey?.id) {
        const data = await api(`/api/journey/${journey.id}/nickname`, {
          method: "POST",
          body: JSON.stringify({ nickname }),
        });
        journey = data.meta;
      } else {
        journey = await api("/api/journey", {
          method: "POST",
          body: JSON.stringify({ destination: destId, game_flow: true, simple_flow: true, nickname }),
        });
      }
      persistJourney();
      resumableJourney = journey.id;
      if (nicknameKey()) localStorage.setItem(nicknameKey(), nickname);
      hydrateRouteSelection();
      setupStory();
      setupSoundBox("rhythm");
      show("collect");
      setStatus($("nicknameStatus"), "");
    } catch (e) {
      setStatus($("nicknameStatus"), e.message || "保存失敗，請再試一次", true);
    } finally {
      nicknameBusy = false;
      $("btnNicknameNext").disabled = false;
    }
  });

  function roleHint(role) {
    return (SOUND_STAGES[role] || SOUND_STAGES.rhythm).hint;
  }

  function findSound(slot, role) {
    return (journey.sounds || []).find((s) => s.slot === slot && (s.role || "") === (role || ""))
      || (journey.sounds || []).find((s) => s.slot === slot && !s.role);
  }

  function stopCollectPlayback() {
    collectPlaybackId += 1;
    const preview = $("collectPreview");
    if (preview) preview.pause();
  }

  async function leaveCollectTrack() {
    stopCollectPlayback();
    if (recording) await stopCollectRecording();
    else if (recStream) {
      recStream.getTracks().forEach((t) => t.stop());
      recStream = null;
    }
  }

  function setActiveRole(role) {
    activeRole = SOUND_STAGES[role] ? role : "rhythm";
    $("btnRoleMelody")?.classList.toggle("is-active", activeRole === "melody");
    $("btnRoleRhythm")?.classList.toggle("is-active", activeRole === "rhythm");
    if ($("collectRoleHint")) $("collectRoleHint").textContent = roleHint(activeRole);
    refreshSoundBoxState();
  }

  function usableSounds() {
    return (journey?.sounds || []).filter((sound) => sound && sound.filename && sound.usable !== false && !sound.user_excluded);
  }

  let collectPlaybackId = 0;

  function clearCollectAudio() {
    collectPlaybackId += 1;
    const preview = $("collectPreview");
    preview.pause();
    const old = preview.getAttribute("src") || "";
    if (old.startsWith("blob:")) URL.revokeObjectURL(old);
    preview.removeAttribute("src");
    preview.load();
    preview.style.display = "none";
    $("playbackLabel").hidden = true;
  }

  function resetRecordingPreview() {
    lastBlob = null;
    $("btnKeep").disabled = true;
    clearCollectAudio();
    setRecUi(false);
  }

  function setupSoundBox(role) {
    if (role && SOUND_STAGES[role]) activeRole = role;
    else if (!role) activeRole = "rhythm";
    const stage = SOUND_STAGES[activeRole];
    const existing = (journey?.sounds || []).filter((s) => s.role === activeRole);
    const dedicated = `game-${activeRole}`;
    const current = existing.find((s) => s.slot === dedicated) || existing[existing.length - 1];
    activeSlot = current ? current.slot : dedicated;
    $("collectStep").textContent = `${stage.step} · ${SOUND_ORDER.indexOf(activeRole) + 1} / 5`;
    $("collectTitle").textContent = stage.title;
    $("collectLead").textContent = stage.lead;
    $("collectSlotHint").textContent = "";
    $("soundExamples").replaceChildren(...stage.examples.map((example) => {
      const li = document.createElement("li");
      li.textContent = example;
      return li;
    }));
    if (journey?.id) localStorage.setItem(`automusic_stage_${journey.id}`, activeRole);
    resetRecordingPreview();
    setStatus($("collectStatus"), "");
    setActiveRole(activeRole);
  }

  function collectionLocked() {
    return recording || recordingStarting || soundUploading;
  }

  async function openSoundStage(role) {
    if (collectionLocked()) {
      setStatus($("collectStatus"), soundUploading ? "正在保存錄音，請稍候…" : "請先停止錄音", true);
      return;
    }
    await leaveCollectTrack();
    setupSoundBox(role);
    show("collect");
  }

  function refreshSoundBoxState() {
    if (!journey) return;
    const sounds = journey.sounds || [];
    const current = findSound(activeSlot, activeRole);
    const stage = SOUND_STAGES[activeRole];
    const box = $("soundBox");
    box.replaceChildren();
    const row = document.createElement("div");
    row.className = "sound-slot" + (current ? " done" : "");
    row.dataset.slot = activeSlot || "";
    const info = document.createElement("div");
    const title = document.createElement("strong");
    title.textContent = `我的${stage.name}`;
    const state = document.createElement("div");
    state.className = "status";
    state.dataset.state = "";
    if (current) {
      const cls = current.content_class || current.analysis?.content_class;
      const label = { rhythm: "節奏", melody: "旋律", environment: "環境聲" }[cls];
      state.textContent = current.usable === false
        ? (current.skip_reason || "這段聲音未採用，可以重新錄音")
        : `已保存 ✓${label ? " · 依聲音內容歸類為" + label : ""}`;
    } else {
      state.textContent = "尚未收集";
    }
    info.append(title, state);
    row.appendChild(info);
    box.appendChild(row);

    sounds.filter((s) => !s.role).forEach((sound) => {
      const old = document.createElement("p");
      old.className = "hint";
      old.textContent = `先前收集的聲音：${sound.label || "旅行聲音"}`;
      box.appendChild(old);
    });

    const idx = SOUND_ORDER.indexOf(activeRole);
    const last = idx === SOUND_ORDER.length - 1;
    const locked = collectionLocked();
    $("btnCollectNext").textContent = last
      ? "下一關：這首歌想送給誰"
      : `下一關：${SOUND_STAGES[SOUND_ORDER[idx + 1]].title.slice(3)}`;
    $("btnCollectNext").disabled = locked;
    $("btnSkipRole").textContent = "略過這關";
    $("btnSkipRole").disabled = locked;
    $("recBtn").disabled = soundUploading || recordingStarting;
    $("btnCollectBack").disabled = locked;
    $("btnPlayLast").disabled = locked || !(lastBlob || current?.filename);
    $("btnRedo").disabled = locked || !(lastBlob || current?.filename);
    $("btnKeep").disabled = locked || !lastBlob;
    if ($("btnPlayExtract")) $("btnPlayExtract").disabled = locked || !!lastBlob || !(current && current.usable && current.filename);
    if ($("btnDeleteRole")) $("btnDeleteRole").disabled = locked || !(current || lastBlob);
  }

  async function ensureJourney() {
    if (journey && journey.id) return journey;
    journey = await api("/api/journey", {
      method: "POST",
      body: JSON.stringify({ destination: destId, game_flow: true }),
    });
    localStorage.setItem(JOURNEY_KEY, journey.id);
    return journey;
  }

  function persistJourney() {
    if (journey && journey.id) localStorage.setItem(JOURNEY_KEY, journey.id);
  }

  function screenForStatus(status) {
    const s = status || "";
    if (s === "done" || s === "finalized" || s === "choosing") return "result";
    if (s === "voicing" || s === "finalizing") {
      return journey?.final_file ? "result" : "voice";
    }
    if (s === "style") {
      if (isConfirmed()) return "voice";
      if (journey?.lyrics || journey?.lyrics_stale) return "compose";
      return "mood";
    }
    if (s === "error") {
      if (isConfirmed() && journey?.ai_singer_id) return "voice";
      return "compose";
    }
    if (s === "preview" || s === "composing") return "compose";
    if (s === "story") return "mood";
    if (s === "collecting" || s === "route") return "collect";
    return "route";
  }

  let customRecipient = false;

  function hydrateRecipients() {
    const value = $("recipientInput").value.trim();
    const buttons = [...document.querySelectorAll("#recipientChoices [data-recipient]")];
    const standard = buttons.some((b) => b.dataset.recipient !== "其他" && b.dataset.recipient === value);
    buttons.forEach((b) => {
      const selected = b.dataset.recipient === "其他"
        ? customRecipient
        : !customRecipient && b.dataset.recipient === value;
      b.classList.toggle("selected", selected);
      b.setAttribute("aria-pressed", String(selected));
    });
    $("recipientCustom").hidden = !customRecipient;
    return standard;
  }

  function hydrateStoryFields() {
    if (!journey) return;
    if ($("nickname")) $("nickname").value = journey.nickname || "";
    if ($("keywordsInput")) $("keywordsInput").value = (journey.keywords || []).join("、");
    if ($("memory")) $("memory").value = journey.memory || "";
    const value = journey.recipient || "";
    $("recipientInput").value = value;
    const standard = [...document.querySelectorAll("#recipientChoices [data-recipient]")]
      .some((b) => b.dataset.recipient !== "其他" && b.dataset.recipient === value);
    customRecipient = !!value && !standard;
    hydrateRecipients();
    const feelings = journey.feelings || [];
    document.querySelectorAll("#feelingChoices [data-feeling]").forEach((b) => {
      const selected = feelings.includes(b.dataset.feeling);
      b.classList.toggle("selected", selected);
      b.setAttribute("aria-pressed", String(selected));
    });
    setStatus($("storyStatus"), "");
  }

  function hydrateRouteSelection() {
    if (!destination || !journey) return;
    selectedRoute = (destination.routes || []).find((r) => r.id === journey.route_id) || null;
  }

  function hydrateMoodSelection() {
    if (!destination || !journey) return;
    selectedMood = (destination.moodStyles || []).find((m) => m.id === journey.mood_id) || null;
  }

  function fillSoundTrace(prefix, meta) {
    const rootId = prefix === "result" ? "resultSoundTrace" : "soundTrace";
    const root = $(rootId);
    if (!root) return;
    let trace = (meta && meta.sound_trace) || null;
    if (!trace || !((trace.effects || []).length || (trace.collected || []).length)) {
      // 舊旅程：現場組一份對照（後端新資料會帶 sound_trace）
      const m = (meta && meta.material) || {};
      const collected = (meta?.sounds || []).map((s) => ({
        slot: s.slot,
        label: s.label || s.slot || "旅行聲音",
      }));
      const effects = [];
      if (m.mood) effects.push({ key: "明暗感覺", value: m.mood });
      if (meta?.key || m.root) effects.push({ key: "調性／主音", value: meta?.key || m.root });
      if (meta?.bpm != null || m.bpm != null) {
        effects.push({ key: "速度", value: `${Math.round(meta?.bpm ?? m.bpm)} BPM` });
      }
      if (m.contour) {
        effects.push({
          key: "旋律輪廓",
          value: m.energy != null ? `${m.contour}（能量約 ${m.energy} 音/秒）` : m.contour,
        });
      }
      if (m.num_material_notes) {
        effects.push({
          key: "寫進旋律的動機",
          value: `從錄音抓到 ${m.num_material_notes} 個聲音事件，編成主旋律片段`,
        });
      }
      if (m.progression) effects.push({ key: "和弦走向", value: m.progression });
      if (m.style || meta?.engine_style) {
        effects.push({ key: "編曲風格", value: m.style || meta.engine_style });
      }
      const moodLabel = selectedMood?.label
        || (destination?.moodStyles || []).find((x) => x.id === meta?.mood_id)?.label;
      if (moodLabel) effects.push({ key: "你選的感覺", value: moodLabel });
      trace = {
        headline: "你收集的聲音，這樣變成歌",
        summary:
          "現場原音不會整段疊進成品（避免變吵），但會分析出明暗、速度、輪廓與音高動機，寫進旋律；AI 唱歌會沿用這些參數與你的歌詞來完成整曲。",
        collected,
        effects,
        into_final: [
          "旋律調性與速度（BPM／Key）",
          "由錄音輪廓推導的主旋律走向",
          "風格與感覺卡決定的編排語氣",
          "你的故事關鍵字寫成的歌詞",
        ],
      };
    }

    const titleEl = $(prefix === "result" ? "resultSoundTraceTitle" : "soundTraceTitle");
    const summaryEl = $(prefix === "result" ? "resultSoundTraceSummary" : "soundTraceSummary");
    const collectedEl = $(prefix === "result" ? "resultSoundTraceCollected" : "soundTraceCollected");
    const effectsEl = $(prefix === "result" ? "resultSoundTraceEffects" : "soundTraceEffects");
    const intoEl = $(prefix === "result" ? "resultSoundTraceInto" : "soundTraceInto");

    if (titleEl) titleEl.textContent = trace.headline || "你收集的聲音，這樣變成歌";
    if (summaryEl) summaryEl.textContent = trace.summary || "";
    if (collectedEl) {
      const items = trace.collected || [];
      collectedEl.innerHTML = "";
      if (!items.length) {
        const li = document.createElement("li");
        li.className = "dim";
        li.textContent = "尚未記錄收集項目";
        collectedEl.appendChild(li);
      } else {
        items.forEach((c) => {
          const li = document.createElement("li");
          li.textContent = c.label || c.slot || "旅行聲音";
          collectedEl.appendChild(li);
        });
      }
    }
    if (effectsEl) {
      const items = trace.effects || [];
      effectsEl.innerHTML = "";
      if (!items.length) {
        const li = document.createElement("li");
        li.innerHTML = "<span>效果</span><strong>創作後會顯示</strong>";
        effectsEl.appendChild(li);
      } else {
        items.forEach((e) => {
          const li = document.createElement("li");
          const span = document.createElement("span");
          span.textContent = e.key || "";
          const strong = document.createElement("strong");
          strong.textContent = e.value || "";
          li.appendChild(span);
          li.appendChild(strong);
          effectsEl.appendChild(li);
        });
      }
    }
    if (intoEl) {
      const items = trace.into_final || [];
      intoEl.innerHTML = "";
      items.forEach((t) => {
        const li = document.createElement("li");
        li.textContent = t;
        intoEl.appendChild(li);
      });
    }
    root.hidden = false;
  }

  function fillEduPanel(meta) {
    fillSoundTrace("", meta);
    const m = (meta && meta.material) || {};
    if ($("eduMood")) $("eduMood").textContent = m.mood || "—";
    if ($("eduKey")) $("eduKey").textContent = (meta && meta.key) || "—";
    if ($("eduBpm")) {
      $("eduBpm").textContent = meta && meta.bpm != null
        ? `${Math.round(meta.bpm)} BPM`
        : "—";
    }
    if ($("eduStyle")) {
      $("eduStyle").textContent = m.style || (meta && meta.engine_style) || "—";
    }
    if ($("eduContour")) {
      const bits = [];
      if (m.contour) bits.push(m.contour);
      if (m.energy != null) bits.push(`能量 ${m.energy} 音/秒`);
      $("eduContour").textContent = bits.length ? bits.join(" · ") : "—";
    }
    if ($("eduNote")) {
      $("eduNote").textContent =
        "詳細參數如上。重點：有收音才推得出這組調性／速度／輪廓；沒有你的聲音，旋律不會長成這樣。";
    }
  }

  function fillLyrics(ly) {
    window.TravelLyrics.render($("composeLyrics"), ly);
  }

  function setPreviewAudio(url) {
    const has = !!url;
    if ($("previewBed")) $("previewBed").hidden = !has;
    if ($("btnRemakePreview")) $("btnRemakePreview").hidden = !has;
    if (has) $("previewAudio").src = url + (url.includes("?") ? "&" : "?") + "t=" + Date.now();
  }

  function composeHeading(title, lead) {
    $("composeIntro").hidden = !title;
    $("composeHeading").textContent = title || "";
    $("composeLead").textContent = lead || "";
  }

  function showLyricsError(message, mode = "compose", preserve = false) {
    retryLyricsMode = mode;
    $("composeProgress").style.display = "none";
    $("composeRetryActions").hidden = false;
    $("btnRetryLyrics").disabled = false;
    if (!preserve) {
      $("composeResult").style.display = "none";
      $("composeSoundDetails").hidden = true;
      composeHeading("歌詞創作未完成", "你收集的聲音和故事都還在，可以再試一次。");
    }
    setStatus($("composeStatus"), `歌詞創作失敗：${message || "請稍後再試"}`, true);
  }

  function showComposeFromMeta() {
    show("compose");
    $("composeProgress").style.display = "none";
    $("composeRetryActions").hidden = true;
    const ly = journey.lyrics || {};
    if (journey.status === "composing") {
      $("composeResult").style.display = "none";
      $("composeSoundDetails").hidden = true;
      composeHeading("📝 AI 正在為你寫歌詞…", "歌詞完成後會顯示在這裡。");
      setStatus($("composeStatus"), "正在寫歌詞，請稍候…");
      setComposeBusy(true);
      waitForLyrics(journey.id);
      return;
    }
    if (journey.lyrics_stale) {
      showLyricsError("你修改了故事或音樂風格，請重新創作歌詞。", "compose");
      return;
    }
    if (hasCompleteLyrics()) {
      $("composeResult").style.display = "block";
      composeHeading("", "");
      $("songTitle").textContent = `《${ly.title}》`;
      $("lyricsDedication").textContent = window.TravelLyrics.dedication(journey);
      const personal = [...(journey.keywords || [])];
      $("lyricsPersonal").textContent = personal.length ? `來自你的關鍵字：${personal.join("、")}` : "";
      fillLyrics(ly);
      fillEduPanel(journey);
      $("composeSoundDetails").hidden = false;
      setPreviewAudio(journey.preview_file ? `/api/journey/${journey.id}/audio/preview` : null);
      setStatus($("composeStatus"), journey.status === "error" && journey.error
        ? journey.error
        : "讀完歌詞，喜歡的話就選一位歌手，讓它唱給你聽。", journey.status === "error" && !!journey.error);
      setupVoiceLines(ly);
      $("btnToVoice").disabled = composeBusy;
      return;
    }
    showLyricsError(journey.error || "尚未取得完整歌詞。", "compose");
  }

  async function waitForLyrics(id) {
    const poll = ++composePollId;
    let failures = 0;
    while (poll === composePollId && journey?.id === id) {
      await new Promise((resolve) => setTimeout(resolve, 1500));
      if (poll !== composePollId || journey?.id !== id) return;
      try {
        const meta = await api(`/api/journey/${id}`);
        if (poll !== composePollId || journey?.id !== id) return;
        failures = 0;
        if (meta.status !== "composing") {
          journey = meta;
          setComposeBusy(false);
          showComposeFromMeta();
          return;
        }
      } catch (e) {
        failures += 1;
        if (failures >= 5) {
          setComposeBusy(false);
          showLyricsError(e.message, "resume");
          return;
        }
      }
    }
  }

  function renderPickFinal(meta) {
    const panel = $("pickFinalPanel");
    const grid = $("pickFinalGrid");
    if (!panel || !grid) return;
    const cands = (meta && meta.final_candidates) || (journey && journey.final_candidates) || [];
    const choice = (meta && meta.final_choice) || (journey && journey.final_choice);
    const status = (meta && meta.status) || (journey && journey.status);
    const needPick = status === "choosing" && !choice && cands.length >= 2;
    if ($("finalAudio")) $("finalAudio").hidden = !!needPick;
    if ($("finalActions")) $("finalActions").hidden = !!needPick;
    if (!needPick) {
      panel.hidden = true;
      grid.innerHTML = "";
      return;
    }
    panel.hidden = false;
    grid.innerHTML = "";
    cands.forEach((c) => {
      const id = c.id || c.index;
      const card = document.createElement("div");
      card.className = "pick-card" + (choice === id ? " is-selected" : "");
      const title = c.label || `版本 ${String(id).toUpperCase()}`;
      const url = `/api/journey/${journey.id}/audio/candidate-${id}?t=${Date.now()}`;
      card.innerHTML = `
        <h4>${title}</h4>
        <audio controls preload="metadata" src="${url}"></audio>
        <button type="button" class="primary" data-pick="${id}">選這首</button>
      `;
      card.querySelector("[data-pick]").addEventListener("click", () => pickFinal(id));
      grid.appendChild(card);
    });
  }

  async function pickFinal(choice) {
    try {
      setStatus($("resultStatus"), "正在套用你選的版本…");
      const data = await api(`/api/journey/${journey.id}/pick-final`, {
        method: "POST",
        body: JSON.stringify({ choice: String(choice) }),
      });
      journey = {
        ...(journey || {}),
        status: data.status || "done",
        final_file: "final.mp3",
        final_choice: data.final_choice || choice,
        final_candidates: data.final_candidates || journey.final_candidates,
        slug: data.slug || journey.slug,
        share_path: data.share_path || journey.share_path,
      };
      persistJourney();
      showResultFromMeta();
      if (data.final_url) {
        $("finalAudio").src = data.final_url + "?t=" + Date.now();
        $("btnDownload").href = data.final_url;
      }
      setStatus($("resultStatus"), "已選定！可以下載，或在下方用自己的聲音再做一版。");
    } catch (e) {
      setStatus($("resultStatus"), e.message || "選歌失敗", true);
    }
  }

  function showResultFromMeta() {
    const ly = journey.lyrics || {};
    const title = journey.title || ly.title || "旅行之歌";
    show("result");
    $("finalTitle").textContent = `《${title}》`;
    $("finalMeta").textContent = `${(journey.nickname || "旅人")}的${(destination?.brand || {}).place || ""}旅行歌`;
    if ($("aiSingerMeta")) {
      $("aiSingerMeta").textContent = journey.ai_singer_label
        ? `演唱：${journey.ai_singer_label}`
        : "";
    }
    const resultLyrics = journey.final_file && journey.confirmed_lyrics ? journey.confirmed_lyrics : ly;
    window.TravelLyrics.render($("resultLyrics"), resultLyrics,
      resultLyrics.title ? `完整歌詞｜《${resultLyrics.title}》` : "完整歌詞");
    renderPickFinal(journey);
    if (journey.final_file) {
      const url = `/api/journey/${journey.id}/audio/final?t=${Date.now()}`;
      $("finalAudio").src = url;
      $("btnDownload").href = url;
      $("btnDownload").download = `${title}-AI.mp3`;
    }
    syncVoiceVersionUi();
    setupResultVoiceprintUi();
    fillSoundTrace("result", journey);
    $("resultSoundDetails").hidden = $("resultSoundTrace").hidden;
    journey.share_path = journey.share_public ? `/s/${journey.slug}` : journey.share_path;
    if (journey.status === "choosing") {
      setStatus($("resultStatus"), "先聽看看，選你喜歡的那一首。");
    } else {
      setStatus($("resultStatus"), RESULT_READY_TEXT);
    }
  }

  async function resumeJourney(id) {
    journey = await api(`/api/journey/${id}`);
    destId = journey.destination || destId;
    if (destId) localStorage.setItem(DEST_KEY, destId);
    localStorage.setItem(JOURNEY_KEY, journey.id);
    await loadStation();
    hydrateRouteSelection();
    hydrateMoodSelection();
    hydrateStoryFields();
    setupStory();
    resumableJourney = journey.final_file ? null : journey.id;
    const screen = screenForStatus(journey.status);
    if (screen === "collect" || screen === "route") {
      if (!journey.nickname && (journey.simple_flow || !journey.route_id)) {
        await openNickname();
        return;
      }
      const sounds = journey.sounds || [];
      const savedStage = localStorage.getItem(`automusic_stage_${journey.id}`);
      const next = SOUND_STAGES[savedStage]
        ? savedStage
        : SOUND_ORDER.find((role) => !sounds.some((s) => s.role === role)) || "environment";
      setupSoundBox(next);
      show("collect");
    } else if (screen === "mood") {
      renderMoods();
      show("mood");
    } else if (screen === "compose") {
      showComposeFromMeta();
    } else if (screen === "voice") {
      if (journey.status === "finalizing" && !journey.final_file) {
        resumeFinalizeWait();
      } else {
        renderSingers();
        show("voice");
      }
    } else if (screen === "result") {
      showResultFromMeta();
    } else {
      await openNickname();
    }
  }

  function formatRecTime(ms) {
    const sec = Math.max(0, Math.floor(ms / 1000));
    const m = Math.floor(sec / 60);
    const s = String(sec % 60).padStart(2, "0");
    return `${m}:${s}`;
  }

  function setRecUi(isRec, elapsedMs) {
    const label = $("recBtnLabel");
    const timer = $("recTimer");
    const wave = $("recWave");
    const btn = $("recBtn");
    if (!btn) return;
    btn.classList.toggle("recording", isRec);
    if (label) label.textContent = isRec ? "停止錄音" : "開始錄音";
    btn.setAttribute("aria-label", isRec ? "停止錄音" : "開始錄音");
    if (timer) {
      timer.hidden = !isRec;
      if (isRec) timer.textContent = formatRecTime(elapsedMs || 0);
    }
    if (wave) wave.hidden = !isRec;
  }

  function drawRecWave() {
    const canvas = $("recWave");
    const analyser = recAnalyser;
    if (!canvas || !analyser || !recording) return;
    const ctx = canvas.getContext("2d");
    const w = canvas.width;
    const h = canvas.height;
    const bins = new Uint8Array(analyser.frequencyBinCount);
    analyser.getByteFrequencyData(bins);
    ctx.clearRect(0, 0, w, h);
    const bars = 28;
    const gap = 3;
    const barW = (w - gap * (bars - 1)) / bars;
    const step = Math.floor(bins.length / bars);
    for (let i = 0; i < bars; i++) {
      let sum = 0;
      for (let j = 0; j < step; j++) sum += bins[i * step + j] || 0;
      const avg = sum / step / 255;
      const barH = Math.max(4, avg * (h - 8));
      const x = i * (barW + gap);
      const y = (h - barH) / 2;
      ctx.fillStyle = `rgba(196, 92, 42, ${0.35 + avg * 0.65})`;
      ctx.beginPath();
      const r = Math.min(4, barW / 2);
      ctx.moveTo(x + r, y);
      ctx.arcTo(x + barW, y, x + barW, y + barH, r);
      ctx.arcTo(x + barW, y + barH, x, y + barH, r);
      ctx.arcTo(x, y + barH, x, y, r);
      ctx.arcTo(x, y, x + barW, y, r);
      ctx.closePath();
      ctx.fill();
    }
    recRafId = requestAnimationFrame(drawRecWave);
  }

  function mergePcmChunks(list) {
    let total = 0;
    list.forEach((c) => { total += c.length; });
    const out = new Float32Array(total);
    let offset = 0;
    list.forEach((c) => {
      out.set(c, offset);
      offset += c.length;
    });
    return out;
  }

  function floatToWavBlob(float32, sampleRate) {
    const pcm = new Int16Array(float32.length);
    for (let i = 0; i < float32.length; i++) {
      const s = Math.max(-1, Math.min(1, float32[i]));
      pcm[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
    }
    return new Blob([encodeWav(pcm, sampleRate, 1)], { type: "audio/wav" });
  }

  function pickRecorderMime() {
    if (typeof MediaRecorder === "undefined") return "";
    const types = [
      "audio/webm;codecs=opus",
      "audio/webm",
      "audio/mp4",
      "audio/aac",
      "audio/ogg;codecs=opus",
    ];
    return types.find((t) => MediaRecorder.isTypeSupported(t)) || "";
  }

  async function stopCollectRecording() {
    if (!recording) return;
    recording = false;
    if (recTimerId) {
      clearInterval(recTimerId);
      recTimerId = null;
    }
    if (recRafId) {
      cancelAnimationFrame(recRafId);
      recRafId = 0;
    }

    try {
      if (mediaRecorder && mediaRecorder.state !== "inactive") {
        await new Promise((resolve) => {
          const done = () => resolve();
          mediaRecorder.addEventListener("stop", done, { once: true });
          try { mediaRecorder.requestData(); } catch (_) { /* ignore */ }
          mediaRecorder.stop();
        });
      }
    } catch (_) { /* ignore */ }

    try {
      if (recProcessor) {
        recProcessor.onaudioprocess = null;
        recProcessor.disconnect();
      }
      if (recSource) recSource.disconnect();
      if (recAnalyser) recAnalyser.disconnect();
      if (recMute) recMute.disconnect();
      if (recAudioCtx && recAudioCtx.state !== "closed") await recAudioCtx.close();
    } catch (_) { /* ignore */ }

    if (recStream) {
      recStream.getTracks().forEach((t) => t.stop());
      recStream = null;
    }

    mediaRecorder = null;
    recProcessor = null;
    recSource = null;
    recAnalyser = null;
    recMute = null;
    recAudioCtx = null;

    try {
      let blob = null;
      if (pcmChunks.length) {
        blob = floatToWavBlob(mergePcmChunks(pcmChunks), recSampleRate);
      } else if (chunks.length) {
        const mime = chunks[0].type || "audio/webm";
        const raw = new Blob(chunks, { type: mime });
        blob = await blobToWav(raw);
      }
      if (!blob || blob.size < 44) {
        throw new Error("沒有錄到聲音，請再試一次");
      }
      lastBlob = blob;
      clearCollectAudio();
      const preview = $("collectPreview");
      if (preview) {
        preview.src = URL.createObjectURL(lastBlob);
        preview.style.display = "block";
        $("playbackLabel").textContent = `${SOUND_STAGES[activeRole].name} · 原音`;
        $("playbackLabel").hidden = false;
      }
      $("btnPlayLast").disabled = false;
      $("btnRedo").disabled = false;
      $("btnKeep").disabled = false;
      setRecUi(false);
      setStatus($("collectStatus"), `已錄 ${formatRecTime(Date.now() - recStartedAt)}，可以聽聽看或收進聲音盒`);
    } catch (err) {
      setRecUi(false);
      setStatus($("collectStatus"), err.message || "錄音失敗，請再試一次", true);
      lastBlob = null;
      $("btnKeep").disabled = true;
    } finally {
      pcmChunks = [];
      chunks = [];
      if (journey) refreshSoundBoxState();
    }
  }

  async function startRecording() {
    if (recording) {
      await stopCollectRecording();
      return;
    }
    if (!activeSlot) {
      setStatus($("collectStatus"), "請先點一個聲音空格再錄音", true);
      return;
    }
    if (recordingStarting || soundUploading) return;
    recordingStarting = true;
    stopCollectPlayback();
    refreshSoundBoxState();
    try {
      recStream = await navigator.mediaDevices.getUserMedia({
        audio: {
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
        },
      });
    } catch (err) {
      setStatus($("collectStatus"), "無法使用麥克風，請允許權限後再試", true);
      throw err;
    } finally {
      recordingStarting = false;
      refreshSoundBoxState();
    }

    chunks = [];
    pcmChunks = [];
    lastBlob = null;
    recStartedAt = Date.now();
    recSampleRate = 44100;

    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    recAudioCtx = new AudioCtx();
    if (recAudioCtx.state === "suspended") {
      try { await recAudioCtx.resume(); } catch (_) { /* ignore */ }
    }
    recSampleRate = recAudioCtx.sampleRate || 44100;
    recSource = recAudioCtx.createMediaStreamSource(recStream);
    recAnalyser = recAudioCtx.createAnalyser();
    recAnalyser.fftSize = 256;
    recSource.connect(recAnalyser);

    // PCM path：避免 MediaRecorder / decodeAudioData 在部分瀏覽器失敗
    const bufferSize = 4096;
    if (recAudioCtx.createScriptProcessor) {
      recProcessor = recAudioCtx.createScriptProcessor(bufferSize, 1, 1);
      recProcessor.onaudioprocess = (e) => {
        if (!recording) return;
        const input = e.inputBuffer.getChannelData(0);
        pcmChunks.push(new Float32Array(input));
      };
      recMute = recAudioCtx.createGain();
      recMute.gain.value = 0;
      recAnalyser.connect(recProcessor);
      recProcessor.connect(recMute);
      recMute.connect(recAudioCtx.destination);
    } else {
      // 備援：MediaRecorder
      const mime = pickRecorderMime();
      mediaRecorder = mime
        ? new MediaRecorder(recStream, { mimeType: mime })
        : new MediaRecorder(recStream);
      mediaRecorder.ondataavailable = (e) => {
        if (e.data && e.data.size) chunks.push(e.data);
      };
      mediaRecorder.start(200);
    }

    recording = true;
    setRecUi(true, 0);
    refreshSoundBoxState();
    setStatus($("collectStatus"), "錄音中…再按一次停止");
    recTimerId = setInterval(() => {
      if (!recording) return;
      setRecUi(true, Date.now() - recStartedAt);
    }, 200);
    drawRecWave();
  }

  async function keepRecording() {
    if (!lastBlob || !activeSlot) return;
    if (!journey || !journey.id) {
      setStatus($("collectStatus"), "旅程尚未建立，請返回重試", true);
      return;
    }
    if (soundUploading) return;
    soundUploading = true;
    $("btnKeep").disabled = true;
    refreshSoundBoxState();
    setStatus($("collectStatus"), "上傳中…");
    try {
      const wavBlob = lastBlob.type === "audio/wav"
        ? lastBlob
        : await blobToWav(lastBlob);
      const fd = new FormData();
      fd.append("file", wavBlob, `${activeSlot}-${activeRole}.wav`);
      fd.append("slot", activeSlot);
      fd.append("role", activeRole);
      fd.append("label", SOUND_STAGES[activeRole].name);
      const data = await api(`/api/journey/${journey.id}/sounds`, {
        method: "POST",
        body: fd,
        headers: authHeaders(),
      });
      journey.sounds = data.sounds;
      lastBlob = null;
      refreshSoundBoxState();
      const saved = data.sound || findSound(activeSlot, activeRole);
      if (saved && saved.usable === false) {
        setStatus($("collectStatus"), saved.skip_reason || "這段未採用，可重錄或略過", true);
      } else {
        setStatus($("collectStatus"), "已收進聲音盒，可聽擷取結果");
        if ($("btnPlayExtract")) $("btnPlayExtract").disabled = false;
      }
      $("btnKeep").disabled = true;
    } catch (err) {
      $("btnKeep").disabled = !lastBlob;
      setStatus($("collectStatus"), err.message || "上傳失敗", true);
    } finally {
      soundUploading = false;
      refreshSoundBoxState();
    }
  }

  async function blobToWav(blob) {
    if (blob.type === "audio/wav") return blob;
    const buf = await blob.arrayBuffer();
    const ctx = new (window.AudioContext || window.webkitAudioContext)();
    try {
      const audio = await ctx.decodeAudioData(buf.slice(0));
      const mono = audio.numberOfChannels > 1
        ? averageChannels(audio)
        : audio.getChannelData(0);
      const pcm = new Int16Array(mono.length);
      for (let i = 0; i < mono.length; i++) {
        const s = Math.max(-1, Math.min(1, mono[i]));
        pcm[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
      }
      return new Blob([encodeWav(pcm, audio.sampleRate, 1)], { type: "audio/wav" });
    } finally {
      try { await ctx.close(); } catch (_) { /* ignore */ }
    }
  }

  function averageChannels(audio) {
    const a = audio.getChannelData(0);
    const b = audio.getChannelData(1);
    const out = new Float32Array(a.length);
    for (let i = 0; i < a.length; i++) out[i] = (a[i] + b[i]) / 2;
    return out;
  }

  function encodeWav(samples, sampleRate, numChannels) {
    const buffer = new ArrayBuffer(44 + samples.length * 2);
    const view = new DataView(buffer);
    const writeStr = (off, s) => { for (let i = 0; i < s.length; i++) view.setUint8(off + i, s.charCodeAt(i)); };
    writeStr(0, "RIFF");
    view.setUint32(4, 36 + samples.length * 2, true);
    writeStr(8, "WAVE");
    writeStr(12, "fmt ");
    view.setUint32(16, 16, true);
    view.setUint16(20, 1, true);
    view.setUint16(22, numChannels, true);
    view.setUint32(24, sampleRate, true);
    view.setUint32(28, sampleRate * numChannels * 2, true);
    view.setUint16(32, numChannels * 2, true);
    view.setUint16(34, 16, true);
    writeStr(36, "data");
    view.setUint32(40, samples.length * 2, true);
    let offset = 44;
    for (let i = 0; i < samples.length; i++, offset += 2) view.setInt16(offset, samples[i], true);
    return buffer;
  }

  function parseUserKeywords(raw) {
    return String(raw || "")
      .split(/[,，、\s]+/)
      .map((s) => s.trim())
      .filter(Boolean)
      .slice(0, 6);
  }

  function setupStory() {
    $("btnStoryNext").onclick = () => saveStoryAndNext(parseUserKeywords($("keywordsInput").value));
    if ($("btnStoryAuto")) {
      $("btnStoryAuto").onclick = () => {
        $("keywordsInput").value = "";
        saveStoryAndNext([]);
      };
    }
  }

  let savingStory = false;
  async function saveStoryAndNext(keywords) {
    if (savingStory) return;
    const recipient = $("recipientInput").value.trim();
    if (!recipient) {
      setStatus($("storyStatus"), "請選擇或填寫這首歌想送給誰", true);
      if (customRecipient) $("recipientInput").focus();
      else $("recipientChoices").querySelector("button")?.focus();
      return;
    }
    const feelings = [...document.querySelectorAll('#feelingChoices [aria-pressed="true"]')].map((b) => b.dataset.feeling);
    if (!feelings.length) {
      setStatus($("storyStatus"), "請至少選擇一種今天的心情", true);
      return;
    }
    savingStory = true;
    $("btnStoryNext").disabled = true;
    $("btnStoryAuto").disabled = true;
    try {
      const body = {
        recipient,
        feelings,
        nickname: $("nickname").value.trim(),
        keywords,
        memory: $("memory").value.trim(),
        route_id: selectedRoute && selectedRoute.id,
      };
      const data = await api(`/api/journey/${journey.id}/story`, {
        method: "POST",
        body: JSON.stringify(body),
      });
      journey = data.meta;
      persistJourney();
      setStatus($("storyStatus"), "");
      renderMoods();
      show("mood");
    } catch (e) {
      setStatus($("storyStatus"), e.message, true);
    } finally {
      savingStory = false;
      $("btnStoryNext").disabled = false;
      $("btnStoryAuto").disabled = false;
    }
  }

  document.querySelectorAll("#recipientChoices [data-recipient]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const value = btn.dataset.recipient;
      customRecipient = value === "其他";
      $("recipientInput").value = customRecipient ? "" : value;
      hydrateRecipients();
      if (customRecipient) $("recipientInput").focus();
      setStatus($("storyStatus"), "");
    });
  });

  document.querySelectorAll("#feelingChoices [data-feeling]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const selected = btn.getAttribute("aria-pressed") !== "true";
      btn.classList.toggle("selected", selected);
      btn.setAttribute("aria-pressed", String(selected));
      setStatus($("storyStatus"), "");
    });
  });

  function renderMoods() {
    const list = $("moodList");
    list.innerHTML = "";
    selectedMood = (destination?.moodStyles || []).find((m) => m.id === journey?.mood_id) || null;
    $("btnMoodNext").disabled = !selectedMood;
    $("moodLead").textContent = "選一種喜歡的音樂風格，AI 會為你寫下專屬歌詞。";
    $("btnMoodNext").textContent = "AI 創作歌詞";
    (destination?.moodStyles || []).forEach((m) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "choice";
      if (selectedMood?.id === m.id) btn.classList.add("selected");
      btn.setAttribute("aria-pressed", String(selectedMood?.id === m.id));
      const moodIcon =
        m.id === "romance" ? "heart" : m.id === "surprise" ? "spark" : "music";
      btn.innerHTML = `${iconSvg(moodIcon)}<strong>${m.label}</strong><span>${m.blurb || ""}</span>`;
      btn.addEventListener("click", () => {
        list.querySelectorAll(".choice").forEach((c) => {
          c.classList.remove("selected");
          c.setAttribute("aria-pressed", "false");
        });
        btn.classList.add("selected");
        btn.setAttribute("aria-pressed", "true");
        selectedMood = m;
        $("btnMoodNext").disabled = false;
        setStatus($("moodStatus"), `已選「${m.label}」`);
      });
      list.appendChild(btn);
    });
    setStatus($("moodStatus"), "");
  }

  function setComposeBusy(busy) {
    composeBusy = !!busy;
    document.body.classList.toggle("compose-busy", !!busy);
    if ($("btnMoodNext")) $("btnMoodNext").disabled = busy || !selectedMood;
    if ($("btnRegenLyrics")) $("btnRegenLyrics").disabled = !!busy;
    if ($("btnRemakePreview")) $("btnRemakePreview").disabled = !!busy;
    if ($("btnToVoice")) $("btnToVoice").disabled = !!busy || !hasCompleteLyrics();
    if ($("btnRetryLyrics")) $("btnRetryLyrics").disabled = !!busy;
    if ($("btnComposeBack")) $("btnComposeBack").disabled = !!busy;
  }

  async function runCompose() {
    if (composeBusy) return;
    if (!selectedMood) {
      setStatus($("moodStatus"), "請先選擇音樂風格", true);
      return;
    }
    // Returning to the same style keeps lyrics the visitor has already received.
    if (hasCompleteLyrics() && journey.mood_id === selectedMood.id && journey.status !== "error") {
      showComposeFromMeta();
      return;
    }
    const id = journey.id;
    show("compose");
    $("composeResult").style.display = "none";
    $("composeSoundDetails").hidden = true;
    $("composeRetryActions").hidden = true;
    composeHeading("📝 AI 正在為你寫歌詞…", "你收集的聲音、想送給的人，還有今天的回憶，正在變成一首歌。");
    setComposeBusy(true);
    const ul = $("composeProgress");
    ul.style.display = "";
    ul.innerHTML = ["整理旅行聲音", "分析旅行聲音", "寫成歌詞"]
      .map((t) => `<li>${t}</li>`).join("");
    ul.querySelector("li")?.classList.add("active");
    setStatus($("composeStatus"), "正在寫歌詞，請稍候…（大約半分鐘）");

    let stepIdx = 0;
    const tick = setInterval(() => {
      const items = ul.querySelectorAll("li");
      if (stepIdx < items.length) {
        items.forEach((li, i) => {
          li.classList.toggle("done", i < stepIdx);
          li.classList.toggle("active", i === stepIdx);
        });
        stepIdx += 1;
      }
    }, 1400);

    try {
      await api(`/api/journey/${id}/mood`, {
        method: "POST",
        body: JSON.stringify({ mood_id: selectedMood.id }),
      });
      const data = await api(`/api/journey/${id}/compose`, { method: "POST", body: "{}" });
      const meta = data.meta || data;
      if (journey?.id !== id) return;
      journey = meta;
      persistJourney();
      if (meta.status !== "preview" || !hasCompleteLyrics(meta)) {
        throw new Error(meta.error || "尚未取得完整歌詞，請重試。");
      }
      setComposeBusy(false);
      showComposeFromMeta();
    } catch (e) {
      if (journey?.id === id) {
        // A lost connection may occur after the server has saved the lyrics.
        try {
          const meta = await api(`/api/journey/${id}`);
          if (journey?.id !== id) return;
          journey = meta;
          if (meta.status === "composing") {
            setComposeBusy(false);
            showComposeFromMeta();
            return;
          }
        } catch (_) {}
        showLyricsError(e.message, "compose");
      }
    } finally {
      clearInterval(tick);
      if (journey?.id !== id || journey?.status !== "composing") setComposeBusy(false);
    }
  }

  async function regenerateLyrics() {
    if (composeBusy || !journey?.id) return;
    const id = journey.id;
    const previous = journey.lyrics;
    setComposeBusy(true);
    $("composeRetryActions").hidden = true;
    $("composeResult").style.display = "none";
    composeHeading("📝 AI 正在為你寫另一份歌詞…", "請稍候，新的完整歌詞會顯示在這裡。");
    setStatus($("composeStatus"), "正在換一份歌詞…");
    try {
      const data = await api(`/api/journey/${id}/lyrics/regenerate`, { method: "POST", body: "{}" });
      const meta = await api(`/api/journey/${id}`);
      if (journey?.id !== id) return;
      journey = meta;
      persistJourney();
      if (!data.lyrics || !hasCompleteLyrics(meta)) {
        throw new Error("尚未取得完整歌詞，請重試。");
      }
      setComposeBusy(false);
      showComposeFromMeta();
    } catch (e) {
      if (journey?.id !== id) return;
      try {
        const meta = await api(`/api/journey/${id}`);
        if (journey?.id !== id) return;
        journey = meta;
      } catch (_) {}
      setComposeBusy(false);
      if (hasCompleteLyrics() && previous) {
        showComposeFromMeta();
        showLyricsError(`${e.message} 你仍可閱讀上一份歌詞，或重新嘗試。`, "regenerate", true);
      } else {
        showLyricsError(e.message, journey.notes ? "regenerate" : "compose");
      }
    } finally {
      if (journey?.id !== id || journey?.status !== "composing") setComposeBusy(false);
    }
  }

  function setupVoiceLines(lyrics) {
    const verse = (lyrics.verse || "").split(/\n+/).map((s) => s.trim()).filter(Boolean);
    const chorus = (lyrics.chorus || "").split(/\n+/).map((s) => s.trim()).filter(Boolean);
    const lines = [
      ...verse.slice(0, 4).map((text, index) => ({ section: "verse", index, text })),
      ...chorus.slice(0, 4).map((text, index) => ({ section: "chorus", index, text })),
    ].slice(0, 6);
    const box = $("voiceLines");
    if (!box) return;
    box.innerHTML = "";
    lines.forEach((line) => {
      const div = document.createElement("div");
      div.className = "voice-line";
      div.dataset.section = line.section;
      div.dataset.index = String(line.index);
      div.innerHTML = `
        <div class="voice-text">「${line.text}」</div>
        <div class="voice-actions">
          <button class="primary voice-rec" type="button">🎙️ 按住說話／點擊錄音</button>
          <button class="secondary voice-play" type="button" hidden>▶ 聽看看</button>
          <button class="secondary voice-redo" type="button" hidden>重錄</button>
        </div>
        <audio class="voice-preview" controls preload="metadata"></audio>
        <span class="status"></span>`;
      const btn = div.querySelector(".voice-rec");
      const playBtn = div.querySelector(".voice-play");
      const redoBtn = div.querySelector(".voice-redo");
      const audioEl = div.querySelector(".voice-preview");
      let rec = null;
      let localChunks = [];
      let localRecording = false;
      let objectUrl = null;

      function setPreviewUrl(url, { show = true } = {}) {
        if (objectUrl) {
          try { URL.revokeObjectURL(objectUrl); } catch (_) { /* ignore */ }
          objectUrl = null;
        }
        if (!url) {
          audioEl.removeAttribute("src");
          audioEl.classList.remove("is-visible");
          playBtn.hidden = true;
          redoBtn.hidden = true;
          return;
        }
        if (url.startsWith("blob:")) objectUrl = url;
        audioEl.src = url;
        audioEl.classList.toggle("is-visible", show);
        playBtn.hidden = false;
        redoBtn.hidden = false;
      }

      function markDone(count) {
        div.classList.add("done");
        btn.textContent = "✓ 已錄好";
        btn.hidden = true;
        playBtn.hidden = false;
        redoBtn.hidden = false;
        const status = div.querySelector(".status");
        status.textContent = count != null ? `已錄 ${count} 句` : "可聽看看，不滿意就重錄";
        refreshVoiceFinalizeEnabled(count);
      }

      function startFreshRecord() {
        try { audioEl.pause(); } catch (_) { /* ignore */ }
        setPreviewUrl(null);
        div.classList.remove("done");
        btn.hidden = false;
        btn.textContent = "🎙️ 按住說話／點擊錄音";
        div.querySelector(".status").textContent = "準備重新錄音…";
        if ($("btnFinalizeVoice")) $("btnFinalizeVoice").disabled = true;
      }

      playBtn.addEventListener("click", async () => {
        try {
          if (!audioEl.src) return;
          audioEl.classList.add("is-visible");
          await audioEl.play();
        } catch (err) {
          div.querySelector(".status").textContent = err.message || "無法播放";
        }
      });

      redoBtn.addEventListener("click", () => {
        startFreshRecord();
        btn.click();
      });

      btn.addEventListener("click", async () => {
        const status = div.querySelector(".status");
        try {
          if (!localRecording) {
            const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
            localChunks = [];
            const mime = pickRecorderMime();
            rec = mime
              ? new MediaRecorder(stream, { mimeType: mime })
              : new MediaRecorder(stream);
            rec.ondataavailable = (e) => { if (e.data && e.data.size) localChunks.push(e.data); };
            rec.onstop = async () => {
              stream.getTracks().forEach((t) => t.stop());
              localRecording = false;
              btn.textContent = "上傳中…";
              try {
                if (!localChunks.length) throw new Error("沒有錄到聲音");
                const blob = new Blob(localChunks, { type: localChunks[0]?.type || mime || "audio/webm" });
                const wav = await blobToWav(blob);
                setPreviewUrl(URL.createObjectURL(wav), { show: true });
                const fd = new FormData();
                fd.append("file", wav, "line.wav");
                fd.append("section", line.section);
                fd.append("index", String(line.index));
                fd.append("text", line.text);
                const data = await api(`/api/journey/${journey.id}/voice-lines`, {
                  method: "POST",
                  body: fd,
                  headers: authHeaders(),
                });
                markDone(data.count);
                setStatus($("resultVoiceStatus"), data.count >= 2
                  ? "已經記住你的聲音了。可以聽看看，確認後再製作。"
                  : "再錄一兩句會更好聽");
              } catch (err) {
                status.textContent = err.message;
                btn.hidden = false;
                btn.textContent = "🎙️ 再試一次";
              }
            };
            rec.start(200);
            localRecording = true;
            btn.hidden = false;
            btn.textContent = "⏹ 停止";
            status.textContent = "錄音中…再按一次停止";
          } else if (rec && rec.state !== "inactive") {
            try { rec.requestData(); } catch (_) { /* ignore */ }
            rec.stop();
          }
        } catch (err) {
          status.textContent = err.message;
        }
      });

      box.appendChild(div);
    });

    hydrateVoiceLines();
  }

  function refreshVoiceFinalizeEnabled(count) {
    const done = count != null
      ? count
      : document.querySelectorAll("#voiceLines .voice-line.done").length;
    if ($("btnFinalizeVoice")) {
      $("btnFinalizeVoice").disabled = done < 2 || document.body.classList.contains("finalize-busy");
    }
  }

  async function hydrateVoiceLines() {
    if (!journey?.id) return;
    try {
      const data = await api(`/api/journey/${journey.id}/voice-lines`);
      const byKey = new Map(
        (data.lines || []).map((l) => [`${l.section}:${l.index}`, l])
      );
      document.querySelectorAll("#voiceLines .voice-line").forEach(async (div) => {
        const key = `${div.dataset.section}:${div.dataset.index}`;
        const saved = byKey.get(key);
        if (!saved) return;
        div.classList.add("done");
        const btn = div.querySelector(".voice-rec");
        const playBtn = div.querySelector(".voice-play");
        const redoBtn = div.querySelector(".voice-redo");
        const audioEl = div.querySelector(".voice-preview");
        const status = div.querySelector(".status");
        if (btn) { btn.hidden = true; btn.textContent = "✓ 已錄好"; }
        if (playBtn) playBtn.hidden = false;
        if (redoBtn) redoBtn.hidden = false;
        if (status) status.textContent = "可聽看看，不滿意就重錄";
        if (audioEl && saved.filename) {
          try {
            const url = await fetchVoiceLineUrl(saved.filename);
            audioEl.src = url;
            audioEl.classList.add("is-visible");
          } catch (_) { /* 仍可重錄 */ }
        }
      });
      refreshVoiceFinalizeEnabled(data.count);
      if (data.count >= 2) {
        setStatus($("resultVoiceStatus"), "已經記住你的聲音了。可以聽看看，確認後再製作。");
      }
    } catch (_) { /* ignore */ }
  }

  async function fetchVoiceLineUrl(filename) {
    const res = await fetch(`/api/journey/${journey.id}/voice-lines/${encodeURIComponent(filename)}?t=${Date.now()}`, {
      headers: authHeaders(),
    });
    if (!res.ok) throw new Error("無法載入錄音");
    const blob = await res.blob();
    return URL.createObjectURL(blob);
  }

  const RESULT_READY_TEXT =
    "這是你的 AI 唱歌版，可以下載或分享。不喜歡的話，按「再做一趟」重新收音、重新寫一首。";

  const AI_FINALIZE_STEPS = [
    "排隊中",
    "準備製作",
    "連線 AI 唱歌引擎",
    "AI 正在作曲唱歌",
    "下載成品",
    "輸出成品",
    "完成",
  ];
  const VOICE_FINALIZE_STEPS = [
    "準備製作",
    "編排伴奏",
    "AI 底稿代唱",
    "套用你的聲音",
    "混音處理",
    "輸出成品",
    "完成",
  ];

  const STEP_PCT = {
    "排隊中": 4,
    "準備製作": 8,
    "連線 AI 唱歌引擎": 20,
    "AI 正在作曲唱歌": 55,
    "下載成品": 85,
    "編排伴奏": 25,
    "套用演奏風格": 55,
    "AI 底稿代唱": 40,
    "套用你的聲音": 60,
    "混音處理": 80,
    "輸出成品": 90,
    "完成": 100,
  };

  /** AI 約三分鐘完整歌；本機 XL turbo 實測約 3–5 分鐘。 */
  const FINALIZE_BASELINE_SEC = {
    ai: 240,
    voice: 90,
  };

  function formatClock(totalSec) {
    const s = Math.max(0, Math.floor(totalSec || 0));
    const m = Math.floor(s / 60);
    const r = String(s % 60).padStart(2, "0");
    return `${m}:${r}`;
  }

  function formatRemainHint(sec) {
    const s = Math.max(0, Math.round(sec || 0));
    if (s < 15) return "即將完成";
    if (s < 60) return `預估還需約 ${s} 秒`;
    const m = Math.floor(s / 60);
    const r = s % 60;
    if (r < 15) return `預估還需約 ${m} 分鐘`;
    return `預估還需約 ${m} 分 ${r} 秒`;
  }

  function nextStepPct(steps, label, pct) {
    const idx = Math.max(0, steps.findIndex((s) => s === label));
    for (let i = idx + 1; i < steps.length; i += 1) {
      const p = STEP_PCT[steps[i]];
      if (p != null && p > pct) return p;
    }
    return 99;
  }

  async function loadSingerCatalog() {
    if (singerCatalog.length) return singerCatalog;
    const data = await api("/api/singers");
    singerCatalog = data.singers || [];
    return singerCatalog;
  }

  function setVoiceStage(generating) {
    $("voiceStep").textContent = generating ? "第八步" : "第七步";
    $("voiceHeading").textContent = generating ? "🎶 生成完整歌曲" : "🎤 選擇歌手";
    $("screen-voice").classList.toggle("is-generating", !!generating);
    const ly = journey?.confirmed_lyrics || journey?.lyrics;
    $("confirmedSong").textContent = ly?.title ? `《${ly.title}》 · 將使用你確認的歌詞演唱` : "";
  }

  async function renderSingers() {
    setVoiceStage(false);
    await loadSingerCatalog();
    selectedSinger = singerCatalog.find((s) => s.id === journey?.ai_singer_id) || null;
    if (selectedSinger) selectedGender = selectedSinger.gender;
    document.querySelectorAll(".gender-choice").forEach((btn) => {
      btn.classList.toggle("selected", btn.dataset.gender === selectedGender);
    });
    const list = $("singerList");
    if (!list) return;
    list.innerHTML = "";
    const items = singerCatalog.filter((s) => s.gender === selectedGender);
    items.forEach((s) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "choice";
      if (selectedSinger && selectedSinger.id === s.id) btn.classList.add("selected");
      btn.innerHTML = `<strong>${s.label}</strong><span>${s.blurb || ""}</span>`;
      btn.addEventListener("click", () => {
        list.querySelectorAll(".choice").forEach((c) => c.classList.remove("selected"));
        btn.classList.add("selected");
        selectedSinger = s;
        $("btnFinalize").disabled = false;
        setStatus($("voiceStatus"), `已選「${s.label}」`);
      });
      list.appendChild(btn);
    });
    $("btnFinalize").disabled = !selectedSinger || document.body.classList.contains("finalize-busy");
    if (!selectedSinger) setStatus($("voiceStatus"), "先選明亮系或沉穩系，再挑一位 AI 歌手。");
    refreshQueueHint();
  }

  async function refreshQueueHint() {
    const hint = $("queueHint");
    if (!hint) return;
    if (document.body.classList.contains("finalize-busy")) {
      hint.hidden = true;
      return;
    }
    try {
      const q = await api("/api/music-queue");
      const ahead = q.shared_total != null ? q.shared_total : (q.running || 0) + (q.waiting || 0);
      const eta = q.shared_eta_new_sec != null ? q.shared_eta_new_sec : (q.eta_new_sec || 0);
      const mins = Math.max(1, Math.round(eta / 60));
      hint.textContent = ahead > 0
        ? `目前有 ${ahead} 首歌在製作或排隊，現在按下大約 ${mins} 分鐘後完成。`
        : `現在不用排隊，按下大約 ${mins} 分鐘後完成。`;
      hint.hidden = false;
    } catch (_) {
      hint.hidden = true;
    }
  }

  setInterval(() => {
    const voice = $("screen-voice");
    if (voice && voice.classList.contains("active")) refreshQueueHint();
  }, 20000);

  function syncVoiceVersionUi() {
    const block = $("voiceVersionBlock");
    const upgrade = $("voiceprintUpgrade");
    const hasVoice = !!(journey?.final_voice_file);
    if (block) block.hidden = !hasVoice;
    if (hasVoice && journey?.id) {
      const title = journey.title || (journey.lyrics || {}).title || "旅行之歌";
      const url = `/api/journey/${journey.id}/audio/final-voice?t=${Date.now()}`;
      if ($("finalVoiceAudio")) $("finalVoiceAudio").src = url;
      if ($("btnDownloadVoice")) {
        $("btnDownloadVoice").href = url;
        $("btnDownloadVoice").download = `${title}-我的聲音.mp3`;
      }
      if (upgrade) upgrade.hidden = true;
    } else if (upgrade) {
      upgrade.hidden = journey?.status === "choosing" && !journey?.final_choice;
    }
  }

  function setupResultVoiceprintUi() {
    const consented = !!(journey?.voiceprint_consent?.accepted || journey?.voiceprint_consent === true);
    const hasVoice = !!(journey?.final_voice_file);
    if (hasVoice) return;
    if ($("consentBox")) $("consentBox").hidden = consented;
    if ($("voiceRecPanel")) $("voiceRecPanel").hidden = !consented;
    if (consented) {
      setupVoiceLines(journey.lyrics || {});
    }
    if ($("consentCheck")) {
      $("consentCheck").checked = false;
      if ($("btnConsentStart")) $("btnConsentStart").disabled = true;
    }
  }

  let wakeLock = null;
  async function holdScreenAwake(on) {
    try {
      if (on && !wakeLock && navigator.wakeLock) {
        wakeLock = await navigator.wakeLock.request("screen");
        wakeLock.addEventListener("release", () => { wakeLock = null; });
      } else if (!on && wakeLock) {
        await wakeLock.release();
        wakeLock = null;
      }
    } catch (_) { /* 不支援或被拒絕時照常製作 */ }
  }
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible" && document.body.classList.contains("finalize-busy")) {
      holdScreenAwake(true);
    }
  });

  function setFinalizeBusy(busy, { panelId = "finalizeProgress", enableBtn = null } = {}) {
    document.body.classList.toggle("finalize-busy", !!busy);
    holdScreenAwake(!!busy);
    if ($("queueHint")) $("queueHint").hidden = true;
    const panel = $(panelId);
    if (panel) {
      panel.hidden = !busy;
      if (busy) {
        try { panel.scrollIntoView({ behavior: "smooth", block: "center" }); } catch (_) { /* ignore */ }
      }
    }
    if (enableBtn === "ai" && $("btnFinalize")) {
      $("btnFinalize").disabled = busy || !selectedSinger;
    }
    if (enableBtn === "voice" && $("btnFinalizeVoice")) {
      refreshVoiceFinalizeEnabled();
      if (busy) $("btnFinalizeVoice").disabled = true;
    }
  }

  function renderProgress(panelPrefix, steps, pct, label) {
    const safePct = Math.max(0, Math.min(100, Math.round(pct || 0)));
    const pctEl = $(panelPrefix === "voice" ? "voiceFinalizePct" : "finalizePct");
    const barEl = $(panelPrefix === "voice" ? "voiceFinalizePctBar" : "finalizePctBar");
    const labelEl = $(panelPrefix === "voice" ? "voiceFinalizePctLabel" : "finalizePctLabel");
    const ul = $(panelPrefix === "voice" ? "voiceFinalizeSteps" : "finalizeSteps");
    if (pctEl) pctEl.textContent = `${safePct}%`;
    if (barEl) barEl.style.width = `${safePct}%`;
    if (labelEl) labelEl.textContent = label || "製作中";
    if (!ul) return;
    let activeIdx = steps.findIndex((s) => s === label);
    if (activeIdx < 0) {
      activeIdx = 0;
      steps.forEach((t, i) => {
        const p = STEP_PCT[t];
        if (p != null && p <= safePct) activeIdx = i;
      });
    }
    ul.innerHTML = steps.map((t, i) => {
      const cls = i < activeIdx ? "done" : (i === activeIdx ? "active" : "");
      return `<li class="${cls}">${t}</li>`;
    }).join("");
  }

  function updateFinalizeClock(panelPrefix, startedAt, pct, kind, serverEta = null) {
    const elapsedEl = $(panelPrefix === "voice" ? "voiceFinalizeElapsed" : "finalizeElapsed");
    const etaEl = $(panelPrefix === "voice" ? "voiceFinalizeEta" : "finalizeEta");
    const elapsed = Math.max(0, (Date.now() - startedAt) / 1000);
    if (elapsedEl) elapsedEl.textContent = `已過 ${formatClock(elapsed)}`;
    if (!etaEl) return;
    if (serverEta && serverEta.sec != null) {
      const left = serverEta.sec - (Date.now() - serverEta.at) / 1000;
      etaEl.textContent = formatRemainHint(Math.max(10, left));
      return;
    }
    const safePct = Math.max(0, Math.min(99, Number(pct) || 0));
    const baseline = FINALIZE_BASELINE_SEC[kind] || FINALIZE_BASELINE_SEC.ai;
    let remain;
    if (safePct < 8) {
      remain = baseline;
    } else {
      const byRate = elapsed * ((100 - safePct) / Math.max(safePct, 1));
      const byBaseline = Math.max(0, baseline - elapsed);
      const w = Math.min(1, safePct / 55);
      remain = byRate * w + byBaseline * (1 - w);
    }
    if (safePct >= 97) remain = Math.min(remain, 12);
    etaEl.textContent = formatRemainHint(remain);
  }

  async function runProgressJob({
    steps,
    panelPrefix,
    panelId,
    enableBtn,
    request,
    onDone,
    statusEl,
    kind = "ai",
  }) {
    setFinalizeBusy(true, { panelId, enableBtn });
    const startedAt = Date.now();
    let stopPoll = false;
    let lastPct = STEP_PCT[steps[0]] || 8;
    let lastLabel = steps[0];
    let serverPct = lastPct;
    let lastServerAt = startedAt;
    let serverEta = null;

    renderProgress(panelPrefix, steps, lastPct, lastLabel);
    updateFinalizeClock(panelPrefix, startedAt, lastPct, kind);
    setStatus(
      statusEl,
      kind === "ai"
        ? "已送出！約三分鐘的 AI 唱歌版會依序製作，可以先把手機放著。"
        : "正在製作你的聲音版，請稍候…"
    );

    function applyQueue(q) {
      if (kind !== "ai") return;
      const line = $("finalizeQueue");
      const cancelBtn = $("btnCancelQueue");
      const waiting = !!(q && q.state === "waiting");
      if (line) {
        line.hidden = !waiting;
        if (waiting) {
          line.textContent = q.ahead > 0
            ? `排隊中：你是第 ${q.position} 位，前面還有 ${q.ahead} 首在製作或排隊`
            : "排隊中：馬上輪到你";
        }
      }
      if (cancelBtn) cancelBtn.hidden = !waiting;
      if (q && q.eta_done_sec != null) serverEta = { sec: q.eta_done_sec, at: Date.now() };
    }

    function applyServerProgress(fp) {
      if (!fp || fp.pct == null) return;
      const label = fp.label || lastLabel;
      const mapped = STEP_PCT[label] != null ? STEP_PCT[label] : Number(fp.pct);
      const next = Math.max(serverPct, Math.min(99, Math.round(mapped)));
      if (next === serverPct && label === lastLabel) return;
      serverPct = next;
      lastPct = Math.max(lastPct, next);
      lastLabel = label;
      lastServerAt = Date.now();
      renderProgress(panelPrefix, steps, lastPct, label);
      updateFinalizeClock(panelPrefix, startedAt, lastPct, kind, serverEta);
    }

    const poll = (async () => {
      while (!stopPoll) {
        try {
          const meta = await api(`/api/journey/${journey.id}`);
          if (stopPoll) break;
          if (meta.status === "finalizing") {
            applyQueue(meta.queue);
            applyServerProgress(meta.finalize_progress || {});
          }
        } catch (_) { /* ignore */ }
        if (stopPoll) break;

        // 伺服器步驟停住時緩慢往下一步逼近，避免進度像卡住
        const stalledMs = Date.now() - lastServerAt;
        if (stalledMs > 1800 && lastPct < 96) {
          const ceiling = Math.min(96, nextStepPct(steps, lastLabel, lastPct) - 1);
          if (lastPct < ceiling) {
            lastPct = Math.min(ceiling, lastPct + 0.35);
            renderProgress(panelPrefix, steps, lastPct, lastLabel);
          }
        }
        updateFinalizeClock(panelPrefix, startedAt, lastPct, kind, serverEta);
        await new Promise((r) => setTimeout(r, 450));
      }
    })();

    let cancelled = false;
    try {
      const started = await request();
      applyQueue(started && started.queue);
      // 非同步 finalize：accepted 後改輪詢旅程狀態，避免長連線 Bad Gateway
      let data = started;
      if (started && started.accepted && started.status === "finalizing") {
        const deadline = Date.now() + 120 * 60 * 1000;
        const pollId = journey.id;
        let transientErrors = 0;
        while (Date.now() < deadline) {
          await new Promise((r) => setTimeout(r, 800));
          let meta;
          try {
            meta = await api(`/api/journey/${pollId}`);
            transientErrors = 0;
          } catch (e) {
            const msg = String(e && e.message ? e.message : e);
            transientErrors += 1;
            if (transientErrors <= 20 && /failed to fetch|load failed|network|bad gateway|502|503|504|gateway|timeout/i.test(msg)) {
              setStatus(statusEl, "網路暫時中斷，歌曲仍在背景製作，正在重新連線…");
              await new Promise((r) => setTimeout(r, 2000));
              continue;
            }
            throw e;
          }
          if (meta.status === "finalizing") {
            applyQueue(meta.queue);
            applyServerProgress(meta.finalize_progress || {});
            continue;
          }
          if (meta.status === "error") {
            throw new Error(meta.error || "製作失敗，請稍後再試");
          }
          if (!["done", "finalized", "choosing"].includes(meta.status)) {
            cancelled = true;
            break;
          }
          if (meta.status === "done" || meta.status === "finalized" || meta.status === "choosing") {
            data = {
              ok: true,
              status: meta.status,
              slug: meta.slug,
              share_path: meta.share_public ? `/s/${meta.slug}` : `/s/${meta.slug}`,
              lyrics: meta.lyrics,
              ai_singer_id: meta.ai_singer_id,
              ai_singer_label: meta.ai_singer_label,
              final_url: meta.final_file ? `/api/journey/${journey.id}/audio/final` : null,
              final_voice_url: meta.final_voice_file
                ? `/api/journey/${journey.id}/audio/final-voice`
                : null,
              final_candidates: meta.final_candidates || [],
              final_choice: meta.final_choice || null,
            };
            break;
          }
        }
        if (cancelled) {
          stopPoll = true;
          setStatus(statusEl, "已取消排隊。想做的時候再按一次「製作 AI 唱歌版」。");
          return;
        }
        if (!(data && (data.status === "done" || data.status === "finalized" || data.status === "choosing"))) {
          throw new Error("製作逾時，請稍後再試");
        }
      }
      stopPoll = true;
      lastPct = 100;
      renderProgress(panelPrefix, steps, 100, "完成");
      updateFinalizeClock(panelPrefix, startedAt, 100, kind);
      const etaEl = $(panelPrefix === "voice" ? "voiceFinalizeEta" : "finalizeEta");
      if (etaEl) etaEl.textContent = "完成！";
      await onDone(data);
    } catch (e) {
      stopPoll = true;
      const msg = String(e && e.message ? e.message : e);
      const friendly =
        /bad gateway|502|gateway|timeout|failed to fetch/i.test(msg)
          ? "製作服務暫時繁忙，請稍後再試"
          : msg;
      setStatus(statusEl, friendly, true);
    } finally {
      stopPoll = true;
      applyQueue(null);
      setFinalizeBusy(false, { panelId, enableBtn });
    }
  }

  async function cancelQueue() {
    const btn = $("btnCancelQueue");
    if (btn) btn.disabled = true;
    try {
      await api(`/api/journey/${journey.id}/finalize/cancel`, { method: "POST", body: "{}" });
    } catch (e) {
      setStatus($("voiceStatus"), e.message || "取消失敗", true);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function finalize() {
    if (document.body.classList.contains("finalize-busy")) return;
    if (!isConfirmed()) {
      showComposeFromMeta();
      return;
    }
    if (!selectedSinger) {
      setStatus($("voiceStatus"), "請先選擇 AI 歌手", true);
      return;
    }
    await runAiFinalizeJob(async () => {
      await api(`/api/journey/${journey.id}/singer`, {
        method: "POST",
        body: JSON.stringify({ singer_id: selectedSinger.id }),
      });
      return api(`/api/journey/${journey.id}/finalize`, { method: "POST", body: "{}" });
    });
    if (!journey?.final_file) {
      try {
        journey = await api(`/api/journey/${journey.id}`);
      } catch (_) {}
      setVoiceStage(false);
    }
  }

  /** 重新打開網頁時，伺服器還在做：只接回進度，不重送製作。 */
  async function resumeFinalizeWait() {
    await renderSingers();
    show("voice");
    await runAiFinalizeJob(async () => ({ accepted: true, status: "finalizing" }));
  }

  function runAiFinalizeJob(request) {
    setVoiceStage(true);
    return runProgressJob({
      steps: AI_FINALIZE_STEPS,
      panelPrefix: "ai",
      panelId: "finalizeProgress",
      enableBtn: "ai",
      kind: "ai",
      statusEl: $("voiceStatus"),
      request,
      onDone: async (data) => {
        journey = {
          ...(journey || {}),
          status: data.status || "done",
          final_file: "final.mp3",
          slug: data.slug,
          share_path: data.share_path,
          ai_singer_id: data.ai_singer_id || selectedSinger?.id,
          ai_singer_label: data.ai_singer_label || selectedSinger?.label,
          lyrics: data.lyrics || journey.lyrics,
          title: journey.title || (data.lyrics && data.lyrics.title),
          final_candidates: data.final_candidates || [],
          final_choice: data.final_choice || null,
        };
        persistJourney();
        showResultFromMeta();
        if (data.final_url) {
          $("finalAudio").src = data.final_url + "?t=" + Date.now();
          $("btnDownload").href = data.final_url;
        }
      },
    });
  }

  async function finalizeVoice() {
    await runProgressJob({
      steps: VOICE_FINALIZE_STEPS,
      panelPrefix: "voice",
      panelId: "voiceFinalizeProgress",
      enableBtn: "voice",
      kind: "voice",
      statusEl: $("resultVoiceStatus"),
      request: () => api(`/api/journey/${journey.id}/finalize-voice`, { method: "POST", body: "{}" }),
      onDone: async (data) => {
        journey = {
          ...(journey || {}),
          status: "done",
          final_voice_file: "final-voice.mp3",
          slug: data.slug,
          share_path: data.share_path,
        };
        persistJourney();
        syncVoiceVersionUi();
        if (data.final_voice_url && $("finalVoiceAudio")) {
          $("finalVoiceAudio").src = data.final_voice_url + "?t=" + Date.now();
        }
        setStatus($("resultVoiceStatus"), "我的聲音版完成！現在你有兩首作品了。");
        setStatus($("resultStatus"), "你現在有 AI 版與自己的聲音版，兩首都可下載。");
      },
    });
  }

  async function acceptVoiceConsent() {
    try {
      const data = await api(`/api/journey/${journey.id}/voiceprint/consent`, {
        method: "POST",
        body: JSON.stringify({ accepted: true }),
      });
      journey.voiceprint_consent = data.voiceprint_consent || { accepted: true };
      journey.status = "voicing";
      if ($("consentBox")) $("consentBox").hidden = true;
      if ($("voiceRecPanel")) $("voiceRecPanel").hidden = false;
      setupVoiceLines(journey.lyrics || {});
      setStatus($("resultVoiceStatus"), "請錄至少兩句，再製作我的聲音版。");
    } catch (e) {
      setStatus($("resultStatus"), e.message, true);
    }
  }

  // events
  document.querySelectorAll("[data-back]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const target = btn.dataset.back;
      if (composeBusy || document.body.classList.contains("finalize-busy")) return;
      if (target === "collect") {
        await openSoundStage("environment");
      } else if (target === "mood") {
        renderMoods();
        show("mood");
      } else if (target === "story") {
        hydrateStoryFields();
        show("story");
      } else if (target === "compose") {
        showComposeFromMeta();
      } else {
        show(target);
      }
    });
  });

  // Only the authenticated, isolated review page opts in via its HTML.
  if (document.documentElement.dataset.reviewImport === "1") {
    const picker = document.createElement("input");
    picker.type = "file";
    picker.accept = ".wav,.mp3,audio/wav,audio/mpeg";
    picker.setAttribute("aria-label", "驗收匯入錄音 WAV 或 MP3");
    $("recBtn").insertAdjacentElement("afterend", picker);
    let pending = null;
    function targetKey() {
      return JSON.stringify([journey?.id, activeSlot, activeRole]);
    }
    picker.addEventListener("change", async () => {
      const file = picker.files[0];
      picker.value = "";
      if (!file) return;
      const key = targetKey();
      const status = $("collectStatus");
      if (recording || recStream || !activeSlot || !journey?.id) {
        setStatus(status, "請先停止錄音並選好任務", true);
        return;
      }
      if (!/\.(wav|mp3)$/i.test(file.name) || !file.size || file.size > 12 * 1024 * 1024) {
        setStatus(status, "請選擇 12 MB 以內的 WAV 或 MP3", true);
        return;
      }
      picker.disabled = true;
      let context;
      try {
        context = new (window.AudioContext || window.webkitAudioContext)();
        const decoded = await context.decodeAudioData(await file.arrayBuffer());
        if (!(decoded.duration > 0 && decoded.duration <= 30)) throw Error("錄音限 30 秒內");
        if (key !== targetKey() || recording || recStream) throw Error("任務已變更，請重新選檔");
        stopCollectPlayback();
        lastBlob = /\.wav$/i.test(file.name)
          ? file.slice(0, file.size, "audio/wav")
          : floatToWavBlob(decoded.numberOfChannels > 1 ? averageChannels(decoded) : decoded.getChannelData(0), decoded.sampleRate);
        pending = { key, blob: lastBlob };
        const preview = $("collectPreview");
        if (preview.src.startsWith("blob:")) URL.revokeObjectURL(preview.src);
        preview.src = URL.createObjectURL(lastBlob);
        preview.style.display = "block";
        for (const id of ["btnPlayLast", "btnRedo", "btnKeep"]) $(id).disabled = false;
        setStatus(status, "已匯入 " + file.name + "，請試聽後按「就用這個」");
      } catch (err) {
        setStatus(status, err.message || "無法解碼錄音", true);
      } finally {
        picker.disabled = false;
        if (context) await context.close().catch(() => {});
      }
    });
    $("btnKeep").addEventListener("click", event => {
      if (pending && pending.blob === lastBlob && pending.key !== targetKey()) {
        event.stopImmediatePropagation();
        setStatus($("collectStatus"), "任務或角色已變更，請重新選檔", true);
      }
    }, true);
  }

  $("recBtn").addEventListener("click", () => {
    startRecording().catch((e) => setStatus($("collectStatus"), e.message || "錄音失敗", true));
  });
  $("btnRoleMelody")?.addEventListener("click", async () => {
    await leaveCollectTrack();
    setActiveRole("melody");
  });
  $("btnRoleRhythm")?.addEventListener("click", async () => {
    await leaveCollectTrack();
    setActiveRole("rhythm");
  });
  async function playCollectAudio(kind) {
    const current = findSound(activeSlot, activeRole);
    if (!journey?.id) return;
    const jid = journey.id;
    const role = activeRole;
    clearCollectAudio();
    const request = collectPlaybackId;
    const preview = $("collectPreview");
    try {
      let blob;
      if (kind === "original" && lastBlob) {
        blob = lastBlob;
      } else {
        if (!current?.filename) throw new Error("這一關還沒有保存聲音");
        const suffix = kind === "extract" ? "/extract" : "";
        const url = `/api/journey/${jid}/sounds/${encodeURIComponent(current.filename)}${suffix}?v=${encodeURIComponent(current.version || 0)}`;
        const res = await fetch(url, { headers: authHeaders(), cache: "no-store" });
        if (!res.ok) throw new Error(kind === "extract" ? "還沒有可聽的擷取結果" : "原音載入失敗，請再試一次");
        blob = await res.blob();
      }
      if (request !== collectPlaybackId || journey?.id !== jid || activeRole !== role) return;
      preview.src = URL.createObjectURL(blob);
      preview.style.display = "block";
      $("playbackLabel").textContent = `${SOUND_STAGES[role].name} · ${kind === "extract" ? "擷取結果" : "原音"}`;
      $("playbackLabel").hidden = false;
      await preview.play();
    } catch (err) {
      if (request === collectPlaybackId && err.name !== "AbortError") {
        setStatus($("collectStatus"), err.message || "無法播放聲音，請再試一次", true);
      }
    }
  }
  $("btnPlayLast").addEventListener("click", () => playCollectAudio("original"));
  $("btnPlayExtract")?.addEventListener("click", () => playCollectAudio("extract"));

  async function advanceSoundStage() {
    const idx = SOUND_ORDER.indexOf(activeRole);
    if (idx < SOUND_ORDER.length - 1) {
      await openSoundStage(SOUND_ORDER[idx + 1]);
      return;
    }
    if (!usableSounds().length) {
      setStatus($("collectStatus"), "請至少成功保存一種可用的聲音，才能繼續創作。可以返回前一關錄音。", true);
      return;
    }
    await leaveCollectTrack();
    hydrateStoryFields();
    show("story");
  }

  $("btnSkipRole")?.addEventListener("click", async () => {
    if (!journey?.id || !activeSlot) return;
    if (collectionLocked()) {
      setStatus($("collectStatus"), "請先停止錄音或等待錄音保存完成", true);
      return;
    }
    // Skipping advances without deleting a sound the visitor already saved.
    await advanceSoundStage();
  });

  $("btnDeleteRole")?.addEventListener("click", async () => {
    if (!journey?.id || !activeSlot || collectionLocked()) return;
    const current = findSound(activeSlot, activeRole);
    soundUploading = true;
    refreshSoundBoxState();
    try {
      if (current) {
        const data = await api(`/api/journey/${journey.id}/sounds/${encodeURIComponent(activeSlot)}?role=${activeRole}`, {
          method: "DELETE",
        });
        journey.sounds = data.sounds;
      }
      resetRecordingPreview();
      setStatus($("collectStatus"), "已刪除這軌");
    } catch (err) {
      setStatus($("collectStatus"), err.message || "刪除失敗", true);
    } finally {
      soundUploading = false;
      refreshSoundBoxState();
    }
  });

  $("btnRedo").addEventListener("click", () => {
    if (collectionLocked()) return;
    stopCollectPlayback();
    startRecording().catch((e) => setStatus($("collectStatus"), e.message || "錄音失敗", true));
  });
  $("btnKeep").addEventListener("click", () => keepRecording());

  $("btnCollectNext").addEventListener("click", async () => {
    if (collectionLocked()) return;
    if (!$("btnKeep").disabled && lastBlob) {
      setStatus($("collectStatus"), "請先按「就用這個」保存錄音，或選擇略過這一關。", true);
      return;
    }
    await advanceSoundStage();
  });
  $("btnCollectBack").addEventListener("click", async () => {
    if (collectionLocked()) return;
    const idx = SOUND_ORDER.indexOf(activeRole);
    if (idx > 0) {
      await openSoundStage(SOUND_ORDER[idx - 1]);
    } else {
      await leaveCollectTrack();
      clearCollectAudio();
      await openNickname();
    }
  });
  $("btnMoodNext").addEventListener("click", () => runCompose());
  $("btnRemakePreview")?.addEventListener("click", () => remakePreview());
  $("btnRegenLyrics").addEventListener("click", () => regenerateLyrics());
  $("btnRetryLyrics").addEventListener("click", async () => {
    if (composeBusy || !journey?.id) return;
    if (retryLyricsMode === "regenerate") {
      await regenerateLyrics();
      return;
    }
    try {
      const meta = await api(`/api/journey/${journey.id}`);
      journey = meta;
      if (meta.status === "composing") {
        showComposeFromMeta();
        return;
      }
      if (retryLyricsMode === "resume" && meta.status === "preview" && hasCompleteLyrics(meta)) {
        showComposeFromMeta();
        return;
      }
      if (!selectedMood) hydrateMoodSelection();
      if (!selectedMood) {
        renderMoods();
        show("mood");
        return;
      }
      // Explicit retry always asks the local model for lyrics again.
      journey = { ...journey, status: "error" };
      await runCompose();
    } catch (e) {
      showLyricsError(e.message, retryLyricsMode);
    }
  });

  async function remakePreview() {
    if (!journey?.id) return;
    setComposeBusy(true);
    setStatus($("composeStatus"), "正在換一版真實樂器伴奏…（旋律與歌詞不變）");
    try {
      const data = await api(`/api/journey/${journey.id}/preview/remake`, {
        method: "POST",
        body: "{}",
      });
      journey = data.meta || journey;
      persistJourney();
      fillEduPanel(journey);
      const previewUrl = data.preview_url || `/api/journey/${journey.id}/audio/preview`;
      $("previewAudio").src = previewUrl + (previewUrl.includes("?") ? "&" : "?") + "t=" + Date.now();
      setStatus($("composeStatus"), "已換一版真實樂器伴奏。喜歡再按「這就是我的故事」繼續。");
    } catch (e) {
      setStatus($("composeStatus"), e.message, true);
    } finally {
      setComposeBusy(false);
    }
  }
  $("btnToVoice").addEventListener("click", async () => {
    if (composeBusy || !journey?.id) return;
    if (!hasCompleteLyrics()) {
      showComposeFromMeta();
      return;
    }
    const id = journey.id;
    setComposeBusy(true);
    try {
      const data = await api(`/api/journey/${id}/lyrics/confirm`, {
        method: "POST",
        body: JSON.stringify({ lyrics: journey.lyrics }),
      });
      if (journey?.id !== id) return;
      journey = data.meta;
      persistJourney();
      if (!isConfirmed()) throw new Error("歌詞確認失敗，請再試一次。");
      await renderSingers();
      show("voice");
    } catch (e) {
      setStatus($("composeStatus"), e.message || "歌詞確認失敗，請再試一次。", true);
    } finally {
      setComposeBusy(false);
    }
  });

  $("btnFinalize").addEventListener("click", () => finalize());
  $("btnCancelQueue")?.addEventListener("click", () => cancelQueue());
  document.querySelectorAll(".gender-choice").forEach((btn) => {
    btn.addEventListener("click", () => {
      selectedGender = btn.dataset.gender || "female";
      selectedSinger = null;
      renderSingers();
    });
  });
  $("consentCheck")?.addEventListener("change", (e) => {
    if ($("btnConsentStart")) $("btnConsentStart").disabled = !e.target.checked;
  });
  $("btnConsentStart")?.addEventListener("click", () => acceptVoiceConsent());
  $("btnFinalizeVoice")?.addEventListener("click", () => finalizeVoice());
  ["btnDownload", "btnDownloadVoice"].forEach((id) => {
    $(id)?.addEventListener("click", async (e) => {
      e.preventDefault();
      const link = e.currentTarget;
      if (!link.href || link.getAttribute("href") === "#") return;
      const statusEl = id === "btnDownload" ? $("resultStatus") : $("resultVoiceStatus");
      setStatus(statusEl, "準備下載…");
      const out = await window.saveAudio(link.href, link.download || "旅行之歌.mp3");
      setStatus(statusEl, out.message, !out.ok);
    });
  });

  $("btnCopyShare").addEventListener("click", async () => {
    if (!journey?.slug) {
      setStatus($("resultStatus"), "歌還沒做好，做好後就能分享。", true);
      return;
    }
    const url = location.origin + (journey.share_path || `/s/${journey.slug}`);
    const title = journey.title || (journey.lyrics || {}).title || "旅行之歌";
    if (navigator.share) {
      try {
        await navigator.share({ title: `《${title}》`, text: "聽聽我的旅行歌", url });
        return;
      } catch (err) {
        if (err && err.name === "AbortError") return;
      }
    }
    try {
      await navigator.clipboard.writeText(url);
      setStatus($("resultStatus"), "分享連結已複製，可以貼給朋友：" + url);
    } catch {
      window.prompt("複製這個連結分享給朋友：", url);
    }
  });
  $("btnNewTrip").addEventListener("click", async () => {
    beginNewExperience();
    resumableJourney = null;
    localStorage.removeItem(JOURNEY_KEY);
    $("finalAudio").pause();
    if (hasSeenIntro()) await openNickname();
    else await initHub();
  });

  $("btnPayStub").addEventListener("click", async () => {
    try {
      const data = await api("/api/account/pay-stub", {
        method: "POST",
        body: JSON.stringify({ paid: true }),
      });
      setStatus($("resultStatus"), "已標記付費（開發用）。");
    } catch (e) {
      setStatus($("resultStatus"), e.message, true);
    }
  });

  function setAuthVisibility(loggedIn) {
    document.querySelectorAll("[data-auth='guest']").forEach((el) => {
      if (loggedIn) el.setAttribute("hidden", "");
      else el.removeAttribute("hidden");
    });
    document.querySelectorAll("[data-auth='user']").forEach((el) => {
      if (loggedIn) el.removeAttribute("hidden");
      else el.setAttribute("hidden", "");
    });
  }

  function fillUserChips(account) {
    currentAccount = account;
    const name = account.display_name || "旅人";
    const email = account.email || "";
    ["hubUserName", "flowUserName"].forEach((id) => {
      if ($(id)) $(id).textContent = name;
    });
    ["hubUserEmail", "flowUserEmail"].forEach((id) => {
      if ($(id)) $(id).textContent = email;
    });
  }

  function clearUserChips() {
    currentAccount = null;
    ["hubUserName", "flowUserName"].forEach((id) => {
      if ($(id)) $(id).textContent = "旅人";
    });
    ["hubUserEmail", "flowUserEmail"].forEach((id) => {
      if ($(id)) $(id).textContent = "";
    });
    setAuthVisibility(false);
    updateHubActions();
  }

  async function refreshAuthState() {
    if (!token()) {
      clearUserChips();
      return null;
    }
    try {
      const me = await api("/api/account/me");
      setAuthVisibility(true);
      fillUserChips(me.account || {});
      if ($("resultStatus") && me.account) {
        setStatus($("resultStatus"), `已登入：${me.account.display_name || me.account.email}（${me.account.email}）`);
      }
      updateHubActions();
      return me;
    } catch (_) {
      localStorage.removeItem(TOKEN_KEY);
      clearUserChips();
      return null;
    }
  }

  function logout() {
    localStorage.removeItem(TOKEN_KEY);
    if (introActive) {
      introActive = false;
      const video = $("introVideo");
      video.pause();
      video.removeAttribute("src");
      video.load();
    }
    clearCollectAudio();
    composePollId += 1;
    journey = null;
    resumableJourney = null;
    localStorage.removeItem(JOURNEY_KEY);
    clearUserChips();
    show("hub");
  }

  $("btnLogoutHub")?.addEventListener("click", logout);
  $("btnLogoutFlow")?.addEventListener("click", logout);

  authPromise = refreshAuthState();

  /** 手機關掉網頁再打開：正在做或剛做好的歌要自動接回來。 */
  async function resumeRecentSong() {
    const id = localStorage.getItem(JOURNEY_KEY);
    if (!id || !token()) return false;
    try {
      const meta = await api(`/api/journey/${id}`);
      const updated = Date.parse(meta.updated || "") || 0;
      const fresh = Date.now() - updated < 6 * 60 * 60 * 1000;
      const waiting = meta.status === "finalizing";
      const justDone = ["done", "finalized", "choosing"].includes(meta.status) && fresh;
      if (!meta.final_file && !["done", "finalized"].includes(meta.status)) {
        resumableJourney = id;
      }
      const collecting = meta.simple_flow && ["collecting", "route", "story", "style", "preview", "composing", "error"].includes(meta.status) && fresh;
      if (!waiting && !justDone && !collecting) return false;
      await resumeJourney(id);
      return true;
    } catch (_) {
      return false;
    }
  }

  async function boot() {
    const resumeId = new URLSearchParams(location.search).get("journey");
    if (resumeId) {
      try {
        await resumeJourney(resumeId);
        history.replaceState(null, "", "/");
        return;
      } catch (e) {
        console.warn(e);
        alert(e.message || "無法開啟這趟旅程");
      }
    }
    if (await resumeRecentSong()) return;
    if (new URLSearchParams(location.search).has("station")) history.replaceState(null, "", "/");
    await initHub();
  }

  boot().catch((e) => {
    console.error(e);
    setStatus($("hubStatus"), e.message || "載入失敗，請重新整理", true);
  });
})();
