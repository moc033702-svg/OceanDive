"""Local CPU-only streaming keyword spotter (wake word) built on sherpa-onnx.

Model: ``sherpa-onnx-kws-zipformer-zh-en-3M-2025-12-20`` (Chinese + English, 3M params, streaming
zipformer transducer, int8 encoder/joiner + fp32 decoder).  It runs on CPU with ``num_threads=1``
and costs roughly 4-6 % of one core while audio is streaming (measured, see ``_probes/kws_probe.py``).

Public API (see ``LocalKeywordSpotter``)::

    kws = LocalKeywordSpotter(KWSConfig(keywords=("小助手",)))
    await kws.prewarm()                       # async, never raises; returns availability
    for ev in kws.feed(pcm16_bytes, 16000):   # arbitrary chunk sizes, int16 mono PCM
        print(ev.keyword, ev.score, ev.offset_s)

If the model cannot be downloaded/loaded (or ``sherpa-onnx`` is missing) the instance stays in an
explicit *unavailable* state: ``kws.available`` is ``False``, ``kws.error`` explains why and every
``feed()`` raises :class:`KWSUnavailableError` so the caller can fall back to always-on VAD.

Keywords file format (sherpa-onnx KWS, ``modeling_unit = phone+ppinyin``)::

    <token> <token> ... @<surface_form>

Chinese keywords are encoded as *partial pinyin* (initial + tone-marked final per character,
e.g. ``小助手`` -> ``x iǎo zh ù sh ǒu``), English keywords as CMU phones from the model's
``en.phone`` lexicon (e.g. ``LIGHT UP`` -> ``L AY1 T AH1 P``).  The surface form after ``@`` must not
contain spaces (they are replaced by ``_``).  :func:`build_keywords_file` writes exactly this file.
"""
from __future__ import annotations

import asyncio
import hashlib
import math
import os
import sys
import tarfile
import tempfile
import threading
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

import numpy as np

__all__ = [
    "SAMPLE_RATE",
    "KWSConfig",
    "KWSEvent",
    "KWSUnavailableError",
    "KWSConfigError",
    "LocalKeywordSpotter",
    "build_keywords_file",
    "default_kws_dir",
    "encode_keyword",
    "ensure_kws_model",
    "make_kws",
    "resolve_kws_dir",
]

SAMPLE_RATE = 16000
MODEL_DIR_NAME = "kws-zipformer-zh-en-3m"
DEFAULT_KEYWORDS: tuple[str, ...] = ("小助手",)

# ---------------------------------------------------------------------------
# Model files (sherpa-onnx release `kws-models`, mirrored on the HF hub).
# sha256/size come from the official tarball; the HF copies were verified identical.
# ---------------------------------------------------------------------------
_ENCODER = "encoder-epoch-13-avg-2-chunk-{chunk}-left-64.int8.onnx"
_DECODER = "decoder-epoch-13-avg-2-chunk-{chunk}-left-64.onnx"
_JOINER = "joiner-epoch-13-avg-2-chunk-{chunk}-left-64.int8.onnx"
_TOKENS = "tokens.txt"
_LEXICON = "en.phone"

_SHA256: dict[str, str] = {
    "encoder-epoch-13-avg-2-chunk-16-left-64.int8.onnx": "408bbd740838c42d5bf6d1c5b80b3c88b616c7860b92d980328b5b068c76ae48",
    "encoder-epoch-13-avg-2-chunk-8-left-64.int8.onnx": "2ca84d6bfe73e1ea3c9c49f600f7cad1c9ddd423c53c906b8bfe802444dd78d5",
    "decoder-epoch-13-avg-2-chunk-16-left-64.onnx": "63a22dd60f40fff082ac3e09afa507f6787da36df76ded2fbe145fa233e22c21",
    "decoder-epoch-13-avg-2-chunk-8-left-64.onnx": "63a22dd60f40fff082ac3e09afa507f6787da36df76ded2fbe145fa233e22c21",
    "joiner-epoch-13-avg-2-chunk-16-left-64.int8.onnx": "190d4067b4cc20b72a42a1916e69d92052000fb7051a427ebb1bc72a69207dc1",
    "joiner-epoch-13-avg-2-chunk-8-left-64.int8.onnx": "190d4067b4cc20b72a42a1916e69d92052000fb7051a427ebb1bc72a69207dc1",
    _TOKENS: "2d3f32311f9b692b964da3c90e830258d3e78e013cb0c992dbfb15cd5a1a71b0",
    _LEXICON: "f7000ec3a90544c0c7c16090d8951779c2b322e14dad5006290f498567d439ea",
}

