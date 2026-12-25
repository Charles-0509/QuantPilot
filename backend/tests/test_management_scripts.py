from __future__ import annotations

import hashlib
import os
import socket
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
QUAN = ROOT / "scripts" / "quan"
INSTALLER = ROOT / "scripts" / "install.sh"
RELEASE_WORKFLOW = ROOT / ".github" / "workflows" / "release.yml"
README_FILE = ROOT / "README.md"
DEPLOYMENT_DOC = ROOT / "docs" / "DEPLOYMENT.md"


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_checksums(
    path: Path, quan_source: Path = QUAN, installer_source: Path = INSTALLER
) -> Path:
    path.write_text(
        f"{sha256_file(installer_source)}  install.sh\n{sha256_file(quan_source)}  quan\n"
    )
    return path


def executable(path: Path, content: str) -> Path:
    path.write_text(content)
    path.chmod(0o755)
    return path


def run_script(path: Path, *args: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(path), *args],
        text=True,
        capture_output=True,
        env=env,
        check=False,
        timeout=10,
    )


def fake_environment(tmp_path: Path) -> tuple[dict[str, str], Path]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker_log = tmp_path / "docker.log"
    executable(
        bin_dir / "docker",
        """#!/usr/bin/env bash
echo "$*" >> "$FAKE_DOCKER_LOG"
if [[ "$1" == "inspect" ]]; then
  if [[ -n "${FAKE_OLD_IMAGE:-}" ]]; then
    count="$(grep -c '^inspect ' "$FAKE_DOCKER_LOG")"
    if [[ "$count" == "1" ]]; then printf '%s\n' "$FAKE_OLD_IMAGE"; else printf '%s\n' "$FAKE_NEW_IMAGE"; fi
    exit 0
  fi
  exit 1
fi
if [[ "$1" == "images" ]]; then
  [[ -n "${FAKE_OLD_IMAGE_REF:-}" ]] && printf '%s|%s\n' "$FAKE_OLD_IMAGE_REF" "$FAKE_OLD_IMAGE"
  exit 0
fi
exit 0
""",
    )
    executable(
        bin_dir / "sudo",
        '#!/usr/bin/env bash\nexec "$@"\n',
    )
    checksums_file = write_checksums(tmp_path / "SHA256SUMS")
    executable(
        bin_dir / "curl",
        """#!/usr/bin/env bash
output=""
previous=""
url=""
for argument in "$@"; do
  if [[ "$previous" == "-o" ]]; then output="$argument"; fi
  if [[ "$argument" == http* ]]; then url="$argument"; fi
  previous="$argument"
done
if [[ "$url" == *"/api/health" ]]; then
  if [[ -n "${FAKE_HEALTH_SCRIPT:-}" ]]; then
    exec bash "$FAKE_HEALTH_SCRIPT"
  fi
  printf '%s\n' "${FAKE_HEALTH_JSON:-{\"status\":\"ok\",\"paper\":true,\"version\":\"1.3.4\"}}"
elif [[ "$url" == *"api.github.com"*"/releases/latest"* ]]; then
  [[ "${FAKE_LATEST_RELEASE_MISSING:-0}" == "1" ]] && exit 22
  printf '%s\n' "${FAKE_LATEST_RELEASE_JSON:-{\"tag_name\":\"v1.3.4\"}}"
elif [[ "$url" == *"api.github.com"* ]]; then
  printf '%s\n' "$FAKE_TAGS_JSON"
elif [[ "$url" == *"github.com/"*"/releases/download/"*"/quan" && -n "$output" ]]; then
  [[ "${FAKE_QUAN_DOWNLOAD_FAIL:-0}" == "1" ]] && exit 22
  cp "$FAKE_QUAN_SOURCE" "$output"
elif [[ "$url" == *"github.com/"*"/releases/download/"*"/SHA256SUMS" && -n "$output" ]]; then
  [[ "${FAKE_SHA256SUMS_MISSING:-0}" == "1" ]] && exit 22
  cp "$FAKE_SHA256SUMS_SOURCE" "$output"
else
  exit 22
fi
""",
    )
    environment = os.environ.copy()
    environment.update(
        {
            "PATH": f"{bin_dir}:{environment['PATH']}",
            "LC_ALL": "C",
            "LANG": "C",
            "FAKE_DOCKER_LOG": str(docker_log),
            "FAKE_TAGS_JSON": '[{"name":"v1.3.4"},{"name":"v1.3.3"}]',
            "FAKE_LATEST_RELEASE_JSON": '{"tag_name":"v1.3.4"}',
            "FAKE_QUAN_SOURCE": str(QUAN),
            "FAKE_SHA256SUMS_SOURCE": str(checksums_file),
        }
    )
    return environment, docker_log


