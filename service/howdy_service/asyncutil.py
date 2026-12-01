"""Tiny coroutine trampoline on the GLib main loop.

Coroutines are generators that `yield` a Pending; the driver resumes them with the
result (or throws the error) once it resolves. Compose with `yield from`.
"""
import threading
from typing import Any, Callable, Generator, Optional

from gi.repository import Gio, GLib


class Pending:
    def __init__(self) -> None:
        self._done = False
        self._value: Any = None
        self._error: Optional[BaseException] = None
        self._callbacks: list = []

    def resolve(self, value: Any = None, error: Optional[BaseException] = None) -> None:
        if self._done:
            return
        self._done, self._value, self._error = True, value, error
        for cb in self._callbacks:
            cb(value, error)
        self._callbacks.clear()

    def then(self, cb: Callable[[Any, Optional[BaseException]], None]) -> None:
        if self._done:
            cb(self._value, self._error)
        else:
            self._callbacks.append(cb)


def run(gen: Generator, on_result: Callable[[Any], None], on_error: Callable[[BaseException], None]) -> None:
    def step(value: Any, error: Optional[BaseException]) -> None:
        try:
            pending = gen.throw(error) if error is not None else gen.send(value)
        except StopIteration as stop:
            on_result(stop.value)
            return
        except BaseException as exc:  # noqa: BLE001 - forwarded to the D-Bus caller
            on_error(exc)
            return
        pending.then(step)

    step(None, None)


def in_thread(fn: Callable[[], Any]) -> Pending:
    """Run fn in a worker thread, resolve on the main loop."""
    pending = Pending()

    def worker() -> None:
        try:
            result, error = fn(), None
        except BaseException as exc:  # noqa: BLE001
            result, error = None, exc
        GLib.idle_add(lambda: pending.resolve(result, error) and False)

    threading.Thread(target=worker, daemon=True).start()
    return pending


def subprocess_run(argv: list[str], timeout: int = 30, env: Optional[dict] = None,
                   cwd: Optional[str] = None) -> Pending:
    """Run argv (never a shell); resolves to (exit_status, merged_output)."""
    pending = Pending()
    launcher = Gio.SubprocessLauncher.new(Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_MERGE)
    launcher.setenv("PATH", "/usr/sbin:/usr/bin:/sbin:/bin:/usr/local/bin", True)
    launcher.setenv("LC_ALL", "C.UTF-8", True)
    for key, val in (env or {}).items():
        launcher.setenv(key, val, True)
    if cwd:
        launcher.set_cwd(cwd)
    try:
        proc = launcher.spawnv(argv)
    except GLib.Error as exc:
        GLib.idle_add(lambda: pending.resolve(None, OSError(exc.message)) and False)
        return pending

    cancellable = Gio.Cancellable()
    timed_out = []

    def on_timeout() -> bool:
        timed_out.append(True)
        proc.force_exit()
        return False

    timer = GLib.timeout_add_seconds(timeout, on_timeout)

    def on_done(source: Gio.Subprocess, result: Gio.AsyncResult) -> None:
        GLib.source_remove(timer) if not timed_out else None
        try:
            _ok, out, _err = source.communicate_utf8_finish(result)
        except GLib.Error as exc:
            pending.resolve(None, OSError(exc.message))
            return
        status = source.get_exit_status() if source.get_if_exited() else -1
        if timed_out:
            pending.resolve((-1, (out or "") + "\nTimed out"))
        else:
            pending.resolve((status, out or ""))

    proc.communicate_utf8_async(None, cancellable, on_done)
    return pending
