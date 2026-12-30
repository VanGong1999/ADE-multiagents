// Highlight the printed glyph only when the evidence check actually used the variant rule.
export function WrittenLiteral({raw, variant}: {raw: string, variant: boolean}) {
  const index = variant ? raw.search(/[〇一二三四五六七八九十百千貳參陸萬億圓]/u) : -1;
  if (index < 0) return <>{raw}</>;
  return <>{raw.slice(0,index)}<mark className="written-variant">{raw[index]}</mark>{raw.slice(index+1)}</>;
}

export function writtenResult(status: "match" | "mismatch" | "unreadable", variant: boolean) {
  return variant && status === "match" ? "variant" : status;
}
