import { describe, expect, it } from "vitest";
import { readLocations } from "./WorkbookLocator";

const line = "#/jobs/job_a/source/3/1/p1%3Arow%2F1%232";
const page = "#/jobs/job_a/page/3/0";

describe("Excel source locations", () => {
  it("groups duplicate readings without mixing jobs, pages or revisions", () => {
    const codes = [line, page, line.replace("job_a", "job_b"), line.replace("/3/", "/4/")];
    const { locations, error } = readLocations([line, ...codes, ""].join("\r\n"));
    expect(error).toBe(0);
    expect([...locations.keys()]).toEqual(codes);
    expect(locations.get(line)?.source).toEqual({ revision:3, page:1, atom:"p1:row/1#2" });
    expect(locations.get(page)?.source).toEqual({ revision:3, page:0, atom:null });
  });
  it("keeps named fields distinct from their citations and from other records", () => {
    const field = "#/jobs/job_a/field/3/0/records%5B0%5D.amount";
    const other = "#/jobs/job_a/field/3/1/records%5B1%5D.amount";
    const {locations,error} = readLocations([line,field,other,field,page].join("\n"));
    expect(error).toBe(0);
    expect([...locations.keys()]).toEqual([line,field,other,page]);
    expect(locations.get(field)?.field).toEqual({revision:3,index:0,name:"records[0].amount"});
  });
  it.each(["#/jobs/job_a/field/1/0", "#/jobs/job_a/field/1/0/%00", "#/jobs/job_a/field/1/0/%ff",
    "#/jobs/job_a/field/1/00/amount", "https://example.org/"+line, "#/admin", "javascript:alert(1)", "source code",
    "#/jobs/job_a/source/3/1/%0A", page+"/line", line+"\t"+line, "#/jobs/job_a/page/0/1",
    "#/jobs/job_a/source/1/2/%ff", "#/jobs/job_a/page/3/01"])("rejects the entire list at %s", invalid => {
    const result = readLocations([line,invalid,page].join("\n"));
    expect(result.error).toBe(2);
    expect(result.locations.size).toBe(0);
  });
  it("bounds the pasted list before grouping", () => {
    expect(readLocations((line+"\n").repeat(200)).error).toBe(0);
    expect(readLocations((line+"\n").repeat(201)).error).toBe(-1);
    expect(readLocations("x".repeat(180001)).error).toBe(-1);
  });
});
