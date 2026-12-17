# Home Digest

Daily Polish Discord briefing for the homeserver.

It reads Home Assistant history, computes the numbers locally, draws one chart,
and asks DeepSeek V4.1 Flash through OpenCode Go for two sentences in Polish.
If OpenCode Go is unavailable, it asks a local Ollama model instead. If that
also fails, the factual fallback is posted.

## Data

- `sensor.solaredge_i1_ac_energy` — lifetime counter; daily production is the
  difference between the last reading of consecutive local days.
- `sensor.solaredge_i1_ac_power` — yesterday's power curve and peak.
- `sensor.srednia_temperatura_domu`, `sensor.srednia_wilgotnosc_domu` — ranges.
- `sensor.backup_ostatnia_udana_automatyczna_kopia_zapasowa` — last successful
  automatic Home Assistant backup and its age.
- `weather.forecast_dom` — current condition, today’s high/low, wind, humidity
  and a frost warning.
- Frigate `yard` zones on `podworko` and `ogrod2` — person events inside the
  property. Street (`ulica`) and indoor (`ogrod`) cameras are excluded.
- Google Maps device trackers — time each household member spent away from home.
- Jellyfin — movies and episodes added in the last seven days.
- `calendar.smieci` — next two trash collections.
- `plant.*` — plants in the `problem` state.

Only aggregate values are sent to the model. No GPS, presence data, camera
images, or raw logs.

## Layout

The Discord post uses full-width topic blocks, each with bullet lists:

- **Dziś** — forecast/frost, next trash collections, plant or backup warnings
- **Fotowoltaika · wczoraj** — production, seven-day median, peak
- **Komfort · wczoraj** — temperature and humidity
- **Kamery · wczoraj** — person events in the property zones
- **Poza domem · wczoraj** — time away per person
- **Nowe w Jellyfin · 7 dni** — new movies and episodes

The model recap is the embed description above the blocks. The chart is a
compact seven-day solar bar chart. Yesterday is orange, days above the median
are green, days below are blue, and the median is dashed. A healthy backup time
is kept in the footer; an overdue backup moves into **Dziś**.

## Commands

Preview for a specific date without posting:

```sh
docker exec home-digest python digest.py --date 2026-11-26 --dry-run
```

Post a preview to the configured webhook:

```sh
docker exec home-digest python digest.py --date 2026-11-26 --preview
```

Force the factual recap without the model:

```sh
docker exec home-digest python digest.py --date 2026-11-26 --preview --no-ai
```

Test the local Ollama fallback without posting:

```sh
docker exec -e OPENCODE_GO_URL=http://127.0.0.1:9 \
  home-digest python digest.py --date 2026-11-26 --dry-run
```

The loop runs daily at `DIGEST_TIME` (default `07:30`, `Europe/Warsaw`).
State is kept in `/data/state.json`, so a rerun does not double-post.

## Configuration

Secrets live in `home-digest/.env` (mode 600), not in the compose file:

- `OPENCODE_GO_API_KEY`
- `DIGEST_DISCORD_WEBHOOK_URL`
- `HA_TOKEN`
- `OLLAMA_URL` (default `http://192.168.50.16:11434`)
- `OLLAMA_MODEL` (default `gemma3:12b-it-qat`)
- `OLLAMA_TIMEOUT` (default `240` seconds)
- `FRIGATE_URL` (default `http://frigate:5000`)
- `JELLYFIN_URL` and `JELLYFIN_API_KEY`
- `DIGEST_PEOPLE` — comma-separated `Name=device_tracker...` pairs
- optional `DIGEST_TRASH_CALENDAR` (default `calendar.smieci`)
- optional `DIGEST_FALLBACK_CHANNEL_ID`

## Deployment

The service is `home-digest` in `compose.monitoring.yml`. It runs as UID 1000,
stores state in `home-digest/data`, and has a healthcheck that fails if the
heartbeat is older than 26 hours or the last run ended in an error.

The two broken 07:30 Home Assistant summary automations were removed on
2026-11-27; the 22:30 summary remains for now. The first production digest is
the next 07:30 run. A preview for 2026-11-26 was posted to `#home_summary` with
the username `Home Digest (podgląd)`.

## Notes

- The Go key is a credential. Do not commit it or paste it into chat.
- Local fallback defaults to `gemma3:12b-it-qat`. On the 12 GB GPU the first
  request takes about a minute to load the model; later requests are a few
  seconds. A different installed model can be selected with `OLLAMA_MODEL`
  (for example `qwen3.5:9b-q4_K_M` or `gemma4:12b-it-qat` after pulling it).
- The Discord footer says `AI: lokalny` when the local model wrote the recap,
  and `AI: szablon` when both models failed.
- Camera numbers are **person events**, not unique people. They are limited to
  the `yard` zones on `podworko` and `ogrod2`; the street and indoor cameras are
  intentionally excluded.
- “Poza domem” comes from Google Maps trackers. Edit `DIGEST_PEOPLE` to change
  the list; durations are approximate when a tracker has gaps.
- Jellyfin uses a seven-day window, not just yesterday, because media days are
  bursty.
- Frigate zone changes were made in `config.yaml`; the pre-change backup is
  `config.yaml.bak-20261127-020446-before-zones` inside the container.
- The service joins the existing `docker-compose-nas` network as the external
  `nas` network, so it can reach Frigate, Jellyfin, Sonarr and Radarr by name.
- OpenCode Go documents its chat endpoints for coding-agent traffic. Confirm
  that a scheduled digest is acceptable for the plan before treating it as a
  permanent dependency.
- The webhook is shared with Grafana today. The message overrides its username
  to `Home Digest`; a dedicated channel webhook can be added later without code
  changes.
