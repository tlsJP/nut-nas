import argparse
import json
import logging
import os
import shlex
import socket
import subprocess
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal, NoReturn, Optional

LOGGER: logging.Logger = logging.getLogger("nut-nas")


@dataclass
class MonitorState:
    """Store persisted UPS timers and the NAS action state."""

    battery_since: Optional[float] = None
    online_since: Optional[float] = None
    nas_state: Literal["awake", "shutdown_pending", "shutdown", "wake_pending"] = (
        "awake"
    )


def load_state(state_file: Path) -> MonitorState:
    """Load persisted state, or return defaults when the file is absent."""
    if not state_file.exists():
        return MonitorState()

    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or set(data) != {
            "battery_since",
            "online_since",
            "nas_state",
        }:
            raise ValueError("unexpected state fields")

        battery_since = data["battery_since"]
        online_since = data["online_since"]
        valid_nas_states = {"awake", "shutdown_pending", "shutdown", "wake_pending"}
        if (
            (battery_since is not None and type(battery_since) not in (int, float))
            or (online_since is not None and type(online_since) not in (int, float))
            or data["nas_state"] not in valid_nas_states
        ):
            raise ValueError("invalid state values")

        return MonitorState(
            battery_since=float(battery_since) if battery_since is not None else None,
            online_since=float(online_since) if online_since is not None else None,
            nas_state=data["nas_state"],
        )
    except (OSError, json.JSONDecodeError, TypeError, ValueError) as error:
        raise RuntimeError(
            f"Could not load state file {state_file}: {error}; inspect or remove it"
        ) from error


def save_state(state_file: Path, state: MonitorState) -> None:
    """Atomically serialize the monitor state to the JSON state file."""
    state_file.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=state_file.parent,
            prefix=f".{state_file.name}.",
            suffix=".tmp",
            delete=False,
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
            json.dump(asdict(state), temporary_file, indent=2)
            temporary_file.write("\n")
            temporary_file.flush()
            os.fsync(temporary_file.fileno())
        os.replace(temporary_path, state_file)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()


def get_ups_status(host: str, port: int, ups_name: str, timeout: float) -> str:
    """Query NUT for the named UPS status flags."""
    with socket.create_connection((host, port), timeout=timeout) as connection:
        connection.settimeout(timeout)
        stream = connection.makefile("rwb")
        stream.write(f"GET VAR {ups_name} ups.status\n".encode("ascii"))
        stream.flush()

        status = None
        while True:
            response = stream.readline()
            if not response:
                raise ConnectionError(
                    "NUT server closed the connection before replying"
                )

            fields = shlex.split(response.decode("utf-8").strip())
            if not fields:
                continue
            if fields[0] == "ERR":
                raise RuntimeError(f"NUT server returned: {' '.join(fields)}")
            if fields[0] == "VAR" and len(fields) == 4:
                if fields[1] == ups_name and fields[2] == "ups.status":
                    status = fields[3]
            elif fields[0] == "OK":
                if status is None:
                    raise RuntimeError("NUT server response did not contain ups.status")
                return status


def send_wol(mac_address: str, broadcast: str, port: int) -> None:
    """Send a Wake-on-LAN magic packet to the configured broadcast address."""
    mac = mac_address.replace(":", "").replace("-", "").replace(".", "")
    if len(mac) != 12:
        raise ValueError("NAS MAC address must contain 12 hexadecimal digits")
    try:
        hardware_address = bytes.fromhex(mac)
    except ValueError as error:
        raise ValueError(
            "NAS MAC address must contain 12 hexadecimal digits"
        ) from error

    packet = b"\xff" * 6 + hardware_address * 16
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.sendto(packet, (broadcast, port))


def shutdown_nas(
    host: str,
    user: Optional[str],
    key_file: Optional[str],
    command: str,
    timeout: float,
) -> None:
    """Run the configured shutdown command on the NAS over SSH."""
    destination = f"{user}@{host}" if user else host
    ssh_command = ["ssh", "-o", "BatchMode=yes"]
    if key_file:
        ssh_command.extend(["-i", key_file])
    ssh_command.extend([destination, command])
    subprocess.run(ssh_command, check=True, timeout=timeout)


def monitor(args: argparse.Namespace) -> NoReturn:
    """Load persisted state and run the UPS monitor indefinitely."""
    state_file = Path(args.state_file).expanduser()
    state = load_state(state_file)
    monitor_loop(args, state_file, state)


