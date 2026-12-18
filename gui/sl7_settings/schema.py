"""Every setting the application shows: one table, read by the window and by the tests.

A Setting names one value of one backend (touchpad, speakers, camera) and says how it is shown. Nothing here
knows where a value is stored; that is the backend's business (touchpad.py, speakers.py, camera.py).
The numbers behind the ranges and defaults are explained in the README ("Tuning knobs"), in
configs/etc/iptsd.d/99-surface-laptop-7-touchpad.conf and in docs/engineering-log.md.
"""
from dataclasses import dataclass, field

NUMBER, SWITCH, CHOICE, FLAGS, INFO = "number", "switch", "choice", "flags", "info"


@dataclass(frozen=True)
class Setting:
    key: str                       # the backend's name for it: an iptsd key, a plugin control, Section.key of the tuning
    title: str
    subtitle: str = ""
    kind: str = NUMBER
    section: str = ""              # touchpad: the section of the iptsd configuration
    lo: float = 0.0
    hi: float = 1.0
    step: float = 1.0
    digits: int = 0                # decimals shown and written
    unit: str = ""
    default: object = None         # what holds when no file says anything (the program's own default)
    slider: bool = False           # a slider instead of a number field
    marks: tuple = ()              # slider: (value, label)
    choices: tuple = ()            # choice: (value, label); flags: (bit, label, subtitle)


@dataclass(frozen=True)
class Group:
    title: str
    settings: tuple
    description: str = ""
    expander: str = ""             # non-empty: the settings sit in one expander row with this subtitle, which
                                   # joins the card of the group before it
    card: str = ""                 # an expander group that starts a card of its own, with this title


@dataclass(frozen=True)
class Page:
    name: str                      # also the backend
    title: str
    icon: str
    groups: tuple
    constraints: tuple = field(default_factory=tuple)   # (lower key, upper key): lower <= upper is kept


def S(key, title, subtitle="", **kw):
    return Setting(key=key, title=title, subtitle=subtitle, **kw)


T, C = "Touchpad", "Contacts"