def write_quan_config(
    path: Path,
    install_dir: Path,
    port: int = 10000,
    quan_bin: Path | None = None,
    image: str = "ghcr.io/charles-0509/quantpilot:1.3.3",
) -> None:
    path.write_text(
        "\n".join(
            [
                f"QUANTPILOT_DIR={install_dir}",
                f"COMPOSE_FILE={install_dir / 'docker-compose.yml'}",
                f"QUANTPILOT_PORT={port}",
                "REPO_SLUG=Charles-0509/QuantPilot",
                f"IMAGE={image}",
                f"QUAN_BIN_PATH={quan_bin or install_dir / 'quan'}",
                "",
            ]
        )
    )


def test_quan_update_reports_nothing_to_do(tmp_path: Path) -> None:
    environment, _ = fake_environment(tmp_path)
    install_dir = tmp_path / "quantpilot"
    install_dir.mkdir()
    (install_dir / "docker-compose.yml").write_text("services: {}\n")
    config = tmp_path / "quan.conf"
    write_quan_config(config, install_dir)
    environment["QUAN_CONFIG_FILE"] = str(config)
    environment["FAKE_HEALTH_JSON"] = '{"status":"ok","paper":true,"version":"1.3.4"}'

    result = run_script(QUAN, "update", env=environment)

    assert result.returncode == 0, result.stderr
    assert "Synchronizing QuantPilot package database" in result.stdout
    assert "Nothing to do" in result.stdout
    assert "quan upgrade" not in result.stdout


def test_quan_uses_chinese_for_chinese_locale_but_keeps_nothing_to_do(tmp_path: Path) -> None:
    environment, _ = fake_environment(tmp_path)
    install_dir = tmp_path / "quantpilot"
    install_dir.mkdir()
    config = tmp_path / "quan.conf"
    write_quan_config(config, install_dir)
    environment["QUAN_CONFIG_FILE"] = str(config)
    environment.pop("LC_ALL", None)
    environment.pop("LC_MESSAGES", None)
    environment["LANG"] = "zh_CN.UTF-8"
    environment["FAKE_HEALTH_JSON"] = '{"status":"ok","paper":true,"version":"1.3.4"}'

    update = run_script(QUAN, "update", env=environment)
    help_result = run_script(QUAN, "help", env=environment)

    assert update.returncode == 0, update.stderr
    assert "正在同步 QuantPilot 软件包数据库" in update.stdout
    assert "Nothing to do" in update.stdout
    assert "QuantPilot 管理命令" in help_result.stdout
    assert "检查是否有新的稳定版本" in help_result.stdout


def test_quan_locale_priority_allows_lc_all_to_override_lang(tmp_path: Path) -> None:
    environment, _ = fake_environment(tmp_path)
    config = tmp_path / "quan.conf"
    write_quan_config(config, tmp_path / "quantpilot")
    environment["QUAN_CONFIG_FILE"] = str(config)
    environment["LANG"] = "zh_CN.UTF-8"
    environment["LC_ALL"] = "C"

    result = run_script(QUAN, "help", env=environment)

    assert result.returncode == 0
    assert "QuantPilot management command" in result.stdout
    assert "QuantPilot 管理命令" not in result.stdout


