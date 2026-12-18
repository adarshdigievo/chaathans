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
  button.addEventListener("click", () => set(!bar.classList.contains("open")));
  const nav = bar.querySelector("nav");
  nav.addEventListener("click", (event) => {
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
  const compact = matchMedia("(max-width: 860px)");
  function layout() {
    // Read focus before hiding either control. Letting CSS hide it first
    // can move focus to the document before the media event fires.
    const focused = document.activeElement;
    set(false);
    button.hidden = !compact.matches;
    if (compact.matches && nav.contains(focused)) button.focus();
    if (!compact.matches && focused === button) nav.querySelector("a").focus();
  }
  compact.addEventListener("change", layout);
  layout();
})();
