"""Учёба: где поставить значение прямо у слова в тексте игры.

Значение рядом со словом читается быстрее, чем в отдельной строке: глазу не надо искать, к чему подсказка.
Но текст игры перекрывать нельзя, поэтому подпись ставится только туда, где есть место:

- над строкой: в зазоре до строки выше (хвостики её букв g, y, p можно прикрыть), над первой строкой
  место есть всегда;
- под строкой: под последней строкой место есть всегда, под остальными в зазоре до следующей (её буквы
  прикрывать нельзя совсем).

Размер подписи один на всю реплику: половина высоты текста игры (не мельче читаемого и не крупнее своего
предела), а где тесно, от самого тесного места. Если он выходит мельче читаемого или подписи
не помещаются рядом со своими словами, place_labels возвращает None: тогда подсказки идут строкой над окном
диалога, как раньше. Реплики в одну и две строки помещаются всегда.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from statistics import median

from lexoplay.geometry import Rect

LABEL_H = 1.24  # высота подписи в кеглях
DESCENDERS = 0.18  # какую долю высоты строки выше можно прикрыть (хвостики букв)
SIZE_OF_LINE = 0.5  # подпись вдвое мельче текста игры: читается, но остаётся подписью
MAX_OF_LINE = 0.7  # на мелком тексте подпись держится читаемого размера, но не крупнее этой доли строки
INF = 1e9

Row = tuple[float, float, float]  # отрезок места в одной строке текста: x1, x2, середина по высоте


@dataclass(frozen=True, slots=True)
class Slot:
    """Подпись подсказки index: рамка в пикселях и с какой стороны от строки."""

    index: int
    x: float
    y: float
    w: float
    h: float
    below: bool


def text_lines(words: Sequence[Rect]) -> list[tuple[float, float]]:
    """Строки текста по рамкам слов: (верх, низ) сверху вниз."""
    lines: list[list[Rect]] = []
    for r in sorted((r for r in words if r.w > 0 and r.h > 0), key=lambda r: r.y + r.h / 2):
        cy = r.y + r.h / 2
        if lines:
            last = lines[-1]
            if min(x.y for x in last) <= cy <= max(x.bottom for x in last):
                last.append(r)
                continue
        lines.append([r])
    return [(min(r.y for r in ln), max(r.bottom for r in ln)) for ln in lines]


def rows_of(rects: Sequence[Rect]) -> list[Row]:
    """Место подсказки по строкам текста: выражение может переходить со строки на строку."""
    rows: list[list[Rect]] = []
    for r in sorted((r for r in rects if r.w > 0), key=lambda r: (r.y, r.x)):
        if rows and abs(rows[-1][-1].y + rows[-1][-1].h / 2 - (r.y + r.h / 2)) < r.h * 0.6:
            rows[-1].append(r)
        else:
            rows.append([r])
    return [(min(r.x for r in row), max(r.right for r in row), sum(r.y + r.h / 2 for r in row) / len(row)) for row in rows]


def place_labels(
    lines: Sequence[tuple[float, float]],
    spans: Sequence[Sequence[Row]],
    measure: Callable[[float], Sequence[float]],
    *,
    min_px: float,
    max_px: float,
    left: float,
    right: float,
) -> tuple[float, list[Slot]] | None:
    """Кегль подписей и их рамки или None, если у слов им места нет.

    lines: строки текста (text_lines), spans: места подсказок (rows_of), measure: ширины подписей при кегле."""
    if not lines or not spans or any(not rows for rows in spans):
        return None
    n = len(lines)
    line_h = median(b - t for t, b in lines)

    def line_of(cy: float) -> int:
        return min(range(n), key=lambda k: abs((lines[k][0] + lines[k][1]) / 2 - cy))

    above = [INF] + [lines[k][0] - lines[k - 1][1] + line_h * DESCENDERS for k in range(1, n)]
    below = [lines[k + 1][0] - lines[k][1] for k in range(n - 1)] + [INF]
    size = min(max(line_h * SIZE_OF_LINE, min_px), max_px, line_h * MAX_OF_LINE)
    where: list[tuple[int, int]] = []
    for rows in spans:
        ka, kb = line_of(rows[0][2]), line_of(rows[-1][2])
        where.append((ka, kb))
        size = min(size, max(above[ka], below[kb]) / LABEL_H)
    size = float(int(size))
    if size < int(min_px):
        return None
    lh = size * LABEL_H
    widths = list(measure(size))
    sep = size * 0.3
    placed: dict[tuple[int, bool], list[list[float]]] = {}  # (строка, снизу ли) -> [номер, x, ширина, x1, x2 места]
    for i, (rows, (ka, kb)) in enumerate(zip(spans, where, strict=True)):
        k, row, under = (ka, rows[0], False) if above[ka] >= lh else (kb, rows[-1], True)
        x = (row[0] + row[1]) / 2 - widths[i] / 2
        placed.setdefault((k, under), []).append([i, x, widths[i], row[0], row[1]])
    slots: list[Slot] = []
    for (k, under), group in placed.items():
        group.sort(key=lambda g: g[3])
        edge = left
        for g in group:  # слева направо: подписи не наезжают друг на друга
            g[1] = max(g[1], edge)
            edge = g[1] + g[2] + sep
        edge = right
        for g in reversed(group):  # и обратно, если последняя вылезла за край
            g[1] = min(g[1], edge - g[2])
            edge = g[1] - sep
        if group[0][1] < left - 0.5:
            return None
        y = lines[k][1] + line_h * 0.16 if under else lines[k][0] - lh - max(1.0, line_h * 0.03)
        for i, x, w, x1, x2 in group:
            if x > x2 + lh or x + w < x1 - lh:
                return None  # подпись уехала от своего слова: так хуже, чем строкой
            slots.append(Slot(int(i), x, y, w, lh, under))
    slots.sort(key=lambda s: s.index)
    return size, slots
