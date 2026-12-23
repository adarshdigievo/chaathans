import { useLayoutEffect, type RefObject } from "react";

/** The new-chat composer is centered, so viewport height alone overestimates
 * the space between a trigger and the workspace tabs. */
export function useComposerPopup(panel: RefObject<HTMLElement | null>, open: boolean) {
  useLayoutEffect(() => {
    const popup = panel.current;
    const anchor = popup?.parentElement;
    const pane = anchor?.closest(".chat-view");
    if (!open || !popup || !anchor || !pane) return;

    function measure() {
      if (!popup || !anchor || !pane) return;
      const bounds = pane.getBoundingClientRect();
      const trigger = anchor.getBoundingClientRect();
      const above = trigger.top - Math.max(0, bounds.top) - 10;
      const below = Math.min(innerHeight, bounds.bottom) - trigger.bottom - 10;
      const flip = above < 100 && below > above;
      popup.toggleAttribute("data-below", flip);
      popup.style.setProperty("--popup-space", Math.max(0, flip ? below : above) + "px");
    }

    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(pane);
    observer.observe(anchor);
    const wrap = anchor.closest(".compose-wrap");
    if (wrap) observer.observe(wrap);
    pane.addEventListener("scroll", measure);
    return () => {
      observer.disconnect();
      pane.removeEventListener("scroll", measure);
    };
  }, [open, panel]);
}
