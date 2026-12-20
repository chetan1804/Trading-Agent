"""Run slow calculations in threads so the API can keep answering other requests."""

import asyncio
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from functools import partial

# A separate, small pool: long calculations queue behind each other instead of using
# up the default pool, which asyncio also needs for work such as DNS lookups.
MAX_CONCURRENT_CALCULATIONS = 4
_executor = ThreadPoolExecutor(
    max_workers=MAX_CONCURRENT_CALCULATIONS, thread_name_prefix="cpu-work"
)


async def run_cpu_bound[**P, T](
    function: Callable[P, T], /, *args: P.args, **kwargs: P.kwargs
) -> T:
    """Await `function(*args, **kwargs)` in a worker thread.

    The function must not change shared application state. Pass it a copy of any
    shared list that a request handled in the meantime could change.
    """
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(_executor, partial(function, *args, **kwargs))
