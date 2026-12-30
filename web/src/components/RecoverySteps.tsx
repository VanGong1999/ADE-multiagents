import type {DeskewReport} from "../api/types";
import {useI18n} from "../i18n";

/** Operation order comes from the pinned worker decision, never from UI defaults. */
export function RecoverySteps({report}:{report:DeskewReport}) {
  const {t}=useI18n();
  const r=report.recovery;
  if(!r)return null;
  const steps:string[]=[];
  if(r.red_pixels && r.length)steps.push(t("scanRecovery.red_stamp",{n:r.red_pixels}));
  const direction=r.reason==="aligned_horizontal"?"horizontal":r.reason==="aligned_vertical"?"vertical":r.reason;
  steps.push(t(`scanRecovery.${direction}`,{n:r.length??r.red_pixels}));
  if(r.contrast)steps.push(t(r.partial_ink?"scanRecovery.partialInk":"scanRecovery.contrast",{n:r.contrast.changed}));
  if(report.angle_ccw && (r.red_pixels || direction==="horizontal" || direction==="vertical")){
    const skew=t("scanRecovery.turn",{n:Math.abs(report.angle_ccw)});
    if(r.reason.startsWith("aligned_"))steps.splice(r.red_pixels ? 1 : 0,0,skew);
    else if(r.method && r.method!=="scan-recovery-v1")steps.push(skew);
    else steps.unshift(skew);
  }
  return <span className="recovery-steps">{steps.map((step,i)=>
    <strong key={i}>{i>0&&<i aria-hidden="true">→</i>}{step}</strong>)}</span>;
}
