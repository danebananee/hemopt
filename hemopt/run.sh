#!/usr/bin/env bash
# Startskript för tillägget. Home Assistant-token och adress kommer från
# Supervisorn; allt annat ställs in i panelen.
set -euo pipefail

OPTIONS=/data/options.json
LOG_LEVEL="$(jq -r '.log_level // "info"' "$OPTIONS" 2>/dev/null || echo info)"

install_lk_arc_climate() {
    local src="/opt/hemopt/bundled/lk_arc_climate"
    local dest="/homeassistant/custom_components/lk_arc_climate"
    local marker="$dest/.installed_by_hemopt"
    local entries="/homeassistant/.storage/core.config_entries"

    if [[ ! -d /homeassistant ]]; then
        echo "[hemopt] /homeassistant saknas (homeassistant_config ej monterad) — hoppar over LK Arc Climate"
        return
    fi
    if [[ ! -f $src/manifest.json ]]; then
        echo "[hemopt] Bundlad LK Arc Climate saknas i imagen ($src)"
        return
    fi

    mkdir -p /homeassistant/custom_components
    # Refresh on every start so add-on updates ship component fixes.
    rm -rf "$dest"
    cp -a "$src" "$dest"
    printf 'hemopt\n' >"$marker"
    echo "[hemopt] LK Arc Climate installerad i $dest"

    # Ensure a config entry exists in HA storage. Files alone are not enough —
    # without an entry there are no climate.*_thermostat entities.
    if [[ -f $entries ]]; then
        entry_status="$(python3 - "$entries" <<'PY'
import json, sys, uuid, os
from datetime import datetime, timezone

path = sys.argv[1]
with open(path, encoding="utf-8") as fh:
    doc = json.load(fh)
entries = doc.setdefault("data", {}).setdefault("entries", [])
if any(e.get("domain") == "lk_arc_climate" for e in entries):
    print("present")
    raise SystemExit(0)
now = datetime.now(timezone.utc).isoformat()
entries.append(
    {
        "created_at": now,
        "modified_at": now,
        "entry_id": uuid.uuid4().hex,
        "version": 1,
        "minor_version": 1,
        "domain": "lk_arc_climate",
        "title": "LK Arc Climate",
        "data": {},
        "options": {},
        "pref_disable_new_entities": False,
        "pref_disable_polling": False,
        "source": "import",
        "unique_id": "lk_arc_climate",
        "disabled_by": None,
        "discovery_keys": {},
        "subentries": [],
    }
)
tmp = path + ".hemopt-tmp"
with open(tmp, "w", encoding="utf-8") as fh:
    json.dump(doc, fh, indent=2, ensure_ascii=False)
    fh.write("\n")
os.replace(tmp, path)
print("injected")
PY
)" || entry_status="failed"
        echo "[hemopt] LK Arc Climate config entry: ${entry_status}"
    else
        echo "[hemopt] $entries saknas ännu — HA har kanske aldrig startat klart"
    fi
}

# LK Arc Climate only makes sense next to the LK Systems integration. On any
# other house, copying it in and restarting Home Assistant would be an
# unwelcome surprise, so it is only done where lksystems is configured.
HEMOPT_LK=0
if [[ -f /homeassistant/.storage/core.config_entries ]] \
    && jq -e '.data.entries[]? | select(.domain == "lksystems")' \
        /homeassistant/.storage/core.config_entries >/dev/null 2>&1; then
    HEMOPT_LK=1
fi
export HEMOPT_LK

if [[ $HEMOPT_LK == 1 ]]; then
    install_lk_arc_climate
else
    echo "[hemopt] LK Systems finns inte i Home Assistant — LK Arc Climate installeras inte"
fi

# s6-overlay (basimagens /init) rensar miljön innan CMD körs. Supervisorns
# token finns då kvar i s6:s miljökatalog.
if [[ -z ${SUPERVISOR_TOKEN:-} && -f /run/s6/container_environment/SUPERVISOR_TOKEN ]]; then
    SUPERVISOR_TOKEN="$(cat /run/s6/container_environment/SUPERVISOR_TOKEN)"
    export SUPERVISOR_TOKEN
fi
if [[ -z ${SUPERVISOR_TOKEN:-} ]]; then
    # Reserv: token från 0.x-inställningarna, om den finns kvar.
    LL_TOKEN="$(jq -r '.ha_token // empty' "$OPTIONS" 2>/dev/null || true)"
    if [[ -n $LL_TOKEN ]]; then
        export HEMOPT_HA_TOKEN="$LL_TOKEN"
        export HEMOPT_HA_URL="$(jq -r '.ha_url // "http://homeassistant:8123"' "$OPTIONS")"
        echo "[hemopt] använder långlivad token från inställningarna"
    else
        echo "[hemopt] VARNING: ingen token till Home Assistant"
    fi
fi
echo "[hemopt] SUPERVISOR_TOKEN längd=${#SUPERVISOR_TOKEN}"

export HEMOPT_DATA=/data
export HEMOPT_LOG_LEVEL="$LOG_LEVEL"
echo "[hemopt] startar på 0.0.0.0:8099"
exec hemopt --host 0.0.0.0 --port 8099
