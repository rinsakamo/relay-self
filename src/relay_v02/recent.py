"""Bounded, volatile relevance history. Never an authority or durable record."""


def remember_recent(history, key, value, limit):
    """Retain the latest positive observations, retiring the least recent key."""
    history.pop(key, None)
    if len(history) >= limit:
        history.pop(next(iter(history)))
    history[key] = value
