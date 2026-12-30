import type {EvidenceReceipt} from "../api/types";
import {useI18n} from "../i18n";
import {SpanningReading} from "./SpanningReading";

interface ReadingRow {
  row: number;
  first: number;
  text: string;
  cells: {index:number; column:number; text:string}[];
}

// Only the server can establish shared candidate identity. Validate that the
// referenced readings are still visible and no other evidence would be hidden.
export function readingRows(receipt:EvidenceReceipt) {
  const rows=new Map<number,ReadingRow>();
  const indexes=new Map(receipt.hits.map((h,i)=>[h.atom_id,i]));
  if (indexes.size!==receipt.hits.length || receipt.alternatives?.length) return rows;
  for (const {row_index,members} of receipt.source_rows??[]) {
    if (!Number.isInteger(row_index) || row_index<0 || members.length<2) continue;
    const row:ReadingRow={row:row_index,first:Infinity,text:"",cells:[]};
    let page:number|undefined;
    const seen=new Set<number>();
    for (const {atom_id,column_index} of members) {
      const index=indexes.get(atom_id);
      if (index===undefined || seen.has(index) || rows.has(index)) return new Map<number,ReadingRow>();
      const hit=receipt.hits[index]!;
      const shared=hit.readings?.find(r=>r.engine==="E09" && r.scope==="multiple_regions");
      page??=hit.page_index;
      if (!Number.isInteger(column_index) || column_index<0 || column_index<=(row.cells.at(-1)?.column??-1)
        || hit.page_index!==page || !hit.review_required || hit.kind!=="line" || !hit.polygon?.length
        || hit.readings?.length!==2 || !shared?.text || (row.text && row.text!==shared.text)
        || !hit.readings.some(r=>r.engine==="E10" && !r.scope && r.text===hit.text)) break;
      row.text=shared.text;
      row.first=Math.min(row.first,index);
      row.cells.push({index,column:column_index,text:hit.text});
      seen.add(index);
    }
    if (row.cells.length===members.length) for (const cell of row.cells) rows.set(cell.index,row);
  }
  return rows;
}

export function SharedReadings({row,active,select}:{row:ReadingRow;active:number;select:(index:number)=>void}) {
  const {t}=useI18n();
  const cell=row.cells.find(c=>c.index===active);
  return <li className="shared-readings" data-row={row.first} data-current={!!cell}>
    <div className="shared-heading"><strong>{t("read.tableRow",{n:row.row+1})}</strong>
      <small>E10 · {t("read.cellCount",{n:row.cells.length})}</small></div>
    <div className="shared-cells">{row.cells.map(c=>
      <button key={c.index} type="button" aria-pressed={c.index===active} onClick={()=>select(c.index)}>
        <small>{t("read.column",{n:c.column+1})}</small><bdi>{c.text}</bdi>
      </button>)}</div>
    <div className="shared-line"><small>E09 · {t("read.spanning")}</small>
      <bdi><SpanningReading row={row.text} cell={cell?.text??""}/></bdi></div>
  </li>;
}
