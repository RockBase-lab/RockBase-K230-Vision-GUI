# Verify the amplifier enable (GPIO71) is owned by one resident Pin and that the
# boot path mutes the amplifier.
#
# Reuses the module the running GUI already imported instead of re-importing it.
# That matters: a second import creates a second Pin object on the same pad, and
# when either one is collected the native layer releases the pad underneath both,
# which prints "set pin(71) failed" on the next write. That line is an artifact of
# two Pins on one pad, not a product failure, so the probe has to reproduce the
# product's single-Pin state to tell the two apart.
#
# Limits, measured on board:
#   - Reading back an OUTPUT pad is useless here: after `Pin(71, Pin.OUT)` and
#     `value(1)`, `value()` returns 0 for both levels. No level assertions below;
#     only the audible result proves the drive.
#   - `FPIOA` has no `get_function` on this build, so the mux cannot be read back.
#
# Run against a live session: soft reset to boot the GUI, then Ctrl-C it, then run
# this without --reset so the GUI's own module (and Pin) is the one under test.
import gc
import sys

sys.path.insert(0, "/sdcard/factory/gui")

_reused = "audio.device" in sys.modules
if not _reused:
    for _m in list(sys.modules):
        if _m.startswith("audio."):
            del sys.modules[_m]

from audio import device

fail = 0


def check(name, got, want):
    global fail
    ok = got == want
    if not ok:
        fail += 1
    print("{} {} got={!r} want={!r}".format("PASS" if ok else "FAIL", name, got, want))


print("module source: {}".format("live GUI session" if _reused else "fresh import"))

# Boot path: one call, no exception, and it leaves a resident Pin behind.
device.amp_off()
pin = device._pa_pin
check("amp_off leaves a resident pin", pin is not None, True)

gc.collect()
gc.collect()
check("pin survives gc", device._pa_claim() is pin, True)

# Playback path: enable/disable must not raise and must not drop the object.
pin = device._pa_enable()
check("enable returns the resident pin", pin is device._pa_pin, True)
device._pa_disable(pin)
check("disable keeps the pin resident", device._pa_pin is pin, True)

gc.collect()
gc.collect()
check("still resident after playback", device._pa_claim() is pin, True)

print("RESULT {}".format("OK" if fail == 0 else "FAILED {}".format(fail)))
