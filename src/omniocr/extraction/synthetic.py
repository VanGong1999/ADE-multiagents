"""Text-only revision builder for synthetic fixtures (skill release regression, memory evaluation, tests).

Geometry is a fixed grid; nothing here touches pixels, so it is unsuitable for localization checks."""

from __future__ import annotations

from dataclasses import dataclass, field

from omniocr.domain.ir import Atom, DocumentRevision, PageIR
from omniocr.domain.states import PageOutcome


def box(x0: float, y0: float, x1: float, y1: float) -> list[tuple[float, float]]:
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


@dataclass
class Table:
    rows: list[list[str]]


@dataclass
class Builder:
    pages: list[list[str | Table]] = field(default_factory=list)

    def build(self, document_id: str = "doc_test") -> DocumentRevision:
        text = ""
        out_pages = []
        for pi, items in enumerate(self.pages):
            atoms: list[Atom] = []
            y = 10.0
            block = f"p{pi}-b0"
            atoms.append(
                Atom(
                    atom_id=block,
                    parent_id=None,
                    page_index=pi,
                    kind="block",
                    reading_order=0,
                    granularity="block",
                )
            )
            li = 0
            for ti, item in enumerate(items):
                if isinstance(item, str):
                    lid = f"p{pi}-l{li}"
                    start = len(text)
                    text += item
                    atoms.append(
                        Atom(
                            atom_id=lid,
                            parent_id=block,
                            page_index=pi,
                            kind="line",
                            reading_order=li,
                            text=item,
                            text_span=(start, len(text)),
                            polygon=box(10, y, 10 + 12 * max(len(item), 1), y + 20),
                            localization="native",
                            granularity="line",
                        )
                    )
                    pos = 0
                    for wi, w in enumerate(item.split(" ")):
                        if w:
                            ws = start + item.index(w, pos)
                            atoms.append(
                                Atom(
                                    atom_id=f"{lid}-w{wi}",
                                    parent_id=lid,
                                    page_index=pi,
                                    kind="word",
                                    reading_order=wi,
                                    text=w,
                                    text_span=(ws, ws + len(w)),
                                    polygon=box(
                                        10 + 12 * (ws - start), y, 10 + 12 * (ws - start + len(w)), y + 20
                                    ),
                                    localization="native",
                                    granularity="word",
                                )
                            )
                            pos = ws - start + len(w)
                    text += "\n"
                    li += 1
                    y += 30
                else:
                    tid = f"p{pi}-t{ti}"
                    atoms.append(
                        Atom(
                            atom_id=tid,
                            parent_id=None,
                            page_index=pi,
                            kind="table",
                            reading_order=1 + ti,
                            polygon=box(10, y, 600, y + 30 * len(item.rows)),
                            localization="native",
                            granularity="block",
                        )
                    )
                    for r, row in enumerate(item.rows):
                        for c, cell_text in enumerate(row):
                            cid = f"{tid}-r{r}c{c}"
                            x0 = 10 + 150 * c
                            atoms.append(
                                Atom(
                                    atom_id=cid,
                                    parent_id=tid,
                                    page_index=pi,
                                    kind="cell",
                                    reading_order=r * 100 + c,
                                    polygon=box(x0, y, x0 + 150, y + 30),
                                    localization="native",
                                    granularity="cell",
                                    attributes={"row": r, "col": c},
                                )
                            )
                            if cell_text:
                                start = len(text)
                                text += cell_text
                                atoms.append(
                                    Atom(
                                        atom_id=f"{cid}-l0",
                                        parent_id=cid,
                                        page_index=pi,
                                        kind="line",
                                        reading_order=0,
                                        text=cell_text,
                                        text_span=(start, len(text)),
                                        polygon=box(x0 + 2, y + 2, x0 + 148, y + 28),
                                        localization="native",
                                        granularity="line",
                                    )
                                )
                                text += "\n"
                        y += 30
            out_pages.append(
                PageIR(
                    page_index=pi,
                    width_px=2000,
                    height_px=4000,
                    render_dpi=200,
                    render_artifact_id=f"art_p{pi}",
                    render_sha256=None,
                    outcome=PageOutcome.OK,
                    atoms=atoms,
                )
            )
        return DocumentRevision(
            document_id=document_id,
            revision=1,
            source_sha256="0" * 64,
            text_stream_id="ts_test",
            text=text,
            pages=out_pages,
        )


def page_artifacts(rev: DocumentRevision) -> dict[int, str]:
    return {p.page_index: f"art_p{p.page_index}" for p in rev.pages}
