# SPDX-License-Identifier: Apache-2.0
import pytest

import docval
from docval import cli


def test_package_version():
    assert docval.__version__ == "0.1.0"


def test_cli_without_command_prints_help(capsys):
    assert cli.main([]) == 0
    assert "docval" in capsys.readouterr().out


def test_cli_version(capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["--version"])
    assert exc.value.code == 0
    assert "docval 0.1.0" in capsys.readouterr().out