TOUCHPAD = Page(
    name="touchpad", title="Touchpad", icon="input-touchpad-symbolic",
    constraints=(("DeactivationThreshold", "ActivationThreshold"),),
    groups=(
        Group("Click", description="Changes apply as you make them: within a second while a finger is on the pad, "
                                   "otherwise at the next touch. Press the pad to feel a change.",
              settings=(
            S("ClickForce", "Click weight", "How hard one finger has to press", section=T, lo=80, hi=210, step=5, unit="g",
              default=150, slider=True, marks=((110, "Light"), (150, "Medium"), (190, "Firm"))),
            S("ClickAdaptive", "Adaptive click", "As on Windows: firmer with two and three fingers, a held click is easy "
              "to keep while dragging, and fast-moving fingers do not click", kind=SWITCH, section=T, default=True),
            S("HapticIntensity", "Feedback strength", "How strong the tick of a click is", section=T, lo=0, hi=100, step=5,
              default=50, slider=True, marks=((0, "Off"), (50, "Normal"), (100, "Max"))),
        )),
        Group("Scrolling and gestures", settings=(
            S("TwoFingerMotionScale", "Scroll speed", "The share of the fingers' travel that a two-finger scroll or pinch "
              "reports", section=T, lo=0.2, hi=1.0, step=0.05, digits=2, default=1.0, slider=True,
              marks=((0.2, "Slow"), (1.0, "Fast"))),
            S("MultiFingerMotionScale", "Swipe speed", "The same for swipes with three and more fingers", section=T,
              lo=0.2, hi=1.0, step=0.05, digits=2, default=1.0, slider=True, marks=((0.2, "Slow"), (1.0, "Fast"))),
            S("CoastMinSpeed", "Flick threshold", "Only a two-finger lift faster than this keeps its momentum. Lower it if "
              "scroll flicks stop dead, raise it if scrolling drifts on after you stop", section=T, lo=0, hi=300, step=5,
              unit="mm/s", default=0),
        )),
        Group("Gesture start", expander="How soon a slow scroll or swipe begins", settings=(
            S("TwoFingerStartTravel", "Scroll: start travel", "How far a finger is reported to move before the scroll "
              "speed applies", section=T, lo=0, hi=6, step=0.5, digits=1, unit="mm", default=2.0),
            S("TwoFingerStartScale", "Scroll: start scale", "The scale until then. 1 is the real motion", section=T,
              lo=0.25, hi=4, step=0.05, digits=2, default=1.0),
            S("MultiFingerStartTravel", "Swipe: start travel", "The same for three and more fingers", section=T, lo=0,
              hi=8, step=0.5, digits=1, unit="mm", default=2.5),
            S("MultiFingerStartScale", "Swipe: start scale", "Above 1 a slow swipe starts sooner. Lower it towards 1 if "
              "resting fingers start swipes", section=T, lo=0.25, hi=4, step=0.05, digits=2, default=1.0),
        )),
        Group("Pointer", settings=(
            S("FilterMinCutoff", "Steadiness at rest", "Lower is steadier at rest and slower to start. 0 turns the "
              "filter off", section=T, lo=0, hi=10, step=0.1, digits=1, unit="Hz", default=0),
            S("FilterBeta", "Fast-motion response", "Higher follows fast motion more closely and lets more noise into "
              "slow motion", section=T, lo=0, hi=2, step=0.05, digits=2, default=0),
            S("HysteresisMm", "Dead zone", "Travel before the pointer starts or reverses. A change applies when you lift "
              "your fingers, and the touchpad reconnects for a moment", section=T, lo=0, hi=0.5, step=0.01, digits=2,
              unit="mm", default=0.25),
        )),
        Group("Pointer details", expander="Landing and lifting", settings=(
            S("FilterDerivativeCutoff", "Speed estimate cutoff", "Smoothing of the speed that the filter above works with",
              section=T, lo=1, hi=20, step=0.5, digits=1, unit="Hz", default=5),
            S("SettleMs", "Landing: settle time", "After touch-down, slow motion is ignored for this long", section=T,
              lo=0, hi=400, step=10, unit="ms", default=0),
            S("SettleSpeed", "Landing: settle speed", "Motion slower than this counts as the fingertip settling", section=T,
              lo=0, hi=30, step=1, unit="mm/s", default=0),
            S("BreakDrop", "Lifting: signal drop", "A slow finger whose signal has dropped by this share is leaving and "
              "does not move the pointer", section=T, lo=0, hi=0.5, step=0.01, digits=2, default=0),
            S("BreakSpeed", "Lifting: speed limit", "Only fingers slower than this are held back while leaving", section=T,
              lo=0, hi=100, step=5, unit="mm/s", default=0),
            S("LiftGraceMs", "Lift delay", "How long a contact that disappeared is held before it is reported lifted. "
              "It bridges frames in which a finger blinks", section=T, lo=0, hi=100, step=2, unit="ms", default=0),
        )),
        Group("Palms and thumbs", expander="What counts as a palm", card="Detection", settings=(
            S("ClickPalmSize", "Palm size for clicks", "A contact longer than this cannot click", section=T, lo=1.5,
              hi=4.0, step=0.1, digits=1, unit="cm", default=2.5),
            S("ClickPalmEdgeSize", "Palm size at the sides", "Near the left and right edge a shorter contact already "
              "counts as a palm", section=T, lo=1.0, hi=3.0, step=0.1, digits=1, unit="cm", default=1.7),
            S("ClickPalmEdge", "Width of the sides", "How far from the left and right edge that holds", section=T, lo=0,
              hi=3.0, step=0.1, digits=1, unit="cm", default=1.0),
            S("MotionScaleMaxSize", "Largest gesture finger", "A longer touch, such as a resting thumb, does not count "
              "as a finger for the scroll and swipe speeds. 0 turns this off", section=T, lo=0, hi=3.0, step=0.02,
              digits=2, unit="cm", default=0),
        )),
        Group("Contact detection", expander="How touches are found in the sensor image. A change applies when "
              "nothing touches the pad", settings=(
            # the ranges stop where the pad would stop being usable for putting the value back
            S("ActivationThreshold", "Activation threshold", "Signal at which a touch begins. Lower finds lighter touches "
              "and more noise", section=C, lo=12, hi=48, step=1, default=40),
            S("DeactivationThreshold", "Deactivation threshold", "Signal at which a touch ends. Not above the activation "
              "threshold", section=C, lo=8, hi=48, step=1, default=36),
            S("PeakSuppressionRadius", "Finger separation radius", "Cells around each peak that are darkened so that "
              "close fingers stay apart. 0 turns it off", section=C, lo=0, hi=5, step=1, default=0),
            S("PeakSuppressionFactor", "Finger separation factor", "Those cells are multiplied by this. 1 changes "
              "nothing, lower keeps close fingers apart more firmly", section=C, lo=0.1, hi=1, step=0.05, digits=2,
              default=0),
            S("PositionThresholdMin", "Smallest reported move", "Moves below this are discarded before the filter. "
              "0 leaves it to the filter", section=C, lo=0, hi=0.2, step=0.01, digits=2, unit="cm", default=0.04),
            S("OrientationThresholdMax", "Largest angle change", "A contact whose fitted angle jumps further is skipped "
              "for a frame. 180 never skips", section=C, lo=1, hi=180, step=1, unit="°", default=15),
            S("RepositionCeiling", "Farthest step between frames", "A touch that is farther than this from where it was "
              "a frame before counts as a new touch. In pad widths and heights: 0.15 is 18 mm to the side, 12 mm up or "
              "down. 0: no limit", section=C, lo=0, hi=0.5, step=0.01, digits=2, default=0.15),
        )),
    ),
)

