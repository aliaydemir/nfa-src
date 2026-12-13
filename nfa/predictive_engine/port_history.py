"""Working storage for a scoring run's optical, BER and congestion histories."""

from collections.abc import Mapping, Sequence
import pickle
import zlib

# How many of a port's newest samples are kept apart from the older ones, and
# how many of the older ones are put away at a time.
#
# Every writer after the first only touches a port's newest samples: the
# current readings, the published rows, the dozen entries of the BER history.
# While a port was one record in the backing file, each of them read and wrote
# the whole of it. A fabric of 51,000 ports collected every ten minutes fills a
# day of congestion history with 144 samples a port and the optical one with
# 100: scoring it took 2.5 times as long as with the histories of its first two
# hours, most of it reading and writing samples nothing had changed.
TAIL = 16
CHUNK = 64


def _packed(samples):
    return zlib.compress(pickle.dumps(samples, protocol=4), level=1)


def _plain(samples):
    # The newest samples of a port are written by every writer that touches
    # them and read by the next: packing them each time cost as much as
    # reading them. The older ones are written once and are packed.
    return pickle.dumps(samples, protocol=4)


class _Port:
    """Where the samples of one port are in the backing file."""

    __slots__ = ("chunks", "older", "plain", "oldest", "newest", "tail", "kept", "ordered", "last")

    def __init__(self):
        # (offset, size, expand) of the samples put away, oldest first:
        # ``expand`` builds the samples of a record that was put away unbuilt.
        self.chunks = []
        self.older = 0        # how many they are
        self.plain = 0        # how many of them were put away unbuilt
        self.oldest = None    # the least and the greatest of their timestamps
        self.newest = None
        self.tail = None      # (offset, size, room) of the samples added last
        self.kept = 0         # how many they are
        self.ordered = True   # no sample was added with a time before another's
        self.last = None      # the greatest timestamp of all of them


class PortSeries(Sequence):
    """The samples of one port in time order.

    The older ones are read from the backing file only when something asks
    for more than the newest: ``series[-1]`` and a search from the end that
    stops early do not.
    """

    __slots__ = ("_history", "_key", "_port", "_tail", "_all")

    def __init__(self, history, key, port):
        self._history = history
        self._key = key
        self._port = port
        self._tail = None
        self._all = None

    def __len__(self):
        return self._port.older + self._port.kept

    def __bool__(self):
        return len(self) > 0

    @property
    def plain(self):
        """How many of the oldest samples are put away unbuilt, and can stay so."""
        return self._port.plain if self._all is None and self._port.ordered else 0

    def rest(self):
        """The samples other than those, in time order."""
        samples = []
        for offset, size, expand in self._port.chunks:
            if expand is None:
                samples.extend(self._history._read((offset, size)))
        self._history._finalized(samples)
        samples.extend(self._newest())
        return samples

    def _newest(self):
        if self._tail is None:
            tail = self._history._read_newest(self._port.tail) if self._port.tail else []
            self._history._finalized(tail)
            self._tail = tail
        return self._tail

    def _whole(self):
        if self._all is None:
            port = self._port
            if port.ordered:
                # In time order as they were added: the newest are the last.
                samples = self._history._older(port)
                self._history._finalized(samples)
                samples.extend(self._newest())
            else:
                samples = self._history._older(port)
                samples.extend(self._history._read_newest(port.tail) if port.tail else [])
                self._history._finalized(samples)
            self._all = samples
        return self._all

    def __getitem__(self, index):
        if isinstance(index, slice):
            return self._whole()[index]
        length = len(self)
        if index < 0:
            index += length
        if not 0 <= index < length:
            raise IndexError("sample index out of range")
        if self._all is None and self._port.ordered and index >= self._port.older:
            return self._newest()[index - self._port.older]
        return self._whole()[index]

    def __iter__(self):
        return iter(self._whole())

    def __reversed__(self):
        if self._all is None and self._port.ordered:
            yield from reversed(self._newest())
            if self._port.older:
                yield from reversed(self._whole()[:self._port.older])
        else:
            yield from reversed(self._whole())


