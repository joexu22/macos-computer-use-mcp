"""Low-latency bidirectional PCM audio I/O via sounddevice (PortAudio) with pre-roll buffer."""

from __future__ import annotations

import asyncio
import collections
import threading

import numpy as np
import sounddevice as sd


class AudioIO:
    """Captures 16kHz int16 mic audio (with 320ms pre-roll) and plays 24kHz int16 model audio."""

    def __init__(
        self,
        loop: asyncio.AbstractEventLoop,
        *,
        input_rate: int = 16000,
        output_rate: int = 24000,
        chunk_ms: int = 40,
        preroll_ms: int = 320,
    ) -> None:
        self._loop = loop
        self.input_rate = input_rate
        self.output_rate = output_rate
        self._in_frames = int(input_rate * chunk_ms / 1000)
        self._out_frames = int(output_rate * chunk_ms / 1000)
        preroll_chunks = max(0, int(preroll_ms / max(1, chunk_ms)))

        self.mic_queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=250)
        self._in_lock = threading.Lock()
        self._recording = False
        self._preroll: collections.deque[bytes] = collections.deque(maxlen=preroll_chunks)

        self._out_lock = threading.Lock()
        self._out_chunks: collections.deque[bytes] = collections.deque()
        self._out_leftover = b""

        self._in_stream: sd.RawInputStream | None = None
        self._out_stream: sd.RawOutputStream | None = None

    def set_recording(self, active: bool) -> None:
        """Enable/disable recording; on enable, flush pre-roll chunks so first words aren't clipped."""
        flushed: list[bytes] = []
        with self._in_lock:
            if active and not self._recording:
                flushed = list(self._preroll)
                self._preroll.clear()
            self._recording = active

        for chunk in flushed:
            self._loop.call_soon_threadsafe(self._push_mic_chunk, chunk)

    def enqueue_output(self, pcm_bytes: bytes) -> None:
        if not pcm_bytes:
            return
        with self._out_lock:
            self._out_chunks.append(pcm_bytes)

    def has_pending_output(self) -> bool:
        with self._out_lock:
            return bool(self._out_chunks or self._out_leftover)

    def clear_output(self) -> None:
        """Immediately silence queued assistant audio (for barge-in or kill switch)."""
        with self._out_lock:
            self._out_chunks.clear()
            self._out_leftover = b""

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
        with self._in_lock:
            if not self._recording:
                self._preroll.append(chunk)
                return
        self._loop.call_soon_threadsafe(self._push_mic_chunk, chunk)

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

        if len(buf) < needed:
            buf.extend(b"\x00" * (needed - len(buf)))

        outdata[:] = np.frombuffer(buf, dtype=np.uint8)
