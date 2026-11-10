# A/B test for the amplifier hiss: hold GPIO71 in the pre-fix state (input, no
# pull, i.e. SHDN floating) and then in the post-fix state (driven low), and let
# the operator listen to the same silent system in both.
#
# Why a probe instead of a level assertion: measured on board, `Pin.value()` on
# an OUTPUT pad returns 0 for both levels, so readback proves nothing. The only
# observable is the speaker.
#
# Run it while listening next to the board:
#   python tools/_run_remote.py --reset COM23 tools/probes/_probe_pa_hiss.py
#
# Each phase prints its name and length; the phases alternate FLOAT / OFF twice
# so a single coincidence cannot be mistaken for a result. FLOAT reproduces the
# pre-fix condition (the enable pad left at its reset state), OFF is what the
# fixed code holds whenever nothing is playing.
#
# If the hiss appears in FLOAT and disappears in OFF, the mechanism is confirmed.
# If both phases sound identical, the hypothesis is wrong: look at the AO channel
# still driving the codec, the codec's own noise floor, or supply ripple. Do not
# add more Pin code in that case.
import sys
import time

sys.path.insert(0, "/sdcard/factory/gui")
for _m in list(sys.modules):
    if _m.startswith("audio."):
        del sys.modules[_m]

import gc

from machine import FPIOA, Pin

from audio import device

FLOAT_SECONDS = 30
OFF_SECONDS = 30
PA_PIN = device.PA_CTRL_PIN


def mux():
    """Put GPIO71 in GPIO mode; a muxed pad is a precondition for both states."""
    fp = FPIOA()
    fp.set_function(PA_PIN, getattr(FPIOA, "GPIO{}".format(PA_PIN),
                                    FPIOA.GPIO0 + PA_PIN))


def phase(label, seconds, hint):
    print("")
    print("=== {} : {} s ===".format(label, seconds))
    print("    {}".format(hint))
    t0 = time.ticks_ms()
    next_tick = 5
    while True:
        el = time.ticks_diff(time.ticks_ms(), t0) / 1000.0
        if el >= seconds:
            break
        if el >= next_tick:
            print("    {} s".format(next_tick))
            next_tick += 5
        time.sleep_ms(200)


def float_pad():
    """Pre-fix state: an input pad with no pull, so SHDN is left floating."""
    global _keep
    mux()
    _keep = None
    gc.collect()
    gc.collect()
    _keep = Pin(PA_PIN, Pin.IN, pull=Pin.PULL_NONE)


_keep = None

try:
    mux()
    # Warm up through the product path once, so the AO/codec state is the same in
    # every phase. Enabling with no stream opened is the interesting case: idle.
    device.amp_off()
    print("start: amp at the fixed idle state (enable driven low)")

    float_pad()
    phase("PHASE 1 FLOAT (pre-fix)", FLOAT_SECONDS,
          "listen for a faint hiss; this is what the enable pin floating looked like")

    device.amp_off()
    phase("PHASE 2 OFF (post-fix)", OFF_SECONDS,
          "listen again; the hiss should be gone")

    float_pad()
    phase("PHASE 3 FLOAT (repeat)", FLOAT_SECONDS,
          "second attempt, nothing else changed")

    device.amp_off()
    phase("PHASE 4 OFF (repeat)", OFF_SECONDS,
          "second attempt, nothing else changed")

    print("")
    print("DONE: compare the FLOAT phases against the OFF phases.")
finally:
    device.amp_off()
