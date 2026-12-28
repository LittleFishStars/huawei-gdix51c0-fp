"""Run the compositor headless. No real greetd, desktop, credentials or PAM session."""

import os
import pwd
import select
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

here = Path(__file__).parent.resolve()
sys.path.insert(0, str(here / "src/tests"))
from greeter_login_flow_test import reply, request

compositor = str(here / "build/noctalia-greeter-compositor")
client = os.getenv("TEST_BINARY", str(here / "build/release-greeter"))
if not __debug__ or os.getuid() < 1000:
    raise SystemExit("Run with assertions enabled as a local non-system user.")
username = pwd.getpwuid(os.getuid()).pw_name
ok = {"type": "success"}
bad = {
    "type": "error",
    "error_type": "auth_error",
    "description": "Authentication failed",
}


def message(kind, text):
    return {"type": "auth_message", "auth_message_type": kind, "auth_message": text}


def case(kind, outputs=1):
    manual = kind in (
        "early",
        "queued",
        "editing",
        "abandon",
        "esc",
        "after-error",
        "manual-retry",
        "first-prompt",
    )
    with tempfile.TemporaryDirectory(prefix="test-greeter-") as tmp:
        base = Path(tmp)
        state = base / "state"
        state.mkdir()
        desktops = base / "data/wayland-sessions"
        desktops.mkdir(parents=True)
        (desktops / "fp-test.desktop").write_text(
            "[Desktop Entry]\nName=Fingerprint Test\nType=Application\nExec=/usr/bin/false\n"
        )
        target = "missing-noctalia-test" if kind == "missing" else username
        config = f'''[auth]
allow_empty_password = {str(kind != "disabled").lower()}
[session]
default = "Fingerprint Test"
[user]
default = "{target}"
'''
        (state / "greeter.toml").write_text(config)
        os.mkfifo(base / "keys", 0o600)
        keys = os.open(base / "keys", os.O_RDWR | os.O_NONBLOCK)
        ack = base / "ack"
        ack.touch()
        env = {
            "PATH": "/usr/bin",
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "HOME": tmp,
            "XDG_RUNTIME_DIR": tmp,
            "XDG_DATA_DIRS": str(desktops.parent),
            "XDG_CACHE_HOME": str(here / "cache"),
            "NOCTALIA_GREETER_STATE_DIR": str(state),
            "NOCTALIA_GREETER_ASSETS_DIR": str(here / "src/assets"),
            "GREETD_SOCK": str(base / "g.sock"),
            "GREETER_BIN": str(here / "build/input-test") if manual else client,
            "INPUT_TEST": str(base / "keys"),
            "ACK_TEST": str(ack),
            "WLR_BACKENDS": "headless",
            "WLR_HEADLESS_OUTPUTS": str(outputs),
            "WLR_RENDERER": "pixman",
            "LIBGL_ALWAYS_SOFTWARE": "1",
            "NOCTALIA_GREETER_LOG": "stderr",
        }
        if kind != "default":
            env["NOCTALIA_GREETER_FINGERPRINT_USER"] = (
                "other-test" if kind == "mismatch" else target
            )
        with socket.socket(socket.AF_UNIX) as server, open(base / "log", "w") as log:
            server.bind(env["GREETD_SOCK"])
            server.listen(1)
            server.settimeout(8)
            if kind == "early":
                os.write(keys, b"pr")
            cmd = [compositor, "--"]
            if not manual and kind != "missing":
                cmd.extend(["--user", username, "--session", "Fingerprint Test"])
            process = subprocess.Popen(
                cmd, env=env, cwd=tmp, stdout=log, stderr=log, start_new_session=True
            )
            try:
                with server.accept()[0] as peer:
                    peer.settimeout(5)

                    def quiet(t=1.4):
                        assert not select.select([peer], [], [], t)[0], (
                            "unexpected IPC or disconnect"
                        )
                        assert process.poll() is None

                    def sendkeys(text):
                        previous = ack.stat().st_size
                        os.write(keys, text.encode())
                        until = time.monotonic() + 3
                        while (
                            ack.stat().st_size < previous + len(text)
                            and time.monotonic() < until
                        ):
                            time.sleep(0.01)
                        assert ack.read_text()[previous:] == text, (
                            "input dispatch timed out"
                        )

                    def auth(expected):
                        assert request(peer, "create_session")["username"] == username
                        reply(peer, message("secret", "Password:"))
                        assert (
                            request(peer, "post_auth_message_response").get("response")
                            == expected
                        )

                    def login():
                        reply(peer, ok)
                        start = request(peer, "start_session")
                        assert (
                            start["cmd"] == ["/usr/bin/false"]
                            and "XDG_SESSION_TYPE=wayland" in start["env"]
                        )
                        reply(peer, ok)
                        assert process.wait(6) == 0

                    def cancel():
                        request(peer, "cancel_session")
                        reply(peer, ok)

                    def password():
                        auth("synthetic-test-token")
                        login()

                    if kind in ("disabled", "missing", "mismatch", "default"):
                        quiet(2.1)
                    elif kind == "early":
                        password()
                    elif kind in ("direct", "visible", "first-prompt"):
                        request(peer, "create_session")
                        if kind == "first-prompt":
                            sendkeys("pr")
                        reply(
                            peer,
                            ok
                            if kind == "direct"
                            else message(
                                "visible" if kind == "visible" else "secret", "Input"
                            ),
                        )
                        cancel()
                        if kind == "first-prompt":
                            password()
                        else:
                            quiet()
                    else:
                        auth("")
                        reply(peer, message("info", "Place your finger on the reader"))
                        assert (
                            request(peer, "post_auth_message_response").get("response")
                            is None
                        )
                        if kind == "success":
                            login()
                        elif kind in (
                            "error",
                            "after-error",
                            "manual-retry",
                            "timeout",
                        ):
                            if kind == "timeout":
                                quiet(8.1)
                            reply(peer, message("error", "No match or timeout"))
                            assert (
                                request(peer, "post_auth_message_response").get(
                                    "response"
                                )
                                is None
                            )
                            reply(peer, bad)
                            cancel()
                            quiet()
                            if kind == "after-error":
                                sendkeys("pr")
                                password()
                            elif kind == "manual-retry":
                                sendkeys("r")
                                auth("")
                                login()
                        elif kind == "another-prompt":
                            reply(peer, message("secret", "Second secret"))
                            cancel()
                            quiet()
                        else:
                            sendkeys(
                                {
                                    "queued": "pr",
                                    "abandon": "prx",
                                    "esc": "x",
                                    "editing": "p",
                                }[kind]
                            )
                            quiet(0.1)
                            reply(
                                peer, ok
                            )  # A late successful fingerprint must not log in.
                            request(peer, "cancel_session")
                            quiet(0.15)
                            reply(peer, ok)
                            if kind == "editing":
                                quiet()
                                sendkeys("r")
                            if kind in ("queued", "editing"):
                                password()
                            else:
                                quiet()
                    assert (state / "greeter.toml").read_text() == config
                    logs = (base / "log").read_text(errors="replace")
                    assert "synthetic-test-token" not in logs
                    if not manual and kind in ("success", "error", "timeout"):
                        assert "presented first frame" in logs and logs.index(
                            "presented first frame"
                        ) < logs.index("startup fingerprint request started")
                        assert logs.count("startup fingerprint request started") == 1
                    print("PASS", kind, outputs, flush=True)
            except Exception:
                print("FAIL", kind, outputs, flush=True)
                print(
                    (base / "log")
                    .read_text(errors="replace")
                    .replace(username, "<local>")[-2600:],
                    flush=True,
                )
                raise
            finally:
                os.close(keys)
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGTERM)
                    try:
                        process.wait(3)
                    except subprocess.TimeoutExpired:
                        os.killpg(process.pid, signal.SIGKILL)
                        process.wait(3)


if __name__ == "__main__":
    checks = sys.argv[1:] or [
        "success",
        "success/2",
        "error",
        "error/2",
        "default",
        "disabled",
        "missing",
        "mismatch",
        "visible",
        "direct",
        "another-prompt",
        "early",
        "queued",
        "queued/2",
        "editing",
        "first-prompt",
        "abandon",
        "esc",
        "after-error",
        "manual-retry",
        "timeout",
    ]
    for entry in checks:
        name, _, n = entry.partition("/")
        case(name, int(n or 1))
