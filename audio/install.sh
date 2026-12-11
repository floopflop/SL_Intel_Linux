#!/bin/bash
# Speaker processing for the built-in speakers: Microsoft's own tuning, run by PipeWire.
# Run as your own user (PipeWire, WirePlumber and their settings are per user). No root needed.
#   ./audio/install.sh            fetch the tuning, build, test, install, switch the speakers over
#   ./audio/install.sh status     what is active
#   ./audio/install.sh remove     back to the stock speaker path
#   ./audio/install.sh set NAME VALUE   change a control of the running filter until the next restart, e.g.
#                                 set Enable 0 (volume only, to compare), set "Bass limit" 60 (Microsoft's full lift)
#
# What it sets up (docs/engineering-log.md, 2026-12-10, has the reasoning):
#   - sl7_speaker.so, a LADSPA plugin built here from Microsoft's SurfaceAPO_<model>.json (downloaded from
#     Microsoft, kept in ~/.cache/sl7-driverpack, never part of this repository)
#   - a PipeWire sink "Surface Laptop Speakers" that runs the plugin and feeds the real speaker sink;
#     WirePlumber creates it whenever the speaker sink exists and hides the raw sink from applications
#   - two mixer settings on the sound card: the DSP's generic speaker compressor off (the plugin has
#     Microsoft's), and the DSP speaker volume 4 dB down so the peak level stays at what the stock path gave.
#     A user unit sets both again at every login, because ALSA re-initialises the card to its defaults
#     (compressor on) whenever a kernel or firmware update changes the card's controls.
set -euo pipefail
D=$(cd "$(dirname "$0")" && pwd)
[ "$(id -u)" != 0 ] || { echo "run this as your own user, without sudo: PipeWire and its settings are per user"; exit 1; }

CACHE=${XDG_CACHE_HOME:-$HOME/.cache}/sl7-driverpack
BUILD=$CACHE/build
CONF=${XDG_CONFIG_HOME:-$HOME/.config}
STATE=${XDG_STATE_HOME:-$HOME/.local/state}/wireplumber
PLUGIN=$HOME/.local/lib/sl7-audio/sl7_speaker.so
GRAPH=$CONF/sl7-audio/speaker-graph.conf
WPCONF=$CONF/wireplumber/wireplumber.conf.d/60-sl7-speaker.conf
UNIT=$CONF/systemd/user/sl7-speaker-mixer.service
CARD=sofsoundwire
SINK=sl7_speaker
TITLE="Surface Laptop Speakers"
DRC_SWITCH='Post Mixer Speaker Playback DRC switch'
DSP_VOLUME='Post Mixer Speaker Playback Volume'
# The stock path (100 Hz high-pass, compressor at -30 dB, 10:1, +13.7 dB make-up) puts at most about
# -4.1 dBFS on the amplifier. The plugin's limiter stops at -0.5 dBFS, so 4 dB of DSP attenuation keeps
# the peak where it was. The amplifier runs without its Windows protection firmware; do not raise this
# without measuring. One step of the control is 2 dB, 45 is 0 dB.
DSP_VOLUME_STEP=43
TRIM_DB=$(( (DSP_VOLUME_STEP - 45) * 2 ))
# The raw speaker sink behind the filter stays at this low volume (WirePlumber's own default for a new
# device, so losing the saved state changes nothing) and the plugin's "Output gain" undoes it exactly.
# The point: if the filter is ever missing, what reaches the speakers directly is quiet, not full level.
RAW_VOLUME=0.064
OUT_GAIN_DB=$(python3 -I -c "import math; print(round(-20 * math.log10($RAW_VOLUME), 4))")
FIRST_VOLUME=0.35      # of the new sink on first install (cubic scale, as the desktop shows it)
# How far down the volume tables the lift follows, in dB below full volume (60 = all of Microsoft's).
# Bass: all of it. Measured 2026-12-10 with a microphone: 100 to 320 Hz at the highest level this setup
# can send (-6 dBFS at the amplifier) gave 2 to 7 % distortion, no buzz and no compression.
# Treble: 15, which measured level with the midrange at the listening position; Microsoft's full shelf
# adds another 2 to 3.5 dB above 8 kHz. That one is taste: ./audio/install.sh set "Treble limit" 60
BASS_LIMIT=60
TREBLE_LIMIT=15

