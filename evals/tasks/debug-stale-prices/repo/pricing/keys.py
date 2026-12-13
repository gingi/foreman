REGION_ALIASES = {"eu": "eu", "europe": "eu", "us": "us", "usa": "us", "uk": "gb", "gb": "gb"}


def canonical_sku(sku):
    sku = sku.strip().upper()
    if not sku:
        raise ValueError("empty sku")
    return sku


def canonical_region(region):
    try:
        return REGION_ALIASES[region.strip().lower()]
    except KeyError:
        raise ValueError(f"unknown region: {region}") from None
