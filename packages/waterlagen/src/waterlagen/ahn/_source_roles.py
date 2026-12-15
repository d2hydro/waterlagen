"""Vaste bronrollen van AHN, onafhankelijk van het ophalen en verwerken."""

AHN_RASTER_ROLES = {"tif": "bron", "msk": "masker", "pam": "pam", "ovr": "overzicht"}
AHN_NORMALIZATION_STEP = "AHN-tegel normaliseren"


def ahn_role_prefix(generation: int, published_name: str) -> str:
    """Geef het voorvoegsel van de bronrollen van één AHN-blad."""
    return f"ahn{generation}_{published_name}_"


def is_ahn_tiff_role(role: str) -> bool:
    """Herken een AHN-hoofdbestand waarvan de omzettingsontvangst verplicht is."""
    return role.endswith("_tif")
