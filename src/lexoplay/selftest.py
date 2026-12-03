"""Самопроверка на настоящей Windows (её запускает CI после сборки exe).

Проверяет то, что нельзя проверить юнит-тестами на Linux: winrt OCR на картинке с текстом,
захват окна через PrintWindow и экрана, отрисовку оверлея, регистрацию хоткея, HTTPS до
сервера Lexo из собранного exe и весь путь слова (F3 → значение → «+ в Lexo» → outbox)
на настоящем App с поддельным сервером.
Статусы: ok, fail (роняет сборку), warn (CI-машина без нужного, например без OCR-пакета), skip.
Рядом с отчётом кладёт картинки, чтобы было видно, как выглядит строка перевода.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import time
import traceback
from collections.abc import Callable
from pathlib import Path

RESULTS: list[dict[str, object]] = []
_TRACE: dict[str, object] = {}  # куда писать ход проверки: если процесс упадёт, видно, на чём


def _check(name: str, fn: Callable[[], tuple[str, object]]) -> None:
    progress = _TRACE.get("progress")
    if isinstance(progress, Path):
        with progress.open("a", encoding="utf-8") as f:
            f.write(f"start {name}\n")
    t0 = time.perf_counter()
    try:
        status, detail = fn()
    except Exception as exc:
        status, detail = "fail", f"{type(exc).__name__}: {exc}\n{traceback.format_exc()}"
    RESULTS.append({"check": name, "status": status, "detail": detail, "seconds": round(time.perf_counter() - t0, 3)})
    report = _TRACE.get("report")
    if isinstance(report, Path):  # отчёт после каждой проверки: упади процесс, готовое останется
        report.write_text(json.dumps({"partial": True, "results": RESULTS}, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


def _core() -> tuple[str, object]:
    from PIL import Image

    from lexoplay.dedupe import LineMemory
    from lexoplay.geometry import Rect
    from lexoplay.ocr_model import Line, OcrResult, Word
    from lexoplay.pipeline import Pipeline, Target
    from lexoplay.translate import TranslateResult

    class Ocr:
        async def recognize(self, prepared):  # type: ignore[no-untyped-def]
            return OcrResult((Line((Word("Hello", Rect(0, 0, 0.1, 0.1)), Word("there.", Rect(0.1, 0, 0.1, 0.1)))),))

    class Tr:
        async def translate(self, req):  # type: ignore[no-untyped-def]
            return TranslateResult(req.text, "Привет.")

    async def direct(fn):  # type: ignore[no-untyped-def]
        return fn()

    async def nosleep(_):  # type: ignore[no-untyped-def]
        return None

    p = Pipeline(Ocr(), Tr(), LineMemory(), sleep=nosleep, run_sync=direct)
    out = asyncio.run(p.run(lambda: Image.new("RGB", (800, 600), "white"), Target("t", Rect(0, 0.7, 1, 0.3))))
    return ("ok" if out.kind == "translated" else "fail"), out.kind


def _test_frame():  # type: ignore[no-untyped-def]
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (800, 600), (30, 36, 51))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((40, 450, 760, 580), 10, fill=(250, 248, 242))
    font_path = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / "arial.ttf"
    font = ImageFont.truetype(str(font_path), 22) if font_path.exists() else ImageFont.load_default()
    d.text((64, 470), "Mira", fill=(83, 74, 183), font=font)
    d.text((64, 505), "I was reluctant to come here tonight, you know.", fill=(40, 40, 40), font=font)
    d.text((64, 538), "This place feels eerie after dark.", fill=(40, 40, 40), font=font)
    return img


def _ocr(out_dir: Path) -> Callable[[], tuple[str, object]]:
    def run() -> tuple[str, object]:
        from lexoplay.bg import BackgroundLoop
        from lexoplay.geometry import Rect
        from lexoplay.preprocess import prepare
        from lexoplay.textproc import to_utterance
        from lexoplay.win.ocr import OcrUnavailable, WinOcr, available_languages

        bg = BackgroundLoop("selftest-ocr")
        ocr = WinOcr("en-US")

        async def go():  # type: ignore[no-untyped-def]
            langs = available_languages()
            try:
                ocr.check()
            except OcrUnavailable as exc:
                return None, langs, str(exc)
            frame = _test_frame()
            frame.save(out_dir / "ocr-frame.png")
            region = Rect(0.05, 0.75, 0.9, 0.22)
            prepared = prepare(frame, region)
            prepared.image.save(out_dir / "ocr-prepared.png")
            res = await ocr.recognize(prepared)
            return res, langs, None

        try:
            res, langs, err = bg.run(go(), timeout=60)
        finally:
            bg.stop()
        if res is None:
            return "warn", {"languages": langs, "error": err}
        utt = to_utterance(res)
        text = utt.text.lower()
        words = res.words
        inside = all(0.0 <= w.rect.x <= 1 and 0.7 <= w.rect.y <= 1 for w in words)
        ok = "reluctant" in text and "eerie" in text and utt.speaker == "Mira" and inside
        return ("ok" if ok else "fail"), {
            "languages": langs,
            "speaker": utt.speaker,
            "text": utt.text,
            "words": len(words),
            "first_word_rect": words[0].rect.to_dict() if words else None,
        }

    return run


def pixel_frame(lines: list[str], seed: int = 3):  # type: ignore[no-untyped-def]
    """Кадр «как Hotline Miami»: пиксельные цветные буквы с обводкой на тёмном фоне, чуть пляшут."""
    import random

    from PIL import Image, ImageDraw, ImageFont

    rnd = random.Random(seed)
    font_path = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / "arial.ttf"
    font = ImageFont.truetype(str(font_path), 11) if font_path.exists() else ImageFont.load_default()
    small = Image.new("RGB", (300, 40), (18, 6, 34))
    d = ImageDraw.Draw(small)
    d.fontmode = "1"  # без сглаживания: настоящий пиксельный шрифт
    colors = [(255, 60, 170), (60, 200, 255), (255, 220, 60), (120, 90, 255), (255, 90, 60)]
    y = 4
    for line in lines:
        x = 6
        for i, ch in enumerate(line):
            dy = rnd.choice((-1, 0, 0, 1))
            for ox, oy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                d.text((x + ox, y + dy + oy), ch, fill=(0, 0, 0), font=font)
            d.text((x, y + dy), ch, fill=colors[(i // 3) % len(colors)], font=font)
            x += d.textlength(ch, font=font) + 1
        y += 17
    frame = Image.new("RGB", (1280, 720), (40, 10, 60))
    frame.paste(small.resize((1200, 160), Image.Resampling.NEAREST), (40, 520))
    return frame


def vn_color_frame():  # type: ignore[no-untyped-def]
    """Кадр «как Danganronpa»: голубой текст с тёмной обводкой, ключевые слова жёлто-оранжевые
    с оранжевой обводкой, без подложки, поверх пёстрой сцены."""
    import random

    from PIL import Image, ImageDraw, ImageFilter, ImageFont

    rnd = random.Random(7)
    candidates = [
        Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / "arialbd.ttf",
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    ]
    bold = next((p for p in candidates if p.exists()), None)
    font = ImageFont.truetype(str(bold), 46) if bold else ImageFont.load_default()
    name_font = ImageFont.truetype(str(bold), 36) if bold else font
    bg = Image.new("RGB", (1280, 720), (90, 60, 70))
    d = ImageDraw.Draw(bg)
    for _ in range(140):  # пёстрая сцена: красные флаги, светлые пятна, силуэты
        x, y = rnd.randint(-100, 1280), rnd.randint(-100, 720)
        w, h = rnd.randint(30, 260), rnd.randint(30, 260)
        color = rnd.choice([(200, 40, 50), (230, 210, 215), (40, 35, 40), (150, 120, 130), (240, 240, 235), (90, 80, 85)])
        d.ellipse((x, y, x + w, y + h), fill=color)
    bg = bg.filter(ImageFilter.GaussianBlur(3))
    d = ImageDraw.Draw(bg)

    def blue(xy, text, f=font):  # type: ignore[no-untyped-def]
        d.text(xy, text, font=f, fill=(170, 222, 236), stroke_width=4, stroke_fill=(25, 30, 45))
        return xy[0] + d.textlength(text, font=f)

    def yellow(xy, text):  # type: ignore[no-untyped-def]
        d.text(xy, text, font=font, fill=(235, 110, 20), stroke_width=4, stroke_fill=(190, 60, 10))
        mask = Image.new("L", bg.size, 0)
        ImageDraw.Draw(mask).text(xy, text, font=font, fill=255)
        grad = Image.new("RGB", bg.size)
        gd = ImageDraw.Draw(grad)
        top, height = xy[1], 56
        for yy in range(bg.size[1]):
            t = max(0.0, min(1.0, (yy - top) / height))
            gd.line([(0, yy), (bg.size[0], yy)], fill=(255, round(236 - 90 * t), round(80 - 70 * t)))
        bg.paste(grad, (0, 0), mask)
        return xy[0] + d.textlength(text, font=font)

    d.text((70, 455), "Makoto Naegi", font=name_font, fill=(245, 245, 245), stroke_width=4, stroke_fill=(30, 30, 35))
    x = blue((120, 520), 'Oh, and they mentioned the "')
    yellow((x, 520), "Ultimate Biker Gang")
    x = yellow((120, 590), "Leader")
    blue((x, 590), '" too.')
    return bg


def _ocr_auto(out_dir: Path) -> Callable[[], tuple[str, object]]:
    """Автовыбор распознавания на настоящем Windows OCR: обычная новелла и пиксельный шрифт."""

    def run() -> tuple[str, object]:
        from lexoplay.bg import BackgroundLoop
        from lexoplay.dedupe import LineMemory
        from lexoplay.geometry import Rect
        from lexoplay.ocrscore import quality
        from lexoplay.pipeline import Pipeline, Target
        from lexoplay.preprocess import MODES, prepare
        from lexoplay.translate import TranslateResult
        from lexoplay.win.ocr import OcrUnavailable, WinOcr

        class Tr:
            async def translate(self, req):  # type: ignore[no-untyped-def]
                return TranslateResult(req.text, "-")

        bg = BackgroundLoop("selftest-ocr-auto")
        ocr = WinOcr("en-US")
        cases = {
            "novel": (_test_frame(), Rect(0.05, 0.75, 0.9, 0.22)),
            "pixel": (
                pixel_frame(["YOU'RE NOT LEAVING THIS ROOM ALIVE.", "Who are you people anyway?"]),
                Rect(40 / 1280, 520 / 720, 1200 / 1280, 160 / 720),
            ),
            "vn_color": (vn_color_frame(), Rect(40 / 1280, 440 / 720, 1220 / 1280, 230 / 720)),
        }
        # фото настоящих реплик из игр (есть в репозитории, в exe их нет)
        from PIL import Image as _Image

        samples = Path(__file__).resolve().parents[2] / "tests" / "data"
        for photo in sorted(samples.glob("photo_*.jpg")) if samples.is_dir() else []:
            cases[photo.stem] = (_Image.open(photo).convert("RGB"), Rect(0, 0, 1, 1))

        async def go():  # type: ignore[no-untyped-def]
            try:
                ocr.check()
            except OcrUnavailable as exc:
                return {"error": str(exc)}
            p = Pipeline(ocr, Tr(), LineMemory())
            report: dict[str, object] = {}
            for name, (frame, region) in cases.items():
                frame.save(out_dir / f"ocr-auto-{name}.png")
                each = {}
                for mode in MODES:
                    prep = prepare(frame, region, mode=mode)
                    prep.image.save(out_dir / f"ocr-auto-{name}-{mode}.png")
                    res = await ocr.recognize(prep)
                    each[mode] = {"quality": str(quality(res)), "text": res.raw_text}
                t0 = time.perf_counter()
                reading = await p.recognize(frame, Target("t", region))
                report[f"{name}_seconds"] = round(time.perf_counter() - t0, 3)
                from lexoplay.textproc import to_utterance

                report[name] = {
                    "chosen": reading.mode,
                    "quality": str(reading.quality),
                    "ratio": round(reading.quality.ratio, 3),
                    "text": reading.result.raw_text,
                    "utterance": to_utterance(reading.result, reading.name_text).text,
                    "tried": reading.tried,
                    "modes": each,
                }
            # проверка смены реплики (свой движок) в одно время с F2, и два чтения одним движком сразу
            frame, region = cases["novel"]
            t0 = time.perf_counter()
            got = await asyncio.gather(
                p.recognize(frame, Target("t", region)),
                p.recognize(frame, Target("t", region), explore=False, slot=3),
                p.recognize(frame, Target("t", region), explore=False, slot=3),
                ocr.recognize(prepare(frame, region, mode=MODES[0])),
                ocr.recognize(prepare(frame, region, mode=MODES[0])),
                return_exceptions=True,
            )
            texts = [
                (g.result.raw_text if hasattr(g, "result") else g.raw_text).lower()
                for g in got
                if not isinstance(g, BaseException)
            ]
            report["concurrent"] = {
                "seconds": round(time.perf_counter() - t0, 3),
                "errors": [repr(g) for g in got if isinstance(g, BaseException)],
                "texts_ok": len(texts) == len(got) and all("reluctant" in t for t in texts),
            }
            report["parallel"] = p.parallel_ok
            return report

        try:
            report = bg.run(go(), timeout=90)
        finally:
            bg.stop()
        if "error" in report:
            return "warn", report
        novel, pixel, color = report["novel"], report["pixel"], report["vn_color"]
        if novel["ratio"] < 0.8 or "reluctant" not in str(novel["text"]).lower():  # type: ignore[index]
            return "fail", report
        color_text = str(color["text"]).lower()  # type: ignore[index]
        color_ok = all(w in color_text for w in ("mentioned", "ultimate", "biker", "leader", "too"))
        all_modes = all(len(report[c]["tried"]) >= 3 for c in ("novel", "pixel", "vn_color"))  # type: ignore[index]
        if not all_modes:
            return "fail", report  # каким-то способом не прочитали вовсе: подбор способа не работает
        conc = report["concurrent"]
        if conc["errors"] or not conc["texts_ok"] or not report["parallel"]:  # type: ignore[index]
            return "fail", report  # одновременные чтения ломают OCR: F2 после клика стал бы медленным
        twice = report.get("photo_twice")
        if isinstance(twice, dict):  # один и тот же текст на экране дважды: в реплику должен попасть один раз
            report["twice_once"] = str(twice["utterance"]).lower().count("reside") == 1
            if not report["twice_once"]:
                return "warn", report
        return ("ok" if pixel["ratio"] >= 0.75 and color_ok else "warn"), report  # type: ignore[index]

    return run


def _update_swap(out_dir: Path) -> tuple[str, object]:
    """Подмена exe при обновлении: копия exe подменяет себя «новой версией» и перезапускается."""
    import shutil
    import subprocess
    import tempfile

    from lexoplay.updater import clean_env

    if not getattr(sys, "frozen", False):
        return "skip", "только в собранном exe"
    tmp = Path(tempfile.mkdtemp(prefix="lexoplay-update-"))
    exe = tmp / "LexoPlay.exe"
    shutil.copy2(sys.executable, exe)
    shutil.copy2(sys.executable, tmp / "LexoPlay.exe.new")
    marker = tmp / "probe.txt"
    proc = subprocess.run(  # noqa: S603
        [str(exe), "--update-swap-test", str(marker)], env=clean_env(), timeout=60, capture_output=True
    )
    deadline = time.time() + 60
    while time.time() < deadline and not marker.exists():
        time.sleep(0.3)
    time.sleep(1.0)
    info = {
        "swap_exit": proc.returncode,
        "probe": marker.read_text(encoding="utf-8") if marker.exists() else None,
        "files": sorted(p.name for p in tmp.iterdir()),
    }
    ok = (
        proc.returncode == 0
        and marker.exists()
        and exe.exists()
        and not (tmp / "LexoPlay.exe.new").exists()
        and not any(n.endswith(".old") for n in info["files"])  # type: ignore[union-attr]
    )
    return ("ok" if ok else "fail"), info


def _lexo_https() -> tuple[str, object]:
    """Настоящий HTTPS до сервера Lexo: в exe должны быть httpx и сертификаты certifi."""
    import httpx

    from lexoplay.config import Settings, server_url

    server = server_url(Settings())
    info: dict[str, object] = {"server": server}

    async def go() -> None:
        async with httpx.AsyncClient(base_url=server, timeout=15) as c:
            r = await c.get("/health")
            info["health"] = r.status_code
            r2 = await c.get("/desktop/me")
            info["desktop_me"] = r2.status_code
            # 401 = эндпоинты LexoPlay на сервере уже есть, 404 = сервер ещё не обновлён
            info["server_has_lexoplay"] = r2.status_code == 401

    try:
        asyncio.run(go())
    except httpx.HTTPError as exc:
        info["error"] = f"{type(exc).__name__}: {exc}"
        return "warn", info
    return ("ok" if info.get("health") == 200 else "warn"), info


def _outbox() -> tuple[str, object]:
    import tempfile

    from lexoplay.lexo import LexoOffline
    from lexoplay.outbox import Outbox
    from lexoplay.store import Store

    with tempfile.TemporaryDirectory() as tmp:
        store = Store(Path(tmp) / "local.db")
        sent: list[str] = []
        fail = {"left": 1}

        async def send(task):  # type: ignore[no-untyped-def]
            if fail["left"]:
                fail["left"] -= 1
                raise LexoOffline("selftest")
            sent.append(task.payload["lemma"])

        clock = {"t": 100.0}
        box = Outbox(store, send, clock=lambda: clock["t"])
        for w in ("eerie", "reluctant", "make amends"):
            box.enqueue("card", {"lemma": w})
        asyncio.run(box.flush())
        clock["t"] += 10
        asyncio.run(box.flush())
        counts = box.counts()
        store.close()
    ok = sorted(sent) == ["eerie", "make amends", "reluctant"] and counts == (0, 0)
    return ("ok" if ok else "fail"), {"sent": sent, "left": counts}


def _app_flow(out_dir: Path) -> Callable[[], tuple[str, object]]:
    """Настоящий App: привязан к поддельному серверу Lexo, F3 по реплике, слово в Lexo."""

    def run() -> tuple[str, object]:
        import tempfile

        import httpx
        from PySide6.QtWidgets import QApplication

        app_q = QApplication.instance() or QApplication(sys.argv[:1])
        from lexoplay.gcguard import install as install_gc

        install_gc(app_q)
        tmp = tempfile.mkdtemp(prefix="lexoplay-selftest-")
        os.environ["LEXOPLAY_HOME"] = tmp
        os.environ["ANTHROPIC_API_KEY"] = "sk-selftest"  # чтобы при старте не открылись настройки

        from lexoplay.app import App, CurrentLine
        from lexoplay.bg import BackgroundLoop
        from lexoplay.config import Settings
        from lexoplay.geometry import Rect
        from lexoplay.lexo import LexoClient
        from lexoplay.ocr_model import Line, OcrResult, Word
        from lexoplay.store import Game, Store
        from lexoplay.textproc import Utterance

        calls: list[tuple[str, str, object]] = []

        def handler(req: httpx.Request) -> httpx.Response:
            body = json.loads(req.content) if req.content else None
            calls.append((req.method, req.url.path, body))
            path = req.url.path
            if path == "/desktop/me":
                user = {"username": "selftest", "native_lang": "ru", "learning_lang": "en", "premium": False}
                return httpx.Response(
                    200, json={"user": user, "usage": {"used": 3, "limit": 50}, "device_name": "CI"}
                )
            if path == "/desktop/vocab":
                return httpx.Response(200, json={"items": ["reluctant"], "server_time": "2026-10-19T00:00:00Z"})
            if path == "/desktop/translate":  # режим слов сам переводит реплику без перевода
                text = (body or {}).get("text") or "This place feels eerie after dark."
                return httpx.Response(
                    200, json={"source": text, "translation": "Это место по ночам жуткое.", "cached": False, "usage": {"used": 4, "limit": 50}}
                )
            if path == "/desktop/lookup":
                return httpx.Response(
                    200,
                    json={
                        "lemma": "eerie",
                        "pos": "adj",
                        "ipa": "ˈɪəri",
                        "senses": ["жуткий", "зловещий"],
                        "marked_translation": "",
                        "in_deck": False,
                        "card_id": None,
                    },
                )
            if path == "/desktop/cards":
                return httpx.Response(
                    200,
                    json={"card_id": 1, "text": "eerie", "translation": "жуткий", "status": "created", "deck": "Selftest"},
                )
            if path.endswith("/end"):
                return httpx.Response(200, json={"words_added": 1})
            return httpx.Response(404, json={"detail": "not found"})

        def pump(cond: Callable[[], bool], seconds: float = 5.0) -> bool:
            end = time.time() + seconds
            while time.time() < end:
                app_q.processEvents()
                if cond():
                    return True
                time.sleep(0.02)
            return cond()

        store = Store(Path(tmp) / "local.db")
        region = Rect(0.05, 0.75, 0.9, 0.2)
        # игра уже есть: при старте не откроется окно LexoPlay (оно закрыло бы режим слов посреди проверки)
        game = store.save_game(Game("selftest.exe", "Selftest", region=region))
        bg = BackgroundLoop("selftest-app")
        app = App(app_q, Settings(), store, bg)
        app.client = LexoClient("https://lexo.test", "tok", transport=httpx.MockTransport(handler))
        app._rebuild_translator()
        info: dict[str, object] = {}
        try:
            app.start()
            info["vocab_loaded"] = pump(lambda: app.vocab.known("reluctant"))
            info["account"] = app.account.label if app.account else None

            app.display = Rect(80, 80, 1000, 700)
            session = app.sessions.touch(game.exe, game.title)
            words, x = [], 0.08
            for w in "This place feels eerie after dark.".split():
                words.append(Word(w, Rect(x, 0.85, 0.012 * len(w), 0.035)))
                x += 0.012 * len(w) + 0.012
            ocr = OcrResult((Line(tuple(words)),))
            line = CurrentLine(game.exe, ocr, Utterance(None, "This place feels eerie after dark."), None, time.time())
            app._open_words(game, session, line)
            info["layer_open"] = app.word_layer.is_open
            info["shield_on"] = app.shield.running
            # настоящий клик по слову «eerie»: хук забирает его у игры, слово выбирает слой
            import ctypes

            from lexoplay.win import winapi as _wa

            u32 = ctypes.windll.user32
            raw_seen: list[str] = []
            app.input.pressed.connect(raw_seen.append)
            pump(lambda: False, 0.3)  # окно встало на место и панель разложилась под его размер
            lr = _wa.window_rect(int(app.word_layer.winId()))
            v = app.word_layer.views[3] if app.word_layer.views else None  # рамки ставит панель
            if v is not None:
                u32.SetCursorPos(int(lr.x + (v.rect.x + v.rect.w / 2) * lr.w), int(lr.y + (v.rect.y + v.rect.h / 2) * lr.h))
                pump(lambda: False, 0.1)
                blocked = app.shield.blocked
                u32.mouse_event(0x0002, 0, 0, 0, 0)
                u32.mouse_event(0x0004, 0, 0, 0, 0)
                info["click_picked"] = pump(lambda: app.word_layer.selection == [3], 2)
                info["click_blocked"] = app.shield.blocked - blocked
                info["click_seen_by_raw_input"] = list(raw_seen)
            if app.word_layer.selection != [3]:
                app._on_word_selected([3])  # чтобы проверить остальное
            info["card_ready"] = pump(lambda: bool(app.word_ctx and app.word_ctx.card and app.word_ctx.card.phase == "ready"))
            app.word_layer.grab().save(str(out_dir / "word-layer.png"))
            app._on_word_add()
            info["card_saved"] = bool(app.word_ctx and app.word_ctx.card and app.word_ctx.card.phase == "saved")
            info["card_sent"] = pump(lambda: any(c[1] == "/desktop/cards" for c in calls) and app.outbox.counts() == (0, 0))
            app.word_layer.finish("esc")
            info["shield_off"] = pump(lambda: not app.shield.running, 2)
            app.sessions.end_all()
            info["session_end_sent"] = pump(lambda: any(c[1].endswith("/end") for c in calls))
            # окно LexoPlay на настоящем App (контроллер тот же, что в игре)
            app.show_window("games")
            for _ in range(10):
                app_q.processEvents()
            if app.window is not None:
                app.window.grab().save(str(out_dir / "window-real-app.png"))
                info["window_ok"] = app.window.isVisible()
                # тема окна: окно собирается заново на той же вкладке и остаётся на экране
                from lexoplay.ui import theme as ui_theme

                before = app.window
                app.window.show_page("view")
                app.set_theme("dark")
                for _ in range(10):
                    app_q.processEvents()
                shot = app.window.grab().toImage()
                shot.save(str(out_dir / "window-real-app-dark.png"))
                info["theme_dark"] = {
                    "rebuilt": app.window is not before,
                    "visible": app.window.isVisible(),
                    "page": app.window.current_page(),
                    "dark": shot.pixelColor(shot.width() - 30, shot.height() - 30).lightness() < 60,
                    "saved": app.settings.ui_theme,
                }
                app.set_theme("light")
                for _ in range(5):
                    app_q.processEvents()
                info["theme_back"] = ui_theme.MODE == "light" and app.window.current_page() == "view"
                app.window.hide()
        finally:
            app.shutdown()

        card = next((c[2] for c in calls if c[1] == "/desktop/cards"), None) or {}
        lookup = next((c[2] for c in calls if c[1] == "/desktop/lookup"), None) or {}
        end = next((c for c in calls if c[1].endswith("/end")), None)
        info["card_payload"] = card
        info["paths"] = [f"{m} {p}" for m, p, _ in calls]
        ok = (
            info.get("vocab_loaded")
            and info.get("layer_open")
            and info.get("shield_on")
            and info.get("click_picked")
            and info.get("click_blocked") == 2
            and info.get("click_seen_by_raw_input") == []
            and info.get("shield_off")
            and info.get("card_ready")
            and info.get("card_saved")
            and info.get("card_sent")
            and info.get("session_end_sent")
            and lookup.get("selection") == "eerie"
            and lookup.get("sentence") == "This place feels eerie after dark."
            and card.get("lemma") == "eerie"
            and card.get("translation") == "жуткий, зловещий"
            and card.get("session_id") == session.id
            and card.get("idempotency_key")
            and end is not None
            and end[1] == f"/desktop/sessions/{session.id}/end"
            and all((info.get("theme_dark") or {"": False}).values())
            and (info.get("theme_dark") or {}).get("saved") == "dark"
            and (info.get("theme_dark") or {}).get("page") == "view"
            and info.get("theme_back")
        )
        return ("ok" if ok else "fail"), info

    return run


def _app_vs_game(out_dir: Path) -> Callable[[], tuple[str, object]]:
    """Настоящий App и «игра» в отдельном процессе, которая читает ввод через Raw Input, оконные
    сообщения и GetAsyncKeyState. Пока открыт режим слов, клик по слову, Enter, колесо и клик
    по пустому месту (он закрывает режим) до неё не доходят; после выхода из режима доходят."""

    def run() -> tuple[str, object]:
        import ctypes
        import subprocess
        import tempfile

        import httpx
        from PySide6.QtWidgets import QApplication

        app_q = QApplication.instance() or QApplication(sys.argv[:1])
        from lexoplay.gcguard import install as install_gc

        install_gc(app_q)
        tmp = tempfile.mkdtemp(prefix="lexoplay-selftest-game-")
        os.environ["LEXOPLAY_HOME"] = tmp
        os.environ["ANTHROPIC_API_KEY"] = "sk-selftest"

        from lexoplay.app import Active, App, CurrentLine
        from lexoplay.bg import BackgroundLoop
        from lexoplay.config import Settings
        from lexoplay.geometry import Rect
        from lexoplay.lexo import LexoClient
        from lexoplay.ocr_model import Line, OcrResult, Word
        from lexoplay.store import Game, Store
        from lexoplay.textproc import Utterance
        from lexoplay.win import winapi as _wa

        u32 = ctypes.windll.user32

        def handler(req: httpx.Request) -> httpx.Response:
            path = req.url.path
            if path == "/desktop/translate":
                text = json.loads(req.content).get("text") or "This place feels eerie after dark."
                return httpx.Response(
                    200, json={"source": text, "translation": "Это место по ночам жуткое.", "cached": False, "usage": {"used": 4, "limit": 50}}
                )
            if path == "/desktop/me":
                user = {"username": "selftest", "native_lang": "ru", "learning_lang": "en", "premium": False}
                return httpx.Response(200, json={"user": user, "usage": {"used": 0, "limit": 50}, "device_name": "CI"})
            if path == "/desktop/vocab":
                return httpx.Response(200, json={"items": [], "server_time": "2026-10-20T00:00:00Z"})
            if path == "/desktop/lookup":
                return httpx.Response(
                    200,
                    json={"lemma": "eerie", "pos": "adj", "ipa": "ˈɪəri", "senses": ["жуткий"], "marked_translation": "",
                          "in_deck": False, "card_id": None},
                )  # fmt: skip
            if path == "/desktop/cards":
                return httpx.Response(200, json={"card_id": 1, "text": "eerie", "translation": "жуткий", "status": "created", "deck": "x"})
            if path.endswith("/end"):
                return httpx.Response(200, json={"words_added": 1})
            return httpx.Response(404, json={"detail": "not found"})

        def pump(cond: Callable[[], bool], seconds: float = 5.0) -> bool:
            end = time.time() + seconds
            while time.time() < end:
                app_q.processEvents()
                if cond():
                    return True
                time.sleep(0.01)
            return cond()

        state_path = Path(tmp) / "game.json"

        def game_state() -> dict:
            try:
                return json.loads(state_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return {}

        counters = ("raw_down", "raw_up", "raw_wheel", "raw_keys", "msg_down", "msg_wheel", "msg_keys", "async_down", "async_enter")

        def delta(a: dict, b: dict) -> dict:
            return {k: int(b.get(k, 0)) - int(a.get(k, 0)) for k in counters if int(b.get(k, 0)) != int(a.get(k, 0))}

        gx, gy, gw, gh = 120, 120, 800, 500
        from lexoplay.updater import clean_env

        frozen = getattr(sys, "frozen", False)
        base = [sys.executable] if frozen else [sys.executable, "-m", "lexoplay"]
        proc = subprocess.Popen(  # noqa: S603  второй экземпляр exe не должен взять временную папку первого
            [*base, "--fake-game", str(state_path), "--fake-rect", f"{gx},{gy},{gw},{gh}"],
            env=clean_env() if frozen else None,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        info: dict[str, object] = {}
        app = None
        ghwnd = 0
        try:
            st: dict = {}

            def game_up() -> bool:
                # то же чтение, по которому решили, что игра готова: поддельная игра переписывает
                # файл состояния, и второе чтение могло попасть на пустой (KeyError: 'hwnd' в CI)
                nonlocal st
                st = game_state()
                return bool(st.get("hwnd") and st.get("pid"))

            if not pump(game_up, 20):
                return "fail", {"error": "поддельная игра не запустилась", "exit": proc.poll()}
            ghwnd, gpid = int(st["hwnd"]), int(st["pid"])
            store = Store(Path(tmp) / "local.db")
            game = store.save_game(Game("selftest.exe", "Selftest", region=Rect(0.05, 0.75, 0.9, 0.2)))
            bg = BackgroundLoop("selftest-game")
            app = App(app_q, Settings(), store, bg)
            app.client = LexoClient("https://lexo.test", "tok", transport=httpx.MockTransport(handler))
            app._rebuild_translator()
            app.start()
            _wa.force_foreground(ghwnd)
            pump(lambda: _wa.foreground_window() == ghwnd, 3)
            info["game_foreground"] = _wa.foreground_window() == ghwnd
            app.active = Active(ghwnd, gpid, game.exe)
            app.display = Rect(gx, gy, gw, gh)
            session = app.sessions.touch(game.exe, game.title)
            words, x = [], 0.08
            for w in "This place feels eerie after dark.".split():
                words.append(Word(w, Rect(x, 0.85, 0.012 * len(w), 0.035)))
                x += 0.012 * len(w) + 0.012
            line = CurrentLine(game.exe, OcrResult((Line(tuple(words)),)), Utterance(None, "This place feels eerie after dark."), None, time.time())

            def click(px: int, py: int) -> None:
                u32.SetCursorPos(px, py)
                pump(lambda: False, 0.08)
                u32.mouse_event(0x0002, 0, 0, 0, 0)
                pump(lambda: False, 0.08)  # кнопку держат: игра с опросом успела бы её заметить
                u32.mouse_event(0x0004, 0, 0, 0, 0)

            app._open_words(game, session, line)
            pump(lambda: False, 0.3)
            lh = int(app.word_layer.winId())
            info["took_focus"] = app._took_focus
            info["layer_foreground"] = _wa.root_window(_wa.foreground_window()) == lh
            pump(lambda: False, 0.4)  # проверка фокуса через 150 мс: подсказки «игра не отдала фокус» быть не должно
            info["focus_warning"] = app.word_layer.focus_warning
            v = app.word_layer.views[3] if app.word_layer.views else None
            lr = _wa.window_rect(lh)
            s0 = game_state()
            hv = app.word_layer.views[2] if app.word_layer.views else None  # «feels»: выбираем наведением, без клика
            if hv is not None:
                u32.SetCursorPos(int(lr.x + (hv.rect.x + hv.rect.w / 2) * lr.w) - 2, int(lr.y + (hv.rect.y + hv.rect.h / 2) * lr.h))
                pump(lambda: False, 0.05)
                u32.mouse_event(0x0001, 2, 0, 0, 0)  # движение, как от мыши
            picked = pump(lambda: app.word_layer.selection == [2], 1.5)
            if not picked and hv is not None:  # собранный exe бывает медленнее: ещё раз шевельнуть мышью над словом
                u32.mouse_event(0x0001, -1, 0, 0, 0)
                picked = pump(lambda: app.word_layer.selection == [2], 2.5)
            info["hover_picked"] = picked
            if v is not None:
                click(int(lr.x + (v.rect.x + v.rect.w / 2) * lr.w), int(lr.y + (v.rect.y + v.rect.h / 2) * lr.h))
            info["picked"] = pump(lambda: app.word_layer.selection == [3], 3)
            info["card_ready"] = pump(lambda: bool(app.word_ctx and app.word_ctx.card and app.word_ctx.card.phase == "ready"), 5)
            u32.keybd_event(0x0D, 0, 0, 0)  # Enter: сохранить слово
            pump(lambda: False, 0.08)
            u32.keybd_event(0x0D, 0, 2, 0)
            info["card_saved"] = pump(lambda: bool(app.word_ctx and app.word_ctx.card and app.word_ctx.card.phase == "saved"), 3)
            u32.mouse_event(0x0800, 0, 0, 120, 0)  # колесо
            pump(lambda: False, 0.3)
            s1 = game_state()
            info["game_saw_in_mode"] = delta(s0, s1)
            click(int(lr.x + lr.w * 0.5), int(lr.y + lr.h * 0.3))  # пустое место: режим закроется на отпускании
            info["closed"] = pump(lambda: not app.word_layer.is_open, 3)
            info["focus_back"] = pump(lambda: _wa.foreground_window() == ghwnd, 3)
            pump(lambda: False, 0.3)
            s2 = game_state()
            info["game_saw_close_click"] = delta(s1, s2)
            info["shield_off"] = pump(lambda: not app.shield.running, 3)
            click(int(lr.x + lr.w * 0.5), int(lr.y + lr.h * 0.3))  # режим закрыт: клик уходит в игру
            pump(lambda: False, 0.4)
            s3 = game_state()
            info["game_saw_after"] = delta(s2, s3)
            # «Сворачивать игру на время F3»: игра свёрнута, на её месте снимок; после Esc снова развёрнута
            app.settings.words_freeze = "always"
            _wa.force_foreground(ghwnd)
            pump(lambda: _wa.foreground_window() == ghwnd, 2)
            app._open_words(game, session, line)
            pump(lambda: False, 0.4)
            info["frozen"] = app._frozen and _wa.is_minimized(ghwnd) and app.freeze_frame.showing
            s_f = game_state()
            fv = app.word_layer.views[4] if app.word_layer.views else None
            if fv is not None:
                click(int(lr.x + (fv.rect.x + fv.rect.w / 2) * lr.w), int(lr.y + (fv.rect.y + fv.rect.h / 2) * lr.h))
            info["frozen_picked"] = pump(lambda: app.word_layer.selection == [4], 3)
            pump(lambda: False, 0.3)
            info["frozen_game_saw"] = delta(s_f, game_state())
            app._close_words("esc")
            info["unfrozen"] = pump(lambda: not _wa.is_minimized(ghwnd) and _wa.foreground_window() == ghwnd, 3)
            info["frame_dropped"] = pump(lambda: not app.freeze_frame.showing, 4)  # снимок убран, когда игра на месте
            app.settings.words_freeze = "never"
            pump(lambda: False, 0.3)
            s3 = game_state()
            # для отчёта: без фокуса у слоя (Magpie, эксклюзивный экран) Raw Input игры клик видит
            app._focus_bad.add(game.exe)
            _wa.force_foreground(ghwnd)
            pump(lambda: _wa.foreground_window() == ghwnd, 2)
            app._open_words(game, session, line)
            pump(lambda: False, 0.3)
            if v is not None:
                click(int(lr.x + (v.rect.x + v.rect.w / 2) * lr.w), int(lr.y + (v.rect.y + v.rect.h / 2) * lr.h))
            pump(lambda: False, 0.4)
            info["no_focus_game_saw"] = delta(s3, game_state())
            app._close_words("esc")
            info["blocked"] = app.shield.blocked
        finally:
            if app is not None:
                app.shutdown()
            if ghwnd:
                u32.PostMessageW(ghwnd, 0x0010, 0, 0)  # WM_CLOSE
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                proc.kill()
        quiet = ("raw_down", "raw_up", "raw_wheel", "raw_keys", "msg_down", "msg_wheel", "msg_keys", "async_down", "async_enter")
        in_mode = info.get("game_saw_in_mode") or {}
        on_close = info.get("game_saw_close_click") or {}
        after = info.get("game_saw_after") or {}
        ok = (
            info.get("game_foreground")
            and info.get("took_focus")
            and info.get("layer_foreground")
            and info.get("focus_warning") is False
            and info.get("hover_picked")
            and info.get("picked")
            and info.get("card_ready")
            and info.get("card_saved")
            and not any(in_mode.get(k) for k in quiet)  # type: ignore[union-attr]
            and info.get("closed")
            and not any(on_close.get(k) for k in quiet)  # type: ignore[union-attr]
            and info.get("focus_back")
            and info.get("shield_off")
            and after.get("raw_down", 0) >= 1  # type: ignore[union-attr]
            and after.get("msg_down", 0) >= 1  # type: ignore[union-attr]
            and info.get("frozen")
            and info.get("frame_dropped")
            and info.get("frozen_picked")
            and not any((info.get("frozen_game_saw") or {}).get(k) for k in quiet)  # type: ignore[union-attr]
            and info.get("unfrozen")
        )
        return ("ok" if ok else "fail"), info

    return run


def _page_frame(paragraphs: list[str]):  # type: ignore[no-untyped-def]
    """Кадр «текст на весь экран» (NVL): белые абзацы на тёмной сцене, между абзацами пустая строка."""
    import textwrap

    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (1000, 700), (24, 28, 38))
    d = ImageDraw.Draw(img)
    font_path = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / "arial.ttf"
    font = ImageFont.truetype(str(font_path), 24) if font_path.exists() else ImageFont.load_default()
    y = 70
    for para in paragraphs:
        for line in textwrap.wrap(para, 62):
            d.text((90, y), line, fill=(240, 238, 230), font=font)
            y += 32
        y += 30
    return img


def _page_flow(out_dir: Path) -> Callable[[], tuple[str, object]]:
    """Текст на весь экран: F2 переводит абзацы поверх них, новый абзац переводится один, F3 по абзацу, F4 убирает."""

    def run() -> tuple[str, object]:
        import tempfile

        from PySide6.QtWidgets import QApplication

        app_q = QApplication.instance() or QApplication(sys.argv[:1])
        from lexoplay.gcguard import install as install_gc

        install_gc(app_q)
        tmp = tempfile.mkdtemp(prefix="lexoplay-selftest-page-")
        os.environ["LEXOPLAY_HOME"] = tmp
        os.environ["ANTHROPIC_API_KEY"] = "sk-selftest"

        from lexoplay.app import Active, App
        from lexoplay.bg import BackgroundLoop
        from lexoplay.config import Settings
        from lexoplay.geometry import Rect
        from lexoplay.store import Game, Store
        from lexoplay.translate import TranslateResult

        paras = [
            "The morning was cold. I stood at the gate for a long time, unable to bring myself to step inside.",
            "\"You are late,\" she said without even turning around.",
            "I nodded and followed her through the courtyard, where the air smelled of dust and old rain.",
        ]
        frames = {"now": _page_frame(paras)}
        calls: list[str] = []

        class FakeTranslator:
            async def translate(self, req):  # type: ignore[no-untyped-def]
                calls.append(req.text)
                return TranslateResult(source=req.text, translation=f"Перевод абзаца {len(calls)}: {req.text[:24]}")

        def pump(cond: Callable[[], bool], seconds: float = 20.0) -> bool:
            end = time.time() + seconds
            while time.time() < end:
                app_q.processEvents()
                if cond():
                    return True
                time.sleep(0.02)
            return cond()

        store = Store(Path(tmp) / "local.db")
        game = store.save_game(Game("pagetest.exe", "Page Test", region=Rect(0.03, 0.03, 0.94, 0.94), text_mode="page"))
        bg = BackgroundLoop("selftest-page")
        app = App(app_q, Settings(), store, bg)
        info: dict[str, object] = {}
        try:
            app.start()
            # настоящего окна игры нет: смена фокуса на CI (консоль, рабочий стол) не должна убирать перевод
            app.events.foreground.disconnect(app._on_foreground)
            app.translator = FakeTranslator()  # type: ignore[assignment]
            app.pipelines.clear()
            app.display = Rect(60, 60, 1000, 700)
            app.active = Active(0, os.getpid(), game.exe)
            app._game_in_focus = lambda: True  # type: ignore[method-assign]
            app._sync_geometry = lambda: app.display  # type: ignore[method-assign]
            app._make_grab = lambda *_a: (lambda: frames["now"])  # type: ignore[method-assign]
            app.overlay.fade = False
            app.overlay.set_display_rect(app.display)
            frames["now"].save(out_dir / "page-frame.png")
            app.f2()
            done = pump(lambda: app.state == "idle" and app.overlay.page_visible and all(v.text for v in app.overlay.page))
            info["first"] = done
            info["blocks"] = len(app.overlay.page)
            info["calls_first"] = len(calls)
            info["texts"] = [b.source[:30] for b in app._page_blocks]
            for _ in range(5):
                app_q.processEvents()
            app.overlay.grab().save(str(out_dir / "page-overlay.png"))
            # игрок кликнул: на странице добавился абзац. Переводится только он
            frames["now"] = _page_frame([*paras, "Something about this place felt wrong."])
            app.f2(auto=True)
            info["second"] = pump(lambda: app.state == "idle" and len(app.overlay.page) == 4 and all(v.text for v in app.overlay.page))
            info["calls_total"] = len(calls)
            # F3 на странице: режим слов по абзацу
            def state() -> dict:
                return {
                    "page": app.overlay.page_visible,
                    "muted": app.overlay.muted,
                    "live": app.page_live,
                    "busy": app.state,
                    "open": app.word_layer.is_open,
                    "current": app.current is not None,
                }

            info["before_f3"] = state()
            app.f3()
            info["words_open"] = pump(lambda: app.word_layer.is_open, 5)
            info["words_sentence"] = app.word_ctx.line.sentence[:40] if app.word_ctx else ""
            info["in_f3"] = state()
            app.word_layer.grab().save(str(out_dir / "page-words.png"))
            app._close_words("esc")
            pump(lambda: not app.word_layer.is_open and not app.overlay.muted, 3)  # перевод страницы вернулся
            info["after_f3"] = state()
            info["back_after_words"] = not app.overlay.muted and app.overlay.page_visible
            # Alt: оригинал виден, перевод не рисуется (подсказка в углу может и остаться)
            boxes = [b for b, _t, _f in app.overlay.page_boxes()]

            def painted_in_boxes() -> int:
                shot = app.overlay.grab().toImage()
                return sum(
                    1
                    for b in boxes
                    for y in range(int(b.top()) + 2, int(b.bottom()) - 2, 6)
                    for x in range(int(b.left()) + 2, int(b.right()) - 2, 12)
                    if 0 <= x < shot.width() and 0 <= y < shot.height() and shot.pixelColor(x, y).alpha() > 0
                )

            info["boxes_painted"] = painted_in_boxes()
            app.overlay.set_peek(True)
            info["peek_painted"] = painted_in_boxes()
            info["peek_clear"] = info["boxes_painted"] > 50 and info["peek_painted"] == 0
            app.overlay.set_peek(False)
            app._hide_strip()  # F4
            info["hidden"] = not app.overlay.page_visible and not app.page_live
        finally:
            app.shutdown()
        ok = (
            info.get("first")
            and info.get("blocks") == 3
            and info.get("calls_first") == 3
            and info.get("second")
            and info.get("calls_total") == 4
            and info.get("words_open")
            and info.get("back_after_words")
            and info.get("peek_clear")
            and info.get("hidden")
        )
        return ("ok" if ok else "fail"), info

    return run


def _dialog_frame(lines: list[str]):  # type: ignore[no-untyped-def]
    """Кадр с окном диалога внизу: белый текст на тёмной плашке поверх сцены."""
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (1000, 700), (52, 66, 84))
    d = ImageDraw.Draw(img)
    d.rectangle((50, 500, 950, 680), fill=(18, 18, 36))
    font_path = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / "arial.ttf"
    font = ImageFont.truetype(str(font_path), 30) if font_path.exists() else ImageFont.load_default()
    for i, line in enumerate(lines):
        d.text((90, 540 + i * 56), line, fill=(245, 245, 240), font=font)
    return img


def _study_flow(out_dir: Path) -> Callable[[], tuple[str, object]]:
    """Учёба: F2 прячет перевод, у трудных мест значения (от модели и свои под «?»); Alt показывает перевод,
    наведение на подчёркнутое место открывает «?», на слово без подсказки спрашивает его значение, курсор на
    значении отмечает «знаю»; после реплики места и день учёбы записаны, забытое не в первый раз ушло в слова;
    клавиша учёбы выключает."""

    def run() -> tuple[str, object]:
        import tempfile

        from PySide6.QtWidgets import QApplication

        app_q = QApplication.instance() or QApplication(sys.argv[:1])
        from lexoplay.gcguard import install as install_gc

        install_gc(app_q)
        tmp = tempfile.mkdtemp(prefix="lexoplay-selftest-study-")
        os.environ["LEXOPLAY_HOME"] = tmp
        os.environ["ANTHROPIC_API_KEY"] = "sk-selftest"

        from datetime import date as _date

        from lexoplay.app import Active, App
        from lexoplay.bg import BackgroundLoop
        from lexoplay.config import Settings
        from lexoplay.geometry import Rect
        from lexoplay.store import Game, Store, StudyWord
        from lexoplay.translate import TranslateResult
        from lexoplay.win import winapi

        lines = ["The culprit tampered with the evidence.", "It was obviously a mistake, Makoto."]
        frame = _dialog_frame(lines)
        reqs: list[object] = []

        class FakeTranslator:  # перевод с раздумьями: долго
            async def translate(self, req):  # type: ignore[no-untyped-def]
                import asyncio

                reqs.append(req)
                await asyncio.sleep(1.5)
                return TranslateResult(source=req.text, translation="Преступник подделал улики. Это явно ошибка, Макото.")

        hint_calls: list[dict] = []

        class FakeHinter:  # подсказки своим быстрым запросом, по одной
            async def hints(self, text, **kw):  # type: ignore[no-untyped-def]
                import asyncio

                hint_calls.append(kw)
                if kw.get("room") == 1 and kw.get("explain"):  # навёл на слово без подсказки: только оно
                    await asyncio.sleep(0.05)
                    return [(kw["explain"][0], "очевидно")], (100, 10)
                items = [("tampered with the evidence", "подделал улики"), ("culprit", "преступник")]
                await asyncio.sleep(0.1)
                kw["on_items"](items[:1])
                return items, (300, 30)

        def pump(cond: Callable[[], bool], seconds: float = 20.0) -> bool:
            end = time.time() + seconds
            while time.time() < end:
                app_q.processEvents()
                if cond():
                    return True
                time.sleep(0.02)
            return cond()

        store = Store(Path(tmp) / "local.db")
        game = store.save_game(Game("studytest.exe", "Study Test", region=Rect(0.05, 0.71, 0.9, 0.26)))
        store.study_put([StudyWord("culprit", "test", 4, 0, "преступник", 1.0, 1)])  # уже под «?», раз открывал
        settings = Settings()
        settings.study_mode = True
        bg = BackgroundLoop("selftest-study")
        app = App(app_q, settings, store, bg)
        info: dict[str, object] = {}
        real_key_down, real_cursor = winapi.key_down, winapi.cursor_pos
        held = {"alt": False}
        cursor = {"pos": (0, 0)}
        winapi.key_down = lambda vk: held["alt"] and vk == 0x12  # Alt  # type: ignore[assignment]
        winapi.cursor_pos = lambda: cursor["pos"]  # type: ignore[assignment]
        try:
            app.start()
            app.events.foreground.disconnect(app._on_foreground)
            app.translator = FakeTranslator()  # type: ignore[assignment]
            hinter = FakeHinter()
            app._gloss_translator = lambda: hinter  # type: ignore[method-assign]
            app.pipelines.clear()
            app.display = Rect(60, 60, 1000, 700)
            app.active = Active(0, os.getpid(), game.exe)
            app._game_in_focus = lambda: True  # type: ignore[method-assign]
            app._sync_geometry = lambda: app.display  # type: ignore[method-assign]
            app._make_grab = lambda *_a: (lambda: frame)  # type: ignore[method-assign]
            app.overlay.fade = False
            app.overlay.set_display_rect(app.display)
            frame.save(out_dir / "study-frame.png")
            app.f2()
            # подсказки на экране, пока перевод ещё думает
            info["hints_first"] = pump(lambda: len(app.overlay.hints) == 2, 10) and app.state == "busy"
            info["shown"] = pump(lambda: app.state == "idle" and app.overlay.text is not None and len(app.overlay.hints) == 2)
            info["hidden"] = app.overlay.study_hide and not app.overlay.study_open
            info["hints"] = [(h.kind, h.text, h.value()) for h in app.overlay.hints]
            info["underlined"] = [len(h.words) for h in app.overlay.hints]
            info["known_sent"] = list(hint_calls[0].get("known", ())) if hint_calls else None
            info["explain"] = list(hint_calls[0].get("explain", ())) if hint_calls else None
            info["hint_calls"] = len(hint_calls)
            info["inline"] = app.overlay.inline  # значения у слов: в кадре между строк место есть
            pill = app.overlay.strip_rect()
            d0 = app.display
            for _ in range(5):
                app_q.processEvents()
            app.overlay.grab().save(str(out_dir / "study-overlay.png"))
            # Alt: перевод виден, отпустил: снова спрятан
            held["alt"] = True
            info["alt_open"] = pump(lambda: app.overlay.study_open, 3)
            pump(lambda: False, 0.6)  # держал дольше STUDY_PEEK_S: подглядывал
            app.overlay.grab().save(str(out_dir / "study-overlay-alt.png"))
            # открытый перевод во всю ширину окна диалога (0.9 окна), подсказки были короче
            full = app.overlay.strip_rect()
            info["widths"] = (round(pill.w) if pill else None, round(full.w) if full else None)
            info["full"] = full is not None and pill is not None and full.w >= d0.w * 0.85 and full.w > pill.w
            held["alt"] = False
            info["alt_closed"] = pump(lambda: not app.overlay.study_open, 3)
            # курсор на «?» над culprit: значение открыто до конца реплики
            d = app.display
            mark = next((h for h in app.overlay.hints if h.kind == "test" and h.words), None)
            if mark is not None:
                r = mark.words[0]
                cursor["pos"] = (int(d.x + (r.x + r.w / 2) * d.w), int(d.y + (r.y + r.h / 2) * d.h))
            info["mark_open"] = pump(lambda: any(h.kind == "test" and h.value() != "?" for h in app.overlay.hints), 3)
            app.overlay.grab().save(str(out_dir / "study-overlay-mark.png"))
            # курсор на слове без подсказки: «не понял», его значение спрашивают отдельно
            sh = app._study
            wi = next((k for k, w in enumerate(sh.words) if w.lower().startswith("obviously")), None) if sh else None
            if sh is not None and wi is not None:
                r = sh.rects[wi]
                cursor["pos"] = (int(d.x + (r.x + r.w / 2) * d.w), int(d.y + (r.y + r.h / 2) * d.h))
            info["asked"] = pump(lambda: any(h.text == "obviously" and h.value() == "очевидно" for h in app.overlay.hints), 4)
            info["ask_call"] = (hint_calls[-1].get("room"), list(hint_calls[-1].get("explain", ())))
            info["rank"] = app.settings.study_rank  # слово чаще порога: порог опустился
            # курсор держат на значении: «знаю», подсказки к месту больше нет
            ov = app.overlay
            ki = next((k for k, h in enumerate(ov.hints) if h.text == "tampered with the evidence"), None)
            got = ov._inline()
            rect = None
            if ki is not None and got is not None:
                rect = next((lb.rect for lb in got[1] if lb.index == ki), None)
            elif ki is not None:
                row = ov._strip_geometry(ov._shown())[5]
                rect = next((c.rect for c in row.chips if c.index == ki), None) if row is not None else None
            if rect is not None:
                c = rect.center()
                cursor["pos"] = (int(d.x + c.x() / ov.width() * d.w), int(d.y + c.y() / ov.height() * d.h))
            pump(lambda: ov._hold is not None and ov._hold[1] > 0.3, 3)
            ov.grab().save(str(out_dir / "study-overlay-know.png"))
            info["know"] = pump(lambda: all(h.text != "tampered with the evidence" for h in ov.hints), 4)
            cursor["pos"] = (0, 0)
            pump(lambda: False, 1.2)  # реплику читают: дольше MIN_SHOW_S
            app._hide_strip()  # реплика сменилась
            words = {w.key: (w.state, w.seen, w.meaning) for w in store.study_words()}
            info["words"] = words
            today = _date.today().isoformat()
            info["day"] = store.study_days(today).get(today)
            info["cards"] = [(w.word, w.translation) for w in store.words_list()]
            info["no_hints_after"] = app.overlay.hints == ()
            from lexoplay.dedupe import normalize_text

            utt = app.current.utterance.text if app.current and app.current.utterance else ""
            info["hints_cached"] = store.study_hints_get(game.exe, "ru", app._hints_norm(utt)) is not None
            info["old_key"] = store.study_hints_get(game.exe, "ru", normalize_text(utt)) is None  # до 0.6.66: не берём
            # клавиша учёбы: выключили, следующий перевод обычный
            app.toggle_study()
            info["off"] = not app.settings.study_mode
            app.f2()
            info["plain"] = pump(lambda: app.state == "idle" and app.overlay.text is not None)
            info["plain_visible"] = not app.overlay.study_hide and not app.overlay.hints
            app._hide_strip()
        finally:
            winapi.key_down, winapi.cursor_pos = real_key_down, real_cursor  # type: ignore[assignment]
            app.shutdown()
        words = info.get("words") or {}
        ok = (
            info.get("shown")
            and info.get("hidden")
            and info.get("hints_first")
            and info.get("hint_calls") == 1
            and info.get("hints") == [("test", "culprit", "?"), ("new", "tampered with the evidence", "подделал улики")]
            and all(info.get("underlined") or [0])
            and "culprit" in (info.get("known_sent") or [])
            and info.get("explain") == ["tampered"]  # реже личного порога: модель объяснит обязательно
            and info.get("asked")
            and info.get("ask_call") == (1, ["obviously"])
            and 0 < int(info.get("rank") or 0) < 3500  # type: ignore[call-overload]
            and info.get("know")
            and info.get("old_key")
            and info.get("alt_open")
            and info.get("full")
            and info.get("alt_closed")
            and info.get("mark_open")
            and words.get("culprit", ("",))[0] == "new"  # открыл «?»: значение снова видно
            and words.get("tampered with the evidence", ("",))[0] == "known"  # отметил «знаю»
            and words.get("obviously", ("", 0))[:2] == ("test", 1)  # спросил сам: в следующий раз вспоминай
            and info.get("day") == (1, 1, 0, 1)
            and info.get("cards") == [("culprit", "преступник")]  # забытое ушло в слова
            and info.get("hints_cached")  # второй раз эту реплику модель не спросят
            and info.get("no_hints_after")
            and info.get("off")
            and info.get("plain")
            and info.get("plain_visible")
        )
        return ("ok" if ok else "fail"), info

    return run


def _own_key_flow(out_dir: Path) -> Callable[[], tuple[str, object]]:
    """Без Lexo, своим ключом: F3 → значение → «+ в мои слова» → слово в «Слова»; после привязки уходит в Lexo."""

    def run() -> tuple[str, object]:
        import tempfile

        import httpx
        from PySide6.QtWidgets import QApplication

        app_q = QApplication.instance() or QApplication(sys.argv[:1])
        from lexoplay.gcguard import install as install_gc

        install_gc(app_q)
        tmp = tempfile.mkdtemp(prefix="lexoplay-selftest-own-")
        os.environ["LEXOPLAY_HOME"] = tmp
        os.environ["ANTHROPIC_API_KEY"] = "sk-selftest"

        from lexoplay.app import App, CurrentLine
        from lexoplay.bg import BackgroundLoop
        from lexoplay.config import Settings
        from lexoplay.geometry import Rect
        from lexoplay.lexo import LexoClient, Sense
        from lexoplay.ocr_model import Line, OcrResult, Word
        from lexoplay.store import Game, Store
        from lexoplay.textproc import Utterance

        calls: list[tuple[str, object]] = []

        def handler(req: httpx.Request) -> httpx.Response:
            body = json.loads(req.content) if req.content else None
            calls.append((req.url.path, body))
            if req.url.path == "/desktop/cards":
                return httpx.Response(200, json={"card_id": 1, "text": "eerie", "translation": "жуткий", "status": "created", "deck": "x"})
            if req.url.path.endswith("/end"):
                return httpx.Response(200, json={"words_added": 1})
            if req.url.path == "/desktop/me":
                user = {"username": "selftest", "native_lang": "ru", "learning_lang": "en", "premium": False}
                return httpx.Response(200, json={"user": user, "usage": {"used": 0, "limit": 50}, "device_name": "CI"})
            if req.url.path == "/desktop/vocab":
                return httpx.Response(200, json={"items": [], "server_time": "2026-10-19T00:00:00Z"})
            return httpx.Response(404, json={"detail": "not found"})

        from lexoplay.lookup import ExplainItem, Explanation

        class FakeLookup:
            last_usage = (120, 30)

            async def lookup(self, **kw):  # type: ignore[no-untyped-def]
                calls.append(("anthropic-lookup", kw))
                return Sense("eerie", "adj", "ˈɪəri", ["жуткий", "зловещий"])

            async def explain(self, **kw):  # type: ignore[no-untyped-def]
                calls.append(("anthropic-explain", kw))
                return Explanation(
                    (
                        ExplainItem("feels eerie", "кажется жутким", "feel + прилагательное: «ощущается каким-то»", "feel eerie"),
                        ExplainItem("after dark", "после наступления темноты", "устойчивое выражение"),
                    ),
                    "Героиня признаётся, что ей не по себе: днём место обычное, а с темнотой становится жутким.",
                    "Это место ощущается жутким после темноты.",
                )

        def pump(cond: Callable[[], bool], seconds: float = 5.0) -> bool:
            end = time.time() + seconds
            while time.time() < end:
                app_q.processEvents()
                if cond():
                    return True
                time.sleep(0.02)
            return cond()

        store = Store(Path(tmp) / "local.db")
        game = store.save_game(Game("selftest.exe", "Selftest", region=Rect(0.05, 0.75, 0.9, 0.2)))
        bg = BackgroundLoop("selftest-own")
        app = App(app_q, Settings(), store, bg)
        app.client = LexoClient("https://lexo.test", None, transport=httpx.MockTransport(handler))
        app._rebuild_translator()
        info: dict[str, object] = {"translator": type(app.translator).__name__}
        app.own_lookup = FakeLookup()  # type: ignore[assignment]

        class FakeTranslator:  # реплики без перевода режим слов переводит сам: без настоящего ключа
            async def translate(self, req):  # type: ignore[no-untyped-def]
                from lexoplay.translate import TranslateResult

                calls.append(("anthropic-translate", req.text))
                return TranslateResult(source=req.text, translation="Это место по ночам жуткое.")

        app.translator = FakeTranslator()  # type: ignore[assignment]
        try:
            app.start()
            app.display = Rect(80, 80, 1000, 700)
            session = app.sessions.touch(game.exe, game.title)
            words, x = [], 0.08
            for w in "This place feels eerie after dark.".split():
                words.append(Word(w, Rect(x, 0.85, 0.012 * len(w), 0.035)))
                x += 0.012 * len(w) + 0.012
            line = CurrentLine(game.exe, OcrResult((Line(tuple(words)),)), Utterance(None, "This place feels eerie after dark."), None, time.time())
            app._open_words(game, session, line)
            info["panel_translated"] = pump(lambda: app.word_layer._translation == "Это место по ночам жуткое.")  # noqa: SLF001
            app._on_word_selected([3])
            info["card_ready"] = pump(lambda: bool(app.word_ctx and app.word_ctx.card and app.word_ctx.card.phase == "ready"))
            info["button"] = app.word_ctx.card.button if app.word_ctx and app.word_ctx.card else None
            app.word_layer.grab().save(str(out_dir / "word-layer-own-key.png"))
            app._on_word_add()
            saved = store.words_list()
            info["saved_local"] = [(w.word, w.translation, w.lexo) for w in saved]
            # F7: разбор реплики, пункт разбора в слова
            app._request_explain()
            info["explain_ready"] = pump(
                lambda: bool(app.word_ctx and app.word_ctx.explain and app.word_ctx.explain.phase == "ready")
            )
            app.word_layer.grab().save(str(out_dir / "explain-panel.png"))
            app._on_explain_save(1)
            info["explain_saved"] = [w.word for w in store.words_list()][:1]
            # трудные слова в панели и напоминание о сохранённых в следующей реплике
            info["tiers"] = {v.text: v.tier for v in app._line_views(line) if v.tier}
            from lexoplay.recall import Recaller

            app.recaller = Recaller(clock=lambda: time.time() + 600)  # «только что сохранили» уже прошло
            chips = app._recall_for("It gets so eerie here after dark.", commit=True)
            info["recall"] = [(c.word, c.translation) for c in chips]
            info["seen"] = sorted(w.seen for w in store.words_list())
            app.overlay.fade = False  # снимок сразу, без плавного появления
            app.overlay.show_text(game.region, "Здесь после темноты так жутко.", recall=chips)
            for _ in range(10):
                app_q.processEvents()
            app.overlay.grab().save(str(out_dir / "strip-recall.png"))
            app.overlay.hide_strip()
            info["outbox_before_link"] = app.outbox.counts()
            info["usage_words"] = app.own_usage.today().words
            from datetime import date as _date

            info["stats_words_today"] = store.stats_days(_date.today().isoformat()).get(_date.today().isoformat(), (0, 0, 0))[1]
            app.word_layer.finish("esc")
            info["server_calls_before_link"] = [c[0] for c in calls if c[0].startswith("/")]
            # привязали ПК: слова сами уходят в Lexo
            app.client.token = "tok"
            app._push_local_words()
            info["sent_after_link"] = pump(lambda: any(c[0] == "/desktop/cards" for c in calls) and app.outbox.counts() == (0, 0))
            info["marked"] = [w.lexo for w in store.words_list()]
            app.show_window("words")
            for _ in range(10):
                app_q.processEvents()
            if app.window is not None:
                app.window.grab().save(str(out_dir / "window-words-real-app.png"))
                app.window.hide()
        finally:
            app.shutdown()
        card = next((c[1] for c in calls if c[0] == "/desktop/cards"), None) or {}
        info["card_payload"] = card
        ok = (
            info["panel_translated"]
            and info["card_ready"]
            and info["button"] == "+ в мои слова"
            and info["saved_local"] == [("eerie", "жуткий, зловещий", False)]
            and info["explain_ready"]
            and info["explain_saved"] == ["after dark"]
            and info["outbox_before_link"] == (0, 0)
            and info["usage_words"] == 1
            and not info["server_calls_before_link"]
            and info["sent_after_link"]
            and info["marked"] == [True, True]
            and info["stats_words_today"] == 2
            and card.get("lemma") == "eerie"
            and card.get("sentence") == "This place feels eerie after dark."
            and info["tiers"].get("eerie") == "rare"
            and info["recall"] == [("eerie", "жуткий"), ("after dark", "после наступления темноты")]
            and info["seen"] == [1, 1]
        )
        return ("ok" if ok else "fail"), info

    return run


def _novel_flow(out_dir: Path) -> Callable[[], tuple[str, object]]:
    """Слова новеллы целиком: папка Ren'Py → подсчёт → уровни от модели → окно со списком → слова в Lexo на паузе."""

    def run() -> tuple[str, object]:
        import tempfile
        import types

        import httpx
        from PySide6.QtWidgets import QApplication

        app_q = QApplication.instance() or QApplication(sys.argv[:1])
        tmp = tempfile.mkdtemp(prefix="lexoplay-selftest-novel-")
        os.environ["LEXOPLAY_HOME"] = tmp
        from lexoplay.app import App
        from lexoplay.bg import BackgroundLoop
        from lexoplay.config import Settings
        from lexoplay.lexo import LexoClient
        from lexoplay.store import Game, Store
        from lexoplay.ui.novel_dialog import NovelDialog

        folder = Path(tmp) / "Selftest VN"
        (folder / "game").mkdir(parents=True)
        filler = "I think we should go back now, it is getting late and I am tired."
        act1 = [filler] * 300 + ["She was reluctant to say it, so we ended up waiting."] * 6
        act2 = [filler] * 300 + ["His meticulous notes made me end up smiling, Hisao said."] * 6
        for name, rows in (("script-a1-monday.rpy", act1), ("script-a2-emi.rpy", act2)):
            body = "label start:\n" + "\n".join(f'    hi "{r}"' for r in rows)
            (folder / "game" / name).write_text(body, encoding="utf-8")

        calls: list[tuple[str, object]] = []

        def handler(req: httpx.Request) -> httpx.Response:
            body = json.loads(req.content) if req.content else None
            calls.append((req.url.path, body))
            if req.url.path == "/desktop/me":
                user = {"username": "selftest", "native_lang": "ru", "learning_lang": "en", "premium": False}
                return httpx.Response(
                    200,
                    json={"user": user, "usage": {"used": 0, "limit": 50}, "device_name": "CI", "features": ["parked_cards"]},
                )
            if req.url.path == "/desktop/cards":
                return httpx.Response(200, json={"card_id": len(calls), "text": "x", "translation": "y", "status": "created", "deck": "Selftest VN"})
            if req.url.path == "/desktop/vocab":
                return httpx.Response(200, json={"items": [], "server_time": "2026-11-04T00:00:00Z"})
            if req.url.path.endswith("/end"):
                return httpx.Response(200, json={"words_added": 0})
            return httpx.Response(404, json={"detail": "not found"})

        hard = {"reluctant": "B2", "meticulous": "C1", "end up": "B2", "hisao": "NAME"}

        class Messages:
            async def create(self, **kw):  # type: ignore[no-untyped-def]
                prompt = kw["messages"][0]["content"]
                calls.append(("anthropic", prompt[:40]))
                if "CEFR" in prompt:
                    items = prompt.split("nothing else:\n", 1)[1].splitlines()
                    text = "\n".join(f"{i}|{hard.get(i, 'A2')}" for i in items)
                else:
                    words = prompt.split("come up in it often:\n", 1)[1].split("\nFor each word", 1)[0].splitlines()
                    text = "\n".join(
                        json.dumps({"word": w, "lemma": w, "pos": "adj", "ipa": "x", "meaning": f"значение {w}",
                                    "example": f"A plain example with {w}.", "example_tr": "Простой пример."})
                        for w in words
                    )  # fmt: skip
                block = types.SimpleNamespace(type="text", text=text)
                return types.SimpleNamespace(content=[block], usage=types.SimpleNamespace(input_tokens=100, output_tokens=50))

        fake_tr = types.SimpleNamespace(
            _anthropic=types.SimpleNamespace(BadRequestError=type("BadRequestError", (Exception,), {})),
            _client=types.SimpleNamespace(messages=Messages()),
            _model="claude-selftest",
        )

        def pump(cond: Callable[[], bool], seconds: float = 15.0) -> bool:
            end = time.time() + seconds
            while time.time() < end:
                app_q.processEvents()
                if cond():
                    return True
                time.sleep(0.02)
            return cond()

        store = Store(Path(tmp) / "local.db")
        game = store.save_game(Game("vn.exe", "Selftest VN"))
        store.set_meta("game_dir:vn.exe", str(folder))
        bg = BackgroundLoop("selftest-novel")
        app = App(app_q, Settings(), store, bg)
        app.client = LexoClient("https://lexo.test", "tok", transport=httpx.MockTransport(handler))
        app._gloss_translator = lambda: fake_tr  # type: ignore[method-assign,assignment,return-value]
        info: dict[str, object] = {}
        trouble: list[str] = []

        class Catch(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                text = record.getMessage()
                if record.exc_info and record.exc_info[1] is not None:
                    text += f" | {type(record.exc_info[1]).__name__}: {record.exc_info[1]}"
                trouble.append(text[:300])

        catch = Catch(level=logging.WARNING)
        logging.getLogger("lexoplay").addHandler(catch)
        info["log"] = trouble
        try:
            app.start()
            dlg = NovelDialog(app, game)
            dlg.show()
            info["leveled"] = pump(lambda: (v := app.novel_info(game.exe)).state == "ready" and v.leveled and not v.busy)
            view = app.novel_info(game.exe)
            info["summary"] = view.summary
            info["parts"] = list(view.parts)
            for _ in range(20):
                app_q.processEvents()
                time.sleep(0.02)
            dlg._load()  # noqa: SLF001
            for _ in range(5):  # кнопка «Отправить N слов» шире прежней: раскладка обновится в цикле событий
                app_q.processEvents()
            info["listed"] = [dlg.list.item(i).text() for i in range(dlg.list.count())]
            info["send_fits"] = dlg.send.width() >= dlg.send.sizeHint().width()
            dlg.grab().save(str(out_dir / "novel-dialog.png"))
            words = app.novel_words(game.exe, "B2", 4)
            info["words"] = [(w.text, w.level, w.total) for w in words]
            app.send_novel_words(game.exe, [w.text for w in words if w.text != "reluctant"], ["reluctant"])
            info["sent"] = pump(
                lambda: not app.novel_info(game.exe).busy
                and sum(c[0] == "/desktop/cards" for c in calls) >= 2
                and app.outbox.counts() == (0, 0)
            )
            info["message"] = app.novel_info(game.exe).message
            info["after"] = [w.text for w in app.novel_words(game.exe, "B2", 4)]
            info["known_now"] = app.vocab.known("meticulous")
            info["sent_list"] = [(c.text, c.meaning) for c in app.novel_sent(game.exe)]
            info["novel_saved"] = sorted(w.selection for w in app.saved_words() if w.novel)
            dlg._load()  # noqa: SLF001
            dlg.grab().save(str(out_dir / "novel-dialog-sent.png"))
            dlg.close()
            # слово новеллы, сохранённое без привязки: после привязки тоже ложится на паузу,
            # а на старый сервер (без parked_cards) не уходит вовсе
            from lexoplay.store import SavedWord

            store.word_add(SavedWord("vn.exe", "Selftest VN", "solemn", "solemn", "торжественный",
                                     sentence="A solemn promise.", created_at=time.time(), novel=True))  # fmt: skip
            before = sum(c[0] == "/desktop/cards" for c in calls)
            app._push_local_words()  # noqa: SLF001
            app.client.server_features = set()
            app._push_local_words(novel=True)  # noqa: SLF001
            info["held_back"] = [w.selection for w in store.words_list(only_local=True)]
            app.client.server_features = {"parked_cards"}
            app._push_local_words(novel=True)  # noqa: SLF001
            info["late_sent"] = pump(
                lambda: sum(c[0] == "/desktop/cards" for c in calls) == before + 1 and app.outbox.counts() == (0, 0)
            )
        finally:
            logging.getLogger("lexoplay").removeHandler(catch)
            app.shutdown()
        cards = [c[1] for c in calls if c[0] == "/desktop/cards"]
        info["cards"] = [(c.get("lemma"), c.get("parked"), c.get("sentence")) for c in cards if isinstance(c, dict)]
        info["anthropic_calls"] = sum(c[0] == "anthropic" for c in calls)
        ok = (
            info["leveled"]
            and info["parts"] == ["Акт 1", "Акт 2"]
            and {w for w, _lv, _n in info["words"]} == {"reluctant", "meticulous", "end up"}
            and info["sent"]
            and [c[0] for c in info["cards"]][:2] == ["end up", "meticulous"]  # в порядке появления в новелле
            and all(c[1] is True for c in info["cards"])
            and str(info["message"]).startswith("Готово")
            and info["after"] == []
            and info["known_now"]
            and sorted(info["sent_list"]) == [("end up", "значение end up"), ("meticulous", "значение meticulous")]
            and info["novel_saved"] == ["end up", "meticulous"]
            and info["held_back"] == ["solemn"]
            and info["late_sent"]
            and info["cards"][-1][:2] == ("solemn", True)
        )
        return ("ok" if ok else "fail"), info

    return run


def _recap_flow(out_dir: Path) -> Callable[[], tuple[str, object]]:
    """Игра как повторение: встречи слов уходят в Lexo, а после сессии появляется «Минута после игры»."""

    def run() -> tuple[str, object]:
        import tempfile

        import httpx
        from PySide6.QtWidgets import QApplication

        app_q = QApplication.instance() or QApplication(sys.argv[:1])
        tmp = tempfile.mkdtemp(prefix="lexoplay-selftest-recap-")
        os.environ["LEXOPLAY_HOME"] = tmp
        from lexoplay.app import App
        from lexoplay.bg import BackgroundLoop
        from lexoplay.config import Settings
        from lexoplay.lexo import LexoClient
        from lexoplay.store import Game, Store
        from lexoplay.study import Hint, Shown

        calls: list[tuple[str, object]] = []

        def handler(req: httpx.Request) -> httpx.Response:
            body = json.loads(req.content) if req.content else None
            calls.append((req.url.path, body))
            if req.url.path == "/desktop/me":
                user = {"username": "selftest", "native_lang": "ru", "learning_lang": "en", "premium": False}
                feats = ["parked_cards", "encounters"]
                return httpx.Response(200, json={"user": user, "usage": {"used": 0, "limit": 50}, "device_name": "CI", "features": feats})
            if req.url.path == "/desktop/encounters":
                items = [{"word": i["words"][0], "status": "reviewed", "started": False, "rating": 3} for i in body["items"]]
                return httpx.Response(200, json={"items": items})
            if req.url.path == "/desktop/cards":
                return httpx.Response(200, json={"card_id": len(calls), "text": body["lemma"], "translation": "y", "status": "created", "deck": "VN"})
            if req.url.path == "/desktop/vocab":
                return httpx.Response(200, json={"items": [], "server_time": "2026-11-04T00:00:00Z"})
            if req.url.path.endswith("/end"):
                return httpx.Response(200, json={"words_added": 0})
            return httpx.Response(404, json={"detail": "not found"})

        def pump(cond: Callable[[], bool], seconds: float = 15.0) -> bool:
            end = time.time() + seconds
            while time.time() < end:
                app_q.processEvents()
                if cond():
                    return True
                time.sleep(0.02)
            return cond()

        store = Store(Path(tmp) / "local.db")
        store.save_game(Game("vn.exe", "Selftest VN"))
        bg = BackgroundLoop("selftest-recap")
        app = App(app_q, Settings(), store, bg)
        app.client = LexoClient("https://lexo.test", "tok", transport=httpx.MockTransport(handler))
        info: dict[str, object] = {}
        try:
            app.start()
            if not pump(lambda: "encounters" in app.client.server_features, 3):
                app.client.server_features = {"parked_cards", "encounters"}  # как после /desktop/me
            app.vocab.add("gaze", translations={"gaze": "взгляд"})
            session = app.sessions.touch("vn.exe", "Selftest VN")

            def line(text: str, tr: str, hints: list[Hint], revealed: tuple[str, ...] = ()) -> None:
                sh = Shown(
                    "vn.exe", text, tuple(text.split()), (), time.monotonic() - 5, hints=hints,
                    title="Selftest VN", session_id=session.id, translation=tr,
                )  # fmt: skip
                sh.revealed.update(revealed)
                app._study_save(sh, shown_s=5.0)

            line("Her gaze was calm.", "Её взгляд был спокоен.", [Hint((1,), "gaze", "gaze", "saved", "взгляд")])
            line("She lingered at the door.", "Она задержалась у двери.", [Hint((1,), "lingered", "linger", "new", "задерживаться", True)])
            line("The kids fidgeted all day.", "Дети ёрзали весь день.", [Hint((2,), "fidgeted", "fidget", "new", "ёрзать", True)])
            line("A solemn promise.", "Торжественное обещание.", [Hint((1,), "solemn", "solemn", "new", "торжественный", True)])
            line("That gaze again.", "Опять этот взгляд.", [Hint((1,), "gaze", "gaze", "saved", "взгляд")], ("gaze",))
            info["sent"] = pump(lambda: sum(c[0] == "/desktop/encounters" for c in calls) >= 2 and app.outbox.counts() == (0, 0))
            seen = [c[1] for c in calls if c[0] == "/desktop/encounters"]
            info["results"] = [(i["words"][0], i["result"]) for b in seen if isinstance(b, dict) for i in b["items"]]
            info["met"] = [(r.key, r.result) for r in store.met_session(session.id)]

            app.sessions.end_all()  # игра закрыта: сессия кончилась, окно появляется само
            dlg = app._recap
            info["dialog"] = dlg is not None and dlg.isVisible()
            if dlg is not None:
                for _ in range(10):
                    app_q.processEvents()
                    time.sleep(0.02)
                dlg.grab().save(str(out_dir / "recap-question.png"))
                info["questions"] = [q.key for q in dlg.questions]
                q = dlg.questions[0]
                dlg._pick(q.options.index(q.answer))
                dlg.grab().save(str(out_dir / "recap-answer.png"))
                dlg._next()
                q = dlg.questions[1]
                dlg._pick(next(i for i, o in enumerate(q.options) if o != q.answer))  # ошибся
                info["missed"] = q.key
                st = app.study.get(q.key)
                info["missed_state"] = (st.state, st.seen) if st is not None else None
                dlg.close()
            info["quiz_sent"] = pump(lambda: sum(c[0] == "/desktop/encounters" for c in calls) >= 3 and app.outbox.counts() == (0, 0))
            seen = [c[1] for c in calls if c[0] == "/desktop/encounters"]
            info["after_quiz"] = [(i["words"][0], i["result"]) for b in seen[2:] if isinstance(b, dict) for i in b["items"]]
        finally:
            app.shutdown()
        ok = (
            info["sent"]
            and info["results"] == [("gaze", "recalled"), ("gaze", "forgot")]
            and ("linger", "shown") in info["met"]
            and info["dialog"]
            and info.get("questions", [None])[0] == "gaze"  # забытое первым
            and info["after_quiz"] == [("gaze", "recalled")]
            and (info.get("missed_state") or ("", 9))[0] == "new"
        )
        return ("ok" if ok else "fail"), info

    return run


def _qt_checks(out_dir: Path) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QPalette
    from PySide6.QtWidgets import QApplication, QWidget

    from lexoplay.geometry import Rect
    from lexoplay.ui.overlay import Overlay

    app = QApplication.instance() or QApplication(sys.argv[:1])
    from lexoplay.gcguard import install as install_gc

    install_gc(app)

    def overlay() -> tuple[str, object]:
        ov = Overlay()
        ov.set_display_rect(Rect(40, 40, 960, 720))
        ov.show_text(Rect(0.04, 0.78, 0.92, 0.18), "Знаешь, мне совсем не хотелось сюда сегодня приходить. После заката здесь как-то жутко.")
        ov.toast("eerie сохранено в Lexo")
        def painted_now() -> tuple[int, object]:
            shot = ov.grab().toImage()
            n = sum(1 for y in range(0, shot.height(), 6) for x in range(0, shot.width(), 6) if shot.pixelColor(x, y).alpha() > 0)
            return n, shot

        # плашка появляется плавно: ждём, пока проявится. Первая отрисовка в exe бывает очень
        # медленной (рядом ещё работает exe из проверки обновления), поэтому ждём до 15 с, а ошибки
        # из отрисовки собираем, чтобы в отчёте было видно, что именно не так
        errors: list[str] = []
        old_hook = sys.excepthook
        sys.excepthook = lambda t, v, tb: errors.append(f"{t.__name__}: {v}")
        t0 = time.monotonic()
        painted, img = 0, None
        try:
            while time.monotonic() < t0 + 15:
                app.processEvents()
                time.sleep(0.05)
                painted, img = painted_now()
                if painted > 50:
                    break
        finally:
            sys.excepthook = old_hook
        waited = round(time.monotonic() - t0, 2)
        diag = {"alpha": round(ov._alpha, 2), "visible": ov.isVisible(), "strip": ov.strip_visible, "toast": ov._toast is not None}  # noqa: SLF001
        img.save(str(out_dir / "overlay.png"))  # type: ignore[union-attr]
        ov.hide_strip()
        end = time.monotonic() + 0.4
        while time.monotonic() < end:
            app.processEvents()
            time.sleep(0.02)
        hidden_ok = ov.strip_visible is False and ov._ghost is None
        ov.close()
        detail = {"painted_samples": painted, "size": [img.width(), img.height()], "waited": waited, **diag, "errors": errors[:3]}  # type: ignore[union-attr]
        return ("ok" if painted > 50 and hidden_ok else "fail"), detail

    _check("overlay_render", overlay)

    def word_layer() -> tuple[str, object]:
        from lexoplay.ocr_model import Line, OcrResult, Word
        from lexoplay.ui.word_layer import WordLayer
        from lexoplay.wordmode import CardState, build_views

        words, x = [], 0.08
        for w in "This place feels eerie after dark.".split():
            words.append(Word(w, Rect(x, 0.86, 0.012 * len(w), 0.035)))
            x += 0.012 * len(w) + 0.012
        views = build_views(OcrResult((Line(tuple(words)),)))
        layer = WordLayer()
        layer.open(Rect(40, 40, 960, 720), Rect(0.04, 0.78, 0.92, 0.18), views)
        layer.select([3])
        layer.set_card(CardState("ready", "eerie", "ˈɪəri", "adj", ["жуткий", "зловещий"]))
        app.processEvents()
        img = layer.grab().toImage()
        img.save(str(out_dir / "word-layer-only.png"))
        has_button = layer._button_rect is not None  # noqa: SLF001
        layer.finish("closed")
        layer.close()
        return ("ok" if has_button else "fail"), {"size": [img.width(), img.height()]}

    _check("word_layer_render", word_layer)

    def main_window() -> tuple[str, object]:
        import tempfile
        from types import SimpleNamespace

        from lexoplay.config import Settings
        from lexoplay.lexo import Deck
        from lexoplay.store import Game, SavedWord, Store
        from lexoplay.ui import theme
        from lexoplay.ui.main_window import AccountStatus, MainWindow, UpdateState

        family = theme.load_fonts()
        tmp = Path(tempfile.mkdtemp(prefix="lexoplay-ui-"))
        store = Store(tmp / "local.db")
        store.save_game(Game("dr1_us.exe", "Danganronpa: Trigger Happy Havoc", region=Rect(0.05, 0.7, 0.9, 0.25)))
        store.save_game(Game("midnight.exe", "Midnight Station", deck_mode="deck", deck_id=5, deck_title="Слова из игр"))
        store.line_add("dr1_us.exe", "ru", "a", "Makoto", "I wonder what kind of school this is...", "Интересно, что это за школа...")
        store.line_add("dr1_us.exe", "ru", "b", "Monokuma", "Puhuhu! Welcome to despair!", "Пухуху! Добро пожаловать в отчаяние!")
        # вчерашняя сессия: история показывает реплики по сессиям, одна в избранном
        older = time.time() - 26 * 3600
        for i, (sp, src, tr) in enumerate(
            [
                ("Kyoko", "Don't jump to conclusions. Look at the evidence first.", "Не спеши с выводами. Сначала посмотри на улики."),
                ("Makoto", "My view became warped, twisted.", "Всё перед глазами поплыло и исказилось."),
            ]
        ):
            store.line_add("dr1_us.exe", "ru", f"old{i}", sp, src, tr)
            with store._lock:
                store._db.execute("UPDATE lines SET created_at = ?, seen_at = ? WHERE norm = ?", (older + i * 90, older + i * 90, f"old{i}"))
                store._db.commit()
        store.line_star(store.lines_list(query="warped")[0].id, True)
        store.word_add(
            SavedWord("dr1_us.exe", "Danganronpa", "despair", "despair", "отчаяние, безысходность", "dɪˈspɛr", "noun",
                      "Puhuhu! Welcome to despair!", "Пухуху! Добро пожаловать в отчаяние!", created_at=time.time())
        )
        shot = pixel_frame(["WELCOME TO HOPE'S PEAK ACADEMY!"]).crop((40, 520, 1240, 680))
        from datetime import date, timedelta

        for back, (lines, words, secs) in enumerate([(46, 7, 3900), (12, 2, 1200), (0, 0, 0), (31, 4, 2700), (58, 11, 5100), (22, 3, 1500), (9, 1, 600)]):
            day = (date.today() - timedelta(days=back)).isoformat()
            store.stats_add(day, "dr1_us.exe", lines=lines, words=words, seconds=secs)

        class Ctl:
            settings = Settings()

            def __init__(self) -> None:
                self.store = store
                self.update = UpdateState("available", SimpleNamespace(version="0.4.1"))

            def account_status(self):  # type: ignore[no-untyped-def]
                return AccountStatus(True, "@ruslan", used=12, limit=50, queue=1)

            def load_decks(self, done):  # type: ignore[no-untyped-def]
                done([Deck(3, "Danganronpa: Trigger Happy Havoc", 41, 6, 3), Deck(5, "Слова из игр", 120, 18, 0)], 5, None)

            def active_exe(self):  # type: ignore[no-untyped-def]
                return "dr1_us.exe"

            def api_key(self):  # type: ignore[no-untyped-def]
                return ""

            def usage_summary(self):  # type: ignore[no-untyped-def]
                return "Сегодня реплик: 42, слов: 3. Это примерно меньше цента (18 400 токенов)."

            def history(self, exe=None, query="", limit=100, offset=0):  # type: ignore[no-untyped-def]
                return store.lines_list(exe, query, limit, offset)

            def saved_words(self):  # type: ignore[no-untyped-def]
                return store.words_list()

            def speakers(self, exe):  # type: ignore[no-untyped-def]
                return store.line_speakers(exe)

            def glossary(self, exe):  # type: ignore[no-untyped-def]
                return store.glossary(exe)

            def get_last_read(self, exe):  # type: ignore[no-untyped-def]
                if exe != "dr1_us.exe":
                    return None
                return SimpleNamespace(image=shot, text="WELCOME TO HOPE'S PEAK ACADEMY!", mode_name="пиксельный шрифт")

            def autostart_supported(self):  # type: ignore[no-untyped-def]
                return True

            def autostart_enabled(self):  # type: ignore[no-untyped-def]
                return False

            def progress(self):  # type: ignore[no-untyped-def]
                from lexoplay.progress import progress

                return progress(store, 10)

            def __getattr__(self, _name):  # type: ignore[no-untyped-def]
                return lambda *a, **k: None

        w = MainWindow(Ctl())
        w.resize(1000, 700)
        w.show()
        saved = []
        for key in ("games", "history", "words", "progress", "lexo", "keys", "view", "more"):
            w.show_page(key)
            for _ in range(15):  # выделение в меню доезжает за 220 мс: снимаем после, а не посреди
                app.processEvents()
                time.sleep(0.02)
            name = f"window-{key}.png"
            w.grab().save(str(out_dir / name))
            saved.append(name)
        w.hide()
        theme.set_mode("dark")  # те же страницы в тёмной теме: шрифт и стиль Windows свои, смотрим глазами
        theme.apply_palette(app)
        try:
            wd = MainWindow(Ctl())
            wd.resize(1000, 700)
            wd.show()
            for key in ("games", "words", "progress", "view", "more"):
                wd.show_page(key)
                for _ in range(15):
                    app.processEvents()
                    time.sleep(0.02)
                name = f"window-dark-{key}.png"
                wd.grab().save(str(out_dir / name))
                saved.append(name)
            wd.hide()
        finally:
            theme.set_mode("light")
            theme.apply_palette(app)
        store.close()
        return ("ok" if family.startswith("Segoe UI") else "warn"), {"font": family, "display": theme.DISPLAY_FAMILY, "pages": saved}

    _check("main_window_render", main_window)

    def picker_freeze() -> tuple[str, object]:
        from PySide6.QtGui import QImage

        from lexoplay.ui.region_picker import RegionPicker

        frame = _test_frame().convert("RGB")
        raw = frame.tobytes("raw", "RGB")
        bg = QImage(raw, frame.width, frame.height, frame.width * 3, QImage.Format.Format_RGB888).copy()
        picker = RegionPicker(Rect(40, 40, 800, 600), "Тестовая новелла", Rect(0.05, 0.75, 0.9, 0.22), None, background=bg)
        picker.open()
        app.processEvents()
        img = picker.grab().toImage()
        img.save(str(out_dir / "picker.png"))
        center = img.pixelColor(img.width() // 2, int(img.height() * 0.86))
        picker._done = True  # noqa: SLF001
        picker.close()
        # в центре окна диалога видно светлый стоп-кадр под затемнением, а не чёрную заливку
        ok = center.red() > 90
        return ("ok" if ok else "fail"), {"center_rgb": [center.red(), center.green(), center.blue()]}

    _check("picker_freeze_frame", picker_freeze)

    if sys.platform != "win32":
        return

    def capture() -> tuple[str, object]:
        from lexoplay.win import capture as cap
        from lexoplay.win import winapi

        w = QWidget(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
        pal = w.palette()
        pal.setColor(QPalette.ColorRole.Window, QColor(220, 30, 30))
        w.setPalette(pal)
        w.setAutoFillBackground(True)
        w.setGeometry(120, 120, 320, 200)
        w.show()
        for _ in range(20):
            app.processEvents()
            time.sleep(0.02)
        hwnd = int(w.winId())
        info: dict[str, object] = {"client": winapi.client_rect_screen(hwnd).to_dict()}
        img = cap.grab_window(hwnd)
        img.save(out_dir / "capture-window.png")
        px = img.getpixel((img.width // 2, img.height // 2))
        info["window_size"] = img.size
        info["window_center"] = px
        win_ok = px[0] > 180 and px[1] < 80
        try:
            scr = cap.grab_screen(winapi.client_rect_screen(hwnd))
            scr.save(out_dir / "capture-screen.png")
            info["screen_center"] = scr.getpixel((scr.width // 2, scr.height // 2))
        except Exception as exc:
            info["screen_error"] = str(exc)
        info["foreground"] = winapi.foreground_window()
        info["exe"] = winapi.process_exe(winapi.window_pid(hwnd))
        w.close()
        return ("ok" if win_ok else "warn"), info

    _check("capture", capture)

    def hotkey() -> tuple[str, object]:
        from lexoplay.hotkeys import parse
        from lexoplay.win.hooks import HotkeyManager, WindowEvents

        hm = HotkeyManager()
        hm.define("t", parse("Ctrl+Shift+F24"), "game")
        fails: list[str] = []
        hm.failed.connect(lambda n, t: fails.append(t))
        hm.set_group("game", True)
        hm.set_group("game", False)
        ev = WindowEvents()
        ev.close()
        return ("ok" if not fails else "warn"), {"failed": fails}

    _check("hotkeys_and_hooks", hotkey)

    def words_keys() -> tuple[str, object]:
        from lexoplay.hotkeys import parse
        from lexoplay.win.hooks import HotkeyManager

        hm = HotkeyManager()
        fails: list[str] = []
        hm.failed.connect(lambda n, t: fails.append(t))
        hm.define("esc", parse("Escape"), "words")
        hm.define("enter", parse("Enter"), "words")
        hm.define("f6", parse("F6"), "game")
        hm.set_group("words", True)
        hm.set_group("game", True)
        hm.set_group("words", False)
        hm.set_group("game", False)
        return ("ok" if not fails else "warn"), {"failed": fails}

    _check("word_mode_keys", words_keys)

    def raw_input() -> tuple[str, object]:
        import ctypes

        from lexoplay.win import input as rawin

        info: dict[str, object] = {
            "sizes": [ctypes.sizeof(rawin.RAWINPUTHEADER), ctypes.sizeof(rawin.RAWMOUSE), ctypes.sizeof(rawin.RAWKEYBOARD)]
        }
        iw = rawin.InputWatch()
        got: list[int] = []
        iw.pressed.connect(lambda kind: got.append(kind))
        info["started"] = iw.start()
        u32 = ctypes.windll.user32

        def pump(sec: float) -> None:
            end = time.time() + sec
            while time.time() < end:
                app.processEvents()
                time.sleep(0.01)

        iw.ignore_vks = {0x86}  # F23 считается «нашей» клавишей: игнор
        u32.keybd_event(0x86, 0, 0, 0)
        u32.keybd_event(0x86, 0, 2, 0)
        pump(0.4)
        info["ignored_key_events"] = len(got)
        iw.ignore_vks = set()
        u32.keybd_event(0x86, 0, 0, 0)
        u32.keybd_event(0x86, 0, 2, 0)
        pump(0.4)
        info["key_events"] = len(got)
        u32.mouse_event(0x0800, 0, 0, 120, 0)  # колесо
        pump(0.4)
        info["after_wheel"] = len(got)
        info["kinds"] = sorted(set(got))
        # боковая кнопка мыши (Mouse5) как горячая клавиша: Raw Input -> HotkeyManager -> действие
        from lexoplay.hotkeys import parse as _parse
        from lexoplay.win import winapi as _wa0
        from lexoplay.win.hooks import HotkeyManager

        hm = HotkeyManager()
        fired: list[str] = []
        hm.triggered.connect(fired.append)
        hm.define("translate", _parse("Mouse5"), "game")
        hm.set_group("game", True)
        buttons: list[int] = []
        iw.button.connect(buttons.append)
        iw.button.connect(lambda vk: hm.mouse_pressed(vk, _wa0.modifiers_down()) if hm.mouse_vks else None)
        iw.ignore_buttons = hm.mouse_vks
        before = len(got)
        u32.mouse_event(0x0080, 0, 0, 2, 0)  # XBUTTON2 вниз
        u32.mouse_event(0x0100, 0, 0, 2, 0)  # и вверх
        pump(0.4)
        info["mouse5_buttons"] = buttons
        info["mouse5_fired"] = fired
        info["mouse5_not_player_action"] = len(got) == before  # наша кнопка не считается «игрок пропустил реплику»
        hm.clear()
        iw.close()
        # клик в окно LexoPlay не считается «игрок пропустил реплику»
        from PySide6.QtWidgets import QWidget as _W

        from lexoplay.win import winapi as _wa

        probe = _W()
        probe.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool)
        probe.setGeometry(300, 300, 200, 120)
        probe.show()
        pump(0.3)
        u32.SetCursorPos(400, 360)
        pump(0.1)
        info["cursor_over_own"] = _wa.cursor_over_own_window()
        probe.hide()
        pump(0.2)
        info["cursor_over_own_after_hide"] = _wa.cursor_over_own_window()
        ok = (
            info["started"]
            and info["ignored_key_events"] == 0
            and info["key_events"] >= 1
            and info["after_wheel"] >= 2
            and info["kinds"] == ["key", "mouse"]
            and info["mouse5_buttons"] == [6]
            and info["mouse5_fired"] == ["translate"]
            and info["mouse5_not_player_action"]
            and info["cursor_over_own"]
            and not info["cursor_over_own_after_hide"]
        )
        return ("ok" if ok else "warn"), info

    _check("raw_input_player_actions", raw_input)

    def cursor_unlock() -> tuple[str, object]:
        """Игра держит курсор (пока в фокусе, возвращает его в центр): режим слов замечает и забирает фокус."""
        import ctypes

        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QWidget as _W

        from lexoplay.cursorguard import CursorGuard
        from lexoplay.geometry import Rect as _R
        from lexoplay.ui.word_layer import WordLayer
        from lexoplay.win import input as rawin
        from lexoplay.win import winapi as _wa

        u32 = ctypes.windll.user32

        def pump(sec: float) -> None:
            end = time.time() + sec
            while time.time() < end:
                app.processEvents()
                time.sleep(0.005)

        def native(h: int) -> None:
            _wa.exclude_from_capture(h)
            _wa.set_no_activate(h)

        game = _W()
        game.setWindowTitle("LexoPlay cursor test")
        game.setGeometry(200, 200, 600, 400)
        game.show()
        pump(0.3)
        ghwnd = int(game.winId())
        _wa.force_foreground(ghwnd)
        pump(0.3)
        center = (500, 400)

        def lock() -> None:  # как игра: пока она в фокусе, курсор каждый кадр в центр
            if _wa.root_window(_wa.foreground_window()) == ghwnd:
                u32.SetCursorPos(*center)

        locker = QTimer()
        locker.setInterval(10)
        locker.timeout.connect(lock)
        locker.start()
        iw = rawin.InputWatch()
        iw.start()
        layer = WordLayer(on_native=native)
        layer.open(_R(200, 200, 600, 400), _R(0.05, 0.7, 0.9, 0.25), [])
        info: dict[str, object] = {"game_in_focus": _wa.root_window(_wa.foreground_window()) == ghwnd}
        pump(0.1)
        guard = CursorGuard(_wa.cursor_pos, lambda: iw.travel, counts=lambda p: not _wa.at_screen_edge(p))
        guard.reset()
        detected = took = False
        end = time.time() + 3
        while time.time() < end and not detected:
            u32.mouse_event(0x0001, 30, 0, 0, 0)  # MOUSEEVENTF_MOVE: сдвиг, как от настоящей мыши
            pump(0.05)
            detected = guard.tick()
        info["detected"] = detected
        info["travel"] = iw.travel
        info["exclusive_fullscreen"] = _wa.exclusive_fullscreen()
        if detected:
            lh = int(layer.winId())
            _wa.set_no_activate(lh, False)
            _wa.force_foreground(lh)
            pump(0.3)
            took = _wa.root_window(_wa.foreground_window()) == lh
        info["took_focus"] = took
        start = _wa.cursor_pos()
        for _ in range(10):
            u32.mouse_event(0x0001, 15, 0, 0, 0)
            pump(0.03)
        info["cursor_moves_after"] = _wa.cursor_pos() != start
        locker.stop()
        layer.finish("esc")
        layer.close()
        iw.close()
        game.close()
        pump(0.1)
        ok = detected and took and info["cursor_moves_after"]
        return ("ok" if ok else "fail"), info

    _check("cursor_unlock_in_word_mode", cursor_unlock)

    def shield() -> tuple[str, object]:
        """Хук режима слов: клик над слоем не доходит до оконных сообщений и GetAsyncKeyState,
        отпускание забранной кнопки тоже, боковая кнопка и клавиши режима приходят в App.
        Raw Input здесь не проверяем: этот процесс сам в фокусе, а Raw Input процесса в фокусе
        хук не останавливает (от него спасает фокус у слоя, см. app_words_keep_game_input)."""
        import ctypes

        from PySide6.QtCore import QPointF
        from PySide6.QtWidgets import QWidget as _W

        from lexoplay.geometry import Rect as _R
        from lexoplay.hotkeys import parse as _parse
        from lexoplay.ui.word_layer import WordLayer
        from lexoplay.win import winapi as _wa
        from lexoplay.win.hooks import HotkeyManager
        from lexoplay.win.llhooks import InputShield, to_local
        from lexoplay.wordmode import WordView

        u32 = ctypes.windll.user32

        def pump(sec: float) -> None:
            end = time.time() + sec
            while time.time() < end:
                app.processEvents()
                time.sleep(0.005)

        def native(h: int) -> None:
            _wa.exclude_from_capture(h)
            _wa.set_no_activate(h)

        class Game(_W):
            clicks = 0

            def mousePressEvent(self, _e):  # type: ignore[no-untyped-def]  # noqa: N802
                self.clicks += 1

        game = Game()
        game.setWindowTitle("LexoPlay shield test")
        game.setGeometry(200, 200, 600, 400)
        game.show()
        pump(0.3)
        _wa.force_foreground(int(game.winId()))
        pump(0.3)
        hm = HotkeyManager()  # Enter режима слов зарегистрирован, как в App
        hot: list[str] = []
        hm.triggered.connect(hot.append)
        hm.define("words_enter", _parse("Enter"), "words")
        hm.define("words_esc", _parse("Escape"), "words")
        hm.set_group("words", True)
        keys = hm.group_keys("words")
        keys[(0x86, 0)] = "probe_f23"  # клавиша без RegisterHotKey: видит ли её хук клавиатуры
        layer = WordLayer(on_native=native)
        views = [WordView(0, "eerie", _R(0.1, 0.75, 0.15, 0.08)), WordView(1, "dark", _R(0.3, 0.75, 0.12, 0.08))]
        layer.open(_R(200, 200, 600, 400), _R(0.05, 0.7, 0.9, 0.25), views)
        pump(0.2)
        sh = InputShield()
        picked: list[list[int]] = []
        done: list[str] = []
        actions: list[str] = []
        buttons: list[int] = []
        layer.selected.connect(picked.append)
        layer.finished.connect(done.append)
        layer.finished.connect(lambda _r: sh.stop())
        sh.action.connect(actions.append)
        sh.button.connect(buttons.append)
        sh.released.connect(lambda _vk: layer.release())
        lh = int(layer.winId())

        def on_click(vk: int, x: int, y: int, _mods: int) -> None:
            layer.click(QPointF(*to_local(lh, x, y, layer.devicePixelRatioF())), right=vk == 2)

        sh.clicked.connect(on_click)
        info: dict[str, object] = {"keys": sorted(keys.values()), "started": sh.start(lh, keys, set()), "failed": sh.failed}
        r = _wa.window_rect(lh)
        v0 = layer.views[0]  # рамку слову ставит панель
        u32.SetCursorPos(int(r.x + (v0.rect.x + v0.rect.w / 2) * r.w), int(r.y + (v0.rect.y + v0.rect.h / 2) * r.h))
        pump(0.1)
        u32.mouse_event(0x0002, 0, 0, 0, 0)  # левая вниз над словом
        pump(0.05)
        info["async_down_while_held"] = bool(u32.GetAsyncKeyState(0x01) & 0x8000)  # так кнопку видят игры с опросом
        u32.mouse_event(0x0004, 0, 0, 0, 0)
        pump(0.3)
        info["picked"] = list(picked)
        u32.mouse_event(0x0800, 0, 0, 120, 0)  # колесо
        u32.mouse_event(0x0080, 0, 0, 2, 0)  # Mouse5 вниз и вверх
        u32.mouse_event(0x0100, 0, 0, 2, 0)
        pump(0.3)
        info["buttons"] = list(buttons)
        u32.keybd_event(0x86, 0, 0, 0)  # F23 из таблицы хука
        u32.keybd_event(0x86, 0, 2, 0)
        pump(0.2)
        u32.keybd_event(0x0D, 0, 0, 0)  # Enter: он ещё и горячая клавиша
        u32.keybd_event(0x0D, 0, 2, 0)
        pump(0.3)
        info["actions"] = list(actions)
        info["hotkeys_fired"] = list(hot)
        info["key_calls"] = sh.key_calls
        info["last_key"] = sh.last_key
        u32.SetCursorPos(int(r.x + r.w * 0.5), int(r.y + r.h * 0.2))  # пустое место
        pump(0.1)
        u32.mouse_event(0x0002, 0, 0, 0, 0)
        pump(0.2)
        info["open_while_held"] = layer.is_open and done == []  # закроется на отпускании
        u32.mouse_event(0x0004, 0, 0, 0, 0)
        pump(0.3)
        info["closed_on_release"] = done == ["outside"]
        info["hooks_removed"] = not sh.running
        info["blocked"] = sh.blocked
        info["errors"] = list(sh.errors)
        info["game_clicks_during_mode"] = game.clicks
        u32.mouse_event(0x0002, 0, 0, 0, 0)  # режим закрыт: клик снова в окно «игры»
        u32.mouse_event(0x0004, 0, 0, 0, 0)
        pump(0.3)
        info["game_clicks_after_mode"] = game.clicks
        sh.close()
        hm.clear()
        layer.close()
        game.close()
        pump(0.1)
        ok = (
            info["started"]
            and info["picked"] == [[0]]
            and not info["async_down_while_held"]
            and info["buttons"] == [6]
            and "probe_f23" in info["actions"]  # type: ignore[operator]
            and info["open_while_held"]
            and info["closed_on_release"]
            and info["hooks_removed"]
            and not info["errors"]
            and info["game_clicks_during_mode"] == 0
            and info["game_clicks_after_mode"] >= 1  # type: ignore[operator]
        )
        return ("ok" if ok else "fail"), info

    _check("word_mode_keeps_input_from_game", shield)

    def no_activate() -> tuple[str, object]:
        import ctypes

        from lexoplay.ui.overlay import Overlay
        from lexoplay.ui.word_layer import WordLayer
        from lexoplay.win import winapi

        def overlay_native(h: int) -> None:
            winapi.exclude_from_capture(h)
            winapi.set_no_activate(h)

        info = {}
        for name, widget in (("overlay", Overlay(on_native=overlay_native)), ("word_layer", WordLayer(on_native=overlay_native))):
            hwnd = int(widget.winId())
            style = ctypes.windll.user32.GetWindowLongPtrW(hwnd, winapi.GWL_EXSTYLE)
            info[name] = bool(style & winapi.WS_EX_NOACTIVATE)
            widget.close()
        return ("ok" if all(info.values()) else "fail"), info

    _check("overlays_never_take_focus", no_activate)

    def windows_list() -> tuple[str, object]:
        from lexoplay.games import WindowInfo, rank
        from lexoplay.win import winapi

        raw = winapi.app_windows()
        infos = [WindowInfo(h, t, e, p, int(r.w), int(r.h), m) for h, t, e, p, r, m in raw]
        return "ok", {"all": [(w.title[:40], w.exe) for w in infos][:15], "games": [w.exe for w in rank(infos)][:15]}

    _check("window_list", windows_list)

    def magpie_math() -> tuple[str, object]:
        from lexoplay.win import winapi

        w = QWidget()
        w.setGeometry(200, 200, 400, 300)
        w.show()
        app.processEvents()
        hwnd = int(w.winId())
        rect, scaled = winapi.display_rect(hwnd, "always")
        mon = winapi.monitor_rect(hwnd)
        w.close()
        ok = scaled and rect.h <= mon.h + 1 and rect.w <= mon.w + 1
        return ("ok" if ok else "fail"), {"display": rect.to_dict(), "monitor": mon.to_dict()}

    _check("display_rect", magpie_math)
    _check("app_word_flow", _app_flow(out_dir))
    _check("app_words_keep_game_input", _app_vs_game(out_dir))
    _check("app_own_key_flow", _own_key_flow(out_dir))
    _check("app_page_flow", _page_flow(out_dir))
    _check("app_study_flow", _study_flow(out_dir))
    _check("app_novel_flow", _novel_flow(out_dir))
    _check("app_recap_flow", _recap_flow(out_dir))


def run(report: str) -> int:
    out = Path(report).resolve()
    out_dir = out.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    import faulthandler

    from lexoplay import __version__

    crash = (out_dir / "crash.txt").open("w", encoding="utf-8")  # падение в C (хуки, Qt): стек всех потоков
    faulthandler.enable(file=crash, all_threads=True)
    _TRACE.update(progress=out_dir / "progress.txt", report=out, crash=crash)

    _check("core_pipeline", _core)

    def imports() -> tuple[str, object]:
        import importlib

        mods = [
            "lexoplay.watch",
            "lexoplay.gcguard",
            "lexoplay.translate",
            "lexoplay.store",
            "lexoplay.lexo",
            "lexoplay.outbox",
            "lexoplay.session",
            "lexoplay.vocab",
            "lexoplay.wordmode",
            "lexoplay.ui.overlay",
            "lexoplay.ui.region_picker",
            "lexoplay.ui.main_window",
            "lexoplay.ui.window_picker",
            "lexoplay.ui.hotkey_edit",
            "lexoplay.ui.word_layer",
            "lexoplay.report",
            "lexoplay.games",
            "lexoplay.updater",
            "lexoplay.autostart",
            "lexoplay.lookup",
            "lexoplay.export",
            "lexoplay.history",
            "lexoplay.usage",
            "lexoplay.ocrscore",
            "lexoplay.wordlist_en",
            "lexoplay.ui.pages",
            "lexoplay.ui.history_page",
            "lexoplay.ui.progress_page",
            "lexoplay.timeline",
            "lexoplay.progress",
            "lexoplay.shield",
            "lexoplay.rarity",
            "lexoplay.recall",
        ]
        if sys.platform == "win32":
            mods += ["lexoplay.win.input", "lexoplay.win.llhooks", "lexoplay.app", "lexoplay.win.winapi", "lexoplay.win.capture", "lexoplay.win.hooks", "lexoplay.win.ocr"]
        for m in mods:
            importlib.import_module(m)
        import anthropic  # noqa: F401

        return "ok", mods

    _check("imports", imports)
    _check("outbox", _outbox)
    _check("lexo_https", _lexo_https)
    if sys.platform == "win32":

        def keyring_roundtrip() -> tuple[str, object]:
            from lexoplay.config import _keyring

            kr = _keyring()
            kr.set_password("LexoPlay-selftest", "probe", "secret-123")
            got = kr.get_password("LexoPlay-selftest", "probe")
            kr.delete_password("LexoPlay-selftest", "probe")
            return ("ok" if got == "secret-123" else "fail"), type(kr.get_keyring()).__name__

        _check("keyring", keyring_roundtrip)
        _check("ocr", _ocr(out_dir))
        _check("ocr_auto_modes", _ocr_auto(out_dir))
        _check("update_swap", lambda: _update_swap(out_dir))

        def autostart_registry() -> tuple[str, object]:
            from lexoplay import autostart

            if not autostart.supported():
                return "skip", "только в собранном exe"
            before = autostart.enabled()
            autostart.set_enabled(True)
            on = autostart.enabled() and autostart._read() == autostart.command()  # noqa: SLF001
            autostart.set_enabled(before)
            return ("ok" if on and autostart.enabled() == before else "fail"), {"command": autostart.command()}

        _check("autostart", autostart_registry)
    else:
        RESULTS.append({"check": "ocr", "status": "skip", "detail": "не Windows"})
    _qt_checks(out_dir)

    failed = [r for r in RESULTS if r["status"] == "fail"]
    data = {"version": __version__, "python": sys.version, "frozen": bool(getattr(sys, "frozen", False)), "results": RESULTS}
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    if sys.stdout is not None:
        try:  # консоль CI в cp1252: русский текст в деталях иначе роняет печать
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except (AttributeError, ValueError):
            pass
        for r in RESULTS:
            limit = 300 if r["status"] == "ok" else 4000  # упавшую проверку видно целиком
            print(f"[{r['status']:>4}] {r['check']}: {str(r['detail'])[:limit]}")
    return 1 if failed else 0