def test_quan_update_reports_newer_version_and_ignores_prerelease(tmp_path: Path) -> None:
    environment, _ = fake_environment(tmp_path)
    install_dir = tmp_path / "quantpilot"
    install_dir.mkdir()
    config = tmp_path / "quan.conf"
    write_quan_config(config, install_dir)
    environment["QUAN_CONFIG_FILE"] = str(config)
    environment["FAKE_HEALTH_JSON"] = '{"status":"ok","paper":true,"version":"1.3.1"}'
    environment["FAKE_TAGS_JSON"] = '[{"name":"v1.9.9"}]'
    environment["FAKE_LATEST_RELEASE_JSON"] = '{"tag_name":"v1.3.4"}'

    result = run_script(QUAN, "update", env=environment)

    assert result.returncode == 0, result.stderr
    assert "quantpilot 1.3.1 -> 1.3.4" in result.stdout
    assert "Run 'quan upgrade' to update." in result.stdout

    environment["FAKE_LATEST_RELEASE_JSON"] = '{"tag_name":"v1.4.0-beta.1"}'
    prerelease = run_script(QUAN, "update", env=environment)
    assert prerelease.returncode != 0
    assert "stable QuantPilot version" in prerelease.stderr

    environment["FAKE_LATEST_RELEASE_MISSING"] = "1"
    missing = run_script(QUAN, "update", env=environment)
    assert missing.returncode != 0
    assert "Unable to query the latest QuantPilot version from GitHub" in missing.stderr


def test_quan_update_fails_when_container_is_unavailable(tmp_path: Path) -> None:
    environment, _ = fake_environment(tmp_path)
    config = tmp_path / "quan.conf"
    write_quan_config(config, tmp_path / "quantpilot")
    environment["QUAN_CONFIG_FILE"] = str(config)
    executable(
        Path(environment["PATH"].split(":", 1)[0]) / "curl",
        "#!/usr/bin/env bash\nexit 7\n",
    )

    result = run_script(QUAN, "update", env=environment)

    assert result.returncode != 0
    assert "not running" in result.stderr
    assert "Nothing to do" not in result.stdout


def test_quan_management_commands_use_configured_compose_file(tmp_path: Path) -> None:
    environment, docker_log = fake_environment(tmp_path)
    install_dir = tmp_path / "quantpilot"
    install_dir.mkdir()
    compose_file = install_dir / "docker-compose.yml"
    compose_file.write_text("services: {}\n")
    config = tmp_path / "quan.conf"
    write_quan_config(config, install_dir, port=19400)
    environment["QUAN_CONFIG_FILE"] = str(config)
    environment["FAKE_HEALTH_JSON"] = '{"status":"ok","paper":true,"version":"1.3.4"}'

    for arguments in [("status",), ("start",), ("restart",), ("stop",), ("logs", "25")]:
        result = run_script(QUAN, *arguments, env=environment)
        assert result.returncode == 0, f"{arguments}: {result.stderr}"

    calls = docker_log.read_text()
    assert f"-f {compose_file}" in calls
    assert "up -d --remove-orphans" in calls
    assert "restart" in calls
    assert "stop" in calls
    assert "logs --tail=25 -f" in calls


def write_compose_file(path: Path, image: str = "ghcr.io/charles-0509/quantpilot:1.3.3") -> None:
    path.write_text(
        "\n".join(
            [
                "name: quantpilot",
                "",
                "services:",
                "  quantpilot:",
                f"    image: {image}",
                "    container_name: quantpilot",
                "    ports:",
                '      - "0.0.0.0:10000:10000"',
                "",
            ]
        )
    )


def test_quan_upgrade_pulls_image_checks_version_and_updates_itself(tmp_path: Path) -> None:
    environment, docker_log = fake_environment(tmp_path)
    install_dir = tmp_path / "quantpilot"
    install_dir.mkdir()
    compose_file = install_dir / "docker-compose.yml"
    write_compose_file(compose_file, "ghcr.io/charles-0509/quantpilot:1.3.3")
    config = tmp_path / "quan.conf"
    installed_quan = tmp_path / "installed" / "quan"
    installed_quan.parent.mkdir()
    write_quan_config(config, install_dir, quan_bin=installed_quan)
    environment["QUAN_CONFIG_FILE"] = str(config)
    environment["FAKE_HEALTH_JSON"] = '{"status":"ok","paper":true,"version":"1.3.4"}'
    environment["FAKE_OLD_IMAGE"] = "sha256:old"
    environment["FAKE_NEW_IMAGE"] = "sha256:new"
    environment["FAKE_OLD_IMAGE_REF"] = "ghcr.io/charles-0509/quantpilot:1.3.3"

    result = run_script(QUAN, "upgrade", env=environment)

    assert result.returncode == 0, result.stderr
    assert "Upgrading QuantPilot to 1.3.4" in result.stdout
    assert "image: ghcr.io/charles-0509/quantpilot:1.3.4" in compose_file.read_text()
    assert ":latest" not in compose_file.read_text()
    assert "IMAGE=ghcr.io/charles-0509/quantpilot:1.3.4" in config.read_text()
    assert installed_quan.read_text() == QUAN.read_text()
    assert installed_quan.stat().st_mode & 0o777 == 0o755
    calls = docker_log.read_text()
    assert "pull" in calls
    assert "up -d --remove-orphans" in calls
    assert "image rm sha256:old" in calls
    assert "image rm ghcr.io/charles-0509/quantpilot:1.3.3" in calls


