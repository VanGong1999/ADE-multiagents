// Mirror intake.validate for a fast local warning. The server always validates the original bytes.
const formats = {pdf:"PDF",png:"PNG",jpg:"JPEG",jpeg:"JPEG",tif:"TIFF",tiff:"TIFF",webp:"WebP",bmp:"BMP"} as const;
export const acceptedFiles = Object.keys(formats).map(s => "." + s).join(",");
export const officeFiles = ".docx,.xlsx,.pptx";
export const isOffice = (name: string) => /\.(docx|xlsx|pptx)$/i.test(name);
export type FileIssue = "office" | "empty" | "extension" | "unknown" | "unreadable" | "oversize" | {actual:string};

function identify(bytes:Uint8Array) {
  const head=String.fromCharCode(...bytes.subarray(0,18));
  if (head.startsWith("%PDF-")) return "PDF";
  if (head.startsWith("\x89PNG\r\n\x1a\n")) return "PNG";
  if (head.startsWith("\xff\xd8\xff")) return "JPEG";
  if (head.startsWith("II*\x00") || head.startsWith("MM\x00*")) return "TIFF";
  if (head.startsWith("RIFF") && head.slice(8,12)==="WEBP") return "WebP";
  if (head.startsWith("BM") && bytes.length>=18 &&
      [12,40,52,56,108,124].includes(new DataView(bytes.buffer,bytes.byteOffset,18).getUint32(14,true))) return "BMP";
  return null;
}

export async function checkFile(file:Pick<File,"size"|"name"|"slice">, office=false):Promise<FileIssue|null> {
  if (!file.size) return "empty";
  const dot=file.name.lastIndexOf(".");
  const ext=file.name.slice(dot+1).toLowerCase();
  const convertible = isOffice(file.name);
  if(dot<=0 || (!convertible && !Object.hasOwn(formats,ext))) return "extension";
  try {
    const bytes = new Uint8Array(await file.slice(0,18).arrayBuffer());
    if (convertible && String.fromCharCode(...bytes.subarray(0,4)) === "PK\x03\x04") return office ? null : "office";
    if (convertible && !office) return "extension";
    const actual=identify(bytes);
    if (!actual) return "unknown";
    return formats[ext as keyof typeof formats]===actual ? null : {actual};
  } catch {
    return "unreadable";
  }
}

// Compare only same-size candidates, serially. Keep at most two chunks in flight,
// including on non-HTTPS intranet installations without Web Crypto.
export async function duplicateFiles(files: readonly Blob[], signal: AbortSignal) {
  const originals = new Map<number, number[]>();
  const copies = new Map<number, number>();
  const chunk = 256 * 1024;
  for (const [index, file] of files.entries()) {
    if (signal.aborted) break;
    if (!file.size) continue;
    const candidates = originals.get(file.size) ?? [];
    candidate: for (const first of candidates) {
      for (let start = 0; start < file.size; start += chunk) {
        if (signal.aborted) return copies;
        const end = Math.min(file.size, start + chunk);
        const read = async (f: Blob) => new Uint8Array(await f.slice(start, end).arrayBuffer());
        const [a, b] = await Promise.all([read(file), read(files[first]!)]);
        if (a.length !== end - start || b.length !== end - start) throw Error("short file read");
        for (let i = 0; i < a.length; i++) if (a[i] !== b[i]) continue candidate;
      }
      copies.set(index, first);
      break;
    }
    if (!copies.has(index)) candidates.push(index);
    originals.set(file.size, candidates);
  }
  return copies;
}

// Byte equality is necessary but not sufficient. An explicit override must survive
// a later change to the batch defaults, even if the submitted options match today.
export function matchingPlans(copies:ReadonlyMap<number,number>, plans:readonly (string|null)[]) {
  const first = new Map<string,number>();
  const redundant = new Map<number,number>();
  plans.forEach((plan,index)=>{
    if (plan===null) return;
    const group=copies.get(index)??index;
    const key=JSON.stringify([group,plan]);
    const original=first.get(key);
    if (original===undefined) first.set(key,index);
    else redundant.set(index,original);
  });
  return redundant;
}

// A name is only a display hint. Unavailable byte comparisons must never
// produce a claim that two similarly named files have different contents.
export function nameCollisions(names:readonly string[], copies:ReadonlyMap<number,number>|null) {
  const groups=new Map<string,number[]>();
  names.forEach((name,index)=>{
    const key=name.normalize("NFC").toLowerCase();
    const indices=groups.get(key)??[];
    indices.push(index);
    groups.set(key,indices);
  });
  const labels=new Map<number,{position:number;total:number;different:boolean}>();
  for(const indices of groups.values()){
    if(indices.length<2) continue;
    const different=copies!==null && new Set(indices.map(i=>copies.get(i)??i)).size>1;
    indices.forEach((i,offset)=>labels.set(i,{position:offset+1,total:indices.length,different}));
  }
  return labels;
}

// Only these explicit intake refusals prove that this file created no job.
// An ambiguous transport error must still go through receipt reconciliation.
export function refusedFile(status:number, code:string):FileIssue|null {
  if (status===413 && code==="FILE_TOO_LARGE") return "oversize";
  if (status!==415) return null;
  if (code==="OFFICE_UNAVAILABLE") return "office";
  if (code==="MEDIA_MISMATCH" || code==="UNSUPPORTED_MEDIA") return "unknown";
  return null;
}
