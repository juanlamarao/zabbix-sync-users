from __future__ import annotations

from pydantic import BaseModel, Field


class ConnectionModel(BaseModel):
    name: str
    url: str
    username: str = ""
    password: str = ""
    token: str = ""
    verify_ssl: bool = True


class ConnectionsModel(BaseModel):
    source: ConnectionModel
    target: ConnectionModel


class ComparisonFrontModel(BaseModel):
    id: str = ""
    name: str
    source_groups: list[str] = Field(default_factory=list)
    target_groups: list[str] = Field(default_factory=list)
    source_enabled_hosts_only: bool = True
    event_window_hours: int = Field(default=24, ge=1, le=720)
    event_clock_tolerance_seconds: int = Field(default=10, ge=0, le=3600)
    max_events_per_side: int = Field(default=5000, ge=100, le=50000)
    data_clock_tolerance_seconds: int = Field(default=120, ge=0, le=86400)
    data_stale_after_minutes: int = Field(default=30, ge=1, le=10080)
    numeric_value_tolerance: float = Field(default=0.0, ge=0.0)


class FrontsModel(BaseModel):
    fronts: list[ComparisonFrontModel] = Field(default_factory=list)
