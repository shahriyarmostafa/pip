"""Persistent local WinRT OCR worker for fast screen-text discovery on Windows."""

from __future__ import annotations

import atexit
from dataclasses import dataclass
import difflib
import json
from pathlib import Path
import queue
import re
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any

from open_skydive.driver import win32_capture
from open_skydive.models import Rect, UIElement


@dataclass(frozen=True, slots=True)
class OcrWord:
    """Single word recognized by Windows.Media.Ocr in physical screen pixels."""

    text: str
    rect: Rect
    line: int


_POWERSHELL_WORKER_SCRIPT = r"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
  $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
function Await($WinRtTask, $ResultType) {
  $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
  $netTask = $asTask.Invoke($null, @($WinRtTask))
  $netTask.Wait(-1) | Out-Null
  $netTask.Result
}
[void][Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime]
[void][Windows.Storage.FileAccessMode,Windows.Storage,ContentType=WindowsRuntime]
[void][Windows.Storage.Streams.IRandomAccessStream,Windows.Storage.Streams,ContentType=WindowsRuntime]
[void][Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
[void][Windows.Graphics.Imaging.SoftwareBitmap,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
[void][Windows.Media.Ocr.OcrEngine,Windows.Media.Ocr,ContentType=WindowsRuntime]
[void][Windows.Media.Ocr.OcrResult,Windows.Media.Ocr,ContentType=WindowsRuntime]
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) {
  [Console]::Out.WriteLine('ERR_NO_ENGINE')
  [Console]::Out.Flush()
  exit 2
}
[Console]::Out.WriteLine('READY')
[Console]::Out.Flush()
while ($true) {
  $imgPath = [Console]::In.ReadLine()
  if ($null -eq $imgPath -or $imgPath -eq 'EXIT') { break }
  if (-not $imgPath.Trim()) {
    [Console]::Out.WriteLine('[]')
    [Console]::Out.Flush()
    continue
  }
  $fs = $null
  $stream = $null
  $bmp = $null
  try {
    $fs = [System.IO.File]::Open($imgPath, [System.IO.FileMode]::Open, [System.IO.FileAccess]::Read, [System.IO.FileShare]::ReadWrite)
    $stream = [System.IO.WindowsRuntimeStreamExtensions]::AsRandomAccessStream($fs)
    $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $bmp = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
    $ocr = Await ($engine.RecognizeAsync($bmp)) ([Windows.Media.Ocr.OcrResult])
    $out = New-Object System.Collections.Generic.List[object]
    $lineIdx = 0
    foreach ($ln in $ocr.Lines) {
      foreach ($wd in $ln.Words) {
        $br = $wd.BoundingRect
        $out.Add(@{
          t = [string]$wd.Text
          x = [int][Math]::Round($br.X)
          y = [int][Math]::Round($br.Y)
          w = [int][Math]::Round($br.Width)
          h = [int][Math]::Round($br.Height)
          l = $lineIdx
        })
      }
      $lineIdx++
    }
    $json = ConvertTo-Json -InputObject $out -Compress -Depth 3
    if ([string]::IsNullOrEmpty($json)) { $json = '[]' }
    [Console]::Out.WriteLine($json)
    [Console]::Out.Flush()
  } catch {
    [Console]::Out.WriteLine('[]')
    [Console]::Out.Flush()
  } finally {
    if ($null -ne $bmp) { try { $bmp.Dispose() } catch {} }
    if ($null -ne $stream) { try { $stream.Dispose() } catch {} }
    if ($null -ne $fs) { try { $fs.Dispose() } catch {} }
  }
}
"""


def _script_path() -> Path:
    cache_dir = Path(__file__).resolve().parent.parent.parent / ".cache"
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        return cache_dir / "ocr_worker.ps1"
    except OSError:
        return Path(tempfile.gettempdir()) / "open_skydive_ocr_worker.ps1"


def _frame_path() -> Path:
    cache_dir = Path(__file__).resolve().parent.parent.parent / ".cache"
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        return cache_dir / "ocr_frame.bmp"
    except OSError:
        return Path(tempfile.gettempdir()) / "open_skydive_ocr_frame.bmp"


def _norm_ocr_text(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\s]+", " ", (text or "").lower())).strip()


def _union_rect(words: list[OcrWord]) -> Rect:
    return Rect(
        left=min(w.rect.left for w in words),
        top=min(w.rect.top for w in words),
        right=max(w.rect.right for w in words),
        bottom=max(w.rect.bottom for w in words),
    )


def find_text_match(words: list[OcrWord], query: str) -> tuple[str, Rect] | None:
    """Locate the best matching word/phrase/line in OCR output and return (label, screen_rect)."""
    q_norm = _norm_ocr_text(query)
    if not q_norm or not words:
        return None
    q_tokens = q_norm.split()

    lines: dict[int, list[OcrWord]] = {}
    for w in words:
        if w.rect.right > w.rect.left and w.rect.bottom > w.rect.top:
            lines.setdefault(w.line, []).append(w)

    best_score = -1
    best_result: tuple[str, Rect] | None = None

    def _consider(score: int, label: str, rect: Rect) -> None:
        nonlocal best_score, best_result
        if rect.right - rect.left <= 2 or rect.bottom - rect.top <= 2:
            return
        if score > best_score:
            best_score = score
            best_result = (label, rect)

    for ln_words in lines.values():
        ordered = sorted(ln_words, key=lambda item: item.rect.left)
        norm_tokens = [_norm_ocr_text(w.text) for w in ordered]
        full_norm = " ".join(tok for tok in norm_tokens if tok)
        if not full_norm:
            continue

        # 1. Exact full-line match (highest priority: standalone button like "Reels").
        if full_norm == q_norm:
            label = " ".join(w.text for w in ordered).strip()
            _consider(115, label, _union_rect(ordered))
            continue

        # 2. Exact contiguous word-span match inside a line.
        span_len = len(q_tokens)
        if span_len <= len(ordered):
            for i in range(len(ordered) - span_len + 1):
                chunk = ordered[i : i + span_len]
                chunk_norm = " ".join(_norm_ocr_text(w.text) for w in chunk).strip()
                if chunk_norm == q_norm:
                    label = " ".join(w.text for w in chunk).strip()
                    bonus = 5 if len(ordered) <= span_len + 1 else 0
                    _consider(100 + bonus, label, _union_rect(chunk))

        # 3. Substring match within the line.
        if q_norm in full_norm:
            label = " ".join(w.text for w in ordered).strip()
            penalty = min(30, max(0, len(full_norm) - len(q_norm)))
            _consider(80 - penalty, label, _union_rect(ordered))

        # 4. Fuzzy match against single words or same-length contiguous spans.
        if span_len == 1:
            standalone_bonus = 10 if len(ordered) == 1 else 0
            for w, tok in zip(ordered, norm_tokens, strict=False):
                if not tok or len(tok) < 3:
                    continue
                ratio = difflib.SequenceMatcher(None, q_norm, tok).ratio()
                if ratio >= 0.80:
                    _consider(int(ratio * 75) + standalone_bonus, w.text.strip(), w.rect)
        elif span_len <= len(ordered):
            for i in range(len(ordered) - span_len + 1):
                chunk = ordered[i : i + span_len]
                chunk_norm = " ".join(_norm_ocr_text(w.text) for w in chunk).strip()
                if not chunk_norm:
                    continue
                ratio = difflib.SequenceMatcher(None, q_norm, chunk_norm).ratio()
                if ratio >= 0.80:
                    label = " ".join(w.text for w in chunk).strip()
                    _consider(int(ratio * 75), label, _union_rect(chunk))

    return best_result


def group_words_into_elements(
    words: list[OcrWord],
    start_id: int = 1,
    max_items: int = 28,
) -> list[UIElement]:
    """Group OCR words into clickable row segments, splitting on wide horizontal gaps."""
    if max_items <= 0 or not words:
        return []
    heights = [max(1, w.rect.bottom - w.rect.top) for w in words]
    median_h = float(statistics.median(heights)) if heights else 14.0
    gap_limit = max(24.0, median_h * 2.5)

    lines: dict[int, list[OcrWord]] = {}
    for w in words:
        if w.text.strip() and w.rect.right > w.rect.left and w.rect.bottom > w.rect.top:
            lines.setdefault(w.line, []).append(w)

    segments: list[list[OcrWord]] = []
    for line_idx in sorted(lines):
        ordered = sorted(lines[line_idx], key=lambda item: item.rect.left)
        cur: list[OcrWord] = []
        for w in ordered:
            if cur and (w.rect.left - cur[-1].rect.right) > gap_limit:
                segments.append(cur)
                cur = [w]
            else:
                cur.append(w)
        if cur:
            segments.append(cur)

    elements: list[UIElement] = []
    next_id = start_id
    for seg in segments:
        if len(elements) >= max_items:
            break
        label = " ".join(w.text.strip() for w in seg if w.text.strip()).strip()[:60]
        if len(label) < 2:
            continue
        elements.append(
            UIElement(
                id=next_id,
                role="Text",
                name=label,
                rect=_union_rect(seg),
                state="ocr",
            )
        )
        next_id += 1
    return elements


class _WinRTOcrWorker:
    """Single long-lived hidden PowerShell process running Windows.Media.Ocr."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._out_q: queue.Queue[str | None] = queue.Queue()
        self._reader: threading.Thread | None = None
        self._ready = False
        self._frame = _frame_path()
        self._frame_idx = 0
        self._script = _script_path()

    def _start_locked(self) -> bool:
        if sys.platform != "win32":
            return False
        if self._proc is not None and self._proc.poll() is None and self._ready:
            return True
        self._stop_locked()
        self._out_q = queue.Queue()
        try:
            self._script.parent.mkdir(parents=True, exist_ok=True)
            self._script.write_text(_POWERSHELL_WORKER_SCRIPT.strip() + "\n", encoding="utf-8")
        except Exception:
            return False
        kwargs: dict[str, Any] = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.DEVNULL,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "bufsize": 1,
        }
        create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if create_no_window:
            kwargs["creationflags"] = create_no_window
        try:
            proc = subprocess.Popen(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-NonInteractive",
                    "-NoLogo",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(self._script),
                ],
                **kwargs,
            )
        except Exception:
            return False
        self._proc = proc

        def _pump() -> None:
            try:
                assert proc.stdout is not None
                for line in proc.stdout:
                    self._out_q.put(line.rstrip("\r\n"))
            except Exception:
                pass
            finally:
                self._out_q.put(None)

        self._reader = threading.Thread(target=_pump, name="winrt-ocr-reader", daemon=True)
        self._reader.start()

        try:
            ready_line = self._wait_line_locked(timeout=8.0)
            if ready_line == "READY":
                self._ready = True
                return True
        except Exception:
            pass
        self._stop_locked()
        return False

    def _wait_line_locked(self, timeout: float) -> str | None:
        deadline = time.monotonic() + max(0.1, timeout)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            try:
                item = self._out_q.get(timeout=remaining)
            except queue.Empty:
                return None
            if item is None:
                return None
            stripped = item.strip()
            if stripped:
                return stripped

    def _stop_locked(self) -> None:
        proc = self._proc
        self._proc = None
        self._ready = False
        if proc is not None:
            try:
                if proc.stdin is not None and proc.poll() is None:
                    proc.stdin.write("EXIT\n")
                    proc.stdin.flush()
            except Exception:
                pass
            try:
                if proc.poll() is None:
                    proc.kill()
            except Exception:
                pass

    def warm(self) -> bool:
        with self._lock:
            return self._start_locked()

    def recognize_file(
        self,
        image_path: Path,
        offset_x: int,
        offset_y: int,
        timeout: float = 1.5,
        scale_x: float = 1.0,
        scale_y: float = 1.0,
    ) -> list[OcrWord]:
        with self._lock:
            for attempt in range(2):
                if not self._start_locked():
                    return []
                assert self._proc is not None and self._proc.stdin is not None
                try:
                    self._proc.stdin.write(f"{image_path}\n")
                    self._proc.stdin.flush()
                    raw = self._wait_line_locked(timeout=timeout)
                except Exception:
                    raw = None
                if raw is not None:
                    return _parse_ocr_json(raw, offset_x, offset_y, scale_x=scale_x, scale_y=scale_y)
                self._stop_locked()
                if attempt == 1:
                    return []
        return []

    def recognize_rect(self, rect: Rect) -> list[OcrWord]:
        if sys.platform != "win32" or rect.right <= rect.left or rect.bottom <= rect.top:
            return []
        img = win32_capture.capture_region_image(rect)
        scale_x = 1.0
        scale_y = 1.0
        if img.width > 1280:
            from PIL import Image

            new_w = 1280
            new_h = max(1, int(round(img.height * (new_w / img.width))))
            scale_x = img.width / float(new_w)
            scale_y = img.height / float(new_h)
            img = img.resize((new_w, new_h), Image.Resampling.BILINEAR)
        slot = self._frame_idx % 2
        self._frame_idx += 1
        frame_file = self._frame.with_name(f"{self._frame.stem}_{slot}{self._frame.suffix}")
        try:
            frame_file.parent.mkdir(parents=True, exist_ok=True)
            img.save(frame_file, format="BMP")
        except Exception:
            return []
        return self.recognize_file(frame_file, rect.left, rect.top, scale_x=scale_x, scale_y=scale_y)

    def shutdown(self) -> None:
        with self._lock:
            self._stop_locked()