# HF hub copies of the official model (byte-identical, verified by sha256).
_HF_REPO = "mwalikokelvo/sherpa-onnx-kws-zipformer-zh-en-3M-2025-12-20"
_HF_SUBPATH = "kevo-wake-model"
_HF_HOSTS = ("https://hf-mirror.com", "https://huggingface.co")
# Official source; also the only place that hosts the English phone lexicon.
_GITHUB_TARBALL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/kws-models/"
    "sherpa-onnx-kws-zipformer-zh-en-3M-2025-12-20.tar.bz2"
)
_TARBALL_PREFIX = "sherpa-onnx-kws-zipformer-zh-en-3M-2025-12-20/"

# Only a lock: no mutable module state is shared between instances.
_DOWNLOAD_LOCK = threading.Lock()

# Pre-computed partial-pinyin encodings so the default keyword works without `pypinyin`.
_BUILTIN_KEYWORD_TOKENS: dict[str, str] = {
    "小助手": "x iǎo zh ù sh ǒu",
    "助手": "zh ù sh ǒu",
}


class KWSUnavailableError(RuntimeError):
    """Raised by :meth:`LocalKeywordSpotter.feed` when the model is not available."""


class KWSConfigError(ValueError):
    """Raised for keyword lists that cannot be encoded with the model's token table."""


# ---------------------------------------------------------------------------
# Model directory / download
# ---------------------------------------------------------------------------
def default_kws_dir() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Skydive-Agent" / "models" / MODEL_DIR_NAME
    if sys.platform == "win32":
        local_appdata = os.environ.get("LOCALAPPDATA")
        base = Path(local_appdata) if local_appdata else (Path.home() / "AppData" / "Local")
        return base / "MiniSkydive" / "models" / MODEL_DIR_NAME
    return Path.home() / ".cache" / "skydive-agent" / "models" / MODEL_DIR_NAME


def resolve_kws_dir(configured: str = "") -> Path:
    """Locate a cached or bundled KWS model directory (mirrors ``resolve_sensevoice_dir``)."""
    candidates: list[Path] = []
    if configured:
        candidates.append(Path(configured).expanduser())
    if env_dir := os.environ.get("SKYDIVE_KWS_DIR"):
        candidates.append(Path(env_dir).expanduser())
    try:
        cwd_models = Path.cwd() / "models" / MODEL_DIR_NAME
        if cwd_models.is_dir():
            candidates.append(cwd_models)
    except OSError:
        pass
    pkg_dir = Path(__file__).resolve()
    for parent in pkg_dir.parents:
        res_models = parent / "models" / MODEL_DIR_NAME
        if res_models.is_dir():
            candidates.append(res_models)
            break
    candidates.append(default_kws_dir())
    for cand in candidates:
        if (cand / _TOKENS).is_file():
            return cand
    return candidates[0] if configured else default_kws_dir()


def _sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _file_ok(path: Path, name: str) -> bool:
    try:
        if not path.is_file() or path.stat().st_size == 0:
            return False
    except OSError:
        return False
    expected = _SHA256.get(name)
    return True if expected is None else _sha256_of(path) == expected


