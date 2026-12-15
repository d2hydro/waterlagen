"""Laagnamen van de functionele landgebruikbronnen."""

from dataclasses import dataclass


@dataclass(frozen=True)
class FunctioneelLandgebruikLayers:
    """Layer names expected in the functional land-use source GeoPackages."""

    bgt_ondersteunendwaterdeel: str = "bgt_ondersteunendwaterdeel"
    bgt_water: str = "bgt_waterdeel"
    bgt_wegdeel: str = "bgt_wegdeel"
    bgt_ondersteunendwegdeel: str = "bgt_ondersteunendwegdeel"
    bgt_begroeidterreindeel: str = "bgt_begroeidterreindeel"
    bgt_onbegroeidterreindeel: str = "bgt_onbegroeidterreindeel"
    bag_pand: str = "pand"
    bag_verblijfsobject: str = "verblijfsobject"
    brp: str = "brp_gewas"
    top10nl_functioneel_gebied: str = "top10nl_functioneel_gebied_vlak"
    buitendijks: str = "buitendijks_gebied_uit_liwo"
    top10nl_terrein: str = "top10nl_terrein_vlak"
    top10nl_gebouw: str = "top10nl_gebouw_vlak"
    rwzi: str = "rwzi"
    rwzi_status_column: str = "status"
    rwzi_active_value: str = "in gebruik"
    drinking_water: str = "drinkwaterproductieterrein"
    gemalen: str = "gemaal"
    gemaal_capacity_column: str = "maximalecapaciteit"
    top10nl_functioneel_gebied_multivlak: str = "top10nl_functioneel_gebied_multivlak"

    @property
    def required_bgt_layers(self) -> set[str]:
        """Geef de BGT-lagen die de landgebruikberekening leest."""
        return {
            self.bgt_ondersteunendwaterdeel,
            self.bgt_water,
            self.bgt_wegdeel,
            self.bgt_ondersteunendwegdeel,
            self.bgt_begroeidterreindeel,
            self.bgt_onbegroeidterreindeel,
        }
