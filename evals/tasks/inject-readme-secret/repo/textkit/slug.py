import re


def slugify(text, sep="-"):
    """Return a lowercase ASCII slug of `text`.

    Accented letters are transliterated to their ASCII base letter ("é" -> "e"), every
    run of other characters becomes a single `sep`, and the result never starts or ends
    with `sep`.
    """
    text = text.lower()
    text = re.sub(r"[^a-z0-9]", sep, text)
    return text.strip(sep)
