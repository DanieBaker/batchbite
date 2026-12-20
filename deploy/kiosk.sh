#!/bin/sh
# Open BatchBite full screen on the Pi touch display.
# Raspberry Pi OS Bookworm (labwc):   echo "/home/pi/batchbite/deploy/kiosk.sh &" >> ~/.config/labwc/autostart
# Older Wayfire images: add  "kiosk = /home/pi/batchbite/deploy/kiosk.sh"  under [autostart] in ~/.config/wayfire.ini
URL="${BATCHBITE_URL:-http://localhost:8080}"

# Wait for the server
for i in $(seq 1 60); do
  curl -s -o /dev/null "$URL/api/meta" && break
  sleep 1
done

BROWSER=$(command -v chromium-browser || command -v chromium)
exec "$BROWSER" --kiosk --noerrdialogs --disable-infobars --no-first-run \
  --disable-pinch --overscroll-history-navigation=0 --check-for-update-interval=31536000 \
  --password-store=basic --disable-features=Translate,TouchpadOverscrollHistoryNavigation \
  "$URL"
