// On phones the header links fold behind a menu button. Without this script they stay in the bar.
(() => {
  const bar = document.querySelector(".bar");
  const button = bar.querySelector(".menu-btn");
  // Leave the text links visible if the icon bundle failed to load.
  if (!button.querySelector('[data-icon="menu"] svg')) return;
  const set = (open) => {
    bar.classList.toggle("open", open);
    button.setAttribute("aria-expanded", open);
  };
  button.hidden = false;
  button.addEventListener("click", () => set(!bar.classList.contains("open")));
  bar.querySelector("nav").addEventListener("click", (event) => {
    if (event.target.closest("a")) set(false);
  });
  function closeOutside(event) {
    if (bar.classList.contains("open") && !bar.contains(event.target)) set(false);
  }
  document.addEventListener("focusin", closeOutside);
  document.addEventListener("pointerdown", closeOutside);
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || !bar.classList.contains("open")) return;
    set(false);
    button.focus();
  });
  matchMedia("(min-width: 861px)").addEventListener("change", () => set(false));
})();
