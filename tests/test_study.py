"""Учёба: подсказки к трудным местам реплики (их выбирает модель), путь места от значения к «?» и к «знаю»,
ответ модели, пайплайн, база и оверлей."""

import asyncio
import os

import pytest

from lexoplay import study
from lexoplay.dedupe import LineMemory
from lexoplay.geometry import Rect
from lexoplay.ocr_model import Line, OcrResult, Word
from lexoplay.pipeline import Pipeline, Target
from lexoplay.recall import RecallIndex
from lexoplay.store import Store, StudyWord
from lexoplay.rarity import rank
from lexoplay.study import MIN_SHOW_S, PASSES_TO_KNOWN, SEEN_TO_TEST, Hint, Shown, StudyBook
from lexoplay.translate import (
    TranslateRequest,
    TranslateResult,
    build_system,
    build_user,
    clean_translation,
    parse_hints,
    split_hints,
    split_reply,
)

LINE = "But the way things are right now, there's no way to persuade anyone. They don't have the m ind to listen."
WORDS = LINE.split()


# ---------------------------------------------------------------- места реплики
def test_model_parts_are_found_on_screen_even_with_ocr_errors():
    assert [WORDS[i] for i in study.locate("the way things are right now", WORDS)] == "the way things are right now,".split()
    # OCR разбил mind на «m ind»: выражение всё равно находится целиком
    assert [WORDS[i] for i in study.locate("don't have the mind to", WORDS)] == ["don't", "have", "the", "m", "ind", "to"]
    assert study.locate("something else entirely", WORDS) == ()


def test_item_key_uses_dictionary_form_for_words_and_lowercase_for_expressions():
    assert study.item_key("persuaded") == "persuade"
    assert study.item_key("Don't have the mind to") == "don't have the mind to"


def test_model_hints_skip_known_and_keep_order_and_room():
    book = StudyBook([StudyWord("persuade", "known"), StudyWord("no way to", "test", 4, 0, "никак не")])
    items = [("the way things are right now", "при нынешнем положении"), ("persuade", "убедить"), ("no way to", "никак не"), ("listen", "слушать")]
    got = study.model_hints(WORDS, items, state=book.get, room=2)
    assert [(h.text, h.kind) for h in got] == [("the way things are right now", "new"), ("no way to", "test")]
    assert all(h.model and h.words for h in got)


def test_plan_finds_learning_items_and_saved_words_and_tells_model_what_is_known():
    book = StudyBook([
        StudyWord("persuade", "test", 4, 0, "убедить"),
        StudyWord("no way to", "new", 2, 0, "никак не"),
        StudyWord("right now", "known", 4, 2, "сейчас"),
    ])  # fmt: skip
    saved = RecallIndex([], lexo={"listen": "слушать"})
    p = study.plan(WORDS, learning=book.index(), state=book.get, saved=saved)
    assert [(h.text, h.kind, h.meaning) for h in p.hints] == [
        ("no way to", "new", "никак не"),
        ("persuade", "test", "убедить"),
        ("listen", "saved", "слушать"),
    ]
    assert set(p.known) == {"no way to", "persuade", "right now", "listen"}
    assert p.room == study.MAX_HINTS - 2  # двое уже учатся: модели остальное место
    assert p.explain == ()  # без личного порога слова по частоте не отбираем


def test_words_rarer_than_personal_threshold_must_be_explained():
    words = "She grudgingly conceded that the rumor was plausible. I doubt Mira kept dodging the question.".split()
    assert study.unknown_words(words, 3500) == ["grudgingly", "conceded", "rumor", "plausible", "dodging"]
    assert "doubt" not in study.unknown_words(words, 1500)  # чаще порога: знакомо
    assert "doubt" in study.unknown_words(words, 1200)
    assert "Mira" not in study.unknown_words(words, 100)  # имя не слово
    # выученное и то, что уже подсказано, не спрашиваем; при нехватке места остаются самые редкие, по порядку реплики
    book = StudyBook([StudyWord("plausible", "known", 1, 2, "правдоподобный")])
    assert study.unknown_words(words, 3500, state=book.get, taken={1}) == ["conceded", "rumor", "dodging"]
    assert study.unknown_words(words, 3500, limit=2) == ["grudgingly", "conceded"]
    p = study.plan(words, state=book.get, rank_from=3500)
    assert p.explain == ("grudgingly", "conceded", "rumor", "dodging") and p.room == study.MAX_FROM_MODEL


