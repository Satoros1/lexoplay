"""Локальная SQLite (%APPDATA%\\LexoPlay\\local.db).

games: профили игр (область диалога, способ захвата). Игра определяется по имени exe
в нижнем регистре: у новелл заголовок окна меняется по ходу игры, а exe нет.
outbox: запросы в Lexo, которые нельзя потерять (слова, конец сессии).
vocab: словарные формы слов из карточек Lexo, для жёлтой подсветки в F3.
lines: переведённые реплики по играм. Это и кеш (та же реплика второй раз переводится
бесплатно и мгновенно), и история во вкладке «История» (по сессиям, см. timeline.py;
star: реплика в избранном).
words: слова, сохранённые через F3. Без привязки к Lexo живут только здесь, после
привязки сами уходят в карточки.
glossary: свои переводы имён и терминов для игры, их видит модель.
explains: разборы реплик (F7, кнопка «Разбор» в истории): второй раз открываются сразу и без запроса.
lookups: значения слов (F3) своим ключом: тот же клик по тому же слову в той же реплике без запроса.
stats: по дням и играм: сколько реплик переведено, слов сохранено, минут в игре.
study_words: учёба (study.py): что с трудным словом (значение видно, под «?», знаешь) и его значение.
study_days: учёба по дням: реплик прочитано по-английски, сколько раз подглядывал перевод, слов запомнилось,
сколько забытых ушло в карточки.
study_hints: учёба: подсказки модели к реплике (трудные места и их значения), чтобы второй раз не спрашивать.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path

from lexoplay.geometry import Rect

_SCHEMA = """
CREATE TABLE IF NOT EXISTS games (
    exe TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    region_json TEXT,
    name_region_json TEXT,
    capture TEXT,
    binarize INTEGER NOT NULL DEFAULT 0,
    last_played_at REAL
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    payload TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    next_at REAL NOT NULL DEFAULT 0,
    error TEXT,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS vocab (word TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    exe TEXT NOT NULL,
    norm TEXT NOT NULL,
    speaker TEXT,
    source TEXT NOT NULL,
    translation TEXT NOT NULL,
    lang TEXT NOT NULL DEFAULT 'ru',
    created_at REAL NOT NULL,
    seen_at REAL NOT NULL,
    hits INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS lines_exe_norm ON lines (exe, lang, norm);
CREATE INDEX IF NOT EXISTS lines_seen ON lines (exe, seen_at);
CREATE TABLE IF NOT EXISTS words (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    exe TEXT,
    game TEXT,
    selection TEXT NOT NULL,
    lemma TEXT,
    translation TEXT,
    ipa TEXT,
    pos TEXT,
    sentence TEXT,
    sentence_translation TEXT,
    created_at REAL NOT NULL,
    lexo INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS glossary (
    exe TEXT NOT NULL,
    term TEXT NOT NULL,
    translation TEXT NOT NULL,
    PRIMARY KEY (exe, term)
);
CREATE TABLE IF NOT EXISTS explains (
    exe TEXT NOT NULL,
    lang TEXT NOT NULL,
    norm TEXT NOT NULL,
    data TEXT NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (exe, lang, norm)
);
CREATE TABLE IF NOT EXISTS lookups (
    key TEXT PRIMARY KEY,
    data TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS stats (
    day TEXT NOT NULL,
    exe TEXT NOT NULL,
    lines INTEGER NOT NULL DEFAULT 0,
    words INTEGER NOT NULL DEFAULT 0,
    seconds INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, exe)
);
CREATE TABLE IF NOT EXISTS study_words (
    key TEXT PRIMARY KEY,
    state TEXT NOT NULL DEFAULT 'new',
    seen INTEGER NOT NULL DEFAULT 0,
    passes INTEGER NOT NULL DEFAULT 0,
    meaning TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL DEFAULT 0,
    fails INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS encounters (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    exe TEXT NOT NULL,
    session_id TEXT NOT NULL,
    key TEXT NOT NULL,
    word TEXT NOT NULL,
    meaning TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL,
    result TEXT NOT NULL,
    sentence TEXT NOT NULL DEFAULT '',
    translation TEXT NOT NULL DEFAULT '',
    at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS encounters_session ON encounters (session_id, at);
CREATE TABLE IF NOT EXISTS study_days (
    day TEXT PRIMARY KEY,
    lines INTEGER NOT NULL DEFAULT 0,
    peeks INTEGER NOT NULL DEFAULT 0,
    learned INTEGER NOT NULL DEFAULT 0,
    cards INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS study_hints (
    exe TEXT NOT NULL,
    lang TEXT NOT NULL,
    norm TEXT NOT NULL,
    data TEXT NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (exe, lang, norm)
);
CREATE TABLE IF NOT EXISTS game_notes (
    exe TEXT NOT NULL,
    lang TEXT NOT NULL,
    text TEXT NOT NULL,
    status TEXT NOT NULL,
    edited INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    PRIMARY KEY (exe, lang)
);
"""


@dataclass(frozen=True, slots=True)
class GameNotes:
    """Справка по игре для перевода. status: ready (есть текст) | unknown (модель не знает игру)."""

    text: str
    status: str
    edited: bool
    created_at: float


@dataclass(frozen=True, slots=True)
class Task:
    id: int
    kind: str  # card | end
    payload: dict
    attempts: int
    status: str = "pending"
    error: str | None = None


@dataclass(frozen=True, slots=True)
class Game:
    exe: str
    title: str
    region: Rect | None = None
    name_region: Rect | None = None
    capture: str | None = None  # "screen" | "window"; None = ещё не выбрано
    binarize: bool = False
    last_played_at: float | None = None
    # куда слова этой игры идут в Lexo: game = своя колода по названию игры,
    # current = текущая колода в Lexo, deck = конкретная колода deck_id
    deck_mode: str = "game"
    deck_id: int | None = None
    deck_title: str | None = None
    # как готовить картинку для OCR (preprocess.MODES); None = ещё не подобрано
    ocr_mode: str | None = None
    # своё место плашки перевода (x, y, ширина в долях игры); None = как в настройках «Вид»
    strip_pos: Rect | None = None
    # dialog: окно диалога внизу; page: текст на весь экран (NVL), перевод поверх каждого абзаца
    text_mode: str = "dialog"
    # размер перевода, панели слов и карточек для этой игры (множитель); None = авто
    ui_scale: float | None = None

    @property
    def page(self) -> bool:
        return self.text_mode == "page"

    @property
    def deck_label(self) -> str:
        if self.deck_mode == "deck" and self.deck_title:
            return f"«{self.deck_title}»"
        if self.deck_mode == "current":
            return "текущая колода"
        return f"«{self.title}»"

    def with_(self, **kw: object) -> Game:
        return replace(self, **kw)  # type: ignore[arg-type]


@dataclass(frozen=True, slots=True)
class StoredLine:
    id: int
    exe: str
    norm: str
    speaker: str | None
    source: str
    translation: str
    lang: str
    created_at: float
    seen_at: float
    hits: int
    star: int = 0  # в избранном


@dataclass(frozen=True, slots=True)
class SavedWord:
    exe: str
    game: str
    selection: str
    lemma: str | None = None
    translation: str | None = None
    ipa: str | None = None
    pos: str | None = None
    sentence: str | None = None
    sentence_translation: str | None = None
    created_at: float = 0.0
    lexo: bool = False  # ушло (или стоит в очереди) в карточки Lexo
    id: int = 0
    seen: int = 0  # сколько раз снова встретилось в репликах после сохранения
    seen_at: float = 0.0
    novel: bool = False  # из списка «Слова новеллы»: в Lexo ждёт на паузе, пример написала модель
    simple: str = ""  # простой английский синоним («argument against»)

    @property
    def word(self) -> str:
        return self.lemma or self.selection


@dataclass(frozen=True, slots=True)
class Met:
    """Слово или выражение, встреченное в реплике в учёбе: что с ним было. Из этого собирается
    «Минута после игры» (recap.py)."""

    exe: str
    session_id: str
    key: str
    word: str  # как стояло в реплике
    meaning: str
    kind: str  # new | test | saved (study.Hint.kind)
    result: str  # shown: значение было видно | recalled: вспомнил сам | forgot: открыл «?» | peeked: подглядел перевод
    sentence: str = ""
    translation: str = ""
    at: float = 0.0


@dataclass(slots=True)
class StudyWord:
    """Трудное слово в учёбе (study.py)."""

    key: str  # словарная форма
    state: str = "new"  # new: значение видно | test: под «?» | known: знаешь | skip: не учим (имя, мусор OCR)
    seen: int = 0  # сколько раз значение было видно
    passes: int = 0  # сколько раз «?» не открывал
    meaning: str = ""  # последнее значение от модели: для реплик из кеша
    updated_at: float = 0.0
    fails: int = 0  # сколько раз открывал «?»: со второго раза слово уходит в карточки


def fold(s: str | None) -> str:
    """Для поиска: без регистра (и для кириллицы, LIKE в SQLite умеет только латиницу) и ё = е."""
    return (s or "").casefold().replace("ё", "е")


_WORD_RE = re.compile(r"[A-Za-z]+(?:'[A-Za-z]+)?")


def english_words(s: str | None) -> int:
    """Сколько английских слов в реплике: для «прочитано слов»."""
    return len(_WORD_RE.findall(s or ""))


def _like(query: str) -> str:
    q = fold(query).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{q}%"


_MATCH = "(lx_fold(source) LIKE ? ESCAPE '\\' OR lx_fold(translation) LIKE ? ESCAPE '\\' OR lx_fold(speaker) LIKE ? ESCAPE '\\')"


def _rect_to(r: Rect | None) -> str | None:
    return json.dumps(r.to_dict()) if r else None


def _rect_from(s: str | None) -> Rect | None:
    return Rect.from_dict(json.loads(s)) if s else None


class Store:
    def __init__(self, path: Path | str) -> None:
        self._lock = threading.Lock()
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.create_function("lx_fold", 1, fold, deterministic=True)
        self._db.create_function("lx_words", 1, english_words, deterministic=True)
        self._db.executescript(_SCHEMA)
        line_cols = {r[1] for r in self._db.execute("PRAGMA table_info(lines)").fetchall()}
        if "ver" not in line_cols:  # 0.4–0.5: версия перевода, старые строки = 0
            self._db.execute("ALTER TABLE lines ADD COLUMN ver INTEGER NOT NULL DEFAULT 0")
        if "star" not in line_cols:  # до 0.6.2: избранного не было
            self._db.execute("ALTER TABLE lines ADD COLUMN star INTEGER NOT NULL DEFAULT 0")
        word_cols = {r[1] for r in self._db.execute("PRAGMA table_info(words)").fetchall()}
        if "seen" not in word_cols:  # до 0.6.13: сколько раз слово снова встречалось в играх
            self._db.execute("ALTER TABLE words ADD COLUMN seen INTEGER NOT NULL DEFAULT 0")
            self._db.execute("ALTER TABLE words ADD COLUMN seen_at REAL NOT NULL DEFAULT 0")
        if "novel" not in word_cols:  # до 0.6.53: слов из списков новелл не было
            self._db.execute("ALTER TABLE words ADD COLUMN novel INTEGER NOT NULL DEFAULT 0")
        if "simple" not in word_cols:  # до 0.6.61: без простого синонима
            self._db.execute("ALTER TABLE words ADD COLUMN simple TEXT NOT NULL DEFAULT ''")
        study_cols = {r[1] for r in self._db.execute("PRAGMA table_info(study_words)").fetchall()}
        if "fails" not in study_cols:  # до 0.6.66: не считали, сколько раз открыт «?»
            self._db.execute("ALTER TABLE study_words ADD COLUMN fails INTEGER NOT NULL DEFAULT 0")
        self._db.execute("CREATE INDEX IF NOT EXISTS words_exe_time ON words (exe, created_at)")
        vocab_cols = {r[1] for r in self._db.execute("PRAGMA table_info(vocab)").fetchall()}
        if "translation" not in vocab_cols:  # до 0.6.27: слова Lexo без перевода
            self._db.execute("ALTER TABLE vocab ADD COLUMN translation TEXT")
        study_cols = {r[1] for r in self._db.execute("PRAGMA table_info(study_days)").fetchall()}
        if "cards" not in study_cols:  # 0.6.33: забытые слова в карточки ещё не уходили
            self._db.execute("ALTER TABLE study_days ADD COLUMN cards INTEGER NOT NULL DEFAULT 0")
        cols = {r[1] for r in self._db.execute("PRAGMA table_info(games)").fetchall()}
        for col, ddl in (
            ("deck_mode", "TEXT NOT NULL DEFAULT 'game'"),
            ("deck_id", "INTEGER"),
            ("deck_title", "TEXT"),
            ("ocr_mode", "TEXT"),
            ("strip_json", "TEXT"),
            ("text_mode", "TEXT NOT NULL DEFAULT 'dialog'"),
            ("ui_scale", "REAL"),
        ):
            if col not in cols:  # база из 0.1–0.2
                self._db.execute(f"ALTER TABLE games ADD COLUMN {col} {ddl}")
        self._db.commit()

    _COLS = (
        "exe, title, region_json, name_region_json, capture, binarize, last_played_at, "
        "deck_mode, deck_id, deck_title, ocr_mode, strip_json, text_mode, ui_scale"
    )

    @staticmethod
    def _game(row) -> Game:  # type: ignore[no-untyped-def]
        return Game(
            row[0], row[1], _rect_from(row[2]), _rect_from(row[3]), row[4], bool(row[5]), row[6],
            row[7] or "game", row[8], row[9], row[10], _rect_from(row[11]), row[12] or "dialog",
            float(row[13]) if row[13] else None,
        )

    def get_game(self, exe: str) -> Game | None:
        with self._lock:
            row = self._db.execute(f"SELECT {self._COLS} FROM games WHERE exe = ?", (exe.lower(),)).fetchone()
        return None if row is None else self._game(row)

    def save_game(self, game: Game) -> Game:
        game = game.with_(exe=game.exe.lower())
        with self._lock:
            self._db.execute(
                f"INSERT INTO games ({self._COLS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(exe) DO UPDATE SET title=excluded.title, region_json=excluded.region_json, "
                "name_region_json=excluded.name_region_json, capture=excluded.capture, "
                "binarize=excluded.binarize, last_played_at=excluded.last_played_at, "
                "deck_mode=excluded.deck_mode, deck_id=excluded.deck_id, deck_title=excluded.deck_title, "
                "ocr_mode=excluded.ocr_mode, strip_json=excluded.strip_json, text_mode=excluded.text_mode, "
                "ui_scale=excluded.ui_scale",
                (
                    game.exe,
                    game.title,
                    _rect_to(game.region),
                    _rect_to(game.name_region),
                    game.capture,
                    int(game.binarize),
                    game.last_played_at,
                    game.deck_mode,
                    game.deck_id,
                    game.deck_title,
                    game.ocr_mode,
                    _rect_to(game.strip_pos),
                    game.text_mode if game.text_mode in ("dialog", "page") else "dialog",
                    game.ui_scale,
                ),
            )
            self._db.commit()
        return game

    def touch(self, exe: str) -> None:
        with self._lock:
            self._db.execute("UPDATE games SET last_played_at = ? WHERE exe = ?", (time.time(), exe.lower()))
            self._db.commit()

    def list_games(self) -> list[Game]:
        with self._lock:
            rows = self._db.execute("SELECT exe FROM games ORDER BY last_played_at DESC NULLS LAST").fetchall()
        return [g for (exe,) in rows if (g := self.get_game(exe)) is not None]

    def delete_game(self, exe: str) -> None:
        with self._lock:
            self._db.execute("DELETE FROM games WHERE exe = ?", (exe.lower(),))
            self._db.execute("DELETE FROM glossary WHERE exe = ?", (exe.lower(),))
            self._db.execute("DELETE FROM game_notes WHERE exe = ?", (exe.lower(),))
            self._db.commit()

    def known_exes(self) -> set[str]:
        with self._lock:
            return {r[0] for r in self._db.execute("SELECT exe FROM games").fetchall()}

    # ------------------------------------------------------------------ meta
    def get_meta(self, key: str) -> str | None:
        with self._lock:
            row = self._db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def set_meta(self, key: str, value: str | None) -> None:
        with self._lock:
            if value is None:
                self._db.execute("DELETE FROM meta WHERE key = ?", (key,))
            else:
                self._db.execute(
                    "INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (key, value),
                )
            self._db.commit()

    # ------------------------------------------------------------------ outbox
    def outbox_add(self, kind: str, payload: dict) -> int:
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO outbox (kind, payload, created_at) VALUES (?, ?, ?)",
                (kind, json.dumps(payload, ensure_ascii=False), time.time()),
            )
            self._db.commit()
            return int(cur.lastrowid or 0)

    def outbox_due(self, now: float, limit: int = 20) -> list[Task]:
        with self._lock:
            rows = self._db.execute(
                "SELECT id, kind, payload, attempts FROM outbox WHERE status = 'pending' AND next_at <= ? "
                "ORDER BY id LIMIT ?",
                (now, limit),
            ).fetchall()
        return [Task(r[0], r[1], json.loads(r[2]), r[3]) for r in rows]

    def outbox_next_at(self) -> float | None:
        with self._lock:
            row = self._db.execute("SELECT MIN(next_at) FROM outbox WHERE status = 'pending'").fetchone()
        return row[0] if row and row[0] is not None else None

    def outbox_due_now(self) -> None:
        """Связь вернулась: всё, что ждёт повтора, можно слать сразу."""
        with self._lock:
            self._db.execute("UPDATE outbox SET next_at = 0 WHERE status = 'pending'")
            self._db.commit()

    def outbox_done(self, task_id: int) -> None:
        with self._lock:
            self._db.execute("DELETE FROM outbox WHERE id = ?", (task_id,))
            self._db.commit()

    def outbox_retry_later(self, task_id: int, next_at: float, error: str) -> None:
        with self._lock:
            self._db.execute(
                "UPDATE outbox SET attempts = attempts + 1, next_at = ?, error = ? WHERE id = ?",
                (next_at, error[:300], task_id),
            )
            self._db.commit()

    def outbox_fail(self, task_id: int, error: str) -> None:
        with self._lock:
            self._db.execute(
                "UPDATE outbox SET status = 'failed', attempts = attempts + 1, error = ? WHERE id = ?",
                (error[:300], task_id),
            )
            self._db.commit()

    def outbox_counts(self) -> tuple[int, int]:
        """(ждут отправки, не отправились совсем)."""
        with self._lock:
            rows = dict(self._db.execute("SELECT status, COUNT(*) FROM outbox GROUP BY status").fetchall())
        return int(rows.get("pending", 0)), int(rows.get("failed", 0))

    def outbox_failed(self) -> list[Task]:
        with self._lock:
            rows = self._db.execute(
                "SELECT id, kind, payload, attempts, status, error FROM outbox WHERE status = 'failed' ORDER BY id"
            ).fetchall()
        return [Task(r[0], r[1], json.loads(r[2]), r[3], r[4], r[5]) for r in rows]

    def outbox_retry_failed(self) -> None:
        with self._lock:
            self._db.execute("UPDATE outbox SET status = 'pending', next_at = 0 WHERE status = 'failed'")
            self._db.commit()

    def outbox_drop_failed(self) -> None:
        with self._lock:
            self._db.execute("DELETE FROM outbox WHERE status = 'failed'")
            self._db.commit()

    # ------------------------------------------------------------------ vocab
    def vocab_load(self) -> set[str]:
        with self._lock:
            return {r[0] for r in self._db.execute("SELECT word FROM vocab").fetchall()}

    def vocab_add(self, words: list[str] | set[str], translations: dict[str, str] | None = None) -> None:
        tr = translations or {}
        with self._lock:
            self._db.executemany("INSERT OR IGNORE INTO vocab (word) VALUES (?)", [(w,) for w in words])
            self._db.executemany(
                "UPDATE vocab SET translation = ? WHERE word = ?", [(t, w) for w, t in tr.items() if t and w in words]
            )
            self._db.commit()

    def vocab_replace(self, words: list[str] | set[str], translations: dict[str, str] | None = None) -> None:
        tr = translations or {}
        with self._lock:
            self._db.execute("DELETE FROM vocab")
            self._db.executemany(
                "INSERT OR IGNORE INTO vocab (word, translation) VALUES (?, ?)", [(w, tr.get(w) or None) for w in words]
            )
            self._db.commit()

    def vocab_translations(self) -> dict[str, str]:
        """Слова Lexo с переводом: для подсказки под переводом реплики."""
        with self._lock:
            rows = self._db.execute("SELECT word, translation FROM vocab WHERE translation IS NOT NULL AND translation != ''")
            return {r[0]: r[1] for r in rows.fetchall()}

    # ------------------------------------------------------------------ lines: кеш и история
    _LINE_COLS = "id, exe, norm, speaker, source, translation, lang, created_at, seen_at, hits, star"

    def line_find(self, exe: str, lang: str, norm: str, min_ver: int = 0) -> StoredLine | None:
        with self._lock:
            row = self._db.execute(
                f"SELECT {self._LINE_COLS} FROM lines WHERE exe = ? AND lang = ? AND norm = ? AND ver >= ? "
                "ORDER BY id DESC LIMIT 1",
                (exe.lower(), lang, norm, min_ver),
            ).fetchone()
        return StoredLine(*row) if row else None

    def line_recent(self, exe: str, lang: str, limit: int = 400, min_ver: int = 0) -> list[StoredLine]:
        with self._lock:
            rows = self._db.execute(
                f"SELECT {self._LINE_COLS} FROM lines WHERE exe = ? AND lang = ? AND ver >= ? "
                "ORDER BY seen_at DESC LIMIT ?",
                (exe.lower(), lang, min_ver, limit),
            ).fetchall()
        return [StoredLine(*r) for r in rows]

    def line_add(
        self, exe: str, lang: str, norm: str, speaker: str | None, source: str, translation: str, ver: int = 0
    ) -> int:
        now = time.time()
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO lines (exe, norm, speaker, source, translation, lang, created_at, seen_at, ver) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (exe.lower(), norm, speaker, source, translation, lang, now, now, ver),
            )
            self._db.commit()
            return int(cur.lastrowid or 0)

    def line_retranslated(self, exe: str, lang: str, norm: str, translation: str, ver: int, *, touch: bool = True) -> None:
        """«Перевести иначе»: новый перевод вместо всех прошлых этой реплики.

        touch=False (из истории): реплика остаётся в своей сессии, а не переезжает в сегодня."""
        with self._lock:
            if touch:
                self._db.execute(
                    "UPDATE lines SET translation = ?, ver = ?, seen_at = ? WHERE exe = ? AND lang = ? AND norm = ?",
                    (translation, ver, time.time(), exe.lower(), lang, norm),
                )
            else:
                self._db.execute(
                    "UPDATE lines SET translation = ?, ver = ? WHERE exe = ? AND lang = ? AND norm = ?",
                    (translation, ver, exe.lower(), lang, norm),
                )
            self._db.commit()

    def line_seen(self, line_id: int) -> None:
        with self._lock:
            self._db.execute("UPDATE lines SET seen_at = ?, hits = hits + 1 WHERE id = ?", (time.time(), line_id))
            self._db.commit()

    def lines_list(self, exe: str | None = None, query: str = "", limit: int = 100, offset: int = 0) -> list[StoredLine]:
        where, args = [], []
        if exe:
            where.append("exe = ?")
            args.append(exe.lower())
        if query:
            where.append(_MATCH)
            q = _like(query)
            args += [q, q, q]
        sql = f"SELECT {self._LINE_COLS} FROM lines"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY seen_at DESC LIMIT ? OFFSET ?"
        with self._lock:
            rows = self._db.execute(sql, (*args, limit, offset)).fetchall()
        return [StoredLine(*r) for r in rows]

    def lines_count(self, exe: str | None = None) -> int:
        with self._lock:
            if exe:
                row = self._db.execute("SELECT COUNT(*) FROM lines WHERE exe = ?", (exe.lower(),)).fetchone()
            else:
                row = self._db.execute("SELECT COUNT(*) FROM lines").fetchone()
        return int(row[0])

    def line_delete(self, line_id: int) -> None:
        with self._lock:
            self._db.execute("DELETE FROM lines WHERE id = ?", (line_id,))
            self._db.commit()

    def lines_clear(self, exe: str | None = None) -> None:
        with self._lock:
            if exe:
                self._db.execute("DELETE FROM lines WHERE exe = ?", (exe.lower(),))
            else:
                self._db.execute("DELETE FROM lines")
            self._db.commit()

    def line_star(self, line_id: int, on: bool) -> None:
        with self._lock:
            self._db.execute("UPDATE lines SET star = ? WHERE id = ?", (int(on), line_id))
            self._db.commit()

    # --- история по сессиям (timeline.py собирает сессии из этих событий)
    def history_events(self, exe: str | None = None) -> list[tuple[str, float, str]]:
        """[(exe, время, "line" | "word")]: когда видели реплику и когда сохранили слово.
        Слова из списка новеллы не событие игры: их отправляют пачкой до чтения, сессии из них не выходит."""
        line_sql = "SELECT exe, seen_at, 'line' FROM lines"
        word_sql = "SELECT LOWER(exe), created_at, 'word' FROM words WHERE exe IS NOT NULL AND exe != '' AND novel = 0"
        args: tuple = ()
        if exe:
            line_sql += " WHERE exe = ?"
            word_sql += " AND LOWER(exe) = ?"
            args = (exe.lower(), exe.lower())
        with self._lock:
            rows = self._db.execute(f"{line_sql} UNION ALL {word_sql}", args).fetchall()
        return [(r[0], float(r[1]), r[2]) for r in rows]

    def lines_matching(self, exe: str | None, query: str = "", starred: bool = False) -> list[tuple[str, float]]:
        """[(exe, когда видели)] реплик под поиск или избранное: по ним видно, в каких сессиях искать."""
        where, args = self._line_filter(exe, query, starred)
        sql = "SELECT exe, seen_at FROM lines"
        if where:
            sql += " WHERE " + " AND ".join(where)
        with self._lock:
            rows = self._db.execute(sql, args).fetchall()
        return [(r[0], float(r[1])) for r in rows]

    @staticmethod
    def _line_filter(exe: str | None, query: str, starred: bool) -> tuple[list[str], list]:
        where: list[str] = []
        args: list = []
        if exe:
            where.append("exe = ?")
            args.append(exe.lower())
        if query:
            where.append(_MATCH)
            q = _like(query)
            args += [q, q, q]
        if starred:
            where.append("star = 1")
        return where, args

    def lines_range(
        self,
        exe: str,
        start: float,
        end: float,
        *,
        query: str = "",
        starred: bool = False,
        limit: int = 40,
    ) -> tuple[list[StoredLine], int]:
        """Реплики сессии: последние limit по времени (от старых к новым) и сколько всего."""
        where, args = self._line_filter(exe, query, starred)
        where += ["seen_at >= ?", "seen_at <= ?"]
        args += [start, end]
        cond = " AND ".join(where)
        with self._lock:
            total = self._db.execute(f"SELECT COUNT(*) FROM lines WHERE {cond}", args).fetchone()[0]
            rows = self._db.execute(
                f"SELECT {self._LINE_COLS} FROM lines WHERE {cond} ORDER BY seen_at DESC, id DESC LIMIT ?",
                (*args, limit),
            ).fetchall()
        return [StoredLine(*r) for r in reversed(rows)], int(total)

    def words_range(self, exe: str, start: float, end: float) -> list[SavedWord]:
        with self._lock:
            rows = self._db.execute(
                f"SELECT {self._WORD_COLS} FROM words WHERE LOWER(exe) = ? AND created_at >= ? AND created_at <= ? "
                "AND novel = 0 ORDER BY created_at",
                (exe.lower(), start, end),
            ).fetchall()
        return [self._word(r) for r in rows]

    def line_times(self) -> list[float]:
        """Когда реплики переводились впервые: для «когда ты играешь»."""
        with self._lock:
            rows = self._db.execute("SELECT created_at FROM lines").fetchall()
        return [float(r[0]) for r in rows]

    def words_read(self, exe: str | None = None) -> int:
        """Сколько английских слов в переведённых репликах (каждая реплика один раз)."""
        with self._lock:
            if exe:
                row = self._db.execute("SELECT COALESCE(SUM(lx_words(source)), 0) FROM lines WHERE exe = ?", (exe.lower(),)).fetchone()
            else:
                row = self._db.execute("SELECT COALESCE(SUM(lx_words(source)), 0) FROM lines").fetchone()
        return int(row[0])

    def speaker_counts(self, exe: str, limit: int = 3) -> list[tuple[str, int]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT speaker, COUNT(*) AS n FROM lines WHERE exe = ? AND speaker IS NOT NULL AND speaker != '' "
                "GROUP BY speaker ORDER BY n DESC LIMIT ?",
                (exe.lower(), limit),
            ).fetchall()
        return [(r[0], int(r[1])) for r in rows]

    def line_speakers(self, exe: str, limit: int = 30) -> list[str]:
        """Имена говорящих, которые встречались в игре: подсказка для глоссария."""
        with self._lock:
            rows = self._db.execute(
                "SELECT speaker, COUNT(*) AS n FROM lines WHERE exe = ? AND speaker IS NOT NULL AND speaker != '' "
                "GROUP BY speaker ORDER BY n DESC LIMIT ?",
                (exe.lower(), limit),
            ).fetchall()
        return [r[0] for r in rows]

    # ------------------------------------------------------------------ words: сохранённые слова
    _WORD_COLS = (
        "id, exe, game, selection, lemma, translation, ipa, pos, sentence, sentence_translation, created_at, lexo, "
        "seen, seen_at, novel, simple"
    )

    @staticmethod
    def _word(r: tuple) -> SavedWord:
        return SavedWord(
            *r[1:11], lexo=bool(r[11]), id=r[0], seen=int(r[12] or 0), seen_at=float(r[13] or 0), novel=bool(r[14]),
            simple=r[15] or "",
        )

    def word_add(self, w: SavedWord) -> int:
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO words (exe, game, selection, lemma, translation, ipa, pos, sentence, "
                "sentence_translation, created_at, lexo, novel, simple) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    w.exe,
                    w.game,
                    w.selection,
                    w.lemma,
                    w.translation,
                    w.ipa,
                    w.pos,
                    w.sentence,
                    w.sentence_translation,
                    w.created_at or time.time(),
                    int(w.lexo),
                    int(w.novel),
                    w.simple or "",
                ),
            )
            self._db.commit()
            return int(cur.lastrowid or 0)

    def words_list(self, *, only_local: bool = False, limit: int = 20_000) -> list[SavedWord]:
        sql = f"SELECT {self._WORD_COLS} FROM words"
        if only_local:
            sql += " WHERE lexo = 0"
        sql += " ORDER BY id DESC LIMIT ?"
        with self._lock:
            rows = self._db.execute(sql, (limit,)).fetchall()
        return [self._word(r) for r in rows]

    def word_set_example(self, word_id: int, sentence: str | None, sentence_translation: str | None) -> None:
        with self._lock:
            self._db.execute(
                "UPDATE words SET sentence = ?, sentence_translation = ? WHERE id = ?",
                (sentence, sentence_translation, word_id),
            )
            self._db.commit()

    def lines_stamp(self) -> tuple:
        """Поменялось ли что-то в истории реплик: новые, удалённые, звёздочки, переводы заново."""
        with self._lock:
            row = self._db.execute(
                "SELECT COUNT(*), COALESCE(MAX(id), 0), COALESCE(MAX(seen_at), 0), COALESCE(SUM(star), 0), "
                "COALESCE(SUM(LENGTH(translation)), 0) FROM lines"
            ).fetchone()
        return tuple(row)

    def words_stamp(self) -> tuple[int, int]:
        """(сколько слов, последний id): поменялось ли что-то в словах с прошлого раза."""
        with self._lock:
            n, last = self._db.execute("SELECT COUNT(*), COALESCE(MAX(id), 0) FROM words").fetchone()
        return int(n), int(last)

    def words_seen(self, ids: list[int], when: float) -> None:
        """Слово снова встретилось в реплике."""
        if not ids:
            return
        with self._lock:
            self._db.executemany("UPDATE words SET seen = seen + 1, seen_at = ? WHERE id = ?", [(when, i) for i in ids])
            self._db.commit()

    def line_texts(self, exe: str, limit: int = 20000) -> list[str]:
        """Последние реплики игры как прочитаны: по ним видно, какие слова в этой игре имена."""
        with self._lock:
            rows = self._db.execute(
                "SELECT source FROM lines WHERE exe = ? ORDER BY id DESC LIMIT ?", (exe.lower(), limit)
            ).fetchall()
        return [r[0] for r in rows]

    def words_novel(self, exe: str) -> list[SavedWord]:
        """Слова этой игры из списка «Слова новеллы», все, от новых к старым."""
        with self._lock:
            rows = self._db.execute(
                f"SELECT {self._WORD_COLS} FROM words WHERE novel = 1 AND LOWER(exe) = ? ORDER BY id DESC",
                (exe.lower(),),
            ).fetchall()
        return [self._word(r) for r in rows]

    def words_mark_lexo(self, ids: list[int]) -> None:
        with self._lock:
            self._db.executemany("UPDATE words SET lexo = 1 WHERE id = ?", [(i,) for i in ids])
            self._db.commit()

    def word_delete(self, word_id: int) -> None:
        with self._lock:
            self._db.execute("DELETE FROM words WHERE id = ?", (word_id,))
            self._db.commit()

    def words_pos(self) -> list[tuple[str, bool, int]]:
        """[(часть речи как её назвала модель, несколько слов ли это, сколько)]."""
        with self._lock:
            rows = self._db.execute(
                "SELECT LOWER(COALESCE(pos, '')), INSTR(TRIM(COALESCE(lemma, selection)), ' ') > 0, COUNT(*) "
                "FROM words GROUP BY 1, 2"
            ).fetchall()
        return [(r[0], bool(r[1]), int(r[2])) for r in rows]

    def words_count(self) -> tuple[int, int]:
        """(всего, ещё не в Lexo)."""
        with self._lock:
            total, local = self._db.execute("SELECT COUNT(*), COALESCE(SUM(lexo = 0), 0) FROM words").fetchone()
        return int(total), int(local)

    # ------------------------------------------------------------------ glossary
    # ------------------------------------------------------------------ разборы и значения слов
    def explain_get(self, exe: str, lang: str, norm: str) -> str | None:
        with self._lock:
            row = self._db.execute(
                "SELECT data FROM explains WHERE exe = ? AND lang = ? AND norm = ?", (exe.lower(), lang, norm)
            ).fetchone()
        return row[0] if row else None

    def explain_put(self, exe: str, lang: str, norm: str, data: str) -> None:
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO explains (exe, lang, norm, data, created_at) VALUES (?, ?, ?, ?, ?)",
                (exe.lower(), lang, norm, data, time.time()),
            )
            self._db.commit()

    def explain_delete(self, exe: str, lang: str, norm: str) -> None:
        with self._lock:
            self._db.execute("DELETE FROM explains WHERE exe = ? AND lang = ? AND norm = ?", (exe.lower(), lang, norm))
            self._db.commit()

    def explained(self, exe: str, lang: str, norms: list[str]) -> set[str]:
        """Какие из реплик уже разобраны: для значка в истории."""
        if not norms:
            return set()
        marks = ",".join("?" * len(norms))
        with self._lock:
            rows = self._db.execute(
                f"SELECT norm FROM explains WHERE exe = ? AND lang = ? AND norm IN ({marks})", (exe.lower(), lang, *norms)
            ).fetchall()
        return {r[0] for r in rows}

    def lookup_get(self, key: str) -> str | None:
        with self._lock:
            row = self._db.execute("SELECT data FROM lookups WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def lookup_put(self, key: str, data: str, keep: int = 5000) -> None:
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO lookups (key, data, created_at) VALUES (?, ?, ?)", (key, data, time.time())
            )
            # старые значения не копим бесконечно
            self._db.execute(
                "DELETE FROM lookups WHERE key IN (SELECT key FROM lookups ORDER BY created_at DESC LIMIT -1 OFFSET ?)",
                (keep,),
            )
            self._db.commit()

    def speaker_share(self, exe: str, last: int = 40) -> tuple[int, int]:
        """(сколько из последних реплик игры с именем говорящего, сколько всего): для подсказки про рамку имени."""
        with self._lock:
            rows = self._db.execute(
                "SELECT speaker FROM lines WHERE exe = ? ORDER BY created_at DESC LIMIT ?", (exe.lower(), last)
            ).fetchall()
        return sum(1 for r in rows if r[0]), len(rows)

    def glossary(self, exe: str) -> dict[str, str]:
        with self._lock:
            rows = self._db.execute(
                "SELECT term, translation FROM glossary WHERE exe = ? ORDER BY term COLLATE NOCASE", (exe.lower(),)
            ).fetchall()
        return {r[0]: r[1] for r in rows}

    def glossary_set(self, exe: str, term: str, translation: str) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO glossary (exe, term, translation) VALUES (?, ?, ?) "
                "ON CONFLICT(exe, term) DO UPDATE SET translation = excluded.translation",
                (exe.lower(), term, translation),
            )
            self._db.commit()

    def glossary_delete(self, exe: str, term: str) -> None:
        with self._lock:
            self._db.execute("DELETE FROM glossary WHERE exe = ? AND term = ?", (exe.lower(), term))
            self._db.commit()

    # ------------------------------------------------------------------ справка по игре
    def game_notes(self, exe: str, lang: str) -> GameNotes | None:
        with self._lock:
            row = self._db.execute(
                "SELECT text, status, edited, created_at FROM game_notes WHERE exe = ? AND lang = ?", (exe.lower(), lang)
            ).fetchone()
        return GameNotes(row[0], row[1], bool(row[2]), row[3]) if row else None

    def game_notes_set(self, exe: str, lang: str, text: str, status: str = "ready", *, edited: bool = False) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO game_notes (exe, lang, text, status, edited, created_at) VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(exe, lang) DO UPDATE SET text = excluded.text, status = excluded.status, "
                "edited = excluded.edited, created_at = excluded.created_at",
                (exe.lower(), lang, text, status, int(edited), time.time()),
            )
            self._db.commit()

    def game_notes_delete(self, exe: str, lang: str) -> None:
        with self._lock:
            self._db.execute("DELETE FROM game_notes WHERE exe = ? AND lang = ?", (exe.lower(), lang))
            self._db.commit()

    def recent_lines(self, exe: str, limit: int = 40) -> list[tuple[str | None, str]]:
        """Последние реплики (говорящий, оригинал), от старых к новым: по ним модель узнаёт игру."""
        with self._lock:
            rows = self._db.execute(
                "SELECT speaker, source FROM lines WHERE exe = ? ORDER BY id DESC LIMIT ?", (exe.lower(), limit)
            ).fetchall()
        return [(r[0], r[1]) for r in reversed(rows)]

    # ------------------------------------------------------------------ stats
    def stats_add(self, day: str, exe: str, *, lines: int = 0, words: int = 0, seconds: int = 0) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO stats (day, exe, lines, words, seconds) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(day, exe) DO UPDATE SET lines = lines + excluded.lines, "
                "words = words + excluded.words, seconds = seconds + excluded.seconds",
                (day, exe.lower(), lines, words, seconds),
            )
            self._db.commit()

    def stats_days(self, since: str) -> dict[str, tuple[int, int, int]]:
        """{день: (реплик, слов, секунд)} начиная с since, по всем играм."""
        with self._lock:
            rows = self._db.execute(
                "SELECT day, SUM(lines), SUM(words), SUM(seconds) FROM stats WHERE day >= ? GROUP BY day", (since,)
            ).fetchall()
        return {r[0]: (int(r[1]), int(r[2]), int(r[3])) for r in rows}

    def stats_active_days(self, limit: int = 400) -> list[str]:
        """Дни, когда что-то читал или сохранял, от новых к старым."""
        with self._lock:
            rows = self._db.execute(
                "SELECT day FROM stats GROUP BY day HAVING SUM(lines) + SUM(words) > 0 ORDER BY day DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [r[0] for r in rows]

    def stats_by_game(self, since: str) -> list[tuple[str, int, int, int]]:
        """[(exe, реплик, слов, секунд)] с since, больше всего реплик сверху."""
        with self._lock:
            rows = self._db.execute(
                "SELECT exe, SUM(lines), SUM(words), SUM(seconds) FROM stats WHERE day >= ? GROUP BY exe "
                "ORDER BY SUM(lines) DESC, SUM(seconds) DESC",
                (since,),
            ).fetchall()
        return [(r[0], int(r[1]), int(r[2]), int(r[3])) for r in rows]

    def stats_best_day(self, metric: str) -> tuple[str, int] | None:
        """Лучший день по реплик/слов/секунд: (день, сколько) или None."""
        col = {"lines": "SUM(lines)", "words": "SUM(words)", "seconds": "SUM(seconds)"}[metric]
        with self._lock:
            row = self._db.execute(
                f"SELECT day, {col} AS v FROM stats GROUP BY day HAVING v > 0 ORDER BY v DESC, day DESC LIMIT 1"
            ).fetchone()
        return (row[0], int(row[1])) if row else None

    def stats_totals(self) -> tuple[int, int, int]:
        with self._lock:
            row = self._db.execute("SELECT COALESCE(SUM(lines),0), COALESCE(SUM(words),0), COALESCE(SUM(seconds),0) FROM stats").fetchone()
        return int(row[0]), int(row[1]), int(row[2])

    # ------------------------------------------------------------------ учёба
    def study_words(self) -> list[StudyWord]:
        with self._lock:
            rows = self._db.execute("SELECT key, state, seen, passes, meaning, updated_at, fails FROM study_words").fetchall()
        return [StudyWord(r[0], r[1], int(r[2]), int(r[3]), r[4] or "", float(r[5]), int(r[6])) for r in rows]

    _MET_COLS = "exe, session_id, key, word, meaning, kind, result, sentence, translation, at"

    def met_add(self, rows: list[Met]) -> None:
        if not rows:
            return
        with self._lock:
            self._db.executemany(
                f"INSERT INTO encounters ({self._MET_COLS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [(r.exe.lower(), r.session_id, r.key, r.word, r.meaning, r.kind, r.result, r.sentence, r.translation,
                  r.at or time.time()) for r in rows],
            )  # fmt: skip
            self._db.commit()

    def met_session(self, session_id: str) -> list[Met]:
        """Встречи одной сессии игры, по порядку."""
        with self._lock:
            rows = self._db.execute(
                f"SELECT {self._MET_COLS} FROM encounters WHERE session_id = ? ORDER BY at, id", (session_id,)
            ).fetchall()
        return [Met(*r) for r in rows]

    def met_prune(self, before: float) -> None:
        """Старые встречи не нужны: «Минута после игры» бывает только сразу после сессии."""
        with self._lock:
            self._db.execute("DELETE FROM encounters WHERE at < ?", (before,))
            self._db.commit()

    def study_put(self, words: list[StudyWord]) -> None:
        if not words:
            return
        with self._lock:
            self._db.executemany(
                "INSERT INTO study_words (key, state, seen, passes, meaning, updated_at, fails) VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET state = excluded.state, seen = excluded.seen, passes = excluded.passes, "
                "meaning = excluded.meaning, updated_at = excluded.updated_at, fails = excluded.fails",
                [(w.key, w.state, w.seen, w.passes, w.meaning, w.updated_at, w.fails) for w in words],
            )
            self._db.commit()

    def study_day_add(self, day: str, *, lines: int = 0, peeks: int = 0, learned: int = 0, cards: int = 0) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO study_days (day, lines, peeks, learned, cards) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(day) DO UPDATE SET lines = lines + excluded.lines, peeks = peeks + excluded.peeks, "
                "learned = learned + excluded.learned, cards = cards + excluded.cards",
                (day, lines, peeks, learned, cards),
            )
            self._db.commit()

    def study_days(self, since: str) -> dict[str, tuple[int, int, int, int]]:
        """{день: (реплик по-английски, подглядываний, слов запомнилось, ушло в карточки)} начиная с since."""
        with self._lock:
            rows = self._db.execute(
                "SELECT day, lines, peeks, learned, cards FROM study_days WHERE day >= ?", (since,)
            ).fetchall()
        return {r[0]: (int(r[1]), int(r[2]), int(r[3]), int(r[4])) for r in rows}

    def study_hints_get(self, exe: str, lang: str, norm: str) -> list[tuple[str, str]] | None:
        """Подсказки модели к реплике (может быть, пустые: подсказывать нечего) или None, если не спрашивали."""
        with self._lock:
            row = self._db.execute(
                "SELECT data FROM study_hints WHERE exe = ? AND lang = ? AND norm = ?", (exe.lower(), lang, norm)
            ).fetchone()
        if row is None:
            return None
        try:
            return [(str(a), str(b)) for a, b in json.loads(row[0])]
        except (ValueError, TypeError):
            return None

    def study_hints_set(self, exe: str, lang: str, norm: str, hints: list[tuple[str, str]]) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO study_hints (exe, lang, norm, data, created_at) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(exe, lang, norm) DO UPDATE SET data = excluded.data, created_at = excluded.created_at",
                (exe.lower(), lang, norm, json.dumps([list(h) for h in hints], ensure_ascii=False), time.time()),
            )
            self._db.commit()

    def study_known(self) -> int:
        with self._lock:
            row = self._db.execute("SELECT COUNT(*) FROM study_words WHERE state = 'known'").fetchone()
        return int(row[0])

    def close(self) -> None:
        with self._lock:
            self._db.close()
