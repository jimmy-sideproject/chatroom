const list = document.querySelector("#messages");
const form = document.querySelector("#send-form");
const input = document.querySelector("#message");
const fileInput = document.querySelector("#file");
const selectedFilesNode = document.querySelector("#selected-files");
const send = document.querySelector("#send");
const statusLine = document.querySelector("#status");
const connection = document.querySelector("#connection");
const connectionLabel = document.querySelector("#connection-label");
const searchInput = document.querySelector("#search");
const dropOverlay = document.querySelector("#drop-overlay");
const toast = document.querySelector("#toast");
const maxFileBytes = 5 * 1024 * 1024 * 1024;
const deleteTokensKey = "public-room-delete-tokens-v1";
const retentionSeconds = 7 * 24 * 60 * 60;
let volatileTokens = {};
let allMessages = [];
let lastSnapshot = "";
let selectedFiles = [];
let activeFilter = "all";
let toastTimer;
let dragDepth = 0;

function formatTime(seconds) {
  return new Intl.DateTimeFormat("zh-TW", {
    month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
  }).format(new Date(seconds * 1000));
}

function formatSize(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GB`;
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

function setConnection(state) {
  connection.dataset.state = state;
  connectionLabel.textContent = state === "connected" ? "已連線" : state === "offline" ? "連線中斷" : "連線中";
}

function showToast(message) {
  toast.textContent = message;
  toast.classList.add("is-visible");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toast.classList.remove("is-visible"), 2200);
}

function matchingMessages() {
  const query = searchInput.value.trim().toLocaleLowerCase("zh-TW");
  return allMessages.filter((message) => {
    const attachment = message.attachment;
    if (activeFilter === "image" && !attachment?.is_image) return false;
    if (activeFilter === "file" && (!attachment || attachment.is_image)) return false;
    if (!query) return true;
    return `${message.text || ""} ${attachment?.name || ""}`.toLocaleLowerCase("zh-TW").includes(query);
  });
}

function emptyState(title, description) {
  const wrapper = document.createElement("div");
  wrapper.className = "empty-state";
  const mark = document.createElement("span");
  mark.className = "empty-state-mark";
  mark.setAttribute("aria-hidden", "true");
  mark.textContent = searchInput.value.trim() ? "⌕" : "#";
  const heading = document.createElement("strong");
  heading.textContent = title;
  const copy = document.createElement("p");
  copy.textContent = description;
  wrapper.append(mark, heading, copy);
  return wrapper;
}

function render() {
  const messages = matchingMessages();
  const snapshot = JSON.stringify([messages, activeFilter, searchInput.value]);
  if (snapshot === lastSnapshot) return;
  const nearBottom = list.scrollHeight - list.clientHeight - list.scrollTop < 100;
  lastSnapshot = snapshot;
  list.replaceChildren();
  if (!allMessages.length) {
    list.append(emptyState("這裡還沒有訊息", "傳送一則訊息或附加檔案，其他裝置就能在這裡看到。"));
    return;
  }
  if (!messages.length) {
    list.append(emptyState("沒有符合的訊息", "試試其他關鍵字或切換訊息類型。"));
    return;
  }
  const savedTokens = loadDeleteTokens();
  for (const message of messages) {
    const card = document.createElement("article");
    card.className = "message";

    const avatar = document.createElement("span");
    avatar.className = "message-avatar";
    avatar.setAttribute("aria-hidden", "true");
    avatar.textContent = "訪";

    const content = document.createElement("div");
    content.className = "message-content";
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
      remove.setAttribute("aria-label", "刪除這則訊息");
      remove.addEventListener("click", () => deleteMessage(message.id, token, remove));
      meta.append(remove);
    }
    content.append(meta);

    if (message.text) {
      const body = document.createElement("p");
      body.className = "message-body";
      body.textContent = message.text;
      content.append(body);
    }
    if (message.attachment) {
      const attachment = message.attachment;
      const url = `/chat/attachments/${encodeURIComponent(attachment.id)}`;
      if (attachment.is_image) {
        const imageLink = document.createElement("a");
        imageLink.href = url;
        imageLink.target = "_blank";
        imageLink.rel = "noopener noreferrer";
        imageLink.setAttribute("aria-label", `開啟圖片：${attachment.name}`);
        const image = document.createElement("img");
        image.className = "message-image";
        image.src = url;
        image.alt = attachment.name;
        image.loading = "lazy";
        imageLink.append(image);
        content.append(imageLink);
        const caption = document.createElement("div");
        caption.className = "attachment-name";
        caption.textContent = `${attachment.name} · ${formatSize(attachment.size)}`;
        content.append(caption);
      } else {
        const link = document.createElement("a");
        link.className = "file-link";
        link.href = url;
        link.download = attachment.name;
        link.textContent = `${attachment.name} · ${formatSize(attachment.size)}`;
        content.append(link);
      }
    }
    card.append(avatar, content);
    list.append(card);
  }
  if (nearBottom) list.scrollTop = list.scrollHeight;
}

async function refresh() {
  try {
    const response = await fetch("/chat/messages", { cache: "no-store" });
    if (!response.ok) throw new Error("連線失敗");
    const data = await response.json();
    if (!Array.isArray(data.messages)) throw new Error("訊息格式錯誤");
    allMessages = data.messages;
    render();
    setConnection("connected");
    if (!send.disabled) statusLine.textContent = "";
  } catch {
    setConnection("offline");
    if (!allMessages.length) {
      list.replaceChildren(emptyState("暫時無法連線", "請確認網路連線後重新整理。"));
    }
  }
}

function renderSelectedFiles() {
  selectedFilesNode.replaceChildren();
  selectedFiles.forEach((file, index) => {
    const chip = document.createElement("span");
    chip.className = "file-chip";
    const name = document.createElement("span");
    name.className = "file-chip-name";
    name.textContent = file.name;
    const size = document.createElement("span");
    size.className = "file-chip-size";
    size.textContent = formatSize(file.size);
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "remove-file";
    remove.setAttribute("aria-label", `移除附件 ${file.name}`);
    remove.textContent = "×";
    remove.addEventListener("click", () => {
      selectedFiles.splice(index, 1);
      renderSelectedFiles();
    });
    chip.append(name, size, remove);
    selectedFilesNode.append(chip);
  });
}

function addFiles(files) {
  const incoming = Array.from(files);
  const oversized = incoming.find((file) => file.size > maxFileBytes);
  if (oversized) {
    statusLine.textContent = `「${oversized.name}」超過單檔 5 GB 限制。`;
    return;
  }
  selectedFiles.push(...incoming);
  fileInput.value = "";
  renderSelectedFiles();
  statusLine.textContent = "";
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

fileInput.addEventListener("change", () => addFiles(fileInput.files));

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const text = input.value.trim();
  if ((!text && !selectedFiles.length) || send.disabled) return;
  const oversized = selectedFiles.find((file) => file.size > maxFileBytes);
  if (oversized) {
    statusLine.textContent = `「${oversized.name}」超過單檔 5 GB 限制。`;
    return;
  }
  send.disabled = true;
  statusLine.textContent = "";
  const uploadedFiles = new Set();
  let textSent = false;
  try {
    for (let index = 0; index < selectedFiles.length; index += 1) {
      const file = selectedFiles[index];
      statusLine.textContent = selectedFiles.length > 1
        ? `正在上傳第 ${index + 1}/${selectedFiles.length} 個檔案…`
        : "正在上傳…";
      const payload = new FormData();
      payload.set("text", index === 0 ? text : "");
      payload.set("file", file, file.name);
      const response = await fetch("/chat/messages", { method: "POST", body: payload });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || `「${file.name}」上傳失敗`);
      saveDeleteToken(data.message.id, data.delete_token, data.message.created_at);
      uploadedFiles.add(file);
      if (index === 0) textSent = Boolean(text);
    }
    if (!selectedFiles.length) {
      const payload = new FormData();
      payload.set("text", text);
      const response = await fetch("/chat/messages", { method: "POST", body: payload });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || "送出失敗");
      saveDeleteToken(data.message.id, data.delete_token, data.message.created_at);
      textSent = true;
    }
    input.value = "";
    selectedFiles = [];
    renderSelectedFiles();
    lastSnapshot = "";
    await refresh();
    list.scrollTop = list.scrollHeight;
    statusLine.textContent = "";
  } catch (error) {
    selectedFiles = selectedFiles.filter((file) => !uploadedFiles.has(file));
    renderSelectedFiles();
    if (textSent) input.value = "";
    statusLine.textContent = error.message;
  } finally {
    send.disabled = false;
    input.focus();
  }
});

searchInput.addEventListener("input", () => {
  lastSnapshot = "";
  render();
});

document.querySelectorAll(".filter-button").forEach((button) => {
  button.addEventListener("click", () => {
    activeFilter = button.dataset.filter;
    document.querySelectorAll(".filter-button").forEach((item) => {
      const active = item === button;
      item.classList.toggle("is-active", active);
      item.setAttribute("aria-pressed", String(active));
    });
    lastSnapshot = "";
    render();
  });
});

document.querySelector("#share-room").addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText(`${location.origin}/`);
    showToast("聊天室連結已複製");
  } catch {
    showToast("無法自動複製，請從網址列複製連結");
  }
});

input.addEventListener("input", () => {
  input.style.height = "auto";
  input.style.height = `${Math.min(input.scrollHeight, 150)}px`;
});

input.addEventListener("keydown", (event) => {
  if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
    event.preventDefault();
    form.requestSubmit();
  }
});

document.addEventListener("keydown", (event) => {
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
    event.preventDefault();
    searchInput.focus();
  }
});

for (const eventName of ["dragenter", "dragover"]) {
  document.addEventListener(eventName, (event) => {
    if (!event.dataTransfer?.types.includes("Files")) return;
    event.preventDefault();
    dragDepth += eventName === "dragenter" ? 1 : 0;
    dropOverlay.classList.add("is-visible");
    dropOverlay.setAttribute("aria-hidden", "false");
  });
}

document.addEventListener("dragleave", (event) => {
  if (!event.dataTransfer?.types.includes("Files")) return;
  dragDepth = Math.max(0, dragDepth - 1);
  if (!dragDepth) {
    dropOverlay.classList.remove("is-visible");
    dropOverlay.setAttribute("aria-hidden", "true");
  }
});

document.addEventListener("drop", (event) => {
  if (!event.dataTransfer?.files.length) return;
  event.preventDefault();
  dragDepth = 0;
  dropOverlay.classList.remove("is-visible");
  dropOverlay.setAttribute("aria-hidden", "true");
  addFiles(event.dataTransfer.files);
});

refresh();
setInterval(refresh, 3000);
