#!/bin/sh
# Started by pixcut-studio-kiosk.service inside cage (installed as
# /usr/lib/pixcut-studio/kiosk-browser.sh). Waits for the server, then opens it full screen.
URL="${PIXCUT_STUDIO_URL:-http://127.0.0.1:8000/}"

# wait up to 60 s for the server; open anyway afterwards (the page retries)
i=0
while [ "$i" -lt 60 ] && ! curl -fs -o /dev/null "${URL}api/info"; do
  sleep 1
  i=$((i + 1))
done

BROWSER=$(command -v chromium || command -v chromium-browser)
# A fresh profile each start: no restore bubbles, no leftover state.
PROFILE=$(mktemp -d /tmp/pixcut-studio-kiosk.XXXXXX)
exec "$BROWSER" \
  --kiosk --app="$URL" \
  --user-data-dir="$PROFILE" \
  --ozone-platform=wayland \
  --noerrdialogs --disable-infobars --no-first-run --no-default-browser-check \
  --disable-session-crashed-bubble --disable-features=TranslateUI \
  --overscroll-history-navigation=0 --disable-pinch \
  --password-store=basic
