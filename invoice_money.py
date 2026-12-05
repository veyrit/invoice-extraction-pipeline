def format_usd(cents: int) -> str:
    if type(cents) is not int:
        raise TypeError('cents must be an int')
    if cents < 0:
        raise ValueError('cents must be non-negative')
    dollars, fractional_cents = divmod(cents, 100)
    return f'${dollars}.{fractional_cents:02d}'