mixer_get() { amixer -D "hw:$CARD" cget name="$1" 2>/dev/null | sed -n 's/^ *: values=//p'; }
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
edit_state() {
  python3 -I - "$STATE" "$1" "$2" "$TITLE" <<'EOF'
import os, re, sys
state, raw, ours, title = sys.argv[1:5]
def rw(name, fn):
    path = os.path.join(state, name)
    lines = open(path, encoding="utf-8").read().splitlines() if os.path.exists(path) else ["[%s]" % name]
    out = fn(lines)
    os.makedirs(state, exist_ok=True)
    open(path, "w", encoding="utf-8").write("\n".join(out) + "\n")
if raw:
    def routes(lines):
        pat = re.compile(r'^(alsa_card\..*:output:.*Speaker=.*"channelVolumes":)\[[^\]]*\](.*)$')
        return [pat.sub(lambda m: "%s[%s, %s]%s" % (m.group(1), raw, raw, m.group(2)), l) for l in lines]
    rw("default-routes", routes)
if ours:
    key = "Audio/Sink:media.name:" + title.replace(" ", "\\s")
    def props(lines):
        if any(l.startswith(key + "=") for l in lines):
            return lines
        v = float(ours) ** 3
        return lines + ['%s={"volume":1.000000, "mute":false, "channelVolumes":[%.6f, %.6f], "channelMap":["FL", "FR"]}' % (key, v, v)]
    rw("stream-properties", props)
EOF
}

sink_present() { pactl list sinks short 2>/dev/null | awk '{print $2}' | grep -qx "$SINK"; }
sink_percent() { pactl get-sink-volume "$SINK" 2>/dev/null | grep -oE '[0-9]+%' | head -1 | tr -d %; }
wait_for() { local i; for i in $(seq 1 40); do "$@" && return 0; sleep 0.25; done; return 1; }
playing() { [ -n "$(pactl list sink-inputs short 2>/dev/null)" ]; }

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
  else
    echo "audio: stock speaker path (DSP compressor $drc, DSP volume $vol); optional: ./audio/install.sh"
  fi
}

