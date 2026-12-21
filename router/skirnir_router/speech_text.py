"""Text packs for speech synthesis: numbers, units and amounts a TTS engine reads wrongly (router 0.80.0, ADR-0220).

A TTS engine's own text normalisation reads a number by the conventions of its language. A German engine takes a point
between digits for a thousands or date separator, so a model's "24.6 degrees" written with a decimal point becomes a
date, "kWh" after a number becomes a guessed word, and "Fr. 0.26" is cut into two sentences after the abbreviation. A
pack rewrites such text before it reaches the engine and tells the sentence splitter where a point does not end a
sentence. `services.<name>.tts.text` chooses one; `off` (the default) leaves text and sentence splitting as before.

`de`: decimal point to decimal comma where the number is not a date, a time or a German thousands group; thousands
apostrophes removed; units after a number written out; abbreviations and "<day>. <month>" no sentence end.
`ch-de`: `de` plus Swiss franc amounts ("Fr. 12.50" -> "12 Franken 50", "CHF 0.26" -> "26 Rappen").

Packs live in the repository and are chosen by configuration, like the privacy locale packs (ADR-0119); a pack is added
only together with the sentences its rules must change and must leave alone (`test/selftest_speech_text.py`).
"""
from __future__ import annotations

import re
from dataclasses import dataclass

PACKS = ("off", "de", "ch-de")
SENTENCE_END = re.compile(r"(?<=[.!?:;])\s+")

# --- de ---------------------------------------------------------------------------------------------------------------

# Units after a number, longest first; (plural, singular). Only after a number, so "A" or "m" in a word stays.
_UNITS = {
    "MWh": ("Megawattstunden", "Megawattstunde"), "kWh": ("Kilowattstunden", "Kilowattstunde"),
    "Wh": ("Wattstunden", "Wattstunde"), "MW": ("Megawatt",) * 2, "kW": ("Kilowatt",) * 2, "W": ("Watt",) * 2,
    "kVA": ("Kilovoltampere",) * 2, "mA": ("Milliampere",) * 2, "A": ("Ampere",) * 2, "V": ("Volt",) * 2,
    "kHz": ("Kilohertz",) * 2, "Hz": ("Hertz",) * 2, "hPa": ("Hektopascal",) * 2, "mbar": ("Millibar",) * 2,
    "km/h": ("Kilometer pro Stunde",) * 2, "m/s": ("Meter pro Sekunde",) * 2,
    "µg/m³": ("Mikrogramm pro Kubikmeter",) * 2, "ug/m³": ("Mikrogramm pro Kubikmeter",) * 2,
    "g/m³": ("Gramm pro Kubikmeter",) * 2, "m³": ("Kubikmeter",) * 2, "m²": ("Quadratmeter",) * 2,
    "mm": ("Millimeter",) * 2, "cm": ("Zentimeter",) * 2, "km": ("Kilometer",) * 2, "m": ("Meter",) * 2,
    "kg": ("Kilogramm",) * 2, "g": ("Gramm",) * 2, "ml": ("Milliliter",) * 2, "l": ("Liter",) * 2,
    "lx": ("Lux",) * 2, "dB": ("Dezibel",) * 2, "min": ("Minuten", "Minute"), "h": ("Stunden", "Stunde"),
}
_UNIT_ALT = "|".join(re.escape(u) for u in sorted(_UNITS, key=len, reverse=True))
# Words and signs that make a number a measurement (the engine reads °C, % and Grad correctly once the comma is there).
_MEASURE = rf"(?:{_UNIT_ALT}|°C|°F|°|%|Grad|Prozent|Kelvin|Watt|Volt|Meter|Liter|Franken|Rappen|Euro|CHF|EUR|€)"
_NUMBER_UNIT = re.compile(rf"(?<![\w.,])(-?\d+(?:,\d+)?)([ \u00a0]?)({_UNIT_ALT})(?![\w/²³])")
_PER_UNIT = re.compile(rf"(?<=\bpro )({_UNIT_ALT})(?![\w/²³])")   # "pro kWh" -> "pro Kilowattstunde"
_DECIMAL_POINT = re.compile(r"(?<![\w.,])(-?\d+)\.(\d+)(?!\d)(?!\.\d)")
_MEASURE_AFTER = re.compile(rf"[ \u00a0]?{_MEASURE}(?![\w/²³])")
_TIME_AFTER = re.compile(r"\s*(?:Uhr|h)\b")
_TIME_BEFORE = re.compile(r"\b(?:um|ab|gegen|bis|von)\s+$", re.IGNORECASE)
_DATE_BEFORE = re.compile(r"\b(?:am|vom|zum|bis|seit|ab|der|den|dem|Datum:?)\s+$", re.IGNORECASE)
_THOUSANDS_MARK = re.compile(r"(?<=\d)['’´`](?=\d{3}(?!\d))")

# A point that does not end a sentence: an abbreviation before it, or "<day>. <month>" / a lowercase word after it.
_ABBREVIATION = re.compile(r"[\s(.](?:[a-zäöü]|Fr|SFr|Nr|ca|bzw|vgl|evtl|inkl|exkl|zzgl|resp|Hr|Dr|St|Std|Min|max|min|"
                           r"z\.\s?B|d\.\s?h|u\.\s?a|o\.\s?ä|u\.\s?U|Mio|Mrd|Tel|Jan|Feb|Mär|Apr|Jun|Jul|Aug|Sep|Sept|"
                           r"Okt|Nov|Dez)\.$")
