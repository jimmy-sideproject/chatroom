const list = document.querySelector("#messages");
const form = document.querySelector("#send-form");
const input = document.querySelector("#message");
const fileInput = document.querySelector("#file");
const fileName = document.querySelector("#file-name");
const clearFile = document.querySelector("#clear-file");
const send = document.querySelector("#send");
const statusLine = document.querySelector("#status");
const maxFileBytes = 5 * 1024 * 1024 * 1024;
const deleteTokensKey = "public-room-delete-tokens-v1";
const retentionSeconds = 7 * 24 * 60 * 60;
let volatileTokens = {};
let lastSnapshot = "";

function formatTime(seconds) {
  return new Intl.DateTimeFormat("zh-TW", {
    month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
  }).format(new Date(seconds * 1000));
}

function formatSize(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function loadDeleteTokens() {
  try {
    const saved = JSON.parse(localStorage.getItem(deleteTokensKey) || "{}");
    const tokens = saved && typeof saved === "object" && !Array.isArray(saved) ? saved : {};
    const cutoff = Math.floor(Date.now() / 1000) - retentionSeconds;
    for (const [id, item] of Object.entries(tokens)) {
      if (!item || typeof item.token !== "string" || item.created_at < cutoff) delete tokens[id];
    }
    localStorage.setItem(deleteTokensKey, JSON.stringify(tokens));
    return tokens;
  } catch {
    return {};
  }
}

function saveDeleteToken(id, token, createdAt) {
  volatileTokens[String(id)] = token;
  try {
    const saved = loadDeleteTokens();
    saved[String(id)] = { token, created_at: createdAt };
    localStorage.setItem(deleteTokensKey, JSON.stringify(saved));
  } catch {
    // Keep the capability for this tab if browser storage is unavailable.
  }
}

function forgetDeleteToken(id) {
  delete volatileTokens[String(id)];
  try {
    const saved = loadDeleteTokens();
    delete saved[String(id)];
    localStorage.setItem(deleteTokensKey, JSON.stringify(saved));
  } catch {
    // The server-side token is invalidated when the message is deleted.
  }
}

function tokenFor(id, saved) {
  return volatileTokens[String(id)] || saved[String(id)]?.token || "";
}

async function deleteMessage(id, token, button) {
  if (!window.confirm("刪除此訊息？")) return;
  button.disabled = true;
  try {
    const response = await fetch(`/chat/messages/${encodeURIComponent(id)}/delete`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ token }),
    });
    if (!response.ok) {
      const data = await response.json();
      throw new Error(data.error || "無法刪除此訊息。");
    }
    forgetDeleteToken(id);
    await refresh();
  } catch (error) {
    statusLine.textContent = error.message;
    button.disabled = false;
  }
}

function render(messages) {
  const snapshot = JSON.stringify(messages);
  if (snapshot === lastSnapshot) return;
  lastSnapshot = snapshot;
  list.replaceChildren();
  if (!messages.length) {
    const empty = document.createElement("p");
    empty.className = "empty";
    empty.textContent = "尚無訊息";
    list.append(empty);
    return;
  }
  const savedTokens = loadDeleteTokens();
  for (const message of messages) {
    const card = document.createElement("article");
    card.className = "message";
    const meta = document.createElement("div");
    meta.className = "message-meta";
    const author = document.createElement("span");
    author.className = "author";
    author.textContent = "訪客";
    const time = document.createElement("time");
    time.dateTime = new Date(message.created_at * 1000).toISOString();
    time.textContent = formatTime(message.created_at);
    meta.append(author, time);
    const token = tokenFor(message.id, savedTokens);
    if (token) {
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "delete-button";
      remove.textContent = "刪除";
      remove.addEventListener("click", () => deleteMessage(message.id, token, remove));
      meta.append(remove);
    }
    card.append(meta);

    if (message.text) {
      const body = document.createElement("p");
      body.className = "message-body";
      body.textContent = message.text;
      card.append(body);
    }
    if (message.attachment) {
      const attachment = message.attachment;
      const url = `/chat/attachments/${encodeURIComponent(attachment.id)}`;
      if (attachment.is_image) {
        const imageLink = document.createElement("a");
        imageLink.href = url;
        imageLink.target = "_blank";
        imageLink.rel = "noopener noreferrer";
        const image = document.createElement("img");
        image.className = "message-image";
        image.src = url;
        image.alt = attachment.name;
        image.loading = "lazy";
        imageLink.append(image);
        card.append(imageLink);
        const caption = document.createElement("div");
        caption.className = "attachment-name";
        caption.textContent = attachment.name;
        card.append(caption);
      } else {
        const link = document.createElement("a");
        link.className = "file-link";
        link.href = url;
        link.download = attachment.name;
        link.textContent = `📎 ${attachment.name} · ${formatSize(attachment.size)}`;
        card.append(link);
      }
    }
    list.append(card);
  }
  list.scrollTop = list.scrollHeight;
}

async function refresh() {
  try {
    const response = await fetch("/chat/messages", { cache: "no-store" });
    if (!response.ok) throw new Error("連線失敗");
    const data = await response.json();
    render(data.messages);
    if (!send.disabled) statusLine.textContent = "";
  } catch {
    statusLine.textContent = "連線中斷";
  }
}

fileInput.addEventListener("change", () => {
  const files = Array.from(fileInput.files);
  const oversized = files.find((file) => file.size > maxFileBytes);
  if (oversized) {
    statusLine.textContent = `「${oversized.name}」超過單檔 5 GB 限制。`;
    fileInput.value = "";
    fileName.textContent = "";
    clearFile.hidden = true;
    return;
  }
  fileName.textContent = files.length
    ? files.length === 1
      ? `${files[0].name} · ${formatSize(files[0].size)}`
      : `已選 ${files.length} 個檔案`
    : "";
  clearFile.hidden = !files.length;
  statusLine.textContent = "";
});

clearFile.addEventListener("click", () => {
  fileInput.value = "";
  fileName.textContent = "";
  clearFile.hidden = true;
  statusLine.textContent = "";
});

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const text = input.value.trim();
  const files = Array.from(fileInput.files);
  if ((!text && !files.length) || send.disabled) return;
  const oversized = files.find((file) => file.size > maxFileBytes);
  if (oversized) {
    statusLine.textContent = `「${oversized.name}」超過單檔 5 GB 限制。`;
    return;
  }
  send.disabled = true;
  statusLine.textContent = "";
  try {
    for (let index = 0; index < files.length; index += 1) {
      const file = files[index];
      statusLine.textContent = files.length > 1
        ? `正在上傳第 ${index + 1}/${files.length} 個檔案…`
        : "正在上傳…";
      const payload = new FormData();
      payload.set("text", index === 0 ? text : "");
      payload.set("file", file, file.name);
      const response = await fetch("/chat/messages", { method: "POST", body: payload });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || `「${file.name}」上傳失敗`);
      saveDeleteToken(data.message.id, data.delete_token, data.message.created_at);
    }
    if (!files.length) {
      const payload = new FormData();
      payload.set("text", text);
      const response = await fetch("/chat/messages", { method: "POST", body: payload });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || "送出失敗");
      saveDeleteToken(data.message.id, data.delete_token, data.message.created_at);
    }
    input.value = "";
    fileInput.value = "";
    fileName.textContent = "";
    clearFile.hidden = true;
    lastSnapshot = "";
    await refresh();
    statusLine.textContent = "";
  } catch (error) {
    statusLine.textContent = error.message;
  } finally {
    send.disabled = false;
    input.focus();
  }
});

refresh();
setInterval(refresh, 3000);
