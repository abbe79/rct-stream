# rct.py – RCT Power -> MQTT

Läuft auf dem NAS (`/path/to/rct`) in einer eigenen venv (`.venv`),
damit DSM-Updates die Python-Pakete nicht wegräumen.

## Starten

    /path/to/rct/.venv/bin/python /path/to/rct/rct.py

Autostart: DSM Aufgabenplaner -> Benutzerdefinierte Aufgabe, Trigger "Hochfahren",
Befehl wie oben, Benutzer = normaler Benutzer (nicht root).

## Erstinstallation / venv reparieren

Die venv verlinkt auf das System-Python (Paketzentrum). Wird das Python-Paket
auf eine neue Version aktualisiert oder neu installiert, zeigen die Links
ins Leere. Typische Fehler:

- `bad interpreter: No such file or directory`
- `.venv/bin/python: No such file or directory`
- `ModuleNotFoundError` trotz vorhandener venv

Reparatur (per SSH auf dem NAS):

    /path/to/rct/setup_venv.sh

Das löscht `.venv`, legt sie neu an und installiert `requirements.txt`.
Manuell entspricht das:

    cd /path/to/rct
    rm -rf .venv
    python3 -m venv .venv
    .venv/bin/pip install wheel
    .venv/bin/pip install -r requirements.txt

Falls `python3 -m venv` ohne pip arbeitet (fehlendes ensurepip):

    python3 -m venv --without-pip .venv
    curl -sS https://bootstrap.pypa.io/get-pip.py | .venv/bin/python

Danach den Task bzw. das Skript neu starten.

## Lokal testen (ohne MQTT)

    .venv/bin/python rct.py --sample      # eingebaute Beispieldaten parsen, kein Netzwerk, beendet sich selbst
    .venv/bin/python rct.py --dry-run     # echte Verbindung zum RCT, Werte werden nur geloggt statt per MQTT gesendet
    .venv/bin/python -m unittest discover -s tests

Weitere Optionen: `--rct-host`, `--mqtt-host`, `--base-topic`, `--log-level` (siehe `--help`).
Ohne Argumente verhält sich das Skript wie bisher (Log-Level WARNING, Veröffentlichung per MQTT).

## Hinweise

- `paho-mqtt<2` ist Pflicht: `rct.py` nutzt `mqtt_client.Client(name)`, ab
  paho-mqtt 2.0 ist `callback_api_version` ein Pflichtargument.
- Mindestens Python 3.8 (Walrus-Operator). Das NAS nutzt Python 3.8, daher bleibt
  `rctclient==0.0.4` gepinnt (neuere Versionen brauchen ein neueres Python).
- Lokal (Mac): `python3 -m venv .venv && .venv/bin/pip install wheel -r requirements.txt`.
- Test: `mosquitto_sub -h 127.0.0.1 -t 'devices/rctPower/#' -v`
