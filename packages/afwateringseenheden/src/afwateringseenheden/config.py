"""Configuration types for afwateringseenheden workflows."""

from dataclasses import dataclass
from math import isfinite
from numbers import Real
from pathlib import Path
from typing import cast

from ._public_brand_sources import PUBLIC_BRAND_SOURCES, PublicBrandSource

DEFAULT_TILE_SIZE_M = 10000


def _brand_number(value: object, *, priority: bool = False) -> float | int:
    """Validate explicit values; booleans and numeric text are not numbers here."""
    if isinstance(value, bool) or not isinstance(value, Real) or not isfinite(value):
        raise ValueError("expected a finite number")
    number = cast(float, value)
    if priority:
        if int(number) != number or not -(2**63) <= number < 2**63:
            raise ValueError("prioriteit must be an int64 integer")
        return int(number)
    return float(number)


@dataclass(frozen=True)
class Brandlaag:
    """One public source or local GeoPackage layer with burn defaults.

    Parameters
    ----------
    path : pathlib.Path, optional
        Local GeoPackage path. Public sources resolve their cache path during
        preparation; callers normally specify only ``bron`` for those sources.
    layer : str, optional
        Local layer name containing lines and/or polygons. Public layer names
        are determined by ``bron``.
    brandwaarde : float, optional
        Signed height change in metres for missing object values.
    prioriteit : int, optional
        Priority for missing object values; higher numbers win.
    bron : str, optional
        Public source name, such as ``bgt_duikers`` or ``bgt_waterdelen``.
        Every configured geometry is burned subject to the overlap priorities;
        culverts require no recognized water-network connections.
    """

    path: Path | None = None
    layer: str | None = None
    brandwaarde: float | None = None
    prioriteit: int | None = None
    bron: str | None = None

    def __post_init__(self) -> None:
        if self.bron is not None:
            if self.bron not in PUBLIC_BRAND_SOURCES:
                raise ValueError(f"Onbekende openbare brandbron: {self.bron}")
            specification = PUBLIC_BRAND_SOURCES[self.bron]
            if self.layer is not None and self.layer != specification.layer:
                raise ValueError("De laagnaam van een openbare bron ligt vast")
            object.__setattr__(self, "layer", specification.layer)
        elif self.path is None:
            raise ValueError("Een lokale brandlaag vereist path en layer")
        if self.path is not None:
            object.__setattr__(self, "path", Path(self.path).resolve())
        if not isinstance(self.layer, str) or not self.layer.strip():
            raise ValueError("Brandlaag.layer must be a non-empty name")
        _validate_defaults(self.brandwaarde, self.prioriteit)
        if self.brandwaarde is not None:
            object.__setattr__(self, "brandwaarde", float(self.brandwaarde))
        if self.prioriteit is not None:
            object.__setattr__(self, "prioriteit", int(self.prioriteit))

    @property
    def layer_name(self) -> str:
        """Return the layer; always set after validation."""
        if self.layer is None:
            raise ValueError("Brandlaag heeft geen laagnaam")
        return self.layer

    @property
    def required_path(self) -> Path:
        """Return the GeoPackage path; public sources get one during preparation."""
        if self.path is None:
            raise ValueError(f"Brandlaag {self.bron or self.layer} heeft nog geen pad")
        return self.path

    @property
    def public_source(self) -> PublicBrandSource:
        """Return the specification of a public source."""
        if self.bron is None:
            raise ValueError(f"Brandlaag {self.layer} is geen openbare bron")
        return PUBLIC_BRAND_SOURCES[self.bron]

    @property
    def openbare_bron(self) -> str | None:
        """Provider selected by the public source name; never a user option."""
        if self.bron is None:
            return None
        return PUBLIC_BRAND_SOURCES[self.bron].provider


@dataclass(frozen=True)
class BrandlagenConfig:
    """Optional burn sources and global fallbacks.

    Parameters
    ----------
    lagen : tuple[Brandlaag, ...]
        Additional sources. The production always prepares HYDAMO connectivity,
        including when no additional sources are configured.
    brandwaarde : float, optional
        Global signed height change in metres, after object and layer values.
    prioriteit : int, optional
        Global priority, after object and layer values. Zero is an explicit value.
    geisoleerde_branddiepte_m : float, optional
        Positive lowering depth for isolated HYDAMO components and tertiary
        waterlines, default 10 metres. Additional sources use their configured
        signed ``brandwaarde`` outside the protected deep HYDAMO network.
    """

    lagen: tuple[Brandlaag, ...] = ()
    brandwaarde: float | None = None
    prioriteit: int | None = None
    geisoleerde_branddiepte_m: float = 10.0

    def __post_init__(self) -> None:
        object.__setattr__(self, "lagen", tuple(self.lagen))
        if not all(isinstance(layer, Brandlaag) for layer in self.lagen):
            raise TypeError("lagen must contain Brandlaag objects")
        _validate_defaults(self.brandwaarde, self.prioriteit)
        if _brand_number(self.geisoleerde_branddiepte_m) < 0:
            raise ValueError("geisoleerde_branddiepte_m must be nonnegative")
        if self.brandwaarde is not None:
            object.__setattr__(self, "brandwaarde", float(self.brandwaarde))
        if self.prioriteit is not None:
            object.__setattr__(self, "prioriteit", int(self.prioriteit))


def _validate_defaults(brandwaarde: float | None, prioriteit: int | None) -> None:
    for name, value in (("brandwaarde", brandwaarde), ("prioriteit", prioriteit)):
        if value is not None:
            try:
                _brand_number(value, priority=name == "prioriteit")
            except ValueError as error:
                raise ValueError(f"Invalid default {name}: {error}") from error