def monitor_loop(
    args: argparse.Namespace, state_file: Path, state: MonitorState
) -> NoReturn:
    """Poll UPS status and trigger NAS actions after stable power changes."""
    while True:
        now = time.time()
        try:
            status = get_ups_status(
                args.nut_host, args.nut_port, args.ups, args.nut_timeout
            )
            status_flags = set(status.split())
        except (OSError, RuntimeError, ValueError) as error:
            LOGGER.warning("Could not read NUT status: %s", error)
            if state.battery_since is not None or state.online_since is not None:
                state.battery_since = None
                state.online_since = None
                save_state(state_file, state)
            time.sleep(args.poll_interval)
            continue

        if "OB" in status_flags:
            state_changed = False
            if state.online_since is not None:
                state.online_since = None
                state_changed = True
            if state.battery_since is None:
                state.battery_since = now
                state_changed = True
                LOGGER.warning("UPS is on battery; starting shutdown timer")
            if state_changed:
                save_state(state_file, state)

            if (
                state.nas_state in ("awake", "wake_pending")
                and now - state.battery_since >= args.battery_seconds
            ):
                LOGGER.warning("UPS has been on battery long enough; shutting down NAS")
                state.nas_state = "shutdown_pending"
                save_state(state_file, state)
                try:
                    shutdown_nas(
                        args.nas_host,
                        args.nas_user,
                        args.ssh_key,
                        args.shutdown_command,
                        args.ssh_timeout,
                    )
                    state.nas_state = "shutdown"
                    save_state(state_file, state)
                except (OSError, subprocess.SubprocessError) as error:
                    LOGGER.error(
                        "NAS shutdown outcome is uncertain; it will not be retried "
                        "automatically during this outage: %s",
                        error,
                    )
        elif "OL" in status_flags:
            state_changed = False
            if state.battery_since is not None:
                state.battery_since = None
                state_changed = True
            if state.online_since is None:
                state.online_since = now
                state_changed = True
                LOGGER.info("UPS is online; starting wake timer")
            if state_changed:
                save_state(state_file, state)

            if (
                state.nas_state in ("shutdown", "shutdown_pending", "wake_pending")
                and now - state.online_since >= args.online_seconds
            ):
                try:
                    if state.nas_state != "wake_pending":
                        state.nas_state = "wake_pending"
                        save_state(state_file, state)
                    send_wol(args.nas_mac, args.broadcast, args.wol_port)
                    state.nas_state = "awake"
                    save_state(state_file, state)
                    LOGGER.info("UPS has been online long enough; sent Wake-on-LAN")
                except (OSError, ValueError) as error:
                    LOGGER.error("Could not send Wake-on-LAN packet: %s", error)
        else:
            LOGGER.warning("UPS status is neither on battery nor online: %s", status)
            if state.battery_since is not None or state.online_since is not None:
                state.battery_since = None
                state.online_since = None
                save_state(state_file, state)

        time.sleep(args.poll_interval)


def parse_args() -> argparse.Namespace:
    """Parse command-line options and validate timer settings."""
    parser = argparse.ArgumentParser(
        description="Shut down a NAS during an extended UPS outage and wake it after power returns."
    )
    parser.add_argument("--nut-host", required=True, help="NUT server hostname or IP")
    parser.add_argument("--nut-port", type=int, default=3493)
    parser.add_argument(
        "--ups", required=True, help="UPS name configured on the NUT server"
    )
    parser.add_argument("--nas-host", required=True, help="NAS hostname or IP for SSH")
    parser.add_argument(
        "--nas-mac", required=True, help="NAS MAC address for Wake-on-LAN"
    )
    parser.add_argument(
        "--nas-user", help="SSH username; omit to use the local username"
    )
    parser.add_argument("--ssh-key", help="SSH private key file")
    parser.add_argument("--shutdown-command", default="sudo shutdown -h now")
    parser.add_argument("--battery-seconds", type=float, default=60)
    parser.add_argument("--online-seconds", type=float, default=60)
    parser.add_argument("--poll-interval", type=float, default=5)
    parser.add_argument("--nut-timeout", type=float, default=5)
    parser.add_argument("--ssh-timeout", type=float, default=30)
    parser.add_argument("--broadcast", default="255.255.255.255")
    parser.add_argument("--wol-port", type=int, default=9)
    parser.add_argument(
        "--state-file",
        type=Path,
        default=Path.home() / ".nut-nas-state.json",
        help="JSON file used to persist timers and NAS state",
    )
    parser.add_argument(
        "--log-level", default="INFO", choices=("DEBUG", "INFO", "WARNING", "ERROR")
    )
    args = parser.parse_args()

    if args.battery_seconds < 0 or args.online_seconds < 0 or args.poll_interval <= 0:
        parser.error(
            "durations must be non-negative and poll interval must be positive"
        )
    return args


if __name__ == "__main__":
    arguments: argparse.Namespace = parse_args()
    logging.basicConfig(
        level=getattr(logging, arguments.log_level),
        format="%(asctime)s %(levelname)s %(message)s",
    )
    try:
        monitor(arguments)
    except KeyboardInterrupt:
        LOGGER.info("Stopped")
