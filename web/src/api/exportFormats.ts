export const exportFormats = {
  json: ["JSON", "json"], markdown: ["Markdown", "md"], evidence: ["Evidence JSON", "evidence.json"],
  csv: ["CSV", "csv"], xlsx: ["XLSX", "xlsx"], txt: ["TXT", "txt"], html: ["HTML", "html"],
  searchable_pdf: ["PDF", "pdf"], jsonl: ["JSONL", "jsonl"], zip: ["ZIP", "zip"],
} as const;
export type ExportFormat = keyof typeof exportFormats;
