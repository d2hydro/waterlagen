from typing import Self

from pydantic import Field, FiniteFloat, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8-sig", extra="ignore"
    )
    waterlagen_ssl_verify: bool = True
    m_to_cm: bool = True
    crs: str = "EPSG:28992"
    afwateringseenheden_workers: int = Field(default=4, ge=1)
    functioneel_landgebruik_workers: int = Field(default=4, ge=1)

    dem_workers: int = Field(default=1, ge=1)
    dem_building_workers: int = Field(default=4, ge=1)
    elevation_style_min_m: FiniteFloat = -2.0
    elevation_style_max_m: FiniteFloat = 50.0

    @model_validator(mode="after")
    def validate_elevation_style(self) -> Self:
        """Require ascending height limits in metres NAP."""
        if self.elevation_style_min_m >= self.elevation_style_max_m:
            raise ValueError(
                "ELEVATION_STYLE_MIN_M moet kleiner zijn dan ELEVATION_STYLE_MAX_M"
            )
        return self


settings = Settings()
