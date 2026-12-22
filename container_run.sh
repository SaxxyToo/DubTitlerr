#!/bin/sh
# Entrypoint (supervisor) for the dubtitle-builder container. Runs three loops in parallel:
#   - merge loop  (CPU + local LLM): every MERGE_INTERVAL, repair+merge+Plex-refresh any
#     newly finished episode across the library -> subs appear in Plex per-episode.
#   - review loop (idle): the [S-7] review page, where a human rules on the repairs
#     accept_repair admitted without anything checking their meaning.
#   - generate loop (GPU): sweep the show order transcribing English dubs; when the sweep
#     is fully caught up, idle RESCAN_INTERVAL then sweep again to pick up newly added anime.
# Idempotent + restart-safe: done episodes are skipped instantly, so a restart just resumes.
#
# SOFT STOP. The host stops the container with `docker stop`, i.e. SIGTERM to PID 1 and,
# after the grace period, SIGKILL -- and a SIGKILL during transcription leaves a permanent
# <stem>.dubtitles.fail poison marker (a `fail` row in the artifact store). So this script is a supervisor, not an exec: on
# SIGTERM/SIGINT it only touches $STOP_FLAG. gen_loop.sh, merge_pass.sh and generate.py
# check the flag BETWEEN units of work, finish the unit in flight, and exit; the signal is
# never forwarded to them (only to the stateless review server).
set -u
: "${APP_DIR:=/app}"
export APP_DIR
# python3 -m needs the app dir (which holds the dubtitlerr/ package) on the import path.
PYTHONPATH="$APP_DIR${PYTHONPATH:+:$PYTHONPATH}"
export PYTHONPATH
: "${STOP_FLAG:=/tmp/dubtitlerr.stop}"
export STOP_FLAG
: "${CONFIG_DIR:=/config}"
export CONFIG_DIR
mkdir -p "$CONFIG_DIR" || exit 1
# >>> single worker
# ONE worker per library. Nothing in the code locks across workers (AGENTS.md), so two workers
# on the same library race on <stem>.muxtmp.mkv and re-transcribe each other's episodes. This
# is the container-level claim: a second start on the same /config refuses to run instead of
# racing, and the lock dies with the holder, so a crash-restarted worker needs no cleanup.
if command -v flock >/dev/null 2>&1; then
	exec 9>"$CONFIG_DIR/worker.lock" || {
		echo "FATAL: cannot open the worker lock $CONFIG_DIR/worker.lock"
		exit 1
	}
	if ! flock -n 9; then
		echo "FATAL: another worker already holds $CONFIG_DIR/worker.lock — one worker per library (stop the other container before restarting)"
		exit 1
	fi
else
	echo "FATAL: flock(1) is missing. Install util-linux before starting the worker."
	exit 1
fi
# <<< single worker

rm -f "$STOP_FLAG" # a stale flag from an earlier `docker stop` + `docker start` must not stop a fresh run

# External tools, checked once at boot. Every call site looks ffmpeg / ffprobe / mkvmerge /
# bsdtar up on PATH when it needs it, so a container built without one fails inside single
# episodes and the output reads like ordinary work ("no stream", "nothing to harvest"). The
# check refuses to start without the three load-bearing ones and only warns about bsdtar,
# which costs .rar reference packs rather than delivery. Guarded on the module file like the
# settings exporter below: a partial tree (tests, a stripped install) simply skips it.
if [ -f "$APP_DIR/dubtitlerr/core/toolcheck.py" ] && ! python3 -m dubtitlerr.core.toolcheck; then
	echo "container_run: refusing to start with a missing external tool (see above)" >&2
	exit 2
fi
# Persisted processing state (running / paused / stopped). The file lives in the config volume,
# so it survives a recreate; container_run.sh materialises `paused` when it is absent BEFORE any
# loop starts. That is the owner requirement of 2026-11-19: starting the app must not
# start it on the library. PROCESSING_BOOT_DEFAULT only covers a file deleted mid-run.
: "${PROCESSING_STATE_FILE:=$CONFIG_DIR/processing.json}"
export PROCESSING_STATE_FILE
: "${PROCESSING_POLL_INTERVAL:=15}" # seconds a paused loop sleeps between boundary checks
export PROCESSING_POLL_INTERVAL
PROCESSING_BOOT_DEFAULT=paused
export PROCESSING_BOOT_DEFAULT
# A snapshot of the config folder before an update changes any file in it (#560). Never a reason not to start.
if [ -f "$APP_DIR/dubtitlerr/core/config_backup.py" ]; then
	python3 -m dubtitlerr.core.config_backup boot || true