def _parse_ocr_json(
    raw: str,
    offset_x: int,
    offset_y: int,
    *,
    scale_x: float = 1.0,
    scale_y: float = 1.0,
) -> list[OcrWord]:
    try:
        parsed = json.loads(raw)
    except Exception:
        return []
    items = [parsed] if isinstance(parsed, dict) else (parsed if isinstance(parsed, list) else [])
    words: list[OcrWord] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        text = str(item.get("t") or "").strip()
        if not text:
            continue
        try:
            x = int(round(int(item.get("x", 0)) * scale_x)) + offset_x
            y = int(round(int(item.get("y", 0)) * scale_y)) + offset_y
            w = max(1, int(round(int(item.get("w", 0)) * scale_x))) if int(item.get("w", 0)) > 0 else 0
            h = max(1, int(round(int(item.get("h", 0)) * scale_y))) if int(item.get("h", 0)) > 0 else 0
            line = int(item.get("l", 0))
        except (TypeError, ValueError):
            continue
        if w <= 0 or h <= 0:
            continue
        words.append(OcrWord(text=text, rect=Rect(x, y, x + w, y + h), line=line))
    return words


_WORKER = _WinRTOcrWorker()
atexit.register(_WORKER.shutdown)


def prewarm_ocr() -> None:
    """Start and warm the persistent WinRT OCR worker on a background daemon thread."""
    if sys.platform != "win32":
        return
    threading.Thread(target=_WORKER.warm, name="winrt-ocr-prewarm", daemon=True).start()


def shutdown_ocr() -> None:
    """Terminate the persistent WinRT OCR worker cleanly."""
    _WORKER.shutdown()


def ocr_window(rect: Rect) -> list[OcrWord]:
    """Capture a window rectangle and recognize all visible words with screen-space bounds."""
    return _WORKER.recognize_rect(rect)


def find_text_in_window(rect: Rect, query: str) -> tuple[str, Rect] | None:
    """Run local WinRT OCR on rect and find the best matching visible label."""
    words = ocr_window(rect)
    return find_text_match(words, query)


def extract_ocr_elements(rect: Rect, start_id: int = 1, max_items: int = 28) -> list[UIElement]:
    """Run local WinRT OCR on rect and convert visible text groups into clickable UIElements."""
    if max_items <= 0:
        return []
    words = ocr_window(rect)
    return group_words_into_elements(words, start_id=start_id, max_items=max_items)
