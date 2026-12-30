import type { CSSProperties } from "react";

const paths = {
  overview: "M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z",
  upload: "M12 16V3 m-5 5 5-5 5 5 M4 15v5a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-5",
  jobs: "M8 3h12v18H4V7z M8 3v5H4 M8 12h8 M8 16h6",
  reviews: "M9 3H5v18h14V3h-4 M9 2h6v4H9z M8 13l3 3 5-6",
  schemas: "M8 3H4v18h4 M16 3h4v18h-4 M10 8l-3 4 3 4 M14 8l3 4-3 4",
  benchmarks: "M4 3v18h17 M8 16v-5 M13 16V7 M18 16V4",
  admin: "M4 6h16 M4 12h16 M4 18h16 M8 3v6 M16 9v6 M10 15v6",
  menu: "M4 6h16 M4 12h16 M4 18h16",
  search: "M20 20l-5-5 M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0",
  arrow: "M5 12h14 m-5-5 5 5-5 5",
  chevron: "m9 5 7 7-7 7",
  refresh: "M20 7a9 9 0 1 0 1 8 M20 3v5h-5",
  shield: "m12 2 9 4v6c0 5-9 10-9 10S3 17 3 12V6z m-4 10 3 3 5-6",
  file: "M14 2H5v20h14V7z M14 2v6h5 M8 12h8 M8 16h6",
  clock: "M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0 M12 7v5l3 2",
  check: "m5 12 4 4L19 6",
  alert: "m12 3 10 18H2z M12 9v5 M12 17v1",
  close: "m6 6 12 12 M6 18 18 6",
  layers: "m12 3 10 5-10 5L2 8z M2 12l10 5 10-5 M2 16l10 5 10-5",
  logout: "M10 3H4v18h6 M9 12h13 m-4-4 4 4-4 4",
  expand: "M3 9V3h6 M15 3h6v6 M21 15v6h-6 M9 21H3v-6",
} as const;

export type IconName = keyof typeof paths;

export function Icon({ name, size = 18, style }: { name: IconName; size?: number; style?: CSSProperties }) {
  return <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" style={style}><path d={paths[name]} /></svg>;
}

export function BrandMark() {
  return <svg className="brand-mark" width="30" height="30" viewBox="0 0 32 32" fill="none" aria-hidden="true"><rect width="32" height="32" rx="8" fill="currentColor"/><path d="M8 12V8h5 M19 8h5v4 M24 20v4h-5 M13 24H8v-4 M11 14h10 M11 18h7" stroke="white" strokeWidth="2" strokeLinecap="round"/></svg>;
}