fi
# >>> stored settings
# First the one-time import of an old runtime.env (idempotent). Then the container- and server-scope settings from settings.json /
# secrets.json, exported BEFORE the defaults below and before any child
# starts, so MERGE_INTERVAL, MERGE_WINDOW, REVIEW_PORT and the other restart-applied keys take the stored value. --boot also
# exports DT_BOOT_<KEY>, the value the container held, so the page can still say what a stored value overrides. --boot never
# prints a secret; the review server's own secrets are exported in run_review_server below. A missing or failing exporter
# changes nothing: the container environment stands.
if [ -f "$APP_DIR/dubtitlerr/review/review_settings_write.py" ]; then
	python3 -m dubtitlerr.review.review_settings_write migrate || echo "settings migration failed (continuing)"
	eval "$(python3 -m dubtitlerr.review.review_settings_write export --boot --scope container)" || true
	eval "$(python3 -m dubtitlerr.review.review_settings_write export --boot --scope server)" || true

# A hosted stage backend has no keyless mode, and --boot above never prints a secret.
# Export the GENERATE and MERGE scopes' stored secrets into the supervisor, which both
# loops inherit: without DT_CONN_KEY_REPAIR / DT_CONN_KEY_RESTORE / DT_CONN_KEY_VERIFY the
# repair, restoration and verify calls go out with no Authorization header and every
# episode refuses as "the repair backend was unreachable" (measured 2026-12-07 on the
# openrouter-backed deployment: 2,329 refusals in 20 h, delivery half of every sweep lost).
# The server-scope secrets stay confined to the review server below; these are the loops'
# own stage keys, which the exporter reports as belonging to their scopes.
	for _scope in gen merge; do
		eval "$(python3 -m dubtitlerr.review.review_settings_write export --scope "$_scope" --secrets-only 2>/dev/null)" || true
	done
fi
# One library setting is enough: the merge and mux roots follow ANIME_ROOT unless they are set themselves (#549).
if [ -n "${ANIME_ROOT:-}" ]; then
	: "${MERGE_ROOTS:=$ANIME_ROOT}"
	: "${MUX_ROOTS:=$ANIME_ROOT}"
	export MERGE_ROOTS MUX_ROOTS
fi
# <<< stored settings
# The show order and the glossaries belong to MEDIA_UID:MEDIA_GID, so they can be edited over a network share. Keys,
# accounts, settings and the store stay root's.
python3 -m dubtitlerr.core.appdata 2>/dev/null || true
# One id per container start. /api/status reports it, so a page that asked for a restart can tell the new server from the old one
# that is still answering while the builder finishes its episode. A crash-restarted review server keeps the id. (Not DT_BOOT_*:
# that prefix belongs to the exporter's per-key copies.)
DT_CONTAINER_BOOT_ID=$(cat /proc/sys/kernel/random/uuid 2>/dev/null || date +%s)
export DT_CONTAINER_BOOT_ID
# >>> version
# The release this image carries, from the one place it is written (dubtitlerr/__init__.py). Printed
# in the boot banner below, so `docker logs` answers "which build is this?" without an API call or a
# login. The fallback keeps a misbuilt image booting: an unknown version is not a reason to stop.
DT_VERSION=$(python3 -c 'import dubtitlerr; print(dubtitlerr.__version__)' 2>/dev/null) || DT_VERSION=unknown
export DT_VERSION
# <<< version
# >>> media binaries
# ffmpeg, ffprobe and mkvmerge resolve through PATH at every call site, so a build (or PATH)
# that lacks one used to surface as a per-episode failure once the loops were already working
# -- and a mux-stage failure can park an episode. Refuse at boot instead. Shell builtins only,
# deliberately: like the flock above, this check must not depend on python or the app package
# (a misbuilt app still boots; missing media binaries are a refusal). bsdtar is deliberately
# not in the list: refs/acquire guards it per-feature (.rar reference archives only).
_missing_bins=""
for _bin in ffmpeg ffprobe mkvmerge; do
	command -v "$_bin" >/dev/null 2>&1 || _missing_bins="$_missing_bins $_bin"
