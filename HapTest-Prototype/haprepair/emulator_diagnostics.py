"""Bounded, read-only attribution of a fresh emulator IO-APIC kernel panic."""
from datetime import datetime, tzinfo
import os
from pathlib import Path
import re

TAIL_BYTES = 128 * 1024
MARKER = "Kernel panic - not syncing: IO-APIC + timer doesn't work"
TIMESTAMP = re.compile(r'^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3,6})\s')


class KernelPanicWatch:
    def __init__(self, log_path: Path, *, started_at: datetime | None = None,
                 log_timezone: tzinfo | None = None):
        self.path = Path(log_path)
        self.started_at = started_at or datetime.now().astimezone()
        if self.started_at.tzinfo is None or self.started_at.utcoffset() is None:
            raise ValueError('Kernel diagnostic requires an aware attempt start time')
        self.log_timezone = log_timezone or datetime.now().astimezone().tzinfo
        self._seen = None
        try:
            info = self.path.stat()
            self._seen = (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size)
        except OSError:
            pass  # A missing log is not proof of either readiness or failure.

    def check(self) -> dict | None:
        try:
            with self.path.open('rb') as stream:
                info = os.fstat(stream.fileno())
                signature = (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size)
                if signature == self._seen:
                    return None
                stream.seek(max(0, info.st_size - TAIL_BYTES))
                raw = stream.read(TAIL_BYTES)
        except OSError:
            return None
        self._seen = signature
        now = datetime.now(self.started_at.tzinfo)
        for line in reversed(raw.decode('utf-8', errors='replace').splitlines()):
            if MARKER not in line:
                continue
            match = TIMESTAMP.match(line)
            if not match:
                continue
            try:
                observed = datetime.fromisoformat(match[1]).replace(tzinfo=self.log_timezone)
            except ValueError:
                continue
            if self.started_at <= observed <= now:
                return dict(code='io-apic-timer-kernel-panic', logPath=str(self.path),
                            logTimestamp=observed.isoformat(), startedAt=self.started_at.isoformat(),
                            line=line[:2048], boundedTailBytes=len(raw))
        return None
