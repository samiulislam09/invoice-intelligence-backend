"""Words with positions, grouped into lines and cells.

Digital PDFs and OCR both produce this, so extraction has one input format.
"""

import json
import zlib
from dataclasses import dataclass, field


@dataclass(slots=True)
class Word:
    x0: float
    y0: float
    x1: float
    y1: float
    text: str
    conf: float = 1.0


@dataclass(slots=True)
class Cell:
    """Words that sit close together on one line."""

    words: list[Word]

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words)

    @property
    def x0(self) -> float:
        return self.words[0].x0

    @property
    def x1(self) -> float:
        return max(w.x1 for w in self.words)

    @property
    def y0(self) -> float:
        return min(w.y0 for w in self.words)

    @property
    def y1(self) -> float:
        return max(w.y1 for w in self.words)

    @property
    def conf(self) -> float:
        return min(w.conf for w in self.words)


@dataclass(slots=True)
class Line:
    cells: list[Cell]
    header: object = False  # cache for the table header check, which several steps need

    @property
    def text(self) -> str:
        return "   ".join(c.text for c in self.cells)

    @property
    def y0(self) -> float:
        return min(c.y0 for c in self.cells)

    @property
    def y1(self) -> float:
        return max(c.y1 for c in self.cells)


@dataclass(slots=True)
class PageLayout:
    width: float
    height: float
    words: list[Word] = field(default_factory=list)
    # Maps a point in `words` back to the page as displayed: [a, b, c, d, e, f] for
    # x' = a*x + b*y + c, y' = d*x + e*y + f. Set when OCR straightened the image.
    to_page: list[float] | None = None

    def lines(self) -> list[Line]:
        return group_lines(self.words)

    def text(self) -> str:
        return "\n".join(line.text for line in self.lines())

    def bbox(self, words: list[Word]) -> list[float]:
        """Box around the words as fractions of the displayed page, for highlighting."""
        x0, y0 = min(w.x0 for w in words), min(w.y0 for w in words)
        x1, y1 = max(w.x1 for w in words), max(w.y1 for w in words)
        corners = [(x0, y0), (x1, y0), (x0, y1), (x1, y1)]
        if self.to_page:
            a, b, c, d, e, f = self.to_page
            corners = [(a * x + b * y + c, d * x + e * y + f) for x, y in corners]
        xs, ys = [p[0] / self.width for p in corners], [p[1] / self.height for p in corners]
        return [round(min(max(v, 0.0), 1.0), 4) for v in (min(xs), min(ys), max(xs), max(ys))]

    def pack(self) -> bytes:
        words = [[round(w.x0, 1), round(w.y0, 1), round(w.x1, 1), round(w.y1, 1), w.text, round(w.conf, 2)] for w in self.words]
        data = {"w": self.width, "h": self.height, "words": words, "to_page": self.to_page}
        return zlib.compress(json.dumps(data, ensure_ascii=False).encode())

    @classmethod
    def unpack(cls, blob: bytes) -> "PageLayout":
        d = json.loads(zlib.decompress(blob))
        return cls(d["w"], d["h"], [Word(*w) for w in d["words"]], d["to_page"])


def group_lines(words: list[Word]) -> list[Line]:
    """Words share a line when their centres are level. Columns are often offset by half a line."""
    rows: list[list[Word]] = []
    for w in sorted(words, key=lambda w: (w.y0 + w.y1) / 2):
        middle, height = (w.y0 + w.y1) / 2, w.y1 - w.y0
        best, best_distance = None, 0.0
        for row in rows[-6:]:
            near = min(row, key=lambda o: abs(o.x0 - w.x0))  # nearest word, so a slight slope does no harm
            distance = abs((near.y0 + near.y1) / 2 - middle)
            if distance <= 0.36 * min(height, near.y1 - near.y0) and (best is None or distance < best_distance):
                best, best_distance = row, distance
        if best is None:
            rows.append([w])
        else:
            best.append(w)
    rows.sort(key=lambda r: sum(w.y0 + w.y1 for w in r) / len(r))
    return [Line(_split_cells(sorted(r, key=lambda w: w.x0))) for r in rows]


def _split_cells(row: list[Word]) -> list[Cell]:
    # Words without tall letters have low boxes, so measure the line by its taller words.
    heights = sorted(w.y1 - w.y0 for w in row)
    gap = heights[int((len(heights) - 1) * 0.8)] * 0.95
    cells = [[row[0]]]
    for prev, w in zip(row, row[1:], strict=False):
        if w.x0 - prev.x1 > gap:
            cells.append([w])
        else:
            cells[-1].append(w)
    return [Cell(c) for c in cells]


def pack_rows(rows: list[list[str]]) -> bytes:
    return zlib.compress(json.dumps(rows, ensure_ascii=False).encode())


def unpack_rows(blob: bytes) -> list[list[str]]:
    return json.loads(zlib.decompress(blob))
