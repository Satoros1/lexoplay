"""Учёба: значение у самого слова ставится только туда, где оно не закрывает текст игры."""

from __future__ import annotations

import pytest

from lexoplay.geometry import Rect
from lexoplay.inline import LABEL_H, place_labels, rows_of, text_lines


def _words(pitch: float, lines: int = 3, h: float = 30.0) -> list[Rect]:
    """Три слова в строке, строк lines, от верха одной строки до верха следующей pitch."""
    return [Rect(100 + 200 * c, 100 + pitch * ln, 150, h) for ln in range(lines) for c in range(3)]


def _place(words: list[Rect], picks: list[list[int]], widths: float | list[float] = 80.0, **kw: float):
    spans = [rows_of([words[i] for i in idx]) for idx in picks]
    def measure(_size: float) -> list[float]:
        return widths if isinstance(widths, list) else [widths] * len(spans)

    args = {"min_px": 11.0, "max_px": 17.0, "left": 4.0, "right": 900.0} | kw
    return place_labels(text_lines(words), spans, measure, **args)


def test_lines_are_found_from_word_boxes():
    words = _words(50) + [Rect(700, 108, 40, 14)]  # короткое слово без верхних выносных в первой строке
    assert text_lines(words) == [(100, 130), (150, 180), (200, 230)]
    assert rows_of([words[2], words[3]]) == [(500, 650, 115), (100, 250, 165)]  # выражение перешло на новую строку


def test_roomy_text_gets_labels_above_words_in_the_gap():
    words = _words(50)  # зазор 20: подпись влезает над каждой строкой
    size, slots = _place(words, [[0], [4], [8]])
    assert size <= 20 / LABEL_H + 30 * 0.18 / LABEL_H and size >= 11
    assert [s.below for s in slots] == [False, False, False]
    for s, i in zip(slots, (0, 4, 8), strict=True):
        w = words[i]
        assert s.y + s.h <= w.y and abs((s.x + s.w / 2) - (w.x + w.w / 2)) < 1  # над словом, по его середине
        if i >= 3:  # букв строки выше не касается (кроме хвостиков)
            assert s.y >= words[i - 3].bottom - 30 * 0.18 - 0.01


def test_tight_text_uses_free_space_above_first_and_below_last_line():
    words = _words(34, lines=2)  # зазор 4: между строк подписи нет места
    size, slots = _place(words, [[1], [4]])
    assert size == 15  # размер не ужимается: место снаружи текста есть, подпись в половину текста игры
    assert _place(_words(34, lines=2, h=18.0), [[1], [4]])[0] == 11  # мелкий текст: подпись держится читаемой
    assert _place(_words(20, lines=2, h=14.0), [[1], [4]]) is None  # совсем мелкий: читаемая была бы почти с текст
    assert _place(_words(60, lines=2, h=50.0), [[1], [4]])[0] == 17  # крупный текст: не больше своего предела
    assert [s.below for s in slots] == [False, True]
    assert slots[0].y + slots[0].h <= words[1].y and slots[1].y >= words[4].bottom
    # три строки вплотную и подсказка в средней: ставить некуда, подсказки пойдут строкой
    assert _place(_words(34), [[0], [4]]) is None
    # а если подсказки только в крайних строках, всё помещается
    assert _place(_words(34), [[0], [7]]) is not None


def test_labels_do_not_overlap_and_stay_by_their_words():
    words = _words(50, lines=1)
    _size, slots = _place(words, [[0], [1]], widths=[260.0, 260.0])  # обе подписи шире своих слов
    a, b = slots
    assert a.x + a.w <= b.x and a.x >= 4
    # подпись у правого края окна сдвигается внутрь
    _size, slots = _place(words, [[2]], widths=[400.0], right=700.0)
    assert slots[0].x + slots[0].w <= 700
    # подписей столько, что они уезжают от своих слов: лучше строкой
    assert _place(words, [[0], [1], [2]], widths=[500.0, 500.0, 500.0], right=1200.0) is None
    assert _place(words, [[0]], widths=[2000.0]) is None  # и та, что шире окна
    assert _place(words, []) is None and _place([], [[]]) is None


@pytest.fixture(scope="module")
def qapp():
    QtWidgets = pytest.importorskip("PySide6.QtWidgets")
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def test_overlay_puts_meanings_at_words_and_keeps_only_the_key_above_the_dialogue(qapp):
    from lexoplay.ui.overlay import HintView, Overlay

    ov = Overlay()
    ov.fade = False
    ov.resize(1280, 800)
    ov.set_display_rect(Rect(0, 0, 1280, 800))
    region = Rect(0.08, 0.72, 0.84, 0.22)
    ov.show_text(region, "Она неохотно признала, что слух правдоподобен.")
    ov.study_hide = True
    words = [Rect(0.10 + 0.12 * c, 0.76 + 0.06 * ln, 0.10, 0.035) for ln in range(2) for c in range(4)]
    hints = [
        HintView((words[1],), "grudgingly", "неохотно", "new"),
        HintView((words[2],), "conceded", "признала", "test"),
        HintView((words[5], words[6]), "kept dodging", "всё уходила от", "new"),
    ]
    ov.show_hints(hints)  # слов реплики не знаем: строкой, как раньше
    assert not ov.inline
    row = ov.strip_rect()
    ov.show_hints(hints, words)
    assert ov.inline and ov.strip_rect().w < row.w * 0.5  # значения у слов: над окном диалога только клавиша
    font, labels = ov._inline()
    assert [lb.text for lb in labels] == ["неохотно", "?", "всё уходила от"] and font.pixelSize() >= 10
    for lb, i in zip(labels, (1, 2, 5), strict=True):
        assert lb.rect.bottom() <= words[i].y * 800 + 0.5  # над своей строкой
    # курсор: на значении, на слове с подсказкой, на слове без подсказки, мимо
    c = labels[0].rect.center()
    assert ov.label_at(c.x() / 1280, c.y() / 800) == 0 and ov.hover(c.x() / 1280, c.y() / 800) == (0, False)
    assert ov.hover(0.35, 0.775)[0] == 1 and ov.label_at(0.35, 0.775) is None
    assert ov.word_at(0.11, 0.775) == 0 and ov.word_at(0.5, 0.5) is None
    ov.set_hold(0, 0.5)
    ov.grab()  # рисуется без ошибок, с полоской «знаю»
    ov.set_study_open(True)  # Alt: перевод, а «?» у слов открыты
    assert [lb.text for lb in ov._inline()[1]] == ["неохотно", "признала", "всё уходила от"]
    ov.grab()
    ov.set_study_open(False)
    ov.hints_inline = False
    assert not ov.inline and ov.label_at(c.x() / 1280, c.y() / 800) is None
    ov.hints_inline = True
    ov.hide_strip()
    assert ov.hints == () and not ov.inline and ov.word_at(0.11, 0.775) is None
