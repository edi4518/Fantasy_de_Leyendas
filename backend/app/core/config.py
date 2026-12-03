import json
import os
from typing import List, Optional, Union
from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Configuración global de la aplicación basada en variables de entorno."""

    PROJECT_NAME: str = "Fantasy de Leyendas API"
    APP_ENV: str = "development"
    JWT_SECRET: Optional[str] = None
    SECRET_KEY: Optional[str] = None
    DATABASE_URL: str = "mysql+pymysql://root:@localhost:3306/fantasy_leyendas"
    CORS_ORIGINS: List[str] = [
        "http://localhost:5500",
        "http://127.0.0.1:5500",
        "http://localhost:3000",
    ]

    def is_production(self) -> bool:
        """Determina si la aplicación se ejecuta en entorno productivo."""
        app_env = (self.APP_ENV or "").strip().lower()
        vercel_env = (os.getenv("VERCEL_ENV") or "").strip().lower()
        return app_env in {"production", "prod"} or vercel_env == "production"

    @field_validator("CORS_ORIGINS", mode="before")
    @classmethod
    def assemble_cors_origins(cls, v: Union[str, List[str]]) -> List[str]:
        """Normaliza la lista de orígenes CORS aceptando formato JSON o cadenas separadas por coma."""
        if isinstance(v, str):
            v_stripped = v.strip()
            if v_stripped.startswith("[") and v_stripped.endswith("]"):
                try:
                    return json.loads(v_stripped)
                except Exception:
                    pass
            return [origin.strip() for origin in v.split(",") if origin.strip()]
        elif isinstance(v, list):
            return v
        return []

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore"
    )


settings = Settings()
