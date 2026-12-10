(() => {
  const choices = document.querySelectorAll('input[name="card-size"]');
  for (const choice of choices) {
    const key = choice.closest(".card-sizes")?.dataset.cardSizeKey || "mai.people.cardSize";
    try {
      if (localStorage.getItem(key) === choice.value) choice.checked = true;
    } catch { /* The controls also work without storage. */ }
    choice.addEventListener("change", () => {
      try { localStorage.setItem(key, choice.value); } catch { /* Use the size for this visit. */ }
    });
  }
})();
