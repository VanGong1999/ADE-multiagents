import type {TraceNode} from "../api/types";

export type TimeKey = "run_ms" | "queued_ms";

export function rankedAttempts(nodes: TraceNode[], key: TimeKey) {
  return nodes.flatMap(node => {
    const ms = node[key];
    return ms != null && Number.isFinite(ms) && ms >= 0 ? [{node, ms}] : [];
  }).sort((a,b) => b.ms - a.ms);
}
