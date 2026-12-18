#!/bin/bash
# Speaker processing for the built-in speakers: Microsoft's own tuning, run by PipeWire.
# Run as your own user (PipeWire, WirePlumber and their settings are per user). No root needed.
#   ./audio/install.sh            build, test, install, switch the speakers over
#   ./audio/install.sh status     what is active
#   ./audio/install.sh remove     back to the stock speaker path
#   ./audio/install.sh set NAME VALUE   change a control of the running filter until the next restart, e.g.
#                                 set Enable 0 (volume only, to compare), set "Treble limit" 60 (Microsoft's full treble lift)
# Running it again keeps what you changed in the tuning file and the volume you had.
#
# What it sets up (docs/engineering-log.md, 2026-12-10, has the reasoning):
#   - sl7_speaker.so, a LADSPA plugin built here with the numbers of Microsoft's tuning for this model
#     (tuning/SurfaceAPO_<model>.h, made by gen-tuning.py from the SurfaceAPO_<model>.json of the Surface
#     driver pack; nothing is downloaded. A model without a header there gets the pack from Microsoft:
#     0.9 GB, kept in ~/.cache/sl7-driverpack)
#   - a PipeWire sink "Surface Laptop Speakers" that runs the plugin and feeds the real speaker sink;
#     WirePlumber creates it whenever the speaker sink exists and hides the raw sink from applications
#   - two mixer settings on the sound card: the DSP's generic speaker compressor off (the plugin has
#     Microsoft's), and the DSP speaker volume 4 dB down so the peak level stays at what the stock path gave.
#     A user unit sets both again at every login, because ALSA re-initialises the card to its defaults
#     (compressor on) whenever a kernel or firmware update changes the card's controls.
set -euo pipefail
D=$(cd "$(dirname "$0")" && pwd)
[ "$(id -u)" != 0 ] || { echo "run this as your own user, without sudo: PipeWire and its settings are per user"; exit 1; }
command -v python3 >/dev/null || { echo "python3 is needed"; exit 1; }   # used a few lines down already

CACHE=${XDG_CACHE_HOME:-$HOME/.cache}/sl7-driverpack
BUILD=$CACHE/build
CONF=${XDG_CONFIG_HOME:-$HOME/.config}
STATE=${XDG_STATE_HOME:-$HOME/.local/state}/wireplumber
PLUGIN=$HOME/.local/lib/sl7-audio/sl7_speaker.so
GRAPH=$CONF/sl7-audio/speaker-graph.conf
WPCONF=$CONF/wireplumber/wireplumber.conf.d/60-sl7-speaker.conf
UNIT=$CONF/systemd/user/sl7-speaker-mixer.service
# Left by "remove": this user went back to the stock path on purpose. The speaker tuning is the standard
# second step of the installation, and "status", the end of "install.sh all" and sl7-settings say so
# where it is missing; they do not say it to somebody who took it out.
BY_CHOICE=$CONF/sl7-audio/stock-by-choice
CARD=sofsoundwire
SINK=sl7_speaker
TITLE="Surface Laptop Speakers"
DRC_SWITCH='Post Mixer Speaker Playback DRC switch'
DSP_VOLUME='Post Mixer Speaker Playback Volume'
# The stock path (100 Hz high-pass, compressor at -30 dB, 10:1, +13.7 dB make-up) puts at most about
# -4.1 dBFS on the amplifier. The plugin's limiter stops at -0.5 dBFS, and the plugin holds the same
# ceiling for what the DSP's high-pass makes of its output afterwards (hp_guard in sl7_speaker.c: without
# it, hard-clipped bass came out of that filter up to 7 dB higher). So 4 dB of DSP attenuation keeps the
# peak at -4.5 dBFS. The amplifier runs without its Windows protection firmware; do not raise this
# without measuring. One step of the control is 2 dB, 45 is 0 dB.
DSP_VOLUME_STEP=43
TRIM_DB=$(( (DSP_VOLUME_STEP - 45) * 2 ))
# The raw speaker sink behind the filter stays at this low volume (WirePlumber's own default for a new
# device, so losing the saved state changes nothing) and the plugin's "Output gain" undoes it exactly.
# The point: if the filter is ever missing, what reaches the speakers directly is quiet, not full level.
RAW_VOLUME=0.064
OUT_GAIN_DB=$(python3 -I -c "import math; print(round(-20 * math.log10($RAW_VOLUME), 4))")
# The volume slider's curve. PipeWire's own is position^3: -18 dB half way, -36 dB at a quarter. Microsoft's
# tuning was made for the slider of Windows, whose curve is close to position^1.75 (-10.5 dB half way,
# -20 dB at a quarter, measured on Windows 10); its volume-dependent stages span the top 25 dB only. With
# PipeWire's curve everything below half was too quiet to use. 3 gives PipeWire's curve back.
TAPER=1.75
FIRST_VOLUME=0.17      # slider position of the new sink on first install: -27 dB on the curve above
# How far down the volume tables the lift follows, in dB below full volume (60 = all of Microsoft's).
# Bass: all of it. Measured 2026-12-10 with a microphone: 100 to 320 Hz at -6 dBFS at the amplifier,
# which is 1.5 dB under the highest level this setup can send, gave 2 to 7 % distortion, no buzz and no
# compression. The last 1.5 dB were not measured.
# Treble: 15, which measured level with the midrange at the listening position; Microsoft's full shelf
# adds another 2 to 3.5 dB above 8 kHz. That one is taste: ./audio/install.sh set "Treble limit" 60
BASS_LIMIT=60
TREBLE_LIMIT=15

