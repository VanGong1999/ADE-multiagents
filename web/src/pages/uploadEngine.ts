import type { Engine } from "../api/types";

export type TextLayer = "profile" | "auto" | "verify" | "off";
export const pair = ["E01", "E02"];

export function localChoices(engines: Engine[]) {
  return engines.filter(e => (e.kind === "local_cli" || e.kind==="local_http") && e.enabled_in_profile &&
    e.dispatchable && e.provider_loaded && e.input_scope !== "pinned_pdf_pages" &&
    (e.kind==="local_http" || e.id === "E04" || e.id === "E10" || e.id === "E09" || (e.id === "E01" && e.input_scope === "local_raster")));
}

export function capabilities(engines: Engine[], choice: string) {
  const real = engines.filter(e => e.kind !== "fixture" && e.kind!=="local_http" && e.input_scope !== "local_raster")
    .sort((a,b) => Number(b.default) - Number(a.default));
  const selected = choice ? engines.find(e => e.id === choice) : engines.find(e => e.default);
  const hasPair = pair.every(id => real.some(e => e.id === id));
  const glmScope = real.find(e => e.id === "E02" && e.input_scope === "pinned_pdf_pages");
  const scopedGlm = !!glmScope;
  const pinnedDpi = String(glmScope?.pinned_dpi ?? 200);
  const hasMobile = real.some(e=>e.id==="E10");
  const scopedMobile = scopedGlm && hasMobile;
  // Ordinary local routing must never silently include a scoped GLM reader.
  const compareReaders = scopedMobile ? ["E09","E02"].flatMap(id=>real.filter(e=>e.id===id)) : real.slice(0,2);
  const dynamicReaders = scopedMobile ? real.filter(e=>e.id==="E09" || e.id==="E10") : real;
  const mobileGlm = choice==="mobile-glm";
  const priceBands = real.some(e => e.id === "E02" && e.price_bands);
  const pinnedPdf = scopedGlm && (mobileGlm || choice==="multi" || choice==="E02" || (choice==="dynamic" && !scopedMobile));
  const basic = selected?.input_scope === "local_raster";
  const rasterOnly = choice === "pair" || choice==="duo" || selected?.kind==="local_http" || pinnedPdf || basic;
  const cpuMobile = !pinnedPdf && (selected?.id==="E10" || (hasMobile && ["dynamic","multi"].includes(choice)));
  const cpuOnly = (selected?.id === "E09" && selected.scan_options !== false) ||
    (cpuMobile && (selected ? selected.scan_options!==false : dynamicReaders.some(e=>["E09","E10"].includes(e.id) && e.scan_options!==false)));
  const scanOptions = cpuOnly || !!(selected?.kind==="local_http" && selected.scan_options) || !!(selected?.kind==="local_cli" && selected.scan_options &&
    (selected.id==="E04" || basic));
  const canOrient = scanOptions && !cpuMobile;
  const canReread = selected?.id === "E09" || (selected?.id==="E10" && selected.scan_options!==false) || (choice === "dynamic" || choice === "multi") &&
    (choice === "multi" ? compareReaders : dynamicReaders).some(e => e.id === "E09");
  return {real, selected, cpuMobile, canOrient, compareReaders, dynamicReaders, scopedMobile, mobileGlm, glmScope, pinnedDpi, hasPair, scopedGlm, priceBands, pinnedPdf, basic, rasterOnly,
    cpuOnly, scanOptions, canReread, mobile: selected?.id === "E04" || selected?.kind==="local_http" || choice==="duo" || basic};
}

type Settings = {
  engine: string; duo?:string[]; mode: string; language: string; template: string; textLayer?: TextLayer;
  skipRepair?:boolean; parallelPages?:boolean; resolution: string; pairDpi: string; deskew: boolean; recovery: boolean; orientation: boolean;
};
type Input = {
  pdf: boolean; dpiChoice?: string; engineChoice?: string; schemaChoice: string | null;
  languageChoice: string | null; textLayer?: TextLayer;
};

// On a trusted native PDF, "auto" may return only PDF_TEXT even in audit mode.
// Default explicit two-engine audits to verification. Never change a user's policy.
export function defaultLayer(choice: string): TextLayer {
  return choice === "multi" ? "verify" : "profile";
}

