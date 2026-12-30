import {execFileSync,spawn} from "node:child_process";
import {mkdtempSync,readFileSync,rmSync} from "node:fs";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {expect,test} from "@playwright/test";

test("keep the ADE screen on the original listener across worker loss and read-only recovery",async({page},info)=>{
  const root=mkdtempSync(join(tmpdir(),"ade-supervised-"));
  const env={PATH:"/usr/bin:/bin",HOME:root,TMPDIR:root,OMNIOCR_PRIVATE_TMP:"1",OMNIOCR_WEB_DIST:join(process.cwd(),"dist")};
  const py="../.venv/bin/python";
  const cli=["-m","omniocr.cli.main"];
  const run=(args:string[])=>execFileSync(py,args,{env,encoding:"utf8",timeout:20000});
  try {
    run([...cli,"workspace","init","--var",root]);
    const key=readFileSync(join(root,"cli/api_key"),"utf8").trim();
    const id=run(["-c",`
from pathlib import Path
from io import BytesIO
from sys import argv
from omniocr.app_context import build_context
from omniocr.identity.service import IdentityService
from omniocr.pipeline.queue import WorkQueue
from omniocr.data_factory.synth import generate
root=Path(argv[1])
ctx=build_context(root, profile="cpu")
scope=IdentityService(ctx.db).authenticate((root/"cli/api_key").read_text().strip())
doc=generate(121503,pages=1)
job=ctx.intake.submit(scope,"equipment.pdf",BytesIO(doc.pdf),"supervisor-web-121",
    {"engines":["E09"],"native_text":"auto","schema":{"template":"purchase_contract"}})
assert WorkQueue(ctx.db,"private-first-worker",lease_seconds=23).claim().job_id==job.job_id
ctx.db.dispose()
print(job.job_id)
`,root]).trim();
    const proc=spawn(py,[...cli,"serve","--var",root,"--supervise"],{env,detached:true});
    const stopped=new Promise<number|null>(resolve=>proc.once("exit",resolve));
    let stdout="",events="";
    proc.stdout.on("data",chunk=>{stdout+=String(chunk);});
    proc.stderr.on("data",chunk=>{events+=String(chunk);});
    const workers=()=>events.split("\n").filter(line=>line.includes('"event": "service_spawn"') && line.endsWith("}"))
      .map(line=>Number(JSON.parse(line).worker));
    try {
      await expect.poll(()=>stdout.trim().endsWith("}")).toBe(true);
      const base=String(JSON.parse(stdout).listening);
      expect(base).toMatch(/^http:\/\/127\.0\.0\.1:\d+$/);
      await expect.poll(async()=>fetch(base+"/api/v1/health/ready").then(r=>r.status).catch(()=>0)).toBe(200);
      await page.goto(base+"/app/");
      await page.locator("#api-key").fill(key);
      await page.locator("form button[type=submit]").click();
      await expect(page.locator("header.topbar")).toBeVisible();
      const path="/api/v1/jobs/"+id;
      let replica=false, writes=0, subscriptions=0;
      page.on("request",r=>{
        const url=new URL(r.url());
        if (r.method()==="POST" && url.pathname==="/api/v1/jobs") writes++;
        if (url.pathname===path+"/events") subscriptions++;
      });
      await page.route("**"+path,route=>{
        if (!replica) return route.continue();
        replica=false;
        return route.fulfill({status:503,json:{code:"DATABASE_READ_ONLY",details:{retry_after_s:2}}});
      });
      const url=base+"/app/#/jobs/"+id+"/timeline";
      await page.goto(url);
      const lease=page.locator(".active-lease");
      await expect(lease.locator("time")).toHaveCount(1);
      await expect.poll(()=>subscriptions).toBeGreaterThan(0);
      await page.getByRole("button",{name:"中文"}).click();
      await lease.locator("header button").click();
      await expect(lease.locator("header button")).toBeEnabled();
      await lease.evaluate(el=>el.scrollIntoView({block:"center"}));
      await page.screenshot({path:info.outputPath("lease.png"),animations:"disabled"});
      const child=workers()[0]!;
      expect(child).toBeGreaterThan(1);
      expect(proc.exitCode).toBeNull();
      expect(readFileSync("/proc/"+child+"/status","utf8")).toMatch(new RegExp("PPid:\\s+"+proc.pid+"\\s"));
      replica=true;
      process.kill(child,"SIGKILL");
      await expect(page.locator(".stream-recovery")).toContainText("数据库当前只读");
      await expect(lease).toHaveCount(0);
      await expect.poll(()=>workers().length).toBe(2);
      await expect(lease).toBeVisible();
      await expect.poll(()=>subscriptions).toBeGreaterThan(1);
      await expect(page.locator('.wb-head .status[data-value="succeeded"]')).toBeVisible({timeout:60000});
      await expect(lease).toHaveCount(0);
      await expect(page.locator(".ade-takeover")).toBeVisible();
      expect(page.url()).toBe(url);
      expect(writes).toBe(0);
      expect(JSON.parse(stdout).listening).toBe(base);
    } finally {
      if (proc.exitCode===null) proc.kill("SIGTERM");
      const timer=setTimeout(()=>{if(proc.pid && proc.exitCode===null)process.kill(-proc.pid,"SIGKILL");},32000);
      try {expect(await stopped).toBe(0);} finally {clearTimeout(timer);}
    }
  } finally {rmSync(root,{recursive:true,force:true});}
});

