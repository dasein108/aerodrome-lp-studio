import json

from aero_lp import cli


def parse(output):
    return json.loads(output.strip())


def test_tokens_json_envelope(capsys):
    assert cli.main(["tokens"]) == 0
    data = parse(capsys.readouterr().out)
    assert data["success"] is True
    assert "timestamp" in data
    assert "WETH" in data["data"]["tokens"]


def test_backtest_neutral_offline(monkeypatch, capsys):
    monkeypatch.setattr(cli, "pair_price_path", lambda *a, **k: [1.0, 1.01, 1.02, 1.01, 1.0])
    rc = cli.main(
        [
            "backtest",
            "neutral",
            "--hours",
            "5",
            "--capital",
            "1000",
            "--range-width-ticks",
            "10",
            "--tick-spacing",
            "50",
        ]
    )
    assert rc == 0
    data = parse(capsys.readouterr().out)
    assert data["success"] is True
    assert data["data"]["strategy"] == "neutral"
    assert data["data"]["hours"] == 5
    assert "return_pct" in data["data"]


def test_write_command_defaults_to_dry_run(monkeypatch, capsys):
    class FakeExecutor:
        def __init__(self, *args, **kwargs):
            assert kwargs["dry_run"] is True

        def stake(self, token_id, gauge):
            return {"token_id": token_id, "gauge": gauge, "dry_run": True}

    monkeypatch.setattr(cli, "AerodromeExecutor", FakeExecutor)
    rc = cli.main(["stake", "123", "--gauge", "0x0000000000000000000000000000000000000001"])
    assert rc == 0
    data = parse(capsys.readouterr().out)
    assert data["success"] is True
    assert data["data"]["mode"] == "dry_run"


def test_help_exits_zero(capsys):
    try:
        cli.main(["--help"])
    except SystemExit as exc:
        assert exc.code == 0
    assert "Aerodrome LP CLI" in capsys.readouterr().out


def test_schema_returns_command_contract(capsys):
    rc = cli.main(["schema", "backtest", "neutral"])
    assert rc == 0
    data = parse(capsys.readouterr().out)
    assert data["success"] is True
    assert data["data"]["command"] == "backtest neutral"
    assert "return_pct" in data["data"]["schema"]["key_outputs"]


def test_doctor_returns_preflight_checks(capsys):
    rc = cli.main(["doctor"])
    assert rc == 0
    data = parse(capsys.readouterr().out)
    assert data["success"] is True
    assert "checks" in data["data"]
    assert any(check["name"] == "known_tokens" for check in data["data"]["checks"])


def test_runtime_error_has_diagnosis(monkeypatch, capsys):
    class FakeDiscovery:
        def __init__(self, *args, **kwargs):
            pass

        def get_pool_state(self, pool):
            raise TimeoutError("RPC timeout")

    monkeypatch.setattr(cli, "PoolDiscovery", FakeDiscovery)
    rc = cli.main(["pool-state", "0x0000000000000000000000000000000000000000"])
    assert rc == 1
    data = parse(capsys.readouterr().out)
    assert data["success"] is False
    err = data["data"]["error"]
    assert err["command"] == "pool-state"
    assert err["diagnosis"]["category"] == "network_or_rpc"
