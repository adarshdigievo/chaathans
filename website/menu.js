// On phones the links in the top bar fold behind a menu button. Without this script they stay in the bar.
(() => {
  const bar = document.querySelector(".bar");
  const button = bar.querySelector(".menu-btn");
  const nav = bar.querySelector("nav");
  const compact = matchMedia("(max-width: 860px), (max-height: 520px)");
  const isOpen = () => bar.classList.contains("open");
  // Dims the page behind the open menu. A tap on it only closes the menu.
  const shade = document.createElement("div");
  shade.className = "shade";
  bar.before(shade);
  shade.addEventListener("click", () => set(false));
  function set(open) {
    if (open) from = scrollY;
    bar.classList.toggle("open", open);
    shade.classList.toggle("on", open);
    button.setAttribute("aria-expanded", open);
  }
  button.addEventListener("click", () => set(!isOpen()));
  bar.addEventListener("click", (event) => {
    if (event.target.closest("a")) set(false);
  });
  function closeOutside(event) {
    if (isOpen() && !bar.contains(event.target)) set(false);
  }
  document.addEventListener("focusin", closeOutside);
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || !isOpen()) return;
    set(false);
    button.focus();
  });
  // Close the menu once the reader has clearly moved on.
  let from = 0;
  addEventListener("scroll", () => {
    if (!isOpen()) from = scrollY;
    else if (Math.abs(scrollY - from) > 120) set(false);
  }, { passive: true });
  // The browser drops focus from a control that disappears when the window changes size.
  let last = null;
  bar.addEventListener("focusin", (event) => { last = event.target; });
  document.addEventListener("focusin", (event) => { if (!bar.contains(event.target)) last = null; });
  document.addEventListener("pointerdown", (event) => { if (!bar.contains(event.target)) last = null; });
  compact.addEventListener("change", () => {
    set(false);
    if (compact.matches && nav.contains(last)) button.focus();
    else if (!compact.matches && last === button) nav.querySelector("a").focus();
  });
})();
