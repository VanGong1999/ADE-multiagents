import {expect,it} from "vitest";
import {focusBox,moveBox,scaleBox, type Box} from "./sourceView";

const page:Box=[0,0,2000,3000];
it("zooms around the chosen source pixel and bounds panning within the render",()=>{
  const area=focusBox(2000,3000,[[200,400],[460,400],[460,440],[200,440]]);
  expect(area).toEqual([160,360,340,120]);
  const zoom=scaleBox(page,area,0.5,[230,400]);
  expect(zoom).toEqual([195,380,170,60]);
  expect(moveBox(page,zoom,-400,4000)).toEqual([0,2940,170,60]);
  expect(scaleBox(page,zoom,100)).toEqual(page);
  expect(area).toEqual([160,360,340,120]);
});
it("keeps the viewport bounded after repeated zoom or a corner selection",()=>{
  expect(focusBox(2000,3000,[])).toEqual(page);
  let box=focusBox(2000,3000,[[0,0],[10,0],[10,12],[0,12]]);
  for(let i=0;i<100;i++)box=scaleBox(page,box,0.25);
  expect(Math.max(box[2],box[3])).toBe(32);
  expect(box.every(Number.isFinite)).toBe(true);
});
