"""Dashboard side selection and ROS 2 frame subscriber."""

import os
from pathlib import Path
import signal
import subprocess
import sys


PROJECT = Path(__file__).resolve().parents[1]
RADIO_RECEIVE_COMMAND = ("ros2", "run", "radio_recive", "radio_recive_node")


class RadioReceiveProcess:
    def __init__(self):
        self.child = None
        self.error = None

    def __enter__(self):
        command = list(RADIO_RECEIVE_COMMAND)
        overlay = PROJECT / "install" / "setup.bash"
        if os.name == "posix" and overlay.is_file():
            shell = 'source "$1" || exit $?\nshift\nexec "$@"'
            command = ["bash", "-c", shell, "rm-sdr-radio-receive", str(overlay), *command]
        try:
            self.child = subprocess.Popen(command, cwd=PROJECT, start_new_session=(os.name == "posix"))
        except OSError as exc:
            self.error = f"radio_recive_node 启动失败：{exc}"
            print(self.error, file=sys.stderr, flush=True)
        return self

    def snapshot(self):
        child = self.child
        if child is None:
            return {"status": "error" if self.error else "stopped", "error": self.error}
        code = child.poll()
        return {"status": "running" if code is None else "error", "pid": child.pid,
                "error": None if code is None else f"radio_recive_node 已退出（{code}），请查看启动终端"}

    def __exit__(self, *exc):
        child = self.child
        if child is None or child.poll() is not None:
            return
        try:
            if os.name == "posix":
                os.killpg(child.pid, signal.SIGINT)
            else:
                child.terminate()
            child.wait(timeout=4)
        except ProcessLookupError:
            child.wait(timeout=2)
        except subprocess.TimeoutExpired:
            if os.name == "posix":
                try:
                    os.killpg(child.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            else:
                child.kill()
            child.wait(timeout=2)


class ReceiverController:
    def __init__(self, state):
        self.state = state
        self.state.set_receiver(None, "idle")

    def switch(self, side):
        if side not in ("red", "blue"):
            raise ValueError("side must be red or blue")
        self.state.set_receiver(side, "selected")
        return side
