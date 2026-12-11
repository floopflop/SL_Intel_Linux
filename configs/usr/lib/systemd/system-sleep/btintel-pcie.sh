#!/bin/sh
# Surface Laptop 7 / Intel BE201: btintel_pcie fails to enter D2 ("Timeout on
# alive interrupt"), which ABORTS every system suspend with -16 (the machine
# then retries in a loop with the lid closed, draining the battery) and leaves
# hci0 dead until a PCI remove/rescan. Workaround: unload the driver before
# sleep, reload it on resume. Drop the hook once the kernel driver is fixed.
# Only a driver that was loaded is loaded again: one that is blacklisted or was unloaded by hand stays out.
FLAG=/run/sl7-btintel-pcie.unloaded
case "$1" in
    pre)
        rm -f "$FLAG"
        if [ -d /sys/module/btintel_pcie ]; then
            modprobe -r btintel_pcie 2>/dev/null && : > "$FLAG"
        fi
        ;;
    post)
        if [ -e "$FLAG" ]; then
            rm -f "$FLAG"
            modprobe btintel_pcie 2>/dev/null || true
        fi
        ;;
esac
exit 0
