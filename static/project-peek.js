// A tap or keyboard activation pins the native disclosure; a hover is temporary.
function enableProjectPeek(peek) {
  const trigger = peek.closest(".person-card") || peek;
  const summary = peek.querySelector("summary");
  if (peek.dataset.projectsUrl) loadProjectListOnOpen(peek);
  let hoverOpened = false;
  let timer;
  trigger.addEventListener("pointerenter", event => {
    clearTimeout(timer);
    if (event.pointerType !== "mouse" || peek.open) return;
    timer = setTimeout(() => { hoverOpened = true; peek.open = true; }, 180);
  });
  trigger.addEventListener("pointerleave", () => {
    clearTimeout(timer);
    if (hoverOpened && !peek.contains(document.activeElement)) {
      peek.open = false;
      hoverOpened = false;
    }
  });
  summary.addEventListener("click", event => {
    clearTimeout(timer);
    if (hoverOpened) event.preventDefault();
    hoverOpened = false;
  });
  peek.addEventListener("keydown", event => {
    if (event.key === "Escape") {
      peek.open = false;
      hoverOpened = false;
      summary.focus();
    }
  });
}

function loadProjectListOnOpen(peek) {
  const list = peek.querySelector("[data-project-list]");
  let pending;

  async function load() {
    pending?.abort();
    const request = new AbortController();
    pending = request;
    list.textContent = "Загружаем проекты…";
    try {
      const response = await fetch(peek.dataset.projectsUrl, {signal: request.signal});
      if (response.redirected || !response.ok) throw new Error("Projects unavailable");
      const html = await response.text();
      if (peek.open && !request.signal.aborted) list.innerHTML = html;
    } catch {
      if (request.signal.aborted) return;
      const retry = document.createElement("button");
      retry.type = "button";
      retry.className = "text-link";
      retry.textContent = "Повторить загрузку проектов";
      retry.onclick = load;
      list.replaceChildren(retry);
    }
  }

  peek.addEventListener("toggle", () => {
    if (peek.open) load();
    else {
      pending?.abort();
      list.replaceChildren();
    }
  });
}
document.querySelectorAll("details.project-peek").forEach(enableProjectPeek);
