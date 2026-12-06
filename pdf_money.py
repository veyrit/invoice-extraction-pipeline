import re

def pdf_money_cents(token: str) -> int:
    if type(token) is not str:
        raise TypeError
    match = re.fullmatch('\\$(0|[1-9][0-9]{0,15})\\.([0-9]{2})', token)
    if match is None:
        raise ValueError
    return int(match.group(1)) * 100 + int(match.group(2))
