"""Typed settings for the Python application; TOML is data, not shell code."""
from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import tomllib

from source_sync import SyncError


@dataclass(frozen=True)
class Settings:
    tool_dir: Path
    sync_config: Path | None
    exiftool: str
    bind_address: str
    web_host: str
    admin_email: str
    admin_password: str = field(repr=False)
    admin_name: str
    archive_root: str | None
    immich_version: str
    favorite_sync_timeout: int


_FIELDS = {
    'sync_config': ('PHOTO_TRIAGE_SYNC_CONFIG', ''),
    'exiftool': ('PHOTO_TRIAGE_EXIFTOOL', 'exiftool'),
    'bind_address': ('PHOTO_TRIAGE_BIND_ADDRESS', '127.0.0.1'),
    'web_host': ('PHOTO_TRIAGE_WEB_HOST', 'localhost'),
    'admin_email': ('PHOTO_TRIAGE_ADMIN_EMAIL', 'admin@local'),
    'admin_password': ('PHOTO_TRIAGE_ADMIN_PASSWORD', 'admin'),
    'admin_name': ('PHOTO_TRIAGE_ADMIN_NAME', 'Admin'),
    'archive_root': ('ARCHIVE_ROOT', ''),
    'immich_version': ('IMMICH_VERSION', 'v3.3.5'),
    'favorite_sync_timeout': ('FAVORITE_SYNC_TIMEOUT', '1800'),
}


def load_settings(tool_dir: Path, environ=None) -> Settings:
    tool_dir = Path(tool_dir).resolve()
    environ = os.environ if environ is None else environ
    path = tool_dir / '.photo-triage.toml'
    if path.exists():
        try:
            with path.open('rb') as source:
                values = tomllib.load(source)
        except (OSError, tomllib.TOMLDecodeError) as exc:
            raise SyncError(f'Cannot read settings file {path}: {exc}') from exc
    else:
        values = {}
    if unknown := values.keys() - _FIELDS.keys():
        raise SyncError(f'Unknown settings: {", ".join(sorted(unknown))}')
    resolved = {}
    for key, (env, default) in _FIELDS.items():
        value = values.get(key, environ.get(env, default))
        if not isinstance(value, (str, int)) or isinstance(value, bool):
            raise SyncError(f'Invalid setting: {key}')
        resolved[key] = str(value)
    try:
        timeout = int(resolved['favorite_sync_timeout'])
        if timeout <= 0:
            raise ValueError
    except ValueError:
        raise SyncError('favorite_sync_timeout must be a positive integer') from None
    sync_config = Path(resolved['sync_config']) if resolved['sync_config'] else None
    if sync_config is not None and not sync_config.is_absolute():
        sync_config = tool_dir / sync_config
    executable = resolved['exiftool']
    if '/' in executable and not Path(executable).is_absolute():
        executable = str(tool_dir / executable)
    return Settings(tool_dir=tool_dir, sync_config=sync_config, exiftool=executable,
                    bind_address=resolved['bind_address'], web_host=resolved['web_host'],
                    admin_email=resolved['admin_email'], admin_password=resolved['admin_password'],
                    admin_name=resolved['admin_name'], archive_root=resolved['archive_root'] or None,
                    immich_version=resolved['immich_version'], favorite_sync_timeout=timeout)
