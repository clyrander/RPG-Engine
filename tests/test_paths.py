from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from app.config import PROJECT_ROOT, RESOURCE_ROOT, load_settings

# Pretend to be a PyInstaller bundle before the app is imported.
BUNDLED = """
import json, sys
sys.frozen, sys._MEIPASS, sys.executable = True, sys.argv[1], sys.argv[2]
from app.config import RESOURCE_ROOT, load_settings
print(json.dumps([str(RESOURCE_ROOT), str(load_settings().data_dir)]))
"""


def test_paths_from_source_are_in_the_project():
    assert RESOURCE_ROOT == PROJECT_ROOT
    assert load_settings({}).data_dir == (PROJECT_ROOT / "data").resolve()


@pytest.mark.parametrize(
    ("dotenv", "expected"), [("", "data"), ("RPG_DATA_DIR=./saves\n", "saves")]
)
def test_bundled_data_is_kept_beside_the_executable(tmp_path, dotenv, expected):
    bundle, folder = tmp_path / "bundle", tmp_path / "install"
    folder.mkdir()
    (folder / ".env").write_text(dotenv, encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-c", BUNDLED, str(bundle), str(folder / "rpg-engine")],
        capture_output=True,
        text=True,
        check=True,
        cwd=PROJECT_ROOT,
        env={key: value for key, value in os.environ.items() if key != "RPG_DATA_DIR"},
    )
    assert json.loads(result.stdout) == [str(bundle), str((folder / expected).resolve())]
