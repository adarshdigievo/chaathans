(() => {
  const video = document.querySelector(".film video");
  const play = document.querySelector(".film button");

  // Keep native controls available if scripts don't load.
  video.controls = false;
  play.hidden = false;
  play.addEventListener("click", () => {
    play.hidden = true;
    video.controls = true;
    video.focus({ preventScroll: true });
    video.play().catch(() => {
      if (video.error) document.querySelector("details").open = true;
    });
  });
})();
