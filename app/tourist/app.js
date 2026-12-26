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
  let activeRole = "melody";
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
    station: $("screen-station"),
    route: $("screen-route"),
    collect: $("screen-collect"),
    story: $("screen-story"),
    mood: $("screen-mood"),
    compose: $("screen-compose"),
    voice: $("screen-voice"),
    result: $("screen-result"),
  };

  const STEP_ORDER = ["route", "collect", "story", "mood", "compose", "voice", "result"];
  const LANDING = new Set(["hub", "station"]);

  function show(name) {
    Object.values(screens).forEach((el) => el && el.classList.remove("active"));
    if (screens[name]) screens[name].classList.add("active");
    document.body.classList.toggle("is-flow", !LANDING.has(name));
    const rail = $("stepRail");
    if (rail) {
      const idx = STEP_ORDER.indexOf(name);
      rail.querySelectorAll("li").forEach((li) => {
        const step = li.dataset.step;
        const si = STEP_ORDER.indexOf(step);
        li.classList.toggle("done", idx >= 0 && si < idx);
        li.classList.toggle("active", si === idx);
      });
    }
    window.scrollTo({ top: 0, behavior: "smooth" });
    if (["hub", "station", "route", "collect", "story", "mood"].includes(name)) {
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

  function stationLabel(d) {
    const place = d.label || d.id || "城鎮";
    return place.endsWith("站") ? place : `${place}站`;
  }

  const STATION_PHOTO = {
    // 燈塔／海面左側負空間放 CTA；港邊市集圖留給下方流程氛圍
    suao: { webp: "/trip/media/hero-lighthouse.webp", png: "/trip/media/hero-lighthouse.png", pos: "62% 48%" },
    default: { webp: "/trip/media/hero-stairs.webp", png: "/trip/media/hero-stairs.png", pos: "40% 50%" },
  };

  function pinIcon() {
    return `<span class="station-pin-mark" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 21s7-5.2 7-11a7 7 0 10-14 0c0 5.8 7 11 7 11z"/><circle cx="12" cy="10" r="2.5"/></svg></span>`;
  }

  async function initHub() {
    $("brandMark").textContent = "蘇澳拾音";
    document.title = "把旅行變成一首歌";
    const data = await api("/api/destinations");
    const list = $("stationList");
    list.innerHTML = "";
    const items = (data.destinations || []).filter((d) => d.enabled !== false);
    if (!items.length) {
      list.innerHTML = `<p class="status error">目前還沒有開放的城鎮站。</p>`;
      return;
    }
    items.forEach((d) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "station-pin";
      btn.innerHTML = `
        ${pinIcon()}
        <span>
          <strong>${stationLabel(d)}</strong>
          <span>${d.tagline || "把這趟旅行，變成一首歌"}</span>
        </span>
      `;
      btn.addEventListener("click", () => enterStation(d.id));
      list.appendChild(btn);
    });
  }

  async function enterStation(id) {
    if (!token()) {
      location.href = `/login?next=${encodeURIComponent(`/?station=${id}`)}`;
      return;
    }
    destId = id;
    localStorage.setItem(DEST_KEY, id);
    journey = null;
    selectedRoute = null;
    selectedMood = null;
    await loadStation();
    show("station");
  }

  async function loadStation() {
    if (!destId) throw new Error("請先選擇城鎮站");
    destination = await api(`/api/destinations/${destId}`);
    const b = destination.brand || {};
    const place = b.place || destination.id || "城鎮";
    $("stationPlace").textContent = place.endsWith("站") ? place : `${place}站`;
    $("stationHeadline").textContent = b.headline || `把今天的${place}，變成一首屬於你的歌`;
    $("stationSubhead").textContent =
      b.subhead || `在${place}的山海與日常裡，收集聲音，創造屬於你的旋律回憶。`;
    $("stationCore").textContent = b.coreLine || "";
    $("btnStart").textContent = b.cta || "開始創作你的歌曲";
    $("brandMark").textContent = `${place} · 蘇澳拾音`;
    document.title = b.headline || `${place}｜把旅行變成一首歌`;

    const photo = STATION_PHOTO[destId] || STATION_PHOTO.default;
    const img = $("stationPhoto");
    const source = img && img.parentElement && img.parentElement.querySelector("source");
    if (source) source.srcset = photo.webp;
    if (img) {
      img.src = photo.png;
      img.style.objectPosition = photo.pos;
    }
  }

  function renderRoutes() {
    const list = $("routeList");
    list.innerHTML = "";
    (destination.routes || []).forEach((r) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "choice";
      btn.innerHTML = `${iconSvg("wave")}<strong>${r.label}</strong><span>${r.blurb || ""}</span>`;
      btn.addEventListener("click", async () => {
        list.querySelectorAll(".choice").forEach((c) => c.classList.remove("selected"));
        btn.classList.add("selected");
        selectedRoute = r;
        await api(`/api/journey/${journey.id}/route`, {
          method: "POST",
          body: (() => {
            const fd = new FormData();
            fd.append("route_id", r.id);
            return fd;
          })(),
          headers: authHeaders(),
        });
        setupSoundBox();
        show("collect");
      });
      list.appendChild(btn);
    });
  }

  function roleHint(role) {
    return role === "rhythm"
      ? "敲出自己的節奏，中間可以停一下"
      : "敲一小段有高低變化的聲音";
  }

  function findSound(slot, role) {
    return (journey.sounds || []).find((s) => s.slot === slot && (s.role || "") === (role || ""))
      || (journey.sounds || []).find((s) => s.slot === slot && !s.role);
  }

  function stopCollectPlayback() {
    const preview = $("collectPreview");
    if (preview) {
      preview.pause();
    }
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
    activeRole = role === "rhythm" ? "rhythm" : "melody";
    $("btnRoleMelody")?.classList.toggle("is-active", activeRole === "melody");
    $("btnRoleRhythm")?.classList.toggle("is-active", activeRole === "rhythm");
    if ($("collectRoleHint")) $("collectRoleHint").textContent = roleHint(activeRole);
    refreshSoundBoxState();
  }

  function setupSoundBox() {
    const box = $("soundBox");
    box.innerHTML = "";
    const tasks = (selectedRoute && selectedRoute.soundTasks) || [
      { id: "sound1", label: "第一個聲音" },
      { id: "sound2", label: "第二個聲音" },
      { id: "sound3", label: "第三個聲音" },
    ];
    activeSlot = tasks[0].id;
    tasks.forEach((t, i) => {
      const row = document.createElement("div");
      row.className = "sound-slot";
      row.dataset.slot = t.id;
      row.innerHTML = `<div><strong>${i + 1}. ${t.label}</strong><div class="status" data-state>尚未收集</div><span class="role-state" data-roles></span></div><button class="secondary" type="button">選擇</button>`;
      row.addEventListener("click", async () => {
        await leaveCollectTrack();
        activeSlot = t.id;
        $("collectSlotHint").textContent = `正在收集：${t.label}`;
        box.querySelectorAll(".sound-slot").forEach((s) => {
          s.classList.toggle("is-active", s.dataset.slot === activeSlot);
        });
        refreshSoundBoxState();
      });
      box.appendChild(row);
    });
    const first = box.querySelector(".sound-slot");
    if (first) first.classList.add("is-active");
    $("collectLead").textContent = selectedRoute
      ? `${selectedRoute.label}：每個任務都可以錄旋律和節奏，單軌也能繼續。`
      : "找一個最能代表今天的聲音。";
    $("collectSlotHint").textContent = `正在收集：${tasks[0].label}`;
    setActiveRole(activeRole);
    refreshSoundBoxState();
  }

  function refreshSoundBoxState() {
    const sounds = journey.sounds || [];
    document.querySelectorAll("#soundBox .sound-slot").forEach((row) => {
      const slot = row.dataset.slot;
      const state = row.querySelector("[data-state]");
      const roles = row.querySelector("[data-roles]");
      const melody = sounds.find((s) => s.slot === slot && s.role === "melody");
      const rhythm = sounds.find((s) => s.slot === slot && s.role === "rhythm");
      const legacy = sounds.find((s) => s.slot === slot && !s.role);
      const bits = [];
      const layerState = journey.layers || {};
      if (melody) bits.push(`旋律${layerState.melody || (melody.usable === false ? "未採用" : "可用")}`);
      if (rhythm) bits.push(`節奏${layerState.rhythm || (rhythm.usable === false ? "未採用" : "可用")}`);
      if (legacy) bits.push("舊版聲音 ✓");
      if (melody || rhythm || legacy) {
        row.classList.add("done");
        state.textContent = "已收集 ✓";
      } else {
        row.classList.remove("done");
        state.textContent = "尚未收集";
      }
      if (roles) roles.textContent = bits.join("　") || "可錄旋律或節奏";
    });
    const have = sounds.length;
    $("btnCollectNext").disabled = have < 1;
    const current = findSound(activeSlot, activeRole);
    if ($("btnPlayExtract")) $("btnPlayExtract").disabled = !(current && current.usable && current.filename);
    if ($("btnDeleteRole")) $("btnDeleteRole").disabled = !current;
    if (current && current.usable === false && current.skip_reason) {
      setStatus($("collectStatus"), current.skip_reason);
    }
  }

  async function ensureJourney() {
    if (journey && journey.id) return journey;
    journey = await api("/api/journey", {
      method: "POST",
      body: JSON.stringify({ destination: destId }),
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
    if (s === "style") return "voice";
    if (s === "preview" || s === "composing" || s === "error") return "compose";
    if (s === "story") return "mood";
    if (s === "collecting" || s === "route") return "collect";
    return "route";
  }

  function hydrateStoryFields() {
    if (!journey) return;
    if ($("nickname")) $("nickname").value = journey.nickname || "";
    if ($("keywordsInput")) $("keywordsInput").value = (journey.keywords || []).join("、");
    if ($("memory")) $("memory").value = journey.memory || "";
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
    $("verseText").textContent = ly.verse || "";
    $("chorusText").textContent = ly.chorus || "";
    const optional = [
      ["prechorus", ly.prechorus || ly.pre_chorus || ""],
      ["verse2", ly.verse2 || ""],
      ["bridge", ly.bridge || ""],
    ];
    optional.forEach(([id, text]) => {
      if ($(`${id}Text`)) $(`${id}Text`).textContent = text;
      if ($(`${id}Block`)) $(`${id}Block`).hidden = !text;
    });
  }

  function setPreviewAudio(url) {
    const has = !!url;
    if ($("previewBed")) $("previewBed").hidden = !has;
    if ($("btnRemakePreview")) $("btnRemakePreview").hidden = !has;
    if (has) $("previewAudio").src = url + (url.includes("?") ? "&" : "?") + "t=" + Date.now();
  }

  function showComposeFromMeta() {
    const ly = journey.lyrics || {};
    show("compose");
    if (journey.preview_file || ly.title || ly.verse) {
      $("composeResult").style.display = "block";
      $("songTitle").textContent = `《${journey.title || ly.title || "旅行之歌"}》`;
      fillLyrics(ly);
      fillEduPanel(journey);
      setPreviewAudio(journey.preview_file ? `/api/journey/${journey.id}/audio/preview` : null);
      setStatus($("composeStatus"), journey.status === "error"
        ? (journey.error || "上次創作失敗，可再試一次")
        : "這是你上次的歌詞。喜歡就選歌手做成歌；「換一份歌詞」會重寫一次。");
    } else {
      $("composeResult").style.display = "none";
      setStatus($("composeStatus"), "尚未完成創作。請選心情後再生成。");
      renderMoods();
      show("mood");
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
    renderRoutes();
    const screen = screenForStatus(journey.status);
    if (screen === "collect") {
      if (selectedRoute) {
        setupSoundBox();
        show("collect");
      } else {
        show("route");
      }
    } else if (screen === "mood") {
      renderMoods();
      show("mood");
    } else if (screen === "compose") {
      if (selectedRoute) setupSoundBox();
      showComposeFromMeta();
    } else if (screen === "voice") {
      if (selectedRoute) setupSoundBox();
      if (journey.status === "finalizing" && !journey.final_file) {
        resumeFinalizeWait();
      } else {
        renderSingers();
        show("voice");
      }
    } else if (screen === "result") {
      showResultFromMeta();
    } else {
      show("route");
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
    if (label) label.textContent = isRec ? "停止" : "開始錄音";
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
      const preview = $("collectPreview");
      if (preview) {
        if (preview.src) URL.revokeObjectURL(preview.src);
        preview.src = URL.createObjectURL(lastBlob);
        preview.style.display = "block";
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
    setStatus($("collectStatus"), "上傳中…");
    try {
      const wavBlob = lastBlob.type === "audio/wav"
        ? lastBlob
        : await blobToWav(lastBlob);
      const fd = new FormData();
      fd.append("file", wavBlob, `${activeSlot}-${activeRole}.wav`);
      fd.append("slot", activeSlot);
      fd.append("role", activeRole);
      const task = ((selectedRoute && selectedRoute.soundTasks) || []).find((t) => t.id === activeSlot);
      if (task?.label) fd.append("label", `${task.label}・${activeRole === "rhythm" ? "節奏" : "旋律"}`);
      const data = await api(`/api/journey/${journey.id}/sounds`, {
        method: "POST",
        body: fd,
        headers: authHeaders(),
      });
      journey.sounds = data.sounds;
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
      setStatus($("collectStatus"), err.message || "上傳失敗", true);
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

  async function saveStoryAndNext(keywords) {
    try {
      const body = {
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
      renderMoods();
      show("mood");
    } catch (e) {
      setStatus($("storyStatus"), e.message, true);
    }
  }

  function renderMoods(opts = {}) {
    const list = $("moodList");
    list.innerHTML = "";
    selectedMood = null;
    $("btnMoodNext").disabled = true;
    if ($("moodLead")) {
      $("moodLead").textContent = opts.regen
        ? "請重新選一個感覺，我們會換一版旋律、歌詞與伴奏。"
        : "選一個感覺就好，不用懂音樂。";
    }
    if ($("btnMoodNext")) {
      $("btnMoodNext").textContent = opts.regen ? "換一版創作" : "開始創作";
    }
    (destination?.moodStyles || []).forEach((m) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "choice";
      const moodIcon =
        m.id === "romance" ? "heart" : m.id === "surprise" ? "spark" : "music";
      btn.innerHTML = `${iconSvg(moodIcon)}<strong>${m.label}</strong><span>${m.blurb || ""}</span>`;
      btn.addEventListener("click", () => {
        list.querySelectorAll(".choice").forEach((c) => c.classList.remove("selected"));
        btn.classList.add("selected");
        selectedMood = m;
        $("btnMoodNext").disabled = false;
        setStatus($("moodStatus"), `已選「${m.label}」，按下按鈕開始換版創作。`);
      });
      list.appendChild(btn);
    });
    setStatus($("moodStatus"), opts.regen ? "選好感覺後，創作大約需要一兩分鐘。" : "");
  }

  function setComposeBusy(busy) {
    document.body.classList.toggle("compose-busy", !!busy);
    if ($("btnMoodNext")) $("btnMoodNext").disabled = busy || !selectedMood;
    if ($("btnRegenLyrics")) $("btnRegenLyrics").disabled = !!busy;
    if ($("btnRemakePreview")) $("btnRemakePreview").disabled = !!busy;
    if ($("btnToVoice")) $("btnToVoice").disabled = !!busy;
  }

  async function runCompose() {
    if (!selectedMood) {
      setStatus($("moodStatus"), "請先選一個感覺", true);
      return;
    }
    show("compose");
    $("composeResult").style.display = "none";
    setComposeBusy(true);
    const ul = $("composeProgress");
    ul.style.display = "";
    ul.innerHTML = ["整理旅行聲音", "分析旅行聲音", "寫成歌詞", "旅行歌曲誕生了"]
      .map((t) => `<li>${t}</li>`).join("");
    const first = ul.querySelector("li");
    if (first) first.classList.add("active");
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
      await api(`/api/journey/${journey.id}/mood`, {
        method: "POST",
        body: JSON.stringify({ mood_id: selectedMood.id }),
      });
      const data = await api(`/api/journey/${journey.id}/compose`, { method: "POST", body: "{}" });
      clearInterval(tick);
      ul.querySelectorAll("li").forEach((li) => { li.classList.add("done"); li.classList.remove("active"); });
      journey = data.meta || data;
      persistJourney();
      const ly = journey.lyrics || data.lyrics || {};
      $("songTitle").textContent = `《${journey.title || ly.title || "旅行之歌"}》`;
      fillLyrics(ly);
      fillEduPanel(journey);
      setPreviewAudio(data.preview_url || null);
      $("composeResult").style.display = "block";
      setStatus($("composeStatus"), "歌詞好了！喜歡就選 AI 歌手，唱成約三分鐘的完整歌；「換一份歌詞」會重寫一次。");
      setupVoiceLines(ly);
    } catch (e) {
      clearInterval(tick);
      setStatus($("composeStatus"), e.message, true);
    } finally {
      setComposeBusy(false);
    }
  }

  function startRegenVersion() {
    const audio = $("previewAudio");
    if (audio) {
      try { audio.pause(); } catch (_) {}
      audio.removeAttribute("src");
    }
    $("composeResult").style.display = "none";
    setStatus($("composeStatus"), "");
    renderMoods({ regen: true });
    show("mood");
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

  async function renderSingers() {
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
  }

  /** 重新打開網頁時，伺服器還在做：只接回進度，不重送製作。 */
  async function resumeFinalizeWait() {
    await renderSingers();
    show("voice");
    await runAiFinalizeJob(async () => ({ accepted: true, status: "finalizing" }));
  }

  function runAiFinalizeJob(request) {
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
          title: (data.lyrics && data.lyrics.title) || journey.title,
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
  $("btnStart").addEventListener("click", async () => {
    try {
      if (!destination) await loadStation();
      await ensureJourney();
      renderRoutes();
      setupStory();
      show("route");
    } catch (e) {
      alert(e.message);
    }
  });

  $("btnBackHub").addEventListener("click", () => {
    journey = null;
    selectedRoute = null;
    destination = null;
    destId = "";
    localStorage.removeItem(DEST_KEY);
    localStorage.removeItem(JOURNEY_KEY);
    $("brandMark").textContent = "蘇澳拾音";
    document.title = "把旅行變成一首歌";
    show("hub");
  });

  document.querySelectorAll("[data-back]").forEach((btn) => {
    btn.addEventListener("click", () => show(btn.dataset.back));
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
  $("btnPlayLast").addEventListener("click", () => $("collectPreview").play());
  $("btnPlayExtract")?.addEventListener("click", async () => {
    const current = findSound(activeSlot, activeRole);
    if (!current?.filename || !journey?.id) return;
    stopCollectPlayback();
    const preview = $("collectPreview");
    const url = `/api/journey/${journey.id}/sounds/${encodeURIComponent(current.filename)}/extract`;
    try {
      const res = await fetch(url, { headers: authHeaders() });
      if (!res.ok) throw new Error("還沒有可聽的擷取結果");
      const blob = await res.blob();
      if (preview.src) URL.revokeObjectURL(preview.src);
      preview.src = URL.createObjectURL(blob);
      preview.style.display = "block";
      await preview.play();
    } catch (err) {
      setStatus($("collectStatus"), err.message || "無法播放擷取結果", true);
    }
  });
  $("btnSkipRole")?.addEventListener("click", async () => {
    if (!journey?.id || !activeSlot) {
      setStatus($("collectStatus"), "至少收集一段聲音才能下一步", true);
      return;
    }
    const current = findSound(activeSlot, activeRole);
    if (!current) {
      setStatus($("collectStatus"), "至少收集一段聲音才能下一步", true);
      return;
    }
    try {
      const data = await api(`/api/journey/${journey.id}/sounds/${encodeURIComponent(activeSlot)}/skip?role=${activeRole}`, {
        method: "POST",
        body: "{}",
      });
      journey.sounds = data.sounds;
      refreshSoundBoxState();
      setStatus($("collectStatus"), "已略過這軌，這段不會放進歌曲");
    } catch (err) {
      setStatus($("collectStatus"), err.message || "略過失敗", true);
    }
  });
  $("btnDeleteRole")?.addEventListener("click", async () => {
    if (!journey?.id || !activeSlot) return;
    try {
      const data = await api(`/api/journey/${journey.id}/sounds/${encodeURIComponent(activeSlot)}?role=${activeRole}`, {
        method: "DELETE",
      });
      journey.sounds = data.sounds;
      refreshSoundBoxState();
      setStatus($("collectStatus"), "已刪除這軌");
    } catch (err) {
      setStatus($("collectStatus"), err.message || "刪除失敗", true);
    }
  });
  $("btnRedo").addEventListener("click", () => {
    lastBlob = null;
    $("btnKeep").disabled = true;
    $("btnPlayLast").disabled = true;
    const preview = $("collectPreview");
    if (preview) {
      if (preview.src) URL.revokeObjectURL(preview.src);
      preview.removeAttribute("src");
      preview.style.display = "none";
    }
    setRecUi(false);
    setStatus($("collectStatus"), "再錄一次吧");
  });
  $("btnKeep").addEventListener("click", () => keepRecording());
  $("btnCollectNext").addEventListener("click", () => show("story"));
  $("btnMoodNext").addEventListener("click", () => runCompose());
  $("btnRemakePreview")?.addEventListener("click", () => remakePreview());
  $("btnRegenLyrics").addEventListener("click", () => startRegenVersion());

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
    await renderSingers();
    show("voice");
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
    journey = null;
    selectedRoute = null;
    selectedMood = null;
    localStorage.removeItem(JOURNEY_KEY);
    if (destId) {
      try {
        await loadStation();
        show("station");
        return;
      } catch (e) {
        console.warn(e);
      }
    }
    show("hub");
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
    ["hubUserName", "flowUserName"].forEach((id) => {
      if ($(id)) $(id).textContent = "旅人";
    });
    ["hubUserEmail", "flowUserEmail"].forEach((id) => {
      if ($(id)) $(id).textContent = "";
    });
    setAuthVisibility(false);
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
      return me;
    } catch (_) {
      localStorage.removeItem(TOKEN_KEY);
      clearUserChips();
      return null;
    }
  }

  function logout() {
    localStorage.removeItem(TOKEN_KEY);
    clearUserChips();
    // 立刻回到訪客首頁狀態，避免畫面仍顯示登入中
    if (document.body.classList.contains("is-flow")) {
      show("hub");
    }
  }

  $("btnLogoutHub")?.addEventListener("click", logout);
  $("btnLogoutFlow")?.addEventListener("click", logout);

  refreshAuthState();

  /** 手機關掉網頁再打開：正在做或剛做好的歌要自動接回來。 */
  async function resumeRecentSong() {
    const id = localStorage.getItem(JOURNEY_KEY);
    if (!id) return false;
    try {
      const meta = await api(`/api/journey/${id}`);
      const updated = Date.parse(meta.updated || "") || 0;
      const fresh = Date.now() - updated < 6 * 60 * 60 * 1000;
      const waiting = meta.status === "finalizing";
      const justDone = ["done", "finalized", "choosing"].includes(meta.status) && fresh;
      if (!waiting && !justDone) return false;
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
    await initHub();
    const stationId = new URLSearchParams(location.search).get("station");
    if (stationId && token()) {
      history.replaceState(null, "", "/");
      await enterStation(stationId);
    }
  }

  boot().catch((e) => {
    console.error(e);
    const list = $("stationList");
    if (list) list.innerHTML = `<p class="status error">${e.message || "載入城鎮站失敗"}</p>`;
  });
})();
