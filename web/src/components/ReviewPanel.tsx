import {readingRows, SharedReadings} from "./SharedReadings";
import {useEngineNames} from "./engineNames";
import {SpanningReading} from "./SpanningReading";
import { matchesReceipt, matchesSource, sourceHit, type SourceTarget } from "./sourceConflict";
import {WrittenLiteral, writtenResult} from "./WrittenLiteral";
import { AmountPair, PrintedFigures, verifiedSelection } from "./AmountPair";
import { GrossDraftCard, grossDraft } from "./GrossDraft";
import { GrossReadings } from "./GrossReadings";
import { BandPreview } from "./BandPreview";
import { Icon } from "./Icon";
import { useEffect, useRef, useState } from "react";

import { ApiError, get, newKey, post } from "../api/client";
import type { EvidenceReceipt, GrossDraft, Point, ReviewItem } from "../api/types";
import { useI18n } from "../i18n";
import { reviewReason, reviewTarget } from "../i18n/reviewReason";
import { href } from "../router";
import { useSession } from "../session";
import { candidateLinks, invoiceNotice, signingExcerpt, signingRelation, validReviewDate } from "./reviewCandidates";
import { evidenceRanges, type FigureFragment } from "./valueRanges";
import { ReviewSource } from "./ReviewSource";
import { ErrorBanner, Loading, Status, Value } from "./common";

class SourceMismatch extends Error {}

export interface Locate {
  pageIndex: number;
  atomId: string;
  polygon: Point[] | null;
  magnify?: boolean;
  showSurroundings?: boolean;
}

type Lookup = {
  regionPage?:number;
  selected?: string;
  gross?:GrossDraft;
  pair?:[string,string];
  wrapped?: {first:string; second:string; amount:string; page:number};
  draft?:EvidenceReceipt["hits"][number];
  gapIndex?: number;
  more?: boolean;
  clue?: NonNullable<ReviewItem["page_clues"]>[number];
  around?: {page_index:number; atom_id:string};
};

function NumberReading({text,spans}:{text:string;spans?:[number,number][]}){
  if(!spans?.length)return <span>{text}</span>;
  // Receipt offsets count Unicode code points. Preserve the printed text, including astral characters.
  const chars=Array.from(text);
  const nodes=[];
  let cursor=0;
  for(const [start,end] of spans){
    if(start<cursor || end<=start || end>chars.length)return <span>{text}</span>;
    nodes.push(chars.slice(cursor,start).join(""),<mark key={start}>{chars.slice(start,end).join("")}</mark>);
    cursor=end;
  }
  return <span>{nodes}{chars.slice(cursor).join("")}</span>;
}

function Highlight({text, term, field, fragment}: {text:string; term:string; field:string|null; fragment?:FigureFragment}) {
  const segments = [];
  const ranges = evidenceRanges(text, field, term, fragment);
  let offset = 0;
  for (const {start,end,kind} of ranges) {
    segments.push(text.slice(offset, start), <mark key={start} className={kind}>{text.slice(start,end)}</mark>);
    offset = end;
  }
  return <>{segments}{text.slice(offset)}</>;
}

function FirstAmount({value,mark}:{value:string|number|null|undefined;mark?:string}){
  if(typeof value!=="string"||!mark||!["L","l","I"].includes(mark))return <Value v={value}/>;
  const i=value.indexOf(mark);
  if(i<1||value.lastIndexOf(mark)!==i)return <Value v={value}/>;
  return <>{value.slice(0,i)}<mark>{mark}</mark>{value.slice(i+1)}</>;
}

type Decision = "accept" | "correct" | "reject";

const fieldName = (target: string) => (target.startsWith("field:") ? target.slice(6) : null);

/**
 * One review item: claim → load evidence (receipt bound to the item version) → decide with If-Match.
 * A 412 reloads the item, keeps the draft and drops the receipt, because receipts are version-bound.
 */
