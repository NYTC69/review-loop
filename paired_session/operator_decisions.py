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
_HISTORY = re.compile(
    rf'\b{_SOURCE}(?:[’\x27]s)?(?:\s*[:：]\s*|\s+)(?:(?:already|previously|also|never|not|had|has|did|didn[’\x27]t)\s+)*'
    rf'(?:{_VERDICT}|approve|reject|sign[ -]off|said|says|requested|asked|found|recommended|reviewed|verdict|{_LABEL})\b'
    rf'|\b{_SOURCE}\s+(?:returned|issued|recorded|gave|voted|marked|rated|reported)\s+'
    rf'(?:(?:it|this|a|an|the|as|verdict|of)\s+)*[:"` ]*{_LABEL}\b'
    rf'|\b(?:approved|rejected|reviewed|requested|found|signed off)\s+by\s+{_SOURCE}\b'
    r'|\b(?:prior|previous|earlier|reviewer|gate|shadow)\s+verdict\b'
    r'|\bdelivered (?:plan )?review\s*:|\b(?:response[ -]to[ -](?:reviewer|review)|open finding ledger|prior_findings)\b'
    rf'|\b(?:according to|as (?:approved|confirmed|requested) by|per)\s+{_SOURCE}\b'
    rf'|\b{_SOURCE}[’\x27]s\s+(?:approval|verdict|sign-off|rejection)\b'
    rf'|(?:^|\bverdict\s*:\s*)(?-i:{_LABEL})(?=\s*[.!;]?(?:\s|$))'
    rf'|{_CN_SOURCE}\s*{_CN_VERDICT}|(?:评审|审查)结论\s*[:：]', re.I)


def fresh_text(text):
    """Return the clean decision, an empty string for a verdict alone, or None when an owner must restate it."""
    if not _HISTORY.search(text):
        return FINDING_ID.sub('[finding ID]', text)
    # Only strip a standalone historical preamble. Do not turn reported speech, a negation,
    # a condition, or a literal inside an instruction into an unconditional operator decision.
    clean = text
    while prefix := _LEADING_VERDICT.match(clean):
        clean = clean[prefix.end():]
    if _HISTORY.search(clean) or (clean != text and re.search(r'\b(?:if so|if not|that (?:approval|verdict))\b', clean, re.I)):
        return None
    return FINDING_ID.sub('[finding ID]', clean)