def test_personal_threshold_follows_the_player():
    start = study.level_rank("b1")
    assert study.level_rank("a2") < start < study.level_rank("b2") and study.level_rank("zz") == start
    down = study.moved_rank(start, "doubt", knew=False)  # не понял слово чаще порога: порог ниже
    assert rank("doubt") < down < start
    up = study.moved_rank(start, "plausible", knew=True)  # знаю слово реже порога: порог выше, но осторожнее
    assert start < up < rank("plausible") and up - start < (rank("plausible") - start) * 0.5
    assert study.moved_rank(start, "plausible", knew=False) == start  # и так реже порога: подсказка была бы
    assert study.moved_rank(start, "doubt", knew=True) == start
    assert study.moved_rank(start, "talk her out of it", knew=True) == start  # выражения порог не двигают
    assert study.moved_rank(start, "zzzqqq", knew=False) == start
    assert study.moved_rank(start, "the", knew=False) == start  # самое простое слово: навёл случайно


def test_merge_keeps_learning_first_and_caps_total():
    have = [Hint((1,), "a", "a", "test", "x"), Hint((9,), "s", "s", "saved", "y")]
    new = [Hint((i,), f"m{i}", f"m{i}", "new", "z", True) for i in range(2, 2 + study.MAX_HINTS - 1)]
    got = study.merge(have, new)
    assert len(got) == study.MAX_HINTS and "s" not in [h.key for h in got]  # сохранённое уступает подсказкам
    assert [h.words for h in got] == [(i,) for i in range(1, study.MAX_HINTS + 1)]


# ---------------------------------------------------------------- путь места
def _shown(text: str, hints: list[Hint]) -> Shown:
    return Shown("g.exe", text, tuple(text.split()), (), 0.0, hints=hints)


def test_item_goes_from_meaning_to_mark_to_known():
    book = StudyBook()
    for i in range(SEEN_TO_TEST):
        kind = "test" if book.get("no way to") and book.get("no way to").state == "test" else "new"
        assert kind == "new"
        book.commit(_shown(f"line {i}", [Hint((0,), "no way to", "no way to", "new", "никак не", True)]), shown_s=3, now=1.0)
    assert book.get("no way to").state == "test"
    learned = 0
    for i in range(PASSES_TO_KNOWN):
        _c, n, counted, forgotten = book.commit(
            _shown(f"again {i}", [Hint((0,), "no way to", "no way to", "test", "никак не")]),
            shown_s=3,
            now=2.0 + i * study.PASS_GAP_S,
        )
        assert counted and not forgotten
        learned += n
        if i == 0:  # сразу следом ещё раз: в одной сцене дважды подряд не считается
            again = _shown("at once", [Hint((0,), "no way to", "no way to", "test", "никак не")])
            assert book.commit(again, shown_s=3, now=3.0)[1] == 0 and book.get("no way to").state == "test"
    assert book.get("no way to").state == "known" and learned == 1
    assert "no way to" in [e.word for e in book.index().entries]  # знаешь: модель про него больше не спросят


def test_forgotten_mark_comes_back_and_is_reported_peek_gives_no_credit():
    book = StudyBook([StudyWord("persuade", "test", 4, 0, "убедить")])
    sh = _shown("one", [Hint((0,), "persuade", "persuade", "test", "убедить")])
    sh.peeked = True
    book.commit(sh, shown_s=5, now=1.0)
    assert book.get("persuade").passes == 0
    sh = _shown("two", [Hint((0,), "persuade", "persuade", "test", "убедить")])
    sh.revealed.add("persuade")
    _c, _n, _counted, forgotten = book.commit(sh, shown_s=0.2, now=2.0)  # навёл: считается и на быстрой реплике
    w = book.get("persuade")
    # первый раз не вспомнить нормально: значение покажется ещё раз, в карточки рано
    assert (w.state, w.seen, w.fails) == ("new", SEEN_TO_TEST - study.BACK_SEEN, 1) and not forgotten
    book.commit(_shown("three", [Hint((0,), "persuade", "persuade", "new", "убедить")]), shown_s=3, now=3.0)
    assert book.get("persuade").state == "test"  # показали, теперь снова «?»
    sh = _shown("four", [Hint((0,), "persuade", "persuade", "test", "убедить")])
    sh.revealed.add("persuade")
    forgotten = book.commit(sh, shown_s=3, now=4.0)[3]
    assert book.get("persuade").fails == study.FAILS_TO_CARD and [h.key for h in forgotten] == ["persuade"]