def test_quan_upgrade_rejects_tampered_script_and_missing_checksums(tmp_path: Path) -> None:
    for case in ("tampered", "missing"):
        case_dir = tmp_path / case
        case_dir.mkdir()
        environment, docker_log = fake_environment(case_dir)
        install_dir = case_dir / "quantpilot"
        install_dir.mkdir()
        write_compose_file(
            install_dir / "docker-compose.yml", "ghcr.io/charles-0509/quantpilot:1.3.3"
        )
        config = case_dir / "quan.conf"
        installed_quan = case_dir / "installed" / "quan"
        installed_quan.parent.mkdir()
        original_content = "#!/usr/bin/env bash\n# original-quan\n"
        installed_quan.write_text(original_content)
        installed_quan.chmod(0o755)
        write_quan_config(config, install_dir, quan_bin=installed_quan)
        environment["QUAN_CONFIG_FILE"] = str(config)
        environment["FAKE_HEALTH_JSON"] = '{"status":"ok","paper":true,"version":"1.3.4"}'
        environment["FAKE_OLD_IMAGE"] = "sha256:old"
        environment["FAKE_NEW_IMAGE"] = "sha256:new"
        environment["FAKE_OLD_IMAGE_REF"] = "ghcr.io/charles-0509/quantpilot:1.3.3"

        if case == "tampered":
            tampered_quan = case_dir / "tampered-quan"
            tampered_quan.write_text(QUAN.read_text() + "\n# tampered\n")
            environment["FAKE_QUAN_SOURCE"] = str(tampered_quan)
        else:
            environment["FAKE_SHA256SUMS_MISSING"] = "1"

        result = run_script(QUAN, "upgrade", env=environment)

        assert result.returncode != 0
        assert installed_quan.read_text() == original_content
        assert "image rm" not in docker_log.read_text()
        if case == "tampered":
            assert "SHA-256" in result.stderr
        else:
            assert "SHA256SUMS" in result.stderr


def test_quan_upgrade_rolls_back_on_health_timeout(tmp_path: Path) -> None:
    environment, docker_log = fake_environment(tmp_path)
    install_dir = tmp_path / "quantpilot"
    install_dir.mkdir()
    compose_file = install_dir / "docker-compose.yml"
    write_compose_file(compose_file, "ghcr.io/charles-0509/quantpilot:1.3.3")
    original_compose = compose_file.read_text()
    config = tmp_path / "quan.conf"
    installed_quan = tmp_path / "installed" / "quan"
    installed_quan.parent.mkdir()
    original_quan = "#!/usr/bin/env bash\n# original-quan\n"
    installed_quan.write_text(original_quan)
    installed_quan.chmod(0o755)
    write_quan_config(config, install_dir, quan_bin=installed_quan)
    original_config = config.read_text()

    health_script = executable(
        tmp_path / "fake-health.sh",
        f"""#!/usr/bin/env bash
if grep -q 'ghcr.io/charles-0509/quantpilot:1.3.4' "{compose_file}"; then
  exit 7
fi
printf '{{"status":"ok","paper":true,"version":"1.3.3"}}\\n'
""",
    )
    environment["QUAN_CONFIG_FILE"] = str(config)
    environment["FAKE_HEALTH_SCRIPT"] = str(health_script)
    environment["QUAN_HEALTH_CHECK_INTERVAL"] = "0"
    environment["FAKE_OLD_IMAGE"] = "sha256:old"
    environment["FAKE_NEW_IMAGE"] = "sha256:new"
    environment["FAKE_OLD_IMAGE_REF"] = "ghcr.io/charles-0509/quantpilot:1.3.3"

    result = run_script(QUAN, "upgrade", env=environment)

    assert result.returncode != 0
    assert "Rolling back to the previous release" in result.stderr
    assert "Successfully rolled back" in result.stderr
    assert compose_file.read_text() == original_compose
    assert config.read_text() == original_config
    assert installed_quan.read_text() == original_quan
    calls = docker_log.read_text().splitlines()
    assert sum(" pull" in line for line in calls) == 1
    assert sum(" up -d --remove-orphans" in line for line in calls) == 2
    assert "image rm" not in docker_log.read_text()


