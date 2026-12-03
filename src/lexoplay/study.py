"""Учёба: реплику читаешь по-английски сам, перевод спрятан под Alt, а у трудных мест реплики стоят
значения: прямо над словом в тексте игры (или строкой над окном диалога, если между строк нет места).

Цель: понять реплику по одним подсказкам. Текст понятен, когда знакомо 95-98% слов, то есть в реплике
не должно остаться ни одного незнакомого места без подсказки. Поэтому подсказок до MAX_HINTS, и берутся они
из двух источников:

- слова реже личного порога игрока (rank_from: место в списке частоты; unknown_words): модель обязана
  объяснить каждое. Порог начинается с уровня (LEVEL_RANK) и двигается за игроком: навёл на слово без
  подсказки (не понял) ниже, отметил подсказку «знаю» выше (moved_rank);
- выражения из знакомых слов: «the way things are» (при нынешнем положении дел), «don't have the mind to»
  (не настроены). Их находит модель: подсказка к одному «mind» там не помогла бы.

Каждое место (слово или выражение) проходит путь «показали, вспомни сам, показали снова»: так слова
запоминаются лучше, чем когда значение видно всегда.

- новое: значение видно, первые SEEN_TO_TEST встреч;
- потом вместо значения «?»: вспомни сам. Не вспомнил, наведи курсор на «?» или на подчёркнутое
  место: значение откроется, слово ещё BACK_SEEN встречи будет со значением. Открыл «?» FAILS_TO_CARD раз:
  в игре оно не запоминается и (по желанию) уходит в карточки;
- «?» не открывал PASSES_TO_KNOWN раз и перевод реплики не подглядывал: знаешь, подсказки больше нет.
  Второй раз считается не раньше чем через PASS_GAP_S после первого: дважды подряд в одной сцене
  ещё не память (повторение с перерывом запоминается заметно лучше, чем подряд).

Сохранённые слова (свои и из Lexo) в реплике стоят жёлтым «?»: в игре их вспоминаешь, учишь в карточках.
Встреча считается, только если реплика была на экране хотя бы MIN_SHOW_S: пролистанную не читал.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Literal

from lexoplay.dedupe import normalize_text
from lexoplay.geometry import Rect
from lexoplay.rarity import _junk, _ranks, bases, norm, rank
from lexoplay.recall import _TOKEN, RecallIndex, tokens
from lexoplay.store import StudyWord
from lexoplay.words import clean

LEVEL_NAMES: dict[str, str] = {"a2": "A2", "b1": "B1", "b2": "B2"}
DEFAULT_LEVEL = "b1"
MAX_HINTS = 6  # подсказок на реплику всего: без подсказки не должно остаться незнакомого, но больше уже каша
MAX_FROM_MODEL = 6  # новых мест от модели
MAX_LEARNING = 4  # своих, что сейчас учатся (значение или «?»)
MAX_SAVED = 2  # сохранённых слов под жёлтым «?»
SEEN_TO_TEST = 1  # значение видно один раз, со второй встречи «?»
PASSES_TO_KNOWN = 2
PASS_GAP_S = 600  # между «вспомнил» и «вспомнил ещё раз» должен быть перерыв
BACK_SEEN = 1
FAILS_TO_CARD = 2  # открыл «?» во второй раз: в игре слово не запоминается, пусть повторится в карточках
# личный порог: слова реже этого места в списке частоты игроку такого уровня обычно незнакомы
LEVEL_RANK: dict[str, int] = {"a2": 2000, "b1": 3500, "b2": 7000}
RANK_MIN, RANK_MAX = 1200, 12000
RANK_DOWN, RANK_UP = 0.3, 0.15  # «не понял» двигает порог сильнее, чем «знаю»: лишняя подсказка дешевле непонятой реплики
MIN_SHOW_S = 1.5
PENDING = "…"  # значение слова, на которое навёл, ещё в пути: такое место не учитываем
MATCH_RATIO = 0.8  # место от модели и слова OCR: насколько похожи (OCR бывает с ошибками)

Kind = Literal["new", "test", "saved"]


@dataclass(slots=True)
class Hint:
    """Подсказка к месту реплики: слово или выражение."""

    words: tuple[int, ...]  # слова OCR (ocr.words), под которыми линия; () если на экране не нашлось
    text: str  # как в реплике: «don't have the mind to»
    key: str  # для учёта: словарная форма слова (persuaded -> persuade) или выражение строчными
    kind: Kind  # new: значение видно | test: «?», вспомни | saved: твоё слово, жёлтый «?»
    meaning: str = ""
    model: bool = False  # подсказала модель для этой реплики (а не нашлось среди своих)


@dataclass(frozen=True, slots=True)
class StudyPlan:
    """Что известно о реплике до запроса к модели: свои подсказки и что модели объяснять не надо."""

    hints: tuple[Hint, ...] = ()
    known: tuple[str, ...] = ()  # места реплики, которые ты знаешь или уже учишь: модель их не берёт
    room: int = MAX_FROM_MODEL  # сколько новых мест можно от модели
    explain: tuple[str, ...] = ()  # слова реже личного порога: их модель объясняет обязательно


@dataclass(slots=True)
class Shown:
    """Реплика в учёбе, пока она на экране: подсказки и что игрок открывал."""

    exe: str
    text: str
    words: tuple[str, ...]  # слова OCR по порядку (для поиска мест от модели)
    rects: tuple[Rect, ...]  # их рамки в долях окна игры
    since: float  # time.monotonic(), когда показали
    hints: list[Hint] = field(default_factory=list)  # что сейчас на экране: свои и от модели
    room: int = MAX_FROM_MODEL
    known: tuple[str, ...] = ()  # что модели не подсказывать (StudyPlan.known)
    base: list[Hint] = field(default_factory=list)  # свои подсказки (StudyPlan.hints): к ним добавляются от модели
    model: list[Hint] = field(default_factory=list)  # от модели (к словам на экране)
    extra: list[Hint] = field(default_factory=list)  # слова без подсказки, на которые игрок навёл сам
    asked: bool = False  # подсказки модели пришли целиком (может быть, ни одной)
    pending: bool = False  # запрос подсказок в пути
    revealed: set[str] = field(default_factory=set)  # ключи открытых наведением «?»
    explain: tuple[str, ...] = ()  # слова реже личного порога (StudyPlan.explain)
    asked_words: set[int] = field(default_factory=set)  # слова без подсказки, на которые навёл: «не понял»
    marked: set[str] = field(default_factory=set)  # ключи, отмеченные «знаю» на этой реплике
    peeked: bool = False  # подглядывал перевод реплики
    title: str = ""
    session_id: str = ""
    translation: str = ""


def lemma(token: str) -> str:
    """Словарная форма для учёта: самая частая из форм слова (persuaded -> persuade, glasses -> glass)."""
    w = norm(token)
    ranks = _ranks()
    best, best_r = w, ranks.get(w)
    for b in sorted(bases(w)):
        r = ranks.get(b)
        if r is not None and (best_r is None or r < best_r):
            best, best_r = b, r
    return best


def item_key(text: str) -> str:
    """Ключ места: одно слово по словарной форме, выражение строчными как есть."""
    toks = tokens(text)
    if not toks:
        return ""
    return lemma(toks[0]) if len(toks) == 1 else " ".join(toks)


def _squash(text: str) -> str:
    return "".join(ch for ch in text.lower().replace("’", "'") if ch.isalnum())


def _window(target: str, parts: list[str]) -> tuple[float, int, int] | None:
    """Насколько окно слов OCR (parts, буквы без знаков) похоже на место, и какие его буквы [lo, hi) это место.

    OCR мог разрезать слово не там («Hina...com» + «ing»): тогда крайнее слово окна совпадает только частью,
    и похожесть считаем по этой части, а не по всему слову. Крайнее слово, от которого в месте меньше двух
    букв, окну не нужно: такое окно не берём (возьмётся окно уже)."""
    cand = "".join(parts)
    if not cand or not parts[0] or not parts[-1]:
        return None
    blocks = [b for b in SequenceMatcher(None, target, cand, autojunk=False).get_matching_blocks() if b.size]
    if not blocks:
        return None
    m = sum(b.size for b in blocks)
    if len(parts) == 1:  # одно слово не режем: иначе «his» нашлось бы внутри «this»
        return 2.0 * m / (len(target) + len(cand)), 0, len(cand)
    lo, hi = blocks[0].b, blocks[-1].b + blocks[-1].size
    if lo > len(parts[0]) - 2 or hi < len(cand) - len(parts[-1]) + 2:
        return None
    return 2.0 * m / (len(target) + hi - lo), lo, hi


def locate(text: str, words: Sequence[str], taken: Iterable[int] = ()) -> tuple[int, ...]:
    """Где в словах OCR место от модели. OCR мог разбить или склеить слово («m ind», «Hina...com ing»),
    поэтому сравниваем буквы подряд, а окно берём на слово-два шире и уже."""
    target = _squash(text)
    n = len(tokens(text)) or 1
    if not target:
        return ()
    busy = set(taken)
    best_r, best = 0.0, ()
    for size in (n, n + 1, n - 1, n + 2):
        if size < 1:
            continue
        for i in range(len(words) - size + 1):
            idx = tuple(range(i, i + size))
            if busy.intersection(idx):
                continue
            got = _window(target, [_squash(words[j]) for j in idx])
            if got is not None and got[0] > best_r + 1e-9:
                best_r, best = got[0], idx
    return best if best_r >= MATCH_RATIO else ()


_NARROW = set(".,;:!'’|il1()[]\"“”‘«»-")
_WIDE = set("mwMW")


def _width(text: str) -> float:
    """Примерная ширина текста в «буквах»: точки и запятые узкие, m и w широкие, заглавные пошире."""
    return sum(0.3 if ch in _NARROW else 1.45 if ch in _WIDE else 1.15 if ch.isupper() else 1.0 for ch in text)


def spans(text: str, words: Sequence[str], idx: Sequence[int]) -> tuple[tuple[float, float], ...]:
    """Какая часть каждого слова idx (доли ширины слева и справа) относится к месту text.

    Знаки по краям места («you,», «scheme.», кавычки) и чужая часть разрезанного слова («Hina...» в
    «Hina...com») под линию не попадают."""
    parts = [_squash(words[j]) for j in idx]
    target = _squash(text)
    got = _window(target, parts) if target and parts else None
    lo, hi = (got[1], got[2]) if got is not None else (0, sum(len(x) for x in parts))
    out: list[tuple[float, float]] = []
    at = 0
    for j, part in zip(idx, parts, strict=True):
        raw = words[j]
        a0, a1 = max(0, lo - at), min(len(part), hi - at)
        at += len(part)
        alnum = [k for k, ch in enumerate(raw) if ch.isalnum()]
        total = _width(raw)
        if not alnum or a1 <= a0 or total <= 0:
            out.append((0.0, 1.0))
            continue
        start, end = alnum[min(a0, len(alnum) - 1)], alnum[min(a1, len(alnum)) - 1] + 1
        out.append((_width(raw[:start]) / total, _width(raw[:end]) / total))
    return tuple(out)


def underline_rects(text: str, words: Sequence[str], rects: Sequence[Rect], idx: Sequence[int]) -> tuple[Rect, ...]:
    """Рамки под линию места: только его буквы, а низ у всех слов строки общий (под хвостами y, g, p),
    чтобы линии в одной строке шли ровно, а не прыгали от слова к слову."""
    idx = [i for i in idx if 0 <= i < len(rects) and i < len(words)]
    if not idx:
        return ()
    bottoms = _line_bottoms(rects)
    out: list[Rect] = []
    for i, (a, b) in zip(idx, spans(text, words, idx), strict=True):
        r = rects[i]
        out.append(Rect(r.x + r.w * a, r.y, r.w * (b - a), bottoms[i] - r.y))
    return tuple(out)


def _line_bottoms(rects: Sequence[Rect]) -> list[float]:
    """Низ строки текста для каждого слова: самый нижний низ слов, которые с ним в одной строке."""
    order = sorted(range(len(rects)), key=lambda i: rects[i].y + rects[i].h / 2)
    lines: list[list[int]] = []
    for i in order:
        r = rects[i]
        if lines:
            last = [rects[k] for k in lines[-1]]
            top, bottom = min(q.y for q in last), max(q.bottom for q in last)
            mid = r.y + r.h / 2
            if top <= mid <= bottom:
                lines[-1].append(i)
                continue
        lines.append([i])
    out = [0.0] * len(rects)
    for line in lines:
        b = max(rects[k].bottom for k in line)
        for k in line:
            out[k] = b
    return out


def _joined(words: Sequence[str]) -> tuple[str, list[int]]:
    """Слова OCR одной строкой (как для recall.tokens) и где начинается каждое."""
    starts, at = [], 0
    for w in words:
        starts.append(at)
        at += len(w) + 1
    return " ".join(words).replace("’", "'").replace("‘", "'"), starts


def _word_at(starts: list[int], pos: int) -> int:
    i = 0
    for k, s in enumerate(starts):
        if s <= pos:
            i = k
        else:
            break
    return i


def _found(index: RecallIndex, words: Sequence[str]) -> list[tuple[tuple[int, ...], str, object]]:
    """Записи index в словах OCR: (слова, текст на экране, запись)."""
    text, starts = _joined(words)
    spans = [(m.start(), m.end()) for m in _TOKEN.finditer(text)]
    out = []
    for i, end, e in index.spans(text):
        first, last = _word_at(starts, spans[i][0]), _word_at(starts, spans[end - 1][0])
        idx = tuple(range(first, last + 1))
        shown = " ".join(clean(words[k]) for k in idx).strip() or e.word
        out.append((idx, shown, e))
    return out


def plan(
    words: Sequence[str],
    *,
    learning: RecallIndex | None = None,
    state: Callable[[str], StudyWord | None] = lambda _k: None,
    saved: RecallIndex | None = None,
    rank_from: int = 0,
) -> StudyPlan:
    """Свои подсказки к реплике (слова OCR по порядку) до запроса к модели.

    learning: места из учёбы (StudyBook.index), state: что о них известно, saved: сохранённые слова,
    rank_from: личный порог частоты (0: слова по частоте не отбираем, решает одна модель)."""
    hints: list[Hint] = []
    known: list[str] = []
    used: set[int] = set()
    if learning is not None and len(learning):
        for idx, shown, e in _found(learning, words):
            key = e.word  # type: ignore[attr-defined]
            st = state(key)
            if st is None or (st.state in ("new", "test") and not st.meaning):
                continue  # без значения подсказать нечего: пусть модель объяснит заново
            if st.state not in ("new", "test") or used.intersection(idx):
                known.append(shown)  # знаешь (или уже подсказано выражением вокруг): модели не объяснять
                continue
            if sum(1 for h in hints if h.kind != "saved") >= MAX_LEARNING:
                continue  # не влезло: не говорим модели «знает», пусть подскажет, если это трудное место
            used.update(idx)
            known.append(shown)
            hints.append(Hint(idx, shown, key, "test" if st.state == "test" else "new", st.meaning))
    if saved is not None and len(saved):
        n = 0
        for idx, shown, e in _found(saved, words):
            if used.intersection(idx) or n >= MAX_SAVED:
                continue
            label = e.word if len(e.parts) > 1 else shown  # type: ignore[attr-defined]
            n += 1
            used.update(idx)
            known.append(label)
            hints.append(Hint(idx, label, e.key, "saved", e.translation))  # type: ignore[attr-defined]
    learning_n = sum(1 for h in hints if h.kind != "saved")
    room = max(1, min(MAX_FROM_MODEL, MAX_HINTS - learning_n))
    explain = unknown_words(words, rank_from, state=state, taken=used, limit=room) if rank_from > 0 else []
    return StudyPlan(tuple(sorted(hints, key=lambda h: h.words[:1])), tuple(dict.fromkeys(known)), room, tuple(explain))


_SENTENCE_END = (".", "!", "?", "…", ":")


def unknown_words(
    words: Sequence[str],
    rank_from: int,
    *,
    state: Callable[[str], StudyWord | None] = lambda _k: None,
    taken: Iterable[int] = (),
    limit: int = MAX_FROM_MODEL,
) -> list[str]:
    """Слова реплики, которых игрок скорее всего не знает: реже его порога, не имена и не выученные.

    Самые редкие первыми отбираются, отдаются по порядку реплики. Слово с заглавной не в начале предложения
    считаем именем; незнакомое списку слово с заглавной тоже (в начале реплики имя стоит часто)."""
    taken = set(taken)
    found: list[tuple[int, int, str]] = []  # (редкость, место в реплике, слово)
    keys: set[str] = set()
    start = True
    for i, token in enumerate(words):
        raw = clean(token)
        named = raw[:1].isupper() and not start
        start = token.rstrip("\"'”»)").endswith(_SENTENCE_END)
        w = norm(token)
        if i in taken or named or len(w) < 3 or "'" in w or "-" in w or _junk(w):
            continue
        r = rank(w)
        if r is None:
            if raw[:1].isupper() or len(w) < 4:
                continue
        elif r < rank_from:
            continue
        key = lemma(w)
        st = state(key)
        if key in keys or (st is not None and st.state in ("known", "skip")):
            continue
        keys.add(key)
        found.append((r if r is not None else 10**9, i, raw))
    top = sorted(found, key=lambda f: -f[0])[: max(0, limit)]
    return [raw for _r, _i, raw in sorted(top, key=lambda f: f[1])]


def level_rank(level: str) -> int:
    return LEVEL_RANK.get(level, LEVEL_RANK[DEFAULT_LEVEL])


def moved_rank(rank_from: int, word: str, *, knew: bool) -> int:
    """Личный порог после отметки игрока. knew=False: навёл на слово без подсказки, а оно чаще порога,
    значит порог завышен. knew=True: отметил «знаю» слово реже порога, значит занижен. Выражения и слова
    вне списка частоты порог не двигают."""
    if " " in word.strip():
        return rank_from
    r = rank(word)
    if r is None:
        return rank_from
    if not knew and RANK_MIN <= r < rank_from:  # навёл на самое простое слово: случайность или вопрос о смысле, а не уровень
        rank_from = round(rank_from - (rank_from - r) * RANK_DOWN)
    elif knew and r > rank_from:
        rank_from = round(rank_from + (min(r, RANK_MAX) - rank_from) * RANK_UP)
    return max(RANK_MIN, min(RANK_MAX, rank_from))


def model_hints(
    words: Sequence[str],
    items: Iterable[tuple[str, str]],
    *,
    state: Callable[[str], StudyWord | None] = lambda _k: None,
    have: Iterable[Hint] = (),
    room: int = MAX_FROM_MODEL,
) -> list[Hint]:
    """Места, которые подсказала модель («часть реплики», значение), к словам на экране."""
    have = list(have)
    keys = {h.key for h in have}
    taken = {i for h in have for i in h.words}
    out: list[Hint] = []
    for text, meaning in items:
        if len(out) >= room:
            break
        key = item_key(text)
        if not key or not meaning or key in keys:
            continue
        st = state(key)
        if st is not None and st.state in ("known", "skip"):
            continue
        idx = locate(text, words, taken)
        if words and not idx:
            # на свободных словах места нет: оно внутри уже подсказанного («serious» в «I'm serious»), а
            # подсказывать одно и то же дважды только путает, или его нет на экране вовсе
            continue
        taken.update(idx)
        keys.add(key)
        out.append(Hint(idx, text.strip(), key, "test" if st is not None and st.state == "test" else "new", meaning, True))
    return out


def merge(have: list[Hint], new: list[Hint]) -> list[Hint]:
    """Подсказки реплики вместе: свои учимые, потом от модели, потом сохранённые; не больше MAX_HINTS."""
    learning = [h for h in have if h.kind != "saved"]
    saved = [h for h in have if h.kind == "saved"]
    out = (learning + new + saved)[:MAX_HINTS]
    return sorted(out, key=lambda h: h.words[:1] or (10_000,))


class StudyBook:
    """Места учёбы в памяти (из таблицы study_words): что знаешь, что под «?», значения."""

    def __init__(self, words: Iterable[StudyWord] = ()) -> None:
        self.words: dict[str, StudyWord] = {w.key: w for w in words}
        self.version = 0
        self._index: tuple[int, RecallIndex] | None = None
        self._last = ""  # реплика, которую посчитали последней: F2 по той же второй раз не встреча

    def get(self, key: str) -> StudyWord | None:
        return self.words.get(key)

    def meaning(self, key: str) -> str:
        w = self.words.get(key)
        return w.meaning if w is not None else ""

    def index(self) -> RecallIndex:
        """Все места учёбы для поиска в реплике (по словоформам, как сохранённые слова)."""
        if self._index is None or self._index[0] != self.version:
            entries = {k: (w.meaning or "-") for k, w in self.words.items() if w.state in ("new", "test", "known")}
            self._index = (self.version, RecallIndex([], lexo=entries))
        return self._index[1]

    def known_count(self) -> int:
        return sum(1 for w in self.words.values() if w.state == "known")

    def commit(self, shown: Shown, *, shown_s: float, now: float) -> tuple[list[StudyWord], int, bool, list[Hint]]:
        """Реплика ушла с экрана: обновить места.

        (изменённые для базы, сколько стало «знаю», засчитана ли реплика, забытые не в первый раз: в карточки)."""
        norm_text = normalize_text(shown.text)
        counted = shown_s >= MIN_SHOW_S and norm_text != self._last
        changed: dict[str, StudyWord] = {}
        learned = 0
        forgotten: list[Hint] = []
        for h in shown.hints:
            if h.kind == "saved" or h.meaning == PENDING:
                continue
            existing = self.words.get(h.key)
            w = existing if existing is not None else StudyWord(h.key)
            before = (w.state, w.seen, w.passes, w.meaning, w.fails)
            if h.key in shown.marked:
                continue  # отметил «знаю» на этой реплике: уже записано (mark_known)
            if h.kind == "test" and h.key in shown.revealed:
                w.state, w.seen, w.passes = "new", SEEN_TO_TEST - BACK_SEEN, 0  # не вспомнил: ещё раз со значением
                w.fails += 1
                if w.fails >= FAILS_TO_CARD:
                    forgotten.append(h)
            elif h.meaning:
                w.meaning = h.meaning if h.model or not w.meaning else w.meaning
                if counted and h.kind == "new":
                    w.seen += 1
                    if w.seen >= SEEN_TO_TEST:
                        w.state, w.passes = "test", 0
                elif counted and h.kind == "test" and not shown.peeked and (
                    w.passes == 0 or now - w.updated_at >= PASS_GAP_S
                ):
                    w.passes += 1
                    if w.passes >= PASSES_TO_KNOWN:
                        w.state = "known"
                        learned += 1
            if existing is None or (w.state, w.seen, w.passes, w.meaning, w.fails) != before:
                w.updated_at = now
                self.words[h.key] = w
                changed[h.key] = w
        if changed:
            self.version += 1
        if counted:
            self._last = norm_text
        return list(changed.values()), learned, counted, forgotten

    def mark_known(self, key: str, meaning: str, *, now: float) -> StudyWord:
        """Игрок сам отметил «знаю»: подсказки к этому месту больше нет. Возвращает запись для базы."""
        w = self.words.get(key) or StudyWord(key)
        w.state, w.updated_at = "known", now
        w.meaning = meaning or w.meaning
        self.words[key] = w
        self.version += 1
        return w

    def quiz(self, key: str, correct: bool, *, now: float) -> StudyWord | None:
        """Ответ в «Минуте после игры». Ошибся: слово ещё пару раз покажется со значением, как после
        открытого «?». Угадал новое: на одну встречу ближе к «?». Возвращает изменённое для базы."""
        w = self.words.get(key)
        if w is None or w.state not in ("new", "test"):
            return None
        if not correct:
            w.state, w.seen, w.passes = "new", min(w.seen, SEEN_TO_TEST - BACK_SEEN), 0
        elif w.state == "new":
            w.seen += 1
            if w.seen >= SEEN_TO_TEST:
                w.state, w.passes = "test", 0
        else:
            return None
        w.updated_at = now
        self.version += 1
        return w


def outcomes(shown: Shown, counted: bool) -> list[tuple[Hint, str]]:
    """Что было с каждой подсказкой реплики, когда она ушла с экрана: (подсказка, итог).

    shown: значение было видно (новое место) | recalled: «?» не открывал и перевод не подглядывал |
    forgot: открыл «?» | peeked: «?» не открывал, но перевод реплики видел (ни туда, ни сюда).
    Пролистанная реплика (не counted) даёт только forgot: открыл значит читал."""
    out: list[tuple[Hint, str]] = []
    for h in shown.hints:
        if not h.meaning or h.meaning == PENDING:
            continue
        if h.kind in ("test", "saved"):
            if h.key in shown.revealed:
                out.append((h, "forgot"))
            elif counted:
                out.append((h, "peeked" if shown.peeked else "recalled"))
        elif counted:
            out.append((h, "shown"))
    return out