// Resolve once per file. The preview, retry fingerprint and multipart request use the same values.
export function filePlan(engines: Engine[], batch: Settings, row: Input) {
  const choice = row.engineChoice ?? batch.engine;
  const caps = capabilities(engines, choice);
  const { selected, mobile, rasterOnly, cpuOnly, scanOptions, pinnedPdf, canReread, hasPair } = caps;
  const unavailable = row.engineChoice !== undefined &&
    !localChoices(engines).some(e => e.id === row.engineChoice);
  const selection = row.schemaChoice ?? batch.template;
  const submittedLanguage = mobile ? "auto" : row.languageChoice ?? batch.language;
  const submittedLayer: TextLayer | undefined = row.pdf ?
    (rasterOnly ? "off" : row.textLayer ?? batch.textLayer ?? defaultLayer(choice)) : undefined;
  const maySkipAudit = choice === "multi" && (submittedLayer === "profile" || submittedLayer === "auto");
  const localPdf = row.pdf && !!selected && localChoices(engines).includes(selected);
  const dpiOverride = localPdf ? row.dpiChoice : undefined;
  let submittedDpi: string | undefined;
  if (row.pdf) {
    if (pinnedPdf) submittedDpi = caps.pinnedDpi;
    else if (choice === "pair") submittedDpi = batch.pairDpi;
    else if (dpiOverride) submittedDpi = dpiOverride;
    else if (batch.resolution === "adaptive") submittedDpi = canReread && !batch.skipRepair ? "adaptive" : "200";
    else if (batch.resolution !== "auto") submittedDpi = batch.resolution;
    else submittedDpi = cpuOnly && ["auto","purchase_receipt"].includes(selection) &&
      ["auto","chi_sim"].includes(submittedLanguage) ? "250" : "200";
  }
  const options: Record<string, unknown> = {mode: batch.mode, languages: submittedLanguage};
  if (batch.skipRepair) options.repair = "off";
  if (scanOptions && (batch.deskew || batch.recovery)) options.deskew = true;
  if (scanOptions && batch.recovery) options.scan_recovery = true;
  if (caps.canOrient && batch.orientation) options.auto_orient = true;
  if (submittedLayer && submittedLayer !== "profile") options.native_text = submittedLayer;
  if(choice==="duo"){
    options.engines=batch.duo;
    options.native_text="off";
    options.mode="audit";
  } else if (choice === "pair") {
    options.engines = pair;
    options.native_text = "off";
    options.mode = "accurate";
  } else if (caps.mobileGlm) {
    options.engines = ["E10","E02"];
    options.mode = "audit";
    options.native_text = "off";
    options.dpi = Number(caps.pinnedDpi);
  } else if (choice === "dynamic") {
    options.engines = caps.dynamicReaders.map(e=>e.id);
  } else if (choice === "multi") {
    options.engines = caps.compareReaders.map(e=>e.id);
    options.mode = "audit";
  } else if (choice) options.engines = [choice];
  if (batch.parallelPages && row.pdf && selected?.page_parallelism===2) options.page_parallelism=2;
  if (submittedDpi === "adaptive") options.high_res_roi = true;
  else if (submittedDpi && (dpiOverride || rasterOnly || submittedDpi !== "200" || batch.resolution === "200"))
    options.dpi = Number(submittedDpi);
  const badPair=choice==="duo" && (batch.duo?.length!==2 || new Set(batch.duo).size!==2 ||
    !batch.duo.every(id=>localChoices(engines).some(e=>e.id===id)));
  const invalid = unavailable || badPair || (choice.startsWith("X_")&&!selected) || (choice === "pair" && !hasPair) ||
    (choice==="dynamic" && caps.dynamicReaders.length<2) || (choice==="multi" && caps.compareReaders.length<2) ||
    (caps.mobileGlm && !caps.scopedMobile);
  return { canOrient:caps.canOrient, maySkipAudit, basic: caps.basic, scanOptions, localPdf, selection, submittedLanguage, submittedLayer, submittedDpi, options, invalid,
    mobile, rasterOnly, submittedEngine: selected?.name ?? (options.engines as string[] | undefined)?.join(" + ") };
}