def installer_environment(tmp_path: Path, tty_text: str) -> tuple[dict[str, str], Path, Path, Path]:
    environment, docker_log = fake_environment(tmp_path)
    os_release = tmp_path / "os-release"
    os_release.write_text("ID=debian\nVERSION_CODENAME=bookworm\n")
    tty_file = tmp_path / "tty-input"
    tty_file.write_text(tty_text)
    config = tmp_path / "etc" / "quan.conf"
    quan_bin = tmp_path / "usr" / "bin" / "quan"
    environment.update(
        {
            "QUANTPILOT_ALLOW_NON_ROOT": "1",
            "QUANTPILOT_SKIP_DOCKER_INSTALL": "1",
            "QUANTPILOT_OS_RELEASE": str(os_release),
            "QUANTPILOT_TTY": str(tty_file),
            "QUANTPILOT_CONFIG_FILE": str(config),
            "QUANTPILOT_QUAN_BIN": str(quan_bin),
            "QUANTPILOT_QUAN_SOURCE": str(QUAN),
        }
    )
    return environment, docker_log, config, quan_bin


def test_installer_supports_custom_directory_port_and_repair(tmp_path: Path) -> None:
    install_dir = tmp_path / "custom quantpilot"
    environment, docker_log, config, quan_bin = installer_environment(
        tmp_path, f"{install_dir}\n19321\n"
    )

    installed = run_script(INSTALLER, env=environment)

    assert installed.returncode == 0, installed.stderr
    assert (install_dir / "docker-compose.yml").exists()
    assert "0.0.0.0:19321:10000" in (install_dir / "docker-compose.yml").read_text()
    assert "build:" not in (install_dir / "docker-compose.yml").read_text()
    assert (install_dir / ".env").stat().st_mode & 0o777 == 0o600
    assert "QUANTPILOT_COOKIE_SECURE=false" in (install_dir / ".env").read_text()
    assert "QUANTPILOT_PORT=19321" in config.read_text()
    assert quan_bin.exists()
    (install_dir / "data" / "keep.db").write_text("persistent")
    original_env = (install_dir / ".env").read_text()

    repair_tty = tmp_path / "repair-input"
    repair_tty.write_text("1\n")
    environment["QUANTPILOT_TTY"] = str(repair_tty)
    repaired = run_script(INSTALLER, env=environment)

    assert repaired.returncode == 0, repaired.stderr
    assert (install_dir / "data" / "keep.db").read_text() == "persistent"
    assert (install_dir / ".env").read_text() == original_env
    assert "down --remove-orphans" in docker_log.read_text()


def test_installer_reprompts_when_port_is_occupied(tmp_path: Path) -> None:
    install_dir = tmp_path / "port-test"
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        occupied_port = listener.getsockname()[1]
        with socket.socket() as candidate:
            candidate.bind(("127.0.0.1", 0))
            available_port = candidate.getsockname()[1]
        environment, _, _, _ = installer_environment(
            tmp_path, f"{install_dir}\n{occupied_port}\n{available_port}\n"
        )
        result = run_script(INSTALLER, env=environment)

    assert result.returncode == 0, result.stderr
    assert f"Port {occupied_port} is already in use" in result.stderr
    assert f"0.0.0.0:{available_port}:10000" in (install_dir / "docker-compose.yml").read_text()


