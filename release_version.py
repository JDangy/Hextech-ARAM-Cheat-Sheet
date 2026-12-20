"""Format the immutable sequential release number for the product UI."""


def release_label(number):
    """Carry every 100 releases: 99 -> 0.0.99, 100 -> 0.1.0."""
    if type(number) is not int or number < 0:
        raise ValueError('Release number must be a non-negative integer')
    major, remainder = divmod(number, 10_000)
    minor, patch = divmod(remainder, 100)
    return f'{major}.{minor}.{patch}'
