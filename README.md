# SIM Desk

SIM Desk lets you check and use the cellular modems on your Linux machine: see each modem's status and signal, send and read SMS, and run USSD codes. It's built on the [ModemManager](https://modemmanager.org/) D-Bus API.

## Requirements

- Linux with ModemManager running
- Python 3.12 or newer
- PyGObject 3.50 or newer (`python3-gi`, or [from pip](#installing-pygobject-with-pip-instead))
- ModemManager's GObject bindings (`gir1.2-modemmanager-1.0`)
- `make` and `git`

On Debian 13 or newer, or Ubuntu 26.04 or newer:

```bash
sudo apt install modemmanager python3-gi python3-venv gir1.2-modemmanager-1.0 make git
```

> [!NOTE]
> On Ubuntu 24.04, `python3-gi` is older than 3.50. Run the same command, then set up with [PyGObject from pip](#installing-pygobject-with-pip-instead) instead of the plain `make setup` below.

## Setup

```bash
git clone https://github.com/PromiseFru/sim-desk.git
cd sim-desk
make setup
```

`make setup` creates `venv` and installs the Git hooks. By default, the venv uses your distribution's PyGObject.

Run `make run` to print each modem's identity, state, network and signal.

> [!TIP]
> If `make run` prints `No modems found`, check that ModemManager sees your modem with `mmcli -L`.

### Command line

`make run` runs `python -m simdesk.core`, whose default command is `info`. Its commands are below, and `--help` after any of them lists its options:

```bash
venv/bin/python -m simdesk.core                       # each modem's info
venv/bin/python -m simdesk.core watch                 # changes, until Ctrl+C or the modem is removed
venv/bin/python -m simdesk.core sms list
venv/bin/python -m simdesk.core sms send NUMBER "Hello"
venv/bin/python -m simdesk.core sms delete 3          # a number from sms list
venv/bin/python -m simdesk.core log                   # ModemManager's log, until Ctrl+C
```

SIM Desk stores each message it sends or receives, by SIM, since a modem can lose the messages it holds. `sms list` and `sms delete` work with the stored messages, and `sms delete` also deletes the modem's message if it's still there. Add `--on-modem` to work with the messages on the modem instead.

> [!NOTE]
> Run from a git checkout, SIM Desk stores messages in the checkout's `.data/` folder, so `git clean -fdx` deletes them. Use `--store PATH` to keep them elsewhere.

> [!WARNING]
> The message store isn't encrypted, so consider encrypting your disk.

For more detail in `log`, raise ModemManager's log level with `sudo mmcli -G DEBUG`, and set it back with `sudo mmcli -G INFO`.

With more than one modem, `watch` and `sms` need `--modem` and the modem number `mmcli -L` shows. Put it before the command:

```bash
venv/bin/python -m simdesk.core --modem 1 sms list
```

### Installing PyGObject with pip instead

Use this on Ubuntu 24.04, or to use a Python other than the system one. Install PyGObject's build dependencies and pass `PYGOBJECT=pip` to build it from PyPI into the venv:

```bash
sudo apt install libgirepository-2.0-dev libcairo2-dev pkg-config python3-dev build-essential
make setup PYGOBJECT=pip
```

To use another Python, also pass `SYSTEM_PYTHON=/path/to/python3` to `make setup`. That Python needs its own development headers in place of `python3-dev`.

> [!IMPORTANT]
> The ModemManager bindings (`gir1.2-modemmanager-1.0`) aren't on PyPI. They describe the system's ModemManager library, so install them with apt either way.

> [!NOTE]
> To switch between the two setups, delete `venv` and run `make setup` again.

## License

SIM Desk is free software, licensed under the GNU General Public License v3.0 or later. See [LICENSE](LICENSE).
