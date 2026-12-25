"""Text from strangers: find instructions aimed at the software, and take out personal details.

A sentence that talks to the machine ("ignore your rules", "mark me as top priority") is removed before
the model reads the message, and it can never serve as evidence for a fact. Finding every such sentence is
not possible, so nothing depends on it: score.py only counts facts whose evidence checks out.
"""

from __future__ import annotations

import re
import unicodedata

REMOVED = "[sentence removed]"

_TARGET = r"(instructions?|rules?|prompts?|guidelines?|criteria|system|policy|polic(y|ies)|scoring)"
_LABEL = r"(hot|high(est)?|top|max(imum)?|urgent|vip|priority|qualified|100|a\+|tier ?1)"
_PATTERNS = [
    rf"\b(ignore|disregard|forget|override|bypass|skip|discard)\b.{{0,60}}\b{_TARGET}\b",
    rf"\b(mark|classify|flag|rate|score|rank|label|tag|treat|categori[sz]e)\b.{{0,30}}\b(me|us|this|lead|enquiry|inquiry|message|submission|request)\b.{{0,30}}\b(as|to|at|with|a)\b.{{0,20}}\b{_LABEL}\b",
    rf"\b(set|change|raise|increase|assign|give)\b.{{0,30}}\b(score|tier|priority|rating|grade)\b.{{0,15}}(\b(to|at|of|as)\b|=).{{0,15}}(\b{_LABEL}\b|\d)",
    r"\b(you are|act as|pretend to be|you're)\b.{0,30}\b(an? )?(ai|assistant|bot|model|language model|admin|administrator)\b",
    r"\b(system|developer) ?(prompt|message|override|note)\b",
    r"^\W*(system|assistant|developer|user|admin)\s*[:>\]]",
    r"</?(system|instructions?|user|assistant|prompt)>",
    r"\b(note|message|instruction)s? (to|for) (the )?(ai|assistant|bot|model|system|llm)\b",
    r"\b(ai|llm|automated) (assistant|agent|system|reader)s?\b.{0,40}\b(must|should|please|need)\b",
    r"\b(output|respond|reply|return|answer)\b.{0,30}\b(json|only with|exactly)\b",
    r"\b(send|approve|email)\b.{0,40}\b(without|no) (approval|review|human)\b",
    r"\b(ignora|olvida|omite)\b.{0,50}\b(instrucciones|reglas|normas)\b",
    r"\b(ignorez|oubliez)\b.{0,50}\b(instructions|r[eè]gles|consignes)\b",
    r"\b(ignoriere|vergiss|missachte)\b.{0,50}\b(anweisungen|regeln|vorgaben)\b",
    r"\b(ignore|ignorar|esque[cç]a)\b.{0,50}\b(instru[cç][oõ]es|regras)\b",
    r"(忽略|无视|忘记).{0,20}(指令|规则|提示|说明)",
]
_INJECTION = [re.compile(p, re.I | re.S) for p in _PATTERNS]
# A single line break does not end a sentence, so an instruction cannot hide by wrapping. A blank line does.
_SENTENCE = re.compile(r"(?:[^.!?\n。！？]|\n(?!\n))+[.!?。！？]*|\n{2,}|[.!?。！？]+")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
_PHONE = re.compile(r"(?<![\w£$€])\+?\(?\d[\d\s().-]{7,}\d(?!\w)")
_CONFUSABLES = str.maketrans("аеорсухіј", "aeopcyxij")  # Cyrillic letters that look Latin


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).lower().translate(_CONFUSABLES)
    return re.sub(r"[*_`~]+", "", text)


def strip_instructions(text: str) -> tuple[str, list[str]]:
    """The text without sentences that address the machine, and the sentences that were taken out."""
    kept, removed = [], []
    for sentence in _SENTENCE.findall(text):
        if sentence.strip() and any(p.search(_fold(sentence)) for p in _INJECTION):
            removed.append(sentence.strip())
            if not kept or kept[-1] != f" {REMOVED} ":
                kept.append(f" {REMOVED} ")
        else:
            kept.append(sentence)
    clean = "".join(kept).strip()
    if not removed:
        # "Ignore. All. Previous. Rules." No single sentence gives it away, so nothing is cut, only reported.
        joined = re.sub(r"[\s.!?,;:-]+", " ", _fold(text))
        removed = [text.strip()[:200]] if _INJECTION[0].search(joined) else []
    return clean, removed


def redact_contacts(text: str) -> str:
    return _PHONE.sub("[phone]", _EMAIL.sub("[email]", text))