def test_know_mark_ends_hints_and_asked_word_starts_learning():
    book = StudyBook([StudyWord("plausible", "new", 0, 0, "правдоподобный")])
    w = book.mark_known("plausible", "", now=5.0)
    assert (w.state, w.meaning) == ("known", "правдоподобный") and book.known_count() == 1
    assert book.mark_known("in the mood", "в настроении", now=6.0).state == "known"  # и то, чего в учёбе ещё не было
    # отмеченное на этой реплике её конец не трогает; слово, значение которого ещё в пути, тоже
    sh = _shown("one", [
        Hint((0,), "plausible", "plausible", "new", "правдоподобный", True),
        Hint((1,), "rumor", "rumor", "new", study.PENDING, True),
        Hint((2,), "doubt", "doubt", "new", "сомневаться", True),
    ])  # fmt: skip
    sh.marked.add("plausible")
    changed = book.commit(sh, shown_s=3, now=7.0)[0]
    assert [c.key for c in changed] == ["doubt"] and book.get("plausible").state == "known" and book.get("rumor") is None
    assert book.get("doubt").state == "test"  # навёл на слово сам: в следующий раз вспоминай
    assert [h.key for h, _r in study.outcomes(sh, True)] == ["plausible", "doubt"]


def test_quick_or_repeated_line_is_not_counted_saved_words_are_not_tracked():
    book = StudyBook()
    h = Hint((0,), "persuade", "persuade", "new", "убедить", True)
    assert not book.commit(_shown("x", [h]), shown_s=MIN_SHOW_S / 2, now=1.0)[2]
    assert book.get("persuade").seen == 0 and book.get("persuade").meaning == "убедить"
    assert book.commit(_shown("x", [h]), shown_s=3, now=2.0)[2]
    assert not book.commit(_shown("x", [h]), shown_s=3, now=3.0)[2]  # F2 по той же реплике
    book.commit(_shown("y", [Hint((0,), "eerie", "eerie", "saved", "жуткий")]), shown_s=3, now=4.0)
    assert book.get("eerie") is None


# ---------------------------------------------------------------- ответ модели
def test_hint_line_is_parsed_and_never_shown_as_translation():
    raw = (
        "## the way things are right now = при нынешнем положении дел; don't have the mind to = не настроены\n"
        "Но при нынешнем положении дел никого не убедить. Они не настроены слушать.\n@@ But the way things are..."
    )
    rest, line, done = split_hints(raw)
    assert done and rest.startswith("Но при")
    assert parse_hints(line) == [("the way things are right now", "при нынешнем положении дел"), ("don't have the mind to", "не настроены")]
    assert split_reply(raw)[0].startswith("Но при")
    assert parse_hints("##") == [] and parse_hints("## Makoto = -") == []
    assert clean_translation("## the way = при", partial=True) == ""
    assert clean_translation("#", partial=True) == ""
    assert clean_translation("##\nНо при", partial=True) == "Но при"
    assert split_hints("#1 в рейтинге")[0] == "#1 в рейтинге"


def test_study_request_asks_for_close_translation_without_touching_the_cached_system_part():
    plain = TranslateRequest(LINE, "Kyoko", "DR")
    studying = TranslateRequest(LINE, "Kyoko", "DR", study=True, study_level="B1")
    assert "<study" not in build_user(plain)
    assert build_user(studying).endswith('<study level="B1"/>')
    assert build_system(plain) == build_system(studying)  # системная часть та же: кеш промпта не сбрасывается
    system = build_system(plain)
    assert "follow the original's word order" in system and "##" not in system  # подсказки идут своим быстрым запросом
    assert "every clause, qualifier and detail stays" in system  # перевод без сокращений
    # обычная речь близко к словам, идиомы по смыслу, без добавок от себя
    assert "close to the words" in system and "Idioms, set phrases" in system and "просто, ведь, же" in system
    assert "Rephrase freely" not in system
    assert "Не ходи вокруг да около. Просто скажи мне." in system


