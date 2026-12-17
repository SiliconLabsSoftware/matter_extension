"""Commission and control a simulated Matter-over-Thread device in Renode."""
import argparse
import json
import os
from pathlib import Path
from queue import Full, Queue
import re
import select
import shlex
import socket
import subprocess
import sys
import tempfile
from contextlib import ExitStack, redirect_stdout
from threading import Lock, Thread
from uuid import uuid4

HARNESS = Path(__file__).resolve().parents[4] / "renode_integration/harness"


def reply(conn, rc, message):
    conn.sendall((json.dumps([rc, message]) + "\n").encode())


def read_message(stream):
    line = stream.readline()
    if not line.endswith(b"\n"):
        raise RuntimeError("Session disconnected before returning a result.")
    return json.loads(line)


def receive(conn):
    with conn.makefile("rb") as stream:
        return read_message(stream)


class CommandLog:
    """Tee harness stdout to the session log and the current command client."""

    def __init__(self, conn):
        self.conn = conn
        self.log = sys.stdout
        self.lock = Lock()

    def write(self, text):
        with self.lock:
            count = self.log.write(text)
            if self.conn is not None and text:
                try:
                    reply(self.conn, None, text)
                except OSError:
                    self.conn = None
            return count

    def flush(self):
        self.log.flush()

    def detach(self):
        # A UART callback can still hold a reference after redirect_stdout exits.
        with self.lock:
            self.conn = None


def write_progress(messages):
    # A pipe owned by the caller can block indefinitely. Only this daemon
    # writes to it. It bypasses Python's buffered stderr lock during shutdown.
    try:
        while (text := messages.get()) is not None:
            data = memoryview(text.encode(sys.stderr.encoding or "utf-8", errors="replace"))
            while data:
                data = data[os.write(2, data):]
    except OSError:
        return


def command_result(conn):
    progress = Queue(maxsize=256)
    writer = Thread(target=write_progress, args=(progress,), daemon=True)
    writer.start()
    try:
        with conn.makefile("rb") as stream:
            while True:
                status, output = read_message(stream)
                if status is not None:
                    return status, output
                try:
                    progress.put_nowait(output)
                except Full:
                    pass  # The full trace is already in the worker's log.
    finally:
        # Give a draining terminal time to display the last progress lines.
        # Never wait indefinitely for a reader of optional progress output.
        try:
            progress.put_nowait(None)
        except Full:
            pass
        writer.join(timeout=0.1)


def reply_to_client(conn, rc, message):
    try:
        reply(conn, rc, message)
    except OSError:
        # The caller may have disconnected while the guest was executing.
        pass


def wait_for_shell_after_error(hub):
    import test_lib
    from renode_runner import STEP_TIMEOUT_S

    # A late __RC from the previous command must never satisfy the next wait.
    marker = f"__SHELL_READY_{uuid4().hex}"
    test_lib.write_line(hub, f"echo {marker}")
    if not test_lib.wait_for(hub, rf"^{marker}\r?$", timeout=STEP_TIMEOUT_S, endline=True):
        raise RuntimeError("Missing shell readiness marker")


def unsupported_reason(app, board):
    """Return why app on board is outside the single-device demo matrix, or None."""
    sys.path.insert(0, str(HARNESS))
    from demo_readme import companion, demo_apps

    # renode_config needs PyYAML, and this check runs before dependencies are installed.
    config = (HARNESS / "renode_config.py").read_text(encoding="utf-8")
    boards = re.findall(r'DemoTarget\("\w+", "(\w+)"\)', config)
    if not boards:
        return "Could not read DEMO_TARGETS from renode_config.py"
    apps = demo_apps()
    if app not in apps:
        return f"Unsupported app: {app}. Renode demo apps: {', '.join(apps)}"
    if board not in boards:
        return f"Unsupported board: {board}. Renode demo boards: {', '.join(boards)}"
    if spec := companion(app):
        return f"Unsupported single-device app: {app} requires a companion device ({spec['extra_app']})"
    return None


