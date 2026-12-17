"""Preparation of large request bodies off the event loop.

Preparing a ``response.create`` frame fingerprints and serializes its whole
input. For a conversation that carries inline images that is hundreds of
milliseconds of uninterrupted work, and while it runs on the event loop no
other socket is served. A body of at least ``HEAVY_BODY_BYTES`` does those
steps in a worker thread, where the serializer hands the interpreter back
between input items (see ``app.core.utils.encoded_json``). Smaller bodies stay
inline: the thread hop would cost more than the work.

The size is carried from where it is known for free, the client frame and the
stored history it expands to, never measured by another pass over the body.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable

HEAVY_BODY_BYTES = 1024 * 1024


def is_heavy_body(size: int) -> bool:
    return size >= HEAVY_BODY_BYTES


async def run_body_work[**P, T](heavy: bool, work: Callable[P, T], /, *args: P.args, **kwargs: P.kwargs) -> T:
    """Run ``work`` inline, or in a worker thread when the body is heavy.

    The heavy path suspends the caller, so it can be cancelled while ``work``
    is still running; the caller owns any cleanup that needs.
    """
    if not heavy:
        return work(*args, **kwargs)
    return await asyncio.to_thread(work, *args, **kwargs)
