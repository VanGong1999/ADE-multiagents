export interface FilenameRule {
  keywords: string;
  template: string;
}

export interface RuleFile {
  id: string;
  file: {name: string};
  schemaChoice: string | null;
  filenameMatch?: string;
  state: string;
  stamp?: string;
  issue?: unknown;
}

const normalized = (value: string) => value.normalize("NFKC").toLowerCase().trim();

export function keywords(value: string): string[] {
  return [...new Set(value.split(/[,，、]/).map(normalized).filter(Boolean))];
}

export function previewRules(rows: RuleFile[], rules: FilenameRule[], targets: Map<string,string>) {
  const active = rules.map(rule => ({template:rule.template, terms:keywords(rule.keywords)}));
  const incomplete = active.some(rule => !targets.has(rule.template) || !rule.terms.length);
  const suggestions = new Map<string, {template:string; term:string}>();
  const conflicts = new Map<string, string[]>();
  const eligible = rows.filter(row => row.state === "waiting" && !row.stamp && row.issue === null);
  const applied = eligible.filter(row => row.filenameMatch);
  const candidates = eligible.filter(row => row.schemaChoice === null);
  if (!incomplete) for (const row of candidates) {
    const stem = normalized(row.file.name.replace(/\.[^.]*$/, ""));
    const matches = new Map<string,string>();
    for (const rule of active) {
      const term = rule.terms.find(word => stem.includes(word));
      if (term) matches.set(rule.template, term);
    }
    if (matches.size > 1) conflicts.set(row.id, [...matches.keys()]);
    else for (const [template,term] of matches) suggestions.set(row.id, {template,term});
  }
  return {incomplete, suggestions, conflicts, candidates, applied};
}
