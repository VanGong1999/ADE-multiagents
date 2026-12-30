import { useEffect, useRef, useState } from "react";

import { artifactUrl, releaseBlob } from "../api/client";
import type { Atom, Page, Point } from "../api/types";
import { useI18n } from "../i18n";
import { EvidenceLens } from "./EvidenceLens";
import { ErrorBanner } from "./common";

export interface Highlight {
  atomId: string;
  transcript?:string;
  showSurroundings?:boolean;
  polygon: Point[];
}

export type Rotation = 0 | 90 | 180 | 270;

/**
 * Stage transform for a page of scaled size w×h rotated clockwise by `rot`; returns the CSS transform
 * and the bounding box the wrapper must occupy. Overlay coordinates stay in original render pixels
 * because the SVG shares the stage transform and uses the page's pixel viewBox.
 */
export function stageTransform(w: number, h: number, rot: Rotation): { transform: string; box: [number, number] } {
  switch (rot) {
    case 90:
      return { transform: `translate(${h}px, 0) rotate(90deg)`, box: [h, w] };
    case 180:
      return { transform: `translate(${w}px, ${h}px) rotate(180deg)`, box: [w, h] };
    case 270:
      return { transform: `translate(0, ${w}px) rotate(270deg)`, box: [h, w] };
    default:
      return { transform: "none", box: [w, h] };
  }
}

const points = (poly: Point[]) => poly.map(([x, y]) => `${x},${y}`).join(" ");

export function PageCanvas({
  page,
  zoom,
  rotation,
  showLines,
  highlights,
  gaps,
  repairBox,
  repairTarget,
  lens,
  closeLens,
  selectedAtom,
  onPick,
}: {
  page: Page;
  zoom: number;
  rotation: Rotation;
  showLines: boolean;
  highlights: Highlight[];
  repairTarget?: [number, number, number, number] | null;
  repairBox?: [number, number, number, number] | null;
  gaps?: [number, number, number, number][];
  lens?:boolean;
  closeLens?:()=>void;
  selectedAtom: string | null;
  onPick: (atom: Atom, point: Point) => void;
}) {
  const { t } = useI18n();
  const [image,setImage] = useState<HTMLImageElement|null>(null);
  const focus = highlights.find(h=>h.atomId===selectedAtom) ?? highlights[0];
  const [src, setSrc] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);
  const repairRef = useRef<SVGRectElement>(null);
  useEffect(() => {
    if (repairBox && src) repairRef.current?.scrollIntoView({ block: "nearest", inline: "nearest" });
  }, [repairBox, src]);
  const epoch = useRef(0);
  const artifact = page.render_artifact_id;
  useEffect(() => {
    const mine = ++epoch.current;
    const ctl = new AbortController();
    let url: string | null = null;
    setImage(null);
    setSrc(null);
    setError(null);
    if (artifact) {
      artifactUrl(artifact, ctl.signal).then(
        (u) => {
          url = u;
          if (mine === epoch.current) setSrc(u);
          else releaseBlob(u);
        },
        (e: unknown) => {
          if (mine === epoch.current && !(e instanceof DOMException && e.name === "AbortError")) setError(e);
        },
      );
    }
    return () => {
      ctl.abort();
      if (url) releaseBlob(url);
    };
  }, [artifact]);

  const w = page.width_px * zoom;
  const h = page.height_px * zoom;
  const { transform, box } = stageTransform(w, h, rotation);
  const lines = showLines ? page.atoms.filter((a) => (a.kind === "line" || (a.kind === "block" && a.attributes?.text_unit === true)) && a.polygon) : [];
  return (
    <><div className="canvas-wrap">
      {error ? <ErrorBanner error={error} /> : null}
      {!artifact ? <div className="banner warn">{t("workbench.failedPage")}</div> : null}
      <div style={{ width: box[0], height: box[1], position: "relative" }} data-rotation={rotation}>
        <div
          className="stage"
          style={{ width: w, height: h, position: "absolute", left: 0, top: 0, transformOrigin: "0 0", transform }}
        >
          {src ? (
            <img onLoad={e=>setImage(e.currentTarget)} src={src} width={w} height={h} alt={t("workbench.page", { n: page.page_index + 1 })} draggable={false} />
          ) : null}
          <svg
            className="overlay"
            width={w}
            height={h}
            viewBox={`0 0 ${page.width_px} ${page.height_px}`}
            aria-hidden="true"
          >
            {lines.map((a) => (
              <polygon
                key={a.atom_id}
                className={a.atom_id === selectedAtom ? "line selected" : "line"}
                data-atom={a.atom_id}
                points={points(a.polygon ?? [])}
                onClick={event => {
                  const matrix = event.currentTarget.getScreenCTM();
                  if (!matrix) return;
                  const point = new DOMPoint(event.clientX, event.clientY).matrixTransform(matrix.inverse());
                  onPick(a, [point.x, point.y]);
                }}
              />
            ))}
            {src && gaps?.map(([left, top, right, bottom], index) => (
              <rect key={index} className="coverage-gap" x={left} y={top} width={right - left} height={bottom - top} />
            ))}
            {src && repairBox && <rect ref={repairRef} className="repair-region" x={repairBox[0]} y={repairBox[1]}
              width={repairBox[2] - repairBox[0]} height={repairBox[3] - repairBox[1]}/>}
            {src && repairTarget && <rect className="repair-target" x={repairTarget[0]} y={repairTarget[1]}
              width={repairTarget[2] - repairTarget[0]} height={repairTarget[3] - repairTarget[1]}/>}
            {highlights.map((hl) => (
              <polygon
                key={`hl-${hl.atomId}`}
                className={hl.atomId === selectedAtom ? "evidence selected" : "evidence"}
                data-evidence={hl.atomId}
                points={points(hl.polygon)}
              />
            ))}
          </svg>
        </div>
      </div>
    </div>
    {lens && closeLens && focus && image && image.src===src &&
      image.naturalWidth===page.width_px && image.naturalHeight===page.height_px &&
      <EvidenceLens key={JSON.stringify([page.page_index,focus.atomId,!!focus.showSurroundings])}
        showSurroundings={focus.showSurroundings} image={image} polygon={focus.polygon} page={page.page_index}
        transcript={focus.transcript??page.atoms.find(a=>a.atom_id===focus.atomId)?.text} close={closeLens}/>}
    </>
  );
}
