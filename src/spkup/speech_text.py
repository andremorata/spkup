"""Rewrite pt-BR symbols and numbers the way a person reads them, before text-to-speech.

ElevenLabs reads "#261" as "hash 261", "11/12/2026" as "onze doze…" and "R$ 27,80"
without "reais". Its own normalization ("apply_text_normalization") was measured and
makes "#261" "hashtag 261" and "versão 1.5" "um vírgula cinco", so spkup rewrites the
text itself. Plain integers stay as digits: the voice reads them correctly.
"""

from __future__ import annotations

import re

_MONTHS = (
    "janeiro fevereiro março abril maio junho julho agosto setembro outubro novembro dezembro"
).split()
_DIGIT_WORDS = "zero um dois três quatro cinco seis sete oito nove".split()
_ORDINAL_STEMS = {
    1: "primeir",
    2: "segund",
    3: "terceir",
    4: "quart",
    5: "quint",
    6: "sext",
    7: "sétim",
    8: "oitav",
    9: "non",
    10: "décim",
}
# After these words "#" is dropped ("na #261" -> "na 261"); elsewhere it becomes "a 261".
_HASH_KEEP_AFTER = {
    "a", "as", "o", "os", "na", "nas", "no", "nos", "da", "das", "do", "dos", "à", "às",
    "pela", "pelas", "pelo", "pelos", "pr", "issue", "issues", "ticket", "item", "card",
    "pedido", "tarefa", "demanda", "chamado", "request", "nº", "número",
}  # fmt: skip

_MONEY = re.compile(r"R\$\s?(\d{1,3}(?:\.\d{3})+|\d+)(?:,(\d{2}))?\b")
_DATE = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b")
_HOUR_MINUTE = re.compile(r"\b(\d{1,2})h(\d{2})\b")
_HOUR = re.compile(r"\b(\d{1,2})h\b")
_VERSION = re.compile(r"\bv(\d+(?:\.\d+)*)\b")
_THOUSANDS = re.compile(r"\b\d{1,3}(?:\.\d{3})+\b(?![.,]\d)")
_DECIMAL_COMMA = re.compile(r"\b(\d+),(\d+)\b")
_DECIMAL_POINT = re.compile(r"\b(\d+)\.(\d+)\b")
_PERCENT = re.compile(r"\s?%")
# Only "#" right before a number that is not part of a longer token ("#1.5", "#12a").
_HASH_NUMBER = re.compile(r"(?:(\w+)(\s+))?#(\d+)\b(?![\w.,]\d)")
_ORDINAL = re.compile(r"\b(\d+)([ºª])")


def _plural(count: int, singular: str, plural: str) -> str:
    return singular if count == 1 else plural


def _money(match: re.Match) -> str:
    reais = int(match.group(1).replace(".", ""))
    cents = int(match.group(2) or 0)
    parts = []
    if reais or not cents:
        parts.append(f"{reais} {_plural(reais, 'real', 'reais')}")
    if cents:
        parts.append(f"{cents} {_plural(cents, 'centavo', 'centavos')}")
    return " e ".join(parts)


def _date(match: re.Match) -> str:
    day, month, year = int(match.group(1)), int(match.group(2)), match.group(3)
    if not (1 <= day <= 31 and 1 <= month <= 12):
        return match.group(0)
    return f"{day} de {_MONTHS[month - 1]} de {year}"


def _hour(hours: str) -> str:
    count = int(hours)
    return f"{count} {_plural(count, 'hora', 'horas')}"


def _version(match: re.Match) -> str:
    # In words: "vê 1 ponto zero 3" made the Flash v2.5 voice garble the sentence.
    # "03" is read digit by digit ("zero três"); "10" stays a number ("dez").
    def spell(part: str) -> str:
        if len(part) == 1 or part[0] == "0":
            return " ".join(_DIGIT_WORDS[int(c)] for c in part)
        return part

    return "vê " + " ponto ".join(spell(part) for part in match.group(1).split("."))


def _fraction(digits: str) -> str:
    # "1,05" keeps its zero: "1 vírgula zero 5".
    return " ".join("zero" if c == "0" else c for c in digits) if digits[0] == "0" else digits


def _hash_number(match: re.Match) -> str:
    word, space, number = match.group(1), match.group(2), match.group(3)
    if word and word.lower() in _HASH_KEEP_AFTER:
        return f"{word}{space}{number}"
    if word:
        # shortcut: "a" assumes a feminine referent (issue, tarefa); upgrade if that misreads.
        return f"{word}{space}a {number}"
    before = match.string[: match.start()].rstrip()
    article = "A" if not before or before[-1] in ".!?" else "a"
    return f"{article} {number}"


def _ordinal(match: re.Match) -> str:
    stem = _ORDINAL_STEMS.get(int(match.group(1)))
    if stem is None:
        return match.group(0)
    return stem + ("o" if match.group(2) == "º" else "a")


def normalize_pt_br(text: str) -> str:
    """Return text with pt-BR money, dates, times, versions, decimals, "#N" and ordinals spelled out.

    Acronyms are left alone: spelling them ("pê érre") made the voice garble the sentence.
    """
    text = _MONEY.sub(_money, text)
    text = _DATE.sub(_date, text)
    text = _HOUR_MINUTE.sub(lambda m: f"{_hour(m.group(1))} e {int(m.group(2))}", text)
    text = _HOUR.sub(lambda m: _hour(m.group(1)), text)
    text = _VERSION.sub(_version, text)
    text = _THOUSANDS.sub(lambda m: m.group(0).replace(".", ""), text)
    text = _DECIMAL_COMMA.sub(lambda m: f"{m.group(1)} vírgula {_fraction(m.group(2))}", text)
    text = _DECIMAL_POINT.sub(lambda m: f"{m.group(1)} ponto {_fraction(m.group(2))}", text)
    text = _PERCENT.sub(" por cento", text)
    text = _HASH_NUMBER.sub(_hash_number, text)
    return _ORDINAL.sub(_ordinal, text)
