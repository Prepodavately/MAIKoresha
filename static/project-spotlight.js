(() => {
  const spotlight = document.getElementById("project-spotlight");
  const stage = spotlight.querySelector(".spotlight-stage");
  const slides = [...spotlight.querySelectorAll(".spotlight-card")];
  const controls = spotlight.querySelector(".spotlight-controls");
  const pause = controls.querySelector("[data-spotlight-pause]");
  const motion = matchMedia("(prefers-reduced-motion: reduce)");
  let index = 0;
  let timer;
  let outgoing;
  let paused = motion.matches;

  function schedule() {
    clearTimeout(timer);
    if (!paused && !document.hidden && !spotlight.matches(":hover, :focus-within")) {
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

  controls.querySelector("[data-spotlight-previous]").addEventListener("click", () => move(-1));
  controls.querySelector("[data-spotlight-next]").addEventListener("click", () => move(1));
  pause.addEventListener("click", () => {
    paused = !paused;
    updatePause();
  });
  spotlight.addEventListener("pointerenter", schedule);
  spotlight.addEventListener("pointerleave", schedule);
  spotlight.addEventListener("focusin", schedule);
  spotlight.addEventListener("focusout", () => queueMicrotask(schedule));
  document.addEventListener("visibilitychange", schedule);
  motion.addEventListener("change", () => {
    paused = motion.matches;
    if (paused) outgoing?.remove();
    updatePause();
  });
  controls.hidden = false;
  updatePause();
})();