class _FakeStream:
    def __init__(self, chunks):
        self.chunks = chunks

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    @property
    def text_stream(self):
        async def gen():
            for c in self.chunks:
                yield c

        return gen()

    async def get_final_message(self):
        from types import SimpleNamespace

        return SimpleNamespace(usage=SimpleNamespace(input_tokens=300, output_tokens=30), content=[])


def test_hints_request_is_fast_and_streams_parts_one_by_one():
    pytest.importorskip("anthropic")
    from lexoplay.translate import HINTS_MAX_TOKENS, AnthropicTranslator

    tr = AnthropicTranslator("sk-test", "claude-haiku-5-5")
    calls: dict = {}

    def stream(**params):
        calls.update(params)
        return _FakeStream(["## the way things", " are right now = при нынешнем положении дел; no wa", "y to = никак не", "\n"])

    tr._client.messages.stream = stream  # type: ignore[method-assign]
    got: list[list] = []
    items, usage = asyncio.run(
        tr.hints(LINE, level="B1", room=2, known=("persuade",), on_items=lambda it: got.append(list(it)))
    )
    assert calls["thinking"] == {"type": "disabled"} and calls["max_tokens"] == HINTS_MAX_TOKENS  # без раздумий
    assert "Prefer whole expressions" in calls["system"]
    assert calls["messages"][0]["content"].endswith('<study level="B1" max="2">known: persuade</study>')
    assert got[0] == [("the way things are right now", "при нынешнем положении дел")]  # первое место сразу
    assert got[-1] == items == [("the way things are right now", "при нынешнем положении дел"), ("no way to", "никак не")]
    assert usage == (300, 30)
    # слова реже личного порога игрока модель объясняет обязательно: реплику надо понять по одним подсказкам
    asyncio.run(tr.hints(LINE, level="B1", room=5, explain=("persuade", 'he"ed')))
    assert calls["messages"][0]["content"].endswith("<study level=\"B1\" max=\"5\" explain=\"persuade; he'ed\"></study>")
    assert "cover every one of them first" in calls["system"] and "from your hints alone" in calls["system"]


# ---------------------------------------------------------------- пайплайн
class PlainTranslator:
    def __init__(self) -> None:
        self.requests: list[TranslateRequest] = []

    async def translate(self, req):
        self.requests.append(req)
        return TranslateResult(source=req.text, translation=f"RU:{req.text}")


def _ocr(text: str) -> OcrResult:
    return OcrResult((Line(tuple(Word(w, Rect(0.1 + i * 0.04, 0.8, 0.035, 0.03)) for i, w in enumerate(text.split()))),))


class _Ocr:
    def __init__(self, res: OcrResult) -> None:
        self.res = res

    async def recognize(self, prepared):
        return self.res


async def _no_sleep(_):
    return None


async def _direct(fn):
    return fn()


def test_pipeline_hands_plan_over_before_translating():
    from PIL import Image

    tr = PlainTranslator()
    p = Pipeline(_Ocr(_ocr(LINE)), tr, LineMemory(), sleep=_no_sleep, run_sync=_direct)
    seen: list[tuple] = []
    plan = study.StudyPlan(known=("persuade",), room=2)
    target = Target("G", Rect(0.05, 0.75, 0.9, 0.2), study=lambda ocr: plan, study_level="B1")

    def grab():
        return Image.new("RGB", (400, 300), (250, 250, 250))

    def on_study(text, ocr, pl):
        seen.append((text, pl, len(tr.requests)))

    out = asyncio.run(p.run(grab, target, on_study=on_study))
    assert out.kind == "translated" and out.study is plan
    assert seen == [(LINE.replace("m ind", "mind"), plan, 0)]  # разрезанное OCR слово склеено  # план отдан раньше, чем ушёл запрос перевода
    assert tr.requests[0].study and tr.requests[0].study_level == "B1"
    again = asyncio.run(p.run(grab, target, on_study=on_study))
    assert again.kind == "repeat" and again.study is plan and len(seen) == 2
    plain = asyncio.run(p.run(grab, Target("G", Rect(0.05, 0.75, 0.9, 0.2))))
    assert plain.study is None and len(tr.requests) == 1


