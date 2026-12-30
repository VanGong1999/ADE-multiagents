import { useEffect, useState } from "react";

import { isCheck, type ComparisonFilter } from "./components/pageComparison";
import { readFailures } from "./api/types";

export type SourceFocus = {revision:number; page:number; atom:string|null};
export type FieldFocus = {revision:number; index:number; name?:string};
export const readIssues = ["affected","failed","empty","unread",...readFailures] as const;
export type ReadIssue = typeof readIssues[number];
export type StepFocus = { id: string; attempt: number; check?: ComparisonFilter; issue?: ReadIssue };

export type Route =
  | { name: "overview" }
  | { name: "upload" }
  | { name: "jobs"; batchId?: string; check?: ComparisonFilter }
  | { name: "workbench"; jobId: string; reviewId?:string; compare?:number; field?:FieldFocus; source?:SourceFocus; focus?: StepFocus; tab?: "reviews" | "timeline" | "conflicts" | "amounts" | "revisions" }
  | { name: "references"; batchId: string }
  | { name: "reviews"; batchId?:string }
  | { name: "schemas" }
  | { name: "graph"; documentId: string }
  | { name: "admin" }
  | { name: "benchmarks" };

const ID = /^[A-Za-z0-9_-]{1,64}$/;

export function parse(hash: string): Route {
  const parts = hash.replace(/^#\/?/, "").split("/").filter(Boolean);
  const [head, arg] = parts;
  let step="";
  if (parts[2]==="timeline" && parts[3] && parts[3].length<=240) {
    try { step=decodeURIComponent(parts[3]); } catch { /* malformed path, leave timeline unfocused */ }
  }
  switch (head) {
    case "upload":
    case "jobs":
    case "reviews":
    case "schemas":
    case "admin":
    case "benchmarks":
      if (head === "reviews" && arg === "batch") {
        return parts.length===3 && /^batch_[0-9a-f]{32}$/.test(parts[2]??"")
          ? {name:"reviews",batchId:parts[2]} : {name:"overview"};
      }
      if (head === "jobs" && arg === "batch" && parts[2] && /^batch_[0-9a-f]{32}$/.test(parts[2]))
        return parts.length===4 && parts[3]==="references"
          ? {name:"references", batchId:parts[2]} : parts.length===5 && parts[3]==="checks" && isCheck(parts[4])
          ? {name:"jobs",batchId:parts[2],check:parts[4]} : {name:"jobs", batchId:parts[2]};
      if (head==="jobs" && arg && ID.test(arg) && parts[2]==="timeline" && step==="checks") {
        return parts.length===6 && /^[1-9][0-9]{0,8}$/.test(parts[4]!) && isCheck(parts[5])
          ? {name:"workbench",jobId:arg,tab:"timeline",focus:{id:"reconcile",attempt:Number(parts[4]),check:parts[5]}}
          : {name:"workbench",jobId:arg,tab:"timeline"};
      }
      if (head === "jobs" && arg && ID.test(arg) && parts[2] === "revisions" && parts.length===4 && /^[1-9][0-9]{0,8}$/.test(parts[3]!))
        return {name:"workbench",jobId:arg,tab:"revisions",compare:Number(parts[3])};
      if (head==="jobs" && arg && ID.test(arg) && parts[2]==="page" && parts.length===5 &&
          /^[1-9]\d{0,8}$/.test(parts[3]!) && /^(0|[1-9]\d{0,7})$/.test(parts[4]!))
        return {name:"workbench",jobId:arg,source:{revision:Number(parts[3]),page:Number(parts[4]),atom:null}};
      if (head==="jobs" && arg && ID.test(arg) && parts[2]==="source" && parts.length===6 &&
        /^[1-9]\d{0,8}$/.test(parts[3]!) && /^\d{1,8}$/.test(parts[4]!) && parts[5]!.length<=768) {
        try {
          const atom=decodeURIComponent(parts[5]!);
          if(atom && atom.length<=256 && !/[\x00-\x1f]/.test(atom))
            return {name:"workbench",jobId:arg,source:{revision:Number(parts[3]),page:Number(parts[4]),atom}};
        } catch { /* Ignore malformed evidence links. */ }
      }
      if (head === "jobs" && arg && ID.test(arg) && parts[2] === "field" && (parts.length === 5 || parts.length === 6) &&
          /^[1-9][0-9]{0,8}$/.test(parts[3]!) && /^(0|[1-9][0-9]{0,8})$/.test(parts[4]!)) {
        const field = {revision:Number(parts[3]),index:Number(parts[4])};
        if (parts.length===5) return {name:"workbench",jobId:arg,field};
        if (parts[5]!.length<=768) {
          try {
            const name = decodeURIComponent(parts[5]!);
            if (name && name.length<=256 && !/[\x00-\x1f]/.test(name))
              return {name:"workbench",jobId:arg,field:{...field,name}};
          } catch { /* Invalid field name. Leave the job unfocused. */ }
        }
      }
      if (head === "jobs" && arg && ID.test(arg) && parts[2] === "timeline" &&
          (parts.length === 5 || (parts.length === 6 && step === "recognize" && readIssues.some(k=>k===parts[5]))) &&
          /^[A-Za-z0-9_.:@#,-]{1,80}$/.test(step) &&
          /^[1-9][0-9]{0,8}$/.test(parts[4]!)) {
        return {name:"workbench", jobId:arg, tab:"timeline", focus:{id:step, attempt:Number(parts[4]),...(parts[5] ? {issue:parts[5] as ReadIssue}: {})}};
      }
      if (head === "jobs" && arg && ID.test(arg) && parts[2] === "reviews" && parts.length > 3) {
        return parts.length === 4 && /^rvw_[0-9a-hjkmnp-tv-z]{26}$/.test(parts[3]!)
          ? {name:"workbench", jobId:arg, tab:"reviews", reviewId:parts[3]}
          : {name:"workbench", jobId:arg};
      }
      if (head === "jobs" && arg && ID.test(arg)) return parts[2] === "reviews" || parts[2] === "timeline" || parts[2] === "conflicts" || parts[2] === "amounts"
        ? { name: "workbench", jobId: arg, tab: parts[2] } : { name: "workbench", jobId: arg };
      return { name: head };
    case "graph":
      return arg && ID.test(arg) ? { name: "graph", documentId: arg } : { name: "overview" };
    default:
      return { name: "overview" };
  }
}

export function href(r: Route): string {
  switch (r.name) {
    case "references":
      return "#/jobs/batch/"+r.batchId+"/references";
    case "jobs":
      return r.batchId ? `#/jobs/batch/${r.batchId}`+(r.check?`/checks/${r.check}`:"") : "#/jobs";
    case "reviews":
      return r.batchId ? `#/reviews/batch/${r.batchId}` : "#/reviews";
    case "workbench":
      if (r.tab === "reviews" && r.reviewId) return `#/jobs/${r.jobId}/reviews/${encodeURIComponent(r.reviewId)}`;
      if (r.tab==="timeline" && r.focus?.check && r.focus.id==="reconcile")
        return `#/jobs/${r.jobId}/timeline/checks/${r.focus.attempt}/${r.focus.check}`;
      if (r.tab==="revisions" && r.compare) return `#/jobs/${r.jobId}/revisions/${r.compare}`;
      if (r.source?.atom===null) return `#/jobs/${r.jobId}/page/${r.source.revision}/${r.source.page}`;
      if (r.source) return `#/jobs/${r.jobId}/source/${r.source.revision}/${r.source.page}/${encodeURIComponent(r.source.atom)}`;
      if (r.field) return `#/jobs/${r.jobId}/field/${r.field.revision}/${r.field.index}${r.field.name ? "/"+encodeURIComponent(r.field.name) : ""}`;
      if (r.tab === "timeline" && r.focus) return `#/jobs/${r.jobId}/timeline/${encodeURIComponent(r.focus.id)}/${r.focus.attempt}` + (r.focus.id==="recognize" && r.focus.issue ? "/"+r.focus.issue : "");
      return `#/jobs/${r.jobId}${r.tab ? `/${r.tab}` : ""}`;
    case "graph":
      return `#/graph/${r.documentId}`;
    default:
      return `#/${r.name}`;
  }
}

export function go(r: Route): void {
  window.location.hash = href(r);
}

export function useRoute(): Route {
  const [route, setRoute] = useState<Route>(() => parse(window.location.hash));
  useEffect(() => {
    const on = () => setRoute(parse(window.location.hash));
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  return route;
}
