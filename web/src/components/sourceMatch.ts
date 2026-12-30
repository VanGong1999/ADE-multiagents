import type { Page } from "../api/types";
import { transcriptRows } from "./evidenceIndex";

export type TextMatch = {page:number; atom_id:string; before:string; match:string; after:string};
export type SourceSelection = {
  jobId:string; documentId:string; revision:number; filename:string; hit:TextMatch;
};
export type SourcePage = {
  document_id:string; revision:number; page:Page;
  image:{artifact_id:string|null; width_px:number; height_px:number; coordinate_space:string};
};

export function selectionKey({jobId,revision,hit}:SourceSelection) {
  return JSON.stringify([jobId,revision,hit.page,hit.atom_id]);
}

export function resolveSource(selection:SourceSelection, data:SourcePage) {
  const {hit,documentId,revision}=selection;
  const {page,image}=data;
  if (data.document_id!==documentId || data.revision!==revision || page.page_index!==hit.page ||
      page.outcome==="failed" || !image?.artifact_id || image.artifact_id!==page.render_artifact_id ||
      image.coordinate_space!=="original_render_px" || image.width_px!==page.width_px ||
      image.height_px!==page.height_px || !(page.width_px>0 && page.height_px>0)) return null;

  const atom=transcriptRows(page).find(a=>a.atom_id===hit.atom_id && a.page_index===hit.page);
  if (!atom?.text || !hit.match || !atom.text.includes(hit.match)) return null;
  const kind=atom.kind==="block" || atom.kind==="cell" ? atom.kind : "line";
  const loc=atom.localization;
  const polygon=atom.polygon;
  if ((loc==="native" || loc==="aligned" || loc==="estimated") && polygon && polygon.length>=3 &&
      polygon.every(([x,y])=>x>=0 && y>=0 && x<=page.width_px && y<=page.height_px)) {
    return {kind,localization:loc,polygon} as const;
  }
  return {kind,localization:"unavailable",polygon:null} as const;
}
