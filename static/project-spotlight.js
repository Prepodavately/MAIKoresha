function mountSpotlight(spotlight, signal) {
  const stage = spotlight.querySelector(".spotlight-stage");
  const slides = [...spotlight.querySelectorAll(".spotlight-card")];
  const controls = spotlight.querySelector(".spotlight-controls");
  if (!controls || slides.length < 2) return;
  const pause = controls.querySelector("[data-spotlight-pause]");
  const motion = matchMedia("(prefers-reduced-motion: reduce)");
  let index = 0;
  let timer;
  let outgoing;
  let paused = motion.matches;

  function schedule() {
    clearTimeout(timer);
    if (!paused && !document.hidden && spotlight.offsetWidth && !spotlight.matches(":hover, :focus-within")) {
      timer = setTimeout(() => move(1), 7000);
    }
  }

  function move(direction) {
    outgoing?.remove();
    const previous = slides[index];
    if (!motion.matches && typeof previous.animate === "function") {
      const ghost = previous.cloneNode(true);
      ghost.classList.add("spotlight-outgoing");
      ghost.inert = true;
      ghost.setAttribute("aria-hidden", "true");
      stage.append(ghost);
      outgoing = ghost;
      ghost.animate([{opacity: 1}, {opacity: 0}], {duration: 380, easing: "ease-in-out"}).onfinish = () => ghost.remove();
    }
    slides[index].hidden = true;
    index = (index + direction + slides.length) % slides.length;
    slides[index].hidden = false;
    schedule();
  }

  function updatePause() {
    const label = paused ? "Включить перелистывание" : "Приостановить перелистывание";
    pause.setAttribute("aria-label", label);
    pause.title = label;
    pause.firstElementChild.textContent = paused ? "▶" : "Ⅱ";
    schedule();
  }

  controls.querySelector("[data-spotlight-previous]").addEventListener("click", () => move(-1), {signal});
  controls.querySelector("[data-spotlight-next]").addEventListener("click", () => move(1), {signal});
  pause.addEventListener("click", () => {
    paused = !paused;
    updatePause();
  }, {signal});
  spotlight.addEventListener("pointerenter", schedule, {signal});
  spotlight.addEventListener("pointerleave", schedule, {signal});
  spotlight.addEventListener("focusin", schedule, {signal});
  spotlight.addEventListener("focusout", () => queueMicrotask(schedule), {signal});
  document.addEventListener("visibilitychange", schedule, {signal});
  motion.addEventListener("change", () => {
    paused = motion.matches;
    if (paused) outgoing?.remove();
    updatePause();
  }, {signal});
  controls.hidden = false;
  updatePause();
  const resize = new ResizeObserver(schedule);
  resize.observe(spotlight);
  signal.addEventListener("abort", () => {
    clearTimeout(timer);
    outgoing?.remove();
    resize.disconnect();
  }, {once: true});
}

customElements.define("project-spotlight", class extends HTMLElement {
  connectedCallback() {
    this.events = new AbortController();
    mountSpotlight(this, this.events.signal);
  }

  disconnectedCallback() {
    this.events.abort();
  }
});
