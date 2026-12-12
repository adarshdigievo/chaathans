(() => {
  const links = [...document.querySelectorAll(".waypoints a")];
  const tracking = new IntersectionObserver(
    (entries) => {
      for (const entry of entries) {
        if (!entry.isIntersecting) continue;
        for (const link of links) {
          if (link.hash === "#" + entry.target.id) link.setAttribute("aria-current", "location");
          else link.removeAttribute("aria-current");
        }
      }
    },
    { rootMargin: "0px", threshold: 0.5 },
  );
  document.querySelectorAll(".scene").forEach((el) => tracking.observe(el));
})();
