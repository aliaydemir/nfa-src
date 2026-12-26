"""A time in an HTML report.

The report carries the time of the server; /css/local-time.js shows it on the
clock of the viewer, as the pages that draw their tables in the browser do.
"""

import time


def local_time(epoch, short=False):
    """The HTML of one time; ``short`` leaves the date out."""
    epoch = int(epoch)
    text = time.strftime("%H:%M:%S" if short else "%Y-%m-%d %H:%M:%S",
                         time.localtime(epoch))
    return '<nfa-time at="%d"%s>%s</nfa-time>' % (epoch, " short" if short else "", text)
