(() => {
  function complete(ly) {
    return !!ly && ["title", "verse", "chorus", "verse2", "bridge"].every(
      (key) => typeof ly[key] === "string" && ly[key].trim().length > 0
    );
  }

  function sections(ly) {
    if (!ly || typeof ly !== "object") return [];
    const chorus = String(ly.chorus || "");
    const outro = ly.outro || (chorus.trim() ? chorus.trim().split("\n").pop().trim() : "");
    return [
      ["主歌一", ly.verse],
      ["預副歌", ly.prechorus || ly.pre_chorus],
      ["副歌", chorus],
      ["主歌二", ly.verse2],
      ["橋段", ly.bridge],
      ["尾奏", outro],
    ].filter(([, text]) => text && String(text).trim());
  }

  function render(container, ly, title) {
    if (!container) return;
    container.replaceChildren();
    const list = sections(ly);
    const heading = document.createElement("h3");
    heading.className = "full-lyrics-heading";
    heading.textContent = title || "完整歌詞";
    container.appendChild(heading);
    if (!list.length) {
      const empty = document.createElement("p");
      empty.textContent = "這首歌目前沒有可顯示的歌詞。";
      container.appendChild(empty);
      return;
    }
    list.forEach(([label, text]) => {
      const block = document.createElement("div");
      block.className = "full-lyrics-section";
      if (label === "副歌") block.classList.add("is-chorus");
      const h = document.createElement("h4");
      h.textContent = label;
      const body = document.createElement("div");
      body.className = "full-lyrics-text";
      body.textContent = String(text);
      block.append(h, body);
      container.appendChild(block);
    });
  }

  function dedication(meta) {
    if (!meta) return "";
    const recipient = meta.recipient || "";
    if (recipient === "自己") {
      return meta.nickname ? `${meta.nickname}，這首歌送給今天的你` : "這首歌，送給今天的你";
    }
    if (recipient) {
      return meta.nickname
        ? `${meta.nickname}寫給${recipient}的歌`
        : `這首歌，送給${recipient}`;
    }
    return meta.nickname ? `${meta.nickname}，這首歌是為你的旅程寫的` : "這首歌，是為你的旅程寫的";
  }

  window.TravelLyrics = { complete, sections, render, dedication };
})();
