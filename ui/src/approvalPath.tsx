/** Mark a literal filename only when the surrounding text identifies a whole path. */
export function approvalPath(text: string, path?: string) {
  if (path) {
    let at = text.indexOf(path);
    while (at !== -1) {
      const before = text.slice(0, at);
      const after = text.slice(at + path.length);
      const left = !before || /[\s(`"'“‘]$/.test(before);
      const right = !after || /^[\s)`"'”’,;:!?]/.test(after) || /^\.(?:\s|$)/.test(after);
      // Bare names such as "a" and "it" are also ordinary words. Require an
      // explicit file operation, quotation, or the complete label for those.
      const named = /[^\p{L}\p{N}]/u.test(path) || text === path ||
        /[`"'“‘]$/.test(before) && /^[`"'”’]/.test(after) ||
        /(?:^|\s)(?:create|edit|save|update|rename|delete|remove|read|open|write)\s$/i.test(before) &&
          (!after || /^ in /.test(after));
      if (left && right && named) return {matched:true, content:<>{before}<code>{path}</code>{after}</>};
      at = text.indexOf(path, at + 1);
    }
  }
  return {matched:false, content:text};
}
