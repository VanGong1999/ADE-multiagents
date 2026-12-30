import type {Engine} from "../api/types";
import {useI18n} from "../i18n";

// Only an explicitly loaded local pair can change the interactive default.
// Do not add a remote engine when the server advertises more capabilities.
export function localPair(readers:Engine[]) {
  return readers.length===2 && ["E09","E10"].every(id=>readers.some(e=>
    e.id===id && e.scan_options===true && e.enabled_in_profile && e.dispatchable && e.provider_loaded && !e.input_scope));
}

export function LocalRouting({engine,mode,scanTools=true}:{engine:string;mode:string;scanTools?:boolean}) {
  const {t}=useI18n();
  const dual=engine!=="E10" && (engine==="multi" || ["audit","accurate"].includes(mode));
  const dynamic=engine==="dynamic" && !dual;
  return <section className="mobile-ocr" aria-label={t("ocr.cpuLocal")}>
    <header><strong>{t("ocr.cpuLocal")}</strong><span>{t("ocr.firstPass",{n:dual?2:1})}</span></header>
    {dynamic ? <>
      <dl className="reader-priority">
        <dt>PP-OCRv5 Mobile</dt><dd>{t("ocr.mobileFirst")}</dd>
        <dt>Tesseract</dt><dd>{t("ocr.tessFirst")}</dd>
      </dl>
      <p>{t(mode==="balanced"?"ocr.localStandby":"ocr.localFast")}</p>
    </> : <p>{t(dual?"ocr.cpuBoth":"ocr.cpuSingle")}</p>}
    <small>{t("ocr.cpuLayer")}</small>
    {engine==="dynamic" && scanTools && <small>{t("ocr.singleTools")}</small>}
  </section>;
}