_DAY = re.compile(r"\s\d{1,2}\.$")
_POINT_AT_END = re.compile(r"\.\s*\Z")
TAIL = 24                   # characters a rule looks back (_tail)
_MONTH = re.compile(r"(?:Januar|Februar|März|April|Mai|Juni|Juli|August|September|Oktober|November|Dezember)\b")
_LOWER = re.compile(r"[a-zäöüß]")

# --- ch-de ------------------------------------------------------------------------------------------------------------

_AMOUNT = r"(-?\d+)(?:[.,](\d{2}|[–-]{1,2}))?"
_FRANCS_BEFORE = re.compile(rf"(?<!\w)(?:CHF|SFr\.|Fr\.)[ \u00a0]?{_AMOUNT}(?![\d.,]?\d)")
_FRANCS_AFTER = re.compile(rf"(?<![\w.,]){_AMOUNT}[ \u00a0]?(CHF|Franken|Fr\.)(?!\w)")


@dataclass(frozen=True)
class TextPack:
    name: str
    francs: bool        # Swiss franc amounts spoken as francs and rappen


def pack(name):
    """The pack for a configured name, or None for `off` (the configuration check admits only PACKS)."""
    if name == "de":
        return TextPack("de", francs=False)
    if name == "ch-de":
        return TextPack("ch-de", francs=True)
    return None


def split(text, tp):
    """Sentences of text, the last item the rest after the last sentence end (possibly empty).

    Without a pack: SENTENCE_END.split, as before. With one, a point after an abbreviation or a day number before a month
    name or a lowercase word does not end a sentence, and an end with nothing after it yet is not cut: the next streaming
    chunk may continue it ("Fr." + " 12.50")."""
    if tp is None:
        return SENTENCE_END.split(text)
    parts, start = [], 0
    for m in SENTENCE_END.finditer(text):
        tail = _tail(text, start, m.start())
        if (m.end() == len(text) or _ABBREVIATION.search(tail) or _LOWER.match(text, m.end())
                or (_DAY.search(tail) and _MONTH.match(text, m.end()))):
            continue
        before = text[start:m.start()]
        parts.append(before)
        start = m.end()
    parts.append(text[start:])
    return parts


def prepare(sentence, tp):
    """The sentence as the engine should read it; unchanged without a pack."""
    if tp is None:
        return sentence
    text = _THOUSANDS_MARK.sub("", sentence)
    if tp.francs:
        text = _FRANCS_BEFORE.sub(_francs, text)
        text = _FRANCS_AFTER.sub(_francs_after, text)
    text = _DECIMAL_POINT.sub(_decimal, text)
    text = _PER_UNIT.sub(lambda m: _UNITS[m.group(1)][1], text)
    return _NUMBER_UNIT.sub(_unit, text)


def _decimal(m):
    """24.6 -> 24,6 unless the number is a date (24.6. after a date word), a time (7.30 Uhr, um 7.30) or a German thousands group
    (5.328). A point right after the number is a date's point, except at the end of the sentence without a date word
    before it ("Es sind 24.6.")."""
    whole, frac, text, end = m.group(1), m.group(2), m.string, m.end()
    before = _tail(text, 0, m.start())
    if _MEASURE_AFTER.match(text, end):
        return f"{whole},{frac}"
    if _TIME_AFTER.match(text, end) or _TIME_BEFORE.search(before):
        return m.group(0)
    if text.startswith(".", end):
        if not _POINT_AT_END.match(text, end) or _DATE_BEFORE.search(before):
            return m.group(0)
        return f"{whole},{frac}"
    if len(frac) == 3 and whole.lstrip("-") != "0":
        return m.group(0)
    return f"{whole},{frac}"


def _tail(text, start, end):
    """The last TAIL characters before end (not before start), led by a space when they begin at start: the rules that
    look back only need the last word or two, and a bounded look keeps a long text full of points linear."""
    lo = max(start, end - TAIL)
    return (" " if lo == start else "") + text[lo:end]


def _unit(m):
    number, unit = m.group(1), m.group(3)
    plural, singular = _UNITS[unit]
    return f"{number} {singular if number.lstrip('-') == '1' else plural}"


def _spoken_francs(francs, rappen):
    """12, "50" -> "12 Franken 50"; 0, "26" -> "26 Rappen"; 12, None/"00"/"–" -> "12 Franken"."""
    cents = int(rappen) if rappen and rappen.isdigit() else 0
    if int(francs) == 0 and cents:
        return f"{'-' if francs.startswith('-') else ''}{cents} Rappen"
    return f"{francs} Franken {cents}" if cents else f"{francs} Franken"


def _francs(m):
    return _spoken_francs(m.group(1), m.group(2))


def _francs_after(m):
    spoken = _spoken_francs(m.group(1), m.group(2))
    # "12 Fr." at the end of a sentence: the point was the sentence's own; keep it.
    return spoken + "." if m.group(3) == "Fr." and m.end() == len(m.string) else spoken
