import type {Point} from "../api/types";

export type Box=[number,number,number,number];
export function focusBox(width:number,height:number,poly:Point[]):Box {
  if(!poly.length) return [0,0,width,height];
  const xs=poly.map(p=>p[0]),ys=poly.map(p=>p[1]);
  const margin=Math.max(24,Math.max(...ys)-Math.min(...ys));
  const x=Math.max(0,Math.min(...xs)-margin),y=Math.max(0,Math.min(...ys)-margin);
  return [x,y,Math.max(1,Math.min(width,Math.max(...xs)+margin)-x),
    Math.max(1,Math.min(height,Math.max(...ys)+margin)-y)];
}

export function moveBox(page:Box,box:Box,dx:number,dy:number):Box {
  const [x,y,w,h]=box;
  return [Math.max(0,Math.min(page[2]-w,x+dx)),Math.max(0,Math.min(page[3]-h,y+dy)),w,h];
}

// Keep the same point on screen unless that would pan past the edge of the render.
export function scaleBox(page:Box,box:Box,factor:number,point?:Point):Box {
  const [x,y,w,h]=box;
  const [px,py]=point??[x+w/2,y+h/2];
  const ratio=Math.max(Math.min(1,32/Math.max(w,h)),factor);
  const nw=Math.min(page[2],w*ratio),nh=Math.min(page[3],h*ratio);
  return moveBox(page,[x,y,nw,nh],(px-x)*(1-nw/w),(py-y)*(1-nh/h));
}
