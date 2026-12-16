const links = new WeakMap<HTMLElement, { target: HTMLElement; top: number }>();

/** An explicit jump can land at the temporary bottom before approvals arrive. */
export function holdingTranscriptPosition(viewport: HTMLElement) {
  const link = links.get(viewport);
  if (!link) return false;
  if (link.target === document.activeElement && viewport.scrollTop === link.top) return true;
  links.delete(viewport);
  return false;
}

/** Reveal a deep link without scrolling the sidebar, composer, or document. */
export function focusTranscriptTarget(target: HTMLElement, align: "start" | "center", revealThrough?: HTMLElement) {
  const viewport = target.closest<HTMLElement>(".transcript-scroll");
  if (!viewport) return;
  target.focus({preventScroll: true});
  const rect = target.getBoundingClientRect();
  const inset = align === "center" ? Math.max(0, (viewport.clientHeight - rect.height) / 2) : 0;
  const bounds = viewport.getBoundingClientRect();
  const start = rect.top - bounds.top - viewport.clientTop - inset;
  const end = revealThrough?.getBoundingClientRect().bottom;
  // Keep the beginning of a long report visible instead of skipping several screens.
  const overflow = end === undefined ? 0 : end - rect.top + 8 - viewport.clientHeight;
  viewport.scrollTop += start + (overflow > 0 && overflow < viewport.clientHeight / 2 ? overflow : 0);
  links.set(viewport, { target, top: viewport.scrollTop });
}
