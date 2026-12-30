import { useEffect, useRef, useState } from "react";
import { downloadUrl, releaseBlob } from "../api/client";
import { useI18n } from "../i18n";

import type { CropMarker } from "../api/types";

interface Props { markers?: CropMarker[]; item: string; receipt: string; page: number }

export function BandPreview({item, receipt, page, markers}: Props) {
  const { t } = useI18n();
  const viewport = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState<[number,number]>();
  const [selected, setSelected] = useState<CropMarker>();
  const [open, setOpen] = useState(false);
  const [zoom, setZoom] = useState(false);
  const [url, setUrl] = useState("");
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    if (!open) return;
    const abort = new AbortController();
    let active = "";
    const path = `/api/v1/reviews/${encodeURIComponent(item)}/receipts/${encodeURIComponent(receipt)}/bands/${page}`;
    downloadUrl(path, "GET", {signal: abort.signal}).then(({url}) => {
      if (abort.signal.aborted) return releaseBlob(url);
      active = url;
      setUrl(url);
    }).catch(() => {
      if (!abort.signal.aborted) setFailed(true);
    });
    return () => {
      abort.abort();
      if (active) releaseBlob(active);
    };
  }, [open, item, receipt, page]);

  useEffect(() => {
    const container=viewport.current;
    if (!container || !zoom || !selected || !size) return;
    const left=Math.min(...selected.polygon.map(p=>p[0]));
    const top=Math.min(...selected.polygon.map(p=>p[1]));
    container.scrollTo(Math.max(0,left-18), Math.max(0,top-50));
    container.focus({preventScroll:true});
  }, [selected, zoom, size]);

  return <section className="band-proof">
    <button type="button" aria-expanded={open} onClick={() => {
      setSize(undefined);
      setSelected(undefined);
      setUrl("");
      setFailed(false);
      setZoom(false);
      setOpen(!open);
    }}>{t(open ? "review.hideCrop" : "review.showCrop")}</button>
    {open && (failed ? <p role="alert">{t("review.staleCrop")}</p> : !url ?
      <p role="status">{t("review.loadingCrop")}</p> : <>
        <button type="button" className="link" aria-pressed={zoom}
          onClick={() => setZoom(!zoom)}>{t(zoom ? "review.fitCrop" : "review.zoomCrop")}</button>
        {markers?.length && size ? <div className="crop-lines">
          {markers.map(m=><button key={m.line} type="button" aria-pressed={selected===m}
            onClick={()=>{setSelected(selected===m ? undefined : m); setZoom(selected!==m);}}>
            {t("review.cropLine",{n:m.line})}
          </button>)}
        </div> : null}
        <div ref={viewport} className="band-raster" data-zoom={zoom} tabIndex={zoom ? 0 : -1}>
          <div style={{width:zoom && size ? size[0] : "100%"}}>
            <img src={url} alt={t("review.cropAlt", {n:page+1})} onError={() => setFailed(true)}
              onLoad={e=>setSize([e.currentTarget.naturalWidth,e.currentTarget.naturalHeight])}/>
            {selected && size && <svg aria-hidden="true" viewBox={`0 0 ${size[0]} ${size[1]}`}>
              <polygon points={selected.polygon.map(p=>p.join(",")).join(" ")} vectorEffect="non-scaling-stroke"/>
            </svg>}
          </div>
        </div>
        {zoom && <small>{t("review.scrollCrop")}</small>}
      </>)}
  </section>;
}