mixer_get() { amixer -D "hw:$CARD" cget name="$1" 2>/dev/null | sed -n 's/^ *: values=//p' || true; }   # empty when there is no such card or no amixer
mixer_set() { amixer -q -D "hw:$CARD" cset name="$1" "$2"; }
have_card() { [ -n "$(mixer_get "$DRC_SWITCH")" ]; }

# node.name of the raw speaker sink, from the sound card's PipeWire device (the sink itself may be hidden)
raw_sink() {
  pw-dump | python3 -I -c '
import json, sys
for o in json.load(sys.stdin):
    p = (o.get("info") or {}).get("props") or {}
    if o.get("type", "").endswith("Device") and p.get("alsa.id") == sys.argv[1]:
        print("alsa_output." + p["device.name"].removeprefix("alsa_card.") + ".HiFi__Speaker__sink")
        break' "$CARD"
}

# set the raw speaker route's volume through the device (works while the sink is hidden)
raw_route_volume() {   # $1 = linear volume
  local args
  args=$(pw-dump | python3 -I -c '
import json, sys
for o in json.load(sys.stdin):
    p = (o.get("info") or {}).get("props") or {}
    if o.get("type", "").endswith("Device") and p.get("alsa.id") == sys.argv[1]:
        for r in o["info"].get("params", {}).get("Route", []):
            if r.get("direction") == "Output" and "Speaker" in r.get("name", ""):
                print(o["id"], r["index"], r["device"])' "$CARD")
  [ -n "$args" ] || return 1            # the speaker route is not the active one (headphones plugged in)
  set -- $args "$1"
  pw-cli set-param "$1" Route "{ index: $2, device: $3, props: { mute: false, channelVolumes: [ $4, $4 ] }, save: true }" >/dev/null 2>&1
}

# current volume of the raw speaker route, rounded as WirePlumber stores it; empty if the route is not active
raw_route_get() {
  pw-dump | python3 -I -c '
import json, sys
for o in json.load(sys.stdin):
    p = (o.get("info") or {}).get("props") or {}
    if o.get("type", "").endswith("Device") and p.get("alsa.id") == sys.argv[1]:
        for r in o["info"].get("params", {}).get("Route", []):
            if r.get("direction") == "Output" and "Speaker" in r.get("name", ""):
                v = (r.get("props") or {}).get("channelVolumes") or []
                if v: print("%g" % round(max(v), 6))' "$CARD"
}

# WirePlumber's saved volumes. Only safe to edit while WirePlumber is stopped (it rewrites them).
#   $1 = raw speaker route volume to store, or "" to leave it
#   $2 = volume for our sink if it has none stored yet, or "" to leave it
#   $3 = node.name of the raw speaker sink (for the card whose route is meant), $4 = "default" to make our
#        sink the stored default where the raw sink was, "undefault" for the reverse, "" to leave it
# Prints "seeded" when it stored a volume for our sink, which then had none.
edit_state() {
  python3 -I - "$STATE" "$1" "$2" "$TITLE" "${3:-}" "${4:-}" "$SINK" <<'EOF'
import os, re, sys
state, raw, ours, title, raw_sink, default, sink = sys.argv[1:8]
card = "alsa_card." + raw_sink.removeprefix("alsa_output.").removesuffix(".HiFi__Speaker__sink") if raw_sink else None
def rw(name, fn):
    path = os.path.join(state, name)
    lines = open(path, encoding="utf-8").read().splitlines() if os.path.exists(path) else ["[%s]" % name]
    out = fn(lines)
    os.makedirs(state, exist_ok=True)
    open(path, "w", encoding="utf-8").write("\n".join(out) + "\n")
if raw:
    def routes(lines):
        # the speaker route of this sound card, not of any card that has a route called Speaker
        who = re.escape(card) if card else r'alsa_card\..*sof_sdw[^:]*'
        pat = re.compile(r'^(' + who + r':output:.*Speaker=.*"channelVolumes":)\[[^\]]*\](.*)$')
        return [pat.sub(lambda m: "%s[%s, %s]%s" % (m.group(1), raw, raw, m.group(2)), l) for l in lines]
    rw("default-routes", routes)
if default and raw_sink and os.path.exists(os.path.join(state, "default-nodes")):
    # A default sink that the user once chose outranks every priority. If that is the raw speaker sink,
    # which is hidden from applications but not from WirePlumber, sound would go around the plugin.
    old, new = (raw_sink, sink) if default == "default" else (sink, raw_sink)
    def nodes(lines):
        return [l[:l.index("=") + 1] + new if "audio.sink" in l.split("=", 1)[0] and l.split("=", 1)[-1].strip() == old else l for l in lines]
    rw("default-nodes", nodes)
if ours:
    key = "Audio/Sink:media.name:" + title.replace(" ", "\\s")
    def props(lines):
        if any(l.startswith(key + "=") for l in lines):
            return lines
        print("seeded")
        v = float(ours) ** 3
        return lines + ['%s={"volume":1.000000, "mute":false, "channelVolumes":[%.6f, %.6f], "channelMap":["FL", "FR"]}' % (key, v, v)]
    rw("stream-properties", props)
EOF
}

sink_present() { pactl list sinks short 2>/dev/null | awk '{print $2}' | grep -qx "$SINK"; }
sink_percent() { pactl get-sink-volume "$SINK" 2>/dev/null | grep -oE '[0-9]+%' | head -1 | tr -d % || true; }
wait_for() { local i; for i in $(seq 1 40); do "$@" && return 0; sleep 0.25; done; return 1; }
# a stream that is paused (corked) is listed too, and is no reason to refuse
playing() { pactl list sink-inputs 2>/dev/null | grep -q 'Corked: no'; }

# WirePlumber is stopped while its saved state is edited. Whatever ends the script in between (an error
# under set -e, Ctrl-C) must not leave the session without it: no sound and no camera until it is started.
WP_STOPPED=
stop_wireplumber() { systemctl --user stop wireplumber; WP_STOPPED=1; }
start_wireplumber() { systemctl --user start wireplumber; WP_STOPPED=; }
trap 'if [ -n "$WP_STOPPED" ]; then echo "starting WirePlumber again"; systemctl --user start wireplumber || true; fi' EXIT

cmd_status() {
  if ! have_card; then echo "audio: no $CARD sound card with the SOF speaker controls"; return; fi
  local drc vol; drc=$(mixer_get "$DRC_SWITCH"); vol=$(mixer_get "$DSP_VOLUME")
  if [ -f "$WPCONF" ] && sink_present; then
    echo "audio: speaker processing active ($TITLE, volume $(sink_percent)%, $(strings "$PLUGIN" 2>/dev/null | grep -m1 -oE '\(([0-9A-Za-z_ .]+)\)$' || echo plugin))"
    [ "$drc" = off ] || echo "  WARNING: the DSP's generic compressor is on again ($DRC_SWITCH); it works against the plugin. Run: ./audio/install.sh"
    [ "$vol" = "$DSP_VOLUME_STEP,$DSP_VOLUME_STEP" ] || echo "  WARNING: DSP speaker volume is $vol, expected $DSP_VOLUME_STEP (${TRIM_DB} dB). Run: ./audio/install.sh"
    local rv; rv=$(raw_route_get)
    [ -z "$rv" ] || python3 -I -c "import sys; sys.exit(0 if abs($rv / $RAW_VOLUME - 1) < 0.01 else 1)" || echo "  WARNING: the raw speaker sink is at $rv instead of $RAW_VOLUME, so the level is off by that ratio. Run: ./audio/install.sh"
    [ "$(pactl get-default-sink 2>/dev/null)" = "$SINK" ] || echo "  default output is $(pactl get-default-sink 2>/dev/null), not the speakers"
  elif [ -f "$WPCONF" ]; then
    echo "audio: speaker processing installed but its sink is MISSING (plugin failed to load? journalctl --user -u wireplumber -b | grep -i -e filter -e ladspa)"
    echo "  sound plays unprocessed at a fixed low level and the volume keys do nothing: fix with ./audio/install.sh, or go back with ./audio/install.sh remove"
  elif [ -e "$BY_CHOICE" ]; then
    echo "audio: stock speaker path, as chosen with './install.sh audio remove' (DSP compressor $drc, DSP volume $vol); the speaker tuning again: ./install.sh audio"
  else
    echo "audio: speaker tuning NOT INSTALLED for this user: the speakers play the stock path, thin and tinny (DSP compressor $drc, DSP volume $vol). Run: ./install.sh audio"
  fi
}

cmd_set() {
  [ $# = 2 ] || { echo "usage: $0 set NAME VALUE   (Enable, Trim, \"DSP highpass\", \"Bass limit\", \"Treble limit\", Stages)"; exit 1; }
  case "$1" in Enable|Trim|"DSP highpass"|"Bass limit"|"Treble limit"|Stages|Taper) ;;
    *) echo "no control named '$1'. The controls: Enable, Trim, \"DSP highpass\", \"Bass limit\", \"Treble limit\", Stages, Taper (spelled like this)"; exit 1;; esac
  case "$2" in ''|*[!0-9.-]*) echo "the value has to be a number, not '$2'"; exit 1;; esac
  local id; id=$(pw-dump 2>/dev/null | python3 -I -c '
import json, sys
for o in json.load(sys.stdin):
    if ((o.get("info") or {}).get("props") or {}).get("node.name") == sys.argv[1]: print(o["id"])' "$SINK" 2>/dev/null) || id=
  [ -n "$id" ] || { echo "the $SINK sink is not running"; exit 1; }
  if pw-cli set-param "$id" Props "{ params = [ \"sl7:$1\" $2 ] }" >/dev/null 2>&1; then echo "sl7:$1 = $2 (until WirePlumber restarts; edit $GRAPH to keep it)"
  else echo "could not set sl7:$1 on the running filter (pw-cli failed)"; exit 1; fi
}

