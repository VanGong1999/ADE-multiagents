import { describe, expect, it } from "vitest";

import { stageTransform } from "./components/PageCanvas";
import { href, parse, type Route } from "./router";

describe("router", () => {
  it("round-trips every route", () => {
    const routes: Route[] = [
      { name: "overview" },
      { name:"workbench", jobId:"job_abc123", source:{revision:3,page:0,atom:"p0:row/1#2"} },
      { name: "workbench", jobId:"job_abc123", field:{revision:3,index:0} },
      { name: "workbench", jobId:"job_abc123", tab:"timeline", focus:{id:"recognize#r2:pages:1,3",attempt:1}},
      { name:"workbench", jobId:"job_abc123", tab:"timeline", focus:{id:"recognize",attempt:2,issue:"unread"}},
      {name:"workbench", jobId:"job_abc123", tab:"timeline", focus:{id:"recognize",attempt:2,issue:"memory"}},
      { name: "upload" },
      { name: "jobs" },
      { name: "jobs",batchId:"batch_"+"b".repeat(32),check:"read_gaps" },
      { name: "references",batchId:"batch_"+"b".repeat(32) },
      { name: "workbench", jobId:"job_abc123", tab:"timeline", focus:{id:"reconcile",attempt:3,check:"conflict"} },
      { name: "workbench", jobId:"job_abc123", tab:"reviews", reviewId:"rvw_"+"a".repeat(26) },
      { name: "workbench", jobId:"job_abc123", tab:"revisions", compare:2 },
      { name: "workbench", jobId: "job_abc123" },
      { name: "workbench", jobId: "job_abc123", tab:"timeline", focus:{ id:"repair.2", attempt:2 } },
      { name: "reviews" },
      { name: "reviews",batchId:"batch_"+"b".repeat(32) },
      { name: "schemas" },
      { name: "graph", documentId: "doc_x" },
      { name: "admin" },
      { name: "benchmarks" },
    ];
    for (const r of routes) expect(parse(href(r))).toEqual(r);
  });

  it("rejects unsafe identifiers and unknown paths", () => {
    expect(parse("#/jobs/../../etc")).toEqual({ name: "jobs" });
    expect(parse("#/jobs/<script>")).toEqual({ name: "jobs" });
    expect(parse("#/graph/a%2Fb")).toEqual({ name: "overview" });
    expect(parse("#/jobs/job_1/timeline/%3cscript%3e/0")).toEqual({ name:"workbench", jobId:"job_1",tab:"timeline" });
    for(const bad of ["recognize/1/unknown","repair/1/failed","recognize/1/unread/extra"]) {
      expect(parse("#/jobs/job_1/timeline/"+bad)).toEqual({name:"workbench",jobId:"job_1",tab:"timeline"});
    }
    for(const bad of ["%ff","recognize%2Fother","%3Cscript%3E","%252F"]) {
      expect(parse(`#/jobs/job_1/timeline/${bad}/1`)).toEqual({ name:"workbench", jobId:"job_1",tab:"timeline" });
    }
    expect(parse("#/reviews/batch/invalid")).toEqual({name:"overview"});
    expect(parse("#/nowhere")).toEqual({ name: "overview" });
    expect(parse("")).toEqual({ name: "overview" });
  });
});

describe("stageTransform", () => {
  // Maps a point of the unrotated w×h stage through the CSS transform used for rotation.
  const apply = (rot: 0 | 90 | 180 | 270, w: number, h: number, x: number, y: number): [number, number] => {
    switch (rot) {
      case 90:
        return [h - y, x];
      case 180:
        return [w - x, h - y];
      case 270:
        return [y, w - x];
      default:
        return [x, y];
    }
  };

  it("keeps every corner inside the reported box for each rotation", () => {
    const [w, h] = [200, 100];
    for (const rot of [0, 90, 180, 270] as const) {
      const { box, transform } = stageTransform(w, h, rot);
      expect(box).toEqual(rot % 180 === 0 ? [w, h] : [h, w]);
      for (const [x, y] of [
        [0, 0],
        [w, 0],
        [w, h],
        [0, h],
      ] as const) {
        const [X, Y] = apply(rot, w, h, x, y);
        expect(X).toBeGreaterThanOrEqual(0);
        expect(Y).toBeGreaterThanOrEqual(0);
        expect(X).toBeLessThanOrEqual(box[0]);
        expect(Y).toBeLessThanOrEqual(box[1]);
      }
      if (rot !== 0) expect(transform).toContain(`rotate(${rot}deg)`);
    }
  });

  it("uses the translation that matches each rotation", () => {
    expect(stageTransform(200, 100, 90).transform).toBe("translate(100px, 0) rotate(90deg)");
    expect(stageTransform(200, 100, 180).transform).toBe("translate(200px, 100px) rotate(180deg)");
    expect(stageTransform(200, 100, 270).transform).toBe("translate(0, 200px) rotate(270deg)");
  });
});
