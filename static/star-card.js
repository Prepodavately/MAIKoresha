function createStarCard(stage, selectProject, openCircle) {
  const card = document.getElementById("star-card");
  const link = card.querySelector(".card-profile");
  const projects = card.querySelector(".card-projects");
  const toolbar = stage.closest(".observatory").querySelector(".sky-bottom");
  const relations = card.querySelector(".card-relations");
  const connections = card.querySelector(".card-connections");
  const career = card.querySelector(".card-career");
  const logo = card.querySelector(".company-logo");
  const adminBadge = card.querySelector(".admin-badge");
  let request;
  let selected, pinned, timer, hoverTimer;
  const closeButton = card.querySelector(".card-close");
  const circle = card.querySelector(".card-circle");
  circle.onclick = () => openCircle(selected.person);

  function close(focus = false) {
    clearTimeout(timer);
    clearTimeout(hoverTimer);
    if (!selected) return;
    request?.abort();
    selected.el.setAttribute("aria-expanded", "false");
    if (focus) selected.el.focus({preventScroll: true});
    selected = null;
    pinned = false;
    card.hidden = true;
  }
  function place() {
    if (!selected) return;
    const {sx, sy} = selected, gap = 18;
    const w = stage.clientWidth;
    const x = sx + gap + card.offsetWidth < w ? sx + gap : sx - gap - card.offsetWidth;
    card.style.left = Math.max(8, Math.min(w - card.offsetWidth - 8, x)) + "px";
    const top = (parseFloat(getComputedStyle(stage).getPropertyValue("--map-header-height")) || 0) + 8;
    card.style.top = Math.max(top, Math.min(toolbar.offsetTop - card.offsetHeight - 8, sy - card.offsetHeight / 2)) + "px";
  }
  function action(text, click) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "text-link";
    button.textContent = text;
    button.onclick = click;
    return button;
  }
  async function details(item) {
    request?.abort();
    const controller = new AbortController();
    request = controller;
    const url = new URL(stage.dataset.card.replace(/0\/$/, item.person.id + "/"), location.href);
    url.search = clubBrowse.params();
    try {
      const response = await fetch(url, {signal: controller.signal});
      if (response.redirected || [403, 404].includes(response.status)) {
        if (selected === item && !controller.signal.aborted) {
          close();
          document.getElementById("region-status").textContent = "Профиль больше недоступен.";
        }
        return;
      }
      if (!response.ok) throw Error();
      const data = await response.json();
      if (selected !== item || controller.signal.aborted) return;
      career.innerHTML = data.career;
      logo.hidden = !data.logo;
      if (data.logo) logo.src = data.logo;
      projects.innerHTML = data.html;
      relations.replaceChildren();
      adminBadge.hidden = !data.is_staff;
      card.querySelector(".team-badge").hidden = !data.projects.length;
      for (const project of data.shared || []) {
        relations.append(action("Общий проект · " + project.title, () => selectProject(String(project.id))));
      }
      for (const person of data.coauthors || []) {
        const a = document.createElement("a");
        a.className = "text-link";
        a.href = item.person.url.replace(/\d+\/$/, person.id + "/");
        a.textContent = "Общий соавтор · " + person.name;
        relations.append(a);
      }
      if (!relations.childElementCount) relations.textContent = data.message || "У вас пока нет общих проектов или соавторов.";
      if (data.needs_profile) {
        const edit = document.createElement("a");
        edit.href = "/me/?section=settings";
        edit.textContent = "Заполнить свой профиль";
        relations.append(edit);
      }
    } catch {
      if (selected === item && !controller.signal.aborted) {
        relations.replaceChildren(action("Не удалось загрузить связи. Повторить", () => details(item)));
        projects.replaceChildren(action("Загрузить проекты", () => details(item)));
      }
    }
    place();
  }
  function open(item, pin) {
    clearTimeout(timer);
    clearTimeout(hoverTimer);
    if (!pin && pinned) return;
    if (selected === item) {
      if (pinned && pin) close(true);
      else if (pin) { pinned = true; closeButton.focus({preventScroll: true}); }
      return;
    }
    close();
    selected = item;
    pinned = pin;
    item.el.setAttribute("aria-expanded", "true");
    const p = item.person;
    card.querySelector("#card-name").textContent = p.name;
    career.replaceChildren();
    logo.hidden = true;
    logo.removeAttribute("src");
    adminBadge.hidden = true;
    card.querySelector(".card-group").textContent = p.region.startsWith("alumni:") ?
      [p.region.split(":")[1] ? "Выпускник " + p.region.split(":")[1] : "Выпускник · Год выпуска не указан", p.group].filter(Boolean).join(" · ") :
      p.group || "Группа не указана";
    card.querySelector(".card-skills").replaceChildren(...p.skills.map(skill => {
      const tag = document.createElement("span"); tag.textContent = skill; return tag;
    }));
    card.querySelector(".team-badge").hidden = true;
    projects.replaceChildren();
    relations.textContent = "Загружаем связи…";
    circle.textContent = p.self ? "Мои связи" : "Как познакомиться";
    connections.open = false;
    link.href = p.url;
    card.hidden = false;
    card.scrollTop = 0;
    place();
    details(item);
    if (pin) closeButton.focus({preventScroll: true});
  }
  function leave() {
    clearTimeout(hoverTimer);
    if (!pinned) timer = setTimeout(() => { if (!card.contains(document.activeElement)) close(); }, 230);
  }
  card.querySelector(".card-close").onclick = () => close(true);
  card.onpointerenter = () => clearTimeout(timer);
  card.onpointerleave = leave;
  card.onclick = event => {
    const choice = event.target.closest("[data-project]");
    if (choice) selectProject(choice.dataset.project);
  };
  document.addEventListener("keydown", event => {
    if (event.key === "Escape" && selected) { event.preventDefault(); close(true); }
  });
  document.addEventListener("pointerdown", event => {
    if (!card.contains(event.target) && !event.target.closest(".map-star")) close();
  });
  connections.addEventListener("toggle", place);
  document.addEventListener("visibilitychange", () => { if (document.hidden) close(); });
  function preview(item) {
    clearTimeout(timer);
    clearTimeout(hoverTimer);
    if (!pinned && selected !== item) hoverTimer = setTimeout(() => open(item, false), 100);
  }
  function closePreview() { if (!pinned) close(); }
  return {open, close, preview, closePreview, leave, place};
}