done
if [ -n "$_missing_bins" ]; then
	echo "FATAL: missing media binaries:$_missing_bins -- refusing to start (the image must provide them)"
	exit 1
fi
# <<< media binaries
: "${MERGE_INTERVAL:=600}"    # seconds between merge sweeps
: "${RESCAN_INTERVAL:=21600}" # seconds to idle after a full generate sweep (default 6h)
: "${REVIEW_RESTART:=15}"     # seconds before restarting the review server after an exit
# Hours in which a merge sweep may run, "HH:MM-HH:MM". EMPTY BY DEFAULT: an install that has
# not opted in behaves exactly as before. Set it when the repair backend is only up for part
# of the day -- a sweep that runs with the endpoint down used to queue one unreviewable
# llm_empty entry per target (measured: 1,299 across 11 episodes) before repair.process
# learned to refuse. The window stops the wasted work; the guard stops the damage.
: "${MERGE_WINDOW:=}"

if [ -f "$APP_DIR/shell/lib.sh" ]; then
	. "$APP_DIR/shell/lib.sh"
else # lib missing (misbuilt image): never stop, plain sleeps
	stop_requested() { return 1; }
	sleep_unless_stopped() { sleep "$1"; }
	processing_state() { printf '%s\n' "${PROCESSING_BOOT_DEFAULT:-running}"; }
	hold_while_paused() { return 0; }
fi

# Materialise the default before any child starts. `init` writes `paused` ONLY when the file is
# absent, so a stored running/paused/stopped survives a recreate and is what boot honors. The
# shell fallback keeps a misbuilt/unmounted app from bypassing the default: the file must exist
# with `paused` in it, even if the Python module is unavailable.
boot_state=""
if [ -f "$APP_DIR/dubtitlerr/core/processing_state.py" ]; then
	boot_state=$(python3 -m dubtitlerr.core.processing_state init --by boot 2>/dev/null) || boot_state=""
fi
if [ -z "$boot_state" ]; then
	if [ ! -f "$PROCESSING_STATE_FILE" ]; then
		mkdir -p "$(dirname "$PROCESSING_STATE_FILE")" 2>/dev/null || true
		_ps_tmp="$PROCESSING_STATE_FILE.$$.tmp"
		printf '{"at": "%s", "by": "boot", "state": "paused"}\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" >"$_ps_tmp" 2>/dev/null &&
			mv "$_ps_tmp" "$PROCESSING_STATE_FILE" 2>/dev/null || rm -f "$_ps_tmp"
	fi
	boot_state=$(processing_state)
fi
echo "==== dubtitle-builder up dubtitlerr ${DT_VERSION} $(date) — processing=${boot_state} merge_interval=${MERGE_INTERVAL}s rescan=${RESCAN_INTERVAL}s ===="

# Notifications are REPORTING ONLY: failures are swallowed, so a broken notify can never change this
# supervisor's exit code or the fate of a loop. merge_pass.sh reports its own preflight failures and
# pass results, so this file emits only the fence no other component can see: the generate loop
# dying on its own (which is what takes the container down).
notify_send() {
	python3 -m dubtitlerr.core.notify send "$@" >/dev/null 2>&1 || true
}

# merge loop in the background. It checks the flag at the top of each iteration; the merge
# pass in flight finishes first (merge_pass.sh stops starting new stems on its own).
(
	while :; do
		if stop_requested; then break; fi
		# Pause boundary: a paused/stopped app keeps the review server up and starts no sweep.
		# A stop that arrives while holding returns non-zero, so the loop drains like today.
		hold_while_paused || break
		if [ -n "$MERGE_WINDOW" ] && ! python3 -c "import sys,time; from dubtitlerr.core import common; t=time.localtime(); sys.exit(0 if common.within_window(sys.argv[1], t.tm_hour, t.tm_min) else 1)" "$MERGE_WINDOW" 2>/dev/null; then
			echo "merge_pass: outside MERGE_WINDOW=$MERGE_WINDOW ($(date +%H:%M)) — skipping this sweep"
		else
			sh "$APP_DIR/merge_pass.sh" || echo "merge_pass error (continuing)"
		fi
		sleep_unless_stopped "$MERGE_INTERVAL"
	done
) &
merge_pid=$!