def _download(url: str, dst: Path, *, timeout: float = 30.0) -> None:
    tmp = dst.with_name(f".{dst.name}.part")
    req = urllib.request.Request(url, headers={"User-Agent": "MiniSkydive/0.2"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp, tmp.open("wb") as out:
            while chunk := resp.read(256 * 1024):
                out.write(chunk)
        tmp.replace(dst)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def _extract_from_tarball(names: Sequence[str], model_dir: Path) -> None:
    """Download the official tarball and extract the requested files (path-traversal safe)."""
    wanted = set(names)
    with tempfile.TemporaryDirectory(prefix="kws-model-") as tmp_dir:
        archive = Path(tmp_dir) / "model.tar.bz2"
        _download(_GITHUB_TARBALL, archive, timeout=120.0)
        with tarfile.open(archive, "r:bz2") as tar:
            for member in tar.getmembers():
                if not member.isfile():
                    continue
                base = os.path.basename(member.name)
                if base not in wanted:
                    continue
                if member.name.startswith(("/", "\\")) or ".." in Path(member.name).parts or ":" in member.name:
                    raise RuntimeError(f"refusing suspicious tar member: {member.name!r}")
                src = tar.extractfile(member)
                if src is None:
                    continue
                data = src.read()
                tmp = model_dir / f".{base}.part"
                tmp.write_bytes(data)
                tmp.replace(model_dir / base)


def ensure_kws_model(model_dir: Path, *, chunk_size: int = 16, with_lexicon: bool = False) -> Path:
    """Ensure the KWS model files exist locally, downloading on first run if needed.

    Source order: hf-mirror.com -> huggingface.co -> official GitHub release tarball.
    """
    names = [
        _ENCODER.format(chunk=chunk_size),
        _DECODER.format(chunk=chunk_size),
        _JOINER.format(chunk=chunk_size),
        _TOKENS,
    ]
    if with_lexicon:
        names.append(_LEXICON)
    model_dir.mkdir(parents=True, exist_ok=True)
    with _DOWNLOAD_LOCK:
        missing = [n for n in names if not _file_ok(model_dir / n, n)]
        if not missing:
            return model_dir
        # 1) + 2) per-file from the HF hub (mirror first)
        still_missing: list[str] = []
        for name in missing:
            if name == _LEXICON:
                still_missing.append(name)  # only shipped inside the official tarball
                continue
            last_err: Exception | None = None
            for host in _HF_HOSTS:
                url = f"{host}/{_HF_REPO}/resolve/main/{_HF_SUBPATH}/{name}"
                try:
                    print(f"[KWS] Downloading keyword-spotting model ({name}) -> {model_dir} ...", flush=True)
                    _download(url, model_dir / name)
                    if _file_ok(model_dir / name, name):
                        last_err = None
                        break
                    (model_dir / name).unlink(missing_ok=True)
                    last_err = RuntimeError("checksum mismatch")
                except Exception as exc:  # noqa: PERF203 - need to try the next mirror
                    last_err = exc
                    (model_dir / name).unlink(missing_ok=True)
            if last_err is not None:
                still_missing.append(name)
        if still_missing:
            print(f"[KWS] Falling back to the official release tarball for {still_missing} ...", flush=True)
            try:
                _extract_from_tarball(still_missing, model_dir)
            except Exception as exc:
                raise RuntimeError(f"Failed to download the keyword-spotting model: {exc}") from exc
        bad = [n for n in names if not _file_ok(model_dir / n, n)]
        if bad:
            raise RuntimeError(f"keyword-spotting model files missing or corrupt in {model_dir}: {bad}")
    return model_dir


# ---------------------------------------------------------------------------
# Keyword -> token encoding
# ---------------------------------------------------------------------------
def _load_token_table(tokens_path: Path) -> dict[str, int]:
    table: dict[str, int] = {}
    with tokens_path.open("r", encoding="utf-8") as fh:
        for line in fh:
            parts = line.split()
            if len(parts) == 2:
                table[parts[0]] = int(parts[1])
    return table


def _load_lexicon(lexicon_path: Path) -> dict[str, list[str]]:
    table: dict[str, list[str]] = {}
    with lexicon_path.open("r", encoding="utf-8") as fh:
        for line in fh:
            parts = line.split()
            if len(parts) >= 2:
                table.setdefault(parts[0], parts[1:])
    return table


def _ppinyin(text: str) -> list[str]:
    """Chinese text -> partial pinyin tokens (initial + tone-marked final), like sherpa's text2token."""
    try:
        from pypinyin import pinyin
        from pypinyin.contrib.tone_convert import to_finals_tone, to_initials
    except ImportError as exc:  # pragma: no cover - depends on the environment
        raise KWSConfigError(
            f"cannot encode the Chinese keyword {text!r}: `pypinyin` is not installed "
            "(pip install pypinyin), or pass a pre-tokenized keyword such as "
            "'x iǎo zh ù sh ǒu @小助手'"
        ) from exc
    tokens: list[str] = []
    for syllable in (item[0] for item in pinyin(text)):
        initial = to_initials(syllable, strict=False)
        final = to_finals_tone(syllable, strict=False)
        if not initial and not final:
            tokens.append(syllable)
            continue
        if initial:
            tokens.append(initial)
        if final:
            tokens.append(final)
    return tokens


def _is_cjk(text: str) -> bool:
    return all("\u4e00" <= ch <= "\u9fff" for ch in text)


def encode_keyword(
    keyword: str,
    token_table: dict[str, int],
    lexicon: dict[str, list[str]] | None = None,
) -> str:
    """Return the ``<tokens...> @<surface>`` line for one keyword.

    ``keyword`` may already be tokenized (contains ``@``), in which case it is validated as-is.
    """
    raw = keyword.strip()
    if not raw:
        raise KWSConfigError("empty keyword")
    if "@" in raw:
        tokens_part, _, surface = raw.partition("@")
        tokens = tokens_part.split()
        surface = surface.strip()
        if not tokens or not surface:
            raise KWSConfigError(f"malformed pre-tokenized keyword: {keyword!r}")
    elif _is_cjk(raw):
        surface = raw
        if raw in _BUILTIN_KEYWORD_TOKENS:
            tokens = _BUILTIN_KEYWORD_TOKENS[raw].split()
        else:
            tokens = _ppinyin(raw)
    else:
        surface = raw
        if not lexicon:
            raise KWSConfigError(
                f"cannot encode the non-Chinese keyword {raw!r}: the English phone lexicon "
                f"({_LEXICON}) is not available"
            )
        tokens = []
        for word in raw.upper().split():
            phones = lexicon.get(word)
            if not phones:
                raise KWSConfigError(f"word {word!r} of keyword {raw!r} is not in the model lexicon")
            tokens.extend(phones)
    unknown = [tok for tok in tokens if tok not in token_table]
    if unknown:
        raise KWSConfigError(f"keyword {raw!r} contains tokens missing from tokens.txt: {unknown}")
    return f"{' '.join(tokens)} @{surface.replace(' ', '_')}"


def build_keywords_file(
    keywords: Iterable[str],
    model_dir: Path,
    *,
    lexicon: dict[str, list[str]] | None = None,
) -> tuple[Path, dict[str, str]]:
    """Write (atomically, content addressed) the sherpa-onnx keywords file for ``keywords``.

    Returns ``(path, {surface_form: configured_keyword})``.  The file lives next to the model; if
    that directory is read-only a temp directory is used instead.
    """
    token_table = _load_token_table(model_dir / _TOKENS)
    lines: list[str] = []
    surface_map: dict[str, str] = {}
    for kw in keywords:
        line = encode_keyword(kw, token_table, lexicon)
        surface = line.rpartition("@")[2]
        surface_map[surface] = kw.strip()
        lines.append(line)
    if not lines:
        raise KWSConfigError("at least one keyword is required")
    content = "\n".join(lines) + "\n"
    digest = hashlib.sha1(content.encode("utf-8")).hexdigest()[:12]
    name = f"keywords.{digest}.txt"
    for out_dir in (model_dir, Path(tempfile.gettempdir()) / "miniskydive-kws"):
        path = out_dir / name
        try:
            if path.is_file() and path.read_text(encoding="utf-8") == content:
                return path, surface_map
            out_dir.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(f".{name}.{os.getpid()}.part")
            tmp.write_text(content, encoding="utf-8")
            tmp.replace(path)
            return path, surface_map
        except OSError:
            continue
    raise KWSConfigError(f"could not write the keywords file for {list(keywords)!r}")


# ---------------------------------------------------------------------------
# Config / events
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class KWSConfig:
    """Tunables for :class:`LocalKeywordSpotter`."""

    keywords: tuple[str, ...] = DEFAULT_KEYWORDS
    #: chunk-16 = 320 ms detector latency (default, best accuracy); chunk-8 = 160 ms.
    chunk_size: int = 16
    #: Trigger threshold on the keyword path (larger = harder to trigger).
    keywords_threshold: float = 0.25
    #: Beam-search boost for keyword tokens (larger = easier to trigger).
    keywords_score: float = 1.0
    num_trailing_blanks: int = 1
    max_active_paths: int = 4
    num_threads: int = 1
    model_dir: str = ""
    auto_download: bool = True
    #: Optional energy gate (dBFS).  ``None`` = always feed the detector (recommended default).
    gate_dbfs: float | None = None
    #: Audio kept before the gate opens so the encoder has context.
    gate_preroll_ms: int = 300
    #: How much audio (seconds) is handed to the optional ``verify`` callback.
    verify_window_s: float = 1.5

    def __post_init__(self) -> None:
        keywords = (self.keywords,) if isinstance(self.keywords, str) else tuple(self.keywords)
        object.__setattr__(self, "keywords", keywords)
        if self.chunk_size not in (8, 16):
            raise ValueError(f"chunk_size must be 8 or 16, got {self.chunk_size}")
        if not keywords:
            raise ValueError("at least one keyword is required")
        if self.num_threads < 1:
            raise ValueError("num_threads must be >= 1")


@dataclass(frozen=True)
class KWSEvent:
    """One keyword detection."""

    keyword: str
    #: Confidence in [0, 1].  sherpa-onnx 2.0.4 exposes no per-detection probability, so unless a
    #: ``verify`` callback is supplied this is ``1.0`` and ``score_source`` is ``"none"``.
    score: float
    #: Audio-time offset (seconds, in the caller's input timeline) at which the detector fired.
    offset_s: float
    score_source: str = "none"
    tokens: tuple[str, ...] = ()
    timestamps: tuple[float, ...] = ()
    #: Wall time spent inside the ``feed()`` call that produced this event.
    elapsed_ms: float = 0.0


VerifyFn = Callable[[bytes, int], "float | bool"]


def _rms_dbfs(samples: np.ndarray) -> float:
    """RMS level in dBFS of samples normalised to [-1, 1]."""
    if samples.size == 0:
        return -120.0
    mean_sq = float(np.mean(samples.astype(np.float64) ** 2))
    if mean_sq <= 0.0:
        return -120.0
    return 20.0 * math.log10(math.sqrt(mean_sq))


class LocalKeywordSpotter:
    """Streaming, CPU-only wake-word detector (sherpa-onnx streaming zipformer KWS).

    Thread-safe; each instance owns its own spotter + stream, so several instances can coexist.
    The model is loaded lazily on the first :meth:`try_load` / :meth:`prewarm` / :meth:`feed`.
    """

    def __init__(self, cfg: KWSConfig | None = None, *, verify: VerifyFn | None = None):
        self.cfg = cfg or KWSConfig()
        self._verify = verify
        self._lock = threading.Lock()
        self._spotter: Any = None
        self._stream: Any = None
        self._error: str | None = None
        self._surface_map: dict[str, str] = {}
        self._model_dir: Path | None = None
        self._audio_time_s = 0.0
        self._recent = bytearray()
        self._recent_max = int(self.cfg.verify_window_s * SAMPLE_RATE) * 2
        self._gate_open = False
        self._gate_quiet = 0
        self._preroll: list[np.ndarray] = []
        self._preroll_max = max(1, int(self.cfg.gate_preroll_ms / 30.0))

    # -- introspection ------------------------------------------------------
    @property
    def name(self) -> str:
        return f"local:kws-zipformer-zh-en-3m-chunk{self.cfg.chunk_size}"

    @property
    def available(self) -> bool:
        """True once the model is loaded and :meth:`feed` can be used."""
        return self._spotter is not None and self._stream is not None

    @property
    def error(self) -> str | None:
        """Reason the spotter is unavailable (``None`` while healthy)."""
        return self._error

    @property
    def keywords(self) -> tuple[str, ...]:
        return tuple(self.cfg.keywords)

    @property
    def model_dir(self) -> Path | None:
        return self._model_dir

    @property
    def audio_time_s(self) -> float:
        """Seconds of audio fed since the last :meth:`reset`."""
        return self._audio_time_s

    # -- loading ------------------------------------------------------------
    def _load_sync(self) -> bool:
        try:
            import sherpa_onnx
        except ImportError as exc:
            self._error = "sherpa-onnx is not installed (pip install sherpa-onnx)"
            print(f"[KWS] WARNING: keyword spotting unavailable: {self._error} ({exc})", file=sys.stderr, flush=True)
            return False
        try:
            model_dir = resolve_kws_dir(self.cfg.model_dir)
            needs_lexicon = any(not _is_cjk(k.strip()) and "@" not in k for k in self.cfg.keywords)
            if self.cfg.auto_download:
                ensure_kws_model(model_dir, chunk_size=self.cfg.chunk_size, with_lexicon=needs_lexicon)
            for fname in (_ENCODER.format(chunk=self.cfg.chunk_size), _DECODER.format(chunk=self.cfg.chunk_size),
                         _JOINER.format(chunk=self.cfg.chunk_size), _TOKENS):
                if not (model_dir / fname).is_file():
                    raise FileNotFoundError(f"{fname} not found in {model_dir}")
            lexicon = _load_lexicon(model_dir / _LEXICON) if needs_lexicon else None
            keywords_file, surface_map = build_keywords_file(self.cfg.keywords, model_dir, lexicon=lexicon)
            t0 = time.perf_counter()
            spotter = sherpa_onnx.KeywordSpotter(
                tokens=str(model_dir / _TOKENS),
                encoder=str(model_dir / _ENCODER.format(chunk=self.cfg.chunk_size)),
                decoder=str(model_dir / _DECODER.format(chunk=self.cfg.chunk_size)),
                joiner=str(model_dir / _JOINER.format(chunk=self.cfg.chunk_size)),
                keywords_file=str(keywords_file),
                num_threads=self.cfg.num_threads,
                keywords_score=self.cfg.keywords_score,
                keywords_threshold=self.cfg.keywords_threshold,
                num_trailing_blanks=self.cfg.num_trailing_blanks,
                max_active_paths=self.cfg.max_active_paths,
                provider="cpu",
            )
            stream = spotter.create_stream()
        except Exception as exc:
            self._spotter = None
            self._stream = None
            self._error = f"{type(exc).__name__}: {exc}"
            print(f"[KWS] WARNING: keyword spotting unavailable ({self._error})", file=sys.stderr, flush=True)
            return False
        self._spotter = spotter
        self._stream = stream
        self._surface_map = surface_map
        self._model_dir = model_dir
        self._error = None
        print(
            f"[KWS] Loaded {self.name} in {(time.perf_counter() - t0) * 1000:.0f}ms "
            f"({model_dir}, keywords={list(surface_map.values())})",
            flush=True,
        )
        return True

    def try_load(self) -> bool:
        """Load the model if needed.  Never raises; returns :attr:`available`."""
        with self._lock:
            if self.available:
                return True
            return self._load_sync()

    async def prewarm(self) -> bool:
        """Async, non-blocking model load (mirrors ``LocalSenseVoiceASR.prewarm``)."""
        return await asyncio.to_thread(self.try_load)

    # -- streaming ----------------------------------------------------------
    def reset(self) -> None:
        """Clear detector state and the audio-time base (call between sessions/utterances)."""
        with self._lock:
            self._audio_time_s = 0.0
            self._recent.clear()
            self._preroll.clear()
            self._gate_open = False
            self._gate_quiet = 0
            if self.available:
                self._spotter.reset_stream(self._stream)

    def _require(self) -> Any:
        if self.available:
            return self._spotter
        if not self.try_load():
            raise KWSUnavailableError(f"keyword spotting unavailable: {self._error}")
        return self._spotter

    def feed(self, pcm16: bytes | bytearray | memoryview | np.ndarray, rate: int = SAMPLE_RATE) -> list[KWSEvent]:
        """Feed 16-bit mono PCM of any length; returns the detections produced by this chunk.

        ``rate`` may differ from 16 kHz (the audio is linearly resampled); anything outside
        8 kHz-96 kHz is rejected with :class:`ValueError`.
        """
        spotter = self._require()
        if not isinstance(rate, int) or rate < 8000 or rate > 96000:
            raise ValueError(f"unsupported sample rate {rate!r} (expected 8000-96000 Hz, 16000 preferred)")
        t0 = time.perf_counter()
        samples = _as_int16(pcm16)
        if samples.size == 0:
            return []
        offset_s = self._audio_time_s + samples.size / float(rate)
        # sherpa-onnx expects float32 in [-1, 1]; raw int16 silently degrades accuracy.
        float_samples = samples.astype(np.float32) / 32768.0
        feed16k = float_samples if rate == SAMPLE_RATE else _resample(float_samples, rate, SAMPLE_RATE)
        events: list[KWSEvent] = []
        with self._lock:
            self._audio_time_s = offset_s
            if self._verify is not None:
                self._recent.extend((feed16k * 32768.0).astype(np.int16).tobytes())
                if len(self._recent) > self._recent_max:
                    del self._recent[: len(self._recent) - self._recent_max]
            if self.cfg.gate_dbfs is not None and not self._gate(feed16k):
                return events
            events = self._decode(spotter, feed16k, offset_s, t0)
        return events

    def _gate(self, samples16k: np.ndarray) -> bool:
        """Optional energy gate: only run the encoder while there is speech-ish energy."""
        loud = _rms_dbfs(samples16k) >= self.cfg.gate_dbfs
        if loud or self._gate_open:
            if not self._gate_open:
                for chunk in self._preroll:
                    self._stream.accept_waveform(SAMPLE_RATE, chunk)
                self._preroll.clear()
                self._gate_open = True
            if loud:
                self._gate_quiet = 0
            else:
                self._gate_quiet += 1
                if self._gate_quiet >= self._preroll_max:
                    self._gate_open = False
                    self._gate_quiet = 0
                    self._spotter.reset_stream(self._stream)
            return True
        self._preroll.append(samples16k.copy())
        if len(self._preroll) > self._preroll_max:
            self._preroll.pop(0)
        return False

    def _decode(self, spotter: Any, samples16k: np.ndarray, offset_s: float, t0: float) -> list[KWSEvent]:
        stream = self._stream
        stream.accept_waveform(SAMPLE_RATE, samples16k)
        events: list[KWSEvent] = []
        while spotter.is_ready(stream):
            spotter.decode_stream(stream)
            detected = spotter.get_result(stream)
            if not detected:
                continue
            raw = spotter.keyword_spotter.get_result(stream)
            tokens = tuple(spotter.tokens(stream))
            timestamps = tuple(spotter.timestamps(stream))
            spotter.reset_stream(stream)  # always reset: a fresh state for the next keyword
            backend_score = getattr(raw, "score", None)
            score: float = 1.0
            source = "none"
            if isinstance(backend_score, (int, float)) and not isinstance(backend_score, bool):
                score = float(backend_score)
                source = "backend"
            if self._verify is not None:
                verdict = self._verify(bytes(self._recent), SAMPLE_RATE)
                if isinstance(verdict, bool):
                    if not verdict:
                        continue
                else:
                    score = float(verdict)
                    source = "verifier"
                    if score <= 0.0:
                        continue
            events.append(
                KWSEvent(
                    keyword=self._surface_map.get(detected, detected),
                    score=score,
                    offset_s=offset_s,
                    score_source=source,
                    tokens=tokens,
                    timestamps=timestamps,
                    elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                )
            )
        return events

    async def aclose(self) -> None:
        return None


def _as_int16(pcm: bytes | bytearray | memoryview | np.ndarray) -> np.ndarray:
    if isinstance(pcm, np.ndarray):
        arr = pcm
        if arr.dtype != np.int16:
            raise ValueError(f"expected int16 samples, got {arr.dtype}")
    else:
        buf = bytes(pcm)
        if len(buf) < 2:
            return np.empty(0, dtype=np.int16)
        arr = np.frombuffer(buf[: len(buf) - (len(buf) % 2)], dtype=np.int16)
    return arr.reshape(-1) if arr.ndim > 1 else arr


def _resample(samples: np.ndarray, src_rate: int, dst_rate: int) -> np.ndarray:
    """Linear resampling of float32 samples (mirrors ``mic.iter_wav_pcm16``)."""
    if samples.size == 0 or src_rate == dst_rate:
        return samples.astype(np.float32, copy=False)
    new_len = max(1, int(round(samples.size * dst_rate / float(src_rate))))
    x = np.linspace(0.0, samples.size - 1, new_len, dtype=np.float64)
    out = np.interp(x, np.arange(samples.size, dtype=np.float64), samples.astype(np.float64))
    return out.astype(np.float32)


def make_kws(cfg: KWSConfig | None = None, *, verify: VerifyFn | None = None) -> LocalKeywordSpotter:
    """Factory mirroring ``make_vad``/``make_asr``: never raises, degrades to *unavailable*."""
    try:
        return LocalKeywordSpotter(cfg, verify=verify)
    except Exception as exc:  # pragma: no cover - only for exotic configs
        print(f"[KWS] WARNING: keyword spotting disabled ({exc})", file=sys.stderr, flush=True)
        fallback = KWSConfig(keywords=DEFAULT_KEYWORDS)
        obj = LocalKeywordSpotter(fallback, verify=verify)
        obj._error = f"{type(exc).__name__}: {exc}"
        return obj
