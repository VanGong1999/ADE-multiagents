import {describe,expect,it} from "vitest";
import {keywords,previewRules,type RuleFile} from "./filenameRules";

const row:RuleFile = {file:{name:"ＡＢ_合同.PDF"},id:"a",issue:null,state:"waiting",schemaChoice:null};
const targets = new Map([["contract","Contract"],["registry:v1","Purchase · v1"]]);
const rule = {keywords:"ab，合同",template:"contract"};

describe("filename rules",()=>{
  it("folds width and case, deduplicates terms and ignores extensions",()=>{
    expect(keywords("ＡＢ，ab、合同, ,")).toEqual(["ab","合同"]);
    const plan=previewRules([row],[rule,{keywords:"pdf",template:"registry:v1"}],targets);
    expect(plan.suggestions.get("a")).toEqual({template:"contract",term:"ab"});
  });
  it("treats metacharacters literally",()=>{
    expect(previewRules([row],[{...rule,keywords:".*"}],targets).suggestions.size).toBe(0);
  });
  it("allows several rules for one version but does not break ties across templates",()=>{
    const other={keywords:"合同",template:"registry:v1"};
    expect(previewRules([row],[rule,rule],targets).suggestions.size).toBe(1);
    for(const rules of [[rule,other],[other,rule]]){
      const plan=previewRules([row],rules,targets);
      expect(plan.suggestions.size).toBe(0);
      expect(plan.conflicts.get(row.id)?.sort()).toEqual(["contract","registry:v1"]);
    }
  });
  it("does not partially apply incomplete or unavailable rules",()=>{
    for (const bad of [{...rule,keywords:" , "},{...rule,template:"registry:missing"}]) {
      const plan=previewRules([row],[rule,bad],targets);
      expect(plan.incomplete).toBe(true);
      expect(plan.suggestions.size).toBe(0);
    }
  });
  it("skips submitted, failed, recovered, rejected, pending checks and explicit choices including none",()=>{
    for (const patch of [{stamp:"saved"},{issue:undefined},{issue:"empty"},{state:"submitted"},
      {state:"sending"},{state:"failed"},{schemaChoice:""},{schemaChoice:"auto"},{schemaChoice:"registry:v1"}]){
      expect(previewRules([{...row,...patch}],[rule],targets).candidates).toEqual([]);
    }
  });
});
