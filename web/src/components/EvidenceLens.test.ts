import {expect,it} from "vitest";
import {evidenceCrop} from "./EvidenceLens";

it("clips surrounding currency context to real page pixels",()=>{
  expect(evidenceCrop([[5,2],[90,2],[90,24],[5,24]],100,32))
    .toEqual({x:0,y:0,w:100,h:32,left:5,right:90});
  expect(evidenceCrop([[100,80],[190,80],[190,100],[100,100]],300,200))
    .toEqual({x:40,y:70,w:190,h:40,left:100,right:190});
});
it("never manufactures a crop from a missing or off-page polygon",()=>{
  expect(evidenceCrop([],200,200)).toBeNull();
  expect(evidenceCrop([[240,2],[250,2],[240,20]],200,200)).toBeNull();
  expect(evidenceCrop([[NaN,0],[10,10],[0,10]],200,200)).toBeNull();
});

it("keeps the original ticks and bounds the expanded signing area on the same page",()=>{
  const poly:[number,number][]=[[100,80],[190,80],[190,100],[100,100]];
  expect(evidenceCrop(poly,600,440,true)).toEqual({x:20,y:40,w:410,h:120,left:100,right:190});
  expect(evidenceCrop(poly,210,110,true)).toEqual({x:20,y:40,w:190,h:70,left:100,right:190});
  expect(evidenceCrop(poly,50,440,true)).toBeNull();
  expect(poly[0]).toEqual([100,80]);
});