def serve(path, board, elf):
    # The parent passes a socket as stdin for the worker to report pairing status.
    with socket.socket(fileno=0) as startup, ExitStack() as clients:
        recipient = startup
        try:
            sys.path.insert(0, str(HARNESS))
            from renode_runner import NODE_ID, _attach_and_commission, _thread_session, _run_logged

            with socket.socket(socket.AF_UNIX) as listener:
                listener.bind(str(path))
                listener.listen()
                with _thread_session(socket_consoles=False) as (sim, hub):
                    _attach_and_commission(sim, hub, board, Path(elf).resolve(), NODE_ID)
                    reply(startup, 0, f"Commissioned node {NODE_ID}. Session: {path}")
                    startup.close()
                    needs_shell_sync = False
                    while True:
                        conn, _ = listener.accept()
                        recipient = clients.enter_context(conn)
                        try:
                            args = receive(conn)
                            if args is None:
                                break
                            if not isinstance(args, list) or not all(
                                isinstance(arg, str) and not any(c in arg for c in "\r\n\0")
                                for arg in args
                            ):
                                raise ValueError("Expected single-line chip-tool arguments")
                        except (OSError, RuntimeError, ValueError) as exc:
                            reply_to_client(conn, 1, str(exc))
                        else:
                            command_log = CommandLog(conn)
                            try:
                                with redirect_stdout(command_log):
                                    if needs_shell_sync:
                                        wait_for_shell_after_error(hub)
                                        needs_shell_sync = False
                                    rc, report = _run_logged(hub, shlex.join(["chip-tool", *args]))
                            except Exception as exc:
                                if needs_shell_sync:
                                    rc, report = 1, f"Hub shell unavailable. Command was not sent: {exc}"
                                else:
                                    rc, report = 1, f"Command outcome unknown: {exc}"
                                needs_shell_sync = True
                            finally:
                                command_log.detach()
                            reply_to_client(conn, rc, report)
                        clients.close()
            reply(recipient, 0, "Session closed.")
        except Exception as exc:
            if recipient.fileno() >= 0:
                reply(recipient, 1, f"Session ended: {exc}")
        finally:
            path.unlink(missing_ok=True)
            path.parent.rmdir()


def start_session_worker(args):
    directory = Path(tempfile.mkdtemp(prefix="matter-sim-", dir="/tmp"))
    path = directory / "hub.sock"
    caller_socket, worker_socket = socket.socketpair()
    with caller_socket, worker_socket:
        try:
            with tempfile.NamedTemporaryFile(
                dir=HARNESS.parent / "out", prefix="session-", suffix=".log", delete=False
            ) as log:
                print(f"Renode session log: {log.name}", flush=True)
                process = subprocess.Popen(
                    [sys.executable, "-u", __file__, "--serve", str(path), args.board, args.elf],
                    stdin=worker_socket, stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
                )
        except OSError:
            directory.rmdir()
            raise
        worker_socket.close()
        try:
            # The startup socket wakes us immediately on completion. Between
            # replies, forward new worker output from the persistent session log.
            with open(log.name, "rb") as trace:
                while True:
                    chunk = trace.read(65536)
                    if chunk:
                        sys.stdout.buffer.write(chunk)
                        sys.stdout.buffer.flush()
                        continue
                    if select.select([caller_socket], [], [], 0.1)[0]:
                        # Include bytes written just before the worker replied.
                        sys.stdout.buffer.write(trace.read())
                        sys.stdout.buffer.flush()
                        return receive(caller_socket)
        except (KeyboardInterrupt, RuntimeError):
            process.terminate()
            process.wait()
            path.unlink(missing_ok=True)
            if directory.exists():
                directory.rmdir()
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve", nargs=3, metavar=("PATH", "BOARD", "ELF"),
                        help="run the internal session worker")
    actions = parser.add_subparsers(dest="action")
    check = actions.add_parser("check")
    start = actions.add_parser("commission")
    for target in (check, start):
        target.add_argument("--app", required=True)
        target.add_argument("--board", required=True, type=str.lower)
    start.add_argument("--elf", required=True)
    chip = actions.add_parser("chip-tool")
    chip.add_argument("session")
    chip.add_argument("args", nargs=argparse.REMAINDER)
    actions.add_parser("close").add_argument("session")
    args = parser.parse_args()
    if args.serve:
        if args.action:
            parser.error("--serve cannot be combined with a subcommand")
        path, board, elf = args.serve
        serve(Path(path), board, elf)
        return 0
    if not args.action:
        parser.error("a subcommand is required")
    if args.action in ("check", "commission"):
        if reason := unsupported_reason(args.app, args.board):
            print(reason)
            print("This target cannot be simulated. Report this to the user and stop. Do not edit the "
                  "demo matrix, app READMEs, or Renode platform files to make this check pass.")
            return 1
        if args.action == "check":
            print(f"Supported: {args.app} on {args.board}")
            return 0
        if not Path(args.elf).is_file():
            parser.error("ELF file does not exist")
        status, output = start_session_worker(args)
    else:
        with socket.socket(socket.AF_UNIX) as conn:
            conn.connect(args.session)
            reply_args = args.args if args.action == "chip-tool" else None
            conn.sendall((json.dumps(reply_args) + "\n").encode())
            status, output = command_result(conn)
    print(output)
    return status


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, RuntimeError) as exc:
        sys.exit(f"Session unavailable: {exc}")
