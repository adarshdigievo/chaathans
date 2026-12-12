const source = document.querySelector("#source");
const preview = document.querySelector("#preview");
const selection = document.querySelector("#selection");
const save = document.querySelector("#save");
let snapshot;
async function captureTab() {
  const [tab] = await chrome.tabs.query({active:true, currentWindow:true});
  const url = new URL(tab.url);
  if (!["https:","http:"].includes(url.protocol) || url.username || url.password) throw new Error();
  const image = await chrome.tabs.captureVisibleTab(tab.windowId, {format:"jpeg",quality:78});
  const [current] = await chrome.tabs.query({active:true, windowId:tab.windowId});
  if (current?.id !== tab.id || current.url !== tab.url || image.length > 3800000) throw new Error();
  try {
    const [{result}] = await chrome.scripting.executeScript({
      target:{tabId:tab.id},func:() => ({url:location.href,selection:window.getSelection()?.toString().slice(0,8000)})
    });
    if (result?.url === tab.url) selection.value = result.selection || "";
  } catch { /* The user can still review the image when text is unavailable. */ }
  snapshot={format:"chaathans.tab.v1",url:url.origin+url.pathname,title:tab.title || "Shared tab",
    capturedAt:new Date().toISOString(),image};
  source.textContent=snapshot.url;preview.src=image;preview.hidden=false;save.disabled=false;
}
save.addEventListener("click",()=>{
  if(!snapshot)return;
  const blob=new Blob([JSON.stringify({...snapshot,selection:selection.value})],{type:"application/json"});
  const file=URL.createObjectURL(blob);
  const link=document.createElement("a");link.href=file;link.download="shared-tab.chaathans-tab.json";link.click();
  setTimeout(()=>URL.revokeObjectURL(file),30000);
});
captureTab().catch(()=>{source.textContent="Open a regular website, then select Share tab again. The tab must stay active during capture.";});
