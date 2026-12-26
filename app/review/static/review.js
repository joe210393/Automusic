const $ = (id) => document.getElementById(id);

async function api(path, opts = {}) {
  const res = await fetch(path, {
    credentials: "same-origin",
    ...opts,
    headers: {
      ...(opts.body instanceof FormData ? {} : { "Content-Type": "application/json" }),
      ...(opts.headers || {}),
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
  el.textContent = msg || "";
  el.style.color = isError ? "#9b2c2c" : "";
}

let layerStatus = {};
let currentSong = "base";

function roleState(sound) {
  if (!sound.usable) return "未採用";
  const mixed = layerStatus && layerStatus[sound.role];
  if (mixed === "已加入" || mixed === "已靜音" || mixed === "混音失敗" || mixed === "未啟用") return mixed;
  return "可用";
}

function renderSounds(sounds) {
  const box = $("soundList");
  box.innerHTML = "";
  if (!sounds || !sounds.length) {
    box.innerHTML = "<p class='hint'>還沒有素材。</p>";
    return;
  }
  sounds.forEach((s) => {
    const row = document.createElement("div");
    row.className = "sound";
    const state = roleState(s);
    row.innerHTML = `<strong>${s.label || s.filename}</strong>　${s.role || ""}　${state}
      <div class="hint">${s.skip_reason || ""}　擷取 ${s.clip_start ?? "—"} 至 ${s.clip_end ?? "—"} 秒</div>`;
    const actions = document.createElement("div");
    actions.className = "row";
    const play = document.createElement("button");
    play.type = "button";
    play.className = "secondary";
    play.textContent = "聽原音";
    play.onclick = () => { $("player").src = `/api/review/sounds/${encodeURIComponent(s.filename)}`; $("player").play(); };
    const extract = document.createElement("button");
    extract.type = "button";
    extract.className = "secondary";
    extract.textContent = "聽擷取";
    extract.onclick = () => { $("player").src = `/api/review/sounds/${encodeURIComponent(s.filename)}/extract`; $("player").play(); };
    const skip = document.createElement("button");
    skip.type = "button";
    skip.className = "secondary";
    skip.textContent = "略過";
    skip.onclick = async () => {
      try {
        const data = await api(`/api/review/sounds/${encodeURIComponent(s.slot)}/skip?role=${encodeURIComponent(s.role)}`, { method: "POST", body: "{}" });
        await refresh();
        setStatus($("workStatus"), "已略過這軌");
      } catch (err) { setStatus($("workStatus"), err.message, true); }
    };
    const del = document.createElement("button");
    del.type = "button";
    del.className = "secondary";
    del.textContent = "刪除";
    del.onclick = async () => {
      try {
        const data = await api(`/api/review/sounds/${encodeURIComponent(s.slot)}?role=${encodeURIComponent(s.role)}`, { method: "DELETE" });
        await refresh();
        setStatus($("workStatus"), "已刪除這軌");
      } catch (err) { setStatus($("workStatus"), err.message, true); }
    };
    actions.append(play, extract, skip, del);
    row.appendChild(actions);
    box.appendChild(row);
  });
}

async function refresh() {
  const data = await api("/api/review/session");
  $("loginPanel").hidden = true;
  $("workPanel").hidden = false;
  layerStatus = (data.journey && data.journey.layer_status) || {};
  const samples = $("sampleButtons");
  samples.innerHTML = "";
  (data.samples || []).forEach((sample) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.textContent = `載入 ${sample.label}`;
    btn.disabled = !sample.available;
    btn.onclick = async () => {
      try {
        const loaded = await api("/api/review/load-sample", {
          method: "POST",
          body: JSON.stringify({ sample: sample.id, role: $("role").value, slot: $("slot").value }),
        });
        const s = loaded.sound || {};
        await refresh();
        setStatus($("workStatus"), s.usable ? `${sample.id} 已採用` : `${sample.id} 未採用：${s.skip_reason || ""}`);
      } catch (err) { setStatus($("workStatus"), err.message, true); }
    };
    samples.appendChild(btn);
  });
  renderSounds(data.journey && data.journey.sounds);
}

$("btnLogin").onclick = async () => {
  try {
    await api("/api/review/login", { method: "POST", body: JSON.stringify({ code: $("code").value }) });
    await refresh();
  } catch (err) { setStatus($("loginStatus"), err.message, true); }
};

$("btnUpload").onclick = async () => {
  const file = $("file").files[0];
  if (!file) { setStatus($("workStatus"), "請先選檔", true); return; }
  const fd = new FormData();
  fd.append("file", file);
  fd.append("slot", $("slot").value);
  fd.append("role", $("role").value);
  try {
    const data = await api("/api/review/upload", { method: "POST", body: fd });
    await refresh();
    setStatus($("workStatus"), data.sound && data.sound.usable ? "已上傳並採用" : `未採用：${(data.sound && data.sound.skip_reason) || ""}`);
  } catch (err) { setStatus($("workStatus"), err.message, true); }
};

$("btnPrepare").onclick = async () => {
  try {
    const data = await api("/api/review/prepare-compare", { method: "POST", body: "{}" });
    $("reportBox").textContent = JSON.stringify(data.reports, null, 2);
    await refresh();
    setStatus($("workStatus"), "比較版本已產出");
  } catch (err) { setStatus($("workStatus"), err.message, true); }
};

function playSong(kind, startAt) {
  const player = $("songPlayer");
  const keep = startAt == null ? player.currentTime || 0 : startAt;
  currentSong = kind;
  player.src = `/api/review/audio/${kind}?t=${Date.now()}`;
  player.onloadedmetadata = () => {
    player.currentTime = Math.max(0, keep);
    player.play();
  };
}

$("btnPlayA").onclick = () => playSong("base");
$("btnPlayB").onclick = () => playSong("intro");
$("btnPlayB2").onclick = () => playSong("background");
$("btnSeekMid").onclick = () => {
  const report = $("reportBox").textContent;
  let mid = 22;
  try {
    const parsed = JSON.parse(report || "{}");
    const placements = (((parsed.background || {}).rhythm || {}).placements) || [];
    if (placements.length > 1) mid = Math.max(0, placements[1] - 2);
  } catch (_) {}
  playSong("background", mid);
};
$("btnMuteRhythm").onclick = async () => {
  try {
    await api("/api/review/remix", { method: "POST", body: JSON.stringify({ rhythm_layout: "background", rhythm_mute: true }) });
    await refresh();
    playSong("final");
  } catch (err) { setStatus($("workStatus"), err.message, true); }
};
$("btnMuteMelody").onclick = async () => {
  try {
    await api("/api/review/remix", { method: "POST", body: JSON.stringify({ rhythm_layout: "background", melody_mute: true }) });
    await refresh();
    playSong("final");
  } catch (err) { setStatus($("workStatus"), err.message, true); }
};

refresh().catch(() => {});