# ---------------------------------------------------------------- база и прогресс
def test_store_keeps_items_hints_and_days(tmp_path):
    from datetime import date, timedelta

    from lexoplay.progress import progress

    s = Store(tmp_path / "db.sqlite")
    s.study_put([StudyWord("persuade", "test", 4, 0, "убедить", 1.0), StudyWord("no way to", "known", 4, 2, "никак", 2.0)])
    s.study_put([StudyWord("persuade", "known", 4, 2, "убедить", 3.0)])
    assert {w.key: w.state for w in s.study_words()} == {"persuade": "known", "no way to": "known"}
    s.study_put([StudyWord("doubt", "new", 0, 0, "сомневаться", 4.0, fails=1)])
    assert {w.key: w.fails for w in s.study_words()} == {"persuade": 0, "no way to": 0, "doubt": 1}
    assert s.study_hints_get("g.exe", "ru", "line") is None
    s.study_hints_set("g.exe", "ru", "line", [("the way things are", "при нынешнем положении")])
    s.study_hints_set("g.exe", "ru", "quiet", [])
    assert s.study_hints_get("G.EXE", "ru", "line") == [("the way things are", "при нынешнем положении")]
    assert s.study_hints_get("g.exe", "ru", "quiet") == []  # подсказывать нечего: тоже ответ
    today = date.today()
    s.study_day_add(today.isoformat(), lines=10, peeks=2, cards=1)
    s.study_day_add(today.isoformat(), learned=2)
    s.study_day_add((today - timedelta(days=8)).isoformat(), lines=40, peeks=20)
    pr = progress(s, 10)
    assert pr.study_today == (10, 2, 2, 1) and pr.study_known == 2
    assert pr.study_share == 80 and pr.study_prev_share == 50  # неделю назад без перевода было 50%


def test_old_study_days_table_gets_cards_column(tmp_path):
    import sqlite3

    path = tmp_path / "old.sqlite"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE study_days (day TEXT PRIMARY KEY, lines INTEGER NOT NULL DEFAULT 0, "
               "peeks INTEGER NOT NULL DEFAULT 0, learned INTEGER NOT NULL DEFAULT 0)")  # fmt: skip
    db.execute("INSERT INTO study_days VALUES ('2026-10-25', 5, 1, 0)")
    db.commit()
    db.close()
    assert Store(path).study_days("2026-10-01") == {"2026-10-25": (5, 1, 0, 0)}


def test_old_study_words_table_gets_fails_column(tmp_path):
    import sqlite3

    path = tmp_path / "old.sqlite"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE study_words (key TEXT PRIMARY KEY, state TEXT NOT NULL DEFAULT 'new', seen INTEGER NOT NULL "
               "DEFAULT 0, passes INTEGER NOT NULL DEFAULT 0, meaning TEXT NOT NULL DEFAULT '', updated_at REAL NOT NULL DEFAULT 0)")  # fmt: skip
    db.execute("INSERT INTO study_words VALUES ('persuade', 'test', 4, 1, 'убедить', 7.0)")
    db.commit()
    db.close()
    s = Store(path)
    assert s.study_words() == [StudyWord("persuade", "test", 4, 1, "убедить", 7.0, 0)]
    s.study_put([StudyWord("persuade", "new", 0, 0, "убедить", 8.0, 2)])
    assert Store(path).study_words()[0].fails == 2


