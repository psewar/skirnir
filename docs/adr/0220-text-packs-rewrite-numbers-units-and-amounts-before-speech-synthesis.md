---
status: accepted
date: 2026-12-21
decision-makers: maintainer (asked for numbers in spoken answers to be read correctly; proposed by Claude)
---

# Text packs rewrite numbers, units and amounts before speech synthesis

> Extends [ADR-0185](0185-the-router-speaks-wyoming-and-fails-over-between-nodes.md) in one point: what the router sends
> the TTS engine for a sentence, and where a sentence ends. Code: `router/skirnir_router/speech_text.py`.
> Test: `test/selftest_speech_text.py`, new cases in `test/selftest_speech.py`.

## Context and Problem Statement

The router splits a TTS text into sentences and sends each to the engine (ADR-0185). The `zonos3` engine normalises the
text by the conventions of the voice's language. For German it takes a point between digits for a thousands or date
separator, as German writing does. Language models, however, often write decimals with a point, also in German answers.

A voice assistant answered "Es ist 24.6 Grad hier." and the engine said "Es ist 24. Juni ...". A transcription of the
engine's audio for test sentences showed more: a unit after a number (`kWh`, `kW`) became a guessed word, a thousands
apostrophe (`1'247`) was read wrongly, and "Fr. 0.26" was cut into two requests by the router's own splitter, because
`Fr.` followed by a space looked like the end of a sentence. Decimal commas (`24,6 Grad`, `-3,5 °C`, `45,5 %`), real
dates (`am 24.6.`) and times (`7.30 Uhr`) were read correctly.

Prompting the model to write decimal commas helps one agent at a time. The router sees every text any client sends to
the engine.

## Decision Drivers

* An existing configuration keeps today's behaviour: text and splitting unchanged unless the operator chooses a pack.
* The rules depend on language and country; they are chosen by configuration, not hidden in the core (ADR-0106).
* A date, a time or a German thousands group must not be turned into a decimal: a wrong rewrite is worse than none.
* No new dependency, nothing loaded from outside the repository, no change to the engine or the protocol.
* The rules are testable by plain sentences: what a pack must change and what it must leave alone.

## Considered Options

1. Text packs in the router, chosen per TTS service (`tts.text: off | de | ch-de`), applied per sentence before the
   engine, with a pack-aware sentence splitter.
2. Change the engine's normalisation (upstream).
3. Only instruct the models (system prompts) to write numbers the engine reads correctly.
4. A general number-to-words library in the router.

## Decision Outcome

Chosen option: **1, text packs in the router**, because it fixes the text of every client at the one place all speech
passes, keeps the engine untouched, and stays off unless chosen.

- New key `services.<name>.tts.text`: `off` (default), `de` or `ch-de`; any other value refuses the configuration. Packs
  live in the repository, like the privacy locale packs (ADR-0119); there is no way to load one from a file.
- **Splitting.** With a pack, a point after an abbreviation (`Fr.`, `ca.`, `z. B.`, a single lower-case letter, ...),
  a point followed by a lower-case word and "<day>. <month name>" do not end a sentence, and an end with nothing after
  it yet is not cut while streaming chunks still arrive. A wrong merge makes one request longer; a wrong cut changes how
  the text is read, so the splitter leans towards merging.
- **`de`**, per sentence: thousands apostrophes removed; a decimal point becomes a comma when a unit or measure follows,
  or when nothing marks the number as a date (`24.6.`, `am 24.6.`, `24.6.2026`), a time (`7.30 Uhr`, `um 12.15`), a German
  thousands group (three digits after the point, unless the number starts with 0) or part of a word or a dotted
  sequence (versions, addresses); units after a number or after `pro` are written out (`kWh` -> `Kilowattstunden`,
  singular after 1). `°C`, `%` and `Grad` stay, the engine reads them.
- **`ch-de`**: `de` plus Swiss franc amounts, spoken as francs and rappen (`Fr. 12.50` -> `12 Franken 50`,
  `CHF 0.26` -> `26 Rappen`, `Fr. 12.–` -> `12 Franken`).
- The pack changes only what the engine is sent. `max_chars` counts the client's text, logs and metrics are unchanged.
- Router 0.80.0.

### Consequences

* Good: decimals, units, thousands and franc amounts are read correctly for every client, whatever model wrote them.
* Good: abbreviations no longer split a sentence in the middle, which also kept the engine from reading "Fr." as a word.
* Good: without `tts.text` nothing changes.
* Bad: the rules are heuristics. "Es ist 24.6." at the end of a sentence without a date word is taken as a decimal; a
  date written without its final point ("am 24.6 kommt") is taken as a decimal too. The test sentences fix the choices.
* Bad: a merged sentence (an abbreviation at a real sentence end) delays the first audio of the next sentence a little.
* Bad: each new language or country needs its own pack and its own sentences.

### Security

The pack only rewrites text the client already sent; it adds no input, no file access and no network access. All rules
are regular expressions without nested quantifiers, applied to at most `max_chars` characters, and a rule that looks
back at the text before a point or a number sees only its last 24 characters, so a crafted text full of points cannot
make the work grow faster than its length (a self-test runs 100,000 such characters). No threat-model entry changes;
TM-17 (speech listener) still bounds what a client may send.

### Confirmation

`test/selftest_speech_text.py` (in CI) holds, per pack, the sentences it must change and must leave alone, the splitter's
cases and the configuration check; `test/selftest_speech.py` checks a streaming and a whole synthesis through a Wyoming
session with `ch-de`. After a rollout the engine's audio for the same sentences is transcribed and compared.

## Pros and Cons of the Options

### 1. Text packs in the router

* Good, because one place covers every client and every model.
* Good, because the splitter and the rewrite are fixed together: the abbreviation problem is the splitter's own.
* Bad, because the router now carries language rules, which grows with every pack.

### 2. Change the engine's normalisation

* Good, because the engine would read such text correctly for everyone, also outside the router.
* Bad, because the engine is an upstream project; for German, reading the point as a separator is correct, so the change
  would be a project-specific exception there. It also leaves the router's splitter problem.

### 3. Only instruct the models

* Good, because nothing changes in the router.
* Bad, because a prompt is the weakest protection: each agent needs it, a model does not always follow it, and text that
  does not come from a prompted model (announcements, automations) is not covered.

### 4. A general number-to-words library

* Good, because it would write every number out.
* Bad, because the engine already reads correctly written numbers; the problem is which convention a text follows, which
  a general library does not decide. It also adds a dependency to the hash-locked router.
