# Screenshots

1 to 6 PNG, WebP or JPEG files, shown on the card in filename order
(`01-main.png`, `02-settings.png`, ...). Each 800-3840 px wide, at most 2400
tall and at most 1 MiB; 1440x900 is the size `shots` captures at and what the card is drawn for.

Capture them from a copy running against this cluster, never from the
publisher's own site: `python3 -m backend.serving.apps shots <id> --url
http://127.0.0.1:<port>/ --paths /,/settings`. Caption them in `app.yaml`
under `screenshots:`. This README is not shown; delete it if you like.
