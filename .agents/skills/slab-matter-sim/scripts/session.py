"""Commission and control a simulated Matter-over-Thread device in Renode."""
import argparse
import json
from pathlib import Path
import select
import shlex
import socket
import subprocess
import sys
import tempfile
from contextlib import ExitStack, redirect_stdout
from threading import Lock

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


def command_result(conn):
    with conn.makefile("rb") as stream:
        while True:
            status, output = read_message(stream)
            if status is not None:
                return status, output
            sys.stderr.write(output)
            sys.stderr.flush()


def reply_to_client(conn, rc, message):
    try:
        reply(conn, rc, message)
    except OSError:
        # The caller may have disconnected while the guest was executing.
        pass


def serve(path, board, elf):
    # The parent passes a socket as stdin for the worker to report pairing status.
    with socket.socket(fileno=0) as startup, ExitStack() as clients:
        recipient = startup
        try:
            sys.path.insert(0, str(HARNESS))
            from renode_config import matrix_include

            if not any(row["board"] == board and not row["extra-app"] for row in matrix_include()):
                raise ValueError(f"Unsupported single-device board: {board}")
            from renode_runner import NODE_ID, _attach_and_commission, _thread_session, _run_logged

            with socket.socket(socket.AF_UNIX) as listener:
                listener.bind(str(path))
                listener.listen()
                with _thread_session(socket_consoles=False) as (sim, hub):
                    _attach_and_commission(sim, hub, board, Path(elf).resolve(), NODE_ID)
                    reply(startup, 0, f"Commissioned node {NODE_ID}. Session: {path}")
                    startup.close()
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
                                    rc, report = _run_logged(hub, shlex.join(["chip-tool", *args]))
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
    start = actions.add_parser("commission")
    start.add_argument("--board", required=True)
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
    if args.action == "commission":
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
