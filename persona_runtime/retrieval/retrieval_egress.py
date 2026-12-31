"""Detect secrets in outgoing public queries."""
import re

PROTECTED=re.compile(r'(?:\bsk[-_A-Za-z0-9]{12,}|-----BEGIN [A-Z ]*PRIVATE KEY-----|'
    r'\bBearer\s+[A-Za-z0-9_./+=-]{8,}|(?:密码|密钥|口令|password|api[_ -]?key)\s*[:=：]\s*\S+|'
    r'https?://[^/\s]+:[^/\s]+@|(?<!\d)1[3-9]\d{9}(?!\d)|(?<!\d)\d{17}[\dXx](?!\w))',re.I)
