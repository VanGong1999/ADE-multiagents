import type { Atom, Page, JobResult } from "../api/types";

export const cellStatus = (a: Atom) => String(a.attributes?.content ?? (a.text ? "text" : "unread"));

export function tableIndex(pages: Page[], crossings?:JobResult["table_crossings"]) {
  return pages.flatMap(page=>{
    const children = new Map<string,Atom[]>();
    const hidden = new Set<string>();
    for(const a of page.atoms){
      if(a.attributes?.superseded_by) hidden.add(a.atom_id);
      if(a.parent_id){
        const list=children.get(a.parent_id)??[];
        list.push(a);
        children.set(a.parent_id,list);
      }
    }
    for(const id of hidden) for(const child of children.get(id)??[]) hidden.add(child.atom_id);
    const lines = new Map(page.atoms.filter(a=>a.kind==="line"&&a.polygon?.length&&a.text&&!hidden.has(a.atom_id)).map(a=>[a.atom_id,a]));
    return page.atoms.filter(a=>a.kind==="table"&&!hidden.has(a.atom_id))
      .sort((a,b)=>(a.reading_order??0)-(b.reading_order??0))
      .map((table,index)=>{
        const cells=(children.get(table.atom_id)??[]).filter(a=>a.kind==="cell"&&!hidden.has(a.atom_id));
        const pending=cells.filter(a=>!["text","empty"].includes(cellStatus(a)));
        const empty=cells.filter(a=>cellStatus(a)==="empty").length;
        const rows=new Map<number,Atom[]>();
        let height=0, width=0;
        for(const c of cells){
          const r=Number(c.attributes?.row??0);
          const row=rows.get(r)??[];
          row.push(c);
          rows.set(r,row);
          height=Math.max(height,r+Math.max(1,Number(c.attributes?.row_span??1)));
          width=Math.max(width,Number(c.attributes?.col??0)+Math.max(1,Number(c.attributes?.col_span??1)));
        }
        for(const row of rows.values()) row.sort((a,b)=>Number(a.attributes?.col)-Number(b.attributes?.col));
        const report=crossings?.[table.atom_id];
        const conflicts=new Map(pending.filter(c=>cellStatus(c)==="conflict").map(c=>[c.atom_id,c]));
        const unassigned=(report?.lines??[]).flatMap(hit=>{
          const line=lines.get(hit.line_id);
          const touched=hit.cells.flatMap(id=>conflicts.get(id)??[]);
          return line&&touched.length&&touched.length===hit.cells.length?[{line,touched}]:[];
        });
        const reported=Number(table.attributes?.straddling_lines??report?.reported??0);
        const incomplete=report?.incomplete||reported!==unassigned.length;
        return {table,unassigned,reported,incomplete,page:page.page_index, sheet:"p"+(page.page_index+1)+"_t"+(index+1),
          height,width,rows,cells,pending,empty,read:cells.length-empty-pending.length};
      });
  });
}

// The browser only sees cells in DOM order. Preserve missing positions explicitly,
// and distinguish a missing cell from the continuation of an existing span.
export function placeCells(cells:Atom[],height:number,width:number) {
  if(!Number.isSafeInteger(height)||!Number.isSafeInteger(width)||height<1||width<1||
     height>4096||width>512||height*width>100_000)return null;
  const grid=Array.from({length:height},()=>Array<Atom|null>(width).fill(null));
  for(const cell of cells){
    const {row,col,row_span=1,col_span=1}=cell.attributes??{};
    const rs=row_span??1,cs=col_span??1;
    if(typeof row!=="number"||typeof col!=="number"||typeof rs!=="number"||typeof cs!=="number"||
       ![row,col,rs,cs].every(Number.isSafeInteger)||Math.min(row,col)<0||Math.min(rs,cs)<1||
       row+rs>height||col+cs>width)return null;
    for(let r=row;r<row+rs;r++)for(let c=col;c<col+cs;c++){
      if(grid[r]![c])return null;
      grid[r]![c]=cell;
    }
  }
  return grid;
}

export function displayRow(row:(Atom|null)[],index:number){
  return row.flatMap((cell,col)=>{
    if(cell && (cell.attributes?.row!==index||cell.attributes.col!==col))return [];
    return [{cell,col}];
  });
}
