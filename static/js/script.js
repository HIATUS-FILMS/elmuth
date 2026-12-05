let activeMediaTitle = "";

let toastTimer;
function toast(msg) {
  const el = document.getElementById("toast");
  if (!el) return;
  el.textContent = msg;
  el.classList.remove("opacity-0");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.add("opacity-0"), 2500);
}

document.addEventListener("toast", (e) => {
  const message =
    typeof e.detail === "string"
      ? e.detail
      : e.detail && typeof e.detail.value === "string"
        ? e.detail.value
        : "";

  if (message) {
    toast(message);
  }
});

document.addEventListener("DOMContentLoaded", () => {
  const params = new URLSearchParams(window.location.search);
  const toastMsg = params.get("toast");
  if (toastMsg && typeof toast === "function") {
    toast(toastMsg);
    params.delete("toast");
    const cleanQuery = params.toString();
    const cleanUrl = window.location.pathname + (cleanQuery ? `?${cleanQuery}` : "");
    window.history.replaceState({}, "", cleanUrl);
  }
});

function updateClock() {
  const now = new Date();
  const hours = String(now.getHours()).padStart(2, "0");
  const minutes = String(now.getMinutes()).padStart(2, "0");
  const seconds = String(now.getSeconds()).padStart(2, "0");
  const milliseconds = String(now.getMilliseconds()).padStart(3, "0");

  document.getElementById("time").textContent =
    `${hours}:${minutes}:${seconds}:${milliseconds}`;
  requestAnimationFrame(updateClock);
}

requestAnimationFrame(updateClock);

let remainingTimeMs = 0;
let lastSyncTime = Date.now();

setInterval(() => {
  fetch("/dashboard/status/playlist_remaining")
    .then((response) => response.json())
    .then((data) => {
      const parts = data.remaining.split(":");
      if (parts.length === 4) {
        const h = parseInt(parts[0], 10);
        const m = parseInt(parts[1], 10);
        const s = parseInt(parts[2], 10);
        const ms = parseInt(parts[3], 10);
        remainingTimeMs = (h * 3600 + m * 60 + s) * 1000 + ms;
        lastSyncTime = Date.now();
      }
    });
}, 1000);

function updateRemainingClock() {
  if (remainingTimeMs > 0) {
    const elapsed = Date.now() - lastSyncTime;
    let currentMs = Math.max(0, remainingTimeMs - elapsed);

    const hours = Math.floor(currentMs / 3600000);
    const minutes = Math.floor((currentMs % 3600000) / 60000);
    const seconds = Math.floor((currentMs % 60000) / 1000);
    const milliseconds = currentMs % 1000;

    const formatted =
      String(hours).padStart(2, "0") +
      ":" +
      String(minutes).padStart(2, "0") +
      ":" +
      String(seconds).padStart(2, "0") +
      ":" +
      String(milliseconds).padStart(3, "0");

    document.getElementById("playlist-remaining").textContent = formatted;
  }
  requestAnimationFrame(updateRemainingClock);
}

requestAnimationFrame(updateRemainingClock);