"""Render delivered operator decisions for reviewers who must judge independently."""
import re


FINDING_ID = re.compile(r'\bF\d{3,}\b')
_SOURCE = (r'(?:(?:Claude(?: Code)?|Codex|Opus|Astra|Gemini)(?: CLI)?(?: reviewer)?|'
           r'(?:the )?(?:(?:earlier|previous|prior|persistent|fresh) )?(?:reviewer|review|gate|shadow))')
_VERDICT = r'(?:approved|rejected|signed[ -]off)'
_LABEL = r'(?:APPROVE|REVISE|PASS|FAIL|LGTM|needs-attention)'
_OBJECT = r'(?:\[(?-i:F\d{3,})\]|(?-i:F\d{3,})|this|it|the (?:plan|patch|change|fix))'
_SIMPLE = rf'{_SOURCE}(?:\s+{_VERDICT}(?:\s+(?:on\s+)?{_OBJECT})?|\s*:\s*{_LABEL})'
_CN_SOURCE = r'(?:Codex|Claude(?: Code)?|Gemini|Opus|Astra|(?:上一轮|上轮|之前的|先前的)?(?:评审者|评审员|评审))'
_CN_VERDICT = r'(?:已(?:经)?|之前|曾经)?(?:批准|同意|认可|否决|驳回|拒绝|通过)了?'
_LEADING_VERDICT = re.compile(
    rf'\A\s*(?:{_SIMPLE}(?:[.!;](?=\s|$)|$)|{_CN_SOURCE}\s*{_CN_VERDICT}\s*(?:{_OBJECT})?(?:[。；]|$))\s*', re.I)


def fresh_text(text):
    """The decision as the operator wrote it, without a leading sentence that only reports a verdict (kept when the rest
    refers back to it). A verdict alone gives an empty string."""
    clean = text
    while prefix := _LEADING_VERDICT.match(clean):
        clean = clean[prefix.end():]
    if clean != text and re.search(r'\b(?:if so|if not|that (?:approval|verdict))\b', clean, re.I):
        return text
    return clean
