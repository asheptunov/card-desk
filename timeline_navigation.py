"""Reference time ruler for chart checks."""
import math
from datetime import datetime, timedelta


def tick_interval(seconds,pixels):
    target = seconds / max(1, pixels // 115)
    day = 86400
    intervals = (1,2,5,10,15,30,60,120,300,600,900,1800,3600,7200,10800,
                 21600,43200,day,2*day,7*day,14*day,28*day,91*day,365*day)
    return next((n for n in intervals if n >= target), max(365*day,math.ceil(target/day)*day))


def ruler(start, seconds, pixels, first, elapsed):
    day = 86400
    interval = tick_interval(seconds,pixels)
    origin = first if elapsed else datetime(1970,1,5)
    offset = math.ceil((start-origin).total_seconds()/interval)*interval
    while True:
        when = origin + timedelta(seconds=offset)
        delta = (when-start).total_seconds()
        if delta > seconds:
            break
        if elapsed:
            days, rest = divmod(offset,day)
            hours, rest = divmod(rest,3600)
            minutes, sec = divmod(rest,60)
            label = f"+{days}d" if interval >= day else f"+{days}d {hours:02}:{minutes:02}"
            if interval < 60:
                label += f":{sec:02}"
        elif interval >= day:
            label = when.strftime("%a %b %d" if seconds < 366*day else "%b %d %Y")
        else:
            label = when.strftime("%a %b %d\n%H:%M:%S" if interval < 60 else "%a %b %d\n%H:%M")
        yield delta / seconds, label
        offset += interval
