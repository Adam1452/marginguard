from marginguard.cli import cmd_init


def test_init_creates_env_and_budgets_files(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)

    cmd_init(None)

    env_path = tmp_path / ".env"
    budgets_path = tmp_path / "budgets.yaml"
    assert env_path.exists()
    assert budgets_path.exists()
    assert "OPENAI_API_BASE" in env_path.read_text()
    assert "budgets:" in budgets_path.read_text()

    output = capsys.readouterr().out
    assert "created .env" in output
    assert "created budgets.yaml" in output


def test_init_does_not_overwrite_existing_files(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("MY_CUSTOM_SETTING=1\n")

    cmd_init(None)

    assert (tmp_path / ".env").read_text() == "MY_CUSTOM_SETTING=1\n"
    output = capsys.readouterr().out
    assert "already exists, leaving it alone" in output


def test_init_is_idempotent(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    cmd_init(None)
    cmd_init(None)  # should not raise or corrupt files on a second run

    assert (tmp_path / ".env").exists()
    assert (tmp_path / "budgets.yaml").exists()
