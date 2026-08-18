from __future__ import annotations
from dataclasses import dataclass, field
from typing import Callable, Optional
DEFAULT_SENTINEL = '<<INSERT_TABLE>>'
DEFAULT_HOLDBACK = max(24, len(DEFAULT_SENTINEL) + 4)

@dataclass
class FlushedChunk:
    kind: str
    content: str

@dataclass
class SentinelSubstitution:
    table_block: Optional[str]
    'The Python-rendered table to substitute at the sentinel. None\n    on educational/conversational turns disables substitution and\n    `feed()` just buffers + flushes prose.'
    sentinel: str = DEFAULT_SENTINEL
    holdback: int = DEFAULT_HOLDBACK
    _buffer: str = field(default='', init=False)
    _emitted: bool = field(default=False, init=False)

    def feed(self, text: str) -> list[FlushedChunk]:
        out: list[FlushedChunk] = []
        if not text:
            return out
        self._buffer += text
        while self.table_block is not None and (not self._emitted) and (self.sentinel in self._buffer):
            idx = self._buffer.find(self.sentinel)
            pre = self._buffer[:idx]
            if pre:
                out.append(FlushedChunk('prose', pre))
            out.append(FlushedChunk('table', self.table_block))
            self._buffer = self._buffer[idx + len(self.sentinel):]
            self._emitted = True
        while self.table_block is None and self.sentinel in self._buffer:
            idx = self._buffer.find(self.sentinel)
            pre = self._buffer[:idx]
            if pre:
                out.append(FlushedChunk('prose', pre))
            self._buffer = self._buffer[idx + len(self.sentinel):]
        if len(self._buffer) > self.holdback:
            safe = self._buffer[:-self.holdback]
            self._buffer = self._buffer[-self.holdback:]
            if safe:
                out.append(FlushedChunk('prose', safe))
        return out

    def finalize(self) -> list[FlushedChunk]:
        out: list[FlushedChunk] = []
        if self._buffer and self.table_block is not None and (not self._emitted) and (self.sentinel in self._buffer):
            idx = self._buffer.find(self.sentinel)
            pre = self._buffer[:idx]
            post = self._buffer[idx + len(self.sentinel):]
            if pre:
                out.append(FlushedChunk('prose', pre))
            out.append(FlushedChunk('table', self.table_block))
            self._emitted = True
            if post:
                out.append(FlushedChunk('prose', post))
            self._buffer = ''
        elif self._buffer:
            remaining = self._buffer
            if self.table_block is None:
                remaining = remaining.replace(self.sentinel, '')
            if remaining:
                out.append(FlushedChunk('prose', remaining))
            self._buffer = ''
        if self.table_block is not None and (not self._emitted):
            out.append(FlushedChunk('table', self.table_block))
            self._emitted = True
        return out

    @property
    def emitted(self) -> bool:
        return self._emitted

    @property
    def buffer_len(self) -> int:
        return len(self._buffer)
