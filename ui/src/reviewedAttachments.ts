const reviewed = /^\[Reviewed attachment\]\n([\s\S]*?)\n\[\/Reviewed attachment\]$/gm;
const draftFile = /^\[Chaathans draft file: ([\w-]+)\]$/m;
export const safeField = (text: string) => text.replace(/\[(?=\/?Reviewed attachment\]|Chaathans (?:image|draft file):)/gi, "［").trim();

export function reviewedBlocks(text: string) {
  return Array.from(text.matchAll(reviewed), match => ({
    raw:match[0], index:match.index!, body:match[1], title:match[1].split("\n",1)[0],
    fileKey:draftFile.exec(match[1])?.[1],
  }));
}
export function composeReviewed(prose: string, blocks: string[]) {
  return [prose, ...blocks].filter(part => part !== "").join("\n\n");
}
export function editableProse(text: string) {
  return text.replace(/(?:\n\n)?^\[Reviewed attachment\]\n[\s\S]*?\n\[\/Reviewed attachment\]$/gm, "");
}
export function bindReviewedFile(text: string, key: string) {
  return text.replace(/\n\[\/Reviewed attachment\]$/, "\n[Chaathans draft file: "+key+"]\n[/Reviewed attachment]");
}
export function replaceFileMarker(block: string, marker: string) {
  return block.replace(draftFile, () => marker);
}

// Earlier new-chat drafts stored screenshot metadata alongside a same-named
// local image. Pair each old block once, in attachment order.
export function restoreReviewedFiles(text: string, files: {key:string; file:File}[]) {
  const blocks=reviewedBlocks(text);
  const available=files.filter(f=>!blocks.some(b=>b.fileKey===f.key));
  let result=text;
  for(const block of blocks) {
    if(block.fileKey || /^(?:\[Chaathans image: |Image omitted\.$)/m.test(block.body) || !/^Source: /m.test(block.body)) continue;
    const stem=block.title.replace(/\.(png|jpe?g|webp)$/i,"").replace(/[<>:"/\\|?*\u0000-\u001f]/g," ").slice(0,80) || "Appshot";
    const index=available.findIndex(({file})=>file.name===stem+(file.type==="image/jpeg"?".jpg":".png") && file.type.startsWith("image/"));
    if(index===-1) continue;
    const [entry]=available.splice(index,1);
    result=result.replace(block.raw,()=>bindReviewedFile(block.raw,entry.key));
  }
  return result;
}