# The model, as the tuning files are named after it: the PCI subsystem device of the audio controller
# (3072 is the 13.8" laptop). Empty when there is no such device.
subsystem() { local s; s=$(cat /sys/bus/pci/devices/0000:00:1f.3/subsystem_device 2>/dev/null) || s=; s=${s#0x}; echo "${s^^}"; }

build() {
  command -v gcc >/dev/null || { echo "gcc is needed (sudo ./install.sh deps)"; exit 1; }
  # What the plugin is compiled with and tested against: this model's header in the repository, or, for
  # a model that has none, the JSON out of Microsoft's driver pack (which is then downloaded).
  local tuning; tuning=$D/tuning/SurfaceAPO_$(subsystem).h
  mkdir -p "$BUILD"
  if [ -f "$tuning" ]; then
    cp "$tuning" "$BUILD/tuning.h"
  else
    echo "no tuning for this model in $D/tuning (audio subsystem '$(subsystem)'): fetching Microsoft's driver pack"
    command -v curl >/dev/null || { echo "curl is needed to download it (sudo ./install.sh deps)"; exit 1; }
    command -v 7z >/dev/null || command -v 7zz >/dev/null || command -v 7za >/dev/null || { echo "7z is needed to unpack it (Fedora: sudo dnf install 7zip)"; exit 1; }
    tuning=$("$D/fetch-tuning.py")
    "$D/gen-tuning.py" "$tuning" "$BUILD/tuning.h"
  fi
  gcc -std=gnu11 -O2 -Wall -Wextra -fPIC -shared -fvisibility=hidden -I"$BUILD" -I"$D" -o "$BUILD/sl7_speaker.so" "$D/sl7_speaker.c" -lm
  gcc -std=gnu11 -O2 -Wall -Wextra -I"$BUILD" -I"$D" -o "$BUILD/harness" "$D/tests/harness.c" -lm
  echo "testing the plugin against the tuning (offline, about half a minute)..."
  if ! "$D/tests/check.py" "$tuning" "$BUILD/harness" > "$BUILD/check.log" 2>&1; then
    grep -E 'FAIL|FAILED' "$BUILD/check.log" || tail -5 "$BUILD/check.log"
    echo "the plugin does not reproduce the tuning; not installing (full report: $BUILD/check.log)"; exit 1
  fi
  echo "  $(grep -c '^  ok' "$BUILD/check.log") checks passed"
}

# The value a control has in the tuning file that is installed now, or the default: the README tells
# people to edit that file, so writing it again must not undo them. Trim and Output gain are not kept,
# they have to match what this script sets up.
kept() {   # $1 = control, $2 = default
  local v; v=$(sed -n "s/^ *\"$1\" *= *\(-\{0,1\}[0-9][0-9.]*\).*/\1/p" "$GRAPH" 2>/dev/null | head -1) || v=
  case "$v" in ''|*[!0-9.-]*) v=$2;; esac
  [ "$v" = "$2" ] || echo "  keeping your setting: $1 = $v (the default is $2)" >&2
  echo "$v"
}

write_configs() {
  local raw=$1 c_enable c_hp c_bass c_treble c_stages c_taper
  c_enable=$(kept "Enable" 1.0); c_hp=$(kept "DSP highpass" 1.0); c_bass=$(kept "Bass limit" "${BASS_LIMIT}.0")
  c_treble=$(kept "Treble limit" "${TREBLE_LIMIT}.0"); c_stages=$(kept "Stages" 31.0); c_taper=$(kept "Taper" "$TAPER")
  mkdir -p "$(dirname "$PLUGIN")" "$(dirname "$GRAPH")" "$(dirname "$WPCONF")"
  install -m 755 "$BUILD/sl7_speaker.so" "$PLUGIN.new" && mv -f "$PLUGIN.new" "$PLUGIN"
  cat > "$GRAPH" <<EOF
{
    # Surface Laptop 7 speaker processing: arguments for PipeWire's filter-chain module. WirePlumber loads
    # this when the built-in speaker sink appears ($WPCONF).
    # Written by SL_Intel_Linux/audio/install.sh; the file must start with the brace.
    node.description = "$TITLE"
    media.name       = "$TITLE"
    audio.rate       = 48000
    filter.graph = {
        nodes = [
            {
                type   = ladspa
                name   = sl7
                plugin = "$PLUGIN"
                label  = sl7_speaker
                control = {
                    "Enable"       = $c_enable     # 0 = volume only, to compare
                    "Trim"         = ${TRIM_DB}.0    # dB applied after the plugin by the DSP's speaker volume
                    "DSP highpass" = $c_hp     # the DSP keeps its 100 Hz high-pass, so Microsoft's two are skipped
                    "Bass limit"   = $c_bass    # dB below full volume down to which the bass lift follows (60 = all)
                    "Treble limit" = $c_treble
                    "Stages"       = $c_stages    # 1 EQ, 2 volume-dependent shelves, 4 compressor, 8 narrow-band limiters, 16 limiter
                    "Taper"        = $c_taper    # the volume slider's curve: gain = position ^ this. 1.75 Windows, 3 PipeWire
                    "Output gain"  = $OUT_GAIN_DB # dB, the inverse of the raw speaker sink's fixed volume ($RAW_VOLUME)
                }
            }
        ]
        inputs  = [ "sl7:In L" "sl7:In R" ]
        outputs = [ "sl7:Out L" "sl7:Out R" ]
        # the sink's volume drives the plugin instead of being applied to the signal by PipeWire
        capture.volumes = [
            { control = "sl7:Volume L" min = 0.0 max = 1.0 scale = linear }
            { control = "sl7:Volume R" min = 0.0 max = 1.0 scale = linear }
        ]
    }
    capture.props = {
        node.name        = "$SINK"
        media.class      = Audio/Sink
        audio.position   = [ FL FR ]
        # above the raw speaker sink (721) and below headphones (1009): plugging headphones in still switches
        priority.session = 800
        device.icon-name = "audio-speakers"
    }
    playback.props = {
        node.name           = "${SINK}_out"
        media.class         = Stream/Output/Audio/Internal
        audio.position      = [ FL FR ]
        target.object       = "$raw"
        node.dont-fallback  = true
        node.linger         = true
        node.passive        = true
        stream.dont-remix   = true
        state.restore-props = false
    }
}
EOF
  mkdir -p "$(dirname "$UNIT")"
  cat > "$UNIT" <<EOF
[Unit]
Description=Surface Laptop 7 speaker processing: the DSP mixer settings the plugin expects

[Service]
Type=oneshot
ExecStart=$(command -v amixer) -q -D hw:$CARD cset "name=$DRC_SWITCH" off
ExecStart=$(command -v amixer) -q -D hw:$CARD cset "name=$DSP_VOLUME" $DSP_VOLUME_STEP,$DSP_VOLUME_STEP

[Install]
WantedBy=default.target
EOF
  cat > "$WPCONF" <<EOF
# Surface Laptop 7: run the speaker processing in front of the built-in speakers and hide the raw
# speaker sink from applications, so nothing plays around it. Written by SL_Intel_Linux/audio/install.sh.
wireplumber.profiles = {
  main = {
    node.software-dsp = required
  }
}

node.software-dsp.rules = [
  {
    matches = [
      { node.name = "$raw" }
    ]
    actions = {
      create-filter = {
        filter-path = "$GRAPH"
        hide-parent = true
      }
    }
  }
]
EOF
}

cmd_install() {
  for t in pw-dump pw-cli pactl amixer python3 gcc; do command -v "$t" >/dev/null || { echo "$t is needed (sudo ./install.sh deps installs what this needs on Fedora)"; exit 1; }; done
  have_card || { echo "no $CARD sound card with '$DRC_SWITCH': this is for the Surface Laptop 7 with Intel on the SOF SoundWire driver"; exit 1; }
  [ -f /usr/share/wireplumber/scripts/node/software-dsp.lua ] || { echo "this WirePlumber has no software-DSP hook (needs 0.5 or later)"; exit 1; }
  local raw; raw=$(raw_sink 2>/dev/null) || raw=
  [ -n "$raw" ] || { echo "cannot find the sound card's PipeWire device; is PipeWire running? (run this in your desktop session, not over ssh or from a text console)"; exit 1; }
  build
  if playing; then echo "something is playing audio. Pause it and run this again: the speaker sink is recreated."; exit 1; fi
  # Everything from here to the start of WirePlumber happens while it is stopped, in this order: the raw
  # sink's saved volume goes down first, and only then is the filter put in place whose output gain makes
  # up for it. The other way round, an interruption in between left a filter with +24 dB in front of a
  # sink at its old volume for the next login.
  # The curve of the slider may change with this run (it was PipeWire's before there was a Taper). The
  # loudness should not: note where the slider is and what curve it is on, to move it afterwards.
  local seeded old_pct old_taper
  old_pct=$(sink_percent)
  old_taper=$(sed -n 's/^ *"Taper" *= *\([0-9][0-9.]*\).*/\1/p' "$GRAPH" 2>/dev/null | head -1) || old_taper=
  if [ -z "$old_taper" ] && [ -f "$GRAPH" ]; then old_taper=3; fi
  stop_wireplumber
  seeded=$(edit_state "$RAW_VOLUME" "$FIRST_VOLUME" "$raw" default)
  write_configs "$raw"
  systemctl --user daemon-reload
  systemctl --user enable sl7-speaker-mixer.service 2>/dev/null || true     # the same two settings again at each login
  mixer_set "$DRC_SWITCH" off
  mixer_set "$DSP_VOLUME" "$DSP_VOLUME_STEP,$DSP_VOLUME_STEP"
  start_wireplumber
  if ! wait_for sink_present; then
    echo "the filter sink did not appear: journalctl --user -u wireplumber -b | grep -i -e filter -e ladspa -e dsp"
    echo "the speakers still work, unprocessed and at a fixed low level; './audio/install.sh remove' goes back to the stock path"; exit 1
  fi
  # A first installation starts at a moderate volume. One that was there before keeps the volume it had.
  local pct new_taper new_pct; pct=$(sink_percent)
  if [ -n "$seeded" ] && { [ -z "$pct" ] || [ "$pct" -gt 60 ]; }; then pactl set-sink-volume "$SINK" "$(python3 -I -c "print(int($FIRST_VOLUME*100))")%" || true; fi
  new_taper=$(sed -n 's/^ *"Taper" *= *\([0-9][0-9.]*\).*/\1/p' "$GRAPH" | head -1)
  if [ -z "$seeded" ] && [ -n "$old_pct" ] && [ -n "$old_taper" ] && [ -n "$new_taper" ] && [ "$old_taper" != "$new_taper" ]; then
    new_pct=$(python3 -I -c "print(max(1, min(100, round(100 * ($old_pct / 100) ** ($old_taper / $new_taper)))))")
    pactl set-sink-volume "$SINK" "${new_pct}%" || true
    echo "the volume slider follows a new curve: it now reads ${new_pct}% for the loudness it had at ${old_pct}%"
  fi
  # The speakers' output has to be the new sink. A default that points at the raw sink (which WirePlumber
  # still sees) would play around the plugin: quiet, unprocessed, and deaf to the volume keys.
  if [ "$(pactl get-default-sink 2>/dev/null || true)" = "$raw" ]; then pactl set-default-sink "$SINK" || true; fi
  # the saved state normally has it already; this covers a machine whose speaker volume was never saved
  wait_for raw_route_volume "$RAW_VOLUME" || echo "NOTE: could not check the raw speaker volume (headphones plugged in?); './audio/install.sh status' verifies it later"
  rm -f "$BY_CHOICE"
  echo "installed. Output device: $TITLE, volume $(sink_percent)%."
  cmd_status
}

cmd_remove() {
  if playing; then echo "something is playing audio. Pause it and run this again."; exit 1; fi
  local pct raw; pct=$(sink_percent); raw=$(raw_sink 2>/dev/null) || raw=
  stop_wireplumber
  # the raw sink becomes the output again: give it a low volume before anything can play through it
  edit_state 0.004096 "" "$raw" undefault >/dev/null
  systemctl --user disable sl7-speaker-mixer.service 2>/dev/null || true
  rm -f "$WPCONF" "$GRAPH" "$PLUGIN" "$UNIT"; systemctl --user daemon-reload; rmdir "$(dirname "$GRAPH")" "$(dirname "$PLUGIN")" 2>/dev/null || true
  if have_card; then mixer_set "$DRC_SWITCH" on || true; mixer_set "$DSP_VOLUME" 45,45 || true; fi
  mkdir -p "$(dirname "$BY_CHOICE")" && : > "$BY_CHOICE"
  start_wireplumber
  echo "removed: stock speaker path, DSP compressor on, speaker volume set to 16%${pct:+ (the processed sink was at $pct%)}"
}

case "${1:-install}" in
  install) cmd_install;;
  status) cmd_status;;
  remove) cmd_remove;;
  set) shift; cmd_set "$@";;
  *) sed -n '2,9p' "$0";;
esac