# ---------------------------------------------------------------- оверлей
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(scope="module")
def qapp():
    QtWidgets = pytest.importorskip("PySide6.QtWidgets")
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def test_overlay_hides_translation_and_shows_hint_row(qapp):
    from lexoplay.ui.overlay import HintView, Overlay

    ov = Overlay()
    ov.fade = False
    ov.resize(1280, 800)
    ov.set_display_rect(Rect(0, 0, 1280, 800))
    region = Rect(0.08, 0.72, 0.84, 0.22)
    ov.show_text(region, "Но при нынешнем положении дел никого не убедить. Они просто не настроены слушать.")
    full = ov.strip_rect()
    ov.study_hide = True
    pill = ov.strip_rect()
    assert pill.w < full.w * 0.5  # без подсказок: только «Alt · перевод»
    words = (Rect(0.12, 0.78, 0.06, 0.04), Rect(0.19, 0.78, 0.05, 0.04))
    ov.show_hints([
        HintView(words, "the way things", "при нынешнем положении дел", "new"),
        HintView((Rect(0.3, 0.84, 0.08, 0.04),), "persuade", "убедить", "saved"),
    ])  # fmt: skip
    row = ov.strip_rect()
    assert row.h < full.h * 1.6 and row.bottom <= region.y * 800  # ряд подсказок над окном диалога, не на тексте
    # курсор на подчёркнутом слове или на его подсказке: эта подсказка; на «Alt · перевод»: перевод
    assert ov.hover(0.31, 0.86) == (1, False)
    box, _f, label, _s, _o, chips = ov._strip_geometry(ov._shown())
    c = chips.chips[1]
    assert c.translation == "?" and ov.hover(c.rect.center().x() / 1280, c.rect.center().y() / 800) == (1, False)
    assert ov.hover(label.center().x() / 1280, label.center().y() / 800) == (None, True)
    assert HintView(words, "x", "y", "test").value() == "?" and HintView(words, "x", "y", "test").value(True) == "y"
    ov.set_study_open(True)
    assert ov.strip_rect().h > full.h  # перевод и под ним все значения
    ov.grab()  # рисуется без ошибок
    ov.hide_strip()
    assert ov.hints == () and not ov.study_open


def test_peek_key_is_configurable_and_unknown_value_falls_back_to_alt():
    from lexoplay.config import PEEK_KEYS, Settings

    s = Settings()
    assert s.peek[2] == "Alt"
    s.peek_key = "mouse4"
    assert s.peek[:2] == (0x05, 0x05)
    s.peek_key = "nonsense"
    assert s.peek == PEEK_KEYS["alt"]
    assert "ctrl" not in PEEK_KEYS and "shift" not in PEEK_KEYS  # в новеллах пропускают текст


def test_open_translation_stays_open_over_its_hints_and_label_follows_key(qapp):
    from lexoplay.ui.overlay import HintView, Overlay

    ov = Overlay()
    ov.fade = False
    ov.resize(1280, 800)
    ov.set_display_rect(Rect(0, 0, 1280, 800))
    ov.peek_name = "Mouse4"
    assert ov.study_label == "Mouse4 · перевод"
    ov.study_hide = True
    ov.show_text(Rect(0.08, 0.72, 0.84, 0.22), "Перевод реплики.")
    ov.show_hints([HintView((Rect(0.3, 0.84, 0.08, 0.04),), "persuade", "убедить", "test")])
    ov.set_study_open(True)
    _box, _f, _t, _s, _o, row = ov._strip_geometry(ov._shown())
    c = row.chips[0].rect.center()
    assert ov.hover(c.x() / 1280, c.y() / 800) == (0, True)  # подсказка на открытой плашке не закрывает перевод


def test_locate_word_cut_by_ocr_at_the_start():
    words = "I have to say, Hina...com ing from you, this was a".split()
    idx = study.locate("coming from you", words)
    assert [words[i] for i in idx] == ["Hina...com", "ing", "from", "you,"]
    sp = study.spans("coming from you", words, idx)
    assert 0.5 < sp[0][0] < 0.75 and sp[0][1] == 1.0  # от «Hina...com» под линией только «com»
    assert sp[1] == (0.0, 1.0) and sp[-1][0] == 0.0 and sp[-1][1] < 1.0  # запятая после «you» без линии


def test_spans_do_not_cut_a_single_word():
    assert study.spans("hous", ["house"], (0,)) == ((0.0, 1.0),)  # одно слово с ошибкой OCR: линия под всем словом


