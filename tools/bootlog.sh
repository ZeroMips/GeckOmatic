#!/bin/bash
#
# Copyright (c) 2026 Dirk Eibach
# SPDX-License-Identifier: BSD-2-Clause
#
# The console of the board from power-on, for a recording of the whole boot: start this, then switch the board off and on. For every
# power-on it waits for the board's USB serial port, starts its own litex_server on it (port 1235 by default, so that a server still bound
# to 1234 on the old, vanished port is no obstacle) and attaches tools/gkterm.py --quiet (Enter = CR). When the board goes away it clears
# the screen and its scrollback and waits for the next power-on, so each recording starts on an empty screen; the script's own messages go
# to the terminal's window title only. The BIOS holds its output back for about 5 s after power-on until somebody reads it
# (firmware/boot/console.c), so the splash is not lost; without a reader the board boots anyway. Ctrl-] leaves. With LOG set, every
# session is also appended to that file (util-linux `script`).
#
#   tools/bootlog.sh [build/i9auto_s4/csr.csv]
#   LOG=build/logs/boot.log tools/bootlog.sh
#
# Do not run another console reader (gk.py console, a second gkterm) at the same time.

cd "$(dirname "$0")/.." || exit 1
source env.sh >/dev/null 2>&1
CSV=${1:-build/i9auto_s4/csr.csv}
PORT=${PORT:-1235}
HEXPORT=$(printf '%04X' "$PORT")
SRV=
WATCH=

title() { printf '\033]0;bootlog: %s\007' "$*"; }
clear_screen() { printf '\033[H\033[2J\033[3J'; }
present() { ls /dev/ttyACM* >/dev/null 2>&1; }
cleanup() {
	[ -n "$WATCH" ] && kill "$WATCH" 2>/dev/null
	[ -n "$SRV" ] && kill "$SRV" 2>/dev/null
	WATCH= SRV=
}
trap 'cleanup; title done' EXIT
trap 'exit 130' INT TERM HUP                                                         # Ctrl-C too: the EXIT trap ends the server
listening() { grep -q ":$HEXPORT 00000000:0000 0A" /proc/net/tcp; }

clear_screen
while :; do
	if present; then
		title "switch the board off and on"
		while present; do sleep 0.05; done
		clear_screen
	fi
	title "waiting for the board (switch it on)"
	while ! present; do sleep 0.02; done
	DEV=$(ls /dev/ttyACM* | head -1)
	while [ -e "$DEV" ] && { [ ! -r "$DEV" ] || [ ! -w "$DEV" ]; }; do sleep 0.02; done    # udev sets the permissions a moment later

	if listening; then
		echo "bootlog: port $PORT is taken (a litex_server left over? ps -eo pid,args | grep litex_server; kill it by its PID, or PORT=...)" >&2
		exit 1
	fi
	litex_server --uart --uart-port "$DEV" --uart-baudrate 1000000 --bind-port "$PORT" >/dev/null 2>&1 &
	SRV=$!
	until listening; do                                                              # listening (do not probe it by connecting)
		kill -0 "$SRV" 2>/dev/null || break
		sleep 0.05
	done
	if ! kill -0 "$SRV" 2>/dev/null; then
		SRV=
		if [ -e "$DEV" ]; then
			echo "bootlog: litex_server on $DEV failed" >&2
			exit 1
		fi
		continue                                                                     # the port went away again: wait for it
	fi
	( while [ -e "$DEV" ]; do sleep 0.05; done; kill "$SRV" 2>/dev/null ) &           # the board went away: end the server, gkterm sees it
	WATCH=$!
	title "board on $DEV (Ctrl-] leaves)"
	if [ -n "$LOG" ]; then
		script -q -f -a -e -c "python3 tools/gkterm.py --quiet --csr-csv '$CSV' --port $PORT" "$LOG"
	else
		python3 tools/gkterm.py --quiet --csr-csv "$CSV" --port "$PORT"
	fi
	rc=$?
	cleanup
	[ "$rc" -eq 3 ] || break                                                         # Ctrl-] (or another error): leave
	stty sane 2>/dev/null
	while [ -e "$DEV" ]; do sleep 0.05; done                                         # the board went away: an empty screen for the next take
	clear_screen
done
