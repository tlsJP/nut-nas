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

Linux:

```sh
python3 ./nut-nas.py \
	--nut-host 192.168.1.10 \
	--ups myups \
	--nas-host 192.168.1.20 \
	--nas-user admin \
	--ssh-key /home/monitor/.ssh/nut-nas \
	--nas-mac 00:11:22:33:44:55 \
	--shutdown-command "sudo shutdown -h now"
```

Windows PowerShell:

```powershell
python .\nut-nas.py `
	--nut-host 192.168.1.10 `
	--ups myups `
	--nas-host 192.168.1.20 `
	--nas-user admin `
	--ssh-key "$env:USERPROFILE\.ssh\nut-nas" `
	--nas-mac 00:11:22:33:44:55 `
	--shutdown-command "sudo shutdown -h now"
```

## Set up SSH authentication

The monitor authenticates to the NAS with an SSH private key. The private key is
kept only on the machine running `nut-nas.py`; the corresponding public key is
added to the NAS account's authorized SSH keys.

Generate a dedicated key pair on the machine running the monitor.

Linux:

```sh
mkdir -p ~/.ssh
chmod 700 ~/.ssh
ssh-keygen -t ed25519 -f ~/.ssh/nut-nas -C "nut-nas monitor"
```

Windows PowerShell:

```powershell
New-Item -ItemType Directory -Force "$env:USERPROFILE\.ssh" | Out-Null
ssh-keygen -t ed25519 -f "$env:USERPROFILE\.ssh\nut-nas" -C "nut-nas monitor"
```

Using an empty passphrase allows the unattended script to authenticate without
any prompt. If you set a passphrase, the key must be loaded into an SSH agent
because `--ssh-key` does not provide a way to enter it interactively. Keep the
private key secure and never add it to the repository or copy it to the NAS.

Install the public key (`nut-nas.pub`) on the NAS for the account that will
perform shutdowns. Do not copy the private key (`nut-nas`) to the NAS.

Linux, if `ssh-copy-id` is installed:

```sh
ssh-copy-id -i ~/.ssh/nut-nas.pub admin@nas-hostname
```

Windows PowerShell does not always include `ssh-copy-id`. Display the public
key, copy its full output line, then connect to the NAS:

```powershell
Get-Content "$env:USERPROFILE\.ssh\nut-nas.pub"
ssh admin@nas-hostname
```

In the NAS shell, create the authorized-keys file and append the copied public
key as one line:

```sh
mkdir -p ~/.ssh
chmod 700 ~/.ssh
printf '%s\n' 'paste the complete public key here' >> ~/.ssh/authorized_keys
chmod 600 ~/.ssh/authorized_keys
```

Replace `admin` and `nas-hostname` with the NAS SSH account and address. Ensure
the `.ssh` directory and `authorized_keys` file are owned by that NAS account.

Test the key from the monitor machine.

Linux:

```sh
chmod 600 ~/.ssh/nut-nas
ssh -i ~/.ssh/nut-nas admin@nas-hostname
```

Windows PowerShell:

```powershell
ssh -i "$env:USERPROFILE\.ssh\nut-nas" admin@nas-hostname
```

For unattended use, leave the key passphrase empty or configure an SSH agent
for the account running the monitor.

For passwordless shutdowns, configure the NAS account to run only the shutdown
command without a password using `sudoers`. On the NAS, run `sudo visudo` and
add a restricted rule, for example:

```text
admin ALL=(root) NOPASSWD: /sbin/shutdown -h now
```

Use the exact command path and shutdown command available on the NAS. Restrict
the rule to that command and account rather than granting general passwordless
`sudo` access.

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
