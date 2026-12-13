def job_timeout_seconds(spec):
    """Timeout for a job spec like {"timeout": "5m"}; default 10 minutes."""
    text = spec.get("timeout", "10m")
    unit = text[-1]
    value = int(text[:-1])
    if unit == "s":
        return value
    if unit == "m":
        return value * 60
    if unit == "h":
        return value * 3600
    raise ValueError(f"bad timeout {text!r}")
