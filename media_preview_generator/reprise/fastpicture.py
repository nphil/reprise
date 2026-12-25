"""The compiled half of the picture comparison (``native/picture.c``), and how it is built and found.

Comparing two files that are framed or graded differently reduces every full-size frame to its canonical picture and
measures every pair on the processor. In numpy that was three quarters of an analysis, and nothing else in the app ran
meanwhile. The compiled functions give the same bytes several times faster and let other threads run.

``canonical`` and ``recurrence`` hold the definitions, in numpy, and use them whenever this module answers None: the
library was not built (a source checkout), or a shape it does not take. The image builds it with
``python3 fastpicture.py``. ``REPRISE_NATIVE_PICTURE=0`` switches it off.
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from pathlib import Path

SOURCE = Path(__file__).with_name("native") / "picture.c"
LIBRARY = SOURCE.with_name("libpicture.so")
KILL_SWITCH = "REPRISE_NATIVE_PICTURE"
# No contraction and no fast math: a fused or reordered operation rounds differently from numpy.
FLAGS = ("-O3", "-std=gnu11", "-ffp-contract=off", "-fPIC", "-shared", "-Wall", "-Werror")


def build(target=LIBRARY):
    """Compile the library with the C compiler (``CC``, else ``cc``). Raises when that fails."""
    subprocess.run([os.environ.get("CC", "cc"), *FLAGS, "-o", str(target), str(SOURCE), "-lm"], check=True)
    return target


def load(path=LIBRARY):
    """The library, or None when it is switched off, not built, or not for this machine."""
    if os.environ.get(KILL_SWITCH, "1").strip() == "0" or not Path(path).is_file():
        return None
    try:
        library = ctypes.CDLL(str(path))
        plane, excess = library.reprise_plane, library.reprise_excess
        tiles, deviation = library.reprise_tiles, library.reprise_deviation
    except (OSError, AttributeError):
        return None
    pointer, size, whole, real = ctypes.c_void_p, ctypes.c_int64, ctypes.c_int, ctypes.c_double
    plane.argtypes = [
        *(pointer, size, size, size, whole),
        *(pointer, whole, pointer, whole),
        *(real, whole, real, pointer),
    ]
    excess.argtypes = [pointer, pointer, whole, whole, pointer, ctypes.c_float, real, ctypes.POINTER(real)]
    tiles.argtypes = [pointer, whole, whole, pointer]
    deviation.argtypes = [pointer, whole, whole, ctypes.POINTER(real)]
    plane.restype = excess.restype = tiles.restype = deviation.restype = whole
    return library


library = load()


if __name__ == "__main__":
    print(build(*map(Path, sys.argv[1:2])))