export function ReviewPanel({itemId,initialRegion,sourceTarget,onLocate,onDone,onRefresh,onClaimChange,onEdit,onClear,readOnly=false}: {
  itemId:string; initialRegion?:number; sourceTarget?:SourceTarget; onLocate?:(l:Locate)=>void; onDone?:()=>void; onClaimChange?:()=>void; onRefresh?:()=>void;
  onEdit?:(busy:boolean,dirty:boolean)=>void; onClear?:()=>void; readOnly?:boolean;
}) {
  const { t, dateTime } = useI18n();
  const engines = useEngineNames();
  const { me, can } = useSession();
  const [item, setItem] = useState<ReviewItem | null>(null);
  const [etag, setEtag] = useState<string | null>(null);
  const [receipt, setReceipt] = useState<EvidenceReceipt | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [conflict, setConflict] = useState<[number, number] | null>(null);
  const [manualValue, setValue] = useState("");
  const locked=receipt?.amount_pair ?? receipt?.gross_selection;
  const value=locked?.value ?? manualValue;
  const [note, setNote] = useState("");
  const [search, setSearch] = useState("");
  const [pageNumber, setPageNumber] = useState("");
  const [draftSource,setDraftSource]=useState<string|null>(null);
  const [pinned, setPinned] = useState(false);
  const [missingRegion,setMissingRegion]=useState(false);
  const [grouped,setGrouped] = useState(false);
  const [showContext, setShowContext] = useState(false);
  const hitList = useRef<HTMLUListElement>(null);
  const [reading,setReading] = useState<"digits"|"words"|"tail">("digits");
  const [selectedChoice,setSelectedChoice]=useState<number|null>(null);
  const [activeHit, setActiveHit] = useState(0);
  const [sourceIndex, setSourceIndex] = useState<number>();
  const [busy, setBusy] = useState(false);
  const [decided, setDecided] = useState(false);
  const [, refreshClaim] = useState(0);
  useEffect(() => {
    if (item?.status !== "claimed" || !item.claim_expires_at) return;
    const delay = Date.parse(item.claim_expires_at) - Date.now();
    if (!(delay > 0)) return;
    const timer = window.setTimeout(() => refreshClaim(n => n + 1), delay + 1);
    return () => window.clearTimeout(timer);
  }, [item]);
  useEffect(()=>{onEdit?.(busy,!decided&&!!(value||note));},[onEdit,busy,value,note,decided]);
  useEffect(()=>{
    if(!receipt){
      onClear?.();
      if(draftSource){
        setDraftSource(null);
        setValue("");
      }
    }
  },[receipt,onClear,draftSource]);
  const attempt = useRef(newKey("decision"));
  const sourceRequest = useRef<AbortController | null>(null);
  const detailRequest = useRef<AbortController | null>(null);
  useEffect(()=>()=> {
    detailRequest.current?.abort();
    sourceRequest.current?.abort();
  },[itemId]);

  const load = async (): Promise<ReviewItem | null> => {
    detailRequest.current?.abort();
    const ctl=new AbortController();
    detailRequest.current=ctl;
    setError(null);
    try {
      const r = await get<ReviewItem>(`/api/v1/reviews/${itemId}`,ctl.signal);
      if (ctl.signal.aborted) return null;
      if (sourceTarget && (r.data.id!==itemId || !matchesSource(r.data,sourceTarget))) {
        setItem(null);
        setReceipt(null);
        throw new SourceMismatch();
      }
      setItem(r.data);
      setEtag(r.etag ?? r.data.etag);
      return r.data;
    } catch (e) {
      if (!ctl.signal.aborted) setError(e);
      return null;
    }
  };
  useEffect(() => {
    setItem(null);
    setSearch("");
    setPageNumber("");
    setValue("");
    setNote("");
    setPinned(false);
    setDraftSource(null);
    setReceipt(null);
    setConflict(null);
    setDecided(false);
    setError(null);
    attempt.current = newKey("decision");
    void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [itemId]);

  const guarded = async (fn: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try {
      await fn();
    } catch (e) {
      if (e instanceof ApiError && item && (e.status === 412 ||
          ["REVISION_SUPERSEDED","REVIEW_CLOSED","CLAIM_EXPIRED","CLAIMED_BY_OTHER",
           "NOT_ASSIGNED","NOT_CLAIMANT","AWAITING_SECOND_REVIEW"].includes(e.code))) {
        setReceipt(null);
        setPinned(false);
        setActiveHit(0);
        setSelectedChoice(null);
        setDraftSource(null);
        setConflict(null);
        attempt.current = newKey("decision");
        const fresh = await load();
        if (fresh) {
          onRefresh?.();
          if (fresh.revision === fresh.latest_revision && item.version !== fresh.version)
            setConflict([item.version, fresh.version]);
        }
      } else {
        setError(e);
      }
    } finally {
      setBusy(false);
    }
  };

  const claim = (action: "claim" | "release") =>
    guarded(async () => {
      const r = await post<ReviewItem>(`/api/v1/reviews/${itemId}/${action}`, undefined, { ifMatch: etag });
      setItem(r.data);
      setEtag(r.etag ?? r.data.etag);
      setReceipt(null);
      onClaimChange?.();
    });

  const loadEvidence = ({regionPage, selected, gross, pair, wrapped, draft, gapIndex, more, clue, around}: Lookup = {}) =>
    guarded(async () => {
      if (!item) return;
      setMissingRegion(false);
      const name = fieldName(item.target);
      const coverage=item.target.startsWith("page:") && item.reason_codes.some(code=>code.startsWith("COVERAGE_GAP:"));
      const term=clue?.term ?? search.trim();
      const targetPage=clue ? String(clue.page_index+1) : pageNumber;
      if(clue){
        setSearch(term);
        setPageNumber(targetPage);
        setPinned(false);
        setReceipt(null);
      }
      const query = coverage ? {pages:[Number(item.target.slice(5))], limit:50} : around ? {
        pages: [around.page_index], atoms: [around.atom_id], adjacent: 2, limit: 5,
      } : gross ? {required:gross.atoms} : pair ? {required:pair} : wrapped ? {required:[wrapped.first,wrapped.second]} : selected ? {required: [selected]} : item.missing_source ? {
        fields: name ? [name] : [],
        text: term || undefined,
        pages: targetPage ? [Number(targetPage)-1] : term ? undefined : [0],
        limit: 200,
      } : { adjacent: item.reason_codes.some(r=>r==="AMOUNT_PRICING_FORMULA" || r==="OCR_SOURCE_CONFLICT" || r==="AMOUNT_CLAUSE_CONTINUES" || r==="CNY_NET_CONTINUATION" || r==="CNY_SERVICE_SCOPE" || r==="CNY_AGREEMENT_SCOPE" || r==="CNY_VARIANT_WORDS" || r==="CNY_COST_SCOPE" || r==="CNY_CURRENCY_WRAP" || r==="CNY_WORDS_ONLY") ? 1 : 0, fields: name ? [name] : [], atoms: item.atom_id ? [item.atom_id] : [] };
      const ctl = sourceTarget ? new AbortController() : null;
      sourceRequest.current = ctl;
      const r = await post<EvidenceReceipt>(`/api/v1/documents/${item.document_id}/evidence/query`, {
        query, gap_index: gapIndex, previous_receipt_id:more?receipt?.receipt_id:undefined,
        review_item_id: item.id,
      }, {signal:ctl?.signal});
      if(ctl?.signal.aborted)return;
      if(sourceTarget && !matchesReceipt(r.data,sourceTarget)){
        setReceipt(null);
        throw new SourceMismatch();
      }
      if(r.data.page_view){
        r.data.hits=(r.data.regions??[]).map(region=>({
          kind:"visual_region",atom_id:`visual-gap-${region.page_index}-${region.gap_index}`,
          page_index:region.page_index,polygon:region.polygon,gap_index:region.gap_index,text:"",
        }));
      }
      if (item.missing_source) {
        r.data.hits = r.data.hits.filter(hit => hit.kind === "line");
        for (const region of r.data.regions ?? []) {
          r.data.hits.push({kind:"visual_region", atom_id:`visual-gap-${region.page_index}-${region.gap_index}`,
            page_index:region.page_index, polygon:region.polygon, gap_index:region.gap_index, text:""});
        }
        if((clue?.signing_hint || clue?.pricing_basis || clue?.currency_hint) && (r.data.revision!==item.revision ||
            !r.data.hits.some(h=>h.kind==="line" && h.atom_id===clue.context_atom &&
              h.page_index===clue.page_index && h.polygon?.length))){
          setReceipt(null);
          throw new SourceMismatch();
        }
        const only = r.data.hits[0];
        const confirmed=r.data.hits.length === 1 && (gapIndex !== undefined
          ? only?.gap_index === gapIndex : !!selected && only?.atom_id === selected);
        const joined=pair && verifiedSelection(r.data,pair,item.revision);
        const accepted=gross && grossDraft(r.data,item.revision,gross);
        const comparison=only?.wrapped_digits;
        const paired=!!wrapped && r.data.wrapped_selection && r.data.revision===item.revision &&
          r.data.coverage?.complete && r.data.hits.length===2 && only?.atom_id===wrapped.first &&
          only.page_index===wrapped.page && r.data.hits[1]?.atom_id===wrapped.second &&
          r.data.hits[1]?.page_index===wrapped.page && comparison?.status==="agree" &&
          comparison.tail_atom===wrapped.second && comparison.computed===wrapped.amount;
        setPinned(confirmed || !!joined || !!accepted || !!paired);
        if ((wrapped || r.data.wrapped_selection) && !paired) {
          setReceipt(null);
          throw new Error(t("review.pairExpired"));
        }
        if((gross || r.data.gross_selection) && !accepted){
          setReceipt(null);
          throw new Error(t("review.pairExpired"));
        }
        if((pair || r.data.amount_pair) && !joined) {
          setReceipt(null);
          throw new Error(t("review.pairExpired"));
        }
        if(draftSource && (receipt?.wrapped_selection || draftSource!==selected)){
          setValue("");
          setDraftSource(null);
        }
        if(joined || accepted){
          setValue("");
          setDraftSource(null);
        }
        if(paired && wrapped){
          setValue(wrapped.amount);
          setDraftSource(wrapped.first);
        }
        if(confirmed && !value && draft?.price_hint && only?.polygon && only.atom_id===draft.atom_id &&
            only.page_index===draft.page_index && only.text===draft.text && only.text.includes(draft.price_hint.raw) &&
            r.data.revision===item.revision && r.data.coverage?.complete){
          setValue(draft.price_hint.value);
          setDraftSource(draft.atom_id);
        }
      }
      attempt.current = newKey("decision");
      const regional=regionPage===undefined ? -1 : r.data.hits.findIndex(h=>h.page_index===regionPage && (h.price_band || h.date_band));
      if(regionPage!==undefined && regional<0){
        setMissingRegion(true);
        return;
      }
      const focus=sourceTarget?.atom ? sourceHit(r.data,sourceTarget) : -1;
      const active = focus>=0 ? focus : regional>=0 ? regional : Math.max(0,
        r.data.hits.findIndex(h => h.atom_id === (gross?.atoms[1] ?? around?.atom_id ?? item.atom_id)));
      setShowContext(false);
      setGrouped(false);
      setReading("digits");
      setSelectedChoice(null);
      setSourceIndex(undefined);
      setActiveHit(active);
      setReceipt(r.data);
      if(regional>=0 || focus>=0 || clue?.signing_hint || clue?.currency_hint)window.requestAnimationFrame(()=>{
        const list=hitList.current;
        const row=list?.querySelector<HTMLElement>(`li[data-row="${active}"]`);
        if(list && row)list.scrollTop += row.getBoundingClientRect().top-list.getBoundingClientRect().top;
      });
      const first = r.data.hits[active];
      if (first && onLocate) onLocate({ showSurroundings:!!clue?.signing_hint, pageIndex: first.page_index, atomId: first.atom_id, polygon: regional>=0 ? first.price_band?.region ?? first.date_band?.region ?? first.polygon : first.polygon, magnify: r.data.hits.some(h=>h.quantity_engine) || !!wrapped || focus>=0 || regional>=0 || !!clue || !!around || !!draft || !!pair || !!gross });
    });

  const decide = (decision: Decision) =>
    guarded(async () => {
      if (!receipt) return;
      const body: Record<string, unknown> = { decision, receipt_id: receipt.receipt_id };
      if (decision === "correct") body.value = value;
      if (note.trim()) body.note = note.trim();
      const r = await post<ReviewItem>(`/api/v1/reviews/${itemId}/decisions`, body, {
        ifMatch: etag,
        idempotencyKey: attempt.current,
      });
      setItem(r.data);
      setEtag(r.etag ?? r.data.etag);
      setReceipt(null);
      setNote("");
      if (r.data.latest_revision > r.data.revision) {
        onRefresh?.();
        return;
      }
      setDecided(true);
      attempt.current = newKey("decision");
      onDone?.();
    });

  // The trace supplies a page index only. Resolve its anchor under the current
  // review scope, and never claim an item or select a correction on navigation.
  const openedRegion=useRef<string>();
  useEffect(()=>{
    if(initialRegion===undefined || !item || item.id!==itemId || !can("evidence:read") ||
      !["open","in_progress","claimed","awaiting_second_review"].includes(item.status) ||
      (item.assigned_to && item.assigned_to!==me?.principal_id))return;
    const id=JSON.stringify([itemId,initialRegion]);
    if(openedRegion.current===id)return;
    openedRegion.current=id;
    const clue=item.page_clues?.find(c=>c.page_index===initialRegion && (c.price_band || c.date_band));
    if(item.missing_source && !clue?.context_atom){
      setMissingRegion(true);
      return;
    }
    void loadEvidence({regionPage:initialRegion,...(item.missing_source && clue?.context_atom ?
      {clue,around:{page_index:initialRegion,atom_id:clue.context_atom}} : {})});
    // eslint-disable-next-line react-hooks/exhaustive-deps
  },[initialRegion,item,itemId,me?.principal_id]);

  const warning = error instanceof SourceMismatch ? <p role="alert" className="banner err">{t("sourceQueue.mismatch")}</p>
    : error ? <ErrorBanner error={error}
        onRetry={!item && (!(error instanceof ApiError) || error.retryable || error.status>=500)
          ? ()=>void load() : undefined}/> : null;
  if (!item) return warning ?? <Loading />;
  const superseded = item.revision < item.latest_revision;
  const open = !superseded && ["open", "in_progress", "claimed", "awaiting_second_review"].includes(item.status);
  const expired = item.status === "claimed" && (!item.claim_expires_at || Date.parse(item.claim_expires_at) <= Date.now());
  const holder = expired ? null : item.assigned_to;
  const mine = holder !== null && holder === me?.principal_id;
  const otherHolder = holder !== null && !mine;
  const proposal = item.status === "awaiting_second_review"
    ? item.decisions.find(d => d.stage === "proposal")
    : undefined;
  const needsIndependentReviewer = proposal !== undefined && proposal.decided_by === me?.principal_id;
  const excluded = needsIndependentReviewer || (item.conflict_parties ?? []).includes(me?.principal_id ?? "");
  const sourceConflict = item.reason_codes.includes("OCR_SOURCE_CONFLICT");
  const sources = sourceConflict ? [...new Set(receipt?.hits.flatMap(h=>h.readings?.map(r=>r.engine)??[]))] : [];
  const tableRows = sourceConflict && receipt?.source_rows?.length ? readingRows(receipt) : undefined;
  const rowCount = new Set(tableRows?.values()).size;
  const spansCells = sourceConflict && receipt?.hits.some(h=>h.readings?.some(r=>r.scope==="multiple_regions"));
  const signing=item.target==="field:sign_date";
  const choices = receipt && (signing || item.reason_codes.includes("FIELD_CONFLICT"))
    ? candidateLinks(item,receipt) : [];
  const sourceHeading = t(signing ? "review.signing.sources" : "review.compare");
  const dateChecks=signing && receipt && !pinned ? receipt.hits.flatMap((h,index)=>
    h.date_band?[{index,page:h.page_index,band:h.date_band}]:[]).sort((a,b)=>a.page-b.page):[];
  const currentChoice=selectedChoice!=null && choices[selectedChoice]?.index===activeHit
    ? selectedChoice : choices.findIndex(c=>c.index===activeHit);
  const activeDate=signing && receipt && currentChoice>=0 ?
    signingExcerpt(receipt.hits[activeHit],choices[currentChoice]?.raw,choices[currentChoice]?.span):null;
  const primary = choices.find(choice=>choice.primary);
  const comparingInvoice = primary && primary.index!==activeHit &&
    choices.some(choice=>choice.index===activeHit && invoiceNotice(item.reason_codes,choice));
  const absent = !!fieldName(item.target) && item.source_field?.normalized == null;
  const violatesTemplate = item.reason_codes.some(code=>code.startsWith("CONSTRAINT_"));
  const invalidDate = item.field_type==="date" && !!value && !validReviewDate(value);
  const quantities = receipt?.hits.flatMap((hit,i)=>hit.quantity_engine
    ? [{hit,i,engine:hit.quantity_engine==="E04"?"PP-OCRv5":"Tesseract"}] : []) ?? [];
  const required = receipt?.hits.flatMap((hit, i) => hit.review_required ? [i] : []) ?? [];
  const splitRows = new Map<string,FigureFragment>();
  for(const hit of receipt?.hits ?? []) {
    if(!hit.split_check) continue;
    splitRows.set(hit.atom_id,{part:"head",literal:hit.split_check.head});
    splitRows.set(hit.split_check.next_atom,{part:"tail",literal:hit.split_check.tail});
  }
  const previous = required.filter(i => i < activeHit).at(-1);
  const next = required.find(i => i > activeHit);
  const overlapping = required.filter(i => receipt?.hits[i]?.ocr_overlap);
  const numbers = required.filter(i => receipt?.hits[i]?.ocr_overlap==="number" ||
    receipt?.hits[i]?.readings?.some(r=>r.number_spans!==undefined));
  const selectedBox = sourceIndex === undefined ? undefined : receipt?.hits[activeHit]?.readings?.[sourceIndex]?.polygon;
  const selectHit = (index?: number, choice?:number, showBand=false, source?:number) => {
    if (index === undefined) return;
    const hit = receipt?.hits[index];
    if (!hit) return;
    setSelectedChoice(choice??null);
    const box = source === undefined ? undefined : hit.readings?.[source]?.polygon;
    setSourceIndex(box ? source : undefined);
    setActiveHit(index);
    onLocate?.({pageIndex: hit.page_index, atomId: hit.atom_id,
      polygon: showBand && hit.date_band ? hit.date_band.region : box ?? hit.polygon, magnify: quantities.length>0 || !!box || !!item.missing_source || showBand || choices.length>1});
    const list = hitList.current;
    const target = grouped ? tableRows?.get(index)?.first??index : index;
    const row = list?.querySelector<HTMLElement>(`li[data-row="${target}"]`);
    if (list && row && (required.length > 1 || choices.length>1 || item.missing_source || showBand)) {
      list.scrollTop += row.getBoundingClientRect().top-list.getBoundingClientRect().top;
    }
  };
  const gross=item.missing_source && receipt && item.target==="field:amount"
    ? grossDraft(receipt,item.revision,receipt.gross_selection) : null;
  const browsingContext = item.missing_source && receipt?.hits.some(hit => hit.matched_by?.includes("atom"));
  const taxConflict=item.reason_codes.includes("CNY_TAX_MISMATCH");
  const pairSelected=pinned && receipt?.wrapped_selection;
  const written = receipt?.cny_check;
  const visual=written?.visual;
  const taxIndex=written?.tax_marker ? receipt?.hits.findIndex(h=>h.atom_id===written.tax_marker?.atom)??-1 : -1;
  const headerIndex=written?.header_atom ? receipt?.hits.findIndex(h=>h.atom_id===written.header_atom)??-1 : -1;
  const wordsIndex=receipt?.hits.findIndex(h=>h.atom_id===written?.words_atom)??-1;
  const tailIndex=written?.continuation ? receipt?.hits.findIndex(h=>h.atom_id===written.continuation?.atom)??-1 : -1;
  const sharedLine=written && written.words_atom===written.digits_atom && wordsIndex>=0 && reading!=="tail"
    ? receipt?.hits[wordsIndex]?.text : tailIndex>=0 && written?.continuation?.atom===written?.digits_atom && reading!=="words"
      ? receipt?.hits[tailIndex]?.text : undefined;
  const literal=reading==="digits" ? item.source_field?.raw : reading==="tail" ? written?.continuation?.raw : written?.raw;
  const offset=sharedLine && literal ? sharedLine.indexOf(literal) : -1;
  const variant = item.reason_codes.includes("CNY_VARIANT_WORDS");
  const unclearPrefix = item.reason_codes.includes("AMOUNT_PREFIX_AMBIGUOUS");
  const holdsAmount = item.reason_codes.includes("CNY_SERVICE_SCOPE") || variant || receipt?.cost_scope_hold || unclearPrefix || item.reason_codes.some(reason =>
    ["INVOICE_NET_MISMATCH","INVOICE_ROWS_INCOMPLETE","CNY_AGREEMENT_SCOPE","AMOUNT_CLAUSE_CONTINUES","AMOUNT_FRAGMENTED_DIGITS","RECEIPT_HOLD","CNY_TAX_MISMATCH","CNY_WORDS_MISMATCH", "CNY_WORDS_UNREADABLE", "AMOUNT_DIGIT_COUNT_MISMATCH"].includes(reason));
  const mayWrite=can("reviews:write")&&!readOnly;
  const mayDecide = mayWrite && (!sourceConflict || !!receipt?.hits.length) && receipt?.coverage?.complete !== false && !excluded && !otherHolder && !(expired && item.assigned_to === me?.principal_id);
  return (
    <section className="review-panel" aria-label={item.target}>
      {superseded && <section className="review-superseded" role="alert">
        <strong>{t("review.newRevision",{old:item.revision,new:item.latest_revision})}</strong>
        <span>{t("review.readOnlyRevision")}</span>
        {(manualValue || note) && <details>
          <summary>{t("review.localDraft")}</summary>
          {manualValue && <p><bdi>{manualValue}</bdi></p>}
          {note && <p><bdi>{note}</bdi></p>}
        </details>}
        {item.latest_job_id && <a href={href({name:"workbench",jobId:item.latest_job_id,
          tab:item.latest_review_id ? "reviews" : undefined, reviewId:item.latest_review_id})}>
          {t(item.latest_review_id ? "review.latestField" : "review.latestDocument")} <span aria-hidden="true">→</span>
        </a>}
      </section>}
      <dl className="kv">
        <dt>{t("review.target")}</dt>
        <dd className="mono">{item.target && reviewTarget(item.target, t)}</dd>
        {item.source_field && <>
          <dt>{t("workbench.raw")}</dt><dd><Value v={item.source_field.raw}/></dd>
          <dt>{t("review.extractedValue")}</dt>
          <dd><Value v={item.source_field.normalized}/> {item.source_field.normalized != null && item.source_field.unit}</dd>
        </>}
        <dt>{t("jobs.status")}</dt>
        <dd>
          <Status value={item.status} />
        </dd>
        <dt>{t("review.reason")}</dt>
        <dd title={item.reason_codes.join(", ")}>{item.reason_codes.map(code => reviewReason(code, t)).join(" · ")}</dd>
        <dt>{t("workbench.revision", { n: item.revision })}</dt>
        <dd className="mono">ETag {etag}</dd>
        {open && holder ? (
          <>
            <dt>{mine ? t("review.mine") : t("review.assigned", { who: holder })}</dt>
            <dd className="num">{dateTime(item.claim_expires_at)}</dd>
          </>
        ) : null}
      </dl>
      {open && item.requires_second_review ? <div className="banner info">{t("review.second")}</div> : null}
      {proposal && <div className="detail">
        <h3>{t("review.proposal")}</h3>
        <dl className="kv">
          <dt>{t("review.decision")}</dt>
          <dd>{t(`review.${proposal.decision}`)}{proposal.decision === "correct" && <> · <Value v={proposal.value}/></>}</dd>
          <dt>{t("review.reviewer")}</dt><dd className="mono">{proposal.decided_by}</dd>
        </dl>
        {!excluded && mayWrite && !pairSelected && proposal.decision === "correct" && proposal.value !== null &&
          <button type="button" disabled={busy || !!locked} onClick={() => setValue(proposal.value ?? "")}>{t("review.useProposal")}</button>}
      </div>}
      {open && item.requires_arbitration ? (
        <div className="banner warn" role="status">
          {t("review.arbitration")}
        </div>
      ) : null}
      {expired && <p className="banner info">{t("review.claimExpired")}</p>}
      {open && excluded && <p className="banner info">{t("review.independent")}</p>}
      {conflict && !superseded ? (
        <div className="banner warn" role="alert">
          {t("review.conflict", { old: conflict[0], new: conflict[1] })}
        </div>
      ) : null}
      {decided ? (
        <div className="banner info" role="status">
          {t("review.decided")}
        </div>
      ) : null}
      {warning}
      {open && (mayWrite || (readOnly && can("evidence:read"))) ? (
        <>
          {missingRegion && initialRegion!==undefined && <p role="status" className="banner warn">
            {t("ade.regionUnavailable",{n:initialRegion+1})}
          </p>}
          {item.missing_source && !locked && <div className="source-search">
            {item.source_scan && <section className="source-scan" aria-label={t("scanSummary.title")}>
              <header><strong>{t("scanSummary.coverage",{n:item.source_scan.located_pages,total:item.source_scan.pages})}</strong>
                <span>{t(item.target==="field:signer"?"scanSummary.signatures":"scanSummary.amounts",{n:item.source_scan.signal_pages})}</span>
              </header>
              {item.source_scan.limited || item.source_scan.located_pages<item.source_scan.pages
                ? <p>{t("scanSummary.partial")}</p>
                : item.target==="field:amount" && <p>{t(item.source_scan.signal_pages?"scanSummary.price":"scanSummary.absent")}</p>}
            </section>}
            {!!item.page_clues?.length && <div className="page-clues">
              <strong>{t("review.clues")}</strong>
              <p>{t(item.target==="field:signer" ? "signer.clueHelp" : "review.clueHelp")}</p>
              {item.page_clues.flatMap((pageClue,clueIndex)=>(pageClue.date_lines ?? pageClue.signature_lines ?? [pageClue]).map((line,index)=>{
                const clue = {...pageClue,...line};
                const hint=clue.signing_hint;
                const slotNumber=hint==="slot"
                  ? 1+(item.page_clues?.slice(0,clueIndex).filter(c=>c.page_index===clue.page_index && c.signing_hint==="slot").length ?? 0)
                  : undefined;
                const active=receipt?.hits[activeHit];
                const selected=hint || clue.currency_hint || clue.signature_lines || clue.date_lines ? !!active && active.atom_id===clue.context_atom && active.page_index===clue.page_index
                  : search===clue.term && pageNumber===String(clue.page_index+1);
                const badge=hint ? t(`signer.${hint}`) : t(clue.price_warning ? `review.adjacent.${clue.price_warning}` :
                  clue.service_fee?"review.feeClue":clue.price_limit?"review.limitClue":clue.wrapped_digits?"review.wrapped":
                  item.target==="field:signer"?"review.signatureSlot":clue.currency_hint?"scanSummary.currency":clue.pricing_basis?"fee.basis":clue.split_check?"review.splitCheck":
                  clue.date_band?(clue.engine==="E10"?"review.localDate":"review.dateBand"):
                  clue.price_band?(clue.engine==="E10"?"review.localPrice":"review.band"):
                  clue.price_hint?"review.priceMatch":"review.splitPrice");
                return <button type="button" key={clue.context_atom ?? clue.page_index}
                  data-price={!!clue.wrapped_digits || !!clue.split_check || !!clue.price_hint || !!clue.price_band || !!clue.date_band}
                  disabled={busy || otherHolder} aria-pressed={selected} data-hint={hint}
                  onClick={()=>void loadEvidence({clue, around:clue.context_atom ? {page_index:clue.page_index, atom_id:clue.context_atom} : undefined})}>
                  {hint && <b>{clueIndex+1}</b>}
                  <span>{t("workbench.page",{n:clue.page_index+1})}</span>
                  {!clue.signature_lines && !clue.date_context && clue.term}
                  {clue.number_warning && <small>{t("review.numberClue")}</small>}
                  {clue.date_warning && <small>{t("review.dateClue")}</small>}
                  {clue.date_context ? <small>{clue.date_context==="signature" ? t("review.signatureDate",{n:index+1}) : t("review.referenceDate")}</small>
                    : clue.signature_lines || slotNumber ? <small>{t("review.signatureNumber",{n:slotNumber ?? index+1})}</small>
                    : clue.context_atom && <small>{badge}</small>}
                </button>;
              }))}
            </div>}
            {item.target==="field:amount" && <p className="banner warn">
              {t(item.page_clues?.some(c=>c.price_limit)?"review.checkLimit":"review.checkTotal")}
            </p>}
            {item.page_clues?.some(c=>c.date_context) && <p className="banner warn">{t("review.checkDates")}</p>}
            {item.target==="field:signer" && <p className="banner info">{t("review.checkSigner")}</p>}
            <p>{t("review.missingGuide")}</p>
            <label>{t("review.findText")}
              <input value={search} maxLength={100} disabled={busy}
                onChange={event => {setSearch(event.target.value); setReceipt(null); setPinned(false);}}/>
            </label>
            <label>{t("review.findPage")}
              <input type="number" min={1} max={100001} value={pageNumber} disabled={busy}
                onChange={event => {setPageNumber(event.target.value); setReceipt(null); setPinned(false);}}/>
            </label>
          </div>}
          <div className="toolbar">
            {mayWrite && !holder && !excluded && item.status !== "awaiting_second_review" ? (
              <button type="button" onClick={() => void claim("claim")} disabled={busy}>
                {t("review.claim")}
              </button>
            ) : null}
            {mayWrite && mine ? (
              <button type="button" onClick={() => void claim("release")} disabled={busy}>
                {t("review.release")}
              </button>
            ) : null}
            {!locked && <button type="button" onClick={() => void loadEvidence()} disabled={busy || otherHolder || (!!item.missing_source && !!pageNumber && (!Number.isInteger(+pageNumber) || +pageNumber < 1 || +pageNumber > 100001))}>
              {t(item.missing_source ? "review.locateLines" : "review.load")}
            </button>}
          </div>
          {receipt ? (
            <>
            {receipt.page_view && <div className="difference-nav">
              <strong aria-live="polite">{t("inbox.regions",{first:receipt.page_view.offset+1,last:receipt.page_view.end,total:receipt.page_view.count})}</strong>
              {receipt.page_view.end<receipt.page_view.count && <button type="button" disabled={busy}
                onClick={()=>void loadEvidence({more:true})}>{t("inbox.more")}</button>}
            </div>}
            {receipt.coverage?.complete === false && <p className="banner warn">{t("review.incomplete")}</p>}
            {gross && <GrossDraftCard draft={gross} receipt={receipt} active={activeHit} locate={i=>selectHit(i,undefined,true)}
              choose={mayWrite ? ()=>void loadEvidence({gross}) : undefined}
              disabled={busy || (!locked && (!mayDecide || !!value && value!==gross.value))}
              reset={()=>void loadEvidence({around:receipt.hits[0]})}/>}
            {receipt.amount_pair && <AmountPair pair={receipt.amount_pair} active={reading==="words" && activeHit===0?2:activeHit}
              locate={index=>{setReading(index===2?"words":"digits");selectHit(index===2?0:index);}}
              disabled={busy} reset={()=>void loadEvidence({around:receipt.hits[0]})}/>}
            {item.missing_source && !locked && !gross && <p className="meta" role="status">
              {t(pinned ? "review.pinned" : receipt.truncated ? "review.narrow" : receipt.hits.length ? "review.choose" : "review.noLines")}
            </p>}
            {browsingContext && <div className="difference-nav line-context" role="status">
              <strong>{t("review.nearbyGuide")}</strong>
              <button type="button" disabled={busy} onClick={() => void loadEvidence()}>{t("review.backToHits")}</button>
            </div>}
            {item.missing_source && (!pinned || pairSelected) && receipt.hits.map((hit,index)=>{
              const check=hit.wrapped_digits;
              if(!check)return null;
              const tail=receipt.hits.findIndex(h=>h.atom_id===check.tail_atom && h.page_index===hit.page_index);
              if(tail<0)return null;
              return <section key={hit.atom_id} className="cny-check wrapped-price" data-result={pairSelected?"match":undefined} aria-label={t("review.wrapped")}>
                <header><strong>{t("review.wrapped")}</strong><b>{t(`review.wrap.${check.status}`)}</b></header>
                <p>{check.words}{check.status!=="unreadable" && <> · {t("written.converted",{value:check.computed})}</>}</p>
                <div>{([index,tail] as const).map((i,part)=>
                  <button key={i} type="button" aria-pressed={activeHit===i} onClick={()=>selectHit(i)}>
                    <span>{t(part===0?"review.wrap.first":"review.wrap.second")} <Icon name="expand" size={12}/></span>
                    <strong><bdi>{part===0?check.head:check.tail}</bdi></strong>
                  </button>)}</div>
                <p>{t(pairSelected?"review.wrap.selected":check.status==="agree"?"review.wrap.check":check.status==="unreadable"?"review.wrap.inspect":"review.wrap.notice")}</p>
                {check.status==="agree" && !pinned && mayWrite &&
                  <button type="button" className="link" disabled={busy || excluded || otherHolder || (!!value && value!==check.computed)}
                    onClick={()=>void loadEvidence({wrapped:{first:hit.atom_id,second:check.tail_atom,amount:check.computed,page:hit.page_index}})}>
                    {t("review.wrap.select",{value:check.computed})}
                  </button>}
                {pairSelected && <button type="button" className="link" disabled={busy}
                  onClick={()=>void loadEvidence({around:hit})}>{t("review.wrap.clear")}</button>}
              </section>;
            })}
            {receipt?.signing_hold && <p role="alert" className="receipt-stop">
              {t(`review.dateHold.${receipt.signing_hold}`)}
            </p>}
            {receipt?.cost_scope_hold && <p role="alert" className="receipt-stop">{t("review.costHold")}</p>}
            {written && <section className="cny-check" data-result={taxConflict?"mismatch":writtenResult(written.status,variant)} aria-label={t("written.heading")}>
              <header><strong>{t("written.heading")}</strong><b>{t(taxConflict?"review.taxMismatch":`written.${writtenResult(written.status,variant)}`)}</b></header>
              {taxConflict && <small>{t(`written.${writtenResult(written.status,variant)}`)} · {t("review.taxExplain")}</small>}
              {written.tax_marker && taxIndex>=0 && <button className="price-header tax-marker" type="button"
                aria-pressed={activeHit===taxIndex} onClick={()=>selectHit(taxIndex)}>
                <span>{t("written.marker")} <Icon name="expand" size={12}/></span>
                <bdi>{written.tax_marker.raw}</bdi>
              </button>}
              {headerIndex>=0 && <button className="price-header" type="button" aria-pressed={activeHit===headerIndex}
                onClick={()=>selectHit(headerIndex)}>
                <span>{t("written.header")} <Icon name="expand" size={12}/></span>
                <bdi>{receipt.hits[headerIndex]?.text}</bdi>
              </button>}
              <div>{(["digits","words"] as const).map(kind => {
                const index = receipt.hits.findIndex(h => h.atom_id === written[`${kind}_atom`]);
                return <button key={kind} type="button" aria-pressed={index === activeHit && (!sharedLine || reading===kind)}
                  disabled={index < 0} onClick={() => {
                    setReading(kind);
                    selectHit(index);
                  }}>
                  <span>{t(`written.${kind}`)} <Icon name="expand" size={12}/></span>
                  <strong>{kind === "digits" ? item.source_field?.raw : <WrittenLiteral raw={written.raw} variant={variant}/>}</strong>
                  {kind === "words" && !written.continuation && written.computed && <small>{t("written.converted",{value:written.computed})}</small>}
                </button>;
              })}</div>
              {written.continuation && <button type="button" className="capital-tail"
                aria-pressed={reading==="tail" && activeHit===tailIndex} disabled={tailIndex<0}
                onClick={()=>{setReading("tail");selectHit(tailIndex);}}>
                <span>{t("written.tail")} <Icon name="expand" size={12}/></span>
                <strong><WrittenLiteral raw={written.continuation.raw} variant={variant}/></strong>
                {written.computed && <small>{t("written.joined",{value:written.computed})}</small>}
              </button>}
              {written.ending_atom && <button type="button" className="link" disabled={busy}
                onClick={()=>{
                  const hit = receipt.hits.findIndex(h => h.atom_id === written.ending_atom);
                  if (hit >= 0) selectHit(hit);
                }}>{written.ending_raw ? t("written.continuation", {text:written.ending_raw}) : t("written.ending")} <Icon name="expand" size={12}/></button>}
              {sharedLine && <aside className="paired-line" aria-live="polite">
                <small>{t("written.sameLine")}</small>
                <p>{literal && offset>=0 && offset===sharedLine.lastIndexOf(literal)
                  ? <>{sharedLine.slice(0,offset)}<mark>{literal}</mark>{sharedLine.slice(offset+literal.length)}</>
                  : sharedLine}</p>
              </aside>}
              {visual ? <section className="written-visual" data-result={visual.status} aria-label={t("written.visual")}>
                <header><span>{t("written.visual")}</span><b>{t(`written.visual.${visual.status}`)}</b></header>
                <strong>{visual.raw}</strong>
                <footer><span>{t("written.converted",{value:visual.computed})}</span>
                  <button type="button" disabled={wordsIndex<0} onClick={()=>{
                    const hit=receipt.hits[wordsIndex];
                    if (!hit) return;
                    setReading("words");
                    setActiveHit(wordsIndex);
                    onLocate?.({pageIndex:hit.page_index,atomId:hit.atom_id,polygon:visual.polygon,magnify:true});
                  }}>{t("written.locate")} <Icon name="expand" size={12}/></button></footer>
                <p>{t("written.notice")}</p>
              </section>:<p>{t("written.guide")}</p>}
            </section>}
            {sourceConflict && <>
              <div className="source-engines">{sources.map(id=><span key={id}><code>{id}</code> {engines[id]}</span>)}</div>
              <p className="meta">{t("ade.checkPage")} {spansCells && t("read.fragment")}</p>
            </>}
            {quantities.length===2 && <section className="quantity-readings">
              <strong>{t("review.quantitySources")}</strong>
              {quantities.map(({hit,i,engine})=><button type="button" key={hit.atom_id}
                aria-label={t("review.quantityLocate",{engine})}
                aria-pressed={activeHit===i} onClick={()=>selectHit(i)}>
                <small>{engine}</small><bdi>{hit.text}</bdi><Icon name="expand" size={14}/>
              </button>)}
            </section>}
            {required.length > 1 && <div className="difference-nav">
              <strong aria-live="polite">{t("ade.diffCount", {n:required.length})}</strong>
              <button type="button" disabled={previous === undefined} onClick={() => selectHit(previous)}>{t("ade.prevDiff")}</button>
              <button type="button" disabled={next === undefined} onClick={() => selectHit(next)}>{t("ade.nextDiff")}</button>
              {rowCount>0 && <button type="button" className="row-toggle" aria-pressed={grouped}
                onClick={()=>{
                  const index=(!grouped && !tableRows?.has(activeHit)) ? tableRows?.keys().next().value : activeHit;
                  setGrouped(!grouped);
                  selectHit(index);
                  requestAnimationFrame(()=>{
                    const list=hitList.current, row=list?.querySelector<HTMLElement>("li[data-current=true]");
                    if (list && row) list.scrollTop+=row.getBoundingClientRect().top-list.getBoundingClientRect().top;
                  });
                }}>{grouped?t("read.byLine"):t("read.byRow",{n:rowCount})}</button>}
              {numbers.length>0 && <button type="button" className="jump-numbers"
                onClick={()=>selectHit(numbers.find(i=>i>activeHit) ?? numbers[0])}>
                {t("review.jumpNumbers",{n:numbers.length})}</button>}
              {overlapping.length>0 && <button type="button" className="jump-overlap"
                onClick={()=>selectHit(overlapping.find(i=>i>activeHit) ?? overlapping[0])}>
                {t("review.jumpOverlap",{n:overlapping.length})}</button>}
              {required.length < receipt.hits.length && <label>
                <input type="checkbox" checked={showContext} onChange={event => {
                  setShowContext(event.target.checked);
                  if (!event.target.checked && !required.includes(activeHit)) selectHit(previous ?? next);
                }}/>{t("ade.context")}
              </label>}
            </div>}
            {dateChecks.length>0 && <nav className="signing-checks" aria-label={t("review.rereadPages")}>
              <h3>{t("review.rereadPages")} · {dateChecks.length}</h3>
              <div>{dateChecks.map(({index,page,band})=>
                <button key={index} type="button" aria-pressed={index===activeHit}
                  onClick={()=>selectHit(index,undefined,true)}>
                  <b>{t("workbench.page",{n:page+1})} · {band.engine==="E10"?"PP-OCRv5":"GLM-OCR"}</b>
                  <span>{t(`review.signing.${band.comparison??band.status}`)}</span>
                  {band.normalized && item.source_field?.normalized &&
                    <small data-date={signingRelation(item.source_field.normalized,band.normalized)}>
                      {t(`review.signing.${signingRelation(item.source_field.normalized,band.normalized)}`)}
                    </small>}
                </button>
              )}</div>
            </nav>}
            {choices.length>1 && <nav className="candidate-links" aria-label={sourceHeading}>
              <h3>{sourceHeading} · {choices.length}</h3>
              {choices.some(c=>c.party) && <p className="meta">{t("review.partyNumbers")}</p>}
              <div>{choices.map((choice,i)=>{
                const source=signing && signingExcerpt(receipt.hits[choice.index],choice.raw,choice.span);
                const relation=signing && !choice.primary ? signingRelation(item.source_field?.normalized,choice.value):null;
                return <button type="button" key={i} aria-pressed={currentChoice===i} onClick={()=>selectHit(choice.index,i)}>
                  <span>{t("workbench.page",{n:choice.page+1})} · {t(choice.primary?"review.extractedValue":invoiceNotice(item.reason_codes,choice)??"review.candidate")}</span>
                  {source && source.label && <span>{source.label}</span>}
                  {choice.party && <b>{t(choice.party==="party_a"?"review.numberA":"review.numberB")}</b>}
                  {choice.partyOnly && <small className="signatory-tag">{t("workbench.partyDate")}</small>}
                  <strong>{choice.value ?? choice.raw}</strong>
                  {relation ? <small data-date={relation}>{t(`review.signing.${relation}`)}</small> :
                    choice.value==null && <small>{t("review.noStandard")}</small>}
                </button>;
              })}</div>
            </nav>}
            {/^field:(?:records\[\d+\]\.)?(?:amount|total)$/.test(item.target) &&
              <div className="money-legend">
                <mark className="figure">{t("review.digits")}</mark>
                <mark className="words">{t("review.upper")}</mark>
                <mark className="qualifier">{t("review.qualifier")}</mark>
                <span>{t("review.compareTotal")}</span>
              </div>}
            <ul ref={hitList} className={receipt.hits.some(h=>h.price_band?.first_read)?"hits difference-list cross-readings":dateChecks.length > 1 || required.length > 1 || item.missing_source || receipt.page_view ? "hits difference-list" : "hits"}>
              {receipt.hits.map((h, index) => {
                const row=grouped && tableRows?.get(index);
                if (row) return row.first===index
                  ? <SharedReadings key={h.atom_id} row={row} active={activeHit} select={selectHit}/> : null;
                return (
                <li key={h.atom_id} data-row={index} data-current={index === activeHit}
                  hidden={(quantities.length===2 && !!h.quantity_engine) || (required.length > 1 && !showContext && !h.review_required && !h.date_band && !h.price_band && !splitRows.has(h.atom_id))}>
                  {required.length > 1 && h.review_required &&
                    <strong className="difference-tag">{t("ade.position", {n: required.indexOf(index) + 1})}</strong>}
                  <button type="button" className="link" aria-pressed={index === activeHit}
                    aria-label={receipt.page_view && h.gap_index !== undefined ? t("review.gap", {n:h.gap_index+1}) : undefined}
                    onClick={() => selectHit(index)}>{t("workbench.page", { n: h.page_index + 1 })}</button>{" "}
                  <span className="meta">{h.gap_index !== undefined ? t("review.gap", {n:h.gap_index+1}) : h.kind === "line" || h.kind === "word" || h.kind === "cell" || h.kind === "block"
                    ? t(`flow.${h.kind}`) : h.kind}</span>{" "}
                  {index===activeHit && activeDate ?
                    <span className="signing-line">{activeDate.before}<mark>{activeDate.raw}</mark>{activeDate.after}</span> :
                    <Highlight text={h.text} fragment={splitRows.get(h.atom_id)} term={item.missing_source ? search.trim() : ""} field={fieldName(item.target)}/>}
                  {h.number_warning && <p className="review-warn">{t("review.numberWarning")}</p>}
                  {h.date_warning && <p className="review-warn">{t("review.dateWarning")}</p>}
                  {h.service_fee && !pinned && <section className="cny-check fee-reading" data-result={h.service_fee.check}>
                    <strong>{t("review.feeClue")} · {t(`moneyReview.${h.service_fee.check}`)}</strong>
                    <p><bdi>{h.service_fee.words}</bdi> · <bdi>¥{h.service_fee.digits}</bdi></p>
                    <p>{t("review.feeHelp")}</p>
                  </section>}
                  {h.price_warning && <div className="review-warn adjacent-warning">
                    <strong>{t(`review.adjacent.${h.price_warning}`)}</strong>
                    <p>{t("review.adjacentCheck")}</p>
                    {receipt.hits.map((line, i) => (line.page_index===h.page_index &&
                      (line.atom_id===h.price_label_atom || i===index)) &&
                      <button key={line.atom_id} type="button" aria-pressed={i===activeHit}
                        onClick={()=>selectHit(i)}>{t(i===index?"review.wrap.second":"review.wrap.first")}</button>)}
                  </div>}
                  {h.price_limit && <p className="review-warn">{t("review.limitWarning")}</p>}
                  {h.printed_tax && !pinned && <section className="cny-check price-band printed-tax" data-result={h.printed_tax.tax_status}>
                    <header><strong>{t("written.digits")}</strong><bdi>{h.printed_tax.gross}</bdi></header>
                    <section className="gross-tax" data-state={h.printed_tax.tax_status}>
                      <small>{t("review.taxEquation")}</small>
                      <strong><bdi>{h.printed_tax.net} + {h.printed_tax.tax} = {h.printed_tax.tax_sum}</bdi></strong>
                      <small>{t(h.printed_tax.tax_status==="match"?"review.taxMatch":"review.taxMismatch")}</small>
                    </section>
                  </section>}
                  {h.date_band && !pinned && <section className="cny-check price-band date-band" data-result={h.date_band.comparison??"unreadable"}>
                    <header><strong>{t(h.date_band.engine==="E10"?"review.localDate":"review.dateBand")}</strong><b>{t(`review.signing.${h.date_band.comparison??h.date_band.status}`)}</b></header>
                    {h.date_band.raw && <div>
                      <section><small>{h.date_band.label}</small><strong><bdi>{h.date_band.raw}</bdi></strong></section>
                      <section><small>{t("review.calendar")}</small><strong><bdi>{h.date_band.normalized}</bdi></strong></section>
                    </div>}
                    {h.date_band.options?.map((option,slot)=>
                      <section className="date-option" key={slot}>
                        <small>{t("review.cropLine",{n:option.line})} · {option.label}</small>
                        <bdi>{option.raw}</bdi><strong>{option.normalized}</strong>
                        {item.source_field?.normalized && <small data-date={signingRelation(item.source_field.normalized,option.normalized)}>
                          {t(`review.signing.${signingRelation(item.source_field.normalized,option.normalized)}`)}
                        </small>}
                      </section>)}
                    <p>{t("review.dateNotice")}</p>
                    {onLocate && <button type="button" className="link" onClick={()=>{
                      setActiveHit(index);
                      onLocate({pageIndex:h.page_index,atomId:h.atom_id,polygon:h.date_band!.region,magnify:true});
                    }}>{t("review.bandLocate")} <Icon name="expand" size={12}/></button>}
                  </section>}
                  {h.price_band && !h.price_limit && (!pinned || receipt.gross_selection) && <section className="cny-check price-band" data-result={h.price_band.tax_status==="mismatch" || h.price_band.first_read?.status==="mismatch" || h.price_band.comparison_rows?.status==="different"?"mismatch":h.price_band.status}>
                    <header><strong>{t(h.price_band.engine==="E10"?"review.localPrice":"review.band")}</strong><b>{t(h.price_band.tax_status==="mismatch"?"review.taxMismatch":h.price_band.first_read?.status==="mismatch" || h.price_band.comparison_rows?.status==="different"?"review.engineMismatch":h.price_band.first_read?.words_status==="mismatch"?"review.firstWordsMismatch":h.price_band.status==="region_only" && h.price_band.boundary?"review.checkTaxMark":`written.${h.price_band.status}`)}</b></header>
                    {h.price_band.aligned && <small>{t("review.suffix")}</small>}
                    {h.price_band.role==="gross"&&<small>{t("review.grossRole")} · {t(`written.${h.price_band.status}`)}</small>}
                    {h.price_band.comparison_rows && <GrossReadings comparison={h.price_band.comparison_rows}
                      locate={regional=>{
                        if(regional){
                          setActiveHit(index);
                          onLocate?.({pageIndex:h.page_index,atomId:h.atom_id,polygon:h.price_band!.region,magnify:true});
                          hitList.current?.querySelector<HTMLElement>(`li[data-row="${index}"] .band-proof`)?.scrollIntoView({block:"nearest"});
                        } else {
                          const i=receipt.hits.findIndex(v=>v.atom_id===h.price_band?.comparison_rows?.atom_id);
                          if(i>=0)selectHit(i);
                        }
                      }}/>}
                    {h.price_band.status==="region_only" && h.price_band.boundary &&
                      <p className="pair-hold">{t("review.partialTax")}</p>}
                    {(h.price_band.status!=="region_only" || h.price_band.boundary) && <div>
                      <section><small>{t("written.digits")}</small>
                        <strong><PrintedFigures digits={h.price_band.digits}/></strong>
                        {h.price_band.digit_layout && <small>{t("review.wrappedDigits")}</small>}
                      </section>
                      {!("words" in h.price_band)
                        ? <section><small>{t("review.noWrittenPair")}</small></section>
                        : <section><small>{t("written.words")}</small><strong className="gross-words">{h.price_band.words}</strong>
                          <small>{t("written.converted",{value:h.price_band.computed})}</small></section>}
                    </div>}
                    {h.price_band.tax_status && <section className="gross-tax" data-state={h.price_band.tax_status}>
                      <small>{t("review.taxEquation")}</small>
                      <strong><bdi>{h.price_band.net} + {h.price_band.tax} = {h.price_band.tax_sum}</bdi></strong>
                      <small>{t(h.price_band.tax_status==="match"?"review.taxMatch":"review.taxMismatch")}</small>
                    </section>}
                    {h.price_band.first_read&&<button type="button" className="gross-first"
                      data-state={h.price_band.first_read.words_status==="mismatch"?"mismatch":h.price_band.first_read.status==="unclear" || h.price_band.first_read.uncertain_marker || h.price_band.first_read.section_status?"unreadable":h.price_band.first_read.status}
                      onClick={()=>{
                        const i=receipt.hits.findIndex(row=>row.atom_id===h.price_band?.first_read?.atom_id);
                        if(i!==-1)selectHit(i);
                      }}>
                      <span>{engines[h.price_band.first_read.engine??"E09"]} · {t("written.digits")}<Icon name="arrow" size={14}/></span>
                      <strong><bdi>{h.price_band.first_read.uncertain_marker && <mark>{h.price_band.first_read.uncertain_marker}</mark>}{h.price_band.first_read.digits}</bdi></strong>
                      {h.price_band.first_read.digit_layout==="wrapped" && <small>{t("review.wrappedDigits")}</small>}
                      {h.price_band.first_read.section_status && <small>{t("review.unknownSection")}</small>}
                      {h.price_band.first_read.uncertain_marker && <small>{t("review.unknownCurrency")}</small>}
                      {h.price_band.first_read.words_status==="mismatch" && <small>{t("review.firstWordsMismatch")}</small>}
                      <small>{t(h.price_band.first_read.digit_layout && !h.price_band.first_read.words_status
                        ? h.price_band.first_read.sequence_status==="same"?"review.sequenceSame":"review.sequenceDifferent"
                        : h.price_band.first_read.status==="unclear"
                        ? h.price_band.first_read.sequence_status==="same"?"review.separatorSame":"review.separatorDifferent"
                        : h.price_band.first_read.status==="match"?"review.sameNumber":"review.differentNumber")}</small>
                    </button>}
                    {h.price_band.first_read?.start_atom && <button type="button" className="link" onClick={()=>{
                      const i=receipt.hits.findIndex(row=>row.atom_id===h.price_band?.first_read?.start_atom);
                      if(i!==-1)selectHit(i);
                    }}>{t("review.firstLine")} <Icon name="arrow" size={12}/></button>}
                    {!gross && <p>{t(item.missing_source?"review.bandNotice":"review.bandCheck")}</p>}
                    {onLocate && <button type="button" className="link" onClick={()=>{
                      setActiveHit(index);
                      onLocate({pageIndex:h.page_index,atomId:h.atom_id,polygon:h.price_band!.region,magnify:true});
                    }}>{t("review.bandLocate")} <Icon name="expand" size={12}/></button>}
                  </section>}
                  {(!pinned || receipt.gross_selection) && (h.price_band?.engine==="E10" || h.date_band?.engine==="E10") &&
                    <BandPreview markers={h.price_band?.markers??h.date_band?.markers} key={receipt.receipt_id} item={item.id} receipt={receipt.receipt_id} page={h.page_index}/>}
                  {h.split_check && !pinned && <section className="cny-check split-check" data-result={h.split_check.tax_status==="mismatch"?"mismatch":h.split_check.status}>
                    <strong>{t("review.splitCheck")} · {t(`written.${h.split_check.status}`)}</strong>
                    <p>{h.split_check.words} → <bdi>{h.split_check.computed}</bdi></p>
                    <div className="split-locations">
                      <button type="button" aria-pressed={activeHit===index} onClick={()=>selectHit(index,undefined,true)}>
                        <span>{t("review.headRow")}<Icon name="expand" size={12}/></span>
                        <strong><bdi>{h.split_check.head}</bdi></strong>
                      </button>
                      <button type="button" aria-pressed={receipt.hits[activeHit]?.atom_id===h.split_check.next_atom} onClick={()=>{
                        const i=receipt.hits.findIndex(row=>row.atom_id===h.split_check?.next_atom);
                        if(i!==-1)selectHit(i,undefined,true);
                      }}>
                        <span>{t("review.tailRow")}<Icon name="expand" size={12}/></span>
                        <strong><bdi>{h.split_check.tail}</bdi></strong>
                      </button>
                    </div>
                    {h.split_check.page_sources && <p className="split-sources">
                      {h.split_check.page_sources.length ? t("review.readingSources") : t("review.partialSources")}
                      {h.split_check.page_sources.map(engine=><b key={engine}>
                        {{PDF_TEXT:t("ocr.layer"),E09:"Tesseract",E10:"PP-OCRv5 Mobile"}[engine]}
                      </b>)}
                    </p>}
                    {!h.split_check.page_sources && h.split_check.status==="match" && !h.split_check.selectable &&
                      <p className="pair-hold">{t("review.pairHold")}</p>}
                    {h.split_check.tax_status && <section className="gross-tax" data-state={h.split_check.tax_status}>
                      <small>{t("review.taxEquation")}</small>
                      <strong><bdi>{h.split_check.net} + {h.split_check.tax} = {h.split_check.tax_sum}</bdi></strong>
                      <small>{t(h.split_check.tax_status==="match"?"review.taxMatch":"review.taxMismatch")}</small>
                    </section>}
                    {h.split_check.page_sources ? <p className="pair-hold">{t("review.compareOriginal")}</p>
                      : <small>{t("review.splitCheckHint")}</small>}
                  </section>}
                  {item.missing_source && !pinned && h.split_check?.selectable && mayWrite &&
                    <button type="button" className="join-amount" disabled={busy||excluded||!!otherHolder||!!value && value!==h.split_check.computed}
                      onClick={()=>void loadEvidence({pair:[h.atom_id,h.split_check!.next_atom]})}>{t("review.joinPair")}</button>}
                  {item.missing_source && h.price_hint && !h.price_warning && !h.price_limit && !h.price_band && !pinned && <div className="split-draft">
                    <strong>{t("review.priceMatch")} · <bdi>{h.price_hint.raw}</bdi></strong>
                    <p>{t("review.priceCaution")}</p>
                    {mayWrite && <button type="button" disabled={busy||excluded||otherHolder||!!value}
                      onClick={()=>void loadEvidence({selected:h.atom_id,draft:h})}>{t("review.priceDraft")}</button>}
                  </div>}
                  {item.missing_source && !pinned && <div className="line-options">
                    {h.polygon && <button type="button" disabled={busy}
                      onClick={() => void loadEvidence(h.gap_index !== undefined ? {gapIndex:h.gap_index} : {selected:h.atom_id})}>{t(h.gap_index !== undefined ? "review.selectRegion" : "review.selectLine")}</button>}
                    {!browsingContext && search.trim() && h.kind==="line" &&
                      <button type="button" className="link" disabled={busy}
                        onClick={() => void loadEvidence({around:h})}>{t("review.nearby")}</button>}
                  </div>}
                  {!!h.name_words?.length && onLocate && <div className="name-words">
                    <strong>{t("review.nameWords")}</strong>
                    {h.name_words.map((word,i)=><button key={i} type="button" onClick={()=>{
                      setActiveHit(index);
                      onLocate({pageIndex:h.page_index,atomId:h.atom_id,polygon:word.polygon,magnify:true});
                    }}>{word.text} <Icon name="expand" size={13}/></button>)}
                  </div>}
                  {[h.format_reread ?? h.name_reread].map(proposal=>proposal && <div key={proposal.candidate_id} className="amount-reread name-reread">
                    <b>{t("review.nameCompare")}</b>
                    {[proposal.original,h.format_reread?.reading ?? proposal.value].map((name,i)=>{
                      const pos = proposal.index;
                      return <div key={i}><small>{i===0?t("review.firstPass"):t("review.reread")+" · "+proposal.engine}</small>
                        <strong>{name.slice(0,pos)}<mark>{name[pos]}</mark>{name.slice(pos+1)}</strong>
                      </div>;
                    })}
                    {h.format_reread && proposal.value !== h.format_reread.reading &&
                      <div><small>{t("workbench.value")}</small><strong>{proposal.value}</strong></div>}
                    <p>{t("review.nameHint")}</p>
                    <footer>
                      {onLocate && <button type="button" className="link" onClick={()=>{
                        setActiveHit(index);
                        onLocate({pageIndex:h.page_index,atomId:h.atom_id,polygon:proposal.polygon,magnify:true});
                      }}>{t("review.locateReread")}</button>}
                      {mayDecide && <button type="button" disabled={busy || !!value} onClick={()=>{
                        setValue(proposal.value);
                        document.getElementById(`rv-value-${item.id}`)?.focus();
                      }}>{t("review.draftReread")}</button>}
                    </footer>
                  </div>)}
                  {h.amount_reread && <div className="amount-reread">
                    <div><small>{t("review.firstPass")}</small>
                      <strong><FirstAmount value={item.source_field?.raw} mark={h.amount_reread.inserted_mark}/></strong></div>
                    <div><small>{t("review.reread")} · {h.amount_reread.engine}</small>
                      <strong>{h.amount_reread.inserted_mark?h.amount_reread.raw:<><mark>{h.amount_reread.raw[0]}</mark>{h.amount_reread.raw.slice(1)}</>}</strong></div>
                    <p>{t(h.amount_reread.inserted_mark ? "review.insertedMark" : h.amount_reread.summary_checked ? "review.summaryHint" : unclearPrefix ? "review.prefixHint" : "review.rereadHint")}</p>
                    <footer>
                      {onLocate && <button type="button" className="link" onClick={() => {
                        setActiveHit(index);
                        onLocate({pageIndex:h.page_index, atomId:h.atom_id, polygon:h.amount_reread!.polygon});
                      }}>{t("review.locateReread")}</button>}
                      {mayDecide && <button type="button" disabled={busy} onClick={() => {
                        setValue(h.amount_reread!.value);
                        document.getElementById(`rv-value-${item.id}`)?.focus();
                      }}>{t("review.draftReread")}</button>}
                    </footer>
                  </div>}
                  {h.readings?.some(r=>r.number_spans!==undefined) &&
                    <p className="number-notice"><strong>{t("reviewReason.OCR_NUMBER_CONFLICT")}</strong> {t("review.numberGuide")}</p>}
                  {h.ocr_overlap && <p className="overlap-notice">
                    <strong>{t(h.ocr_overlap==="number"?"reviewReason.OCR_OVERLAPPING_NUMBER":"reviewReason.OCR_OVERLAPPING_ROW")}</strong>
                    {t("review.overlapGuide")}</p>}
                  {h.review_required && h.readings?.length === 1 && <p className="meta">{t("ade.oneReading")}</p>}
                  {h.readings?.map((reading, i) => <div key={i} className="review-alternative"
                    data-differs={!reading.scope && reading.text !== h.text}>
                    <code>{reading.engine}</code>
                    {reading.scope ? <small>{t("read.spanning")}</small> : h.readings?.some(r => !r.scope && r.text !== h.text) &&
                      <small>{t(reading.text === h.text ? "ade.currentText" : "ade.otherText")}</small>}
                    {reading.scope==="multiple_regions"
                      ? <span><SpanningReading row={reading.text} cell={h.text}/></span>
                      : <NumberReading text={reading.text} spans={reading.number_spans}/>}
                    {reading.number_spans?.length===0 && <small>{t("review.noNumber")}</small>}
                    {reading.polygon?.length ? <button type="button" className="source-box"
                      aria-pressed={index===activeHit && sourceIndex===i}
                      aria-label={t("review.locateSource",{engine:reading.engine})}
                      onClick={()=>selectHit(index,undefined,false,index===activeHit && sourceIndex===i ? undefined : i)}>
                      <Icon name="expand" size={12}/>{t(index===activeHit && sourceIndex===i?"review.backToLine":"review.showSource")}
                    </button> : <small>{t("review.noSourceBox")}</small>}
                  </div>)}
                  {receipt.alternatives?.filter(a => a.atom_id === h.atom_id).map((alt, i) =>
                    <div className="review-alternative" key={i}>
                      <strong>{t(invoiceNotice(item.reason_codes,alt)??"review.candidate")} · <Value v={alt.value ?? alt.raw}/></strong>
                      {alt.value && mayDecide && !invoiceNotice(item.reason_codes,alt) && <button type="button" disabled={busy}
                        onClick={() => {
                          setValue(alt.value ?? "");
                          const slot=choices.findIndex(c=>c.index===index && c.raw===alt.raw && c.value===alt.value);
                          selectHit(index,slot<0?undefined:slot);
                        }}>{t("review.draftCandidate")}</button>}
                    </div>)}
                  {!h.polygon ? <span className="meta"> ({t("review.noCoordinates")})</span> : null}
                </li>
              );})}
            </ul>
            {!onLocate && receipt.hits[activeHit] && <ReviewSource key={receipt.hits[activeHit].page_index}
              documentId={item.document_id} revision={receipt.revision} hit={selectedBox ? {...receipt.hits[activeHit],polygon:selectedBox} : receipt.hits[activeHit]}/>}
            </>
          ) : (
            <p className="meta">{t("review.evidenceNeeded")}</p>
          )}
          {mayWrite && <>
          {fieldName(item.target) ? (
            <>
              <label htmlFor={`rv-value-${item.id}`}>{t("review.value")}</label>
              {violatesTemplate && !absent && <p className="banner warn">{t("review.templateHold")}</p>}
              {absent && !item.missing_source && <p className="banner warn">{t("review.noAccept")}</p>}
              {item.field_type==="date" && <p id={`rv-date-${item.id}`} className={invalidDate?"banner warn":"meta"} aria-live="polite">
                {t(invalidDate?"review.dateInvalid":"review.dateHelp")}
              </p>}
              {draftSource && !pairSelected && <p className="price-warning">{t("review.priceCaution")}</p>}
              <input readOnly={!!locked || !!pairSelected} aria-invalid={invalidDate} aria-describedby={item.field_type==="date"?`rv-date-${item.id}`:undefined} id={`rv-value-${item.id}`} value={value} onChange={(e) => {setDraftSource(null);setValue(e.target.value);}} style={{ width: "100%" }} />
            </>
          ) : null}
          <label htmlFor={`rv-note-${item.id}`}>{t("review.note")}</label>
          <small className="meta">{t("review.noteScope")}</small>
          <input id={`rv-note-${item.id}`} value={note} onChange={(e) => setNote(e.target.value)} style={{ width: "100%" }} maxLength={500} />
          <div className="toolbar decision-actions" style={{ marginTop: 8 }}>
            {comparingInvoice && !value.trim() && !item.missing_source ?
              <button type="button" disabled={busy} onClick={()=>selectHit(primary.index)}>{t("review.backToInvoice")}</button> :
              !item.missing_source && <button type="button" className={value.trim() ? "" : "primary"} disabled={busy || !receipt || !mayDecide || !!value.trim() || holdsAmount || !!receipt?.signing_hold || absent || violatesTemplate} onClick={() => void decide("accept")}>
              {t("review.accept")}
            </button>}
            {fieldName(item.target) ? (
              <button type="button" className={value.trim() ? "primary" : ""} disabled={busy || !receipt || !mayDecide || !value.trim() || invalidDate || (!!locked && locked.value!==value) || (!!item.missing_source && !pinned)} onClick={() => void decide("correct")}>
                {t("review.correct")}
              </button>
            ) : null}
            <button type="button" className="danger" disabled={busy || !receipt || !mayDecide} onClick={() => void decide("reject")}>
              {t(item.missing_source ? "review.keepMissing" : "review.reject")}
            </button>
          </div>
          </>}
        </>
      ) : null}
      {item.decisions.length > 0 ? (
        <>
          <h3>{t("review.history")}</h3>
          <table className="data" aria-label={t("review.history")}>
            <thead><tr>
              <th>{t("review.decision")}</th><th>{t("workbench.value")}</th>
              <th>{t("review.reviewer")}</th><th>{t("workbench.stage")}</th><th>{t("review.effective")}</th>
            </tr></thead>
            <tbody>
              {item.decisions.map((d) => (
                <tr key={d.id}>
                  <td>{t(`review.${d.decision}`)}
                    {d.note && <div className="review-note"><strong>{t("review.note")}</strong> {d.note}</div>}
                  </td>
                  <td>{d.value ?? "—"}</td>
                  <td className="mono">{d.decided_by}</td>
                  <td>{d.stage}</td>
                  <td>{d.effective ? t("common.yes") : (d.stale_reason ?? t("common.no"))}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      ) : null}
    </section>
  );
}
