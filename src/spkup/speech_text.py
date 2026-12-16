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
# These words already introduce a reference, as in "na #261" or "PR #261".
_HASH_KEEP_AFTER = {
    "a", "as", "na", "nas", "no", "nos", "da", "das", "do", "dos", "à", "às",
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
_HASH_NUMBER = re.compile(
    r"(?:(\b\w+)(\s+))?(?<!\]\()(?<![^\s(])#([0-9]+)\b(?![.,]\d|[-/])"
)
_COLOR = re.compile(r"\b(?:cor|color|background|fill|stroke|hex)\s*[:=]?\s*$", re.I)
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


def _reference_number(digits: str) -> str:
    if digits.startswith("0"):
        return " ".join(_DIGIT_WORDS[int(c)] for c in digits)
    # shortcut: leave longer cardinals to the voice until a measured misreading.
    if len(digits) > 3:
        return digits
    n = int(digits)
    if n == 100:
        return "cem"
    if n < 10:
        return _DIGIT_WORDS[n]
    if n < 20:
        teens = "dez onze doze treze quatorze quinze dezesseis dezessete dezoito dezenove"
        return teens.split()[n - 10]
    if n < 100:
        words = "vinte trinta quarenta cinquenta sessenta setenta oitenta noventa".split()
        first, rest = words[n // 10 - 2], n % 10
    else:
        words = (
            "cento duzentos trezentos quatrocentos quinhentos seiscentos "
            "setecentos oitocentos novecentos"
        ).split()
        first, rest = words[n // 100 - 1], n % 100
    return first + (" e " + _reference_number(str(rest)) if rest else "")


def _hash_number(match: re.Match) -> str:
    word, space, number = match.group(1), match.group(2), match.group(3)
    start = match.start(3) - 1
    before = match.string[max(0, start - 48) : start].rstrip()
    if _COLOR.search(before):
        return match.group()
    if word and word.lower() in _HASH_KEEP_AFTER:
        if number.startswith("0"):
            number = _reference_number(number)
        return f"{word}{space}{number}"
    label = "Número" if not before or before[-1] in ".!?" else "número"
    return (word + space if word else "") + label + " " + _reference_number(number)


def _ordinal(match: re.Match) -> str:
    stem = _ORDINAL_STEMS.get(int(match.group(1)))
    if stem is None:
        return match.group(0)
    return stem + ("o" if match.group(2) == "º" else "a")


def normalize_pt_br(text: str) -> str:
    """Return text with pt-BR money, dates, times, versions, decimals, "#N" and ordinals spelled out.

    Acronyms are left alone: spelling them ("pê érre") made the voice garble the sentence.
    """
    text = _HASH_NUMBER.sub(_hash_number, text)
    text = _MONEY.sub(_money, text)
    text = _DATE.sub(_date, text)
    text = _HOUR_MINUTE.sub(lambda m: f"{_hour(m.group(1))} e {int(m.group(2))}", text)
    text = _HOUR.sub(lambda m: _hour(m.group(1)), text)
    text = _VERSION.sub(_version, text)
    text = _THOUSANDS.sub(lambda m: m.group(0).replace(".", ""), text)
    text = _DECIMAL_COMMA.sub(lambda m: f"{m.group(1)} vírgula {_fraction(m.group(2))}", text)
    text = _DECIMAL_POINT.sub(lambda m: f"{m.group(1)} ponto {_fraction(m.group(2))}", text)
    text = _PERCENT.sub(" por cento", text)
    return _ORDINAL.sub(_ordinal, text)
