#!/usr/bin/env python3
"""Self-test of the text packs for speech synthesis (speech_text.py, ADR-0220): what each pack rewrites, what it must
leave alone, and where its sentence splitter cuts. Runs without router, network or engine."""
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "router"))
from skirnir_router import speech_text   # noqa: E402
from skirnir_router.outcome import failed   # noqa: E402
from skirnir_router.services_config import parse_service   # noqa: E402

FAILS = []


def check(name, cond, info=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{info}]" if info else ""))
    if not cond:
        FAILS.append(name)


DE, CH = speech_text.pack("de"), speech_text.pack("ch-de")

# --- off: nothing changes ---
check("off: no pack", speech_text.pack("off") is None)
for text in ("Es ist 24.6 Grad hier.", "Fr. 0.26 pro kWh", "1'247 kWh"):
    check(f"off: {text!r} unchanged", speech_text.prepare(text, None) == text)
check("off: sentences split as before (also after an abbreviation)",
      speech_text.split("Es kostet Fr. 12.50 heute. Danach", None) == ["Es kostet Fr.", "12.50 heute.", "Danach"])

# --- de: what changes ---
CHANGES_DE = [
    ("Es ist 24.6 Grad hier.", "Es ist 24,6 Grad hier."),          # the sentence that was read as "24. Juni"
    ("Draussen sind -3.5 °C.", "Draussen sind -3,5 °C."),
    ("Die Feuchte liegt bei 45.5 %.", "Die Feuchte liegt bei 45,5 %."),
    ("Der Wert ist 4.9.", "Der Wert ist 4,9."),                     # at the end of the sentence, no date word before
    ("Gemessen: 0.125 mm", "Gemessen: 0,125 Millimeter"),           # three decimals, but 0 before the point
    ("Heute 1'247 kWh.", "Heute 1247 Kilowattstunden."),
    ("Total 12'480.5 kWh", "Total 12480,5 Kilowattstunden"),
    ("Total 12'480,5 kWh", "Total 12480,5 Kilowattstunden"),
    ("Die Pumpe zieht 2,3 kW.", "Die Pumpe zieht 2,3 Kilowatt."),
    ("Die Pumpe zieht 2.3kW.", "Die Pumpe zieht 2,3 Kilowatt."),
    ("Es lief 1 h und brauchte 1 kWh.", "Es lief 1 Stunde und brauchte 1 Kilowattstunde."),
    ("Wind mit 12.4 km/h", "Wind mit 12,4 Kilometer pro Stunde"),
    ("Luftdruck 1013.2 hPa", "Luftdruck 1013,2 Hektopascal"),
    ("Feinstaub 8 µg/m³", "Feinstaub 8 Mikrogramm pro Kubikmeter"),
    ("Das Netz hat 230 V und 50 Hz.", "Das Netz hat 230 Volt und 50 Hertz."),
]
for text, want in CHANGES_DE:
    got = speech_text.prepare(text, DE)
    check(f"de: {text!r}", got == want, got)

# --- de: what stays ---
KEEPS_DE = [
    "Das ist am 24.6. passiert.",          # a date
    "Termin am 24.6.",                     # a date at the end of the sentence
    "Heute ist der 24.6.",                 # a date at the end, with a date word
    "Es geschah am 24.6.2026 abends.",     # a full date
    "Wecker um 7.30 Uhr.",                 # a time
    "Wir essen um 12.15.",                 # a time without Uhr
    "Es waren 5.328 Besucher.",            # a German thousands group
    "1.000.000 Menschen",                  # German thousands groups
    "Die Adresse 192.0.2.10 antwortet.", # an address
    "Version v2.5 ist da.",                # part of a word
    "Es ist 24,6 Grad.",                   # already a comma
    "Im Raum A wohnt Herr W.",             # unit letters that follow no number
    "Es ist 21 °C.",                       # the engine reads °C itself
]
for text in KEEPS_DE:
    got = speech_text.prepare(text, DE)
    check(f"de keeps: {text!r}", got == text, got)
check("de: francs are not touched by de", speech_text.prepare("Das kostet Fr. 12.50.", DE) == "Das kostet Fr. 12,50.")

