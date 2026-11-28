"""Self-update: status, check now, install, and the auto-update switches."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from .. import db, security, updater

router = APIRouter(prefix="/api")


class UpdateSettings(BaseModel):
    auto_check: Optional[bool] = None
    auto_install: Optional[bool] = None


@router.get("/update")
def update_status(auth=Depends(security.require)):
    return updater.status()


@router.post("/update/check")
def update_check(auth=Depends(security.require)):
    return updater.check()


@router.post("/update/install")
def update_install(auth=Depends(security.require)):
    st = updater.status()
    if not st["latest"] or st["error"]:
        st = updater.check()
    if st["phase"] in updater.BUSY_PHASES:
        return {"status": "busy", **st}
    if not st["available"]:
        raise HTTPException(status_code=400, detail=st["error"] or "You're already on the latest version.")
    if not st["can_install"]:
        raise HTTPException(status_code=400, detail=st["how"])
    if not updater.install():
        raise HTTPException(status_code=409, detail="An update is already being installed.")
    return {"status": "started", **updater.status()}


@router.post("/update/settings")
def update_settings(payload: UpdateSettings, auth=Depends(security.require)):
    if payload.auto_check is not None:
        db.set_setting("update_check", "true" if payload.auto_check else "false")
    if payload.auto_install is not None:
        db.set_setting("auto_update", "true" if payload.auto_install else "false")
    return updater.status()
