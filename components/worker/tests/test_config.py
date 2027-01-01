from pathlib import Path

import pytest

from sayori_worker.config import ConfigError, Onward, load

TEXT = """
data = "{data}"
deny_read = ["{root}/private"]
[inbox]
url = "http://127.0.0.1:1/"
token_file = "{root}/conf/token"
[projects.P]
repo = "{root}/repo"
tests = {{ ok = "true" }}
"""


def write(tmp_path, data):
    (tmp_path / "conf").mkdir()
    (tmp_path / "conf/token").write_text("KEY-MARKER\n")
    file = tmp_path / "conf/worker.toml"
    file.write_text(TEXT.format(root=tmp_path, data=data))
    return str(file)


def test_load(tmp_path):
    config = load(write(tmp_path, tmp_path / "data"))
    assert (config.inbox_url, config.inbox_token, config.model) == (
        "http://127.0.0.1:1",
        "KEY-MARKER",
        "sonnet",
    )
    assert {tmp_path / "conf", tmp_path / "private"} <= set(config.deny_read)
    assert Path.home() in config.deny_read and Path("/tmp") in config.deny_read
    assert config.project("P").base == "main"
    with pytest.raises(ConfigError):
        config.project("Q")


def test_data_in_the_settings_folder_is_refused(tmp_path):
    with pytest.raises(ConfigError, match="outside"):
        load(write(tmp_path, tmp_path / "conf/data"))


def test_missing_settings_do_not_show_the_path(tmp_path):
    with pytest.raises(ConfigError) as exc:
        load(str(tmp_path / "SECRET.toml"))
    assert "SECRET" not in str(exc.value)


@pytest.mark.parametrize(
    ("more", "want"),
    [
        ("", None),
        ('[ahead]\nhidden = [" Mars ", "b"]', ("Mars", "b")),
        ("[ahead]", ConfigError),
        ("[ahead]\nhidden = []", ConfigError),
        ('[ahead]\nhidden = "Mars"', ConfigError),
        ('[ahead]\nhidden = ["a", " "]', ConfigError),
    ],
)
def test_the_words_to_hide(tmp_path, more, want):
    file = write(tmp_path, tmp_path / "data")
    Path(file).write_text(Path(file).read_text() + more)
    if want is ConfigError:
        with pytest.raises(ConfigError):
            load(file)
    else:
        assert load(file).hidden == want


@pytest.mark.parametrize(
    ("more", "want"),
    [
        ("", None),
        ("[onward]", Onward(2, 60, 0.8)),
        ("[onward]\ntimes = 0\nminutes = 5\nused = 1", Onward(0, 5, 1)),
        ("[onward]\ntimes = 11", ConfigError),
        ("[onward]\ntimes = true", ConfigError),
        ("[onward]\nminutes = 0", ConfigError),
        ("[onward]\nminutes = 1.5", ConfigError),
        ("[onward]\nused = 80", ConfigError),
        ("[onward]\nused = nan", ConfigError),
        ("[onward]\nhours = 1", ConfigError),
        ("onward = 1", ConfigError),
    ],
)
def test_how_far_it_goes_on(tmp_path, more, want):
    file = write(tmp_path, tmp_path / "data")
    head = Path(file).read_text()
    Path(file).write_text(f"{more}\n{head}" if more.startswith("onward") else head + more)
    if want is ConfigError:
        with pytest.raises(ConfigError):
            load(file)
    else:
        assert load(file).onward == want
