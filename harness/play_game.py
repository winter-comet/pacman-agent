import contextlib
import io
import os
import sys

from contest import capture  # installed into the venv by `pip install -e pacman-contest`

CONTEST_DIR = os.path.dirname(os.path.abspath(capture.__file__))

os.chdir(CONTEST_DIR)
sys.path.insert(0, CONTEST_DIR)

with contextlib.redirect_stdout(io.StringIO()):
    games = capture.run_games(**capture.read_command(sys.argv[1:]))

print(games[0].state.data.score)
