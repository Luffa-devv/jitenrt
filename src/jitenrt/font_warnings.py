"""Keep fontconfig's configuration warnings out of the terminal and service log.
See docs/internals.md, "Fontconfig warnings"."""

from __future__ import annotations

import ctypes
import os
import sys
import tempfile

LIBRARY = "libfontconfig.so.1"
WARNING = b"Fontconfig warning:"


def load_fonts_quietly(library: str = LIBRARY) -> None:
    """Read fontconfig's configuration before GTK does, dropping only its warnings."""

    try:
        initialise = ctypes.CDLL(library).FcInit
        if sys.stderr is not None:
            sys.stderr.flush()
        terminal = os.dup(2)
    except (OSError, AttributeError):
        return
    try:
        with tempfile.TemporaryFile() as captured:
            os.dup2(captured.fileno(), 2)
            try:
                initialise()
            finally:
                os.dup2(terminal, 2)
            captured.seek(0)
            for line in captured:
                if not line.startswith(WARNING):
                    os.write(2, line)
    except OSError:
        pass
    finally:
        os.close(terminal)
