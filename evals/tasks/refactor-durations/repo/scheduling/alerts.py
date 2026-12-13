from datetime import timedelta

UNITS = {"S": "seconds", "M": "minutes", "H": "hours", "D": "days"}


def silence_window(text):
    """Return a timedelta for an alert silence window such as '2H'."""
    text = text.upper()
    return timedelta(**{UNITS[text[-1]]: float(text[:-1])})
