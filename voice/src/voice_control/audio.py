"""Low-latency bidirectional PCM audio I/O via sounddevice (PortAudio)."""

from __future__ import annotations

import asyncio
import collections
import threading

import numpy as np
import sounddevice as sd


class AudioIO:
    """Captures 16kHz int16 mic audio (gated by push-to-talk) and plays 24kHz int16 model audio."""

    def __init__(
        self,
        loop: asyncio.AbstractEventLoop,
        *,
        input_rate: int = 16000,
        output_rate: int = 24000,
        chunk_ms: int = 40,
    ) -> None:
        self._loop = loop
        self.input_rate = input_rate
        self.output_rate = output_rate
        self._in_frames = int(input_rate * chunk_ms / 1000)
        self._out_frames = int(output_rate * chunk_ms / 1000)

        self.mic_queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=200)
        self._recording = threading.Event()

        self._out_lock = threading.Lock()
        self._out_chunks: collections.deque[bytes] = collections.deque()
        self._out_leftover = b""

        self._in_stream: sd.RawInputStream | None = None
        self._out_stream: sd.RawOutputStream | None = None

    def set_recording(self, active: bool) -> None:
        if active:
            self._recording.set()
        else:
            self._recording.clear()

    def enqueue_output(self, pcm_bytes: bytes) -> None:
        if not pcm_bytes:
            return
        with self._out_lock:
            self._out_chunks.append(pcm_bytes)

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
        if not self._recording.is_set():
            return
        chunk = bytes(indata)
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
