// The story page: a large play button, scene links that jump to a part of the film, and the audience.
(() => {
  const film = document.querySelector(".film");
  const video = film.querySelector("video");
  const play = film.querySelector(".play");
  const scenes = [...document.querySelectorAll("[data-time]")];
  // Without this script, the browser's own video controls stay on.
  video.controls = false;
  play.hidden = false;

  function start(time) {
    play.hidden = true;
    video.controls = true;
    if (time !== undefined) {
      if (video.readyState) video.currentTime = time;
      else video.addEventListener("loadedmetadata", () => { video.currentTime = time; }, { once: true });
    }
    video.focus({ preventScroll: true });
    video.play().catch(() => { if (video.error) document.querySelector(".words").open = true; });
  }
  play.addEventListener("click", () => start());
  for (const scene of scenes) {
    scene.addEventListener("click", (event) => {
      if (event.ctrlKey || event.metaKey || event.shiftKey) return;
      event.preventDefault();
      const box = film.getBoundingClientRect();
      if (box.top < 80 || box.bottom > innerHeight) film.scrollIntoView({ block: "center" });
      start(Number(scene.dataset.time));
    });
  }
  video.addEventListener("timeupdate", () => {
    const now = scenes.findLast((scene) => video.currentTime >= scene.dataset.time - 0.1);
    for (const scene of scenes) {
      if (scene === now) scene.setAttribute("aria-current", "true");
      else scene.removeAttribute("aria-current");
    }
  });

  // The audience looks at you until the film starts.
  try {
    const audience = window.Office.cinema(document.querySelector("#c"));
    video.addEventListener("play", () => audience.watch(1));
    video.addEventListener("pause", () => audience.watch(0));
    video.addEventListener("ended", () => audience.cheer());
  } catch (error) {
    console.info("Showing the page without 3D:", error.message);
    document.documentElement.classList.remove("room");
  }
})();
