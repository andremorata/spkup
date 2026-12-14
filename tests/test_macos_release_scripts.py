"""sign-macos.sh and package-macos.sh with fake Apple tools: no keychain, network or real identity."""

import base64
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="the scripts are macOS-only")

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
DEVELOPER_ID = {
    "DEVELOPER_ID_P12": base64.b64encode(b"p12").decode(),
    "DEVELOPER_ID_P12_PASSWORD": "password",
    "NOTARY_KEY": "key",
    "NOTARY_KEY_ID": "key-id",
    "NOTARY_ISSUER_ID": "issuer",
}
SELF_SIGNED = {"MACOS_SIGNING_P12_BASE64": base64.b64encode(b"p12").decode()}
FAKES = {
    "security": """
        case "$1" in
          find-identity) [ "${IDENTITIES:-yes}" = yes ] || exit 0
            echo '  1) AAAA "Developer ID Application: Someone (PUPM94MU32)"'
            echo '  2) BBBB "spkup Code Signing"'
            if [ -n "${MANY_IDENTITIES:-}" ]; then
              # Exceed the pipe buffer so an early reader exit reliably breaks the writer.
              awk 'BEGIN { for (i=3; i<10000; i++) print i ") CCCC Developer ID Application: Other" }'
            fi ;;
        esac""",
    "codesign": """
        case "$1" in
          -dv) echo "TeamIdentifier=${TEAM:-not set}" >&2; echo "flags=0x10000(runtime)" >&2 ;;
          -d) echo "designated => fake" >&2 ;;
        esac""",
    "xcrun": """
        case "$1 $2" in
          "notarytool submit") echo "  id: 1234"; echo "  status: ${APPLE:-Accepted}" ;;
          "stapler staple") exit "${STAPLE_EXIT:-0}" ;;
          "stapler validate") exit "${TICKET_EXIT:-0}" ;;
        esac""",
    "spctl": 'echo "source=${GATEKEEPER:-Notarized Developer ID}" >&2',
}


