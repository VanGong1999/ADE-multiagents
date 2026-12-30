import {describe,expect,it,vi} from "vitest";
import {refusedFile,checkFile, duplicateFiles, matchingPlans, nameCollisions} from "./uploadCheck";

function check(name:string,head:string) {
  const data=new Blob([Uint8Array.from(head,c=>c.charCodeAt(0))]);
  return checkFile({name,size:data.size,slice:data.slice.bind(data)});
}

describe("local upload checks",()=>{
  it.each([[".PDF","%PDF-"],[".png","\x89PNG\r\n\x1a\n"],[".JPG","\xff\xd8\xff"],
    [".jpeg","\xff\xd8\xff"],[".tif","II*\0"],[".tiff","MM\0*"],[".webp","RIFFabcdWEBP"],
    [".bmp","BM"+"\0".repeat(12)+"(\0\0\0"]])("accepts %s",async (ext,head)=>{
    expect(await check("doc"+ext,head)).toBeNull();
  });
  it("identifies empty, renamed, corrupt and unsupported files",async()=>{
    expect(await check("a.jpg","")).toBe("empty");
    expect(await check("a.png","%PDF-")).toEqual({actual:"PDF"});
    expect(await check("a.bmp","BM"+"\0".repeat(16))).toBe("unknown");
    expect(await check("a.webp","RIFFabcdWAVE")).toBe("unknown");
    expect(await check("a.docx","PK")).toBe("extension");
    expect(await check("a.constructor","%PDF-")).toBe("extension");
  });
  it("only asks for the first 18 bytes and handles an inaccessible disk",async()=>{
    const slice=vi.fn(()=>{throw new Error("unmounted");});
    expect(await checkFile({name:"a.pdf",size:20000000,slice})).toBe("unreadable");
    expect(slice).toHaveBeenCalledWith(0,18);
  });
});

describe("content duplicates", () => {
  it("checks the final byte across chunks and retains the first occurrence", async () => {
    const block = new Uint8Array(256 * 1024);
    const files = ["a","b","b","a","a"].map(last => new Blob([block,last]));
    const result = await duplicateFiles(files, new AbortController().signal);
    expect([...result]).toEqual([[2,1],[3,0],[4,0]]);
  });
  it("skips singleton sizes and aborts without reading a second chunk", async () => {
    const controller = new AbortController();
    const one = new Blob(["one"]);
    const singleton = vi.spyOn(one, "slice");
    const large = new Blob([new Uint8Array(300000)]);
    const read = large.slice.bind(large);
    const chunks = vi.spyOn(large, "slice").mockImplementation((start, end) => {
      controller.abort();
      return read(start, end);
    });
    const result = await duplicateFiles([one,large,large], controller.signal);
    expect(result.size).toBe(0);
    expect(singleton).not.toHaveBeenCalled();
    expect(chunks).toHaveBeenCalledTimes(2);
  });
});

it.each(["DOCX","xlsx","pptx"])("requires an enabled converter and a ZIP signature for %s",async ext=>{
  const file = (header:string) => {
    const data=new Blob([header]);
    return {name:"report."+ext,size:data.size,slice:data.slice.bind(data)};
  };
  expect(await checkFile(file("PK\x03\x04"))).toBe("office");
  expect(await checkFile(file("PK\x03\x04"),true)).toBeNull();
  expect(await checkFile(file("%PDF-"),true)).toEqual({actual:"PDF"});
});

describe("removable copies",()=>{
  it("keeps the earliest member of each plan within each byte group",()=>{
    const groups=new Map([[1,0],[2,0],[3,0],[5,4],[6,4],[7,4]]);
    const plans=["auto","invoice","invoice","auto","auto","invoice","auto","invoice"];
    expect([...matchingPlans(groups,plans)]).toEqual([[2,1],[3,0],[6,4],[7,5]]);
  });
  it("never removes an unresolved plan or uses it to stand in for a valid plan",()=>{
    const groups=new Map([[1,0],[2,0],[3,0]]);
    expect([...matchingPlans(groups,[null,null,"auto","auto"])]).toEqual([[3,2]]);
    expect(matchingPlans(new Map(),["auto","auto"]).size).toBe(0);
  });
});

it("distinguishes name collisions from byte matches and unavailable comparisons",()=>{
  const names=["Café.PDF","other.pdf","Cafe\u0301.pdf"];
  expect(nameCollisions(names,null).get(0)).toEqual({position:1,total:2,different:false});
  expect(nameCollisions(names,new Map([[2,0]])).get(2)?.different).toBe(false);
  expect(nameCollisions(names,new Map()).get(2)).toEqual({position:2,total:2,different:true});
  expect(nameCollisions(names,new Map()).has(1)).toBe(false);
});

it("skips only definitive per-file refusals during serial upload",()=>{
  expect(refusedFile(413,"FILE_TOO_LARGE")).toBe("oversize");
  expect(refusedFile(415,"OFFICE_UNAVAILABLE")).toBe("office");
  expect(refusedFile(415,"MEDIA_MISMATCH")).toBe("unknown");
  expect(refusedFile(415,"UNSUPPORTED_MEDIA")).toBe("unknown");
  for(const status of [0,401,403,409,429,500,503])expect(refusedFile(status,"FILE_TOO_LARGE")).toBeNull();
  expect(refusedFile(413,"UNKNOWN")).toBeNull();
});
