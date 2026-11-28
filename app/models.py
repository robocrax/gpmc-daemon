"""Pydantic request/response models."""
from __future__ import annotations

from typing import Literal, Optional
from pydantic import BaseModel, Field


class AccountSettings(BaseModel):
    label: str = ""
    album_mode: str = "auto"          # auto | none | custom
    album_name: str = ""              # used when album_mode == custom
    delete_after: bool = True         # remove local file once uploaded
    saver: bool = False               # storage-saver quality instead of original
    use_quota: bool = False           # count uploads against Google quota
    recursive: bool = True
    skip_existing_filenames: bool = False
    threads: int = Field(3, ge=1, le=16)
    max_retries: int = Field(3, ge=1, le=10)
    enabled: bool = True
    heartbeat_url: str = ""


class AccountUpdate(AccountSettings):
    # New folder for this account's photos; None = leave it, "" = back to the default.
    path: Optional[str] = None
    # New shares offered by this account's phones: accept them by themselves, or ask first.
    share_accept: Optional[Literal["auto", "ask"]] = None


class ShareOffer(BaseModel):
    """A phone offered a Syncthing folder; accept it into an account (or ignore it)."""
    device_id: str
    folder_id: str
    account_id: Optional[int] = None
    path: str = ""                 # where to put it; empty = inside the account's folder
    remember: bool = False         # accept this phone's future shares by themselves


class ConnectToken(BaseModel):
    """Finish the easy-login flow: exchange an EmbeddedSetup oauth_token."""
    oauth_token: str
    label: str = ""


class ConnectWindow(BaseModel):
    """Open the companion's sign-in window."""
    label: str = ""


class ConnectRaw(BaseModel):
    """Advanced path: paste an already-captured auth_data string."""
    auth_data: str
    label: str = ""


class GlobalSettings(BaseModel):
    sync_interval_min: int = Field(5, ge=1, le=1440)
    webhook_url: str = ""
    allow_reveal_auth: bool = False
    password: Optional[str] = None     # set/replace UI password; "" clears it
    theme: str = "system"              # system | dark | light


class LoginRequest(BaseModel):
    password: str
