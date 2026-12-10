(() => {
  const form = document.getElementById("project-filters");
  const panel = document.getElementById("project-search");
  const results = document.getElementById("project-results");
  const reset = document.getElementById("project-search-reset");
  const count = document.getElementById("project-count");
  const scopeLinks = document.querySelectorAll("[data-project-scope]");
  const sortLinks = document.querySelectorAll("[data-project-sort-link]");
  const sort = form.elements.sort;
  let pending;
  let timer;
  const observer = "IntersectionObserver" in window ? new IntersectionObserver(entries => {
    if (entries.some(entry => entry.isIntersecting)) loadMore();
  }, {rootMargin: "300px"}) : null;

  function watchNext() {
    observer?.disconnect();
    const next = results.querySelector("[data-more-projects]");
    if (next) observer?.observe(next);
  }

  function loadMore() {
    const next = results.querySelector("[data-more-projects]");
    if (!next || results.hasAttribute("aria-busy")) return;
    observer?.disconnect();
    const controller = new AbortController();
    pending = controller;
    results.setAttribute("aria-busy", "true");
    refresh(next.href, controller, next);
  }

  async function refresh(url, controller, previousLink) {
    try {
      const response = await fetch(url, {
        headers: {"X-Requested-With": "XMLHttpRequest"}, signal: controller.signal,
      });
      if (!response.ok || response.redirected) throw new Error("Search unavailable");
      const template = document.createElement("template");
      template.innerHTML = await response.text();
      if (controller.signal.aborted) return;
      const grid = template.content.querySelector(".project-grid[data-result-count]");
      if (!grid) throw new Error("Missing project results");
      if (previousLink) {
        const firstLink = grid.querySelector("h2 a");
        const focused = document.activeElement === previousLink;
        results.querySelector(".project-grid").append(...grid.children);
        previousLink.remove();
        const next = template.content.querySelector("[data-more-projects]");
        if (next) results.append(next);
        if (focused && firstLink) firstLink.focus();
      } else {
        results.replaceChildren(template.content);
        history.replaceState(null, "", url);
      }
      count.textContent = "Найдено проектов: " + grid.dataset.resultCount;
      watchNext();
    } catch {
      if (!controller.signal.aborted && !previousLink) location.assign(url);
    } finally {
      if (controller === pending) results.removeAttribute("aria-busy");
    }
  }

  function schedule(delay) {
    clearTimeout(timer);
    observer?.disconnect();
    pending?.abort();
    const controller = new AbortController();
    pending = controller;
    const url = new URL(form.action);
    for (const [name, value] of new FormData(form)) {
      if (value.trim()) url.searchParams.append(name, value.trim());
    }
    reset.hidden = !["q", "skill", "recruiting"].some(key => url.searchParams.has(key));
    for (const link of scopeLinks) link.search = url.search;
    for (const link of sortLinks) {
      const target = new URL(link.href);
      if (sort.value === "date") target.searchParams.delete("sort");
      else target.searchParams.set("sort", sort.value);
      link.href = target;
    }
    results.setAttribute("aria-busy", "true");
    timer = setTimeout(() => refresh(url, controller), delay);
  }

  form.elements.q.addEventListener("input", () => schedule(160));
  sort.addEventListener("change", () => schedule(0));
  results.addEventListener("click", event => {
    if (event.target.closest("[data-more-projects]") && !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) {
      event.preventDefault();
      loadMore();
    }
  });
  watchNext();
  form.addEventListener("change", event => {
    if (event.target.type === "checkbox") schedule(0);
  });
  form.addEventListener("submit", event => {
    event.preventDefault();
    schedule(0);
  });
  panel.addEventListener("keydown", event => {
    if (event.key === "Escape") {
      event.preventDefault();
      panel.querySelector(".search-dismiss").click();
    }
  });
})();
