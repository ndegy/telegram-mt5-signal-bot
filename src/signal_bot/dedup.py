"""Scarto dei segnali ripubblicati identici (es. USDJPY #3385–#3387, ripetuto dopo 15 minuti)."""

from datetime import datetime, timedelta

from .parser import Signal


class SignalDeduplicator:
    def __init__(self, window: timedelta = timedelta(hours=24)):
        self.window = window
        self._seen: dict[tuple, datetime] = {}

    def is_duplicate(self, signal: Signal, at: datetime) -> bool:
        """True se lo stesso segnale è già arrivato nella finestra; altrimenti lo registra."""
        self._seen = {k: t for k, t in self._seen.items() if at - t <= self.window}
        if signal.key in self._seen:
            return True
        self._seen[signal.key] = at
        return False
