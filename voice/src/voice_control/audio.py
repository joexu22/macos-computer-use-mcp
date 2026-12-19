"""Low-latency bidirectional PCM audio I/O via sounddevice with pre-roll & optional hands-free VAD."""

from __future__ import annotations

import asyncio
import collections
import threading
import time
from typing import Callable

import numpy as np
import sounddevice as sd


class AudioIO:
    """Captures 16kHz int16 mic audio (PTT or hands-free energy-VAD + echo gate) and plays 24kHz audio."""

    def __init__(
        self,
        loop: asyncio.AbstractEventLoop,
        *,
        input_rate: int = 16000,
        output_rate: int = 24000,
        chunk_ms: int = 40,
        preroll_ms: int = 320,
        hands_free: bool = False,
        continuous_mic: bool = False,
        vad_rms_threshold: float = 800.0,
        vad_silence_ms: int = 900,
        vad_min_speech_chunks: int = 2,
        echo_tail_s: float = 0.6,
        on_speech_start: Callable[[], None] | None = None,
        on_speech_end: Callable[[], None] | None = None,
    ) -> None:
        self._loop = loop
        self.input_rate = input_rate
        self.output_rate = output_rate
        self._chunk_ms = max(10, int(chunk_ms))
        self._in_frames = int(input_rate * self._chunk_ms / 1000)
        self._out_frames = int(output_rate * self._chunk_ms / 1000)
        preroll_chunks = max(0, int(preroll_ms / self._chunk_ms))

        self.hands_free = hands_free
        self._vad_enabled = hands_free and not continuous_mic
        self._continuous_mic = continuous_mic
        self._vad_rms_threshold = float(vad_rms_threshold)
        self._vad_silence_chunks_limit = max(1, int(vad_silence_ms / self._chunk_ms))
        self._vad_min_speech_chunks = max(1, int(vad_min_speech_chunks))
        self._echo_tail_s = float(echo_tail_s)
        self._on_speech_start = on_speech_start
        self._on_speech_end = on_speech_end

        self.mic_queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=250)
        self._in_lock = threading.Lock()
        self._recording = False  # manual PTT active
        self._vad_speaking = False
        self._vad_onset_chunks = 0
        self._vad_silence_chunks = 0
        self._preroll: collections.deque[bytes] = collections.deque(maxlen=preroll_chunks)

        self._out_lock = threading.Lock()
        self._out_chunks: collections.deque[bytes] = collections.deque()
        self._out_leftover = b""
        self._last_output_time = 0.0
        self._sfx_pcm = b""
        self._last_sfx_time = 0.0

        self._in_stream: sd.RawInputStream | None = None
        self._out_stream: sd.RawOutputStream | None = None

    def set_continuous_mic(self, enabled: bool) -> None:
        """Enable/disable raw continuous mic streaming (for full-duplex open-mic mode)."""
        with self._in_lock:
            self._continuous_mic = enabled
            if enabled:
                self._vad_speaking = False
                self._vad_onset_chunks = 0
                self._vad_silence_chunks = 0

    def set_vad_enabled(self, enabled: bool) -> None:
        """Change runtime VAD independently of the initial hands-free setting."""
        with self._in_lock:
            self._vad_enabled = enabled
            if not self._vad_enabled:
                self._vad_speaking = False
                self._vad_onset_chunks = 0
                self._vad_silence_chunks = 0

    def set_recording(self, active: bool) -> None:
        """Enable/disable manual PTT recording; on enable, flush pre-roll chunks."""
        flushed: list[bytes] = []
        with self._in_lock:
            if active and not self._recording:
                if not self._vad_speaking:
                    flushed = list(self._preroll)
                self._preroll.clear()
                self._vad_speaking = False
                self._vad_silence_chunks = 0
            self._recording = active

        for chunk in flushed:
            self._loop.call_soon_threadsafe(self._push_mic_chunk, chunk)

    def enqueue_output(self, pcm_bytes: bytes, *, sfx: bool = False) -> None:
        """Queue speech, or mix a UI cue on the next callback without waiting for speech."""
        if not pcm_bytes:
            return
        with self._out_lock:
            if sfx:
                # Latest cue wins; a burst of actions must never build an audio backlog.
                self._sfx_pcm = pcm_bytes
                self._last_sfx_time = time.monotonic()
                return
            self._out_chunks.append(pcm_bytes)
            self._last_output_time = time.monotonic()

    def has_pending_output(self) -> bool:
        with self._out_lock:
            return bool(self._out_chunks or self._out_leftover or self._sfx_pcm)

    def _is_speaker_active(self, *, include_sfx: bool = True) -> bool:
        with self._out_lock:
            if self._out_chunks or self._out_leftover:
                return True
            now = time.monotonic()
            return (now - self._last_output_time) < self._echo_tail_s or (
                include_sfx and (bool(self._sfx_pcm) or now - self._last_sfx_time < 0.06)
            )

    def clear_output(self) -> None:
        """Immediately silence queued assistant audio (for barge-in or kill switch)."""
        with self._out_lock:
            self._out_chunks.clear()
            self._out_leftover = b""
            self._last_output_time = 0.0
            self._sfx_pcm = b""
            self._last_sfx_time = 0.0

    def start(self) -> None:
        self._in_stream = sd.RawInputStream(
            samplerate=self.input_rate,
            channels=1,
            dtype="int16",
            blocksize=self._in_frames,
            callback=self._input_callback,
        )
        self._out_stream = sd.RawOutputStream(
            samplerate=self.output_rate,
            channels=1,
            dtype="int16",
            blocksize=self._out_frames,
            callback=self._output_callback,
        )
        self._in_stream.start()
        self._out_stream.start()

    def stop(self) -> None:
        self.set_recording(False)
        self.set_vad_enabled(False)
        self.clear_output()
        if self._in_stream is not None:
            self._in_stream.stop()
            self._in_stream.close()
            self._in_stream = None
        if self._out_stream is not None:
            self._out_stream.stop()
            self._out_stream.close()
            self._out_stream = None

    def _input_callback(self, indata, frames, time_info, status) -> None:
        chunk = bytes(indata)
        fire_start = False
        fire_end = False
        to_send: list[bytes] = []

        with self._in_lock:
            # Manual push-to-talk always takes priority (ungated for instant barge-in).
            if self._recording:
                to_send.append(chunk)
            elif self._continuous_mic:
                # Full-duplex open-mic echo gate: while the assistant is speaking out of the
                # MacBook speakers (plus echo tail), stream silence keepalive instead of raw
                # speaker echo so the model never transcribes its own voice as [user].
                if self._is_speaker_active(include_sfx=False):
                    to_send.append(bytes(len(chunk)))
                else:
                    to_send.append(chunk)
            elif self._vad_enabled:
                # Echo gate: don't trigger hands-free VAD on assistant's own speaker output
                if self._is_speaker_active():
                    self._preroll.clear()
                    self._vad_onset_chunks = 0
                    # Gate new VAD triggers on cues, but preserve mic samples in a
                    # just-opened turn so the listening chime cannot clip words.
                    if self._vad_speaking and self._is_speaker_active(include_sfx=False):
                        self._vad_speaking = False
                        self._vad_silence_chunks = 0
                        fire_end = True
                    elif self._vad_speaking:
                        to_send.append(chunk)
                else:
                    samples = np.frombuffer(chunk, dtype=np.int16)
                    rms = float(np.sqrt(np.mean(samples.astype(np.float32) ** 2))) if samples.size else 0.0
                    if not self._vad_speaking:
                        self._preroll.append(chunk)
                        if rms >= self._vad_rms_threshold:
                            self._vad_onset_chunks += 1
                            if self._vad_onset_chunks >= self._vad_min_speech_chunks:
                                self._vad_speaking = True
                                self._vad_onset_chunks = 0
                                self._vad_silence_chunks = 0
                                to_send.extend(self._preroll)
                                self._preroll.clear()
                                fire_start = True
                        else:
                            self._vad_onset_chunks = 0
                    else:
                        to_send.append(chunk)
                        if rms < self._vad_rms_threshold:
                            self._vad_silence_chunks += 1
                            if self._vad_silence_chunks >= self._vad_silence_chunks_limit:
                                self._vad_speaking = False
                                self._vad_silence_chunks = 0
                                fire_end = True
                        else:
                            self._vad_silence_chunks = 0
            else:
                self._preroll.append(chunk)

        if fire_start and self._on_speech_start is not None:
            self._on_speech_start()
        for c in to_send:
            self._loop.call_soon_threadsafe(self._push_mic_chunk, c)
        if fire_end and self._on_speech_end is not None:
            self._on_speech_end()

    def _push_mic_chunk(self, chunk: bytes) -> None:
        if self.mic_queue.full():
            try:
                self.mic_queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            self.mic_queue.put_nowait(chunk)
        except asyncio.QueueFull:
            pass

    def _output_callback(self, outdata, frames, time_info, status) -> None:
        needed = frames * 2  # mono int16 = 2 bytes per frame
        buf = bytearray()

        with self._out_lock:
            if self._out_leftover:
                take = self._out_leftover[:needed]
                buf.extend(take)
                self._out_leftover = self._out_leftover[len(take):]

            while len(buf) < needed and self._out_chunks:
                nxt = self._out_chunks.popleft()
                rem = needed - len(buf)
                if len(nxt) <= rem:
                    buf.extend(nxt)
                else:
                    buf.extend(nxt[:rem])
                    self._out_leftover = nxt[rem:]

            if buf:
                self._last_output_time = time.monotonic()
            effect = self._sfx_pcm[:needed]
            self._sfx_pcm = self._sfx_pcm[needed:]
            if effect:
                self._last_sfx_time = time.monotonic()

        if len(buf) < needed:
            buf.extend(b"\x00" * (needed - len(buf)))

        if effect:
            speech = np.frombuffer(buf, dtype="<i2").astype(np.int32)
            cue = np.frombuffer(effect, dtype="<i2")
            speech[:len(cue)] += cue
            buf = np.clip(speech, -32768, 32767).astype("<i2").tobytes()
        outdata[:] = np.frombuffer(buf, dtype=np.uint8)
