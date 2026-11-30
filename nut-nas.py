import argparse
import logging
import shlex
import socket
import subprocess
import time
from typing import NoReturn, Optional

LOGGER: logging.Logger = logging.getLogger("nut-nas")


def get_ups_status(host: str, port: int, ups_name: str, timeout: float) -> str:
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
    destination = f"{user}@{host}" if user else host
    ssh_command = ["ssh", "-o", "BatchMode=yes"]
    if key_file:
        ssh_command.extend(["-i", key_file])
    ssh_command.extend([destination, command])
    subprocess.run(ssh_command, check=True, timeout=timeout)


def monitor(args: argparse.Namespace) -> NoReturn:
    battery_since = None
    online_since = None
    nas_is_shutdown = False

    while True:
        now = time.monotonic()
        try:
            status = get_ups_status(
                args.nut_host, args.nut_port, args.ups, args.nut_timeout
            )
            status_flags = set(status.split())
        except (OSError, RuntimeError, ValueError) as error:
            LOGGER.warning("Could not read NUT status: %s", error)
            battery_since = None
            online_since = None
            time.sleep(args.poll_interval)
            continue

        if "OB" in status_flags:
            online_since = None
            if battery_since is None:
                battery_since = now
                LOGGER.warning("UPS is on battery; starting shutdown timer")
            elif not nas_is_shutdown and now - battery_since >= args.battery_seconds:
                LOGGER.warning("UPS has been on battery long enough; shutting down NAS")
                try:
                    shutdown_nas(
                        args.nas_host,
                        args.nas_user,
                        args.ssh_key,
                        args.shutdown_command,
                        args.ssh_timeout,
                    )
                    nas_is_shutdown = True
                except (OSError, subprocess.SubprocessError) as error:
                    LOGGER.error("NAS shutdown command failed: %s", error)
        elif "OL" in status_flags:
            battery_since = None
            if online_since is None:
                online_since = now
                LOGGER.info("UPS is online; starting wake timer")
            elif nas_is_shutdown and now - online_since >= args.online_seconds:
                try:
                    send_wol(args.nas_mac, args.broadcast, args.wol_port)
                    nas_is_shutdown = False
                    LOGGER.info("UPS has been online long enough; sent Wake-on-LAN")
                except (OSError, ValueError) as error:
                    LOGGER.error("Could not send Wake-on-LAN packet: %s", error)
        else:
            LOGGER.warning("UPS status is neither on battery nor online: %s", status)
            battery_since = None
            online_since = None

        time.sleep(args.poll_interval)


def parse_args() -> argparse.Namespace:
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
