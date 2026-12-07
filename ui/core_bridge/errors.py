"""Human-readable core-connection error handling.

UI→core traffic flows through ``ui/core_bridge/transport.py``.  When the agent
core is down the raw ``httpx`` text (``connection refused``, ``errno 111``, ...)
is useless to the user.  This module resolves the right hint and is the single
place that knows the core-offline message.

The translation is resolved at call time (``tr(...)``), never at import time,
so language switching stays correct and there is no import-order dependency on
the Qt/i18n machinery.  ``core_process`` is imported lazily for the same reason.
"""

_CONNECTION_PHRASES = (
    'all connection attempts failed',
    'all attempts failed',
    'connection refused',
    'connecterror',
    'errno 111',
    'failed to establish a new connection',
    'server disconnected',
)


def _to_text(error):
    if isinstance(error, str):
        return error
    try:
        return str(error)
    except Exception:
        return type(error).__name__


def is_connection_failure(error_or_text) -> bool:
    """Case-insensitive match on the raw ``httpx`` connection-failure phrases."""
    text = _to_text(error_or_text or '')
    lowered = text.casefold()
    return any(phrase in lowered for phrase in _CONNECTION_PHRASES)


def _core_is_running() -> bool:
    """Is the agent core reachable?  Lazy import avoids a circular chain
    (transport -> errors -> process_manager -> transport)."""
    try:
        from ui.core_bridge.process_manager import core_process
        return bool(core_process.is_running())
    except Exception:
        return False


def describe_core_error(error) -> str:
    """Return the core-offline hint when the error text is itself a raw
    connection failure, otherwise return the text unchanged.

    The core-offline hint is emitted only on real connection-phrase matches.
    A core that is merely unreachable for the liveness flag does not mask
    genuine model-provider errors (4xx/5xx from an API profile, misconfigured
    credentials): those keep their original text so the user sees the cause.
    """
    text = _to_text(error)
    if is_connection_failure(text):
        from ui.i18n import tr
        return tr('core_disabled_hint')
    return text


def describe_core_status() -> str:
    """Hint for the core-status indicator: the offline hint when the core is
    down, otherwise an empty string (the caller knows the real state).

    Unlike ``describe_core_error`` this consults the liveness flag, which is
    the right signal for a status label rather than for an error panel.
    """
    if _core_is_running():
        return ''
    from ui.i18n import tr
    return tr('core_disabled_hint')


class CoreUnavailable(RuntimeError):
    """A transport-layer failure talking to the agent core.

    Carries the resolved hint text so every consumer that stringifies the
    exception (skills menu, pipeline menu, module view, memory manager, ...)
    shows the translated message instead of raw ``httpx`` text.
    """

    def __init__(self, error, message=None):
        self.message = message if message is not None else describe_core_error(error)
        super().__init__(self.message)