test("refresh the OCR lease after a heartbeat without inventing a duration or changing attempts",async({page},info)=>{
  const root=mkdtempSync(join(tmpdir(),"ade-heartbeat-"));
  const env={PATH:"/usr/bin:/bin",HOME:root,TMPDIR:root,OMNIOCR_PRIVATE_TMP:"1",OMNIOCR_WEB_DIST:join(process.cwd(),"dist")};
  const py="../.venv/bin/python";
  const cli=["-m","omniocr.cli.main"];
  try {
    execFileSync(py,[...cli,"workspace","init","--var",root],{env,timeout:20000});
    const key=readFileSync(join(root,"cli/api_key"),"utf8").trim();
    // A separate worker holds a short lease and renews it after the first read.
    const worker=spawn(py,["-u","-c",`
from pathlib import Path
from io import BytesIO
from sys import argv
from datetime import timedelta
from omniocr.app_context import build_context
from omniocr.identity.service import IdentityService
from omniocr.data_factory.invoice import generate_invoice
root=Path(argv[1])
ctx=build_context(root,profile="cpu")
scope=IdentityService(ctx.db).authenticate((root/"cli/api_key").read_text().strip())
doc=generate_invoice(121564,rows=8)
job=ctx.intake.submit(scope,"delivery.pdf",BytesIO(doc.pdf),"heartbeat-web-121",
    {"engines":["E09"],"native_text":"off","schema":{"template":"vat_invoice"}})
runner=ctx.runner("preview-worker")
import time
for _ in range(80):
    lease=runner.q.claim()
    if lease is None:
      time.sleep(.05)
    elif lease.stage=="recognize":
      break
    else:
      runner.execute(lease)
else:
    raise RuntimeError("recognition lease unavailable")
runner.q.lease=timedelta(seconds=10)
assert runner.q.heartbeat(lease)
print(job.job_id)
assert input()=="renew"
runner.q.lease=timedelta(seconds=55)
assert runner.q.heartbeat(lease)
ctx.db.dispose()
`,root],{env});
    const finished=new Promise<number|null>(resolve=>worker.once("exit",resolve));
    let id="";
    worker.stdout.on("data",chunk=>{id+=String(chunk);});
    let failure="";
    worker.stderr.on("data",chunk=>{failure+=String(chunk);});
    try {
      await expect.poll(()=>worker.exitCode!==null || id.trim().startsWith("job_")).toBe(true);
      expect(worker.exitCode,failure.slice(-450)).toBeNull();
      expect(id.trim()).toMatch(/^job_/);
      const proc=spawn(py,[...cli,"serve","--var",root],{env});
      const stopped=new Promise<number|null>(resolve=>proc.once("exit",resolve));
      let stdout="";
      proc.stdout.on("data",chunk=>{stdout+=String(chunk);});
      proc.stderr.resume();
      try {
        await expect.poll(()=>stdout.trim().endsWith("}")).toBe(true);
        const base=String(JSON.parse(stdout).listening);
        await expect.poll(async()=>fetch(base+"/api/v1/health/ready").then(r=>r.status).catch(()=>0)).toBe(200);
        await page.goto(base+"/app/");
        await page.locator("#api-key").fill(key);
        await page.locator("form button[type=submit]").click();
        await expect(page.locator("header.topbar")).toBeVisible();
        await page.getByRole("button",{name:"中文"}).click();
        await page.goto(base+"/app/#/jobs/"+id.trim()+"/timeline");
        const clock=page.locator(".active-lease time");
        await expect(clock).toBeVisible({timeout:7500});
        const first=await clock.getAttribute("datetime");
        expect(first).toBeTruthy();
        worker.stdin.end("renew\n");
        expect(await finished).toBe(0);
        await expect(clock).not.toHaveAttribute("datetime",first!,{timeout:16000});
        await expect(clock).toBeVisible();
        await expect(page.locator(".active-lease")).toContainText("第 1 次执行");
        await expect(page.locator(".timeline-details")).not.toContainText(/-\d+ ms/);
        await page.screenshot({path:info.outputPath("heartbeat.png"),animations:"disabled"});
      } finally {
        if (proc.exitCode===null) proc.kill();
        const timer=setTimeout(()=>proc.kill("SIGKILL"),15000);
        try {await stopped;} finally {clearTimeout(timer);}
      }
    } finally {
      if (worker.exitCode===null) worker.kill();
      await finished;
    }
  } finally {rmSync(root,{recursive:true,force:true});}
});