# --- ch-de: francs ---
CHANGES_CH = [
    ("Strom kostet Fr. 0.26 pro Kilowattstunde.", "Strom kostet 26 Rappen pro Kilowattstunde."),
    ("Strom kostet Fr. 0.26 pro kWh.", "Strom kostet 26 Rappen pro Kilowattstunde."),
    ("Das kostet CHF 12.50.", "Das kostet 12 Franken 50."),
    ("Das kostet CHF 12.05.", "Das kostet 12 Franken 5."),
    ("Das kostet Fr. 12.–.", "Das kostet 12 Franken."),
    ("Das kostet CHF 12.00.", "Das kostet 12 Franken."),
    ("Total CHF 1'247.80", "Total 1247 Franken 80"),
    ("Das macht 12.50 Franken.", "Das macht 12 Franken 50."),
    ("Das macht 7.20 Fr.", "Das macht 7 Franken 20."),
    ("Das macht 3 CHF.", "Das macht 3 Franken."),
    ("Gutschrift CHF -4.50", "Gutschrift -4 Franken 50"),
]
for text, want in CHANGES_CH:
    got = speech_text.prepare(text, CH)
    check(f"ch-de: {text!r}", got == want, got)
check("ch-de: everything of de still applies", speech_text.prepare("Es ist 24.6 Grad hier.", CH) == "Es ist 24,6 Grad hier.")
check("ch-de: a franc amount with three decimals is not francs and rappen, only a decimal number",
      speech_text.prepare("Kurs CHF 0.265", CH) == "Kurs CHF 0,265", speech_text.prepare("Kurs CHF 0.265", CH))
check("de: a unit after 'pro' without a number", speech_text.prepare("0,26 Franken pro kWh", DE)
      == "0,26 Franken pro Kilowattstunde")
check("de: a unit without number or 'pro' stays", speech_text.prepare("Die Einheit kWh", DE) == "Die Einheit kWh")

# --- splitting with a pack ---
SPLITS = [
    ("Es kostet Fr. 12.50 heute. Danach", ["Es kostet Fr. 12.50 heute.", "Danach"]),
    ("Das ist z. B. gut. Ja", ["Das ist z. B. gut.", "Ja"]),
    ("Am 24. Dezember ist Heiligabend. Dann", ["Am 24. Dezember ist Heiligabend.", "Dann"]),
    ("Es kamen ca. zwanzig. Gut", ["Es kamen ca. zwanzig.", "Gut"]),
    ("Satz eins. Satz zwei! Rest", ["Satz eins.", "Satz zwei!", "Rest"]),
    ("Er wurde 3. Dann ging er.", ["Er wurde 3.", "Dann ging er."]),
    ("Erster Satz. ", ["Erster Satz. "]),    # nothing after the end yet: the next chunk may continue it
    ("Erster Satz. Zweiter", ["Erster Satz.", "Zweiter"]),
]
for text, want in SPLITS:
    got = speech_text.split(text, CH)
    check(f"split ch-de: {text!r}", got == want, str(got))
check("split: a streaming chunk ending in an abbreviation does not cut", speech_text.split("Das kostet Fr. ", CH) == ["Das kostet Fr. "])

# --- bounded work: a long text full of points that never end a sentence stays linear ---
long_text = "a. 1.5 " * 14000           # ~100,000 characters, the largest max_chars; every point merges
t0 = time.monotonic()
parts = speech_text.split(long_text, CH)
spoken = speech_text.prepare(parts[0], CH)
took = time.monotonic() - t0
check("bounded: 100,000 characters of merged points split and prepared well within 10 s", len(parts) == 1 and took < 10
      and spoken.count("1,5") == 14000, f"{took:.2f} s")

# --- configuration ---
TTS = {"kind": "tts", "engine": "zonos3", "nodes": ["gpu-a"], "listen": "127.0.0.1:10200", "allow": [],
       "tts": {"voice": "Voice-A"}}
s = parse_service("tts", TTS)
check("config: text defaults to off", not failed(s) and s.tts.text == "off")
for name in ("de", "ch-de"):
    s = parse_service("tts", {**TTS, "tts": {"voice": "Voice-A", "text": name}})
    check(f"config: text {name} accepted", not failed(s) and s.tts.text == name)
for bad in ("en", "", None, 1, "CH-DE"):
    check(f"config: text {bad!r} refused", failed(parse_service("tts", {**TTS, "tts": {"voice": "Voice-A", "text": bad}})))

print(f"\n{len(FAILS)} failures: {FAILS}")
sys.exit(1 if FAILS else 0)
