import {expect,it} from "vitest";
import {summarize,type Score} from "./referenceScore";
import {href,parse} from "../router";

it("keeps indeterminate and pending pages out of document accuracy and tracks false positives",()=>{
  const score:Score={unscored:2,document_match:null,counts:{unsupported:1,truth:2,correct:1,wrong:0,missing:1,inserted:1,absent:1},
    fields:{amount:{status:"correct",strict:false,page_match:true,conflict:true}}};
  expect(summarize([{state:"resolved",score},{state:"disputed",score:null},{state:"unavailable",score:null}]))
    .toEqual({done:1,disputed:1,correct:1,truth:2,missing:1,wrong:0,inserted:1,grounded:1,unsupported:1,unscored:2,documents:0,matched:0});
});

it("preserves the batch and rejects malformed reference paths",()=>{
  const route={name:"references",batchId:"batch_"+"c".repeat(32)} as const;
  expect(parse(href(route))).toEqual(route);
  expect(parse(href(route)+"/unexpected").name).not.toBe("references");
});