backup_pid=
# One snapshot of the config folder a day, paused or not (#560). It only reads what the loops write.
if [ -f "$APP_DIR/dubtitlerr/core/config_backup.py" ]; then
	(
		while :; do
			sleep_unless_stopped 3600
			if stop_requested; then break; fi
			python3 -m dubtitlerr.core.config_backup due || true
		done
	) &
	backup_pid=$!
fi

# review server in the background. [S-8]: its failure must not take down the container, so
# it is a restart loop inside a subshell rather than a bare launch -- a port already in use
# or an unwritable token directory is an annoyance to be logged and retried, never an outage
# that stops the GPU sweep mid-episode and leaves a fail poison marker in the store behind.
# The generate loop below is what keeps the container alive. The review server is stateless,
# so unlike the other loops it IS killed on SIGTERM (the subshell's TERM trap does it) and is
# not restarted once the stop flag exists.
# >>> stored server secrets
# The stored server-scope secrets (WEBHOOK_TOKEN, REVIEW_TOKEN, ...) are restart-applied, but --boot above never prints a secret,
# so they are exported here, inside the server's own background subshell, which then becomes the server (exec). The container's
# other processes (merge and generate loops, their children) never see them, and no DT_BOOT_ copy of a container secret is made:
# --secrets-only prints only a 1/empty flag saying whether the container held a value of its own. Read again on every restart of
# the server, so a restart picks up a changed secret. A missing or failing exporter leaves the container environment.
run_review_server() {
	if [ -f "$APP_DIR/dubtitlerr/review/review_settings_write.py" ]; then
		eval "$(python3 -m dubtitlerr.review.review_settings_write export --scope server --secrets-only 2>/dev/null)" || true
	fi
	exec python3 -m dubtitlerr.review.review_server
}
# <<< stored server secrets
(
	# The trap is installed BEFORE the fork: a TERM landing between `&` and `trap` would exit
	# this subshell and leave the review server orphaned through the shutdown drain.
	c=
	trap 'kill $c 2>/dev/null; exit 0' TERM
	while :; do
		if stop_requested; then break; fi
		run_review_server &
		c=$!
		wait "$c" || echo "review_server exited (restarting in ${REVIEW_RESTART}s)"
		if stop_requested; then break; fi
		sleep_unless_stopped "$REVIEW_RESTART"
	done
) &
review_pid=$!

# generate loop in the background too; this script supervises it.
sh "$APP_DIR/gen_loop.sh" &
gen_pid=$!

# PID 1 only: the signal becomes a flag. Nothing here ever signals gen_loop/merge/generate/mux.
# _sig records that the trap fired so the wait loop can tell an interrupted wait (the child
# is still draining) from the child's own exit status -- a `kill -0` probe after `wait` cannot:
# the pid has been reaped, and a recycled pid reads as alive.
_sig=0
trap 'touch "$STOP_FLAG"; _sig=1; echo "soft stop requested $(date)"; kill -TERM "$review_pid" 2>/dev/null' TERM INT

# `wait` returns early (128+sig) when the trapped signal arrives; loop until the child has
# really exited. The trap sets _sig, which is what separates "interrupted, child still
# draining" from "child exited because of a signal": no `kill -0` probe on a pid that wait
# has already reaped (a recycled pid would read as alive and the loop would spin).
rc=0
while :; do
	wait "$gen_pid"
	rc=$?
	if [ "$_sig" = 1 ] && [ "$rc" -gt 128 ]; then
		_sig=0
		continue
	fi
	break
done

if stop_requested; then
	# soft stop: gen_loop exited because of the flag; let the merge pass in flight finish
	while :; do
		wait "$merge_pid"
		st=$?
		if [ "$_sig" = 1 ] && [ "$st" -gt 128 ]; then
			_sig=0
			continue
		fi
		break
	done
	[ -z "$backup_pid" ] || wait "$backup_pid" # it ends at the flag; a backup being written is finished first
	echo "soft stop complete $(date)"
	exit 0
fi

# gen_loop died on its own: fail loud (container exits, the restart policy restarts it).
kill "$merge_pid" "$review_pid" $backup_pid 2>/dev/null
notify_send --event pass.failed --loop generate \
	--summary "generate loop exited (rc=$rc) — the container is restarting" \
	--detail '{"stage":"generate","reason":"loop-exited"}'
exit "$rc"
