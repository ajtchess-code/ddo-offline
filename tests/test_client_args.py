def test_client_extra_args_reach_the_command_line(tmp_path):
    from ddo_offline.config import OfflineConfig
    from ddo_offline.launcher import build_client_command

    cfg = OfflineConfig(client_extra_args="--wfilelog 0xFFFFFFFFFFFFFFFF")
    cmd = build_client_command(tmp_path / "dndclient64.exe", cfg, ticket="t")
    assert cmd[-2:] == ["--wfilelog", "0xFFFFFFFFFFFFFFFF"]
    assert build_client_command(tmp_path / "dndclient64.exe", OfflineConfig(), ticket="t")[-1] == "DDO"
