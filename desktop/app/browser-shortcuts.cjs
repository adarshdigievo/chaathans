function browserShortcut(input) {
  if (input.type !== 'keyDown' || input.isAutoRepeat) return null;
  const key=(input.key || '').toLowerCase();
  if ((input.control || input.meta) && !input.alt) {
    if (key==='l') return 'address';
    if (key==='r') return 'reload';
    if (key==='[') return 'back';
    if (key===']') return 'forward';
  }
  if (input.alt && !input.control && !input.meta && ['arrowleft','left'].includes(key)) return 'back';
  if (input.alt && !input.control && !input.meta && ['arrowright','right'].includes(key)) return 'forward';
  return null;
}
module.exports={browserShortcut};
