"""Working storage for a scoring run's optical, BER and congestion histories."""

from collections.abc import Mapping
import pickle
import zlib


class PortHistory(Mapping):
    """Keep one editable port in memory while retaining every sample on disk.

    Writers acquire a series through setdefault and finish editing before
    acquiring the next one. Scoring reads series by key for fleet-wide peer
    comparisons. The backing file is an anonymous temporary file created by
    the analyzer itself. Only data written by this instance is deserialized.
    """

    def __init__(self, stream):
        self._stream = stream
        self._index = {}
        self._active_key = None
        self._active_series = None

    def __len__(self):
        return len(self._index)

    def __iter__(self):
        return iter(self._index)

    def __getitem__(self, key):
        if key == self._active_key:
            return self._active_series
        offset, size = self._index[key]
        self._stream.seek(offset)
        return pickle.loads(zlib.decompress(self._stream.read(size)))

    def setdefault(self, key, default):
        if key != self._active_key:
            self.flush()
            series = self[key] if key in self._index else default
            self._index.setdefault(key, None)
            self._active_key = key
            self._active_series = series
        return self._active_series

    def flush(self):
        if self._active_key is None:
            return
        data = zlib.compress(pickle.dumps(self._active_series, protocol=4), level=1)
        previous = self._index[self._active_key]
        if previous and len(data) <= previous[1]:
            offset = self._stream.seek(previous[0])
        else:
            offset = self._stream.seek(0, 2)
        self._stream.write(data)
        self._index[self._active_key] = (offset, len(data))
        self._active_key = self._active_series = None
