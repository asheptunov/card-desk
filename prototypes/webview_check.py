"""Run a single-window pywebview check and close its desktop session."""

from concurrent.futures import Future

import webview


def run_check(window, check, gui="edgechromium"):
    result = Future()

    def exercise():
        try:
            result.set_result(check())
        except BaseException as error:
            result.set_exception(error)
        finally:
            window.destroy()

    webview.start(exercise, gui=gui)
    if not result.done():
        raise RuntimeError("The window closed before the check finished")
    return result.result()
