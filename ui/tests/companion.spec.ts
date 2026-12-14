import {test, expect} from "@playwright/test";
import {spawn} from "node:child_process";
import {once} from "node:events";
import {mkdtemp,mkdir,writeFile,readFile,rm} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {createInterface} from "node:readline";
import {fileURLToPath} from "node:url";

test("paired touch browser steers only on tap, reviews the exact file, and revalidates its scoped data",async ({browser, request}) => {
  const root=fileURLToPath(new URL("../../",import.meta.url));
  const dir=await mkdtemp(join(tmpdir(),"Chaathans-phone-"));
  const phone=await browser.newContext({viewport:{width:320,height:740},hasTouch:true,isMobile:true});
  const proc=spawn(join(root,process.platform==="win32"?".venv/Scripts/python.exe":".venv/bin/python"),[join(root,"tests/companion_ui_host.py"),join(dir,"host")],{stdio:["pipe","pipe","pipe"]});
  const lines=createInterface({input:proc.stdout}); const exit=once(proc,"exit");
  try {
    const [base]=await Promise.race([once(lines,"line"),exit.then(()=>{throw new Error("Fixture host did not start");})]);
    const owner=async (method:string,path:string,data={})=>{
      const result=await request.fetch(base+"/api"+path,{method,data,headers:{Authorization:"Bearer companion-test"}});
      expect(result.ok(),await result.text()).toBeTruthy(); return result.json();
    };
    const path=join(dir,"Pilot"); await mkdir(path);await writeFile(join(path,"choice.txt"),"before\n");
    const project=await owner("POST","/projects",{path});
    await writeFile(join(path,"api.json"),'{"type":"object"}');
    const watch=await owner("POST","/watches",{project_id:project.id,name:"Pilot API",path:"api.json"});
    await owner("PATCH","/watches/"+watch.id,{enabled:false});
    const chat=await owner("POST","/chats",{title:"Test pilot",provider:"fixture",project_id:project.id});
    const sent=await owner("POST","/chats/"+chat.id+"/messages",{content:"Hold this run for review."});
    const code=await owner("POST","/companions/pairings",{projects:[project.id]});
    const page=await phone.newPage();
    await page.goto(base+"/companion");
    await page.getByLabel("Pairing code").fill(code.code);
    await page.getByLabel("Device name").fill("Fixture phone");
    await page.getByRole("button",{name:"Pair",exact:true}).tap();
    await expect(page.getByText("This device can read this draft only.",{exact:false})).toBeVisible();
    const watches=page.getByRole("region",{name:"Watches"}).getByRole("region",{name:"Pilot"});
    await expect(watches.getByRole("heading",{name:"Pilot API",exact:true})).toBeVisible();
    await expect(watches.getByText("Paused",{exact:true})).toBeVisible();
    await expect(watches.getByRole("button")).toHaveCount(0);
    const devices=await owner("GET","/companions");
    await owner("PATCH","/companions/devices/"+devices.devices[0].id,{steer:true,approve:true});
    await page.reload();
    const review=page.getByRole("button",{name:"Review and decide"});
    await expect(review).toBeVisible();
    await expect(page.getByRole("button",{name:"Apply file edit"})).toHaveCount(0);
    const fetched=page.waitForResponse(r=>r.url().includes("/companion/api/approvals/")&&r.request().method()==="GET");
    await review.tap(); await fetched;
    const inspector=page.getByRole("dialog");
    await expect(inspector).toContainText("reviewed phone edit");
    await inspector.getByRole("button",{name:"Apply file edit"}).tap();
    await expect.poll(()=>readFile(join(path,"choice.txt"),"utf8")).toBe("reviewed phone edit\n");
    await page.getByRole("button",{name:/Test pilot/}).tap();
    const field=page.getByRole("textbox",{name:"Steer the running turn"});
    await expect(field).toBeVisible();
    // WebKit's inspector reports HTTP 200 for revalidation even when fetch receives 304.
    await page.evaluate(path => {
      const originalFetch = window.fetch;
      window.fetch = async (...args) => {
        const response = await originalFetch(...args);
        if (new URL(response.url).pathname === path && response.status === 304) {
          window.fetch = originalFetch;
          document.documentElement.dataset.chatRevalidated = "yes";
        }
        return response;
      };
    }, "/companion/api/chats/"+chat.id);
    await field.fill("first line"); await field.press("Enter");await field.pressSequentially("second line");
    await expect(field).toHaveValue("first line\nsecond line");
    await expect(page.locator("html")).toHaveAttribute("data-chat-revalidated","yes");
    const history=()=>owner("GET","/chats/"+chat.id);
    expect((await history()).messages.filter((m:{mode:string})=>m.mode==="steer")).toHaveLength(0);
    await page.getByRole("button",{name:"Steer",exact:true}).tap();
    await expect.poll(async()=>(await history()).messages.filter((m:{mode:string})=>m.mode==="steer").map((m:{content:string})=>m.content)).toEqual(["first line\nsecond line"]);
    await expect(page.locator("main")).toBeVisible();
    expect(await page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth)).toBeTruthy();
    await owner("POST","/runs/"+sent.run.id+"/cancel");
    await owner("DELETE","/companions/devices/"+devices.devices[0].id);
    await expect(page.getByRole("heading",{name:"Pair this browser"})).toBeVisible({timeout:9000});
  }finally{
    await phone.close();
    lines.close();
    proc.stdin.end();
    const stop = setTimeout(() => proc.kill(), 8000);
    try { await exit; } finally { clearTimeout(stop); }
    await rm(dir,{recursive:true,force:true,maxRetries:5});
  }
});
