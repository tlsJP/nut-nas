# nut-nas

Monitors a UPS exposed by a Network UPS Tools (NUT) server. It shuts down a NAS
after the UPS has reported on-battery continuously for 60 seconds, then sends a
Wake-on-LAN packet after utility power has been reported continuously for 60
seconds.

## Requirements

- Python 3.8 or newer; no third-party Python packages are needed.
- Network access to the NUT server on TCP port 3493 (or the configured port).
- SSH access from the machine running this script to the NAS. Configure
  non-interactive SSH authentication and allow the selected account to run the
  shutdown command without an interactive prompt.
- Wake-on-LAN enabled on the NAS and its network adapter. The machine running
  this script must be able to send a broadcast packet to the NAS network.

## Run

```powershell
python .\nut-nas.py `
	--nut-host 192.168.1.10 `
	--ups myups `
	--nas-host 192.168.1.20 `
	--nas-user admin `
	--ssh-key C:\Users\admin\.ssh\id_ed25519 `
	--nas-mac 00:11:22:33:44:55 `
	--shutdown-command "sudo shutdown -h now"
```

The NUT UPS name is the device name configured on the NUT server. The default
NUT port is 3493, the poll interval is 5 seconds, and both stability periods
are 60 seconds. Use `--help` to see options for changing them, the broadcast
address, and the Wake-on-LAN port.

The monitor persists battery/online timers and NAS action state in
`~/.nut-nas-state.json` (the current user's home directory). Set `--state-file`
to choose another location. Writes are atomic, but the state file is not locked.
Run only one monitor per state file: concurrent instances can overwrite each
other's timer/action state and may issue duplicate NAS commands.

If an SSH shutdown attempt times out or otherwise has an uncertain result, the
monitor records it as pending and does not blindly repeat the shutdown during
that outage. After power is stably online, it sends WOL to resolve that pending
state. If the JSON state file is unreadable or malformed, the monitor stops
rather than risk acting on an assumed state. Repair or reset it only after
checking the actual UPS and NAS state.

Keep the script running independently of the NAS so it can observe the return
of power.