@pytest.fixture
def run(tmp_path):
    """Run a copy of a script next to a fake dist/spkup.app. Returns the result and the tool calls."""
    shutil.copytree(SCRIPTS, tmp_path / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
    macos = tmp_path / "dist" / "spkup.app" / "Contents" / "MacOS"
    second_mlx = tmp_path / "dist" / "spkup.app" / "Contents" / "Resources" / "mlx-macos26"
    for directory, name in ((macos, "spkup"), (second_mlx, "core.so")):
        directory.mkdir(parents=True)
        shutil.copy("/usr/bin/true", directory / name)  # a Mach-O file, never started
    (second_mlx / "notes.txt").write_text("not a binary", encoding="utf-8")
    calls = tmp_path / "calls"
    (tmp_path / "bin").mkdir()
    for name, body in FAKES.items():
        tool = tmp_path / "bin" / name
        tool.write_text(f'#!/bin/bash\necho "{name} $*" >> "{calls}"\n{body}\n', encoding="utf-8")
        tool.chmod(0o755)

    def _run(script, *args, **env):
        calls.write_text("", encoding="utf-8")
        result = subprocess.run(
            ["/bin/bash", str(tmp_path / "scripts" / script), *args],
            env={"PATH": f"{tmp_path / 'bin'}:/usr/bin:/bin", "TMPDIR": str(tmp_path), **env},
            cwd=tmp_path, capture_output=True, text=True, timeout=60,
        )
        return result, calls.read_text(encoding="utf-8").splitlines()

    return _run


def _signatures(calls: list[str]) -> list[str]:
    return [call for call in calls if call.startswith("codesign --force")]


def test_sign_fails_in_ci_without_any_identity(run) -> None:
    result, calls = run("sign-macos.sh", "dist/spkup.app", CI="true")

    assert result.returncode == 1
    assert "refusing to ship an ad hoc build" in result.stderr
    assert not _signatures(calls)


@pytest.mark.parametrize("absent", DEVELOPER_ID)
def test_sign_fails_when_a_developer_id_secret_is_missing(run, absent) -> None:
    secrets = {**DEVELOPER_ID, **SELF_SIGNED, "CI": "true", absent: ""}

    result, calls = run("sign-macos.sh", "dist/spkup.app", **secrets)

    assert result.returncode == 1
    assert f"Missing: {absent}" in result.stderr
    assert not _signatures(calls)


def test_sign_without_developer_id_uses_the_self_signed_identity_and_says_so(run) -> None:
    result, calls = run("sign-macos.sh", "dist/spkup.app", CI="true", **SELF_SIGNED)

    assert result.returncode == 0, result.stderr
    assert "No Developer ID secrets" in result.stdout
    assert all("--sign BBBB" in call and "runtime" not in call for call in _signatures(calls))
    assert all("--keychain" in call for call in _signatures(calls))
    assert not any(call.startswith("xcrun") for call in calls)


def test_sign_with_developer_id_signs_every_binary_and_notarizes(run) -> None:
    result, calls = run(
        "sign-macos.sh", "dist/spkup.app", TEAM="PUPM94MU32", MANY_IDENTITIES="1", **DEVELOPER_ID
    )

    assert result.returncode == 0, result.stderr
    binaries, app = _signatures(calls)
    assert "Contents/MacOS/spkup" in binaries
    assert "Contents/Resources/mlx-macos26/core.so" in binaries
    assert "notes.txt" not in binaries
    assert "--entitlements" not in binaries
    assert "scripts/spkup.entitlements dist/spkup.app" in app
    for call in (binaries, app):
        assert "--sign AAAA --options runtime --timestamp" in call
    assert [call.split()[1:3] for call in calls if call.startswith("xcrun")] == [
        ["notarytool", "submit"], ["stapler", "staple"]
    ]


@pytest.mark.parametrize(
    "failure",
    [
        {"TEAM": "ABCDE12345"},
        {"APPLE": "Invalid"},
        {"STAPLE_EXIT": "65"},
        {"GATEKEEPER": "Unnotarized Developer ID"},
        {"IDENTITIES": "none"},
    ],
)
def test_sign_fails_when_notarization_does(run, failure) -> None:
    env = {"TEAM": "PUPM94MU32", **DEVELOPER_ID, **SELF_SIGNED, **failure}

    result, calls = run("sign-macos.sh", "dist/spkup.app", **env)

    assert result.returncode != 0
    assert not any("BBBB" in call for call in _signatures(calls))


def test_local_sign_reads_all_identities_before_selecting_the_certificate(run) -> None:
    result, calls = run("sign-macos.sh", "dist/spkup.app", MANY_IDENTITIES="1")

    assert result.returncode == 0, result.stderr
    assert "--sign spkup Code Signing " in _signatures(calls)[0]


def test_local_sign_without_an_identity_is_ad_hoc(run) -> None:
    result, calls = run("sign-macos.sh", "dist/spkup.app", IDENTITIES="none")

    assert result.returncode == 0, result.stderr
    assert "using an ad hoc signature" in result.stderr
    assert all("--sign - " in call for call in _signatures(calls))


@pytest.mark.parametrize(
    ("env", "name"),
    [
        ({"TICKET_EXIT": "65"}, "spkup-1.2.3-macos-arm64.zip"),
        ({"TEAM": "PUPM94MU32"}, "spkup-1.2.3-macos-arm64-notarized.zip"),
    ],
)
def test_package_name_says_if_the_app_is_notarized(run, tmp_path, env, name) -> None:
    result, _calls = run("package-macos.sh", "1.2.3", **env)

    assert result.stdout == f"{name}\n", result.stderr
    assert [path.name for path in (tmp_path / "dist").glob("*.zip")] == [name]
    entries = subprocess.run(
        ["/usr/bin/unzip", "-Z1", str(tmp_path / "dist" / name)], capture_output=True, text=True
    ).stdout.splitlines()
    assert "spkup-1.2.3-macos-arm64/spkup.app/Contents/MacOS/spkup" in entries


def test_package_fails_when_a_developer_id_build_has_no_ticket(run, tmp_path) -> None:
    result, _calls = run("package-macos.sh", "1.2.3", TEAM="PUPM94MU32", TICKET_EXIT="65")

    assert result.returncode == 1
    assert not list((tmp_path / "dist").glob("*.zip"))
