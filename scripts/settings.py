from __future__ import annotations

import argparse
import pathlib
import typing

from pydantic import AnyHttpUrl, Field, PositiveInt, SecretStr, ValidationError, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix='CALL_TESTER_', hide_input_in_errors=True)

    timeout: PositiveInt = 30
    record_seconds: PositiveInt = 10
    record_dir: pathlib.Path = pathlib.Path('recordings')
    language: typing.Literal['ru', 'en'] = 'ru'
    log_level: typing.Literal['DEBUG', 'INFO', 'WARNING', 'ERROR'] = 'INFO'
    sip_config: SecretStr | None = None
    pushgateway_url: AnyHttpUrl | None = None
    pushgateway_username: str | None = None
    pushgateway_password: SecretStr | None = None
    metrics_check: str = Field(default='default', min_length=1)

    @model_validator(mode='after')
    def validate_pushgateway_auth(self) -> typing.Self:
        has_username = bool(self.pushgateway_username)
        has_password = bool(self.pushgateway_password)
        if self.pushgateway_url and has_username != has_password:
            raise ValueError('Set both the Pushgateway username and password.')
        return self


def load_settings(parser: argparse.ArgumentParser, **overrides: object) -> Settings:
    try:
        return Settings(**{key: value for key, value in overrides.items() if value is not None})
    except ValidationError as error:
        parser.error(str(error))
