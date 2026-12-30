"""The processes of an analysis, on a server that may refuse some of them."""

import concurrent.futures
import multiprocessing


class ProcessPoolExecutor(concurrent.futures.ProcessPoolExecutor):
    """A pool whose failure ends its processes.

    Where a limit (``ulimit -u``, the pids of a container) lets only some of
    them start, those wait for work that never comes. The analysis was then
    done in one process, and its program waited for them at its end, for ever.
    """

    def __exit__(self, exc_type, exc, traceback):
        if exc_type is not None and issubclass(exc_type, (OSError, RuntimeError)):
            for child in multiprocessing.active_children():
                child.terminate()
        return super().__exit__(exc_type, exc, traceback)