def test_uninstall_can_keep_or_delete_persistent_data(tmp_path: Path) -> None:
    keep_dir = tmp_path / "keep-install"
    environment, _, config, quan_bin = installer_environment(tmp_path, f"{keep_dir}\n19322\n")
    assert run_script(INSTALLER, env=environment).returncode == 0
    (keep_dir / "data" / "keep.db").write_text("persistent")

    keep_tty = tmp_path / "keep-input"
    keep_tty.write_text("2\n1\n")
    environment["QUANTPILOT_TTY"] = str(keep_tty)
    kept = run_script(INSTALLER, env=environment)
    assert kept.returncode == 0, kept.stderr
    assert (keep_dir / "data" / "keep.db").exists()
    assert not config.exists()
    assert not quan_bin.exists()

    delete_root = tmp_path / "delete-case"
    delete_root.mkdir()
    delete_dir = delete_root / "delete-install"
    delete_env, _, delete_config, _ = installer_environment(delete_root, f"{delete_dir}\n19323\n")
    assert run_script(INSTALLER, env=delete_env).returncode == 0
    (delete_dir / "data" / "delete.db").write_text("remove")
    delete_tty = delete_root / "delete-input"
    delete_tty.write_text("2\n2\nDELETE\n")
    delete_env["QUANTPILOT_TTY"] = str(delete_tty)
    deleted = run_script(INSTALLER, env=delete_env)
    assert deleted.returncode == 0, deleted.stderr
    assert not (delete_dir / "data").exists()
    assert not delete_config.exists()


def test_installer_rejects_unsupported_system_and_missing_tty(tmp_path: Path) -> None:
    environment, _, _, _ = installer_environment(tmp_path, "")
    unsupported = tmp_path / "unsupported"
    unsupported.write_text("ID=arch\n")
    environment["QUANTPILOT_OS_RELEASE"] = str(unsupported)
    result = run_script(INSTALLER, env=environment)
    assert result.returncode != 0
    assert "Only Debian and Ubuntu" in result.stderr

    environment["QUANTPILOT_OS_RELEASE"] = str(tmp_path / "os-release")
    environment["QUANTPILOT_TTY"] = str(tmp_path / "missing-tty")
    result = run_script(INSTALLER, env=environment)
    assert result.returncode != 0
    assert "interactive terminal" in result.stderr


def test_installer_assigns_non_root_data_ownership(tmp_path: Path) -> None:
    install_dir = tmp_path / "owned-install"
    environment, _, _, _ = installer_environment(tmp_path, f"{install_dir}\n19324\n")
    chown_log = tmp_path / "chown.log"
    bin_dir = Path(environment["PATH"].split(":", 1)[0])
    executable(
        bin_dir / "chown",
        f'#!/usr/bin/env bash\necho "$*" >> "{chown_log}"\n',
    )
    environment["QUANTPILOT_FORCE_CHOWN"] = "1"

    result = run_script(INSTALLER, env=environment)

    assert result.returncode == 0, result.stderr
    assert f"-R 10001:10001 {install_dir}/data" in chown_log.read_text()


def test_quan_upgrade_preserves_non_root_data_ownership_before_compose_up(tmp_path: Path) -> None:
    environment, docker_log = fake_environment(tmp_path)
    install_dir = tmp_path / "quantpilot"
    (install_dir / "data").mkdir(parents=True)
    (install_dir / "docker-compose.yml").write_text("services: {}\n")
    config = tmp_path / "quan.conf"
    installed_quan = tmp_path / "installed" / "quan"
    installed_quan.parent.mkdir()
    write_quan_config(config, install_dir, quan_bin=installed_quan)
    environment["QUAN_CONFIG_FILE"] = str(config)
    environment["FAKE_HEALTH_JSON"] = '{"status":"ok","paper":true,"version":"1.3.4"}'

    order_log = tmp_path / "order.log"
    bin_dir = Path(environment["PATH"].split(":", 1)[0])
    executable(
        bin_dir / "chown",
        f'#!/usr/bin/env bash\necho "chown $*" >> "{order_log}"\n',
    )
    original_docker = (bin_dir / "docker").read_text()
    executable(
        bin_dir / "docker",
        original_docker.replace(
            'echo "$*" >> "$FAKE_DOCKER_LOG"',
            f'echo "$*" >> "$FAKE_DOCKER_LOG"\necho "docker $*" >> "{order_log}"',
        ),
    )

    result = run_script(QUAN, "upgrade", env=environment)

    assert result.returncode == 0, result.stderr
    events = order_log.read_text().splitlines()
    chown_index = next(
        i for i, line in enumerate(events) if f"chown -R 10001:10001 {install_dir}/data" in line
    )
    up_index = next(i for i, line in enumerate(events) if "up -d --remove-orphans" in line)
    assert chown_index < up_index, events