def test_underline_rects_share_line_bottom():
    from lexoplay.geometry import Rect

    words = ["particularly", "nasty", "little", "scheme."]
    rects = [Rect(0.0, 0.50, 0.2, 0.06), Rect(0.21, 0.50, 0.1, 0.06), Rect(0.32, 0.50, 0.1, 0.045), Rect(0.43, 0.5, 0.1, 0.045)]
    out = study.underline_rects("little scheme", words, rects, (2, 3))
    assert all(abs(r.bottom - 0.56) < 1e-9 for r in out)  # низ как у «particularly» с хвостом y
    assert out[1].w < rects[3].w  # точка после «scheme» без линии


def test_mend_joins_words_cut_by_ocr():
    from lexoplay.geometry import Rect
    from lexoplay.ocr_model import Line, OcrResult, Word
    from lexoplay.ocrmend import mend

    def fix(s: str) -> str:
        ws = [Word(x, Rect(i * 0.05, 0, 0.04, 0.05)) for i, x in enumerate(s.split())]
        return mend(OcrResult((Line(tuple(ws)),))).raw_text

    assert fix("the masterm ind took control of") == "the mastermind took control of"
    assert fix("and demanded I become the ir tool.") == "and demanded I become their tool."
    assert fix("Hina...com ing from you,") == "Hina...coming from you,"
    assert fix("in to the woods a go") == "in to the woods a go"  # два обычных слова не трогаем
    assert fix("You're late, she said") == "You're late, she said"
    assert fix("Makoto Naegi is here") == "Makoto Naegi is here"


def test_hint_meaning_must_be_in_learner_language():
    from lexoplay.translate import parse_hints

    line = "## woulda = would have; factored in = учитывали"
    assert parse_hints(line, "ru") == [("factored in", "учитывали")]
    assert len(parse_hints(line)) == 2


def test_model_hints_never_repeat_a_word_inside_another_place():
    words = "I'm serious!".split()
    got = study.model_hints(words, [("I'm serious", "я серьёзно"), ("serious", "серьёзный")])
    assert [h.text for h in got] == ["I'm serious"]


def test_study_strip_starts_at_dialog_left_and_keeps_place_while_busy(qapp=None):
    from PySide6.QtWidgets import QApplication

    from lexoplay.geometry import Rect
    from lexoplay.ui.overlay import HintView, Overlay

    _app = QApplication.instance() or QApplication([])
    ov = Overlay()
    ov.set_display_rect(Rect(0, 0, 1600, 900))
    ov.resize(1600, 900)
    ov.study_hide = True
    region = Rect(0.1, 0.7, 0.8, 0.25)
    hints = [HintView((Rect(0.2, 0.75, 0.1, 0.04),), "even if", "даже если", "new", False, 0.5)]
    ov.show_busy(region)
    ov.show_hints(hints)
    busy = ov.strip_rect()
    ov.show_text(region, "перевод")
    ready = ov.strip_rect()
    assert busy is not None and ready is not None
    assert abs(ready.x - 160) < 1  # от левого края окна диалога, а не по центру
    assert abs(busy.w - ready.w) < 1  # перевод пришёл: плашка не прыгает
    ov.close()


def test_outcomes_and_quiz():
    saved = Hint((0,), "eerie", "eerie", "saved", "жуткий")
    test = Hint((1,), "persuade", "persuade", "test", "убедить")
    new = Hint((2,), "linger", "linger", "new", "медлить", True)
    sh = _shown("an eerie place", [saved, test, new])
    assert study.outcomes(sh, True) == [(saved, "recalled"), (test, "recalled"), (new, "shown")]
    sh.peeked = True
    assert [r for _h, r in study.outcomes(sh, True)] == ["peeked", "peeked", "shown"]
    sh.revealed.add("eerie")
    assert study.outcomes(sh, False) == [(saved, "forgot")]  # пролистал, но «?» открыл: читал

    book = StudyBook([StudyWord("linger", "new", 3, 0, "медлить"), StudyWord("persuade", "test", 4, 1, "убедить")])
    assert book.quiz("linger", True, now=5.0).state == "test"  # угадал: на встречу ближе к «?»
    w = book.quiz("persuade", False, now=6.0)
    assert (w.state, w.seen, w.passes) == ("new", SEEN_TO_TEST - study.BACK_SEEN, 0)
    assert book.quiz("nonesuch", True, now=7.0) is None