class PortHistory(Mapping):
    """Keep one editable port in memory while retaining every sample on disk.

    Writers work on one port at a time and finish editing a sample before
    they ask for the next port: ``near`` finds the sample a reading belongs
    to and ``add`` appends a new one. Scoring reads series by key for
    fleet-wide peer comparisons. The backing file is an anonymous temporary
    file created by the analyzer itself. Only data written by this instance
    is deserialized.

    A port's newest samples are one record of the file and the older ones are
    put away in records of their own, which are read again only when a
    reading falls among them or the whole series is asked for.
    """

    def __init__(self, stream):
        self._stream = stream
        self._index = {}
        self._active_key = None
        self._active_series = None
        # Whether the active series is all of the port, none of it put away.
        self._active_whole = False
        # Called with every list of samples that is read for scoring.
        self.finalize = None

    def __len__(self):
        return len(self._index)

    def __iter__(self):
        return iter(self._index)

    def __getitem__(self, key):
        port = self._index[key]
        if key == self._active_key:
            self.flush()
        return PortSeries(self, key, port)

    # ---- the backing file ----

    def _read(self, place):
        offset, size = place
        self._stream.seek(offset)
        return pickle.loads(zlib.decompress(self._stream.read(size)))

    def _read_newest(self, place):
        offset, size, _ = place
        self._stream.seek(offset)
        return pickle.loads(self._stream.read(size))

    def _write(self, samples):
        data = _packed(samples)
        offset = self._stream.seek(0, 2)
        self._stream.write(data)
        return offset, len(data)

    def _write_newest(self, samples, previous=None):
        """Write a port's newest samples over those it had, where they fit."""
        data = _plain(samples)
        if previous and len(data) <= previous[2]:
            offset, room = previous[0], previous[2]
            self._stream.seek(offset)
            self._stream.write(data)
        else:
            # A sample grows as each writer fills in what it read: room for
            # that is left, or the record would move to the end of the file
            # with every writer and leave its old place unused.
            offset = self._stream.seek(0, 2)
            room = len(data) + len(data) // 2 + 64
            self._stream.write(data)
            self._stream.write(bytes(room - len(data)))
        return offset, len(data), room

    def _older(self, port):
        samples = []
        for offset, size, expand in port.chunks:
            stored = self._read((offset, size))
            samples.extend(stored if expand is None else expand(stored))
        return samples

    def _finalized(self, samples):
        if self.finalize is not None and samples:
            self.finalize(samples)

    def _put_away(self, port, series, count):
        """Move the first ``count`` samples of the active series to a record of their own."""
        older = series[:count]
        port.chunks.append(self._write(older) + (None,))
        port.older += count
        stamps = [sample.timestamp for sample in older]
        port.oldest = min(stamps) if port.oldest is None else min(port.oldest, min(stamps))
        port.newest = max(stamps) if port.newest is None else max(port.newest, max(stamps))
        del series[:count]
        self._active_whole = False

    # ---- one port at a time ----

    def _activate(self, key, default=None, whole=False):
        if key != self._active_key:
            self.flush()
            port = self._index.get(key)
            if port is None:
                port = self._index[key] = _Port()
                series = default if default is not None else []
            else:
                series = self._read_newest(port.tail) if port.tail else []
            self._active_key = key
            self._active_series = series
            self._active_whole = not port.chunks
        port = self._index[key]
        if whole and not self._active_whole:
            self._active_series[:0] = self._older(port)
            port.chunks = []
            port.older = port.plain = 0
            port.oldest = port.newest = None
            self._active_whole = True
        return port

    def near(self, key, timestamp, reach):
        """The sample added last among those within ``reach`` seconds of ``timestamp``."""
        if key not in self._index:
            return None
        port = self._activate(key)
        if port.last is not None and timestamp - port.last > reach:
            return None
        series = self._active_series
        for sample in reversed(series):
            if abs(sample.timestamp - timestamp) <= reach:
                return sample
        if (not self._active_whole and port.older
                and timestamp - port.newest <= reach and port.oldest - timestamp <= reach):
            kept = len(series)
            self._activate(key, whole=True)
            for sample in reversed(series[:len(series) - kept]):
                if abs(sample.timestamp - timestamp) <= reach:
                    return sample
        return None

    def add(self, key, sample):
        """Append a sample to a port's series."""
        port = self._activate(key)
        series = self._active_series
        series.append(sample)
        stamp = sample.timestamp
        if port.last is None or stamp >= port.last:
            port.last = stamp
        else:
            port.ordered = False
        if len(series) >= TAIL + CHUNK:
            self._put_away(port, series, CHUNK)

    def put_away_plain(self, key, stored, count, oldest, newest, expand):
        """Put away the first ``count`` samples of a port unbuilt.

        For a port that has no sample yet, and for samples in time order
        that say nothing but what ``stored`` holds of them: ``expand(stored)``
        builds them when a reading falls among them or scoring asks for the
        whole series. ``oldest`` and ``newest`` are the first and the last of
        their timestamps.
        """
        if key in self._index:
            raise ValueError(f"{key} already has samples")
        self.flush()
        port = self._index[key] = _Port()
        port.chunks.append(self._write(stored) + (expand,))
        port.older = port.plain = count
        port.oldest = oldest
        port.newest = port.last = newest

    def setdefault(self, key, default):
        """The whole series of a port, to edit in place."""
        self._activate(key, default, whole=True)
        return self._active_series

    def flush(self):
        key = self._active_key
        if key is None:
            return
        port = self._index[key]
        series = self._active_series
        if self._active_whole:
            # It may have been edited in place: see how it stands.
            stamps = [sample.timestamp for sample in series]
            port.last = max(stamps) if stamps else None
            port.ordered = all(a <= b for a, b in zip(stamps, stamps[1:]))
        if len(series) > TAIL:
            self._put_away(port, series, len(series) - TAIL)
        port.tail = self._write_newest(series, port.tail)
        port.kept = len(series)
        self._active_key = self._active_series = None
        self._active_whole = False