def test_installer_resolves_latest_release_verifies_checksum_and_pins_image(tmp_path: Path) -> None:
    install_dir = tmp_path / "verified-install"
    environment, _, config, quan_bin = installer_environment(tmp_path, f"{install_dir}\n19324\n")
    environment.pop("QUANTPILOT_QUAN_SOURCE", None)
    environment.pop("QUANTPILOT_INSTALL_REF", None)
    environment["FAKE_LATEST_RELEASE_JSON"] = '{"tag_name":"v1.7.2"}'

    result = run_script(INSTALLER, env=environment)

    assert result.returncode == 0, result.stderr
    compose_text = (install_dir / "docker-compose.yml").read_text()
    config_text = config.read_text()
    assert "image: ghcr.io/charles-0509/quantpilot:1.7.2" in compose_text
    assert ":latest" not in compose_text
    assert "IMAGE=ghcr.io/charles-0509/quantpilot:1.7.2" in config_text
    assert ":latest" not in config_text
    assert quan_bin.read_text() == QUAN.read_text()
    assert quan_bin.stat().st_mode & 0o777 == 0o755


def test_installer_rejects_tampered_quan_and_missing_checksums(tmp_path: Path) -> None:
    for case in ("tampered", "missing"):
        case_dir = tmp_path / case
        case_dir.mkdir()
        install_dir = case_dir / "quantpilot"
        environment, _, _, quan_bin = installer_environment(case_dir, f"{install_dir}\n19325\n")
        environment.pop("QUANTPILOT_QUAN_SOURCE", None)
        environment.pop("QUANTPILOT_INSTALL_REF", None)
        if case == "tampered":
            tampered_quan = case_dir / "tampered-quan"
            tampered_quan.write_text(QUAN.read_text() + "\n# tampered\n")
            environment["FAKE_QUAN_SOURCE"] = str(tampered_quan)
        else:
            environment["FAKE_SHA256SUMS_MISSING"] = "1"

        result = run_script(INSTALLER, env=environment)

        assert result.returncode != 0
        assert not quan_bin.exists()
        if case == "tampered":
            assert "SHA-256 verification failed" in result.stderr
        else:
            assert "SHA256SUMS" in result.stderr


def test_release_workflow_and_docs_enforce_checksum_verification() -> None:
    workflow_text = RELEASE_WORKFLOW.read_text()
    assert "tags:\n      - 'v[0-9]+.[0-9]+.[0-9]+'" in workflow_text
    assert "contents: read" in workflow_text
    assert "contents: write" in workflow_text
    assert "SHA256SUMS" in workflow_text
    assert "install.sh" in workflow_text
    assert "quan" in workflow_text
    assert "is_latest: ${{ steps.validate-version.outputs.is_latest }}" in workflow_text
    assert "type=raw,value=latest,enable=${{ needs.verify.outputs.is_latest }}" in workflow_text
    assert "needs: [verify, publish-image]" in workflow_text
    assert 'gh release view "$RELEASE_TAG"' in workflow_text
    assert 'gh release upload "$RELEASE_TAG"' in workflow_text
    assert "--clobber" in workflow_text
    assert '--latest="$IS_LATEST"' in workflow_text

    for doc in (README_FILE, DEPLOYMENT_DOC):
        text = doc.read_text()
        assert (
            "raw.githubusercontent.com/Charles-0509/QuantPilot/main/scripts/install.sh" not in text
        )
        assert "| sudo bash" not in text
        assert "SHA256SUMS" in text
        assert "sha256sum -c" in text