cmd_set() {
  [ $# = 2 ] || { echo "usage: $0 set NAME VALUE   (Enable, Trim, \"DSP highpass\", \"Bass limit\", \"Treble limit\", Stages)"; exit 1; }
  local id; id=$(pw-dump | python3 -I -c '
import json, sys
for o in json.load(sys.stdin):
    if ((o.get("info") or {}).get("props") or {}).get("node.name") == sys.argv[1]: print(o["id"])' "$SINK")
  [ -n "$id" ] || { echo "the $SINK sink is not running"; exit 1; }
  pw-cli set-param "$id" Props "{ params = [ \"sl7:$1\" $2 ] }" >/dev/null 2>&1 && echo "sl7:$1 = $2 (until WirePlumber restarts; edit $GRAPH to keep it)"
}

build() {
  command -v gcc >/dev/null || { echo "gcc is needed (sudo ./install.sh deps)"; exit 1; }
  local json; json=$("$D/fetch-tuning.py")
  mkdir -p "$BUILD"
  "$D/gen-tuning.py" "$json" "$BUILD/tuning.h"
  gcc -std=gnu11 -O2 -Wall -Wextra -fPIC -shared -fvisibility=hidden -I"$BUILD" -I"$D" -o "$BUILD/sl7_speaker.so" "$D/sl7_speaker.c" -lm
  gcc -std=gnu11 -O2 -Wall -Wextra -I"$BUILD" -I"$D" -o "$BUILD/harness" "$D/tests/harness.c" -lm
  echo "testing the plugin against the tuning (offline, about half a minute)..."
  if ! "$D/tests/check.py" "$json" "$BUILD/harness" > "$BUILD/check.log" 2>&1; then
    grep -E 'FAIL|FAILED' "$BUILD/check.log" || tail -5 "$BUILD/check.log"
    echo "the plugin does not reproduce the tuning; not installing (full report: $BUILD/check.log)"; exit 1
  fi
  echo "  $(grep -c '^  ok' "$BUILD/check.log") checks passed"
}

write_configs() {
  local raw=$1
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
                    "Enable"       = 1.0     # 0 = volume only, to compare
                    "Trim"         = ${TRIM_DB}.0    # dB applied after the plugin by the DSP's speaker volume
                    "DSP highpass" = 1.0     # the DSP keeps its 100 Hz high-pass, so Microsoft's two are skipped
                    "Bass limit"   = ${BASS_LIMIT}.0    # dB below full volume down to which the bass lift follows (60 = all)
                    "Treble limit" = ${TREBLE_LIMIT}.0
                    "Stages"       = 31.0    # 1 EQ, 2 volume-dependent shelves, 4 compressor, 8 narrow-band limiters, 16 limiter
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
  have_card || { echo "no $CARD sound card with '$DRC_SWITCH': this is for the Surface Laptop 7 with Intel on the SOF SoundWire driver"; exit 1; }
  for t in pw-dump pw-cli pactl amixer python3; do command -v "$t" >/dev/null || { echo "$t is needed"; exit 1; }; done
  [ -f /usr/share/wireplumber/scripts/node/software-dsp.lua ] || { echo "this WirePlumber has no software-DSP hook (needs 0.5 or later)"; exit 1; }
  local raw; raw=$(raw_sink); [ -n "$raw" ] || { echo "cannot find the sound card's PipeWire device; is PipeWire running?"; exit 1; }
  build
  if playing; then echo "something is playing audio. Pause it and run this again: the speaker sink is recreated."; exit 1; fi
  write_configs "$raw"
  systemctl --user daemon-reload
  systemctl --user enable sl7-speaker-mixer.service 2>/dev/null      # the same two settings again at each login
  mixer_set "$DRC_SWITCH" off
  mixer_set "$DSP_VOLUME" "$DSP_VOLUME_STEP,$DSP_VOLUME_STEP"
  # WirePlumber's saved volumes are edited while it is stopped: the raw sink gets its fixed low volume and
  # the new sink a moderate one, before either exists.
  systemctl --user stop wireplumber
  edit_state "$RAW_VOLUME" "$FIRST_VOLUME"
  systemctl --user start wireplumber
  if ! wait_for sink_present; then
    echo "the filter sink did not appear: journalctl --user -u wireplumber -b | grep -i -e filter -e ladspa -e dsp"
    echo "the speakers still work, unprocessed and at a fixed low level; './audio/install.sh remove' goes back to the stock path"; exit 1
  fi
  local pct; pct=$(sink_percent)
  if [ -z "$pct" ] || [ "$pct" -gt 60 ]; then pactl set-sink-volume "$SINK" "$(python3 -I -c "print(int($FIRST_VOLUME*100))")%"; fi
  # the saved state normally has it already; this covers a machine whose speaker volume was never saved
  wait_for raw_route_volume "$RAW_VOLUME" || echo "NOTE: could not check the raw speaker volume (headphones plugged in?); './audio/install.sh status' verifies it later"
  echo "installed. Output device: $TITLE, volume $(sink_percent)%."
  cmd_status
}

cmd_remove() {
  if playing; then echo "something is playing audio. Pause it and run this again."; exit 1; fi
  local pct; pct=$(sink_percent || true)
  systemctl --user stop wireplumber
  # the raw sink becomes the output again: give it a low volume before anything can play through it
  edit_state 0.004096 ""
  systemctl --user disable sl7-speaker-mixer.service 2>/dev/null || true
  rm -f "$WPCONF" "$GRAPH" "$PLUGIN" "$UNIT"; systemctl --user daemon-reload; rmdir "$(dirname "$GRAPH")" "$(dirname "$PLUGIN")" 2>/dev/null || true
  if have_card; then mixer_set "$DRC_SWITCH" on; mixer_set "$DSP_VOLUME" 45,45; fi
  systemctl --user start wireplumber
  echo "removed: stock speaker path, DSP compressor on, speaker volume set to 16%${pct:+ (the processed sink was at $pct%)}"
}

case "${1:-install}" in
  install) cmd_install;;
  status) cmd_status;;
  remove) cmd_remove;;
  set) shift; cmd_set "$@";;
  *) sed -n '2,9p' "$0";;
esac
