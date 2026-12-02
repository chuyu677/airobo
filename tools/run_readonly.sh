#!/usr/bin/env bash
# Run from an installed checkout; Ctrl-C restores the vendor services.
set -euo pipefail
cd "$(dirname "$0")/.."
svcs=(tonypi.service joystick.service multi_control_client.service)
for s in "${svcs[@]}"; do
  test "$(systemctl show -p FreezerState --value "$s")" = running
done
owners=$(sudo -n fuser /dev/ttyAMA0 2>/dev/null || true)
for pid in $owners; do
  grep -Eq '/(tonypi|joystick|multi_control_client)\.service$' "/proc/$pid/cgroup" || { echo 'Serial port has another owner'; exit 12; }
done
if [[ " $* " == *" --camera-only "* || " $* " == *" --vision-config "* ]]; then
  if sudo -n fuser /dev/video0 >/dev/null 2>&1; then
    echo 'Camera already in use; release its current owner before starting.' >&2
    exit 13
  fi
fi
trap 'sudo -n systemctl thaw "${svcs[@]}"' EXIT
sudo -n systemctl freeze "${svcs[@]}"
python3 -m motion.onboard_daemon --host 127.0.0.1 "$@" --read-only