SPEAKERS = Page(
    name="speakers", title="Speakers", icon="audio-speakers-symbolic",
    groups=(
        Group("Sound", description="Changes apply to what is playing now and are kept for the next login.", settings=(
            S("Enable", "Speaker tuning", "Microsoft's tuning for these speakers. Off plays the sound with only the "
              "volume applied, to compare", kind=SWITCH, default=True),
            S("Bass limit", "Bass lift at low volume", "How far below full volume the bass lift keeps growing. "
              "60 is all of Microsoft's lift, 0 none", lo=0, hi=60, step=1, unit="dB", default=60, slider=True,
              marks=((0, "None"), (60, "Full"))),
            S("Treble limit", "Treble lift at low volume", "The same for the treble. Raise it for a brighter sound at "
              "low volume", lo=0, hi=60, step=1, unit="dB", default=15, slider=True, marks=((0, "None"), (60, "Full"))),
        )),
        Group("Volume slider", settings=(
            S("Taper", "Volume curve", "The gain is the slider's position to this power. 1.75 is the curve of Windows, "
              "for which the tuning was made. 3 is PipeWire's own, with which the lower half is very quiet. "
              "The slider is moved along so that the loudness stays where it is", lo=1.0, hi=3.0, step=0.05, digits=2,
              default=1.75, slider=True, marks=((1.75, "Windows"), (3.0, "PipeWire"))),
        )),
        Group("Stages", settings=(
            S("Stages", "Processing stages", "Switch single stages off to hear what each does", kind=FLAGS, default=31,
              choices=((1, "Equaliser", "The fixed correction of each speaker"),
                       (2, "Volume-dependent shelves", "Bass and treble lift that grows as the volume goes down"),
                       (4, "Compressor", "Evens out the level in several bands"),
                       (8, "Narrow-band limiters", "Hold the speakers' resonances down"),
                       (16, "Limiter", "Keeps peaks below the ceiling. The ceiling itself holds either way"))),
        )),
        Group("Set by the installer", description="These have to match the sound card's set-up. "
              "./audio/install.sh sets them.", settings=(
            S("Trim", "DSP volume after the plugin", kind=INFO, unit="dB", digits=1),
            S("DSP highpass", "Sound card's own high-pass", kind=INFO, choices=((0, "off"), (1, "in use"))),
            S("Output gain", "Output gain", kind=INFO, unit="dB", digits=2),
        )),
    ),
)

CAMERA = Page(
    name="camera", title="Camera", icon="camera-web-symbolic",
    constraints=(("Denoise.temporalMotionLow", "Denoise.temporalMotionHigh"),),
    groups=(
        Group("Exposure", description="Changes are saved at once. The camera uses them once its service has started "
              "again, which this page offers to do when something has changed.", settings=(
            S("Agc.exposureValue", "Brightness", "The exposure target in stops", lo=-2.0, hi=2.0, step=0.1, digits=1,
              unit="EV", default=0.0, slider=True, marks=((-2.0, "Darker"), (0.0, "0"), (2.0, "Brighter"))),
            S("Agc.flickerPeriod", "Mains frequency", "Keeps the exposure in step with the room lighting so that it "
              "does not band", kind=CHOICE, default=0, choices=((8333, "60 Hz"), (10000, "50 Hz"), (0, "Off"))),
            S("Agc.longExposureGain", "Slow frames above gain", "In low light the frame rate only drops once the gain "
              "has reached this value. Lower gives less noise and more motion blur", lo=1, hi=16, step=0.5, digits=1,
              default=4.0),
            S("Agc.hysteresis", "Exposure steadiness", "How far the brightness may drift before the exposure is "
              "adjusted. Lower follows the light more closely", lo=0.02, hi=0.5, step=0.01, digits=2, default=0.2),
        )),
        Group("Noise reduction over time", settings=(
            S("Denoise.temporalStrength", "Strength, brightness", "How much of the previous frame is kept where nothing "
              "moved. Lower it if motion looks smeared, 0 turns it off", lo=0, hi=0.95, step=0.05, digits=2, default=0.0,
              slider=True, marks=((0, "Off"), (0.95, "Most"))),
            S("Denoise.temporalChromaStrength", "Strength, colour", "The same for the colour noise", lo=0, hi=0.95,
              step=0.05, digits=2, default=0.0, slider=True, marks=((0, "Off"), (0.95, "Most"))),
            S("Denoise.temporalMotionLow", "Motion threshold, low", "Change below this, in units of the noise, counts "
              "as standing still", lo=0, hi=10, step=0.1, digits=1, default=1.5),
            S("Denoise.temporalMotionHigh", "Motion threshold, high", "Change above this counts as motion and is not "
              "filtered", lo=0, hi=20, step=0.1, digits=1, default=3.5),
        )),
    ),
)

PAGES = (TOUCHPAD, SPEAKERS, CAMERA)


def settings_of(page):
    return [s for g in page.groups for s in g.settings]


def by_key(page):
    return {s.key: s for s in settings_of(page)}


def fmt(setting, value):
    """The text a value is written with: whole numbers without a point, the others with the setting's decimals."""
    if setting.kind == SWITCH:
        return "true" if value else "false"
    value = float(value)
    if setting.digits == 0 or value == int(value):
        return str(int(round(value)))
    return f"{value:.{setting.digits}f}".rstrip("0").rstrip(".")


def snap(setting, value):
    """A value put on the setting's grid and into its range."""
    if setting.kind == SWITCH:
        return bool(value)
    value = min(max(float(value), setting.lo), setting.hi) if setting.kind == NUMBER else float(value)
    return round(value, max(setting.digits, 0) + 2)
